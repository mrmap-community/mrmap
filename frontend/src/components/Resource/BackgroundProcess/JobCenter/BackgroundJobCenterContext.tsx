import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  useAuthState,
  useDataProvider,
  useGetList,
  useNotify,
  useTranslate,
} from "react-admin";
import { ReadyState } from "react-use-websocket";

import { useHttpClientContext } from "../../../../context/HttpClientContext";
import { type CrudEvent } from "../../../../providers/dataProvider";
import JobCenterDrawer from "./JobCenterDrawer";
import {
  applyRecords,
  clearCompleted as clearCompletedFrom,
  isActive,
  jobId,
  initialJobStoreState,
  removeJob,
  trim,
  type BackgroundJobRecord,
  type JobStoreState,
  type StoreWindow,
  MAX_TRACKED_JOBS,
} from "./jobStore";

/** the processes one hydrate page answers; the pages together cover the
 *  bounded store after a reload, newest first */
const HYDRATE_PAGE_SIZE = Math.ceil(MAX_TRACKED_JOBS / 2);

/** the resource wide topic carries the created and deleted messages */
export const RESOURCE_TOPIC = "resource/BackgroundProcess";

/** the per process topic carries every progress update */
export const processTopic = (id: string | number): string =>
  `resource/BackgroundProcess/${id}`;

/** the newest active processes which get a per-id topic of their own; older
 *  active ones stay visible but only refresh with a page of the api */
const MAX_ID_TOPICS = 100;

/** the fallback distance between api reads while the realtime bus is down */
const FALLBACK_POLL_MILLISECONDS = 20000;

/** the quiet distance after which the completions which arrived in a burst
 *  are announced together - long enough that the answers of one bulk run
 *  collapse into one message, short enough to stay in front of the user */
const COMPLETION_QUIET_MILLISECONDS = 3000;

export interface BackgroundJobCenterContextValue {
  /** the bounded store of tracked processes */
  state: JobStoreState;
  /**
   * the two windows the store is hydrated from, each with the outcome of the
   * read which fills it (#1815). A screen which answers the work of the whole
   * deployment - the compact table of the dashboard - reads its answer from
   * here and never from the store alone: a store which was not filled yet, a
   * window the caller may not read and a window whose api failed all look like
   * an empty store, and none of them is a deployment without work.
   */
  windows: { active: StoreWindow; recent: StoreWindow };
  /** the totals the two hydrate reads answered, which is what tells a bounded
   *  view apart from the complete answer of the api (#1815) */
  totals: { active?: number; recent?: number };
  /** whether the caller has a session at all: without one the store is never
   *  hydrated and the work of the deployment is not answered (#833) */
  hydrated: boolean;
  /** whether the drawer is open */
  open: boolean;
  setOpen: (open: boolean) => void;
  /** drops the completed processes from the view; the server keeps them */
  clearCompleted: () => void;
  /**
   * registers a listener for the processes which moved into `failed` through
   * a live bus event - never through a hydration or reconnect replay, which
   * is history the user did not watch happen; returns the unregistration.
   * This is the seam the notification bridge of #1205 subscribes to (#1461):
   * the store owns the subscriptions, a subscriber only reads its transitions.
   */
  subscribeFailed: (listener: (records: BackgroundJobRecord[]) => void) => () => void;
  /**
   * follows a process the caller already knows by identity - the
   * `BackgroundProcess` a `202` create answered (#1910). It goes through the
   * same ingestion as a bus message, so its row is in the store at once and
   * its own topic is subscribed even when the `created` message was missed or
   * the bus is down; the api read of the two windows which follows answers
   * what happened to it in the meantime.
   */
  track: (record: BackgroundJobRecord) => void;
}

const BackgroundJobCenterContext = createContext<
  BackgroundJobCenterContextValue | undefined
>(undefined);

export const useBackgroundJobCenter =
  (): BackgroundJobCenterContextValue => {
    const context = useContext(BackgroundJobCenterContext);
    if (context === undefined) {
      throw new Error(
        "useBackgroundJobCenter must be used inside a BackgroundJobCenterProvider",
      );
    }
    return context;
  };

/**
 * The single client-side state of the Background Job Center (#1205).
 *
 * Everything the drawer and the activity counter of the app bar show reads
 * from here:
 *
 * - the store is hydrated from the api on mount and on every reconnect of
 *   the realtime bus, so a page load or a lost connection cannot hide the
 *   work which is running or the failures which are waiting;
 * - the realtime bus feeds it: creates on the resource-wide topic, updates
 *   on the per-id topics of the active processes the store tracks (the
 *   backend delivers updates of a process only to subscribers of its own
 *   topic - see notify/consumers.py and RealtimeListBase);
 * - the notification bridge announces only what a user has to act on: a
 *   failure once per process, and completions not per task but aggregated
 *   after a quiet moment. No toast is ever made for a progress update.
 */
export const BackgroundJobCenterProvider = ({
  children,
  notifications = true,
}: {
  children: ReactNode;
  /** whether this provider speaks its transitions through `useNotify`; the
   *  layout mounts the thin notification bridge of #1205 on the store's
   *  failure seam below and passes false, so one failure never becomes two
   *  toasts (the bridge aggregates them; #1461 converged the old second
   *  store, which had its own subscriptions and its own toasts) */
  notifications?: boolean;
}): ReactNode => {
  const dataProvider = useDataProvider();
  const notify = useNotify();
  const translate = useTranslate();
  const { realtimeIsReady } = useHttpClientContext();
  // #833: the job center is an operator screen - its processes stay behind
  // the session. An anonymous visitor must never fire these reads, because a
  // 401 from any mounted query runs the authProvider's checkError and would
  // log out a visitor who never logged in.
  const { authenticated } = useAuthState();

  const [state, setState] = useState<JobStoreState>(initialJobStoreState);
  const [open, setOpen] = useState(false);

  // the live transitions a notification subscriber is told about; a Set
  // behind a stable callback so a subscriber's identity never rebuilds the
  // provider (the pattern documented below `commit`)
  const failedListeners = useRef(
    new Set<(records: BackgroundJobRecord[]) => void>(),
  );
  const subscribeFailed = useCallback(
    (listener: (records: BackgroundJobRecord[]) => void) => {
      failedListeners.current.add(listener);
      return () => {
        failedListeners.current.delete(listener);
      };
    },
    [],
  );

  // the completions which wait for their aggregated announcement
  const pendingCompletions = useRef(0);
  const completionTimer = useRef<
    ReturnType<typeof setTimeout> | undefined
  >(undefined);

  // the pages which rebuild the store on mount and after every reconnect:
  // the work which did not end yet, and the processes which decided recently
  // (the failures have to be discoverable after a reload, not only live)
  const activeProcesses = useGetList<BackgroundJobRecord>("BackgroundProcess", {
    filter: { status: "pending,running" },
    sort: { field: "dateCreated", order: "DESC" },
    pagination: { page: 1, perPage: HYDRATE_PAGE_SIZE },
  }, { enabled: !!authenticated });
  const recentTerminal = useGetList<BackgroundJobRecord>("BackgroundProcess", {
    filter: { status: "failed,aborted,completed" },
    sort: { field: "dateCreated", order: "DESC" },
    pagination: { page: 1, perPage: HYDRATE_PAGE_SIZE },
  }, { enabled: !!authenticated });
  // react-query rebuilds its result wrapper every render, so the effects
  // below name the refetch functions instead of calling through the wrapper
  const { refetch: refetchActiveProcesses } = activeProcesses;
  const { refetch: refetchRecentTerminal } = recentTerminal;

  // the store is mirrored in a ref so that the announcements of a batch are
  // made next to the state write and never inside a state updater, which
  // React may run twice
  const stateRef = useRef(state);
  const commit = useCallback((next: JobStoreState) => {
    stateRef.current = next;
    setState(next);
  }, []);

  /** folds records into the store; only `announce` makes notifications - the
   *  bridge speaks for live events, never for a hydration replay */
  const ingest = useCallback(
    (records: BackgroundJobRecord[], announce: boolean) => {
      if (records.length === 0) return;
      const { state: next, transitions } = applyRecords(
        stateRef.current,
        records,
      );
      // a live failure is reported to the subscribers whether or not this
      // provider speaks with its own voice - the mounted notification path
      // of the layout is the thin bridge on this seam (#1461); a hydration
      // replay (announce false) is history and stays silent
      if (announce && transitions.failed.length > 0) {
        failedListeners.current.forEach((listener) =>
          listener(transitions.failed),
        );
      }
      if (announce && notifications) {
        transitions.failed.forEach((record) => {
          // once per process: the terminal state is written once and the
          // store never lets a process move back, so the same failure is
          // never announced twice, no matter how often its message arrives
          notify("backgroundActivity.jobCenter.notifyFailed", {
            type: "warning",
            messageArgs: {
              description:
                record.description ||
                translate("backgroundActivity.process", {
                  id: String(record.id),
                }),
            },
          });
        });
        if (transitions.completed.length > 0) {
          pendingCompletions.current += transitions.completed.length;
          if (completionTimer.current !== undefined) {
            clearTimeout(completionTimer.current);
          }
          completionTimer.current = setTimeout(() => {
            const count = pendingCompletions.current;
            pendingCompletions.current = 0;
            completionTimer.current = undefined;
            notify("backgroundActivity.jobCenter.notifyCompleted", {
              type: "success",
              messageArgs: { count, smart_count: count },
            });
          }, COMPLETION_QUIET_MILLISECONDS);
        }
      }
      commit(next);
    },
    [commit, notify, translate, notifications],
  );

  // hydration: every fresh page of the two windows rebuilds the store
  useEffect(() => {
    ingest(activeProcesses.data ?? [], false);
  }, [activeProcesses.data, ingest]);
  useEffect(() => {
    ingest(recentTerminal.data ?? [], false);
  }, [recentTerminal.data, ingest]);

  // a process the caller holds already - the answer of an accepted create - is
  // ingested like a bus message and confirmed by the api: the store subscribes
  // to its own topic from then on, and the two window reads answer what
  // happened while the caller was still waiting for its POST (#1910)
  const track = useCallback(
    (record: BackgroundJobRecord) => {
      ingest([record], false);
      void refetchActiveProcesses();
      void refetchRecentTerminal();
    },
    [ingest, refetchActiveProcesses, refetchRecentTerminal],
  );

  // reconnect recovery: the state of processes which moved while the socket
  // was gone is answered by the api, not by the missed messages
  const wasOpen = useRef(false);
  useEffect(() => {
    const isUp = realtimeIsReady === ReadyState.OPEN;
    if (isUp && !wasOpen.current) {
      void refetchActiveProcesses();
      void refetchRecentTerminal();
    }
    wasOpen.current = isUp;
  }, [
    realtimeIsReady,
    refetchActiveProcesses,
    refetchRecentTerminal,
  ]);

  // fallback: while the bus is not up, the pages are read periodically
  useEffect(() => {
    if (realtimeIsReady === ReadyState.OPEN) {
      return;
    }
    const interval = setInterval(() => {
      void refetchActiveProcesses();
      void refetchRecentTerminal();
    }, FALLBACK_POLL_MILLISECONDS);
    return () => clearInterval(interval);
  }, [realtimeIsReady, refetchActiveProcesses, refetchRecentTerminal]);

  // the resource-wide topic: creates arrive with their record, deletes ask
  // for the row to disappear from the view
  useEffect(() => {
    const handleResourceEvent = (event: CrudEvent): void => {
      if (event.type === "created") {
        ingest((event.payload.records ?? []) as BackgroundJobRecord[], true);
        return;
      }
      if (event.type === "deleted" || event.type === "delete") {
        event.payload.ids.forEach((id) =>
          commit(removeJob(stateRef.current, String(id))),
        );
      }
    };
    void dataProvider.subscribe(RESOURCE_TOPIC, handleResourceEvent);
    return () => {
      void dataProvider.unsubscribe(RESOURCE_TOPIC, handleResourceEvent);
    };
  }, [dataProvider, ingest, commit]);

  // the per-id topics: the backend sends the updates of a process only to
  // the subscribers of its own topic, so the store subscribes to the newest
  // active processes it tracks (bounded: thousands of active processes must
  // not mean thousands of subscription frames; the counts of the app bar are
  // answered by the api regardless)
  // the watched ids as one joined key: a progress event rewrites the content
  // of a job but not the set of active ones, and the string stays equal -
  // the subscription effect must not re-run for it (one progress message
  // used to resubscribe every watched topic, one websocket frame each:
  // #1462)
  const watchKey = useMemo(
    () =>
      Object.values(state.jobs)
        .filter(isActive)
        .sort((a, b) =>
          String(b.dateCreated ?? "").localeCompare(
            String(a.dateCreated ?? ""),
          ),
        )
        .slice(0, MAX_ID_TOPICS)
        .map(jobId)
        .join(","),
    [state.jobs],
  );

  // `ingest` is mirrored in a ref (the pattern documented above `commit`):
  // the handler of the per-id topics keeps one identity for the lifetime of
  // the provider, because the dataProvider pairs an unsubscribe with the
  // callback it was subscribed with and the delta below only works while
  // that identity holds
  const ingestRef = useRef(ingest);
  useEffect(() => {
    ingestRef.current = ingest;
  }, [ingest]);

  const handleIdUpdate = useCallback((event: CrudEvent): void => {
    if (event.type === "updated") {
      ingestRef.current(
        (event.payload.records ?? []) as BackgroundJobRecord[],
        true,
      );
    }
  }, []);

  // the topics whose subscription is currently mirrored to the server; the
  // ref survives the effect runs, so a changed watch set sends only its
  // delta and the topics which stay watched keep their subscription
  const watchedTopics = useRef(new Set<string>());

  useEffect(() => {
    const wanted = new Set(
      watchKey === ""
        ? []
        : watchKey.split(",").map((id) => processTopic(id)),
    );
    wanted.forEach((topic) => {
      if (!watchedTopics.current.has(topic)) {
        void dataProvider.subscribe(topic, handleIdUpdate);
      }
    });
    watchedTopics.current.forEach((topic) => {
      if (!wanted.has(topic)) {
        void dataProvider.unsubscribe(topic, handleIdUpdate);
      }
    });
    watchedTopics.current = wanted;
  }, [dataProvider, watchKey, handleIdUpdate]);

  // on unmount every topic still watched goes away with the provider
  useEffect(
    () => () => {
      watchedTopics.current.forEach((topic) =>
        void dataProvider.unsubscribe(topic, handleIdUpdate),
      );
      watchedTopics.current = new Set();
    },
    [dataProvider, handleIdUpdate],
  );

  // a burst of created events cannot grow the store unboundedly - and a
  // created event for a process which already moved on is answered by the
  // store's own terminal rule and by this trim
  useEffect(() => {
    const trimmed = trim(stateRef.current);
    if (trimmed !== stateRef.current) {
      commit(trimmed);
    }
  }, [state.jobs, commit]);

  useEffect(() => {
    return () => {
      if (completionTimer.current !== undefined) {
        clearTimeout(completionTimer.current);
      }
    };
  }, []);

  const clearCompleted = useCallback(() => {
    commit(clearCompletedFrom(stateRef.current));
  }, [commit]);

  // the windows the compact table of the dashboard reads (#1815): the reads
  // themselves, not only what the store kept of them, because a bounded store
  // cannot tell an unread window from a deployment without work. `isPending`
  // of a disabled read never settles - the caller has no session to ask with -
  // which is what `hydrated` says, so a card cannot hang in "loading".
  const windows = useMemo(
    () => ({
      active: {
        isPending: activeProcesses.isPending,
        error: activeProcesses.error,
        records: activeProcesses.data ?? [],
      },
      recent: {
        isPending: recentTerminal.isPending,
        error: recentTerminal.error,
        records: recentTerminal.data ?? [],
      },
    }),
    [
      activeProcesses.isPending,
      activeProcesses.error,
      activeProcesses.data,
      recentTerminal.isPending,
      recentTerminal.error,
      recentTerminal.data,
    ],
  );
  const totals = useMemo(
    () => ({
      active: activeProcesses.total,
      recent: recentTerminal.total,
    }),
    [activeProcesses.total, recentTerminal.total],
  );

  const value = useMemo<BackgroundJobCenterContextValue>(
    () => ({
      state,
      windows,
      totals,
      hydrated: Boolean(authenticated),
      open,
      setOpen,
      clearCompleted,
      subscribeFailed,
      track,
    }),
    [
      state,
      windows,
      totals,
      authenticated,
      open,
      clearCompleted,
      subscribeFailed,
      track,
    ],
  );

  return (
    <BackgroundJobCenterContext.Provider value={value}>
      {children}
      <JobCenterDrawer />
    </BackgroundJobCenterContext.Provider>
  );
};

export default BackgroundJobCenterProvider;
