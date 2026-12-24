"""The OWS Context export and import of the generic entries (#1284).

``MapContext.as_ows_context`` answers the entries of the generic model as the
features of an OWS Context GeoJSON document and ``MapContext.from_ows_context``
is its inverse. The document is the exchange format of OGC 14-055r2, so what
matters is what survives the round trip: the exact protocol tokens of every
offering and operation, the links, styles, contents and extensions as they
came in, independent WMS and WFS operations which are never folded into one
another, and a non-renderable but valid entry kept as an explicit degraded
entry instead of being dropped. Credentials never travel with the document:
headers are refused on import and the upstream URLs of a protected service
travel only with the service's own view grant. The importer never calls out
to the network.
"""
import copy
import json
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from accounts.utils import ensure_anonymous_viewer
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import RequestFactory, TestCase

from guardian.shortcuts import ObjectPermissionChecker, assign_perm

from registry.enums.mapcontext import OWSOfferingTypeEnum
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
from registry.models.mapcontext import (
    DEGRADED_ACCESS,
    MapContext,
    MapContextEntry,
    MapContextOffering,
    MapContextOperation,
)
from registry.models.metadata import Style
from registry.models.service import FeatureType, Layer

# rows of test_wms.json this suite binds
LAYER = '226e655b-b6cd-48a4-95e2-8bfe1c933790'  # node1.1, not queryable
QUERYABLE_LAYER = '16b93d90-6e2e-497a-b26d-cadbe60ab76e'  # node1
WMS2_LAYER = '05977f90-3bd9-4017-95e1-5252735d213f'  # node1 of WMS2
STYLE = 1
# rows of test_wfs.json this suite binds
FEATURE_TYPE = 'efba476a-d3ff-44f8-a0db-7f2c811f7247'  # wfs1-node1
WFS_URL = 'http://example.com/wfs?'

OWC_REQ = 'http://www.opengis.net/spec/owc-geojson/1.0/req'
CORE_PROFILE = f'{OWC_REQ}/core'
WMS_CODE = f'{OWC_REQ}/wms'
WFS_CODE = f'{OWC_REQ}/wfs'
EXTENSION_CODE = 'https://example.org/def/geospatial-json'

DERIVED = ('updated', 'authors', 'degraded')


def strip_derived(properties: dict) -> dict:
    """The properties of a document or feature without its derived members"""
    return {key: value for key, value in properties.items()
            if key not in DERIVED}


class EntryExportMixin:
    """The shared shape of an authored entry tree"""

    def add_entry(self, parent=None, **attrs):
        entry = MapContextEntry(map_context=self.map_context, **attrs)
        entry.insert_at(parent)
        return entry

    def add_offering(self, entry, token, **attrs):
        offering_type, _ = _known_type(token)
        return MapContextOffering.objects.create(
            entry=entry, offering_type=offering_type,
            offering_type_token=token, **attrs)

    def add_operation(self, offering, token, method='GET', **attrs):
        return MapContextOperation.objects.create(
            offering=offering, operation=_known_operation(token),
            operation_token=token, method=_known_method(method),
            method_token=method, **attrs)


def _known_type(token):
    known = {member.label: int(member) for member in OWSOfferingTypeEnum}
    return known.get(token, int(OWSOfferingTypeEnum.EXTENSION)), token


def _known_operation(token):
    known = {member.label: int(member) for member in OGCOperationEnum}
    return known.get(token)


def _known_method(method):
    known = {member.label.lower(): int(member) for member in HttpMethodEnum}
    return known.get(method.lower(), int(HttpMethodEnum.GET))


class MapContextEntryExportShapeTests(EntryExportMixin, TestCase):
    """What a feature answers: every protocol token, payload and member of
    the stored row travels back out verbatim, in document order (#1284)"""

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_wfs.json', 'test_mapcontext.json']

    def setUp(self):
        super().setUp()
        self.map_context = MapContext.objects.create(
            title='export shape', language='en', abstract='the shape')

    def test_the_named_profiles_and_an_extension_export_verbatim(self):
        """All eleven GeoJSON profile codes and an unknown extension code are
        answered with the exact identifier they were stored with; the context
        advertises core plus the sorted distinct offering codes (#1284)"""
        entry = self.add_entry(
            title='all profiles', resource_uri='https://example.org/all')
        codes = [member.label for member in OWSOfferingTypeEnum
                 if member != OWSOfferingTypeEnum.EXTENSION]
        codes.append(EXTENSION_CODE)
        for code in codes:
            offering = self.add_offering(entry, code, resource_uri=code)
            self.add_operation(offering, 'GetThing', method='POST',
                               href='https://example.org/op')
        document = self.map_context.as_ows_context()

        feature = document['features'][0]
        offerings = feature['properties']['offerings']
        self.assertEqual([offering['code'] for offering in offerings], codes)
        self.assertEqual(
            [offering['resource_uri'] for offering in offerings], codes)
        for offering in offerings:
            operation, = offering['operations']
            self.assertEqual(operation['code'], 'GetThing')
            self.assertEqual(operation['method'], 'POST')
            self.assertEqual(operation['href'], 'https://example.org/op')
            self.assertTrue(operation['active'])
        self.assertEqual(
            document['properties']['links']['profiles'],
            [CORE_PROFILE] + sorted(set(codes)))
        self.assertEqual(document['properties']['title'], 'export shape')
        self.assertEqual(document['properties']['subtitle'], 'the shape')
        self.assertEqual(document['properties']['lang'], 'en')

    def test_the_stored_href_is_never_routed_through_the_registry(self):
        """An external href travels as it was stored; no url derivation runs
        for it and no registered record is ever consulted (#1284)"""
        entry = self.add_entry(
            title='tiles', resource_uri='https://example.org/tiles')
        offering = self.add_offering(
            entry, EXTENSION_CODE, resource_uri='https://example.org/tiles')
        self.add_operation(offering, 'GetTile',
                           href='https://example.org/tiles/{z}/{x}/{y}')
        with patch('registry.models.mapcontext._derived_operation_href',
                   side_effect=AssertionError('derived an external href')):
            document = self.map_context.as_ows_context()
        operation = document['features'][0]['properties']['offerings'][0][
            'operations'][0]
        self.assertEqual(operation['href'],
                         'https://example.org/tiles/{z}/{x}/{y}')

    def test_links_styles_params_and_extensions_travel_verbatim(self):
        """The imported payloads answer exactly as they came in; a recognized
        member keeps precedence over the same key in the extension payload"""
        entry = self.add_entry(
            title='roads', description='the county roads',
            resource_uri='https://example.org/roads',
            layer_scale_min=500.5, layer_scale_max=250000.0,
            links_payload={'alternate': [{'href': 'https://example.org/html'}]},
            extension_payload={'x:tag': {'deep': [1, {'k': 'v'}]},
                               'title': 'must not answer'})
        offering = self.add_offering(
            entry, WFS_CODE,
            styles_payload=[{'name': 'topo', 'title': 'Topographic'}],
            extension_payload={'x:vendor': 'example'})
        self.add_operation(
            offering, 'GetFeature', type='application/geo+json',
            params={'count': 10}, active=False,
            content={'via': {'href': 'https://example.org/capabilities'}})
        feature = self.map_context.as_ows_context()['features'][0]

        properties = feature['properties']
        self.assertEqual(properties['title'], 'roads')
        self.assertEqual(properties['abstract'], 'the county roads')
        self.assertEqual(properties['minscaledenominator'], 500.5)
        self.assertEqual(properties['maxscaledenominator'], 250000.0)
        self.assertEqual(feature['resource'], 'https://example.org/roads')
        self.assertEqual(properties['links'],
                         {'alternate': [{'href': 'https://example.org/html'}]})
        self.assertEqual(properties['x:tag'], {'deep': [1, {'k': 'v'}]})
        offering_member = properties['offerings'][0]
        self.assertEqual(offering_member['code'], WFS_CODE)
        self.assertEqual(offering_member['styles'],
                         [{'name': 'topo', 'title': 'Topographic'}])
        self.assertEqual(offering_member['x:vendor'], 'example')
        operation, = offering_member['operations']
        self.assertEqual(operation['type'], 'application/geo+json')
        self.assertEqual(operation['params'], {'count': 10})
        self.assertFalse(operation['active'])
        self.assertEqual(operation['content'],
                         {'via': {'href': 'https://example.org/capabilities'}})

    def test_a_registered_style_answers_as_the_default_style(self):
        """Without an imported styles payload the bound style answers as the
        offering's single default style"""
        entry = self.add_entry(
            title='styled', layer=Layer.objects.get(pk=LAYER))
        offering = self.add_offering(
            entry, WMS_CODE, style=Style.objects.get(pk=STYLE))
        document = self.map_context.as_ows_context()
        offering_member = document['features'][0]['properties']['offerings'][0]
        self.assertEqual(offering_member['styles'], [{
            'name': 'style node 1', 'title': 'style node 1',
            'default': True}])

    def test_the_entry_id_is_stable_and_never_minted_on_export(self):
        """An imported identifier answers verbatim; an authored row answers a
        generated urn which no second export changes (#1284)"""
        imported = self.add_entry(
            title='imported', identifier='urn:example:roads:42')
        authored = self.add_entry(title='authored')
        first = self.map_context.as_ows_context()
        second = self.map_context.as_ows_context()
        ids = [feature['id'] for feature in first['features']]
        self.assertEqual(ids, ['urn:example:roads:42',
                               f'urn:mrmap:mapcontextentry:{authored.pk}'])
        self.assertEqual(ids, [feature['id'] for feature in second['features']])

    def test_the_hierarchy_of_entries_answers_with_indexed_folders(self):
        """The features answer in mptt preorder with the flat indexed folder
        paths the document format groups by"""
        group = self.add_entry(title='group')
        self.add_entry(title='first', parent=group)
        self.add_entry(title='second', parent=group)
        self.add_entry(title='root two')
        document = self.map_context.as_ows_context()
        self.assertEqual(
            [(feature['properties']['title'],
              feature['properties']['folder'])
             for feature in document['features']],
            [('group', '/0'), ('first', '/0/0'), ('second', '/0/1'),
             ('root two', '/1')])

    def test_an_unrenderable_but_valid_entry_is_kept_not_dropped(self):
        """An operation which can derive nothing simply answers no href; the
        entry and its offering stay in the document (#1284)"""
        entry = self.add_entry(title='no renderer',
                               resource_uri='https://example.org/none')
        offering = self.add_offering(entry, EXTENSION_CODE)
        self.add_operation(offering, 'GetMap')  # no href, no bound layer
        feature = self.map_context.as_ows_context()['features'][0]
        self.assertNotIn('degraded', feature['properties'])
        operation, = feature['properties']['offerings'][0]['operations']
        self.assertEqual(operation['code'], 'GetMap')
        self.assertNotIn('href', operation)


class MapContextEntryDerivedOperationTests(EntryExportMixin, TestCase):
    """The operation hrefs of registered records: WMS and WFS operations are
    independent, and the upstream URLs travel only with the service's own
    view grant (#1281, #1284)"""

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_wfs.json', 'test_mapcontext.json']

    def setUp(self):
        super().setUp()
        call_command('sync_role_definitions', verbosity=0)
        ensure_anonymous_viewer()
        self.member = get_user_model().objects.get(username='User1')
        self.map_context = MapContext.objects.create(title='derived')
        assign_perm('registry.view_mapcontext', self.member, self.map_context)
        self.request = RequestFactory().get('/')
        self.request.user = self.member

    def export(self):
        return self.map_context.as_ows_context(
            request=self.request,
            checker=ObjectPermissionChecker(self.member))

    def grant_services(self):
        """Share both embedded services with the exporting member"""
        assign_perm('registry.view_webmapservice', self.member,
                    Layer.objects.get(pk=LAYER).service)
        assign_perm('registry.view_webfeatureservice', self.member,
                    FeatureType.objects.get(pk=FEATURE_TYPE).service)

    def test_wms_and_wfs_operations_answer_independently(self):
        """One entry bound to a layer and a feature type answers its GetMap
        and GetFeatureInfo from the WMS and its GetFeature from the WFS --
        the WFS operation is never derived from the WMS and never folded
        into the WMS offering (#1284)"""
        self.grant_services()
        entry = self.add_entry(
            title='roads', layer=Layer.objects.get(pk=LAYER),
            feature_type=FeatureType.objects.get(pk=FEATURE_TYPE))
        wms = self.add_offering(
            entry, WMS_CODE, style=Style.objects.get(pk=STYLE))
        self.add_operation(wms, 'GetMap')
        self.add_operation(wms, 'GetFeatureInfo',
                           selection_layer=Layer.objects.get(pk=QUERYABLE_LAYER))
        wfs = self.add_offering(entry, WFS_CODE)
        self.add_operation(wfs, 'GetFeature')

        feature = self.export()['features'][0]
        offerings = feature['properties']['offerings']
        self.assertEqual([offering['code'] for offering in offerings],
                         [WMS_CODE, WFS_CODE])
        get_map, get_feature_info = offerings[0]['operations']
        get_feature, = offerings[1]['operations']

        self.assertEqual(get_map['code'], 'GetMap')
        self.assertTrue(get_map['href'].startswith('http://example.com/wms'))
        map_query = parse_qs(urlparse(get_map['href']).query)
        self.assertEqual(map_query['SERVICE'], ['WMS'])
        self.assertEqual(map_query['REQUEST'], ['GetMap'])
        self.assertEqual(map_query['LAYERS'],
                         [Layer.objects.get(pk=LAYER).identifier])
        self.assertEqual(map_query['STYLES'],
                         [Style.objects.get(pk=STYLE).name])
        self.assertEqual(map_query['FORMAT'], ['image/png'])

        self.assertEqual(get_feature_info['code'], 'GetFeatureInfo')
        info_query = parse_qs(urlparse(get_feature_info['href']).query)
        self.assertEqual(info_query['REQUEST'], ['GetFeatureInfo'])
        self.assertEqual(info_query['QUERY_LAYERS'],
                         [Layer.objects.get(pk=QUERYABLE_LAYER).identifier])
        # the info format answers with the first text mime type the service
        # offers for its GetFeatureInfo (test_wms.json: text/xml)
        self.assertEqual(info_query['INFO_FORMAT'], ['text/xml'])

        self.assertEqual(get_feature['code'], 'GetFeature')
        self.assertEqual(get_feature['href'], WFS_URL)
        self.assertNotIn('SERVICE=WMS', get_feature['href'])
        self.assertNotIn('/wms', get_feature['href'])

    def test_a_wfs_only_entry_never_coerces_to_wms(self):
        """An entry which binds only a feature type answers its WFS offering
        and its GetFeature url; nothing of a WMS travels with it (#1284)"""
        self.grant_services()
        entry = self.add_entry(
            title='parcels',
            feature_type=FeatureType.objects.get(pk=FEATURE_TYPE))
        offering = self.add_offering(entry, WFS_CODE)
        self.add_operation(offering, 'GetFeature')

        feature = self.export()['features'][0]
        offering_member, = feature['properties']['offerings']
        self.assertEqual(offering_member['code'], WFS_CODE)
        operation, = offering_member['operations']
        self.assertEqual(operation['code'], 'GetFeature')
        self.assertEqual(operation['href'], WFS_URL)
        document = json.dumps(self.export())
        self.assertNotIn('wms', document.lower())

    def test_a_member_without_the_service_grant_gets_a_degraded_entry(self):
        """The context grant alone carries no upstream URL: the entry of the
        protected service stays in its place as an explicit degraded entry,
        the external entry of the same document answers in full (#1284)"""
        protected = self.add_entry(
            title='protected', layer=Layer.objects.get(pk=LAYER))
        wms = self.add_offering(protected, WMS_CODE)
        self.add_operation(wms, 'GetMap')
        external = self.add_entry(title='external',
                                  resource_uri='https://example.org/open')
        external_offering = self.add_offering(
            external, EXTENSION_CODE, resource_uri='https://example.org/open')
        self.add_operation(external_offering, 'GetThing',
                           href='https://example.org/thing')

        features = {feature['properties']['title']: feature
                    for feature in self.export()['features']}
        degraded = features['protected']['properties']
        self.assertEqual(degraded['degraded'], DEGRADED_ACCESS)
        self.assertNotIn('offerings', degraded)
        # the entry is kept, not dropped: its place in the document stays
        self.assertEqual(degraded['title'], 'protected')
        self.assertEqual(degraded['folder'], '/0')
        # the external entry answers in full, whatever the other's binding is
        self.assertNotIn('degraded', features['external']['properties'])
        offering_member, = features['external']['properties']['offerings']
        self.assertEqual(offering_member['code'], EXTENSION_CODE)
        self.assertEqual(offering_member['operations'][0]['href'],
                         'https://example.org/thing')
        self.assertNotIn(b'example.com/wms',
                         json.dumps(features).encode())

    def test_a_protected_selection_layer_degrades_its_operation_offering(self):
        """The decision is asked over every record an offering reaches -- the
        selection layer of an operation included (#1284)"""
        self.grant_services()
        entry = self.add_entry(title='mixed',
                               layer=Layer.objects.get(pk=LAYER))
        wms = self.add_offering(entry, WMS_CODE)
        self.add_operation(wms, 'GetFeatureInfo',
                           selection_layer=Layer.objects.get(pk=WMS2_LAYER))
        # the entry's own service is granted, the selection layer's service is
        # not -- the bindings of the offering are withheld as a whole
        feature = self.export()['features'][0]
        self.assertEqual(feature['properties']['degraded'], DEGRADED_ACCESS)
        self.assertNotIn('offerings', feature['properties'])

    def test_a_service_without_the_operation_url_answers_no_href(self):
        """A record which cannot answer the operation breaks neither the
        export nor the entry: the operation stays, its href is absent (#1284)"""
        self.grant_services()
        entry = self.add_entry(
            title='no getfeature url',
            feature_type=FeatureType.objects.get(pk=FEATURE_TYPE))
        offering = self.add_offering(entry, WFS_CODE)
        self.add_operation(offering, 'GetPropertyValue')
        feature = self.export()['features'][0]
        operation, = feature['properties']['offerings'][0]['operations']
        self.assertEqual(operation['code'], 'GetPropertyValue')
        self.assertNotIn('href', operation)


class MapContextImportTests(TestCase):
    """The importer of an OWS Context document: every member of an accepted
    feature is persisted, a refused document is refused wholly, and nothing
    is ever fetched from the network (#1284)"""

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_wfs.json', 'test_mapcontext.json']

    def document(self, *features, **properties):
        return {
            'type': 'FeatureCollection',
            'properties': {'title': 'imported doc', 'lang': 'de',
                           'subtitle': 'a document', **properties},
            'features': list(features),
        }

    def test_a_full_document_imports_entries_offerings_and_operations(self):
        """The rows answer with the values of the document: the identity, the
        tree from the folder paths, the verbatim tokens, payloads and flags,
        and the recognized mapping beside them"""
        document = self.document(
            {'type': 'Feature', 'geometry': None,
             'id': 'urn:example:group',
             'properties': {'title': 'group', 'folder': '/root'}},
            {'type': 'Feature', 'geometry': None,
             'id': 'urn:example:roads',
             'resource': 'https://example.org/roads',
             'properties': {
                 'title': 'roads', 'abstract': 'the county roads',
                 'folder': '/root/roads',
                 'minscaledenominator': 500, 'maxscaledenominator': 100000,
                 'links': {'alternate': [{'href': 'https://example.org/html'}]},
                 'x:custom': {'deep': True},
                 'offerings': [
                     {'code': EXTENSION_CODE,
                      'resource_uri': 'https://example.org/roads',
                      'styles': [{'name': 'topo'}],
                      'x:vendor': {'a': 1},
                      'operations': [
                          {'code': 'GetTile', 'method': 'POST',
                           'href': 'https://example.org/tiles',
                           'type': 'application/json',
                           'params': {'a': '1'},
                           'content': {'via': {
                               'href': 'https://example.org/capabilities'}},
                           'active': False},
                          {'code': 'GetCapabilities', 'method': 'get'}]},
                     {'code': WFS_CODE,
                      'operations': [
                          {'code': 'GetFeature', 'method': 'Get'}]}]}},
            # a second feature claiming the folder nests inside the first
            {'type': 'Feature', 'geometry': None,
             'properties': {'title': 'in roads', 'folder': '/root/roads'}},
            # a feature naming no folder is a root of its own
            {'type': 'Feature', 'geometry': None,
             'properties': {'title': 'loose'}})

        map_context = MapContext.from_ows_context(document)
        self.assertEqual(map_context.title, 'imported doc')
        self.assertEqual(map_context.language, 'de')
        self.assertEqual(map_context.abstract, 'a document')

        group, roads_nested, loose = (
            MapContextEntry.objects.get(identifier='urn:example:group'),
            MapContextEntry.objects.get(title='in roads'),
            MapContextEntry.objects.get(title='loose'))
        roads = roads_nested.mptt_parent
        self.assertEqual(roads.identifier, 'urn:example:roads')
        self.assertIsNone(group.mptt_parent_id)
        self.assertEqual(roads.mptt_parent_id, group.pk)
        self.assertIsNone(loose.mptt_parent_id)
        # a feature without an id is minted a stable urn on import
        self.assertTrue(loose.identifier.startswith('urn:uuid:'))

        self.assertEqual(roads.title, 'roads')
        self.assertEqual(roads.description, 'the county roads')
        self.assertEqual(roads.resource_uri, 'https://example.org/roads')
        self.assertEqual(roads.layer_scale_min, 500)
        self.assertEqual(roads.layer_scale_max, 100000)
        self.assertEqual(
            roads.links_payload,
            {'alternate': [{'href': 'https://example.org/html'}]})
        self.assertEqual(roads.extension_payload, {'x:custom': {'deep': True}})

        extension, wfs = roads.offerings.all()
        self.assertEqual(extension.offering_type_token, EXTENSION_CODE)
        self.assertEqual(extension.offering_type,
                         int(OWSOfferingTypeEnum.EXTENSION))
        self.assertEqual(extension.resource_uri, 'https://example.org/roads')
        self.assertEqual(extension.styles_payload, [{'name': 'topo'}])
        self.assertEqual(extension.extension_payload, {'x:vendor': {'a': 1}})
        get_tile, get_capabilities = extension.operations.all()
        self.assertEqual(get_tile.operation_token, 'GetTile')
        self.assertIsNone(get_tile.operation)
        self.assertEqual(get_tile.method_token, 'POST')
        self.assertEqual(get_tile.method, int(HttpMethodEnum.POST))
        self.assertEqual(get_tile.href, 'https://example.org/tiles')
        self.assertEqual(get_tile.type, 'application/json')
        self.assertEqual(get_tile.params, {'a': '1'})
        self.assertEqual(get_tile.content,
                         {'via': {'href': 'https://example.org/capabilities'}})
        self.assertFalse(get_tile.active)
        self.assertEqual(get_tile.sort_order, 0)
        self.assertEqual(get_capabilities.operation,
                         int(OGCOperationEnum.GET_CAPABILITIES))
        self.assertEqual(get_capabilities.method, int(HttpMethodEnum.GET))

        self.assertEqual(wfs.offering_type, int(OWSOfferingTypeEnum.WFS))
        get_feature, = wfs.operations.all()
        self.assertEqual(get_feature.operation,
                         int(OGCOperationEnum.GET_FEATURE))
        self.assertEqual(get_feature.method_token, 'Get')
        self.assertEqual(get_feature.href, '')

    def test_inline_content_is_stored_and_answered_verbatim(self):
        """An operation whose document carries its payload inline instead of
        by reference is a member of the standard which travels like any
        other: the payload is stored untouched, survives save and reopen and
        is answered back exactly as it came in (#1284)"""
        inline = {'Execute': {
            'identifier': 'https://example.org/def/buffer',
            'DataInputs': {'Input': [
                {'Name': 'radius', 'Value': {'LiteralData': '500'}}]}}}
        referenced = {'via': {'href': 'https://example.org/cap',
                              'type': 'application/xml'}}
        document = self.document(
            {'type': 'Feature', 'geometry': None,
             'id': 'urn:example:buffer',
             'properties': {
                 'title': 'buffer',
                 'offerings': [{
                     'code': f'{OWC_REQ}/wps',
                     'operations': [
                         {'code': 'Execute', 'method': 'POST',
                          'href': 'https://example.org/wps',
                          'type': 'application/json',
                          'content': {'inline': inline}},
                         {'code': 'GetCapabilities', 'method': 'GET',
                          'content': referenced}]}]}})

        map_context = MapContext.from_ows_context(document)
        execute, get_capabilities = MapContextOperation.objects.filter(
            offering__entry__map_context=map_context)
        self.assertEqual(execute.operation_token, 'Execute')
        self.assertEqual(execute.content, {'inline': inline})
        self.assertEqual(get_capabilities.content, referenced)

        # the payload is a stored value of the row, not an echo of the import
        execute.save()
        execute.refresh_from_db()
        self.assertEqual(execute.content, {'inline': inline})

        operations = (map_context.as_ows_context()['features'][0]
                      ['properties']['offerings'][0]['operations'])
        self.assertEqual(operations[0]['content'], {'inline': inline})
        self.assertEqual(operations[1]['content'], referenced)

    def test_the_history_names_the_importing_author(self):
        author = get_user_model().objects.get(username='User1')
        map_context = MapContext.from_ows_context(
            self.document(), created_by=author)
        history = map_context.change_log.first()
        self.assertEqual(history.history_user, author)

    def _refused(self, document):
        contexts = MapContext.objects.count()
        entries = MapContextEntry.objects.count()
        with self.assertRaises(ValidationError):
            MapContext.from_ows_context(document)
        self.assertEqual(MapContext.objects.count(), contexts)
        self.assertEqual(MapContextEntry.objects.count(), entries)

    def test_a_refused_document_is_refused_wholly(self):
        """Every malformed member of a document refuses the whole document
        and persists nothing -- the accepted rows of its own features never
        stay behind (#1284)"""
        good = {'type': 'Feature', 'geometry': None,
                'properties': {'title': 'good'}}
        feature_cases = [
            ('the document is not an object', ['not', 'a', 'document']),
            ('the features are not a list', {'type': 'FeatureCollection'}),
            ('a feature is not an object', self.document('nope')),
            ('a feature carries no properties',
             self.document({'type': 'Feature', 'geometry': None})),
            ('a feature id is not textual',
             self.document({'type': 'Feature', 'geometry': None, 'id': 7,
                            'properties': {'title': 'a'}})),
            ('an id is carried twice',
             self.document(
                 {'type': 'Feature', 'geometry': None,
                  'id': 'urn:example:twice', 'properties': {'title': 'a'}},
                 {'type': 'Feature', 'geometry': None,
                  'id': 'urn:example:twice', 'properties': {'title': 'b'}})),
            ('the resource is not textual',
             self.document({'type': 'Feature', 'geometry': None,
                            'resource': 7, 'properties': {'title': 'a'}})),
            ('the links are not an object',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a', 'links': 'x'}})),
            ('a scale is not a number',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a',
                                           'minscaledenominator': '500'}})),
            ('a scale is negative',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a',
                                           'maxscaledenominator': -1}})),
            ('an offering is not an object',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a',
                                           'offerings': ['x']}})),
            ('an offering carries no code',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a',
                                           'offerings': [{'operations': []}]}})),
            ('the offering styles are not a list',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a', 'offerings': [
                                {'code': WFS_CODE, 'styles': {'name': 'x'}}]}})),
            ('the offering resource_uri is not textual',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a', 'offerings': [
                                {'code': WFS_CODE,
                                 'resource_uri': 7}]}})),
            ('an operation carries no code',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a', 'offerings': [
                                {'code': WFS_CODE, 'operations': [
                                    {'method': 'GET'}]}]}})),
            ('an operation carries no method',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a', 'offerings': [
                                {'code': WFS_CODE, 'operations': [
                                    {'code': 'GetFeature'}]}]}})),
            ('an operation carries headers',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a', 'offerings': [
                                {'code': WFS_CODE, 'operations': [
                                    {'code': 'GetFeature', 'method': 'GET',
                                     'headers': {
                                         'Authorization': 'Bearer x'}}]}]}})),
            ('an operation href is not textual',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a', 'offerings': [
                                {'code': WFS_CODE, 'operations': [
                                    {'code': 'GetFeature', 'method': 'GET',
                                     'href': 7}]}]}})),
            ('an operation content is not an object',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a', 'offerings': [
                                {'code': WFS_CODE, 'operations': [
                                    {'code': 'GetFeature', 'method': 'GET',
                                     'content': 'inline'}]}]}})),
            ('the via reference is not an object',
             self.document({'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a', 'offerings': [
                                {'code': WFS_CODE, 'operations': [
                                    {'code': 'GetFeature', 'method': 'GET',
                                     'content': {'via': 'x'}}]}]}})),
            # a refusal which only the last feature carries still persists
            # nothing of the features before it
            ('a late feature is malformed',
             self.document(good, good,
                           {'type': 'Feature', 'geometry': None,
                            'properties': {'title': 'a', 'offerings': [
                                {'code': WFS_CODE, 'operations': [
                                    {'code': 'GetFeature',
                                     'method': 'GET', 'headers': {}}]}]}})),
        ]
        for message, document in feature_cases:
            with self.subTest(message):
                self._refused(document)

    def test_the_importer_never_calls_out_to_the_network(self):
        """A document full of external IRIs is stored as the document names
        them; no socket is ever opened for it (#1284)"""
        document = self.document(
            {'type': 'Feature', 'geometry': None,
             'resource': 'https://unreachable.invalid/roads',
             'properties': {
                 'title': 'external',
                 'links': {'describedby': [{'href':
                                            'https://unreachable.invalid/cap'}]},
                 'offerings': [{
                     'code': EXTENSION_CODE,
                     'resource_uri': 'https://unreachable.invalid/roads',
                     'operations': [{
                         'code': 'GetFeature', 'method': 'GET',
                         'href': 'https://unreachable.invalid/wfs?',
                         'content': {'via': {
                             'href': 'https://unreachable.invalid/cap'}}}]}]}})
        with patch('socket.socket',
                   side_effect=AssertionError('the importer used the network')):
            map_context = MapContext.from_ows_context(document)
        entry = MapContextEntry.objects.get(map_context=map_context)
        self.assertEqual(entry.resource_uri,
                         'https://unreachable.invalid/roads')
        self.assertEqual(
            entry.offerings.get().operations.get().href,
            'https://unreachable.invalid/wfs?')


class MapContextRoundTripTests(EntryExportMixin, TestCase):
    """export -> import -> export: the document a viewer received is the
    document the same rows answer again (#1284)"""

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_wfs.json', 'test_mapcontext.json']

    def setUp(self):
        super().setUp()
        self.map_context = MapContext.objects.create(
            title='round trip', language='de', abstract='back again')

    def test_export_import_export_answers_the_same_features(self):
        group = self.add_entry(title='group')
        roads = self.add_entry(
            title='roads', description='county roads',
            resource_uri='https://example.org/roads',
            identifier='urn:example:roads:1', layer_scale_min=100.0,
            links_payload={'alternate': [{'href': 'https://example.org/h'}]},
            extension_payload={'x:tag': 'kept'}, parent=group)
        offering = self.add_offering(
            roads, WFS_CODE, resource_uri='https://example.org/roads',
            styles_payload=[{'name': 'topo'}],
            extension_payload={'x:vendor': 'example'})
        self.add_operation(offering, 'GetFeature',
                           href='https://example.org/wfs?',
                           type='application/geo+json', params={'a': '1'})
        self.add_operation(offering, 'GetTile', method='POST',
                           href='https://example.org/tiles/{z}', active=False)
        self.add_offering(roads, EXTENSION_CODE).operations.create(
            operation=None, operation_token='GetThing', method=None,
            method_token='CUSTOM', href='https://example.org/thing',
            active=True, sort_order=0)
        self.add_entry(title='open data',
                       resource_uri='https://example.org/open')

        exported = self.map_context.as_ows_context()
        reimported = MapContext.from_ows_context(exported)
        again = reimported.as_ows_context()

        self.assertEqual(strip_derived(again['properties']),
                         strip_derived(exported['properties']))
        self.assertEqual(
            [{k: v for k, v in feature.items() if k != 'properties'}
             for feature in again['features']],
            [{k: v for k, v in feature.items() if k != 'properties'}
             for feature in exported['features']])
        self.assertEqual(
            [strip_derived(feature['properties'])
             for feature in again['features']],
            [strip_derived(feature['properties'])
             for feature in exported['features']])

    def test_a_canonical_document_is_answered_back_byte_stable(self):
        """The declared canonical document survives import, save and export
        unchanged: member for member, the exporter answers the importer's
        input (#1284)"""
        canonical = {
            'type': 'FeatureCollection',
            'id': 'https://foreign.invalid/context/1',
            'properties': {
                'title': 'canonical',
                'lang': 'en',
                'subtitle': 'the canonical document',
                'links': {'profiles': [
                    CORE_PROFILE, WFS_CODE,
                    f'{OWC_REQ}/wmts', f'{OWC_REQ}/wps',
                    EXTENSION_CODE]},
            },
            'features': [
                {'type': 'Feature', 'geometry': None,
                 'id': 'urn:example:group',
                 'properties': {'title': 'group', 'folder': '/0'}},
                {'type': 'Feature', 'geometry': None,
                 'id': 'urn:example:roads',
                 'resource': 'https://example.org/roads',
                 'properties': {
                     'title': 'roads', 'abstract': 'county roads',
                     'folder': '/0/0',
                     'minscaledenominator': 100.0,
                     'maxscaledenominator': 250000.0,
                     'links': {'alternate': [
                         {'href': 'https://example.org/h'}]},
                     'x:tag': {'deep': [1, 2]},
                     'offerings': [
                         {'code': WFS_CODE,
                          'resource_uri': 'https://example.org/roads',
                          'operations': [
                              {'code': 'GetFeature', 'method': 'Get',
                               'href': 'https://example.org/wfs?',
                               'type': 'application/geo+json',
                               'active': True}],
                          'styles': [{'name': 'topo',
                                      'title': 'Topographic'}]},
                         {'code': EXTENSION_CODE,
                          'operations': [
                              {'code': 'GetThing', 'method': 'CUSTOM',
                               'href': 'https://example.org/thing',
                               'active': True,
                               'content': {'via': {
                                   'href': 'https://example.org/cap'}}}]}]}},
                {'type': 'Feature', 'geometry': None,
                 'id': 'urn:example:tiles',
                 'properties': {
                     'title': 'tiles', 'folder': '/1',
                     'offerings': [{
                         'code': f'{OWC_REQ}/wmts',
                         'operations': [
                             {'code': 'GetTile', 'method': 'GET',
                              'href': 'https://example.org/tiles/{z}',
                              'active': False}]}]}},
                # an operation which carries its payload inline instead of by
                # reference: valid exchange data the generic model keeps even
                # though no renderer executes it
                {'type': 'Feature', 'geometry': None,
                 'id': 'urn:example:buffer',
                 'properties': {
                     'title': 'buffer', 'folder': '/2',
                     'offerings': [{
                         'code': f'{OWC_REQ}/wps',
                         'operations': [{
                             'code': 'Execute', 'method': 'POST',
                             'href': 'https://example.org/wps',
                             'type': 'application/json',
                             'active': True,
                             'content': {'inline': {
                                 'identifier':
                                     'https://example.org/def/buffer',
                                 'DataInputs': {'Input': [{
                                     'Name': 'radius',
                                     'Value': {
                                         'LiteralData': '500'}}]}}}}]}]}}
            ],
        }
        map_context = MapContext.from_ows_context(copy.deepcopy(canonical))
        exported = map_context.as_ows_context()

        answered = copy.deepcopy(exported)
        answered.pop('id')  # the identity of this installation, not the doc's
        answered['properties'] = strip_derived(answered['properties'])
        for feature in answered['features']:
            feature['properties'] = strip_derived(feature['properties'])
        expected = copy.deepcopy(canonical)
        expected.pop('id')
        self.assertEqual(json.dumps(answered, sort_keys=True),
                         json.dumps(expected, sort_keys=True))


class OwsContextEntryQueryTests(EntryExportMixin, TestCase):
    """The export of the endpoint builds its entry features from the rows the
    view already loaded -- the prefetches of #1284 are complete"""

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_wfs.json', 'test_mapcontext.json']

    def setUp(self):
        super().setUp()
        self.map_context = MapContext.objects.create(title='prefetched')
        group = self.add_entry(title='group')
        roads = self.add_entry(
            title='roads', resource_uri='https://example.org/roads',
            links_payload={'alternate': [{'href': 'https://example.org/h'}]},
            extension_payload={'x:tag': 'kept'}, parent=group)
        offering = self.add_offering(
            roads, WFS_CODE, style=Style.objects.get(pk=STYLE),
            styles_payload=[{'name': 'topo'}])
        self.add_operation(offering, 'GetFeature',
                           href='https://example.org/wfs?')
        # a bound feature type whose GetFeature url the view prefetches
        bound = self.add_entry(
            title='bound',
            feature_type=FeatureType.objects.get(pk=FEATURE_TYPE),
            parent=group)
        bound_offering = self.add_offering(bound, WFS_CODE)
        self.add_operation(bound_offering, 'GetFeature')

    def test_the_prefetched_document_needs_no_further_query(self):
        """Entries, offerings, operations, styles, histories and the bound
        service's GetFeature url answer from the loaded rows; the per-service
        view decision is held still because its own answer is the subject of
        the permission tests, not of this query regression"""
        from registry.views_ows.mapcontext import OwsContextView

        context = OwsContextView().get_queryset().get(pk=self.map_context.pk)
        with patch('registry.models.mapcontext._entry_offering_viewable',
                   return_value=True):
            with self.assertNumQueries(0):
                document = context.as_ows_context(
                    request=RequestFactory().get('/'))
        features = {feature['properties']['title']: feature
                    for feature in document['features']}
        self.assertEqual(
            features['roads']['properties']['offerings'][0]['operations'][0]
            ['href'], 'https://example.org/wfs?')
        # the derived url of the bound feature type came from the prefetch
        self.assertEqual(
            features['bound']['properties']['offerings'][0]['operations'][0]
            ['href'], WFS_URL)
