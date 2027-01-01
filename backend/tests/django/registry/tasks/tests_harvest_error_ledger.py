"""What an import error is allowed to tell (#2030).

The ledger of a failed import - the ``import_error`` of a stored file and the
detail file of an error log line - is answered verbatim by the API through
``TemporaryMdMetadataFileSerializer`` and ``HarvestingLogSerializer``. When the
handlers wrote ``traceback.format_exc()`` into these fields, every reader of
the run screens read the exception chain of the worker: file system paths,
library internals and frames of the application.

The contract of the fix: the ledger names the failing answer - exception type
and message - and nothing of the traceback. The chain stays where it belongs,
in the worker log.
"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib import admin
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings

from registry.admin.harvest import (WRONG_DATESTAMP_FORMAT,
                                    TemporaryMdMetadataFileAdmin)
from registry.enums.harvesting import HarvestingPhaseEnum as Phase
from registry.enums.harvesting import LogLevelEnum
from registry.mappers.factory import MDMetadataXmlMapper
from registry.models.harvest import (HarvestingJob, HarvestingLog,
                                     TemporaryMdMetadataFile)
from registry.tasks.harvest import (call_fetch_total_records,
                                    import_md_metadata_file)

DATASET = Path(__file__).parent / '../../test_data/iso_metadata/dataset.xml'


class ErrorLedgerHarness:
    """A run, a stored document and the media storage the detail files need."""

    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        settings = override_settings(MEDIA_ROOT=media.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def new_run(self, phase=Phase.RECORDS_TO_DB, total_records=1):
        job = HarvestingJob(total_records=total_records, phase=phase)
        HarvestingJob.objects.bulk_create([job])
        return job

    def stored_file(self, run):
        file = TemporaryMdMetadataFile(
            job=run, requested_url='https://example.com/csw?page=1')
        file.md_metadata_file.save(
            DATASET.name, ContentFile(DATASET.read_bytes()), save=False)
        TemporaryMdMetadataFile.objects.bulk_create([file])
        return file


class ImportTaskLedgerTest(ErrorLedgerHarness, TestCase):
    """The file row documents the failing answer and never the traceback."""

    def test_import_task_documents_error_without_traceback(self):
        run = self.new_run()
        file = self.stored_file(run)

        with patch.object(
                MDMetadataXmlMapper, 'from_xml',
                side_effect=ValueError('unparsable document')):
            # the task documents the error and accounts the file, it does not
            # re-raise: the handler swallows terminal record errors
            import_md_metadata_file(file.pk)

        file.refresh_from_db()
        self.assertTrue(file.has_import_error)
        self.assertEqual(file.import_error, 'ValueError: unparsable document')
        self.assertNotIn('Traceback', file.import_error)
        self.assertNotIn('File "', file.import_error)

    def test_model_documents_error_without_traceback(self):
        """the model writes the ledger itself before the task sees the error -
        both writers answer the same sentence."""
        run = self.new_run()
        file = self.stored_file(run)

        with patch.object(
                MDMetadataXmlMapper, 'from_xml',
                side_effect=ValueError('unparsable document')):
            with self.assertRaises(ValueError):
                file.md_metadata_file_to_db()

        file.refresh_from_db()
        self.assertTrue(file.has_import_error)
        self.assertEqual(file.import_error, 'ValueError: unparsable document')
        self.assertNotIn('Traceback', file.import_error)
        self.assertNotIn('File "', file.import_error)

    def test_admin_error_classification_survives_the_ledger_text(self):
        """the error filter of the admin classifies by the message of the
        exception, which the ledger still carries in full."""
        run = self.new_run()
        file = self.stored_file(run)
        TemporaryMdMetadataFile.objects.filter(pk=file.pk).update(
            has_import_error=True,
            import_error=(
                "ValueError: time data 'not-a-date' does not match format "
                "'%Y-%m-%dT%H:%M:%SZ'"))
        self.assertTrue(
            TemporaryMdMetadataFile.objects.filter(
                pk=file.pk).filter(WRONG_DATESTAMP_FORMAT).exists(),
            'the wrong-datestamp filter of the admin still matches the '
            'message the ledger now carries')


class FetchTotalRecordsLedgerTest(ErrorLedgerHarness, TestCase):
    """The detail file of the something-went-wrong log line stays readable
    and tells nothing the worker log does not tell louder."""

    def test_error_log_detail_names_the_answer_and_no_traceback(self):
        run = self.new_run(phase=Phase.PENDING, total_records=None)

        with patch.object(
                HarvestingJob, 'fetch_total_records',
                side_effect=ValueError('no count from the catalogue')):
            with self.assertRaises(ValueError):
                call_fetch_total_records.run(harvesting_job_id=run.pk)

        log = HarvestingLog.objects.get(
            harvesting_job=run,
            description='something went wrong during call_fetch_total_records()')
        self.assertEqual(log.level, LogLevelEnum.ERROR)
        logged = log.extented_description.read().decode('UTF-8')
        self.assertEqual(logged, 'ValueError: no count from the catalogue')
        self.assertNotIn('Traceback', logged)
        self.assertNotIn('File "', logged)


class AdminErrorColumnTest(ErrorLedgerHarness, TestCase):
    """The error column of the admin classifies the ledger by the message of
    the exception - the text the fix keeps while it drops the traceback."""

    def column(self):
        return TemporaryMdMetadataFileAdmin(TemporaryMdMetadataFile, admin.site)

    def test_error_column_reads_wrong_datestamp_from_the_ledger(self):
        run = self.new_run()
        file = self.stored_file(run)
        file.import_error = (
            "ValueError: time data 'not-a-date' does not match format "
            "'%Y-%m-%dT%H:%M:%SZ'")

        self.assertEqual(
            self.column().error(file), 'wrong datestamp format',
            'the column still names the classification the traceback text '
            'used to carry for this error')

    def test_error_column_leaves_an_unknown_answer_unclassified(self):
        """the branch which passes an error the three known messages do not
        name - nothing classifies it, as before the ledger rewrite"""
        run = self.new_run()
        file = self.stored_file(run)
        file.import_error = "ValueError: unparsable document"

        self.assertIsNone(self.column().error(file))
