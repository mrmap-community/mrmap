"""The bounded cleanup executor of #1499, against real PostgreSQL rows.

The acceptance list of the issue is a list of guarantees, so each one is asserted
where the guarantee lives:

*   the **dry run writes nothing** — asserted by running the preview inside a
    PostgreSQL ``READ ONLY`` transaction, which is the database refusing any
    write and any row lock rather than a test agreeing not to look; the same
    harness then requires the executing path to *fail*, so the passing preview
    cannot be a pass because nothing was asked of the database;
*   the **preview predicts the run** — one selection call and one argument list
    serve both paths, and the test pins that the numbers of one are the numbers
    of the other;
*   the fire is **bounded** (rows, batches, wall clock), **repeatable** (a second
    fire over an unchanged table takes nothing) and **isolated** (a policy whose
    database read fails reports a failure and the fire goes on);
*   **two workers** may fire at the same time: no row taken twice, and the
    protected floor still standing afterwards, which is what the re-check under
    the row lock is for;
*   a policy the registry does not deem enabled takes nothing, whatever a caller
    asks for, and a broken registry stops the fire rather than half of it.

The rows are ``system.CeleryTaskAttempt`` samples — the dataset of the shipped
policy, with no foreign keys — and only the concurrency tests need real
transactions rather than a ``TestCase`` rollback.
"""

import inspect
import itertools
import threading
from datetime import timedelta
from unittest import mock

from django.db import DatabaseError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from system.models import CeleryTaskAttempt
from system.retention_cleanup import (MAX_REASONS_IN_SUMMARY,
                                      TRUNCATED_REASONS, RetentionExecutionError,
                                      _reasons, execute, preview, run_policy)
from system.retention_policies import (RetentionPolicyError, get_policy,
                                       policy_ids)
from system.retention_selection import KEPT_BY_BOUND, RetentionSelectionError

ATTEMPTS = "celery_task_attempts"
LOGS = "harvesting_logs"

#: how far past the cutoff the rows of an "old" fixture are: far enough that no
#: age bound this file uses changes their answer
OLD = 100_000


def policy(**overrides):
    """The attempt policy as an engineer who reviewed it would hand it to a fire.

    The shipped entry is the *reviewed* content: it is disabled, and its bounds
    are the numbers of #1497. A test which needs to count takes the reviewed
    pair for its own dataset here — which is exactly what the pull request that
    adds an entry does, and why the operator's own ``--max-per-scope`` cannot
    reach this: that argument only ever narrows what was reviewed.
    """
    defaults = dict(enabled=True, max_age_days=None, max_per_scope=None,
                    protected_min=0, batch_size=100, max_rows_per_run=1000,
                    max_seconds_per_run=60, max_batches_per_run=20)
    defaults.update(overrides)
    return get_policy(ATTEMPTS).narrowed(**defaults)


def attempt(*, queue="celery", age_seconds=0, outcome="success", key=None):
    """One attempt row whose ``recorded_at`` is ``age_seconds`` old."""
    moment = timezone.now() - timedelta(seconds=age_seconds)
    row = CeleryTaskAttempt.objects.create(
        task_id=f"task-{key if key is not None else queue}-{age_seconds}",
        attempt_no=0, task_name="tests.django.system.retention", queue=queue,
        started_at=moment,
        finished_at=moment if outcome else None,
        active_seconds=1.0 if outcome else None, outcome=outcome)
    CeleryTaskAttempt.objects.filter(pk=row.pk).update(recorded_at=moment)
    return row


def seed(count, *, queue="celery", oldest_seconds=OLD, key=0, **kwargs):
    """``count`` rows of one scope, **oldest first**, neighbours 1 s apart.

    The fixture ages its rows itself, because ``recorded_at`` is
    ``auto_now_add``; this is the route the aging fixtures of
    ``test_capacity_measures`` take as well.

    The age DECREASES with the index: index 0 is the oldest. Every caller reads
    the result as a time order — ``rows[:2]`` are the two the bounds reach,
    ``kept[-2:]`` are the two the cap protects — and a fixture which answered
    them newest first made those assertions describe the wrong rows while
    counting the right number of them.
    """
    return [attempt(queue=queue, age_seconds=oldest_seconds - index,
                    key=key + index, **kwargs) for index in range(count)]


def raising_selector(error):
    """A domain door which answers only ``error``, and keeps its signature.

    ``side_effect`` on a ``patch.object`` would replace the classmethod with a
    mock whose signature has no ``cutoff``, and :meth:`RetentionPolicy.validate`
    refuses exactly that — the fire under test would report a broken contract
    rather than the database failure the test is about.
    """
    def selector(*, cutoff, **_ignored):
        raise error
    return staticmethod(selector)


class PreviewTests(TestCase):
    """The dry run: the numbers of a fire, without any of its effects."""

    def test_a_preview_takes_nothing(self):
        rows = seed(10)
        summary = run_policy(policy(max_per_scope=3), execute=False)
        self.assertEqual(summary["selected"], 7)
        self.assertEqual(summary["would_delete"], 7)
        self.assertEqual(summary["rows_deleted"], 0)
        self.assertEqual(summary["continuation"], "done")
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    def test_a_preview_needs_neither_switch(self):
        # the counts of a policy which may not delete are what an operator reads
        # *before* being asked to enable anything
        seed(4)
        summary = run_policy(policy(enabled=False, max_per_scope=1),
                             execute=False)
        self.assertEqual(summary["selected"], 3)
        self.assertEqual(summary["rows_deleted"], 0)
        self.assertIsNotNone(summary["skipped"])
        self.assertIsNotNone(summary["skipped"])

    def test_the_preview_names_what_a_guard_protected_and_why(self):
        seed(2)
        seed(4, oldest_seconds=OLD, outcome="", key=100)
        summary = run_policy(policy(max_per_scope=1), execute=False)
        self.assertEqual(summary["protected"], {
            "attempt without an end (#1330): the abandon sweep of system.tasks "
            "decides it, never a retention policy": 4})
        self.assertEqual(summary["protected_total"], 4)
        self.assertIn("cap", summary["kept_reason"])
        self.assertEqual(summary["kept_reason"], KEPT_BY_BOUND)

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_a_disabled_policy_is_answered_rather_than_left_out(self):
        # an operator asking "what would retention do here?" needs the numbers
        # of a policy which may not act *and* the reason it may not: the counts
        # are what they weigh before opting it in, so a declined entry is
        # counted and explained, never left out of the report. The switch is on
        # so the reason under test is the ENTRY being disabled — with it off,
        # the deployment-wide reason would answer and this would prove nothing
        # about the registry's own state.
        # ``continuation`` stays out of the assertion on purpose: it says how
        # far the look got, ``skipped`` says whether the policy may act, and one
        # field answering both is how the two would start to disagree
        seed(6)
        summary = run_policy(get_policy(ATTEMPTS), execute=False)
        self.assertEqual(summary["selected"], 0)
        self.assertEqual(summary["rows_deleted"], 0)
        self.assertIn("disabled", summary["skipped"])

    def test_a_fire_reports_the_cutoff_and_the_effective_bounds(self):
        # the numbers a preview prints are the bounds the fire would have used,
        # and the cutoff is the one instant every batch decided against
        seed(4)
        cutoff = timezone.now()
        summary = run_policy(policy(max_age_days=0), cutoff=cutoff,
                             execute=False)
        self.assertEqual(summary["cutoff"], cutoff.isoformat())
        self.assertEqual(summary["age_days"], 0)
        self.assertIsNone(summary["max_per_scope"])
        self.assertEqual(summary["protected_min"], 0)
        # an age of 0 is "eligible as soon as it closed" — and the newest row of
        # the scope still stays, because a policy never empties one
        self.assertEqual(summary["selected"], 3)

    def test_two_previews_over_an_unchanged_table_answer_identically(self):
        # the preview of a destructive feature has to be repeatable, or an
        # operator cannot show a colleague the same numbers twice
        seed(9)
        chosen = policy(max_per_scope=2)
        cutoff = timezone.now()
        first = run_policy(chosen, cutoff=cutoff, execute=False)
        second = run_policy(chosen, cutoff=cutoff, execute=False)
        for key in ("selected", "protected", "scanned", "kept_by_bound",
                    "scopes_visited", "batches", "continuation"):
            self.assertEqual(first[key], second[key], key)

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_the_preview_predicts_the_run(self):
        # one selection, one argument list, two paths: the numbers an operator
        # read from the preview are the numbers the fire then reports. The
        # switch is on because half of this test deletes — a declined policy
        # answers a skip, and comparing a skip against a preview compares two
        # zeros
        seed(9)
        chosen = policy(max_per_scope=2)
        cutoff = timezone.now()
        report = run_policy(chosen, cutoff=cutoff, execute=False)
        fired = run_policy(chosen, cutoff=cutoff, execute=True)
        self.assertEqual(fired["rows_deleted"], report["would_delete"])
        self.assertEqual(fired["protected"], report["protected"])
        self.assertEqual(fired["kept_by_bound"], report["kept_by_bound"])
        self.assertEqual(fired["scopes_visited"], report["scopes_visited"])

    def test_the_scope_counts_a_preview_reports_reach_an_operator(self):
        seed(4, queue="a")
        seed(4, queue="b", key=1000)
        summary = run_policy(policy(max_per_scope=1), execute=False)
        self.assertEqual(summary["scopes_visited"], 2)
        self.assertEqual(summary["scopes_total"], 2)
        self.assertEqual(summary["scanned"], 8)

    def test_the_report_of_one_fire_has_exactly_the_published_keys(self):
        # a log store reads this document and the CLI prints it: a key which
        # appears in one path and not the other is a KeyError waiting in an
        # operator's dashboard
        seed(3)
        fired = run_policy(policy(max_per_scope=1), execute=True)
        skipped = run_policy(get_policy(ATTEMPTS), execute=True)
        self.assertEqual(set(fired), set(skipped))


@override_settings(RETENTION_CLEANUP_ENABLED=True)
class ReadOnlyPreviewTests(TransactionTestCase):
    """The zero-mutation criterion, enforced by PostgreSQL rather than by us.

    ``SET TRANSACTION READ ONLY`` makes the database refuse every write — and
    every ``SELECT ... FOR UPDATE``, which is how a preview that quietly locked
    rows would also be caught. The control case runs the executing path under the
    same restriction and requires it to *fail*: without it, the passing preview
    would only prove the test had asked nothing of the database.
    """

    def setUp(self):
        self.addCleanup(CeleryTaskAttempt.objects.all().delete)

    def read_only(self):
        atomic = transaction.atomic()
        atomic.__enter__()
        self.addCleanup(atomic.__exit__, None, None, None)
        connection.cursor().execute("SET TRANSACTION READ ONLY")

    def test_a_preview_asks_the_database_for_no_write_and_no_lock(self):
        seed(6)
        self.read_only()
        summary = run_policy(policy(max_per_scope=1), execute=False)
        self.assertEqual(summary["selected"], 5)
        self.assertEqual(summary["rows_deleted"], 0)
        self.assertEqual(CeleryTaskAttempt.objects.count(), 6)

    def test_the_executing_path_is_refused_by_the_same_restriction(self):
        seed(6)
        self.read_only()
        summary = run_policy(policy(max_per_scope=1), execute=True)
        self.assertTrue(summary["failures"],
                        "the read-only harness must be load-bearing")
        self.assertEqual(summary["rows_deleted"], 0)


@override_settings(RETENTION_CLEANUP_ENABLED=True)
class ExecutionTests(TestCase):
    """The fire: bounded, repeatable, and bounded again after a restart."""

    def test_execute_takes_only_what_the_bounds_allow(self):
        kept = seed(5)
        summary = run_policy(policy(max_per_scope=2), execute=True)
        self.assertEqual(summary["rows_deleted"], 3)
        self.assertEqual(
            set(CeleryTaskAttempt.objects.values_list("pk", flat=True)),
            {row.pk for row in kept[-2:]})

    def test_execute_honours_the_age_bound(self):
        seed(3)
        recent = seed(3, oldest_seconds=10, key=100)
        summary = run_policy(policy(max_age_days=1), execute=True)
        self.assertEqual(summary["rows_deleted"], 3)
        self.assertEqual(
            set(CeleryTaskAttempt.objects.values_list("pk", flat=True)),
            {row.pk for row in recent})

    def test_the_protected_floor_survives_a_fire(self):
        seed(50)
        summary = run_policy(policy(max_per_scope=7, protected_min=7,
                                    batch_size=10, max_batches_per_run=10),
                             execute=True)
        self.assertEqual(summary["rows_deleted"], 43)
        self.assertEqual(
            CeleryTaskAttempt.objects.filter(queue="celery").count(), 7)

    def test_a_disabled_policy_takes_nothing(self):
        rows = seed(6)
        # the reviewed entry is left as reviewed apart from what the executor
        # needs to be able to count at all: a cap below the reviewed floor is a
        # contradiction, and the refusal of that is
        # ``test_the_fire_refuses_an_operator_bound_which_would_empty_a_scope``
        summary = run_policy(get_policy(ATTEMPTS).narrowed(
            max_per_scope=1, protected_min=0, batch_size=10), execute=True)
        self.assertEqual(summary["rows_deleted"], 0)
        self.assertEqual(summary["continuation"], "skipped")
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    def test_the_row_budget_bounds_one_fire(self):
        seed(20)
        summary = run_policy(policy(max_per_scope=1, batch_size=5,
                                    max_rows_per_run=10,
                                    max_batches_per_run=20), execute=True)
        self.assertEqual(summary["rows_deleted"], 10)
        self.assertEqual(summary["batches"], 2)
        self.assertEqual(summary["continuation"], "continued")
        self.assertEqual(CeleryTaskAttempt.objects.count(), 10)

    def test_the_batch_budget_bounds_one_fire(self):
        seed(20)
        summary = run_policy(policy(max_per_scope=1, batch_size=5,
                                    max_rows_per_run=1000,
                                    max_batches_per_run=2), execute=True)
        self.assertEqual(summary["batches"], 2)
        self.assertEqual(summary["rows_deleted"], 10)
        self.assertEqual(summary["continuation"], "continued")

    def test_the_clock_bounds_one_fire(self):
        seed(20)
        # the wall clock is the bound which does not depend on the data: a policy
        # over a table nobody sized must still hand the database back. An open
        # ended counter rather than a fixed list, because the assertion is about
        # a fire which ran out of seconds — however many reads the clock also
        # covers on the way, it must stop and it must leave rows behind.
        with mock.patch("system.retention_cleanup.time.monotonic",
                        side_effect=itertools.count()):
            summary = run_policy(policy(max_per_scope=1, batch_size=2,
                                        max_seconds_per_run=3), execute=True)
        self.assertEqual(summary["continuation"], "continued")
        self.assertLess(summary["rows_deleted"], 19)
        self.assertGreaterEqual(CeleryTaskAttempt.objects.count(), 1)

    def test_a_second_fire_over_an_unchanged_table_takes_nothing(self):
        # the repeatability of the issue's "idempotent batches": a restart of a
        # finished fire is a no-op, not a second helping
        seed(9)
        chosen = policy(max_per_scope=2)
        first = run_policy(chosen, execute=True)
        remaining = CeleryTaskAttempt.objects.count()
        second = run_policy(chosen, execute=True)
        self.assertGreater(first["rows_deleted"], 0)
        self.assertEqual(second["rows_deleted"], 0)
        self.assertEqual(second["continuation"], "done")
        self.assertEqual(CeleryTaskAttempt.objects.count(), remaining)

    def test_an_interrupted_fire_continues_where_it_stopped(self):
        seed(20)
        chosen = policy(max_per_scope=1, batch_size=5, max_rows_per_run=5,
                        max_batches_per_run=1)
        first = run_policy(chosen, execute=True)
        self.assertEqual(first["continuation"], "continued")
        self.assertEqual(first["rows_deleted"], 5)
        wider = chosen.narrowed(batch_size=5, max_rows_per_run=1000,
                                max_batches_per_run=20)
        second = run_policy(wider, execute=True)
        self.assertEqual(second["rows_deleted"], 14)
        self.assertEqual(CeleryTaskAttempt.objects.count(), 1)

    def test_a_refused_delete_leaves_every_row_and_reports_the_failure(self):
        # the crash case: the database refuses mid-batch, so the batch's
        # transaction must roll back as a unit — the rows of that batch are all
        # still there, and the fire says it failed instead of claiming a number
        rows = seed(6)
        with mock.patch("django.db.models.query.QuerySet.delete",
                        side_effect=DatabaseError("connection lost")):
            summary = run_policy(policy(max_per_scope=1), execute=True)
        self.assertEqual(summary["rows_deleted"], 0)
        self.assertEqual(summary["continuation"], "failed")
        self.assertTrue(any("connection lost" in failure
                            for failure in summary["failures"]))
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))

    def test_a_selection_error_is_a_reported_failure_not_a_crash(self):
        # the domain door may answer "this cannot be answered"; the fire has to
        # report that instead of taking the schedule down with it
        seed(4)
        with mock.patch.object(
                CeleryTaskAttempt, "for_retention",
                new=raising_selector(RetentionSelectionError(
                    "a scope always keeps at least 1 row"))):
            summary = run_policy(policy(max_per_scope=1), execute=True)
        self.assertEqual(summary["continuation"], "failed")
        self.assertTrue(any("keeps at least" in failure
                            for failure in summary["failures"]))
        self.assertEqual(CeleryTaskAttempt.objects.count(), 4)

    def test_a_policy_whose_read_fails_does_not_stop_the_fire(self):
        # the failure isolation of the acceptance list: one broken dataset costs
        # its own numbers, never the bounds of the others
        from registry.models.harvest import HarvestingLog

        seed(6)
        cutoff = timezone.now()
        with mock.patch.object(
                HarvestingLog, "for_retention",
                new=raising_selector(DatabaseError("deadlock detected"))):
            report = _fire(cutoff)
        by_id = {entry["policy"]: entry for entry in report["policies"]}
        self.assertIn("deadlock detected", "; ".join(by_id[LOGS]["failures"]))
        self.assertEqual(by_id[LOGS]["continuation"], "failed")
        self.assertNotEqual(by_id[ATTEMPTS]["continuation"], "failed")
        self.assertGreater(by_id[ATTEMPTS]["rows_deleted"], 0)

    def test_the_registry_refuses_to_run_a_broken_registry(self):
        # a fire which deletes under nineteen of twenty reviewed rules because
        # the twentieth is broken is worse than a fire which refuses to start
        seed(3)
        with mock.patch("system.retention_cleanup.validate_registry",
                        return_value=["policy x: no model a.B"]):
            with self.assertRaises(RetentionExecutionError) as caught:
                preview()
        self.assertIn("no model a.B", str(caught.exception))


@override_settings(RETENTION_CLEANUP_ENABLED=True)
class BatchTransactionTests(TransactionTestCase):
    """One short transaction per batch, and none left behind.

    ``TransactionTestCase`` rather than ``TestCase`` because that is the whole
    point: ``TestCase`` wraps the test itself in an atomic block, so
    ``in_atomic_block`` would read ``True`` before the fire started and the
    assertion below would prove nothing about the fire.
    """

    def setUp(self):
        self.addCleanup(CeleryTaskAttempt.objects.all().delete)

    def test_a_bounded_batch_deletes_inside_a_transaction_and_leaves_none(self):
        # the pair which makes this load-bearing: the delete of every batch runs
        # INSIDE a transaction, and once the fire answered the connection is
        # outside one again. Asserting only the second half would pass for an
        # executor which deleted with no transaction at all — and a long
        # transaction across a sweep is what this executor exists not to be
        from django.db.models.query import QuerySet

        seed(12)
        seen = []
        real_delete = QuerySet.delete

        def watch_delete(queryset):
            seen.append(connection.in_atomic_block)
            return real_delete(queryset)

        with mock.patch("django.db.models.query.QuerySet.delete",
                        new=watch_delete):
            summary = run_policy(policy(max_per_scope=1, batch_size=4,
                                        max_batches_per_run=3), execute=True)
        self.assertEqual(summary["batches"], 3)
        self.assertEqual(summary["rows_deleted"], 11)
        self.assertEqual(len(seen), 3, "a batch deleted without reaching delete")
        self.assertTrue(all(seen), "a batch deleted outside its transaction")
        self.assertFalse(connection.in_atomic_block)
        # the cap of 1 keeps the newest row of the queue, whatever the three
        # batches added up to
        self.assertEqual(CeleryTaskAttempt.objects.count(), 1)


class RegistryFireTests(TestCase):
    """The whole-registry walk, which is what the beat task calls."""

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_the_shipped_registry_deletes_nothing(self):
        # the acceptance criterion "new destructive schedules disabled by
        # default": both shipped entries are preview-only, and a fire of the
        # registry as shipped must be able to answer without a single delete
        rows = seed(6)
        report = execute()
        self.assertEqual(report["rows_deleted"], 0)
        self.assertEqual(CeleryTaskAttempt.objects.count(), len(rows))
        for entry in report["policies"]:
            self.assertEqual(entry["continuation"], "skipped")
            self.assertTrue(entry["skipped"])

    def test_the_walk_answers_for_every_declared_policy(self):
        report = preview()
        self.assertEqual([entry["policy"] for entry in report["policies"]],
                         list(policy_ids()))
        self.assertEqual(report["mode"], "preview")

    def test_the_walk_shares_one_cutoff_over_its_policies(self):
        # two policies of one fire decide against the same instant even when the
        # first of them took a while
        report = preview()
        cutoffs = {entry["cutoff"] for entry in report["policies"]}
        self.assertEqual(len(cutoffs), 1)

    def test_the_walk_can_be_asked_for_one_policy(self):
        report = preview([ATTEMPTS])
        self.assertEqual([entry["policy"] for entry in report["policies"]],
                         [ATTEMPTS])

    def test_an_unknown_policy_is_refused(self):
        with self.assertRaises(RetentionPolicyError) as caught:
            preview(["nope"])
        self.assertIn("unknown retention policy", str(caught.exception))

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_the_operator_bounds_reach_the_report_of_a_fire(self):
        # the CLI's ``--max-per-scope`` is an argument of the fire, not of the
        # preview only: the numbers an operator read are the numbers of the run,
        # and a policy which is skipped reports them too. The executing case is
        # the command's ``test_execute_deletes_only_what_the_bounds_allow``
        seed(6)
        # 300000 keeps MORE newest rows per queue than the reviewed 200000, so
        # it is the stricter number and survives; a looser one is clamped away
        # by ``test_an_operator_bound_never_loosens_the_reviewed_floor``
        report = execute([ATTEMPTS], binds={"max_per_scope": 300_000})
        entry = report["policies"][0]
        self.assertEqual(entry["max_per_scope"], 300_000)
        self.assertEqual(entry["continuation"], "skipped")
        self.assertEqual(report["rows_deleted"], 0)

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_the_fire_refuses_an_operator_bound_which_would_empty_a_scope(self):
        seed(6)
        with self.assertRaises(RetentionPolicyError) as caught:
            execute([ATTEMPTS], binds={"max_per_scope": 0})
        self.assertIn("at least", str(caught.exception))
        self.assertEqual(CeleryTaskAttempt.objects.count(), 6)


class SelectionReuseTests(TestCase):
    """The line #1497 drew between the shared arithmetic and the domain."""

    def test_the_domain_selector_lets_the_helper_answer_the_decision(self):
        # the guard list, the base queryset and the scope column are the model's;
        # the arithmetic is not, so a model which grew its own cap arithmetic
        # would fail this
        source = inspect.getsource(CeleryTaskAttempt.for_retention.__func__)
        self.assertIn("select_eligible", source)
        self.assertIn("models.Q(outcome=", source)
        for forbidden in ("max(0,", "order_by", "values_list"):
            self.assertNotIn(forbidden, source)

    def test_the_shared_arithmetic_knows_no_models_and_no_registry(self):
        # the direction of the dependency, asserted on the source of the module
        # because an import cycle here would be invisible until a migration ran
        import system.retention_selection as selection

        source = inspect.getsource(selection)
        for forbidden in ("import ", "from "):
            lines = [line for line in source.splitlines()
                     if line.startswith(forbidden)]
            for line in lines:
                self.assertNotIn("registry", line)
                self.assertNotIn("retention_policies", line)
                self.assertNotIn("system.models", line)


def _fire(cutoff):
    """One executing fire over both shipped policies, both opted in.

    The registry entries ship disabled — that is #1497's rule, not a defect — so
    a test which needs the executor to actually run hands it the narrowed copies,
    exactly as the management command's ``--enable`` does. The registry itself is
    left untouched, so no other test can see the change.
    """
    from system import retention_cleanup

    summaries = []
    for policy_id in policy_ids():
        entry = get_policy(policy_id).narrowed(
            enabled=True, max_age_days=None, max_per_scope=1, protected_min=0,
            decision_gate=None, batch_size=100, max_rows_per_run=1000,
            max_batches_per_run=10)
        entry.validate()
        summaries.append(retention_cleanup.run_policy(
            entry, cutoff=cutoff, execute=True))
    return {"mode": "execute", "policies": summaries,
            "rows_deleted": sum(s["rows_deleted"] for s in summaries)}


@override_settings(RETENTION_CLEANUP_ENABLED=True)
class TwoWorkerTests(TransactionTestCase):
    """Two fires at once: no row twice, and the floor still stands.

    ``select_for_update(skip_locked=True)``, the primary-key lock order and the
    re-check of the bounds under that lock are what this asserts, over real
    transactions: two threads which race over one table end up with a partition
    of the deletable rows, never a double take — and the protected floor is a
    guarantee after the race, not a number the faster worker happened to reach.
    """

    def setUp(self):
        self.addCleanup(CeleryTaskAttempt.objects.all().delete)

    def test_two_workers_partition_the_work_without_touching_the_floor(self):
        seed(40)
        started = threading.Barrier(2)
        results = []
        errors = []

        def fire():
            try:
                started.wait(timeout=30)
                results.append(run_policy(
                    policy(max_per_scope=5, protected_min=5, batch_size=3,
                           max_rows_per_run=100, max_batches_per_run=40),
                    execute=True))
            except Exception as error:            # pragma: no cover - debug aid
                errors.append(error)

        workers = [threading.Thread(target=fire) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=60)
            self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])

        deleted = sum(entry["rows_deleted"] for entry in results)
        remaining = CeleryTaskAttempt.objects.count()
        self.assertEqual(deleted + remaining, 40,
                         "a row counted twice or lost between two workers")
        self.assertGreaterEqual(remaining, 5,
                                "the protected floor is not a race outcome")
        for entry in results:
            self.assertFalse(entry["failures"], entry["failures"])

    def test_a_worker_which_cannot_lock_a_row_drops_it_rather_than_waiting(self):
        # the second worker's view of rows the first one already took: not lost,
        # simply not this fire's work — the re-check answers them as gone and the
        # fire reports nothing deleted rather than a negative number
        rows = seed(3)
        chosen = policy(max_per_scope=1, protected_min=0, batch_size=10)
        cutoff = timezone.now()
        preview_before = run_policy(chosen, cutoff=cutoff, execute=False)
        self.assertEqual(preview_before["selected"], 2)
        CeleryTaskAttempt.objects.filter(
            pk__in=[row.pk for row in rows[:2]]).delete()
        after = run_policy(chosen, cutoff=cutoff, execute=True)
        self.assertEqual(after["rows_deleted"], 0)
        self.assertEqual(after["continuation"], "done")
        self.assertEqual(CeleryTaskAttempt.objects.count(), 1)


class SummaryTests(TestCase):
    """The report an operator and a log store read."""

    def test_many_guard_reasons_are_folded_never_unbounded(self):
        # a sweep over a dataset with thousands of distinct reasons must not build
        # an unbounded log record — and the fold has to say so
        reasons = {f"reason {index}": index
                   for index in range(MAX_REASONS_IN_SUMMARY + 7)}
        folded = _reasons(reasons)
        self.assertEqual(len(folded), MAX_REASONS_IN_SUMMARY + 1)
        self.assertIn(TRUNCATED_REASONS, folded)
        self.assertEqual(sum(folded.values()), sum(reasons.values()))

    def test_a_small_reason_set_is_reported_verbatim(self):
        reasons = {"a guard": 1, "another guard": 2}
        self.assertEqual(_reasons(reasons), reasons)


@override_settings(RETENTION_CLEANUP_ENABLED=True)
class CompanionCleanupTests(TestCase):
    """Step 4.7 of #1505: what the cascade of the batch does not reach.

    The companion is exercised on a table with no file column at all — which
    is the shape of the update-job table that motivated the step. That shape
    is also the regression these tests guard: a batch over such a table
    registers no intent of its own, so an on_commit registration made from
    the batch's own list alone, before the companion had added to it, would
    silently never ask the storage about the companion's files.
    """

    @staticmethod
    def companion(recorder):
        """A companion classmethod which records its call and answers nothing."""
        def call(cls, *, pks):
            recorder.append({
                "pks": sorted(pks),
                # the batch's rows still answer while the companion asks:
                # what those rows *were* is the question the step exists for
                # — on the update-job table, which service each retired run
                # belonged to; they count as gone because the companion
                # excludes the confirmed ids from its own guards
                "rows_visible": CeleryTaskAttempt.objects.filter(
                    pk__in=list(pks)).exists(),
            })
            return []
        return classmethod(call)

    def test_companion_runs_with_the_batch_rows_and_confirmed_ids(self):
        rows = seed(5)
        seen = []
        with mock.patch.object(CeleryTaskAttempt, "prune_extra",
                               self.companion(seen), create=True):
            summary = run_policy(policy(cleanup_method="prune_extra"),
                                 execute=True)
        self.assertEqual(summary["rows_deleted"], 5)
        self.assertEqual(seen, [{"pks": sorted(row.pk for row in rows),
                                 "rows_visible": True}])

    def test_companion_intents_are_removed_by_the_commit_hook(self):
        # the batch itself registers no intent (the table carries no file);
        # the companion's list is what must still reach the storage — and
        # only after the commit which removed the rows that owned them
        seed(3)
        intents = [object(), object()]
        companion = classmethod(lambda cls, *, pks: list(intents))
        with mock.patch.object(CeleryTaskAttempt, "prune_extra", companion,
                               create=True), \
                mock.patch("system.retention_cleanup.delete_intents") as remove:
            with self.captureOnCommitCallbacks(execute=True):
                summary = run_policy(policy(cleanup_method="prune_extra"),
                                     execute=True)
                # storage is silent while the rows are only deleted-uncommitted
                remove.assert_not_called()
        self.assertEqual(summary["rows_deleted"], 3)
        remove.assert_called_once()
        self.assertEqual(list(remove.call_args.args[0]), intents)

    def test_companion_answerling_nothing_registers_no_hook(self):
        # the hook exists for files, not for ceremony: no intents, no storage
        seed(3)
        companion = classmethod(lambda cls, *, pks: None)
        with mock.patch.object(CeleryTaskAttempt, "prune_extra", companion,
                               create=True), \
                mock.patch("system.retention_cleanup.delete_intents") as remove:
            with self.captureOnCommitCallbacks(execute=True):
                run_policy(policy(cleanup_method="prune_extra"), execute=True)
        remove.assert_not_called()

    def test_preview_never_calls_the_companion(self):
        # the companion deletes rows of its own; a dry run which predicted the
        # fire may not retire a single one of them
        seed(4)
        calls = []
        companion = classmethod(
            lambda cls, *, pks: calls.append(list(pks)) or [])
        with mock.patch.object(CeleryTaskAttempt, "prune_extra", companion,
                               create=True):
            summary = run_policy(policy(cleanup_method="prune_extra"),
                                 execute=False)
        self.assertEqual(summary["would_delete"], 4)
        self.assertEqual(calls, [])

    def test_a_failing_companion_rolls_the_whole_batch_back(self):
        # the swept rows and the rows the companion retires are one unit: a
        # fire which cannot answer the companion question takes neither —
        # an orphan is the failure mode of #1505, and this is its refusal
        seed(4)
        def call(cls, *, pks):
            raise DatabaseError("the companion question could not be answered")
        with mock.patch.object(CeleryTaskAttempt, "prune_extra",
                               classmethod(call), create=True):
            summary = run_policy(policy(cleanup_method="prune_extra"),
                                 execute=True)
        self.assertTrue(summary["failures"])
        self.assertIn("could not be answered", summary["failures"][0])
        self.assertEqual(CeleryTaskAttempt.objects.count(), 4)
