"""The OGC API Records surface of #1907 (RECORDS-3): its documents, queries,
refusals and its read-only boundary.

Route B of the decision record ``docs/cswfacade-benchmark-decision.md``: the
surface answers the catalogue through :mod:`csw.queryables` and
:func:`csw.elementsets.merged_page` -- no second search engine, no second
copy of any metadata. What is pinned here is the observable contract of the
seven paths under ``/ogcapi/records``:

* the feature flag keeps the surface unpublished (every path answers 404 like
  a path which does not exist) and publishes it again;
* the protocol documents (landing page, ``api``, conformance, collections)
  answer JSON, and the conformance document declares exactly the classes the
  CI tests;
* the items paths answer ``application/geo+json`` FeatureCollections with
  exact ``numberMatched`` / ``numberReturned``, the deterministic merged page
  of the CSW (#1151), the mandatory predicates ``q``, ``bbox`` and
  ``datetime``, and the OGC exception report for every query the surface
  cannot answer;
* the record id lookup answers one record or refuses 404 -- unknown id,
  malformed id, foreign collection and a record without its stored document
  alike;
* nothing writes: no INSERT, UPDATE or DELETE reaches the database through
  any path of the surface, and ``q`` is the CSW's own search-vector query.

The link contract of every answered document is the subject of
``tests_ogcapi_links.py``; the OpenAPI definition and the machine-readable
schema of the issue are validated by ``tests_ogcapi_docs.py``.
"""

from datetime import datetime, timezone as dt_timezone
from unittest.mock import patch
from uuid import uuid4

from django.contrib.gis.geos import MultiPolygon, Polygon
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError, connection
from django.test import (
    SimpleTestCase,
    TestCase,
    override_settings,
)
from django.test.utils import CaptureQueriesContext
from django.urls import resolve
from rest_framework.test import APIRequestFactory

from csw.elementsets import sortable_field
from csw.views import CswServiceView
from registry.models.metadata import (
    ApplicationMetadataRecord,
    DatasetMetadataRecord,
    Keyword,
    Language,
    MetadataContact,
    ServiceMetadataRecord,
    TimeExtent,
)
from registry.views_ows.records import (
    CONFORMANCE,
    GEOJSON,
    JSON,
    MAX_ITEMS_COUNT,
    BadRequest,
    _content_datetime,
    _datetime_filter,
    _link,
    _params,
    _query_string,
    _record_bbox,
    _record_geometry,
    _record_links,
    _rfc3339,
)

BASE = '/ogcapi/records'
ENABLED = override_settings(MRMAP_OGC_API_RECORDS_ENABLED=True)

#: every path of the surface, with a plausible record id on the item path
PATHS = [
    BASE,
    f'{BASE}/api',
    f'{BASE}/conformance',
    f'{BASE}/collections',
    f'{BASE}/collections/dataset',
    f'{BASE}/collections/dataset/items',
    f'{BASE}/collections/dataset/items/{uuid4()}',
]


def gmd_document(identifier):
    """The stored document of a record, the shape of ``test_csw_get_record_by_id``."""
    return (
        '<gmd:MD_Metadata xmlns:gmd="http://www.isotc211.org/2005/gmd"'
        ' xmlns:gco="http://www.isotc211.org/2005/gco">'
        '<gmd:fileIdentifier>'
        f'<gco:CharacterString>{identifier}</gco:CharacterString>'
        '</gmd:fileIdentifier>'
        '</gmd:MD_Metadata>'
    ).encode('utf-8')


def backup(identifier):
    return SimpleUploadedFile(
        f'{identifier}.xml', gmd_document(identifier),
        content_type='application/xml')


def box(min_x, min_y, max_x, max_y):
    geometry = Polygon.from_bbox((min_x, min_y, max_x, max_y))
    geometry.srid = 4326
    return MultiPolygon(geometry)


def utc(year, month, day):
    return datetime(year, month, day, tzinfo=dt_timezone.utc)


class RecordsFixtureMixin:
    """One creation helper per record table, all sharing one contact."""

    @classmethod
    def setUpTestData(cls):
        cls.contact = MetadataContact.objects.create(name='ogcapi contact')

    def dataset(self, title, with_backup=True, **fields):
        record = DatasetMetadataRecord.objects.create(
            metadata_contact=self.contact, dataset_contact=self.contact,
            title=title, **fields)
        if with_backup:
            record.xml_backup_file = backup(str(record.pk))
            record.save()
        return record

    def service(self, title, **fields):
        return ServiceMetadataRecord.objects.create(
            metadata_contact=self.contact, title=title,
            xml_backup_file=backup(title), **fields)

    def application(self, title, **fields):
        return ApplicationMetadataRecord.objects.create(
            metadata_contact=self.contact, application_contact=self.contact,
            title=title, xml_backup_file=backup(title), **fields)


class ExceptionReportMixin:
    """The OGC exception report every refusal of the surface answers."""

    def assert_exception(self, response, status, code):
        self.assertEqual(status, response.status_code)
        self.assertEqual('application/json', response['Content-Type'])
        body = response.json()
        self.assertEqual(code, body['code'])
        self.assertIsInstance(body['description'], str)
        self.assertTrue(body['description'])
        return body


class OgcApiRecordsRoutingTests(SimpleTestCase):
    """The mount of the surface and the contracts it did not touch.

    The surface adds one ``include`` to the root URLconf. The promise of the
    issue is the spelling of its paths -- the stable OGC API paths, no
    MrMap-internal prefix -- and that nothing else stops answering: the CSW
    and the JSON:API keep their own routes unchanged (#1907).
    """

    def test_the_surface_is_mounted_at_the_paths_of_the_specification(self):
        for path, name in (
            (BASE, 'landing'),
            (f'{BASE}/api', 'api'),
            (f'{BASE}/conformance', 'conformance'),
            (f'{BASE}/collections', 'collections'),
            (f'{BASE}/collections/dataset', 'collection'),
            (f'{BASE}/collections/dataset/items', 'items'),
            (f'{BASE}/collections/dataset/items/{uuid4()}', 'item'),
        ):
            match = resolve(path)
            self.assertEqual('ogcapi-records', match.namespace, path)
            self.assertEqual(name, match.url_name, path)

    def test_the_neighbouring_contracts_keep_their_own_routes(self):
        self.assertIs(CswServiceView, resolve('/csw').func.view_class)
        jsonapi = resolve(
            '/api/registry/statistical/dataset-metadata-records')
        self.assertEqual('registry', jsonapi.namespace)
        self.assertEqual('statistical-dataset-metadata-records',
                         jsonapi.url_name)


@ENABLED
class OgcApiRecordsProtocolDocumentsTests(RecordsFixtureMixin, TestCase):
    """The four protocol documents and the two documents of the catalogue."""

    def test_landing_page_links_into_the_surface(self):
        response = self.client.get(BASE)
        self.assertEqual(200, response.status_code)
        self.assertEqual('application/json', response['Content-Type'])
        document = response.json()
        self.assertTrue(document['title'])
        self.assertEqual(
            {'self', 'service-desc', 'conformance', 'data'},
            {link['rel'] for link in document['links']})

    def test_the_api_definition_is_an_openapi_3_document(self):
        document = self.client.get(f'{BASE}/api').json()
        self.assertTrue(document['openapi'].startswith('3.0'))
        self.assertEqual(BASE, document['servers'][0]['url'])
        self.assertEqual(7, len(document['paths']))

    def test_conformance_declares_exactly_the_tested_classes(self):
        response = self.client.get(f'{BASE}/conformance')
        self.assertEqual(200, response.status_code)
        self.assertEqual(list(CONFORMANCE), response.json()['conformsTo'])

    def test_the_three_record_tables_are_the_three_collections(self):
        document = self.client.get(f'{BASE}/collections').json()
        self.assertEqual(
            ['application', 'dataset', 'service'],
            sorted(collection['id'] for collection in document['collections']))
        for collection in document['collections']:
            self.assertEqual('record', collection['itemType'])

    def test_a_collection_names_its_own_matched_number(self):
        self.dataset('One dataset')
        self.dataset('Another dataset')
        self.service('One service')
        document = self.client.get(f'{BASE}/collections/dataset').json()
        self.assertEqual('dataset', document['id'])
        self.assertEqual(2, document['numberMatched'])

    def test_an_unknown_collection_is_answered_as_not_found(self):
        self.assert_exception(
            self.client.get(f'{BASE}/collections/harvested'), 404, 'NotFound')


@ENABLED
class OgcApiRecordsReadOnlyBoundaryTests(RecordsFixtureMixin,
                                         ExceptionReportMixin, TestCase):
    """The surface reads and never writes -- the boundary of the issue."""

    def setUp(self):
        self.record = self.dataset(
            'Rainfall radar stations of the Ruhr')

    def test_every_method_but_get_is_refused_on_every_path(self):
        for path in PATHS:
            for method in ('post', 'put', 'patch', 'delete'):
                response = getattr(self.client, method)(path)
                self.assertEqual(
                    405, response.status_code,
                    f'{method.upper()} {path} was not refused as 405')

    def test_no_statement_but_a_select_reaches_the_database(self):
        queries = [
            f'{BASE}/collections/dataset/items'
            '?q=radar&bbox=6,49,7,50&datetime=2020-01-01/2030-01-01'
            '&limit=2&offset=0&sortby=title:asc',
            f'{BASE}/collections/dataset/items/{self.record.pk}',
            f'{BASE}/collections',
            BASE,
        ]
        before = DatasetMetadataRecord.objects.count()
        with CaptureQueriesContext(connection) as captured:
            for path in queries:
                self.assertIn(self.client.get(path).status_code, (200,))
        for query in captured.captured_queries:
            sql = query['sql'].strip().upper()
            if sql.startswith(('SAVEPOINT', 'RELEASE', 'ROLLBACK', 'BEGIN',
                               'COMMIT', 'SET ')):
                continue
            self.assertTrue(
                sql.startswith('SELECT'),
                f'the surface answered a non-reading statement: {sql[:80]}')
            for forbidden in ('INSERT ', 'UPDATE ', 'DELETE ', 'RAWSQL'):
                self.assertNotIn(forbidden, sql)
        self.assertEqual(before, DatasetMetadataRecord.objects.count())

    def test_q_is_the_search_vector_query_of_the_csw(self):
        """The reuse the issue demands: ``q`` asks the same vector the CSW asks."""
        with CaptureQueriesContext(connection) as captured:
            self.client.get(f'{BASE}/collections/dataset/items?q=radar')
        sql = ' '.join(query['sql'] for query in captured.captured_queries)
        self.assertIn('search_vector', sql)
        self.assertIn('tsquery', sql.lower())


class OgcApiRecordsDisabledTests(ExceptionReportMixin, TestCase):
    """The unpublished posture: the flag is asked per request (#1907).

    With ``MRMAP_OGC_API_RECORDS_ENABLED`` off -- the shipped default until
    RECORDS-4 and RECORDS-5 are done -- every path of the surface answers the
    same 404 an unknown path gets, for every method: nothing leaks that the
    surface exists, and the answer is said before the method or the query of
    the request weighs anything.
    """

    def test_every_path_answers_like_a_path_which_does_not_exist(self):
        for path in PATHS:
            body = self.assert_exception(
                self.client.get(path), 404, 'NotFound')
            self.assertEqual('This path does not exist.', body['description'])

    def test_a_disabled_path_does_not_even_admit_its_methods(self):
        for path in PATHS:
            for method in ('post', 'put', 'patch', 'delete'):
                response = getattr(self.client, method)(path)
                self.assertEqual(404, response.status_code,
                                 f'{method.upper()} {path} was not hidden')

    def test_the_flag_publishes_the_same_routing_it_hides(self):
        with override_settings(MRMAP_OGC_API_RECORDS_ENABLED=True):
            self.assertEqual(
                200, self.client.get(f'{BASE}/conformance').status_code)
        self.assertEqual(404, self.client.get(f'{BASE}/conformance').status_code)


@ENABLED
class OgcApiRecordsItemsTests(RecordsFixtureMixin, ExceptionReportMixin,
                              TestCase):
    """The items document: counts, the deterministic page, sortby, refusals."""

    # an instance is raised as-is; the text must never reach the client
    db_err = OperationalError('the database text must not leak')

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.datasets = [cls.dataset(f'record {index}') for index in range(5)]
        cls.service = cls.service('One service')
        cls.application = cls.application('One application')

    def items(self, collection='dataset', **params):
        response = self.client.get(
            f'{BASE}/collections/{collection}/items', params)
        self.assertEqual(200, response.status_code)
        return response

    def test_items_answer_a_geojson_feature_collection(self):
        response = self.items()
        self.assertEqual('application/geo+json', response['Content-Type'])
        document = response.json()
        self.assertEqual('FeatureCollection', document['type'])
        self.assertEqual(5, document['numberMatched'])
        self.assertEqual(5, document['numberReturned'])
        self.assertTrue(document['timeStamp'].endswith('Z'))
        self.assertEqual(
            [str(record.pk) for record in self.datasets],
            [feature['id'] for feature in document['features']])

    def test_a_collection_answers_only_its_own_records(self):
        service_items = self.items('service').json()
        self.assertEqual([str(self.service.pk)],
                         [feature['id'] for feature in service_items['features']])
        application_items = self.items('application').json()
        self.assertEqual(
            [str(self.application.pk)],
            [feature['id'] for feature in application_items['features']])

    def test_paging_hops_through_the_deterministic_page(self):
        expected = [str(record.pk) for record in self.datasets]
        seen = []
        for offset in (0, 2, 4):
            document = self.items(limit=2, offset=offset).json()
            self.assertEqual(5, document['numberMatched'])
            self.assertEqual(2 if offset < 4 else 1,
                             document['numberReturned'])
            seen += [feature['id'] for feature in document['features']]
        self.assertEqual(expected, seen)

    def test_the_paging_links_walk_forward_and_back(self):
        first = self.items(limit=2).json()
        rels = {link['rel']: link for link in first['links']}
        self.assertIn('next', rels)
        self.assertIn('offset=2', rels['next']['href'])
        self.assertNotIn('prev', rels)

        last = self.items(limit=2, offset=4).json()
        rels = {link['rel']: link for link in last['links']}
        self.assertNotIn('next', rels)
        self.assertIn('offset=2', rels['prev']['href'])

    def test_the_page_limit_caps_instead_of_blowing_up(self):
        document = self.items(limit=MAX_ITEMS_COUNT * 10).json()
        self.assertEqual(5, document['numberReturned'])

    def test_the_default_page_is_the_whole_matched_set(self):
        document = self.items().json()
        self.assertEqual(5, document['numberReturned'])

    def test_sortby_orders_over_the_csw_sort_fields(self):
        self.datasets[0].title = 'Alpha'
        self.datasets[1].title = 'beta'
        self.datasets[2].title = 'Gamma'
        for record in self.datasets[:3]:
            record.save()
        ascending = self.items(sortby='title:asc').json()
        self.assertEqual(
            ['Alpha', 'beta', 'Gamma'],
            [feature['properties']['title']
             for feature in ascending['features'][:3]])
        descending = self.items(sortby='title:desc').json()
        self.assertEqual(
            ['Gamma', 'beta', 'Alpha'],
            [feature['properties']['title']
             for feature in descending['features'][:3]])

    def test_sortby_date_orders_by_the_date_stamp(self):
        for record, year in zip(self.datasets, (2020, 2021, 2022, 2023, 2024)):
            DatasetMetadataRecord.objects.filter(pk=record.pk).update(
                date_stamp=utc(year, 1, 1))
        document = self.items(sortby='date:asc').json()
        self.assertEqual(
            [str(record.pk) for record in self.datasets],
            [feature['id'] for feature in document['features']])
        document = self.items(sortby='modified:desc').json()
        self.assertEqual(
            [str(record.pk) for record in reversed(self.datasets)],
            [feature['id'] for feature in document['features']])

    def test_an_unknown_collection_is_404_before_the_query_is_read(self):
        # a malformed query on an unknown collection stays a 404: the surface
        # says the collection does not exist, not that the query is wrong
        response = self.client.get(
            f'{BASE}/collections/harvested/items', {'limit': 'abc'})
        self.assert_exception(response, 404, 'NotFound')

    def test_a_query_the_surface_cannot_answer_is_refused_as_bad_request(self):
        refusals = [
            ({'limit': 'abc'}, 'limit'),
            ({'limit': '0'}, 'limit'),
            ({'limit': '-1'}, 'limit'),
            ({'limit': '1e5'}, 'limit'),
            ({'offset': '-1'}, 'offset'),
            ({'offset': '1e3'}, 'offset'),
            ({'offset': '\u00b2'}, 'offset'),          # isdigit but not ascii
            ({'sortby': 'owner'}, 'sortby'),
            ({'sortby': 'title:sideways'}, 'sortby'),
            ({'bbox': '1,2,3'}, 'bbox'),
            ({'bbox': 'abc'}, 'bbox'),
            ({'bbox': '5,91,10,95'}, 'bbox'),           # latitude beyond 90
            ({'bbox': '10,10,5,5'}, 'bbox'),            # decreasing
            ({'bbox': '181,0,182,1'}, 'bbox'),          # longitude beyond 180
            ({'bbox': '5,48,7,50', 'bbox-crs': 'EPSG:4326'}, 'bbox-crs'),
            ({'datetime': 'not-a-date'}, 'datetime'),
            ({'datetime': '2020-06-01/2020-01-01'}, 'datetime'),
            ({'datetime': 'a/b/c'}, 'datetime'),
        ]
        for params, named in refusals:
            body = self.assert_exception(
                self.client.get(f'{BASE}/collections/dataset/items', params),
                400, 'BadRequest')
            self.assertIn(named, body['description'],
                          f'{params} was refused without naming the parameter')

    @patch('registry.views_ows.records.count_records', side_effect=db_err)
    def test_items_never_answers_a_database_text_to_the_client(self, _count):
        # a broken query is a server error the client learns about as an OGC
        # exception report -- never as the database's own words
        response = self.client.get(f'{BASE}/collections/dataset/items')
        self.assertEqual(500, response.status_code)
        self.assert_exception(response, 500, 'InternalServerError')
        self.assertNotIn('must not leak', response.content.decode())

    @patch('registry.views_ows.records.count_records', side_effect=db_err)
    def test_the_collections_list_never_answers_a_database_text(self, _count):
        response = self.client.get(f'{BASE}/collections')
        self.assertEqual(500, response.status_code)
        self.assert_exception(response, 500, 'InternalServerError')
        self.assertNotIn('must not leak', response.content.decode())

    @patch('registry.views_ows.records.count_records', side_effect=db_err)
    def test_one_collection_never_answers_a_database_text(self, _count):
        response = self.client.get(f'{BASE}/collections/dataset')
        self.assertEqual(500, response.status_code)
        self.assert_exception(response, 500, 'InternalServerError')
        self.assertNotIn('must not leak', response.content.decode())


@ENABLED
class OgcApiRecordsSearchTests(RecordsFixtureMixin, TestCase):
    """The mandatory predicates q, bbox and datetime of the issue."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.radar = cls.dataset(
            'Rainfall radar stations', bounding_geometry=box(6, 49, 7, 50))
        cls.soil = cls.dataset(
            'Soil moisture maps', bounding_geometry=box(10, 49, 11, 50))
        cls.hidden = cls.dataset('Inventory of things')
        cls.water = cls.dataset('Drinking water atlas')
        keyword = Keyword.objects.create(keyword='hydrology')
        cls.water.keywords.set([keyword])

    def features(self, **params):
        response = self.client.get(f'{BASE}/collections/dataset/items', params)
        self.assertEqual(200, response.status_code)
        return response.json()

    def test_q_matches_the_words_the_csw_any_text_matches(self):
        document = self.features(q='radar')
        self.assertEqual(1, document['numberMatched'])
        self.assertEqual(str(self.radar.pk), document['features'][0]['id'])

    def test_q_reaches_the_keywords_a_title_does_not_carry(self):
        document = self.features(q='hydrology')
        self.assertEqual([str(self.water.pk)],
                         [feature['id'] for feature in document['features']])

    def test_q_survives_words_a_tsquery_tokenizer_cannot_stem(self):
        green = self.dataset('Grünflächenkataster der Stadt')
        document = self.features(q='Grün')
        self.assertEqual([str(green.pk)],
                         [feature['id'] for feature in document['features']])

    def test_a_word_no_record_carries_matches_nothing(self):
        document = self.features(q='glaciation')
        self.assertEqual(0, document['numberMatched'])
        self.assertEqual([], document['features'])
        self.assertNotIn('next', {link['rel'] for link in document['links']})

    def test_a_record_matching_twice_is_matched_once(self):
        # the count of the CSW (#1188): a keyword join never doubles a record
        first = Keyword.objects.create(keyword='water quality')
        self.water.keywords.set([Keyword.objects.get(keyword='hydrology'),
                                 first])
        document = self.features(q='water')
        self.assertEqual(1, document['numberMatched'])
        self.assertEqual(1, document['numberReturned'])

    def test_bbox_answers_the_records_whose_extent_intersects(self):
        document = self.features(bbox='5,48,8,51')
        self.assertEqual([str(self.radar.pk)],
                         [feature['id'] for feature in document['features']])

    def test_the_vertical_pair_of_a_bbox_is_verified_and_dropped(self):
        document = self.features(bbox='5,48,0,8,51,100')
        self.assertEqual([str(self.radar.pk)],
                         [feature['id'] for feature in document['features']])

    def test_a_record_without_extent_is_never_matched_by_bbox(self):
        document = self.features(bbox='-180,-90,180,90')
        self.assertNotIn(str(self.hidden.pk),
                         [feature['id'] for feature in document['features']])
        self.assertEqual(3, document['numberMatched'])

    def test_the_predicates_combine_by_and(self):
        document = self.features(q='radar', bbox='10,49,11,50')
        self.assertEqual(0, document['numberMatched'])
        document = self.features(q='radar', bbox='5,48,8,51')
        self.assertEqual(1, document['numberMatched'])

    def test_datetime_matches_the_overlapping_extent(self):
        TimeExtent.objects.create(begin=utc(2020, 1, 1), end=utc(2020, 12, 31))
        extent = TimeExtent.objects.create(
            begin=utc(2020, 1, 1), end=utc(2020, 12, 31))
        self.radar.time_extents.set([extent])
        document = self.features(datetime='2020-06-15')
        self.assertIn(str(self.radar.pk),
                      [feature['id'] for feature in document['features']])

    def test_an_open_bound_of_an_extent_stays_open(self):
        extent = TimeExtent.objects.create(begin=utc(2021, 6, 1), end=None)
        self.soil.time_extents.set([extent])
        document = self.features(datetime='2021-08-01')
        self.assertEqual([str(self.soil.pk)],
                         [feature['id'] for feature in document['features']])

    def test_a_record_without_extent_is_matched_by_its_date_stamp(self):
        plain = DatasetMetadataRecord.objects.create(
            metadata_contact=self.contact, dataset_contact=self.contact,
            title='Emission inventory 2019', xml_backup_file=backup('2019'),
            date_stamp=utc(2019, 5, 5))
        document = self.features(datetime='2019-01-01/2019-12-31')
        self.assertEqual([str(plain.pk)],
                         [feature['id'] for feature in document['features']])

    def test_a_half_open_interval_restricts_only_its_closed_bound(self):
        extent = TimeExtent.objects.create(
            begin=utc(2020, 1, 1), end=utc(2020, 12, 31))
        self.radar.time_extents.set([extent])
        document = self.features(datetime='2020-12-01/..')
        self.assertEqual([str(self.radar.pk)],
                         [feature['id'] for feature in document['features']])

    def test_an_interval_open_at_its_start_restricts_only_its_end(self):
        extent = TimeExtent.objects.create(
            begin=utc(2020, 1, 1), end=utc(2020, 12, 31))
        self.radar.time_extents.set([extent])
        document = self.features(datetime='../2020-06-30')
        self.assertEqual([str(self.radar.pk)],
                         [feature['id'] for feature in document['features']])

    def test_a_record_without_an_extent_is_time_matched_by_its_date_stamp(self):
        # ``hidden`` holds no extent at all: its date stamp stands for its time
        self.hidden.date_stamp = utc(2019, 5, 5)
        self.hidden.save(mark_customized=False)
        document = self.features(datetime='2019-01-01/2019-12-31')
        self.assertEqual([str(self.hidden.pk)],
                         [feature['id'] for feature in document['features']])
        # and the same record is gone when the interval misses that date stamp
        document = self.features(datetime='2020-01-01/2020-12-31')
        self.assertEqual([],
                         [feature['id'] for feature in document['features']])


@ENABLED
class OgcApiRecordsItemDetailTests(RecordsFixtureMixin, ExceptionReportMixin,
                                   TestCase):
    """The record id lookup and the documents of one record."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.german = Language.objects.get(value=110)  # ger
        cls.keyword = Keyword.objects.create(keyword='hydrology')
        cls.extent = TimeExtent.objects.create(
            begin=utc(2020, 1, 1), end=utc(2020, 12, 31))
        cls.record = cls.dataset(
            'Flood zones of the Rhine',
            abstract='Hundred year flood zones.',
            bounding_geometry=box(6, 49, 7, 50),
            date_stamp=utc(2021, 3, 2))
        cls.record.keywords.set([cls.keyword])
        cls.record.languages.set([cls.german])
        cls.record.time_extents.set([cls.extent])

    def test_the_record_answers_as_a_geojson_feature(self):
        response = self.client.get(
            f'{BASE}/collections/dataset/items/{self.record.pk}')
        self.assertEqual(200, response.status_code)
        self.assertEqual('application/geo+json', response['Content-Type'])
        document = response.json()
        self.assertEqual(str(self.record.pk), document['id'])
        self.assertEqual('Feature', document['type'])
        self.assertEqual(
            ['http://www.opengis.net/spec/ogcapi-records-1/1.0/req/record-core'],
            document['conformanceClasses'])
        self.assertEqual('MultiPolygon', document['geometry']['type'])
        self.assertEqual(4, len(document['bbox']))

    def test_the_properties_carry_the_record_the_catalogue_knows(self):
        document = self.client.get(
            f'{BASE}/collections/dataset/items/{self.record.pk}').json()
        properties = document['properties']
        self.assertEqual(str(self.record.pk), properties['id'])
        self.assertEqual('Dataset', properties['type'])
        self.assertEqual('Flood zones of the Rhine', properties['title'])
        self.assertEqual('Hundred year flood zones.', properties['description'])
        self.assertEqual(['hydrology'], properties['keyword'])
        self.assertEqual(['ger'], properties['language'])
        self.assertEqual('2020-01-01T00:00:00Z/2020-12-31T00:00:00Z',
                         properties['datetime'])
        self.assertEqual('2021-03-02T00:00:00Z', properties['updated'])

    def test_what_a_record_does_not_hold_is_not_answered(self):
        plain = self.dataset('Plain record')
        document = self.client.get(
            f'{BASE}/collections/dataset/items/{plain.pk}').json()
        self.assertIsNone(document['geometry'])
        self.assertNotIn('bbox', document)
        for absent in ('keyword', 'language', 'datetime', 'description'):
            self.assertNotIn(absent, document['properties'])

    def test_an_extent_with_one_null_bound_is_answered_as_open(self):
        open_end = TimeExtent.objects.create(begin=utc(2020, 1, 1), end=None)
        self.record.time_extents.set([open_end])
        document = self.client.get(
            f'{BASE}/collections/dataset/items/{self.record.pk}').json()
        self.assertEqual('2020-01-01T00:00:00Z/..',
                         document['properties']['datetime'])

        open_start = TimeExtent.objects.create(begin=None, end=utc(2020, 6, 30))
        self.record.time_extents.set([open_start])
        document = self.client.get(
            f'{BASE}/collections/dataset/items/{self.record.pk}').json()
        self.assertEqual('../2020-06-30T00:00:00Z',
                         document['properties']['datetime'])

    def test_an_extent_without_any_bound_is_no_datetime_at_all(self):
        self.record.time_extents.set(
            [TimeExtent.objects.create(begin=None, end=None)])
        document = self.client.get(
            f'{BASE}/collections/dataset/items/{self.record.pk}').json()
        self.assertNotIn('datetime', document['properties'])

    def test_an_unknown_id_is_answered_like_a_path_which_does_not_exist(self):
        self.assert_exception(
            self.client.get(f'{BASE}/collections/dataset/items/{uuid4()}'),
            404, 'NotFound')

    def test_an_id_malformed_as_a_primary_key_is_answered_as_not_found(self):
        self.assert_exception(
            self.client.get(f'{BASE}/collections/dataset/items/not-a-uuid'),
            404, 'NotFound')

    def test_a_record_of_a_foreign_collection_does_not_exist_here(self):
        service = self.service('A service')
        self.assert_exception(
            self.client.get(f'{BASE}/collections/dataset/items/{service.pk}'),
            404, 'NotFound')

    def test_a_record_without_its_stored_document_is_not_answered(self):
        # the decision of the CSW for a missing backup (#912): the record the
        # surface cannot vouch for does not exist for it -- and the list of
        # the collection stays consistent with its own count
        orphan = self.dataset('Orphaned record', with_backup=False)
        self.assert_exception(
            self.client.get(f'{BASE}/collections/dataset/items/{orphan.pk}'),
            404, 'NotFound')
        # and the list of the collection says the very same: it never promises
        # a feature its own record path does not answer
        document = self.client.get(
            f'{BASE}/collections/dataset/items').json()
        self.assertEqual(1, document['numberMatched'])
        self.assertEqual([str(self.record.pk)],
                         [feature['id'] for feature in document['features']])


class OgcApiRecordsDocumentPartsTests(SimpleTestCase):
    """The defensive corners of the document helpers.

    A stored record cannot reach these branches through the catalogue, but a
    broken geometry column must refuse only the geometry or the bbox -- never
    raise over the record and never answer its text.
    """

    class Broken:
        """A record whose bounding geometry cannot be exported."""

        pk = 'broken'

        class Geometry:
            json = 'no geojson at all'

            @property
            def extent(self):
                raise ValueError('the geometry text must not leak')

        bounding_geometry = Geometry()

    class MissingType:
        """A record whose bounding geometry carries no json at all."""

        pk = 'missing'

        class Geometry:
            json = None

        bounding_geometry = Geometry()

    class _Extent:
        """A record whose time extent is the unsaved row of ``begin``/``end``.

        ``TimeExtent`` is created without a primary key, so the stand-in reads
        like a record of the catalogue without ever touching the database.
        """

        def __init__(self, begin, end):
            extent = TimeExtent(begin=begin, end=end)

            class Extents:

                def first(self):
                    return extent

            self.time_extents = Extents()

    def test_an_unreadable_geometry_refuses_only_the_geometry(self):
        self.assertIsNone(_record_geometry(self.Broken()))
        # ``json.loads(None)`` is the TypeError branch of the same refusal
        self.assertIsNone(_record_geometry(self.MissingType()))

    def test_an_unreadable_extent_refuses_only_the_bbox(self):
        self.assertIsNone(_record_bbox(self.Broken()))

    def test_an_extent_with_a_null_bound_is_no_bbox(self):
        class HalfBound:
            class Geometry:
                extent = (6.0, 49.0, None, 50.0)

            bounding_geometry = Geometry()

        self.assertIsNone(_record_bbox(HalfBound()))

    def test_a_complete_extent_without_a_geometry_is_no_bbox(self):
        # the geometry is what makes an extent answerable as a bbox; a record
        # that stores an extent without one is answered without a bbox, as
        # ``_record_geometry`` answers it without a geometry
        class ExtentWithoutGeometry:
            bounding_geometry = None

        self.assertIsNone(_record_bbox(ExtentWithoutGeometry()))

    def test_an_extent_that_cannot_be_read_refuses_only_the_bbox(self):
        # the extent is read from the stored document, so any way of failing to
        # read it must be answered like an unreadable one, not as a 500
        class Unreadable:
            def __init__(self, error):
                self._error = error

            class Geometry:
                def __init__(self, error):
                    self._error = error

                @property
                def extent(self):
                    raise self._error

            bounding_geometry = Geometry(error)

        for error in (TypeError('no extent'), ValueError('no extent')):
            with self.subTest(error=type(error).__name__):
                self.assertIsNone(_record_bbox(Unreadable(error)))

    def test_a_naive_moment_is_answered_as_the_utc_of_its_own_clock(self):
        # the CSW's posture: naive values are read in the current time zone
        self.assertEqual('1970-01-01T00:00:00Z',
                         _rfc3339(datetime(1970, 1, 1)))

    def test_a_moment_without_a_value_is_answered_as_no_moment(self):
        self.assertIsNone(_rfc3339(None))

    def test_a_record_without_an_extent_has_no_content_moment(self):
        # the empty related manager of a record without any time extent row
        class NoExtents:
            class Extents:
                def first(self):
                    return None

            time_extents = Extents()

        self.assertIsNone(_content_datetime(NoExtents()))

    def test_a_record_whose_extent_has_no_bounds_has_no_content_moment(self):
        # an extent row without any of its two moments is no content datetime
        self.assertIsNone(_content_datetime(self._Extent(begin=None, end=None)))

    def test_the_content_moment_is_the_interval_of_the_extent(self):
        # the CSW's content datetime is the extent itself as start/end
        self.assertEqual(
            '2020-01-01T00:00:00Z/2020-06-01T00:00:00Z',
            _content_datetime(self._Extent(
                begin=datetime(2020, 1, 1), end=datetime(2020, 6, 1))))

    def test_an_open_extent_answers_its_open_bound_as_double_dot(self):
        # an interval open at one end still dates the record, with .. there
        self.assertEqual(
            '2021-03-04T05:06:07Z/..',
            _content_datetime(self._Extent(
                begin=datetime(2021, 3, 4, 5, 6, 7), end=None)))
        self.assertEqual(
            '../2021-03-04T05:06:07Z',
            _content_datetime(self._Extent(
                begin=None, end=datetime(2021, 3, 4, 5, 6, 7))))


class OgcApiRecordsQueryParsingTests(SimpleTestCase):
    """The refusals of the query parser, independent of any database.

    Every refusal is the OGC exception report with the parameter named in its
    description; a malformed value must never reach the SQL layer and never
    answer the value back.
    """

    def parse(self, **query):
        request = APIRequestFactory().get(
            '/ogcapi/records/collections/dataset/items', query)
        return _params(request)

    def test_an_empty_bbox_is_the_list_of_numbers_refusal(self):
        # the empty value is one element which is not a number at all
        with self.assertRaises(BadRequest) as caught:
            self.parse(bbox='')
        self.assertIn('bbox', caught.exception.message)

    def test_a_three_dimensional_bbox_must_rise(self):
        # the vertical pair is dropped, but its order is still checked
        with self.assertRaises(BadRequest) as caught:
            self.parse(bbox='5,48,100,8,51,0')
        self.assertIn('increasing', caught.exception.message)

    def test_a_bbox_of_seven_numbers_is_the_count_refusal(self):
        # only the two- and three-dimensional shapes are numbers at all; a
        # longer list is not a bbox whose surplus could be dropped silently
        with self.assertRaises(BadRequest) as caught:
            self.parse(bbox='5,48,6,49,7,50,0')
        self.assertIn('four or six', caught.exception.message)

    def test_a_datetime_of_three_parts_is_the_interval_refusal(self):
        # two bounds is the whole grammar; a third part is a malformed value,
        # not a bound which could be ignored
        with self.assertRaises(BadRequest) as caught:
            self.parse(datetime='2020-01-01/2021-01-01/2022-01-01')
        self.assertIn('interval', caught.exception.message)

    def test_an_empty_datetime_is_no_interval_at_all(self):
        # the empty bound is no date and no refusal: it is an open interval
        params = self.parse(datetime='')
        self.assertEqual((None, None), params.datetime)

    def test_a_fully_open_interval_is_no_filter(self):
        # both bounds open: the query is verified but narrows nothing
        params = self.parse(datetime='../..')
        self.assertEqual((None, None), params.datetime)

    def test_an_empty_sortby_is_the_default_order(self):
        # no criterion means the merged page's own order, not a hidden default
        params = self.parse(sortby='')
        self.assertEqual([], params.sortby)

    def test_a_sortby_list_keeps_its_terms_and_each_direction(self):
        # the (field, descending) specs are exactly what merged_page orders by
        params = self.parse(sortby='title,date:desc')
        self.assertEqual(
            [(sortable_field('title'), False), (sortable_field('date'), True)],
            params.sortby)

    def test_a_paging_value_must_be_plain_digits(self):
        # a float or a unicode digit is not a position in a result list
        for value in ('1.5', '١٠'):
            with self.subTest(value=value):
                with self.assertRaises(BadRequest) as caught:
                    self.parse(limit=value)
                self.assertIn('limit', caught.exception.message)


@ENABLED
class OgcApiRecordsStalePageTests(RecordsFixtureMixin, TestCase):
    """A record deleted between the page and its hydration is dropped.

    The page is read join-free by primary key and hydrated in a second query;
    a record deleted in that window is still part of the count taken before
    the page, but the answer must not carry a feature it cannot hydrate.
    """

    def test_a_record_deleted_between_page_and_hydration_is_dropped(self):
        first = self.dataset('stays')
        second = self.dataset('vanishes')
        page = [{'pk': first.pk}, {'pk': second.pk}]

        def vanish(*_args):
            # the row is gone after the page read it and before hydration
            DatasetMetadataRecord.objects.filter(pk=second.pk).delete()
            return page

        with patch('registry.views_ows.records.merged_page',
                   side_effect=vanish):
            document = self.client.get(
                f'{BASE}/collections/dataset/items').json()
        # the vanished record is neither a feature nor part of the page size
        self.assertEqual([str(first.pk)],
                         [feature['id'] for feature in document['features']])
        self.assertEqual(1, document['numberReturned'])
        # the count was taken before the page, as the CSW always takes it
        self.assertEqual(2, document['numberMatched'])


@ENABLED
class OgcApiRecordsEmptyParametersTests(RecordsFixtureMixin,
                                        ExceptionReportMixin, TestCase):
    """An empty filter parameter is no filter at all, not a malformed one.

    A browser or a proxy which keeps a submitted but empty form field in the
    query string must not turn a working request into an exception report;
    only a value which is actually present is parsed and refused on its
    content.
    """

    def setUp(self):
        self.dataset('empty parameters')

    def test_empty_filter_parameters_are_ignored(self):
        for parameter in ('f', 'q', 'sortby', 'bbox-crs'):
            with self.subTest(parameter=parameter):
                response = self.client.get(
                    f'{BASE}/collections/dataset/items?{parameter}=')
                self.assertEqual(200, response.status_code)
                self.assertEqual(1, response.json()['numberMatched'])

    def test_an_empty_format_still_answers_geojson(self):
        response = self.client.get(f'{BASE}/collections/dataset/items?f=')
        self.assertEqual(GEOJSON, response['Content-Type'])

    def test_an_unknown_sort_criterion_is_refused_over_http(self):
        # the 400 of the sort parser, with its description naming the term
        response = self.client.get(
            f'{BASE}/collections/dataset/items?sortby=nonsense')
        body = self.assert_exception(response, 400, 'BadRequest')
        self.assertIn('sortby', body['description'])


@ENABLED
class OgcApiRecordsDocumentEdgeTests(RecordsFixtureMixin, TestCase):
    """The documents of the records the fixtures cannot build by themselves.

    A record without a geometry is published without its geometry and bbox
    members, and a language the catalogues do not know is answered by its
    value rather than lost — both are records the fixture data of the other
    classes never holds.
    """

    def setUp(self):
        self.plain = self.dataset('plain')
        self.nogeo = self.dataset('nogeo', with_backup=False)
        self.nogeo.xml_backup_file = backup('nogeo')
        self.nogeo.save(mark_customized=False)

    def test_a_record_without_a_geometry_has_no_geometry_members(self):
        response = self.client.get(
            f'{BASE}/collections/dataset/items/{self.nogeo.pk}')
        self.assertEqual(200, response.status_code)
        feature = response.json()
        self.assertIsNone(feature['geometry'])
        self.assertNotIn('bbox', feature)

    def test_a_record_without_a_geometry_is_listed_like_the_others(self):
        response = self.client.get(f'{BASE}/collections/dataset/items')
        self.assertEqual(200, response.status_code)
        document = response.json()
        self.assertEqual(2, document['numberMatched'])
        self.assertIsNone(
            {feature['id']: feature for feature in document['features']}
            [str(self.nogeo.pk)]['geometry'])

    def test_an_unknown_language_is_answered_by_its_value(self):
        # a language the ISO catalogues do not name cannot be translated;
        # its value stands in its place rather than disappearing
        language = Language.objects.create(value=30000)
        self.plain.languages.set([language])
        response = self.client.get(
            f'{BASE}/collections/dataset/items/{self.plain.pk}')
        self.assertEqual(200, response.status_code)
        self.assertEqual(['30000'],
                         response.json()['properties']['language'])


class OgcApiRecordsHelperTests(SimpleTestCase):
    """The building blocks the views compose their documents from.

    The view tests answer these through whole requests; these assertions
    pin the pieces themselves — the link shapes, the query string echo, the
    laziness of the time filter — where a request cannot reach them.
    """

    def test_a_bad_request_needs_a_message_of_text(self):
        with self.assertRaises(TypeError):
            BadRequest(42)

    def test_a_link_without_a_type_is_a_json_link(self):
        link = _link('self', '/h', 'T')
        self.assertEqual({'rel': 'self', 'href': '/h', 'type': JSON,
                          'title': 'T'}, link)
        link = _link('self', '/h', 'T', GEOJSON, hreflang='de')
        self.assertEqual({'rel': 'self', 'href': '/h', 'type': GEOJSON,
                          'title': 'T', 'hreflang': 'de'}, link)

    def test_the_query_string_echoes_the_last_value_of_each_key(self):
        request = APIRequestFactory().get(
            '/x', {'f': ['json', 'html'], 'q': 'x'})
        self.assertEqual('f=html&q=x', _query_string(request))
        # the names the surface sets itself are the ones it replaces, and an
        # override of None leaves the parameter out of the link entirely
        self.assertEqual('f=html&q=x&offset=2',
                         _query_string(request, offset=2))
        self.assertEqual('f=html&q=x', _query_string(request, offset=None))
        self.assertEqual('', _query_string(APIRequestFactory().get('/x')))

    def test_the_record_links_are_self_collection_and_root(self):
        links = _record_links('http://b', 'dataset', 'pk')
        self.assertEqual(['self', 'collection', 'root'],
                         [link['rel'] for link in links])
        self.assertEqual('http://b/collections/dataset/items/pk',
                         links[0]['href'])
        self.assertEqual(GEOJSON, links[0]['type'])
        self.assertEqual('http://b/collections/dataset', links[1]['href'])
        self.assertEqual(JSON, links[1]['type'])
        self.assertEqual('http://b', links[2]['href'])

    def test_the_time_filter_stays_lazy_without_a_interval(self):
        # no interval means no restriction, and no query is run for it
        queryset = _datetime_filter(DatasetMetadataRecord.objects.all(),
                                    None, None)
        self.assertFalse(queryset.query.is_sliced)
        self.assertIn('_ogc_matching_extent', queryset.query.annotations)


@ENABLED
class OgcApiRecordsUnknownCollectionTests(RecordsFixtureMixin,
                                          ExceptionReportMixin, TestCase):
    """The item paths of a collection which is not one of the three.

    The collection name is the first thing every path answers: a record id
    below a collection the surface does not know is not a record of it, and
    the answer says so before the id is looked at (#1907).
    """

    def test_the_items_of_an_unknown_collection_do_not_exist(self):
        self.assert_exception(
            self.client.get(f'{BASE}/collections/harvested/items'),
            404, 'NotFound')

    def test_a_record_of_an_unknown_collection_does_not_exist(self):
        record = self.dataset('A dataset of a known collection')
        self.assert_exception(
            self.client.get(f'{BASE}/collections/harvested/items/{record.pk}'),
            404, 'NotFound')
