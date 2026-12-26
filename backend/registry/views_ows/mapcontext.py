from django.db.models.query import Prefetch
from django.http import Http404
from extras.permissions import allowed
from extras.viewsets import JSONDetailView
from guardian.shortcuts import ObjectPermissionChecker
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
        # the viewer's checker loads the guardian grants of the embedded
        # services once for the whole document, so the per-entry decisions of
        # as_ows_feature answer from the cache (#1281); the prefetched layers
        # already carry their services, so no further fetch loads them
        user = getattr(self.request, 'user', None)
        checker = None
        if user is not None and user.is_authenticated:
            checker = ObjectPermissionChecker(user)
            services = set()
            for layer in map_context.map_context_layers.all():
                for entry_layer in (layer.rendering_layer, layer.selection_layer):
                    if entry_layer is not None and entry_layer.service_id:
                        services.add(entry_layer.service)
            if services:
                checker.prefetch_perms(services)
        return map_context.as_ows_context(request=self.request, checker=checker)


class OwsContextIdentifierView(OwsContextView):
    """The export answered by the context's persistent identifier (#1282).

    ``identifier`` is the identity the document's ``id`` names, so the URI
    the export advertises resolves the very document it identifies; the
    primary key route stays for callers which address the row by its key.
    """

    slug_url_kwarg = "identifier"
    slug_field = "identifier"
