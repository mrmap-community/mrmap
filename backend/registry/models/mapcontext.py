from datetime import datetime
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

from django.contrib.gis.db import models
from django.contrib.gis.geos import Polygon
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from extras.permissions import allowed
from mptt2.models import Node
from registry.enums.mapcontext import OWSOfferingTypeEnum
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
from registry.exceptions.service import (LayerNotQueryable,
                                         OperationNotSupported)
from registry.managers.mapcontext import (MapContextEntryManager,
                                          MapContextLayerManager,
                                          MapContextManager,
                                          MapContextOfferingManager,
                                          MapContextOperationManager)
from registry.models.metadata import DatasetMetadataRecord, Style
from registry.models.service import (FeatureType, Layer,
                                     WebFeatureServiceOperationUrl,
                                     WebMapServiceOperationUrl)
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
    # the audit chain is the only source of a modification date: a map context
    # row carries no creation timestamp of its own, so a row which has no audit
    # row at all -- one loaded in bulk below the signals, or one which arrived
    # with a data migration -- has no earlier moment to name. The export
    # always answers an ``updated`` member, and neither an invented
    # modification date nor an empty timestamp is an honest answer for such a
    # row, so the moment the export looked at it is answered instead (#1284)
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

        The features are the entries of the generic model in mptt preorder
        first and, after them, the legacy layers which no entry mirrors; a
        mirrored layer is not answered twice. ``request`` is the request of
        the export which builds the absolute ids; its user is the viewer the
        per-entry service decisions are asked for. Asked without a request,
        the caller is the trusted internal path -- a test, a script, an
        export of a document the caller already holds -- and the document
        answers complete, like the fixtures export it. ``checker`` is that
        viewer's shared ``ObjectPermissionChecker`` -- the caller which
        exports to a request loads the guardian grants once and passes it
        here, so the entries of one document never re-load them per row.
        """
        # MPTT preorder preserves sibling order without loading ancestors at an
        # arbitrary fixed depth. Folder segments are viewer-compatible indexes.
        entries = sorted(self.entries.all(),
                         key=lambda entry: (entry.mptt_tree_id, entry.mptt_lft))
        mirrored_layers = {
            entry.layer_id for entry in entries if entry.layer_id}
        layers = sorted(
            (layer for layer in self.map_context_layers.all()
             if layer.pk not in mirrored_layers),
            key=lambda layer: (layer.mptt_tree_id, layer.mptt_lft))

        # one counter per parent answers the flat folder paths of the merged
        # document; the roots of both kinds consume their indexes from one
        # shared counter, so no entry and no legacy layer ever answer the
        # same folder string -- which would nest them into each other on a
        # re-import -- while the two primary key spaces stay apart by the
        # kind in the parent key
        root_key = ('root',)
        sibling_counts = {}
        folders, features = {}, []
        for entry in entries:
            key = root_key if entry.mptt_parent_id is None \
                else ('entry', entry.mptt_parent_id)
            index = _sibling_index(sibling_counts, key)
            folder = f"{folders.get(key, '')}/{index}"
            folders[('entry', entry.pk)] = folder
            features.append(entry.as_ows_feature(
                request=request, folder=folder, checker=checker))
        for layer in layers:
            key = root_key if layer.mptt_parent_id is None \
                else ('layer', layer.mptt_parent_id)
            index = _sibling_index(sibling_counts, key)
            folder = f"{folders.get(key, '')}/{index}"
            folders[('layer', layer.pk)] = folder
            features.append(layer.as_ows_feature(
                request=request, folder=folder, checker=checker))

        profiles = [
            "http://www.opengis.net/spec/owc-geojson/1.0/req/core"]
        profiles.extend(sorted({
            offering['code']
            for feature in features
            for offering in feature['properties'].get('offerings', [])}))

        # mandatory attributes
        ows_context = {
            "type": "FeatureCollection",
            "id": context_iri(self, request),
            "properties": {
                "title": self.title,
                "lang": self.language,
                **history_properties(self),
                "links": {
                    "profiles": profiles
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

    @classmethod
    @transaction.atomic
    def from_ows_context(cls, document, created_by=None):
        """The map context of an OWS Context GeoJSON document (#1284).

        The inverse of ``as_ows_context``: a document which is refused for one
        feature is refused wholly and nothing is persisted, an accepted
        document persists every feature as an entry with its offerings and
        operations, its hierarchy rebuilt from the ``folder`` paths in
        document order. The importer creates a new map context -- the
        document's ``id`` names the foreign document, not a row of this
        installation -- and it never calls out to the network, never touches
        the registry records behind other contexts and never authors a
        metadata relation: an external offering is kept exactly as the
        document names it. ``created_by`` is the author the history records.

        A feature without an id is minted a stable urn on import, never on a
        later export; a duplicated or non-textual id could never be answered
        back stably and refuses the document as a whole. Every other
        unrecognized attribute of a feature is kept verbatim in the extension
        payload.

        This is the model-level entry point of the import. The routes of
        ``MrMap/urls.py`` answer the export only -- ``ows-context-detail`` and
        ``ows-context-identifier-detail`` are reads -- so the route which
        POSTs a document is follow-up work of this series; it belongs beside
        the map context's own write decisions, on ``MapContextViewSet`` of
        the ``mapcontexts`` resource in ``registry/urls.py``, which already
        owns the create, edit and delete permissions of a context.
        """
        if not isinstance(document, dict):
            raise ValidationError(
                'an OWS Context document must be a JSON object.')
        features = document.get('features')
        if not isinstance(features, list):
            raise ValidationError(
                'an OWS Context document must carry a features list.')

        doc_props = document.get('properties') or {}
        map_context = cls(
            title=_imported_text(document.get('title'))
            or _imported_text(doc_props.get('title'))
            or 'imported map context',
            abstract=_imported_text(doc_props.get('subtitle')),
            language=doc_props.get('lang')
            if doc_props.get('lang') in ('de', 'en') else 'en',
        )
        map_context._change_reason = 'imported an OWS Context document'
        map_context._history_user = created_by
        map_context.save()

        # the grouping is normalized exactly as ows-lib normalizes it: a
        # feature's folder names its own hierarchical position, so the
        # feature of folder "/a/b" nests into the group "/a". A group no
        # feature describes is persisted as a folder entry of its own, as the
        # frontend's normalization synthesizes one, and a second feature
        # claiming a claimed folder nests inside the first rather than being
        # dropped. The tree order of the document becomes the tree order of
        # the entries.
        root = _ImportedFolderNode('')
        for index, feature in enumerate(features):
            _add_imported_feature(root, feature, index)

        seen_ids = set()

        def descend(node, parent):
            if node.feature is None:
                entry = map_context._create_imported_folder(node.key, parent)
            else:
                entry = map_context._create_imported_entry(
                    *node.feature, parent, seen_ids)
            for child in node.children:
                descend(child, entry)

        for child in root.children:
            descend(child, None)
        return map_context

    def _create_imported_folder(self, title, parent):
        """The entry of a group the document names but does not describe"""
        entry = MapContextEntry(
            map_context=self,
            title=_imported_text(title) or 'folder',
        )
        if parent is None:
            entry.insert_at(None)
        else:
            entry.insert_at(parent, position='last-child')
        return entry

    def _create_imported_entry(self, feature, index, parent, seen_ids):
        """One imported feature as an entry row inserted into the tree"""
        if not isinstance(feature, dict):
            raise ValidationError(
                f'The feature at position {index} is not an object.')
        properties = feature.get('properties')
        if not isinstance(properties, dict):
            raise ValidationError(
                f'The feature at position {index} carries no properties object.')
        identifier = _imported_id(feature, index, seen_ids)

        resource = feature.get('resource')
        if resource is not None and not isinstance(resource, str):
            raise ValidationError(
                f'The resource of the feature at position {index} is not '
                'a string.')
        links = properties.get('links')
        if links is not None and not isinstance(links, (dict, list)):
            raise ValidationError(
                f'The links of the feature "{identifier}" are not an object.')

        entry = MapContextEntry(
            map_context=self,
            title=_imported_text(properties.get('title')) or '',
            description=_imported_text(properties.get('abstract')),
            resource_uri=resource or '',
            identifier=identifier,
            layer_scale_min=_imported_scale(
                properties.get('minscaledenominator'), identifier),
            layer_scale_max=_imported_scale(
                properties.get('maxscaledenominator'), identifier),
            links_payload=links if links is not None else {},
            extension_payload=_extension_of(properties, _ENTRY_RECOGNIZED),
        )
        # the tree place comes from the normalized grouping, not from the
        # feature's own folder string: a known parent nests the entry as its
        # next child, a root of the document appends to the roots
        if parent is None:
            entry.insert_at(None)
        else:
            entry.insert_at(parent, position='last-child')

        for sort_order, offering in enumerate(properties.get('offerings') or []):
            self._import_offering(entry, offering, identifier, sort_order)
        return entry

    def _import_offering(self, entry, offering, identifier, sort_order):
        """One imported offering member as a row below ``entry``"""
        if not isinstance(offering, dict):
            raise ValidationError(
                f'The offering at position {sort_order} of the feature '
                f'"{identifier}" is not an object.')
        code = _imported_text(offering.get('code'))
        if not code:
            raise ValidationError(
                f'The offering at position {sort_order} of the feature '
                f'"{identifier}" carries no code.')
        offering_type, token = _import_offering_type(code)
        for key in ('styles', 'operations'):
            if key in offering and not isinstance(offering[key], list):
                raise ValidationError(
                    f'The {key} of the offering "{code}" of the feature '
                    f'"{identifier}" are not a list.')
        resource_uri = offering.get('resource_uri')
        if resource_uri is not None and not isinstance(resource_uri, str):
            raise ValidationError(
                f'The resource_uri of the offering "{code}" of the feature '
                f'"{identifier}" is not a string.')
        row = MapContextOffering.objects.create(
            entry=entry,
            offering_type=offering_type,
            offering_type_token=token,
            resource_uri=resource_uri or '',
            styles_payload=offering.get('styles') or [],
            extension_payload=_extension_of(offering, _OFFERING_RECOGNIZED),
        )
        for operation_sort, operation in enumerate(offering.get('operations') or []):
            self._import_operation(row, operation, code, identifier,
                                   operation_sort)

    def _import_operation(self, offering, operation, code, identifier,
                          sort_order):
        """One imported operation member as a row below ``offering``"""
        if not isinstance(operation, dict):
            raise ValidationError(
                f'The operation at position {sort_order} of the offering '
                f'"{code}" of the feature "{identifier}" is not an object.')
        token = _imported_text(operation.get('code'))
        if not token:
            raise ValidationError(
                f'The operation at position {sort_order} of the offering '
                f'"{code}" of the feature "{identifier}" carries no code.')
        method = _imported_text(operation.get('method'))
        if not method:
            raise ValidationError(
                f'The operation "{token}" of the offering "{code}" of the '
                f'feature "{identifier}" carries no method.')
        if 'headers' in operation:
            # an imported headers object may carry credentials of the caller;
            # the document is refused instead of a silent redaction, so the
            # caller learns that its document carried headers
            raise ValidationError(
                f'The operation "{token}" of the offering "{code}" of the '
                f'feature "{identifier}" carries headers, which must not '
                'travel with a document.')
        raw_href = operation.get('href')
        if raw_href is not None and not isinstance(raw_href, str):
            raise ValidationError(
                f'The href of the operation "{token}" of the offering '
                f'"{code}" of the feature "{identifier}" is not a string.')
        href = _imported_text(raw_href)
        content = operation.get('content') or {}
        if not isinstance(content, dict):
            raise ValidationError(
                f'The content of the operation "{token}" of the offering '
                f'"{code}" of the feature "{identifier}" is not an object.')
        # the content member travels verbatim, whether the document names its
        # payload by reference with a via link or carries it inline: an
        # unsupported execution is no reason to refuse a compliant payload
        # (#1284)
        if 'via' in content and not isinstance(content.get('via'), dict):
            raise ValidationError(
                f'The via reference of the operation "{token}" of the '
                f'offering "{code}" of the feature "{identifier}" is not an '
                'object.')
        MapContextOperation.objects.create(
            offering=offering,
            operation=_import_operation_code(token),
            operation_token=token,
            method=_import_method(method),
            method_token=method,
            href=href or '',
            type=operation.get('type') or '',
            params=operation.get('params') or {},
            content=content,
            active=bool(operation.get('active', True)),
            sort_order=sort_order,
        )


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


#: header names whose values must never be persisted with an operation: an
#: imported OWS document may carry a ``headers`` object of its upstream call
#: and those values are credentials of the importer, not public attributes of
#: the offering (#1283, security redaction rules of docs/ows-context-interoperability.md)
SENSITIVE_HEADER_NAMES = frozenset({
    "authorization", "cookie", "proxy-authorization", "set-cookie",
    "x-api-key", "apikey", "proxy-connection",
})


def validate_operation_headers(headers):
    """Reject operation headers carrying credential material."""
    if not isinstance(headers, dict):
        raise ValidationError(
            _("operation headers must be an object of header name and value."))
    for name in headers:
        if isinstance(name, str) and name.strip().lower() in SENSITIVE_HEADER_NAMES:
            raise ValidationError(
                _("header '%(name)s' must not be stored with an operation.")
                % {"name": name})


class MapContextEntry(Node):
    """One resource of a map context, independent of any one OGC service.

    An entry is the resource level of an OWS Context feature: a registered
    ``Layer`` or ``FeatureType``, an external resource identified only by its
    ``resource_uri``, or a generic extension. The protocol bindings live in
    the entry's :class:`MapContextOffering` records, so a resource is never
    required to carry a WMS or WFS foreign key and no generic foreign key or
    implicit metadata relation is involved (#1283).
    """
    map_context = models.ForeignKey(
        to=MapContext,
        on_delete=models.CASCADE,
        related_name='entries',
        related_query_name='entry')
    title = models.CharField(
        max_length=1000,
        blank=True,
        default="",
        verbose_name=_("title"),
        help_text=_("an identifying name for this map context entry"))
    description = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        verbose_name=_("description"),
        help_text=_("a short description for this map context entry"))
    layer = models.ForeignKey(
        to=Layer,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="map_context_entries",
        related_query_name="map_context_entry",
        verbose_name=_("layer"),
        help_text=_(
            "the registered layer this entry describes, if it is a "
            "registered resource."))
    feature_type = models.ForeignKey(
        to=FeatureType,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="map_context_entries",
        related_query_name="map_context_entry",
        verbose_name=_("feature type"),
        help_text=_(
            "the registered feature type this entry describes, if it is a "
            "registered resource."))
    dataset_metadata = models.ForeignKey(
        to=DatasetMetadataRecord,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="map_context_entries",
        related_query_name="map_context_entry",
        verbose_name=_("Dataset Metadata"),
        help_text=_(
            "the verified dataset metadata this entry's resource originates "
            "from. Provenance is never derived from the membership alone."))
    resource_uri = models.CharField(
        max_length=1024,
        blank=True,
        default="",
        verbose_name=_("resource uri"),
        help_text=_(
            "the IRI identifying an external resource this entry describes, "
            "when it is not a registered record."))
    identifier = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name=_("identifier"),
        help_text=_(
            "the stable identifier of the resource as it was imported, e.g. "
            "the id of an imported OWS Context feature."))
    layer_scale_min = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("scale minimum value"),
        help_text=_(
            "minimum scale denominator of this entry's offerings. None value "
            "means no restriction."))
    layer_scale_max = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("scale maximum value"),
        help_text=_(
            "maximum scale denominator of this entry's offerings. None value "
            "means no restriction."))
    extension_payload = models.JSONField(
        default=dict,
        blank=True,
        verbose_name=_("extension payload"),
        help_text=_(
            "attributes of this entry an importer did not recognize, stored "
            "verbatim so they travel back out on export."))
    #: The ``properties.links`` member of the imported feature, stored
    #: verbatim: its relation types and its ``via`` reference name external
    #: documents which are not registered records and could not be derived
    #: from anything else (#1284).
    links_payload = models.JSONField(
        default=dict,
        blank=True,
        verbose_name=_("links payload"),
        help_text=_(
            "the links of this entry as imported, stored verbatim, including "
            "the via reference of a by reference content."))

    change_log = HistoricalRecords(
        related_name="change_logs",
    )
    objects = MapContextEntryManager()

    def __str__(self):
        return f"{self.title}"

    @property
    def folder_name(self) -> str:
        if self.is_root_node:
            return f"/{self.id}"
        else:
            return f"{self.mptt_parent.folder_name}/{self.id}"

    @property
    def updated(self) -> datetime:
        history = latest_history(self)
        return history.history_date if history else None

    def as_ows_feature(self, request=None, folder=None, checker=None) -> dict:
        """The OWS Context GeoJSON feature of this entry (#1284).

        An entry is answered whatever its bindings are: a resource which the
        viewer may not see, or which no renderer can draw, is preserved with
        an explicit degraded marker, never dropped. Imported payloads -- the
        links, the unrecognized attributes, the offering styles and the
        operation ``href``s -- travel back out verbatim; only the ``href``s of
        operations of registered records are derived, exactly as the legacy
        offerings of :class:`MapContextLayer` derive theirs. ``request`` and
        ``checker`` are the request of the export and the viewer's shared
        ``ObjectPermissionChecker``, as in ``MapContextLayer.as_ows_feature``.
        """
        ows_feature = {
            "type": "Feature",
            "geometry": None,
            "id": _entry_feature_id(self),
            "properties": {
                "title": self.title,
                **history_properties(self),
            }
        }

        # optional attributes
        if self.description:
            ows_feature["properties"].update({"abstract": self.description})
        if self.layer_scale_min is not None:
            ows_feature["properties"].update(
                {"minscaledenominator": self.layer_scale_min})
        if self.layer_scale_max is not None:
            ows_feature["properties"].update(
                {"maxscaledenominator": self.layer_scale_max})
        if self.resource_uri:
            ows_feature["resource"] = self.resource_uri
        if self.links_payload:
            ows_feature["properties"]["links"] = self.links_payload
        # what the importer did not recognize is answered back untouched; the
        # recognized members above keep precedence, they were stored for it
        for key, value in (self.extension_payload or {}).items():
            ows_feature["properties"].setdefault(key, value)
        ows_feature["properties"]["folder"] = (
            folder if folder is not None else self.folder_name)

        offerings, degraded = [], False
        for offering in self.offerings.all():
            if _entry_offering_viewable(self, offering, request, checker):
                offerings.append(_offering_as_ows(self, offering))
            else:
                # the entry of a service the viewer may not read keeps its
                # place in the hierarchy and names why it has no offerings
                degraded = True
        if offerings:
            ows_feature["properties"]["offerings"] = offerings
        if degraded:
            ows_feature["properties"]["degraded"] = DEGRADED_ACCESS

        return ows_feature


def _sibling_index(sibling_counts: dict, parent) -> int:
    """The next sibling index of one parent of the merged document.

    The entries and the legacy layers are exported as one list, so both kinds
    consume their indexes from the same counter; their primary key spaces are
    kept apart by the kind in the parent key, the shared roots by a shared
    root key.
    """
    index = sibling_counts.get(parent, 0)
    sibling_counts[parent] = index + 1
    return index


def _entry_feature_id(entry) -> str:
    """The stable id the export answers for one entry.

    The stored identifier of an import is answered verbatim; a row which was
    never imported answers with a generated urn built from its own key, so
    the id of an entry survives save/reopen unchanged and is never minted
    anew on export (#1284).
    """
    if entry.identifier:
        return entry.identifier
    return f"urn:mrmap:mapcontextentry:{entry.pk}"


def _entry_offering_viewable(entry, offering, request, checker) -> bool:
    """Whether the viewer of an export receives ``offering``'s bindings.

    The records an offering reaches over -- the entry's own registered record
    and the selection layers of its operations -- name upstream services
    whose operation URLs travel in the document; they are asked over with the
    services' own view permissions, the same decision as the detail routes of
    those services and as ``MapContextLayer._ows_layer_viewable`` made for the
    legacy layers (#1281, #1284). Asked without a request user -- the trusted
    internal path of the model-level export, a test or a script -- there is no
    viewer to gate against and the offering answers complete; the view-gated
    answer is the OWS view's, which always carries the request's user, the
    anonymous database user among them.
    """
    user = getattr(request, "user", None)
    if user is None:
        return True
    for record in (entry.layer, entry.feature_type,
                   *(operation.selection_layer
                     for operation in offering.operations.all())):
        service = record.service if record else None
        if service is None:
            # nothing is protected on a row without a service
            continue
        if not allowed(
                user,
                f"{service._meta.app_label}.view_{service._meta.model_name}",
                service, checker=checker):
            return False
    return True


def _offering_as_ows(entry, offering) -> dict:
    """One offering row as the offering member of an OWS Context feature."""
    ows_offering = {"code": offering.offering_type_token}
    if offering.resource_uri:
        ows_offering["resource_uri"] = offering.resource_uri
    operations = [_operation_as_ows(entry, offering, operation)
                  for operation in offering.operations.all()]
    if operations:
        ows_offering["operations"] = operations
    if offering.styles_payload:
        # imported styles answer exactly as they came in
        ows_offering["styles"] = offering.styles_payload
    elif offering.style_id:
        # a registered style is one style, the default of the offering
        ows_offering["styles"] = [{
            "name": offering.style.name,
            "title": offering.style.title,
            "default": True,
        }]
    for key, value in (offering.extension_payload or {}).items():
        ows_offering.setdefault(key, value)
    return ows_offering


def _operation_as_ows(entry, offering, operation) -> dict:
    """One operation row as an operation member of an OWS Context offering.

    A stored ``href`` is answered verbatim; only an operation of registered
    records without a stored ``href`` derives its upstream url now. Headers
    never travel with the document: they are storage-side attributes whose
    credential values the model already refuses.
    """
    ows_operation = {
        "code": operation.operation_token,
        "method": operation.method_token,
    }
    href = operation.href or _derived_operation_href(
        entry, offering, operation)
    if href:
        ows_operation["href"] = href
    if operation.type:
        ows_operation["type"] = operation.type
    if operation.params:
        ows_operation["params"] = operation.params
    if operation.content:
        ows_operation["content"] = operation.content
    ows_operation["active"] = operation.active
    return ows_operation


def _derived_operation_href(entry, offering, operation) -> str:
    """The upstream url of an operation of registered records.

    Registered records store no operation url; it is derived from the bound
    record exactly as ``rendering_offering`` and ``selection_offering``
    derive theirs for the legacy layers (#1284). An operation which names
    neither a derived operation nor a bound record answers no url -- an
    external resource keeps the ``href`` it was imported with and is never
    routed through the registry. A bound record which cannot answer the
    operation at all -- a layer which is not queryable, a service without
    the operation url -- answers no url either: the export documents what
    the records can answer and never breaks on one unrenderable row.
    """
    try:
        if operation.operation == int(OGCOperationEnum.GET_FEATURE_INFO):
            return _derived_get_feature_info_href(entry, operation)
        if operation.operation == int(OGCOperationEnum.GET_MAP):
            return _derived_get_map_href(entry, offering)
        if operation.operation == int(OGCOperationEnum.GET_FEATURE):
            return _derived_get_feature_href(entry)
    except (LayerNotQueryable, OperationNotSupported, IndexError,
            WebMapServiceOperationUrl.DoesNotExist):
        return ""
    return ""


def _derived_get_feature_info_href(entry, operation) -> str:
    """The upstream GetFeatureInfo url of the operation's selection layer."""
    selection_layer = operation.selection_layer or entry.layer
    if selection_layer is None:
        return ""
    return selection_layer.get_feature_info_url(format=IMAGE_PNG)


def _derived_get_map_href(entry, offering) -> str:
    """The upstream GetMap url of the entry's layer with the offering's style."""
    if entry.layer is None:
        return ""
    style = offering.style if offering.style_id else None
    return entry.layer.get_map_url(format=IMAGE_PNG, style=style)


def _derived_get_feature_href(entry) -> str:
    """The upstream GetFeature url of the entry's feature type's service.

    The answer comes from the prefetch the export view installs whenever the
    rows are loaded for a document and falls back to the url rows themselves.
    """
    if entry.feature_type is None or entry.feature_type.service_id is None:
        return ""
    urls = getattr(
        entry.feature_type.service,
        "prefetched_get_feature_operation_url", None)
    if urls is None:
        urls = WebFeatureServiceOperationUrl.objects.filter(
            service=entry.feature_type.service,
            operation=int(OGCOperationEnum.GET_FEATURE),
            method=int(HttpMethodEnum.GET))
    return urls[0].url if urls else ""


class MapContextOffering(models.Model):
    """A protocol binding of a :class:`MapContextEntry` (#1283).

    The offering carries the offering type code of the OWS Context GeoJSON
    profile; the exact identifier it was stored with travels in
    ``offering_type_token``, so an unrecognized profile or extension code
    survives save/reopen unchanged.
    """
    entry = models.ForeignKey(
        to=MapContextEntry,
        on_delete=models.CASCADE,
        related_name="offerings",
        related_query_name="offering")
    offering_type = models.IntegerField(
        choices=OWSOfferingTypeEnum.choices,
        default=OWSOfferingTypeEnum.EXTENSION,
        verbose_name=_("offering type"),
        help_text=_("the recognized offering type code of this offering."))
    offering_type_token = models.CharField(
        max_length=512,
        verbose_name=_("offering type token"),
        help_text=_(
            "the exact offering type identifier this offering was stored "
            "with, even when it is not one of the known profile codes."))
    resource_uri = models.CharField(
        max_length=1024,
        blank=True,
        default="",
        verbose_name=_("resource uri"),
        help_text=_(
            "the IRI of the resource as the offering addresses it."))
    style = models.ForeignKey(
        to=Style,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="map_context_offerings",
        related_query_name="map_context_offering",
        verbose_name=_("style"),
        help_text=_("the registered style to render this offering with."))
    styles_payload = models.JSONField(
        default=list,
        blank=True,
        verbose_name=_("styles payload"),
        help_text=_(
            "the styles of this offering as imported, stored verbatim for "
            "offerings whose styles are not registered records."))
    extension_payload = models.JSONField(
        default=dict,
        blank=True,
        verbose_name=_("extension payload"),
        help_text=_(
            "attributes of this offering an importer did not recognize, "
            "stored verbatim so they travel back out on export."))

    change_log = HistoricalRecords(
        related_name="change_logs",
    )
    objects = MapContextOfferingManager()

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                name="%(app_label)s_%(class)s_token_known_only",
                condition=(
                    Q(offering_type=int(OWSOfferingTypeEnum.EXTENSION))
                    | Q(offering_type_token__in=[
                        member.label for member in OWSOfferingTypeEnum
                        if member != OWSOfferingTypeEnum.EXTENSION])),
            ),
        ]

    def __str__(self):
        return f"{self.offering_type_token}"


class MapContextOperation(models.Model):
    """One operation of a :class:`MapContextOffering` (#1283).

    The recognized operation and method are persisted through the shared
    service enums; the original protocol tokens travel in ``operation_token``
    and ``method_token``, so values the enums do not know survive a round
    trip. ``headers`` is validated to never persist credential material, on
    the ordinary write path as well as through ``full_clean()``.
    """
    offering = models.ForeignKey(
        to=MapContextOffering,
        on_delete=models.CASCADE,
        related_name="operations",
        related_query_name="operation")
    selection_layer = models.ForeignKey(
        to=Layer,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="map_context_operations",
        related_query_name="map_context_operation",
        verbose_name=_("selection layer"),
        help_text=_(
            "the registered layer whose records answer this operation, when "
            "the offering selects a layer other than the one the entry "
            "renders. Null when the operation selects nothing or repeats "
            "the entry's own layer."))
    operation = models.IntegerField(
        choices=OGCOperationEnum.choices,
        null=True,
        blank=True,
        verbose_name=_("operation"),
        help_text=_("the recognized name of this operation, if any."))
    operation_token = models.CharField(
        max_length=255,
        verbose_name=_("operation token"),
        help_text=_(
            "the exact operation name this operation was stored with, even "
            "when it is not a known OGC operation."))
    method = models.IntegerField(
        choices=HttpMethodEnum.choices,
        null=True,
        blank=True,
        verbose_name=_("method"),
        help_text=_("the recognized http method of this operation, if any."))
    method_token = models.CharField(
        max_length=32,
        verbose_name=_("method token"),
        help_text=_(
            "the exact http method this operation was stored with."))
    href = models.CharField(
        max_length=2048,
        blank=True,
        default="",
        verbose_name=_("href"),
        help_text=_(
            "the operation url as the offering addresses it. Empty for "
            "operations of registered records, whose url is derived from the "
            "record at export time."))
    type = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name=_("type"),
        help_text=_("the media type this operation answers with."))
    params = models.JSONField(
        default=dict,
        blank=True,
        verbose_name=_("params"),
        help_text=_("additional query parameters of this operation."))
    headers = models.JSONField(
        default=dict,
        blank=True,
        validators=[validate_operation_headers],
        verbose_name=_("headers"),
        help_text=_(
            "safe header attributes of this operation. Credential headers "
            "are rejected."))
    content = models.JSONField(
        default=dict,
        blank=True,
        verbose_name=_("content"),
        help_text=_(
            "the inline content of this operation or its reference as "
            "imported, e.g. the ``via`` link of a by-reference content."))
    active = models.BooleanField(
        default=True,
        verbose_name=_("active"),
        help_text=_("should a viewer offer this operation?"))
    sort_order = models.IntegerField(
        default=0,
        verbose_name=_("sort order"),
        help_text=_("the order of this operation within its offering."))

    change_log = HistoricalRecords(
        related_name="change_logs",
    )
    objects = MapContextOperationManager()

    class Meta:
        ordering = ["sort_order", "pk"]

    def __str__(self):
        return f"{self.operation_token} ({self.method_token})"

    def save(self, *args, **kwargs):
        # the header redaction rule must hold on the plain ORM write path,
        # not only where a form calls full_clean() (#1283)
        self.full_clean()
        return super(MapContextOperation, self).save(*args, **kwargs)


# the feature properties the importer knows and stores in their own column;
# everything else of a feature is kept verbatim in the extension payload and
# the export must not derive these keys from it
_ENTRY_RECOGNIZED = frozenset({
    'title', 'abstract', 'folder', 'minscaledenominator',
    'maxscaledenominator', 'links', 'offerings',
    # recognized but intentionally not stored: the context and the history
    # rows own these values for an imported context
    'updated', 'authors', 'degraded',
})
_OFFERING_RECOGNIZED = frozenset({
    'code', 'resource_uri', 'styles', 'operations',
})


def _imported_id(feature: dict, index: int, seen: set) -> str:
    """The stored identifier of one imported feature.

    The id is answered verbatim on export, so it is stored on import: a
    document which omits it -- the OWS Context core leaves the id optional --
    is minted a stable urn right here, never on a later export. A non-textual
    or duplicated id could never be answered back stably, so the document is
    refused as a whole instead of being silently repaired (#1284).
    """
    identifier = feature.get('id')
    if identifier is None or (
            isinstance(identifier, str) and not identifier.strip()):
        return uuid4().urn
    if not isinstance(identifier, str):
        raise ValidationError(
            f'The id of the feature at position {index} is not a string.')
    if identifier in seen:
        raise ValidationError(
            f'The id "{identifier}" is carried by more than one feature.')
    seen.add(identifier)
    return identifier


def _imported_text(value) -> str:
    """The usable text of an imported member, or an empty string"""
    return value.strip() if isinstance(value, str) else ''


def _imported_scale(value, identifier: str):
    """The scale denominator of an imported member"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or value < 0:
        raise ValidationError(
            f'The scale denominator of the feature "{identifier}" is not '
            'a positive number.')
    return value


def _extension_of(member: dict, recognized) -> dict:
    """The unrecognized members of one imported feature or offering"""
    return {key: value for key, value in member.items()
            if key not in recognized}


class _ImportedFolderNode:
    """One group of the grouping an imported document describes.

    Mirrors the folder normalization of ``frontend/src/ows-lib/OwsContext/
    folders.ts``, the platform's authoritative reading of the optional
    ``folder`` member (OGC 14-055r2, 7.1.2.19): a feature's folder names its
    own hierarchical position, groups may go undescribed by any feature and
    the segment names carry no meaning beyond their order.
    """
    __slots__ = ('key', 'children', 'feature')

    def __init__(self, key):
        #: the segment naming this group, or the anonymous marker of a
        #: feature which names no folder at all
        self.key = key
        #: the groups below this one, in the order the document gave them
        self.children = []
        #: ``(feature, document index)`` of the feature describing this
        #: group, or None when the document only names the group
        self.feature = None


def _add_imported_feature(root, feature, index):
    """Insert one imported feature into the folder nodes, as ows-lib does.

    The feature of folder "/a/b" nests into the group "/a"; a feature which
    names no folder becomes a root of its own. A second feature claiming an
    already described folder nests inside the first rather than being lost.
    Malformed features are inserted anonymously and refused where the rows
    are written, which keeps the refusal message of the feature intact.
    """
    folder = (feature.get('properties') or {}).get('folder') \
        if isinstance(feature, dict) else None
    segments = [segment for segment in folder.split('/') if segment] \
        if isinstance(folder, str) else []
    if not segments:
        # a feature without a folder is a root of its own, keyed so no two
        # of them ever claim one node -- as ows-lib's anonymous prefix does
        segments = [f'\x00{index}']
    node = root
    for segment in segments:
        child = next((c for c in node.children if c.key == segment), None)
        if child is None:
            child = _ImportedFolderNode(segment)
            node.children.append(child)
        node = child
    if node.feature is None:
        node.feature = (feature, index)
    else:
        claimed = _ImportedFolderNode(f'\x00{index}')
        claimed.feature = (feature, index)
        node.children.append(claimed)


def _import_offering_type(code: str):
    """``(offering_type, token)`` for one imported offering code.

    A known profile code maps to its enumeration value; any other code is a
    conformant extension and is stored as such with its verbatim token
    (#1284).
    """
    known = {profile.label: int(profile) for profile in OWSOfferingTypeEnum}
    if code in known:
        return known[code], code
    return int(OWSOfferingTypeEnum.EXTENSION), code


def _import_operation_code(token: str):
    """The recognized operation value for one imported code, or None.

    The enums know no extension member; an operation they do not name simply
    answers no recognized value and travels wholly in its verbatim token.
    """
    known = {operation.label: int(operation)
             for operation in OGCOperationEnum}
    return known.get(token)


def _import_method(method: str) -> int:
    """The stored http method for one imported method member"""
    known = {member.label.lower(): int(member)
             for member in HttpMethodEnum}
    return known.get(method.lower(), int(HttpMethodEnum.GET))
