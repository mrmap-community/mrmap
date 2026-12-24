"""What the backfill of #1283 carries from the legacy rows into the entries.

Migration ``0067`` mirrors every ``MapContextLayer`` row into a generic
:class:`registry.MapContextEntry` with its place in the mptt tree, the
registered records, the scale bounds and the audit chain, and gives each row
which rendered or selected something one WMS offering with its ``GetMap`` and
``GetFeatureInfo`` operations, their ``active`` flags and, on the operation
which answers a query, the record that was selected for it. A row lost on the
way, a flag flipped or a historical row left behind is a silent loss of the
map context a deployment published before the entries existed, so this test
travels the real ``MigrationExecutor`` back to the schema revision, loads the
legacy snapshot the way the map context tests seed it and migrates the
backfill again - which is the upgrade itself.
"""
import uuid
from functools import cache

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Manager as _UnmanagedManager
from django.test import TransactionTestCase

from mptt2.models import Tree
from registry.enums.mapcontext import OWSOfferingTypeEnum
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
from registry.models.mapcontext import (
    WMS_OFFERING_CODE,
    MapContextEntry,
    MapContextLayer,
    MapContextOffering,
    MapContextOperation,
)

# the schema revision which has the entry tables but not their content yet
MIGRATE_FROM = [
    ('registry', '0067_mapcontextentry_historicalmapcontextentry_and_more')]
MIGRATE_TO = [('registry', '0068_backfill_map_context_entries')]

# rows of test_wms.json which the snapshot below binds
RENDERED_LAYER = '226e655b-b6cd-48a4-95e2-8bfe1c933790'
SELECTED_LAYER = 'c4ecdb87-31f4-4f30-8559-f577c8c59d08'
STYLE = 1

FIXTURES = ['test_users.json', 'test_keywords.json', 'test_crs.json',
            'test_wms.json', 'test_mapcontext.json']


@cache
def entry_model():
    """The entry model of the schema revision this test migrates to

    ``0069`` gave the live model its ``links_payload``, a column after the
    revision under test, the way ``0038`` gave ``date_created`` to the run
    of its migration test. Reading the backfilled rows through the live
    model would ask the database for a column the migrated schema does not
    have yet; the state of the revision answers the model with exactly the
    columns of its tables.

    Returns:
        type: ``MapContextEntry`` as the schema of ``MIGRATE_TO`` knows it
    """
    model = (MigrationExecutor(connection)
             .loader.project_state(tuple(MIGRATE_TO))
             .apps.get_model('registry', 'MapContextEntry'))
    model.objects = _UnmanagedManager()
    return model


def history_shape(records):
    """The audit-relevant content of historical rows, in their order"""
    return [(row.history_date, row.history_type, row.history_user_id,
             row.history_change_reason)
            for row in records.order_by('history_date', 'history_id')]


class BackfillMapContextEntriesTest(TransactionTestCase):
    """The upgrade of the legacy rows of a map context to the generic entries.

    The snapshot is the fixture of the map context tests: two contexts with
    eleven rows in two trees, most of them folders, plus the history rows of
    two of them. Before the forward migration three rows are widened over
    what the fixture holds: row 1 renders one layer and selects another one
    whose selection is switched off, row 2 renders and selects the same layer
    and row 3 selects a layer alone - the shapes the backfill must answer
    with an offering, with one operation, with the flags the legacy row
    carries and with the selected record kept on the operation which answers
    it.
    """

    def setUp(self):
        super().setUp()
        self.addCleanup(self.restore_schema)

    def legacy_snapshot(self):
        """The legacy rows of the fixture at the revision before the backfill

        Returns:
            dict: the legacy rows by primary key, as the upgrade finds them
        """
        executor = MigrationExecutor(connection)
        executor.migrate(MIGRATE_FROM)
        call_command('loaddata', *FIXTURES)

        MapContextLayer.objects.filter(pk=1).update(
            rendering_layer_id=RENDERED_LAYER,
            selection_layer_id=SELECTED_LAYER,
            rendering_active=True,
            selection_active=False,
            layer_style_id=STYLE,
            layer_scale_min=1000.0,
            layer_scale_max=25000.0)
        MapContextLayer.objects.filter(pk=2).update(
            rendering_layer_id=RENDERED_LAYER,
            selection_layer_id=RENDERED_LAYER)
        MapContextLayer.objects.filter(pk=3).update(
            selection_layer_id=SELECTED_LAYER,
            selection_active=True)
        return {row.pk: row
                for row in MapContextLayer.objects.order_by('pk')}

    def migrate_forward(self):
        executor = MigrationExecutor(connection)
        executor.migrate(MIGRATE_TO)

    def entry_of(self, legacy):
        """The entry the backfill made of a legacy row"""
        return entry_model().objects.get(
            map_context_id=legacy.map_context_id,
            title=legacy.title,
            mptt_lft=legacy.mptt_lft)

    def test_every_legacy_row_becomes_an_entry_with_its_attributes(self):
        """No row is lost and none of its attributes changes on the way
        (#1283): the hierarchy, the registered records, the scale bounds and
        the description travel one to one into the entry."""
        legacy_rows = self.legacy_snapshot()
        self.migrate_forward()

        self.assertEqual(MapContextEntry.objects.count(), len(legacy_rows))
        trees = {}
        for pk, legacy in legacy_rows.items():
            entry = self.entry_of(legacy)
            self.assertEqual(entry.description, legacy.description)
            self.assertEqual(entry.layer_id,
                             legacy.rendering_layer_id
                             or legacy.selection_layer_id)
            self.assertIsNone(entry.feature_type_id)
            self.assertEqual(entry.dataset_metadata_id,
                             legacy.dataset_metadata_id)
            self.assertEqual(entry.layer_scale_min, legacy.layer_scale_min)
            self.assertEqual(entry.layer_scale_max, legacy.layer_scale_max)
            # an imported identity is an attribute of an import, not of a
            # legacy row - the backfill invents none
            self.assertEqual(entry.identifier, '')
            self.assertEqual(entry.resource_uri, '')
            self.assertEqual(entry.extension_payload, {})
            # the place in the hierarchy mirrors the legacy row: the parent
            # mapping and the nested set values travel with it
            self.assertEqual(entry.mptt_lft, legacy.mptt_lft)
            self.assertEqual(entry.mptt_rgt, legacy.mptt_rgt)
            self.assertEqual(entry.mptt_depth, legacy.mptt_depth)
            expected_parent = (None if legacy.mptt_parent_id is None
                               else self.entry_of(
                                   legacy_rows[legacy.mptt_parent_id]).pk)
            self.assertEqual(entry.mptt_parent_id, expected_parent)
            # each legacy tree becomes exactly one new tree
            self.assertNotEqual(
                entry.mptt_tree_id, legacy.mptt_tree_id,
                "the entries share their tree rows with the legacy nodes")
            self.assertEqual(
                trees.setdefault(legacy.mptt_tree_id, entry.mptt_tree_id),
                entry.mptt_tree_id,
                "one legacy tree was mirrored into more than one entry tree")
        # the widened rows name the registered records the legacy row bound
        # the UUIDField of a backfilled entry reads back a UUID, not the
        # string the legacy row stored
        self.assertEqual(self.entry_of(legacy_rows[1]).layer_id,
                         uuid.UUID(RENDERED_LAYER))
        self.assertEqual(self.entry_of(legacy_rows[3]).layer_id,
                         uuid.UUID(SELECTED_LAYER))

    def test_offerings_and_operations_carry_the_legacy_bindings(self):
        """A row which rendered or selected something gets its WMS offering
        back with the operations of the legacy semantics, the ``active``
        flags of the legacy row and no frozen ``href``; the record the row
        selected answers from the ``GetFeatureInfo`` operation which derives
        its url from it, so a row which rendered one layer and selected
        another loses neither binding; a folder stays without an offering"""
        legacy_rows = self.legacy_snapshot()
        self.migrate_forward()

        rendered = self.entry_of(legacy_rows[1])
        same = self.entry_of(legacy_rows[2])
        selection_only = self.entry_of(legacy_rows[3])
        self.assertEqual(
            MapContextOffering.objects.count(), 3,
            "a row without a bound record got an offering, or a row which "
            "rendered or selected lost its one")

        for entry in entry_model().objects.all():
            if entry.pk not in (rendered.pk, same.pk, selection_only.pk):
                self.assertEqual(list(entry.offerings.all()), [],
                                 f"the folder {entry.title} got an offering")

        offering = rendered.offerings.get()
        self.assertEqual(offering.offering_type,
                         int(OWSOfferingTypeEnum.WMS))
        self.assertEqual(offering.offering_type_token, WMS_OFFERING_CODE)
        self.assertEqual(offering.style_id, STYLE)
        self.assertEqual(offering.resource_uri, '')
        operations = list(offering.operations.all())
        self.assertEqual(
            [(op.operation_token, op.active, op.sort_order)
             for op in operations],
            [('GetMap', True, 0), ('GetFeatureInfo', False, 1)],
            "the active flags of the widened row did not travel into the "
            "operations")
        for operation in operations:
            self.assertEqual(operation.method, int(HttpMethodEnum.GET))
            self.assertEqual(operation.method_token, 'Get')
            # the url of a registered record is derived at export time; the
            # backfill must not freeze a point in time into an attribute
            self.assertEqual(operation.href, '')
        self.assertEqual(operations[0].operation, int(OGCOperationEnum.GET_MAP))
        self.assertEqual(operations[1].operation,
                         int(OGCOperationEnum.GET_FEATURE_INFO))
        # the row rendered one layer and selected another: the entry keeps
        # the rendering record and the selected one travels on the operation
        # which answers the query - both bindings are recoverable
        self.assertEqual(rendered.layer_id, uuid.UUID(RENDERED_LAYER))
        self.assertIsNone(
            operations[0].selection_layer_id,
            "the rendering operation invented a selection binding")
        self.assertEqual(
            operations[1].selection_layer_id, uuid.UUID(SELECTED_LAYER),
            "the selected record of the widened row was lost on the way "
            "into the GetFeatureInfo operation")

        # rendering and selection bound the same record: the entry already
        # names it, so exactly one reference is stored and no duplicate
        self.assertEqual(same.layer_id, uuid.UUID(RENDERED_LAYER))
        self.assertEqual(
            [(op.operation_token, op.selection_layer_id)
             for op in same.offerings.get().operations.all()],
            [('GetMap', None), ('GetFeatureInfo', None)],
            "the record bound for rendering and selection alike was "
            "referenced twice")

        offering = selection_only.offerings.get()
        self.assertEqual(offering.style_id, None)
        operation = offering.operations.get()
        self.assertEqual(operation.operation_token, 'GetFeatureInfo')
        self.assertTrue(operation.active)
        self.assertEqual(
            operation.selection_layer_id, uuid.UUID(SELECTED_LAYER),
            "the selected record of the selection-only row was lost on the "
            "way into the GetFeatureInfo operation")

    def test_the_audit_chain_travels_with_the_entry(self):
        """The historical rows of a legacy row answer from the entry which
        took its place, with their dates, actors, types and reasons"""
        legacy_rows = self.legacy_snapshot()
        historical_ids = set(
            MapContextLayer.change_log.values_list('id', flat=True))
        self.assertTrue(historical_ids,
                        "the snapshot carries no history to preserve")
        self.migrate_forward()

        for pk in historical_ids:
            legacy = legacy_rows[pk]
            entry = self.entry_of(legacy)
            self.assertEqual(
                history_shape(entry.change_logs),
                history_shape(legacy.change_logs),
                f"the audit chain of legacy row {pk} did not travel with "
                "its entry")

    def test_reverse_clears_the_backfill_and_leaves_the_legacy_rows(self):
        """The reverse of the backfill removes what it wrote - entries,
        offerings, operations and the trees it created - and nothing else;
        migrating forward again rebuilds the same content"""
        legacy_rows = self.legacy_snapshot()
        trees_before = set(
            Tree.objects.values_list('pk', flat=True))
        self.migrate_forward()
        entries_forward = MapContextEntry.objects.count()
        offerings_forward = MapContextOffering.objects.count()
        operations_forward = MapContextOperation.objects.count()

        executor = MigrationExecutor(connection)
        executor.migrate(MIGRATE_FROM)
        # ``0066`` owns the tables of the generic records; the reverse of the
        # backfill empties them, it does not drop them. A table which is gone
        # here would take the schema revision's records with it
        tables = connection.introspection.table_names()
        for table in ('registry_mapcontextentry',
                      'registry_mapcontextoffering',
                      'registry_mapcontextoperation',
                      'registry_historicalmapcontextentry'):
            self.assertIn(
                table, tables,
                f"the reverse dropped a table which {MIGRATE_FROM[0]} owns")
        self.assertEqual(MapContextEntry.objects.count(), 0,
                         "the reverse left entries of its own behind")
        self.assertEqual(MapContextOffering.objects.count(), 0,
                         "the reverse left offerings of its own behind")
        self.assertEqual(MapContextOperation.objects.count(), 0,
                         "the reverse left operations of its own behind")
        # the repo convention: the audit model is reached through its
        # accessor, never imported as a Historical* class
        self.assertEqual(MapContextEntry.change_log.model.objects.count(), 0,
                         "the reverse left an audit row of its own behind")
        self.assertEqual(
            MapContextLayer.objects.count(), len(legacy_rows),
            "the reverse touched the legacy rows it must not own")
        self.assertEqual(
            set(Tree.objects.values_list('pk', flat=True)), trees_before,
            "the reverse left a tree row of its own behind")

        self.migrate_forward()
        self.assertEqual(MapContextEntry.objects.count(), entries_forward)
        self.assertEqual(MapContextOffering.objects.count(),
                         offerings_forward)
        self.assertEqual(MapContextOperation.objects.count(),
                         operations_forward)

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
