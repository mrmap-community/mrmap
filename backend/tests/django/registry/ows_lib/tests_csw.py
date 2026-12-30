import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.test import SimpleTestCase
from lxml import etree
from registry.models.harvest import HarvestingJob
from registry.ows_lib.client.exceptions import InitialError
from registry.ows_lib.csw.csw import GMD_OUTPUT_SCHEMA, CatalogueServiceClient
from registry.ows_lib.xml.consts import NAMESPACE_LOOKUP
from requests import Request, Session
from requests.exceptions import ChunkedEncodingError


class CatalogueServiceCompressionTest(SimpleTestCase):
    def setUp(self):
        self.encodings = []
        self.fallback_body = (
            b'<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2">'
            b'<csw:SearchResults numberOfRecordsMatched="6952"/>'
            b'</csw:GetRecordsResponse>')
        self.fallback_status = 200
        self.truncate_fallback = False
        self.corrupt_gzip = False
        self.broken_length = True
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                encoding = self.headers.get('Accept-Encoding')
                test.encodings.append(encoding)
                identity = encoding == 'identity'
                body = test.fallback_body if identity else gzip.compress(test.fallback_body)
                if not identity and test.corrupt_gzip:
                    body = b'not gzip'
                self.send_response(test.fallback_status if identity else 200)
                self.send_header('Content-Type', 'application/xml')
                if not identity:
                    self.send_header('Content-Encoding', 'gzip')
                truncated = test.truncate_fallback if identity else test.broken_length
                length = len(body) + 100 if truncated else len(body)
                self.send_header('Content-Length', str(length))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        session = Session()
        session.trust_env = False
        self.addCleanup(session.close)
        capabilities = Path(
            settings.BASE_DIR, 'tests/django/test_data/capabilities/csw/2.0.2.xml').read_bytes()
        self.client = CatalogueServiceClient(capabilities, session=session)
        self.request = Request('GET', f'http://127.0.0.1:{server.server_port}/csw')

    def test_wrong_compressed_length_retries_without_compression(self):
        self.request.headers = {'X-Test': 'preserved'}
        original_session_headers = dict(self.client.session.headers)
        response = self.client.send_request(self.request, timeout=2)
        # the harvest reads the count out of the one document its answer-check parsed (#1412)
        harvesting_job = HarvestingJob()
        self.assertEqual(harvesting_job.get_total_records(
            harvesting_job._parse_answer(response.content)), 6952)
        self.assertEqual(len(self.encodings), 2)
        self.assertIn('gzip', self.encodings[0])
        self.assertEqual(self.encodings[1], 'identity')
        self.assertEqual(response.request.headers['X-Test'], 'preserved')
        self.assertEqual(self.request.headers, {'X-Test': 'preserved'})
        self.assertEqual(dict(self.client.session.headers), original_session_headers)

    def test_invalid_gzip_retries_without_compression(self):
        self.corrupt_gzip = True
        response = self.client.send_request(self.request, timeout=2)
        self.assertEqual(response.content, self.fallback_body)
        self.assertEqual(len(self.encodings), 2)

    def test_valid_compressed_response_is_not_retried(self):
        self.broken_length = False
        response = self.client.send_request(self.request, timeout=2)
        self.assertEqual(response.content, self.fallback_body)
        self.assertEqual(len(self.encodings), 1)

    def test_post_is_not_replayed(self):
        self.request.method = 'POST'
        with patch.object(self.client.session, 'send', side_effect=ChunkedEncodingError('broken')) as send:
            with self.assertRaises(ChunkedEncodingError):
                self.client.send_request(self.request, timeout=2)
        send.assert_called_once()

    def test_truncated_identity_response_still_fails_after_one_fallback(self):
        self.truncate_fallback = True
        with self.assertRaises(ChunkedEncodingError):
            self.client.send_request(self.request, timeout=2)
        self.assertEqual(len(self.encodings), 2)

    def test_explicit_identity_request_is_not_retried(self):
        self.truncate_fallback = True
        for headers in (self.request.headers, self.client.session.headers):
            with self.subTest(headers=headers):
                headers['accept-encoding'] = 'identity'
                self.encodings.clear()
                with self.assertRaises(ChunkedEncodingError):
                    self.client.send_request(self.request, timeout=2)
                self.assertEqual(self.encodings, ['identity'])
                del headers['accept-encoding']

    def test_fallback_errors_still_reach_harvest_validation(self):
        for body, status_code in (
                (b'<broken', 200),
                (b'<ExceptionReport/>', 200),
                # the report of a catalogue which refuses our query is namespace qualified (#815)
                (b'<ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows">'
                 b'<ows:Exception exceptionCode="NoApplicableCode"/>'
                 b'</ows:ExceptionReport>', 200),
                (b'<error/>', 400)):
            with self.subTest(body=body, status=status_code):
                self.fallback_body, self.fallback_status = body, status_code
                response = self.client.send_request(self.request, timeout=2)
                self.assertEqual(response.status_code, status_code)
                with patch.object(HarvestingJob, '_log_response_error') as log:
                    self.assertTrue(HarvestingJob()._check_xml_response(response))
                log.assert_called_once_with(response=response)


class CatalogueServiceClientGetRecordsTest(SimpleTestCase):
    def test_get_records_binds_iso_and_csw_type_name_prefixes(self):
        capabilities = Path(
            settings.BASE_DIR, "tests/django/test_data/capabilities/csw/2.0.2.xml").read_bytes()
        client = CatalogueServiceClient(capabilities)
        for type_name in ("gmd:MD_Metadata", "csw:Record"):
            with self.subTest(type_name=type_name):
                request = client.get_records_request(type_names=type_name)
                params = parse_qs(urlsplit(request.url).query)
                self.assertEqual(params["typeNames"], [type_name])
                self.assertEqual(set(params["NAMESPACE"][0].split(",")), {
                    f"xmlns(gmd={NAMESPACE_LOOKUP['gmd']})",
                    f"xmlns(csw={NAMESPACE_LOOKUP['csw_2_0_2']})",
                })


GET_DOMAIN_OPERATION = """
    <ows:Operation name="GetDomain">
        <ows:DCP><ows:HTTP>
            <ows:Get xlink:type="simple" xlink:href="https://cat.example/csw"/>
        </ows:HTTP></ows:DCP>
        <ows:Parameter name="ParameterName">
            <ows:Value>type</ows:Value>
            <ows:Value>GetRecords.typeNames</ows:Value>
        </ows:Parameter>
    </ows:Operation>
"""

GET_RECORDS_OPERATION = """
    <ows:Operation name="GetRecords">
        <ows:DCP><ows:HTTP>
            <ows:Post xlink:type="simple" xlink:href="https://cat.example/csw"/>
        </ows:HTTP></ows:DCP>
        <ows:Parameter name="CONSTRAINTLANGUAGE">
            <ows:Value>FILTER</ows:Value>
        </ows:Parameter>
    </ows:Operation>
"""


def capabilities_document(operations, default_namespace=False):
    """a minimal capabilities document advertising `operations`, written the way a
    service does it: with a prefix or with the ows namespace as its default one"""
    ows = ('xmlns="http://www.opengis.net/ows/1.1"' if default_namespace
           else 'xmlns:ows="http://www.opengis.net/ows/1.1"')
    document = f"""
        <csw:Capabilities version="2.0.2"
            xmlns:csw="http://www.opengis.net/cat/csw/2.0.2" {ows}
            xmlns:xlink="http://www.w3.org/1999/xlink">
            <ows:OperationsMetadata>{operations}</ows:OperationsMetadata>
        </csw:Capabilities>
    """
    if default_namespace:
        document = document.replace('ows:', '')
    return document.encode()


class CatalogueServiceClientDomainRequestTest(SimpleTestCase):
    """the domain values of a catalogue are only asked for a parameter the stored
    capabilities advertise (#1539)"""

    def make_client(self, operations=GET_DOMAIN_OPERATION, **kwargs):
        return CatalogueServiceClient(capabilities_document(operations, **kwargs))

    def test_advertised_parameters_are_the_listed_ones(self):
        self.assertEqual(self.make_client().advertised_domain_parameters(),
                         ['type', 'GetRecords.typeNames'])

    def test_a_service_without_the_domain_operation_advertises_nothing(self):
        self.assertEqual(
            self.make_client(GET_RECORDS_OPERATION).advertised_domain_parameters(), [])

    def test_a_domain_operation_without_the_parameter_advertises_nothing(self):
        client = self.make_client(
            '<ows:Operation name="GetDomain"><ows:DCP><ows:HTTP>'
            '<ows:Get xlink:type="simple" xlink:href="https://cat.example/csw"/>'
            '</ows:HTTP></ows:DCP></ows:Operation>')
        self.assertEqual(client.advertised_domain_parameters(), [])

    def test_ows_written_as_the_default_namespace_is_understood(self):
        # a service is free to write its capabilities with the ows namespace as the
        # default one; lxml refuses an empty prefix, so that has to be normalized
        client = self.make_client(default_namespace=True)
        self.assertEqual(client.advertised_domain_parameters(), ['type', 'GetRecords.typeNames'])

    def test_the_request_is_the_get_key_value_binding_of_the_advertised_operation(self):
        request = self.make_client().get_domain_request('type')
        self.assertEqual(request.method, 'GET')
        parts = urlsplit(request.url)
        self.assertEqual((parts.scheme, parts.netloc, parts.path),
                         ('https', 'cat.example', '/csw'))
        self.assertEqual(parse_qs(parts.query), {
            'VERSION': ['2.0.2'],
            'SERVICE': ['CSW'],
            'REQUEST': ['GetDomain'],
            'ParameterName': ['type'],
        })

    def test_a_parameter_the_service_does_not_advertise_is_refused(self):
        client = self.make_client()
        with self.assertRaisesRegex(ValueError, 'does not advertise'):
            client.get_domain_request('Transaction')

    def test_a_domain_operation_without_the_get_dcp_is_refused(self):
        client = self.make_client(
            '<ows:Operation name="GetDomain">'
            '<ows:Parameter name="ParameterName"><ows:Value>type</ows:Value>'
            '</ows:Parameter></ows:Operation>')
        with self.assertRaises(InitialError):
            client.get_domain_request('type')

    def test_a_real_service_advertises_and_answers_its_own_parameters(self):
        capabilities = Path(
            settings.BASE_DIR, 'tests/django/test_data/capabilities/csw/2.0.2.xml').read_bytes()
        client = CatalogueServiceClient(capabilities)
        advertised = client.advertised_domain_parameters()
        self.assertIn('GetRecords.typeNames', advertised)
        request = client.get_domain_request(advertised[0])
        self.assertEqual(parse_qs(urlsplit(request.url).query)['ParameterName'], [advertised[0]])


class CatalogueServiceClientRecordsPostRequestTest(SimpleTestCase):
    """the XML binding of GetRecords carries the caller's filter as structured xml and
    is only built for a service which advertises Post for the operation (#1539)"""

    def make_client(self, operations=GET_RECORDS_OPERATION, **kwargs):
        return CatalogueServiceClient(capabilities_document(operations, **kwargs))

    def filter_document(self, literal='Title'):
        return (f'<ogc:Filter xmlns:ogc="{NAMESPACE_LOOKUP["ogc"]}">'
                f'<ogc:PropertyIsEqualTo><ogc:PropertyName>{literal}</ogc:PropertyName>'
                f'<ogc:Literal>test</ogc:Literal></ogc:PropertyIsEqualTo>'
                '</ogc:Filter>')

    def test_the_filter_arrives_as_structured_xml_of_the_iso_query(self):
        request = self.make_client().get_records_post_request(
            xml_constraint=self.filter_document(), max_records=10, start_position=25)
        self.assertEqual(request.method, 'POST')
        self.assertEqual(request.headers, {'Content-Type': 'application/xml'})
        # no url is decided here: the execution layer sends to the persisted one
        self.assertEqual(request.url, '')
        document = etree.fromstring(request.data)
        query = document.find(f'{{{NAMESPACE_LOOKUP["csw_2_0_2"]}}}Query')
        self.assertEqual(query.get('typeNames'), 'gmd:MD_Metadata')
        self.assertEqual(
            [child.tag for child in query],
            [f'{{{NAMESPACE_LOOKUP["csw_2_0_2"]}}}ElementSetName',
             f'{{{NAMESPACE_LOOKUP["csw_2_0_2"]}}}Constraint'])
        constraint = query[1]
        self.assertEqual(constraint.get('version'), '1.1.0')
        # the filter's own elements are part of the document, not escaped text of one
        self.assertEqual(
            [child.tag for child in constraint], [f'{{{NAMESPACE_LOOKUP["ogc"]}}}Filter'])
        predicate = constraint[0][0]
        self.assertEqual(predicate.tag, f'{{{NAMESPACE_LOOKUP["ogc"]}}}PropertyIsEqualTo')
        self.assertEqual(
            [child.tag for child in predicate],
            [f'{{{NAMESPACE_LOOKUP["ogc"]}}}PropertyName',
             f'{{{NAMESPACE_LOOKUP["ogc"]}}}Literal'])
        self.assertEqual(predicate[1].text, 'test')
        self.assertEqual(document.get('resultType'), 'results')
        self.assertEqual(document.get('outputSchema'), GMD_OUTPUT_SCHEMA)
        self.assertEqual(document.get('maxRecords'), '10')
        self.assertEqual(document.get('startPosition'), '25')

    def test_ows_written_as_the_default_namespace_is_understood(self):
        request = self.make_client(default_namespace=True).get_records_post_request(
            xml_constraint=self.filter_document())
        self.assertEqual(request.headers, {'Content-Type': 'application/xml'})

    def test_a_service_without_the_post_dcp_is_refused(self):
        client = self.make_client(
            '<ows:Operation name="GetRecords"><ows:DCP><ows:HTTP>'
            '<ows:Get xlink:type="simple" xlink:href="https://cat.example/csw"/>'
            '</ows:HTTP></ows:DCP></ows:Operation>')
        with self.assertRaises(InitialError):
            client.get_records_post_request(xml_constraint=self.filter_document())

    def test_a_service_without_the_operation_is_refused(self):
        client = self.make_client(GET_DOMAIN_OPERATION)
        with self.assertRaises(InitialError):
            client.get_records_post_request(xml_constraint=self.filter_document())

    def test_only_a_wellformed_ogc_filter_is_accepted(self):
        client = self.make_client()
        for constraint in (
                # not parsable at all
                '<ogc:Filter',
                # parsable but no filter
                '<other/>',
                # a filter of a namespace which is not the ogc one
                '<ogc:Filter xmlns:ogc="https://filtered.example"/>',
                # a document type declaration is never sent on
                '<!DOCTYPE ogc:Filter [<!ENTITY x "y">]>'
                f'<ogc:Filter xmlns:ogc="{NAMESPACE_LOOKUP["ogc"]}"/>'):
            with self.subTest(constraint=constraint):
                with self.assertRaises(ValueError):
                    client.get_records_post_request(xml_constraint=constraint)


class CatalogueServiceClientAdvertisedMaxRecordsTest(SimpleTestCase):
    """the maxRecords limit of the GetRecords constraints is a hint which harvesting reads
    before it asks the service itself (#694)"""

    def make_client(self, constraints):
        capabilities = f"""
            <Capabilities version="2.0.2" xmlns="http://www.opengis.net/cat/csw/2.0.2"
                xmlns:ows="http://www.opengis.net/ows/1.1">
                <ows:OperationsMetadata><ows:Operation name="GetRecords">
                    {constraints}
                </ows:Operation></ows:OperationsMetadata>
            </Capabilities>
        """.encode()
        return CatalogueServiceClient(capabilities)

    def test_named_max_records_constraint_is_answered(self):
        client = self.make_client(
            '<ows:Constraint name="MaxRecords"><ows:Value>100</ows:Value></ows:Constraint>')
        self.assertEqual(client.advertised_max_records(), 100)

    def test_spelling_with_namespace_prefix_is_found(self):
        client = self.make_client(
            '<ows:Constraint name="csw:maxRecords"><ows:Value>25</ows:Value></ows:Constraint>')
        self.assertEqual(client.advertised_max_records(), 25)

    def test_service_without_the_constraint_answers_none(self):
        client = self.make_client(
            '<ows:Constraint name="SupportedISOQueryables">'
            '<ows:Value>apiso:Abstract</ows:Value></ows:Constraint>')
        self.assertIsNone(client.advertised_max_records())

    def test_non_numeric_value_is_no_limit(self):
        client = self.make_client(
            '<ows:Constraint name="MaxRecords"><ows:Value>unbounded</ows:Value></ows:Constraint>')
        self.assertIsNone(client.advertised_max_records())

    def test_limit_of_another_operation_is_not_the_get_records_limit(self):
        client = CatalogueServiceClient("""
            <Capabilities version="2.0.2" xmlns="http://www.opengis.net/cat/csw/2.0.2"
                xmlns:ows="http://www.opengis.net/ows/1.1">
                <ows:OperationsMetadata>
                    <ows:Operation name="GetRecords"></ows:Operation>
                    <ows:Operation name="GetCapabilities">
                        <ows:Constraint name="MaxRecords"><ows:Value>10</ows:Value></ows:Constraint>
                    </ows:Operation>
                </ows:OperationsMetadata>
            </Capabilities>
        """.encode())
        self.assertIsNone(client.advertised_max_records())
