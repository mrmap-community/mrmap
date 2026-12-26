import { expect } from "@playwright/test";

import type { E2EWorld } from "./world";

// Bounded async waiters of the Gherkin layer (#1693).
//
// The rule this module enforces: a Then waits with the native retrying
// assertions of Playwright (`expect.poll`) against the observable API, with a
// bounded deadline — never with a sleep. What a scenario waits for here is the
// *observable* state of a background process; it never waits on a Celery worker
// log, a queue, or a database row, because the API is the only state authority
// the harness is allowed to read.
//
// The authority for the vocabulary and the wire shape is the backend itself:
//   - `notify/enums.py` OPERATION_STATES and PROCESS_TYPES — `attributes.state`
//     of a BackgroundProcess answers one of those string values, derived
//     server-side by `OperationStateEnum.derive` from the stored status, the
//     pending Celery results and the action_required flag. The harness reads
//     that answer; it never re-implements the derivation.
//   - `notify/filters.py` — the collection answers `filter[processType]`,
//     `filter[relatedId.in]` and `sort=-dateCreated`, which is exactly the
//     query `CollectionActivityCard.tsx` issues in the production UI.
//   - `notify/urls.py` — the collection route itself, which is the one
//     constant below: Django resolves urls exactly, so there is exactly one
//     spelling of it in this harness, and it is pinned against the backend by
//     `specs/worker-waiter-contract.spec.ts`.
//   - The terminal states are `completed`, `failed` and `aborted`; `pending`
//     is a *status*, not a state, and never settles anything.

/**
 * The BackgroundProcess collection as the backend serves it: `notify/urls.py`
 * registers the viewset as `background-processes`, which `MrMap/urls.py` mounts
 * at `api/notify/`. The single authoritative spelling of the route — the
 * collection query and the detail poll of every read below derive from it, and
 * the contract spec pins its value against `notify/urls.py` so a drift on
 * either side is red instead of a 404 on a healthy stack (#1693 review, P1).
 */
export const BACKGROUND_PROCESSES = "/api/notify/background-processes";

/** The detail route of one background process, derived from the collection. */
export const backgroundProcessUrl = (processId: string | number) =>
  `${BACKGROUND_PROCESSES}/${processId}`;

/** The `states` vocabulary of `notify/enums.py`. */
export const OPERATION_STATES = [
  "completed",
  "failed",
  "aborted",
  "queued",
  "action_required",
  "retrying",
  "running_indeterminate",
  "running",
] as const;
export type OperationState = (typeof OPERATION_STATES)[number];

/** The states which settle a process: matched exactly, never by progression. */
const TERMINAL_STATES = ["completed", "failed", "aborted"] as const;
const STATES = new Set<string>(OPERATION_STATES);
export const isOperationState = (value: unknown): value is OperationState => STATES.has(String(value));
export const isTerminalState = (state: string): state is OperationState =>
  (TERMINAL_STATES as readonly string[]).includes(state);

/**
 * The states a scenario may honestly wait for with "reaches": `queued` plus the
 * terminal states (#1693 review, P3).
 *
 * A waiting observer only ever sees the state a poll happens to answer. The
 * states between `queued` and a terminal one — `running`,
 * `running_indeterminate`, `retrying`, `action_required` — are the progression
 * a job walks through, so an observation of any of them says nothing about
 * whether the process was ever in the particular one asked: "reaches retrying"
 * would be satisfied by a process which only ever answered `running`. A wait
 * which cannot be answered honestly is refused rather than approximated; the
 * scenarios wait for `queued` (a monotonic at-least) and the terminal states
 * (matched exactly), which is everything the API can settle.
 */
export const WAITABLE_STATES = ["queued", ...TERMINAL_STATES] as const;
export type WaitableState = (typeof WAITABLE_STATES)[number];
const WAITABLE = new Set<string>(WAITABLE_STATES);
export const isWaitableState = (state: string): state is WaitableState => WAITABLE.has(state);

/** The `process_types` vocabulary of `notify/enums.py`. */
export const PROCESS_TYPES = [
  "backup",
  "harvesting",
  "map_context",
  "monitoring",
  "update",
  "export",
  "import",
] as const;
export type ProcessType = (typeof PROCESS_TYPES)[number];
const TYPES = new Set<string>(PROCESS_TYPES);
export const isProcessType = (value: unknown): value is ProcessType => TYPES.has(String(value));

/**
 * The known ways a scenario triggers a background process (#1693). One table
 * entry per triggerable process type — the only entry today is the pinned
 * update-job contract of `registry/urls.py`, which is also the only trigger
 * whose wire document is pinned by a maintained test (the green behave feature
 * `json:api/registry/service/wms/manual_update.feature`). A new trigger is
 * added here, never inline in a step, and only when its POST is as pinned.
 */
export interface JobTrigger {
  /** Where the created job record lives, for the independent completion check. */
  readonly jobCollection: string;
  /** Collection the acted-on record is resolved from, by its exact title. */
  readonly resourceCollection: string;
  /** JSON:API type of the acted-on record in the trigger document. */
  readonly resourceType: string;
  /** POST body builder; `resourceId` is the uuid of the record the job acts on. */
  readonly trigger: (resourceId: string) => { data: unknown };
}

export const JOB_TRIGGERS: Record<string, JobTrigger> = {
  update: {
    jobCollection: "/api/registry/update/webmapservice-update-jobs",
    resourceCollection: "/api/registry/wms",
    resourceType: "WebMapService",
    trigger: (resourceId) => ({
      data: {
        type: "WebMapServiceUpdateJob",
        relationships: { service: { data: { type: "WebMapService", id: resourceId } } },
      },
    }),
  },
};

export function triggerFor(processType: string): JobTrigger {
  const trigger = JOB_TRIGGERS[processType];
  if (!trigger)
    throw new Error(
      `no trigger is known for process type "${processType}" — triggerable types: ${Object.keys(JOB_TRIGGERS).join(", ")}`,
    );
  return trigger;
}

/** Deadline for one settle of an async process; env override for slow runners. */
export const TIMEOUT_MS = Number(process.env.E2E_WAIT_TIMEOUT ?? 180_000);
/** How often a bounded waiter re-reads the observable state. */
export const INTERVAL_MS = Number(process.env.E2E_WAIT_INTERVAL ?? 1_000);
/** Deadline for an answer which is made by the server rather than produced by
 * a worker: the job's process row to appear at all (missing vs. pending), and
 * the job record's completion stamp after the process said `completed`. */
export const RESOLUTION_TIMEOUT_MS = Number(process.env.E2E_WAIT_RESOLUTION_TIMEOUT ?? 30_000);
/** Bound of the stale-job sweep a queueing step performs before POSTing. */
const MAX_STALE_JOBS = 100;

/**
 * The harness deadline a single bounded wait may cost, as a step-level test
 * timeout (#1693 review, P3): the phases add up to the settle deadline plus
 * two server-answer deadlines, and the margin covers the surrounding page
 * work of the step. The step layer reserves it through
 * `reserveWaitTimeout($testInfo)` — one authority for the phases, one for the
 * budget, both in this module.
 */
export function expectedWaitBudgetMs(): number {
  return TIMEOUT_MS + 2 * RESOLUTION_TIMEOUT_MS + 30_000;
}

/**
 * Raise the test deadline so a bounded wait fails with the waiter's own
 * diagnostics — last state, progress, phase, correlation — rather than with
 * Playwright's generic test timeout. Additive: the first wait of a scenario
 * raises once, further waits only top the reservation up, so a scenario which
 * waits repeatedly never loses an earlier budget (its deadline is the maximum
 * ever reserved, which covers all of them).
 */
export function reserveWaitTimeout(testInfo: { timeout: number; setTimeout(timeout: number): void }) {
  const wanted = expectedWaitBudgetMs();
  if (testInfo.timeout < wanted) testInfo.setTimeout(wanted);
}

export interface BackgroundProcessRecord {
  readonly id: string;
  /** Always answered by the API: the serializer derives it from status + timestamps. */
  readonly state: OperationState;
  readonly status?: string;
  readonly progress?: number | null;
  readonly phase?: string | null;
  readonly description?: string | null;
  readonly errorSummary?: string | null;
  readonly doneAt?: string | null;
}

interface JsonApiResource {
  id?: unknown;
  attributes?: Record<string, unknown>;
}

interface JsonApiDoc {
  data?: JsonApiResource | JsonApiResource[];
  errors?: Array<{ status?: string; code?: string; detail?: string }>;
}

interface ApiAnswer {
  status(): number;
  url(): string;
  json(): Promise<unknown>;
}

/**
 * A poll read the API refused (#1693 review, P3). The waiter keeps polling
 * through refusals, but the error carries the wire facts — the answered url,
 * status and the moment it was answered — so a deadline which ran out while
 * the API kept refusing can report which reads of the final poll window were
 * refused, instead of a bare "Timed out" that hides the API's answers.
 */
class RecordedResponse extends Error {
  readonly response: { url: string; status: number; _timestamp: number };

  constructor(response: ApiAnswer, message: string) {
    super(message);
    this.response = { url: response.url(), status: response.status(), _timestamp: Date.now() };
  }
}

/** The plain exception-report message the backend answers for a rejected request. */
export async function apiError(response: ApiAnswer): Promise<string> {
  let detail = "";
  try {
    const doc = (await response.json()) as JsonApiDoc;
    detail = doc.errors?.map((error) => error.detail ?? error.code ?? "").filter(Boolean).join("; ") ?? "";
  } catch {
    /* a non-JSON error body still reports its status */
  }
  return `HTTP ${response.status()}${detail ? `: ${detail}` : ""}`;
}

function resources(doc: JsonApiDoc): Array<{ id: string } & Record<string, unknown>> {
  const data = Array.isArray(doc.data) ? doc.data : doc.data ? [doc.data] : [];
  return data.map((resource) => ({ id: String(resource.id), ...(resource.attributes ?? {}) }));
}

const JSONAPI_HEADERS = { Accept: "application/vnd.api+json" };

/** The shape of a rejected poll read, kept out of the message's compact body. */
type PollObservation = { method: "GET" | "POST" | "DELETE"; url: string; status?: number };

/**
 * Whether a refused read of the bounded waiter must be recorded as an answer
 * the scenario saw (#1693 review, P3). A GET answering 404 with the JSON:API
 * error document — the documented absence of the row a poll is waiting for,
 * on the collection or on the detail route — is the tolerated absence the
 * resolution phase exists to wait out, not a refused call; anything else the
 * poll retried away is an observation the scenario must be able to see.
 */
function isRecordablePollRejection(
  method: PollObservation["method"],
  status: number,
  payload: Record<string, unknown>,
): boolean {
  if (method !== "GET" || status !== 404) return true;
  return !Array.isArray(payload.errors) || payload.errors.length === 0;
}

/** The compact body of a poll rejection message — the wire facts, one per line. */
function pollObservations(observations: PollObservation[]): string {
  return observations
    .map((o) =>
      o.status === undefined ? `${o.method} ${o.url} -> no answer` : `${o.method} ${o.url} -> ${o.status}`,
    )
    .join("\n");
}

async function collection<T>(
  world: E2EWorld,
  path: string,
  params: Record<string, string> = {},
): Promise<T[]> {
  const query = Object.entries(params)
    .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(value)}`)
    .join("&");
  const response = await world.request.get(query ? `${path}?${query}` : path, { headers: JSONAPI_HEADERS });
  if (!response.ok()) throw new Error(`${path} answered ${await apiError(response)}`);
  return resources((await response.json()) as JsonApiDoc) as T[];
}

/**
 * The BackgroundProcess rows of one job, newest first. A refused answer is
 * recorded on the world as an observation — a rejected read the poll retries
 * away must still reach "every API call of the scenario is answered below 400"
 * (#1693 review, P3) — but it does not stop the poll: one failed read among
 * many is what a bounded wait exists to survive.
 */
export async function listBackgroundProcesses(
  world: E2EWorld,
  processType: ProcessType,
  relatedId: string,
): Promise<BackgroundProcessRecord[]> {
  const path = `${BACKGROUND_PROCESSES}?${new URLSearchParams({
    "filter[processType]": processType,
    "filter[relatedId.in]": relatedId,
    sort: "-dateCreated",
    "page[size]": "25",
  }).toString()}`;
  const response = await world.request.get(path, { headers: JSONAPI_HEADERS });
  if (response.ok()) return resources((await response.json()) as JsonApiDoc) as unknown as BackgroundProcessRecord[];
  const doc = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (isRecordablePollRejection("GET", response.status(), doc))
    world.recordPollRejection("GET", response.url(), response.status());
  throw new RecordedResponse(response, `${path} answered ${await apiError(response)}`);
}

/**
 * The job records of one service, newest first (`filter[service]` is pinned by
 * `WebMapServiceUpdateJobFilterSet`; the model orders by `-date_created`). The
 * When step takes back unfinished jobs of the service before queueing, so the
 * newest record is the one the scenario queued.
 */
export function listJobsForService(
  world: E2EWorld,
  processType: ProcessType,
  relatedId: string,
): Promise<BackgroundProcessRecord[]> {
  return collection<BackgroundProcessRecord>(world, triggerFor(processType).jobCollection, {
    "filter[service]": relatedId,
    "page[size]": "25",
  });
}

/**
 * The observable state of one background process, read from the API. Absence —
 * a plain JSON:API 404 — is the tolerated state the phases wait out; any other
 * refused answer is recorded on the world as an observation the poll retried
 * away (#1693 review, P3) and thrown as a `RecordedResponse`, which fails the
 * poll fast only when it persists to the deadline.
 */
export async function fetchBackgroundProcess(
  world: E2EWorld,
  processId: string,
): Promise<BackgroundProcessRecord | undefined> {
  const url = backgroundProcessUrl(processId);
  const response = await world.request.get(url, { headers: JSONAPI_HEADERS });
  if (response.ok()) {
    const [record] = resources((await response.json()) as JsonApiDoc);
    if (!record) return undefined;
    if (!isOperationState(record.state))
      // the serializer always answers `state` as a value of the vocabulary; a
      // record which cannot be waited on is said so rather than polled to the
      // deadline, and nothing below has to re-check the vocabulary
      throw new Error(
        `background process ${processId} answered the state ${JSON.stringify(record.state)} which is not one of ${OPERATION_STATES.join(", ")}`,
      );
    return record as unknown as BackgroundProcessRecord;
  }
  const doc = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (isRecordablePollRejection("GET", response.status(), doc))
    world.recordPollRejection("GET", response.url(), response.status());
  throw new RecordedResponse(response, `background process ${processId} answered ${await apiError(response)}`);
}

export interface WaitOptions {
  /** Overall bounded deadline of the wait. */
  timeout?: number;
  /** Poll cadence. */
  interval?: number;
  /** Deadline for the job's process row to appear at all (missing vs. pending). */
  resolutionTimeout?: number;
  /** Process ids that existed before the scenario triggered the job. */
  knownJobIds?: readonly string[];
}

/** What the waiter saw last — reported on a timeout instead of a bare expect failure. */
export function describeObservation(record: BackgroundProcessRecord | undefined): string {
  if (!record) return "no background process record observed";
  const observed = record.state ?? record.status ?? "no state";
  const progress = record.progress === undefined || record.progress === null ? "" : `, progress ${record.progress}`;
  const phase = record.phase ? `, phase ${record.phase}` : "";
  return `state "${observed}"${progress}${phase} (background process ${record.id})`;
}

export interface AsyncCorrelation {
  readonly processType: string;
  readonly relatedId?: string;
  jobIds?: readonly string[];
  lastObservation?: string;
}

/** The one diagnostic line every async failure reports: last observed state plus correlation. */
export function asyncFailureMessage(correlation: AsyncCorrelation, detail: string): string {
  const parts = [detail];
  if (correlation.lastObservation) parts.push(`last observed: ${correlation.lastObservation}`);
  const identity = [`processType=${correlation.processType}`];
  if (correlation.relatedId) identity.push(`relatedId=${correlation.relatedId}`);
  if (correlation.jobIds?.length) identity.push(`jobs=${correlation.jobIds.join(",")}`);
  return `${parts.join("; ")} [${identity.join(", ")}]`;
}

/**
 * Wait, bounded, for the background process of a triggered job to reach an
 * expected observable state (#1693).
 *
 * Only `queued` and the terminal states can be waited for; the transient states
 * between them are refused (`WAITABLE_STATES`), because a poll which answers
 * `running` cannot tell whether the process was ever in `retrying`.
 *
 * The wait is the composition of two native retrying assertions, which is what
 * makes the two failure classes distinguishable:
 *
 *  1. *resolve* — the process row of THIS job must appear. The step that
 *     triggered the job captured the pre-existing process ids; everything new
 *     under (processType, relatedId) belongs to the job. Zero new rows past the
 *     resolution deadline answers "the job produced no background process at
 *     all"; more than one answers "the correlation is ambiguous" — the waiter
 *     refuses to guess which process a Then would be asserting on.
 *  2. *settle* — the row is polled by id on `attributes.state`. A terminal
 *     expectation is matched exactly, so a failed job never satisfies
 *     "completed". "reaches queued" is monotonic: any other state of the
 *     vocabulary means the process was queued and has moved on, which is what
 *     keeps the deterministic scenario from racing a fast worker. A terminal
 *     state which is not the expected one throws inside the poll callback,
 *     which stops `expect.poll` immediately: a failed job is reported as failed
 *     without burning the remaining deadline. A process which stays pending is
 *     tolerated until the deadline, which is the bounded way of surviving a
 *     slow worker, and the failure reports the last observed state.
 *
 * Sleeps, unbounded retries and a general polling framework are deliberately
 * absent: each phase is one `expect.poll` with a deadline, and all reads are
 * observable API answers addressed by the job's own id.
 */
export async function expectBackgroundProcessState(
  world: E2EWorld,
  processType: ProcessType,
  relatedId: string,
  expected: OperationState,
  options: WaitOptions = {},
): Promise<BackgroundProcessRecord> {
  const {
    timeout = TIMEOUT_MS,
    interval = INTERVAL_MS,
    resolutionTimeout = RESOLUTION_TIMEOUT_MS,
    knownJobIds = [],
  } = options;
  if (!isWaitableState(expected))
    throw new Error(
      `the waiter cannot wait for "${expected}" — it observes ${WAITABLE_STATES.join(", ")}. ` +
        "The transient states share the progression between queued and its end, so no later " +
        "observation proves the process was ever in the asked one",
    );
  const known = new Set(knownJobIds.map(String));
  const correlation: AsyncCorrelation = { processType, relatedId };

  // Phase 1 — the process row must appear (missing vs. pending).
  let processId = "";
  try {
    await expect
      .poll(
        async () => {
          let rows: BackgroundProcessRecord[];
          try {
            rows = await listBackgroundProcesses(world, processType, relatedId);
          } catch (readError) {
            // A refused read is not a decided outcome: expect.poll stops on a
            // callback throw, so the refusal must be swallowed here for the
            // poll to keep its bounded tolerance — one failed read among many
            // is exactly what a bounded wait exists to survive. It stays
            // recorded on the world and visible to the final diagnosis.
            if (readError instanceof RecordedResponse) return 0;
            throw readError;
          }
          const fresh = rows.filter((row) => !known.has(row.id));
          if (fresh.length > 1)
            // Throwing stops the poll: an ambiguous correlation can never settle.
            throw new Error(
              `${fresh.length} new background processes match (${fresh.map((row) => row.id).join(", ")}) — ` +
                "the scenario must trigger one job at a time",
            );
          correlation.jobIds = fresh.map((row) => row.id);
          return fresh.length;
        },
        {
          timeout: resolutionTimeout,
          intervals: [interval],
          message: `the ${processType} job never produced a background process for ${relatedId}`,
        },
      )
      .toBe(1);
    processId = String(correlation.jobIds?.[0]);
  } catch (error) {
    throw new Error(asyncFailureMessage(correlation, String(error)), { cause: error });
  }

  // Phase 2 — the observable state must reach the expectation: exactly for a
  // terminal expectation, at-least for `queued`; fail fast on a different
  // terminal state; tolerate bounded absence of progress.
  let last: BackgroundProcessRecord | undefined;
  try {
    await expect
      .poll(
        async () => {
          let record: BackgroundProcessRecord | undefined;
          try {
            record = await fetchBackgroundProcess(world, processId);
          } catch (readError) {
            // Like phase 1: a refused read must not stop the poll — it is not a
            // decided outcome, and the bounded wait exists to survive exactly
            // this. The refusal is recorded on the world and reaches the final
            // diagnosis; only a decided mismatch may throw.
            if (readError instanceof RecordedResponse) return false;
            throw readError;
          }
          if (!record) return false;
          last = record;
          correlation.lastObservation = describeObservation(record);
          if (record.state === expected) return true;
          if (!isTerminalState(expected)) return record.state !== "queued";
          if (isTerminalState(record.state))
            // A terminal mismatch throws: expect.poll stops on a callback throw,
            // so a failed job is reported as failed without waiting the deadline.
            throw new Error(
              `the ${processType} background process terminated as "${record.state}" while "${expected}" was expected` +
                (record.errorSummary ? `: ${record.errorSummary}` : ""),
            );
          return false;
        },
        {
          timeout,
          intervals: [interval],
          message: `the ${processType} background process never reached "${expected}"`,
        },
      )
      .toBe(true);
  } catch (error) {
    const observations: PollObservation[] = [];
    if (error instanceof RecordedResponse)
      observations.push({ method: "GET", url: error.response.url, status: error.response.status });
    let detail = String(error);
    // A deadline which ran out while the API kept refusing the reads must say
    // so (#1693 review, P3): a bare "Timed out" would describe the timeout as
    // the problem while the actual wire answers stay invisible. The reads of
    // the final poll window — one cadence beyond the deadline, so a bounded
    // sample — are replayed when every one of them was refused; a read which
    // answered in that window means the API was reachable and the plain
    // last-observation report is the honest one.
    if (!/RecordedResponse/.test(detail)) {
      try {
        const records = await Promise.allSettled(
          [
            listBackgroundProcesses(world, processType, relatedId),
            ...(processId ? [fetchBackgroundProcess(world, processId)] : []),
          ].map((read) => read.catch((readError) => readError)),
        );
        const rejected = records
          .filter((settled) => settled.status === "fulfilled")
          .map((settled) => settled.value)
          .filter(
            (value): value is RecordedResponse =>
              value instanceof RecordedResponse && Date.now() - value.response._timestamp <= interval * 2,
          );
        if (rejected.length > 0 && rejected.length === records.length) {
          for (const rejection of rejected)
            observations.push({ method: "GET", url: rejection.response.url, status: rejection.response.status });
          detail += ` — every read of the final poll window was refused:\n${pollObservations(observations)}`;
        }
      } catch {
        /* the plain report stands when the probe itself cannot run */
      }
    }
    throw new Error(asyncFailureMessage(correlation, detail), { cause: error });
  }
  return last as BackgroundProcessRecord;
}

/**
 * Independently verify the business outcome of a completed job (#1693): the
 * process answering `completed` is the *claim*; the job record answering a
 * `doneAt` timestamp is a read-back of a different row than the process — the
 * newest job of the service, which is the one the scenario queued because the
 * When step took back every unfinished job of the service first. Bounded by the
 * same rule as the waiter — `expect.poll`, deadline, no sleep.
 */
export async function expectJobRecordCompleted(
  world: E2EWorld,
  processType: ProcessType,
  relatedId: string,
  options: Pick<WaitOptions, "timeout" | "interval"> = {},
): Promise<void> {
  // The stamp lands with the completed status in the same worker write, so this
  // observes an answer already made — its budget is the server-answer one, not
  // a second job deadline.
  const { timeout = RESOLUTION_TIMEOUT_MS, interval = INTERVAL_MS } = options;
  try {
    await expect
      .poll(
        async () => {
          const [newest] = await listJobsForService(world, processType, relatedId);
          return newest !== undefined && newest.doneAt !== undefined && newest.doneAt !== null;
        },
        {
          timeout,
          intervals: [interval],
          message: `the ${processType} job of ${relatedId} never answered a doneAt timestamp`,
        },
      )
      .toBe(true);
  } catch (error) {
    throw new Error(asyncFailureMessage({ processType, relatedId }, String(error)), { cause: error });
  }
}

/**
 * The uuid of the record a job acts on, resolved through the API by its exact
 * title (`filter[title]`, pinned green by `list_webmapservices.feature`). The
 * API answers the id — no fixture constant travels into a step.
 */
export async function resolveResourceId(
  world: E2EWorld,
  processType: ProcessType,
  title: string,
): Promise<string> {
  const records = await collection<{ id: string }>(world, triggerFor(processType).resourceCollection, {
    "filter[title]": title,
  });
  if (records.length !== 1)
    throw new Error(
      `the ${triggerFor(processType).resourceType} collection answers ${records.length} records titled "${title}" — the step needs exactly one`,
    );
  return records[0].id;
}

/**
 * Queue one job of a process type for the record titled `title` (the When of
 * #1693). The sequence is the one the pinned trigger contract requires:
 *
 *  1. resolve the record's uuid through the API;
 *  2. take back update jobs which a previous scenario left unfinished — the
 *     backend keeps at most one unfinished job per service, so an leftover
 *     row would answer 400 and make the suite non-rerunnable;
 *  3. capture the process ids which exist *before* the POST: the waiter of the
 *     matching Then waits on nothing but the rows which are new after it, which
 *     is how "job missing" stays distinguishable from "job pending" and a stale
 *     process of a previous run can never be asserted on;
 *  4. POST the pinned document and require the 201 it must answer.
 */
export async function queueJob(
  world: E2EWorld,
  processType: ProcessType,
  title: string,
): Promise<{ relatedId: string; knownJobIds: string[] }> {
  const trigger = triggerFor(processType);
  const relatedId = await resolveResourceId(world, processType, title);

  // Read the session's CSRF pair *before* the sweep and require it up front
  // (#1910, #1693 review P1): the DELETEs below are writes of the
  // session-authenticated request context exactly like the POST, so a context
  // without a csrftoken cookie fails before any row is deleted — deleting
  // without a token can only yield a 403 per row, and failing only at the POST
  // would leave the record with its unfinished jobs deleted but no new one
  // queued (half-applied cleanup). The token has to be the one in the jar this
  // request context sends along — the browser context's jar is a different one.
  // No `Origin` header is sent: the middleware only compares an origin which is
  // present, and `write-path-csrf.spec.ts` pins both sides of that contract.
  const csrf = (await world.request.cookies(trigger.jobCollection)).find(
    (cookie) => cookie.name === "csrftoken",
  );
  if (!csrf)
    throw new Error(
      `the request context carries no csrftoken cookie for ${trigger.jobCollection} — ` +
        "the scenario must authenticate through the API before queueing a job",
    );
  const writeHeaders = {
    ...JSONAPI_HEADERS,
    "Content-Type": "application/vnd.api+json",
    "X-CSRFToken": csrf.value,
  };

  // The backend keeps at most one unfinished job per service, so a row a
  // previous scenario left behind would answer 400; take exactly those back —
  // jobs of other services are none of this scenario's business. The row count
  // is bounded so a scenario can never sweep unbounded rows of a shared stack.
  const stale = (await listJobsForService(world, processType, relatedId)).filter(
    (record) => record.doneAt === undefined || record.doneAt === null,
  );
  if (stale.length > MAX_STALE_JOBS)
    throw new Error(
      `the ${processType} jobs of "${title}" number ${stale.length} unfinished — ` +
        `more than the sweep of ${MAX_STALE_JOBS} can take back; the stack needs its seed re-run`,
    );
  for (const job of stale) {
    const deleted = await world.request.delete(`${trigger.jobCollection}/${job.id}`, {
      headers: writeHeaders,
    });
    if (!deleted.ok() && deleted.status() !== 404)
      throw new Error(`the leftover ${processType} job ${job.id} could not be taken back: ${await apiError(deleted)}`);
  }

  const knownJobIds = (await listBackgroundProcesses(world, processType, relatedId)).map((record) => record.id);
  const response = await world.request.post(trigger.jobCollection, {
    data: trigger.trigger(relatedId),
    headers: writeHeaders,
  });
  // The trigger is an action of the scenario, so it belongs to the response log
  // even though the page's network never saw it (world.recordAction).
  world.recordAction("POST", trigger.jobCollection, response.status());
  if (response.status() !== 201)
    throw new Error(`queueing the ${processType} job for "${title}" answered ${await apiError(response)}, expected 201`);
  return { relatedId, knownJobIds };
}
