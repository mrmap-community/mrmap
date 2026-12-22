"""Saving proposed probe configurations without duplication (#743).

The assisted setup of the monitoring proposes existing probe
configurations of a service which the curator selects and saves into a
monitoring setting. The dialog saves them through the existing probe
endpoints, possibly repeatedly: reopening the dialog, saving twice or an
impatient double click must not fill the setting with identical probes,
while probes which differ in a parameter or in their targets stay
possible. The integrity answers which the serializer of
`registry/serializers/monitoring.py` gives are the specification of
these scenarios.
"""
import json
import threading
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connections
from django.db.models import Manager
from django.db.utils import DatabaseError
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django_celery_beat.models import IntervalSchedule
from registry.models.monitoring import (
    GetCapabilitiesProbe, GetMapProbe, WebFeatureServiceGetFeatureProbe,
    WebFeatureServiceMonitoringRun, WebFeatureServiceMonitoringSetting,
    WebMapServiceMonitoringRun, WebMapServiceMonitoringSetting)
from registry.models.service import (WebFeatureService,
                                     WebMapService)
from registry.serializers.monitoring import DUPLICATE_PROBE_CODE
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

JSONAPI = 'application/vnd.api+json'

#: the wms fixture services: the first carries the layers of the proposals,
#: the second carries the foreign layer which must never be accepted
WMS_ONE = "cd16cc1f-3abb-4625-bb96-fbe80dbe23e3"
WMS_TWO = "1b195589-dcfa-403f-9e66-e7e1c0a67024"

#: the wfs fixture services with the same division
WFS_ONE = "9cc4889d-0cd4-4c3b-8975-58de6d30db41"
WFS_TWO = "72bda0a1-a808-48ba-ab1d-bf03081263df"

LAYER_ONE = "16b93d90-6e2e-497a-b26d-cadbe60ab76e"
LAYER_TWO = "226e655b-b6cd-48a4-95e2-8bfe1c933790"
FOREIGN_LAYER = "05977f90-3bd9-4017-95e1-5252735d213f"

FEATURE_TYPE_ONE = "efba476a-d3ff-44f8-a0db-7f2c811f7247"
FOREIGN_FEATURE_TYPE = "9dfcdbf6-b735-41a3-b7f7-353a6344b134"

REFERENCE_SYSTEM = "1"


def probe_payload(probe_type, setting_type, setting_pk, attributes=None,
                  relationships=None):
    """One JSON:API document which proposes to create a probe."""
    return {
        "data": {
            "type": probe_type,
            "attributes": attributes or {},
            "relationships": {
                "setting": {
                    "data": {"type": setting_type, "id": str(setting_pk)},
                },
                **(relationships or {}),
            },
        },
    }


def getmap_payload(setting_pk, layers, attributes=None,
                   reference_system=None):
    relationships = {
        "layers": {
            "data": [
                {"type": "Layer", "id": str(pk)} for pk in layers],
        },
    }
    if reference_system is not None:
        relationships["referenceSystem"] = {
            "data": {"type": "ReferenceSystem", "id": str(reference_system)},
        }
    return probe_payload(
        "GetMapProbe", "WebMapServiceMonitoringSetting", setting_pk,
        attributes=attributes, relationships=relationships)


def getfeature_payload(setting_pk, feature_types, attributes=None):
    return probe_payload(
        "WebFeatureServiceGetFeatureProbe",
        "WebFeatureServiceMonitoringSetting", setting_pk,
        attributes=attributes,
        relationships={
            "featureTypes": {
                "data": [
                    {"type": "FeatureType", "id": str(pk)}
                    for pk in feature_types],
            },
        })


def getcapabilities_payload(setting_pk, attributes=None):
    return probe_payload(
        "GetCapabilitiesProbe", "WebMapServiceMonitoringSetting", setting_pk,
        attributes=attributes)


def move_payload(probe_pk, setting_pk):
    """One JSON:API PATCH document which moves a probe to another setting."""
    return {
        "data": {
            "type": "GetMapProbe",
            "id": str(probe_pk),
            "relationships": {
                "setting": {
                    "data": {
                        "type": "WebMapServiceMonitoringSetting",
                        "id": str(setting_pk),
                    },
                },
            },
        },
    }


def error_codes(response):
    return [error.get("code")
            for error in json.loads(response.content)["errors"]]


def raised_error_codes(error):
    """The codes of one raised DRF validation error, whatever its shape."""
    codes = []

    def walk(node):
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value)
        else:
            codes.append(getattr(node, "code", None))

    walk(error.detail)
    return codes


class ProbeIntegrityApiTest(TestCase):
    """The API answers which protect a setting from duplicated probes.

    Every scenario posts through the top level probe routes, where the
    setting is only a relation id of the payload - the route the assisted
    setup uses and the route which must answer the integrity decisions on
    its own, whatever the frontend filtered before.
    """

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_wfs.json', 'test_csw.json']

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="probe-integrity", password="test")
        get_user_model().objects.get_or_create(username="AnonymousUser")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.client.credentials(HTTP_ACCEPT=JSONAPI)
        self.interval = IntervalSchedule.objects.create(
            every=1, period='days')
        self.wms_one = WebMapService.objects.get(pk=WMS_ONE)
        self.wfs_one = WebFeatureService.objects.get(pk=WFS_ONE)
        # the dialog saves proposals into a setting which the curator has
        # not enabled yet; enabling is a separate decision (#743)
        self.setting = WebMapServiceMonitoringSetting.objects.create(
            service=self.wms_one, interval=self.interval, enabled=False)
        self.wfs_setting = WebFeatureServiceMonitoringSetting.objects.create(
            service=self.wfs_one, interval=self.interval, enabled=False)

    def post_getmap(self, layers, attributes=None, reference_system=None):
        return self.client.post(
            reverse(
                "registry:webmapservicemonitoring-getmap-probe-list"),
            getmap_payload(
                self.setting.pk, layers, attributes=attributes,
                reference_system=reference_system),
            format="vnd.api+json")

    # the creation which the dialog performs and its safety answers

    def test_a_proposed_getmap_probe_is_saved_with_its_layers(self):
        response = self.post_getmap([LAYER_ONE, LAYER_TWO])

        self.assertEqual(response.status_code, 201)
        probe = GetMapProbe.objects.get()
        self.assertEqual(probe.setting, self.setting)
        self.assertEqual(
            {layer.pk for layer in probe.layers.all()},
            {LAYER_ONE, LAYER_TWO})

    def test_saving_the_same_proposal_twice_creates_the_probe_once(self):
        self.assertEqual(self.post_getmap([LAYER_ONE]).status_code, 201)

        second = self.post_getmap([LAYER_ONE])

        self.assertEqual(second.status_code, 400)
        self.assertIn("duplicate_probe", error_codes(second))
        self.assertEqual(GetMapProbe.objects.count(), 1)

    def test_the_order_of_the_targets_is_no_difference(self):
        self.assertEqual(
            self.post_getmap([LAYER_ONE, LAYER_TWO]).status_code, 201)

        second = self.post_getmap([LAYER_TWO, LAYER_ONE])

        self.assertEqual(second.status_code, 400)
        self.assertIn("duplicate_probe", error_codes(second))
        self.assertEqual(GetMapProbe.objects.count(), 1)

    def test_a_probe_which_differs_in_its_parameters_stays_possible(self):
        self.assertEqual(self.post_getmap([LAYER_ONE]).status_code, 201)

        other_targets = self.post_getmap([LAYER_TWO])
        other_size = self.post_getmap(
            [LAYER_ONE], attributes={"width": 512})
        other_crs = self.post_getmap(
            [LAYER_ONE], reference_system=REFERENCE_SYSTEM)

        self.assertEqual(other_targets.status_code, 201)
        self.assertEqual(other_size.status_code, 201)
        self.assertEqual(other_crs.status_code, 201)
        # the baseline plus the three differing variants
        self.assertEqual(GetMapProbe.objects.count(), 4)

    def test_an_omitted_parameter_equals_the_default_of_the_model(self):
        """A proposal which omits what the model would default anyway
        proposes the identical probe."""
        self.assertEqual(
            self.post_getmap(
                [LAYER_ONE], attributes={"height": 256, "width": 256})
            .status_code, 201)

        omitted = self.post_getmap([LAYER_ONE])

        self.assertEqual(omitted.status_code, 400)
        self.assertIn("duplicate_probe", error_codes(omitted))

    def test_a_getcapabilities_probe_is_identified_by_its_parameters(self):
        url = reverse(
            "registry:webmapservicemonitoring-getcapabilities-probe-list")

        first = self.client.post(
            url, getcapabilities_payload(self.setting.pk, {"timeout": 30}),
            format="vnd.api+json")
        twice = self.client.post(
            url, getcapabilities_payload(self.setting.pk, {"timeout": 30}),
            format="vnd.api+json")
        other = self.client.post(
            url, getcapabilities_payload(self.setting.pk, {"timeout": 60}),
            format="vnd.api+json")

        self.assertEqual(first.status_code, 201)
        self.assertEqual(twice.status_code, 400)
        self.assertIn("duplicate_probe", error_codes(twice))
        self.assertEqual(other.status_code, 201)
        self.assertEqual(GetCapabilitiesProbe.objects.count(), 2)

    def test_a_getfeature_probe_is_saved_and_duplicated_by_its_targets(self):
        url = reverse(
            "registry:webfeatureservicemonitoring-getfeature-probe-list")

        def post():
            return self.client.post(
                url, getfeature_payload(self.wfs_setting.pk,
                                        [FEATURE_TYPE_ONE]),
                format="vnd.api+json")

        self.assertEqual(post().status_code, 201)

        second = post()

        self.assertEqual(second.status_code, 400)
        self.assertIn("duplicate_probe", error_codes(second))
        self.assertEqual(WebFeatureServiceGetFeatureProbe.objects.count(), 1)

    # the targets must belong to the service of the setting

    def test_a_layer_of_a_foreign_service_is_never_saved(self):
        response = self.post_getmap([FOREIGN_LAYER])

        self.assertEqual(response.status_code, 400)
        body = json.loads(response.content)
        self.assertEqual(body["errors"][0]["code"], "invalid")
        self.assertIn(
            "layers", body["errors"][0]["source"]["pointer"])
        self.assertEqual(GetMapProbe.objects.count(), 0)

    def test_a_mixed_selection_is_refused_as_a_whole(self):
        response = self.post_getmap([LAYER_ONE, FOREIGN_LAYER])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(GetMapProbe.objects.count(), 0)

    def test_a_feature_type_of_a_foreign_service_is_never_saved(self):
        url = reverse(
            "registry:webfeatureservicemonitoring-getfeature-probe-list")

        response = self.client.post(
            url,
            getfeature_payload(self.wfs_setting.pk, [FOREIGN_FEATURE_TYPE]),
            format="vnd.api+json")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            WebFeatureServiceGetFeatureProbe.objects.count(), 0)

    # a probe may move only into a setting which monitors the same service

    def test_a_probe_may_move_between_settings_of_the_same_service(self):
        self.assertEqual(self.post_getmap([LAYER_ONE]).status_code, 201)
        probe = GetMapProbe.objects.get()
        other = WebMapServiceMonitoringSetting.objects.create(
            service=self.wms_one, interval=self.interval, enabled=False)

        response = self.client.patch(
            reverse(
                "registry:webmapservicemonitoring-getmap-probe-detail",
                kwargs={"pk": str(probe.pk)}),
            move_payload(probe.pk, other.pk),
            format="vnd.api+json")

        self.assertEqual(response.status_code, 200)
        probe.refresh_from_db()
        self.assertEqual(probe.setting, other)
        self.assertEqual(
            [layer.pk for layer in probe.layers.all()], [LAYER_ONE])

    def test_a_probe_cannot_move_into_a_setting_of_another_service(self):
        self.assertEqual(self.post_getmap([LAYER_ONE]).status_code, 201)
        probe = GetMapProbe.objects.get()
        foreign = WebMapServiceMonitoringSetting.objects.create(
            service=WebMapService.objects.get(pk=WMS_TWO),
            interval=self.interval, enabled=False)

        response = self.client.patch(
            reverse(
                "registry:webmapservicemonitoring-getmap-probe-detail",
                kwargs={"pk": str(probe.pk)}),
            move_payload(probe.pk, foreign.pk),
            format="vnd.api+json")

        self.assertEqual(response.status_code, 400)
        self.assertIn(
            "layers",
            json.loads(response.content)["errors"][0]["source"]["pointer"])
        probe.refresh_from_db()
        self.assertEqual(probe.setting, self.setting)

    # the probe endpoints never touch the schedule nor the runs

    def test_saving_probes_never_enables_the_setting_or_creates_a_run(self):
        self.assertFalse(self.setting.enabled)

        self.assertEqual(self.post_getmap([LAYER_ONE]).status_code, 201)

        self.setting.refresh_from_db()
        self.assertFalse(self.setting.enabled)
        self.assertEqual(WebMapServiceMonitoringRun.objects.count(), 0)
        self.assertEqual(WebFeatureServiceMonitoringRun.objects.count(), 0)

    # the permissions of the endpoints stay authoritative

    def test_an_unauthorized_user_cannot_save_a_probe(self):
        stranger = get_user_model().objects.create_user(
            username="probe-stranger", password="test")
        self.client.force_authenticate(stranger)

        response = self.post_getmap([LAYER_ONE])

        self.assertEqual(response.status_code, 403)
        self.assertEqual(GetMapProbe.objects.count(), 0)

    def test_an_anonymous_request_cannot_save_a_probe(self):
        self.client.force_authenticate(None)

        response = self.post_getmap([LAYER_ONE])

        self.assertIn(response.status_code, (401, 403))
        self.assertEqual(GetMapProbe.objects.count(), 0)

    def test_a_user_with_the_add_permission_may_save_a_probe(self):
        curator = get_user_model().objects.create_user(
            username="probe-curator", password="test")
        curator.user_permissions.add(Permission.objects.get(
            codename="add_getmapprobe",
            content_type=ContentType.objects.get_for_model(GetMapProbe)))
        self.client.force_authenticate(curator)

        response = self.post_getmap([LAYER_ONE])

        self.assertEqual(response.status_code, 201)
        self.assertEqual(GetMapProbe.objects.count(), 1)

    def test_the_nested_routes_of_a_setting_answer_probes_read_only(self):
        """Probes are created through the top level routes only; the
        nested routes of the setting list them."""
        response = self.client.post(
            reverse(
                "registry:webmapservicemonitoringsetting-getmap-probes-list",
                kwargs={"parent_lookup_setting": str(self.setting.pk)}),
            getmap_payload(self.setting.pk, [LAYER_ONE]),
            format="vnd.api+json")

        self.assertEqual(response.status_code, 405)
        self.assertEqual(GetMapProbe.objects.count(), 0)


class ProbeWriteAtomicityTest(TestCase):
    """A failed write of the targets leaves no partial probe behind.

    The duplicate answer trusts the stored probes to be complete; a
    setting which half-holds a probe would hide it from a later save of
    the same proposal. The failure of the target write is simulated at
    the database boundary because the serializer must survive whatever
    the database answers there.
    """

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_wfs.json', 'test_csw.json']

    def setUp(self):
        self.interval = IntervalSchedule.objects.create(
            every=1, period='days')
        self.wms_one = WebMapService.objects.get(pk=WMS_ONE)
        self.setting = WebMapServiceMonitoringSetting.objects.create(
            service=self.wms_one, interval=self.interval)

    def test_a_failed_target_write_rolls_the_probe_back(self):
        from registry.serializers.monitoring import GetMapProbeSerializer

        serializer = GetMapProbeSerializer(data={
            "setting": self.setting.pk,
            "layers": [LAYER_ONE],
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)

        with mock.patch.object(
                Manager, "bulk_create", side_effect=DatabaseError):
            with self.assertRaises(DatabaseError):
                serializer.save()

        self.assertEqual(GetMapProbe.objects.count(), 0)

        probe = serializer.save()
        self.assertEqual(
            [layer.pk for layer in probe.layers.all()], [LAYER_ONE])


class ConcurrentProbeSubmissionTest(TransactionTestCase):
    """Two simultaneous submissions of one proposal store the probe once.

    The duplicate answer compares the proposal with the stored probes;
    two submissions which both look before either writes both see an
    empty setting and both pass. Only the serialization of check and
    write on the row of the setting makes the second one read back the
    probe of the first (#743). The writes of the threads must be real
    commits, so this runs outside a test transaction.
    """

    fixtures = ['test_users.json', 'test_keywords.json', 'test_crs.json',
                'test_wms.json', 'test_wfs.json', 'test_csw.json']

    def setUp(self):
        self.interval = IntervalSchedule.objects.create(
            every=1, period='days')
        self.wms_one = WebMapService.objects.get(pk=WMS_ONE)
        self.setting = WebMapServiceMonitoringSetting.objects.create(
            service=self.wms_one, interval=self.interval, enabled=False)

    def test_two_concurrent_saves_of_one_proposal_store_the_probe_once(self):
        from registry.serializers.monitoring import GetMapProbeSerializer

        barrier = threading.Barrier(2, timeout=30)
        outcomes = {}

        def submit(index):
            try:
                serializer = GetMapProbeSerializer(data={
                    "setting": self.setting.pk,
                    "layers": [LAYER_ONE],
                })
                if not serializer.is_valid():
                    outcomes[index] = serializer.errors
                    return
                # both threads validate before either writes: the check
                # must not trust the moment of its own reading
                barrier.wait()
                try:
                    serializer.save()
                    outcomes[index] = "saved"
                except ValidationError as error:
                    outcomes[index] = error
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=submit, args=(index,))
            for index in (0, 1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        self.assertEqual(len(outcomes), 2, outcomes)
        self.assertEqual(GetMapProbe.objects.count(), 1)
        saved = [index for index, outcome in outcomes.items()
                 if outcome == "saved"]
        refused = [
            index for index, outcome in outcomes.items()
            if isinstance(outcome, ValidationError)
            and DUPLICATE_PROBE_CODE in raised_error_codes(outcome)]
        self.assertEqual(len(saved), 1, outcomes)
        self.assertEqual(len(refused), 1, outcomes)
