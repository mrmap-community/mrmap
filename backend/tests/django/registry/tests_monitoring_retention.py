"""Bounded retention of the monitoring runs of #1504.

The fire of ``system.retention_cleanup`` reaches the three run tables through
the selection method ``MonitoringRun.for_retention``; these tests are the
specification of what it takes and — above all — of what it must never take:

*   an open run is live work: dispatched or delayed probes, the reporting
    process and the retry window of a failed probe;
*   the newest runs the readers still answer stay, including the newest
    failing run of a long-inactive service, which IS its alert state;
*   a run whose results still name a stored response body waits for the
    artifact sweep of #682, so the fire never orphans a file and registers
    no media deletion intent of its own;
*   result rows leave with their run by CASCADE and never apart from it —
    deleting them behind a kept run would fabricate health;
*   the read is bounded: its statement count follows from the budget, never
    from the cardinality of the table.

Every scenario runs for all three kinds of monitored service; the kinds
differ in their result models and their failing checks, which is exactly
where a per-kind policy could drift.
"""

import json
from datetime import timedelta
from shutil import rmtree
from tempfile import mkdtemp

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.db.models import Subquery
from django.urls import reverse
from django.utils import timezone
from django_celery_beat.models import IntervalSchedule
from rest_framework.test import APIClient

from notify.enums import ProcessStatusEnum
from notify.models import BackgroundProcess
from registry.managers.monitoring import _newest_ids_per_group
from registry.models.monitoring import (
    CatalogueServiceGetCapabilitiesProbeResult, CatalogueServiceMonitoringRun,
    CatalogueServiceMonitoringSetting, GetCapabilitiesProbeResult,
    WebFeatureServiceGetCapabilitiesProbeResult,
    WebFeatureServiceMonitoringRun,
    WebFeatureServiceMonitoringSetting, WebMapServiceMonitoringRun,
    WebMapServiceMonitoringSetting,
    purge_expired_probe_response_artifacts)
from registry.models.service import (CatalogueService, WebFeatureService,
                                     WebMapService)
from registry.querys.alerts import newest_run
from system.models import PendingMediaDeletion
from system.retention_cleanup import run_policy
from system.retention_policies import get_policy

JSONAPI = "application/vnd.api+json"

#: far past every age bound the registry review of #1497 allows
OLD_SECONDS = 400 * 86400
#: the reviewed age bound of the three entries, in seconds
AGE_SECONDS = 30 * 86400

MONITORED_URI = "https://www.example.de/monitoring"

WMS_SERVICE_PK = "cd16cc1f-3abb-4625-bb96-fbe80dbe23e3"
#: the wfs and csw fixtures give their one service the same pk
WFS_CSW_SERVICE_PK = "9cc4889d-0cd4-4c3b-8975-58de6d30db41"

_OK = {"check_response_is_valid_xml_success": True,
       "check_response_does_contain_success": True,
       "check_response_does_not_contain_success": True}
_BAD = {"check_response_is_valid_xml_success": False}

#: one entry per concrete run model, naming everything a scenario needs:
#: the policy of #1504, the models to build rows with, and the result row
#: which decides a run's success through its failing_probe_checks
KINDS = (
    {
        "policy": "monitoring_runs_wms",
        "run_model": WebMapServiceMonitoringRun,
        "setting_model": WebMapServiceMonitoringSetting,
        "service_model": WebMapService,
        "service_pk": WMS_SERVICE_PK,
        "result_model": GetCapabilitiesProbeResult,
        "ok_flags": _OK,
        "bad_flags": _BAD,
        "run_url_name": "registry:webmapservicemonitoringrun",
    },
    {
        "policy": "monitoring_runs_wfs",
        "run_model": WebFeatureServiceMonitoringRun,
        "setting_model": WebFeatureServiceMonitoringSetting,
        "service_model": WebFeatureService,
        "service_pk": WFS_CSW_SERVICE_PK,
        "result_model": WebFeatureServiceGetCapabilitiesProbeResult,
        "ok_flags": _OK,
        "bad_flags": _BAD,
        "run_url_name": "registry:webfeatureservicemonitoringrun",
    },
    {
        "policy": "monitoring_runs_csw",
        "run_model": CatalogueServiceMonitoringRun,
        "setting_model": CatalogueServiceMonitoringSetting,
        "service_model": CatalogueService,
        "service_pk": WFS_CSW_SERVICE_PK,
        "result_model": CatalogueServiceGetCapabilitiesProbeResult,
        "ok_flags": _OK,
        "bad_flags": _BAD,
        "run_url_name": "registry:catalogueservicemonitoringrun",
    },
)

#: substrings of the guard reasons of ``holding_retention``, matched loosely
#: so the wording of a reason may be reworded without breaking a test while a
#: MISSING hold still fails
OPEN_HOLD = "run which has not closed"
NEWEST_HOLD = "newest run of the setting"
CLOSED_HOLD = "newest closed run of the setting"
FAILING_HOLD = "newest failing run of the service"
BODY_HOLD = "stored response body"


def _held_count(selection, fragment):
    """How many rows the hold whose reason contains ``fragment`` kept.

    ``select_eligible`` attributes a held row to the FIRST reason which
    matches it, so a scenario counts one hold by making that hold the only
    reader which needs the row — the tests below place their rows so each
    counted hold owns at least one row of its own.
    """
    return sum(count for reason, count in selection.protected.items()
               if fragment in reason)


def make_setting(kind, interval):
    """A monitoring setting of the fixture service of this kind."""
    return kind["setting_model"].objects.create(
        service=kind["service_model"].objects.get(pk=kind["service_pk"]),
        interval=interval)


def make_run(kind, setting, *, age_seconds=0, state="closed", failing=False):
    """One run of this kind, its whole row pair aged to ``age_seconds``.

    ``date_created`` and ``date_done`` are written by ``default=now`` and can
    only be aged through the queryset ``update``; ``state`` spells the
    terminality half of the open/closed decision:

    *   ``closed``: ``date_done`` written, process completed — or failed
        together with ``failing``, as the executor leaves a failing run;
    *   ``pending`` / ``running``: the process still reports the run, which
        alone makes it live work whatever the dates answer;
    *   ``no_date``: ``date_done`` explicitly nulled — the other half of the
        rule, a run which never closed.
    """
    run = kind["run_model"].objects.create(setting=setting)
    kind["result_model"].objects.create(
        run=run, monitored_uri=MONITORED_URI,
        **kind["bad_flags"] if failing else kind["ok_flags"])
    moment = timezone.now() - timedelta(seconds=age_seconds)
    fields = {"date_created": moment}
    if state == "no_date":
        fields["date_done"] = None
    elif state == "closed":
        fields["date_done"] = moment
    kind["run_model"].objects.filter(pk=run.pk).update(**fields)
    status = {
        "closed": ProcessStatusEnum.FAILED if failing
        else ProcessStatusEnum.COMPLETED,
        "pending": ProcessStatusEnum.PENDING,
        "running": ProcessStatusEnum.RUNNING,
        "no_date": ProcessStatusEnum.COMPLETED,
    }[state]
    BackgroundProcess.objects.filter(
        pk=run.background_process_id).update(status=status)
    run.refresh_from_db()
    return run


def seed(kind, setting, count, *, oldest_seconds=OLD_SECONDS, **kwargs):
    """``count`` runs of one setting, **oldest first**, neighbours 1 s apart.

    Index 0 is the oldest row: every caller reads the result as a time order
    — ``runs[:2]`` are the oldest, ``runs[-1]`` is the newest — and an order
    which answered them backwards would make the assertions describe the
    wrong rows while counting the right number of them.
    """
    return [make_run(kind, setting, age_seconds=oldest_seconds - index,
                     **kwargs)
            for index in range(count)]


class MonitoringRunRetentionMixin:
    """Fixture of the three kinds: the users and the services to monitor."""

    fixtures = ["test_users.json", "test_keywords.json", "test_crs.json",
                "test_wms.json", "test_wfs.json", "test_csw.json"]

    def setUp(self):
        super().setUp()
        get_user_model().objects.get_or_create(username="AnonymousUser")
        self.interval = IntervalSchedule.objects.create(
            every=1, period="days")

    def for_retention(self, kind, **overrides):
        """One choosing pass of this kind's selection with the reviewed age.

        The defaults are the fire an operator gets from the registry entry:
        age-bound, uncapped, floor of ten. A test of one guard lowers the
        floor so the guard — not the bound — is what holds the row, which is
        the difference the preview of #1499 must be able to tell apart.
        """
        defaults = dict(cutoff=timezone.now(), age_seconds=AGE_SECONDS,
                        cap=None, floor=10)
        defaults.update(overrides)
        return kind["run_model"].for_retention(**defaults)


class MonitoringRunRetentionSelectionTest(MonitoringRunRetentionMixin,
                                          TestCase):
    """The five holds and the bounds of ``MonitoringRun.for_retention``."""

    def test_expired_runs_beyond_the_floor_are_the_eligible_ones(self):
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                runs = seed(kind, setting, 12)

                selection = self.for_retention(kind)

                # the guards hold the newest row out of the countable scope,
                # so the eleven unprotected rows leave exactly one beyond the
                # floor of ten — and it is the OLDEST one, the prefix of
                # (date_created, pk)
                self.assertEqual(selection.eligible, (runs[0].pk,))
                self.assertEqual(_held_count(selection, NEWEST_HOLD), 1)
                self.assertEqual(selection.kept_by_bound, 10)
                self.assertFalse(selection.pending)

    def test_open_runs_are_never_eligible(self):
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                closed = seed(kind, setting, 5)
                # every live row is older than every closed one, so age
                # alone would have taken them all
                delayed = make_run(  # dispatched or delayed probes
                    kind, setting, age_seconds=OLD_SECONDS - 5,
                    state="pending")
                retrying = make_run(  # a failed probe inside its retry window
                    kind, setting, age_seconds=OLD_SECONDS - 6,
                    state="running", failing=True)
                never_closed = make_run(  # the date_done half of the rule
                    kind, setting, age_seconds=OLD_SECONDS - 7,
                    state="no_date")

                selection = self.for_retention(kind, floor=0)

                for live in (delayed, retrying, never_closed):
                    self.assertNotIn(live.pk, selection.eligible)
                self.assertEqual(_held_count(selection, OPEN_HOLD), 3)
                # of the four rows no reader holds, the oldest three go —
                # the newest one is what a scope always keeps for itself
                self.assertEqual(
                    set(selection.eligible), {row.pk for row in closed[:3]})

    def test_readers_hold_their_newest_rows_whatever_the_age(self):
        """The whole table is ancient; the three reader rows still stand."""
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                older = seed(kind, setting, 4)
                #: the only failing row, of a service monitored for 400 days
                #: and left alone since — its newest failure IS the alert
                failing = make_run(kind, setting,
                                   age_seconds=OLD_SECONDS - 4, failing=True)
                newest = make_run(kind, setting,
                                  age_seconds=OLD_SECONDS - 5)

                selection = self.for_retention(kind, floor=0)

                self.assertNotIn(failing.pk, selection.eligible)
                self.assertNotIn(newest.pk, selection.eligible)
                self.assertEqual(_held_count(selection, NEWEST_HOLD), 1)
                self.assertEqual(_held_count(selection, FAILING_HOLD), 1)
                # three of the four unheld old rows go, the fourth is the
                # row every scope keeps for itself
                self.assertEqual(
                    set(selection.eligible), {row.pk for row in older[:3]})
                # and the alert itself answers the held row, not a healthy
                # silence the fire would have manufactured: the held row IS
                # what registry/querys/alerts.py names as the newest failure,
                # read the way the alerts read it — as the correlated
                # subquery of the service, never as a standalone queryset
                alerted_run = kind["service_model"].objects.filter(
                    pk=kind["service_pk"]).annotate(
                        alert_newest_failing_run=Subquery(
                            newest_run(
                                kind["run_model"],
                                failing=True).values("pk")[:1])
                    ).values_list("alert_newest_failing_run", flat=True).get()
                self.assertEqual(alerted_run, failing.pk)

    def test_schedule_warnings_hold_the_newest_closed_run(self):
        """With the newest run still open, the closed newest is a second row."""
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                older = seed(kind, setting, 3)
                newest_closed = older[-1]
                make_run(kind, setting, age_seconds=OLD_SECONDS - 3,
                         state="pending")

                selection = self.for_retention(kind, floor=0)

                self.assertTrue(
                    kind["run_model"].objects.filter(
                        pk=newest_closed.pk).exists())
                self.assertNotIn(newest_closed.pk, selection.eligible)
                self.assertEqual(_held_count(selection, CLOSED_HOLD), 1)
                self.assertEqual(_held_count(selection, OPEN_HOLD), 1)
                # of the two rows no reader holds, only the oldest can go:
                # a scope always keeps one row for itself
                self.assertEqual(
                    selection.eligible, (older[0].pk,))

    def test_cap_bounds_fresh_rows_and_age_never_frees_the_floor(self):
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                fresh = seed(kind, setting, 5, oldest_seconds=10)
                # fresh rows and no age bound: only the count reaches them,
                # and it takes exactly everything past the newest two of the
                # four rows no reader holds
                by_cap = self.for_retention(
                    kind, age_seconds=None, cap=2, floor=1)
                self.assertEqual(
                    set(by_cap.eligible), {fresh[0].pk, fresh[1].pk})

                # the aged rows live in a second setting: the floor shields
                # the newest rows OF ITS SCOPE, so they have to be expired
                # too — fresh rows in the same scope would shield nothing
                aged_setting = make_setting(kind, self.interval)
                aged = seed(kind, aged_setting, 6)
                # every row expired, but the floor of three stays: of the
                # five unheld rows the two oldest leave, three are kept
                by_age = self.for_retention(kind, floor=3)
                self.assertEqual(
                    set(by_age.eligible), {row.pk for row in aged[:2]})
                # both scopes are counted once: the fresh one keeps its four
                # unheld rows to itself, the aged one keeps its floor
                self.assertEqual(by_age.kept_by_bound, 7)
                self.assertFalse(by_age.pending)

    def test_batch_is_bounded_over_scopes_and_honors_the_limit(self):
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                first = make_setting(kind, self.interval)
                second = make_setting(kind, self.interval)
                old_first = seed(kind, first, 12)
                old_second = seed(kind, second, 12)

                # the fire walks the scopes in scope order — the setting's
                # uuid — so the expectation names the scopes by that order,
                # not by the order of their creation
                runs_by_setting = {first.pk: old_first, second.pk: old_second}
                scopes = sorted([first.pk, second.pk])

                bounded = self.for_retention(kind, limit=1)
                self.assertEqual(
                    bounded.eligible, (runs_by_setting[scopes[0]][0].pk,))
                self.assertTrue(bounded.pending)
                self.assertEqual(bounded.scopes_visited, 1)
                self.assertEqual(bounded.scopes_total, 2)

                # the next scope page answers its own oldest row, not a
                # repeat of the first page
                page_two = self.for_retention(
                    kind, limit=1, scope_offset=bounded.scopes_visited)
                self.assertEqual(len(page_two.eligible), 1)
                self.assertNotIn(page_two.eligible[0], bounded.eligible)
                self.assertIn(
                    page_two.eligible[0],
                    [row.pk for row in runs_by_setting[scopes[1]]])

    def test_deleted_setting_leaves_no_scope_behind(self):
        """Cascade (#1484) retires the scope; the fire reads on unaffected."""
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                first = make_setting(kind, self.interval)
                second = make_setting(kind, self.interval)
                keep = seed(kind, first, 12)
                gone = seed(kind, second, 12)
                second.delete()

                self.assertFalse(
                    kind["run_model"].objects.filter(
                        pk__in=[row.pk for row in gone]).exists())
                selection = self.for_retention(kind)
                self.assertEqual(selection.scopes_total, 1)
                self.assertEqual(selection.eligible, (keep[0].pk,))

    def test_the_window_rule_is_one_ranked_statement(self):
        """The holds rank per group by a window, not by per-row reads."""
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                sql = str(_newest_ids_per_group(
                    kind["run_model"].objects.all(), "setting").query)
                self.assertIn("row_number", sql.lower())
                self.assertIn("partition by", sql.lower())

    def test_selection_read_is_bounded_by_the_budget_not_the_cardinality(self):
        """12 rows and 60 rows of a scope answer with the same statements."""
        kind = KINDS[0]
        setting = make_setting(kind, self.interval)
        moment = timezone.now() - timedelta(seconds=OLD_SECONDS)
        # bulk_create bypasses save(): no background process per row and no
        # dispatch — these rows are closed by their written date_done alone
        # and are only ever counted by the selection, never read as instances
        kind["run_model"].objects.bulk_create(
            [kind["run_model"](setting=setting, date_created=moment,
                               date_done=moment)
             for _ in range(70)])

        def selection_statements(keep):
            kind["run_model"].objects.exclude(
                pk__in=list(kind["run_model"].objects.values_list(
                    "pk", flat=True)[:keep])).delete()
            with CaptureQueriesContext(connection) as captured:
                self.for_retention(kind)
            return len(captured.captured_queries)

        many = selection_statements(60)
        few = selection_statements(12)
        self.assertGreater(many, 0)
        self.assertEqual(many, few)


@override_settings(RETENTION_CLEANUP_ENABLED=True)
class MonitoringRunRetentionFireTest(MonitoringRunRetentionMixin, TestCase):
    """The executing fire of #1499 over the run tables of #1504."""

    def fire(self, kind, *, execute=True, enabled=True, **overrides):
        """One fire of this kind's registry entry, reviewed bounds intact."""
        policy = get_policy(kind["policy"])
        if enabled:
            # the shipped entries are preview-only; a test of the executing
            # path is the operator's opt-in, spelled the way #1499 spells it
            policy = policy.narrowed(enabled=True, **overrides)
        with CaptureQueriesContext(connection) as captured:
            summary = run_policy(policy, execute=execute)
        summary["_queries"] = len(captured.captured_queries)
        return summary

    def test_fire_takes_expired_runs_and_keeps_the_readers_rows(self):
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                runs = seed(kind, setting, 11)
                # the newest row of the whole scope: its failure IS the
                # alert state of the service, so it stands outside the count
                failing = make_run(kind, setting,
                                   age_seconds=OLD_SECONDS - 11, failing=True)
                result_model = kind["result_model"]
                results_before = {
                    row.pk: result_model.objects.filter(run=row).count()
                    for row in runs}

                summary = self.fire(kind)

                self.assertEqual(summary["mode"], "execute")
                self.assertTrue(summary["enabled"])
                self.assertEqual(summary["failures"], [])
                # the newest row and the failure stand, ten old rows are the
                # floor, so exactly the oldest of the eleven leaves
                self.assertEqual(summary["rows_deleted"], 1)
                self.assertFalse(kind["run_model"].objects.filter(
                    pk=runs[0].pk).exists())
                # results leave WITH the run and never apart from it
                self.assertEqual(
                    result_model.objects.filter(run_id=runs[0].pk).count(), 0)
                for row in runs[1:]:
                    self.assertEqual(
                        result_model.objects.filter(run=row).count(),
                        results_before[row.pk])
                # no fabricated health: the kept rows answer exactly what
                # they answered before the fire
                successful = dict(kind["run_model"].objects
                                  .with_is_successful()
                                  .values_list("pk", "success"))
                self.assertFalse(successful[failing.pk])
                for row in runs[1:]:
                    self.assertTrue(successful[row.pk])
                # the fire registers no media intent of its own: the run row
                # names no file — bodies go with the sweep of #682 first
                self.assertEqual(PendingMediaDeletion.objects.count(), 0)

                # repeatable: a second fire over an unchanged table is quiet
                again = self.fire(kind)
                self.assertEqual(again["rows_deleted"], 0)

    def test_disabled_policy_and_preview_take_nothing(self):
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                seed(kind, setting, 12)

                # the shipped entry: an executing call under a policy the
                # registry does not deem enabled is refused, and says why
                skipped = self.fire(kind, execute=True, enabled=False)
                self.assertEqual(skipped["rows_deleted"], 0)
                self.assertEqual(skipped["continuation"], "skipped")
                self.assertEqual(skipped["selected"], 0)
                self.assertEqual(kind["run_model"].objects.count(), 12)

                # the preview of the same disabled policy predicts the fire:
                # the one row beyond the floor, and nothing goes
                preview = self.fire(kind, execute=False, enabled=False)
                self.assertEqual(preview["mode"], "preview")
                self.assertEqual(preview["selected"], 1)
                self.assertEqual(kind["run_model"].objects.count(), 12)

    def test_live_work_survives_the_fire(self):
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                runs = seed(kind, setting, 12)
                pending = make_run(kind, setting,
                                   age_seconds=OLD_SECONDS - 20,
                                   state="pending")
                retrying = make_run(kind, setting,
                                    age_seconds=OLD_SECONDS - 21,
                                    state="running", failing=True)

                summary = self.fire(kind)

                self.assertEqual(summary["failures"], [])
                # twelve old closed rows stand guard-free past the newest
                # one: eleven over the floor of ten, the oldest taken
                self.assertEqual(summary["rows_deleted"], 1)
                self.assertFalse(kind["run_model"].objects.filter(
                    pk=runs[0].pk).exists())
                for live in (pending, retrying):
                    self.assertTrue(kind["run_model"].objects.filter(
                        pk=live.pk).exists())

    def test_run_list_answers_the_kept_rows_in_a_stable_order(self):
        """The JSON:API read after a fire: kept rows only, stable ordering."""
        kind = KINDS[0]
        user = get_user_model().objects.create_superuser(
            username="retention-api", password="test")
        client = APIClient()
        client.force_authenticate(user)
        client.credentials(HTTP_ACCEPT=JSONAPI)
        setting = make_setting(kind, self.interval)
        seed(kind, setting, 12)

        self.fire(kind)

        url = reverse(f"{kind['run_url_name']}-list")
        # the documented contract of the list (#944): the client names the
        # sort term and the page size — the endpoint has no default ordering
        # and answers the global page size of 10
        query = {"sort": "-date_created", "page[size]": "100"}
        first = json.loads(client.get(url, query).content)
        second = json.loads(client.get(url, query).content)
        self.assertEqual(first["data"], second["data"])
        kept = list(kind["run_model"].objects.with_is_successful().order_by(
            "setting", "-date_created").values_list("pk", "success"))
        self.assertEqual([row["id"] for row in first["data"]],
                         [str(pk) for pk, _ in kept])
        # every kept row still answers its own success — the fire took rows,
        # it did not rewrite what the remaining ones say
        self.assertTrue(all(success for _, success in kept))
        self.assertTrue(all(row["attributes"]["success"]
                            for row in first["data"]))


class MonitoringRunArtifactHoldTest(MonitoringRunRetentionMixin, TestCase):
    """The ordering contract of #1501: the body goes before the row may go."""

    def setUp(self):
        super().setUp()
        media = mkdtemp()
        self.addCleanup(rmtree, media, True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)

    def body_scenario(self, kind, setting, *, age_seconds=OLD_SECONDS):
        """``(body_run, result, middle, fresh)`` with a stored body on the run.

        Ages oldest first: the body run, then the two plain middle rows, then
        the fresh one. The middle rows are what makes the hold observable:
        without the hold the eligible prefix starts AT the body run, with it
        the prefix starts one row later. The fresh row takes the reader holds
        so the counted reason for the body run is the body, not a newest.
        """
        body_run = make_run(kind, setting, age_seconds=age_seconds)
        result = kind["result_model"].objects.get(run=body_run)
        result.response_body = ContentFile(b"<xml/>", name="response")
        result.save()
        #: the sweep decides over the RESULT's date, so the body is as old
        #: as its run — which is exactly the state a stalled sweep leaves
        kind["result_model"].objects.filter(pk=result.pk).update(
            date_created=timezone.now() - timedelta(seconds=age_seconds))
        middle = seed(kind, setting, 2, oldest_seconds=age_seconds - 5)
        fresh = make_run(kind, setting)
        return body_run, result, middle, fresh

    def test_a_stored_body_holds_the_run_until_the_sweep_has_come(self):
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                body_run, result, middle, _fresh = self.body_scenario(
                    kind, setting)

                held = self.for_retention(kind, floor=0)
                self.assertNotIn(body_run.pk, held.eligible)
                # of the two unheld middle rows only the older can go — the
                # always-kept row of the scope is the younger one
                self.assertEqual(set(held.eligible), {middle[0].pk})
                self.assertEqual(_held_count(held, BODY_HOLD), 1)

                purged = purge_expired_probe_response_artifacts(
                    retention_days=30)
                self.assertGreaterEqual(purged["purged"], 1)
                result.refresh_from_db()
                self.assertFalse(bool(result.response_body.name))

                freed = self.for_retention(kind, floor=0)
                self.assertEqual(
                    set(freed.eligible), {body_run.pk, middle[0].pk})

    def test_a_body_the_storage_lost_still_gives_the_row_back(self):
        """#1150 through the retention lens: a missing file guards nothing."""
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                body_run, result, middle, _fresh = self.body_scenario(
                    kind, setting)
                default_storage.delete(result.response_body.name)

                # the hold is on the NAME the row carries, not on the bytes:
                # until the sweep has looked, the row waits
                self.assertNotIn(
                    body_run.pk, self.for_retention(kind, floor=0).eligible)

                purge_expired_probe_response_artifacts(retention_days=30)
                result.refresh_from_db()
                self.assertFalse(bool(result.response_body.name))
                self.assertIn(
                    body_run.pk,
                    self.for_retention(kind, floor=0).eligible)

    def test_retention_days_zero_keeps_bodies_and_therefore_rows(self):
        """The documented consequence: keep-forever holds its run forever."""
        for kind in KINDS:
            with self.subTest(service=kind["run_model"].__name__):
                setting = make_setting(kind, self.interval)
                #: the oldest row of the scope — older even than the twelve
                #: seeded ones — so an unchecked fire would take it as the
                #: first of its prefix
                body_run, _result, _middle, _fresh = self.body_scenario(
                    kind, setting, age_seconds=OLD_SECONDS + 100)
                #: enough unheld rows to lift the fire over the floor of ten:
                #: four of them are fire material, and one more would be the
                #: body run if the hold did not stand
                seed(kind, setting, 12, oldest_seconds=OLD_SECONDS)

                purged = purge_expired_probe_response_artifacts(
                    retention_days=0)
                self.assertEqual(purged["purged"], 0)

                fire = self.fire_for_artifact(kind)
                self.assertEqual(fire["rows_deleted"], 4)
                self.assertTrue(kind["run_model"].objects.filter(
                    pk=body_run.pk).exists())

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def fire_for_artifact(self, kind):
        """One executing fire of this kind's entry (opt-in spelled here)."""
        return run_policy(get_policy(kind["policy"]).narrowed(enabled=True),
                          execute=True)
