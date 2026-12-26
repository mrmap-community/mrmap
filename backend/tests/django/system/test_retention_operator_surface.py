"""The operator surface of #1499: the command, the beat task, the schedule row.

The executor of :mod:`system.retention_cleanup` is the engine; what these tests
hold to is the three things an operator actually touches, because each of them
is a place where a destructive feature can leak:

*   **the command reports without asking** — ``run_retention_policies`` with no
    argument runs the preview, which is the path an operator is supposed to run
    first, so "preview takes nothing" is asserted here as well as in the
    executor's tests;
*   **deleting needs both switches** — ``--execute`` is one half and the
    registry's own ``enabled`` state the other, so a command line cannot open a
    policy the review kept closed, and a gated policy cannot be forced open at
    all;
*   **the schedule respects the opt-in** — the beat row exists only while
    ``RETENTION_CLEANUP_ENABLED`` is on, an operator's own cadence survives a
    migrate, and the task answers ``disabled`` without a query when the feature
    is off.

The command's ``call_command`` runs against the test database like everything
else here; the JSON output is asserted rather than the coloured text, because a
log store reads the former and a human reads the latter off the same report.
"""

import json
import uuid
from contextlib import contextmanager
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from django_celery_beat.models import IntervalSchedule, PeriodicTask

from registry.enums.harvesting import HarvestingPhaseEnum as Phase
from registry.models.harvest import HarvestingJob, HarvestingLog
from registry.models.service import CatalogueService
from system.apps import (RETENTION_CLEANUP_TASK_NAME,
                         create_retention_cleanup_task)
from system.models import CeleryTaskAttempt
from system.retention_policies import (RetentionPolicyError, get_policy,
                                       policy_ids)
from system.tasks import run_retention_policies
from tests.django.system.test_retention_cleanup import raising_selector

ATTEMPTS = "celery_task_attempts"
LOGS = "harvesting_logs"


@contextmanager
def reviewed_registry(policy_id, **overrides):
    """The registry with one *reviewed* entry narrowed, for counting tests.

    The operator bounds of the command may only narrow a policy, never loosen
    the reviewed cap or the protected floor — that is #1497's rule, and the
    tests which need a small cap and a floor of 0 must therefore change what was
    reviewed, not what was typed. The four names patched here are the whole of
    what the command, the executor and the registry read of the entries, so the
    narrowed tuple is what every one of them sees.
    """
    from system import retention_cleanup
    from system import retention_policies
    from system.retention_policies import RetentionPolicyError

    narrowed = tuple(
        entry.narrowed(**overrides) if entry.id == policy_id else entry
        for entry in retention_policies.RETENTION_POLICIES)
    keyed = {entry.id: entry for entry in narrowed}

    def lookup(unknown_id):
        try:
            return keyed[unknown_id]
        except KeyError:
            raise RetentionPolicyError(f"unknown retention policy {unknown_id}")

    with mock.patch.object(retention_policies, "RETENTION_POLICIES", narrowed), \
            mock.patch.dict(retention_policies._BY_ID, keyed, clear=True), \
            mock.patch.object(retention_cleanup, "policies",
                              return_value=narrowed), \
            mock.patch.object(retention_cleanup, "get_policy", lookup):
        yield narrowed


def attempt(*, queue="celery", age_seconds=0, outcome="success"):
    """One attempt row whose ``recorded_at`` is ``age_seconds`` old."""
    moment = timezone.now() - timedelta(seconds=age_seconds)
    row = CeleryTaskAttempt.objects.create(
        task_id=str(uuid.uuid4()), attempt_no=0,
        task_name="tests.django.system.retention", queue=queue,
        started_at=moment,
        finished_at=moment if outcome else None,
        active_seconds=1.0 if outcome else None, outcome=outcome)
    CeleryTaskAttempt.objects.filter(pk=row.pk).update(recorded_at=moment)
    return row


class CommandSurfaceMixin:
    """Reads of the management command, shared by its three test classes.

    ``call_command`` returns what ``handle()`` returns, which is how the exit
    class an operator's cron line sees is asserted. A refusal goes the other
    half of the same contract: ``CommandError`` is what ``manage.py`` turns into
    exit code 1, so a refused run is read with :meth:`expect_failure`.
    """

    def run_command(self, *args, **kwargs):
        out = StringIO()
        status = call_command("run_retention_policies", *args, stdout=out,
                              stderr=StringIO(), **kwargs)
        return status, out.getvalue()

    def expect_failure(self, *args, **kwargs):
        """The report of a refused run, and the reason it was refused.

        The reason comes off the exception, not off ``stderr``: only
        ``execute()`` of the CLI prints a command error to the terminal,
        ``call_command`` hands it to the caller instead. Asserting on the stream
        here would pass on a stream the library never fills on this path.
        """
        out = StringIO()
        with self.assertRaises(CommandError) as caught:
            call_command("run_retention_policies", *args, stdout=out,
                         stderr=StringIO(), **kwargs)
        return out.getvalue(), str(caught.exception)


class CommandPreviewTests(CommandSurfaceMixin, TestCase):
    """The default path: the numbers of a fire, and none of its effects."""

    def test_the_default_run_is_a_preview(self):
        rows = [attempt(age_seconds=100_000 + index) for index in range(6)]
        with reviewed_registry(ATTEMPTS, max_per_scope=1, protected_min=0):
            status, output = self.run_command("--policy", ATTEMPTS, "--enable",
                                              ATTEMPTS, "--json")
        self.assertEqual(status, 0)
        report = json.loads(output)
        self.assertEqual(report["mode"], "preview")
        self.assertEqual(report["rows_deleted"], 0)
        self.assertEqual(report["policies"][0]["would_delete"], 5)
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    def test_a_policy_which_is_not_enabled_is_answered_rather_than_left_out(self):
        # the operator asked "what would retention do", and a policy which may
        # not act is still answered: its numbers to weigh and the reason it
        # takes nothing, in the same entry. ``continuation`` answers how far the
        # look got and is deliberately not the opt-in field
        [attempt(age_seconds=100_000 + index) for index in range(3)]
        status, output = self.run_command("--policy", ATTEMPTS, "--json")
        self.assertEqual(status, 0)
        entry = json.loads(output)["policies"][0]
        self.assertEqual(entry["continuation"], "done")
        self.assertIn("RETENTION_CLEANUP_ENABLED is off", entry["skipped"])

    def test_the_registry_answers_for_every_declared_policy(self):
        _, output = self.run_command("--json")
        self.assertEqual([entry["policy"] for entry in
                          json.loads(output)["policies"]], list(policy_ids()))

    def test_the_bounds_and_the_reasons_reach_the_report(self):
        [attempt(age_seconds=100_000 + index) for index in range(6)]
        attempt(age_seconds=100_000, outcome="")
        with reviewed_registry(ATTEMPTS, max_per_scope=1, protected_min=0):
            _, output = self.run_command("--policy", ATTEMPTS, "--enable",
                                         ATTEMPTS, "--json")
        entry = json.loads(output)["policies"][0]
        self.assertEqual(entry["max_per_scope"], 1)
        self.assertEqual(entry["protected_total"], 1)
        self.assertEqual(len(entry["protected"]), 1)
        self.assertIn("attempt without an end",
                      list(entry["protected"])[0])

    def test_a_pinned_cutoff_answers_twice_with_the_same_numbers(self):
        # the repeatability the acceptance list asks for, at the operator's own
        # command line: two reports over a quiet database agree exactly
        [attempt(age_seconds=100_000 + index) for index in range(4)]
        pinned = "2026-01-01T00:00:00+00:00"
        with reviewed_registry(ATTEMPTS, max_per_scope=1, protected_min=0):
            first = json.loads(self.run_command(
                "--policy", ATTEMPTS, "--enable", ATTEMPTS,
                "--cutoff", pinned, "--json")[1])
            second = json.loads(self.run_command(
                "--policy", ATTEMPTS, "--enable", ATTEMPTS,
                "--cutoff", pinned, "--json")[1])
        self.assertEqual(first["cutoff"], second["cutoff"])
        self.assertEqual([entry["selected"] for entry in first["policies"]],
                         [entry["selected"] for entry in second["policies"]])

    def test_an_unknown_policy_is_exit_one(self):
        _report, reason = self.expect_failure("--policy", "nope")
        self.assertIn("nope", reason)

    def test_a_broken_registry_is_exit_one(self):
        with mock.patch("system.management.commands.run_retention_policies"
                        ".validate_registry",
                        return_value=["policy x: no model a.B"]):
            _report, reason = self.expect_failure()
        self.assertIn("does not answer", reason)

    def test_a_failing_policy_is_exit_one(self):
        # a scheduled operator run has to notice, so the exit class answers the
        # question that was asked rather than pretending the database was fine,
        # and the report of the fire which failed is still printed for whoever
        # reads the mail cron sends
        [attempt(age_seconds=100_000 + index) for index in range(3)]
        from django.db import DatabaseError
        with reviewed_registry(ATTEMPTS, max_per_scope=1, protected_min=0), \
                mock.patch.object(
                    CeleryTaskAttempt, "for_retention",
                    new=raising_selector(DatabaseError("connection lost"))):
            output, reason = self.expect_failure("--policy", ATTEMPTS,
                                                 "--enable", ATTEMPTS,
                                                 "--json")
        self.assertTrue(json.loads(output)["policies"][0]["failures"])
        self.assertIn(ATTEMPTS, reason)

    def test_the_human_view_names_the_bounds_and_the_reasons(self):
        [attempt(age_seconds=100_000 + index) for index in range(4)]
        attempt(age_seconds=100_000, outcome="")
        with reviewed_registry(ATTEMPTS, max_per_scope=1, protected_min=0):
            _, output = self.run_command("--policy", ATTEMPTS, "--enable",
                                         ATTEMPTS)
        self.assertIn("would delete", output)
        self.assertIn("kept", output)
        self.assertIn("attempt without an end", output)
        self.assertIn("continuation", output)

    def test_a_skipped_policy_prints_its_reason(self):
        # the human view of a policy which may not act names the policy and the
        # reason, next to the numbers it would have used
        [attempt(age_seconds=100_000 + index) for index in range(3)]
        _, output = self.run_command("--policy", LOGS)
        self.assertIn(LOGS, output)
        self.assertIn("may not act", output)
        self.assertIn("RETENTION_CLEANUP_ENABLED is off", output)


class CommandRegistryListTests(TestCase):
    """``--list``: the registry as an operator sees it, before touching it."""

    def test_every_policy_is_named_with_its_state(self):
        out = StringIO()
        status = call_command("run_retention_policies", "--list", stdout=out)
        self.assertEqual(status, 0)
        text = out.getvalue()
        for policy_id in policy_ids():
            self.assertIn(policy_id, text)
        # both shipped entries are preview-only, and the listing says so
        self.assertIn("preview-only", text)

    def test_listing_needs_no_database_work(self):
        with self.assertNumQueries(0):
            call_command("run_retention_policies", "--list", stdout=StringIO())


class CommandGateTests(CommandSurfaceMixin, TestCase):
    """The two switches, and what a command line may never do."""

    def test_execute_without_the_deployment_switch_takes_nothing(self):
        # the operator asked for deletion here, and the registry still decides:
        # both shipped policies are disabled, so the answer is a skip and a
        # database which did not lose a row
        rows = [attempt(age_seconds=100_000 + index) for index in range(6)]
        out = StringIO()
        call_command("run_retention_policies", "--policy", ATTEMPTS,
                     "--execute", "--json", stdout=out)
        report = json.loads(out.getvalue())
        self.assertEqual(report["rows_deleted"], 0)
        self.assertEqual(report["policies"][0]["continuation"], "skipped")
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_execute_deletes_only_what_the_bounds_allow(self):
        # ages DECREASE with the index, so the list reads oldest first and
        # ``kept[-2:]`` really are the two newest rows of the queue — the two
        # the cap of 2 protects. An increasing age asked for the two oldest
        kept = [attempt(age_seconds=100_000 - index) for index in range(5)]
        out = StringIO()
        with reviewed_registry(ATTEMPTS, max_per_scope=2, protected_min=0):
            status = call_command(
                "run_retention_policies", "--policy", ATTEMPTS, "--enable",
                ATTEMPTS, "--execute", "--json",
                stdout=out, stderr=StringIO())
        self.assertEqual(status, 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["mode"], "execute")
        self.assertEqual(report["rows_deleted"], 3)
        self.assertEqual(
            set(CeleryTaskAttempt.objects.values_list("pk", flat=True)),
            {row.pk for row in kept[-2:]})

    def test_a_gated_policy_cannot_be_forced_open(self):
        # an operator opts a reviewed policy in; they do not answer a normative
        # question of #1497 by typing a flag
        rows = [attempt(age_seconds=100_000 + index) for index in range(6)]
        _report, reason = self.expect_failure("--policy", LOGS, "--enable",
                                              LOGS)
        self.assertIn("unanswered decision", reason)
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    def test_the_opt_in_does_not_reach_the_registry(self):
        # ``--enable`` is a value for one run: the module-level registry, which
        # is reviewed content, has to answer the same afterwards
        attempt(age_seconds=100_000)
        call_command("run_retention_policies", "--policy", ATTEMPTS,
                     "--enable", ATTEMPTS, stdout=StringIO(),
                     stderr=StringIO())
        self.assertFalse(get_policy(ATTEMPTS).enabled)
        self.assertFalse(get_policy(ATTEMPTS).is_enabled)

    def test_an_operator_bound_which_would_empty_a_scope_is_refused(self):
        # ``--max-per-scope 0`` is #1497's floor question, not a licence to
        # empty a scope: answered with an error, never silently rounded up
        [attempt(age_seconds=100_000 + index) for index in range(6)]
        _report, reason = self.expect_failure("--policy", ATTEMPTS,
                                              "--enable", ATTEMPTS,
                                              "--max-per-scope", "0")
        self.assertIn("at least", reason)
        self.assertEqual(CeleryTaskAttempt.objects.count(), 6)

    def test_an_operator_bound_never_loosens_the_reviewed_floor(self):
        # the reviewed floor of 100 rows per queue outranks any number typed
        # here, so the fire reports its bounds and takes nothing
        [attempt(age_seconds=100_000 + index) for index in range(6)]
        out = StringIO()
        call_command("run_retention_policies", "--policy", ATTEMPTS, "--enable",
                     ATTEMPTS, "--max-per-scope", "1", "--protected-min", "0",
                     "--json", stdout=out, stderr=StringIO())
        entry = json.loads(out.getvalue())["policies"][0]
        self.assertEqual(entry["protected_min"], 100)
        self.assertEqual(entry["selected"], 0)
        self.assertEqual(CeleryTaskAttempt.objects.count(), 6)


class BeatTaskTests(TestCase):
    """The beat seam: no fire without the switch, and a bounded log line."""

    @override_settings(RETENTION_CLEANUP_ENABLED=False)
    def test_a_fire_without_the_switch_answers_disabled_and_asks_nothing(self):
        # the whole body of the task in practice: a deployment which never opted
        # in pays no query per fire
        with self.assertNumQueries(0):
            answer = run_retention_policies.run()
        self.assertEqual(answer["status"], "disabled")

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_a_fire_with_no_enabled_policy_also_answers_disabled(self):
        # the shipped registry has no enabled policy, so even with the
        # deployment switch on the answer is the same and the database is asked
        # nothing
        with self.assertNumQueries(0):
            answer = run_retention_policies.run()
        self.assertEqual(answer["status"], "disabled")

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_the_fire_narrows_to_what_the_caller_asks_and_the_registry_allows(self):
        # the fire is the intersection of what was asked for and what the
        # registry deems enabled — an argument is never a licence
        with reviewed_registry(ATTEMPTS, enabled=True), \
                mock.patch("system.retention_cleanup.execute",
                           return_value={"policies": [], "rows_deleted": 0,
                                         "mode": "execute"}) as fired:
            asked_for_other = run_retention_policies.run(policy=LOGS)
            self.assertEqual(asked_for_other["status"], "skipped")
            fired.assert_not_called()
            run_retention_policies.run(policy=ATTEMPTS)
            fired.assert_called_once_with((ATTEMPTS,))

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_a_broken_registry_is_reported_not_raised(self):
        # the beat row has to survive a config error so the operator sees it in
        # the next fire rather than losing the schedule
        with reviewed_registry(ATTEMPTS, enabled=True), \
                mock.patch("system.retention_cleanup.execute",
                           side_effect=RetentionPolicyError("no model a.B")):
            answer = run_retention_policies.run()
        self.assertEqual(answer["status"], "error")
        self.assertIn("no model a.B", answer["reason"])

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_a_fire_reports_what_it_deleted(self):
        [attempt(age_seconds=100_000 + index) for index in range(9)]
        with reviewed_registry(ATTEMPTS, enabled=True, max_per_scope=2,
                               protected_min=0):
            answer = run_retention_policies.run()
        self.assertEqual(answer["rows_deleted"], 7)
        self.assertEqual(CeleryTaskAttempt.objects.count(), 2)


class ScheduleRegistrationTests(TestCase):
    """The beat row: created on opt-in, removed on opt-out, edits preserved."""

    def row(self):
        return PeriodicTask.objects.filter(
            name=RETENTION_CLEANUP_TASK_NAME).first()

    def fire_receiver(self):
        create_retention_cleanup_task(sender=None)

    @override_settings(RETENTION_CLEANUP_ENABLED=False)
    def test_no_row_while_the_switch_is_off(self):
        self.fire_receiver()
        self.assertIsNone(self.row())

    @override_settings(RETENTION_CLEANUP_ENABLED=False)
    def test_switching_off_removes_our_row_only(self):
        with override_settings(RETENTION_CLEANUP_ENABLED=True):
            self.fire_receiver()
        self.assertIsNotNone(self.row())
        operator_row = PeriodicTask.objects.create(
            name="operator's own retention row",
            task="system.tasks.run_retention_policies",
            interval=IntervalSchedule.objects.create(every=7,
                                                     period=IntervalSchedule.MINUTES))
        self.fire_receiver()
        self.assertIsNone(self.row())
        self.assertTrue(PeriodicTask.objects.filter(
            pk=operator_row.pk).exists())

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_the_row_is_created_once_and_its_task_is_the_named_one(self):
        self.fire_receiver()
        self.fire_receiver()
        rows = PeriodicTask.objects.filter(name=RETENTION_CLEANUP_TASK_NAME)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().task,
                         "system.tasks.run_retention_policies")

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_an_operators_cadence_survives_a_migrate(self):
        # "schedule registration idempotent and preserve operator edits": the
        # row is keyed by its name, so the interval an operator chose over the
        # api is not reset by the next migrate
        self.fire_receiver()
        row = self.row()
        row.interval = IntervalSchedule.objects.create(
            every=15, period=IntervalSchedule.MINUTES)
        row.save()
        self.fire_receiver()
        self.row().refresh_from_db()
        self.assertEqual(self.row().interval.every, 15)

    @override_settings(RETENTION_CLEANUP_ENABLED=True,
                       RETENTION_CLEANUP_INTERVAL_MINUTES=6)
    def test_the_default_cadence_comes_from_the_setting(self):
        self.fire_receiver()
        self.assertEqual(self.row().interval.every, 6)
        self.assertEqual(self.row().interval.period,
                         IntervalSchedule.MINUTES)


@override_settings(RETENTION_CLEANUP_ENABLED=True)
class HarvestingLogGuardTests(TestCase):
    """The domain guards of the second shipped policy, where they live.

    The policy of ``registry.HarvestingLog`` is gated by an unanswered decision
    of #1497, so it will not delete anything; that is precisely why its guards
    are asserted here rather than deferred — they are the only reason a future
    opt-in is safe, and the preview an operator reads before that opt-in is
    built from their counts.
    """

    @classmethod
    def setUpTestData(cls):
        from registry.models.metadata import MetadataContact
        contact = MetadataContact.objects.create(name="retention contact")
        cls.service = CatalogueService.objects.create(
            id=str(uuid.uuid4()), title="Catalogue", version=202, origin=1,
            service_url="https://example.com/csw", metadata_contact=contact,
            service_contact=contact)

    def job(self, **overrides):
        job = HarvestingJob.objects.create(
            service=self.service, total_records=0,
            phase=overrides.pop("phase", Phase.COMPLETED),
            done_at=timezone.now())
        for key, value in overrides.items():
            setattr(job, key, value)
            job.save()
        return job

    def log(self, job, *, age_seconds=100_000, level=3, kind=None,
            description="page fetched"):
        moment = timezone.now() - timedelta(seconds=age_seconds)
        row = HarvestingLog.objects.create(
            harvesting_job=job, timestamp=moment, level=level, kind=kind,
            description=description)
        HarvestingLog.objects.filter(pk=row.pk).update(timestamp=moment)
        return row

    def select(self, **overrides):
        kwargs = dict(cutoff=timezone.now(), age_seconds=3600, cap=1, floor=0)
        kwargs.update(overrides)
        return HarvestingLog.for_retention(**kwargs)

    def test_the_routine_line_of_a_closed_run_is_eligible(self):
        # the baseline the four guards below are measured against: with nothing
        # guarding it, the oldest line of a closed run is what the bounds reach.
        # Both lines of ONE run — the scope is the run, and the newest row of a
        # scope always stays, so a second run would answer nothing at all
        job = self.job()
        oldest = self.log(job)
        self.log(job)
        self.assertEqual(self.select().eligible, (oldest.pk,))

    def test_a_line_of_a_run_which_has_not_closed_stays(self):
        # ABORT is the request to stop, not a closed phase: a run carrying it is
        # still winding down and its lines are live work
        for phase in (Phase.ABORT, Phase.RECORDS_TO_DB):
            with self.subTest(phase=phase):
                HarvestingLog.objects.all().delete()
                row = self.log(self.job(phase=phase))
                chosen = self.select()
                self.assertNotIn(row.pk, chosen.eligible)
                self.assertEqual(chosen.protected_total, 1)

    def test_an_error_line_stays_and_reports_why(self):
        # registry/querys/alerts.py reads exactly these of the newest run of a
        # catalogue to decide a harvest alert
        row = self.log(self.job(), level=1, description="Download failed")
        chosen = self.select()
        self.assertNotIn(row.pk, chosen.eligible)
        self.assertIn("error or fatal line", list(chosen.protected)[0])

    def test_a_short_page_line_stays(self):
        # the line which makes a run read as an incomplete snapshot (#690), so
        # removal detection still needs it
        from registry.enums.harvesting import LogKindEnum
        row = self.log(self.job(), level=2,
                       kind=LogKindEnum.COUNT_MISSMATCH.value)
        chosen = self.select()
        self.assertNotIn(row.pk, chosen.eligible)
        self.assertIn("short-page line", list(chosen.protected)[0])

    def test_a_row_which_names_a_stored_file_stays(self):
        # the bytes are #1501's to take with the row; until the executor can do
        # that, the row goes nowhere
        row = self.log(self.job())
        HarvestingLog.objects.filter(pk=row.pk).update(
            extented_description="HarvestingLog/1/response.xml")
        chosen = self.select()
        self.assertNotIn(row.pk, chosen.eligible)
        self.assertIn("extended description", list(chosen.protected)[0])

    def test_the_cap_is_counted_per_run_not_per_catalogue(self):
        first, second = self.job(), self.job()
        older = [self.log(first) for _ in range(4)]
        newer = [self.log(second) for _ in range(4)]
        chosen = self.select(age_seconds=None, cap=2, floor=0)
        self.assertEqual(set(chosen.eligible),
                         {row.pk for row in older[:2] + newer[:2]})
