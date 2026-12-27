"""Tests the retention selection of the monitoring telemetry (#1504).

The policies of `system.retention_policies` delegate the whole protection
logic to `MonitoringRun.for_retention` and `ProbeResult.for_retention`.
These tests drive exactly the door the executor uses — the `for_retention`
classmethods on the concrete models — and assert the invariants the operators
rely on: the newest successful and the newest failing run of a setting,
every run whose process has not closed, every failing probe result and every
row which still names a stored response body are never offered, no matter
how old or numerous the telemetry of the setting has grown.

The selection arithmetic itself belongs to `system.retention_selection` and
its own tests; these tests read its contract as shipped: rows are ordered by
``(date_created, pk)``, the answer is the oldest prefix the triggers reach,
and a scope is never emptied — its newest row stays whatever the floor says.

All runs and results are aged with an `update()` after creation, since both
`date_created` fields are write protected defaults. Reusing one age constant
for several rows keeps their relative order deterministic: equal timestamps
order by primary key, so the last created row of an age is the "newest" one.
"""
from datetime import timedelta

from django.db import DEFAULT_DB_ALIAS, connections
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_celery_beat.models import IntervalSchedule

from notify.enums import ProcessStatusEnum
from notify.models import BackgroundProcess
from registry.models.monitoring import (
    CatalogueServiceGetRecordsProbeResult, CatalogueServiceMonitoringRun,
    CatalogueServiceMonitoringSetting, GetCapabilitiesProbeResult,
    GetMapProbeResult, WebFeatureServiceGetFeatureProbeResult,
    WebFeatureServiceMonitoringRun, WebFeatureServiceMonitoringSetting,
    WebMapServiceMonitoringRun, WebMapServiceMonitoringSetting)
from registry.models.service import (CatalogueService, WebFeatureService,
                                     WebMapService)

WMS_SERVICE_PK = 'cd16cc1f-3abb-4625-bb96-fbe80dbe23e3'
WFS_SERVICE_PK = '9cc4889d-0cd4-4c3b-8975-58de6d30db41'
CSW_SERVICE_PK = '9cc4889d-0cd4-4c3b-8975-58de6d30db41'

#: the bound of the shipped policies: everything older is expired
AGE_SECONDS = 30 * 24 * 60 * 60


def age(days=31):
    """A `date_created` the given amount of days in the past."""
    return timezone.now() - timedelta(days=days)


def xml_failing_kwargs():
    """An xml result with exactly one failing check.

    Every failing check listed by the `failing_probe_checks()` of a run model
    decides alone about the success of the run, so one failing boolean marks
    the whole run as failed.
    """
    return {
        'check_response_is_valid_xml_success': False,
        'check_response_does_contain_success': True,
        'check_response_does_not_contain_success': True,
    }


def xml_passing_kwargs():
    """An xml result with all content checks passed."""
    return {
        'check_response_is_valid_xml_success': True,
        'check_response_does_contain_success': True,
        'check_response_does_not_contain_success': True,
    }


def map_passing_kwargs():
    """A GetMap result with all image checks passed."""
    return {
        'check_response_image_success': True,
        'check_response_does_not_contain_success': True,
    }


def age_row(row, when):
    """Move a row into the past (its `date_created` is a write protected default)."""
    type(row).objects.filter(pk=row.pk).update(date_created=when)
    return row


class MonitoringRunRetentionSelectionTest(TestCase):
    """Tests `MonitoringRun.for_retention` on the concrete WMS run model."""

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_wfs.json', 'test_csw.json']

    def setUp(self):
        self.interval = IntervalSchedule.objects.create(every=1, period='days')
        self.wms_service = WebMapService.objects.get(pk=WMS_SERVICE_PK)
        self.wms_setting = WebMapServiceMonitoringSetting.objects.create(
            service=self.wms_service, interval=self.interval)
        self.old = age()
        self.recent = timezone.now()

    # helpers

    def create_run(self, setting=None, *, when=None,
            status=ProcessStatusEnum.COMPLETED, with_process=True,
            failing=False):
        """Create a WMS run, closed and aged by default."""
        run = WebMapServiceMonitoringRun.objects.create(
            setting=setting or self.wms_setting)
        if when is not None:
            WebMapServiceMonitoringRun.objects.filter(
                pk=run.pk).update(date_created=when)
        if not with_process:
            # the #1208 purge removed the process row of a decided run
            BackgroundProcess.objects.filter(
                pk=run.background_process_id).delete()
            WebMapServiceMonitoringRun.objects.filter(
                pk=run.pk).update(background_process=None)
        elif run.background_process_id is not None:
            # the save() attached a PENDING process: decide it
            BackgroundProcess.objects.filter(
                pk=run.background_process_id).update(status=status)
        else:
            run.background_process = BackgroundProcess.objects.create(
                phase='test', process_type='monitoring',
                description='retention selection test', status=status)
            run.save(update_fields=['background_process'])
        if failing:
            GetCapabilitiesProbeResult.objects.create(
                run=run, **xml_failing_kwargs())
        return run

    def eligible(self, *, cap=None, floor=0):
        """The run ids the selection offers for the configured policy."""
        selection = WebMapServiceMonitoringRun.for_retention(
            cutoff=timezone.now(), age_seconds=AGE_SECONDS,
            cap=cap, floor=floor, limit=200)
        return list(selection.eligible)

    # the newest successful run of the setting is always held

    def test_keeps_newest_successful_run(self):
        """The last proof of health survives any amount of older history."""
        first = self.create_run(when=age(33))
        second = self.create_run(when=age(32))
        newest = self.create_run(when=age(31))
        # without the guard the two oldest of the three would go; the newest
        # success is held, and a scope is never emptied, so only the oldest
        # goes
        self.assertEqual(self.eligible(), [first.pk])
        self.assertNotIn(second.pk, self.eligible())
        self.assertNotIn(newest.pk, self.eligible())

        # a newer success takes over the hold, the aged ones are reached up
        # to the row the selection always keeps per scope
        recent = self.create_run(when=self.recent)
        self.assertEqual(self.eligible(), [first.pk, second.pk])
        self.assertNotIn(recent.pk, self.eligible())

    def test_keeps_newest_successful_run_of_inactive_service(self):
        """A service monitored long ago keeps its last proof of health."""
        success = self.create_run(when=age(400))
        self.create_run(when=age(399), failing=True)
        # the failing run is held by the newest failure, the successful run
        # is the only proof of health — with the floor off, nothing may go
        self.assertEqual(self.eligible(floor=0), [])
        self.assertIsNotNone(success.pk)

    # the newest failing run of the setting is always held

    def test_keeps_newest_failing_run(self):
        """The newest failing run backs the live alert of the service."""
        first_failure = self.create_run(when=age(32), failing=True)
        self.create_run(when=age(31), failing=True)
        self.create_run(when=self.recent, failing=True)
        self.create_run(when=self.recent)
        # only the alert carrying run stays among the failures; the older
        # failure is reached, the newer of them kept by the bound
        self.assertEqual(self.eligible(), [first_failure.pk])

    def test_keeps_newest_failing_run_which_never_set_date_done(self):
        """A run which `fail_process` aborted is terminal and a candidate.

        `fail_process` aborts the process without setting `date_done`; such a
        run is finished work and may age out — but only once a newer failure
        carries the alert state. Terminality is the process status, never the
        completion timestamp.
        """
        alone = self.create_run(when=age(33), failing=True)
        WebMapServiceMonitoringRun.objects.filter(
            pk=alone.pk).update(date_done=None)
        # alone it is the newest failing run: held although it was born with
        # a completion timestamp the abort never cleared
        self.assertEqual(self.eligible(), [])

        first = self.create_run(when=age(32), failing=True)
        second = self.create_run(when=age(31), failing=True)
        WebMapServiceMonitoringRun.objects.filter(
            pk__in=[first.pk, second.pk]).update(date_done=None)
        self.create_run(when=self.recent, failing=True)  # carries the alert state
        # all three aged failures are finished work whatever their missing
        # completion timestamp says: the two oldest go, the newest stays as
        # the one row the scope always keeps
        self.assertEqual(self.eligible(), [alone.pk, first.pk])

    # live probes are never offered

    def test_drops_live_runs(self):
        """Pending and running runs are live work, however old they are."""
        self.create_run(when=self.old, status=ProcessStatusEnum.PENDING)
        self.create_run(when=self.old, status=ProcessStatusEnum.RUNNING)
        self.assertEqual(self.eligible(), [])

    def test_offers_closed_and_processless_runs(self):
        """Closed runs and runs without a process are finished telemetry.

        The #1208 purge only ever deletes decided processes, so a run whose
        process row is gone can not be awaiting a worker. A newer success
        and a newer failure carry the health and alert state, so none of the
        aged runs below is held by the newest-state guards; the newest of the
        candidates stays because a scope is never emptied.
        """
        processless = self.create_run(when=age(500), with_process=False)
        completed = self.create_run(when=age(499))
        failed = self.create_run(when=age(498), status=ProcessStatusEnum.FAILED,
                          failing=True)
        aborted = self.create_run(when=age(497), status=ProcessStatusEnum.ABORTED,
                           failing=True)
        self.create_run(when=age(496))
        self.create_run(when=age(495))
        self.create_run(when=age(494), failing=True)
        self.assertEqual(
            self.eligible(),
            [processless.pk, completed.pk, failed.pk, aborted.pk])

    # stored response bodies pin their run

    def test_run_with_stored_artifact_is_held(self):
        """A run whose result still names a body may not cascade the row.

        Deleting the run cascades the results and never registers a media
        intent, so the sweep of the `probe_responses` namespace must clear
        the stored body first.
        """
        self.create_run(when=self.recent)  # the newest success of the setting
        artifact_run = self.create_run(when=age(32))
        result = GetMapProbeResult.objects.create(run=artifact_run,
                                                  **map_passing_kwargs())
        result.response_body = (
            'probe_responses/registry.getmapproberesult/%s/response'
            % result.pk)
        result.save()
        self.create_run(when=age(31))  # only kept by the bound

        # the plain run is only kept by the bound, the artifact run by its
        # result: nothing goes
        self.assertEqual(self.eligible(), [])
        # the purge emptied the field — the run becomes a plain candidate
        GetMapProbeResult.objects.filter(pk=result.pk).update(
            response_body='')
        self.assertEqual(self.eligible(), [artifact_run.pk])

    def test_run_released_once_artifact_purged(self):
        """A cleared or NULL body no longer pins the run of the result."""
        self.create_run(when=self.recent)  # the newest success of the setting
        artifact_run = self.create_run(when=age(32))
        result = GetCapabilitiesProbeResult.objects.create(
            run=artifact_run, **xml_passing_kwargs())
        result.response_body = 'probe_responses/x/response'
        result.save()
        self.create_run(when=age(31))  # only kept by the bound
        self.assertEqual(self.eligible(), [])
        # the purge cleared the field to NULL — the run becomes a candidate
        GetCapabilitiesProbeResult.objects.filter(pk=result.pk).update(
            response_body=None)
        self.assertEqual(self.eligible(), [artifact_run.pk])

    # the healthy state is never fabricated

    def test_never_fabricates_healthy_state(self):
        """Deleting the telemetry of a failing run may not turn it healthy.

        The success of a run is annotated by the absence of failing results.
        A run whose only results are failing would read as healthy once the
        failing rows are gone — so the failing run stays held by the newest
        failure guard while it carries the alert state.
        """
        self.create_run(when=self.recent)  # the newest success
        failing_run = self.create_run(when=age(33), failing=True)
        first = self.create_run(when=age(32))
        self.create_run(when=age(31))
        # only the oldest healthy run goes; the failing run stays, no matter
        # the floor or cap
        self.assertEqual(self.eligible(cap=None, floor=0), [first.pk])
        self.assertNotIn(failing_run.pk, self.eligible(cap=None, floor=0))

    # bounded prefixes and the capacity contract

    def test_offers_oldest_prefix_up_to_cap(self):
        """The capacity keeps the newest rows and releases the oldest."""
        self.create_run(when=self.recent)  # the newest success of the setting
        runs = [self.create_run(when=age(500 - i)) for i in range(5)]
        # the cap of 2 would release three of the five, but a scope always
        # keeps its newest unprotected row: four go, the newest stays
        self.assertEqual(
            self.eligible(cap=2, floor=0),
            [runs[0].pk, runs[1].pk, runs[2].pk, runs[3].pk])
        # the floor of 4 protects the four newest expired rows
        self.assertEqual(
            self.eligible(cap=None, floor=4),
            [runs[0].pk])

    def test_floor_protects_newest_rows(self):
        """The floor keeps the newest rows of the setting alive."""
        self.create_run(when=self.recent)  # the newest success of the setting
        runs = [self.create_run(when=age(500 - i)) for i in range(4)]
        self.assertEqual(
            self.eligible(cap=None, floor=2),
            [runs[0].pk, runs[1].pk])
        self.assertEqual(self.eligible(cap=None, floor=10), [])

    def test_recent_runs_are_never_offered(self):
        """Nothing younger than the cutoff is a candidate."""
        self.create_run(when=timezone.now())
        self.assertEqual(self.eligible(cap=None, floor=0), [])

    def test_selection_is_scoped_per_setting(self):
        """The guards and prefixes of one setting never shield another."""
        other_setting = WebMapServiceMonitoringSetting.objects.create(
            service=self.wms_service, interval=self.interval)
        # the guards of this setting never reach into the other one: the
        # rows of the other setting answer to its own guards only
        self.create_run(when=self.recent)
        orphan = self.create_run(setting=other_setting, when=age(34))
        self.create_run(setting=other_setting, when=age(33))
        failing_orphan = self.create_run(
            setting=other_setting, when=age(32), failing=True)
        self.create_run(setting=other_setting, when=age(31))
        self.assertEqual(self.eligible(cap=None, floor=0), [orphan.pk])
        self.assertNotIn(failing_orphan.pk, self.eligible(cap=None, floor=0))

    # the selection stays bounded for cardinality-heavy settings

    def test_selection_queries_are_bounded(self):
        """One batch issues a constant number of queries.

        The guards are independent subqueries, never joins which fan out, so
        neither the number of settings nor the amount of telemetry per
        setting may grow the query count of a batch.
        """
        second = WebMapServiceMonitoringSetting.objects.create(
            service=self.wms_service, interval=self.interval)

        def seed(setting, runs, results_per_run):
            for _ in range(runs):
                run = self.create_run(setting=setting, when=self.old)
                for _ in range(results_per_run):
                    GetMapProbeResult.objects.create(
                        run=run, **map_passing_kwargs())

        seed(self.wms_setting, 2, 3)
        seed(second, 2, 3)

        def select():
            return WebMapServiceMonitoringRun.for_retention(
                cutoff=timezone.now(), age_seconds=AGE_SECONDS,
                cap=10_000, floor=10, limit=100)

        with CaptureQueriesContext(connections[DEFAULT_DB_ALIAS]) as ctx:
            select()
        first_run = len(ctx.captured_queries)
        self.assertGreater(first_run, 0)

        # tenfold telemetry on both settings: the same query budget
        seed(self.wms_setting, 20, 10)
        seed(second, 20, 10)
        with CaptureQueriesContext(connections[DEFAULT_DB_ALIAS]) as ctx:
            select()
        second_run = len(ctx.captured_queries)
        self.assertEqual(first_run, second_run)
        # a fixed budget, not one query per candidate row
        self.assertLess(second_run, 40)


class ProbeResultRetentionSelectionTest(TestCase):
    """Tests `ProbeResult.for_retention` on the concrete result models."""

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_wfs.json', 'test_csw.json']

    def setUp(self):
        self.interval = IntervalSchedule.objects.create(every=1, period='days')
        self.wms_service = WebMapService.objects.get(pk=WMS_SERVICE_PK)
        self.wms_setting = WebMapServiceMonitoringSetting.objects.create(
            service=self.wms_service, interval=self.interval)
        self.wfs_service = WebFeatureService.objects.get(pk=WFS_SERVICE_PK)
        self.wfs_setting = WebFeatureServiceMonitoringSetting.objects.create(
            service=self.wfs_service, interval=self.interval)
        self.csw_service = CatalogueService.objects.get(pk=CSW_SERVICE_PK)
        self.csw_setting = CatalogueServiceMonitoringSetting.objects.create(
            service=self.csw_service, interval=self.interval)
        self.old = age()

    # helpers

    def closed_run(self, setting, run_model, *, when=None,
                   failing_model=None):
        """A finished run of the given setting, aged when asked.

        A `failing_model` marks the run as failed with one failing result of
        that concrete result model of the same service.
        """
        run = run_model.objects.create(setting=setting)
        if when is not None:
            run_model.objects.filter(pk=run.pk).update(date_created=when)
        BackgroundProcess.objects.filter(
            pk=run.background_process_id).update(
                status=ProcessStatusEnum.COMPLETED)
        if failing_model is not None:
            failing_model.objects.create(run=run, **xml_failing_kwargs())
        return run

    def eligible(self, model, *, cap=None, floor=0):
        selection = model.for_retention(
            cutoff=timezone.now(), age_seconds=AGE_SECONDS,
            cap=cap, floor=floor, limit=200)
        return list(selection.eligible)

    def test_keeps_failing_results_unconditionally(self):
        """A failing check leaves with its run, never row by row.

        The success of a run is annotated by the absence of failing results:
        deleting the last failing row of a run alone would fabricate a
        healthy state — so the row is held even when its run itself is a
        candidate and the healthy rows of the same run are reached.
        """
        aged_run = self.closed_run(
            self.wms_setting, WebMapServiceMonitoringRun, when=self.old)
        # a newer failing run carries the alert state, so the aged run is
        # not held by the run side guards
        self.closed_run(
            self.wms_setting, WebMapServiceMonitoringRun,
            when=timezone.now(),
            failing_model=GetCapabilitiesProbeResult)
        failing = age_row(GetCapabilitiesProbeResult.objects.create(
            run=aged_run, **xml_failing_kwargs()), self.old)
        healthy = age_row(GetMapProbeResult.objects.create(
            run=aged_run, **map_passing_kwargs()), age(32))
        age_row(GetMapProbeResult.objects.create(
            run=aged_run, **map_passing_kwargs()), age(31))

        # the healthy rows are reached — and with them the run: the failing
        # row alone never goes
        self.assertEqual(self.eligible(GetCapabilitiesProbeResult), [])
        self.assertEqual(self.eligible(GetMapProbeResult), [healthy.pk])
        self.assertIsNotNone(failing.pk)

    def test_keeps_results_of_live_run(self):
        """Results of a run whose process is still open are untouchable."""
        run = self.closed_run(self.wms_setting, WebMapServiceMonitoringRun,
                              when=self.old)
        BackgroundProcess.objects.filter(
            pk=run.background_process_id).update(
                status=ProcessStatusEnum.RUNNING)
        age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), self.old)
        age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), self.old)
        self.assertEqual(self.eligible(GetMapProbeResult), [])

    def test_keeps_results_of_newest_run(self):
        """While the newest run of the setting is held, its results are too.

        Removing results row by row from the run which carries the health
        state of the service would hollow out the overview.
        """
        run = self.closed_run(self.wms_setting, WebMapServiceMonitoringRun,
                              when=timezone.now())
        age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), self.old)
        age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), self.old)
        self.assertEqual(self.eligible(GetMapProbeResult), [])

    def test_keeps_results_naming_a_stored_body(self):
        """A row which still names a body waits for the artifact sweep.

        The row delete would orphan the stored file: only the sweep of the
        `probe_responses` namespace registers the media intent, so the purge
        must empty the field before the row may go — while the plain rows of
        the same run are reached as usual.
        """
        self.closed_run(self.wms_setting, WebMapServiceMonitoringRun,
                        when=timezone.now())  # the newest success
        run = self.closed_run(self.wms_setting, WebMapServiceMonitoringRun,
                              when=self.old)
        result = age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), age(33))
        result.response_body = (
            'probe_responses/registry.getmapproberesult/%s/response'
            % result.pk)
        result.save()
        plain = age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), age(32))
        age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), age(31))

        # the plain row goes while the row naming its body never appears
        self.assertEqual(self.eligible(GetMapProbeResult), [plain.pk])
        # the purge emptied the field — the row becomes a plain candidate
        GetMapProbeResult.objects.filter(pk=result.pk).update(
            response_body='')
        self.assertEqual(self.eligible(GetMapProbeResult),
                         [result.pk, plain.pk])

    def test_offers_results_of_aged_finished_runs(self):
        """Plain aged results of closed runs of a busy setting are offered."""
        run = self.closed_run(self.wms_setting, WebMapServiceMonitoringRun,
                              when=self.old)
        # a newer run of the setting so the aged run is neither the newest
        # success nor the newest failure
        newer = self.closed_run(self.wms_setting, WebMapServiceMonitoringRun,
                                when=timezone.now())
        first = age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), age(33))
        second = age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), age(32))
        age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), age(31))
        recent_result = GetMapProbeResult.objects.create(
            run=newer, **map_passing_kwargs())
        # the two oldest of the run go, the newest stays (a scope is never
        # emptied), the rows of the recent run are not even expired
        self.assertEqual(self.eligible(GetMapProbeResult),
                         [first.pk, second.pk])
        self.assertIsNotNone(recent_result.pk)

    def test_never_leaves_a_run_without_results(self):
        """A run never stands without at least one result row.

        A run without results annotates as successful — deleting its only
        result would fabricate a proof of health — and the selection keeps
        the newest row of a scope whatever the floor says.
        """
        self.closed_run(self.wms_setting, WebMapServiceMonitoringRun,
                        when=timezone.now())  # the newest success
        run = self.closed_run(self.wms_setting, WebMapServiceMonitoringRun,
                              when=self.old)
        only = age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), age(32))
        # the single row stays even with a relaxed floor of zero
        self.assertEqual(self.eligible(GetMapProbeResult, floor=0), [])
        # with two rows the older goes and the newer is the one which stays
        second = age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), age(31))
        self.assertEqual(self.eligible(GetMapProbeResult, floor=0),
                         [only.pk])
        self.assertEqual(self.eligible(GetMapProbeResult, floor=2), [])
        self.assertIsNotNone(second.pk)

    def test_wfs_and_csw_results_select_through_own_guards(self):
        """Every concrete result model routes to its own run guards."""
        aged_run = self.closed_run(
            self.wfs_setting, WebFeatureServiceMonitoringRun, when=self.old)
        # a newer failing run carries the alert state of the wfs setting
        self.closed_run(
            self.wfs_setting, WebFeatureServiceMonitoringRun,
            when=timezone.now(),
            failing_model=WebFeatureServiceGetFeatureProbeResult)
        failing_wfs = age_row(
            WebFeatureServiceGetFeatureProbeResult.objects.create(
                run=aged_run, **xml_failing_kwargs()), self.old)
        healthy_wfs = age_row(
            WebFeatureServiceGetFeatureProbeResult.objects.create(
                run=aged_run, **xml_passing_kwargs()), age(33))
        age_row(WebFeatureServiceGetFeatureProbeResult.objects.create(
            run=aged_run, **xml_passing_kwargs()), age(32))
        self.assertEqual(
            self.eligible(WebFeatureServiceGetFeatureProbeResult),
            [healthy_wfs.pk])
        self.assertIsNotNone(failing_wfs.pk)

        csw_run = self.closed_run(
            self.csw_setting, CatalogueServiceMonitoringRun, when=self.old)
        self.closed_run(self.csw_setting, CatalogueServiceMonitoringRun,
                        when=timezone.now())  # the newest success
        healthy_csw = age_row(
            CatalogueServiceGetRecordsProbeResult.objects.create(
                run=csw_run, **xml_passing_kwargs()), age(33))
        age_row(CatalogueServiceGetRecordsProbeResult.objects.create(
            run=csw_run, **xml_passing_kwargs()), age(32))
        self.assertEqual(
            self.eligible(CatalogueServiceGetRecordsProbeResult),
            [healthy_csw.pk])
        # the result models of the other services never see these rows
        self.assertEqual(self.eligible(GetCapabilitiesProbeResult), [])
        self.assertEqual(self.eligible(GetMapProbeResult), [])

    def test_results_of_run_without_process_are_offered(self):
        """A run whose process was purged releases its plain results."""
        run = self.closed_run(self.wms_setting, WebMapServiceMonitoringRun,
                              when=self.old)
        # the newest success of the setting so the aged run is not held
        self.closed_run(self.wms_setting, WebMapServiceMonitoringRun,
                        when=timezone.now())
        BackgroundProcess.objects.filter(
            pk=run.background_process_id).delete()
        WebMapServiceMonitoringRun.objects.filter(
            pk=run.pk).update(background_process=None)
        first = age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), age(32))
        age_row(GetMapProbeResult.objects.create(
            run=run, **map_passing_kwargs()), age(31))
        self.assertEqual(self.eligible(GetMapProbeResult), [first.pk])
