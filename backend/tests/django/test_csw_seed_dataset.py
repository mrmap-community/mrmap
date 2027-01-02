"""The seeded rows of the #1906 benchmark are rows the ``/csw`` filters answer.

``scripts/csw_seed_dataset.py`` generates the disposable tiers of the
benchmark; its offline checks (``scripts/test_csw_bench.py``) can verify the
generator and the manifest without Django, which is exactly why they cannot
see the INSERT. This is that other half: the geometry is a type the column
accepts, the keyword links make the ``subject`` filter hit, the generated
bboxes answer a ``BBOX(coverage, ...)`` over Germany, and the purge removes
the stored documents with the rows. Each of these is a way the seeder could
break the benchmark silently -- every request answers 200 with zero matches,
so no k6 check fires and the matrix times an empty result set (#1906).

The records here are a handful written by the module's own functions, not a
tier; the runbook of ``docs/source/development/csw-bench.rst`` seeds the
tiers inside the container of a stack.
"""

import importlib.util
import os
from pathlib import Path

from django.contrib.gis.geos import MultiPolygon
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase
from lxml import etree

from registry.models.metadata import DatasetMetadataRecord
from registry.ows_lib.xml.consts import NAMESPACE_LOOKUP


def _seeder_path():
    """The seeder script, wherever this run can see it.

    Two answers, because the tests run from two roots. Inside the image the
    test container of the stack mounts ``backend`` as its root and knows the
    scripts of the checkout through the read-only bind above it, named by
    ``MRMAP_SCRIPTS_DIR`` (docker-compose.dev.yml); outside a container the
    checkout is searched upward from this file, since a developer runs the
    suite from ``backend``, one level below the root.
    """
    candidates = []
    named = os.environ.get("MRMAP_SCRIPTS_DIR")
    if named:
        candidates.append(Path(named) / "csw_seed_dataset.py")
    for base in Path(__file__).resolve().parents:
        candidates.append(base / "scripts" / "csw_seed_dataset.py")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise AssertionError(
        "the seeder is neither at %s nor above %s - inside the test container"
        " it is mounted by docker-compose.dev.yml"
        % (candidates[0], Path(__file__).resolve()))


SEEDER = _seeder_path()
_spec = importlib.util.spec_from_file_location(
    'csw_seed_dataset_under_test', SEEDER)
SEED = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SEED)

GET_RECORDS = {
    'SERVICE': 'CSW',
    'REQUEST': 'GetRecords',
    'VERSION': '2.0.2',
}

MATCHED = '/csw:GetRecordsResponse/csw:SearchResults/@numberOfRecordsMatched'


class SeededRecordsAnswerTheCswFilters(TestCase):
    """The write of the seeder, asked as a client asks the corpus.

    One kind is enough to guard the write: all three models share the
    metadata record base, the coverage column and the keywords relation,
    and the mix itself is checked offline.
    """

    dataset = 'django-seed-check'
    count = 20

    def setUp(self):
        contact = SEED.ensure_contact()
        keywords = SEED.ensure_keywords()
        self.names = []
        self.backup_names = []
        rng = SEED.rng_for(self.dataset)
        for index in range(self.count):
            kwargs, names = SEED.record_kwargs(
                rng, self.dataset, 'dataset', index)
            record = DatasetMetadataRecord(**kwargs)
            record.metadata_contact = contact
            record.dataset_contact = contact
            record.save()
            # the links are what the subject filter joins and what the
            # trigger answers with the record's keywords_list
            record.keywords.add(*(keywords[name] for name in names))
            record.xml_backup_file.save(
                f"{kwargs['file_identifier']}.xml",
                ContentFile(SEED.xml_backup_for(kwargs)), save=True)
            self.names.append(names)
            self.backup_names.append(record.xml_backup_file.name)

    def matched(self, constraint):
        response = self.client.get('/csw', {
            **GET_RECORDS,
            'CONSTRAINTLANGUAGE': 'CQL_TEXT',
            'Constraint': constraint,
        })
        self.assertEqual(response.status_code, 200, response.content)
        return int(etree.fromstring(response.content).xpath(
            MATCHED, namespaces={'csw': NAMESPACE_LOOKUP['csw_2_0_2']})[0])

    def test_the_coverage_column_accepts_the_seeded_geometry(self):
        """The generator writes what the MultiPolygon column is.

        A plain Polygon GeoJSON raises on the INSERT of the tier, and the
        failure only ever shows in the runbook at 100 000 records.
        """
        for record in DatasetMetadataRecord.objects.filter(
                code_space=SEED.code_space(self.dataset)):
            self.assertIsInstance(record.bounding_geometry, MultiPolygon)

    def test_the_subject_filter_answers_the_seeded_records(self):
        """Every seeded record is reachable by one of its keywords.

        Without the Keyword rows and the links, the subject scenarios of
        k6 would time an empty result set behind 200 responses.

        A keyword belongs to many records: the generator draws from the one
        pool of ``KEYWORDS``, which is why the manifest deduplicates it. The
        count a keyword answers is therefore the number of records of this
        dataset which name it, as ``setUp`` recorded it independently of the
        database.
        """
        for record, names in zip(
                DatasetMetadataRecord.objects.filter(
                    code_space=SEED.code_space(self.dataset)),
                self.names):
            keyword = names[0]
            expected = sum(1 for other in self.names if keyword in other)
            self.assertEqual(
                expected, self.matched(f"subject = '{keyword}'"),
                f'{record.code} does not answer its first keyword')
        self.assertEqual(
            0, self.matched("subject = 'no such keyword of the bench'"))

    def test_the_database_answers_keywords_list_from_the_links(self):
        """The seeder leaves the derived column to the trigger of the DB."""
        for record, names in zip(
                DatasetMetadataRecord.objects.filter(
                    code_space=SEED.code_space(self.dataset)),
                self.names):
            record.refresh_from_db()
            for name in names:
                self.assertIn(name, record.keywords_list)

    def test_the_bbox_filter_answers_the_seeded_geometries(self):
        """The generated bboxes lie where the runbook says they lie."""
        self.assertEqual(
            self.count, self.matched('BBOX(coverage, 4.0, 44.0, 16.0, 56.0)'))
        self.assertEqual(
            0, self.matched('BBOX(coverage, -10.0, 30.0, -5.0, 35.0)'))

    def test_the_purge_removes_rows_and_stored_documents(self):
        """Disposable means the media storage is emptied too, not only rows."""
        for name in self.backup_names:
            self.assertTrue(default_storage.exists(name), name)
        SEED.purge_dataset(self.dataset)
        self.assertEqual(
            0, DatasetMetadataRecord.objects.filter(
                code_space=SEED.code_space(self.dataset)).count())
        for name in self.backup_names:
            self.assertFalse(default_storage.exists(name),
                             f'{name} outlived its record')
