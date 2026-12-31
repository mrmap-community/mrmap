"""``reconcile_update_candidates`` — the operator answer to abandoned debris (#1505).

An interrupted update run leaves its candidate service behind: published by
nobody, owned by the job which stored it (#1030). The command reports that
selection first and by default, and only ``--execute`` removes the candidates
the domain deems debris — while the guards of the selection (the review
decision, the open run, the active candidate, the unconfirmed mapping) hold
their rows back whatever the command line says. These tests pin what an
operator relies on: a preview takes nothing and predicts the run, an execute
removes the candidate rows and their files and nothing else, every guard
survives the command, and a failing model exits 1 after its report.
"""

import json
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.utils import DatabaseError
from django.test import TestCase
from django.utils import timezone

from mptt2.models import Tree
from registry.enums.metadata import MetadataOriginEnum
from registry.enums.service import OGCServiceVersionEnum
from registry.enums.update import UpdateJobStatusEnum
from registry.models.metadata import MetadataContact, ReferenceSystem
from registry.models.service import (CatalogueService, Layer,
                                     WebFeatureService, WebMapService)
from registry.models.update import (CatalogueServiceUpdateJob, LayerMapping,
                                    WebFeatureServiceUpdateJob,
                                    WebMapServiceUpdateJob)
from system.models import PendingMediaDeletion

UPDATED = UpdateJobStatusEnum.UPDATED.value

NOW = timezone.now()
# older than the reviewed 180 d of the command, so it is debris; RECENT is
# still inside the window in which a review or a resume may reach it
OLD = NOW - timedelta(days=200)
RECENT = NOW - timedelta(days=10)

# the guard reasons the selection reports, verbatim from the model
CAND_REVIEW = ('review decision outstanding: confirming a mapping adopts '
               'the candidate')
CAND_UNFINISHED = ('service runs an unfinished job of its own: such a run '
                   'reuses the candidate of its service')
ACTIVE_CANDIDATE = ('candidate is active: an activated service is a '
                    'published resource')
UNCONFIRMED = 'element mapping of the candidate awaits its confirmation'

VERSION_BY_MODEL = {
    WebMapService: OGCServiceVersionEnum.V_1_3_0.value,
    WebFeatureService: OGCServiceVersionEnum.V_2_0_0.value,
    CatalogueService: OGCServiceVersionEnum.V_2_0_2.value,
}


class ReconcileUpdateCandidatesCommandTests(TestCase):
    """The command over a database of debris, live work and ordinary jobs."""

    def setUp(self) -> None:
        self.metadata_contact = MetadataContact.objects.create(
            name='candidate reconciliation contact',
        )
        self.reference_system = ReferenceSystem.objects.create(
            code='25832', prefix='EPSG')
        self.out = StringIO()

    # -- the fixture builders, as in the selection tests of the aggregate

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
        return [job_model.objects.create(service=service, status=status,
                                         done_at=done_at)
                for status, done_at in statuses_and_dones]

    def _candidate(self, service, *, is_active=False):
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

    def _debris(self, service_model=WebMapService, job_model=None,
                title='wms debris'):
        """A crashed run: the service, its candidate and two aged jobs."""
        service = self._service(service_model, title)
        candidate = self._candidate(service)
        jobs = self._jobs(job_model or WebMapServiceUpdateJob, service,
                          [(UPDATED, OLD), (UPDATED, OLD)])
        return service, candidate, jobs

    def _report(self, *args):
        # one report per call: a second _report() in the same test would else
        # read its JSON concatenated to the first one's
        self.out.seek(0)
        self.out.truncate()
        call_command('reconcile_update_candidates', '--json', *args,
                     stdout=self.out)
        return json.loads(self.out.getvalue())

    def _entry(self, report, model):
        return next(entry for entry in report['models']
                    if entry['model'] == model.__name__)

    # -- the preview: the same numbers the run later reports, no write

    def test_the_preview_deletes_nothing_and_reports_the_debris(self):
        service, candidate, _ = self._debris()

        report = self._report()

        self.assertEqual(report['mode'], 'preview')
        self.assertEqual(report['candidates_deleted'], 0)
        entry = self._entry(report, WebMapServiceUpdateJob)
        # both aged jobs answer the debris — the fire takes no job rows, so
        # no scope owes a shielded newest row — and their one candidate is
        # what would go
        self.assertEqual(entry['jobs'], 2)
        self.assertEqual(entry['candidates'], 1)
        self.assertTrue(WebMapService.objects.filter(
            pk=candidate.pk).exists())
        self.assertTrue(WebMapService.objects.filter(
            pk=service.pk).exists())

    def test_the_preview_predicts_the_run(self):
        self._debris(title='wms debris one')
        self._debris(title='wms debris two')

        preview = self._report()
        report = self._report('--execute')

        # the numbers an operator reads before opting in are the numbers of
        # the run — one selection, not a preview of its own
        for model in (WebMapServiceUpdateJob, WebFeatureServiceUpdateJob,
                      CatalogueServiceUpdateJob):
            self.assertEqual(self._entry(preview, model)['candidates'],
                             self._entry(report, model)['candidates'])
        self.assertEqual(report['candidates_deleted'], 2)

    # -- the run: only the candidates of genuinely abandoned runs go

    def test_execute_removes_the_candidates_and_nothing_else(self):
        wms, wms_candidate, wms_jobs = self._debris()
        csw = self._service(CatalogueService, 'csw debris')
        self._candidate(csw)
        self._jobs(CatalogueServiceUpdateJob, csw, [(UPDATED, OLD),
                                                    (UPDATED, OLD)])

        report = self._report('--execute')

        self.assertEqual(report['mode'], 'execute')
        self.assertEqual(report['candidates_deleted'], 2)
        # the candidate rows are gone...
        self.assertFalse(WebMapService.objects.filter(
            pk=wms_candidate.pk).exists())
        self.assertFalse(CatalogueService.objects.filter(
            update_candidate_of=csw).exists())
        # ...the published services and the jobs are the retention
        # material of the policies, not this command's work
        self.assertTrue(WebMapService.objects.filter(pk=wms.pk).exists())
        self.assertTrue(CatalogueService.objects.filter(pk=csw.pk).exists())
        self.assertEqual(WebMapServiceUpdateJob.objects.filter(
            service=wms).count(), len(wms_jobs))

    def test_a_candidate_younger_than_the_bound_is_not_debris(self):
        service, candidate, _ = self._debris()
        # the run reported its end only ten days ago: inside the window in
        # which a review or a resume may still reach the candidate
        WebMapServiceUpdateJob.objects.update(done_at=RECENT)

        report = self._report('--execute')

        self.assertEqual(report['candidates_deleted'], 0)
        self.assertEqual(self._entry(report, WebMapServiceUpdateJob)['jobs'],
                         0)
        self.assertTrue(WebMapService.objects.filter(
            pk=candidate.pk).exists())

        # the operator may narrow the window, and then the debris is taken
        report = self._report('--execute', '--max-age-days', '5')
        self.assertEqual(report['candidates_deleted'], 1)

    def test_the_guards_hold_their_candidates_back_under_execute(self):
        # one service per guard, plus the clean debris of the crashed run
        active_service, active_candidate, _ = self._debris(title='wms active')
        WebMapService.objects.filter(
            pk=active_candidate.pk).update(is_active=True)

        review = self._service(WebMapService, 'wms review')
        self._candidate(review)
        self._jobs(WebMapServiceUpdateJob, review,
                   [(UpdateJobStatusEnum.REVIEW_REQUIRED.value, OLD),
                    (UPDATED, OLD), (UPDATED, OLD)])

        running = self._service(WebMapService, 'wms running')
        self._candidate(running)
        self._jobs(WebMapServiceUpdateJob, running, [(UPDATED, None)])
        self._jobs(WebMapServiceUpdateJob, running, [(UPDATED, OLD),
                                                     (UPDATED, OLD)])

        mapping = self._service(WebMapService, 'wms mapping')
        mapping_candidate = self._candidate(mapping)
        jobs = self._jobs(WebMapServiceUpdateJob, mapping,
                          [(UPDATED, OLD), (UPDATED, OLD), (UPDATED, OLD)])
        LayerMapping.objects.create(
            job=jobs[0], new_layer=self._layer(mapping_candidate, 'awaiting'),
            is_confirmed=False)

        _, clean_candidate, _ = self._debris(title='wms clean')

        report = self._report('--execute')

        self.assertEqual(report['candidates_deleted'], 1)
        self.assertFalse(WebMapService.objects.filter(
            pk=clean_candidate.pk).exists())
        for held in (active_service, review, running, mapping):
            self.assertTrue(WebMapService.objects.filter(
                update_candidate_of=held).exists(), held.title)
        protected = self._entry(
            report, WebMapServiceUpdateJob)['protected']
        # every hold is read over the service: the candidate is one row per
        # service, so what holds it for one run holds it for all of them
        self.assertEqual(protected.get(ACTIVE_CANDIDATE, 0), 2)
        self.assertEqual(protected.get(CAND_REVIEW, 0), 3)
        self.assertEqual(protected.get(CAND_UNFINISHED, 0), 2)
        self.assertEqual(protected.get(UNCONFIRMED, 0), 3)

    # -- the media lifecycle of #1501

    def test_execute_removes_the_candidates_file_after_the_commit(self):
        service, candidate, _ = self._debris()
        service_name = 'xml_documents/%d/service.xml' % service.pk
        candidate_name = 'xml_documents/%d/candidate.xml' % candidate.pk
        default_storage.save(service_name, ContentFile(b'<s/>'))
        default_storage.save(candidate_name, ContentFile(b'<c/>'))
        service.xml_backup_file = service_name
        service.save()
        candidate.xml_backup_file = candidate_name
        candidate.save()

        with self.captureOnCommitCallbacks(execute=True):
            report = self._report('--execute')

        self.assertEqual(report['candidates_deleted'], 1)
        # the candidate's own file leaves with the row, through the ledger;
        # the published service's document is another row's file and stays
        intent = PendingMediaDeletion.objects.get(storage_name=candidate_name)
        self.assertEqual(intent.state, PendingMediaDeletion.DONE)
        self.assertFalse(default_storage.exists(candidate_name))
        self.assertTrue(default_storage.exists(service_name))

    def test_a_file_the_published_service_still_names_is_kept(self):
        """A candidate which shares its document is not its owner.

        A candidate copied from its service can name the very file the
        published service names. The ledger decides over the storage, not the
        row which happened to be deleted: the revalidation of #1501 finds the
        live reference and voids the intent instead of destroying the
        document of a published service.
        """
        service, candidate, _ = self._debris()
        shared = 'xml_documents/%d/service.xml' % service.pk
        default_storage.save(shared, ContentFile(b'<s/>'))
        service.xml_backup_file = shared
        service.save()
        candidate.xml_backup_file = shared
        candidate.save()

        with self.captureOnCommitCallbacks(execute=True):
            report = self._report('--execute')

        self.assertEqual(report['candidates_deleted'], 1)
        intent = PendingMediaDeletion.objects.get(storage_name=shared)
        self.assertEqual(intent.state, PendingMediaDeletion.VOID)
        self.assertTrue(default_storage.exists(shared))

    # -- the report and the exit code

    def test_a_failing_model_reports_and_exits_one_after_the_numbers(self):
        _, wfs_candidate, _ = self._debris(
            WebFeatureService, WebFeatureServiceUpdateJob, 'wfs debris')
        with mock.patch.object(
                WebMapServiceUpdateJob.objects,
                'for_candidate_reconciliation',
                side_effect=DatabaseError('deadlock detected')):
            with self.assertRaises(CommandError) as caught:
                call_command('reconcile_update_candidates', '--execute',
                             stdout=self.out)

        # one broken dataset costs its own numbers, never the other models'
        # work — and the operator still reads the report with the exit code
        self.assertIn('deadlock detected', str(caught.exception))
        self.assertIn('deadlock detected', self.out.getvalue())
        self.assertFalse(WebFeatureService.objects.filter(
            pk=wfs_candidate.pk).exists())

    def test_the_command_refuses_nonsense_bounds(self):
        with self.assertRaises(CommandError):
            call_command('reconcile_update_candidates', '--max-age-days',
                         '-1', stdout=self.out)
        with self.assertRaises(CommandError):
            call_command('reconcile_update_candidates', '--limit', '0',
                         stdout=self.out)
