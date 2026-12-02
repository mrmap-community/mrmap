import { expect, test } from '@playwright/test';

// Issue #1910 - a state-changing request from the shipped browser session was
// refused by the CSRF middleware before it ever reached the API.
//
// The original failure, on the stack of the production compose files reached at
// `http://127.0.0.1:18081`: every POST answered 403 with
// "Origin checking failed - http://127.0.0.1:18081 does not match any trusted
// origins.", so no service could be registered and no form could save. Nothing
// was misconfigured in Django: `USE_X_FORWARDED_HOST` makes the edge's
// `X-Forwarded-Host` authoritative for `get_host()`, and docker/nginx/mrmap.conf
// sent only `Host: $host` - `$host` without the port. Django therefore compared
// the browser's `Origin` against `http://127.0.0.1` and refused a request from
// the very page it had been served. The Vite development server was never
// affected, which is why no earlier check noticed: it is the edge that carries
// the host, and only the shipped image runs behind it.
//
// The check has to be a real browser request: `page.request` sends no `Origin`,
// so it walks through the middleware without ever testing it. This is the same
// `fetch` the dataProvider makes - same origin, same cookie jar of the login
// state, same CSRF header - and it posts a body which cannot create anything
// (`get_capabilities_url` is required), so the run leaves no service behind.

const WMS_COLLECTION = '/api/registry/wms';

test.describe('the write path passes the CSRF gate (#1910)', () => {

  test('a same-origin POST from the browser is not refused as a cross-site request', async ({ page }) => {
    await page.goto('/');

    const csrfToken = (await page.context().cookies())
      .find((cookie) => cookie.name === 'csrftoken')?.value ?? '';
    expect(csrfToken, 'the login state carries the csrftoken cookie').toBeTruthy();

    // the precondition of the bug: without an `Origin` header the middleware
    // never compares anything and the test would pass without testing it
    const requestPromise = page.waitForRequest(
      (request) => request.url().includes(WMS_COLLECTION) && request.method() === 'POST',
    );
    const result = page.evaluate(async ({ url, token }) => {
      const response = await fetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/vnd.api+json',
          'Accept': 'application/vnd.api+json',
          'X-CSRFToken': token
        },
        // an incomplete body on purpose: the answer must come from the
        // serializer, and nothing may be created by this check
        body: JSON.stringify({ data: { type: 'WebMapService', attributes: {} } })
      });
      return { status: response.status, body: await response.text() };
    }, { url: WMS_COLLECTION, token: csrfToken });

    const request = await requestPromise;
    expect(request.headers()['origin'], 'the browser named its own origin')
      .toBe(new URL(process.env.E2E_BASE_URL ?? 'http://localhost:18085').origin);

    const { status, body } = await result;
    expect(body, 'the answer is not the CSRF rejection of #1910')
      .not.toMatch(/origin checking failed|csrf/i);
    expect(status, `the POST reached the API instead of being refused by the middleware (body: ${body})`)
      .toBe(400);
  });
});
