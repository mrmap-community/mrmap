from django.db.models.query import Prefetch
from django.http import Http404
from extras.permissions import allowed
from extras.viewsets import JSONDetailView
from guardian.shortcuts import ObjectPermissionChecker
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
from registry.models.mapcontext import (MapContext, MapContextEntry,
                                        MapContextLayer, MapContextOffering,
                                        MapContextOperation)
from registry.models.service import (WebFeatureServiceOperationUrl,
                                     WebMapServiceOperationUrl)


class OwsContextView(JSONDetailView):
    """The OWS Context export of one map context.

    The document is the content of the map context: the entries of the
    generic model and the titles, styles and extents of the legacy layers,
    the operation ``href``s of the rendering and selection services and the
    authors of the history. It is answered with the map context's own read
    decision and to nobody else (#1281): a caller without the
    ``view_mapcontext`` grant over the row is answered as if the row did
    not exist, exactly like the detail route of
    ``extras.permissions.DjangoObjectPermissionsOrAnonReadOnly``.

    Within an answered document the entries which bind a service are decided
    per entry (#1281): the operation ``href``s name the upstream services'
    own URLs with the layer identifier in the query, and they travel only
    with a caller the service's own ``view_webmapservice`` decision answers
    yes to -- the same decision as the service's API detail route. Without it
    the entry is kept as a degraded entry (``properties.degraded``) whose
    hierarchy stays but which answers no upstream URL.
    """

    def get_object(self, queryset=None):
        map_context = super().get_object(queryset)
        if not allowed(self.request.user, "registry.view_mapcontext",
                       map_context):
            # a read: refusing with 403 would confirm that the context exists
            raise Http404
        return map_context

    def get_queryset(self):

        qs = MapContext.objects.all()
        prefetch_map_context_last_history = Prefetch(
            'change_logs',
            queryset=MapContext.change_log.order_by("id", "-history_date", "-history_id").distinct("id").select_related("history_user"),
            to_attr='last_history')

        prefetch_map_context_layer_last_history = Prefetch(
            'change_logs',
            queryset=MapContextLayer.change_log.order_by("id", "-history_date", "-history_id").distinct("id").select_related("history_user"),
            to_attr='last_history')

        prefetch_map_context_entry_last_history = Prefetch(
            'change_logs',
            queryset=MapContextEntry.change_log.order_by("id", "-history_date", "-history_id").distinct("id").select_related("history_user"),
            to_attr='last_history')

        prefetch_get_map_url = Prefetch(
            "rendering_layer__service__operation_urls",
            queryset=WebMapServiceOperationUrl.objects.filter(
                operation=OGCOperationEnum.GET_MAP.value,
                method=HttpMethodEnum.GET.value),
            to_attr="prefetched_get_map_operation_url"
        )
        prefetch_layers = Prefetch(
            "map_context_layers",
            queryset=MapContextLayer.objects.all().select_related(
                "rendering_layer", "rendering_layer__service", "layer_style",
                "selection_layer", "selection_layer__service"
            ).prefetch_related(prefetch_map_context_layer_last_history, prefetch_get_map_url))

        # the entries answer their features; the bound records, offerings and
        # operations travel with them so the document is built from the
        # already loaded rows and the per-service urls answer from the
        # prefetch the models' url builders look for (#1284)
        prefetch_entry_get_map_url = Prefetch(
            "layer__service__operation_urls",
            queryset=WebMapServiceOperationUrl.objects.filter(
                operation=OGCOperationEnum.GET_MAP.value,
                method=HttpMethodEnum.GET.value),
            to_attr="prefetched_get_map_operation_url"
        )
        prefetch_entry_get_feature_url = Prefetch(
            "feature_type__service__operation_urls",
            queryset=WebFeatureServiceOperationUrl.objects.filter(
                operation=OGCOperationEnum.GET_FEATURE.value,
                method=HttpMethodEnum.GET.value),
            to_attr="prefetched_get_feature_operation_url"
        )
        prefetch_selection_get_map_url = Prefetch(
            "selection_layer__service__operation_urls",
            queryset=WebMapServiceOperationUrl.objects.filter(
                operation=OGCOperationEnum.GET_MAP.value,
                method=HttpMethodEnum.GET.value),
            to_attr="prefetched_get_map_operation_url"
        )
        prefetch_operations = Prefetch(
            'operations',
            queryset=MapContextOperation.objects.select_related(
                "selection_layer", "selection_layer__service"
            ).prefetch_related(prefetch_selection_get_map_url))
        prefetch_offerings = Prefetch(
            'offerings',
            queryset=MapContextOffering.objects.select_related(
                "style").prefetch_related(prefetch_operations))
        prefetch_entries = Prefetch(
            "entries",
            queryset=MapContextEntry.objects.all().select_related(
                "layer", "layer__service", "feature_type",
                "feature_type__service"
            ).prefetch_related(
                prefetch_map_context_entry_last_history,
                prefetch_entry_get_map_url,
                prefetch_entry_get_feature_url,
                prefetch_offerings))

        qs = qs.prefetch_related(
            prefetch_layers,
            prefetch_entries,
            prefetch_map_context_last_history)
        return qs

    def get_data(self, context):
        return self.object.as_ows_context(
            request=self.request,
            checker=_permission_checker(self.request, self.object))


def _layer_permission_services(map_context):
    """The services bound to the legacy layers of a document."""
    for layer in map_context.map_context_layers.all():
        for entry_layer in (layer.rendering_layer, layer.selection_layer):
            if entry_layer is not None and entry_layer.service_id:
                yield entry_layer.service


def _entry_permission_services(entry):
    """The services bound to one entry, its offerings and their operations."""
    for record in (entry.layer, entry.feature_type):
        if record is not None and record.service_id:
            yield record.service
    for offering in entry.offerings.all():
        for operation in offering.operations.all():
            selection_layer = operation.selection_layer
            if (selection_layer is not None
                    and selection_layer.service_id):
                yield selection_layer.service


def _permission_checker(request, map_context):
    """The viewer's checker with the embedded services' grants prefetched.

    The checker loads the guardian grants of the embedded services once for
    the whole document, so the per-entry decisions of ``as_ows_feature``
    answer from the cache (#1281); the prefetched rows already carry their
    services, so no further fetch loads them.
    """
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return None
    checker = ObjectPermissionChecker(user)
    services = set(_layer_permission_services(map_context))
    for entry in map_context.entries.all():
        services.update(_entry_permission_services(entry))
    if services:
        checker.prefetch_perms(services)
    return checker


class OwsContextIdentifierView(OwsContextView):
    """The export answered by the context's persistent identifier (#1282).

    ``identifier`` is the identity the document's ``id`` names, so the URI
    the export advertises resolves the very document it identifies; the
    primary key route stays for callers which address the row by its key.
    """

    slug_url_kwarg = "identifier"
    slug_field = "identifier"
