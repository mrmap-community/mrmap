from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from lxml import etree
from registry.helper.preview import PreviewError, PreviewSession
from registry.models.service import CatalogueService, WebFeatureService, WebMapService
from registry.models.update import (CatalogueServiceUrlUpdateJob,
                                    WebFeatureServiceUrlUpdateJob,
                                    WebMapServiceUrlUpdateJob)
from requests import Response, Session

WFS = b'''<wfs:WFS_Capabilities version="2.0.0" xmlns:wfs="http://www.opengis.net/wfs/2.0"
xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">
<ows:OperationsMetadata>
<ows:Operation name="GetFeature"><ows:DCP><ows:HTTP>
<ows:Get xlink:href="https://geo.example/wfs"/>
</ows:HTTP></ows:DCP></ows:Operation>
</ows:OperationsMetadata>
<FeatureTypeList><FeatureType><Name>roads</Name>
<ows:WGS84BoundingBox><ows:LowerCorner>80 5</ows:LowerCorner>
<ows:UpperCorner>82 6</ows:UpperCorner></ows:WGS84BoundingBox>
</FeatureType></FeatureTypeList></wfs:WFS_Capabilities>'''

CSW = b'''<csw:Capabilities xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
xmlns:ows="http://www.opengis.net/ows" xmlns:xlink="http://www.w3.org/1999/xlink" version="2.0.2">
<ows:OperationsMetadata>
<ows:Operation name="GetRecords">
<ows:DCP><ows:HTTP><ows:Get xlink:href="https://geo.example/csw"/></ows:HTTP></ows:DCP>
</ows:Operation>
</ows:OperationsMetadata></csw:Capabilities>'''


def capabilities(kind):
    body = {'wfs': WFS, 'csw': CSW}[kind]
    prefix = body.replace(b'Capabilities ', b'Capabilities xmlns:gml="http://www.opengis.net/gml/3.2" ', 1)
    return etree.tostring(etree.fromstring(prefix), xml_declaration=True, encoding='UTF-8')


def response(content, content_type):
    answer = Response()
    answer.status_code = 200
    answer.headers['Content-Type'] = content_type
    answer._content = content
    return answer


class PreviewSessionTests(TestCase):
    """Tests for the preview session and its security boundaries."""

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(username='preview', password='test')
        cls.service = WebMapService.objects.create(
            name='Live WMS',
            owner=cls.user,
        )

    def setUp(self):
        self._dirs = []

    def tearDown(self):
        for directory in self._dirs:
            directory.cleanup()

    def _temp_dir(self):
        directory = TemporaryDirectory()
        self._dirs.append(directory)
        return directory.name

    def test_rejects_unsafe_protocols(self):
        for url in (
            'file:///etc/passwd',
            'http://127.0.0.1:8080/wms',
            'http://169.254.169.254/latest/meta-data',
            'http://[::1]:80/wms',
        ):
            with self.subTest(url=url):
                session = PreviewSession(
                    self.service, 'user', self.user, self._temp_dir(),
                    url=url, query_params={})
                with self.assertRaises(PreviewError):
                    session.get()

    def test_stored_redirect_is_not_followed(self):
        session = PreviewSession(
            self.service, 'user', self.user, self._temp_dir(),
            url='https://geo.example/csw', query_params={'request': 'getrecords'})
        calls = []

        def fake_send(self, request, **kwargs):
            calls.append(request.url)
            answer = Response()
            answer.status_code = 302
            answer.headers['Location'] = 'https://evil.example/csw'
            answer._content = b''
            return answer

        with patch.object(Session, 'send', new=fake_send):
            with self.assertRaises(PreviewError):
                session.get()
        self.assertEqual(calls, ['https://geo.example/csw'])

    def test_oversized_answer_is_cancelled(self):
        session = PreviewSession(
            self.service, 'user', self.user, self._temp_dir(),
            url='https://geo.example/csw', query_params={'request': 'getrecords'})

        class ChunkedResponse(Response):
            def __init__(self):
                super().__init__()
                self.status_code = 200
                self.headers['Content-Type'] = 'application/xml'

            def iter_content(self, chunk_size=1):
                yield b'x' * (12 * 1024 * 1024)

        def fake_send(self, request, **kwargs):
            return ChunkedResponse()

        with patch.object(Session, 'send', new=fake_send):
            with self.assertRaises(PreviewError) as error:
                session.get()
        self.assertEqual(error.exception.code, 'too_large')

    def test_service_url_update_jobs_use_the_preview_guard(self):
        csw = CatalogueService.objects.create(name='Preview CSW')
        jobs = [
            WebMapServiceUrlUpdateJob.objects.create(service=self.service),
            WebFeatureServiceUrlUpdateJob.objects.create(
                service=WebFeatureService.objects.create(name='Preview WFS')),
            CatalogueServiceUrlUpdateJob.objects.create(service=csw),
        ]
        checked = []

        def guarded(url, caller, service):
            checked.append((url, caller))
            return capabilities('csw')

        with patch('registry.helper.proxy.secure_request', side_effect=AssertionError('not guarded')), \
                patch('registry.helper.preview.secure_request', new=guarded):
            for job in jobs:
                job.handle()
        self.assertEqual([caller for _, caller in checked], ['update_job'] * 3)
        for job in jobs:
            self.assertEqual(job.get_status()['state'], 'done')
