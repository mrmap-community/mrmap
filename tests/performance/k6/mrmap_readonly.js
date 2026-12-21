/**
 * Read-only registry journeys of a MrMap test deployment (issue #1881).
 *
 * Native k6 scenarios on stock executors - no extension, no custom
 * statistics:
 *
 * * `smoke`  - one VU, one iteration over every planned read: the "is the
 *              stack answering at all" probe (per-vu-iterations).
 * * `fixed`  - 20 VUs x N iterations, one authenticated read each, every
 *              VU carrying its own seeded identity (20 distinct seeded
 *              non-superuser roles): a verifiable request count, the
 *              k6 shape of the old `--requests N --concurrency C` runs
 *              (per-vu-iterations).
 * * `load`   - 20 VUs hammering the reads for a duration (constant-vus),
 *              authenticated round robin over the same identities.
 *
 * The run only reads. It fails closed before the first request if the
 * target is not an explicitly marked test deployment (lib/target.js), if a
 * planned endpoint is not up (setup preflight), or if the identities the
 * scenario demands are not seeded (lib/auth.js). Login and ticket costs
 * are tagged `purpose:login|ticket` and reported apart from the journey.
 *
 * Results stay native: the stdout summary plus `--summary-export`'s JSON,
 * with a system-tag allowlist so no URL (and no credential) is ever a tag.
 *
 * Run it through tests/performance/README.md - the README owns the exact
 * commands, this header owns the meaning.
 */

import { sleep } from 'k6';
import { buildPlan, preflightJourney, requestJourney } from './lib/journeys.js';
import { configuredIdentities, loginAll } from './lib/auth.js';

// ---- the knobs of a run (all optional, all documented in the README) ----
const SCENARIO = __ENV.MRMAP_SCENARIO || 'all';
const JOURNEY_SPEC = __ENV.MRMAP_JOURNEY_SPEC || 'keywords:1,wms:1,wfs:1,layers:1,harvesting-jobs:1';
const FIXED_VUS = Number(__ENV.MRMAP_FIXED_VUS || 20);
const FIXED_ITERATIONS = Number(__ENV.MRMAP_FIXED_ITERATIONS || 15);
const LOAD_VUS = Number(__ENV.MRMAP_LOAD_VUS || 20);
const LOAD_DURATION = __ENV.MRMAP_LOAD_DURATION || '5m';

const PLAN = buildPlan(JOURNEY_SPEC, undefined);

const scenarios = {};
const thresholds = {
  // every native check passes or the run is red ...
  checks: ['rate==1.0'],
  // ... no request may fail ...
  'http_req_failed': ['rate==0'],
  // ... no journey may be refused ...
  'mrmap_journey_failures': ['count==0'],
  // ... and an empty run is never green: these registered counters are
  // evaluated against zero samples, they do not vacuously pass.
  'http_reqs': ['count>=1'],
  'mrmap_journey_requests': ['count>=1'],
};

const wanted = (name) => SCENARIO === 'all' || SCENARIO === name;
const needsIdentities = wanted('fixed') || wanted('load');
let fixedExpected = 0;

if (wanted('smoke')) {
  scenarios.smoke = {
    executor: 'per-vu-iterations',
    vus: 1,
    iterations: 1,
    exec: 'smokeRound',
  };
  thresholds['iterations{scenario:smoke}'] = ['count>=1'];
}
if (wanted('fixed')) {
  scenarios.fixed = {
    executor: 'per-vu-iterations',
    vus: FIXED_VUS,
    iterations: FIXED_ITERATIONS,
    exec: 'fixedRound',
  };
  fixedExpected = FIXED_VUS * FIXED_ITERATIONS;
  // the verifiable count: the scenario must answer exactly the requests
  // its executor was promised - k6 reports the iteration per scenario.
  thresholds['iterations{scenario:fixed}'] = [`count>=${FIXED_VUS * FIXED_ITERATIONS}`];
  thresholds['mrmap_journey_requests'] = [`count>=${fixedExpected}`];
}
if (wanted('load')) {
  scenarios.load = {
    executor: 'constant-vus',
    vus: LOAD_VUS,
    duration: LOAD_DURATION,
    exec: 'loadRound',
  };
  thresholds['iterations{scenario:load}'] = ['count>=1'];
}
for (const endpoint of PLAN) {
  const key = `mrmap_journey_requests{route:${endpoint.label}}`;
  if (!thresholds[key]) thresholds[key] = ['count>=1'];
}

export const options = {
  scenarios,
  thresholds,
  // the sanitized tag surface: no url, no name, no error string - a
  // credential must not be able to ride into a metric or a summary.
  systemTags: ['proto', 'status', 'scenario', 'group', 'check', 'method'],
  // no retries against a live stack: a refused run stays refused.
  insecureSkipTLSVerify: false,
};

/** Fail-closed preflight + the one login round of the run. */
export function setup() {
  for (const endpoint of PLAN) preflightJourney(endpoint);
  if (!needsIdentities) return { tokens: [] };
  // every concurrent VU reads as an identity of its own: `fixed` is the
  // scenario the issue promises 20 distinct seeded non-superuser identities
  // to, and `load` puts LOAD_VUS of them on the wire at once. Asking for one
  // token only would let a single credential masquerade as the whole width
  // of the run, which is the client the scenario does not measure.
  const required = Math.max(
    wanted('fixed') ? FIXED_VUS : 0,
    wanted('load') ? LOAD_VUS : 0
  );
  return loginAll(configuredIdentities(), required, SCENARIO === 'all' ? 'fixed+load' : SCENARIO);
}

export function smokeRound() {
  for (const endpoint of PLAN) {
    requestJourney(endpoint, { journey: 'smoke' });
  }
}

export function fixedRound(data) {
  // one identity per VU: VU i reads as identity i mod the seeded identities
  const token = data.tokens[(__VU - 1) % data.tokens.length];
  const endpoint = PLAN[(__VU - 1 + __ITER) % PLAN.length];
  requestJourney(endpoint, { journey: 'fixed', token });
}

export function loadRound(data) {
  const token = data.tokens[(__VU - 1) % data.tokens.length];
  const endpoint = PLAN[__ITER % PLAN.length];
  requestJourney(endpoint, { journey: 'load', token });
  // the old generator's threads were keep-alive-bound; a short think time
  // keeps the pressure steady without inventing a latency gate.
  sleep(0.05);
}
