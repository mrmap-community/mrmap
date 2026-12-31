"""Regression tests for the retention selection of the update job aggregate (#1505).

The pruneable set is the ``ServiceUpdateJobQuerySet`` selection written with
the jobs (#1397 pattern): the base only takes jobs whose run *reported an end*,
and the guards hold back what the domain still needs — a job awaiting review,
a service with a run of its own, the newest reported outcome of a service, a
live candidate, an unconfirmed mapping. The generic age/cap/floor arithmetic is
:func:`system.retention_selection.select_eligible`'s and is tested there;
these tests pin the *domain* decisions of both selections, so they fail if a
guard is dropped and a bounded cleanup could take back a job the alert summary
or the operator audit still reads.
"""
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from mptt2.models import Tree
from registry.enums.metadata import MetadataOriginEnum
from registry.enums.service import OGCServiceVersionEnum
from registry.enums.update import UpdateJobStatusEnum
from registry.models.metadata import MetadataContact, ReferenceSystem
from registry.models.service import (CatalogueService, FeatureType, Layer,
                                     WebFeatureService, WebMapService)
from registry.models.update import (CatalogueServiceUpdateJob,
                                    FeatureTypeMapping, LayerMapping,
                                    ServiceUpdateJob,
                                    WebFeatureServiceUpdateJob,
                                    WebMapServiceUpdateJob)
from registry.querys.alerts import alert_annotations
from system.retention_selection import (RetentionSelection,
                                        RetentionSelectionError)

UPDATED = UpdateJobStatusEnum.UPDATED.value
REVIEW_REQUIRED = UpdateJobStatusEnum.REVIEW_REQUIRED.value
NO_UPDATE_NEEDED = UpdateJobStatusEnum.NO_UPDATE_NEEDED.value
ERROR = UpdateJobStatusEnum.ERROR.value

NOW = timezone.now()
CUTOFF = NOW - timedelta(days=180)
OLD = CUTOFF - timedelta(days=10)
# a reported end older than OLD: the row which reported back first, which is
# not necessarily the row which was created first
OLDER = CUTOFF - timedelta(days=20)
RECENT = NOW - timedelta(days=10)

# the age trigger of the reconciliation: a row is expired once it is older
# than this *than the cutoff*, so OLD (ten days past it) is stale enough and
# RECENT is not
AGE_SECONDS = int(timedelta(days=5).total_seconds())

# the guard reasons the selection reports, verbatim from the model
REVIEW = 'review decision outstanding'
UNFINISHED = ('service runs an unfinished job of its own: the update flow of '
              'the service is not over')
NEWEST = ('newest reported outcome of its service: the alert summary and the '
          'operator audit read it (#1030)')
CAND_REVIEW = ('review decision outstanding: confirming a mapping adopts '
               'the candidate')
CAND_UNFINISHED = ('service runs an unfinished job of its own: such a run '
                   'reuses the candidate of its service')
ACTIVE_CANDIDATE = ('candidate is active: an activated service is a '
                    'published resource')
UNCONFIRMED = 'element mapping of the candidate awaits its confirmation'

# the version each service type is really offered in: the fields are integer
# choice fields, so the enum value and not the version string is stored
VERSION_BY_MODEL = {
    WebMapService: OGCServiceVersionEnum.V_1_3_0.value,
    WebFeatureService: OGCServiceVersionEnum.V_2_0_0.value,
    CatalogueService: OGCServiceVersionEnum.V_2_0_2.value,
}


class SelectionBaseMixin:
    """Fixture-free builders for the job aggregate."""

    @classmethod
    def setUpTestData(cls):
        cls.metadata_contact = MetadataContact.objects.create(
            name='retention selection contact',
        )
        cls.reference_system = ReferenceSystem.objects.create(
            code='25832', prefix='EPSG')

    def _service(self, model, title):
        return model.objects.create(
            title=title,
            version=VERSION_BY_MODEL[model],
            service_url='https://example.com/ogc',
            origin=MetadataOriginEnum.CAPABILITIES.value,
            origin_url='https://registry.example.com/ogc',
            metadata_contact=self.metadata_contact,
            service_contact=self.metadata_contact,
        )

    def _jobs(self, job_model, service, statuses_and_dones):
        """Create one job per (status, done_at) pair, oldest created first."""
        jobs = []
        for status, done_at in statuses_and_dones:
            jobs.append(job_model.objects.create(
                service=service,
                status=status,
                done_at=done_at,
            ))
        return jobs

    def _candidate(self, service, *, is_active=False):
        """The candidate an update run stores next to its published service."""
        return type(service).objects.create(
            title='Update candidate',
            service_url=service.service_url,
            version=service.version,
            origin=service.origin,
            update_candidate_of=service,
            metadata_contact=service.metadata_contact,
            service_contact=service.service_contact,
            is_active=is_active,
        )

    def _layer(self, service, title):
        return Layer.objects.create(
            service=service, title=title, mptt_tree=Tree.objects.create(),
            mptt_lft=1, mptt_rgt=2, mptt_depth=0)

    def _featuretype(self, service, title):
        return FeatureType.objects.create(
            service=service, title=title,
            default_reference_system=self.reference_system)


class TestForRetention(SelectionBaseMixin, TestCase):
    """``for_retention`` — the reported outcomes the cleanup may take back."""

    def test_base_takes_only_reported_runs(self):
        """A run which never reported an end is no material whatsoever.

        The base filter ``done_at__lt=cutoff`` silently drops ``NULL`` rows, so
        an unfinished job is no candidate; it must not surface in the selection.
        The aggregate needs three reported runs: with two, the single
        unprotected row is kept back by the floor term of the bound.
        """
        wms = self._service(WebMapService, 'wms base')
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD), (UPDATED, OLD), (UPDATED, OLD),
             (UPDATED, None)])

        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, cap=1, floor=1)

        self.assertEqual(list(result.eligible), [jobs[0].pk])
        self.assertNotIn(jobs[3].pk, result.eligible)

    def test_the_status_never_decides_the_base_alone(self):
        """A reported run is base material whatever it reported.

        The fire reads ``done_at``, not the outcome: the run which reported
        ``ERROR`` or ``NO_UPDATE_NEEDED`` ages out exactly like the one which
        reported ``UPDATED`` — only the review guard reads the status column.
        A fire which quietly spared the failing runs would keep the audit of
        a broken service alive forever.
        """
        for status in (UPDATED, NO_UPDATE_NEEDED, ERROR):
            with self.subTest(status=status):
                wms = self._service(WebMapService, f'wms {status}')
                try:
                    jobs = self._jobs(
                        WebMapServiceUpdateJob, wms,
                        [(status, OLDER), (status, OLD), (status, OLD)])

                    result = WebMapServiceUpdateJob.for_retention(
                        cutoff=CUTOFF, cap=1)

                    self.assertEqual(list(result.eligible), [jobs[0].pk])
                finally:
                    # TestCase rolls back between test methods, not between
                    # subTests: the rows of one status would otherwise still be
                    # a second scope in the fire of the next, and the per-scope
                    # bound would answer for both
                    WebMapServiceUpdateJob.objects.filter(service=wms).delete()

    def test_review_guard(self):
        """A job awaiting the operator's review is held back.

        Without the review guard a finished-but-unanswered job would be
        deleted while the operator is still deciding (#1274 depends on the
        review state of the jobs mappings).
        """
        wms = self._service(WebMapService, 'wms review')
        # four reported runs: the review guard and the newest-outcome guard
        # each hold one row back, so two unprotected rows are left for the
        # cap of one to prune
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD), (REVIEW_REQUIRED, OLD), (UPDATED, OLD),
             (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, cap=1, floor=1)

        self.assertEqual(list(result.eligible), [jobs[0].pk])
        self.assertNotIn(jobs[1].pk, result.eligible)
        self.assertEqual(result.protected.get(REVIEW, 0), 1)

    def test_unfinished_job_guard(self):
        """A service which runs a job of its own is not pruned at all.

        The unfinished job may resume and adopt the very rows the cleanup
        wants to take back; the guard holds the whole aggregate back — the
        aged completed rows included.
        """
        wms = self._service(WebMapService, 'wms busy')
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD), (UPDATED, None), (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, cap=1, floor=1)

        self.assertEqual(list(result.eligible), [])
        # the guard holds the whole aggregate back, so both of the service's
        # completed rows are counted under it
        self.assertEqual(result.protected.get(UNFINISHED, 0), 2)
        self.assertEqual(result.protected.get(NEWEST, 0), 1)

    def test_newest_outcome_guard(self):
        """The newest reported outcome of a service is the alert's data.

        The alert summary and the operator audit read the last reported
        outcome of each service (#1030); without the newest-outcome hold the
        pruneable prefix would eventually take it back.
        """
        wms = self._service(WebMapService, 'wms newest')
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD), (UPDATED, OLD), (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, cap=1, floor=1)

        self.assertEqual(list(result.eligible), [jobs[0].pk])
        self.assertEqual(list(result.eligible), [jobs[0].pk])
        self.assertNotIn(jobs[2].pk, result.eligible)
        self.assertEqual(result.protected.get(NEWEST, 0), 1)

    # -- the holds read from the whole aggregate, not from the prefix

    def test_service_in_review_is_held_back(self):
        """The review hold is what the alert would report prematurely.

        The review decision is not taken yet, so the whole aggregate —
        including the aged completed job — stays.
        """
        wms = self._service(WebMapService, 'wms in review')
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD), (REVIEW_REQUIRED, OLD)])

        result = WebMapServiceUpdateJob.for_retention(cutoff=CUTOFF)

        self.assertEqual(list(result.eligible), [])
        self.assertEqual(result.protected.get(REVIEW, 0), 1)

    def test_service_with_unfinished_job_is_held_back(self):
        """The service runs an update right now — nothing may be taken back.

        This is the late-callback case of #1505: the job was created long ago
        and its run is still going; the row whose ``done_at`` is null is not
        even in the base, yet the guard holds its completed siblings back.
        """
        wms = self._service(WebMapService, 'wms unfinished')
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD), (UPDATED, None), (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.for_retention(cutoff=CUTOFF)

        self.assertEqual(list(result.eligible), [])
        # both completed rows of the busy service are held back by the guard
        self.assertEqual(result.protected.get(UNFINISHED, 0), 2)
        self.assertEqual(result.protected.get(NEWEST, 0), 1)

    def test_newest_outcome_of_service_is_held_back(self):
        """The last reported outcome of a service is never prunable.

        Even with no other bound: the newest-outcome hold is what keeps the
        alert summary alive; without it a cap of one would still leave the
        newest row deletable.
        """
        wms = self._service(WebMapService, 'wms audit')
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD), (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.for_retention(cutoff=CUTOFF)

        self.assertEqual(list(result.eligible), [])
        self.assertEqual(result.protected, {NEWEST: 1})

    def test_the_alert_summary_survives_the_fire(self):
        """The newest-outcome hold protects the reader, not a number.

        The alert rules of ``registry/querys/alerts.py`` read a service's jobs
        by ``date_created``, while the fire orders a scope by ``done_at``: the
        run which reported the earliest end may well be the newest outcome of
        its service. Without the hold a cap of one would take exactly that row
        and the service would quietly stop reporting its failure.
        """
        wms = self._service(WebMapService, 'wms alerting')
        self._jobs(WebMapServiceUpdateJob, wms,
                   [(UPDATED, OLD), (ERROR, OLDER)])
        newest = WebMapServiceUpdateJob.objects.filter(
            service=wms).order_by('-date_created').first()
        self.assertEqual(newest.status, ERROR)

        result = WebMapServiceUpdateJob.for_retention(cutoff=CUTOFF, cap=1)
        self.assertEqual(result.protected.get(NEWEST, 0), 1)
        WebMapServiceUpdateJob.objects.filter(pk__in=result.eligible).delete()

        alert = alert_annotations(
            WebMapService.objects.filter(pk=wms.pk)).first()
        self.assertEqual(alert.alert_newest_job, newest.pk)
        self.assertEqual(alert.alert_newest_job_status, ERROR)

    def test_protected_counts_and_scanned(self):
        """The audit numbers: every held back row is accounted for.

        ``protected`` counts rows per guard reason and ``scanned`` counts all
        base rows seen; a dropped guard would change both and is the failure
        this test pins (#1505 requires the audit to show the holds).
        """
        wms0 = self._service(WebMapService, 'wms a')
        jobs0 = self._jobs(
            WebMapServiceUpdateJob, wms0,
            [(UPDATED, OLD), (UPDATED, OLD), (REVIEW_REQUIRED, OLD),
             (UPDATED, OLD)])
        wms1 = self._service(WebMapService, 'wms b')
        jobs1 = self._jobs(
            WebMapServiceUpdateJob, wms1,
            [(UPDATED, OLD), (UPDATED, None)])
        wms2 = self._service(WebMapService, 'wms c')
        jobs2 = self._jobs(
            WebMapServiceUpdateJob, wms2,
            [(UPDATED, OLD), (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, cap=1, floor=1)

        self.assertEqual(list(result.eligible), [jobs0[0].pk])
        # wms0: jobs0[2] is the review row, jobs0[3] the newest outcome; the
        # prefix of the remaining two leaves jobs0[1] kept by the bound.
        # wms1: the completed row is held back by the unfinished hold and is
        # the newest outcome too; wms2: the newest outcome alone.
        self.assertEqual(result.protected, {
            REVIEW: 1, UNFINISHED: 1, NEWEST: 3,
        })
        self.assertEqual(result.scanned, 7)
        self.assertEqual(result.protected_total, 5)

    # -- the bounds of the fire, as far as the aggregate decides

    def test_aged_and_capped_selection_prunes_oldest_only(self):
        """The selection is ordered: the *oldest* rows leave, the rest stays.

        Reversing the ordering in the selection would let the fire take back
        the recent reported outcomes and spare the debris — the exact
        regression #1505 warns about.
        """
        wms = self._service(WebMapService, 'wms capped')
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD)] * 5 + [(UPDATED, RECENT)])

        # six aged jobs of one service: cap 1, floor 1, age does not bound.
        # The hold takes the newest outcome out of the aggregate, the cap lets
        # go of unprotected - cap rows of the rest.
        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, cap=1, floor=1)

        self.assertEqual(
            list(result.eligible),
            [jobs[0].pk, jobs[1].pk, jobs[2].pk, jobs[3].pk])
        for job in jobs[4:]:
            self.assertNotIn(job.pk, result.eligible)

    def test_cap_never_prunes_below_one_per_service(self):
        """A cap of one per service still leaves the aggregate's oldest.

        With exactly two aged jobs the hold takes the newest out and the
        floor term keeps the remaining one: the fire may empty a service down
        to the bounds but never below them.
        """
        wms = self._service(WebMapService, 'wms floor')
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD), (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, cap=1, floor=1)

        self.assertEqual(list(result.eligible), [])
        self.assertNotIn(jobs[0].pk, result.eligible)

    def test_bound_keeps_newest_and_cap_oldest(self):
        """The holds shrink the aggregate first, then the bound prunes."""
        wms = self._service(WebMapService, 'wms bound')
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD), (UPDATED, OLD)])

        # the newest-outcome hold leaves a single unprotected row: the floor
        # of one per service keeps it back, nothing is prunable
        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, cap=1, floor=1)
        self.assertEqual(list(result.eligible), [])

        # with two unprotected rows the cap of one lets the oldest go
        extra = self._jobs(WebMapServiceUpdateJob, wms, [(UPDATED, OLD)])
        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, cap=1, floor=1)

        self.assertEqual(list(result.eligible), [jobs[0].pk])
        self.assertEqual(result.protected.get(NEWEST, 0), 1)
        del extra

    def test_floor_below_one_keeps_one_per_service(self):
        """A floor of zero still keeps one row — the fire never empties a service.

        ``ABSOLUTE_MIN_PER_SCOPE`` is the engine's promise; the aggregate
        relies on it, so a service whose jobs would all match the guards'
        absence keeps its newest rows.
        """
        wms = self._service(WebMapService, 'wms zero floor')
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, OLD), (UPDATED, OLD), (UPDATED, OLD),
             (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, cap=1, floor=0)

        # cap 1 with floor 0: from the three unprotected rows (the newest is
        # held) the cap lets go of two, the absolute minimum of one stays
        self.assertEqual(
            list(result.eligible), [jobs[0].pk, jobs[1].pk])
        self.assertNotIn(jobs[3].pk, result.eligible)

    def test_age_bound_requires_expired_rows_first(self):
        """Age bounds the *prefix*: young reported outcomes spare old ones.

        With an age bound, only rows older than the bound may go — the
        selection must not hand out young rows just because the cap allows.
        """
        wms = self._service(WebMapService, 'wms aged')
        # the younger pair sits just below the cutoff, so it is scanned but
        # spared: the newest of them is held by the newest-outcome guard and
        # the age bound decides what the remaining prefix may take
        jobs = self._jobs(
            WebMapServiceUpdateJob, wms,
            [(UPDATED, CUTOFF - timedelta(days=90)),
             (UPDATED, CUTOFF - timedelta(days=90)),
             (UPDATED, CUTOFF - timedelta(hours=1)),
             (UPDATED, CUTOFF - timedelta(hours=1))])

        # the age bound is stricter than the cap: nothing may go
        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, age_seconds=int(timedelta(days=365).total_seconds()),
            cap=100, floor=1)
        self.assertEqual(list(result.eligible), [])
        self.assertEqual(result.kept_by_bound, 3)

        # with an age bound the fire may take back what is stale enough only
        result = WebMapServiceUpdateJob.for_retention(
            cutoff=CUTOFF, age_seconds=int(timedelta(days=30).total_seconds()),
            cap=100, floor=1)
        self.assertEqual(
            list(result.eligible),
            [jobs[0].pk, jobs[1].pk])


class TestForCandidateReconciliation(SelectionBaseMixin, TestCase):
    """``for_candidate_reconciliation`` — the debris of interrupted runs.

    A candidate belongs to the run which stored it (#1030): a decided run takes
    it back itself, an interrupted one leaves it for the review which may still
    adopt it. Only what no review will ever answer again — the job whose
    candidate is published by nobody — is the debris #1505 reconciles. Each
    test below names the hold it proves; deleting it must fail the test.
    """

    def test_base_takes_only_jobs_with_a_candidate(self):
        """A job without a candidate left behind is none of its business.

        The base filter joins the candidate relation, so ordinary finished jobs
        never enter the selection at all — they are not even counted as
        protected — and a run which reported an end after the cutoff is too
        young to be debris.
        """
        plain = self._service(WebMapService, 'wms plain')
        self._jobs(WebMapServiceUpdateJob, plain, [(UPDATED, OLD),
                                                   (UPDATED, OLD)])
        debris = self._service(WebMapService, 'wms debris')
        self._candidate(debris)
        jobs = self._jobs(WebMapServiceUpdateJob, debris,
                          [(UPDATED, OLD), (UPDATED, OLD), (UPDATED, RECENT)])

        result = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS)

        # of the two expired runs of the debris service both are taken — the
        # command removes the candidate, not the jobs, so no scope owes a
        # shielded newest row; the recent run is not in the base and the plain
        # service's jobs never enter it at all
        self.assertEqual(list(result.eligible), [jobs[0].pk, jobs[1].pk])
        self.assertEqual(result.protected, {})
        self.assertFalse(result.pending)

    def test_review_hold(self):
        """A job awaiting its review may still adopt the candidate.

        The candidate is one row per service, shared by its runs: without the
        review hold the reconciliation would answer the older runs of the
        service and take down the candidate the pending review is about to
        adopt, so the hold is read over the whole service.
        """
        service = self._service(WebMapService, 'wms review')
        self._candidate(service)
        jobs = self._jobs(WebMapServiceUpdateJob, service,
                          [(REVIEW_REQUIRED, OLD), (UPDATED, OLD),
                           (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS)

        self.assertEqual(list(result.eligible), [])
        self.assertEqual(result.protected, {CAND_REVIEW: len(jobs)})

    def test_unfinished_job_hold(self):
        """A run which has not reported an end still owns the candidate.

        Such a run reuses its service's candidate; answering the older jobs
        while it runs would pull the candidate out from under it.
        """
        service = self._service(WebMapService, 'wms interrupted')
        self._candidate(service)
        # the interrupted run itself: never reported an end
        self._jobs(WebMapServiceUpdateJob, service, [(UPDATED, None)])
        self._jobs(WebMapServiceUpdateJob, service, [(UPDATED, OLD),
                                                     (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS)

        self.assertEqual(list(result.eligible), [])
        self.assertEqual(result.protected, {CAND_UNFINISHED: 2})

    def test_active_candidate_hold(self):
        """An activated candidate is a published resource, not debris.

        Activation is an operator decision (#1030); its service must survive
        the reconciliation whatever the jobs say.
        """
        service = self._service(WebMapService, 'wms active candidate')
        self._candidate(service, is_active=True)
        self._jobs(WebMapServiceUpdateJob, service, [(UPDATED, OLD),
                                                     (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS)

        self.assertEqual(list(result.eligible), [])
        self.assertEqual(result.protected, {ACTIVE_CANDIDATE: 2})

    def test_unconfirmed_layer_mapping_hold(self):
        """A mapping awaiting confirmation still decides over the candidate.

        Confirming a mapping adopts the candidate's element (#1274), so a
        service whose run owns an unconfirmed mapping is not debris — while a
        confirmed mapping has answered and holds nothing back. The hold is read
        over the service, because the mapping decides over the shared candidate
        and not only over the run which stored it.
        """
        service = self._service(WebMapService, 'wms mappings')
        candidate = self._candidate(service)
        jobs = self._jobs(WebMapServiceUpdateJob, service,
                          [(UPDATED, OLD), (UPDATED, OLD), (UPDATED, OLD)])
        LayerMapping.objects.create(
            job=jobs[0], new_layer=self._layer(candidate, 'awaiting'),
            is_confirmed=False)
        LayerMapping.objects.create(
            job=jobs[1], new_layer=self._layer(candidate, 'answered'),
            is_confirmed=True)
        # the same service with its mappings answered: the confirmation is
        # over, so nothing holds the candidate back any more
        answered = self._service(WebMapService, 'wms answered')
        answered_candidate = self._candidate(answered)
        answered_jobs = self._jobs(WebMapServiceUpdateJob, answered,
                                   [(UPDATED, OLD), (UPDATED, OLD)])
        LayerMapping.objects.create(
            job=answered_jobs[0],
            new_layer=self._layer(answered_candidate, 'adopted'),
            is_confirmed=True)

        result = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS)

        self.assertEqual(list(result.eligible),
                         [answered_jobs[0].pk, answered_jobs[1].pk])
        self.assertEqual(result.protected, {UNCONFIRMED: len(jobs)})

    def test_unconfirmed_featuretype_mapping_hold(self):
        """The same hold answers the WFS jobs through their own mappings."""
        service = self._service(WebFeatureService, 'wfs mappings')
        candidate = self._candidate(service)
        jobs = self._jobs(WebFeatureServiceUpdateJob, service,
                          [(UPDATED, OLD), (UPDATED, OLD), (UPDATED, OLD)])
        FeatureTypeMapping.objects.create(
            job=jobs[0],
            new_featuretype=self._featuretype(candidate, 'awaiting'),
            is_confirmed=False)

        result = WebFeatureServiceUpdateJob.objects \
            .for_candidate_reconciliation(cutoff=CUTOFF, age_seconds=AGE_SECONDS)

        self.assertEqual(list(result.eligible), [])
        self.assertEqual(result.protected, {UNCONFIRMED: len(jobs)})

    def test_catalogue_service_jobs_are_reconciled(self):
        """A CSW job has no element mappings, so no confirmation can hold it.

        The mapping hold is only built for job classes which have mappings;
        the catalogue jobs of a debris candidate go on the same bound.
        """
        csw = CatalogueService.objects.create(
            title='csw debris',
            version=VERSION_BY_MODEL[CatalogueService],
            origin=MetadataOriginEnum.CAPABILITIES.value,
            origin_url='https://registry.example.com/ogc',
            service_url='https://example.com/ogc/csw',
            metadata_contact=self.metadata_contact,
            service_contact=self.metadata_contact,
        )
        self._candidate(csw)
        jobs = self._jobs(CatalogueServiceUpdateJob, csw, [(UPDATED, OLD),
                                                           (UPDATED, OLD)])

        result = CatalogueServiceUpdateJob.objects \
            .for_candidate_reconciliation(cutoff=CUTOFF, age_seconds=AGE_SECONDS)

        self.assertEqual(list(result.eligible), [jobs[0].pk, jobs[1].pk])
        self.assertEqual(result.protected, {})

    def test_limit_marks_the_selection_pending(self):
        """A bounded look stops at its limit and says so.

        The reconciliation command previews per fire; a pending selection is
        how it knows another look is owed, and the scopes it did not reach are
        not counted as protected.
        """
        first = self._service(WebMapService, 'wms debris one')
        self._candidate(first)
        first_jobs = self._jobs(WebMapServiceUpdateJob, first,
                                [(UPDATED, OLD), (UPDATED, OLD)])
        second = self._service(WebMapService, 'wms debris two')
        self._candidate(second)
        second_jobs = self._jobs(WebMapServiceUpdateJob, second,
                                 [(UPDATED, OLD), (UPDATED, OLD)])

        result = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS, limit=1)

        # the scopes are read oldest-service first, so the first is answered
        self.assertEqual(list(result.eligible), [first_jobs[0].pk])
        self.assertTrue(result.pending)
        self.assertEqual(result.protected, {})
        # without the limit both services are answered, whole
        result = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS)
        self.assertEqual(
            list(result.eligible),
            [first_jobs[0].pk, first_jobs[1].pk,
             second_jobs[0].pk, second_jobs[1].pk])
        self.assertFalse(result.pending)

    def test_pks_are_answered_again_under_the_bound(self):
        """The re-check answers the guards and the bound for asked ids only.

        The executor asks again what the choosing pass decided, so a job which
        became protected after the first look must not survive the second one,
        and the bound is measured over the live scope rather than the asked ids.
        """
        service = self._service(WebMapService, 'wms recheck')
        self._candidate(service)
        jobs = self._jobs(WebMapServiceUpdateJob, service,
                          [(UPDATED, OLD), (UPDATED, OLD), (UPDATED, OLD)])
        chosen = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS, floor=2)
        self.assertEqual(list(chosen.eligible), [jobs[0].pk])
        self.assertEqual(chosen.kept_by_bound, 2)

        result = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS, floor=2,
            pks=[jobs[0].pk, jobs[2].pk])

        # jobs[2] is outside the prefix the bound reaches, and the bound is
        # measured over the whole live scope, not only the asked ids
        self.assertEqual(list(result.eligible), [jobs[0].pk])
        self.assertEqual(result.protected, {})
        self.assertEqual(result.kept_by_bound, 2)

    def test_a_guard_appearing_after_the_choice_is_answered_again(self):
        """A review started between the two looks holds the candidate back.

        The choosing pass is unlocked: an operator may answer a review of the
        service while the batch is on its way. The re-check under the row lock
        is what keeps that race from deleting a candidate the review adopted a
        moment before.
        """
        service = self._service(WebMapService, 'wms late review')
        self._candidate(service)
        jobs = self._jobs(WebMapServiceUpdateJob, service,
                          [(UPDATED, OLD), (UPDATED, OLD)])
        chosen = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS)
        self.assertEqual(list(chosen.eligible), [jobs[0].pk, jobs[1].pk])

        # the operator opens the review of a new run of the same service
        self._jobs(WebMapServiceUpdateJob, service,
                   [(REVIEW_REQUIRED, OLD)])

        result = WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
            cutoff=CUTOFF, age_seconds=AGE_SECONDS,
            pks=[jobs[0].pk, jobs[1].pk])

        self.assertEqual(list(result.eligible), [])
        self.assertEqual(result.protected, {CAND_REVIEW: 3})

    def test_the_status_never_decides_the_base_alone(self):
        """Any run which reported an end is debris material.

        The base asks for the reported end, not for a success: the run whose
        candidate nobody published is debris whether it reported UPDATED,
        NO_UPDATE_NEEDED or ERROR — only ``done_at`` and the guards decide,
        and the reconciliation of #1505 must not quietly spare the crashed
        runs which reported their failure.
        """
        for status in (UPDATED, NO_UPDATE_NEEDED, ERROR):
            with self.subTest(status=status):
                service = self._service(WebMapService, f'wms {status}')
                self._candidate(service)
                try:
                    jobs = self._jobs(WebMapServiceUpdateJob, service,
                                      [(status, OLDER), (status, OLD)])

                    result = WebMapServiceUpdateJob.objects \
                        .for_candidate_reconciliation(
                            cutoff=CUTOFF, age_seconds=AGE_SECONDS)

                    self.assertEqual(list(result.eligible),
                                     [jobs[0].pk, jobs[1].pk])
                    self.assertEqual(result.protected, {})
                finally:
                    # as above: a candidate whose runs still stand would be a
                    # second expired scope for the fire of the next status
                    WebMapServiceUpdateJob.objects \
                        .filter(service=service).delete()

    def test_the_whole_call_signature_reaches_the_generic_selection(self):
        """The bounds of the command and the executor arrive unbroken (#1505).

        The reconciliation command bounds its look with a ``limit`` and the
        executor re-answers locked ids with ``pks``; both also hand the cap
        and the floor down. Dropping one of them is a TypeError in the middle
        of an operator run or a silently ignored bound, so the arguments the
        generic selection is handed are pinned here — including that the fire
        owes no scope a shielded newest row: it removes no job.
        """
        service = self._service(WebMapService, 'wms signature')
        self._candidate(service)
        self._jobs(WebMapServiceUpdateJob, service, [(UPDATED, OLD)])

        with mock.patch('registry.models.update.select_eligible') as choose:
            WebMapServiceUpdateJob.objects.for_candidate_reconciliation(
                cutoff=CUTOFF, age_seconds=AGE_SECONDS, cap=100, floor=5,
                limit=7, pks=[1, 2], scope_offset=3)

        kwargs = choose.call_args.kwargs
        self.assertEqual(kwargs['cutoff'], CUTOFF)
        self.assertEqual(kwargs['age_seconds'], AGE_SECONDS)
        self.assertEqual(kwargs['cap'], 100)
        self.assertEqual(kwargs['floor'], 5)
        self.assertEqual(kwargs['limit'], 7)
        self.assertEqual(kwargs['pks'], [1, 2])
        self.assertEqual(kwargs['scope_offset'], 3)
        self.assertEqual(kwargs['scope_field'], 'service_id')
        self.assertEqual(kwargs['time_field'], 'done_at')
        self.assertEqual(kwargs['keep_newest'], 0)
