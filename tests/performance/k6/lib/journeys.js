/**
 * The read-only journeys of the MrMap k6 workload (issue #1881).
 *
 * A journey is one authenticated or anonymous list read of the registry
 * API - the request shape #1617 measured: JSON:API list endpoints which
 * read through the queryset managers and answer without touching a
 * credential (reads stay open, #1444). Nothing here writes: no POST except
 * the credential endpoints of lib/auth.js, no OGC mutation, no
 * harvester trigger.
 *
 * The route label is the only per-endpoint tag: a stable low-cardinality
 * name, never the URL, so no query string and no credential can reach a
 * metric. The plan semantics are the ones of scripts/http_process_bench
 * ("PATH*WEIGHT" round robin) so the k6 parity run and the #1617 baseline
 * request the same sequence.
 */

import http from 'k6/http';
import { check, fail } from 'k6';
import { Counter } from 'k6/metrics';
import { httpUrl } from './target.js';

/** Counts journey requests per route label - the verifiable run shape. */
export const journeyRequests = new Counter('mrmap_journey_requests');
/** Counts deliberate refusals a scenario must not survive. */
export const journeyFailures = new Counter('mrmap_journey_failures');

/**
 * Every endpoint the workload may read, by short label. The paths are the
 * routes of `MrMap/urls.py` and `registry/urls.py`; `peer` is #1032's
 * neighbour probe: a path no router answers, which the web tier must serve
 * as a fast 404 while its neighbours work.
 */
export const ENDPOINTS = {
  keywords: { path: '/api/registry/keywords', accept: 'application/vnd.api+json' },
  wms: { path: '/api/registry/wms', accept: 'application/vnd.api+json' },
  wfs: { path: '/api/registry/wfs', accept: 'application/vnd.api+json' },
  layers: { path: '/api/registry/layers', accept: 'application/vnd.api+json' },
  'harvesting-jobs': {
    path: '/api/registry/harvesting/harvesting-jobs',
    accept: 'application/vnd.api+json',
  },
  peer: { path: '/__cheap_peer__', accept: '*/*', unrouted: true },
};

/**
 * Expands a weighted plan the way the legacy generator spelled it:
 * `keywords:3,wms:2,harvesting-jobs:1` becomes the round-robin sequence
 * the old `PATH*WEIGHT` plan produced.
 */
export function buildPlan(spec, defaultSpec) {
  const entries = (spec || defaultSpec)
    .split(',')
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
  const plan = [];
  for (const entry of entries) {
    const split = entry.lastIndexOf(':');
    const label = split < 0 ? entry : entry.slice(0, split);
    const weight = split < 0 ? 1 : Number(entry.slice(split + 1));
    const endpoint = ENDPOINTS[label];
    if (!endpoint) {
      fail(`unknown journey label "${label}" (known: ${Object.keys(ENDPOINTS).join(', ')})`);
    }
    if (!Number.isInteger(weight) || weight < 1) {
      fail(`weight for "${label}" is not a positive integer: "${entry}"`);
    }
    for (let i = 0; i < weight; i += 1) plan.push({ label, ...endpoint });
  }
  if (plan.length === 0) fail('the journey plan is empty');
  return plan;
}

/**
 * One journey request with its native checks. `authorized` adds the
 * knox header for the authenticated runs; the peer probe expects the
 * fast unrouted 404 instead of a list body.
 */
export function requestJourney(endpoint, options) {
  const opts = options || {};
  const headers = { accept: endpoint.accept };
  if (opts.token) headers.Authorization = `Token ${opts.token}`;
  const params = {
    headers,
    tags: { route: endpoint.label, journey: opts.journey || 'readonly' },
  };
  if (endpoint.unrouted) {
    // the neighbour probe's fast 404 IS the expected answer (#1032): it
    // must not register as a failed request, only its check judges it
    // (k6 v2 replaced expectedResponseCodes with status callbacks)
    params.responseCallback = http.expectedStatuses(404);
  }
  const res = http.get(httpUrl(endpoint.path), params);
  const expectations = endpoint.unrouted
    ? {
        'peer answered the unrouted 404': (r) => r.status === 404,
      }
    : {
        'journey answered 200': (r) => r.status === 200,
        'journey answered json': (r) => contentTypeOf(r).includes('json'),
        'journey answered a body': (r) => !!r.body && r.body.length > 0,
      };
  const passed = check(res, expectations);
  if (!opts.preflight) {
    // the setup preflight proves availability, it is not measured load -
    // it must not be able to mask an empty scenario run
    if (passed) {
      journeyRequests.add(1, { route: endpoint.label });
    } else {
      journeyFailures.add(1, { route: endpoint.label });
    }
  }
  return res;
}

function contentTypeOf(res) {
  const headers = res.headers || {};
  for (const key of Object.keys(headers)) {
    if (key.toLowerCase() === 'content-type') return String(headers[key]).toLowerCase();
  }
  return '';
}

/**
 * The fail-closed fixture preflight, run once in `setup()`: every planned
 * endpoint is asked anonymously before any load is generated. A stack
 * which is not up, not seeded, or not a MrMap test deployment dies here
 * with a named endpoint instead of producing empty numbers.
 */
export function preflightJourney(endpoint) {
  const res = requestJourney(endpoint, { journey: 'preflight', preflight: true });
  if (!endpoint.unrouted && res.status !== 200) {
    fail(
      `preflight: ${endpoint.path} answered ${res.status} - the stack is not ` +
        'up or the read-only fixtures are missing; refusing to generate load'
    );
  }
  if (endpoint.unrouted && res.status !== 404) {
    fail(`preflight: ${endpoint.path} answered ${res.status}, expected the unrouted 404`);
  }
}
