"""The download resolver of issue #1887 (epic #1885).

One reusable answer to "which download resources does this dataset publish
for this user", shared by the ATOM feed, the metadata detail and the map
viewer. It builds on the current registry only:

* the links come from the ISO document stored on the record
  (:attr:`DocumentModelMixin.xml_backup`), re-read through
  :meth:`MDMetadataXmlMapper.extract_mapped_values` - the read side of the
  mapper's single traversal, side effect free; links are not persisted, so
  the document stays the only authority and there is no second registry, and
  only the node which stands for this record answers its links,
* authorization is the authoritative decision of ``extras.permissions``
  (guardian grants plus the #739 public and organization axes) - a layer
  referencing the dataset is not a statement of consent, only a read grant
  on the record is,
* publication additionally requires a declared rights statement (licence,
  access constraints or use limitation); the resolver never fills a
  placeholder,
* the resolver never requests a linkage and never registers a service: no
  network access, no persistent state, no new storage.

Query budget of one ``for_user`` call: one records query, one relations
query, plus one stored-document read per record. No N+1, no raw SQL.
"""
import hashlib
from logging import Logger
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.db.models import Q

from lxml import etree

from extras.permissions import objects_for_user, public_object_ids
from registry.atom.descriptors import (
    DatasetDownloadDescriptor,
    DownloadRepresentation,
    DownloadSource,
    Enumeration,
    ExtentProvenance,
    LicenceDescriptor,
    RightsDescriptor,
    ServiceIdentity,
)
from registry.mappers.factory import MDMetadataXmlMapper, \
    record_node_positions
from registry.models.metadata import DatasetMetadataRecord, MetadataRelation

logger: Logger = settings.ROOT_LOGGER

#: the CI_OnLineFunctionCode values which state "this link delivers the data";
#: every other function (information, view, search, ...) is not a download
DOWNLOAD_FUNCTIONS = frozenset(
    {"download", "distribution", "export", "retrieve"})

#: tokens which name a delivering operation when the document leaves the
#: function element out; they are read from protocol, profile and url only
_DOWNLOAD_TOKENS = ("get-feature", "getfeature", "download", "downloading",
                    "get-map", "getmap")

#: the tile operation: its parts (the individual tiles) are enumerated by
#: the consumer at render time, the resolver does not fetch them
_TILE_TOKENS = ("get-map", "getmap")

#: url suffixes whose file extension names the format of the representation
_SUFFIX_FORMATS = {
    ".zip": "archive",
    ".gz": "archive",
    ".tar": "archive",
    ".csv": "csv",
    ".json": "json",
    ".geojson": "geojson",
    ".gml": "gml",
    ".gpx": "gpx",
    ".kml": "kml",
    ".shp": "shapefile",
    ".xlsx": "xlsx",
    ".tif": "raster",
}

_VIEW_PERMISSION = f"registry.view_{DatasetMetadataRecord._meta.model_name}"


def _normalized_haystack(link: dict) -> str:
    """protocol, application profile and url of a link, lower case, as one
    string for token classification."""
    return " ".join(
        part.strip().lower()
        for part in (link.get("protocol"),
                     link.get("application_profile"),
                     link.get("linkage"))
        if part)


def _query_param(url: str, *names: str) -> str | None:
    """The first value of any of the named query parameters, case insensitively."""
    wanted = {name.lower() for name in names}
    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    for key, values in query.items():
        if key.lower() in wanted and values:
            return values[0]
    return None


def _derive_format(link: dict, url: str) -> str | None:
    """The format the link itself names - file extension first, then the
    operation token of the protocol/profile; never guessed from the record."""
    path = urlsplit(url).path.lower()
    for suffix, fmt in _SUFFIX_FORMATS.items():
        if path.endswith(suffix):
            return fmt
    haystack = _normalized_haystack(link)
    if any(token in haystack for token in _TILE_TOKENS):
        return "tiles"
    if any(token in haystack for token in ("get-feature", "getfeature")):
        return "features"
    return None


def classify_online_link(link: dict) -> DownloadRepresentation | None:
    """The one download rule for a mapped CI_OnlineResource dict.

    Answers the representation when the link delivers data, None otherwise.
    A stated function decides alone - only the values of
    :data:`DOWNLOAD_FUNCTIONS` are downloads; a link without a function
    counts as a download only when protocol, profile or url name a
    delivering operation. A capabilities document describes the service and
    never answers a download, not even when mislabelled as one.
    """
    linkage = (link.get("linkage") or "").strip()
    if not linkage:
        return None
    function = (link.get("function") or "").strip().lower()
    haystack = _normalized_haystack(link)
    if function:
        if function not in DOWNLOAD_FUNCTIONS:
            return None
    elif not any(token in haystack for token in _DOWNLOAD_TOKENS):
        return None
    if any(token in haystack
           for token in ("get-capabilities", "getcapabilities")):
        return None
    return DownloadRepresentation(
        url=linkage,
        function=function or None,
        name=link.get("name"),
        description=link.get("description"),
        protocol=link.get("protocol"),
        application_profile=link.get("application_profile"),
        format=_derive_format(link, linkage),
        crs=_query_param(linkage, "crs", "srs"),
        language=_query_param(linkage, "language", "lang"),
        enumeration=(Enumeration.DEFERRED
                     if any(token in haystack for token in _TILE_TOKENS)
                     else Enumeration.DIRECT),
    )


def _source_identity(url: str) -> str:
    """The stable identity of a source: its normalized url.

    Scheme and host lower case, fragment dropped, query parameters sorted.
    Two urls which differ in any retained character are two sources - the
    identity is never a layer name, a title or a record field, which is how
    the legacy feed collapsed distinct layers.
    """
    parts = urlsplit(url.strip())
    query = "&".join(sorted(p for p in parts.query.split("&") if p))
    return parts._replace(scheme=parts.scheme.lower(),
                          netloc=parts.netloc.lower(),
                          fragment="",
                          query=query).geturl()


#: the length of the digest prefix a source id carries; the sources of one
#: record are a handful of urls, so a collision within a record is not a
#: practical concern while the id stays short enough to travel in a feed entry
_SOURCE_ID_DIGEST = 16


def _source_id(record_pk, identity: str) -> str:
    """The handle a consumer keys per-source state on.

    Derived from the record and the source identity alone - never from the
    position of the link in the document: a curator adding or removing another
    link must not move the handle of a source which stayed the same, which is
    what makes an enumeration or a selection a consumer can keep across
    resolutions.
    """
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"{record_pk}:src:{digest[:_SOURCE_ID_DIGEST]}"


#: the distribution branches of the dataset specification which carry links
_LINK_SPECS = (("online_link", "online_links"),
               ("distributor_online_link", "distributor_online_links"))


def _add_link(groups: dict[str, dict], link: dict, origin: str) -> None:
    """Add one eligible link to the group of its source identity, in place.

    A link which does not answer a download is left out; origins and
    representations are added only once, so nothing but exact duplicates
    collapses.
    """
    representation = classify_online_link(link)
    if representation is None:
        return
    group = groups.setdefault(_source_identity(representation.url),
                              {"origins": [], "reps": []})
    if origin not in group["origins"]:
        group["origins"].append(origin)
    if representation not in group["reps"]:
        group["reps"].append(representation)


def _grouped_links(values: dict) -> dict[str, dict]:
    """The record's eligible links grouped by source identity, in document
    order: the first url of an identity keeps its place."""
    groups: dict[str, dict] = {}
    for origin, spec_key in _LINK_SPECS:
        for link in values.get(spec_key) or ():
            _add_link(groups, link, origin)
    return groups


def _enumeration(representations: list[DownloadRepresentation]) -> Enumeration:
    """How the parts of a source are enumerated: a source which carries one
    deferred representation defers its parts, all others answer directly."""
    if any(rep.enumeration == Enumeration.DEFERRED
           for rep in representations):
        return Enumeration.DEFERRED
    return Enumeration.DIRECT


def _sources(record, values: dict) -> tuple[DownloadSource, ...]:
    """The record's eligible links as sources, in document order.

    Links share a source exactly when their urls are the same source
    identity; every link keeps a full representation within it, so nothing
    but exact duplicates collapses.
    """
    return tuple(
        DownloadSource(
            source_id=_source_id(record.pk, identity),
            url=identity,
            origin="+".join(group["origins"]),
            enumeration=_enumeration(group["reps"]),
            representations=tuple(group["reps"]),
        )
        for identity, group in _grouped_links(values).items()
    )


def _rights(record) -> RightsDescriptor | None:
    """What the record declares about use, or None: no statement, no consent.

    A licence row, access constraints or a use limitation must be there;
    what is not declared stays None instead of a placeholder.
    """
    licence = None
    if record.licence_id is not None and record.licence is not None:
        licence = LicenceDescriptor(
            name=record.licence.name,
            identifier=record.licence.identifier or None,
            symbol_url=record.licence.symbol_url,
            description_url=record.licence.description_url,
            is_open_data=record.licence.is_open_data)
    access_constraints = (record.access_constraints or "").strip() or None
    use_limitation = (record.use_limitation or "").strip() or None
    if licence is None and access_constraints is None \
            and use_limitation is None:
        return None
    return RightsDescriptor(licence=licence,
                            access_constraints=access_constraints,
                            use_limitation=use_limitation)


def _extent(record, values: dict) -> tuple[dict | None, str]:
    """The extent of the record and where it comes from.

    The curator's geometry of the record is the record's own statement and
    wins over the bounding box the stored document carries, which is what an
    import found. One shape is answered with its provenance and the two are
    never blended: a consumer which needs both asks for both.
    """
    geometry = record.bounding_geometry
    provenance = ExtentProvenance.EXTERNAL_GEOMETRY
    if geometry is None:
        # the mapper answers the document's box as a GEOS geometry, or None
        # when the document carries no geographic extent
        geometry = values.get("bounding_geometry")
        provenance = ExtentProvenance.ISO_BBOX
    wkt = getattr(geometry, "wkt", None)
    if not wkt or getattr(geometry, "empty", False):
        return None, ExtentProvenance.NONE
    srid = getattr(geometry, "srid", -1)
    if srid is None or srid < 0:
        # the mapper parses the ISO bounding box without an SRID; the box is
        # WGS84 longitude/latitude by definition, so that is what it carries
        srid = 4326
    return {"srid": srid, "wkt": wkt}, provenance


class DatasetDownloadResolver:
    """Resolves the eligible download descriptors of dataset records.

    Stateless: one instance answers any number of calls; it holds no cache
    and writes nothing. Consumers pass their requesting ``user``; the
    resolver applies the authoritative read decision of ``extras.permissions``
    and the publication rule on top of it.
    """

    def for_user(self, user, pks=None) -> list[DatasetDownloadDescriptor]:
        """The descriptors of every dataset the user may read and which
        declares rights, in ``code`` order.

        Args:
            user: the requesting user; an anonymous (or missing) user gets
                the publicly published records only.
            pks: optional iterable of dataset primary keys to restrict the
                answer to (a page of the feed, one detail request).
        """
        records = list(self._visible_records(user, pks))
        if not records:
            return []
        service_identities = self._service_identities(
            [record.pk for record in records])
        descriptors = []
        for record in records:
            rights = _rights(record)
            if rights is None:
                # no rights statement at all: publishing its downloads is
                # not consented, whatever a linked layer's capabilities say
                continue
            values = self._document_values(record)
            extent, provenance = _extent(record, values)
            descriptors.append(DatasetDownloadDescriptor(
                dataset_uuid=str(record.pk),
                code=record.code or None,
                code_space=record.code_space or None,
                file_identifier=record.file_identifier or None,
                title=record.title or None,
                origin_url=record.origin_url or None,
                extent=extent,
                extent_provenance=provenance,
                rights=rights,
                sources=_sources(record, values),
                service_identities=service_identities.get(record.pk, ()),
            ))
        return descriptors

    def _visible_records(self, user, pks):
        """The records the authoritative read decision answers visible.

        Both axes of the facade are composed, exactly as the CSW list does:
        the caller's own grants and the public grant of the anonymous viewer
        group (#739) - a logged-in caller must never see less than the
        anonymous one on the same row.
        """
        queryset = DatasetMetadataRecord.objects.select_related(
            "licence").defer("search_vector")
        granted = None
        if user is not None and getattr(user, "is_authenticated", False):
            granted = objects_for_user(
                user, _VIEW_PERMISSION, queryset).values_list("pk", flat=True)
        public = public_object_ids(DatasetMetadataRecord, _VIEW_PERMISSION)
        if granted is None and public is None:
            return queryset.none()
        condition = None
        if granted is not None:
            condition = Q(pk__in=granted)
        if public is not None:
            public_condition = Q(pk__in=public)
            condition = public_condition if condition is None \
                else condition | public_condition
        queryset = queryset.filter(condition)
        if pks is not None:
            queryset = queryset.filter(pk__in=list(pks))
        return queryset.order_by("code", "pk")

    def _document_values(self, record) -> dict:
        """The mapped values of the record's own node, ``{}`` when absent.

        The read side of the mapper's single traversal: links are not
        persisted, so the stored ISO document stays the only authority and no
        second registry grows beside it. A lost or malformed backup answers
        like a document without download links; the resolver never fetches a
        replacement.

        Only the node which describes this record may answer its links and
        its bounding box. An aggregated document carries one node per member,
        so the node is asked for by the authoritative identity rule
        (:func:`registry.mappers.factory.record_node_positions`, the same the
        publish of #1244 asks): model and ``fileIdentifier`` of the row. A
        document which names this record not at all, or more than once, has no
        answer this resolver may attribute to the record's identity, so it
        answers no sources - the mirrored refusal of the publish, without its
        consequences.
        """
        try:
            xml = record.xml_backup
            if not xml:
                return {}
            mapped = MDMetadataXmlMapper.extract_mapped_values(xml)
        except (OSError, ValueError, etree.XMLSyntaxError):
            # a lost file or a malformed document is the record's problem to
            # report (#1150), not this resolver's: reading it must not break a
            # feed request, and the resolver never fetches a replacement
            logger.warning(
                f"Could not read the stored document of dataset record "
                f"{record.pk}; it answers without download sources.")
            return {}
        positions = record_node_positions(mapped, record)
        if len(positions) != 1:
            logger.warning(
                f"The stored document of dataset record {record.pk} names it "
                f"{len(positions)} times of {len(mapped)} nodes; it answers "
                f"without download sources.")
            return {}
        return mapped[positions[0]].get("values") or {}

    def _service_identities(self, record_pks: list) -> dict:
        """The publishable map-server contexts of the records, in one query.

        Only relations which pass the coupling policy
        (:meth:`MetadataRelationQuerySet.publishable`) answer one, and they
        are kept separate from the dataset and source identities.
        """
        by_dataset: dict = {}
        relations = MetadataRelation.objects.publishable().filter(
            dataset_metadata_id__in=record_pks,
        ).select_related("layer__service", "feature_type__service")
        for relation in relations:
            layer = relation.layer
            feature_type = relation.feature_type
            element = layer if layer is not None else feature_type
            if element is None:
                continue
            service = element.service
            identity = ServiceIdentity(
                service_uuid=str(service.pk),
                service_type="wms" if layer is not None else "wfs",
                version=str(service.get_version_display()),
                service_title=service.title or None,
                element_identifier=element.identifier or None,
            )
            identities = by_dataset.setdefault(relation.dataset_metadata_id,
                                               {})
            identities.setdefault((identity.service_uuid,
                                   identity.element_identifier), identity)
        return {pk: tuple(kind.values())
                for pk, kind in by_dataset.items()}


def resolve_downloads(user, pks=None) -> list[DatasetDownloadDescriptor]:
    """The module entry point of the resolver contract (#1887)."""
    return DatasetDownloadResolver().for_user(user, pks=pks)
