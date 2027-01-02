/**
 * The target contract of every MrMap performance run (issue #1881).
 *
 * A load run hammers a live stack, so it is refused unless the operator
 * says twice what they mean: an explicit test-deployment marker AND a
 * loopback/private address. The marker is the variable the CI job of the
 * test deployment sets and a laptop export does not; an unmarked target
 * fails at the first line of the init context, before k6 opens a socket.
 *
 * The URLs of a run never carry a credential: knox travels in the
 * Authorization header and the websocket opens with the one-time ticket of
 * #1472, never `?token=` - which a production stack refuses anyway
 * (notify/auth.py) and which k6 would otherwise write into every tag and
 * error string built from the URL.
 *
 * The socket handshake carries the Origin of the page a browser would have
 * opened it from. The ASGI application wraps every socket in channels'
 * AllowedHostsOriginValidator (MrMap/asgi.py), which compares that header
 * against ALLOWED_HOSTS and denies a foreign one, so a workload that never
 * sends it measures a request shape no browser ever makes.
 */

const TEST_DEPLOYMENT_MARKER = 'MRMAP_TEST_DEPLOYMENT';

function fail(reason) {
  throw new Error('mrmap performance target refused: ' + reason);
}

/** The host part of a base URL, without the port. */
function hostOf(url) {
  const withoutScheme = url.split('://')[1] || '';
  return withoutScheme.split('/')[0].split(':')[0];
}

function isLocalHost(host) {
  return (
    host === 'localhost' ||
    host === '127.0.0.1' ||
    host === '0.0.0.0' ||
    host === '::1' ||
    host === '::' ||
    host.startsWith('127.') ||
    host.startsWith('10.') ||
    host.startsWith('192.168.') ||
    /^172\.(1[6-9]|2\d|3[01])\./.test(host) ||
    host.endsWith('.local') ||
    // a compose service name on the stack network (backend, nginx, ...)
    /^[a-z][a-z0-9-]*$/.test(host)
  );
}

/**
 * The guard every scenario runs through. Reads the environment of the
 * *init context*, which is where k6 must die on a wrong target.
 */
export function requireTestDeployment() {
  if (__ENV[TEST_DEPLOYMENT_MARKER] !== 'true') {
    fail(
      `${TEST_DEPLOYMENT_MARKER} is not "true". The workload only runs ` +
        'against an explicitly marked MrMap test deployment; point it at ' +
        'a disposable stack, never at a live one.'
    );
  }
  const base = __ENV.MRMAP_BASE_URL;
  if (!base) {
    fail('MRMAP_BASE_URL is unset (e.g. http://127.0.0.1:18001).');
  }
  if (!/^https?:\/\//.test(base)) {
    fail(`MRMAP_BASE_URL="${base}" is not an http(s) URL.`);
  }
  if (base.includes('@') || base.includes('?') || base.includes('#')) {
    fail(
      'MRMAP_BASE_URL must be a bare origin: no userinfo, query or ' +
        'fragment - credentials do not travel in the target URL.'
    );
  }
  if (!isLocalHost(hostOf(base)) && __ENV.MRMAP_ALLOW_REMOTE_TARGET !== 'true') {
    fail(
      `host "${hostOf(base)}" is not loopback/private and ` +
        'MRMAP_ALLOW_REMOTE_TARGET is not "true".'
    );
  }
  return base.replace(/\/+$/, '');
}

/** The HTTP origin of the stack. */
export const BASE_URL = requireTestDeployment();

/** The websocket origin: same host as the HTTP tier unless overridden. */
export const WS_BASE_URL = (() => {
  const override = __ENV.MRMAP_WS_BASE_URL;
  if (override) {
    if (!/^wss?:\/\//.test(override)) {
      fail(`MRMAP_WS_BASE_URL="${override}" is not a ws(s) URL.`);
    }
    if (override.includes('@')) {
      fail('MRMAP_WS_BASE_URL must not carry userinfo.');
    }
    return override.replace(/\/+$/, '');
  }
  return BASE_URL.replace(/^http/, 'ws');
})();

/**
 * The Origin header of the socket handshake: the http origin of the stack,
 * which is what the page opening the socket was served from.
 *
 * MRMAP_WS_ORIGIN overrides it for the deployments where the socket is
 * reached through another host than the one serving the page; the validator
 * of asgi.py then judges that host against ALLOWED_HOSTS, exactly as it
 * judges the origin of a browser.
 */
export const WS_ORIGIN = (() => {
  const override = __ENV.MRMAP_WS_ORIGIN;
  if (override) {
    if (!/^https?:\/\/[^/]+$/.test(override) || override.includes('@')) {
      fail(
        `MRMAP_WS_ORIGIN="${override}" is not a bare http(s) origin: ` +
          'no path, query or userinfo - it is an Origin header, not a URL.'
      );
    }
    return override;
  }
  return BASE_URL;
})();

export function httpUrl(path) {
  return BASE_URL + path;
}

export function wsUrl(path) {
  return WS_BASE_URL + path;
}
