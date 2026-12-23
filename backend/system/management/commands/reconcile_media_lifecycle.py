"""Ask what the media lifecycle would take back, and take it only when told to (#1501).

The operator path over :mod:`system.media_lifecycle`, mirroring the shape of
``run_retention_policies``: it reports first and by default, and the two paths
which touch the storage require ``--execute`` *and* the deployment's
``MEDIA_LIFECYCLE_ENABLED``. A deployment which never opted in can run the
preview forever — it names files and writes nothing.

Three sub-commands, one question each
#####################################

``preview`` (the default) answers what a fire would decide right now: the open
intents which are due and what each would do (delete, already absent, void by
a live reference, blocked, refused), the orphan candidates discovery would
register, and the documents whose rows name a file the storage does not hold.
It registers nothing, claims nothing and deletes nothing.

``discover`` walks the inventoried trees and the historical residue and
registers what no row answers for, due after the grace period. Registering is
the destructive half of discovery and needs the gate.

``flush`` works the ledger: it claims what is due, revalidates every intent
against the live database — name, namespace, storage identity, references —
and removes the file only when all of it still says the file may go.

The exit status answers the question which was asked
#####################################################

A run which completed is 0 even when it found missing documents or refused
intents — those are findings to read, not command failures. A broken inventory
is 2: this tool cannot promise anything when it does not know which files
exist, which is also the answer when the inventory names a column the model
does not have.
"""

import json
from dataclasses import replace

from django.core.management.base import BaseCommand, CommandError

from system.media_lifecycle import (MediaLifecycleConfig, MediaLifecycleError,
                                    discover, flush, report_missing,
                                    resolve_storage)

SUBCOMMANDS = ("preview", "discover", "flush", "missing")


class Command(BaseCommand):
    help = (
        'Report and, when opted in, execute the media file lifecycle of #1501. '
        'Subcommand: "preview" (the default: registers nothing, deletes '
        'nothing), "discover" (register orphan candidates), "flush" (work the '
        'deletion ledger), "missing" (report documents whose file is gone). '
        'Both paths which remove something require --execute and '
        'MEDIA_LIFECYCLE_ENABLED.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "subcommand", nargs="?", default="preview", choices=SUBCOMMANDS,
            help="what to ask (default: preview)")
        parser.add_argument(
            "--execute", action="store_true",
            help="actually register or delete; without it the run is a "
                 "preview, and the deployment gate still applies")
        parser.add_argument(
            "--namespace", action="append", dest="namespaces",
            help="restrict to this inventoried namespace; repeatable "
                 "(unknown ids are an error, not an empty run)")
        parser.add_argument(
            "--limit", type=int, default=None,
            help="how many intents / candidates this fire may handle at most "
                 "(default: the configured batch size)")
        parser.add_argument(
            "--json", action="store_true", dest="as_json",
            help="print the report as one JSON document instead of text")

    def handle(self, *args, **options):
        subcommand = options["subcommand"]
        execute = options["execute"]
        namespaces = options["namespaces"]
        config = MediaLifecycleConfig.from_settings()
        if options["limit"] is not None:
            if options["limit"] < 1:
                raise CommandError("--limit must be at least 1")
            config = _with_bound(config, options["limit"])
        if execute and not config.enabled:
            raise CommandError(
                "MEDIA_LIFECYCLE_ENABLED is off. A deployment removes media "
                "files only after an operator says so, the same gate as the "
                "retention executor of #1499. This run was a preview.")

        storage = resolve_storage()
        try:
            if subcommand == "missing":
                report = _single(
                    "missing", config,
                    report_missing(namespace_ids=namespaces, config=config,
                                   storage=storage))
            elif subcommand == "discover":
                report = _single(
                    "discover", config,
                    discover(execute=execute, namespace_ids=namespaces,
                             config=config, storage=storage))
            elif subcommand == "flush":
                report = _single(
                    "flush", config,
                    flush(execute=execute, namespace_ids=namespaces,
                          config=config, storage=storage))
            else:
                report = self._preview_report(namespaces, config, storage,
                                              execute)
        except MediaLifecycleError as error:
            # the inventory not answering is not "nothing to do" — a tool
            # which does not know which files exist may not delete any
            raise CommandError(str(error))
        if options["as_json"]:
            self.stdout.write(json.dumps(report, default=str, sort_keys=True))
        else:
            self._print(report)
        return None

    # -- the report --------------------------------------------------------

    def _preview_report(self, namespaces, config, storage, execute):
        """The one read of everything a fire would decide — the dry run (#1501).

        Same bounds, same namespace selection and same evidence as the two
        executing paths, so the numbers an operator reads describe what the
        opted-in run later does. ``discover`` here is asked not to register,
        and the ledger is read without claiming.
        """
        return {
            "enabled": config.enabled,
            "mode": "execute" if execute else "preview",
            "discover": discover(execute=False, namespace_ids=namespaces,
                                 config=config, storage=storage),
            "flush": flush(execute=False, namespace_ids=namespaces,
                           config=config, storage=storage),
            "missing": report_missing(namespace_ids=namespaces,
                                      config=config, storage=storage),
        }

    def _print(self, report):
        """One printed report which answers the question that was asked."""
        self.stdout.write(self.style.MIGRATE_HEADING(
            "media lifecycle (%s, %s)" % (
                report["mode"],
                "opted in" if report.get("enabled") else "not opted in")))
        for key in ("discover", "flush", "missing"):
            section = report.get(key)
            if section is None:
                continue
            self._print_section(key, section)
        if "result" in report:
            self._print_section(report["subcommand"], report["result"])

    def _print_section(self, key, section):
        self.stdout.write(self.style.MIGRATE_HEADING(f"  {key}"))
        for name, value in section.items():
            # the name alone does not tell a finding from a count: "refused"
            # is a list of rows in the missing report and a counter in the
            # flush. The value answers which.
            if name == "failures":
                for failure in value:
                    self.stdout.write(self.style.ERROR(f"    {failure}"))
            elif isinstance(value, (list, tuple)):
                for entry in value:
                    self.stdout.write(f"    {name}: {_line(entry)}")
                self.stdout.write(f"    {name}: {len(value)} entries")
            elif name == "protected":
                for reason, count in sorted(value.items()):
                    self.stdout.write(f"    protected {count} by {reason}")
            else:
                self.stdout.write(f"    {name}: {value}")


def _single(name, config, result):
    """A one-section report, printed the same way as the preview's sections."""
    return {"mode": result.get("mode", "preview"),
            "enabled": config.enabled,
            "subcommand": name,
            "result": result}


def _with_bound(config, limit):
    """The same bounds with one batch size asked for by hand."""
    return replace(config, batch_size=limit, max_candidates=limit)


def _line(entry):
    if isinstance(entry, dict):
        return " ".join(f"{key}={value}" for key, value in entry.items())
    return str(entry)
