"""Bounded, transient service previews. No mapper persistence or background jobs."""
import math
import time
from urllib.parse import parse_qsl, urlsplit

from django.utils.timezone import now
from guardian.core import ObjectPermissionChecker
from lxml import etree
from extras.ssrf import GuardedSession
from registry.helper.xml import parse_untrusted
from registry.enums.service import HttpMethodEnum, OGCOperationEnum, OGCServiceVersionEnum
from registry.mappers.factory import MDMetadataXmlMapper
from registry.models.harvest import HarvestedMetadataRelation
from registry.models.metadata import MetadataRelation
from registry.models.service import FeatureType, Layer
from registry.ows_lib.client.core import OgcClient
from registry.ows_lib.request.utils import update_queryparams
from registry.proxy.mixins import Http423
from requests.exceptions import RequestException

PAGE_SIZE = 25
RESPONSE_LIMIT = 8 * 1024 * 1024
TIME_LIMIT = 15
GMD = "http://www.isotc211.org/2005/gmd"  # NOSONAR normative ISO 19139 gmd XML namespace identifier, matched literally by lxml, never requested over the network


class PreviewError(Exception):
    def __init__(self, code, status=422):
        self.code = code
        self.status = status


class PreviewSession(GuardedSession):
    """Apply limits to every upstream read, including spatially secured POSTs.

    The policy of `GuardedSession` is inherited, not re-implemented: a preview of a service
    whose endpoint sits on an internal address is refused the same way as its capabilities
    document or its monitoring probe (#1474, SEC-16).
    """
    def prepare_request(self, request):
        prepared = super().prepare_request(request)
        if prepared.hooks.get("response"):
            # Digest authentication consumes a 401 body inside its response
            # hook, before Session.send returns. Bound that body first too.
            prepared.hooks["response"].insert(0, self.buffer_auth_response)
        return prepared

    def buffer_auth_response(self, response, **kwargs):
        with response:
            return self.buffer_response(response)

    def buffer_response(self, response):
        chunks = []
        size = 0
        for chunk in response.iter_content(64 * 1024):
            size += len(chunk)
            if size > RESPONSE_LIMIT or time.monotonic() - self.started_at > TIME_LIMIT:
                raise PreviewError("limit", 502)
            chunks.append(chunk)
        response._content = b"".join(chunks)
        response._content_consumed = True
        return response

    def send(self, request, **kwargs):
        self.started_at = time.monotonic()
        kwargs.update(timeout=(3, 3), stream=True, allow_redirects=False)
        with super().send(request, **kwargs) as response:
            if 300 <= response.status_code < 400:
                raise PreviewError("unavailable", 502)
            if response.status_code in (401, 403):
                raise PreviewError("denied", 403)
            if response.status_code >= 400:
                raise PreviewError("unavailable", 502)
            return self.buffer_response(response)


def stored_client(service):
    # A missing backup must not trigger the model's unbounded remote fallback.
    try:
        capabilities = service.xml_backup
    except (FileNotFoundError, ValueError):
        raise PreviewError("discovery")
    session = PreviewSession()
    session.auth = service.get_session_for_request().auth
    client = OgcClient(capabilities=etree.tostring(parse_xml(capabilities)), session=session)
    if client.service_version != OGCServiceVersionEnum(service.version).label:
        raise PreviewError("discovery")
    return client


def parse_xml(content):
    try:
        root = parse_untrusted(content)
    except etree.XMLSyntaxError:
        raise PreviewError("malformed")
    if root.xpath("//*[local-name()='ExceptionReport' or local-name()='ServiceExceptionReport']"):
        raise PreviewError("ogc")
    return root


def checked_bbox(value):
    try:
        bounds = [float(number) for number in value.split(",")]
    except (ValueError, AttributeError):
        raise PreviewError("extent", 400)
    if (len(bounds) != 4 or not all(math.isfinite(number) for number in bounds)
            or not -180 <= bounds[0] < bounds[2] <= 180
            or not -90 <= bounds[1] < bounds[3] <= 90):
        raise PreviewError("extent", 400)
    return bounds


def registered_previews(service, identifier, scope, user):
    field = "dataset_metadata_record" if scope == "dataset" else "service_metadata_record"
    harvested = HarvestedMetadataRelation.objects.filter(harvesting_job__service=service,
                                                         **{f"{field}__file_identifier": identifier})
    ids = harvested.values_list(f"{field}_id", flat=True)
    relation_field = "dataset_metadata" if scope == "dataset" else "service_metadata"
    relations = MetadataRelation.objects.filter(**{f"{relation_field}_id__in": ids})
    checker = ObjectPermissionChecker(user)
    links = []
    for model, relation, protocol in ((Layer, "layer", "WMS"), (FeatureType, "feature_type", "WFS")):
        elements = model.objects.filter(pk__in=relations.values_list(f"{relation}_id", flat=True)).select_related("service")
        for element in elements:
            if (element.is_active and element.service.is_active
                    and checker.has_perm(f"view_{model.__name__.lower()}", element)
                    and checker.has_perm(f"view_{element.service.__class__.__name__.lower()}", element.service)):
                links.append({"protocol": protocol, "serviceId": str(element.service_id),
                              "selection": element.identifier, "title": element.title})
    return links


def catalogue_preview(service, caller, query):
    """The bounded record preview of an active catalogue service.

    Upstream failures are mapped to preview states here, so the API layer only
    ever answers `PreviewError` codes.
    """
    if not service.is_active:
        raise PreviewError("disabled", 423)
    try:
        return _catalogue_preview(service, caller, query)
    except RequestException as error:
        raise PreviewError("unavailable", 502) from error
    except Http423 as error:
        raise PreviewError("disabled", 423) from error
    except (etree.XMLSyntaxError, ValueError, KeyError, TypeError) as error:
        raise PreviewError("malformed") from error
    except service.operation_urls.model.DoesNotExist as error:
        raise PreviewError("operation") from error


def _catalogue_preview(service, caller, query):
    client = stored_client(service)
    from registry.ows_lib.csw.csw import CatalogueServiceClient
    client = CatalogueServiceClient(capabilities=client._capabilities, session=client.session)
    try:
        start = int(query.get("start"))
    except (TypeError, ValueError):
        # A mistyped page cursor must not fail the preview; fall back to the first page.
        start = 1
    if start < 1 or start > 1_000_000:
        raise PreviewError("limit", 400)
    request = client.get_records_request(result_type="results", max_records=PAGE_SIZE, start_position=start)
    # The registry operation URL, not a caller-supplied distribution URL.
    request.url = update_queryparams(service.operation_urls.get(
        operation=OGCOperationEnum.GET_RECORDS, method=HttpMethodEnum.GET).url,
        dict(parse_qsl(urlsplit(request.url).query)))
    root = parse_xml(client.send_request(request).content)
    searches = root.xpath("/*[local-name()='GetRecordsResponse']/*[local-name()='SearchResults']")
    if len(searches) != 1:
        raise PreviewError("schema")
    search = searches[0]
    if len(search) > PAGE_SIZE:
        raise PreviewError("limit", 502)
    records = [_catalogue_preview_record(node, service, caller)
               for node in search]
    next_record, matched, returned = _catalogue_preview_paging(
        search, records, start)
    if returned != len(records) or next_record < 0 or matched < returned or (next_record and next_record <= start):
        raise PreviewError("malformed")
    return {"records": records, "start": start, "next": next_record, "matched": matched,
            "pageSize": PAGE_SIZE, "fetchedAt": now().isoformat()}


def _catalogue_preview_record(node, service, caller):
    """The preview summary of one record document of the search result."""
    if node.tag != f"{{{GMD}}}MD_Metadata":
        raise PreviewError("schema")
    try:
        mapper = MDMetadataXmlMapper.from_xml(etree.tostring(node))[0]
        scope = MDMetadataXmlMapper._detect_hierarchy_level(node)
        spec = mapper.mapping[scope]
        fields = spec["fields"]
        values = {name: mapper.parse_field(node, fields[name], mapper.mapping["_namespaces"])
                  for name in ("file_identifier", "title", "abstract", "bounding_geometry")}
    except (ValueError, KeyError, IndexError):
        raise PreviewError("schema")
    geometry = values["bounding_geometry"]
    extent = list(geometry.extent) if geometry and not geometry.empty else None
    if extent:
        try:
            checked_bbox(",".join(map(str, extent)))
        except PreviewError:
            extent = None
    identifier = values["file_identifier"]
    return {"identifier": identifier, "title": values["title"], "abstract": values["abstract"],
            "extent": extent, "previews": registered_previews(service, identifier, scope, caller.user) if identifier else []}


def _catalogue_preview_paging(search, records, start):
    """The paging attributes of the search results; refused when they do
    not agree with the records read."""
    try:
        next_record = int(search.get("nextRecord", "0"))
        matched = int(search.get("numberOfRecordsMatched", "0"))
        returned = int(search.get("numberOfRecordsReturned", str(len(records))))
        if returned != len(records) or next_record < 0 or matched < returned or (next_record and next_record <= start):
            raise ValueError
    except ValueError:
        raise PreviewError("malformed")
    return next_record, matched, returned
