import { test, expect } from "../support/fixtures";
import { WMS_PK } from "../helpers/fixtures";
import type { E2EWorld } from "../support/world";
import {
  BACKGROUND_PROCESSES,
  JOB_TRIGGERS,
  backgroundProcessUrl,
  expectBackgroundProcessState,
  expectJobRecordCompleted,
  queueJob,
  type OperationState,
  type WaitOptions,
} from "../support/waiters";

// The waiter contract of #1693, isolated from the application and from any
// worker.
//
// The @worker scenario of `features/async-processing.feature` proves the real
// journey on a stack that runs `celery-worker`; what it cannot prove — because
// a healthy worker behaves — are the waiter's own failure semantics: that a
// terminal failure ends the wait immediately instead of after the deadline,
// that a missing process is distinguished from a pending one, that transient
// progress is tolerated within the deadline, that an ambiguous correlation is
// refused rather than guessed, and that every failure reports the last
// observed state plus the correlation. Those are the behaviours below, driven
// against a scripted API answer with small explicit deadlines — the same
// reason `step-contract.spec.ts` drives the step bodies themselves.
//
// The waiter reads the world through the request context and the action
// recording of the world, and nothing else — so the mock is exactly that.
// Nothing here boots a browser, needs the stack or waits on a queue; the waits
// are the waiter's own, bounded by the options.

// The routes the waiter addresses come from `support/waiters.ts` itself, never
// from a literal here: a mock keyed on its own copy of a route would pin the
// waiter against the spec instead of against the backend, which is exactly how
// a 404 route ships with green contract tests (#1693 review, P2).

const COLLECTION = BACKGROUND_PROCESSES;
const JOBS = JOB_TRIGGERS.update.jobCollection;

/** Small explicit deadlines: the contract is about behaviour, not patience. */
const FAST = { timeout: 1_000, interval: 40, resolutionTimeout: 400 };

const answer = (status: number, body: unknown) => ({
  status: () => status,
  ok: () => status >= 200 && status < 300,
  json: async () => body,
});

const resource = (id: string, attributes: Record<string, unknown>) => ({
  id,
  type: "BackgroundProcess",
  attributes,
});

/** A world whose API answers come from `handler`, with a per-endpoint call count. */
const worldWith = (
  handler: (url: string, call: number) => ReturnType<typeof answer>,
  seen?: string[],
): E2EWorld => {
  const counts = new Map<string, number>();
  return {
    request: {
      get: async (url: string) => {
        const decoded = decodeURIComponent(url);
        seen?.push(decoded);
        const endpoint = decoded.split("?")[0];
        const call = (counts.get(endpoint) ?? 0) + 1;
        counts.set(endpoint, call);
        return handler(decoded, call);
      },
    },
  } as unknown as E2EWorld;
};

/** A handler answering the process collection and one process detail by id. */
const processWorld = (
  rows: Array<ReturnType<typeof resource>>,
  states: Array<Record<string, unknown>>,
  seen?: string[],
) =>
  worldWith((url, call) => {
    if (url.startsWith(`${COLLECTION}?`)) return answer(200, { data: rows });
    if (url.startsWith(`${COLLECTION}/`)) {
      // the detail answer belongs to the process being polled — id echoed from
      // the url, so a waiter polling the wrong id can never be satisfied
      const id = url.slice(COLLECTION.length + 1).split("?")[0];
      return answer(200, { data: resource(id, states[Math.min(call - 1, states.length - 1)]) });
    }
    throw new Error(`unexpected GET ${url}`);
  }, seen);

const wait = (world: E2EWorld, expected: OperationState = "completed", options: WaitOptions = FAST) =>
  expectBackgroundProcessState(world, "update", WMS_PK, expected, options);

test.describe("the routes the waiter addresses (#1693 review, P1)", () => {
  test("are the routes the backend registers", () => {
    // The values mirror the backend's own routing: `notify/urls.py` registers the
    // collection as `background-processes` and `MrMap/urls.py` mounts that app at
    // `api/notify/`; `registry/urls.py` registers the update jobs under
    // `update/webmapservice-update-jobs` and the services under `wms`. Django
    // resolves urls exactly, so a drifted route answers 404 on a healthy stack —
    // and a mocked poll cannot notice, because the mock only ever sees the route
    // the waiter asks for. The pin is therefore on the string itself.
    expect(BACKGROUND_PROCESSES).toBe("/api/notify/background-processes");
    expect(backgroundProcessUrl("7")).toBe("/api/notify/background-processes/7");
    expect(JOB_TRIGGERS.update.jobCollection).toBe("/api/registry/update/webmapservice-update-jobs");
    expect(JOB_TRIGGERS.update.resourceCollection).toBe("/api/registry/wms");
  });
});

test.describe("the background process waiter (#1693)", () => {
  test("resolves the job by the pinned collection query and polls it by id", async () => {
    const seen: string[] = [];
    const world = processWorld([resource("7", { state: "queued" })], [{ state: "queued" }, { state: "completed" }], seen);
    const record = await wait(world);

    expect(record.state).toBe("completed");
    const collectionQuery = seen.find((url) => url.startsWith(`${COLLECTION}?`)) ?? "";
    // The regression this pins: the query is the notify filterset's, not an
    // invented one — the same shape the UI's activity card issues.
    expect(collectionQuery).toContain("filter[processType]=update");
    expect(collectionQuery).toContain(`filter[relatedId.in]=${WMS_PK}`);
    expect(collectionQuery).toContain("sort=-dateCreated");
    expect(seen.some((url) => url === `${COLLECTION}/7`)).toBe(true);
  });

  test("waits on the new row only — a pre-existing process is never the job", async () => {
    const seen: string[] = [];
    const world = processWorld(
      [resource("7", { state: "completed" }), resource("8", { state: "queued" })],
      [{ state: "completed" }],
      seen,
    );
    // Id 7 existed before the scenario queued its job; the waiter must resolve
    // to 8 and poll 8, never the stale finished row of a previous run.
    const record = await wait(world, "completed", { ...FAST, knownJobIds: ["7"] });
    expect(record.id).toBe("8");
    expect(seen.some((url) => url === `${COLLECTION}/7`)).toBe(false);
    expect(seen.some((url) => url === `${COLLECTION}/8`)).toBe(true);
  });

  test("a foreign terminal state ends the wait immediately, with its summary", async () => {
    const world = processWorld([resource("7", { state: "queued" })], [
      { state: "failed", errorSummary: "GetCapabilities was unreachable" },
    ]);
    const started = Date.now();
    const failure = await wait(world).catch((error: Error) => error);
    const elapsed = Date.now() - started;

    expect(String(failure)).toContain('terminated as "failed"');
    expect(String(failure)).toContain("GetCapabilities was unreachable");
    // the diagnostics contract: last observed state plus the full correlation
    expect(String(failure)).toContain('last observed: state "failed"');
    expect(String(failure)).toContain(`processType=update, relatedId=${WMS_PK}, jobs=7`);
    // fail-fast: the deadline exists to bound pending work, not decided work
    expect(elapsed).toBeLessThan(FAST.timeout / 2);
  });

  test("a process that never settles reports the last observation at the deadline", async () => {
    const world = processWorld([resource("7", { state: "queued" })], [
      { state: "running", progress: 40, phase: "updating layers" },
    ]);
    const started = Date.now();
    const failure = await wait(world).catch((error: Error) => error);
    const elapsed = Date.now() - started;

    expect(String(failure)).toContain('never reached "completed"');
    expect(String(failure)).toContain('last observed: state "running", progress 40, phase updating layers');
    expect(String(failure)).toContain("background process 7");
    // the wait really was bounded by the deadline it was given (the poll's own
    // cadence decides when past the deadline it reports, hence the tolerance)
    expect(elapsed).toBeGreaterThanOrEqual(FAST.timeout * 0.9);
    expect(elapsed).toBeLessThan(FAST.timeout * 3);
  });

  test("a missing process is reported as missing, bounded by its own deadline", async () => {
    const world = worldWith((url) => {
      if (url.startsWith(`${COLLECTION}?`)) return answer(200, { data: [] });
      throw new Error(`unexpected GET ${url}`);
    });
    const started = Date.now();
    const failure = await wait(world).catch((error: Error) => error);
    const elapsed = Date.now() - started;

    // distinct from "never settles": the job produced no process at all, and
    // no observation is claimed when none was ever made.
    expect(String(failure)).toContain("never produced a background process");
    expect(String(failure)).not.toContain("last observed");
    expect(String(failure)).toContain(`processType=update, relatedId=${WMS_PK}`);
    expect(elapsed).toBeGreaterThanOrEqual(FAST.resolutionTimeout * 0.9);
    expect(elapsed).toBeLessThan(FAST.timeout);
  });

  test("an ambiguous correlation is refused, not guessed", async () => {
    const world = processWorld(
      [resource("7", { state: "queued" }), resource("8", { state: "queued" })],
      [{ state: "completed" }],
    );
    const started = Date.now();
    const failure = await wait(world).catch((error: Error) => error);

    expect(String(failure)).toContain("2 new background processes match (7, 8)");
    expect(String(failure)).toContain("one job at a time");
    expect(Date.now() - started).toBeLessThan(FAST.timeout / 2);
  });

  test("transient progress states are tolerated until the process settles", async () => {
    const world = processWorld([resource("7", { state: "queued" })], [
      { state: "queued" },
      { state: "running_indeterminate" },
      { state: "retrying", retryCount: 1 },
      { state: "running", progress: 90 },
      { state: "completed" },
    ]);
    const record = await wait(world);
    expect(record.state).toBe("completed");
  });

  test("the job record read-back demands the completion stamp", async () => {
    const open = worldWith((url) => {
      if (url.startsWith(`${JOBS}?`)) return answer(200, { data: [{ id: "3", attributes: { doneAt: null } }] });
      throw new Error(`unexpected GET ${url}`);
    });
    const failure = await expectJobRecordCompleted(open, "update", WMS_PK, FAST).catch((error: Error) => error);
    expect(String(failure)).toContain("never answered a doneAt timestamp");
    expect(String(failure)).toContain(`relatedId=${WMS_PK}`);

    const done = worldWith((url) => {
      if (url.startsWith(`${JOBS}?`)) return answer(200, { data: [{ id: "3", attributes: { doneAt: "2026-12-18T10:00:00Z" } }] });
      throw new Error(`unexpected GET ${url}`);
    });
    await expectJobRecordCompleted(done, "update", WMS_PK, FAST);
  });

  test("a process observed past a transient state did reach it", async () => {
    // "reaches queued" must not race a fast worker: a row which already
    // answers `completed` has passed queued. The terminal expectation itself
    // stays exact — that asymmetry is the whole of the "reaches" semantics.
    const world = processWorld([resource("7", { state: "completed" })], [{ state: "completed" }]);
    const record = await expectBackgroundProcessState(world, "update", WMS_PK, "queued", FAST);
    expect(record.state).toBe("completed");

    // and the other direction stays strict: a completed process never
    // satisfies a `failed` expectation
    const same = processWorld([resource("7", { state: "completed" })], [{ state: "completed" }]);
    const failure = await expectBackgroundProcessState(same, "update", WMS_PK, "failed", FAST).catch((e: Error) => e);
    expect(String(failure)).toContain('terminated as "completed"');
  });

  test("a wait for a transient state is refused before any request", async () => {
    // #1693 review, P3: a poll answering `running` cannot prove the process was
    // ever in `retrying`, so the waiter refuses the transient middle states
    // outright instead of approximating them — and refuses without touching the
    // API, because no answer could settle the question.
    for (const state of ["running", "running_indeterminate", "retrying", "action_required"] as const) {
      const world = worldWith((url) => {
        throw new Error(`the refused wait must not read ${url}`);
      });
      const failure = await wait(world, state).catch((error: Error) => error);
      expect(String(failure)).toContain(`cannot wait for "${state}"`);
      expect(String(failure)).toContain("queued, completed, failed, aborted");
    }
  });
});

test.describe("queueing a job (#1693)", () => {
  /** A world whose request context scripts the whole queueing sequence. */
  const queueWorld = (postStatus: number, csrfToken?: string) => {
    const calls: Array<{ method: string; url: string; headers?: Record<string, string> }> = [];
    const actions: Array<{ method: string; url: string; status: number }> = [];
    const world = {
      recordAction: (method: string, url: string, status: number) => actions.push({ method, url, status }),
      request: {
        get: async (url: string) => {
          const decoded = decodeURIComponent(url);
          calls.push({ method: "GET", url: decoded });
          if (decoded.startsWith("/api/registry/wms?"))
            return answer(200, { data: [{ id: WMS_PK, type: "WebMapService" }] });
          if (decoded.startsWith(`${JOBS}?`)) return answer(200, { data: [{ id: "3", attributes: { doneAt: null } }] });
          if (decoded.startsWith(`${COLLECTION}?`))
            return answer(200, { data: [resource("9", { state: "completed" })] });
          throw new Error(`unexpected GET ${url}`);
        },
        delete: async (url: string) => {
          calls.push({ method: "DELETE", url });
          return answer(204, {});
        },
        post: async (url: string, options?: { headers?: Record<string, string> }) => {
          calls.push({ method: "POST", url, headers: options?.headers });
          return answer(postStatus, { errors: [{ detail: "only one unfinished update per service" }] });
        },
        cookies: async () => (csrfToken ? [{ name: "csrftoken", value: csrfToken }] : []),
      },
    };
    return { world: world as unknown as E2EWorld, calls, actions };
  };

  test("resolves by title, takes back unfinished jobs, requires 201", async () => {
    const { world, calls, actions } = queueWorld(201, "token-1");
    const queued = await queueJob(world, "update", "WMS1");

    expect(queued).toEqual({ relatedId: WMS_PK, knownJobIds: ["9"] });
    // title through the pinned exact-title filter, never a fixture constant
    expect(calls.some((c) => c.method === "GET" && c.url.includes("filter[title]=WMS1"))).toBe(true);
    // the leftover unfinished job of the service is taken back before the POST
    expect(calls.some((c) => c.method === "DELETE" && c.url === `${JOBS}/3`)).toBe(true);
    // the scenario's own action is visible to a Then through the response log
    expect(actions).toEqual([{ method: "POST", url: JOBS, status: 201 }]);
    const post = calls.find((c) => c.method === "POST");
    // the CSRF token comes from the request context's own jar; no Origin is
    // sent, so the middleware checks the token alone (the pinned #1910 contract)
    expect(post?.headers?.["X-CSRFToken"]).toBe("token-1");
    expect(post?.headers?.Origin).toBeUndefined();
  });

  test("a refused queueing is reported with the answer and expected 201", async () => {
    const { world, actions } = queueWorld(400, "token-1");
    const failure = await queueJob(world, "update", "WMS1").catch((error: Error) => error);
    expect(String(failure)).toContain("only one unfinished update per service");
    expect(String(failure)).toContain("expected 201");
    // the refusal is recorded too — a Then asserting the answer sees the truth
    expect(actions).toEqual([{ method: "POST", url: JOBS, status: 400 }]);
  });

  test("queueing without a session names the missing Given", async () => {
    const { world } = queueWorld(201, undefined);
    const failure = await queueJob(world, "update", "WMS1").catch((error: Error) => error);
    expect(String(failure)).toContain("no csrftoken cookie");
  });
});
