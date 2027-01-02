"""The thin CLI of #1500: ``retention policies`` and ``retention cleanup``.

The command owns exactly three guarantees, and each is asserted where it lives
rather than by re-testing the executor (that is
:mod:`tests.django.system.test_retention_cleanup`'s job):

*   **the preview takes nothing** — asserted against PostgreSQL with
    ``SET TRANSACTION READ ONLY``, the same harness the executor's tests use,
    plus the two effects the acceptance list names beyond the database: the
    storage is not asked to touch a file and no task is dispatched;
*   **the gates are the registry's own** — a confirmed run needs one named
    policy the registry deems enabled and validated and the deployment's
    ``RETENTION_CLEANUP_ENABLED``; every refusal is a ``CommandError`` (exit
    1) carrying the registry's own reason, never a silent skip, and the work
    then goes to :func:`system.retention_cleanup.execute` exactly once — the
    command has no second deletion path;
*   **the document and the exit status answer the question that was asked** —
    one ``json.loads``-able object on stdout (the command serializes with
    plain ``json.dumps``, so a non-JSON value in the report crashes these
    tests rather than being stringified into an operator's baseline), exit 0
    when the walk completed and exit 2 when a policy failed inside it, with
    the report printed first either way.
"""

import json
from datetime import datetime, timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from system.models import CeleryTaskAttempt, PendingMediaDeletion
from system.retention_policies import get_policy, policy_ids
from system.retention_selection import RetentionSelectionError
from system.tasks import run_retention_policies
from tests.django.system.test_retention_cleanup import (OLD, raising_selector,
                                                        seed)
from tests.django.system.test_retention_operator_surface import \
    reviewed_registry

ATTEMPTS = "celery_task_attempts"
LOGS = "harvesting_logs"


def run_cli(*args, **kwargs):
    """Invoke the command the way ``manage.py`` does; return (status, out, err).

    ``call_command`` returns what ``handle()`` returns — 0 for a completed
    walk — while ``CommandError`` (what ``manage.py`` turns into exit 1) and
    ``SystemExit(2)`` propagate to the caller, which is how the three exit
    classes are asserted here.
    """
    out = StringIO()
    err = StringIO()
    status = call_command("retention", *args, stdout=out, stderr=err,
                          **kwargs)
    return status, out.getvalue(), err.getvalue()


class PoliciesListingTests(TestCase):
    """``retention policies``: the registry with its own reasons, no DB work."""

    def test_the_listing_answers_for_every_declared_policy(self):
        status, out, _err = run_cli("policies")
        self.assertEqual(status, 0)
        document = json.loads(out)  # plain JSON, or this line crashes
        self.assertFalse(document["deployment_opt_in"])
        self.assertIsNone(document["bytes"])
        self.assertTrue(document["bytes_reason"])
        by_id = {entry["id"]: entry for entry in document["policies"]}
        # the expected set is the registry's own, never a list restated here
        self.assertEqual(set(by_id), set(policy_ids()))
        entry = by_id[ATTEMPTS]
        self.assertFalse(entry["enabled"])
        self.assertFalse(entry["effective"])
        self.assertTrue(entry["destructive"])
        # the reason is the registry's own sentence, not one restated here
        self.assertEqual(entry["reason"], get_policy(ATTEMPTS).skip_reason())
        gated = by_id[LOGS]
        # the registry's own order of questions: with the deployment opt-in
        # off, that is the answer for every entry; the gate rides along as
        # the registry's text, not as one invented here
        self.assertEqual(gated["reason"], get_policy(LOGS).skip_reason())
        # the entry's own gate text, passed through, not paraphrased
        self.assertEqual(gated["decision_gate"], get_policy(LOGS).decision_gate)
        self.assertTrue(gated["decision_gate"])

    def test_the_listing_refuses_the_arguments_of_cleanup(self):
        for extra in (("--policy", ATTEMPTS), ("--confirm",), ("--all",),
                      ("--cutoff", "2026-01-01T00:00:00Z")):
            with self.subTest(extra=extra), self.assertRaises(CommandError):
                run_cli("policies", *extra)


class CleanupPreviewTests(TestCase):
    """The default path: report the numbers, take nothing, need no switch."""

    def test_the_pinned_cutoff_decides_which_rows_are_eligible(self):
        rows = seed(6, oldest_seconds=OLD)          # older than one day
        rows += seed(3, oldest_seconds=0, key=100)  # fresh
        cutoff = (timezone.now() - timedelta(hours=1)).isoformat()
        with reviewed_registry(ATTEMPTS, max_age_days=1, max_per_scope=None,
                               protected_min=0):
            status, out, _err = run_cli("cleanup", "--policy", ATTEMPTS,
                                        "--cutoff", cutoff)
        document = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual(document["mode"], "preview")
        self.assertEqual(document["cutoff"], cutoff)
        self.assertEqual(document["rows_deleted"], 0)
        self.assertEqual(len(document["policies"]), 1)
        view = document["policies"][0]
        # only the rows older than the pinned cutoff's age bound are eligible
        self.assertEqual(view["eligible"], 6)
        self.assertEqual(view["continuation"], "done")
        self.assertEqual(view["failures"], [])
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    def test_the_protected_floor_keeps_the_youngest_rows_of_a_scope(self):
        rows = seed(5, oldest_seconds=OLD)
        # the age trigger reaches every seeded row; the floor of 2 shields the
        # two youngest of the scope whatever the age says
        with reviewed_registry(ATTEMPTS, max_age_days=1, max_per_scope=None,
                               protected_min=2):
            _status, out, _err = run_cli("cleanup", "--policy", ATTEMPTS)
        view = json.loads(out)["policies"][0]
        self.assertEqual(view["eligible"], 3)  # 5 minus the floor of 2
        self.assertEqual(view["rows_deleted"], 0)
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    @override_settings(RETENTION_CLEANUP_ENABLED=False)
    def test_a_preview_needs_no_opt_in_and_touches_no_file_and_no_task(self):
        seed(4, oldest_seconds=OLD)
        with mock.patch("system.media_lifecycle.resolve_storage") \
                as resolve_storage, \
                mock.patch.object(run_retention_policies, "delay") as delay, \
                mock.patch.object(run_retention_policies,
                                  "apply_async") as apply_async:
            status, out, _err = run_cli("cleanup", "--policy", ATTEMPTS)
        document = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual(document["mode"], "preview")
        self.assertFalse(document["deployment_opt_in"])
        # zero file writes and zero task dispatch, next to the zero DB writes
        # the read-only class below holds to: the preview does not even ask
        # which storage it would delete from
        resolve_storage.assert_not_called()
        delay.assert_not_called()
        apply_async.assert_not_called()
        self.assertEqual(PendingMediaDeletion.objects.count(), 0)
        self.assertEqual(CeleryTaskAttempt.objects.count(), 4)

    def test_all_selects_every_declared_policy_for_the_preview(self):
        status, out, _err = run_cli("cleanup", "--all")
        document = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual(document["mode"], "preview")
        # --all means exactly what the registry declares, nothing restated here
        self.assertEqual({entry["policy"] for entry in document["policies"]},
                         set(policy_ids()))
        self.assertEqual(document["rows_deleted"], 0)

    def test_a_preview_of_a_disabled_policy_answers_with_the_registrys_reason(self):
        # the shipped entries are disabled; a preview still reports them —
        # the numbers before opting in are the point of the preview
        status, out, _err = run_cli("cleanup", "--policy", ATTEMPTS)
        view = json.loads(out)["policies"][0]
        self.assertFalse(view["enabled"])
        self.assertEqual(view["reason"], get_policy(ATTEMPTS).skip_reason())
        self.assertEqual(status, 0)

    def test_invalid_selections_are_refused_as_wrong_usage(self):
        cases = (
            # unknown id
            ("cleanup", "--policy", "no_such_policy"),
            # nothing selected at all
            ("cleanup",),
            # the two selection flags contradict each other
            ("cleanup", "--policy", ATTEMPTS, "--all"),
            # a confirmed sweep is never a thing
            ("cleanup", "--all", "--confirm"),
            # reporting and deleting contradict each other
            ("cleanup", "--policy", ATTEMPTS, "--dry-run", "--confirm"),
            # confirming still needs exactly one named policy
            ("cleanup", "--confirm"),
            # a cutoff which is not an instant is wrong usage, not a failure
            ("cleanup", "--policy", ATTEMPTS, "--cutoff", "yesterday"),
        )
        for args in cases:
            with self.subTest(args=args), self.assertRaises(CommandError):
                run_cli(*args)


class ConfirmedRunTests(TestCase):
    """``--confirm``: the narrow path, gated by the registry and the opt-in."""

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_confirm_of_a_disabled_policy_is_refused_with_its_reason(self):
        # the deployment is switched on but the entry is not: the refusal
        # quotes the registry's own sentence naming that condition verbatim
        rows = seed(4, oldest_seconds=OLD)
        with mock.patch("system.management.commands.retention.execute") \
                as executor:
            with self.assertRaises(CommandError) as caught:
                run_cli("cleanup", "--policy", ATTEMPTS, "--confirm")
        executor.assert_not_called()
        self.assertIn(get_policy(ATTEMPTS).skip_reason(),
                      str(caught.exception))
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_confirm_of_a_decision_gated_policy_cannot_be_forced(self):
        # the gate of #1497 opens for no command line: even an entry whose
        # ``enabled`` says yes stays preview-only while the gate is open
        with reviewed_registry(LOGS, enabled=True), \
                mock.patch("system.management.commands.retention.execute") \
                as executor:
            with self.assertRaises(CommandError) as caught:
                run_cli("cleanup", "--policy", LOGS, "--confirm")
        executor.assert_not_called()
        self.assertIn("gated by an unanswered decision of #1497",
                      str(caught.exception))

    @override_settings(RETENTION_CLEANUP_ENABLED=False)
    def test_confirm_without_the_deployment_opt_in_is_refused(self):
        # entry enabled but the deployment never switched the feature on
        rows = seed(3, oldest_seconds=OLD)
        with reviewed_registry(ATTEMPTS, enabled=True, max_age_days=None,
                               max_per_scope=1, protected_min=0), \
                mock.patch("system.management.commands.retention.execute") \
                as executor:
            with self.assertRaises(CommandError) as caught:
                run_cli("cleanup", "--policy", ATTEMPTS, "--confirm")
        executor.assert_not_called()
        self.assertIn("RETENTION_CLEANUP_ENABLED is off",
                      str(caught.exception))
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_confirm_delegates_once_to_the_executor_and_deletes(self):
        # a scope always keeps its newest row (ABSOLUTE_MIN_PER_SCOPE), so five
        # seeded rows and a cap of 1 mean four rows go and one stays
        rows = seed(5, oldest_seconds=OLD)
        from system import retention_cleanup

        seen = {}

        def spy(policy_ids, *, cutoff=None, binds=None):
            seen["policy_ids"] = policy_ids
            seen["cutoff"] = cutoff
            return retention_cleanup.execute(policy_ids, cutoff=cutoff,
                                             binds=binds)

        with reviewed_registry(ATTEMPTS, enabled=True, max_age_days=None,
                               max_per_scope=1, protected_min=0), \
                mock.patch("system.management.commands.retention.execute",
                           side_effect=spy) as executor:
            status, out, _err = run_cli("cleanup", "--policy", ATTEMPTS,
                                        "--confirm")
        # one delegation, to the sole executor, for exactly the one named policy
        executor.assert_called_once()
        self.assertEqual(seen["policy_ids"], (ATTEMPTS,))
        self.assertIsInstance(seen["cutoff"], datetime)
        document = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual(document["mode"], "execute")
        self.assertEqual(document["rows_deleted"], 4)
        self.assertEqual(document["policies"][0]["rows_deleted"], 4)
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows) - 4)


class NestedFailureTests(TestCase):
    """A policy which fails inside the walk: report first, exit status 2."""

    def test_a_failing_policy_prints_its_report_and_exits_two(self):
        rows = seed(4, oldest_seconds=OLD)
        out = StringIO()
        # the cap of 1 needs a floor of 0 or the registry itself would refuse
        # the entry before the walk, which is an exit-1 case, not this one
        with reviewed_registry(ATTEMPTS, max_per_scope=1,
                               protected_min=0), mock.patch.object(
                CeleryTaskAttempt, "for_retention",
                new=raising_selector(RetentionSelectionError(
                    "a scope always keeps at least 1 row"))):
            with self.assertRaises(SystemExit) as caught:
                call_command("retention", "cleanup", "--policy", ATTEMPTS,
                             stdout=out, stderr=StringIO())
        self.assertEqual(caught.exception.code, 2)
        # the document was printed before the status was raised: the nested
        # failures are what the operator has to read next
        document = json.loads(out.getvalue())
        view = document["policies"][0]
        self.assertEqual(view["continuation"], "failed")
        self.assertTrue(any("keeps at least" in failure
                            for failure in view["failures"]))
        self.assertEqual(view["rows_deleted"], 0)
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    def test_a_completed_walk_exits_zero(self):
        # the 0 of the three exit classes, on the same path which answers 2
        seed(2, oldest_seconds=OLD)
        status, out, _err = run_cli("cleanup", "--policy", ATTEMPTS)
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(out)["policies"][0]["continuation"],
                         "done")


class ReadOnlyPreviewTests(TransactionTestCase):
    """Zero writes at the only level that counts: PostgreSQL itself refuses them.

    The same harness the executor's tests use, applied to the *command*,
    because #1500's acceptance is about this entry point: run under
    ``SET TRANSACTION READ ONLY`` the preview still answers — every write and
    every ``SELECT ... FOR UPDATE`` would be refused by the database — and
    the control case shows the harness is load-bearing by running the
    executing path under the same restriction and requiring it to fail.
    """

    def setUp(self):
        self.addCleanup(CeleryTaskAttempt.objects.all().delete)

    def read_only(self):
        atomic = transaction.atomic()
        atomic.__enter__()
        self.addCleanup(atomic.__exit__, None, None, None)
        connection.cursor().execute("SET TRANSACTION READ ONLY")

    def test_the_command_preview_asks_for_no_write_and_no_lock(self):
        seed(6, oldest_seconds=OLD)
        self.read_only()
        status, out, _err = run_cli("cleanup", "--all")
        document = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual(document["mode"], "preview")
        self.assertEqual(document["rows_deleted"], 0)
        self.assertEqual(CeleryTaskAttempt.objects.count(), 6)

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_the_confirmed_path_fails_under_the_same_restriction(self):
        # the control: without this failing, the passing preview above would
        # only prove the test had asked nothing of the database. The refusal
        # of the write aborts the read-only transaction — as in the
        # executor's own harness, nothing may be asked of the database
        # afterwards, so the intactness is read from the printed report
        seed(6, oldest_seconds=OLD)
        self.read_only()
        out = StringIO()
        with reviewed_registry(ATTEMPTS, enabled=True, max_age_days=None,
                               max_per_scope=1, protected_min=0):
            with self.assertRaises(SystemExit) as caught:
                call_command("retention", "cleanup", "--policy", ATTEMPTS,
                             "--confirm", stdout=out, stderr=StringIO())
        self.assertEqual(caught.exception.code, 2)  # started, but failed
        view = json.loads(out.getvalue())["policies"][0]
        self.assertTrue(view["failures"],
                        "the read-only harness must be load-bearing")
        self.assertEqual(view["rows_deleted"], 0)
