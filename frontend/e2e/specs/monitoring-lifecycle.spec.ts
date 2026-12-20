import { expect, test, type Page } from '@playwright/test';

import { WMS_MONITORING_SETTING_PK } from '../helpers/fixtures';
import { WAIT_INTERVAL_MS, WAIT_TIMEOUT_MS } from '../support/waiters';

// Issue #1694 (AC 2) -- the monitoring lifecycle on the disposable stack, which
// frontend/e2e/README.md promises and no scenario exercised: the acceptance seed
// loads `registry/fixtures/test_monitoring.json` (one WMS monitoring setting with
// a GetCapabilities and a GetMap probe), but a seeded setting proves nothing.
// The probes are executed by the celery WORKER, out of process, and only its
// answer shows whether the stack's mapserver is reachable from the queue.
//
// The trigger is the API of the SPA: POSTing a `WebMapServiceMonitoringRun`
// creates the run, and `MonitoringRun.save` (registry/models/monitoring.py)
// builds its background process and dispatches `run_wms_monitoring` on commit.
// The POST is a real browser `fetch` for the same reason #1910 pinned in
// write-path-csrf.spec.ts: `page.request` sends no `Origin` and would walk
// through the CSRF middleware untested. The two many-to-one relationships are
// part of the body because the serializer does not declare them optional.
//
// Everything is asserted on the run this spec created -- never on "the latest
// monitoring process" -- because this stack also runs celery-beat with the
// fixture's PeriodicTask, which cannot succeed (`create_wms_monitoring_run` is
// called with kwargs its signature does not have) and therefore reports
// failures which are nobody's business here. A probe result row is created by
// `Probe.run_checks` inside the worker and nowhere else, so results for THIS
// run are the proof that the out-of-process work happened at all.

const RUNS_COLLECTION = '/api/registry/monitoring/wms-monitoring-runs';

const capResultsOf = (runId: string) => `${RUNS_COLLECTION}/${runId}/get-cap-probe-results`;
const mapResultsOf = (runId: string) => `${RUNS_COLLECTION}/${runId}/get-map-probe-results`;

// the checks of the two probes, camelized as the API answers them
// (GetCapabilitiesProbeResultSerializer and GetMapProbeResultSerializer)
const CAPABILITY_CHECKS = [
  'checkResponseIsValidXmlSuccess',
  'checkResponseDoesContainSuccess',
  'checkResponseDoesNotContainSuccess'
] as const;
const MAP_CHECKS = [
  'checkResponseImageSuccess',
  'checkResponseDoesNotContainSuccess'
] as const;

type ResourceObject = {
  id?: string;
  attributes?: Record<string, unknown>;
  relationships?: Record<string, { data?: { id?: string } | null }>;
};

// the first reason why the results of one probe kind are not a successful
// execution yet, '' once every result of the collection exists and every check
// of every result was answered true
const unmetChecksOf = async (page: Page, url: string, checks: readonly string[]) => {
  const response = await page.request.get(url, {
    headers: { Accept: 'application/vnd.api+json' }
  });
  if (!response.ok()) return `${url} answered ${response.status()}`;
  const body = await response.json() as { data?: ResourceObject[] };
  const results = body.data ?? [];
  if (results.length === 0) {
    return `no probe result in ${url}: the worker has not executed the probe`;
  }
  for (const [index, result] of results.entries()) {
    const attributes = result.attributes ?? {};
    if (attributes.requestError) {
      return `${url} result ${index} reports a request error: ${String(attributes.requestError)}`;
    }
    if (attributes.statusCode !== 200) {
      return `${url} result ${index} answered http ${String(attributes.statusCode)}`;
    }
    for (const check of checks) {
      if (attributes[check] !== true) {
        return `${url} result ${index}.${check} is ${String(attributes[check])}, not true`;
      }
    }
  }
  return '';
};

test.describe('the monitoring lifecycle of the seeded WMS (#1694)', () => {

  test('a triggered run is executed by the worker and answers both probes successfully', async ({ page }) => {
    // the worker has to pick the task up and answer the mapserver twice
    test.setTimeout(WAIT_TIMEOUT_MS + 60_000);
    await page.goto('/');

    const csrfToken = (await page.context().cookies())
      .find((cookie) => cookie.name === 'csrftoken')?.value ?? '';
    expect(csrfToken, 'the login state carries the csrftoken cookie').toBeTruthy();

    const created = await page.evaluate(async ({ url, token, settingId }) => {
      const response = await fetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/vnd.api+json',
          'Accept': 'application/vnd.api+json',
          'X-CSRFToken': token
        },
        body: JSON.stringify({
          data: {
            type: 'WebMapServiceMonitoringRun',
            attributes: {},
            relationships: {
              setting: { data: { type: 'WebMapServiceMonitoringSetting', id: settingId } },
              getCapabilititesProbeResults: { data: [] },
              getMapProbeResults: { data: [] }
            }
          }
        })
      });
      return { status: response.status, body: await response.text() };
    }, { url: RUNS_COLLECTION, token: csrfToken, settingId: WMS_MONITORING_SETTING_PK });

    expect(created.status, `the run could not be triggered (body: ${created.body})`).toBe(201);
    const run = (JSON.parse(created.body) as { data?: ResourceObject }).data;
    const runId = run?.id ?? '';
    expect(runId, 'the answer names the created run').toBeTruthy();
    // `test_monitoring.json` owns run PK 1 as its historical demonstration row,
    // so a different PK is also the proof that the pk-less INSERT of the new run
    // and its background process survived the loaded fixtures (step 2b of the
    // seed) instead of colliding with a pinned PK
    expect(runId, 'a new run was created next to the seeded one').not.toBe('1');
    expect(run?.relationships?.setting?.data?.id, 'the run belongs to the seeded setting')
      .toBe(WMS_MONITORING_SETTING_PK);

    // one deadline for both kinds: the chain dispatches one task per probe, so
    // the second result may arrive after the first
    await expect.poll(
      async () => (await unmetChecksOf(page, capResultsOf(runId), CAPABILITY_CHECKS))
        || (await unmetChecksOf(page, mapResultsOf(runId), MAP_CHECKS)),
      {
        message: 'the worker did not execute both probes of the run successfully',
        timeout: WAIT_TIMEOUT_MS,
        intervals: [WAIT_INTERVAL_MS]
      }
    ).toBe('');

    // the annotation of the viewset's `with_is_successful()` queryset, which is
    // what the background activity and the service alerts read
    const detail = await page.request.get(`${RUNS_COLLECTION}/${runId}`, {
      headers: { Accept: 'application/vnd.api+json' }
    });
    expect(detail.status(), 'the run is readable').toBe(200);
    const detailBody = await detail.json() as { data?: ResourceObject };
    expect(detailBody.data?.attributes?.success, 'the run reports itself successful')
      .toBe(true);
  });
});
