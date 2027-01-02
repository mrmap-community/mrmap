"""The thin management CLI over the retention executor (#1500).

Two sub-commands and nothing else, because #1499 already answers everything an
operator asks of retention and answering it a second time here would be a
second source of truth:

``retention policies``
    the registry as it is effectively configured: every entry, whether one
    fire of it may delete, and the single sentence naming what keeps it from
    doing so. The answers are the registry's own (:meth:`RetentionPolicy
    .is_enabled` and :meth:`RetentionPolicy.skip_reason`), never a restated
    condition.

``retention cleanup --policy ID``
    the read-only preview by default — the executor's ``preview``, which
    opens no write transaction, takes no row lock, deletes no row, registers
    no media intent and dispatches no task. ``--all`` selects every declared
    policy for the preview explicitly; a preview is never asked for silently.

Actual execution is the narrow path: exactly one named policy, ``--confirm``,
and the policy the registry itself deems enabled and validated — the
deployment's ``RETENTION_CLEANUP_ENABLED`` and the entry's own ``enabled``
are gates this command reads and honours, never argues with. The work then
goes to the sole executor (:func:`system.retention_cleanup.execute`) and to
nothing else; there is no second deletion path, no locking and no scheduling
here, and no confirmed preview — the two flags which contradict each other
are refused rather than run.

The document on stdout is one JSON object written with plain ``json.dumps``
(no ``default=str``) so a baseline can be redirected to a file and diffed.
Values the deployment does not measure are ``null`` next to a field naming
why — the byte footprint in particular is never reported, because row counts
do not promise reclaimed bytes. Technical inspection of the database itself
is the read-only runbook of #1498, not this command's job.

The exit status answers the question that was asked: 0 when the run
completed, 1 when the run was invalid or refused (``CommandError``, the
native Django answer for wrong usage), 2 when it started but a policy failed
— the report is printed first either way, because the nested ``failures`` are
what the operator has to read next.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from system.retention_cleanup import execute, preview
from system.retention_policies import (RetentionPolicyError, get_policy,
                                       global_retention_enabled, policies,
                                       resolve_cutoff, validate_registry)

#: the sub-commands, and the whole surface of this tool
SUBCOMMANDS = ("policies", "cleanup")

#: exit status when a policy failed during an otherwise valid run; invalid
#: usage and refusals are 1 by way of :class:`CommandError`, and 0 is what
#: ``handle`` returns when the walk completed
EXIT_INCOMPLETE = 2

#: the keys of an executor summary this report passes through: the eligible
#: and protected counts, how far the walk got and what broke inside it —
#: one fixed set for preview and execute, so a baseline reader never meets a
#: key that only one of the two paths has
RESULT_KEYS = ("policy", "model", "enabled", "continuation", "failures",
               "protected", "protected_total", "rows_deleted")

#: why ``bytes`` is null rather than a number: the executor counts rows, and
#: a row count never promises reclaimed space. Not measured is stated as not
#: measured — a deliberate absence, not a failed measurement.
BYTES_NOT_MEASURED = ("the executor of #1499 counts rows, not bytes; the "
                      "byte footprint of what it takes back is not measured "
                      "and reclamation is not guaranteed by this report")


class Command(BaseCommand):
    help = ("Report the retention policies of #1499 and preview or run one of "
            'them. Subcommand "policies" lists the effective registry; '
            '"cleanup" previews one named policy (--all previews every '
            "declared one) and deletes only with --confirm, one enabled "
            "policy and the deployment's opt-in. JSON goes to stdout.")

    def add_arguments(self, parser):
        parser.add_argument(
            "subcommand", choices=SUBCOMMANDS,
            help="what to ask: policies or cleanup")
        parser.add_argument(
            "--policy", default=None, metavar="ID",
            help="the one policy this run is about")
        parser.add_argument(
            "--all", action="store_true", dest="all_policies",
            help="every declared policy, for the preview only; never "
            "combines with --confirm")
        parser.add_argument(
            "--dry-run", action="store_true",
            help="state the default explicitly: report, delete nothing")
        parser.add_argument(
            "--confirm", action="store_true",
            help="actually delete; needs one named --policy which the "
            "registry deems enabled and the deployment switched on")
        parser.add_argument(
            "--cutoff", default=None, metavar="TIMESTAMP",
            help="decide against this instant instead of now, so two "
            "previews over a quiet database answer identically")

    def handle(self, *args, **options):
        # the same question the executor asks before any fire: numbers an
        # operator reads before opting in have to be trustworthy or absent,
        # and a registry which does not answer is invalid usage, not a failure
        problems = validate_registry()
        if problems:
            raise CommandError("the retention registry does not answer:\n  "
                               + "\n  ".join(problems))
        if options["subcommand"] == "policies":
            return self._policies(options)
        return self._cleanup(options)

    # -- policies -----------------------------------------------------------

    def _policies(self, options):
        """The registry with the registry's own answer to "may it act?"."""
        asked = [flag for flag, given in (
            ("--policy", options["policy"]),
            ("--all", options["all_policies"]),
            ("--dry-run", options["dry_run"]),
            ("--confirm", options["confirm"]),
            ("--cutoff", options["cutoff"] is not None),
        ) if given]
        if asked:
            raise CommandError(
                "%s belong%s to 'cleanup', not to 'policies'" % (
                    ", ".join(asked), "s" if len(asked) == 1 else ""))
        entries = [{
            "id": policy.id,
            "dataset_id": policy.dataset_id,
            "model": policy.label,
            # "enabled" is what the entry says, "effective" what the whole
            # deployment says — the two differ exactly while an operator has
            # not opted the deployment in
            "enabled": policy.enabled,
            "effective": policy.is_enabled,
            "destructive": policy.is_destructive,
            "decision_gate": policy.decision_gate,
            "reason": policy.skip_reason(),
            "max_age_days": policy.max_age_days,
            "max_per_scope": policy.max_per_scope,
            "protected_min": policy.protected_min,
        } for policy in policies()]
        return self._emit({
            "subcommand": "policies",
            "deployment_opt_in": global_retention_enabled(),
            "bytes": None,
            "bytes_reason": BYTES_NOT_MEASURED,
            "policies": entries,
        })

    # -- cleanup ------------------------------------------------------------

    def _cleanup(self, options):
        """One preview or, on all the permissions, one bounded fire."""
        policy_id, confirm = self._selection(options)
        try:
            cutoff = resolve_cutoff(options["cutoff"])
        except RetentionPolicyError as error:
            raise CommandError(str(error)) from error

        if confirm:
            report = self._confirmed(policy_id, cutoff)
        else:
            # the one named policy, or every declared one when --all was the
            # selection: None is how the executor of #1499 spells the latter
            try:
                report = preview((policy_id,) if policy_id else None,
                                 cutoff=cutoff)
            except RetentionPolicyError as error:
                # an unknown id is wrong usage, not a failed run: exit 1
                raise CommandError(str(error)) from error
        status = self._emit({
            "subcommand": "cleanup",
            "mode": report["mode"],
            "cutoff": report["cutoff"],
            "deployment_opt_in": global_retention_enabled(),
            "rows_deleted": report["rows_deleted"],
            "bytes": None,
            "bytes_reason": BYTES_NOT_MEASURED,
            "policies": [self._view(summary) for summary
                         in report["policies"]],
        })
        failed = [summary["policy"] for summary in report["policies"]
                  if summary["failures"]]
        if failed:
            # printed first, then the status: the nested failures are the
            # thing the reader of the redirected file has to see, and 2 says
            # "the walk did not complete", which 0 would lie about
            self.stderr.write("retention %s failed for: %s" % (
                report["mode"], ", ".join(failed)))
            raise SystemExit(EXIT_INCOMPLETE)
        return status

    @staticmethod
    def _selection(options):
        """The one policy and mode the flags asked for, or the refusal why not.

        Selection is decided here and nowhere else, in the order an operator
        is likely to hit the conflicts; every refusal is the native Django
        answer for wrong usage, so it leaves as exit 1. A returned policy of
        ``None`` means ``--all``: the conflicts above leave no other way here.
        """
        policy_id = options["policy"]
        all_policies = options["all_policies"]
        confirm = options["confirm"]
        if policy_id and all_policies:
            raise CommandError(
                "--policy and --all are mutually exclusive: name the one "
                "policy or ask for every declared one")
        if options["dry_run"] and confirm:
            raise CommandError(
                "--dry-run and --confirm contradict each other: a run "
                "either reports or takes back")
        if confirm and all_policies:
            raise CommandError(
                "--confirm needs exactly one --policy: a confirmed run never "
                "sweeps the whole registry")
        if not policy_id and not all_policies:
            raise CommandError(
                "nothing was selected: name one policy with --policy ID, or "
                "select every declared one for the preview with --all")
        return policy_id, confirm

    def _confirmed(self, policy_id, cutoff):
        """The narrow executing path, gated by the registry's own answers."""
        try:
            policy = get_policy(policy_id)
            # validated first, enabled second: an entry which does not answer
            # its own contract is a broken registry (exit 1 with the reason),
            # an entry nobody opted in is a refusal — and only an entry which
            # passes both reaches the executor
            policy.validate()
        except RetentionPolicyError as error:
            raise CommandError(str(error)) from error
        if not policy.is_enabled:
            raise CommandError(
                "policy %s may not delete: %s. Execution needs one named "
                "enabled and validated policy and the deployment opt-in "
                "RETENTION_CLEANUP_ENABLED; run the preview instead." % (
                    policy.id, policy.skip_reason()))
        return execute((policy_id,), cutoff=cutoff)

    @staticmethod
    def _view(summary):
        """One executor summary as the stable keys of this report."""
        view = {key: summary[key] for key in RESULT_KEYS}
        # the eligible count under the name the issue gives it, from the
        # executor's own selection — never recounted here
        view["eligible"] = summary["selected"]
        view["reason"] = summary["skipped"]
        return view

    # -- output -------------------------------------------------------------

    def _emit(self, document):
        """One JSON document, plain serialization, on stdout."""
        self.stdout.write(json.dumps(document, indent=2))
        return 0
