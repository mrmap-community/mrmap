"""The read-only OGC API Records surface of the catalogue (RECORDS-3, #1907).

The OGC API Records core resources answered from the *same* records, the same
queryables and the same merged, deterministic paging as ``/csw``: the record
tables are queried through :mod:`csw.queryables` and ordered and sliced
through :func:`csw.elementsets.merged_page`, so no second search engine and no
second copy of any metadata is introduced (#1906 decision record, route B).

The surface answers JSON and GeoJSON only. The JSON:API of ``/api`` is a
second contract over the same records, and this module never reads or writes
it; in particular a record is never created, updated or deleted here.

Deployment posture: every route sits behind ``MRMAP_OGC_API_RECORDS_ENABLED``
and the surface stays unpublished until RECORDS-4 (authorization) and
RECORDS-5 (publish) are done. The flag is asked per request, so while it is
off every route answers 404 like a path which does not exist.

Authorization boundary (the subject of RECORDS-4): like ``/csw``, the surface
is anonymous and answers the whole catalogue, and it is strictly read-only:
there is no write path and no service credential in this module. A record
whose stored document is unreadable is refused as a whole rather than
answered partially, and no upstream URL, credential or exception text ever
travels in a response.
"""
import json
import logging
from dataclasses import dataclass, field
from functools import wraps
from typing import Optional
from urllib.parse import urlencode

from dateutil.parser import isoparse
from django.conf import settings
from django.contrib.gis.geos import Polygon
from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

from csw.elementsets import merged_page, sortable_field
from csw.queryables import (
    SEARCH_VECTOR,
    application_records,
    count_records,
    dataset_records,
    search_filter,
    service_records,
)
from registry.enums.iso import LanguageChoices
from registry.models.metadata import (
    ApplicationMetadataRecord,
    DatasetMetadataRecord,
    ServiceMetadataRecord,
)

logger = logging.getLogger('registry.views_ows.records')

#: The ISO 639-2 code of a stored language value: the record table keeps the
#: integer of :class:`~registry.enums.iso.LanguageChoices`, the record document
#: answers the three letter code — the spelling the catalogue's ISO documents
#: carry. The enum is the single source, no second mapping is kept here.
_LANGUAGE_CODES = {member.value: member.label for member in LanguageChoices}

CONFORMANCE = (
    "http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/core",
    "http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/json",
    "http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/oas30",
    "http://www.opengis.net/spec/ogcapi-common-2/1.0/conf/collections",
    "http://www.opengis.net/spec/ogcapi-records-1/1.0/conf/core",
    "http://www.opengis.net/spec/ogcapi-records-1/1.0/conf/json",
    "http://www.opengis.net/spec/ogcapi-records-1/1.0/conf/record-core",
)

#: The three record tables are the three collections of the surface. The
#: collection names are the hierarchy levels of the catalogue, so a collection
#: id is one more spelling of an existing concept and no second classification
#: is invented next to ``MetadataRecord.HierarchyLevelChoices``.
COLLECTIONS = {
    "dataset": {
        "model": DatasetMetadataRecord,
        "search": dataset_records,
        "description": "Dataset metadata records of this catalogue.",
    },
    "service": {
        "model": ServiceMetadataRecord,
        "search": service_records,
        "description": "Service metadata records of this catalogue.",
    },
    "application": {
        "model": ApplicationMetadataRecord,
        "search": application_records,
        "description": "Application metadata records of this catalogue.",
    },
}

#: The limit of one items page. The same ceiling ``/csw`` sets on maxRecords
#: (#1151): an unbounded page is not something the surface may answer.
MAX_ITEMS_COUNT = 1000
#: The sort criteria an items request may name. The names are CSW queryable
#: names answered from :data:`csw.queryables.FIELD_MAP`, so ``title`` orders by
#: the same column a ``GetRecords`` sorts ``title`` on;
#: :func:`csw.elementsets.sortable_field` is the authority for whether a name
#: is sortable at all. The record id is not among them: the merged page is
#: already ordered by primary key as its tie breaker (#1151), and ordering it
#: *against* that tie breaker would reorder a contract this surface must not
#: contradict.
SORTABLE_ITEM_NAMES = ("title", "date", "modified")

GEOJSON = "application/geo+json"
JSON = "application/json"
JSONLD_TYPE = "Dataset"
CRS84 = "http://www.opengis.net/def/crs/OGC/1.3/CRS84"
#: The title of the landing page, answered in the ``root`` link of every
#: document of the surface.
LANDING_PAGE_TITLE = "Landing page of this surface"


class BadRequest(Exception):
    """A request the surface refuses with 400 and an OGC exception report.

    Only ``str`` messages may be raised: the message is answered verbatim and
    must never carry upstream content or exception chains from the database.
    """

    def __init__(self, message):
        if not isinstance(message, str):
            raise TypeError("a BadRequest message must be a plain string")
        super().__init__(message)
        self.message = message


@dataclass
class _Params:
    """The parsed and validated query parameters of an items request."""
    limit: int = MAX_ITEMS_COUNT
    offset: int = 0
    q: Optional[str] = None
    bbox: Optional[tuple] = None
    datetime: Optional[tuple] = None
    sortby: list = field(default_factory=list)


def _ogc_exception(status, code, description):
    """The OGC API common exception report of one refused request."""
    return JsonResponse(
        {"code": code, "description": description},
        status=status,
        content_type=JSON,
    )


def records_enabled(view):
    """Guard one view of the surface behind the deployment's feature flag.

    The flag is asked when the request arrives, never when the URLconf is
    imported: the disabled surface answers every one of its paths as 404, the
    same answer an unknown path gets, so nothing leaks that it exists — and
    both postures run through the same routing, which is what makes the
    disabled posture testable (#1907).
    """
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if not getattr(settings, "MRMAP_OGC_API_RECORDS_ENABLED", False):
            return _ogc_exception(404, "NotFound", "This path does not exist.")
        return view(request, *args, **kwargs)
    return guarded


def _json(response_body, geojson=False):
    """Answer a document of this surface.

    ``safe=False`` is deliberate: the documents are plain dicts and lists
    built here, no model instance travels in them.
    """
    return JsonResponse(
        response_body,
        safe=False,
        content_type=GEOJSON if geojson else JSON,
    )


def _base_url(request):
    """The absolute base of the surface, built from the request only.

    No host name is configured anywhere for the OGC surface:
    ``USE_X_FORWARDED_HOST`` is the deployment's decision (settings) and nginx
    forwards the public host, so the links are stable behind the reverse proxy
    and contain no internal host (#1907).
    """
    return request.build_absolute_uri("/ogcapi/records")


def _link(rel, href, title, _type=None, **extra):
    link = {
        "rel": rel,
        "type": _type or JSON,
        "href": href,
        "title": title,
    }
    link.update(extra)
    return link


def _query_string(request, **overrides):
    """The request's query string with the given parameters replaced.

    Paging links are built this way: the client's filters survive a page hop
    verbatim, and only the names the surface itself sets (``limit``,
    ``offset``) are the ones being answered.
    """
    params = {
        key: values[-1] for key, values in request.GET.lists()
        if values and key not in overrides
    }
    params.update({k: v for k, v in overrides.items() if v is not None})
    return urlencode(params)


def _rfc3339(value):
    """One datetime as an RFC 3339 string, or ``None`` for an open bound.

    ``None`` is a legal half of an OGC interval and is answered as such.
    Naive values are interpreted in the current time zone, exactly like the
    CSW element sets interpret them.
    """
    if value is None:
        return None
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.get_current_timezone())
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


# -- records to documents ---------------------------------------------------


def _record_links(base, collection, pk):
    """The links of one record document.

    No ``alternate`` into the JSON:API: that contract lives under ``/api``
    with its own resource names, its own serializers and its own auth, and
    inventing a parallel spelling of a record id there would advertise a
    route which does not exist. The JSON/GeoJSON of this surface and the
    JSON:API stay separate documents over the same records, each linked from
    its own root.
    """
    href = f"{base}/collections/{collection}/items/{pk}"
    collection_href = f"{base}/collections/{collection}"
    return [
        _link("self", href, f"Record {pk}", GEOJSON),
        _link("collection", collection_href, f"Collection {collection}"),
        _link("root", base, LANDING_PAGE_TITLE),
    ]


def _content_datetime(record):
    """The record's temporal extent as RFC 3339 ``start/end`` or ``None``.

    A null bound of the extent is an open bound and is answered as ``..``; a
    record without any time extent has no content datetime at all.
    """
    extent = record.time_extents.first()
    if extent is None or (extent.begin is None and extent.end is None):
        return None
    return f"{_rfc3339(extent.begin) or '..'}/{_rfc3339(extent.end) or '..'}"


def _record_properties(record):
    properties = {
        "id": str(record.pk),
        "type": JSONLD_TYPE,
        "title": record.title,
        "description": record.abstract,
        "keyword": list(record.keywords.values_list("keyword", flat=True)),
        "language": [
            _LANGUAGE_CODES.get(value, str(value))
            for value in record.languages.values_list("value", flat=True)],
        "datetime": _content_datetime(record),
        "updated": _rfc3339(record.date_stamp),
    }
    return {k: v for k, v in properties.items() if v not in (None, [])}


def _record_geometry(record):
    """The record's bounding geometry as a GeoJSON geometry, or ``None``.

    The stored geometry is transformed to WGS84 by the database (the field is
    a GeoDjango geometry with a known SRID); reading its GeoJSON keeps this
    module free of any GDAL handling of its own. An unreadable geometry
    refuses the *geometry*, not the record: the catalogue still answers what
    its stored document vouches for.
    """
    if record.bounding_geometry is None:
        return None
    try:
        return json.loads(record.bounding_geometry.json)
    except (ValueError, TypeError):
        logger.warning(
            "Record %s has a bounding geometry which cannot be exported "
            "as GeoJSON; the record is answered without it.", record.pk)
        return None


def _record_bbox(record):
    if record.bounding_geometry is None:
        return None
    try:
        extent = record.bounding_geometry.extent
    except Exception:
        return None
    return list(extent) if all(c is not None for c in extent) else None


def _record_document(record, base, collection):
    document = {
        "id": str(record.pk),
        "type": "Feature",
        "conformanceClasses": [
            "http://www.opengis.net/spec/ogcapi-records-1/1.0/req/record-core"],
        "geometry": _record_geometry(record),
        "properties": _record_properties(record),
        "links": _record_links(base, collection, record.pk),
    }
    bbox = _record_bbox(record)
    if bbox:
        document["bbox"] = bbox
    return document


# -- query parameter parsing -------------------------------------------------


def _parse_bbox(value):
    """The ``bbox`` parameter as its four horizontal bounds, or ``BadRequest``.

    A three dimensional bbox carries its vertical pair between the horizontal
    ones (OGC API common, C.11: ``minx,miny,minz,maxx,maxy,maxz``); only the
    horizontal rectangle is filterable, the vertical pair is verified and
    dropped. Only CRS84 is answered, the default and only coordinate reference
    system the filter declares; a ``bbox-crs`` naming anything else is refused
    the same way an unknown sort criterion is.
    """
    parts = [part.strip() for part in (value or "").split(",")]
    try:
        numbers = tuple(float(part) for part in parts)
    except (TypeError, ValueError):
        raise BadRequest(
            "parameter 'bbox' must be a comma separated list of numbers")
    if len(numbers) == 4:
        minimum_x, minimum_y, maximum_x, maximum_y = numbers
    elif len(numbers) == 6:
        (minimum_x, minimum_y, _minimum_z,
         maximum_x, maximum_y, maximum_z) = numbers
        if _minimum_z > maximum_z:
            raise BadRequest(
                "parameter 'bbox' must have increasing coordinates")
    else:
        raise BadRequest("parameter 'bbox' must have four or six numbers")
    if minimum_x > maximum_x or minimum_y > maximum_y:
        raise BadRequest("parameter 'bbox' must have increasing coordinates")
    # the numbers become coordinates of a CRS84 geometry; verifying their range
    # here keeps nonsense out of the spatial filter instead of letting the
    # database weigh it
    if not (-180 <= minimum_x <= 180 and -180 <= maximum_x <= 180
            and -90 <= minimum_y <= 90 and -90 <= maximum_y <= 90):
        raise BadRequest(
            "parameter 'bbox' is outside the CRS84 coordinate range")
    return minimum_x, minimum_y, maximum_x, maximum_y


def _parse_datetime(value):
    """The ``datetime`` parameter as its two verified RFC 3339 bounds.

    The value is verified here, at the boundary; it never reaches the query as
    text and is never concatenated into anything executed.
    """
    bounds = (value or "").split("/")
    if len(bounds) not in (1, 2):
        raise BadRequest(
            "parameter 'datetime' must be a date-time or an interval")
    parsed = []
    for bound in bounds:
        bound = bound.strip()
        if bound in ("", ".."):
            parsed.append(None)
            continue
        try:
            parsed.append(isoparse(bound))
        except ValueError:
            raise BadRequest(
                f"parameter 'datetime' has an invalid RFC 3339 value: {bound}")
    lower, upper = (parsed + [None, None])[:2]
    if lower and upper and lower > upper:
        raise BadRequest("parameter 'datetime' interval must be increasing")
    return lower, upper


def _sortable_names():
    """The sortby names of the surface, mapped to their CSW sort fields.

    The CSW's sort machinery is reused whole: a name sorts when
    :func:`csw.elementsets.sortable_field` answers a field for it, and that
    field is the sort target :func:`csw.elementsets.merged_page` orders by —
    the same column a ``GetRecords`` sorts the same queryable on.
    """
    return {name: sortable_field(name) for name in SORTABLE_ITEM_NAMES}


def _parse_paging(request, params):
    """The validated ``limit`` and ``offset`` of a request.

    The paging parameters are verified before anything touches the database,
    so a client cannot make the surface build a query just by writing a
    letter in front of a digit.
    """
    for name in ("limit", "offset"):
        value = request.GET.get(name)
        if value is None:
            continue
        # ascii digits only: "1e5" is not a paging number, and an upper index
        # like "²" would survive isdigit() only to break int()
        if not (value.isascii() and value.isdigit()):
            raise BadRequest(
                f"parameter '{name}' must be a non-negative integer")
    limit_s = request.GET.get("limit")
    if limit_s is not None and int(limit_s) < 1:
        raise BadRequest("parameter 'limit' must be at least 1")
    params.limit = (
        MAX_ITEMS_COUNT if limit_s is None
        else min(int(limit_s), MAX_ITEMS_COUNT))
    params.offset = int(request.GET.get("offset") or 0)


def _parse_filters(request, params):
    """The mandatory search predicates ``q``, ``bbox`` and ``datetime``."""
    params.q = request.GET.get("q")

    bbox = request.GET.get("bbox")
    if bbox is not None:
        params.bbox = _parse_bbox(bbox)
        crs = request.GET.get("bbox-crs")
        if crs is not None and crs not in (CRS84, "CRS84"):
            raise BadRequest("parameter 'bbox-crs' must be CRS84")

    dt = request.GET.get("datetime")
    if dt is not None:
        params.datetime = _parse_datetime(dt)


def _parse_sortby(request, params):
    """The ``(field, descending)`` sort specs of the ``sortby`` parameter."""
    sortby = request.GET.get("sortby")
    if not sortby:
        return
    sortable = _sortable_names()
    for term in sortby.split(","):
        term, _, direction = term.partition(":")
        term = term.strip()
        direction = direction.strip().lower() or "asc"
        sort_field = sortable.get(term)
        if sort_field is None or direction not in ("asc", "desc"):
            raise BadRequest(
                f"parameter 'sortby' has an unknown sort criterion: {term}")
        # (field, descending), exactly as csw/views.py builds its sort
        # specs for merged_page
        params.sortby.append((sort_field, direction == "desc"))


def _params(request):
    """The parsed items query parameters of a request, or ``BadRequest``.

    The parameters of the record-core subset of the issue: the mandatory
    search predicates ``q``, ``bbox`` and ``datetime`` plus paging and
    sorting, each parsed by its own helper. Nothing is built from parameters
    which did not parse: the caller answers :class:`BadRequest` as 400 before
    the database is touched.
    """
    params = _Params()
    _parse_paging(request, params)
    _parse_filters(request, params)
    _parse_sortby(request, params)
    return params


# -- the items query ----------------------------------------------------------


def _datetime_filter(queryset, lower, upper):
    """Restrict a queryset to records overlapping one validated interval.

    A record matches when its temporal extent overlaps the interval, where a
    null bound of the extent is open (it does not restrict that side). A
    record without any time extent is matched by its ``date_stamp``, which is
    the date the catalogue knows for it — the same field the CSW element sets
    answer when no extent exists.

    Both questions are asked as correlated subqueries of the record itself:
    the overlap needs *one* extent satisfying both bounds, which chained
    filters over the to-many relation would not answer (each filter gets a
    join of its own and the two bounds would be asked of two extents), and
    the second branch has to speak about records which hold no extent at all.
    """
    model = queryset.model
    overlapping = Q()
    if lower is not None:
        overlapping &= (Q(time_extents__end=None)
                        | Q(time_extents__end__gte=lower))
    if upper is not None:
        overlapping &= (Q(time_extents__begin=None)
                        | Q(time_extents__begin__lte=upper))
    overlaps = Exists(
        model.objects.filter(pk=OuterRef("pk")).filter(overlapping).values("pk"))
    has_extent = Exists(
        model.objects.filter(
            pk=OuterRef("pk"), time_extents__isnull=False).values("pk"))
    date_stamp_match = Q()
    if lower is not None:
        date_stamp_match &= Q(date_stamp__gte=lower)
    if upper is not None:
        date_stamp_match &= Q(date_stamp__lte=upper)
    return queryset.annotate(
        _ogc_matching_extent=overlaps,
        _ogc_has_extent=has_extent,
    ).filter(
        Q(_ogc_matching_extent=True)
        | (date_stamp_match & ~Q(_ogc_has_extent=True)))


def _items_query(collection, params):
    """The matched queryset of one items request, all predicates combined.

    The predicates combine by logical ``and``, which is the plain meaning of
    a query string naming several filters. ``q`` is the CSW's AnyText: the
    record's search vector, with the pattern-fallback over the text fields
    :mod:`csw.queryables` defines — the same words find the same records in
    both surfaces.

    One rule of the surface decides the records without a stored document in
    both places they could be answered: a record whose document is missing is
    not published here at all — :func:`item_detail` refuses it like an unknown
    id, so the list of the collection never promises a feature its own record
    path does not answer. The CSW answers such a record as the exception which
    names it (#912); that posture belongs to an operation which serves the
    document itself, not to a list which only points at one.
    """
    queryset = COLLECTIONS[collection]["search"]().exclude(
        Q(xml_backup_file__isnull=True) | Q(xml_backup_file=""))
    if params.q:
        # the CSW's AnyText semantics asked of a record: the containment over
        # the search vector and the pattern fallback over the texts the vector
        # was tokenized out of -- decided by the rewrite rules of
        # csw/queryables, so the same words find the same records in both
        # surfaces
        constraint = (
            Q(**{SEARCH_VECTOR: params.q})
            | Q(**{f"{SEARCH_VECTOR}__icontains": params.q})
        )
        queryset = queryset.filter(search_filter(constraint))
    if params.bbox is not None:
        # ``Polygon`` takes ``(shell, *holes)``, not coordinates: the ring is
        # built by the framework's own bounding box constructor, which closes
        # it correctly
        polygon = Polygon.from_bbox(params.bbox)
        polygon.srid = 4326
        queryset = queryset.filter(bounding_geometry__intersects=polygon)
    if params.datetime is not None:
        queryset = _datetime_filter(queryset, *params.datetime)
    return queryset


def _page_of(request, collection, params, queryset):
    """The merged, deterministic page of a collection as items documents.

    The order and the slice are the CSW's :func:`csw.elementsets.merged_page`
    of the queryset — the single authority for order (sort expressions, then
    primary key) and for the join-free page query (#1151); the records of the
    page are then hydrated by primary key and answered in the page's own
    order, so the order cannot disagree with the count.
    """
    # merged_page slices [start:stop] 0-based, exactly like the CSW view
    # hands it its (startPosition - 1) and page_stop (#1151). Its contract is
    # the three record sources, so the two collections which are not asked for
    # ride along empty: a source which matches no primary key contributes no
    # row to the merge. The answer is value rows, so they are read once and
    # the records behind them hydrated by primary key
    sources = [
        queryset if name == collection
        else definition["search"]().filter(pk__in=[])
        for name, definition in COLLECTIONS.items()
    ]
    rows = list(merged_page(
        sources, params.sortby, params.offset, params.offset + params.limit))
    if not rows:
        return []
    model = COLLECTIONS[collection]["model"]
    by_pk = {
        record.pk: record
        for record in model.objects.filter(pk__in=[row["pk"] for row in rows])
    }
    base = _base_url(request)
    return [
        _record_document(by_pk[row["pk"]], base, collection)
        for row in rows if row["pk"] in by_pk
    ]


def _items(request, collection, params):
    """The items document of one validated request (see :func:`items`).

    ``numberMatched`` is counted like the CSW counts (#1188), never by a
    plain ``count()`` of a queryset which joins the keywords.
    """
    queryset = _items_query(collection, params)
    try:
        matched = count_records(queryset)
        documents = _page_of(request, collection, params, queryset)
    except OperationalError:
        # the database's own text is never answered; the log has the traceback
        logger.error("The items query of collection %s failed.", collection)
        return _ogc_exception(
            500, "InternalServerError",
            "The records of this collection could not be read.")

    base = _base_url(request)
    self_href = f"{base}/collections/{collection}/items"
    links = [
        _link("self", f"{self_href}?{_query_string(request)}",
              f"The items of collection {collection}", GEOJSON),
        _link("collection", f"{base}/collections/{collection}",
              f"Collection {collection}"),
        _link("root", base, LANDING_PAGE_TITLE),
    ]
    if params.offset + params.limit < matched:
        links.append(_link(
            "next",
            f"{self_href}?{_query_string(request, offset=params.offset + params.limit)}",
            "The next page", GEOJSON))
    if params.offset > 0:
        links.append(_link(
            "prev",
            f"{self_href}?{_query_string(request, offset=max(0, params.offset - params.limit))}",
            "The previous page", GEOJSON))

    return _json(
        {
            "type": "FeatureCollection",
            "numberMatched": matched,
            "numberReturned": len(documents),
            "timeStamp": _rfc3339(timezone.now()),
            "features": documents,
            "links": links,
        },
        geojson=True,
    )


@require_GET
def items(request, collection=None):
    """``GET /ogcapi/records/collections/{collection}/items``.

    The mandatory record-core search predicates of the issue (``q``,
    ``bbox``, ``datetime``) plus ``limit``/``offset`` paging and ``sortby``.
    A query the surface cannot answer is refused as 400 with the OGC
    exception report before anything is counted; the page itself is the
    deterministic merged page of the CSW (#1151).
    """
    if collection not in COLLECTIONS:
        return _ogc_exception(
            404, "NotFound", f"Unknown collection '{collection}'.")
    try:
        params = _params(request)
    except BadRequest as refused:
        return _ogc_exception(400, "BadRequest", refused.message)
    return _items(request, collection, params)


@require_GET
def item_detail(request, collection=None, pk=None):
    """``GET /ogcapi/records/collections/{collection}/items/{itemId}``.

    The record is looked up by its record id in its collection — the record
    id lookup of the issue. An unknown id, an id malformed as a primary key
    and a record whose stored document is unreadable are all answered as 404
    the same way: a record the surface cannot answer does not exist for it,
    and the answer says no more than that (the CSW's decision about missing
    backup documents, ``test_csw_missing_backup``).
    """
    if collection not in COLLECTIONS:
        return _ogc_exception(
            404, "NotFound", f"Unknown collection '{collection}'.")
    model = COLLECTIONS[collection]["model"]
    try:
        record = model.objects.filter(pk=pk).first()
    except (ValidationError, ValueError, TypeError):
        record = None
    if record is None or not record.xml_backup_file:
        return _ogc_exception(
            404, "NotFound",
            f"Unknown record '{pk}' in collection '{collection}'.")
    return _json(
        _record_document(record, _base_url(request), collection), geojson=True)


@require_GET
def landing_page(request):
    """``GET /ogcapi/records`` — the landing page of the surface."""
    base = _base_url(request)
    return _json({
        "title": "MrMap OGC API - Records",
        "description": (
            "The OGC API Records surface of the MrMap catalogue. Records "
            "are answered from the same catalogue as the CSW and the "
            "JSON:API."),
        "links": [
            _link("self", base, "Landing page"),
            _link("service-desc", f"{base}/api", "This service definition",
                  "application/vnd.oai.openapi+json;version=3.0"),
            _link("conformance", f"{base}/conformance",
                  "OGC API conformance classes"),
            _link("data", f"{base}/collections",
                  "The collections of this catalogue"),
        ],
    })


@require_GET
def conformance(request):
    """``GET /ogcapi/records/conformance`` — the classes tested in CI."""
    base = _base_url(request)
    return _json({
        "conformsTo": list(CONFORMANCE),
        # OGC API Common /req/core/fcr/links: every resource, this document
        # among them, answers a link of the "self" relation
        "links": [
            _link("self", f"{base}/conformance", "OGC API conformance classes"),
        ],
    })


def _collection_document(request, name, definition, matched):
    base = _base_url(request)
    href = f"{base}/collections/{name}"
    return {
        "id": name,
        "title": f"{name.capitalize()} records",
        "description": definition["description"],
        "itemType": "record",
        "crs": [CRS84],
        "storageCrs": {"crs": CRS84},
        "numberMatched": matched,
        "links": [
            _link("self", href, f"Collection {name}"),
            _link("items", f"{href}/items",
                  f"Items of collection {name}", GEOJSON),
        ],
    }


@require_GET
def collections(request):
    """``GET /ogcapi/records/collections`` — the three record collections."""
    documents = []
    for name, definition in COLLECTIONS.items():
        try:
            matched = count_records(definition["search"]())
        except OperationalError:
            logger.error("The number of records of %s could not be read.", name)
            return _ogc_exception(
                500, "InternalServerError",
                f"The collection {name} could not be read.")
        documents.append(_collection_document(request, name, definition, matched))
    base = _base_url(request)
    return _json({
        "collections": documents,
        "links": [
            _link("self", f"{base}/collections", "The collections"),
            _link("root", base, LANDING_PAGE_TITLE),
        ],
    })


@require_GET
def collection_detail(request, collection=None):
    """``GET /ogcapi/records/collections/{collection}`` — one collection."""
    definition = COLLECTIONS.get(collection)
    if definition is None:
        return _ogc_exception(
            404, "NotFound", f"Unknown collection '{collection}'.")
    try:
        matched = count_records(definition["search"]())
    except OperationalError:
        return _ogc_exception(
            500, "InternalServerError",
            f"The collection {collection} could not be read.")
    document = _collection_document(request, collection, definition, matched)
    document["links"].append(
        _link("root", _base_url(request), LANDING_PAGE_TITLE))
    return _json(document)
