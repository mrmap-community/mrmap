"""Backfill of the generic map context entries from the legacy rows (#1283).

One :class:`registry.MapContextEntry` per :class:`registry.MapContextLayer`
row, mirroring the mptt tree of the map context, the registered records, the
scale bounds and the style, plus one WMS :class:`registry.MapContextOffering`
per row that carried a rendering or a selection layer and its ``GetMap`` and
``GetFeatureInfo`` operations with the persisted ``active`` flags. The record
a row selected is kept on the ``GetFeatureInfo`` operation which answers it,
so a row which rendered one layer and selected another loses neither
binding. The ``href``s of those operations are not snapshotted: the urls of a
registered record stay derived from the record itself, so the migration must
not turn a point in time into an authoritative attribute. The audit chain
travels with every entry by copying the historical rows of its legacy row.
"""
from django.db import migrations

from registry.enums.mapcontext import OWSOfferingTypeEnum
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
from registry.models.mapcontext import WMS_OFFERING_CODE


def backfill_map_context_entries(apps, schema_editor):
    MapContextLayer = apps.get_model("registry", "MapContextLayer")
    MapContextEntry = apps.get_model("registry", "MapContextEntry")
    HistoricalMapContextEntry = apps.get_model(
        "registry", "HistoricalMapContextEntry")
    HistoricalMapContextLayer = apps.get_model(
        "registry", "HistoricalMapContextLayer")
    MapContextOffering = apps.get_model("registry", "MapContextOffering")
    MapContextOperation = apps.get_model("registry", "MapContextOperation")
    Tree = apps.get_model("mptt2", "Tree")

    entry_map = {}
    tree_map = {}

    def target_tree(legacy_tree_id):
        if legacy_tree_id not in tree_map:
            tree_map[legacy_tree_id] = Tree.objects.create()
        return tree_map[legacy_tree_id]

    # parents before children, so the mptt mapping of a row is complete when
    # the row is created; the copy of lft/rgt/depth mirrors the nested set
    # of the legacy tree one to one into a new tree row
    for legacy in MapContextLayer.objects.order_by("mptt_tree_id", "mptt_lft", "id"):
        # the legacy row bound one registered layer for rendering and/or
        # selection; that layer is the resource the entry describes
        entry = MapContextEntry.objects.create(
            map_context_id=legacy.map_context_id,
            title=legacy.title,
            description=legacy.description,
            layer_id=legacy.rendering_layer_id or legacy.selection_layer_id,
            dataset_metadata_id=legacy.dataset_metadata_id,
            layer_scale_min=legacy.layer_scale_min,
            layer_scale_max=legacy.layer_scale_max,
            mptt_parent_id=entry_map.get(legacy.mptt_parent_id),
            mptt_tree=target_tree(legacy.mptt_tree_id),
            mptt_lft=legacy.mptt_lft,
            mptt_rgt=legacy.mptt_rgt,
            mptt_depth=legacy.mptt_depth,
        )
        entry_map[legacy.pk] = entry.pk

        for historical in HistoricalMapContextLayer.objects.filter(
                id=legacy.pk).order_by("history_date", "history_id"):
            HistoricalMapContextEntry.objects.create(
                id=entry.pk,
                map_context_id=historical.map_context_id,
                title=historical.title,
                description=historical.description,
                layer_id=historical.rendering_layer_id or historical.selection_layer_id,
                dataset_metadata_id=historical.dataset_metadata_id,
                layer_scale_min=historical.layer_scale_min,
                layer_scale_max=historical.layer_scale_max,
                mptt_parent_id=entry_map.get(historical.mptt_parent_id),
                mptt_tree_id=tree_map[legacy.mptt_tree_id].pk,
                mptt_lft=historical.mptt_lft,
                mptt_rgt=historical.mptt_rgt,
                mptt_depth=historical.mptt_depth,
                history_date=historical.history_date,
                history_change_reason=historical.history_change_reason,
                history_type=historical.history_type,
                history_user_id=historical.history_user_id,
                history_relation_id=entry.pk,
            )

        if not (legacy.rendering_layer_id or legacy.selection_layer_id):
            continue

        offering = MapContextOffering.objects.create(
            entry_id=entry.pk,
            offering_type=int(OWSOfferingTypeEnum.WMS),
            offering_type_token=WMS_OFFERING_CODE,
            style_id=legacy.layer_style_id if legacy.rendering_layer_id else None,
        )
        sort_order = 0
        if legacy.rendering_layer_id:
            MapContextOperation.objects.create(
                offering=offering,
                operation=int(OGCOperationEnum.GET_MAP),
                operation_token=OGCOperationEnum.GET_MAP.label,
                method=int(HttpMethodEnum.GET),
                method_token=HttpMethodEnum.GET.label,
                active=legacy.rendering_active,
                sort_order=sort_order,
            )
            sort_order += 1
        if legacy.selection_layer_id:
            MapContextOperation.objects.create(
                offering=offering,
                operation=int(OGCOperationEnum.GET_FEATURE_INFO),
                operation_token=OGCOperationEnum.GET_FEATURE_INFO.label,
                method=int(HttpMethodEnum.GET),
                method_token=HttpMethodEnum.GET.label,
                # the selected record is a binding of its own: it is kept on
                # the operation which answers it and only dropped when it is
                # the record the entry already names, so no reference is
                # invented twice
                selection_layer_id=(
                    None if legacy.selection_layer_id == legacy.rendering_layer_id
                    else legacy.selection_layer_id),
                active=legacy.selection_active,
                sort_order=sort_order,
            )


def forget_backfilled_entries(apps, schema_editor):
    MapContextLayer = apps.get_model("registry", "MapContextLayer")
    MapContextEntry = apps.get_model("registry", "MapContextEntry")
    HistoricalMapContextEntry = apps.get_model(
        "registry", "HistoricalMapContextEntry")
    Tree = apps.get_model("mptt2", "Tree")

    # the trees the forward direction created are exactly the ones the
    # backfilled entries reference; their ids must be read before the
    # entries are gone
    entry_tree_ids = set(
        MapContextEntry.objects.exclude(
            mptt_tree__isnull=True).values_list("mptt_tree_id", flat=True))
    # a "no entry references it" filter would drag every other mptt node of
    # the database, including the layers, into the deletion collector; the
    # trees of the legacy rows stay untouched by this migration
    legacy_tree_ids = set(
        MapContextLayer.objects.exclude(
            mptt_tree__isnull=True).values_list("mptt_tree_id", flat=True))

    HistoricalMapContextEntry.objects.all().delete()
    # offerings and operations cascade with their entries; the tree rows were
    # created by this migration alone and may go again
    MapContextEntry.objects.all().delete()
    Tree.objects.filter(pk__in=entry_tree_ids - legacy_tree_ids).delete()


class Migration(migrations.Migration):

    dependencies = [
        # the backfill writes mptt2 trees for the new node model
        ("mptt2", "0001_initial"),
        ("registry", "0066_mapcontextentry_historicalmapcontextentry_and_more"),
    ]

    operations = [
        migrations.RunPython(
            backfill_map_context_entries,
            reverse_code=forget_backfilled_entries,
            elidable=True,
        ),
    ]
