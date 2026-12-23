"""The ATOM source adapter of the OWS Context import (ATOM-6, #1891).

An INSPIRE download feed is an Atom document whose entries reference data
somewhere else; importing one means reading the references, never the data.
The adapter fetches one feed over the network with the bounded, host-policy
carrying session of the deployment, parses it with the hardened XML policy of
``registry.helper.xml`` (entities unexpanded, no DTD network, #1468) and
answers a compact OWS Context document of referenced resources in the shape
the exporter of ``registry.models.mapcontext`` writes - so the validator and
viewer of the frontend consume an import the same way they consume an export.

What the adapter is not:

*   no registry enrollment, no persistence, no download: the answer is a
    transient document, its save/reopen/export path is #1280/#1284/#1285. The
    referenced parts travel as a bounded summary only; a part is retrieved by
    whoever opens it, lazily and never by this import.
*   no inference: a blank href, a blank type, a placeholder rights
    (``NONE``) or an empty CRS label is missing data, not data to invent. An
    entry which references nothing usable is reported as skipped with its
    reason instead of arriving as an empty feature.

The limits of one import are all explicit, and hitting one is an answered
state, never a silently truncated document: the fetched bytes and the fetch
wall time are bounded in ``FeedSession``, the nesting depth and the parse
wall time in ``parse_feed``, the materialized entries and the collected links
of an entry in the document itself, which then carries ``truncated`` with its
totals.

The stress case of #1886 is the reason for the streaming parse: the legacy
tile-grid feed of one entry carries 246,068 ``<link rel="section">`` children;
they are counted and cleared as the parser meets them, so the import holds a
bounded number of collected references and the totals, never the elements.
"""
import re
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from io import BytesIO
from urllib.parse import parse_qs, urljoin, urlsplit
from uuid import uuid4

from lxml import etree
import requests

from django.conf import settings
from django.utils.translation import gettext, gettext_lazy

from extras.ssrf import GuardedSession
from registry.enums.mapcontext import OWC_GEOJSON_REQ
from registry.helper.xml import HARDENED_OPTIONS

ATOM = "http://www.w3.org/2005/Atom"  # NOSONAR normative Atom XML namespace identifier, matched literally against parsed tags, never requested over the network
GEORSS = "http://www.georss.org/georss"  # NOSONAR normative GeoRSS XML namespace identifier, matched literally against parsed tags, never requested over the network
XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

#: the answer of the import references the core profile, like the export does
OWS_CONTEXT_CORE_PROFILE = f"{OWC_GEOJSON_REQ}/core"
#: the GeoJSON offering codes; an entry's operations land under one of these
WMS_OFFERING_CODE = f"{OWC_GEOJSON_REQ}/wms"
WFS_OFFERING_CODE = f"{OWC_GEOJSON_REQ}/wfs"
#: the operations the viewer supports per service; the ``REQUEST`` parameter
#: of a link may only declare one of these to become an operation
WMS_OPERATIONS = ("GetCapabilities", "GetMap", "GetFeatureInfo")
WFS_OPERATIONS = ("GetCapabilities", "DescribeFeatureType", "GetFeature")
#: the operation a link of a service takes part in when it declares no
#: ``REQUEST`` - the download spellings of the INSPIRE download encodings
DEFAULT_OPERATIONS = {"wms": "GetMap", "wfs": "GetFeature"}
DECLARED_OPERATIONS = {"wms": WMS_OPERATIONS, "wfs": WFS_OPERATIONS}
EPSG_CRS_TERM_PREFIX = "http://www.opengis.net/def/crs/EPSG/"

#: the content types a feed is served with; the legacy catalogue answers every
#: feed as ``application/xhtml+xml`` (#1886), a conformant server answers
#: ``application/atom+xml``, and xml types carry an Atom document too
ACCEPTED_CONTENT_TYPES = frozenset({
    "application/atom+xml", "application/xhtml+xml", "application/xml",
    "text/xml"})
ACCEPT_HEADER = ("application/atom+xml, application/xhtml+xml;q=0.9, "
                 "application/xml;q=0.8, text/xml;q=0.7")

FETCH_SCHEMES = frozenset({"http", "https"})

# the limits of one import; hitting any of them is an answered state
MAX_FEED_BYTES = 20 * 1024 * 1024
CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 10.0
FETCH_TIME_LIMIT = 15.0
PARSE_TIME_LIMIT = 10.0
MAX_DEPTH = 30
MAX_ENTRIES = 200
MAX_LINKS_PER_ENTRY = 200
MAX_SECTION_SAMPLES = 25
MAX_TEXT_LENGTH = 10_000

# the placeholders the legacy generator writes instead of data (#1886); they
# say "no value" and are never mapped into the context
RIGHTS_PLACEHOLDERS = frozenset({"none"})
RIGHTS_PLACEHOLDER_PREFIXES = ("no information",)

#: mirrors RFC_3339_TIME_SUFFIX_PATTERN of the frontend context validator; a
#: timestamp which does not match is missing data, never an invalid document
RFC_3339_PATTERN = re.compile(
    r"^\d{4}-\d{2}-\d{2}([Tt ]\d{2}:\d{2}:\d{2}(\.\d+)?"
    r"([Zz]|[+-]\d{2}:\d{2})?)?$")


class AtomImportError(Exception):
    """Why one import failed, in the codes the import endpoint answers with.

    The message is safe to answer: it never carries the fetched content, and
    url-bearing messages are built from the checked request address only.
    """

    def __init__(self, code, message, status=400):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = status


class FeedSession(GuardedSession):
    """The bounded read of one external feed.

    The host policy of ``GuardedSession`` is inherited, not re-implemented: a
    feed on an internal address is refused the same way as a preview or a
    probe (SEC-16). On top of it sit the bounds of one import: no redirect is
    followed (a feed is fetched at its own address or not at all), the body is
    bounded in bytes and wall time while streamed, and a transport failure is
    an answered ``AtomImportError`` rather than whatever ``requests``
    exception carries the url of the attempt.
    """

    def __init__(self, *args, max_bytes=MAX_FEED_BYTES,
                 connect_timeout=CONNECT_TIMEOUT, read_timeout=READ_TIMEOUT,
                 time_limit=FETCH_TIME_LIMIT, **kwargs):
        super().__init__(*args, **kwargs)
        self.max_bytes = max_bytes
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.time_limit = time_limit
        self.headers.update({
            "Accept": ACCEPT_HEADER,
            "User-Agent": "mrmap-ows-context-import/1.0",
        })

    def send(self, request, **kwargs):
        """The one GET of one feed, bounded and mapped onto import errors."""
        self._started_at = time.monotonic()
        kwargs.update(timeout=(self.connect_timeout, self.read_timeout),
                      stream=True, allow_redirects=False)
        try:
            with super().send(request, **kwargs) as response:
                if response.status_code >= 300:
                    # the body of a refusal is read away before the answer
                    # leaves: the closed context may only find a drained
                    # response, never one still holding its connection
                    self._drain(response)
                    if 300 <= response.status_code < 400:
                        raise AtomImportError(
                            "redirect",
                            gettext("the feed refused to be fetched at its "
                                    "own address: a redirect is not followed"),
                            502)
                    if response.status_code in (401, 403):
                        raise AtomImportError(
                            "denied", gettext("the feed denied the request"),
                            403)
                    raise AtomImportError(
                        "unavailable",
                        gettext("the feed answered http %(status)s")
                        % {"status": response.status_code}, 502)
                return self._buffer(response)
        except requests.exceptions.RequestException as error:
            # the exception of requests quotes the url of the attempt; the
            # answer of an import never repeats a url it did not check
            raise AtomImportError(
                "unreachable",
                gettext("the feed could not be fetched (%(failure)s)")
                % {"failure": type(error).__name__},
                502)

    def _drain(self, response):
        """The bounded read-away of a refused body.

        A refusal is an answer, not a feed: its body is never parsed, but it
        is still read away under the byte and time bounds of the fetch, so
        that the exchange never leaves an unread body holding its connection.
        Whatever breaks such a read is beside the point; the refusal status
        already is the answer.
        """
        if response._content_consumed:
            return
        size = 0
        try:
            for chunk in response.iter_content(64 * 1024):
                size += len(chunk)
                if size > self.max_bytes or \
                        time.monotonic() - self._started_at > self.time_limit:
                    break
        except OSError:
            # every ``requests`` transport exception is an ``OSError``, so the
            # parent covers the failures of a read-away which is beside the
            # point anyway: the refusal status already is the answer
            pass
        # requests releases the pooled connection on a consumed response;
        # an abandoned read leaves one less reason to keep it
        response._content_consumed = True

    def _buffer(self, response):
        """The streamed body under the byte and time bounds of one import."""
        chunks, size = [], 0
        for chunk in response.iter_content(64 * 1024):
            size += len(chunk)
            if size > self.max_bytes:
                raise AtomImportError(
                    "too_large",
                    gettext("the feed exceeds the %(limit)s byte limit of "
                            "one import") % {"limit": self.max_bytes}, 413)
            if time.monotonic() - self._started_at > self.time_limit:
                raise AtomImportError(
                    "unreachable",
                    gettext("the feed exceeded the time limit of one fetch"),
                    504)
            chunks.append(chunk)
        response._content = b"".join(chunks)
        response._content_consumed = True
        return response


@dataclass
class FeedLink:
    """One ``atom:link`` with its href checked, or with its drop reason."""
    rel: str
    href: str | None = None
    type: str | None = None
    title: str | None = None
    hreflang: str | None = None
    #: the legacy per-link bbox, already in the GeoJSON [w, s, e, n] order
    bbox: list | None = None
    drop_reason: str | None = None


@dataclass
class FeedEntry:
    title: str | None = None
    entry_id: str | None = None
    rights: str | None = None
    updated: str | None = None
    links: list[FeedLink] = field(default_factory=list)
    geometry: dict | None = None
    bbox: list | None = None
    #: the valid EPSG codes of the entry's ``atom:category`` terms, in order
    crs_codes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: the ``rel="section"`` children of the entry, collected or not
    sections_total: int = 0
    links_truncated: bool = False


@dataclass
class FeedDocument:
    feed_id: str | None = None
    title: str | None = None
    subtitle: str | None = None
    rights: str | None = None
    updated: str | None = None
    author: str | None = None
    lang: str | None = None
    links: list[FeedLink] = field(default_factory=list)
    crs_codes: list[str] = field(default_factory=list)
    entries: list[FeedEntry] = field(default_factory=list)
    #: every ``link`` child of every entry, collected or not
    sections_total: int = 0
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)


def _text(element) -> str | None:
    """The stripped text of an element, blank being no value."""
    if element is None:
        return None
    text = (element.text or "").strip()
    if not text:
        return None
    return text[:MAX_TEXT_LENGTH]


def _rfc3339_or_none(value) -> str | None:
    """The value when it reads as a RFC 3339 timestamp, else no value."""
    if value and RFC_3339_PATTERN.match(value):
        return value
    return None


def _now() -> str:
    """The fallback timestamp of a feed which declares none, like the export
    which answers the export time rather than an invalid empty timestamp."""
    return datetime.now(timezone.utc).isoformat()


def _checked_href(raw, base_url) -> tuple[str | None, str | None]:
    """The absolute URL of one link, or the reason it is not usable.

    A relative href resolves against the nearest ``xml:base``, falling back to
    the address the feed was fetched at - which is what "safely resolve" means
    here: only ``http`` and ``https`` survive, a url without a host is
    refused, and a url carrying credentials is dropped rather than redacted,
    so no secret of a foreign document ever enters the answered context.
    """
    href = (raw or "").strip()
    if not href:
        return None, gettext("blank href")
    try:
        joined = urljoin(base_url, href)
        parts = urlsplit(joined)
        scheme = parts.scheme.lower()
        if scheme not in FETCH_SCHEMES:
            return None, gettext("scheme %(scheme)s is not fetched") % {
                "scheme": scheme or "none"}
        if not parts.netloc:
            return None, gettext("url without a host")
        if parts.username or parts.password:
            return None, gettext("url carries credentials")
    except ValueError:
        return None, gettext("malformed url")
    return joined, None


def _numbers(text) -> list | None:
    """The finite floats of a whitespace separated value, or ``None``."""
    if not text:
        return None
    values = []
    for token in text.split():
        try:
            value = float(token)
        except ValueError:
            return None
        if not math.isfinite(value):
            return None
        values.append(value)
    return values or None


def _bbox_of(numbers) -> list | None:
    """The GeoJSON ``[w, s, e, n]`` of a lat/lon box in ``[s, w, n, e]``.

    Both legacy spellings - ``georss:box`` and the per-link ``bbox``
    attribute - are latitude/longitude first; GeoJSON and the OWS Context are
    longitude-first, and a value outside the WGS 84 ranges discards the
    geometry instead of relocating it: validate, never fix up.
    """
    if not numbers or len(numbers) != 4:
        return None
    south, west, north, east = numbers
    if not (-90 <= south <= 90 and -90 <= north <= 90
            and -180 <= west <= 180 and -180 <= east <= 180):
        return None
    if not (south < north and west < east):
        return None
    return [west, south, east, north]


def _polygon_of(numbers) -> dict | None:
    """The GeoJSON polygon of a lat/lon pair sequence, or ``None``.

    A whitespace-only polygon of the legacy generator has no numbers and is
    missing data; a ring of fewer than three distinct corners is refused
    rather than closed by guesswork.
    """
    if not numbers or len(numbers) < 4 or len(numbers) % 2:
        return None
    coordinates = []
    for lat, lon in zip(numbers[0::2], numbers[1::2], strict=True):
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        coordinates.append([lon, lat])
    if coordinates[0] != coordinates[-1]:
        coordinates.append(list(coordinates[0]))
    if len({tuple(point) for point in coordinates}) < 3:
        return None
    return {"type": "Polygon", "coordinates": [coordinates]}


def _point_of(numbers) -> dict | None:
    """The GeoJSON point of a lat/lon pair, or ``None``."""
    if not numbers or len(numbers) != 2:
        return None
    lat, lon = numbers
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {"type": "Point", "coordinates": [lon, lat]}


#: the supported GeoRSS geometry children: the element name, the parser of
#: its numbers, the entry attribute it lands on and the complaint it leaves
#: behind when its value is unusable; the order is the priority one entry may
#: answer with, since one entry is one feature
_GEOMETRY_CHILDREN = (
    ("polygon", _polygon_of, "geometry",
     gettext_lazy("not a usable lat/lon pair sequence")),
    ("box", _bbox_of, "bbox", gettext_lazy("not a usable lat/lon box")),
    ("point", _point_of, "geometry",
     gettext_lazy("not a usable lat/lon pair")),
)

#: the GeoRSS elements the adapter answers a geometry with, so the search for
#: an unsupported shape never re-reports one the priority search answered
_GEOMETRY_NAMES = frozenset(name for name, *_rest in _GEOMETRY_CHILDREN)


def _discard_reason(text, complaint) -> str:
    """Why a found geometry element could not be used: blank or unusable."""
    return gettext("carries no value") if not text else complaint


def _answer_geometry(entry_element, entry: FeedEntry) -> str | None:
    """Maps the GeoRSS geometry of an entry in priority order.

    One entry answers one geometry, so the children are tried in the priority
    order of ``_GEOMETRY_CHILDREN`` and the search continues past an element
    which carries nothing usable: the blank ``<georss:polygon/>`` placeholder
    of the legacy generator must not cost the feature the ``<georss:box/>``
    its feed declares beside it. Every element which was found and not used
    is answered as a warning, never dropped in silence. The name of the
    geometry which was set, or ``None``, is returned.
    """
    used = None
    for name, values_of, attribute, complaint in _GEOMETRY_CHILDREN:
        element = entry_element.find(f"{{{GEORSS}}}{name}")
        if element is None:
            continue
        text = _text(element)
        values = values_of(_numbers(text)) if text else None
        if values is None:
            entry.warnings.append(
                gettext("%(element)s discarded: %(reason)s") % {
                    "element": f"georss:{name}",
                    "reason": _discard_reason(text, complaint)})
            continue
        if used is not None:
            entry.warnings.append(
                gettext("%(element)s discarded: georss:%(used)s already "
                        "answers the geometry of the entry")
                % {"element": f"georss:{name}", "used": used})
            continue
        setattr(entry, attribute, values)
        used = name
    return used


def _warn_unanswered_geometry(entry_element, entry: FeedEntry):
    """Answers a GeoRSS child the priority search left without geometry."""
    for other in entry_element:
        if not isinstance(other.tag, str) \
                or not other.tag.startswith(f"{{{GEORSS}}}"):
            continue
        localname = etree.QName(other).localname
        if localname in _GEOMETRY_NAMES:
            # the priority search was the one to answer this element, and it
            # did: saying the element is unsupported besides would be a lie
            continue
        entry.warnings.append(
            gettext("%(element)s is no supported GeoRSS geometry: the "
                    "feature stays without geometry")
            % {"element": localname})
        return


def _geometry_of(entry_element, entry: FeedEntry):
    """Maps the GeoRSS geometry of an entry: polygon, box or point.

    Anything else - a line, a value out of range, a blank placeholder -
    leaves the feature without geometry plus its warning; a missing geometry
    is honest, an invented one is not.
    """
    if _answer_geometry(entry_element, entry) is not None:
        return
    _warn_unanswered_geometry(entry_element, entry)


def _crs_code_of_term(term) -> str | None:
    """The EPSG code of a CRS term url, or ``None``.

    Both normative spellings are read - ``.../def/crs/EPSG/<code>`` and the
    authority-versioned ``.../def/crs/EPSG/0/<code>``. The legacy placeholder
    term ending in a bare ``EPSG/`` declares nothing and is dropped.
    """
    term = (term or "").strip()
    if not term.startswith(EPSG_CRS_TERM_PREFIX):
        return None
    code = term[len(EPSG_CRS_TERM_PREFIX):]
    if code.startswith("0/"):
        code = code[2:]
    return code if code.isdigit() and int(code) > 0 else None


def _crs_codes_of(element) -> list[str]:
    """The valid EPSG codes the ``atom:category`` children declare."""
    codes = []
    for category in element.findall(f"{{{ATOM}}}category"):
        code = _crs_code_of_term(category.get("term"))
        if code and code not in codes:
            codes.append(code)
    return codes


def _base_of(element, fallback) -> str:
    """The base url of an element: its ``xml:base``, resolved over the chain.

    lxml answers the nearest declared ``xml:base`` in ``.base`` and ``None``
    without one, where the address the feed was fetched at is the base. A
    relative ``xml:base`` is resolved over that address, never used raw.
    """
    base = element.base
    if not base:
        return fallback
    try:
        scheme = urlsplit(base).scheme.lower()
    except ValueError:
        return fallback
    if scheme in FETCH_SCHEMES:
        return base
    return urljoin(fallback, base)


def _link_of(link_element, base_url) -> FeedLink:
    rel = (link_element.get("rel") or "alternate").strip().lower() or "alternate"
    link = FeedLink(
        rel=rel,
        type=(link_element.get("type") or "").strip() or None,
        title=_text(link_element),
        hreflang=(link_element.get("hreflang") or "").strip() or None,
    )
    # lxml resolves xml:base over the ancestor chain into `.base`; the
    # fetched address is the fallback of a document which declares none
    link.href, link.drop_reason = _checked_href(
        link_element.get("href"), _base_of(link_element, base_url))
    if link.href and (link_element.get("bbox") or "").strip():
        link.bbox = _bbox_of(_numbers(link_element.get("bbox").strip()))
        if link.bbox is None:
            link.drop_reason = (link.drop_reason + "; "
                                if link.drop_reason else "") \
                + gettext("bbox is not a usable lat/lon box")
    return link


def _depth_of(element) -> int:
    depth = 0
    while element is not None:
        depth += 1
        element = element.getparent()
    return depth


#: the single valued non-entry children of the feed element: the element name,
#: the document attribute it fills and the sub element to read (``None`` being
#: the text of the child itself)
_FEED_TEXT_CHILDREN = (
    ("author", "author", f"{{{ATOM}}}name"),
    ("title", "title", None),
    ("subtitle", "subtitle", None),
    ("rights", "rights", None),
    ("updated", "updated", None),
    ("id", "feed_id", None),
)


def _feed_child_of(feed: FeedDocument, element, base_url, max_links):
    """Records one finished non-entry child of the feed element."""
    local = etree.QName(element).localname
    if local == "link":
        _feed_link_of(feed, element, base_url, max_links)
    elif local == "category":
        _feed_crs_of(feed, element)
    else:
        _feed_text_of(feed, element, local)


def _feed_link_of(feed: FeedDocument, element, base_url, max_links):
    """The one ``atom:link`` child of the feed, bounded in count."""
    if len(feed.links) >= max_links:
        feed.truncated = True
        return
    link = _link_of(element, base_url)
    feed.links.append(link)
    if feed.lang is None:
        feed.lang = link.hreflang


def _feed_crs_of(feed: FeedDocument, element):
    """The EPSG code of one ``atom:category`` child of the feed."""
    code = _crs_code_of_term(element.get("term"))
    if code and code not in feed.crs_codes:
        feed.crs_codes.append(code)


def _feed_text_of(feed: FeedDocument, element, local):
    """The first value of a single valued feed child, the first one wins."""
    for name, attribute, query in _FEED_TEXT_CHILDREN:
        if local != name:
            continue
        if getattr(feed, attribute) is None:
            setattr(feed, attribute,
                    _text(element if query is None else element.find(query)))
        return


def parse_feed(content: bytes, base_url: str, *,
               max_entries=MAX_ENTRIES, max_links=MAX_LINKS_PER_ENTRY,
               max_depth=MAX_DEPTH,
               time_limit=PARSE_TIME_LIMIT) -> FeedDocument:
    """The streamed reading of one Atom document into a `FeedDocument`.

    ``base_url`` is the address the feed was fetched at, the fallback of the
    ``xml:base`` resolution. The document is read with the hardened option
    set of ``registry.helper.xml`` - an entity stays unexpanded and no
    declared system literal is fetched - and, because of the 246,068 link
    stress case of #1886, element by element: a link of an entry is consumed
    into its collected reference or counted and released while the stream
    advances, and a finished entry is released once recorded, so one entry of
    a hundred thousand links holds its bounded references and its totals,
    never its elements.
    """
    started = time.monotonic()
    stream = _FeedStream(FeedDocument(), base_url, max_entries, max_links,
                         max_depth)
    try:
        events = etree.iterparse(
            BytesIO(content), events=("start", "end"), **HARDENED_OPTIONS)
        for event, element in events:
            if time.monotonic() - started > time_limit:
                raise AtomImportError(
                    "unreachable",
                    gettext("the feed exceeded the time limit of one parse"),
                    504)
            stream.handle(event, element)
    except etree.XMLSyntaxError as error:
        raise AtomImportError(
            "malformed",
            gettext("the feed is not a well-formed XML document (%(error)s)")
            % {"error": error.msg}, 422)
    if stream.root is None:
        raise AtomImportError(
            "malformed", gettext("the feed holds no root element"), 422)
    return stream.feed


class _FeedStream:
    """The answer of the stream so far: the document, its open entry and
    the tally of the links the entry has already given up."""

    def __init__(self, feed, base_url, max_entries, max_links, max_depth):
        self.feed = feed
        self.base_url = base_url
        self.max_entries = max_entries
        self.max_links = max_links
        self.max_depth = max_depth
        self.root = None
        self.entry_element = None
        self.entry_links: list[FeedLink] = []
        self.entry_sections = 0
        self.entry_overflow = False

    def handle(self, event, element):
        """Records one finished element of the stream and releases it."""
        if event == "start":
            self._start(element)
        else:
            self._end(element)

    def _start(self, element):
        parent = element.getparent()
        if parent is None:
            if element.tag != f"{{{ATOM}}}feed":
                raise AtomImportError(
                    "not_a_feed", gettext("the document is not an Atom feed"),
                    422)
            self.root = element
            self.feed.lang = (element.get(XML_LANG) or "").strip() or None
        elif _depth_of(element) > self.max_depth:
            raise AtomImportError(
                "malformed",
                gettext("the feed nests deeper than %(levels)s levels")
                % {"levels": self.max_depth}, 422)
        elif parent is self.root and element.tag == f"{{{ATOM}}}entry":
            self.entry_element = element
            self.entry_links = []
            self.entry_sections = 0
            self.entry_overflow = False

    def _end(self, element):
        # comments and processing instructions carry no data
        if not isinstance(element.tag, str):
            return
        if element.getparent() is self.root:
            self._feed_child(element)
        elif self._is_entry_link(element):
            self._entry_link(element)

    def _feed_child(self, element):
        if element.tag == f"{{{ATOM}}}entry":
            _consume_entry(
                self.feed, element, self.entry_links, self.entry_sections,
                self.entry_overflow, self.max_entries)
            self.entry_element = None
        else:
            _feed_child_of(self.feed, element, self.base_url, self.max_links)
            element.clear()

    def _is_entry_link(self, element) -> bool:
        return self.entry_element is not None \
            and element.tag == f"{{{ATOM}}}link" \
            and element.getparent() is self.entry_element

    def _entry_link(self, element):
        # the link is consumed into its reference or its count here,
        # its elements never outlive this iteration
        link = _link_of(element, self.base_url)
        self.entry_sections += link.rel == "section"
        if len(self.entry_links) < self.max_links:
            self.entry_links.append(link)
        else:
            self.feed.truncated = True
            self.entry_overflow = True
        element.clear()


def _consume_entry(feed, element, links, sections, overflow, max_entries):
    """Records one finished entry and releases its elements again."""
    if len(feed.entries) < max_entries:
        entry = FeedEntry(
            title=_text(element.find(f"{{{ATOM}}}title")),
            entry_id=_text(element.find(f"{{{ATOM}}}id")),
            rights=_text(element.find(f"{{{ATOM}}}rights")),
            updated=_text(element.find(f"{{{ATOM}}}updated")),
            links=links,
            sections_total=sections,
            links_truncated=overflow)
        _geometry_of(element, entry)
        entry.crs_codes = _crs_codes_of(element)
        feed.entries.append(entry)
        feed.sections_total += sections
    else:
        # an entry beyond the entry bound still counts what it carries
        feed.truncated = True
        feed.sections_total += sections
    element.clear()
    while element.getprevious() is not None:
        del element.getparent()[0]


def _query_params(href: str) -> dict:
    """The case-insensitive key value pairs of a reference's query.

    A literal ``+`` is escaped before the parse. An OGC KVP reference is a
    URL, and RFC 3986 makes a plus of a query a plus, not the space of form
    encoding: reading it as a space would corrupt exactly the values which
    answer a service - the media types ``application/gml+xml`` and
    ``image/svg+xml`` are written literally by the publishers of download
    services, while an already escaped ``%2B`` still decodes to the same one.
    """
    try:
        query = parse_qs(urlsplit(href).query.replace("+", "%2B"),
                         keep_blank_values=True)
    except ValueError:
        return {}
    return {key.upper(): values for key, values in query.items()}


def _declared_service_operation(params: dict) -> tuple[str | None, str | None]:
    """The ``(service, operation)`` a link URL declares about itself.

    An INSPIRE download link is an OGC KVP request: ``SERVICE`` and
    ``REQUEST`` are written into the reference by the publisher, so reading
    them is validation, not inference. A link which declares no known service
    is a plain reference; it is kept as a link of its resource and never
    dressed up as an operation, and a ``REQUEST`` the viewer does not support
    keeps the reference as a link too.
    """
    service = (params.get("SERVICE") or [""])[0].strip().lower()
    known = DECLARED_OPERATIONS.get(service)
    if not known:
        return None, None
    request = (params.get("REQUEST") or [""])[0].strip()
    if not request:
        return service, DEFAULT_OPERATIONS[service]
    for operation in known:
        if request.lower() == operation.lower():
            return service, operation
    return None, None


def _format_of(params: dict, link: FeedLink) -> str | None:
    """The format a reference declares for itself: ``type``, then its query.

    The query keys are the spellings the OGC KVP bindings write a format
    with: ``FORMAT`` of WMS, ``INFO_FORMAT`` of GetFeatureInfo and
    ``OUTPUTFORMAT`` of WFS GetFeature - the same parameter the capabilities
    parser of the frontend writes when it builds a GetFeature itself.
    """
    if link.type:
        return link.type
    for key in ("FORMAT", "INFO_FORMAT", "OUTPUTFORMAT"):
        value = (params.get(key) or [""])[0].strip()
        if value:
            return value
    return None


def _rights_of(*values) -> str | None:
    """The first value which is a real statement, legacy placeholders aside."""
    for value in values:
        if not value:
            continue
        lowered = value.strip().lower()
        if not lowered or lowered in RIGHTS_PLACEHOLDERS \
                or lowered.startswith(RIGHTS_PLACEHOLDER_PREFIXES):
            continue
        return value
    return None


def _resource_of(entry: FeedEntry, feed: FeedDocument) \
        -> tuple[dict | None, str | None]:
    """The OWS feature of one entry, or ``(None, skip reason)``.

    Atom link inheritance (RFC 4287 s 4.2.6.1): the links of the feed apply
    to an entry which carries none of its own - which is the shape of the WFS
    variant feeds of #1886, where the download reference lives at the feed.
    """
    usable, reason = _usable_links_of(entry, feed)
    if usable is None:
        return None, reason

    properties: dict = {
        "title": entry.title,
        "updated": _rfc3339_or_none(entry.updated)
        or _rfc3339_or_none(feed.updated) or _now(),
    }
    operations, plain_links, formats = _answer_links(usable)
    crs_codes = _declared_crs_codes_of(entry, feed)
    properties.update(_entry_answer_of(entry, feed, crs_codes))
    if formats:
        properties["formats"] = formats
    if plain_links:
        # the references of a resource are the members of one ``links``
        # object, never a bare list: what an entry references besides its
        # declared operations is the data of the feature
        properties["links"] = {"data": plain_links}
    if operations:
        properties["offerings"] = [
            _offering_of(code, offering, crs_codes)
            for code, offering in operations.items()]

    feature: dict = {"type": "Feature", "properties": properties}
    if entry.entry_id:
        feature["id"] = entry.entry_id
    if entry.geometry is not None:
        feature["geometry"] = entry.geometry
    else:
        # the entry's own georss:box first, then the legacy per-link bbox
        # variant: the section links of a tile grid carry the WGS 84 corner
        # pair of their part
        bbox = entry.bbox or next(
            (link.bbox for link in usable if link.bbox), None)
        if bbox is not None:
            feature["bbox"] = bbox
    return feature, None


def _usable_links_of(entry: FeedEntry, feed: FeedDocument):
    """The references an entry arrives with, or ``(None, skip reason)``."""
    if not entry.title:
        return None, gettext("the entry declares no title")
    links = entry.links or [
        link for link in feed.links if link.rel not in ("self", "edit")]
    # a self or edit reference points back at the feed machinery, not at
    # data: an entry which references nothing besides it references nothing
    usable = [link for link in links
              if link.href and link.rel not in ("self", "edit")]
    # an entry which declares no reference at all is content in its own
    # right and arrives as a bare feature; only an entry whose references
    # were named and none of them usable is an honest skip
    if links and not usable:
        dropped = sorted({link.drop_reason for link in links
                          if link.drop_reason})
        return None, (gettext("no usable reference")
                      + (f" ({'; '.join(dropped)})" if dropped else ""))
    return usable, None


def _answer_links(links):
    """The ``(operations, plain links, formats)`` the references answer with.

    The operations are bucketed per offering, and an offering remembers the
    formats the very references which built it declare: the viewer negotiates
    the response format of an offering over the references of that offering,
    so a format of a section part or of another service is never counted as a
    format this offering answers with.
    """
    operations: dict[str, dict] = {}
    plain_links = []
    formats = []
    for link in links:
        params = _query_params(link.href)
        declared_format = _format_of(params, link)
        if link.rel == "section":
            # the parts are the lazy retrieval of whoever opens the reference,
            # they travel in the section summary and as the bbox source of the
            # feature, never as links or operations of it
            if declared_format and declared_format not in formats:
                formats.append(declared_format)
            continue
        service, operation = _declared_service_operation(params)
        if declared_format and declared_format not in formats:
            formats.append(declared_format)
        if service is None:
            plain_links.append(_reference_of(link))
            continue
        _add_operation(operations, service, operation, link, declared_format)
    return operations, plain_links, formats


def _offering_of(code: str, offering: dict, crs_codes: list) -> dict:
    """One offering of a resource, with the extensions the viewer reads.

    ``outputFormats``, ``defaultCrs`` and ``otherCrs`` are the offering
    extensions ``wfsToOWSResources`` of the frontend capabilities parser gives
    a parsed WFS: the viewer negotiates a renderable GetFeature over these
    members of the offering - never over the descriptive ``crs`` and
    ``formats`` of the resource, which stay what they always were: what the
    entry declared, answered as itself.
    """
    built: dict = {"code": code, "operations": offering["operations"]}
    if offering["formats"]:
        built["outputFormats"] = list(offering["formats"])
    if code == WFS_OFFERING_CODE and crs_codes:
        built["defaultCrs"] = f"EPSG:{crs_codes[0]}"
        if len(crs_codes) > 1:
            built["otherCrs"] = [f"EPSG:{other}" for other in crs_codes[1:]]
    return built


def _reference_of(link: FeedLink) -> dict:
    """One download reference of an entry, as it travels in the properties."""
    reference = {"rel": link.rel, "href": link.href}
    if link.type:
        reference["type"] = link.type
    if link.title:
        reference["title"] = link.title
    return reference


def _add_operation(operations, service, operation, link, declared_format):
    """Records one declared operation of its offering, once per reference."""
    offering_code = (WMS_OFFERING_CODE if service == "wms"
                     else WFS_OFFERING_CODE)
    offering = operations.setdefault(
        offering_code, {"operations": [], "formats": []})
    if declared_format and declared_format not in offering["formats"]:
        offering["formats"].append(declared_format)
    if any(existing["code"] == operation and existing["href"] == link.href
           for existing in offering["operations"]):
        return
    built = {"code": operation, "method": "GET", "href": link.href,
             "active": True}
    if declared_format:
        built["type"] = declared_format
    offering["operations"].append(built)


def _declared_crs_codes_of(entry: FeedEntry, feed: FeedDocument) -> list:
    """The EPSG codes an entry declares, or those of its feed without any."""
    return entry.crs_codes or feed.crs_codes


def _entry_answer_of(entry: FeedEntry, feed: FeedDocument, crs_codes: list) \
        -> dict:
    """The descriptive properties the entry and its feed answer with."""
    properties: dict = {}
    if entry.entry_id:
        properties["identifier"] = entry.entry_id
    rights = _rights_of(entry.rights, feed.rights)
    if rights:
        properties["rights"] = rights
    if feed.author:
        properties["provider"] = feed.author
    if crs_codes:
        properties["crs"] = f"EPSG:{crs_codes[0]}"
        if len(crs_codes) > 1:
            properties["crs_alternatives"] = [
                f"EPSG:{code}" for code in crs_codes[1:]]
    return properties


def sections_summary(feed: FeedDocument) -> dict:
    """What the section links of the feed are, without being them.

    The part retrieval of the import is lazy by construction: the summary
    counts every section link the stream has seen and hands out a bounded
    number of its references; retrieving one is the decision of whoever
    opens it, never of the import.
    """
    samples = []
    for link in _section_links_of(feed):
        if len(samples) >= MAX_SECTION_SAMPLES:
            break
        samples.append(_section_sample_of(link))
    return {"total": feed.sections_total, "returned": len(samples),
            "truncated": feed.sections_total > len(samples), "links": samples}


def _section_links_of(feed: FeedDocument):
    """The usable section links of the feed, entry by entry, in stream order."""
    for entry in feed.entries:
        for link in entry.links:
            if link.rel == "section" and link.href:
                yield link


def _section_sample_of(link: FeedLink) -> dict:
    """One section reference, as the summary hands it out."""
    sample = {"href": link.href}
    if link.type:
        sample["type"] = link.type
    if link.bbox:
        sample["bbox"] = link.bbox
    return sample


def build_ows_context(feed: FeedDocument, source_uri: str) \
        -> tuple[dict, list, list]:
    """The transient context document, its skipped entries and its warnings.

    The document mirrors ``registry.models.mapcontext.as_ows_context`` - a
    FeatureCollection with the core profile reference - so the frontend
    validator and viewer read an import exactly like an export. Entries which
    can not be referenced honestly are listed, with their reason, instead of
    arriving as features.
    """
    features, skipped, warnings = [], [], list(feed.warnings)
    for entry in feed.entries:
        warnings.extend(entry.warnings)
        feature, reason = _resource_of(entry, feed)
        if reason is not None:
            skipped.append({"title": entry.title, "reason": reason})
            continue
        features.append(feature)

    properties: dict = {
        "title": feed.title or source_uri,
        "lang": feed.lang or str(settings.LANGUAGE_CODE),
        "updated": _rfc3339_or_none(feed.updated) or _now(),
        "links": {"profiles": [OWS_CONTEXT_CORE_PROFILE]},
    }
    if feed.subtitle:
        properties["subtitle"] = feed.subtitle
    rights = _rights_of(feed.rights)
    if rights:
        properties["rights"] = rights
    context = {
        "type": "FeatureCollection",
        "id": f"urn:uuid:{uuid4()}",
        "properties": properties,
        "features": features,
    }
    return context, skipped, warnings


def _require_checked_url(url) -> str:
    """The validated feed address; a bad one is the caller's error, 400."""
    url = (url or "").strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        parts = None
    if parts is None or parts.scheme.lower() not in FETCH_SCHEMES \
            or not parts.netloc or parts.username or parts.password:
        raise AtomImportError(
            "invalid_url",
            gettext("the feed url must be an http(s) url with a host and "
                    "without credentials"), 400)
    return url


def import_atom_feed(url: str, *, session=None) -> dict:
    """The transient OWS Context of one external ATOM feed.

    Answers the document plus its import answer: the source uri, the feed
    summary with its declared references, the bounded section summary the
    lazy part retrieval reads, the skipped entries with their reasons and the
    warnings of what was refused. Nothing is persisted and no referenced part
    is fetched - the referenced manifests travel as references only.
    """
    url = _require_checked_url(url)
    session = session or FeedSession()
    prepared = session.prepare_request(requests.Request(
        "GET", url, headers={"Accept": ACCEPT_HEADER}).prepare())
    response = session.send(prepared)
    content_type = (response.headers.get("Content-Type") or "").split(";")[0]
    content_type = content_type.strip().lower()
    if content_type not in ACCEPTED_CONTENT_TYPES:
        raise AtomImportError(
            "content_type",
            gettext("the address answered %(content_type)s, which is not a "
                    "feed")
            % {"content_type": content_type
               or gettext("no content type")}, 415)

    feed = parse_feed(response.content, response.url or url)
    context, skipped, warnings = build_ows_context(feed, url)
    return {
        "context": context,
        "source_uri": url,
        "feed": {
            "id": feed.feed_id,
            "title": feed.title,
            "subtitle": feed.subtitle,
            "rights": _rights_of(feed.rights),
            "updated": feed.updated,
            "author": feed.author,
            "links": [
                {key: value for key, value in (
                    ("rel", link.rel), ("href", link.href),
                    ("type", link.type)) if value is not None}
                for link in feed.links if link.href],
        },
        "sections": sections_summary(feed),
        "skipped": skipped,
        "warnings": warnings,
        "truncated": feed.truncated,
    }
