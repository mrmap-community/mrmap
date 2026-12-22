"""The generic map context entries of #1283 keep what they were given.

An entry describes a resource of a map context without being bound to one
service: a registered ``Layer`` or ``FeatureType``, an external resource
named only by its ``resource_uri``, or a folder which only groups. Its
offerings carry the protocol bindings, their operations the exact protocol
tokens they were stored with. A value which changed shape on a save/reopen -
an unrecognized offering code folded away, an imported feature id minted
anew, a payload key dropped - would silently corrupt what an importer read
in and an exporter must answer unchanged, so these tests push the whole
shape of the model through the database and ask it back.
"""
import uuid

from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase

from mptt2.models import Tree

from registry.enums.mapcontext import OWSOfferingTypeEnum
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
from registry.models.mapcontext import (
    MapContext,
    MapContextEntry,
    MapContextOffering,
    MapContextOperation,
)
from registry.models.metadata import MetadataContact, Style
from registry.models.service import Layer, WebMapService

# rows of test_wms.json this suite binds
LAYER = '226e655b-b6cd-48a4-95e2-8bfe1c933790'
STYLE = 1

WFS_PROFILE = 'http://www.opengis.net/spec/owc-geojson/1.0/req/wfs'


class MapContextEntryRoundTripTests(TestCase):
    """Save/reopen of the full entry shape: external-only resources, several
    offerings per entry, imported identities and unrecognized payloads"""

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_mapcontext.json']

    def setUp(self):
        super().setUp()
        self.map_context = MapContext.objects.create(title='generic entries')

    def add_entry(self, parent=None, **attrs):
        """An entry inserted into the map context's tree"""
        entry = MapContextEntry(map_context=self.map_context, **attrs)
        entry.insert_at(parent)
        return entry

    def test_an_external_only_entry_survives_save_and_reopen(self):
        """A resource which is not registered anywhere lives as an entry
        without any service foreign key; its offerings and operations answer
        with the tokens, payloads and flags they were stored with, including
        the ``via`` reference of a by-reference content (#1283)"""
        entry = self.add_entry(
            title='roads of the county',
            resource_uri='https://example.org/geodata/roads',
            identifier='urn:example:feature:42',
            layer_scale_min=500.5,
            layer_scale_max=250000.0,
            extension_payload={'x:profile': {'deep': [1, 2, {'k': 'v'}]}})
        offering = MapContextOffering.objects.create(
            entry=entry,
            offering_type=int(OWSOfferingTypeEnum.EXTENSION),
            offering_type_token='https://example.org/def/geospatial-json',
            resource_uri='https://example.org/geodata/roads',
            styles_payload=[{'id': 'topo', 'title': 'Topographic'}],
            extension_payload={'x:style': 'plain'})
        MapContextOperation.objects.create(
            offering=offering,
            operation_token='GetTile',
            method_token='GET',
            href='https://example.org/tiles/{z}/{x}/{y}',
            type='application/json',
            params={'tilematrixset': 'WebMercatorQuad'},
            headers={'accept-language': 'de'},
            content={'via': {'href':
                             'https://example.org/collections/roads/tiles'}},
            active=False,
            sort_order=3)

        reopened = MapContextEntry.objects.get(pk=entry.pk)
        self.assertIsNone(reopened.layer_id)
        self.assertIsNone(reopened.feature_type_id)
        # provenance is an explicit attribute, never a gift of membership
        self.assertIsNone(reopened.dataset_metadata_id)
        self.assertEqual(reopened.resource_uri,
                         'https://example.org/geodata/roads')
        self.assertEqual(reopened.identifier, 'urn:example:feature:42')
        self.assertEqual(reopened.extension_payload,
                         {'x:profile': {'deep': [1, 2, {'k': 'v'}]}})
        self.assertEqual(reopened.layer_scale_min, 500.5)
        self.assertEqual(reopened.layer_scale_max, 250000.0)
        # the imported identity and the tree place answer unchanged
        self.assertEqual(reopened.map_context_id, self.map_context.pk)
        self.assertEqual(reopened.mptt_lft, 1)
        self.assertEqual(reopened.mptt_rgt, 2)
        # the entry is auditable from its first save on
        self.assertGreaterEqual(reopened.change_logs.count(), 1)
        self.assertEqual(
            reopened.change_logs.order_by('history_date', 'history_id')
            .first().history_type, '+')

        reopened_offering = reopened.offerings.get()
        self.assertEqual(reopened_offering.offering_type,
                         int(OWSOfferingTypeEnum.EXTENSION))
        self.assertEqual(reopened_offering.offering_type_token,
                         'https://example.org/def/geospatial-json')
        self.assertEqual(reopened_offering.styles_payload,
                         [{'id': 'topo', 'title': 'Topographic'}])
        self.assertEqual(reopened_offering.extension_payload,
                         {'x:style': 'plain'})

        operation = reopened_offering.operations.get()
        self.assertEqual(operation.operation, None)
        self.assertEqual(operation.operation_token, 'GetTile')
        self.assertEqual(operation.method, None)
        self.assertEqual(operation.method_token, 'GET')
        self.assertEqual(operation.href,
                         'https://example.org/tiles/{z}/{x}/{y}')
        self.assertEqual(operation.type, 'application/json')
        self.assertEqual(operation.params,
                         {'tilematrixset': 'WebMercatorQuad'})
        self.assertEqual(operation.headers, {'accept-language': 'de'})
        self.assertEqual(
            operation.content,
            {'via': {'href': 'https://example.org/collections/roads/tiles'}})
        self.assertFalse(operation.active)
        self.assertEqual(operation.sort_order, 3)

    def test_several_offerings_per_registered_entry_keep_their_tokens(self):
        """One resource, two protocols: the stable imported id of the
        registered record, the profile codes and the operation tokens of
        both offerings travel through the database unchanged"""
        entry = self.add_entry(title='inspire buildings', layer_id=LAYER)
        MapContextOffering.objects.create(
            entry=entry,
            offering_type=int(OWSOfferingTypeEnum.WMS),
            offering_type_token=OWSOfferingTypeEnum.WMS.label,
            style_id=STYLE)
        MapContextOperation.objects.create(
            offering=entry.offerings.first(),
            operation=int(OGCOperationEnum.GET_MAP),
            operation_token=OGCOperationEnum.GET_MAP.label,
            method=int(HttpMethodEnum.GET),
            method_token=HttpMethodEnum.GET.label)
        wfs = MapContextOffering.objects.create(
            entry=entry,
            offering_type=int(OWSOfferingTypeEnum.WFS),
            offering_type_token=WFS_PROFILE)
        MapContextOperation.objects.create(
            offering=wfs,
            operation=int(OGCOperationEnum.GET_FEATURE),
            operation_token=OGCOperationEnum.GET_FEATURE.label,
            method=int(HttpMethodEnum.POST),
            method_token=HttpMethodEnum.POST.label,
            params={'count': 1000})

        reopened = MapContextEntry.objects.select_related(
            'layer').prefetch_related('offerings__operations').get(pk=entry.pk)
        # a UUIDField reads back a UUID, not the string it was stored from
        self.assertEqual(reopened.layer_id, uuid.UUID(LAYER),
                         "the stable id of the imported record did not "
                         "survive save/reopen")
        self.assertIsNone(reopened.feature_type_id)
        self.assertEqual(reopened.offerings.count(), 2)
        wms, reopened_wfs = reopened.offerings.all()
        self.assertEqual(wms.offering_type_token, OWSOfferingTypeEnum.WMS.label)
        self.assertEqual(wms.style_id, STYLE)
        self.assertEqual(reopened_wfs.offering_type_token, WFS_PROFILE)
        self.assertEqual(reopened_wfs.style_id, None)
        self.assertEqual(
            [(op.operation_token, op.method_token, op.params)
             for op in wms.operations.all()],
            [('GetMap', 'Get', {})])
        self.assertEqual(
            [(op.operation_token, op.method_token, op.params)
             for op in reopened_wfs.operations.all()],
            [('GetFeature', 'Post', {'count': 1000})])

    def test_the_selection_layer_of_an_operation_is_bound_and_protected(self):
        """The record a ``GetFeatureInfo`` operation answers from is a
        registered record of its own: it survives save/reopen with its stable
        id, cannot be deleted while the operation names it, and nothing else
        about the operation row is lost on the way (#1283). The record is
        created for this test alone, so it is the operation's own binding -
        not a fixture reference - which refuses the deletion."""
        contact = MetadataContact.objects.create(name='selection contact')
        service = WebMapService.objects.create(
            title='selection wms', version=130, origin=1,
            service_url='https://example.org/wms/selection',
            metadata_contact=contact, service_contact=contact)
        queried = Layer.objects.create(
            service=service, title='queried', identifier='queried-layer',
            mptt_tree=Tree.objects.create(), mptt_lft=1, mptt_rgt=2,
            mptt_depth=0)
        entry = self.add_entry(title='selected', layer_id=LAYER)
        offering = MapContextOffering.objects.create(
            entry=entry,
            offering_type=int(OWSOfferingTypeEnum.WMS),
            offering_type_token=OWSOfferingTypeEnum.WMS.label)
        operation = MapContextOperation.objects.create(
            offering=offering,
            operation=int(OGCOperationEnum.GET_FEATURE_INFO),
            operation_token='GetFeatureInfo',
            method=int(HttpMethodEnum.GET),
            method_token='Get',
            selection_layer_id=queried.pk)

        reopened = MapContextOperation.objects.get(pk=operation.pk)
        self.assertEqual(reopened.selection_layer_id, queried.pk)
        self.assertEqual(reopened.operation_token, 'GetFeatureInfo')
        with self.assertRaises(ProtectedError):
            queried.delete()

    def test_a_folder_entry_needs_no_source(self):
        """A group of the hierarchy binds no record and names no resource -
        the legacy map contexts are full of these rows and the backfill must
        answer them without inventing a source"""
        parent = self.add_entry(title='folder')
        child = self.add_entry(parent=parent, title='subfolder')

        reopened = MapContextEntry.objects.get(pk=child.pk)
        self.assertIsNone(reopened.layer_id)
        self.assertIsNone(reopened.feature_type_id)
        self.assertEqual(reopened.resource_uri, '')
        self.assertEqual(reopened.identifier, '')
        self.assertEqual(reopened.extension_payload, {})
        self.assertEqual(reopened.folder_name, f'/{parent.id}/{child.id}')

    def test_a_credential_header_is_refused(self):
        """No header naming credentials or a proxy hop is persisted with an
        operation (#1281 must not leak secret material through the model),
        whatever the casing or padding of its name and whatever the write
        path: ``objects.create`` and ``save()`` refuse it as well as an
        explicit ``full_clean()``; a safe header passes unchanged"""
        def sealed_offering():
            return MapContextOffering.objects.create(
                entry=self.add_entry(title='sealed'),
                offering_type=int(OWSOfferingTypeEnum.EXTENSION),
                offering_type_token='extension')

        for name in ('Authorization', 'authorization', ' AuthorIzation ',
                     'Cookie', 'Proxy-Authorization', 'Set-Cookie',
                     'X-Api-Key', 'apikey', 'Proxy-Connection'):
            offering = sealed_offering()
            headers = {name: 'Bearer super-secret'}
            with self.subTest(header=name):
                with self.assertRaises(ValidationError):
                    MapContextOperation(
                        offering=offering,
                        operation_token='GetMap',
                        method_token='Get',
                        headers=headers).full_clean()
                with self.assertRaises(ValidationError):
                    MapContextOperation.objects.create(
                        offering=offering,
                        operation_token='GetMap',
                        method_token='Get',
                        headers=headers)
                operation = MapContextOperation(
                    offering=offering,
                    operation_token='GetMap',
                    method_token='Get')
                operation.headers = headers
                with self.assertRaises(ValidationError):
                    operation.save()
                # the invariant is enforced before the row reaches the
                # database, so no credential material is stored on the way
                self.assertFalse(
                    MapContextOperation.objects.filter(
                        offering=offering).exists())

        safe = MapContextOperation.objects.create(
            offering=MapContextOffering.objects.create(
                entry=self.add_entry(title='open'),
                offering_type=int(OWSOfferingTypeEnum.EXTENSION),
                offering_type_token='extension'),
            operation_token='GetMap',
            method_token='Get',
            headers={'Accept-Language': 'de'})
        safe.refresh_from_db()
        self.assertEqual(safe.headers, {'Accept-Language': 'de'})

    def test_a_known_code_demands_its_own_token(self):
        """The database itself refuses a row which claims a known profile
        code while carrying another token - a importer which mis-mapped the
        two is caught at the boundary, not at the export"""
        entry = self.add_entry(title='mis mapped')
        with self.assertRaises(DatabaseError), transaction.atomic():
            MapContextOffering.objects.create(
                entry=entry,
                offering_type=int(OWSOfferingTypeEnum.WMS),
                offering_type_token='not-a-profile-code')

    def test_the_bound_records_are_protected(self):
        """A registered record an entry describes, and a style an offering
        renders with, cannot be deleted under the map context which uses
        them"""
        entry = self.add_entry(title='protected', layer_id=LAYER)
        offering = MapContextOffering.objects.create(
            entry=entry,
            offering_type=int(OWSOfferingTypeEnum.WMS),
            offering_type_token=OWSOfferingTypeEnum.WMS.label,
            style_id=STYLE)

        with self.assertRaises(ProtectedError):
            Layer.objects.get(pk=LAYER).delete()
        with self.assertRaises(ProtectedError):
            Style.objects.get(pk=STYLE).delete()
        # the entry itself is owned by its context and goes with it
        self.map_context.delete()
        self.assertFalse(MapContextEntry.objects.filter(pk=entry.pk).exists())
        self.assertFalse(
            MapContextOffering.objects.filter(pk=offering.pk).exists())
