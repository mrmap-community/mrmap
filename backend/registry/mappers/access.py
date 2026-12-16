"""Typed extraction of the access and coupling evidence of stored records (#670).

A harvested ISO 19139 document advertises where its data can be had: the
``gmd:distributionInfo`` links, the ``srv:containsOperations`` endpoints of a
service record and the ``SV_CoupledResource`` couplings. Issue #670 asks MrMap
to read that evidence out of a stored record and hand it over as typed values,
before #983 persists it.

This module is the extraction, and it is the only place which interprets the
access evidence *as values*: where a link lives and what it offers. It builds
on the declarative access configs of #981 and reads them through
:meth:`MDMetadataXmlMapper.extract_mapped_values`, so the XPath interpretation
of ``onLine``, operations and couplings stays the one of
``registry/mappers/configs/iso_access.py`` - there is no second parser here,
and no traversal of the tree beyond what that facade already does.

What it answers is persistence-free: frozen dataclasses with the original
external values - the URL exactly as advertised, the protocol exactly as the
document spells it - kept beside the derived ``AdvertisedLinkKindEnum``, plus
the XML path each item was found at, so a curator can trace a finding back to
the node. The identity of the described dataset is the resource identifier
pair of the document; ``gmd:fileIdentifier`` identifies the document and is
reported as its own field (docs/metadata-identity.md D1). OperatesOn and
SV_CoupledResource references keep their distinct kinds (D4).

Nothing here goes online: extraction only reads the stored content, it never
requests a URL, and it never resolves an external entity or schema.
"""
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from lxml import etree

from registry.enums.metadata import (
    AccessExtractionFailureEnum,
    AdvertisedLinkKindEnum,
)
from registry.exceptions.metadata import UnknownMetadataKind
from registry.mappers.configs import XPATH_MAP
from registry.mappers.configs.iso_access import (
    COUPLED_RESOURCES,
    DISTRIBUTOR_ONLINE_LINKS,
    ONLINE_LINKS,
    OPERATES_ON,
    SERVICE_OPERATIONS,
)
from registry.mappers.factory import MDMetadataXmlMapper

#: the path a found item hangs under, as the root ``from_xml`` selects it by
#: local name; a provenance path is this root plus the ``_base_xpath`` chain
#: of the spec which found the item
MD_METADATA_PATH = "/*[local-name()='MD_Metadata']"

#: the mapped value keys with the authoritative spec objects of #981; the
#: provenance paths and nothing else about the XML are read from those specs,
#: so this module holds no XPath of its own
ACCESS_SPECS = {
    "online_links": ONLINE_LINKS,
    "distributor_online_links": DISTRIBUTOR_ONLINE_LINKS,
    "operations": SERVICE_OPERATIONS,
    "operates_on": OPERATES_ON,
    "coupled_resources": COUPLED_RESOURCES,
}

#: the specs whose items are advertised access links; the plain ``onLine`` of a
#: contact is no access point and is not one of them (docs D4)
LINK_SPECS = ("online_links", "distributor_online_links")


def _text(value) -> str | None:
    """The stripped text of a mapped value, None for nothing to read."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _document_text(value) -> str | None:
    """The stripped text the *document itself* carried for a field.

    A field the document did not name is answered by the mapper from the
    model's field default - `file_identifier` for instance from a fresh
    uuid4 - and a default says nothing about the document, while every value
    the traversal read out of the XML arrives as a str. Only that counts as
    evidence (#670: absent optional evidence answers empty, not invented).
    """
    return _text(value) if isinstance(value, str) else None


def _normalized(*values) -> str:
    """Lowercased concatenation with all non-alphanumerics removed.

    The haystack operation names are matched in: it makes the comparison
    independent of the spelling separators a document uses - ``GetFeatureInfo``
    and ``Get Feature Info`` normalize identically.
    """
    return "".join(
        char for char in "".join(
            str(value) for value in values if value
        ).lower() if char.isalnum())


@dataclass(frozen=True)
class ResourceIdentifier:
    """The identity an ISO record claims its dataset has: the MD_Identifier
    code and code space pair of #1245.

    ``code_space`` is None when the document names no code space for a single
    identifier code - "we read what is there", never a rejection (#670).
    """
    code: str
    code_space: str | None = None


@dataclass(frozen=True)
class AccessLink:
    """One advertised ``gmd:onLine`` link with its original values and where
    it was found.

    The external values are the document's own, unchanged: the URL is the one
    to hand to the user and is never requested, normalized or rewritten here.
    ``kind`` is the derived reading of the link, so a consumer can group the
    links without re-reading the strings, and can check it against the values
    it was derived from.
    """
    url: str
    kind: AdvertisedLinkKindEnum
    protocol: str | None = None
    application_profile: str | None = None
    name: str | None = None
    description: str | None = None
    function: str | None = None
    xml_path: str = ""
    source_url: str | None = None


@dataclass(frozen=True)
class AdvertisedOperation:
    """One ``srv:containsOperations`` operation with the endpoint its
    DCP connect point advertised."""
    name: str | None = None
    dcp: str | None = None
    url: str | None = None
    xml_path: str = ""
    source_url: str | None = None


@dataclass(frozen=True)
class OperatesOnReference:
    """One ``srv:operatesOn`` reference. Its ``uuidref`` is the reference
    evidence which feeds the repository resolver; it is not a dataset identity
    and is kept apart from the identifier pair (docs D4)."""
    uuidref: str | None = None
    href: str | None = None
    xml_path: str = ""
    source_url: str | None = None


@dataclass(frozen=True)
class CoupledResourceReference:
    """One ``SV_CoupledResource`` of a service record: the identifier of the
    resource the service is coupled to and the operation names it is coupled
    under. It is a distinct reference kind, not an operatesOn and not an
    identifier pair (docs D4)."""
    identifier: str | None = None
    operation_name: str | None = None
    scoped_name: str | None = None
    xml_path: str = ""
    source_url: str | None = None


@dataclass(frozen=True)
class RecordAccess:
    """The access and coupling evidence of one MD_Metadata node.

    ``model`` is the model of the mapping the node was read with, so a caller
    can reproduce the extraction by its hierarchy level without having guessed
    the level itself.
    """
    model: str
    file_identifier: str | None = None
    resource_identifier: ResourceIdentifier | None = None
    access_links: tuple[AccessLink, ...] = ()
    advertised_operations: tuple[AdvertisedOperation, ...] = ()
    operates_on: tuple[OperatesOnReference, ...] = ()
    coupled_resources: tuple[CoupledResourceReference, ...] = ()
    #: the paths of the links which were found but carry no URL to offer
    ignored_link_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class AccessExtraction:
    """The outcome of one extraction.

    An unreadable stored document is a visible structured outcome, not an
    exception, so a consumer can tell "the document advertises nothing" from
    "the document could not be read". A document which parses and answers at
    least one record is ``ok`` even when individual links were ignored.
    """
    records: tuple[RecordAccess, ...] = ()
    failure_reason: AccessExtractionFailureEnum | None = None
    failure_detail: str | None = None

    @property
    def ok(self):
        """Whether at least one record could be read."""
        return bool(self.records)

    @property
    def access_links(self):
        """The links of all records in document order - the flat view a
        consumer which does not care which record advertised a link reads."""
        return tuple(
            link for record in self.records for link in record.access_links)


def _classify(values: dict) -> AdvertisedLinkKindEnum:
    """Read what an advertised link offers from its own values.

    The document's words decide, in the order of evidence strength: the
    protocol string, then the operation or service names in URL, name and
    description, then the CI_OnLineFunctionCode. An OGC ``Get*`` request wins
    over a ``download`` function - an operation named by the document is the
    stronger statement of what the link answers. A link which names nothing
    recognizable is a plain LINK: neutral, not a failure.
    """
    haystack = _normalized(
        values.get("protocol"), values.get("linkage"), values.get("name"),
        values.get("description"), values.get("function"))

    # the Get* names first, GetFeatureInfo before GetFeature so the longer
    # operation name of a WMS link can not be read as a WFS GetFeature
    if "getfeatureinfo" in haystack:
        return AdvertisedLinkKindEnum.WMS_GET_FEATURE_INFO
    if "getmap" in haystack:
        return AdvertisedLinkKindEnum.WMS_GET_MAP
    if "getrecords" in haystack:
        return AdvertisedLinkKindEnum.CSW_GET_RECORDS
    if "getcapabilities" in haystack:
        if "wfs" in haystack:
            return AdvertisedLinkKindEnum.WFS_GET_CAPABILITIES
        if "csw" in haystack:
            return AdvertisedLinkKindEnum.CSW_GET_RECORDS
        return AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES
    if "getfeature" in haystack:
        return AdvertisedLinkKindEnum.WFS_GET_FEATURE

    if "wms" in haystack:
        return AdvertisedLinkKindEnum.WMS
    if "wfs" in haystack:
        return AdvertisedLinkKindEnum.WFS
    if "csw" in haystack or "ogc:csw" in haystack:
        return AdvertisedLinkKindEnum.CSW

    if "download" in haystack:
        return AdvertisedLinkKindEnum.DOWNLOAD
    return AdvertisedLinkKindEnum.LINK


#: the ``_base_xpath`` chain of one spec of one model, as "model, spec_key":
#: the configs are module constants, so the walk of the tree runs once per
#: pair the extraction ever meets
_PROVENANCE_CACHE: dict[tuple[str, str], str] = {}


def _node_xpath(node: dict) -> str:
    """The step a config node adds to a provenance path.

    The record node itself is named by ``MD_METADATA_PATH`` already, and a
    plain container as the "fields" node adds no step; both answer the empty
    string."""
    base = (node.get("_base_xpath") or "").strip()
    if base in ("", ".", "./", "/gmd:MD_Metadata", "./gmd:MD_Metadata"):
        return ""
    if not base.startswith("/"):
        base = "/" + base.removeprefix("./")
    return base.rstrip("/")


def _find_spec(node: dict, key: str, spec: dict):
    """The chain of config nodes from ``node`` down to the access spec found
    under ``key``, identified by object identity with ``iso_access``."""
    for name, value in node.items():
        if not isinstance(value, dict):
            continue
        if name == key and value is spec:
            return (value,)
        nested = _find_spec(value, key, spec)
        if nested is not None:
            return (value,) + nested
    return None


def _declares_model(node: dict, model: str) -> bool:
    """Whether any node of this config names ``model`` as its own model."""
    if node.get("_model") == model:
        return True
    return any(
        isinstance(value, dict) and _declares_model(value, model)
        for value in node.values())


def _spec_base(model: str, spec_key: str) -> str:
    """The document-relative path the spec of ``spec_key`` names, for records
    mapped as ``model``: the concatenated ``_base_xpath`` chain from the
    config, read from the authoritative configs rather than repeated here."""
    cached = _PROVENANCE_CACHE.get((model, spec_key))
    if cached is not None:
        return cached
    spec = ACCESS_SPECS[spec_key]
    base = ""
    for mapping in XPATH_MAP.values():
        if not _declares_model(mapping, model):
            continue
        chain = _find_spec(mapping, spec_key, spec)
        if chain is not None:
            base = "".join(_node_xpath(node) for node in chain)
            break
    _PROVENANCE_CACHE[(model, spec_key)] = base
    return base


def _item_path(model: str, spec_key: str, index: int) -> str:
    """The path the ``index``-th item of ``spec_key`` was found at, with the
    1-based occurrence position lxml numbers the sibling nodes by. It names
    where the item is, not which of its child nodes carries which value."""
    return f"{MD_METADATA_PATH}{_spec_base(model, spec_key)}[{index + 1}]"


def _items(values: dict, model: str, spec_key: str):
    """The mapped items of ``spec_key`` as (path, item) pairs.

    A spec which the record's config does not answer at all - a dataset has no
    operations - yields nothing; the mapper answers None for it (#981).
    """
    items = values.get(spec_key)
    if not items:
        return ()
    return ((_item_path(model, spec_key, index), item)
            for index, item in enumerate(items))


def _build_links(values: dict, model: str, source_url):
    """The access links of one record plus the paths of the links without a
    URL, which are ignored visibly instead of failing the record (#670)."""
    links = []
    ignored = []
    for spec_key in LINK_SPECS:
        for path, item in _items(values, model, spec_key):
            url = _text(item.get("linkage"))
            if url is None:
                ignored.append(path)
                continue
            links.append(AccessLink(
                url=url,
                kind=_classify(item),
                protocol=_text(item.get("protocol")),
                application_profile=_text(item.get("application_profile")),
                name=_text(item.get("name")),
                description=_text(item.get("description")),
                function=_text(item.get("function")),
                xml_path=path,
                source_url=source_url,
            ))
    return tuple(links), tuple(ignored)


def _build_record(record: dict, source_url) -> RecordAccess:
    values = record["values"]
    model = record["model"]
    access_links, ignored = _build_links(values, model, source_url)

    code = _text(values.get("code"))
    resource_identifier = (
        ResourceIdentifier(code=code, code_space=_text(values.get("code_space")))
        if code is not None else None)

    return RecordAccess(
        model=model,
        file_identifier=_document_text(values.get("file_identifier")),
        resource_identifier=resource_identifier,
        access_links=access_links,
        advertised_operations=tuple(
            AdvertisedOperation(
                name=_text(item.get("operation_name")),
                dcp=_text(item.get("dcp")),
                url=_text(item.get("connect_point_linkage")),
                xml_path=path,
                source_url=source_url,
            ) for path, item in _items(values, model, "operations")),
        operates_on=tuple(
            OperatesOnReference(
                uuidref=_text(item.get("uuidref")),
                href=_text(item.get("href")),
                xml_path=path,
                source_url=source_url,
            ) for path, item in _items(values, model, "operates_on")),
        coupled_resources=tuple(
            CoupledResourceReference(
                identifier=_text(item.get("identifier")),
                operation_name=_text(item.get("operation_name")),
                scoped_name=_text(item.get("scoped_name")),
                xml_path=path,
                source_url=source_url,
            ) for path, item in _items(values, model, "coupled_resources")),
        ignored_link_paths=ignored,
    )


def extract_access_links(
    xml: str | Path | bytes | IO,
    *,
    hierarchy_level: str | None = None,
    source_url: str | None = None,
) -> AccessExtraction:
    """Extract the advertised access links and coupling hints of an ISO 19139
    document.

    Args:
        xml: the document, any source ``load_file`` reads - bytes, a path, a
            file-like object, a string of XML or of a path.
        hierarchy_level: interpret every node with the mapping of this record
            type instead of detecting hierarchyLevel; an unknown type is
            reported as UNSUPPORTED_KIND.
        source_url: the URL the document was harvested from; it is carried
            onto every evidence item as provenance and is never requested.

    Returns:
        AccessExtraction: the typed records in document order, or the reason
        nothing could be read. Only bytes which are not XML at all fail the
        whole document; a readable document with unusable parts answers its
        records and lists what was ignored.
    """
    try:
        records = MDMetadataXmlMapper.extract_mapped_values(
            xml, hierarchy_level=hierarchy_level)
    except etree.XMLSyntaxError as error:
        return AccessExtraction(
            failure_reason=AccessExtractionFailureEnum.INVALID_XML,
            failure_detail=str(error))
    except ValueError as error:
        # no MD_Metadata node, a missing or empty hierarchyLevel, or a kind
        # MrMap has no config for - all of them are the document's answer,
        # not MrMap's failure
        if isinstance(error, UnknownMetadataKind):
            reason = AccessExtractionFailureEnum.UNSUPPORTED_KIND
        else:
            reason = AccessExtractionFailureEnum.NO_RECORD
        return AccessExtraction(
            failure_reason=reason, failure_detail=str(error))

    return AccessExtraction(records=tuple(
        _build_record(record, source_url) for record in records))


def extract_access_links_from_document(
    document,
    *,
    hierarchy_level: str | None = None,
) -> AccessExtraction:
    """Extract the access evidence of a stored registry Document.

    Reads the stored ``xml_backup`` and the document's ``origin_url``; a
    document whose backup file is gone has no backup to read and fails as
    INVALID_XML with the reason, rather than pretending it advertised nothing.
    """
    content = document.xml_backup
    if not content:
        return AccessExtraction(
            failure_reason=AccessExtractionFailureEnum.INVALID_XML,
            failure_detail="the XML backup of the document is not readable")
    return extract_access_links(
        content,
        hierarchy_level=hierarchy_level,
        source_url=getattr(document, "origin_url", None))
