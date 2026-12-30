"""The machine-readable contract of the OGC API Records surface (#1907).

Two documents state what the surface is: the schema of the issue
(``docs/ogcapi-records-schema.json``) and the OpenAPI definition the surface
answers at ``/ogcapi/records/api``. They are written by hand in two places, so
this test is what keeps them from ever disagreeing — offline, in plain python:

* every operation the schema requires is a path of the definition, speaks the
  statuses the schema allows and nothing else, and answers its document type
  with the media type the two contracts of the surface promise (JSON here,
  GeoJSON for the items of a collection);
* every query parameter the schema names is a parameter of the items path with
  the declared type, and no parameter is offered which the schema does not
  shape;
* the collection enumeration names the record tables and nothing else, the
  paging ceiling is the ceiling of the page, and the sortable names are CSW
  queryables;
* the conformance classes of the schema are exactly the classes the surface
  declares — a class which is not tested is not declared.

No ``jsonschema`` dependency is needed for this: the schema pins names, status
codes, types and classes, which are all plain comparisons. The answered
documents are checked by ``tests_ogcapi_records.py`` and their links by
``tests_ogcapi_links.py``.
"""

import json
from pathlib import Path

from django.test import SimpleTestCase
from django.test.client import RequestFactory

from csw.elementsets import sortable_field
from registry.views_ows.openapi_records import api_definition
from registry.views_ows.records import (
    COLLECTIONS,
    CONFORMANCE,
    MAX_ITEMS_COUNT,
    SORTABLE_ITEM_NAMES,
)

BASE = '/ogcapi/records'
JSON = 'application/json'
GEOJSON = 'application/geo+json'
PARAMETER_TYPES = {'string', 'integer', 'number', 'array'}

SCHEMA_PATH = (Path(__file__).resolve().parents[4]
               / 'docs' / 'ogcapi-records-schema.json')


def built_definition():
    """The document ``GET /ogcapi/records/api`` answers, as python."""
    response = api_definition(RequestFactory().get(f'{BASE}/api'))
    return json.loads(response.content)


class OgcApiRecordsDefinitionTests(SimpleTestCase):
    """The built OpenAPI definition against the schema of the issue."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding='utf-8'))
        cls.contract = cls.schema['properties']
        cls.definition = built_definition()

    # -- helpers ------------------------------------------------------------

    def operation(self, path_suffix):
        """The ``get`` operation the definition holds for one schema path."""
        operation = self.definition['paths'][BASE + path_suffix]['get']
        self.assertIsInstance(operation, dict)
        return operation

    def schema_operation(self, path_suffix):
        return (self.contract['operations']['properties'][path_suffix]
                ['properties']['get']['properties'])

    def parameters_of(self, path_suffix):
        return {
            parameter['name']: parameter
            for parameter in self.operation(path_suffix).get('parameters', [])
        }

    # -- the schema itself --------------------------------------------------

    def test_the_schema_states_every_part_of_the_contract(self):
        self.assertEqual(
            ['base', 'operations', 'link-relations', 'conformance-classes'],
            self.schema['required'])
        self.assertEqual(BASE, self.contract['base']['const'])
        self.assertEqual(
            ['/', '/api', '/conformance', '/collections',
             '/collections/{collectionId}',
             '/collections/{collectionId}/items',
             '/collections/{collectionId}/items/{itemId}'],
            self.contract['operations']['required'])
        self.assertFalse(self.contract['operations']['additionalProperties'],
                         'the schema must not allow an operation it does not name')

    # -- the operations of the definition -----------------------------------

    def test_the_definition_answers_every_operation_of_the_schema(self):
        self.assertEqual(
            {BASE + suffix for suffix
             in self.contract['operations']['required']},
            set(self.definition['paths']))

    def test_every_operation_speaks_exactly_the_allowed_statuses(self):
        for suffix in self.contract['operations']['required']:
            allowed = set(
                self.schema_operation(suffix)['statuses']['items']['enum'])
            answered = set(self.operation(suffix)['responses'])
            self.assertEqual(
                allowed, answered,
                f'{suffix} answers other statuses than the schema allows')

    def test_every_operation_names_itself_and_is_a_get(self):
        operation_ids = set()
        for suffix in self.contract['operations']['required']:
            operation = self.operation(suffix)
            self.assertTrue(operation['operationId'].startswith('get'),
                            f'{suffix} is no GET operation')
            self.assertTrue(operation['summary'])
            self.assertTrue(operation['description'])
            operation_ids.add(operation['operationId'])
        # a duplicated operationId breaks every client which generates code
        self.assertEqual(len(operation_ids),
                         len(self.contract['operations']['required']))

    def test_the_document_of_each_operation_is_the_one_it_answers(self):
        # the schema names the document type, the definition names the schema
        # of its 200 answer; the definition describes its own document
        # generically, every other document by its own schema
        expected = {
            'landing': 'landing',
            'openapi-definition': 'generic',
            'conformance': 'conformance',
            'collections': 'collections',
            'collection': 'collection',
            'items': 'items',
            'record': 'record',
        }
        for suffix, entry in self.contract['operations']['properties'].items():
            document = (entry['properties']['get']['properties']
                        ['document']['const'])
            content = self.operation(suffix)['responses']['200']['content']
            self.assertEqual(1, len(content), f'{suffix} answers two media types')
            schema = next(iter(content.values()))['schema']
            self.assertEqual(
                expected[document], schema['$ref'].rsplit('/', 1)[-1],
                f'{suffix} answers another document than the schema names')

    def test_only_the_items_paths_answer_geojson(self):
        for suffix in self.contract['operations']['required']:
            content = set(
                self.operation(suffix)['responses']['200']['content'])
            if suffix.endswith('items') or suffix.endswith('{itemId}'):
                self.assertEqual({GEOJSON}, content, suffix)
            else:
                self.assertEqual({JSON}, content, suffix)

    # -- the items query ----------------------------------------------------

    def test_the_items_parameters_are_the_ones_the_schema_declares(self):
        suffix = '/collections/{collectionId}/items'
        declared = self.schema_operation(suffix)['params']
        self.assertEqual(
            ['q', 'bbox', 'datetime', 'limit', 'offset', 'sortby'],
            declared['required'])
        parameters = self.parameters_of(suffix)
        for name, entry in declared['properties'].items():
            self.assertIn(name, parameters, f'{name} is not a parameter')
            parameter = parameters[name]
            self.assertEqual(entry['properties']['in']['const'], parameter['in'])
            self.assertEqual(
                entry['properties']['schema']['properties']['type']['const'],
                parameter['schema']['type'],
                f'{name} is answered as another type than the schema declares')

    def test_the_items_path_offers_no_parameter_the_schema_does_not_shape(self):
        suffix = '/collections/{collectionId}/items'
        shaped = set(
            self.schema_operation(suffix)['params']['properties'])
        for name, parameter in self.parameters_of(suffix).items():
            if name in shaped:
                continue
            # the schema allows further parameters only as a shaped query
            # parameter -- an untyped free-for-all is not the contract
            self.assertEqual('query', parameter['in'], name)
            self.assertIn(parameter['schema']['type'], PARAMETER_TYPES, name)

    def test_the_bbox_of_the_definition_is_the_box_of_the_surface(self):
        # four or six numbers: the third dimension is verified and dropped
        bbox = self.parameters_of('/collections/{collectionId}/items')['bbox']
        self.assertEqual(
            {'type': 'array', 'minItems': 4, 'maxItems': 6,
             'items': {'type': 'number'}},
            bbox['schema'])
        self.assertFalse(bbox['explode'], 'a bbox arrives as one comma list')

    def test_the_paging_ceiling_of_the_definition_is_the_page_ceiling(self):
        parameters = self.parameters_of('/collections/{collectionId}/items')
        self.assertEqual(1, parameters['limit']['schema']['minimum'])
        self.assertEqual(MAX_ITEMS_COUNT, parameters['limit']['schema']['maximum'])
        self.assertEqual(0, parameters['offset']['schema']['minimum'])

    def test_the_sortable_names_are_queryables_of_the_csw(self):
        # no second vocabulary: what the definition offers as a sort criteria
        # is a name csw.elementsets sorts on, and is named in its description
        description = self.parameters_of(
            '/collections/{collectionId}/items')['sortby']['description']
        for name in SORTABLE_ITEM_NAMES:
            self.assertIsNotNone(
                sortable_field(name), f'{name} is no sortable CSW queryable')
            self.assertIn(name, description)

    def test_the_path_parameters_name_the_record_tables(self):
        for suffix in ('/collections/{collectionId}',
                       '/collections/{collectionId}/items',
                       '/collections/{collectionId}/items/{itemId}'):
            parameters = self.parameters_of(suffix)
            collection_id = parameters['collectionId']
            self.assertEqual('path', collection_id['in'])
            self.assertTrue(collection_id['required'])
            self.assertEqual(
                sorted(COLLECTIONS), collection_id['schema']['enum'],
                f'{suffix} offers another collection than the record tables')
        item_id = self.parameters_of(
            '/collections/{collectionId}/items/{itemId}')['itemId']
        self.assertEqual('uuid', item_id['schema']['format'])

    # -- the document as a whole --------------------------------------------

    def test_the_definition_addresses_the_stable_base_only(self):
        # the base is a path: no host of any deployment is part of it
        self.assertEqual(BASE, self.contract['base']['const'])
        self.assertEqual(BASE, self.definition['servers'][0]['url'])
        self.assertNotIn('://', self.definition['servers'][0]['url'])

    def test_every_reference_of_the_definition_resolves(self):
        schemas = self.definition['components']['schemas']

        def walk(node, where):
            if isinstance(node, dict):
                reference = node.get('$ref')
                if reference is not None:
                    self.assertTrue(
                        reference.startswith('#/components/schemas/'),
                        f'{where} refers outside the document: {reference}')
                    self.assertIn(
                        reference.rsplit('/', 1)[-1], schemas,
                        f'{where} refers an unknown schema: {reference}')
                for key, child in node.items():
                    walk(child, f'{where}/{key}')
            elif isinstance(node, list):
                for index, child in enumerate(node):
                    walk(child, f'{where}[{index}]')

        walk(self.definition, 'definition')

    def test_the_refusal_of_the_definition_is_the_exception_report(self):
        self.assertEqual(
            ['code', 'description'],
            self.definition['components']['schemas']['exception']['required'])

    def test_the_declared_conformance_classes_are_the_tested_ones(self):
        declared = self.contract['conformance-classes']['allOf']
        self.assertEqual(
            {entry['contains']['const'] for entry in declared},
            set(CONFORMANCE),
            'the schema and the surface declare different classes')
        self.assertEqual(len(CONFORMANCE), len(set(CONFORMANCE)),
                         'a class is declared twice')
        for conform in CONFORMANCE:
            self.assertTrue(conform.startswith('http'), conform)
