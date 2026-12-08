import { expect, test, type Page } from '@playwright/test';

// Issue #1873 - the shipped frontend has to boot under every hostname the edge
// answers, not only the one `EXTERNAL_BASE_URL` happened to have while the
// image was built.
//
// The original failure, reproduced on a stack with `EXTERNAL_BASE_URL=127.0.0.1`
// by opening the same instance as `localhost`: the bundle asked the absolute
// `http://127.0.0.1:18081/api/schema?lang=en`, CSP `connect-src 'self'` of
// docker/nginx/mrmap.conf is answered against the URL in the address bar and
// refused it, and the page stood at "Downloading OpenAPI schema…" and then
// "Connection failed / Network Error" while curl on the very same URL answered
// 200 in 0.24 s. The request never reached nginx, so nothing in any server log
// said why. The frontend walk of #941's family never caught it because it only
// ever used the one hostname the stack was baked for.
//
// This spec boots the page once per loopback alias and reads two things a
// blocked fetch cannot hide: the CSP violation as it happens (a console error
// the page can swallow but a listener cannot) and the `/api/schema` response
// with its status. `localhost` and `127.0.0.1` are different origins for CSP,
// so the pair is exactly the drift; which alias the run was *started* under is
// irrelevant, both are navigated to explicitly.

const ALIASES = ['localhost', '127.0.0.1'] as const;

const cspViolations = (page: Page): string[] => {
  const violations: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error' && /Content Security Policy/i.test(message.text())) {
      violations.push(message.text());
    }
  });
  page.on('requestfailed', (request) => {
    const failure = request.failure()?.errorText ?? '';
    if (/\/api\//.test(request.url()) && /csp|blocked/i.test(failure)) {
      violations.push(`requestfailed ${request.url()} (${failure})`);
    }
  });
  return violations;
};

// the stack publishes any free host port (see README), so the alias is
// rewritten onto the port of this run rather than assumed
const portOf = () => {
  const configured = new URL(process.env.E2E_BASE_URL ?? 'http://localhost:18085');
  return configured.port ? `:${configured.port}` : '';
};

test.describe('boot under any hostname (#1873)', () => {

  for (const alias of ALIASES) {
    test(`boots as http://${alias} with a same-origin schema fetch`, async ({ page }) => {
      const violations = cspViolations(page);
      const schemaRequests: string[] = [];
      page.on('request', (request) => {
        if (request.url().includes('/api/schema')) schemaRequests.push(request.url());
      });

      await page.goto(`http://${alias}${portOf()}/`);
      const schemaResponse = await page
        .waitForResponse((response) => response.url().includes('/api/schema'), { timeout: 30_000 });
      await expect(page.getByText('Dashboard').first()).toBeVisible({ timeout: 30_000 });

      expect(violations, `no CSP violation while opening as ${alias}`).toEqual([]);
      expect(schemaResponse.status(), `the schema answers on ${alias}`).toBe(200);
      // the assertion the whole issue is about: the bundle asked the origin it
      // was loaded from, never the address of a build time
      expect(schemaRequests.length, `${alias} asked for the schema`).toBeGreaterThan(0);
      for (const url of schemaRequests) {
        expect(url, `${alias} asked its own origin for the schema`)
          .toMatch(new RegExp(`^http://${alias}(:\\d+)?/api/schema`));
      }
    });
  }
});
