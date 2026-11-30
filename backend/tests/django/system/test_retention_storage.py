"""The read-only promise and the gated preview of the retention CLI (#1500).

Three groups, matching the three acceptance lines of the issue:

*   **Zero mutation.** Every accepted mode is run with the statements captured:
    no INSERT, UPDATE or DELETE anywhere, and no task dispatch. A dry run which
    writes is the failure #1497 names, so it is asserted, not assumed.
*   **Unknown sizes, and the shape of a bound answer.** A table which is not
    there, an engine whose catalog is not read, a media root which is absent, a
    storage without a filesystem location and a count over its budget each
    answer a *named reason* and never a zero. The scan budget stops a scan of a
    large tree and says so, which is the large-dataset case without a large
    fixture.
*   **Refusals which a script can rely on.** An invalid selector, a destructive
    mode without its confirmation and a destructive mode without the
    deployment-wide opt-in all exit non-zero before reading anything, and the
    exit status distinguishes "asked wrongly" from "answered partially".

The database tests run against the test database whatever engine it uses: the
catalog reads are PostgreSQL-only by design and answer an unknown elsewhere, so
the shape assertions hold on both, and the PostgreSQL-only numbers are asserted
through the catalog functions rather than the report.
"""

import json
import os
from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from unittest import mock, skipUnless

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.db import connection

from system import retention_storage as storage
from system.retention_storage import (
    REASON_DIRECTORY_ABSENT, REASON_POLICY_UNKNOWN,
    REASON_SCAN_BUDGET_EXHAUSTED, REASON_SELECTOR_MISSING,
    REASON_TABLE_ABSENT, REASON_UNSUPPORTED_STORAGE, STATE_ESTIMATED,
    STATE_MEASURED, STATE_UNAVAILABLE, DatasetSpec, Quantity,
    RetentionStorageError, inspect_storage, measure_rows, policy_preview,
    scan_media)
from tests.django.sql_guard import write_counter

CUTOFF = datetime(2026, 1, 1, tzinfo=dt_timezone.utc)


def report_dict(report):
    """The report as it would be serialised, so the assertions read the JSON."""
    return json.loads(json.dumps(report, default=str))


def _with_manager_method(name, method, run):
    """Attach a manager method for one call, then take it away again.

    The preview seam reaches a *domain* selector (#1397), so the tests install
    one on the owning manager rather than mocking the seam: what is under test
    stays the real lookup path of ``policy_preview``.
    """
    from django.apps import apps

    manager = apps.get_model("system", "CeleryTaskAttempt").objects
    original = getattr(manager, name, None)
    setattr(manager, name, method)
    try:
        return run()
    finally:
        if original is None:
            delattr(manager, name)
        else:
            setattr(manager, name, original)


class QuantityTest(TestCase):
    """An unknown is never a zero, and a state is never a typo."""

    def test_unavailable_carries_a_reason_not_a_value(self):
        self.assertEqual(
            Quantity.unavailable(REASON_TABLE_ABSENT).as_dict(),
            {"state": STATE_UNAVAILABLE, "value": None,
             "reason": REASON_TABLE_ABSENT, "details": {}})

    def test_unavailable_rejects_a_value(self):
        with self.assertRaises(RetentionStorageError):
            Quantity(state=STATE_UNAVAILABLE, value=0)

    def test_unknown_state_is_refused(self):
        with self.assertRaises(RetentionStorageError):
            Quantity(state="probably")

    def test_states_are_distinguishable(self):
        measured = Quantity.measured(0)
        estimated = Quantity.estimated(0, "reltuples")
        unavailable = Quantity.unavailable("no_statistics")
        self.assertNotEqual(measured.as_dict(), estimated.as_dict())
        self.assertFalse(unavailable.is_answer)
        self.assertTrue(measured.is_answer)
        self.assertEqual(measured.value, estimated.value)


class ReadOnlyTest(TestCase):
    """The mode an operator runs before deciding must not decide anything."""

    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        self._override = override_settings(MEDIA_ROOT=self.media.name)
        self._override.enable()
        self.addCleanup(self._override.disable)
        for name in ("temporary_md_metadata_file", "logs"):
            Path(self.media.name, name).mkdir(parents=True, exist_ok=True)
            Path(self.media.name, name, "one.bin").write_bytes(b"x" * 128)

    def test_inspection_writes_nothing_and_dispatches_no_task(self):
        datasets = [DatasetSpec("system.celerytaskattempt", "system",
                                "CeleryTaskAttempt", "recorded_at")]
        with self.captureOnCommitCallbacks() as callbacks:
            with CaptureQueriesContext(connection) as captured:
                report = inspect_storage(datasets=datasets, cutoff=CUTOFF,
                                         include_counts=True)
        self.assertEqual(dict(write_counter(captured.captured_queries)), {})
        self.assertEqual(callbacks, [])
        for statement in captured.captured_queries:
            verb = statement["sql"].split(None, 1)[0].lower()
            self.assertIn(verb, ("select", "set", "begin", "commit", "savepoint",
                                 "release", "rollback"),
                          msg=f"unexpected statement {statement['sql'][:80]}")
        self.assertEqual(report["engine"]["read_only"], True)

    def test_preview_writes_nothing(self):
        policies = [SimpleNamespace(
            policy_id="demo", is_enabled=True, app_label="system",
            model_name="CeleryTaskAttempt", max_age_days=30, max_per_scope=10,
            min_per_scope=2, batch_size=500, max_rows_per_run=5000,
            max_seconds_per_run=60, selector_method="preview_for_retention")]
        asked = []

        def preview(cutoff=None, preview=False):
            asked.append(preview)
            return 7

        with CaptureQueriesContext(connection) as captured:
            report = _with_manager_method("preview_for_retention", preview,
                                          lambda: policy_preview(
                                              registry=lambda: policies,
                                              cutoff=CUTOFF))
        self.assertEqual(asked, [True], "a preview must ask as a preview")
        self.assertEqual(dict(write_counter(captured.captured_queries)), {})
        entry = report["policies"][0]
        self.assertEqual(entry["deletion_estimate"]["value"], 7)
        self.assertEqual(entry["deletion_estimate"]["state"], STATE_ESTIMATED)

    def test_a_selector_which_cannot_preview_is_not_called(self):
        """A selector without a preview mode is refused, never called blindly.

        Calling a manager method which may delete, because the preview had no
        way to tell it not to, is exactly the mutation a dry run must not risk
        (#1497). The refusal happens on the signature, before any call.
        """
        called = []

        def delete_expired(cutoff=None):
            called.append(cutoff)

        policies = [SimpleNamespace(
            policy_id="dangerous", is_enabled=True, app_label="system",
            model_name="CeleryTaskAttempt",
            selector_method="delete_expired")]
        report = _with_manager_method("delete_expired", delete_expired,
                                      lambda: policy_preview(
                                          registry=lambda: policies,
                                          cutoff=CUTOFF))
        self.assertEqual(called, [], "a non-preview selector must not run")
        estimate = report["policies"][0]["deletion_estimate"]
        self.assertEqual(estimate["state"], STATE_UNAVAILABLE)
        self.assertEqual(estimate["reason"], REASON_SELECTOR_MISSING)


class UnknownSizeTest(TestCase):
    """Every gap in the answer names itself."""

    def test_absent_table_is_an_absent_table(self):
        report = report_dict(inspect_storage(
            datasets=[DatasetSpec("missing", "system", "NoSuchModel")]))
        entry = report["datasets"][0]
        self.assertEqual(entry["unknowns"][0]["reason"], REASON_TABLE_ABSENT)
        self.assertEqual(entry["total_bytes"]["state"], STATE_UNAVAILABLE)
        self.assertIsNone(entry["total_bytes"]["value"])

    def test_unresolvable_model_is_reported_not_raised(self):
        report = report_dict(inspect_storage(
            datasets=[DatasetSpec("gone", "system", "DefinitelyNotThere")]))
        self.assertEqual(report["datasets"][0]["table"], None)
        self.assertTrue(report["datasets"][0]["unknowns"])

    def test_no_time_column_answers_a_reason(self):
        report = report_dict(inspect_storage(
            datasets=[DatasetSpec("attempt", "system", "CeleryTaskAttempt",
                                  "not_a_column")],
            media=False, cutoff=CUTOFF))
        entry = report["datasets"][0]
        self.assertIsNone(entry["time_field"])
        self.assertEqual(entry["rows_before_cutoff"]["reason"], "no_time_column")

    def test_no_cutoff_answers_a_reason(self):
        report = report_dict(inspect_storage(
            datasets=[DatasetSpec("attempt", "system", "CeleryTaskAttempt",
                                  "recorded_at")], media=False))
        self.assertEqual(report["datasets"][0]["rows_before_cutoff"]["reason"],
                         "no_cutoff")

    def _seed_attempts(self, count):
        from django.utils import timezone

        from system.models import CeleryTaskAttempt

        CeleryTaskAttempt.objects.bulk_create([
            CeleryTaskAttempt(task_id=f"task-{index}", attempt_no=0,
                              task_name="tests.retention",
                              started_at=timezone.now())
            for index in range(count)])
        return count

    def test_row_count_over_its_budget_is_declined(self):
        """The large-dataset case: over budget answers no number, not a slow one."""
        seeded = self._seed_attempts(3)
        table = DatasetSpec("a", "system", "CeleryTaskAttempt").table_name()
        declined = measure_rows(table, max_rows=0)
        self.assertEqual(declined.state, STATE_UNAVAILABLE)
        self.assertEqual(declined.reason, "count_budget_declined")
        measured = measure_rows(table, max_rows=10)
        self.assertEqual(measured.state, STATE_MEASURED)
        self.assertEqual(measured.value, seeded)

    def test_a_column_name_which_is_not_a_column_is_refused(self):
        table = DatasetSpec("a", "system", "CeleryTaskAttempt").table_name()
        with self.assertRaises(RetentionStorageError):
            measure_rows(table, max_rows=10, time_column='x" or 1=1 --',
                         until=CUTOFF)

    def test_the_age_bound_counts_only_rows_before_its_cutoff(self):
        """``--cutoff`` is the age bound a policy would decide against.

        One row is put before the cutoff and the rest after it, so the answer
        can only be right if the bound reached the statement: a preview which
        silently ignored its cutoff would count every row and read as a policy
        which is about to delete the whole table.
        """
        from django.utils import timezone

        from system.models import CeleryTaskAttempt

        self._seed_attempts(3)
        CeleryTaskAttempt.objects.filter(task_id="task-0").update(
            recorded_at=timezone.now() - timedelta(days=400))
        table = DatasetSpec("a", "system", "CeleryTaskAttempt").table_name()
        cutoff = timezone.now() - timedelta(days=100)
        before = measure_rows(table, max_rows=10, time_column="recorded_at",
                              until=cutoff)
        self.assertEqual(before.state, STATE_MEASURED)
        self.assertEqual(before.value, 1,
                         "only the row older than the cutoff may count")

    def test_rows_are_estimated_unless_measured_is_asked(self):
        estimated = report_dict(inspect_storage(
            datasets=[DatasetSpec("attempt", "system", "CeleryTaskAttempt")],
            media=False))["datasets"][0]["rows"]
        self.assertIn(estimated["state"], (STATE_ESTIMATED, STATE_UNAVAILABLE))
        measured = report_dict(inspect_storage(
            datasets=[DatasetSpec("attempt", "system", "CeleryTaskAttempt")],
            media=False, include_counts=True))["datasets"][0]["rows"]
        self.assertEqual(measured["state"], STATE_MEASURED)

    @skipUnless(connection.vendor == "postgresql",
                "the statement timeout is a PostgreSQL setting")
    def test_the_statement_timeout_costs_the_report_nothing(self):
        """Bounding this report must not be the reason it answers nothing.

        A ``SET`` value is not a bind parameter in PostgreSQL, so the obvious
        ``SET LOCAL statement_timeout = %s`` reaches the server as
        ``SET … = $1`` and raises. Caught as a failed read, that would leave
        every size reading in the report unavailable and a baseline exit at
        ``2`` — while an engine which skips the statement entirely stays
        green, so only a PostgreSQL run can see it.
        """
        report = report_dict(inspect_storage(
            datasets=[DatasetSpec("attempt", "system", "CeleryTaskAttempt")],
            media=False))
        self.assertEqual(report["unknowns"], [],
                         "the report bounded itself and lost its catalog read")
        self.assertEqual(
            report["datasets"][0]["total_bytes"]["state"], STATE_MEASURED)

    def test_default_datasets_name_a_table_the_deployment_has(self):
        """Every entry of the default baseline resolves to a table.

        An abstract model is never registered with the app registry and has no
        table, so naming one makes the baseline an operator is told to keep
        answer ``table_absent`` for that dataset and exit ``2`` on every run —
        a reading which can never be clean is not a baseline. The lookup
        failing is exactly that case, so it is reported rather than allowed to
        raise. Independent of the engine, because the answer is model metadata
        and not catalog state.
        """
        from django.apps import apps as django_apps

        from system.management.commands.retention import DEFAULT_DATASETS

        self.assertEqual(len(DEFAULT_DATASETS), 6)
        for app_label, model_name, _time_field, _prefixes in DEFAULT_DATASETS:
            name = "%s.%s" % (app_label, model_name)
            try:
                model = django_apps.get_model(app_label, model_name)
            except LookupError as exc:
                self.fail("%s names no model of this deployment, so it has no "
                          "table to size: %s" % (name, exc))
            self.assertFalse(
                model._meta.swapped,
                "%s is swapped out and has no table of its own" % name)
            self.assertTrue(
                model._meta.fields,
                "%s has no fields at all" % name)

    @skipUnless(connection.vendor == "postgresql",
                "the size catalog is a PostgreSQL catalog")
    def test_every_default_dataset_answers_its_bytes(self):
        """A dataset without a TOAST table still answers its bytes.

        ``pg_total_relation_size(0)`` — the OID a TOAST-less table carries in
        ``reltoastrelid`` — raises rather than answering zero, and the read
        sits inside one handler for the whole catalog pass, so one such table
        costs every dataset its sizes and turns the baseline into exit ``2``.
        A table of narrow columns only is exactly that case, so the six
        datasets an operator's baseline reads are each asserted to answer, by
        name.
        """
        from system.management.commands.retention import DEFAULT_DATASETS

        datasets = [
            DatasetSpec("%s.%s" % (app_label, model_name),
                        app_label, model_name, time_field, prefixes)
            for app_label, model_name, time_field, prefixes
            in DEFAULT_DATASETS]
        report = report_dict(inspect_storage(datasets=datasets, media=False))
        self.assertEqual(
            report["unknowns"], [],
            "the catalog pass lost its read: %s" % (report["unknowns"],))
        self.assertEqual(len(report["datasets"]), len(datasets))
        for entry in report["datasets"]:
            self.assertEqual(
                entry["total_bytes"]["state"], STATE_MEASURED,
                "%s answered no bytes" % (entry["id"],))
            self.assertEqual(
                entry["toast_bytes"]["state"], STATE_MEASURED,
                "%s answered no TOAST bytes" % (entry["id"],))

    @skipUnless(connection.vendor == "postgresql",
                "the size catalog is a PostgreSQL catalog")
    def test_a_table_without_toast_answers_zero_not_an_unknown(self):
        """No TOAST table is measured zero, not a question with no answer.

        A table of narrow columns only gets no TOAST table at all, so its
        ``reltoastrelid`` is ``0`` — and ``pg_total_relation_size(0)`` raises
        instead of answering zero. Deterministic probe table, because whether
        a model's columns are wide enough for a TOAST table is nobody's
        contract.
        """
        table = "retention_no_toast_probe"
        with connection.cursor() as cursor:
            cursor.execute(
                'create table "%s" (id integer primary key)' % table)
            self.addCleanup(
                lambda: connection.cursor().execute(
                    'drop table if exists "%s"' % table))
            cursor.execute(
                "select reltoastrelid from pg_catalog.pg_class"
                " where relname = %s", (table,))
            self.assertEqual(cursor.fetchone()[0], 0,
                             "the probe must be TOAST-less to test this")
            catalog = storage.catalog_sizes(cursor, table)
        self.assertEqual(catalog["toast_bytes"], 0)
        self.assertGreaterEqual(catalog["total_bytes"], 0)


class MediaScanTest(TestCase):
    """Bytes and inodes below the media root, within the reader's own budget."""

    def test_totals_and_inodes(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        root = Path(media.name)
        (root / "probe_responses" / "registry.probresult" / "1").mkdir(
            parents=True)
        for index in range(3):
            (root / "probe_responses" / "registry.probresult" / "1"
             / f"body{index}").write_bytes(b"y" * 100)
        with override_settings(MEDIA_ROOT=media.name):
            report = scan_media(prefixes=["probe_responses"])
        self.assertEqual(report["bytes"].state, STATE_MEASURED)
        self.assertEqual(report["bytes"].value, 300)
        self.assertEqual(report["files"].value, 3)
        self.assertTrue(report["complete"])
        self.assertEqual(report["largest"][0]["name"], "probe_responses")

    def test_scan_stops_at_its_budget_and_says_so(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        root = Path(media.name) / "temporary_md_metadata_file"
        for index in range(12):
            (root / f"job{index}").mkdir(parents=True)
            (root / f"job{index}" / "file").write_bytes(b"z")
        with override_settings(MEDIA_ROOT=media.name):
            report = scan_media(prefixes=["temporary_md_metadata_file"],
                                node_budget=4)
        self.assertFalse(report["complete"])
        self.assertEqual(report["scan_reason"], REASON_SCAN_BUDGET_EXHAUSTED)
        self.assertLessEqual(report["visited_nodes"], 4)

    def test_an_empty_directory_answers_zero_not_unknown(self):
        """The other side of the same promise as the test below it.

        An existing but empty media root is a measurement of nothing, which is
        a different statement from a media root which is not there at all — and
        an operator deciding whether a policy has anything to take back reads
        exactly that difference.
        """
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        with override_settings(MEDIA_ROOT=media.name):
            report = scan_media()
        self.assertEqual(report["bytes"].state, STATE_MEASURED)
        self.assertEqual(report["bytes"].value, 0)
        self.assertEqual(report["files"].value, 0)
        self.assertTrue(report["complete"])
        self.assertNotIn("scan_reason", report)

    def test_a_prefix_which_is_not_there_answers_no_number(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        with override_settings(MEDIA_ROOT=media.name):
            report = scan_media(prefixes=["probe_responses"])
        self.assertEqual(report["bytes"].state, STATE_UNAVAILABLE)
        self.assertEqual(report["scan_reason"], REASON_DIRECTORY_ABSENT)

    def test_absent_directory_is_not_zero(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        with override_settings(MEDIA_ROOT=str(Path(media.name) / "absent")):
            report = scan_media()
        self.assertEqual(report["scan_reason"], REASON_DIRECTORY_ABSENT)
        self.assertEqual(report["bytes"].state, STATE_UNAVAILABLE)

    def test_no_filesystem_location_is_an_uncovered_scope(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        with override_settings(MEDIA_ROOT=media.name):
            with mock.patch.object(storage, "storage_location",
                                   lambda name=None: None):
                report = report_dict(inspect_storage(
                    datasets=[DatasetSpec(
                        "a", "system", "CeleryTaskAttempt",
                        media_prefixes=("probe_responses",))]))
        self.assertEqual(report["media"]["bytes"]["reason"],
                         REASON_UNSUPPORTED_STORAGE)
        self.assertIn({"what": "media", "reason": REASON_UNSUPPORTED_STORAGE},
                      report["unknowns"])

    def test_no_path_reaches_the_report(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        (Path(media.name) / "logs").mkdir()
        (Path(media.name) / "logs" / "dump").write_bytes(b"x")
        with override_settings(MEDIA_ROOT=media.name):
            payload = report_dict(inspect_storage(
                datasets=[DatasetSpec("a", "system", "CeleryTaskAttempt")]))
        serialised = json.dumps(payload, default=str)
        self.assertNotIn(str(Path(media.name).resolve()), serialised)
        self.assertNotIn(media.name, serialised)
        for key in ("password", "secret", "dsn", "uri"):
            self.assertNotIn(key, {k.lower() for k in payload})


class DeterminismTest(TestCase):
    """The same question, asked twice, gets the same answer."""

    def test_two_reports_with_one_cutoff_agree(self):
        datasets = [DatasetSpec("a", "system", "CeleryTaskAttempt",
                                "recorded_at")]
        first = report_dict(inspect_storage(datasets=datasets, cutoff=CUTOFF,
                                            media=False))
        second = report_dict(inspect_storage(datasets=datasets, cutoff=CUTOFF,
                                             media=False))
        first.pop("generated_at"), second.pop("generated_at")
        self.assertEqual(first, second)
        self.assertEqual(first["cutoff"], CUTOFF.isoformat())


class CommandTest(TestCase):
    """The operator surface: refusals, exit statuses and machine-readable output."""

    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        for prefix in ("logs", "temporary_md_metadata_file",
                       "probe_responses"):
            Path(self.media.name, prefix).mkdir(parents=True, exist_ok=True)
            (Path(self.media.name, prefix) / "one").write_bytes(b"x" * 64)
        self._override = override_settings(MEDIA_ROOT=self.media.name)
        self._override.enable()
        self.addCleanup(self._override.disable)
        self.out, self.err = StringIO(), StringIO()

    def run_command(self, *args, **kwargs):
        """The command's exit status, however it signalled it.

        The command refuses with ``SystemExit`` like the other operator
        commands of the repository, so the status is read from there; a run
        which answers everything returns no code at all, which means zero.
        """
        try:
            code = call_command("retention", *args, stdout=self.out,
                                stderr=self.err, **kwargs)
        except SystemExit as exited:
            code = exited.code
        return 0 if code is None else code

    def refused(self, *args, **kwargs):
        """A refusal: its exit status and what it told the operator."""
        with self.assertRaises(SystemExit) as exited:
            call_command("retention", *args, stdout=self.out,
                         stderr=self.err, **kwargs)
        return exited.exception.code

    def inspected_json(self, *args):
        """The exit status and parsed report of an accepted ``inspect`` run.

        A baseline which exits ``2`` must say which answer it left out, so the
        status is asserted together with the report that produced it.
        """
        status = self.run_command("inspect", "--format", "json", *args)
        text = self.out.getvalue()
        return status, (json.loads(text) if text.strip() else {})

    def test_inspect_json_is_scriptable(self):
        status, payload = self.inspected_json()
        self.assertEqual(
            status, 0, "the baseline owes a clean exit; unknowns: %s, "
            "coverage: %s" % (payload.get("unknowns"), payload.get("coverage")))
        self.assertIn("datasets", payload)
        self.assertIn("coverage", payload)
        self.assertIn("lifetime_settings", payload)
        self.assertNotIn(str(Path(self.media.name).resolve()),
                         self.out.getvalue())

    def test_inspect_reports_its_own_scope_coverage(self):
        status, payload = self.inspected_json()
        self.assertEqual(
            status, 0, "the baseline owes a clean exit; unknowns: %s, "
            "coverage: %s" % (payload.get("unknowns"), payload.get("coverage")))
        coverage = payload["coverage"]
        self.assertEqual(
            sum(len(coverage[key]) for key in coverage),
            len(payload["datasets"]))

    def test_text_output_keeps_an_estimate_labelled(self):
        self.run_command("inspect", "--dataset", "system.CeleryTaskAttempt")
        text = self.out.getvalue()
        self.assertIn("Datasets", text)
        if connection.vendor == "postgresql":
            self.assertIn("estimated", text)

    def test_unknown_dataset_selector_is_a_usage_error(self):
        self.assertEqual(
            self.refused("inspect", "--dataset", "not-a-model",
                         "--format", "json"), 1)
        self.assertIn("APP.MODEL", self.err.getvalue())

    def test_cleanup_refuses_without_a_confirmation(self):
        self.assertEqual(self.refused("cleanup", "--policy", "demo"), 1)
        self.assertIn("--dry-run", self.err.getvalue())

    def test_cleanup_refuses_without_a_policy(self):
        self.assertEqual(self.refused("cleanup", "--dry-run"), 1)
        self.assertIn("--policy", self.err.getvalue())

    def test_cleanup_refuses_a_wildcard(self):
        self.assertEqual(
            self.refused("cleanup", "--policy", "all", "--dry-run"), 1)
        self.assertIn("refuses 'all'", self.err.getvalue())

    def test_cleanup_needs_the_deployment_wide_opt_in(self):
        with override_settings(RETENTION_CLEANUP_ENABLED=False):
            self.assertEqual(
                self.refused("cleanup", "--policy", "demo", "--confirm"), 1)
        self.assertIn("RETENTION_CLEANUP_ENABLED", self.err.getvalue())

    def test_confirmed_preview_still_mutates_nothing(self):
        with override_settings(RETENTION_CLEANUP_ENABLED=True):
            with CaptureQueriesContext(connection) as captured:
                status = self.run_command("cleanup", "--policy", "demo",
                                          "--confirm", "--format", "json")
        self.assertEqual(dict(write_counter(captured.captured_queries)), {})
        self.assertEqual(status, 2)
        payload = json.loads(self.out.getvalue())
        self.assertEqual(payload["mode"], "confirmed_preview")
        self.assertEqual(payload["mutations"]["rows_deleted"], 0)
        self.assertEqual(payload["mutations"]["tasks_dispatched"], 0)
        self.assertEqual(payload["unknowns"][0]["reason"],
                         REASON_POLICY_UNKNOWN)

    def test_a_partial_report_exits_two(self):
        with override_settings(RETENTION_CLEANUP_ENABLED=True):
            status = self.run_command("policies", "--policy", "demo",
                                      "--format", "json")
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(self.out.getvalue())["unknowns"][0]["reason"],
                         REASON_POLICY_UNKNOWN)

    def test_an_unanswered_dataset_exits_two(self):
        status = self.run_command("inspect", "--dataset",
                                  "system.NoSuchModel", "--format", "json")
        self.assertEqual(status, 2)

    def test_bad_cutoff_is_a_usage_error(self):
        self.assertEqual(
            self.refused("inspect", "--cutoff", "last tuesday",
                         "--format", "json"), 1)
        self.assertIn("ISO 8601", self.err.getvalue())

    def test_output_file_holds_the_json(self):
        target = Path(self.media.name) / "baseline.json"
        self.run_command("inspect", "--format", "json",
                         "--output", str(target))
        payload = json.loads(target.read_text())
        self.assertIn("totals", payload)
        self.assertEqual(self.out.getvalue(), "")

    def test_a_policies_selection_without_the_registry_is_not_an_error(self):
        """#1499 may not be installed yet: the list is empty, the exit is clean.

        The CLI must work on a deployment where the registry has not landed,
        and say so — it never invents a policy to fill the gap.
        """
        if os.path.exists(os.path.join(
                os.path.dirname(storage.__file__), "retention_policies.py")):
            self.skipTest("#1499's registry is installed in this checkout")
        self.assertEqual(self.run_command("policies", "--format", "json"), 0)
        payload = json.loads(self.out.getvalue())
        self.assertEqual(payload["policies"], [])


class PreviewSeamTest(TestCase):
    """The seam to #1499 reads the registry; it never replaces it."""

    def policy(self, **kwargs):
        base = dict(policy_id="demo", is_enabled=False, app_label="system",
                    model_name="CeleryTaskAttempt", max_age_days=None,
                    max_per_scope=None, min_per_scope=2, batch_size=100,
                    max_rows_per_run=1000, max_seconds_per_run=30)
        base.update(kwargs)
        return SimpleNamespace(**base)

    def test_selection_is_exact_and_rejects_an_invalid_selector(self):
        policies = [self.policy(policy_id="a", is_enabled=True),
                    self.policy(policy_id="b")]
        report = policy_preview(registry=lambda: policies, ids=["b", "ghost"])
        self.assertEqual([p["id"] for p in report["policies"]], ["b"])
        self.assertEqual(report["unknowns"],
                         [{"what": "ghost", "reason": REASON_POLICY_UNKNOWN}])

    def test_enabled_only_never_silently_includes_a_disabled_policy(self):
        policies = [self.policy(policy_id="a", is_enabled=False)]
        report = policy_preview(registry=lambda: policies, ids=["a"],
                                enabled_only=True)
        self.assertEqual(report["policies"], [])
        self.assertEqual(report["unknowns"][0]["reason"],
                         REASON_POLICY_UNKNOWN)

    def test_bounds_are_echoed_with_their_null_states(self):
        report = policy_preview(registry=lambda: [self.policy()])
        bounds = report["policies"][0]["bounds"]
        self.assertIsNone(bounds["max_age_days"])
        self.assertIsNone(bounds["max_per_scope"])
        self.assertEqual(bounds["min_per_scope"], 2)

    def test_a_policy_without_a_selector_estimates_nothing(self):
        report = policy_preview(registry=lambda: [self.policy()])
        estimate = report["policies"][0]["deletion_estimate"]
        self.assertEqual(estimate["state"], STATE_UNAVAILABLE)
        self.assertEqual(estimate["reason"], REASON_SELECTOR_MISSING)
        self.assertIsNone(estimate["value"])

    def test_a_failing_selector_degrades_its_own_policy(self):
        policies = [self.policy(selector_method="preview_for_retention")]

        def boom(cutoff=None, preview=False):
            raise RuntimeError("the domain said no")

        report = _with_manager_method("preview_for_retention", boom,
                                      lambda: policy_preview(
                                          registry=lambda: policies))
        estimate = report["policies"][0]["deletion_estimate"]
        self.assertEqual(estimate["state"], STATE_UNAVAILABLE)
        self.assertEqual(estimate["reason"], "query_failed")

    def test_the_default_registry_absence_is_not_an_error(self):
        """Without #1499 installed the preview answers an empty list."""
        if os.path.exists(os.path.join(os.path.dirname(storage.__file__),
                                       "retention_policies.py")):
            self.skipTest("#1499's registry is installed in this checkout")
        self.assertEqual(list(storage._default_registry()), [])
        self.assertEqual(policy_preview()["policies"], [])


class LifetimeSettingsTest(TestCase):
    """A configured zero and an unconfigured bound stay two different answers."""

    def test_missing_key_is_none_not_zero(self):
        answers = storage.lifetime_settings()
        self.assertIn("RETENTION_CLEANUP_ENABLED", answers)
        with override_settings(SLOW_REQUEST_DUMP_RETENTION_DAYS=0):
            answers = storage.lifetime_settings()
        self.assertEqual(answers["SLOW_REQUEST_DUMP_RETENTION_DAYS"], 0)
        self.assertIsNone(answers.get("NO_SUCH_BOUND_AT_ALL"))


class FormatTest(TestCase):
    def test_bytes_and_the_unknown_are_visibly_different(self):
        self.assertEqual(storage.format_bytes(0), "0 B")
        self.assertEqual(storage.format_bytes(None), "unknown")
        self.assertTrue(storage.format_bytes(1536).startswith("1.5"))

    def test_command_keeps_the_evidence_class_visible(self):
        from system.management.commands.retention import Command

        render = Command._format_quantity
        self.assertEqual(render({"state": STATE_UNAVAILABLE,
                                 "reason": REASON_TABLE_ABSENT}),
                         "unknown (table_absent)")
        self.assertEqual(
            render({"state": STATE_ESTIMATED, "value": 5, "reason": "reltuples"},
                   size=False),
            "~5 (estimated: reltuples)")
        self.assertEqual(
            render({"state": STATE_MEASURED, "value": 1024}, size=True),
            "1.0 KiB")
