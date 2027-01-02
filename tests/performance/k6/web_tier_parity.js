/**
 * Web-tier parity workload of a MrMap test deployment (issue #1881).
 *
 * This is the k6-native shape of the one phase whose numbers #1617
 * measured with scripts/http_process_bench ("api-load-ws"): the same
 * weighted unauthenticated list reads, the same cheap unrouted peer
 * probing through the phase, and long-lived *authenticated* websockets
 * held across it - each of the three a native scenario, so k6's executors
 * and thresholds own the scheduling and the judgement. Parity with the
 * baseline is claimed by comparing summaries, not by a custom engine.
 *
 * Scenarios, started together as one phase:
 *
 * * `weighted`   - the old `PATH*WEIGHT` round robin (default
 *                  keywords*3,wms*2,harvesting-jobs*1) over keep-alive
 *                  VUs, the request count verifiable via the executor
 *                  (per-vu-iterations, `--requests`/`--concurrency` of
 *                  the legacy generator translated to VUs x
 *                  `ceil(requests / VUs)` whole rounds).
 * * `peer`       - #1032's neighbour probe: one VU asking the unrouted
 *                  `/__cheap_peer__` every `MRMAP_PEER_INTERVAL` seconds
 *                  for the phase (constant-vus): a request that does no
 *                  work must stay a fast 404 next to the load.
 * * `websockets` - `MRMAP_WS_COUNT` sockets on `/ws/default/`, each
 *                  authenticated with a fresh single-use ticket (#1472)
 *                  minted from one of the run's knox tokens, opened with
 *                  the Origin header a browser would send and held for
 *                  `MRMAP_WS_HOLD`, pinged, then closed - the RFC 6455
 *                  client is k6/ws, not a re-implementation.
 *
 * Credential rules (lib/auth.js): knox travels in headers only, the
 * socket URL carries the 10-second ticket, the system-tag allowlist keeps
 * URLs and error strings out of the metrics, and the logins are paced for
 * the 30/min throttle of #1450. `?token=` exists
 * only as `MRMAP_WS_AUTH=token` for a development stack - a production
 * test deployment refuses it (notify/auth.py).
 */

import ws from 'k6/ws';
import { check, sleep } from 'k6';
import { buildPlan, preflightJourney, requestJourney, ENDPOINTS } from './lib/journeys.js';
import {
  configuredIdentities,
  loginAll,
  mintWsTicket,
  wsSocketUrl,
  wsLegacySocketUrl,
} from './lib/auth.js';
import { WS_ORIGIN } from './lib/target.js';

// ---- the knobs of the phase (README owns the commands) ----
const PARITY_PLAN = __ENV.MRMAP_PARITY_PLAN || 'keywords:3,wms:2,harvesting-jobs:1';
const PARITY_VUS = Number(__ENV.MRMAP_PARITY_VUS || 16);
// the "api-load-ws" phase of http-process-profiles.rst runs
// --requests 1500 --concurrency 16; the executor rounds that up to whole
// rounds (16 x ceil(1500/16) = 1504), which the iterations threshold judges
const PARITY_REQUESTS = Number(__ENV.MRMAP_PARITY_REQUESTS || 1500);
const PARITY_ITERATIONS = Math.ceil(PARITY_REQUESTS / PARITY_VUS);
const PEER_ENDPOINT = __ENV.MRMAP_PEER_ENDPOINT || 'peer';
const PEER_INTERVAL = Number(__ENV.MRMAP_PEER_INTERVAL || 0.25);
const PEER_DURATION = __ENV.MRMAP_PEER_DURATION || '5m';
const WS_COUNT = Number(__ENV.MRMAP_WS_COUNT || 25);
const WS_HOLD = __ENV.MRMAP_WS_HOLD || '80s';
const WS_PING_EVERY = Number(__ENV.MRMAP_WS_PING_EVERY || 5);
const WS_AUTH = __ENV.MRMAP_WS_AUTH || 'ticket';

const PLAN = buildPlan(PARITY_PLAN, undefined);
if (!(PEER_ENDPOINT in ENDPOINTS) || !ENDPOINTS[PEER_ENDPOINT].unrouted) {
  throw new Error(`MRMAP_PEER_ENDPOINT "${PEER_ENDPOINT}" is not an unrouted peer label`);
}
if (WS_AUTH !== 'ticket' && WS_AUTH !== 'token') {
  throw new Error(`MRMAP_WS_AUTH "${WS_AUTH}" is neither "ticket" nor "token"`);
}
const HOLD_SECONDS = parseDuration(WS_HOLD);
const PEER_SECONDS = parseDuration(PEER_DURATION);

function parseDuration(value) {
  const match = /^(\d+(?:\.\d+)?)(s|m|h)?$/.exec(String(value));
  if (!match) throw new Error(`"${value}" is not a duration like 80s or 5m`);
  const seconds = Number(match[1]) * { s: 1, m: 60, h: 3600 }[match[2] || 's'];
  return seconds;
}

export const options = {
  scenarios: {
    weighted: {
      executor: 'per-vu-iterations',
      vus: PARITY_VUS,
      iterations: PARITY_ITERATIONS,
      exec: 'weightedRound',
    },
    peer: {
      executor: 'constant-vus',
      vus: 1,
      duration: PEER_DURATION,
      exec: 'peerRound',
    },
    websockets: {
      executor: 'per-vu-iterations',
      vus: WS_COUNT,
      iterations: 1,
      exec: 'websocketsRound',
    },
  },
  thresholds: {
    // every native check passes ...
    'checks': ['rate==1.0'],
    // ... no HTTP request of the phase fails (the peer's 404 is a check,
    // not a failure: k6 counts it as a success for http_req_failed) ...
    'http_req_failed': ['rate==0'],
    // ... no journey is refused ...
    'mrmap_journey_failures': ['count==0'],
    // ... the verifiable plan count ran ...
    'iterations{scenario:weighted}': [`count>=${PARITY_VUS * PARITY_ITERATIONS}`],
    // ... every weighted route was hit ...
    ...Object.fromEntries(
      [...new Set(PLAN.map((e) => e.label))].map((label) => [
        `mrmap_journey_requests{route:${label}}`,
        ['count>=1'],
      ])
    ),
    // ... the peer probed through the phase ...
    'iterations{scenario:peer}': ['count>=1'],
    'mrmap_journey_requests{route:peer}': ['count>=1'],
    // ... and every promised socket completed its 101 handshake: k6
    // registers ws_sessions at import, so a run without sockets is red,
    // not vacuously green.
    'ws_sessions': [`count>=${WS_COUNT}`],
    'iterations{scenario:websockets}': [`count>=${WS_COUNT}`],
    // empty-run guards
    'http_reqs': ['count>=1'],
  },
  systemTags: ['proto', 'status', 'scenario', 'group', 'check', 'method'],
  insecureSkipTLSVerify: false,
};

/** Fail-closed before the phase: plan endpoints up, peer unrouted, tokens minted. */
export function setup() {
  for (const endpoint of PLAN) preflightJourney(endpoint);
  preflightJourney({ label: PEER_ENDPOINT, ...ENDPOINTS[PEER_ENDPOINT] });
  return loginAll(configuredIdentities(), 1, 'websockets');
}

export function weightedRound() {
  // the legacy plan was a shared round robin over the weighted sequence;
  // with per-vu executors the VU x iteration index walks the same cycle
  const endpoint = PLAN[(__VU - 1 + __ITER) % PLAN.length];
  requestJourney(endpoint, { journey: 'weighted' });
}

export function peerRound() {
  requestJourney({ label: PEER_ENDPOINT, ...ENDPOINTS[PEER_ENDPOINT] }, { journey: 'peer' });
  sleep(PEER_INTERVAL);
}

export function websocketsRound(data) {
  const token = data.tokens[(__VU - 1) % data.tokens.length];
  const url = WS_AUTH === 'ticket' ? wsSocketUrl(mintWsTicket(token)) : wsLegacySocketUrl(token);
  const res = ws.connect(
    url,
    {
      tags: { route: 'ws', journey: 'websockets' },
      // the header every browser handshake carries and the one
      // AllowedHostsOriginValidator of asgi.py judges; without it the run
      // measures a request shape no browser makes
      headers: { Origin: WS_ORIGIN },
    },
    (socket) => {
      socket.on('message', () => {
        /* the server side may push background-process messages; reading
        them is the auto-pong reader the legacy prober had */
      });
      socket.setInterval(() => socket.ping(), WS_PING_EVERY * 1000);
      socket.ping();
      sleep(HOLD_SECONDS);
      socket.close();
    }
  );
  // k6 counts each session in ws_sessions; the named check pins the
  // handshake: an anonymous refusal (close 3000) or a dead socket shows up
  // in the summary and the checks threshold turns the run red.
  check(res, { 'websocket answered 101': (r) => r.status === 101 });
}
