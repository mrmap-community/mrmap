"""The statistics of the list of runs are aggregated over the page alone (#2287).

The counters, the durations and the throughput which the list of the harvesting
jobs answers for every run are summed by the ``sums`` CTE over the table of the
harvested metadata relations (#1037). That aggregation read the relations of
every run of the deployment for the rows of one page, so a deployment which has
harvested answered its run list minutes late or never (#2287). The sums of a
row only ever describe the records of its own run; the runs of the page there-
fore are the complete set the request answers statistics of, and the aggregation
reads nothing but their rows.

Both halves of the promise are pinned here: the aggregation of the relations
table is narrowed to the runs of the page - filters, sort and page number in-
cluded - and the numbers stay the ones the unbounded aggregation answered, with
the whole table read exactly once per request (#885) and the detail of a run
untouched (#1037).
"""
import re
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.timezone import now
from registry.enums.harvesting import CollectingStatenEnum as State
from registry.enums.harvesting import HarvestingPhaseEnum as Phase
from registry.models.harvest import (HarvestedMetadataRelation, HarvestingJob,
                                     TemporaryMdMetadataFile)
from registry.models.metadata import (DatasetMetadataRecord,
                                      MetadataContact)
from registry.models.service import CatalogueService
from rest_framework.test import APIClient

JSONAPI = "application/vnd.api+json"

CATALOGUE = '55555555-5555-5555-5555-555555555555'
OTHER_CATALOGUE = '66666666-6666-6666-6666-666666666666'

# the answers of the aggregation which this file asks for; a request without
# them answers no statistics at all and pays for no aggregation (#692)
STATS_FIELDS = ('newDatasetMetadataCount,updatedDatasetMetadataCount,'
                'recordsPerMinute')

RELATIONS_TABLE = 'registry_harvestedmetadatarelation'


class HarvestingStatsPageScopeTest(TestCase):
    """The list aggregates the records of its page and answers the same sums.

    The runs are made the way the neighbouring answers are seeded: bulk
    creations, a completed phase and end so that the throughput is answered,
    and one dataset record per relation which the counter then counts. The
    durations are seeded per run, so the throughput of every run is a number
    which no other run of the test answers with.
    """

    fixtures = ["test_users.json"]

    @classmethod
    def setUpTestData(cls):
        contact = MetadataContact.objects.create(name='Page scope contact')
        cls.catalogue = CatalogueService(
            id=CATALOGUE, title='Catalogue', version=202, origin=1,
            service_url='https://example.com/csw', metadata_contact=contact,
            service_contact=contact)
        CatalogueService.objects.bulk_create([cls.catalogue])
        cls.other = CatalogueService(
            id=OTHER_CATALOGUE, title='Other catalogue', version=202,
            origin=1, service_url='https://other.example.com/csw',
            metadata_contact=contact, service_contact=contact)
        CatalogueService.objects.bulk_create([cls.other])
        cls.contact = contact

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_superuser(
            username='page-scope-admin', password='test'))
        self.client.credentials(HTTP_ACCEPT=JSONAPI)

    def new_run(self, service, records=0, download=1, processing=1, files=0,
                phase=Phase.COMPLETED, max_step_size=None):
        """A run of a catalogue which stored the given records.

        Args:
            service: the catalogue the run harvested
            records: the dataset records it stored, each counted as new
            download: the seconds one record of this run measured on its way
                in; scaled per run, so no two runs answer the same throughput
            processing: the seconds one record measured into the database
            files: the recovery files the run left behind, which answer its
                done steps and thus its progress
            phase: the phase the run answers; completed runs close their
                numbers, running ones answer them from their files
            max_step_size: the steps divisor of a running phase

        Returns:
            HarvestingJob: the run, with its relations
        """
        job = HarvestingJob(
            service=service, total_records=records, phase=phase,
            done_at=now() if phase == Phase.COMPLETED else None)
        if max_step_size is not None:
            job.max_step_size = max_step_size
        HarvestingJob.objects.bulk_create([job])
        # a record of its own per relation: the state guard of the relations
        # allows one collecting state per run and record, so records shared
        # between the relations of a run would collide
        stored = DatasetMetadataRecord.objects.bulk_create([
            DatasetMetadataRecord(
                metadata_contact=self.contact, dataset_contact=self.contact,
                title=f'{job.pk}-{number}')
            for number in range(records)])
        HarvestedMetadataRelation.objects.bulk_create([
            HarvestedMetadataRelation(
                harvesting_job=job,
                dataset_metadata_record=stored[number],
                collecting_state=State.NEW,
                download_duration=timedelta(seconds=download),
                processing_duration=timedelta(seconds=processing))
            for number in range(records)])
        if files:
            TemporaryMdMetadataFile.objects.bulk_create([
                TemporaryMdMetadataFile(job=job, has_import_error=False)
                for _ in range(files)])
        return job

    def list_request(self, fields=STATS_FIELDS, **params):
        """The list endpoint with the statements which answered it.

        Returns:
            tuple: the response, its answered rows by id and the SQL
        """
        with CaptureQueriesContext(connections['default']) as captured:
            response = self.client.get(
                reverse('registry:harvestingjob-list'),
                {'fields[HarvestingJob]': fields, **params})
        sql = [query['sql'] for query in captured.captured_queries]
        rows = ({} if response.status_code != 200 else
                {row['id']: row['attributes'] for row in response.json()['data']})
        return response, rows, sql

    def sums_statements(self, sql):
        """The statements which aggregate the relations through the sums CTE."""
        return [query for query in sql if '"sums"' in query]

    def relations_statements(self, sql):
        """Every statement which reads the relations table at all."""
        return [query for query in sql if RELATIONS_TABLE in query]

    def bounded_run_ids(self, sql):
        """The runs which the aggregation of the request reads.

        Returns:
            set: the ids bounded into the ``sums`` CTE of the one aggregated
                statement
        """
        aggregated = self.sums_statements(sql)
        self.assertEqual(len(aggregated), 1,
                         'the request aggregates the relations exactly once')
        bounded = re.search(
            RELATIONS_TABLE + r'"\."harvesting_job_id" IN \(([^)]*)\)',
            aggregated[0])
        self.assertIsNotNone(
            bounded, 'the sums CTE of the list aggregates the whole relation '
                     'table instead of the runs of the page (#2287)')
        return {int(part) for part in bounded.group(1).split(',')}

    # -- the aggregation reads the page and nothing else -------------------------

    def test_the_list_aggregates_the_runs_of_its_page_only(self):
        """The bounded CTE reads the relations of the shown runs and of none else.

        Three runs of different sizes on a page of two: the aggregation carries
        the ids of the two runs of the page and the whole table is read exactly
        once - by the aggregation, which answers the page (#885, #2287).
        """
        runs = [self.new_run(self.catalogue, records=records,
                             download=number + 1)
                for number, records in enumerate((4, 6, 2))]

        response, rows, sql = self.list_request(
            **{'page[size]': 2, 'sort': 'id'})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.bounded_run_ids(sql),
                         {runs[0].pk, runs[1].pk})
        self.assertEqual(
            self.relations_statements(sql), self.sums_statements(sql),
            'a statement outside the sums CTE reads the relations table')
        self.assertEqual(response.json()['meta']['pagination']['count'], 3)

    def test_the_second_page_aggregates_its_own_runs(self):
        """The page which follows bounds by its own runs, not by the ones before."""
        runs = [self.new_run(self.catalogue, records=2, download=number + 1)
                for number in range(4)]

        response, rows, sql = self.list_request(
            **{'page[size]': 2, 'page[number]': 2, 'sort': 'id'})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.bounded_run_ids(sql), {runs[2].pk, runs[3].pk})
        self.assertEqual(set(rows), {str(runs[2].pk), str(runs[3].pk)})

    def test_the_filter_narrows_the_aggregation_with_the_page(self):
        """A filtered list aggregates the runs which pass the filter alone.

        The bounds of the page are the filtered and ordered runs; the runs of
        another catalogue never enter the aggregation of this request (#2287).
        """
        kept = self.new_run(self.catalogue, records=5, download=2)
        self.new_run(self.other, records=7, download=3)

        response, rows, sql = self.list_request(
            **{'filter[service__id]': CATALOGUE})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.bounded_run_ids(sql), {kept.pk})
        self.assertEqual(response.json()['meta']['pagination']['count'], 1)

    def test_the_sort_decides_which_runs_the_aggregation_reads(self):
        """The page of a sort aggregates the runs which the sort puts on it.

        The largest run on a page of one, ordered by its record count: the
        aggregation reads this run, answers its sums and leaves the other
        untouched - the order of the page decides the bounds of the page.
        """
        few = self.new_run(self.catalogue, records=1, download=2)
        many = self.new_run(self.catalogue, records=9, download=3)

        response, rows, sql = self.list_request(
            **{'page[size]': 1, 'sort': '-total_records'})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(list(rows), [str(many.pk)])
        self.assertEqual(self.bounded_run_ids(sql), {many.pk})
        # the run which is not shown was not read by the aggregation either:
        # asking it again answers its own numbers
        _, again, _ = self.list_request(
            **{'page[size]': 1, 'sort': 'total_records'})
        self.assertEqual(list(again), [str(few.pk)])

    def test_the_order_by_progress_reads_the_files_once(self):
        """A page ordered by the progress scans the files of the runs once.

        The progress is read from the files of a run, so the selection of the
        page and the answer both want them. The answer pays for the scan with
        its own order; the selection must not become a second statement which
        scans the files of the runs (#870, #885, #1130, cf. #2287).
        """
        # running phases answer their steps from the files: the fewer files a
        # run has moved into the database, the more steps it answers done. A
        # catalogue carries one unfinished run at a time, so the second run of
        # the order belongs to the other one
        ahead = self.new_run(self.catalogue, records=1, download=1,
                             phase=Phase.RECORDS_TO_DB, max_step_size=1,
                             files=1)
        self.new_run(self.other, records=3, download=2,
                     phase=Phase.RECORDS_TO_DB, max_step_size=1, files=3)

        response, rows, sql = self.list_request(
            fields=STATS_FIELDS + ',progress',
            **{'page[size]': 1, 'sort': '-progress'})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(list(rows), [str(ahead.pk)])
        file_statements = [query for query in sql
                           if 'registry_temporarymdmetadatafile' in query]
        self.assertEqual(
            len(file_statements), 1,
            'the selection of the page and the answer scan the files of the '
            'runs each, although the answer orders by them anyway')
        # bounding stays bounding under the progress order
        self.assertEqual(len(self.sums_statements(sql)), 1)
        self.assertEqual(self.relations_statements(sql), self.sums_statements(sql))

    def test_a_list_without_runs_reads_no_relations(self):
        """Nothing to show means nothing to aggregate - not even the whole table.

        An empty page answers zero rows without touching the relations table;
        so does a page behind the last, which the paginator answers with a bad
        request of its own (#2287).
        """
        self.new_run(self.catalogue, records=2, download=1)

        with self.subTest(page='the empty first'):
            response, rows, sql = self.list_request(
                **{'filter[service__id]': OTHER_CATALOGUE})
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(rows, {})
            self.assertEqual(self.relations_statements(sql), [],
                             'a list without runs still aggregates the relations')

        with self.subTest(page='behind the last'):
            response, rows, sql = self.list_request(
                **{'page[size]': 10, 'page[number]': 9})
            self.assertEqual(response.status_code, 404, response.content)
            self.assertEqual(self.relations_statements(sql), [],
                             'a page without runs still aggregates the relations')

    def test_the_page_is_resolved_by_a_statement_of_its_own(self):
        """The runs of the page are read cheaply before the aggregation.

        A statement over the run rows alone - their ids, with the limit of the
        page - names the runs the aggregation may read; it carries neither the
        relations table nor the sums CTE (#2287).
        """
        self.new_run(self.catalogue, records=3, download=1)
        self.new_run(self.catalogue, records=4, download=2)

        _, _, sql = self.list_request(**{'page[size]': 1, 'sort': 'id'})

        page_resolutions = [
            query for query in sql
            if 'registry_harvestingjob' in query
            and '"sums"' not in query
            and RELATIONS_TABLE not in query
            and 'LIMIT ' in query.upper()]
        self.assertTrue(
            page_resolutions,
            'the runs of the page are not resolved by a cheap statement of '
            'their own over the run table alone (#2287)')

    # -- the numbers stay the ones the whole table answered ----------------------

    def test_every_row_answers_the_sums_of_its_own_run(self):
        """Bounding the aggregation moves no number of the answer.

        Two runs of different sizes in one request: each row answers the
        counters and the throughput of its own records, exactly as the
        unbounded aggregation answered them (#1037, #692, #2287).
        """
        one = self.new_run(self.catalogue, records=4, download=1, processing=1)
        two = self.new_run(self.catalogue, records=6, download=2, processing=2)

        response, rows, sql = self.list_request(**{'sort': 'id'})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(self.sums_statements(sql)), 1)
        self.assertEqual(rows[str(one.pk)]['newDatasetMetadataCount'], 4)
        self.assertAlmostEqual(rows[str(one.pk)]['recordsPerMinute'], 30.0)
        self.assertEqual(rows[str(two.pk)]['newDatasetMetadataCount'], 6)
        self.assertAlmostEqual(rows[str(two.pk)]['recordsPerMinute'], 15.0)
        for row in rows.values():
            self.assertEqual(row['updatedDatasetMetadataCount'], 0)

    def test_a_run_without_records_answers_zero_within_the_bounded_page(self):
        """A run outside the aggregation reads keeps its zeros.

        The bounded aggregation has no group for a run without relations; the
        answer still counts its records as zero and not as nothing - the
        promise the unbounded ``LEFT OUTER`` join already made (#1037).
        """
        silent = self.new_run(self.catalogue, records=0)
        noisy = self.new_run(self.catalogue, records=3, download=2)

        response, rows, sql = self.list_request(**{'sort': 'id'})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.bounded_run_ids(sql), {silent.pk, noisy.pk})
        self.assertEqual(rows[str(silent.pk)]['newDatasetMetadataCount'], 0)
        self.assertIsNone(rows[str(silent.pk)]['recordsPerMinute'])
        self.assertEqual(rows[str(noisy.pk)]['newDatasetMetadataCount'], 3)

    def test_the_count_counts_the_runs_once_with_the_bounded_aggregation(self):
        """The total of the answer counts the runs of the filter, once.

        Seven runs on a page of two: the pagination answers seven runs while
        the relations table is aggregated exactly once - the number of rows
        belongs to the run table and is not bought by a second aggregation
        (#885, #2287).
        """
        for number in range(7):
            self.new_run(self.catalogue, records=3, download=number + 1)

        response, rows, sql = self.list_request(
            **{'page[size]': 2, 'sort': 'id'})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(rows), 2)
        self.assertEqual(response.json()['meta']['pagination']['count'], 7)
        self.assertEqual(len(self.sums_statements(sql)), 1)
        self.assertEqual(len(self.relations_statements(sql)), 1)

    def test_a_request_without_statistics_aggregates_nothing(self):
        """A screen which shows no sums pays for no aggregation (#692).

        The bounding of the aggregation must not bring the ``sums`` CTE back
        for a request which asked no answer of it.
        """
        self.new_run(self.catalogue, records=3, download=1)

        _, rows, sql = self.list_request(fields='date_created')

        self.assertEqual(len(rows), 1)
        self.assertEqual(self.sums_statements(sql), [])
        self.assertEqual(self.relations_statements(sql), [])

    def test_the_detail_of_a_run_still_answers_its_own_numbers(self):
        """The detail keeps answering what the list answers for the same run.

        The bounding of the aggregation is the affair of the list; the request
        which names one run answers its counters from the ranges of its rows
        and its measurements from its records as before (#1037, #2287).
        """
        job = self.new_run(self.catalogue, records=4, download=2, processing=2)

        _, rows, _ = self.list_request(**{'sort': 'id'})
        response = self.client.get(
            reverse('registry:harvestingjob-detail', args=[job.pk]),
            {'fields[HarvestingJob]': STATS_FIELDS})

        self.assertEqual(response.status_code, 200, response.content)
        detail = response.json()['data']['attributes']
        listed = rows[str(job.pk)]
        self.assertEqual(detail['newDatasetMetadataCount'],
                         listed['newDatasetMetadataCount'])
        self.assertAlmostEqual(detail['recordsPerMinute'],
                               listed['recordsPerMinute'])
