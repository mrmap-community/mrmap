"""Bounded upstream reads and the serialized preview url.

The capabilities derived request builders which these tests rely on are specified
in ``registry/tests/django/registry/ows_lib``, the GeoJSON to PNG thumbnail in
``tests_wfs_preview_image.py`` and the catalogue preview in ``tests_csw_preview.py``.
The helpers below are shared with those modules.
"""
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.core.files.base import ContentFile
from django.test import SimpleTestCase, override_settings
from registry.helper.preview import (FEATURE_LIMIT, PreviewError, PreviewSession,
                                     checked_bbox, validate_features)
from registry.models.service import WebMapService
from registry.ows_lib.request.ogc_request import OGCRequest
from registry.proxy.mixins import OgcServiceProxyView
from requests import Request, Response

# The primary key of the web feature service in the ``test_wfs_proxy.json`` fixture.
WFS = '73cf78c9-6605-47fd-ac4f-1be59265df65'


def response(content, content_type='application/json', status=200):
    result = Response()
    result.status_code = status
    result._content = content
    result._content_consumed = True
    result.headers['Content-Type'] = content_type
    result.url = 'https://registered.example/data'
    return result


def capabilities(protocol, version='2.0.0'):
    if protocol == 'WMS':
        return f'''<WMS_Capabilities version="{version}"><Capability><Request>
          <GetMap><Format>image/png</Format></GetMap>
          <GetFeatureInfo><Format>text/html</Format><Format>text/plain; charset=utf-8</Format></GetFeatureInfo></Request>
          <Layer><CRS>EPSG:4326</CRS><SRS>EPSG:4326</SRS><Name>node1</Name>
          <Layer><Name>node1.1</Name></Layer></Layer></Capability></WMS_Capabilities>'''.encode()
    operations = '<ows:Operation name="GetRecords"><ows:DCP><ows:HTTP><ows:Get xlink:href="https://registered.example/records"/></ows:HTTP></ows:DCP></ows:Operation>' if protocol == 'CSW' else '<ows:Operation name="GetFeature"><ows:Parameter name="outputFormat"><ows:AllowedValues><ows:Value>application/json</ows:Value></ows:AllowedValues></ows:Parameter></ows:Operation>'
    prefix = 'csw' if protocol == 'CSW' else 'wfs'
    return f'''<{prefix}:Capabilities xmlns:{prefix}="http://www.opengis.net/{prefix}" version="{version}"
      xmlns:ows="http://www.opengis.net/ows" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:ms="https://example.test/ms">
      <ows:OperationsMetadata>{operations}</ows:OperationsMetadata>
      <FeatureTypeList><FeatureType><Name>ms:Countries</Name><DefaultCRS>urn:ogc:def:crs:EPSG::4326</DefaultCRS></FeatureType></FeatureTypeList>
    </{prefix}:Capabilities>'''.encode()


class PreviewLimitsTests(SimpleTestCase):
    def test_digest_challenge_is_bounded_before_authentication_hooks_consume_it(self):
        from requests.auth import HTTPDigestAuth
        session = PreviewSession()
        session.auth = HTTPDigestAuth('registered', 'password')
        request = session.prepare_request(Request('GET', 'https://registered.example'))
        first_hook = request.hooks['response'][0]
        self.assertEqual(first_hook.__name__, 'buffer_auth_response')
        session.started_at = 0
        challenge = response(b'x' * 32, status=401)
        with patch('registry.helper.preview.RESPONSE_LIMIT', 16), patch('registry.helper.preview.time.monotonic', return_value=0), patch.object(challenge, 'close') as close:
            with self.assertRaises(PreviewError):
                first_hook(challenge)
            close.assert_called_once()

    def test_ogc_kvp_accepts_case_variants_and_legacy_typenames(self):
        from registry.ows_lib.wfs.wfs import WebFeatureServiceClient
        for name in ['typeName', 'typeNames', 'TYPENAME', 'TYPENAMES']:
            request = OGCRequest(method='GET', params={
                name: 'ms:Countries', 'request': 'GetFeature',
                'service': 'WFS', 'version': '2.0.2', 'count': '500'})
            self.assertEqual(request.requested_entities, ['ms:Countries'])
            self.assertEqual(request.ogc_query_params['COUNT'], '500')
        client = WebFeatureServiceClient(capabilities('WFS', '2.0.2'))
        self.assertEqual(client.type_name_qp, 'TYPENAMES')
        self.assertEqual(client.max_features_qp, 'COUNT')

    def test_size_and_time_limits_close_upstream_response(self):
        for chunks, clock in [([b'x' * 32], [0, 0]), ([b'x'], [0, 20])]:
            remote = response(b'')
            with patch('requests.sessions.Session.send', return_value=remote), patch.object(remote, 'iter_content', return_value=iter(chunks)), patch('registry.helper.preview.RESPONSE_LIMIT', 16), patch('registry.helper.preview.time.monotonic', side_effect=clock), patch.object(remote, 'close') as close:
                with self.assertRaises(PreviewError):
                    PreviewSession().send(Request('GET', 'https://registered.example').prepare())
                close.assert_called_once()

    def test_invalid_geojson_crs_geometry_and_feature_overflow(self):
        for value in [{'type': 'FeatureCollection', 'features': [{}]},
                      {'type': 'FeatureCollection', 'features': [], 'crs': ['invalid']},
                      {'type': 'FeatureCollection', 'features': [{}] * (FEATURE_LIMIT + 1)},
                      {'type': 'FeatureCollection', 'features': [], 'crs': {'properties': {'name': 'EPSG:3857'}}},
                      {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {}, 'geometry': {'type': 'Point', 'coordinates': [900, 0]}}]}]:
            with self.assertRaises(PreviewError):
                validate_features(value)
        self.assertEqual(checked_bbox('-2,0,4,8'), [-2, 0, 4, 8])

    def test_general_proxy_dispatches_by_operation_and_method(self):
        view = OgcServiceProxyView()
        view.service = SimpleNamespace(operation_urls=SimpleNamespace(values=lambda *args: SimpleNamespace(get=lambda **kwargs: {'url': f'https://registered.example/{kwargs["operation"]}-{kwargs["method"]}'})))
        for operation, method, expected in [('GetFeature', 'GET', '30-1'), ('GetFeatureInfo', 'GET', '21-1'), ('GetFeature', 'POST', '30-2')]:
            view.ogc_request = OGCRequest(method=method, params={'REQUEST': operation, 'VERSION': '2.0.0'}, headers={'Authorization': 'Token secret', 'Cookie': 'session=secret'})
            view.ogc_request.operation = operation
            with patch.object(OgcServiceProxyView, 'remote_service', new=SimpleNamespace(send_request=lambda request: request)):
                request = view.get_remote_response()
            self.assertIn(expected, request.url)
            self.assertNotIn('Authorization', request.headers)
            self.assertNotIn('Cookie', request.headers)


class ServicePreviewUrlTests(SimpleTestCase):
    """The preview url only decorates the details view and must never break a response."""

    LAYER = ('<Layer><Name>roads</Name><CRS>CRS:84</CRS>'
             '<BoundingBox CRS="CRS:84" minx="0" miny="0" maxx="10" maxy="10"/></Layer>')

    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)

    def wms(self, get_map):
        return f'''<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms"
            xmlns:xlink="http://www.w3.org/1999/xlink"><Capability><Request><GetMap>{get_map}</GetMap></Request>
            <Exception><Format>XML</Format></Exception>{self.LAYER}</Capability></WMS_Capabilities>'''.encode()

    def preview_url(self, capabilities):
        from registry.serializers.service import WebMapServiceListSerializer
        service = WebMapService()
        if capabilities is not None:
            service.xml_backup_file.save('preview.xml', ContentFile(capabilities), save=False)
        return WebMapServiceListSerializer().get_preview_url(service)

    def preview_fields(self, *requested):
        """ the attributes a web map service list answers for a request which names
        the given attributes in its sparse fieldset """
        from registry.serializers.service import WebMapServiceListSerializer
        request = SimpleNamespace(query_params={'fields[WebMapService]': ','.join(requested)})
        serializer = WebMapServiceListSerializer(context={'request': request})
        return serializer.fields.keys()

    def test_the_list_serializer_answers_the_preview_of_a_selected_service(self):
        # The details panel beside the list of the services shows the preview of the
        # service which is selected, so the list serializer answers the preview url.
        from registry.serializers.service import WebMapServiceListSerializer
        self.assertIn('preview_url', WebMapServiceListSerializer().fields)

    def test_a_list_which_doesnt_name_the_preview_reads_no_capabilities(self):
        # Constructing the preview reads and parses the whole capabilities document, so
        # it is only constructed for a request which names the attribute in its sparse
        # fieldset; any other list of services must not pay for it.
        self.assertIn('preview_url', self.preview_fields('title', 'previewUrl'))
        self.assertNotIn('preview_url', self.preview_fields('title'))

    def test_missing_unreadable_or_useless_capabilities_answer_no_preview(self):
        without_endpoint = self.wms('<Format>image/png</Format>')
        without_extent = capabilities('WMS', '1.3.0')
        for stored in (None, b'', b'<incomplete', without_endpoint, without_extent):
            with self.subTest(stored=stored):
                self.assertIsNone(self.preview_url(stored))

    def test_stored_capabilities_answer_the_whole_service_get_map(self):
        url = self.preview_url(self.wms(
            '<Format>image/png</Format><DCPType><HTTP><Get>'
            '<OnlineResource xlink:href="https://registered.example/map"/></Get></HTTP></DCPType>'))
        parts = urlsplit(url)
        self.assertEqual(f'{parts.scheme}://{parts.netloc}{parts.path}', 'https://registered.example/map')
        params = {key: values[0] for key, values in parse_qs(parts.query).items()}
        self.assertEqual(params['REQUEST'], 'GetMap')
        self.assertEqual(params['LAYERS'], 'roads')
