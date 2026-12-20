/**
 * Identity and credential helpers for the MrMap k6 workload (issue #1881).
 *
 * The credential flow is the one the backend documents:
 *
 * * `POST /api/auth/login` with HTTP Basic answers a knox token
 *   (`accounts/views/auth.py`, the machine-client login of #835).
 * * `POST /api/notify/websocket-ticket` with that token answers a
 *   single-use, 10-second ticket (`notify/views.py`, #1472) which opens
 *   `/ws/default/?ticket=`. The deprecated `?token=` branch is refused by
 *   a production stack, so the ticket is the default and `?token=` only
 *   exists as the documented development fallback (`MRMAP_WS_AUTH=token`).
 *
 * Two live constraints of #1450 shape the helpers, one per design decision:
 *
 * * the login endpoints answer at most 30 attempts a minute per client
 *   (`accounts/throttling.py`), so a run which logs in N identities paces
 *   its logins by `MRMAP_LOGIN_SPACING` seconds;
 * * `REST_KNOX["TOKEN_LIMIT_PER_USER"]` is 5 (`MrMap/settings.py`): at that
 *   many unexpired tokens for one user knox's login endpoint answers its own
 *   403 and issues nothing - it refuses, it does not evict. Exactly one
 *   token is therefore minted per identity, in the single global `setup()`,
 *   and is then shared by every scenario of the run; a login per VU would
 *   spend both budgets for no measured benefit.
 *
 * A token is a secret: it travels in headers only, never in a URL, and it
 * is never a tag value, so no metric, summary or error string can echo it.
 */

import http from 'k6/http';
import { check, fail, sleep } from 'k6';
import { b64encode } from 'k6/encoding';
import { BASE_URL, WS_BASE_URL, httpUrl } from './target.js';

const JSON_HEADERS = { 'content-type': 'application/json', accept: 'application/json' };

/** Seconds between logins: 20 identities inside the 30/min login throttle. */
export const LOGIN_SPACING = Number(__ENV.MRMAP_LOGIN_SPACING || 2.1) * 1000;

/** k6 only allows `open()` in the init stage, so the seed is read once here. */
const FILE_IDENTITIES = __ENV.MRMAP_IDENTITIES_FILE
  ? JSON.parse(open(__ENV.MRMAP_IDENTITIES_FILE))
  : [];

/** The identities a run may authenticate with, from the environment. */
export function configuredIdentities() {
  const inline = (__ENV.MRMAP_IDENTITIES || '')
    .split(',')
    .map((pair) => pair.trim())
    .filter((pair) => pair.length > 0);
  const entries = [...inline];
  for (const identity of FILE_IDENTITIES) {
    entries.push(`${identity.username}:${identity.password}`);
  }
  return entries.map((pair) => {
    const split = pair.indexOf(':');
    if (split < 1) {
      fail(`identity "${pair}" is not a username:password pair`);
    }
    return { username: pair.slice(0, split), password: pair.slice(split + 1) };
  });
}

/**
 * Mints the knox token of one identity. `purpose:login` keeps the request
 * out of the journey numbers: the login and setup cost of a run is
 * reported apart from its measured requests.
 */
export function login(identity) {
  const basic = `${identity.username}:${identity.password}`;
  const res = http.post(httpUrl('/api/auth/login'), '{}', {
    headers: { ...JSON_HEADERS, Authorization: `Basic ${b64encode(basic)}` },
    tags: { purpose: 'login' },
  });
  if (
    !check(res, {
      'login answered 200': (r) => r.status === 200,
      'login answered a token': (r) => !!tokenOf(r),
    })
  ) {
    // the credential is never named: a refusal says which username failed
    fail(`login refused for identity "${identity.username}" (status ${res.status})`);
  }
  return tokenOf(res);
}

function tokenOf(res) {
  try {
    return res.json('token');
  } catch (e) {
    return undefined;
  }
}

/**
 * Logs in every identity once, paced against the login throttle, and
 * returns their tokens - the `data` every scenario receives.
 */
export function loginAll(identities, requiredCount, scenarioName) {
  if (identities.length < requiredCount) {
    fail(
      `scenario "${scenarioName}" needs ${requiredCount} distinct seeded ` +
        `non-superuser identities but the deployment offers ${identities.length} ` +
        '(MRMAP_IDENTITIES / MRMAP_IDENTITIES_FILE). The mixed read-role seed ' +
        'of the performance stack is issue #1694; until it lands the stack ' +
        'operator supplies the identities. Run --scenario smoke for an ' +
        'unauthenticated run which needs none.'
    );
  }
  const tokens = [];
  identities.forEach((identity, index) => {
    if (index > 0) sleep(LOGIN_SPACING / 1000);
    tokens.push(login(identity));
  });
  return { tokens };
}

/**
 * Mints one websocket ticket with a knox token (#1472). Like the login it
 * is a `purpose:ticket` request: it authenticates the socket, it is not
 * part of the measured journey.
 */
export function mintWsTicket(token) {
  const res = http.post(httpUrl('/api/notify/websocket-ticket'), '', {
    headers: { ...JSON_HEADERS, Authorization: `Token ${token}` },
    tags: { purpose: 'ticket' },
  });
  if (
    !check(res, {
      'ticket answered 200': (r) => r.status === 200,
      'ticket answered a ticket': (r) => !!ticketOf(r),
    })
  ) {
    fail(`websocket ticket refused (status ${res.status})`);
  }
  return ticketOf(res);
}

function ticketOf(res) {
  try {
    return res.json('ticket');
  } catch (e) {
    return undefined;
  }
}

/** The `/ws/default/` URL of a ticket - never of a token, see the header. */
export function wsSocketUrl(ticket) {
  return `${WS_BASE_URL}/ws/default/?ticket=${ticket}`;
}

/** The development-only legacy handshake (`MRMAP_WS_AUTH=token`), #1472. */
export function wsLegacySocketUrl(token) {
  return `${WS_BASE_URL}/ws/default/?token=${token}`;
}
