"""The link contract of the OGC API Records surface (#1907).

A client walks this surface by links alone, so the links are the contract the
issue makes public: they are absolute, they are built from the request (never
from a configured host, never from an internal one), they walk the document
tree of the surface, and they never reach into the JSON:API under ``/api`` --
the two contracts stay separate documents over the same records.

The demanded relations are read from the machine-readable schema of the issue
(``docs/ogcapi-records-schema.json``), which is the authoritative statement of
what every document type must carry; the answers are the documents themselves.
"""

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from django.contrib.gis.geos import MultiPolygon, Polygon
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from registry.models.metadata import (
    ApplicationMetadataRecord,
    DatasetMetadataRecord,
    MetadataContact,
    ServiceMetadataRecord,
)

BASE = '/ogcapi/records'
ENABLED = override_settings(MRMAP_OGC_API_RECORDS_ENABLED=True)

#: the public host a deployment behind nginx forwards (#1907): the links of a
#: answered document have to carry it, not the host of the application server
PUBLIC_HOST = 'catalog.example.org'

SCHEMA_PATH = (Path(__file__).resolve().parents[4]
               / 'docs' / 'ogcapi-records-schema.json')

#: the internal spellings which must never become part of an answered href
INTERNAL_HOSTS = (
    'mrmap-appserver', 'appserver', 'mrmap-webserver', 'webserver', 'nginx',
    'mrmap-db', 'database', 'postgis', 'localhost', '127.0.0.1', '0.0.0.0',
    '::1', ':8000', ':8080', ':5432',
)


def document_of(identifier):
    return (
        '<gmd:MD_Metadata xmlns:gmd="http://www.isotc211.org/2005/gmd"'
        ' xmlns:gco="http://www.isotc211.org/2005/gco">'
        f'<gmd:fileIdentifier><gco:CharacterString>{identifier}'
        '</gco:CharacterString></gmd:fileIdentifier>'
        '</gmd:MD_Metadata>'
    ).encode('utf-8')


def backup(identifier):
    return SimpleUploadedFile(
        f'{identifier}.xml', document_of(identifier),
        content_type='application/xml')


def box(min_x, min_y, max_x, max_y):
    geometry = Polygon.from_bbox((min_x, min_y, max_x, max_y))
    geometry.srid = 4326
    return MultiPolygon(geometry)


def link_relations(document):
    """The ``rel`` values of one document's own ``links`` array."""
    return {link['rel'] for link in document.get('links', [])}


def every_link(document):
    """Every link object of a document, including the ones of its features."""
    links = list(document.get('links', []))
    for feature in document.get('features', []):
        links += feature.get('links', [])
    for collection in document.get('collections', []):
        links += collection.get('links', [])
    return links


@ENABLED
class OgcApiRecordsLinksTests(TestCase):
    """The links of the answered documents, against the schema of the issue."""

    @classmethod
    def setUpTestData(cls):
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding='utf-8'))
        cls.demanded = cls.schema['properties']['link-relations']['properties']
        cls.contact = MetadataContact.objects.create(name='links contact')
        # three records of one collection: the page links of the tests below
        # need a page which is neither the whole set nor empty, and a geometry
        # so that a filtered request still matches them
        cls.datasets = [
            DatasetMetadataRecord.objects.create(
                metadata_contact=cls.contact, dataset_contact=cls.contact,
                title=f'Linked dataset {index}',
                bounding_geometry=box(6.0, 49.0, 7.0, 50.0),
                xml_backup_file=backup(f'linked.dataset.{index}'))
            for index in range(1, 4)]
        cls.dataset = cls.datasets[0]
        cls.service = ServiceMetadataRecord.objects.create(
            metadata_contact=cls.contact, title='Linked service',
            xml_backup_file=backup('linked.service'))
        cls.application = ApplicationMetadataRecord.objects.create(
            metadata_contact=cls.contact, application_contact=cls.contact,
            title='Linked application', xml_backup_file=backup('linked.app'))

    def documents(self, **request_headers):
        """One answered document per document type of the schema."""
        paths = {
            'landing': BASE,
            'conformance': f'{BASE}/conformance',
            'collections': f'{BASE}/collections',
            'collection': f'{BASE}/collections/dataset',
            'items': f'{BASE}/collections/dataset/items',
        }
        documents = {
            name: self.client.get(path, **request_headers).json()
            for name, path in paths.items()
        }
        documents['record'] = self.client.get(
            f'{BASE}/collections/dataset/items/{self.dataset.pk}',
            **request_headers).json()
        return documents

    def test_the_schema_demands_the_relations_of_the_document_tree(self):
        # the schema is the contract; a document type which silently lost its
        # entry there would let a whole class of holes through this test
        self.assertEqual(
            {'landing', 'conformance', 'collections', 'collection',
             'items', 'record'},
            set(self.demanded))
        for name in ('landing', 'collections', 'collection', 'items', 'record'):
            self.assertTrue(
                self.demanded[name]['allOf'],
                f'the schema demands no relation of {name}')

    def test_every_document_carries_the_relations_the_schema_demands(self):
        for name, document in self.documents().items():
            answered = link_relations(document)
            for demanded in self.demanded[name]['allOf']:
                self.assertIn(
                    demanded['contains']['const'], answered,
                    f'the {name} document carries no link of that relation')

    def test_a_record_links_to_its_collection_and_to_the_root(self):
        record = self.client.get(
            f'{BASE}/collections/dataset/items/{self.dataset.pk}').json()
        links = {link['rel']: link for link in record['links']}
        collection = self.client.get(
            f'{BASE}/collections/dataset').json()
        self.assertEqual(collection['links'][0]['href'],
                         links['collection']['href'])
        self.assertEqual(record['id'],
                         links['self']['href'].rsplit('/', 1)[-1])
        self.assertEqual(self.client.get(BASE).json()['links'][0]['href'],
                         links['root']['href'])

    def test_the_page_links_carry_the_query_of_the_request(self):
        document = self.client.get(
            f'{BASE}/collections/dataset/items',
            {'q': 'linked', 'bbox': '6,49,7,50', 'limit': '1',
             'offset': '1'}).json()
        links = {link['rel']: link for link in document['links']}
        for rel in ('self', 'next', 'prev'):
            query = parse_qs(urlparse(links[rel]['href']).query)
            self.assertEqual(['linked'], query['q'], rel)
            self.assertEqual(['6,49,7,50'], query['bbox'], rel)
            self.assertEqual(['1'], query['limit'], rel)
        self.assertEqual(['2'], parse_qs(
            urlparse(links['next']['href']).query)['offset'])
        self.assertEqual(['0'], parse_qs(
            urlparse(links['prev']['href']).query)['offset'])

    def test_the_geojson_documents_are_typed_as_geojson(self):
        items = self.client.get(f'{BASE}/collections/dataset/items')
        self.assertEqual('application/geo+json', items['Content-Type'])
        links = {link['rel']: link for link in items.json()['links']}
        self.assertEqual('application/geo+json', links['self']['type'])
        self.assertEqual('application/json', links['collection']['type'])
        record = self.client.get(
            f'{BASE}/collections/dataset/items/{self.dataset.pk}')
        self.assertEqual('application/geo+json', record['Content-Type'])
        collection = self.client.get(f'{BASE}/collections/dataset').json()
        self.assertEqual(
            'application/geo+json',
            {link['rel']: link for link in collection['links']}['items']['type'])

    def test_no_document_advertises_an_alternate_spelling_of_a_record(self):
        for name, document in self.documents().items():
            for link in every_link(document):
                self.assertNotEqual(
                    'alternate', link['rel'],
                    f'the {name} document points outside the surface')

    def test_every_href_is_absolute_below_the_stable_base(self):
        base = self.schema['properties']['base']['const']
        self.assertEqual(BASE, base)
        for name, document in self.documents().items():
            for link in every_link(document):
                address = urlparse(link['href'])
                self.assertIn(
                    address.scheme, ('http', 'https'), link['href'])
                self.assertTrue(address.netloc,
                                f'{link["href"]} of {name} is not absolute')
                self.assertTrue(
                    address.path == base or address.path.startswith(f'{base}/'),
                    f'{link["href"]} of {name} leaves {base}')

    def test_the_public_host_of_the_request_is_the_host_of_the_links(self):
        # nginx forwards the public host; nothing of the deployment's internal
        # naming may be hard coded into an answered href
        with override_settings(ALLOWED_HOSTS=['*']):
            documents = self.documents(
                HTTP_X_FORWARDED_HOST=PUBLIC_HOST,
                HTTP_X_FORWARDED_PROTO='https')
        for name, document in documents.items():
            for link in every_link(document):
                address = urlparse(link['href'])
                self.assertEqual(
                    PUBLIC_HOST, address.hostname,
                    f'{link["href"]} of {name} names another host')
                self.assertEqual('https', address.scheme, link['href'])

    def test_no_internal_host_or_port_leaks_into_a_link(self):
        with override_settings(ALLOWED_HOSTS=['*']):
            documents = self.documents(HTTP_X_FORWARDED_HOST=PUBLIC_HOST)
        for name, document in documents.items():
            for link in every_link(document):
                lowered = link['href'].lower()
                for internal in INTERNAL_HOSTS:
                    self.assertNotIn(
                        internal, lowered,
                        f'{name} answers a link to {internal}')

    def test_the_surface_never_links_into_the_json_api(self):
        for name, document in self.documents().items():
            for link in every_link(document):
                path = urlparse(link['href']).path
                self.assertFalse(
                    path == '/api' or path.startswith('/api/'),
                    f'{name} points at the JSON:API: {link["href"]}')
