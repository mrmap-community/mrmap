"""The access points of the DCAT graph: ``dcat:Distribution`` and ``dcat:DataService``.

#1900 closes the gap #1898 left open: a dataset of the catalogue was a
description without a way to the data. This module derives the access points
of one exportable dataset record from the services the registry actually
delivers it through, so the graph of :mod:`registry.dcat.graph` can name
where and how the public gets the data.

Design rules, the same the graph holds:

* **One selection**: the relation rows are the rows of the coupling policy
  which evidence the record right now -- curated rows and imported rows
  delivering through a live element, the answer of
  :func:`registry.querys.dcat.delivering_relations`. The derivation decides
  nothing of its own; a record which
  :meth:`registry.querys.dcat.DcatRecordQuerySet.exportable` answers is a
  record this module answers access points for, and one it answers none for
  says so through a diagnostic of the graph.
* **MrMap URLs only**: every access URL and endpoint URL of the graph is a
  route of *this* deployment below its ``MRMAP_DCAT_BASE_URL`` -- the
  security proxy routes of ``MrMap/urls.py``, which authorize the request
  when it arrives. An upstream URL is never published: it can carry
  credentials in its query, point at a host the public may not reach, or
  name ``localhost`` of the harvesting machine. The proxy is the platform's
  own answer to all three.
* **A download is a file**: ``dcat:downloadURL`` is emitted for a genuine
  file the model holds a persisted URL for and nothing else. A WMS
  capabilities document, an HTML viewer and an ATOM feed whose manifest
  expands to hundreds of tile URLs are access points, never downloads. This
  base holds no such file for a dataset record, so the derivation answers
  none -- an empty answer beats an invented one.
* **Nothing is requested**: deriving an access point reads persisted
  columns only. No GetMap, no GetFeature, no GetCapabilities and no ATOM
  tile expansion happens while a catalogue is serialised; the client
  performs the request itself against the proxy, where permissions apply.
* **Format and media type are the model's**: the media type of a feature
  type is its persisted ``output_formats``, the media type of a layer the
  persisted mime types of its service's GetMap operation URLs. An unknown
  format stays unknown; the term is omitted and reported.
* **Rights are the record's**: a distribution carries the licence and the
  access constraints of its dataset record, the one authoritative licence
  of the model. A per-distribution licence which the model does not hold is
  never assumed to differ from it.
"""
from dataclasses import dataclass, field
from typing import Optional

from django.urls import reverse

from registry.querys.dcat import delivering_relations
from registry.settings import (
    MRMAP_DCAT_ATOM_PUBLISHED,
    MRMAP_DCAT_OGC_API_FEATURES_PUBLISHED,
)

#: the OGC protocols a distribution of the registry is served by; the
#: ``dcterms:format`` of a distribution is one of these plus the version
#: label of the delivering service
WMS_PROTOCOL = "OGC:WMS"
WFS_PROTOCOL = "OGC:WFS"

#: the URL names of the security proxy routes of ``MrMap/urls.py`` which
#: serve the public half of the registry and nothing else: the operations
#: of a whole service and the capabilities document of one element
WMS_SERVICE_ROUTE = "wms-operation"
WFS_SERVICE_ROUTE = "wfs-operation"
WMS_LAYER_ROUTE = "wms-layer-capabilities"
WFS_FEATURE_TYPE_ROUTE = "wfs-featuretype-capabilities"


class DcatDistributionError(Exception):
    """A distribution gate is on for access points the base cannot derive.

    Raised when a deployment turns on the ATOM or OGC API Features gate
    although this base holds neither the published ATOM services of #1889
    (on the resolver of #1887, migration #1893) nor an authorized OGC API
    Features endpoint: an access point is never emitted for a service the
    registry does not hold.
    """


@dataclass(frozen=True)
class DcatDataService:
    """One ``dcat:DataService``: the OGC service behind access points.

    Attributes:
        identifier (str): the stable identity of the node -- the service
            kind and its primary key. The graph derives the node's IRI from
            it, so several datasets served by one service share one node.
        title (str): the persisted title of the service, or its name.
        endpoint_url (str): ``dcat:endpointURL`` -- the proxy route of the
            service, the only endpoint the public may use.
        protocol (str): the OGC protocol of the service (:data:`WMS_PROTOCOL`
            or :data:`WFS_PROTOCOL`).
        version (str): the persisted version label of the service, e.g.
            ``1.3.0``, or ``None``.
    """

    identifier: str
    title: str
    endpoint_url: str
    protocol: str
    version: Optional[str] = None

    def key(self):
        return self.identifier


@dataclass(frozen=True)
class DcatDistribution:
    """One ``dcat:Distribution`` of one dataset record.

    Attributes:
        identifier (str): the stable identity of the node -- the kind of
            the access point with the primary key of the delivering object,
            so the distributions of a dataset are stable across runs and a
            dataset can hold several of them.
        title (str): the label of what is accessed, from the persisted
            title, name or identifier of the element, or ``None``.
        access_url (str): ``dcat:accessURL`` -- the proxy route which
            authorizes and serves the request.
        protocol (str): the OGC protocol of the access point.
        version (str): the persisted version label of the delivering
            service, the ``dcterms:format`` detail, or ``None``.
        media_type (str): ``dcat:mediaType`` of the response, or ``None``
            when the registry does not hold one.
        description (str): ``dcterms:description`` from the persisted
            abstract of the element, or ``None``.
        download_url (str): ``dcat:downloadURL`` of a genuine file, else
            ``None``. Never a capabilities document, never a viewer.
        data_service (DcatDataService): the service this access point is
            served by, for ``dcat:accessService``.
        licence: the persisted ``Licence`` of the dataset record, or
            ``None``.
        rights (str): ``dcterms:rights`` of this access point, from the
            persisted access constraints of the record, or ``None``.
    """

    identifier: str
    title: str
    access_url: str
    protocol: str
    version: Optional[str] = None
    media_type: Optional[str] = None
    description: Optional[str] = None
    download_url: Optional[str] = None
    data_service: Optional[DcatDataService] = field(default=None, compare=False)
    licence: object = field(default=None, compare=False)
    rights: Optional[str] = None

    def key(self):
        return self.identifier


class DcatDistributionBuilder:
    """Derives the access points of exportable dataset records.

    The builder is the only place which turns a live coupling into an
    access point; the graph asks it and maps the answer, it decides nothing
    about services itself.

    Args:
        base_url (str): the public origin of this deployment, without a
            trailing slash. Every URL of the answer is this origin plus a
            route of the platform, so no answer can name a host the
            deployment does not serve.
        atom_published (bool, optional): gate of ATOM feed distributions.
            Defaults to the deployment configuration
            ``MRMAP_DCAT_ATOM_PUBLISHED``; this base holds no ATOM service
            model, so turning it on is a configuration error, not a
            feature (:class:`DcatDistributionError`).
        ogc_api_features_published (bool, optional): gate of OGC API
            Features distributions, handled like ``atom_published``.
    """

    def __init__(self, base_url, atom_published=None,
                 ogc_api_features_published=None):
        self.base_url = str(base_url).rstrip("/")
        atom = (MRMAP_DCAT_ATOM_PUBLISHED if atom_published is None
                else atom_published)
        ogc_api = (MRMAP_DCAT_OGC_API_FEATURES_PUBLISHED
                   if ogc_api_features_published is None
                   else ogc_api_features_published)
        if atom:
            raise DcatDistributionError(
                "MRMAP_DCAT_ATOM_PUBLISHED is on, but this base holds no "
                "published ATOM service to derive a distribution from -- "
                "the ATOM publication of #1889 (resolver #1887, migration "
                "#1893) must land before the gate can be opened")
        if ogc_api:
            raise DcatDistributionError(
                "MRMAP_DCAT_OGC_API_FEATURES_PUBLISHED is on, but the "
                "registry holds no authorized OGC API Features endpoint -- "
                "an access point is never emitted for a service which does "
                "not exist")

    # the answer ------------------------------------------------------------

    def for_record(self, record):
        """The access points of one exportable dataset record.

        Args:
            record (DatasetMetadataRecord): a record of the selection
                policy; the prefetch of
                :meth:`registry.querys.dcat.DcatRecordQuerySet
                .with_dcat_distributions` is used when present

        Returns:
            tuple: ``(distributions, data_services)`` -- both tuples,
            sorted by their stable identifier, so the same record always
            answers the same nodes
        """
        distributions = {}
        services = {}
        licence = getattr(record, "licence", None)
        rights = _text(getattr(record, "access_constraints", None))

        for relation in self._relations(record):
            layer = relation.layer
            if layer is not None:
                service = self._service(services, layer.service,
                                        "wms", WMS_PROTOCOL,
                                        WMS_SERVICE_ROUTE)
                _put(distributions, DcatDistribution(
                    identifier=f"wms-layer/{layer.pk}",
                    title=(_text(getattr(layer, "title", None))
                           or _text(getattr(layer, "name", None))
                           or _text(layer.identifier)),
                    access_url=self._route(WMS_LAYER_ROUTE,
                                           layer_pk=layer.pk),
                    protocol=WMS_PROTOCOL,
                    version=service.version,
                    media_type=_layer_media_type(layer.service),
                    description=_text(getattr(layer, "abstract", None)),
                    data_service=service,
                    licence=licence,
                    rights=rights))
                continue
            feature_type = relation.feature_type
            if feature_type is not None:
                service = self._service(services, feature_type.service,
                                        "wfs", WFS_PROTOCOL,
                                        WFS_SERVICE_ROUTE)
                _put(distributions, DcatDistribution(
                    identifier=f"wfs-featuretype/{feature_type.pk}",
                    title=(_text(getattr(feature_type, "title", None))
                           or _text(getattr(feature_type, "name", None))
                           or _text(feature_type.identifier)),
                    access_url=self._route(WFS_FEATURE_TYPE_ROUTE,
                                           featuretype_pk=feature_type.pk),
                    protocol=WFS_PROTOCOL,
                    version=service.version,
                    media_type=_feature_type_media_type(feature_type),
                    description=_text(
                        getattr(feature_type, "abstract", None)),
                    data_service=service,
                    licence=licence,
                    rights=rights))
                continue
            # a relation which names a service without an element delivers
            # the whole service: the access point is the service itself
            for attribute, protocol, route in (
                    ("wms", WMS_PROTOCOL, WMS_SERVICE_ROUTE),
                    ("wfs", WFS_PROTOCOL, WFS_SERVICE_ROUTE)):
                service_object = getattr(relation, attribute, None)
                if service_object is None:
                    continue
                service = self._service(services, service_object,
                                        attribute, protocol, route)
                _put(distributions, DcatDistribution(
                    identifier=f"{attribute}-service/{service_object.pk}",
                    title=service.title,
                    access_url=service.endpoint_url,
                    protocol=protocol,
                    version=service.version,
                    data_service=service,
                    licence=licence,
                    rights=rights))

        return (tuple(sorted(distributions.values(), key=_key)),
                tuple(sorted(services.values(), key=_key)))

    # the parts -------------------------------------------------------------

    def _relations(self, record):
        """The coupling rows which deliver the record right now."""
        curated = getattr(record, "dcat_curated_relations", None)
        delivered = getattr(record, "dcat_delivered_relations", None)
        if curated is not None and delivered is not None:
            rows = {row.pk: row for row in curated}
            rows.update({row.pk: row for row in delivered})
            return [rows[pk] for pk in sorted(rows)]
        return delivering_relations(record)

    def _service(self, services, service, kind, protocol, route):
        """The data service node of one delivering service, minted once.

        The identity is the service kind and its primary key -- ``wms/<id>``
        or ``wfs/<id>`` -- the stable text the graph mints the node's IRI
        from; the protocol is a term of the node, never part of its name.
        """
        identifier = f"{kind}/{service.pk}"
        service_node = services.get(identifier)
        if service_node is None:
            service_node = DcatDataService(
                identifier=identifier,
                title=(_text(getattr(service, "title", None))
                       or _text(getattr(service, "name", None))
                       or protocol),
                endpoint_url=self._route(route, pk=service.pk),
                protocol=protocol,
                version=_version(service))
            services[identifier] = service_node
        return service_node

    # URLs ------------------------------------------------------------------

    def _route(self, name, **kwargs):
        """A public URL of this deployment for one of its own routes."""
        return f"{self.base_url}{reverse(name, kwargs=kwargs)}"


# plumbing ------------------------------------------------------------------


def _put(distributions, distribution):
    """Keep the first access point of one identifier, deterministically."""
    distributions.setdefault(distribution.identifier, distribution)


def _key(node):
    return node.identifier


def _text(value):
    """The stripped text of a persisted value, or ``None``."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _version(service):
    """The persisted version label of a service, e.g. ``1.3.0``."""
    from registry.enums.service import OGCServiceVersionEnum
    version = getattr(service, "version", None)
    if version is None:
        return None
    try:
        return _text(OGCServiceVersionEnum(version).label)
    except ValueError:
        return _text(version)


def _feature_type_media_type(feature_type):
    """The persisted output format of a feature type, or ``None``.

    ``FeatureType.output_formats`` holds the mime types the capabilities
    import persisted for the feature type; read as stored and ordered by
    the mime type itself so the answer is stable, never guessed when empty.
    """
    media_type = feature_type.output_formats.order_by(
        "mime_type").values_list("mime_type", flat=True).first()
    return _text(media_type)


def _layer_media_type(service):
    """The persisted image mime type of a map service's GetMap operation.

    A layer is delivered in the response formats its service's capabilities
    persisted for GetMap; the first by primary key answers, and a service
    without a persisted mime type answers ``None``.
    """
    from registry.enums.service import HttpMethodEnum, OGCOperationEnum
    urls = service.operation_urls.filter(
        operation=OGCOperationEnum.GET_MAP.value,
        method=HttpMethodEnum.GET.value,
    ).order_by("pk")
    for url in urls:
        media_type = url.mime_types.order_by("mime_type").values_list(
            "mime_type", flat=True).first()
        if media_type:
            return _text(media_type)
    return None
