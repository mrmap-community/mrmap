"""The update-job retention of #1505, against real PostgreSQL rows.

The policy registry of #1499 fires the selection and the companion of
``registry.models.update`` prunes what a pruned run leaves behind; the
executor tests of ``system`` prove the machinery. What lives here is the
domain question of R8 — what a finished service update may age out and what
it may never touch — asserted on the tables which answer it:

*   **closed runs age out whatever their outcome** — "updated", "no update
    needed" and "error" are all answers, while the newest runs of a service
    stay under the floor for the reads of ``registry/querys/alerts.py``;
*   **live work never goes** — a run waiting for a worker, a review or a
    resume, and a run whose metadata step of #1274 still works, are held by
    :attr:`ServiceUpdateJob.OPEN_RUN`, while a run whose process the sweep of
    #1208 already took is still a closed run;
*   **the candidate goes with the run which staged it, and never before it**
    — the cascade does not reach the candidate service, so the companion
    does, and it keeps the candidate while any run of the service is open;
*   **the published service is never retention material** — its row, its
    elements and its stored document stand, a document name it still claims
    is voided rather than taken, and after the prune the service stops
    reporting an update which awaits review;
*   **each kind of service prunes its own table**.

Files are real bytes under a test ``MEDIA_ROOT`` and their removals go the
route of #1501 — intent inside the delete transaction, storage after the
commit — which is why the executed fires run inside
``captureOnCommitCallbacks``.
"""

import shutil
import tempfile
from datetime import timedelta

from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.test import TestCase, override_settings
from django.utils import timezone
from mptt2.models import Tree

from notify.enums import (IncidentSeverityEnum, IncidentSourceEnum,
                          ProcessStatusEnum)
from notify.models import BackgroundProcess, OperationalIncident
from registry.enums.update import UpdateJobStatusEnum
from registry.models.service import (CatalogueService, FeatureType, Layer,
                                     WebFeatureService, WebMapService)
from registry.models.update import (CatalogueServiceUpdateJob,
                                    FeatureTypeMapping, LayerMapping,
                                    WebFeatureServiceUpdateJob,
                                    WebMapServiceUpdateJob)
from registry.querys.alerts import alert_annotations
from system.models import PendingMediaDeletion
from system.retention_cleanup import run_policy
from system.retention_policies import get_policy

#: how far past the 180 d of the reviewed policy the aged fixtures are
OLD_DAYS = 200


def live_storage():
    """The storage instance the lifecycle of #1501 asks."""
    return storages["default"]


@override_settings(RETENTION_CLEANUP_ENABLED=True)
class UpdateJobRetentionTests(TestCase):
    """One service, its runs, its candidate and its bytes, against the fire."""

    fixtures = ["test_users.json", "test_keywords.json", "test_crs.json",
                "test_wms.json", "test_wfs.json"]

    def setUp(self):
        # the MEDIA_ROOT is set per test, not per class: the storage caches
        # nothing across tests, but every file a test writes must live below
        # a root which disappears with it
        self.media_root = tempfile.mkdtemp(prefix="mrmap-update-retention-")
        root_override = override_settings(MEDIA_ROOT=self.media_root)
        root_override.enable()
        self.addCleanup(root_override.disable)
        self.addCleanup(shutil.rmtree, self.media_root, True)
        self.published = WebMapService.objects.filter(
            update_candidate_of__isnull=True).first()

    # -- fixtures ------------------------------------------------------------

    def new_service(self, model, title):
        """Another published service of the fixture kind."""
        template = (model.objects.filter(update_candidate_of__isnull=True)
                    .first())
        return model.objects.create(
            title=title, service_url=template.service_url,
            version=template.version, origin=template.origin,
            metadata_contact=template.metadata_contact,
            service_contact=template.service_contact)

    def closed_run(self, job_model, service, *,
                   status=UpdateJobStatusEnum.UPDATED, age_days=OLD_DAYS):
        """A run which answered and closed, with its process closed too.

        The state is stamped by an ``update``: the ``save()`` of the job keeps
        its process in sync, and a run which ages out must have answered and
        closed both of its rows.
        """
        job = job_model.objects.create(service=service)
        moment = timezone.now() - timedelta(days=age_days)
        job_model.objects.filter(pk=job.pk).update(
            status=status.value, done_at=moment)
        BackgroundProcess.objects.filter(
            pk=job.background_process_id).update(
                done_at=moment, status=ProcessStatusEnum.COMPLETED.value)
        return job_model.objects.get(pk=job.pk)

    def open_run(self, job_model, service, *, status, done_at=None,
                 age_days=OLD_DAYS):
        """A run the domain does not consider over, however old it looks.

        The process of the run keeps reporting (its ``done_at`` stays open)
        exactly as it does while a worker, a review or the metadata step of
        #1274 still holds the run.
        """
        job = job_model.objects.create(service=service)
        fields = {"status": status.value}
        if done_at is not None:
            fields["done_at"] = (timezone.now() - timedelta(days=age_days)
                                 if done_at is True else done_at)
        job_model.objects.filter(pk=job.pk).update(**fields)
        return job_model.objects.get(pk=job.pk)

    def element_of(self, model, service, title):
        """One element below ``service`` — the rows a candidate owns."""
        values = {"service": service, "title": title}
        if model is Layer:
            values.update(mptt_tree=Tree.objects.create(), mptt_lft=1,
                          mptt_rgt=2, mptt_depth=0)
        else:
            values["default_reference_system"] = (
                FeatureType.objects.first().default_reference_system)
        return model.objects.create(**values)

    def candidate_of(self, published, *, document=True):
        """A candidate below ``published`` with one element and a document.

        Returns ``(candidate, element, document name)``; the element is the
        layer or featuretype which waits for the review below the candidate,
        and the document is the capabilities the run downloaded for it.
        """
        model = type(published)
        candidate = model.objects.create(
            title="Update candidate", service_url=published.service_url,
            version=published.version, origin=published.origin,
            update_candidate_of=published,
            metadata_contact=published.metadata_contact,
            service_contact=published.service_contact)
        element_model = Layer if model is WebMapService else FeatureType
        element = self.element_of(element_model, candidate,
                                  "Candidate element")
        name = None
        if document:
            name = f"xml_documents/{candidate.pk}/capabilities.xml"
            live_storage().save(name, ContentFile(b"<WMS_Capabilities/>"))
            model.objects.filter(pk=candidate.pk).update(
                xml_backup_file=name)
        return candidate, element, name

    def fire(self, policy_id="wms_update_jobs", *, execute=True, **overrides):
        """One fire of a shipped entry, narrowed like a test reviews it.

        The reviewed bounds stay what they are; a test which needs the batch
        past the protected floor of five says so here explicitly — the same
        ``narrowed`` the CLI of #1499 uses, never an edit of the entry.
        """
        defaults = dict(enabled=True, max_per_scope=1, protected_min=0)
        defaults.update(overrides)
        return run_policy(get_policy(policy_id).narrowed(**defaults),
                          execute=execute)

    def fires(self, policy_id="wms_update_jobs", **overrides):
        """``fire`` wrapped in the commit of #1501, so the storage is asked."""
        with self.captureOnCommitCallbacks(execute=True):
            return self.fire(policy_id, **overrides)

    # -- the closed runs -------------------------------------------------------

    def test_the_answered_runs_age_out_whatever_their_outcome(self):
        for outcome in (UpdateJobStatusEnum.UPDATED,
                        UpdateJobStatusEnum.NO_UPDATE_NEEDED,
                        UpdateJobStatusEnum.ERROR):
            self.closed_run(WebMapServiceUpdateJob, self.published,
                            status=outcome)
        # the selection never takes the newest run of a scope: it is the row
        # the alerts read for the last answer, so the fire ages out the three
        # outcomes of the fixture next to one run which stays by the floor
        survivor = self.closed_run(WebMapServiceUpdateJob, self.published)

        summary = self.fires(max_per_scope=3)

        self.assertEqual(summary["rows_deleted"], 3)
        self.assertEqual(
            list(WebMapServiceUpdateJob.objects.values_list("pk", flat=True)),
            [survivor.pk])
        # the jobs themselves own no file — only the companion may write an
        # intent on this fire, and nothing was staged
        self.assertEqual(PendingMediaDeletion.objects.count(), 0)

    def test_the_newest_runs_of_a_service_stay_under_the_floor(self):
        # the shipped bounds fired: 180 d of age, 100 per service, the newest
        # five kept for the reads of registry/querys/alerts.py
        runs = [self.closed_run(WebMapServiceUpdateJob, self.published,
                                age_days=OLD_DAYS - index)
                for index in range(7)]

        summary = self.fires(max_per_scope=100, protected_min=5)

        self.assertEqual(summary["rows_deleted"], 2)
        kept = set(WebMapServiceUpdateJob.objects.values_list(
            "pk", flat=True))
        self.assertEqual(kept, {run.pk for run in runs[-5:]})

    def test_a_run_younger_than_the_age_stays(self):
        self.closed_run(WebMapServiceUpdateJob, self.published, age_days=90)

        summary = self.fires()

        self.assertEqual(summary["rows_deleted"], 0)
        self.assertEqual(WebMapServiceUpdateJob.objects.count(), 1)

    def test_live_work_is_never_taken(self):
        # each open shape stands on a service of its own — one run with an
        # open done_at per service is the constraint of the domain itself
        waiting = self.open_run(
            WebMapServiceUpdateJob, self.new_service(
                WebMapService, "waiting"),
            status=UpdateJobStatusEnum.WAITING_FOR_PROCESSING)
        review = self.open_run(
            WebMapServiceUpdateJob, self.new_service(
                WebMapService, "review"),
            status=UpdateJobStatusEnum.REVIEW_REQUIRED)
        resume = self.open_run(
            WebMapServiceUpdateJob, self.new_service(
                WebMapService, "resume"),
            status=UpdateJobStatusEnum.RESUME)
        metadata_step = self.open_run(  # decided outcome, open done_at (#1274)
            WebMapServiceUpdateJob, self.new_service(
                WebMapService, "metadata step"),
            status=UpdateJobStatusEnum.UPDATED)
        reported = self.open_run(  # outcome closed, process still reporting
            WebMapServiceUpdateJob, self.new_service(
                WebMapService, "open process"),
            status=UpdateJobStatusEnum.UPDATED, done_at=True)
        del reported  # named to document the shape only
        closed_service = self.new_service(WebMapService, "closed")
        closed = self.closed_run(WebMapServiceUpdateJob, closed_service)
        # the floor keeps the newest run of the scope: the fire retires
        # exactly the older closed run next to it
        survivor = self.closed_run(WebMapServiceUpdateJob, closed_service)

        self.fires(max_per_scope=10)

        for run in (waiting, review, resume, metadata_step):
            self.assertTrue(
                WebMapServiceUpdateJob.objects.filter(pk=run.pk).exists(),
                f"{run.get_status_display()} is live work")
        self.assertFalse(
            WebMapServiceUpdateJob.objects.filter(pk=closed.pk).exists())
        self.assertTrue(
            WebMapServiceUpdateJob.objects.filter(pk=survivor.pk).exists())

    def test_a_run_whose_process_the_sweep_took_still_ages_out(self):
        # the SET_NULL of #1208 must not turn a closed run into live work
        run = self.closed_run(WebMapServiceUpdateJob, self.published)
        WebMapServiceUpdateJob.objects.filter(pk=run.pk).update(
            background_process=None)
        # the floor keeps the newest closed run: the fire retires exactly the
        # run whose process the sweep took
        survivor = self.closed_run(WebMapServiceUpdateJob, self.published)

        summary = self.fires()

        self.assertEqual(summary["rows_deleted"], 1)
        self.assertFalse(
            WebMapServiceUpdateJob.objects.filter(pk=run.pk).exists())
        self.assertTrue(
            WebMapServiceUpdateJob.objects.filter(pk=survivor.pk).exists())

    # -- the candidate and everything it owns ----------------------------------

    def test_the_candidate_goes_with_the_run_which_staged_it(self):
        candidate, element, name = self.candidate_of(self.published)
        run = self.closed_run(WebMapServiceUpdateJob, self.published)
        # the floor keeps the newest run of the scope: the fire retires
        # exactly the run which staged the candidate
        self.closed_run(WebMapServiceUpdateJob, self.published)
        mapping = LayerMapping.objects.create(job=run, new_layer=element)
        incident = OperationalIncident.objects.create(
            dedup_key="update|pruned", code="update",
            source=IncidentSourceEnum.UPDATE.value,
            severity=IncidentSeverityEnum.WARNING.value,
            summary="a run which failed",
            first_occurred_at=timezone.now(),
            last_occurred_at=timezone.now(),
            web_map_service_update_job=run)

        summary = self.fires()

        self.assertEqual(summary["rows_deleted"], 1)
        self.assertFalse(
            WebMapServiceUpdateJob.objects.filter(pk=run.pk).exists())
        self.assertFalse(
            LayerMapping.objects.filter(pk=mapping.pk).exists())
        self.assertFalse(
            OperationalIncident.objects.filter(pk=incident.pk).exists())
        self.assertFalse(
            WebMapService.objects.filter(pk=candidate.pk).exists())
        self.assertFalse(Layer.objects.filter(pk=element.pk).exists())
        # the document went the two-phase route of #1501: an intent was
        # written with the delete and the bytes went only after the commit
        self.assertEqual(
            PendingMediaDeletion.objects.filter(
                storage_name=name,
                state=PendingMediaDeletion.DONE).count(), 1)
        self.assertFalse(live_storage().exists(name))
        # and everything which was never the candidate's stands
        self.assertTrue(
            WebMapService.objects.filter(pk=self.published.pk).exists())

    def test_the_candidate_stays_while_any_run_of_the_service_is_open(self):
        # the review, the resume and the metadata step all read the candidate:
        # a batch which takes one closed run of the service may not take the
        # candidate another, open run of it still owns
        candidate, element, name = self.candidate_of(self.published)
        abandoned = self.closed_run(WebMapServiceUpdateJob, self.published)
        # the floor keeps the newest closed run: the fire retires exactly the
        # abandoned one, while the open run below keeps the candidate
        self.closed_run(WebMapServiceUpdateJob, self.published)
        open_run = self.open_run(
            WebMapServiceUpdateJob, self.published,
            status=UpdateJobStatusEnum.REVIEW_REQUIRED)

        summary = self.fires()

        self.assertEqual(summary["rows_deleted"], 1)
        self.assertFalse(
            WebMapServiceUpdateJob.objects.filter(pk=abandoned.pk).exists())
        self.assertTrue(
            WebMapServiceUpdateJob.objects.filter(pk=open_run.pk).exists())
        self.assertTrue(
            WebMapService.objects.filter(pk=candidate.pk).exists())
        self.assertTrue(Layer.objects.filter(pk=element.pk).exists())
        # no intent was written, so the storage was never even asked
        self.assertEqual(PendingMediaDeletion.objects.count(), 0)
        self.assertTrue(live_storage().exists(name))

    def test_the_published_service_never_loses_its_own_document(self):
        # the adoption shape: a name the published service still claims is
        # voided by the revalidation of #1501, not deleted under it
        name = f"xml_documents/{self.published.pk}/capabilities.xml"
        live_storage().save(name, ContentFile(b"<WMS_Capabilities/>"))
        WebMapService.objects.filter(pk=self.published.pk).update(
            xml_backup_file=name)
        candidate, _element, _ = self.candidate_of(self.published,
                                                   document=False)
        WebMapService.objects.filter(pk=candidate.pk).update(
            xml_backup_file=name)
        self.closed_run(WebMapServiceUpdateJob, self.published)
        # the floor keeps the newest closed run: the fire retires exactly the
        # run which staged the candidate
        self.closed_run(WebMapServiceUpdateJob, self.published)

        summary = self.fires()

        self.assertEqual(summary["rows_deleted"], 1)
        self.assertFalse(
            WebMapService.objects.filter(pk=candidate.pk).exists())
        self.assertEqual(
            PendingMediaDeletion.objects.filter(
                storage_name=name,
                state=PendingMediaDeletion.VOID).count(), 1)
        with live_storage().open(name) as document:
            self.assertEqual(document.read(), b"<WMS_Capabilities/>")

    def test_a_pruned_candidate_stops_reporting_a_pending_review(self):
        # the orphan this companion exists to prevent: the row of
        # ``update_candidate_of`` is what the alerts read to say that an
        # update awaits review — without the companion the sentence would
        # never stop being said
        self.candidate_of(self.published)
        self.closed_run(WebMapServiceUpdateJob, self.published)
        # the floor keeps the newest closed run: the fire retires the older
        # one, and the companion takes the candidate with it
        self.closed_run(WebMapServiceUpdateJob, self.published)

        def awaits_review():
            return list(alert_annotations(
                WebMapService.objects.filter(
                    pk=self.published.pk)).values_list(
                        "update_review_required", flat=True))[0]

        self.assertTrue(awaits_review())

        self.fires()

        self.assertFalse(awaits_review())

    def test_a_preview_never_prunes_the_candidate(self):
        # the executor refuses to call the companion of a preview; on this
        # table that is the difference between a report and an orphan
        candidate, element, name = self.candidate_of(self.published)
        run = self.closed_run(WebMapServiceUpdateJob, self.published)
        # the floor keeps the newest closed run: the report names the older
        # one and touches neither the run nor the candidate below it
        self.closed_run(WebMapServiceUpdateJob, self.published)

        summary = self.fire(execute=False)

        self.assertEqual(summary["would_delete"], 1)
        self.assertTrue(
            WebMapServiceUpdateJob.objects.filter(pk=run.pk).exists())
        self.assertTrue(
            WebMapService.objects.filter(pk=candidate.pk).exists())
        self.assertTrue(Layer.objects.filter(pk=element.pk).exists())
        self.assertTrue(live_storage().exists(name))
        self.assertEqual(PendingMediaDeletion.objects.count(), 0)

    # -- the three tables --------------------------------------------------------

    def test_each_kind_of_service_prunes_its_own_table(self):
        wfs = self.new_service(WebFeatureService, "Feature catalogue")
        wfs_run = self.closed_run(WebFeatureServiceUpdateJob, wfs)
        wfs_candidate, wfs_element, _ = self.candidate_of(wfs)
        wfs_mapping = FeatureTypeMapping.objects.create(
            job=wfs_run, new_featuretype=wfs_element)
        # the floor keeps the newest run of the wfs scope: the fire retires
        # exactly the run which staged the candidate
        wfs_survivor = self.closed_run(WebFeatureServiceUpdateJob, wfs)
        wms_run = self.closed_run(WebMapServiceUpdateJob, self.published)
        wms_candidate, _, _ = self.candidate_of(self.published)
        contact = self.published.metadata_contact
        catalogue = CatalogueService.objects.create(
            title="Catalogue", version=202, origin=1,
            service_url="https://example.com/csw",
            metadata_contact=contact, service_contact=contact)
        csw_run = self.closed_run(CatalogueServiceUpdateJob, catalogue)
        # the floor keeps the newest run of the csw scope alike
        csw_survivor = self.closed_run(CatalogueServiceUpdateJob, catalogue)

        summary = self.fires("wfs_update_jobs")

        self.assertEqual(summary["rows_deleted"], 1)
        self.assertFalse(
            WebFeatureServiceUpdateJob.objects.filter(
                pk=wfs_run.pk).exists())
        self.assertFalse(
            WebFeatureService.objects.filter(
                pk=wfs_candidate.pk).exists())
        self.assertFalse(
            FeatureType.objects.filter(pk=wfs_element.pk).exists())
        self.assertFalse(
            FeatureTypeMapping.objects.filter(pk=wfs_mapping.pk).exists())
        self.assertTrue(
            WebFeatureServiceUpdateJob.objects.filter(
                pk=wfs_survivor.pk).exists())
        # the other tables are not this policy's business — not even the
        # candidate which the other kind of service staged
        self.assertTrue(
            WebMapServiceUpdateJob.objects.filter(pk=wms_run.pk).exists())
        self.assertTrue(
            WebMapService.objects.filter(pk=wms_candidate.pk).exists())
        self.assertTrue(
            CatalogueServiceUpdateJob.objects.filter(
                pk=csw_run.pk).exists())

        summary = self.fires("csw_update_jobs")

        self.assertEqual(summary["rows_deleted"], 1)
        self.assertFalse(
            CatalogueServiceUpdateJob.objects.filter(
                pk=csw_run.pk).exists())
        self.assertTrue(
            CatalogueServiceUpdateJob.objects.filter(
                pk=csw_survivor.pk).exists())
