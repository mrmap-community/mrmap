"""Ask what retention would take back, and take it only when told to (#1499).

The operator path over the executor of ``system.retention_cleanup``. It reports
first and by default: without ``--execute`` the command runs the preview, which
opens no write transaction, locks no row, deletes no row and dispatches no
task — the same selection the executing path uses, with the same arguments, so
the numbers an operator reads are the numbers the run later reports.

Deleting is opt-in twice over, matching the two switches of the feature:
``--execute`` asks for it here, and the registry still refuses any policy its
own ``enabled`` flag and the deployment's ``RETENTION_CLEANUP_ENABLED`` do not
allow. A policy gated by an unanswered decision of #1497 cannot be forced open
from here either: an operator opts a reviewed policy in, they do not answer a
normative question of the epic by typing a flag.

The report is printed as text for a human and as one JSON document for a log
store or a script with ``--json``. The exit status answers the question that
was asked, not the state of the database: unknown policy, a broken registry or
a failing policy are exit 1, because a scheduled operator run has to notice.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from system.retention_cleanup import RetentionExecutionError, execute, preview
from system.retention_policies import (RetentionPolicyError, assert_enablable,
                                       get_policy, policy_ids, policies,
                                       resolve_cutoff, resolve_request,
                                       validate_registry)

#: the operator bounds of :meth:`RetentionPolicy.bounds`, in the spelling the
#: command line uses; one tuple so the two paths cannot disagree about which
#: options are bounds
BIND_OPTIONS = ("max_age_days", "max_per_scope", "protected_min")


class Command(BaseCommand):
    help = ("Report what the retention policies of #1499 would take back, and "
            "take it back with --execute. Without --execute nothing is "
            "written, locked or deleted. Policies which are not enabled are "
            "reported with the reason they do nothing.")

    def add_arguments(self, parser):
        parser.add_argument(
            "--policy", action="append", dest="policies", metavar="ID",
            help="only this policy (repeatable); the default is every "
            "declared policy, so the answer also names the skipped ones")
        parser.add_argument(
            "--execute", action="store_true",
            help="actually delete; without it the command only reports. The "
            "registry still decides per policy, and a gated policy stays "
            "preview-only")
        parser.add_argument(
            "--list", action="store_true", dest="list_policies",
            help="print the registry with each policy's enabled state and "
            "skip reason, and stop")
        parser.add_argument(
            "--enable", action="append", dest="enable", metavar="ID",
            help="opt this policy in for this run only. It does not change "
            "the registry and cannot open a policy whose decision of #1497 "
            "is unanswered")
        parser.add_argument(
            "--max-age-days", type=int, default=None, metavar="DAYS",
            help="narrow the age bound of this run; may only be stricter than "
            "the reviewed policy")
        parser.add_argument(
            "--max-per-scope", type=int, default=None, metavar="N",
            help="narrow the per-scope cap of this run; may only be stricter")
        parser.add_argument(
            "--protected-min", type=int, default=None, metavar="N",
            help="raise the protected floor of this run; may only protect "
            "more rows than the reviewed policy")
        parser.add_argument(
            "--cutoff", default=None, metavar="TIMESTAMP",
            help="decide against this instant instead of now, so two reports "
            "over a quiet database answer identically")
        parser.add_argument(
            "--json", action="store_true", dest="as_json",
            help="print the whole report as one JSON document")

    def handle(self, *args, **options):
        problems = validate_registry()
        if problems:
            # CommandError rather than a returned 1: Django turns it into exit
            # code 1 for ``manage.py``, ``call_command`` propagates it to a
            # caller which wants to assert on it, and a returned int would be
            # written to stdout as the command's "output"
            raise CommandError("the retention registry does not answer:\n  "
                               + "\n  ".join(problems))
        if options["list_policies"]:
            return self._list()

        try:
            selected = self._select(options)
            enabled = self._enabled_overrides(options)
            cutoff = resolve_cutoff(options["cutoff"])
        except RetentionPolicyError as error:
            raise CommandError(str(error)) from error

        try:
            report = self._run(selected, options, enabled, cutoff)
        except (RetentionExecutionError, RetentionPolicyError) as error:
            # a broken registry and a bound which contradicts the reviewed entry
            # are both answered here: the numbers of a report an operator reads
            # before opting in have to be trustworthy or absent, never partial
            raise CommandError(str(error)) from error

        if options["as_json"]:
            self.stdout.write(json.dumps(report, default=str, indent=2))
        else:
            self._print(report)
        failed = [summary["policy"] for summary in report["policies"]
                  if summary["failures"]]
        if failed:
            # the report is printed first: a scheduled operator run has to
            # notice the failure through the exit code, and the operator who
            # reads it wants the numbers which came with it
            raise CommandError("retention %s failed for: %s" % (
                report["mode"], ", ".join(failed)))
        return 0

    def _list(self):
        """The registry as an operator sees it: every policy and why it acts."""
        for policy in policies():
            reason = policy.skip_reason()
            # "preview-only" is stated rather than implied: #1497 asks that an
            # operator reading the registry sees at a glance that an entry takes
            # nothing back, rather than inferring it from a reason sentence
            self.stdout.write("- %s on %s: %s" % (
                policy.id, policy.label,
                "enabled" if reason is None else "preview-only; %s" % reason))
        return 0

    def _select(self, options):
        """The policy ids this run is about, validated before anything runs."""
        requested = options["policies"]
        if not requested:
            return list(policy_ids())
        for policy_id in requested:
            get_policy(policy_id)
        return list(requested)

    def _enabled_overrides(self, options):
        """The per-run opt-ins, checked here so a refusal is not a surprise."""
        enabled = {}
        for policy_id in options["enable"] or []:
            # the same two refusals the registry makes, from the registry itself:
            # a gated policy and a policy which could take nothing back
            assert_enablable(get_policy(policy_id))
            enabled[policy_id] = True
        return enabled

    def _binds(self, options):
        """The operator bounds of this run, as :meth:`bounds` takes them.

        Only the ones which were actually typed: an option left out is not a
        bound of ``None``, it is no statement at all, and
        :meth:`RetentionPolicy.bounds` keeps the reviewed number for it.
        """
        return {name: options[name] for name in BIND_OPTIONS
                if options[name] is not None}

    def _run(self, selected, options, enabled, cutoff):
        """One fire of the chosen path, with the per-run opts applied.

        ``--enable`` narrows a copy of the policy for this run only: the
        registry is module-level reviewed content and a command line must not
        be able to change what the next fire or another process sees.
        """
        binds = self._binds(options)
        if not enabled:
            if options["execute"]:
                return execute(selected, cutoff=cutoff, binds=binds)
            return preview(selected, cutoff=cutoff, binds=binds)

        from system import retention_cleanup

        summaries = []
        for policy_id in selected:
            # the registry's own answer to "may this policy act, and with which
            # bounds" — the same refusal ``--enable`` met above, applied to the
            # copy this fire runs on, so no second spelling of the opt-in can
            # drift away from the gate it is supposed to honour
            policy, _bounds = resolve_request(
                policy_id,
                enabled=True if policy_id in enabled else None,
                **binds)
            summaries.append(retention_cleanup.run_policy(
                policy, cutoff=cutoff, execute=options["execute"],
                binds=binds))
        return {
            "mode": "execute" if options["execute"] else "preview",
            "cutoff": cutoff.isoformat(),
            "registry_problems": [],
            "policies": summaries,
            "rows_deleted": sum(
                summary["rows_deleted"] for summary in summaries),
        }

    def _print(self, report):
        """The human view: one block per policy, counts and reasons."""
        verb = "deleted" if report["mode"] == "execute" else "would delete"
        self.stdout.write("retention %s, cutoff %s" % (
            report["mode"], report["cutoff"]))
        for summary in report["policies"]:
            if summary["continuation"] == "skipped":
                self.stdout.write("- %s (%s): skipped — %s" % (
                    summary["policy"], summary["model"], summary["skipped"]))
                continue
            # a preview of a policy which may not act still shows its numbers,
            # with the reason next to them: those are exactly the two things an
            # operator weighs before opting a policy in
            why = "" if summary["skipped"] is None else \
                " (%s may not act: %s)" % (summary["policy"],
                                           summary["skipped"])
            self.stdout.write(
                "- %s (%s): %s %s rows in %s batches over %s of %s scopes%s" % (
                    summary["policy"], summary["model"], verb,
                    summary["selected"], summary["batches"],
                    summary["scopes_visited"], summary["scopes_total"], why))
            self.stdout.write(
                "    bounds: age %s days, cap %s per scope, protected %s" % (
                    summary["age_days"], summary["max_per_scope"],
                    summary["protected_min"]))
            self.stdout.write(
                "    scanned %s, kept %s by %s, protected %s" % (
                    summary["scanned"], summary["kept_by_bound"],
                    summary["kept_reason"], summary["protected_total"]))
            for reason, count in summary["protected"].items():
                self.stdout.write("      %s: %s" % (reason, count))
            self.stdout.write("    continuation: %s" % (
                summary["continuation"]))
            for failure in summary["failures"]:
                self.stdout.write(self.style.ERROR(
                    "    failure: %s" % failure))
        self.stdout.write("%s: %s rows" % (
            "deleted" if report["mode"] == "execute" else "reported",
            report["rows_deleted"]))
