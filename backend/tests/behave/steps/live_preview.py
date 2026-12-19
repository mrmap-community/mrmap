from io import BytesIO
from unittest.mock import patch

from behave import then
from PIL import Image
from registry.models.service import WebFeatureService
from registry.models.update import WebFeatureServiceUpdateJob
from requests import Response


@then('the WFS gets a thumbnail image from the stored capabilities')
def store_wfs_thumbnail(context):
    service = WebFeatureService.objects.get(pk='5f8e6b3a-9c1d-4e7f-8a2b-1d3c5e7f9a1b')
    job = WebFeatureServiceUpdateJob.objects.create(
        service=service,
        user=context.user1,
    )

    def fake_send(self, request, **kwargs):
        response = Response()
        response.status_code = 200
        response.headers['Content-Type'] = 'image/png'
        response._content = _png_bytes()
        return response

    with patch('registry.helper.preview.Session.send', new=fake_send):
        job.handle()
    context.thumbnail_response = job.get_status()


@then('the WFS thumbnail is stored without any request to the live service')
def check_wfs_thumbnail(context):
    from behave4api import steps as api

    status = context.thumbnail_response
    assert status['state'] == 'done', status
    service = WebFeatureService.objects.get(pk='5f8e6b3a-9c1d-4e7f-8a2b-1d3c5e7f9a1b')
    assert service.thumbnail_file, service
    image = Image.open(BytesIO(service.thumbnail_file.read()))
    assert image.format == 'PNG'
    api.given_the_user_has_a_token(context, user='User1')


@then('the WFS thumbnail request uses the stored capabilities and GeoJSON')
def check_wfs_thumbnail_request(context):
    from behave4api import steps as api

    requests = [call[1][0].url for call in context.stored_preview_calls]
    assert any('GetCapabilities' in url for url in requests), requests
    assert any('OUTPUTFORMAT' in url.upper() for url in requests), requests
    api.given_the_user_has_a_token(context, user='User1')


def _png_bytes():
    buffer = BytesIO()
    Image.new('RGBA', (64, 64), (3, 122, 165, 120)).save(buffer, format='PNG')
    return buffer.getvalue()
