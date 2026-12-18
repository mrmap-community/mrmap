from django.db.models.query import Prefetch
from django.http import Http404
from extras.permissions import allowed
from extras.viewsets import JSONDetailView
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
from registry.models.mapcontext import MapContext, MapContextLayer
from registry.models.service import WebMapServiceOperationUrl


class OwsContextView(JSONDetailView):
    """The OWS Context export of one map context.

    The document is the content of the map context: the layer titles, styles
    and extents, the operation ``href``s of the rendering and selection
    services and the authors of the history. It is answered with the map
    context's own read decision and to nobody else (#1281): a caller without
    the ``view_mapcontext`` grant over the row is answered as if the row did
    not exist, exactly like the detail route of
    ``extras.permissions.DjangoObjectPermissionsOrAnonReadOnly``.

    One decision covers the whole document. ``MapContextLayer`` rows are
    CASCADE children of the context without an owner or grant of their own, so
    the context's view grant is the only statement of who may read them. The
    operation ``href``s name the services' own URLs, which the security proxy
    guards per request on its own; they reach no caller which does not already
    hold the read decision over this document.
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

        qs = qs.prefetch_related(
            prefetch_layers,
            prefetch_map_context_last_history)
        return qs

    def get_data(self, context):
        map_context: MapContext = self.object
        return map_context.as_ows_context(request=self.request)
