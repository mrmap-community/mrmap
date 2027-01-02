import json
import threading
import uuid
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from accounts.utils import ensure_anonymous_viewer
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.db.utils import OperationalError
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.utils import timezone
from extras.permissions import set_public
from guardian.shortcuts import assign_perm, remove_perm
from registry.models.mapcontext import (
    DEGRADED_ACCESS, MapContext, MapContextLayer, WMS_OFFERING_CODE)
from registry.models.metadata import Style
from registry.models.service import Layer
from registry.views_ows.mapcontext import OwsContextView
from rest_framework.test import APIClient

JSONAPI = 'application/vnd.api+json'

# a test thread which does not finish within this many seconds is a broken test
# and not a lock which is still held (the neighbour's rule)
TIMEOUT = 15

# the SQLSTATE of ``lock_not_available``: what a read asked for a row another
# transaction is still holding is refused with, once ``lock_timeout`` is over
LOCK_NOT_AVAILABLE = '55P03'


class OwsContextExportTests(TestCase):
    """The OWS Context export of one map context and who may read it (#1281).

    The document is the content of the map context: the layer titles, styles
    and extents, the operation ``href``s of the rendering and selection
    services and the authors of the history. The endpoint therefore answers the
    map context's own read decision - ``registry.view_mapcontext`` over the row
    through ``extras.permissions.allowed``, the same answer the JSON:API detail
    route gives - and refuses everybody else like an absent row. Before this
    issue the export answered every caller, anonymous ones included.

    The tests ask the endpoint as a caller does: the happy path below is
    answered for ``User1``, whose group holds the view grant of map context 1
    from ``setUp``, and the refusals name the actor which does not hold it.
    Within an answered document the operation ``href``s of an entry are asked
    over per entry with the bound service's own view grant (#1281): without it
    the entry is kept as an explicit degraded entry answering no upstream URL.
    """
    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_mapcontext.json']

    def setUp(self):
        super().setUp()
        # the rows of #739 which the fixture load flushes away: the anonymous
        # request of the public axis needs its guardian user row (tests/AGENTS.md)
        call_command('sync_role_definitions', verbosity=0)
        ensure_anonymous_viewer()
        self.member = get_user_model().objects.get(username='User1')
        self.outsider = get_user_model().objects.get(username='User2')
        # the map context is shared the way the platform shares it: a grant of
        # the group the actor is a member of (Group1 of test_users.json)
        assign_perm('registry.view_mapcontext',
                    self.member.groups.get(name='Group1'),
                    MapContext.objects.get(pk=1))
        self.client.force_login(self.member)

    def export(self, pk=1):
        return self.export_response(pk).json()

    def export_response(self, pk=1):
        response = self.client.get(f'/mrmap-proxy/ows/{pk}')
        self.assertEqual(response.status_code, 200)
        return response

    def grant_service_view(self, *layers):
        """Share the services behind ``layers`` with the exporting member.

        A map context grant says nothing about the services its entries
        embed; the platform shares a service by granting its view permission
        to a group the caller belongs to (#1281), which is what the export
        asks per entry.
        """
        group = self.member.groups.get(name='Group1')
        for layer in layers:
            service = layer.service
            assign_perm(f'{service._meta.app_label}.view_{service._meta.model_name}',
                        group, service)

    def refuse(self, pk=1):
        """Ask the export and expect the answer of a row which is not there."""
        response = self.client.get(f'/mrmap-proxy/ows/{pk}')
        self.assertEqual(response.status_code, 404)
        # the refusal of map context 1 -- whose granted export does answer both
        # of these markers (see test_metadata_and_hierarchy) -- carries nothing
        # of the document it refuses
        for content in (b'MapContext1', b'/api/registry/mapcontextlayers/'):
            self.assertNotIn(content, response.content)

    def test_anonymous_is_answered_like_an_absent_map_context(self):
        self.client.logout()
        self.refuse()

    def test_a_user_without_the_view_grant_is_answered_like_an_absent_one(self):
        # User2 is in Group2 and in Default-Permissions, which holds no view
        # permission at all: neither axis of the facade answers for it
        self.client.force_login(self.outsider)
        self.refuse()

    def test_the_grant_is_asked_per_map_context(self):
        """The granted row is exported, its sibling stays out of reach."""
        document = self.export()
        self.assertEqual(document['properties']['subtitle'], 'MapContext1')
        self.refuse(pk=2)

    def test_the_public_grant_answers_the_anonymous(self):
        set_public(MapContext.objects.get(pk=1), True)
        self.client.logout()
        document = self.export()
        self.assertEqual(document['properties']['subtitle'], 'MapContext1')

    def test_a_superuser_is_answered_without_holding_a_grant(self):
        admin = get_user_model().objects.create_superuser(
            username='mapcontext-export-admin', password='test')
        self.client.force_login(admin)
        document = self.export(pk=2)
        self.assertTrue(document['features'])

    def test_a_member_without_the_service_grant_gets_a_degraded_entry(self):
        """The context grant alone does not carry the upstream URLs (#1281).

        The operation ``href``s name the upstream service's own URLs with the
        layer identifier in the query; the holder of ``view_mapcontext`` who
        does not hold ``view_webmapservice`` over the bound service is answered
        an explicit degraded entry: the hierarchy stays, no URL travels.
        """
        response = self.export_response()
        entry = response.json()['features'][0]
        self.assertEqual(entry['properties']['degraded'], DEGRADED_ACCESS)
        self.assertNotIn('offerings', entry['properties'])
        # the entry is kept, not dropped: title, folder and the place in the
        # hierarchy stay with the caller
        self.assertEqual(entry['properties']['title'], 'mc1_node1')
        self.assertEqual(entry['properties']['folder'], '/0')
        # no upstream URL of the bound service travels with the degraded entry
        self.assertNotIn(b'example.com/wms', response.content)
        self.assertNotIn(b'SERVICE=WMS', response.content)

    def test_the_service_grant_carries_the_operation_hrefs(self):
        """The entry is answered in full to the holder of both grants."""
        self.grant_service_view(MapContextLayer.objects.get(pk=1).rendering_layer)
        response = self.export_response()
        entry = response.json()['features'][0]
        self.assertNotIn('degraded', entry['properties'])
        offerings = entry['properties']['offerings']
        self.assertEqual([offering['code'] for offering in offerings],
                         [WMS_OFFERING_CODE])
        operations = offerings[0]['operations']
        self.assertEqual([operation['code'] for operation in operations],
                         ['GetMap'])
        self.assertIn('example.com/wms', operations[0]['href'])
        self.assertIn(b'example.com/wms', response.content)

    def test_revoking_the_view_grant_answers_like_an_absent_row(self):
        """A grant taken back stops answering immediately (#1281)."""
        self.export()
        remove_perm('registry.view_mapcontext',
                    self.member.groups.get(name='Group1'),
                    MapContext.objects.get(pk=1))
        self.refuse()

    def test_revoking_the_publicity_answers_like_an_absent_row(self):
        """The public grant taken back stops answering the anonymous too."""
        map_context = MapContext.objects.get(pk=1)
        set_public(map_context, True)
        self.client.logout()
        self.export()
        set_public(map_context, False)
        self.refuse()

    def test_metadata_and_hierarchy(self):
        document = self.export()
        self.assertEqual(
            document['id'],
            f'http://testserver/mrmap-proxy/ows/{MapContext.objects.get(pk=1).identifier}')
        self.assertEqual(document['properties']['lang'], 'en')
        self.assertEqual(document['properties']['subtitle'], 'MapContext1')
        user = get_user_model().objects.get(username='mrmap')
        self.assertEqual(document['properties']['authors'][0]['name'], user.get_full_name() or user.get_username())
        self.assertTrue(document['properties']['updated'])
        self.assertNotIn('language', document['properties'])
        self.assertEqual([feature['properties']['folder'] for feature in document['features']],
                         ['/0', '/0/0', '/0/0/0', '/0/0/1', '/0/1'])
        for feature in document['features']:
            self.assertTrue(feature['properties']['updated'])
            self.assertIsNone(feature['geometry'])
            self.assertNotIn('offerings', feature)
        # an entry is answered with its persisted identity verbatim (#1282)
        self.assertEqual([feature['id'] for feature in document['features']],
                         list(MapContextLayer.objects.filter(map_context_id=1)
                              .order_by('mptt_tree_id', 'mptt_lft')
                              .values_list('iri', flat=True)))
        layer = MapContextLayer.objects.get(pk=3)
        self.assertEqual(layer.folder_name, '/1/2/3')

    def test_style_scales_and_independent_operation_activation(self):
        layer = MapContextLayer.objects.get(pk=1)
        style = Style.objects.create(layer=layer.rendering_layer, name='configured', title='Configured style')
        selection_layer = Layer.objects.filter(is_queryable=True).exclude(pk=layer.rendering_layer_id).first()
        self.assertIsNotNone(selection_layer)
        # the operation hrefs travel with the holder of the services' own view
        # grants, not with the context grant alone (#1281)
        self.grant_service_view(layer.rendering_layer, selection_layer)
        # QuerySet update deliberately bypasses unrelated model scale validation.
        MapContextLayer.objects.filter(pk=1).update(
            layer_style=style, layer_scale_min=0, layer_scale_max=50000,
            selection_layer=selection_layer, rendering_active=False,
            selection_active=True)
        resource = self.export()['features'][0]
        properties = resource['properties']
        self.assertEqual(properties['minscaledenominator'], 0)
        self.assertEqual(properties['maxscaledenominator'], 50000)
        self.assertEqual(len(properties['offerings']), 1)
        offering = properties['offerings'][0]
        self.assertEqual(offering['code'], WMS_OFFERING_CODE)
        self.assertEqual(offering['styles'], [{'name': style.name, 'title': style.title, 'default': True}])
        rendering, selection = offering['operations']
        self.assertEqual(rendering['code'], 'GetMap')
        self.assertFalse(rendering['active'])
        self.assertEqual(parse_qs(urlparse(rendering['href']).query)['STYLES'], [style.name])
        self.assertEqual(selection['code'], 'GetFeatureInfo')
        self.assertTrue(selection['active'])
        self.assertEqual(parse_qs(urlparse(selection['href']).query)['QUERY_LAYERS'], [selection_layer.identifier])
        self.assertEqual(parse_qs(urlparse(selection['href']).query)['INFO_FORMAT'], [selection['type']])

    def test_latest_history_is_per_object_with_and_without_prefetch(self):
        context = MapContext.objects.get(pk=1)
        context.title = 'changed context'
        context._history_user = get_user_model().objects.get(username='mrmap')
        context.save()
        latest = context.change_log.first().history_date
        self.assertEqual(context.updated, latest)
        self.assertEqual(self.export()['properties']['updated'], latest.isoformat())
        layer = MapContextLayer.objects.get(pk=2)
        layer.title = 'changed child'
        layer.save()
        latest_layer = layer.change_log.first().history_date
        self.assertEqual(layer.updated, latest_layer)
        document = self.export()
        self.assertEqual(document['features'][1]['properties']['updated'], latest_layer.isoformat())
        self.assertTrue(document['features'][0]['properties']['updated'].startswith('2022-'))

    def test_missing_history_uses_export_time_without_inventing_author(self):
        MapContext.change_log.filter(id=1).delete()
        now = timezone.now()
        with patch('registry.models.mapcontext.timezone.now', return_value=now):
            properties = self.export()['properties']
        self.assertEqual(properties['updated'], now.isoformat())
        self.assertNotIn('authors', properties)

    def test_model_export_without_request_uses_absolute_urns(self):
        map_context = MapContext.objects.get(pk=1)
        document = map_context.as_ows_context()
        self.assertEqual(document['id'], f'urn:uuid:{map_context.identifier}')
        self.assertEqual(document['features'][0]['id'],
                         MapContextLayer.objects.get(pk=1).iri)

    def test_prefetched_export_does_not_query_ancestors_at_any_depth(self):
        parent = MapContextLayer.objects.get(pk=3)
        for depth in range(6):
            child = MapContextLayer(map_context_id=1, title=f'deep group {depth}')
            child.insert_at(parent)
            parent = child
        context = OwsContextView().get_queryset().get(pk=1)
        # Exporting the prefetched flat tree needs no recursive ancestor queries,
        # including groups beyond the endpoint's former four-level preload. The
        # per-entry service decision is asked per entry of the same walk, so it
        # is held still here like the offering builders: its own answer is the
        # subject of the degraded-entry tests, not this query-count regression.
        with patch.object(MapContextLayer, 'rendering_offering', return_value=None), \
                patch.object(MapContextLayer, 'selection_offering', return_value=None), \
                patch.object(MapContextLayer, '_ows_layer_viewable', return_value=True):
            with self.assertNumQueries(0):
                document = context.as_ows_context(request=RequestFactory().get('/'))
        deepest = next(feature for feature in document['features'] if feature['properties']['title'] == 'deep group 5')
        self.assertEqual(deepest['properties']['folder'], '/0/0/0' + '/0' * 6)


class MapContextIdentityTests(TestCase):
    """The stable identity of a map context and of its entries (#1282).

    The export ``id`` of a context is the absolute latest URI built from its
    ``identifier``, an immutable uuid4: the JSON:API primary key is a transport
    detail which never travels in the document. The ``id`` of an entry is the
    ``iri`` persisted on the row, answered verbatim: never replaced by the
    row's key, the bound service's URL or a freshly generated uuid when the
    entry is renamed, rebound to another layer or exported again. An authored
    entry gets a compliant urn on its first save, an imported identity is kept
    as it came in; a missing identity is generated once, a relative or a
    duplicate one is refused with a validation error which names the field.
    """
    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_mapcontext.json']

    def setUp(self):
        super().setUp()
        call_command('sync_role_definitions', verbosity=0)
        ensure_anonymous_viewer()
        self.member = get_user_model().objects.get(username='User1')
        assign_perm('registry.view_mapcontext',
                    self.member.groups.get(name='Group1'),
                    MapContext.objects.get(pk=1))
        self.client.force_login(self.member)

    def export(self, path='/mrmap-proxy/ows/1'):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_the_context_identifier_is_generated_and_immutable(self):
        """The identity comes with the row and outlives every edit of it."""
        map_context = MapContext.objects.create(title='authored context')
        identifier = map_context.identifier
        self.assertTrue(identifier)
        map_context.title = 'renamed context'
        map_context.save()
        map_context.refresh_from_db()
        self.assertEqual(map_context.identifier, identifier)
        # the document names the uuid, never the transport key of the row
        self.assertEqual(map_context.as_ows_context()['id'],
                         f'urn:uuid:{identifier}')
        self.assertNotEqual(map_context.as_ows_context()['id'],
                            f'urn:uuid:{map_context.pk}')

    def test_the_export_advertises_a_stable_absolute_latest_uri(self):
        """The advertised URI resolves the document it names, on every route."""
        document = self.export()
        identifier = MapContext.objects.get(pk=1).identifier
        self.assertEqual(
            document['id'],
            f'http://testserver/mrmap-proxy/ows/{identifier}')
        # the URI the document advertises answers the very document back
        advertised = self.client.get(document['id'])
        self.assertEqual(advertised.status_code, 200)
        self.assertEqual(advertised.json()['id'], document['id'])
        # renaming asks a new title of the row but not a new identity
        map_context = MapContext.objects.get(pk=1)
        map_context.title = 'renamed context'
        map_context._history_user = self.member
        map_context.save()
        self.assertEqual(self.export()['id'], document['id'])
        self.assertEqual(self.export(f'/mrmap-proxy/ows/{identifier}')['id'],
                         document['id'])

    def test_the_identifier_route_refuses_without_the_view_grant(self):
        """The identity route answers no document to a stranger (#1281)."""
        identifier = MapContext.objects.get(pk=1).identifier
        self.client.force_login(get_user_model().objects.get(username='User2'))
        response = self.client.get(f'/mrmap-proxy/ows/{identifier}')
        self.assertEqual(response.status_code, 404)
        for content in (b'MapContext1', b'/api/registry/mapcontextlayers/'):
            self.assertNotIn(content, response.content)

    def test_the_api_answers_the_identifier_uri_for_the_export(self):
        """``ogc_mapcontext_url`` names the identifier route, not the key."""
        api = APIClient()
        api.force_authenticate(get_user_model().objects.create_superuser(
            username='mapcontext-identity', password='test'))
        api.credentials(HTTP_ACCEPT=JSONAPI)
        response = api.get('/api/registry/mapcontexts/1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()['data']['attributes']['ogcMapcontextUrl'],
            f'/mrmap-proxy/ows/{MapContext.objects.get(pk=1).identifier}')

    def test_the_entry_identity_survives_renaming_and_rebinding(self):
        """Neither a rename nor another bound layer touches the entry's id."""
        entry_id = self.export()['features'][0]['id']
        self.assertEqual(entry_id, MapContextLayer.objects.get(pk=1).iri)
        other_layer = Layer.objects.exclude(
            pk=MapContextLayer.objects.get(pk=1).rendering_layer_id).first()
        self.assertIsNotNone(other_layer)
        layer = MapContextLayer.objects.get(pk=1)
        layer.title = 'renamed entry'
        # the configuration follows the new layer; only the identity stays
        layer.layer_style = None
        layer.layer_scale_min = None
        layer.layer_scale_max = None
        layer.rendering_layer = other_layer
        layer.save()
        rebound = MapContextLayer.objects.get(pk=1)
        self.assertEqual(rebound.rendering_layer_id, other_layer.pk)
        self.assertEqual(rebound.iri, entry_id)
        answered = self.export()['features'][0]['id']
        self.assertEqual(answered, entry_id)
        # no piece of the new binding travelled into the identity
        self.assertNotIn(str(other_layer.pk), answered)
        self.assertNotIn('example.com', answered)

    def test_an_external_entry_keeps_its_imported_identity(self):
        """An entry without any registered layer is answered as it came in."""
        external = MapContextLayer(
            map_context_id=1, title='external entry',
            iri='https://example.org/context/external-1')
        external.insert_at(MapContextLayer.objects.get(pk=1))
        document = self.export()
        entry = next(feature for feature in document['features']
                     if feature['properties']['title'] == 'external entry')
        self.assertEqual(entry['id'], 'https://example.org/context/external-1')
        self.assertNotIn(str(external.pk), entry['id'])
        # the registered entries of the same document keep their own identity
        self.assertEqual(document['features'][0]['id'],
                         MapContextLayer.objects.get(pk=1).iri)

    def test_a_missing_identity_is_generated_once_on_save(self):
        """An authored entry gets its urn with the first save and keeps it."""
        authored = MapContextLayer(map_context_id=1, title='authored entry')
        self.assertIsNone(authored.iri)
        authored.insert_at(MapContextLayer.objects.get(pk=1))
        generated = authored.iri
        self.assertTrue(generated.startswith('urn:uuid:'))
        uuid.UUID(generated.removeprefix('urn:uuid:'))
        authored.title = 'renamed authored entry'
        authored.save()
        authored.refresh_from_db()
        self.assertEqual(authored.iri, generated)
        entry = next(feature for feature in self.export()['features']
                     if feature['properties']['title'] == 'renamed authored entry')
        self.assertEqual(entry['id'], generated)

    def test_a_relative_identity_is_refused(self):
        """The validation which cannot repair an identity names the field."""
        entry = MapContextLayer(map_context_id=1, title='relative entry')
        entry.iri = '/relative/entry'
        with self.assertRaises(ValidationError) as captured:
            entry.save()
        self.assertIn('iri', captured.exception.message_dict)

    def test_a_duplicate_identity_is_refused(self):
        """Two entries never answer alike: distinct identities stay distinct."""
        taken = MapContextLayer.objects.get(pk=2).iri
        entry = MapContextLayer(map_context_id=1, title='duplicate entry')
        entry.iri = taken
        with self.assertRaises(ValidationError) as captured:
            entry.save()
        self.assertIn('iri', captured.exception.message_dict)


class MapContextLayerApiMixin:
    """An authorised API client and the payloads of the position endpoints.

    The fixtures put map context 2 and its layers 6 to 11 in tree 2. Layer 8,
    which the payloads below insert into, has the two children 9 and 10.
    """

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_mapcontext.json']

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username='mapcontext-position', password='test')
        get_user_model().objects.get_or_create(username='AnonymousUser')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        # without an explicit accept the browsable api renderer is used
        self.client.credentials(HTTP_ACCEPT=JSONAPI)

    def add_layer(self, title, parent=8, position=None):
        """POST a new layer of map context 2 below the given parent."""
        attributes = {'title': title}
        if position is not None:
            attributes['position'] = position
        return self.client.post(
            '/api/registry/mapcontextlayers',
            {'data': {
                'type': 'MapContextLayer',
                'attributes': attributes,
                'relationships': {
                    'mptt_parent': {
                        'data': {'type': 'MapContextLayer', 'id': str(parent)}},
                    'mapContext': {
                        'data': {'type': 'MapContext', 'id': '2'}}}}},
            format='vnd.api+json')

    def move_layer(self, pk, parent, position, title=None):
        """PATCH an existing layer to a position below the given parent."""
        attributes = {'position': position}
        if title is not None:
            attributes['title'] = title
        return self.client.patch(
            f'/api/registry/mapcontextlayers/{pk}',
            {'data': {
                'type': 'MapContextLayer',
                'id': str(pk),
                'attributes': attributes,
                'relationships': {
                    'mptt_parent': {
                        'data': {'type': 'MapContextLayer', 'id': str(parent)}}}}},
            format='vnd.api+json')

    @staticmethod
    def children(parent):
        """the pks of the direct children of a layer, in tree order"""
        return list(MapContextLayer.objects.filter(mptt_parent_id=parent)
                    .order_by('mptt_lft').values_list('pk', flat=True))


class MapContextLayerPositionTests(MapContextLayerApiMixin, TestCase):
    """The ``position`` attribute of the map context layer endpoints (#1476).

    A POST which carried a position inserted the node and then answered nothing,
    because the position branch of ``MapContextLayerSerializer.create()`` had no
    return: ``serializer.instance`` stayed None and the request ended in a 500.
    The acceptance scenario of the same name covers the endpoint; what is
    measured here is the row the node ended up in, for every branch of the
    position the serializer distinguishes.
    """

    def test_create_at_the_first_position_prepends_the_new_layer(self):
        response = self.add_layer('mc2_position_first', position=0)

        self.assertEqual(response.status_code, 201)
        created = MapContextLayer.objects.get(title='mc2_position_first')
        self.assertEqual(self.children(8), [created.pk, 9, 10])

    def test_create_at_a_position_inserts_the_node_between_the_children(self):
        response = self.add_layer('mc2_position_middle', position=1)

        self.assertEqual(response.status_code, 201)
        created = MapContextLayer.objects.get(title='mc2_position_middle')
        self.assertEqual(self.children(8), [9, created.pk, 10])

        # the answer names the inserted node, which is exactly what the missing
        # return of the position branch took away
        body = json.loads(response.content)
        self.assertEqual(body['data']['id'], str(created.pk))
        self.assertEqual(body['data']['attributes']['mpttLft'], created.mptt_lft)
        self.assertEqual(body['data']['attributes']['mpttTreeId'], 2)

    def test_create_at_the_child_count_appends_the_new_layer(self):
        response = self.add_layer('mc2_position_last', position=2)

        self.assertEqual(response.status_code, 201)
        created = MapContextLayer.objects.get(title='mc2_position_last')
        self.assertEqual(self.children(8), [9, 10, created.pk])

    def test_create_without_position_appends_the_new_layer(self):
        response = self.add_layer('mc2_without_position')

        self.assertEqual(response.status_code, 201)
        created = MapContextLayer.objects.get(title='mc2_without_position')
        self.assertEqual(self.children(8), [9, 10, created.pk])


class MapContextLayerReorderTests(MapContextLayerApiMixin, TransactionTestCase):
    """A reorder of the map context layer tree is one unit of work (#1476).

    mptt2 commits its own tree update the moment ``insert_at``/``move_to``
    return, so the siblings the serializer counted for a position belonged to a
    transaction which was already over: a parallel reorder which counted them in
    that window claimed an index the first one had not committed yet, and a save
    refused after the tree update left the node moved while its attributes stayed
    unchanged. Both are answered by wrapping the reorder in a transaction.

    A reorder is only observable with real commits, hence a TransactionTestCase.
    """

    def claim_children(self, parent):
        """Read the children of a layer the way a reorder does: under a lock.

        Answers ``'blocked'`` instead of the pks when a running reorder still
        holds the rows. The lock timeout keeps this read from waiting forever,
        and only the 55P03 lock-not-available refusal counts: any other
        OperationalError is raised, so the test cannot mistake a broken read for
        a held lock.
        """
        try:
            with transaction.atomic():
                connection.cursor().execute("SET LOCAL lock_timeout = '200 ms'")
                return list(MapContextLayer.objects.select_for_update()
                            .filter(mptt_parent_id=parent)
                            .order_by('mptt_lft')
                            .values_list('pk', flat=True))
        except OperationalError as error:
            if getattr(error.__cause__, 'sqlstate', None) != LOCK_NOT_AVAILABLE:
                raise
            return 'blocked'

    def test_a_move_holds_its_rows_until_the_reorder_is_over(self):
        """A second reorder may not read the siblings a running one counted.

        The read of the parallel reorder is asked from inside the running one,
        right after mptt2 shifted the rows: while that reorder is still saving
        the rest of its PATCH, its rows must stay locked.
        """
        seen = []
        original_move_to = MapContextLayer.move_to

        def probe_from_another_session():
            try:
                seen.append(self.claim_children(1))
            finally:
                connections.close_all()

        def move_and_probe(instance, *args, **kwargs):
            moved = original_move_to(instance, *args, **kwargs)
            reader = threading.Thread(target=probe_from_another_session, daemon=True)
            reader.start()
            reader.join(TIMEOUT)
            return moved

        with patch.object(MapContextLayer, 'move_to', move_and_probe):
            response = self.move_layer(2, parent=1, position=2)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            seen, ['blocked'],
            'a parallel reorder could read and lock the tree of the reorder '
            'which was still saving its patch')

        # the very same read once the reorder is over does get the rows, so what
        # is asserted above is the window and not a permanently blocked reader
        self.assertEqual(self.claim_children(1), [5, 2])

    def test_a_refused_save_after_the_move_leaves_the_tree_untouched(self):
        """A PATCH whose own save is refused may not leave the node moved.

        A title longer than the model allows is refused by the model itself,
        which checks it in ``save()`` - after the tree update of the same
        request. Without the transaction of the reorder the node stayed in its
        new place while its attributes were never written.
        """
        self.assertEqual(self.children(1), [2, 5])

        with self.assertRaises(ValidationError):
            self.move_layer(2, parent=1, position=2, title='x' * 1001)

        self.assertEqual(self.children(1), [2, 5],
                         'the refused reorder left the node in the tree')
        layer = MapContextLayer.objects.get(pk=2)
        self.assertEqual(layer.mptt_lft, 2)
        self.assertEqual(layer.mptt_parent_id, 1)
