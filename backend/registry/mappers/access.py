"""Typed extraction of the access and coupling evidence of stored records (#670).

A harvested ISO 19139 document advertises where its data can be had: the
``gmd:distributionInfo`` links, the ``srv:containsOperations`` endpoints of a
service record and the ``SV_CoupledResource`` couplings. Issue #670 asks MrMap
to read that evidence out of a stored record and hand it over as typed values,
before #983 persists it.

This module is the extraction, and it is the only place which interprets the
access evidence *as values*: what a link offers. Where an item was found is
the mapper's own answer: it builds on the declarative access configs of #981
and reads them through
:meth:`MDMetadataXmlMapper.extract_mapped_values`, whose single traversal
names the document path of every item under ``XML_PATH_KEY``, so the XPath
interpretation of ``onLine``, operations and couplings stays the one of
``registry/mappers/configs/iso_access.py`` - there is no second parser here,
no traversal of the config tree and no XPath of its own.

What it answers is persistence-free: frozen dataclasses with the original
external values - the URL exactly as advertised, the protocol exactly as the
document spells it - kept beside the derived ``AdvertisedLinkKindEnum``, plus
the XML path each item was found at, so a curator can trace a finding back to
the node. The kind is read from those values by :func:`_classify`, structured
evidence before free text and never from an unrelated substring: the OGC
``SERVICE`` and ``REQUEST`` parameters of the advertised URL decide, and a
capabilities request which names no service is reported as such instead of
guessing one. The identity of the described dataset is the resource identifier
pair of the document; ``gmd:fileIdentifier`` identifies the document and is
reported as its own field (docs/metadata-identity.md D1). OperatesOn and
SV_CoupledResource references keep their distinct kinds (D4).

Nothing here goes online: extraction only reads the stored content, it never
requests a URL, and it never resolves an external entity or schema.
"""
import inspect
import re
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from urllib.parse import parse_qsl, urlsplit

from lxml import etree

from registry.enums.metadata import (
    AccessExtractionFailureEnum,
    AdvertisedLinkKindEnum,
)
from registry.exceptions.metadata import UnknownMetadataKind
from registry.mappers.factory import MDMetadataXmlMapper
from registry.mappers.xml_mapper import XML_PATH_KEY

#: the mapped value keys whose items are advertised access links; the plain
#: ``onLine`` of a contact is no access point and is not one of them (docs D4)
LINK_SPECS = ("online_links", "distributor_online_links")

#: the module the mapper reads a document in - the only place a
#: ``ValueError`` may name the document's own answer (see
#: :func:`_is_document_answer`)
_MAPPER_SOURCE = inspect.getsourcefile(MDMetadataXmlMapper)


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

    The text operation and service names are matched in: it makes the
    comparison independent of the spelling separators a document uses -
    ``GetFeatureInfo`` and ``Get Feature Info`` normalize identically.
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
    the level itself. ``hierarchy_level`` states that level directly: what the
    document named in its hierarchyLevel, or the kind the extraction was forced
    to read the node as.
    """
    model: str
    hierarchy_level: str | None = None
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


#: the OGC request names the extractor reads an operation out of, by their
#: normalized spelling. The order decides: the longer name of one source is
#: matched before its shorter prefix, so a ``GetFeatureInfo`` can not be read
#: as a ``WFS GetFeature``. ``service`` is the family the request belongs to;
#: ``None`` names the one request every OGC service speaks, which is only
#: ever read as a service's capabilities when the link names that service too
OGC_OPERATIONS = (
    ("getfeatureinfo", AdvertisedLinkKindEnum.WMS_GET_FEATURE_INFO, "wms"),
    ("getmap", AdvertisedLinkKindEnum.WMS_GET_MAP, "wms"),
    ("getfeature", AdvertisedLinkKindEnum.WFS_GET_FEATURE, "wfs"),
    ("getrecords", AdvertisedLinkKindEnum.CSW_GET_RECORDS, "csw"),
    ("getcapabilities", AdvertisedLinkKindEnum.GET_CAPABILITIES, None),
)

#: the service families the extractor distinguishes, by normalized name
OGC_SERVICES = {
    "wms": AdvertisedLinkKindEnum.WMS,
    "wfs": AdvertisedLinkKindEnum.WFS,
    "csw": AdvertisedLinkKindEnum.CSW,
}

#: the qualified reading of an unqualified capabilities request, by the
#: service which names itself beside it
QUALIFIED_CAPABILITIES = {
    AdvertisedLinkKindEnum.WMS: AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES,
    AdvertisedLinkKindEnum.WFS: AdvertisedLinkKindEnum.WFS_GET_CAPABILITIES,
    AdvertisedLinkKindEnum.CSW: AdvertisedLinkKindEnum.CSW_GET_CAPABILITIES,
}


def _query_params(url) -> dict:
    """The query parameters of an advertised URL, keyed lowercase.

    Pure string work on the URL the document carries - it is never requested,
    and the URL itself is kept verbatim in the answer. Malformed URLs simply
    answer no parameters."""
    try:
        query = urlsplit(str(url)).query
    except ValueError:
        return {}
    params = {}
    for key, value in parse_qsl(query, keep_blank_values=True):
        params.setdefault(_normalized(key), value)
    return params


def _path_tokens(url) -> str:
    """The path of an advertised URL as its space separated tokens.

    Only the path: the host name of a URL names the server, never the service
    a link answers, so ``wfs.example.org`` is no evidence of WFS (#670
    review)."""
    try:
        path = urlsplit(str(url)).path
    except ValueError:
        return ''
    return ' '.join(re.split(r'[^0-9A-Za-z]+', path or '')).lower()


def _operation_in(*texts):
    """The ``(kind, service)`` of the first OGC request the texts name.

    The texts are read in the given order - strongest evidence first - and
    within one text the longer request name before its shorter prefix."""
    for text in texts:
        if not text:
            continue
        for name, kind, service in OGC_OPERATIONS:
            if name in text:
                return kind, service
    return None, None


def _service_in(text, tokenwise=False):
    """The service family a normalized text names, None for none.

    ``tokenwise`` compares whole tokens, which is how the path of a URL is
    read: only a segment which *is* the service name counts."""
    if not text:
        return None
    tokens = text.split() if tokenwise else (text,)
    for name, kind in OGC_SERVICES.items():
        if any(token == name or (not tokenwise and name in token)
               for token in tokens):
            return kind
    return None


def _service_from_evidence(linkage, protocol, name, description):
    """The service family the document's own words name for a link.

    The texts are read in the order of their evidence strength, with the path
    of the URL read tokenwise before the free text of the link; None answers
    when none of them names a service."""
    for text, tokenwise in ((protocol, False),
                            (_path_tokens(linkage) if linkage else '', True),
                            (name, False), (description, False)):
        service = _service_in(text, tokenwise=tokenwise)
        if service is not None:
            return service
    return None


def _classify(values: dict) -> AdvertisedLinkKindEnum:
    """Read what an advertised link offers from its own values.

    The evidence is read source by source, structured before free text, so an
    unrelated substring can not invent an operation or a service (#670
    review):

    * the ``REQUEST`` query parameter of the advertised URL is the strongest
      statement of what the link answers and no protocol, name or description
      names a different request in its place;
    * the protocol string the document offers the link under, then its own
      name and description, name a request only for a link whose URL names
      none;
    * a capabilities request is the one request every OGC service speaks: it
      stays the unqualified ``GET_CAPABILITIES`` unless the URL's ``SERVICE``
      parameter, the protocol, a path segment which is the service name, or
      the name and description of the link name a service - it is never read
      as WMS by default, and a CSW capabilities answer stays a CSW
      capabilities answer;
    * the ``download`` function code is read last and alone: a link which
      codes a function is a download only if that code says so, never because
      its name or description happens to carry the word, and an operation the
      document names is the stronger statement of what the link offers either
      way. Only a link which codes no function at all may say "download" in
      its own words.

    A link which names nothing recognizable is a plain LINK: neutral, not a
    failure. Every value the classification was read from travels with the
    link unchanged, so a consumer can always check the derived kind.
    """
    linkage = values.get("linkage")
    params = _query_params(linkage) if linkage else {}
    request = _normalized(params.get("request"))
    protocol = _normalized(values.get("protocol"))
    name = _normalized(values.get("name"))
    description = _normalized(values.get("description"))
    function = _normalized(values.get("function"))

    if request:
        # the URL names the OGC request itself: no protocol, name or
        # description may name a different one in its place, not even a
        # request MrMap knows which the URL does not name
        operation, operation_service = _operation_in(request)
    else:
        operation, operation_service = _operation_in(
            protocol, name, description)

    if operation is not None and operation_service is not None:
        return operation

    service = _service_in(_normalized(params.get("service")))
    if service is None:
        # the document's own words, if the URL names no SERVICE parameter
        service = _service_from_evidence(linkage, protocol, name, description)

    if operation is AdvertisedLinkKindEnum.GET_CAPABILITIES:
        return QUALIFIED_CAPABILITIES.get(
            service, AdvertisedLinkKindEnum.GET_CAPABILITIES)
    if service is not None:
        return service

    # the CI_OnLineFunctionCode of the link decides alone: only a link which
    # codes no function at all may say "download" in its own words
    if "download" in (function or _normalized(name, description)):
        return AdvertisedLinkKindEnum.DOWNLOAD
    return AdvertisedLinkKindEnum.LINK


def _items(values: dict, spec_key: str):
    """The mapped items of ``spec_key`` as (path, item) pairs.

    The path is the one the mapper's own traversal named for the element the
    item was read from (``XML_PATH_KEY``) - this module derives no path of its
    own. A spec which the record's config does not answer at all - a dataset
    has no operations - yields nothing; the mapper answers None for it (#981).
    """
    items = values.get(spec_key)
    if not items:
        return ()
    return ((item.get(XML_PATH_KEY, ""), item) for item in items)


def _build_links(values: dict, source_url):
    """The access links of one record plus the paths of the links without a
    URL, which are ignored visibly instead of failing the record (#670)."""
    links = []
    ignored = []
    for spec_key in LINK_SPECS:
        for path, item in _items(values, spec_key):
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
    access_links, ignored = _build_links(values, source_url)

    code = _text(values.get("code"))
    resource_identifier = (
        ResourceIdentifier(code=code, code_space=_text(values.get("code_space")))
        if code is not None else None)

    return RecordAccess(
        model=model,
        hierarchy_level=record.get("hierarchy_level"),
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
            ) for path, item in _items(values, "operations")),
        operates_on=tuple(
            OperatesOnReference(
                uuidref=_text(item.get("uuidref")),
                href=_text(item.get("href")),
                xml_path=path,
                source_url=source_url,
            ) for path, item in _items(values, "operates_on")),
        coupled_resources=tuple(
            CoupledResourceReference(
                identifier=_text(item.get("identifier")),
                operation_name=_text(item.get("operation_name")),
                scoped_name=_text(item.get("scoped_name")),
                xml_path=path,
                source_url=source_url,
            ) for path, item in _items(values, "coupled_resources")),
        ignored_link_paths=ignored,
    )


def _is_document_answer(error: BaseException) -> bool:
    """Whether ``error`` is what the document answered and not how MrMap failed.

    The mapper reads and selects a document inside its own module and answers a
    document it can not map there - no MD_Metadata node, no or an empty
    hierarchyLevel. A ``ValueError`` raised anywhere deeper comes out of a
    config parser and is a defect of MrMap; reporting it as the document's
    answer would hide the regression behind a valid looking failure (#670
    review).
    """
    if not _MAPPER_SOURCE:
        # nothing to compare the raise site against - nothing may be read as
        # the document's answer
        return False
    frame = error.__traceback__
    while frame is not None and frame.tb_next is not None:
        frame = frame.tb_next
    return (frame is not None
            and inspect.getsourcefile(frame.tb_frame.f_code)
            == _MAPPER_SOURCE)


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
    except UnknownMetadataKind as error:
        # the document named a kind of its own, and MrMap has no config for it
        return AccessExtraction(
            failure_reason=AccessExtractionFailureEnum.UNSUPPORTED_KIND,
            failure_detail=str(error))
    except ValueError as error:
        # no MD_Metadata node, or a missing or empty hierarchyLevel: both are
        # the document's answer, named by the mapper's own reading of it. A
        # ValueError from deeper inside the traversal is a defect of MrMap and
        # travels to the caller instead of posing as an answer
        if not _is_document_answer(error):
            raise
        return AccessExtraction(
            failure_reason=AccessExtractionFailureEnum.NO_RECORD,
            failure_detail=str(error))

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
    try:
        content = document.xml_backup
    except (OSError, ValueError) as error:
        # the state the publish reads the same property with
        # (publish._stored_document): the file behind the field can be gone
        # from disk, and a field without a name has no path to open at all
        return AccessExtraction(
            failure_reason=AccessExtractionFailureEnum.INVALID_XML,
            failure_detail=(
                f"the XML backup of the document is not readable: {error}"))
    if not content:
        return AccessExtraction(
            failure_reason=AccessExtractionFailureEnum.INVALID_XML,
            failure_detail="the XML backup of the document is not readable")
    return extract_access_links(
        content,
        hierarchy_level=hierarchy_level,
        source_url=getattr(document, "origin_url", None))
