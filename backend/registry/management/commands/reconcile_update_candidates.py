"""Reconcile the update candidates abandoned by crashed runs (#1505).

An update stores a candidate service next to the published one while it
compares the advertised document with the live one (#1030). A run which
decides takes its candidate back itself; a run which interrupts keeps it for
the review which may still adopt it. What stays behind after a crash is a
service which is published by nobody — and unlike the completed job, whose
age and count the policies of the registry bound, the candidate is not
retention material but debris of a specific run: which run owned it is what
decides, so the selection of
:meth:`registry.models.update.ServiceUpdateJobQuerySet.for_candidate_reconciliation`
answers the *job* and this command removes the candidate it owns.

The command reports first and by default: without ``--execute`` it runs the
same selection the executing path uses, opens no write transaction, locks no
row and deletes nothing — the numbers an operator reads are the numbers the
run later reports. Deleting is opt-in, and the guards of the selection are
not negotiable from here: a candidate which is active, a job awaiting review,
a service with a run of its own and an unconfirmed mapping are held back by
the domain, whatever the command line says.

An executing batch mirrors the executor of :mod:`system.retention_cleanup`:
lock the jobs with ``skip_locked``, re-check the selection under the lock,
write the media lifecycle intents of #1501 inside the same transaction and
ask the storage only after the commit. A candidate which another worker is
holding right now is simply not this run's work.
"""

import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.utils import DatabaseError, IntegrityError

from registry.models.update import (CatalogueServiceUpdateJob,
                                    WebFeatureServiceUpdateJob,
                                    WebMapServiceUpdateJob)
from system.media_lifecycle import (MediaLifecycleConfig, delete_intents,
                                    register_row_deletion_intents)
from system.retention_policies import RetentionPolicyError, resolve_cutoff
from system.retention_selection import RetentionSelectionError

#: the three concrete job models, in the registry order of #1505: the
#: candidate is owned by the job, and the three service types are three
#: tables with one selection each
JOB_MODELS = (
    WebMapServiceUpdateJob,
    WebFeatureServiceUpdateJob,
    CatalogueServiceUpdateJob,
)

#: the reviewed age of #1505: a candidate younger than this is still inside
#: the window in which a review or a resume may reach it
DEFAULT_MAX_AGE_DAYS = 180

#: candidates one batch may answer — the bounded look the executor of #1499
#: promises for every selection, kept as the default here too
DEFAULT_LIMIT = 500


class Command(BaseCommand):
    help = ("Report which update candidates of #1505 are abandoned debris, "
            "and remove them with --execute. Without --execute nothing is "
            "written, locked or deleted; the guards of the selection — the "
            "review decision, the open run, the active candidate and the "
            "unconfirmed mapping — are held back by the domain.")

    def add_arguments(self, parser):
        parser.add_argument(
            "--execute", action="store_true",
            help="actually remove the candidates; without it the command "
            "only reports the same selection the executing path would use")
        parser.add_argument(
            "--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS,
            metavar="DAYS",
            help="a job's candidate is debris only once the job closed at "
            "least this long ago (default: the reviewed 180 d of #1505)")
        parser.add_argument(
            "--cutoff", default=None, metavar="TIMESTAMP",
            help="decide against this instant instead of now, so two reports "
            "over a quiet database answer identically")
        parser.add_argument(
            "--limit", type=int, default=DEFAULT_LIMIT, metavar="N",
            help="the most candidates one job model reports and takes in "
            "one run (default: %d)" % DEFAULT_LIMIT)
        parser.add_argument(
            "--json", action="store_true", dest="as_json",
            help="print the whole report as one JSON document")

    def handle(self, *args, **options):
        if options["max_age_days"] < 0:
            raise CommandError("--max-age-days must not be negative")
        if options["limit"] < 1:
            raise CommandError("--limit must be >= 1")
        try:
            cutoff = resolve_cutoff(options["cutoff"])
        except RetentionPolicyError as error:
            raise CommandError(str(error)) from error

        report = {
            "mode": "execute" if options["execute"] else "preview",
            "cutoff": cutoff.isoformat(),
            "max_age_days": options["max_age_days"],
            "models": [],
            "candidates_deleted": 0,
            "failures": [],
        }
        for model in JOB_MODELS:
            self._reconcile(
                model, cutoff=cutoff,
                age_seconds=options["max_age_days"] * 86400,
                limit=options["limit"], execute=options["execute"],
                report=report)

        if options["as_json"]:
            self.stdout.write(json.dumps(report, default=str, indent=2))
        else:
            self._print(report)
        if report["failures"]:
            # the report is printed first: a scheduled operator run has to
            # notice the failure through the exit code, and the operator who
            # reads it wants the numbers which came with it
            raise CommandError("candidate reconciliation failed: "
                               + "; ".join(report["failures"]))
        return 0

    def _reconcile(self, model, *, cutoff, age_seconds, limit, execute,
                   report):
        """One job model: choose, and on ``--execute`` lock, re-check, remove.

        The shape is the executor's :func:`system.retention_cleanup._batch`:
        the choosing pass is the whole of a preview and the source of the
        protection counts, and only the executing path also locks and
        re-checks. A failure of this model is a report line and an exit 1 —
        the other job models were already answered and their work stands.
        """
        entry = {"model": model.__name__, "jobs": 0, "candidates": 0,
                 "protected": {}}
        try:
            chosen = model.objects.for_candidate_reconciliation(
                cutoff=cutoff, age_seconds=age_seconds, limit=limit)
        except (DatabaseError, RetentionSelectionError) as error:
            report["failures"].append(
                f"{model.__name__}: {type(error).__name__}: {error}")
            report["models"].append(entry)
            return
        entry["jobs"] = len(chosen.eligible)
        entry["protected"] = dict(chosen.protected)
        if not execute:
            # the preview counts the candidates too — a read-only look at the
            # same rows the executing path would remove, so the operator reads
            # the number which the run later reports
            entry["candidates"] = len(self._candidates_for(
                model, list(chosen.eligible)))
            report["models"].append(entry)
            return
        if not chosen.eligible:
            report["models"].append(entry)
            return

        try:
            with transaction.atomic():
                # locked in primary-key order, like every policy fire: one
                # global order keeps two workers from each holding rows the
                # other one waits for
                locked = list(
                    model.objects.select_for_update(skip_locked=True)
                    .filter(pk__in=list(chosen.eligible))
                    .order_by("pk")
                    .values_list("pk", flat=True))
                if not locked:
                    # every candidate is another worker's job right now
                    entry["jobs"] = 0
                    report["models"].append(entry)
                    return
                confirmed = model.objects.for_candidate_reconciliation(
                    cutoff=cutoff, age_seconds=age_seconds, pks=locked)
                job_ids = list(confirmed.eligible)
                entry["jobs"] = len(job_ids)
                service_model = model._meta.get_field("service").related_model
                candidates = self._candidates_for(model, job_ids)
                # the media lifecycle of #1501 inside this same transaction:
                # the intents commit with the delete, and the storage is only
                # asked once the commit happened
                intents = register_row_deletion_intents(
                    service_model, candidates)
                if intents:
                    transaction.on_commit(
                        lambda i=intents, f=report["failures"]:
                        self._remove_files(i, f))
                deleted = service_model.objects.filter(
                    pk__in=candidates).delete()
                entry["candidates"] = deleted[1].get(
                    service_model._meta.label, 0)
                report["candidates_deleted"] += entry["candidates"]
        except (DatabaseError, IntegrityError,
                RetentionSelectionError) as error:
            # the batch's transaction is rolled back by the exception, so the
            # candidates of this model are all still there
            report["failures"].append(
                f"{model.__name__}: {type(error).__name__}: {error}")
            entry["candidates"] = 0
        report["models"].append(entry)

    def _candidates_for(self, model, job_ids):
        """The candidate rows owned by ``job_ids``, in lock order.

        The candidate of a service is the row which names it as the published
        one — the same rows the update flow itself removes when it decides
        (``update_candidate_of``, #1030). Ordered by pk so the delete and the
        media intents of a batch follow one global order.
        """
        if not job_ids:
            return []
        service_model = model._meta.get_field("service").related_model
        service_ids = list(
            model.objects.filter(pk__in=job_ids)
            .values_list("service_id", flat=True))
        return list(
            service_model._default_manager
            .filter(update_candidate_of_id__in=service_ids)
            .order_by("pk")
            .values_list("pk", flat=True))

    def _remove_files(self, intents, failures):
        """Remove the files of just-committed intents — after the commit.

        The on_commit half, exactly as the executor's own: nothing an
        on_commit hook does may break the run whose commit caused it, so a
        failure is a report line and the open ledger row is the retry.
        """
        try:
            delete_intents(intents, config=MediaLifecycleConfig.from_settings())
        except Exception as error:  # noqa: BLE001
            failures.append(
                f"media removal after commit failed: "
                f"{type(error).__name__}: {error}")

    def _print(self, report):
        """The human view: one block per job model, counts and reasons."""
        verb = ("deleted" if report["mode"] == "execute"
                else "candidates would be deleted for")
        self.stdout.write("update candidate reconciliation %s, cutoff %s" % (
            report["mode"], report["cutoff"]))
        for entry in report["models"]:
            self.stdout.write("- %s: %s abandoned jobs, %s %s" % (
                entry["model"], entry["jobs"], entry["candidates"], verb))
            for reason, count in entry["protected"].items():
                self.stdout.write("      held: %s: %s" % (reason, count))
        for failure in report["failures"]:
            self.stdout.write(self.style.ERROR("failure: %s" % failure))
        self.stdout.write("%s: %s candidates" % (
            "deleted" if report["mode"] == "execute" else "reported",
            report["candidates_deleted"]))
