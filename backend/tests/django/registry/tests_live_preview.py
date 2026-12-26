"""Bounded upstream reads of the preview engine.

The capabilities derived request builders which these tests rely on are specified
in ``registry/tests/django/registry/ows_lib`` and the catalogue preview in
``tests_csw_preview.py``.
"""
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from registry.helper.preview import PreviewError, PreviewSession
from registry.ows_lib.request.ogc_request import OGCRequest
from registry.proxy.mixins import OgcServiceProxyView
from requests import Request, Response


def response(content, content_type='application/json', status=200):
    result = Response()
    result.status_code = status
    result._content = content
    result._content_consumed = True
    result.headers['Content-Type'] = content_type
    result.url = 'https://registered.example/data'
    return result


def capabilities(version='2.0.0'):
    """A minimal WFS capabilities document advertising one GeoJSON feature type."""
    operations = '<ows:Operation name="GetFeature"><ows:Parameter name="outputFormat"><ows:AllowedValues><ows:Value>application/json</ows:Value></ows:AllowedValues></ows:Parameter></ows:Operation>'
    return f'''<wfs:Capabilities xmlns:wfs="http://www.opengis.net/wfs" version="{version}"
      xmlns:ows="http://www.opengis.net/ows" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:ms="https://example.test/ms">
      <ows:OperationsMetadata>{operations}</ows:OperationsMetadata>
      <FeatureTypeList><FeatureType><Name>ms:Countries</Name><DefaultCRS>urn:ogc:def:crs:EPSG::4326</DefaultCRS></FeatureType></FeatureTypeList>
    </wfs:Capabilities>'''.encode()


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
        client = WebFeatureServiceClient(capabilities('2.0.2'))
        self.assertEqual(client.type_name_qp, 'TYPENAMES')
        self.assertEqual(client.max_features_qp, 'COUNT')

    def test_size_and_time_limits_close_upstream_response(self):
        for chunks, clock in [([b'x' * 32], [0, 0]), ([b'x'], [0, 20])]:
            remote = response(b'')
            with patch('requests.sessions.Session.send', return_value=remote), patch.object(remote, 'iter_content', return_value=iter(chunks)), patch('registry.helper.preview.RESPONSE_LIMIT', 16), patch('registry.helper.preview.time.monotonic', side_effect=clock), patch.object(remote, 'close') as close:
                with self.assertRaises(PreviewError):
                    PreviewSession().send(Request('GET', 'https://registered.example').prepare())
                close.assert_called_once()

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
