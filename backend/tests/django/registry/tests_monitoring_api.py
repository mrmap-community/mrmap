import json
from functools import cached_property

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django_celery_beat.models import IntervalSchedule
from registry.models.metadata import MimeType, ReferenceSystem
from registry.models.monitoring import (
    CatalogueServiceGetCapabilitiesProbeResult,
    CatalogueServiceGetRecordsProbeResult, CatalogueServiceMonitoringRun,
    CatalogueServiceMonitoringSetting, GetMapProbe,
    WebFeatureServiceGetCapabilitiesProbeResult,
    WebFeatureServiceGetFeatureProbeResult, WebFeatureServiceMonitoringRun,
    WebFeatureServiceMonitoringSetting, WebMapServiceMonitoringSetting)
from registry.models.service import (CatalogueService, Layer, WebFeatureService,
                                     WebMapService)
from rest_framework.test import APIClient

JSONAPI = 'application/vnd.api+json'
MONITORED_URI = "https://www.example.de/wfs"
SERVICE_URI = "9cc4889d-0cd4-4c3b-8975-58de6d30db41"
#: the published web map service of the wms fixture
WMS_URI = "cd16cc1f-3abb-4625-bb96-fbe80dbe23e3"
#: its root layer: the only one of the fixture which carries an own extent
LAYER_URI = "16b93d90-6e2e-497a-b26d-cadbe60ab76e"

# all services which are monitored and answered through the api
MONITORED_SERVICES = (
    {
        "service_model": WebFeatureService,
        "setting_model": WebFeatureServiceMonitoringSetting,
        "run_model": WebFeatureServiceMonitoringRun,
        "result_models": (
            (WebFeatureServiceGetCapabilitiesProbeResult,
             "registry:webfeatureservicemonitoring"
             "-getcapabilities-probe-result"),
            (WebFeatureServiceGetFeatureProbeResult,
             "registry:webfeatureservicemonitoring-getfeature-probe-result")),
        "nested_settings_path": "wfs",
        "run_url_name": "registry:webfeatureservicemonitoringrun",
    },
    {
        "service_model": CatalogueService,
        "setting_model": CatalogueServiceMonitoringSetting,
        "run_model": CatalogueServiceMonitoringRun,
        "result_models": (
            (CatalogueServiceGetCapabilitiesProbeResult,
             "registry:catalogueservicemonitoring"
             "-getcapabilities-probe-result"),
            (CatalogueServiceGetRecordsProbeResult,
             "registry:catalogueservicemonitoring-getrecords-probe-result")),
        "nested_settings_path": "csw",
        "run_url_name": "registry:catalogueservicemonitoringrun",
    },
)


class MonitoringApiTest(TestCase):
    """Tests the api endpoints which answer the monitoring of a service.

    The monitoring of a service is answered by the settings of the service, the
    runs of this settings and the results of the probes of a run. All of this
    endpoints are registered for every monitored kind of service.
    """

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wfs.json', 'test_csw.json']

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="monitoring-api", password="test")
        get_user_model().objects.get_or_create(username="AnonymousUser")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        # without an explicit accept the browsable api renderer is used
        self.client.credentials(HTTP_ACCEPT=JSONAPI)
        self.interval = IntervalSchedule.objects.create(every=1, period='days')

    def create_run(self, kind):
        """Create a setting, a run and one result of every probe"""
        service = kind["service_model"].objects.get(pk=SERVICE_URI)
        setting = kind["setting_model"].objects.create(
            service=service, interval=self.interval)
        run = kind["run_model"].objects.create(setting=setting)
        results = [
            (url_name, result_model.objects.create(
                run=run,
                monitored_uri=MONITORED_URI,
                check_response_is_valid_xml_success=True,
                check_response_does_contain_success=True,
                check_response_does_not_contain_success=True))
            for result_model, url_name in kind["result_models"]
        ]
        return service, setting, run, results

    def test_settings_are_answered_as_related_resource_of_the_service(self):
        for kind in MONITORED_SERVICES:
            with self.subTest(service=kind["service_model"].__name__):
                service, setting, _, _ = self.create_run(kind)

                response = self.client.get(
                    f"/api/registry/{kind['nested_settings_path']}"
                    f"/{service.pk}/monitoring-settings")

                self.assertEqual(response.status_code, 200)
                body = json.loads(response.content)
                self.assertEqual(body["meta"]["pagination"]["count"], 1)
                self.assertEqual(
                    body["data"][0]["id"], str(setting.pk))

    def test_run_is_answered_with_the_success_of_its_probes(self):
        for kind in MONITORED_SERVICES:
            with self.subTest(service=kind["service_model"].__name__):
                _, _, run, _ = self.create_run(kind)

                response = self.client.get(reverse(
                    f"{kind['run_url_name']}-list"))

                self.assertEqual(response.status_code, 200)
                body = json.loads(response.content)
                self.assertEqual(body["meta"]["pagination"]["count"], 1)
                self.assertTrue(
                    body["data"][0]["attributes"]["success"])

                detail = self.client.get(reverse(
                    f"{kind['run_url_name']}-detail", kwargs={"pk": run.pk}))

                self.assertEqual(detail.status_code, 200)
                self.assertEqual(
                    json.loads(detail.content)["data"]["id"], str(run.pk))

    def test_probe_results_are_answered_for_their_own(self):
        for kind in MONITORED_SERVICES:
            with self.subTest(service=kind["service_model"].__name__):
                _, _, _, results = self.create_run(kind)

                for url_name, result in results:
                    with self.subTest(result=result.__class__.__name__):
                        response = self.client.get(
                            reverse(f"{url_name}-detail",
                                    kwargs={"pk": result.pk}))

                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(
                            json.loads(response.content)["data"]["id"],
                            str(result.pk))

    def test_monitoring_runs_need_a_setting_to_be_created(self):
        for kind in MONITORED_SERVICES:
            with self.subTest(service=kind["service_model"].__name__):
                self.create_run(kind)

                response = self.client.post(
                    reverse(f"{kind['run_url_name']}-list"),
                    {"data": {"type": kind["run_model"].__name__,
                              "attributes": {}}},
                    format="vnd.api+json")

                self.assertEqual(response.status_code, 400)


GET_MAP_PROBE_LIST = 'registry:webmapservicemonitoring-getmap-probe-list'
GET_MAP_PROBE_DETAIL = 'registry:webmapservicemonitoring-getmap-probe-detail'


class GetMapProbeApiTest(TestCase):
    """The api answers a get map probe with what it is configured to ask for.

    The probe names the image format and the reference system it requests the
    map in. ``GetMapProbeSerializer`` answered the single reference system as a
    to-many relationship and did not answer the format at all, so neither could
    be read nor written through the api (#742).
    """

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json']

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="getmap-api", password="test")
        get_user_model().objects.get_or_create(username="AnonymousUser")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        # without an explicit accept the browsable api renderer is used
        self.client.credentials(HTTP_ACCEPT=JSONAPI)
        self.interval = IntervalSchedule.objects.create(every=1, period='days')
        self.setting = WebMapServiceMonitoringSetting.objects.create(
            service=WebMapService.objects.get(pk=WMS_URI), interval=self.interval)
        self.layer = Layer.objects.get(pk=LAYER_URI)
        self.reference_system = ReferenceSystem.objects.get(pk=1)   # EPSG:4326
        self.format = MimeType.objects.get(pk=1)                    # image/png

    def _body(self, response, expected=200):
        self.assertEqual(response.status_code, expected, response.content)
        return json.loads(response.content)

    def _resource_type(self, url_name, pk):
        """The resource type the api itself names a kind of resource with."""
        return self._body(
            self.client.get(reverse(url_name, kwargs={"pk": pk}))
        )["data"]["type"]

    def _probe(self, **fields):
        probe = GetMapProbe.objects.create(setting=self.setting, **fields)
        probe.layers.set([self.layer])
        return probe

    @cached_property
    def probe_type(self):
        """The resource type the api names get map probes with."""
        return self._resource_type(GET_MAP_PROBE_DETAIL, self._probe().pk)

    def _create_payload(self, with_configuration=True):
        relationships = {
            "setting": {"data": {
                "type": self._resource_type(
                    'registry:webmapservicemonitoringsetting-detail',
                    self.setting.pk),
                "id": str(self.setting.pk)}},
            "layers": {"data": [{
                "type": self._resource_type('registry:layer-detail', self.layer.pk),
                "id": str(self.layer.pk)}]},
        }
        if with_configuration:
            relationships["reference_system"] = {"data": {
                "type": self._resource_type(
                    'registry:referencesystem-detail', self.reference_system.pk),
                "id": str(self.reference_system.pk)}}
            relationships["format"] = {"data": {
                "type": self._resource_type('registry:mime-type-detail', self.format.pk),
                "id": str(self.format.pk)}}
        return {"data": {
            "type": self.probe_type,
            "attributes": {"width": 300, "height": 200},
            "relationships": relationships}}

    def test_the_probe_is_answered_with_its_configured_system_and_format(self):
        probe = self._probe(
            reference_system=self.reference_system, format=self.format)

        body = self._body(self.client.get(
            reverse(GET_MAP_PROBE_DETAIL, kwargs={"pk": probe.pk})))

        relationships = body["data"]["relationships"]
        self.assertEqual(
            relationships["referenceSystem"]["data"],
            {"type": self._resource_type(
                'registry:referencesystem-detail', self.reference_system.pk),
             "id": str(self.reference_system.pk)})
        self.assertEqual(
            relationships["format"]["data"],
            {"type": self._resource_type(
                'registry:mime-type-detail', self.format.pk),
             "id": str(self.format.pk)})

    def test_the_configured_system_and_format_are_written_through_create(self):
        response = self.client.post(
            reverse(GET_MAP_PROBE_LIST), self._create_payload(),
            format="vnd.api+json")

        body = self._body(response, expected=201)
        probe = GetMapProbe.objects.get(pk=body["data"]["id"])
        self.assertEqual(probe.reference_system, self.reference_system)
        self.assertEqual(probe.format, self.format)
        self.assertEqual(list(probe.layers.all()), [self.layer])

    def test_the_probe_can_be_created_without_a_configured_system_or_format(self):
        """Both are optional; the probe falls back on the service then."""
        response = self.client.post(
            reverse(GET_MAP_PROBE_LIST), self._create_payload(with_configuration=False),
            format="vnd.api+json")

        body = self._body(response, expected=201)
        self.assertIsNone(body["data"]["relationships"]["referenceSystem"]["data"])
        self.assertIsNone(body["data"]["relationships"]["format"]["data"])
        probe = GetMapProbe.objects.get(pk=body["data"]["id"])
        self.assertIsNone(probe.reference_system)
        self.assertIsNone(probe.format)

    def test_probes_are_filtered_by_their_system_and_format(self):
        configured = self._probe(
            reference_system=self.reference_system, format=self.format)
        other_system = ReferenceSystem.objects.get(pk=2)       # EPSG:4258
        other_format = MimeType.objects.create(mime_type="image/jpeg")

        for query, expected in (
                (f"filter[reference_system__id]={self.reference_system.pk}", 1),
                (f"filter[format__id]={self.format.pk}", 1),
                (f"filter[format__id]={other_format.pk}", 0),
                (f"filter[reference_system__id]={other_system.pk}", 0)):
            with self.subTest(query=query):
                body = self._body(self.client.get(
                    f"{reverse(GET_MAP_PROBE_LIST)}?{query}"))

                self.assertEqual(
                    [entry["id"] for entry in body["data"]],
                    [str(configured.pk)] if expected else [])
