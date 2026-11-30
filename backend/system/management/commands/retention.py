"""Read what the storage holds, and preview what a policy would take back (#1500).

The operator path over the read-only inspection of
:mod:`system.retention_storage`. Three subcommands, one promise between them:
nothing here deletes, and the mode which could is gated twice over.

*   ``inspect`` answers estimated **and** measured table, index and TOAST sizes,
    rows and media bytes/inodes, all within the bounds the reader declares —
    plus the unknowns it could not answer, because #1497 requires an unknown to
    stay distinguishable from a zero.
*   ``policies`` lists the registered retention policies and what they are
    configured to do, and previews the rows they would take back by asking the
    owning manager (#1397). The registry and the eligibility rules are #1499's;
    this command reads them and never reimplements them.
*   ``cleanup`` is the *preview* of that deletion. It requires ``--dry-run``, or
    ``--confirm`` together with the deployment-wide opt-in of #1497, and even
    then it only reaches what the policy's own declared selector answers with
    ``preview=True``. An actual deletion is the executor of #1499 and its task,
    with its advisory lock and its batch budget; two deletion engines over one
    policy is the failure mode #1497 names, so this command has none.

Machine-readable output is the point rather than a nicety: an operator keeps a
baseline, diffs two reports and scripts the answer. The exit status is part of
that contract — ``0`` everything answered, ``2`` a report which came back
partial, ``1`` a bad selector or a refused mode — so a scheduled baseline run
fails loudly when the deployment stopped answering.

Nothing in the output is a filesystem path, a URL or a credential: sizes,
counts, table names from Django's own metadata, settings keys and storage
backend classes.
"""

import json
from datetime import datetime, timezone as dt_timezone

from django.core.management.base import BaseCommand

from system.retention_storage import (
    MAX_MEASURED_ROWS, MEDIA_SCAN_NODE_BUDGET, REASON_UNSUPPORTED_STORAGE,
    STATE_MEASURED, RetentionStorageError, format_bytes, inspect_storage,
    policy_preview)


#: the datasets the inspection names by default: the tables #1497's provisional
#: proposal puts forward as candidates, so the baseline an operator takes
#: before opting any of them in is already about those tables. Not a policy and
#: not an allowlist — ``--dataset`` selects any model the deployment has, and a
#: name which does not resolve is reported rather than skipped. Every entry
#: names a **concrete** model: an abstract one has no table to size, and a
#: default which can never answer would exit ``2`` on every run
DEFAULT_DATASETS = (
    ("system", "CeleryTaskAttempt", "recorded_at", None),
    ("notify", "BackgroundProcess", "date_created", None),
    ("notify", "OperationalIncident", "date_created", None),
    # the concrete WMS GetCapabilities result, not ``ProbeResult``: that is the
    # abstract base of the probe results, and only the concrete ones carry rows
    # and the response body stored below the prefix
    ("registry", "GetCapabilitiesProbeResult", "date_created",
     ("probe_responses",)),
    ("registry", "HarvestingLog", "timestamp", None),
    ("registry", "TemporaryMdMetadataFile", None,
     ("temporary_md_metadata_file",)),
)

#: the subdirectory of the media root the slow request dumps of #888 fall into.
#: Named here because it belongs to no model: it is the only media prefix whose
#: lifetime is set by a setting rather than by a FileField's owner
DUMP_SUBDIR = "logs"

EXIT_PARTIAL = 2


class Command(BaseCommand):
    help = ("Inspect storage growth and preview retention policies, read-only "
            "(#1500). 'inspect' reports table, index, TOAST and media sizes "
            "with their evidence class; 'policies' lists what #1499's registry "
            "says and what it would take back; 'cleanup' previews one policy "
            "and needs --dry-run or --confirm. Nothing here deletes: a "
            "deletion is the executor's, behind its own lock and budget.")

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="mode", required=True)

        inspect_parser = subparsers.add_parser(
            "inspect", help="report sizes, rows and media bytes without "
            "changing anything")
        self._add_common_arguments(inspect_parser)
        inspect_parser.add_argument(
            "--dataset", action="append", dest="datasets", metavar="APP.MODEL",
            help="inspect this model (repeatable); defaults to the datasets "
            "#1497 proposes as policy candidates. Names a model, never a table "
            "or a path.")
        inspect_parser.add_argument(
            "--all-datasets", action="store_true",
            help="inspect every model the deployment has registered, not only "
            "the default candidates")
        inspect_parser.add_argument(
            "--count-rows", action="store_true",
            help="measure row counts instead of using the planner's "
            "estimate; bounded by --max-rows, and declined rather than run "
            "when a table is larger than that budget")
        inspect_parser.add_argument(
            "--no-media", action="store_true",
            help="skip the media scan (its own budget, its own unknown)")
        inspect_parser.add_argument(
            "--node-budget", type=int, default=MEDIA_SCAN_NODE_BUDGET,
            metavar="NODES", help="media tree nodes to visit before the scan "
            "stops and says so (default: %(default)s)")
        inspect_parser.add_argument(
            "--max-rows", type=int, default=MAX_MEASURED_ROWS, metavar="ROWS",
            help="row count budget for --count-rows (default: %(default)s)")
        inspect_parser.add_argument(
            "--index-limit", type=int, default=20,
            help="largest indexes to name per table (default: %(default)s)")

        policies_parser = subparsers.add_parser(
            "policies", help="list the registered policies and what they "
            "would take back")
        self._add_common_arguments(policies_parser)
        policies_parser.add_argument(
            "--policy", action="append", dest="policies", metavar="ID",
            help="only this policy (repeatable); 'all' or omitted means every "
            "registered policy. An unknown id is an error, never a skip.")
        policies_parser.add_argument(
            "--enabled-only", action="store_true",
            help="restrict the selection to policies the deployment has "
            "enabled")

        cleanup_parser = subparsers.add_parser(
            "cleanup", help="preview the deletion one policy is about; "
            "read-only in every accepted mode")
        self._add_common_arguments(cleanup_parser)
        cleanup_parser.add_argument(
            "--policy", action="append", dest="policies", metavar="ID",
            help="the policy to preview (repeatable); required, because a "
            "destructive mode never works over a wildcard")
        cleanup_parser.add_argument(
            "--dry-run", action="store_true",
            help="report what would go and change nothing")
        cleanup_parser.add_argument(
            "--confirm", action="store_true",
            help="the explicit confirmation which accepts that a preview of a "
            "deletion is being taken; still deletes nothing here")
        cleanup_parser.add_argument(
            "--enabled-only", action="store_true",
            help="refuse to preview a policy the deployment has not enabled")

    def _add_common_arguments(self, parser):
        parser.add_argument(
            "--format", choices=("text", "json"), default="text",
            help="text for a human reading the terminal, json for a baseline "
            "file, a ticket or a diff (default: %(default)s)")
        parser.add_argument(
            "--output", default=None, metavar="PATH",
            help="write the report here instead of stdout (json is written "
            "verbatim, so a diff of two baselines is a diff of the data)")
        parser.add_argument(
            "--cutoff", default=None, metavar="ISO-8601",
            help="the instant an age bound decides against; pass the same "
            "value twice to answer the same question twice")

    def handle(self, *args, **options):
        try:
            cutoff = self._cutoff(options)
            if options["mode"] == "inspect":
                report = self._inspect(options, cutoff)
            elif options["mode"] == "policies":
                report = self._policies(options, cutoff)
            else:
                report = self._cleanup(options, cutoff)
        except RetentionStorageError as exc:
            self.stderr.write(self.style.ERROR(str(exc)))
            raise SystemExit(1)

        payload = json.dumps(report, indent=2, sort_keys=True, default=str)
        self._write(options, payload)

        if options["format"] == "text":
            self._render(options["mode"], report)
        if self._is_partial(report):
            raise SystemExit(EXIT_PARTIAL)

    # -- the three modes ----------------------------------------------------

    def _inspect(self, options, cutoff):
        datasets = self._datasets(options)
        return inspect_storage(
            datasets=datasets,
            include_counts=bool(options["count_rows"]),
            cutoff=cutoff,
            media=not options["no_media"],
            extra_media_prefixes=() if options["no_media"] else (DUMP_SUBDIR,),
            node_budget=options["node_budget"],
            index_limit=options["index_limit"],
            max_rows=options["max_rows"])

    def _policies(self, options, cutoff):
        return policy_preview(
            ids=options.get("policies"),
            cutoff=cutoff,
            enabled_only=bool(options.get("enabled_only")))

    def _cleanup(self, options, cutoff):
        """The gated preview; see the module docstring for why it cannot delete."""
        selected = options.get("policies")
        if not selected:
            raise RetentionStorageError(
                "cleanup names at least one --policy: a destructive mode never "
                "works over every registered policy at once. Run 'policies' "
                "first to see what is registered")
        if "all" in [str(item).lower() for item in selected]:
            raise RetentionStorageError(
                "cleanup refuses 'all': name the policies you have reviewed. "
                "'policies' lists them")
        if not options["dry_run"] and not options["confirm"]:
            raise RetentionStorageError(
                "this previews a deletion of live rows. Run with --dry-run to "
                "see the scope, or with --confirm to state that you reviewed "
                "it; both read the database only")
        if options["confirm"] and not self._global_opt_in():
            raise RetentionStorageError(
                "the deployment has not opted into retention cleanup "
                "(RETENTION_CLEANUP_ENABLED, #1497). Nothing is previewed "
                "against a destructive policy the operator has not enabled")

        report = policy_preview(
            ids=selected, cutoff=cutoff,
            enabled_only=bool(options.get("enabled_only")))
        report["mode"] = "dry_run" if options["dry_run"] else "confirmed_preview"
        report["mutations"] = {
            "rows_deleted": 0, "files_deleted": 0, "tasks_dispatched": 0,
            "note": "this command has no deletion path; the executor of #1499 "
                    "owns it, with its advisory lock and batch budget",
        }
        return report

    # -- selection ----------------------------------------------------------

    def _datasets(self, options):
        from system.retention_storage import DatasetSpec

        if options.get("datasets"):
            specs = []
            for name in options["datasets"]:
                parts = str(name).split(".")
                if len(parts) != 2 or not all(parts):
                    raise RetentionStorageError(
                        f"--dataset {name!r} is not APP.MODEL")
                app_label, model_name = parts
                specs.append(DatasetSpec(
                    id=f"{app_label}.{model_name}", app_label=app_label,
                    model_name=model_name))
            return specs
        if options.get("all_datasets"):
            return self._all_datasets()
        return [
            DatasetSpec(id=f"{app}.{model}", app_label=app, model_name=model,
                        time_field=time_field,
                        media_prefixes=prefixes)
            for app, model, time_field, prefixes in DEFAULT_DATASETS]

    @staticmethod
    def _all_datasets():
        """Every concrete model, each declared with its own closest timestamp.

        Bounded by what the registry already holds in memory rather than by a
        query: no table is touched here, so ``--all-datasets`` costs the catalog
        lookups of its report and nothing else.
        """
        from django.apps import apps as django_apps

        from system.retention_storage import DatasetSpec

        candidates = ("updated_timestamp", "created_timestamp", "updated_at",
                      "created_at", "recorded_at", "timestamp", "date")
        specs = []
        for model in django_apps.get_models():
            if model._meta.abstract or model._meta.swapped:
                continue
            time_field = next(
                (name for name in candidates
                 if any(getattr(field, "name", None) == name
                        for field in model._meta.fields)), None)
            specs.append(DatasetSpec(
                id=f"{model._meta.app_label}.{model._meta.model_name}",
                app_label=model._meta.app_label,
                model_name=model._meta.model_name,
                time_field=time_field))
        return specs

    @staticmethod
    def _cutoff(options):
        value = options.get("cutoff")
        if value in (None, ""):
            return None
        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError as exc:
            raise RetentionStorageError(
                f"--cutoff {value!r} is not an ISO 8601 timestamp") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_timezone.utc)
        return parsed

    @staticmethod
    def _global_opt_in():
        from django.conf import settings

        return bool(getattr(settings, "RETENTION_CLEANUP_ENABLED", False))

    # -- output -------------------------------------------------------------

    def _write(self, options, payload):
        path = options.get("output")
        if not path:
            if options["format"] == "json":
                self.stdout.write(payload)
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.write("\n")
        except OSError as exc:
            raise RetentionStorageError(
                f"cannot write the report to the given file "
                f"({type(exc).__name__})") from exc

    def _is_partial(self, report):
        """Whether the report had to leave an answer out.

        An unknown is a legitimate finding, so the run still succeeds; but a
        baseline which silently grew unknowns must not read as a clean run.
        """
        if report.get("unknowns"):
            return True
        coverage = report.get("coverage") or {}
        return bool(coverage.get("unavailable"))

    def _render(self, mode, report):
        if mode == "inspect":
            self._render_inspect(report)
        else:
            self._render_policies(report)

    def _render_inspect(self, report):
        self._render_storage(report)
        self._render_media(report)
        self._render_datasets(report)
        self._render_coverage(report)
        self._render_lifetimes(report)

    def _render_storage(self, report):
        totals = report["totals"]
        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("Storage"))
        self.stdout.write(f"  database    "
                          f"{self._format_quantity(totals['database_bytes'], size=True)}")
        self.stdout.write(f"  schema sum  "
                          f"{self._format_quantity(totals['schema_estimate_bytes'], size=True)}")
        growth = report.get("growth") or {}
        if growth.get("unaccounted_bytes") is not None:
            self.stdout.write(
                self.style.NOTICE(
                    f"  not returned to the OS: "
                    f"{format_bytes(growth['unaccounted_bytes'])} (dead tuples, "
                    f"free space, WAL) — deletion does not guarantee its "
                    f"reclamation (#1497)"))

    def _render_media(self, report):
        media = report.get("media") or {}
        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("Media storage"))
        self.stdout.write(f"  bytes  "
                          f"{self._format_quantity(media.get('bytes'), size=True)}")
        self.stdout.write(f"  files  {self._format_quantity(media.get('files'))}")
        if media.get("scan_reason") == REASON_UNSUPPORTED_STORAGE:
            self.stdout.write(self.style.NOTICE(
                "  the media storage has no filesystem location; its scope is "
                "not covered by this inspection"))
        elif media.get("scan_reason"):
            self.stdout.write(self.style.NOTICE(
                f"  scan stopped: {media['scan_reason']} "
                f"(totals cover {media.get('visited_nodes', 0)} of "
                f"{media.get('node_budget', 0)} nodes)"))

    def _render_datasets(self, report):
        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("Datasets"))
        for entry in report.get("datasets", []):
            self._render_dataset(entry)

    def _render_dataset(self, entry):
        self.stdout.write(
            f"  {entry['id']}  ({entry.get('table') or 'no table'})")
        self.stdout.write(
            "    total {} | heap {} | index {} | toast {}".format(
                *(self._format_quantity(entry.get(key), size=True)
                  for key in ("total_bytes", "heap_bytes", "index_bytes",
                              "toast_bytes"))))
        self.stdout.write(
            f"    rows  {self._format_quantity(entry.get('rows'))}"
            f" | before cutoff "
            f"{self._format_quantity(entry.get('rows_before_cutoff'))}")
        media_entry = entry.get("media")
        if media_entry:
            self.stdout.write(
                "    files {} / {}".format(
                    self._format_quantity(media_entry.get("bytes"),
                                          size=True),
                    self._format_quantity(media_entry.get("files"))))
        indexes = entry.get("indexes") or []
        if indexes:
            named = ", ".join(
                f"{item['name']} "
                f"{self._format_quantity(item.get('bytes'), size=True)}"
                for item in indexes[:3])
            self.stdout.write(f"    largest indexes: {named}")

    def _render_coverage(self, report):
        coverage = report.get("coverage") or {}
        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("Scope coverage"))
        self.stdout.write(
            f"  measured {len(coverage.get('measured', []))}"
            f" | estimated {len(coverage.get('estimated', []))}"
            f" | unavailable {len(coverage.get('unavailable', []))}"
            f" of {len(report.get('datasets', []))} datasets")

        unknowns = report.get("unknowns") or []
        missing = [entry for entry in report.get("datasets", [])
                   if entry.get("unknowns")]
        if unknowns or missing:
            self.stdout.write("")
            self.stdout.write(self.style.WARNING(
                self.style.MIGRATE_HEADING("Unknowns")))
            for unknown in unknowns:
                self.stdout.write(
                    f"  {unknown.get('what')}: {unknown.get('reason')}")
            for entry in missing:
                for unknown in entry["unknowns"]:
                    self.stdout.write(
                        f"  {entry['id']}: {unknown.get('what')} "
                        f"{unknown.get('reason')}")
        for warning in report.get("warnings", []):
            self.stdout.write(self.style.WARNING(f"  note: {warning}"))

    def _render_lifetimes(self, report):
        settings_answers = report.get("lifetime_settings") or {}
        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("Configured lifetimes"))
        for key, value in sorted(settings_answers.items()):
            answered = "not configured" if value is None else str(value)
            self.stdout.write(f"  {key} = {answered}")

    def _render_policies(self, report):
        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING(
            f"Retention policies (cutoff {report.get('cutoff') or 'now'})"))
        policies = report.get("policies") or []
        if not policies:
            self.stdout.write(self.style.NOTICE(
                "  none: #1499's registry answers nothing for this selection, "
                "or has not landed on this deployment yet"))
        for entry in policies:
            state = "enabled" if entry.get("enabled") else "disabled"
            self.stdout.write(
                f"  {entry['id']}  [{state}]"
                f"  {entry.get('app_label')}.{entry.get('model_name')}")
            bounds = entry.get("bounds") or {}
            self.stdout.write(
                "    age %s d | cap %s per scope | floor %s"
                " | batch %s | max rows/run %s | max s/run %s"
                % tuple(
                    "unbounded" if bounds.get(key) is None else bounds.get(key)
                    for key in ("max_age_days", "max_per_scope",
                                "min_per_scope", "batch_size",
                                "max_rows_per_run", "max_seconds_per_run")))
            self.stdout.write(
                f"    would take back "
                f"{self._format_quantity(entry.get('deletion_estimate'))}")
        if report.get("mode"):
            self.stdout.write(
                self.style.NOTICE(f"  mode: {report['mode']}; mutations "
                                  f"performed: none"))
        for unknown in report.get("unknowns") or []:
            self.stdout.write(self.style.WARNING(
                f"  {unknown.get('what')}: {unknown.get('reason')}"))

    @staticmethod
    def _format_quantity(quantity, size=False):
        """One reading as text, keeping its evidence class visible.

        An estimate is written with its basis, an unknown with its reason: the
        text output is for a person, and a person must not be able to mistake
        the planner's ``reltuples`` for a count, or a refused read for zero.
        """
        if not quantity:
            return "not read"
        state = quantity.get("state")
        value = quantity.get("value")
        if state == STATE_MEASURED:
            return format_bytes(value) if size else str(value)
        if state == "estimated":
            shown = format_bytes(value) if size else str(value)
            return f"~{shown} (estimated: {quantity.get('reason')})"
        return f"unknown ({quantity.get('reason')})"
