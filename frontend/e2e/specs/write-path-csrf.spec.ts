import { expect, test } from '@playwright/test';

// Issue #1910 - the CSRF middleware refused every state-changing request of the
// shipped browser session: the edge forwarded `Host: $host` (no port) and no
// `X-Forwarded-Host`, so django compared the browser's `Origin` against
// `http://127.0.0.1` and rejected the very page it had been served on. Only the
// shipped image runs behind the edge, which is why the vite server never hit it.
//
// This is a real browser `fetch` - same origin, session cookies and CSRF header
// of the dataProvider - because `page.request` sends no `Origin` and would walk
// through the middleware untested. The body is incomplete on purpose: the answer
// must come from the serializer, so the run leaves no service behind. It pins
// the CSRF gate only; a successful registration (the 202 and its job center) is
// not established here. The suite runs against a built stack
// (`frontend/e2e`, not part of the QA workflow) - see the run report.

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
    expect((await request.allHeaders())['origin'], 'the browser named its own origin')
      .toBe(new URL(process.env.E2E_BASE_URL ?? 'http://localhost:18085').origin);

    const { status, body } = await result;
    expect(body, 'the answer is not the CSRF rejection of #1910')
      .not.toMatch(/origin checking failed|csrf/i);
    expect(status, `the POST reached the API instead of being refused by the middleware (body: ${body})`)
      .toBe(400);
  });
});

for (const forgedHost of [false, true]) {
  test(`rejects foreign origin (forged host: ${forgedHost})`, async ({ page }) => {
    await page.goto('/');

    const csrfToken = (await page.context().cookies())
      .find(cookie => cookie.name === 'csrftoken')?.value ?? '';

    expect(csrfToken).toBeTruthy();

    const response = await page.request.post(WMS_COLLECTION, {
      headers: {
        'Content-Type': 'application/vnd.api+json',
        'Accept': 'application/vnd.api+json',
        'X-CSRFToken': csrfToken,
        'Origin': 'http://localhost:18086',
        ...(forgedHost ? {
          'X-Forwarded-Host': 'localhost:18086'
        } : {})
      },
      data: {
        data: {
          type: 'WebMapService',
          attributes: {}
        }
      }
    });

    expect(response.status()).toBe(403);
    expect(await response.text()).toMatch(/origin checking failed/i);
  });
}
