"""Bounded, transient service previews. No mapper persistence or background jobs."""
import json
import math
import time
from functools import cached_property
from urllib.parse import parse_qsl, urlsplit

from django.contrib.gis.geos import GeometryCollection, Polygon
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory
from django.utils.timezone import now
from epsg_cache.utils import adjust_axis_order
from guardian.core import ObjectPermissionChecker
from lxml import etree
from extras.ssrf import GuardedSession
from registry.helper.xml import parse_untrusted
from registry.enums.service import HttpMethodEnum, OGCOperationEnum, OGCServiceVersionEnum
from registry.mappers.factory import MDMetadataXmlMapper
from registry.managers.security import GEOMETRY_DATA_TYPES
from registry.models.harvest import HarvestedMetadataRelation
from registry.models.metadata import MetadataRelation
from registry.models.service import FeatureType, FeatureTypeProperty, Layer
from registry.ows_lib.client.core import OgcClient
from registry.ows_lib.client.exceptions import InitialError
from registry.ows_lib.request.ogc_request import OGCRequest
from registry.ows_lib.request.utils import update_queryparams
from registry.ows_lib.wfs import gml
from registry.ows_lib.wfs.xml_builder import WFSBuilder
from registry.ows_lib.wfs.wfs import WebFeatureServiceClient
from registry.helper.preview_image import render_feature_collection
from registry.proxy.mixins import Http423, OgcServiceProxyView
from registry.proxy.wfs_proxy import WebFeatureServiceProxy
from requests import Request
from requests.exceptions import RequestException

FEATURE_LIMIT = 500
PAGE_SIZE = 25
RESPONSE_LIMIT = 8 * 1024 * 1024
TIME_LIMIT = 15
# The largest value list a GetDomain answer may carry. The request is bounded by
# the same session limits as a search; an answer beyond this is refused rather
# than rendered (#1539).
DOMAIN_VALUE_LIMIT = 1000
GMD = "http://www.isotc211.org/2005/gmd"  # NOSONAR normative ISO 19139 gmd XML namespace identifier, matched literally by lxml, never requested over the network

# The GML 3.2 answer of a WFS 2.0 service, as it is spelled in a capabilities document. The exact
# advertised token is what gets requested, so only these spellings are treated as GML 3.2; GML 3.1
# and the WFS 1.x answers stay outside the supported subset.
GML_32 = ("application/gml+xml;version=3.2", "gml32")
# A document outside the supported GML subset keeps the states the caller already knows: an
# unsupported encoding, geometry type or reference is a format state, a foreign CRS a CRS state.
GML_STATES = {"format": "format", "malformed": "malformed", "crs": "crs", "limit": "limit"}


class PreviewError(Exception):
    def __init__(self, code, status=422, message=None):
        self.code = code
        self.status = status
        # The action body answers the code alone; a message names what was refused
        # for logs and for states whose cause the caller cannot infer (#1539).
        self.message = message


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


def operation_request(service, params, method="GET", data=None):
    operation = OGCOperationEnum(params["REQUEST"])
    url = service.operation_urls.get(operation=operation.value, method=HttpMethodEnum(method).value).url
    # No incoming headers/cookies are copied to the registered endpoint.
    return Request(method=method, url=update_queryparams(url, params), data=data,
                   headers={"Content-Type": "application/xml"} if data else {})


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


def integer(value, default, maximum):
    try:
        number = int(value if value is not None else default)
    except (TypeError, ValueError):
        raise PreviewError("malformed", 400)
    if number < 1 or number > maximum:
        raise PreviewError("limit", 400)
    return number


def is_gml32(output_format):
    """Match an advertised GML 3.2 output token, ignoring the whitespace variants of its version."""
    return output_format.lower().replace(" ", "") in GML_32


EPSG_4326 = "EPSG:4326"


def selected_configuration(service, selection, client):
    """The negotiated GetFeature configuration of one advertised feature type.

    Only formats, CRS and feature types advertised in the stored capabilities are
    eligible; nothing outside them is ever requested.
    """
    root = client._capabilities_etree
    element = service.featuretypes.filter(identifier=selection).first()
    nodes = root.xpath("//*[local-name()='FeatureType']/*[local-name()='Name' and text()=$name]/..", name=selection)
    if not element or not nodes:
        raise PreviewError("stale")
    node = nodes[0]
    formats = node.xpath(".//*[local-name()='OutputFormats']/*/text()") or root.xpath(
        "//*[local-name()='Operation' and @name='GetFeature']/*[local-name()='Parameter' and @name='outputFormat']//*[local-name()='Value']/text()")
    output_format = next((fmt.strip() for fmt in formats if fmt.strip().lower() in
                          {"application/json", "application/geo+json", "json", "geojson"}), None)
    if not output_format and client.service_version.startswith("2."):
        # Without a GeoJSON extension the standard GML 3.2 answer is the fallback, so a service
        # that only advertises GML stays available. The advertised token is used as advertised.
        output_format = next((fmt.strip() for fmt in formats if is_gml32(fmt.strip())), None)
    if not output_format:
        raise PreviewError("format")
    crs = node.xpath("./*[local-name()='DefaultCRS' or local-name()='OtherCRS' or local-name()='DefaultSRS' or local-name()='OtherSRS' or local-name()='SRS']/text()")
    if not any(item.strip().upper().endswith((":4326", "::4326", "/4326")) for item in crs):  # NOSONAR "::4326" is the suffix of the CRS URN urn:ogc:def:crs:EPSG::4326, an OGC identifier, not an IP address
        raise PreviewError("crs")
    return element, output_format


class PreviewProxyMixin:
    def log_response(self, response):
        # Live preview is transient even when general proxy response logging is enabled.
        pass

    @cached_property
    def remote_service(self):
        return self.preview_client

    def get_remote_response(self, request=None):
        return self.remote_service.send_request(request or operation_request(self.service, self.ogc_request.ogc_query_params))


class WfsPreviewProxy(PreviewProxyMixin, WebFeatureServiceProxy):
    @cached_property
    def service(self):
        # The legacy WFS annotation unions areas across users. Use only the
        # proxy's caller-filtered relevant_allowed_operations for previews.
        return OgcServiceProxyView.service.func(self)

    def secure_request(self):
        if not self.ogc_request.service_version.startswith("2."):
            raise PreviewError("spatialVersion")
        permissions = self.service.relevant_allowed_operations
        if any(permission.allowed_area is None for permission in permissions):
            return self.return_http_response(self.get_remote_response())
        areas = [permission.allowed_area.transform(4326, clone=True) for permission in permissions]
        allowed = GeometryCollection(*areas, srid=4326).unary_union
        if allowed.empty:
            raise PermissionDenied
        self.preview_allowed = allowed
        builder = WFSBuilder(self.ogc_request.service_version)
        geom_property = self.preview_element.properties.filter(
            data_type__in=GEOMETRY_DATA_TYPES).values_list("name", flat=True).first()
        if not geom_property:
            raise PreviewError("spatialVersion")
        viewport = Polygon.from_bbox(self.preview_bbox)
        viewport.srid = 4326
        viewport_filter = builder.build_spatial_filter(
            geometry=adjust_axis_order(viewport).ogr, value_reference=geom_property)
        security_filter = builder.build_spatial_filter(
            geometry=adjust_axis_order(allowed).ogr, value_reference=geom_property, operator="Within")
        builder.and_filter(viewport_filter, security_filter)
        xml = builder.build_get_feature([self.preview_element.identifier], filter_xml=viewport_filter,
                                        srs_name=EPSG_4326, count=FEATURE_LIMIT)
        xml.set("outputFormat", self.ogc_request.ogc_query_params["OUTPUTFORMAT"])
        # Bind QName prefixes to their capabilities namespace, not arbitrary input.
        prefix = self.preview_element.identifier.split(":")[0]
        if ":" in self.preview_element.identifier:
            uri = self.preview_client._capabilities_etree.xpath(
                "//*[local-name()='FeatureType']/*[local-name()='Name' and text()=$name]", name=self.preview_element.identifier)[0].nsmap.get(prefix)
            if not uri:
                raise PreviewError("malformed")
            namespaced = etree.Element(xml.tag, xml.attrib, nsmap={**xml.nsmap, prefix: uri})
            namespaced.extend(xml)
            xml = namespaced
        request = operation_request(self.service, {"REQUEST": "GetFeature", "SERVICE": "WFS",
                                                   "VERSION": self.ogc_request.service_version}, "POST", etree.tostring(xml))
        return self.return_http_response(self.remote_service.send_request(request))


def json_features(content):
    """Read the GeoJSON answer of a GetFeature request."""
    try:
        return json.loads(content)
    except (ValueError, RecursionError):
        raise PreviewError("malformed")


def gml_features(root, element):
    """Convert a negotiated GML 3.2 answer into the normalized feature collection.

    The geometry property is the one the stored DescribeFeatureType schema declares for the
    feature type, so a qualified feature is read the way the registry described it. Nothing is
    written back: reading a map never modifies the stored schema.
    """
    stored = FeatureTypeProperty.objects.filter(
        feature_type=element,
        data_type__in=GEOMETRY_DATA_TYPES).values_list("name", flat=True).first()
    try:
        return gml.feature_collection(root, FEATURE_LIMIT, stored)
    except gml.GmlError as error:
        raise PreviewError(GML_STATES.get(error.code, "format"), error.status) from error


def data_preview(service, caller, query, client=None, request_params=None):
    """The validated feature collection of the WFS feature preview image engine.

    Only `feature_preview_image` calls this with the canonical parameters it generated
    itself; the selection is therefore never a caller supplied query surface.
    """
    client = client or stored_client(service)
    element, output_format = selected_configuration(service, query.get("selection", ""), client)
    if not element.is_active:
        raise PreviewError("disabled", 423)
    bbox = checked_bbox(query["bbox"])
    proxy = _preview_proxy(service, caller, client, element, bbox, request_params)
    response = proxy.get_and_post(proxy.request)
    return _preview_answer(output_format, response, proxy, element)


def _preview_proxy(service, caller, client, element, bbox, request_params):
    """The security proxy wired with the preview request it answers.

    The proxy fetches through the same path the browser would take, so the
    permission decision of the real proxy governs the preview too.
    """
    raw = RequestFactory().get("/", data=request_params)
    raw.user = caller.user
    proxy = WfsPreviewProxy()
    proxy.request = raw
    proxy.kwargs = {"pk": service.pk}
    proxy.ogc_request = OGCRequest.from_django_request(raw)
    proxy.ogc_request._ogc_query_params = request_params
    proxy.ogc_request._bbox = Polygon.from_bbox(bbox)
    proxy.ogc_request._bbox.srid = 4326
    proxy.preview_client = client
    proxy.preview_element = element
    proxy.preview_bbox = bbox
    return proxy


def _preview_answer(output_format, response, proxy, element):
    """The validated feature answer of an answered proxy request."""
    content = b"".join(response.streaming_content) if response.streaming else response.content
    if response.status_code in (401, 403):
        raise PreviewError("denied", 403)
    if response.status_code >= 400:
        raise PreviewError("unavailable", 502)
    # An XML body is only readable when a GML 3.2 format was negotiated. The negotiated GML
    # answer is converted into the same normalized collection the GeoJSON path fills, so the
    # coordinate check and the spatial check below never see a second format. An OGC exception
    # report is already refused by the safe parse itself.
    root = parse_xml(content) if content.lstrip().startswith(b"<") else None
    if root is not None and not is_gml32(output_format):
        raise PreviewError("format")
    features = gml_features(root, element) if root is not None else json_features(content)
    validate_features(features, getattr(proxy, "preview_allowed", None))
    return {"features": features, "limit": FEATURE_LIMIT, "limited": True}


def feature_preview_image(service, caller, query):
    """Render an automatically selected WFS sample through the existing proxy."""
    if not service.is_active:
        raise PreviewError("disabled", 423)
    width = integer(query.get("width"), 512, 2048)
    height = integer(query.get("height"), 256, 2048)
    try:
        stored = stored_client(service)
        client = WebFeatureServiceClient(capabilities=stored._capabilities, session=stored.session)
        candidates = service.featuretypes.filter(is_active=True)
        rules = service.__class__.security.get_allowed_operation_qs().for_service(service.pk)
        if rules.exists():
            raw = RequestFactory().get("/", data={
                "SERVICE": "WFS", "VERSION": client.service_version, "REQUEST": "GetFeature"})
            raw.user = caller.user
            allowed = rules.filter_by_request(
                request=OGCRequest.from_django_request(raw), filter_entities=False)
            candidates = candidates.filter(identifier__in=allowed.values_list(
                "secured_feature_types__identifier", flat=True))
            if not candidates.exists():
                raise PermissionDenied
        try:
            request = client.get_preview_request(
                max_features=FEATURE_LIMIT,
                type_names=candidates.values_list("identifier", flat=True))
        except ValueError as error:
            raise PreviewError("unavailable") from error
        generated = dict(parse_qsl(urlsplit(request.url).query))
        # Only the generated canonical OGC parameters may select the proxy
        # operation. Provider-specific parameters remain on the registered URL.
        params = {name: generated[name] for name in (
            "SERVICE", "VERSION", "REQUEST", client.type_name_qp,
            client.max_features_qp, "SRSNAME", "OUTPUTFORMAT", "BBOX")}
        south, west, north, east = params["BBOX"].split(",")[:4]
        result = data_preview(service, caller, {
            "selection": params[client.type_name_qp],
            "bbox": ",".join((west, south, east, north)),
        }, client=client, request_params=params)
        try:
            return render_feature_collection(result["features"], width=width, height=height)
        except ValueError as error:
            raise PreviewError("unavailable") from error
    except RequestException as error:
        raise PreviewError("unavailable", 502) from error
    except Http423 as error:
        raise PreviewError("disabled", 423) from error
    except (etree.XMLSyntaxError, ValueError, KeyError, TypeError) as error:
        raise PreviewError("malformed") from error
    except service.operation_urls.model.DoesNotExist as error:
        raise PreviewError("operation") from error


def validate_features(collection, allowed=None):
    if (not isinstance(collection, dict) or collection.get("type") != "FeatureCollection"
            or not isinstance(collection.get("features"), list) or len(collection["features"]) > FEATURE_LIMIT):
        raise PreviewError("malformed")
    crs = collection.get("crs")
    if crs and (not isinstance(crs, dict) or not isinstance(crs.get("properties"), dict)):
        raise PreviewError("malformed")
    if crs and not str(crs.get("properties", {}).get("name", "")).upper().endswith((":4326", "::4326", "/4326", ":CRS84")):  # NOSONAR "::4326" is the suffix of the CRS URN urn:ogc:def:crs:EPSG::4326, an OGC identifier, not an IP address
        raise PreviewError("crs")
    for feature in collection["features"]:
        _validate_feature(feature, allowed)


def _validate_feature(feature, allowed):
    """The shape of one feature, the sanity of its geometry and the area
    it stays within."""
    # GeoJSON positions are longitude/latitude regardless of request axis order.
    from django.contrib.gis.geos import GEOSGeometry
    if not isinstance(feature, dict) or feature.get("type") != "Feature" or not isinstance(feature.get("properties", {}), (dict, type(None))):
        raise PreviewError("malformed")
    geometry = feature.get("geometry")
    if geometry is None:
        return
    try:
        geom = GEOSGeometry(json.dumps(geometry))
        if geom.empty or not geom.valid:
            raise ValueError
        xmin, ymin, xmax, ymax = geom.extent
        if not all(math.isfinite(value) for value in geom.extent) or not (-180 <= xmin <= xmax <= 180 and -90 <= ymin <= ymax <= 90):
            raise ValueError
    except Exception:
        raise PreviewError("malformed")
    if allowed is not None and not allowed.covers(geom):
        raise PreviewError("denied", 403)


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
    except InitialError as error:
        # The stored capabilities do not name the operation or the binding; the
        # request never left the deployment.
        raise PreviewError("operation", 422, str(error)) from error
    except (etree.XMLSyntaxError, ValueError, KeyError, TypeError) as error:
        raise PreviewError("malformed") from error
    except service.operation_urls.model.DoesNotExist as error:
        raise PreviewError("operation") from error


def _catalogue_preview(service, caller, query):
    from registry.ows_lib.csw.csw import CatalogueServiceClient
    try:
        start = int(query.get("start"))
    except (TypeError, ValueError):
        # A mistyped page cursor must not fail the preview; fall back to the first page.
        start = 1
    if start < 1 or start > 1_000_000:
        raise PreviewError("limit", 400)
    client = stored_client(service)
    client = CatalogueServiceClient(capabilities=client._capabilities, session=client.session)
    request = _catalogue_request(service, client, query, start)
    root = _parse_catalogue_answer(client.send_request(request).content, "GetRecords")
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


def _catalogue_constraint(query):
    """The ``Constraint`` of a caller's search with its advertised language.

    The language is required with a constraint: an ambiguous request is refused
    before anything is sent. A structured constraint is validated once here, for
    both bindings: the constraint of a FILTER search is an ``ogc:Filter``
    document, whatever binding it then travels in.

    :raises PreviewError: if the constraint comes with no usable language or is
        no wellformed ``ogc:Filter``.
    """
    constraint = (query.get("Constraint") or "").strip()
    language = (query.get("CONSTRAINTLANGUAGE") or "").strip().upper()
    if constraint and language not in ("FILTER", "CQL_TEXT"):
        raise PreviewError(
            "malformed", 400,
            "CONSTRAINTLANGUAGE must be FILTER or CQL_TEXT with a Constraint.")
    if constraint and language == "FILTER":
        from registry.ows_lib.csw.csw import parse_filter_constraint
        try:
            parse_filter_constraint(constraint)
        except ValueError as err:
            raise PreviewError("malformed", 400, str(err)) from err
    return constraint, language


def _catalogue_records_request(client, type_names, constraint, language, start):
    """The GetRecords request of the search and whether it travels as ``Post``.

    The XML binding is the one which carries the filter form structured, so it
    is chosen for a FILTER constraint when the document advertises ``Post`` for
    the operation; everything else, a CQL constraint above all, keeps the KVP
    binding.
    """
    post = bool(constraint) and language == "FILTER"
    if post:
        try:
            request = client.get_records_post_request(
                type_names=type_names, xml_constraint=constraint,
                max_records=PAGE_SIZE, start_position=start)
            return request, True
        except InitialError:
            # Without an advertised Post the filter goes in the KVP binding.
            post = False
    request = client.get_records_request(
        type_names=type_names, result_type="results", max_records=PAGE_SIZE,
        start_position=start,
        xml_constraint=constraint if language == "FILTER" else None,
        cql_constraint=constraint if language == "CQL_TEXT" else None)
    return request, post


def _catalogue_request(service, client, query, start):
    """The GetRecords request of the caller's search, on an advertised binding.

    The stored capabilities decide whether the operation may be attempted at
    all; the persisted operation rows are the only addresses a request goes to.
    """
    type_names = query.get("typeNames") or "gmd:MD_Metadata"
    constraint, language = _catalogue_constraint(query)
    request, post = _catalogue_records_request(
        client, type_names, constraint, language, start)
    method = HttpMethodEnum.POST if post else HttpMethodEnum.GET
    # The registry operation URL, not a caller-supplied distribution URL. The
    # binding of the row is the binding the capabilities advertised above.
    request.url = update_queryparams(service.operation_urls.get(
        operation=OGCOperationEnum.GET_RECORDS, method=method).url,
        dict(parse_qsl(urlsplit(request.url).query)))
    return request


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


def _parse_catalogue_answer(content, operation):
    """The safe parse of a catalogue answer naming the operation it refuses.

    The states of the shared `parse_xml` are kept, with one refinement read
    before them: a ``OperationNotSupported`` exception is the catalogue's
    answer that it does not implement the operation, and the state says so
    with the operation's name. Every other exception report keeps the `ogc`
    state.
    """
    try:
        root = parse_untrusted(content)
    except etree.XMLSyntaxError:
        raise PreviewError("malformed") from None
    for exception in root.xpath("//*[local-name()='Exception']"):
        if exception.get("exceptionCode") == "OperationNotSupported":
            raise PreviewError(
                "operation", 422, f'{operation} is not supported by the service.')
    if root.xpath("//*[local-name()='ExceptionReport' or local-name()='ServiceExceptionReport']"):
        raise PreviewError("ogc")
    return root


def catalogue_get_domain(service, parameter_name):
    """The advertised values of one queryable property of an active catalogue.

    The operation is optional in CSW 2.0.2: every refusal of this read is
    terminal for the control which asked for it and never touches the search.
    The request goes to the persisted operation row over the KVP binding only,
    through the same bounded session as the search.
    """
    if not service.is_active:
        raise PreviewError("disabled", 423)
    from registry.ows_lib.csw.csw import CatalogueServiceClient
    try:
        client = stored_client(service)
        client = CatalogueServiceClient(capabilities=client._capabilities, session=client.session)
        try:
            request = client.get_domain_request(parameter_name)
        except ValueError as error:
            # Asking for a property the capabilities do not name is a caller fault.
            raise PreviewError("operation", 400, str(error)) from error
        # The registry operation URL, not a caller-supplied distribution URL.
        request.url = update_queryparams(service.operation_urls.get(
            operation=OGCOperationEnum.GET_DOMAIN, method=HttpMethodEnum.GET).url,
            dict(parse_qsl(urlsplit(request.url).query)))
        root = _parse_catalogue_answer(
            client.send_request(request).content, "GetDomain")
        responses = root.xpath("/*[local-name()='GetDomainResponse']")
        if len(responses) != 1:
            raise PreviewError("schema")
        domains = responses[0].xpath("./*[local-name()='DomainValues']")
        if not domains:
            raise PreviewError(
                "operation", 422, "GetDomain is not supported by the service.")
        if len(domains) > 1:
            raise PreviewError("schema")
        values = [value.text for value in
                  domains[0].xpath(".//*[local-name()='ListOfValues']/*[local-name()='Value']")
                  if value.text]
        if len(values) > DOMAIN_VALUE_LIMIT:
            raise PreviewError("limit", 502)
        return {"property": parameter_name, "values": values, "supported": True}
    except RequestException as error:
        raise PreviewError("unavailable", 502) from error
    except Http423 as error:
        raise PreviewError("disabled", 423) from error
    except InitialError as error:
        raise PreviewError("operation", 422, str(error)) from error
    except (etree.XMLSyntaxError, KeyError, TypeError) as error:
        raise PreviewError("malformed") from error
    except service.operation_urls.model.DoesNotExist as error:
        raise PreviewError("operation") from error
