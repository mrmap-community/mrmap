from datetime import datetime
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

from django.contrib.gis.db import models
from django.contrib.gis.geos import Polygon
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from extras.permissions import allowed
from mptt2.models import Node
from registry.managers.mapcontext import (MapContextLayerManager,
                                          MapContextManager)
from registry.models.metadata import DatasetMetadataRecord, Style
from registry.models.service import Layer
from simple_history.models import HistoricalRecords


WMS_OFFERING_CODE = "http://www.opengis.net/spec/owc-geojson/1.0/req/wms"

#: the marker of an entry whose service the viewer of an export may not read:
#: the entry keeps its place in the hierarchy but no operation ``href`` of the
#: upstream service travels with it (#1281)
DEGRADED_ACCESS = "access"


def latest_history(instance):
    if hasattr(instance, 'last_history'):
        return instance.last_history[0] if instance.last_history else None
    return instance.change_log.select_related('history_user').first()


def history_properties(instance):
    history = latest_history(instance)
    # Old/bulk-loaded objects may have no history. Use export time rather than
    # inventing a modification date or emitting an invalid empty timestamp.
    properties = {"updated": (history.history_date if history else timezone.now()).isoformat()}
    if history and history.history_user:
        user = history.history_user
        properties["authors"] = [{"name": user.get_full_name() or user.get_username()}]
    return properties


def resource_id(instance, view_name, request):
    path = reverse(view_name, args=[instance.pk])
    return request.build_absolute_uri(path) if request else f"urn:mrmap:{instance._meta.model_name}:{instance.pk}"


def context_iri(instance, request):
    """The context's stable latest URI (#1282).

    ``identifier`` is the immutable uuid4 identity of the row, so the export
    answers the same ``id`` for a context whatever renaming, rebinding or
    re-exporting happens to it; the JSON:API primary key is a transport
    detail only. Without a request there is no host to build the absolute
    URI from and the urn form of the identity is answered.
    """
    path = reverse("ows-context-identifier-detail", args=[instance.identifier])
    return request.build_absolute_uri(path) if request else f"urn:uuid:{instance.identifier}"


def entry_iri(instance, request):
    """The persisted identity of one entry, answered verbatim (#1282).

    A valid imported or once generated ``iri`` is never replaced by the row's
    primary key, the bound service's URL or a freshly generated uuid; only a
    relative stored value is made absolute against the exporting request. A
    row which predates the persisted identity is answered with the route
    based id it always had.
    """
    if not instance.iri:
        return resource_id(instance, "registry:mapcontextlayer-detail", request)
    iri = instance.iri
    if request and not urlparse(iri).scheme:
        return request.build_absolute_uri(iri)
    return iri


def preview_image_file_path(instance, filename):
    # file will be uploaded to MEDIA_ROOT/xml_documents/<id>/<filename>
    return 'preview_images/{0}/{1}'.format(instance.pk, filename)


class MapContext(models.Model):
    title: str = models.CharField(
        max_length=1000,
        verbose_name=_("title"),
        help_text=_("a short descriptive title for this map context"))
    language: str = models.CharField(
        max_length=4,
        choices=[("de", "de"), ("en", "en")],
        default="en",
        verbose_name=_("language"),
        help_text=_("language of context document")
    )
    abstract: str = models.TextField(
        null=True,
        blank=True,
        verbose_name=_("abstract"),
        help_text=_("brief summary of the topic of this map context"))
    pixel_width: int = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("pixel width")
    )
    pixel_height: int = models.PositiveIntegerField(
        null=True,
        blank=True,
    )
    mm_per_pixel: float = models.FloatField(
        null=True,
        blank=True,
    )
    bbox: Polygon = models.PolygonField(
        null=True,
        blank=True,
    )
    # the persistent identity of the context (#1282): immutable from the first
    # save on, the export answers with the URI built from it
    identifier: UUID = models.UUIDField(
        editable=False,
        unique=True,
        default=uuid4,
        verbose_name=_("identifier"),
        help_text=_("the immutable uuid4 identity of this map context; the "
                    "OWS Context export answers with the URI built from it"))
    # Additional possible parameters:
    # specReference
    # language
    # author
    # publisher
    # creator
    # rights
    # areaOfInterest
    # timeIntervalOfInterest
    # keyword
    # resource
    # contextMetadata
    # extension

    change_log = HistoricalRecords(
        related_name="change_logs",
    )
    objects = MapContextManager()

    class Meta:
        ordering = ['title', ]

    def __str__(self):
        return self.title

    @property
    def updated(self) -> datetime:
        history = latest_history(self)
        return history.history_date if history else None

    def as_ows_context(self, request=None, checker=None):
        """The OWS Context GeoJSON document of this map context.

        ``request`` is the request of the export which builds the absolute
        ids; its user is the viewer the per-entry service decisions of
        ``as_ows_feature`` are asked for. ``checker`` is that viewer's
        shared ``ObjectPermissionChecker`` -- the caller which exports to a
        request loads the guardian grants once and passes it here, so the
        entries of one document never re-load them per row.
        """
        # MPTT preorder preserves sibling order without loading ancestors at an
        # arbitrary fixed depth. Folder segments are viewer-compatible indexes.
        layers = sorted(self.map_context_layers.all(), key=lambda layer: (layer.mptt_tree_id, layer.mptt_lft))
        folders, sibling_counts, features = {}, {}, []
        for layer in layers:
            parent = layer.mptt_parent_id
            index = sibling_counts.get(parent, 0)
            sibling_counts[parent] = index + 1
            folder = f"{folders.get(parent, '')}/{index}"
            folders[layer.pk] = folder
            features.append(layer.as_ows_feature(
                request=request, folder=folder, checker=checker))
        # mandatory attributes
        ows_context = {
            "type": "FeatureCollection",
            "id": context_iri(self, request),
            "properties": {
                "title": self.title,
                "lang": self.language,
                **history_properties(self),
                "links": {
                    "profiles": [
                        "http://www.opengis.net/spec/owc-geojson/1.0/req/core"
                    ]
                }
            },

            "features": features
        }

        # optional attributes
        if self.abstract:
            ows_context["properties"].update({"subtitle": self.abstract})
        if self.bbox:
            ows_context.update({"bbox": list(self.bbox.extent)})

        display_prop = self.get_ows_context_display_prop()
        if display_prop:
            ows_context["properties"].update({"display": display_prop})

        return ows_context

    def get_ows_context_display_prop(self):
        display_prop = {}
        if self.pixel_height or self.pixel_width or self.mm_per_pixel:
            if self.pixel_width:
                display_prop.update({"pixelWidth": self.pixel_width})
            if self.pixel_height:
                display_prop.update({"pixelHeight": self.pixel_height})
            if self.mm_per_pixel:
                display_prop.update({"mmPerPixel": self.mm_per_pixel})
        return display_prop


IMAGE_PNG = "image/png"


class RenderingOffering(models.Model):
    # FUTURE: to get rid of the models.PROTECT calls on_delete and a consistent object instance... we need to create a seperate model for rendering layer...
    rendering_layer: Layer = models.ForeignKey(
        to=Layer,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="mapcontextlayers_rendering",
        verbose_name=_("Rendering layer"),
        help_text=_("Select a layer for rendering."))
    layer_scale_min: float = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("scale minimum value"),
        help_text=_(
            "minimum scale for a possible request to this layer. If the request is "
            "out of the given scope, the service will response with empty transparent"
            "images. None value means no restriction."))
    layer_scale_max: float = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("scale maximum value"),
        help_text=_(
            "maximum scale for a possible request to this layer. If the request is "
            "out of the given scope, the service will response with empty transparent"
            "images. None value means no restriction."))
    layer_style: Style = models.ForeignKey(
        to=Style,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        verbose_name=_("Style"),
        help_text=_("Select a style for rendering."))
    preview_image = models.ImageField(
        verbose_name=_("preview image"),
        help_text=_(
            "A preview image for the Map Context Layer"),
        upload_to=preview_image_file_path,
        null=True,
        blank=True)
    rendering_active: bool = models.BooleanField(
        default=True,
        blank=True,
        verbose_name=_("rendering active"),
        help_text=_("should this offering be visible?"))

    class Meta:
        abstract = True

    def clean(self):
        errors = {}
        if self.rendering_layer:
            # FUTURE: move this to checkContraints
            # Check scale min/max values against the possible configureable values.
            self._clean_scale(errors)

            # Check style configuration
            self._clean_style(errors)

        if errors:
            raise ValidationError(errors)

    def _clean_scale(self, errors):
        """Collect the scale min/max violations against the rendering layer."""
        layer = self.rendering_layer
        if self.layer_scale_min and layer.get_scale_min:
            if self.layer_scale_min < layer.get_scale_min:
                errors.update({'layer_scale_min': ValidationError(
                    "configured layer minimum scale can't be smaller than the scale value of the layer.")})
            if self.layer_scale_min > layer.get_scale_max:
                errors.update({'layer_scale_min': ValidationError(
                    "configured layer minimum scale can't be greater than the maximum scale value of the layer.")})
        if self.layer_scale_max and layer.get_scale_max:
            if self.layer_scale_max > layer.get_scale_max:
                errors.update({'layer_scale_max': ValidationError(
                    "configured layer maximum scale can't be greater than the scale value of the layer.")})
            if self.layer_scale_max < layer.get_scale_max:
                errors.update({'layer_scale_max': ValidationError(
                    "configured layer maximum scale can't be smaller than the minimum scale value of the layer.")})

    def _clean_style(self, errors):
        """Reject a configured style the rendering layer does not offer."""
        if not self.layer_style:
            return
        if self.rendering_layer.styles.filter(pk=self.layer_style.pk).exists():
            return
        errors.update({'layer_style': ValidationError(
            "configured style is not a valid style for the selected layer.")})

    def rendering_offering(self):
        if self.rendering_layer_id:
            return {
                "code": WMS_OFFERING_CODE,
                "operations": [
                    {
                        "code": "GetMap",
                        "method": "GET",
                        "type": IMAGE_PNG,
                        "href": self.rendering_layer.get_map_url(format=IMAGE_PNG, style=self.layer_style),
                        "active": self.rendering_active
                    }
                ]
            }


class SelectionOffering(models.Model):
    selection_layer: Layer = models.ForeignKey(
        to=Layer,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="mapcontextlayers_selection",
        verbose_name=_("Selection layer"),
        help_text=_("Select a layer for feature selection."))

    selection_active: bool = models.BooleanField(
        default=True,
        blank=True,
        verbose_name=_("rendering active"),
        help_text=_("should this offering be visible?"))

    class Meta:
        abstract = True

    def selection_offering(self):
        if self.selection_layer_id:
            href = self.selection_layer.get_feature_info_url(format=IMAGE_PNG)
            return {
                "code": WMS_OFFERING_CODE,
                "operations": [
                    {
                        "code": "GetFeatureInfo",
                        "method": "GET",
                        "type": parse_qs(urlparse(href).query)["INFO_FORMAT"][0],
                        "href": href,
                        "active": self.selection_active
                    }
                ]
            }


class MapContextLayer(RenderingOffering, SelectionOffering, Node):
    map_context = models.ForeignKey(
        to=MapContext,
        on_delete=models.CASCADE,
        related_name='map_context_layers',
        related_query_name='map_context_layer')
    title = models.CharField(
        max_length=1000,
        verbose_name=_("title"),
        help_text=_("an identifying name for this map context layer"))
    description = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        verbose_name=_("description"),
        help_text=_("a short description for this map context layer"))
    # the identity of the entry as the export answers it (#1282): generated
    # once and never replaced by a rebinding of the offerings or the row's key
    iri: str = models.CharField(
        max_length=1000,
        null=True,
        unique=True,
        editable=False,
        verbose_name=_("iri"),
        help_text=_("the persistent identity of this map context layer as it "
                    "is answered by the OWS Context export"))
    dataset_metadata = models.ForeignKey(
        to=DatasetMetadataRecord,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        verbose_name=_("Dataset Metadata"),
        help_text=_("You can use this field to pre filter possible Layer selection."))

    change_log = HistoricalRecords(
        related_name="change_logs",
    )
    objects = MapContextLayerManager()

    def __str__(self):
        return f"{self.title}"

    def save(self, *args, **kwargs):
        self.full_clean()
        return super(MapContextLayer, self).save(*args, **kwargs)

    def clean(self):
        """Give the entry its identity and refuse an invalid one (#1282).

        The uniqueness of the ``iri`` is decided by ``full_clean`` like that
        of any unique field; here a missing identity is generated before the
        row is stored and only its shape is checked. Errors of the inherited
        offerings' validations are collected into the one error document.
        """
        errors = {}
        if not self.iri:
            self.iri = f"urn:uuid:{uuid4()}"
        elif not urlparse(self.iri).scheme:
            errors.update({'iri': ValidationError(
                "the identity of a map context layer must be an absolute URI or a urn.")})
        try:
            super().clean()
        except ValidationError as exc:
            errors.update(
                exc.message_dict if hasattr(exc, "message_dict")
                else {"__all__": exc.messages})
        if errors:
            raise ValidationError(errors)

    @property
    def folder_name(self) -> str:
        # FUTURE: use array index notation /0/1 ...
        if self.is_root_node:
            return f"/{self.id}"
        else:
            return f"{self.mptt_parent.folder_name}/{self.id}"

    @property
    def updated(self) -> datetime:
        history = latest_history(self)
        return history.history_date if history else None

    def _ows_layer_viewable(self, offering_layer, request, checker) -> bool:
        """Whether the viewer of an export receives ``offering_layer``'s
        operation ``href``s.

        Those ``href``s are the upstream service's own operation URLs with the
        layer identifier and the style name in their query, so they are asked
        over with the service's own view permission -- the same decision as
        the service's API detail route. The context's grant says nothing about
        the services its entries embed (#1281). An export without a request
        has no viewer to decide for and answers no protected ``href``; the
        endpoint always passes its request.
        """
        service = offering_layer.service if offering_layer else None
        if service is None:
            # nothing is protected on a row without a service; the offering
            # builders answer for it exactly as they did before
            return True
        return allowed(
            getattr(request, "user", None),
            f"{service._meta.app_label}.view_{service._meta.model_name}",
            service, checker=checker)

    def _bound_ows_offering(self, offering_layer, offering_builder,
                            request, checker):
        """The offering of one bound layer as ``(offering, degraded)``.

        The operation ``href``s of an entry travel with the caller only while
        the per-entry service decision holds; without it the entry is kept as
        an explicit degraded entry instead of vanishing (#1281).
        """
        if not offering_layer:
            return None, False
        if not self._ows_layer_viewable(offering_layer, request, checker):
            return None, True
        return offering_builder(), False

    def as_ows_feature(self, request=None, folder=None, checker=None) -> dict:
        # mandatory attributes of ows feature
        ows_feature = {
            "type": "Feature",
            "geometry": None,
            "id": entry_iri(self, request),
            "properties": {
                "title": self.title,
                **history_properties(self),
            }
        }

        # optional attributes
        if self.description:
            ows_feature["properties"].update(
                {"abstract": self.description})
        if self.layer_scale_min is not None:
            ows_feature["properties"].update(
                {"minscaledenominator": self.layer_scale_min})
        if self.layer_scale_max is not None:
            ows_feature["properties"].update(
                {"maxscaledenominator": self.layer_scale_max})
        ows_feature["properties"]["folder"] = folder if folder is not None else self.folder_name

        rendering_offering, rendering_degraded = self._bound_ows_offering(
            self.rendering_layer, self.rendering_offering, request, checker)
        selection_offering, selection_degraded = self._bound_ows_offering(
            self.selection_layer, self.selection_offering, request, checker)

        offerings = [item for item in (rendering_offering, selection_offering)
                     if item]
        if offerings:
            # Both operations belong to the same offering; their active flags are
            # independent extensions used by the viewer.
            offering = {"code": WMS_OFFERING_CODE,
                        "operations": [operation for item in offerings for operation in item["operations"]]}
            if self.layer_style_id and rendering_offering:
                offering["styles"] = [{"name": self.layer_style.name, "title": self.layer_style.title, "default": True}]
            ows_feature["properties"]["offerings"] = [offering]
        if rendering_degraded or selection_degraded:
            ows_feature["properties"]["degraded"] = DEGRADED_ACCESS

        return ows_feature
