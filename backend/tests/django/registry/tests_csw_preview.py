"""The CSW `preview` action: the JSON summary of a catalogue's records.

Only the backend CSW preview remains in scope for #794; the WMS/WFS
preview moved to the browser. Derived from the view contract: object
permission, JSON shape, the no-store header and the PreviewError states
of `registry.helper.preview.catalogue_preview`.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from guardian.shortcuts import assign_perm
from lxml import etree
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
from registry.helper.preview import DOMAIN_VALUE_LIMIT, PAGE_SIZE, PreviewError
from registry.models.metadata import MetadataContact
from registry.models.service import CatalogueService, CatalogueServiceOperationUrl
from registry.proxy.mixins import Http423
from registry.views.service import CatalogueServiceViewSet, NestedWebMapServiceViewSet
from requests.exceptions import ConnectionError, ReadTimeout, RequestException
from rest_framework.test import APIClient

CSW_CAPABILITIES = b'''<csw:Capabilities version="2.0.2" xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">
<ows:OperationsMetadata>
<ows:Operation name="GetRecords"><ows:DCP><ows:HTTP>
<ows:Get xlink:href="https://csw.example/records"/>
</ows:HTTP></ows:DCP></ows:Operation>
</ows:OperationsMetadata>
</csw:Capabilities>'''

GMD = "http://www.isotc211.org/2005/gmd"
GCO = "http://www.isotc211.org/2005/gco"
GML = "http://www.opengis.net/gml/3.2"
CSW = "http://www.opengis.net/cat/csw/2.0.2"
XLINK = "http://www.w3.org/1999/xlink"
ISO_RECORD = (Path(__file__).parent.parent / "test_data/iso_metadata/gdi-de-01.xml").read_bytes()


def document(records, *, next_record=0, matched=None, returned=None, tag="MD_Metadata"):
    """A GetRecordsResponse carrying the given record documents."""
    root = etree.Element(f"{{{CSW}}}GetRecordsResponse", nsmap={"csw": CSW})
    search = etree.SubElement(root, f"{{{CSW}}}SearchResults", nsmap={"csw": CSW})
    search.set("recordSchema", GMD)
    search.set("nextRecord", str(next_record if next_record is not None else ""))
    search.set("numberOfRecordsMatched", str(matched if matched is not None else len(records)))
    search.set("numberOfRecordsReturned", str(returned if returned is not None else len(records)))
    for record in records:
        if isinstance(record, str):
            etree.SubElement(search, f"{{{CSW}}}Record").text = record
        elif record.tag == f"{{{GMD}}}MD_Metadata":
            search.append(record)
        else:
            search.append(etree.Element(record.tag))
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def md_metadata(identifier, title=None, abstract=None, extent=None):
    """A minimal MD_Metadata document parsed by the write mapper."""
    root = etree.Element(f"{{{GMD}}}MD_Metadata", nsmap={"gmd": GMD, "gco": GCO, "gml": GML, "xlink": XLINK})
    field = etree.SubElement(root, f"{{{GMD}}}fileIdentifier")
    etree.SubElement(field, f"{{{GCO}}}CharacterString").text = identifier
    # the write mapper refuses a MD_Metadata without its record type
    level = etree.SubElement(root, f"{{{GMD}}}hierarchyLevel")
    etree.SubElement(level, f"{{{GMD}}}MD_ScopeCode").set("codeListValue", "application")
    if title or abstract:
        identification = etree.SubElement(root, f"{{{GMD}}}identificationInfo")
        citation_host = etree.SubElement(identification, f"{{{GMD}}}MD_DataIdentification")
        citation = etree.SubElement(citation_host, f"{{{GMD}}}citation")
        cited = etree.SubElement(citation, f"{{{GMD}}}CI_Citation")
        if title:
            node = etree.SubElement(cited, f"{{{GMD}}}title")
            etree.SubElement(node, f"{{{GCO}}}CharacterString").text = title
        if extent:
            # the representation the reader of _parse_bounding_polygon expects,
            # as the geocat fixture carries it: gmd:polygon around a GML 3.2
            # MultiSurface whose member polygons answer a gml:posList
            extent_host = etree.SubElement(citation_host, f"{{{GMD}}}extent")
            extent_node = etree.SubElement(extent_host, f"{{{GMD}}}EX_Extent")
            geographic = etree.SubElement(extent_node, f"{{{GMD}}}geographicElement")
            bounding = etree.SubElement(geographic, f"{{{GMD}}}EX_BoundingPolygon")
            polygon_wrapper = etree.SubElement(bounding, f"{{{GMD}}}polygon")
            multi = etree.SubElement(polygon_wrapper, f"{{{GML}}}MultiSurface")
            member = etree.SubElement(multi, f"{{{GML}}}surfaceMember")
            polygon = etree.SubElement(member, f"{{{GML}}}Polygon")
            exterior = etree.SubElement(polygon, f"{{{GML}}}exterior")
            linear = etree.SubElement(exterior, f"{{{GML}}}LinearRing")
            etree.SubElement(linear, f"{{{GML}}}posList").text = " ".join(
                f"{lon} {lat}" for lon, lat in extent)
    if abstract:
        # identificationInfo may only carry one hierarchy host; reuse it when present
        identification = root.find(f"{{{GMD}}}identificationInfo")
        if identification is None:
            identification = etree.SubElement(root, f"{{{GMD}}}identificationInfo")
        host = list(identification)[0] if len(list(identification)) else etree.SubElement(
            identification, f"{{{GMD}}}MD_DataIdentification")
        abstract_node = etree.SubElement(host, f"{{{GMD}}}abstract")
        etree.SubElement(abstract_node, f"{{{GCO}}}CharacterString").text = abstract
    return root


def send(content):
    """Patch CatalogueServiceClient.send_request to answer with XML bytes."""
    return patch(
        "registry.ows_lib.csw.csw.CatalogueServiceClient.send_request",
        return_value=SimpleNamespace(content=content),
    )


@override_settings(MEDIA_ROOT=TemporaryDirectory().name)
class CswPreviewTests(TestCase):
    """The catalogue preview of `api/registry/csw/<pk>/preview`."""

    def setUp(self):
        User = get_user_model()
        # guardian maps an anonymous request to the database row of the user
        # named AnonymousUser, which post_migrate created - a
        # TransactionTestCase running earlier in the same shard process has
        # flushed all tables and the deferred creation of that flush never
        # fires, so the anonymous request below gets a row to be denied
        # against, as backend/tests/AGENTS.md prescribes for every test
        # asserting anonymous access
        User.objects.get_or_create(username="AnonymousUser")
        self.user = User.objects.create(username="previewer")
        contact = MetadataContact.objects.create(name="Preview catalogue contact")
        self.service = CatalogueService.objects.create(
            title="Harbour catalogue",
            version=202,
            is_active=True,
            service_url="https://csw.example/records",
            metadata_contact=contact,
            service_contact=contact,
            xml_backup_file=ContentFile(CSW_CAPABILITIES, name="csw.xml"),
        )
        self.service.xml_backup_file.seek(0)
        CatalogueServiceOperationUrl.objects.create(
            service=self.service,
            operation=OGCOperationEnum.GET_RECORDS,
            method=HttpMethodEnum.GET,
            url="https://csw.example/records",
        )
        assign_perm("registry.view_catalogueservice", self.user, self.service)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def get(self, **params):
        return self.client.get(f"/api/registry/csw/{self.service.pk}/preview", params)

    # -- permission and route

    def test_unauthenticated_is_denied(self):
        client = APIClient()
        with send(document([])):
            response = client.get(f"/api/registry/csw/{self.service.pk}/preview")
        self.assertIn(response.status_code, (401, 403))

    def test_without_object_permission_is_denied(self):
        outsider = get_user_model().objects.create(username="outsider")
        client = APIClient()
        client.force_authenticate(outsider)
        with send(document([])):
            response = client.get(f"/api/registry/csw/{self.service.pk}/preview")
        self.assertIn(response.status_code, (403, 404))

    def test_preview_action_is_only_offered_by_the_catalogue_route(self):
        names = {action.__name__ for action in CatalogueServiceViewSet.get_extra_actions()}
        self.assertIn("preview", names)
        self.assertNotIn("preview_image", names)
        # the filter of ServicePreviewMixin keeps previews off nested routes
        nested = {action.__name__ for action in NestedWebMapServiceViewSet.get_extra_actions()}
        self.assertNotIn("preview_image", nested)

    # -- the answer shape

    def test_summary_answer(self):
        records = [md_metadata("id-1", title="Harf", abstract="Waterfront"),
                   md_metadata("id-2", title="Quay")]
        with send(document(records, next_record=0, matched=2)):
            response = self.get()
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["source"], "Harbour catalogue")
        self.assertEqual(payload["start"], 1)
        self.assertEqual(payload["next"], 0)
        self.assertEqual(payload["matched"], 2)
        self.assertEqual(payload["pageSize"], PAGE_SIZE)
        self.assertIn("fetchedAt", payload)
        self.assertEqual([record["identifier"] for record in payload["records"]], ["id-1", "id-2"])
        self.assertEqual(payload["records"][0]["title"], "Harf")
        self.assertEqual(payload["records"][0]["abstract"], "Waterfront")
        self.assertIsNone(payload["records"][1]["abstract"])
        self.assertEqual(payload["records"][0]["previews"], [])

    def test_record_without_an_identifier_has_no_preview_links(self):
        # registered link services are keyed by the record identifier; without
        # one the record is still listed, but nothing can point into the registry
        node = md_metadata("id-gone", title="Drifting buoy")
        for field in node.findall(f"{{{GMD}}}fileIdentifier"):
            node.remove(field)
        with send(document([node])):
            response = self.get()
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertIsNone(payload["records"][0]["identifier"])
        self.assertEqual(payload["records"][0]["title"], "Drifting buoy")
        self.assertEqual(payload["records"][0]["previews"], [])

    def test_real_record_is_parsed(self):
        """A harvested ISO document yields identifier, title and abstract."""
        record = etree.fromstring(ISO_RECORD)
        with send(document([record], matched=1)):
            response = self.get()
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(len(payload["records"]), 1)
        summary = payload["records"][0]
        self.assertEqual(summary["identifier"], "17517355-a52a-4823-add7-1d5c99536eeb")
        self.assertEqual(summary["title"], "Kreis Herford: Alltagsradwegenetz")
        self.assertIsNotNone(summary["abstract"])
        # the record's EX_GeographicBoundingBox answers the map's initial view
        self.assertEqual(summary["extent"], [8.396, 52.043, 8.932, 52.28])

    def test_extent_is_answered_for_a_polygon_record(self):
        record = md_metadata("id-extent", title="Box", extent=[(1, 1), (2, 1), (2, 2), (1, 1)])
        with send(document([record], matched=1)):
            response = self.get()
        summary = json.loads(response.content)["records"][0]
        self.assertIsNotNone(summary["extent"])
        self.assertEqual(len(summary["extent"]), 4)

    def test_extent_outside_the_world_is_dropped(self):
        record = md_metadata("id-far", title="Far", extent=[(1000, 1000), (1001, 1000), (1001, 1001), (1000, 1000)])
        with send(document([record], matched=1)):
            response = self.get()
        summary = json.loads(response.content)["records"][0]
        self.assertIsNone(summary["extent"])

    def test_no_store_cache_header(self):
        with send(document([])):
            response = self.get()
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_error_answer_is_json_without_store(self):
        with patch("registry.helper.preview._catalogue_preview",
                   side_effect=PreviewError("unavailable", 502)):
            response = self.get()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(json.loads(response.content), {"error": "unavailable"})
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    # -- paging and the upstream request

    def test_start_is_forwarded_to_the_upstream_request(self):
        # nextRecord has to be ahead of the requested page, as any answering
        # catalogue reports it: the cursor of the next page, not this one's
        with send(document([md_metadata("id-1")], next_record=6, matched=10)) as request:
            response = self.get(start=5)
        self.assertEqual(response.status_code, 200)
        sent = request.call_args[0][0]
        params = {key.lower(): value for key, value in parse_qs(urlsplit(sent.url).query).items()}
        self.assertEqual(params["startposition"], ["5"])
        payload = json.loads(response.content)
        self.assertEqual(payload["start"], 5)
        self.assertEqual(payload["next"], 6)

    def test_unparsable_start_falls_back_to_first_page(self):
        with send(document([])) as request:
            response = self.get(start="nonsense")
        self.assertEqual(response.status_code, 200)
        sent = request.call_args[0][0]
        params = {key.lower(): value for key, value in parse_qs(urlsplit(sent.url).query).items()}
        self.assertEqual(params["startposition"], ["1"])

    def test_upstream_request_uses_the_stored_operation_url(self):
        CatalogueServiceOperationUrl.objects.filter(
            service=self.service, operation=OGCOperationEnum.GET_RECORDS
        ).update(url="https://stored.example/records")
        with send(document([])) as request:
            self.get()
        sent = request.call_args[0][0]
        self.assertTrue(sent.url.startswith("https://stored.example/records"))

    def test_more_records_than_the_page_limit_refuses(self):
        overflow = document([md_metadata(f"id-{index}") for index in range(PAGE_SIZE + 1)])
        with send(overflow):
            response = self.get()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(json.loads(response.content), {"error": "limit"})

    def test_a_start_beyond_the_upper_bound_is_refused(self):
        # the bound which keeps the paging of a search inside an advertised
        # index window; a client cannot ask for an offset deeper than that
        with send(document([md_metadata("id-1")])):
            response = self.get(start=1_000_001)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(json.loads(response.content), {"error": "limit"})

    def test_paging_mismatch_is_malformed(self):
        # numberOfRecordsReturned does not agree with the records read
        with send(document([md_metadata("id-1")], returned=3, matched=3)):
            response = self.get()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content), {"error": "malformed"})

    def test_next_record_not_ahead_of_the_page_is_malformed(self):
        with send(document([md_metadata("id-1")], next_record=1, matched=5)):
            response = self.get()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content), {"error": "malformed"})

    def test_matched_below_returned_is_malformed(self):
        """A page claiming fewer matches than it returned cannot be paged."""
        with send(document([md_metadata("m1")], next_record=11, matched=0, returned=1)):
            response = self.get()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content), {"error": "malformed"})

    # -- error states of the helper wrapper

    def _state(self, side_effect, code, status):
        with patch("registry.helper.preview._catalogue_preview", side_effect=side_effect):
            response = self.get()
        self.assertEqual(response.status_code, status)
        self.assertEqual(json.loads(response.content), {"error": code})

    def test_inactive_service_is_disabled(self):
        CatalogueService.objects.filter(pk=self.service.pk).update(is_active=False)
        self._state(PreviewError("disabled", 423), "disabled", 423)

    def test_upstream_timeout_is_unavailable(self):
        self._state(ReadTimeout("slow"), "unavailable", 502)

    def test_upstream_connection_error_is_unavailable(self):
        self._state(ConnectionError("down"), "unavailable", 502)

    def test_blocked_proxy_is_disabled(self):
        self._state(Http423("blocked"), "disabled", 423)

    def test_broken_xml_is_malformed(self):
        # the upstream answers bytes lxml cannot read at all
        with send(b'<?xml version="1.0" encoding="UTF-8"?>\n<csw:GetRecordsResponse'):
            response = self.get()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content), {"error": "malformed"})

    def test_unexpected_python_value_is_malformed(self):
        self._state(ValueError("unexpected"), "malformed", 422)

    def test_missing_operation_url_is_operation(self):
        CatalogueServiceOperationUrl.objects.filter(
            service=self.service, operation=OGCOperationEnum.GET_RECORDS
        ).delete()
        with send(document([])):
            response = self.get()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content), {"error": "operation"})

    # -- record parsing states

    def test_missing_search_results_is_schema(self):
        root = etree.Element(f"{{{CSW}}}GetRecordsResponse", nsmap={"csw": CSW})
        with send(etree.tostring(root, xml_declaration=True, encoding="UTF-8")):
            response = self.get()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content), {"error": "schema"})

    def test_foreign_record_document_is_schema(self):
        foreign = etree.Element("TransactionResponse")
        with send(document([foreign])):
            response = self.get()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content), {"error": "schema"})

    def test_unparsable_md_metadata_is_schema(self):
        # MD_Metadata without any parsable fileIdentifier
        empty = etree.Element(f"{{{GMD}}}MD_Metadata", nsmap={"gmd": GMD, "gco": GCO})
        with send(document([empty])):
            response = self.get()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content), {"error": "schema"})


# The capabilities of a catalogue which advertises both bindings of GetRecords
# and the optional GetDomain, as the pycsw fixture of this repository does.
LIVE_CAPABILITIES = b'''<csw:Capabilities version="2.0.2" xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">
<ows:OperationsMetadata>
<ows:Operation name="GetRecords"><ows:DCP><ows:HTTP>
<ows:Get xlink:href="https://csw.example/records"/>
<ows:Post xlink:href="https://csw.example/records"/>
</ows:HTTP></ows:DCP></ows:Operation>
<ows:Operation name="GetDomain"><ows:DCP><ows:HTTP>
<ows:Get xlink:href="https://csw.example/domain"/>
</ows:HTTP></ows:DCP>
<ows:Parameter name="ParameterName"><ows:Value>type</ows:Value><ows:Value>Title</ows:Value></ows:Parameter>
</ows:Operation>
</ows:OperationsMetadata>
</csw:Capabilities>'''

# The same catalogue without the advertised Post: the filter must then take the
# KVP binding, because the binding is decided by the document, never guessed.
POSTLESS_CAPABILITIES = LIVE_CAPABILITIES.replace(
    b'\n<ows:Post xlink:href="https://csw.example/records"/>', b'')

# The same catalogue without the advertised GetRecords operation at all: the
# search cannot be addressed and must never leave the deployment.
RECORDSLESS_CAPABILITIES = LIVE_CAPABILITIES.replace(
    b'<ows:Operation name="GetRecords"><ows:DCP><ows:HTTP>\n'
    b'<ows:Get xlink:href="https://csw.example/records"/>\n'
    b'<ows:Post xlink:href="https://csw.example/records"/>\n'
    b'</ows:HTTP></ows:DCP></ows:Operation>\n', b'')

TEST_DATA = Path(__file__).parent.parent / "test_data" / "csw"
POST_DOCUMENT = (TEST_DATA / "get_records_post.xml").read_bytes()
DOMAIN_ANSWER = (TEST_DATA / "get_domain.xml").read_bytes()
OPERATION_NOT_SUPPORTED = (TEST_DATA / "exception_operation_not_supported.xml").read_bytes()

# the filter of the POST document fixture; its structured form is why the XML
# binding exists at all
FILTER_CONSTRAINT = (
    '<ogc:Filter xmlns:ogc="http://www.opengis.net/ogc">'
    '<ogc:PropertyIsEqualTo><ogc:PropertyName>type</ogc:PropertyName>'
    '<ogc:Literal>dataset</ogc:Literal></ogc:PropertyIsEqualTo></ogc:Filter>')


def tree(element):
    """The comparable shape of an element tree: tag, attributes and
    non-whitespace text, recursively. Comments carry no contract and the
    schema location hint is allowed but never followed, so both stay outside."""
    return (
        element.tag,
        tuple(sorted((key, value) for key, value in element.attrib.items()
                     if not key.endswith("}schemaLocation"))),
        (element.text or "").strip() or None,
        tuple(tree(child) for child in element if not callable(child.tag)),
    )


def values_answer(parameter_name, *values):
    """A GetDomainResponse for one parameter, carrying the given value list."""
    root = etree.Element(f"{{{CSW}}}GetDomainResponse", nsmap={"csw": CSW})
    domain = etree.SubElement(root, f"{{{CSW}}}DomainValues")
    domain.set("name", parameter_name)
    listed = etree.SubElement(domain, f"{{{CSW}}}ListOfValues")
    for value in values:
        etree.SubElement(listed, f"{{{CSW}}}Value").text = value
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def xml_syntax_error():
    """A syntax error as lxml really produces it: the exception of a failed
    parse, which is what the capabilities read raises for a broken document.
    """
    try:
        etree.fromstring(b"<unreadable")
    except etree.XMLSyntaxError as error:
        return error
    raise AssertionError("lxml accepted an unclosed tag")


@override_settings(MEDIA_ROOT=TemporaryDirectory().name)
class CswLiveExecutionTests(TestCase):
    """The authorized and bounded live execution of #1539: the POST XML binding
    of a filtered GetRecords and the optional GetDomain, both only on advertised
    bindings and only to the persisted operation rows.
    """

    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create(username="executor")
        contact = MetadataContact.objects.create(name="Live catalogue contact")
        self.service = CatalogueService.objects.create(
            title="Live catalogue",
            version=202,
            is_active=True,
            service_url="https://csw.example/records",
            metadata_contact=contact,
            service_contact=contact,
            xml_backup_file=ContentFile(LIVE_CAPABILITIES, name="csw.xml"),
        )
        self.service.xml_backup_file.seek(0)
        CatalogueServiceOperationUrl.objects.create(
            service=self.service, operation=OGCOperationEnum.GET_RECORDS,
            method=HttpMethodEnum.GET, url="https://csw.example/records")
        CatalogueServiceOperationUrl.objects.create(
            service=self.service, operation=OGCOperationEnum.GET_RECORDS,
            method=HttpMethodEnum.POST, url="https://stored.example/records-post")
        CatalogueServiceOperationUrl.objects.create(
            service=self.service, operation=OGCOperationEnum.GET_DOMAIN,
            method=HttpMethodEnum.GET, url="https://stored.example/domain")
        CatalogueServiceOperationUrl.objects.create(
            service=self.service, operation=OGCOperationEnum.GET_DOMAIN,
            method=HttpMethodEnum.POST, url="https://stored.example/domain-post")
        assign_perm("registry.view_catalogueservice", self.user, self.service)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def get(self, **params):
        return self.client.get(f"/api/registry/csw/{self.service.pk}/preview", params)

    def ask_domain(self, parameter_name):
        from registry.helper.preview import catalogue_get_domain
        return catalogue_get_domain(self.service, parameter_name)

    def answer(self):
        return document([md_metadata("id-1", title="T")], matched=1)

    # -- the POST XML binding of GetRecords

    def test_filter_constraint_is_posted_as_bound_document(self):
        with send(self.answer()) as request:
            response = self.get(Constraint=FILTER_CONSTRAINT, CONSTRAINTLANGUAGE="FILTER")
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual([record["identifier"] for record in payload["records"]], ["id-1"])
        sent = request.call_args[0][0]
        self.assertEqual(sent.method, "POST")
        # the request goes to the persisted POST row, not to a caller url
        self.assertTrue(sent.url.startswith("https://stored.example/records-post"))
        self.assertEqual(sent.headers["Content-Type"], "application/xml")
        # the document is the normative one, comment aside
        self.assertEqual(
            tree(etree.fromstring(sent.data)),
            tree(etree.fromstring(POST_DOCUMENT)))
        self.assertEqual(payload["pageSize"], PAGE_SIZE)

    def test_post_not_advertised_falls_back_to_the_get_binding(self):
        self.service.xml_backup_file = ContentFile(POSTLESS_CAPABILITIES, name="csw.xml")
        self.service.save()
        with send(self.answer()) as request:
            response = self.get(Constraint=FILTER_CONSTRAINT, CONSTRAINTLANGUAGE="filter")
        self.assertEqual(response.status_code, 200)
        sent = request.call_args[0][0]
        self.assertEqual(sent.method, "GET")
        # no body: ``Request`` normalizes a missing data to an empty list, so
        # the contract is that nothing is sent, not that the attribute is None
        self.assertFalse(sent.data)
        self.assertTrue(sent.url.startswith("https://csw.example/records"))
        params = {key.lower(): value for key, value in parse_qs(urlsplit(sent.url).query).items()}
        self.assertEqual(params["constraintlanguage"], ["FILTER"])
        self.assertIn("ogc:filter", params["constraint"][0].lower())

    def test_unadvertised_records_operation_is_operation_without_request(self):
        """Goal: a stored capabilities document which names no GetRecords
        operation cannot address the search at all.
        Expect: the InitialError of the operation lookup is answered as an
        operation refusal (422) and no request ever leaves the deployment."""
        # Arrange:
        self.service.xml_backup_file = ContentFile(
            RECORDSLESS_CAPABILITIES, name="csw.xml")
        self.service.save()
        # Act:
        with send(self.answer()) as request:
            response = self.get()
        # Assert:
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content), {"error": "operation"})
        request.assert_not_called()

    def test_missing_post_operation_url_is_operation(self):
        CatalogueServiceOperationUrl.objects.filter(
            service=self.service, operation=OGCOperationEnum.GET_RECORDS,
            method=HttpMethodEnum.POST).delete()
        with send(self.answer()) as request:
            response = self.get(Constraint=FILTER_CONSTRAINT, CONSTRAINTLANGUAGE="FILTER")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(json.loads(response.content), {"error": "operation"})
        request.assert_not_called()

    def test_constraint_without_a_language_is_malformed_without_request(self):
        with send(self.answer()) as request:
            response = self.get(Constraint=FILTER_CONSTRAINT)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(json.loads(response.content), {"error": "malformed"})
        request.assert_not_called()

    def test_foreign_constraint_document_is_malformed_without_request(self):
        with send(self.answer()) as request:
            response = self.get(Constraint="<NotAFilter/>", CONSTRAINTLANGUAGE="FILTER")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(json.loads(response.content), {"error": "malformed"})
        request.assert_not_called()

    def test_unparsable_constraint_is_malformed_without_request(self):
        with send(self.answer()) as request:
            response = self.get(Constraint="<ogc:Filter", CONSTRAINTLANGUAGE="FILTER")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(json.loads(response.content), {"error": "malformed"})
        request.assert_not_called()

    def test_cql_constraint_stays_on_the_get_binding_without_body(self):
        with send(self.answer()) as request:
            response = self.get(Constraint="title = 'x'", CONSTRAINTLANGUAGE="CQL_TEXT")
        self.assertEqual(response.status_code, 200)
        sent = request.call_args[0][0]
        self.assertEqual(sent.method, "GET")
        # no body at all: ``Request`` normalizes a missing data to an empty
        # list, so the contract of the GET binding is that it stays empty
        self.assertFalse(sent.data)
        self.assertNotIn("Content-Type", (sent.headers or {}))
        params = {key.lower(): value for key, value in parse_qs(urlsplit(sent.url).query).items()}
        self.assertEqual(params["constraintlanguage"], ["CQL_TEXT"])
        self.assertEqual(params["constraint"], ["title = 'x'"])

    def test_credentials_never_travel_on_the_request(self):
        from registry.models.security import CatalogueServiceAuthentication
        CatalogueServiceAuthentication.objects.create(
            service=self.service, username="svc", password="s3cr3t",
            auth_type="http_basic")
        with send(self.answer()) as request:
            response = self.client.get(
                f"/api/registry/csw/{self.service.pk}/preview",
                headers={"Authorization": "Bearer caller-token",
                         "Cookie": "sessionid=caller-cookie"})
        self.assertEqual(response.status_code, 200)
        sent = request.call_args[0][0]
        headers = {key.lower() for key in (sent.headers or {})}
        self.assertNotIn("authorization", headers)
        self.assertNotIn("cookie", headers)
        self.assertNotIn("s3cr3t", str(sent.headers))
        self.assertNotIn("caller-token", str(sent.headers))

    # -- the optional GetDomain

    def test_get_domain_answers_the_advertised_values_of_a_property(self):
        with send(DOMAIN_ANSWER) as request:
            answer = self.ask_domain("type")
        self.assertEqual(answer, {"property": "type", "supported": True,
                                  "values": ["dataset", "series", "non-geographic dataset"]})
        sent = request.call_args[0][0]
        self.assertEqual(sent.method, "GET")
        self.assertEqual(sent.url.split("?")[0], "https://stored.example/domain")
        params = {key.lower(): value for key, value in parse_qs(urlsplit(sent.url).query).items()}
        self.assertEqual(params["request"], ["GetDomain"])
        self.assertEqual(params["parametername"], ["type"])

    def test_unadvertised_property_is_refused_without_a_request(self):
        with send(DOMAIN_ANSWER) as request:
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("secret")
        self.assertEqual(failure.exception.code, "operation")
        self.assertEqual(failure.exception.status, 400)
        request.assert_not_called()

    def test_service_without_getdomain_is_operation_without_a_request(self):
        self.service.xml_backup_file = ContentFile(POSTLESS_CAPABILITIES.replace(
            b"""<ows:Operation name="GetDomain"><ows:DCP><ows:HTTP>
<ows:Get xlink:href="https://csw.example/domain"/>
</ows:HTTP></ows:DCP>
<ows:Parameter name="ParameterName"><ows:Value>type</ows:Value><ows:Value>Title</ows:Value></ows:Parameter>
</ows:Operation>
""", b''), name="csw.xml")
        self.service.save()
        with send(DOMAIN_ANSWER) as request:
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("type")
        self.assertEqual(failure.exception.code, "operation")
        request.assert_not_called()

    def test_missing_get_domain_url_is_operation_without_a_request(self):
        CatalogueServiceOperationUrl.objects.filter(
            service=self.service, operation=OGCOperationEnum.GET_DOMAIN,
            method=HttpMethodEnum.GET).delete()
        with send(DOMAIN_ANSWER) as request:
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("type")
        self.assertEqual(failure.exception.code, "operation")
        request.assert_not_called()

    def test_answer_without_domain_values_is_operation(self):
        empty = (b'<csw:GetDomainResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"/>')
        with send(empty):
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("type")
        self.assertEqual(failure.exception.code, "operation")
        self.assertIn("GetDomain", failure.exception.message)

    def test_operation_not_supported_names_the_operation(self):
        with send(OPERATION_NOT_SUPPORTED):
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("type")
        self.assertEqual(failure.exception.code, "operation")
        self.assertEqual(failure.exception.status, 422)
        self.assertIn("GetDomain", failure.exception.message)

    def test_search_is_not_disabled_by_a_refused_get_domain(self):
        # the value list is optional: its refusal leaves the search untouched
        CatalogueServiceOperationUrl.objects.filter(
            service=self.service, operation=OGCOperationEnum.GET_DOMAIN).delete()
        with send(DOMAIN_ANSWER):
            with self.assertRaises(PreviewError):
                self.ask_domain("type")
        with send(self.answer()):
            response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(json.loads(response.content)["records"]), 1)

    # -- the bounded answers

    def test_a_refusal_without_the_operation_marker_is_the_generic_state(self):
        """Only OperationNotSupported names a cause; any other report stays ogc.

        The caller may not act on a body which names no cause, so the state
        stays the generic one of the OGC answer family.
        """
        reports = (
            b'<ExceptionReport version="1.0.0" xmlns="http://www.opengis.net/ogc">'
            b'<Exception exceptionText="The catalogue is busy"/></ExceptionReport>',
            # the 1.x spelling a legacy catalogue may still answer with
            b'<ServiceExceptionReport version="1.0.0">'
            b'<ServiceException code="NoApplicableCode">The catalogue is busy</ServiceException>'
            b'</ServiceExceptionReport>',
        )
        for report in reports:
            with self.subTest(report=report):
                with send(report) as sent:
                    response = self.get()
                sent.assert_called_once()
                self.assertEqual(response.status_code, 422)
                self.assertEqual(json.loads(response.content), {"error": "ogc"})
                self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_two_domain_value_lists_are_a_schema_state(self):
        """One parameter is what a value list answers with; more is refused."""
        answer = etree.fromstring(values_answer("type", "Hierarchie"))
        other = etree.SubElement(answer, f"{{{CSW}}}DomainValues")
        other.set("name", "Title")
        listed = etree.SubElement(other, f"{{{CSW}}}ListOfValues")
        etree.SubElement(listed, f"{{{CSW}}}Value").text = "T"
        with send(etree.tostring(answer)):
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("type")
        self.assertEqual(failure.exception.code, "schema")
        self.assertEqual(failure.exception.status, 422)

    def test_a_value_list_beyond_the_limit_is_refused(self):
        """The bounded read bounds a value list too: it is refused, not trimmed."""
        answer = values_answer(
            "type", *(f"value-{number}" for number in range(DOMAIN_VALUE_LIMIT + 1)))
        with send(answer):
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("type")
        self.assertEqual(failure.exception.code, "limit")
        self.assertEqual(failure.exception.status, 502)

    def test_an_answer_which_is_no_domain_response_is_a_schema_state(self):
        """The answer must be the document the operation writes; anything else
        is refused rather than read as an empty value list."""
        with send(self.answer()):
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("type")
        self.assertEqual(failure.exception.code, "schema")
        self.assertEqual(failure.exception.status, 422)

    def test_a_domain_without_a_value_list_answers_an_empty_list(self):
        """A DomainValues carrying no ListOfValues is an empty advertisement,
        not a malformed answer: the property stays supported without values."""
        root = etree.Element(f"{{{CSW}}}GetDomainResponse", nsmap={"csw": CSW})
        domain = etree.SubElement(root, f"{{{CSW}}}DomainValues")
        domain.set("name", "type")
        with send(etree.tostring(root, xml_declaration=True, encoding="UTF-8")):
            answer = self.ask_domain("type")
        self.assertEqual(answer, {"property": "type", "supported": True, "values": []})

    def test_a_value_list_at_the_limit_is_answered(self):
        """The bound refuses beyond the limit and answers exactly at it; value
        entries without a text carry no contract and are left out."""
        answer = values_answer(
            "type",
            *(f"value-{number}" for number in range(DOMAIN_VALUE_LIMIT)),
            "")
        with send(answer):
            values = self.ask_domain("type")
        self.assertEqual(len(values["values"]), DOMAIN_VALUE_LIMIT)
        self.assertTrue(values["supported"])

    def test_capabilities_the_client_cannot_read_are_reported_as_malformed(self):
        """A stored document the client fails to interpret stays a refusal: the
        lxml and mapping errors of the capabilities read are reported to the
        control as a malformed service state, never as an unhandled crash."""
        with send(self.answer()):
            with patch(
                "registry.ows_lib.csw.csw.CatalogueServiceClient"
                ".advertised_domain_parameters",
                side_effect=xml_syntax_error(),
            ):
                with self.assertRaises(PreviewError) as failure:
                    self.ask_domain("type")
        self.assertEqual(failure.exception.code, "malformed")
        self.assertEqual(failure.exception.status, 422)

    def test_domain_of_an_inactive_catalogue_is_disabled_without_request(self):
        """Goal: the domain read of a catalogue which is not active must not
        touch the upstream service.
        Expect: it is refused as a disabled state (423) before any request is
        built or sent."""
        # Arrange:
        self.service.is_active = False
        self.service.save()
        # Act:
        with send(DOMAIN_ANSWER) as request:
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("type")
        # Assert:
        self.assertEqual(failure.exception.code, "disabled")
        self.assertEqual(failure.exception.status, 423)
        request.assert_not_called()

    def test_domain_transport_failure_is_unavailable(self):
        """Goal: a transport failure of the upstream domain call is a state of
        the service, not an unhandled crash.
        Expect: the RequestException of the bounded session is reported to the
        control as unavailable (502)."""
        # Arrange:
        with patch(
            "registry.ows_lib.csw.csw.CatalogueServiceClient.send_request",
            side_effect=RequestException("down"),
        ) as request:
            # Act:
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("type")
        # Assert:
        self.assertEqual(failure.exception.code, "unavailable")
        self.assertEqual(failure.exception.status, 502)
        request.assert_called_once()

    def test_domain_blocked_by_the_proxy_is_disabled(self):
        """Goal: a domain call which the security proxy blocks is a disabled
        service state, not a transport failure.
        Expect: the Http423 raised for the blocked request is reported to the
        control as disabled (423)."""
        # Arrange:
        with patch(
            "registry.ows_lib.csw.csw.CatalogueServiceClient.send_request",
            side_effect=Http423("blocked"),
        ) as request:
            # Act:
            with self.assertRaises(PreviewError) as failure:
                self.ask_domain("type")
        # Assert:
        self.assertEqual(failure.exception.code, "disabled")
        self.assertEqual(failure.exception.status, 423)
        request.assert_called_once()
