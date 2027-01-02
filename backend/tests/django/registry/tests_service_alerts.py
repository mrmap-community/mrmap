"""Tests the alerts which the resources of the services answer.

An alert is not stored as a decision but derived from the runs and jobs of a
service, so every test creates the state behind an alert and asks the queryset
or the endpoint of that service for the alerts it has to answer. Because the
alerts are attributes of a service, they are asked for like any other
attribute: with the fields of a request, a filter of it or its sort.

The cross-service endpoint answers the stored rows of the alerts (#1030), so
its tests refresh the rows after creating the state - the same refresh which
the beat schedule and the invalidations run in a deployment.
"""
import json
import math
import os
import re
from contextlib import contextmanager
from datetime import datetime, timedelta
from time import perf_counter
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import (RequestFactory, SimpleTestCase, TestCase,
                         TransactionTestCase)
from django.test.utils import CaptureQueriesContext, override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_celery_beat.models import CrontabSchedule
from registry.enums.harvesting import (HarvestingPhaseEnum as Phase,
                                       LogKindEnum, LogLevelEnum)
from registry.enums.update import UpdateJobStatusEnum as JobState
from registry.models.harvest import (HarvestingJob, HarvestingLog,
                                     TemporaryMdMetadataFile)
from registry.models.monitoring import (GetCapabilitiesProbeResult,
                                        WebMapServiceMonitoringRun,
                                        WebMapServiceMonitoringSetting)
from registry.models.service import CatalogueService, WebMapService
from registry.models.update import (CatalogueServiceUpdateJob,
                                    WebMapServiceUpdateJob)
from registry.querys.alerts import (ALERT_ATTRIBUTES,
                                    alert_annotation_names, alerts_requested,
                                    refresh_service_alerts)
from rest_framework.request import Request
from rest_framework.test import APIClient
from tests.django.sql_guard import SqlGuardMixin

JSONAPI = "application/vnd.api+json"
WMS_ONE = "cd16cc1f-3abb-4625-bb96-fbe80dbe23e3"
WMS_TWO = "1b195589-dcfa-403f-9e66-e7e1c0a67024"
CSW_ONE = "9cc4889d-0cd4-4c3b-8975-58de6d30db41"
MONITORED_URI = "https://www.example.de/wms"

#: the resources which answer the alerts of the services of a deployment
SERVICE_ROUTE = {
    WebMapService: "registry:wms-list",
    CatalogueService: "registry:csw-list",
}


class ServiceAlertsMixin:
    """The states which the alerts of a service are derived from.

    The runs and jobs of a service are the only data an alert is made of, so
    this creates them and reads the alerts of a service the way the api of its
    kind does.
    """

    fixtures = ["test_users.json", "test_keywords.json", "test_crs.json",
                "test_wms.json", "test_csw.json"]

    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            username="alerts", password="test")
        self.user = get_user_model().objects.get(username="User2")
        self.client = self.client_for(self.admin)
        self.user_client = self.client_for(self.user)
        self.wms_one = WebMapService.objects.get(pk=WMS_ONE)
        self.wms_two = WebMapService.objects.get(pk=WMS_TWO)
        self.csw = CatalogueService.objects.get(pk=CSW_ONE)
        self.crontab = CrontabSchedule.objects.create(
            minute="*", hour="*", day_of_week="*", day_of_month="*",
            month_of_year="*", timezone="UTC")
        # The crontab above fires every minute and no beat dispatches the
        # settings of these tests, so a setting is overdue 60 seconds after it
        # was created - while the test which created it still runs. The moment
        # every refresh of this test decides its schedules at, see
        # `refresh_alerts()` (#1186).
        self.schedule_moment = now()

    def refresh_alerts(self):
        """Rewrite the stored rows with the schedules decided at one moment.

        The rows of the schedules are decided against the wall clock:
        `run_overdue()` compares the next run a setting is expected at against
        `timezone.now()`, and a setting of these tests was never dispatched, so
        its next run is decided from the moment it was created. Left to the
        clock, two refreshes of one state answer another rows as soon as a
        minute boundary passes in between - the flake of #1186, which bit the
        parity test below and the counts of the queue. Held to the moment the
        test began, the refresh answers the same rows however long the test
        runs: a setting created afterwards is not due yet at that moment, while
        a test which wants an overdue setting still answers one, because it
        states its lateness with a `last_run_at` an hour before.

        Returns:
            int: the amount of rows the refresh wrote
        """
        # Only `timezone.now()` is held, which is the clock the rule of the
        # schedules asks; the runs and jobs of a test keep naming the moments
        # the test gave them.
        with patch("django.utils.timezone.now",
                   return_value=self.schedule_moment):
            return refresh_service_alerts()

    @staticmethod
    def client_for(user):
        """A client which asks the api as the given user

        Args:
            user: the user the api answers

        Returns:
            APIClient: a client which asks as that user
        """
        client = APIClient()
        client.force_authenticate(user)
        # without an explicit accept the browsable api renderer is used
        client.credentials(HTTP_ACCEPT=JSONAPI)
        return client

    @staticmethod
    def alerts(service):
        """The row of a service with its alerts annotated

        Args:
            service: the service to read the alerts of

        Returns:
            the row of the service with the alerts annotated
        """
        return type(service).objects.with_alert_information().get(
            pk=service.pk)

    def monitoring_setting(self, service):
        """Create the schedule which monitors a service"""
        return WebMapServiceMonitoringSetting.objects.create(
            service=service, crontab=self.crontab)

    def monitoring_run(self, setting, passed, hours_ago=1):
        """Create a run of a monitoring setting which did or did not pass"""
        run = WebMapServiceMonitoringRun.objects.create(
            setting=setting, date_created=now() - timedelta(hours=hours_ago))
        GetCapabilitiesProbeResult.objects.create(
            run=run, monitored_uri=MONITORED_URI,
            check_response_is_valid_xml_success=passed,
            check_response_is_valid_xml_message="xml" if passed else "no xml",
            check_response_does_contain_success=True,
            check_response_does_not_contain_success=True)
        return run

    def update_job(self, service, state, **kwargs):
        """Create an update job of a service which is in the given state"""
        return WebMapServiceUpdateJob.objects.create(
            service=service, status=JobState(state), **kwargs)

    def harvesting_job(self, service=None, phase=Phase.COMPLETED,
                       import_errors=0, hours_ago=1, short_pages=0,
                       took=timedelta(0)):
        """Create the last harvesting run of a catalogue

        Args:
            service: the catalogue the run belongs to
            phase: the phase the run is in
            import_errors: how many records of the run could not be imported
            hours_ago: how long ago the run ended
            short_pages: how many pages of the run stayed short
            took: how long the run took, which is the duration a schedule of the
                catalogue is compared to (#693)
        """
        happened = now() - timedelta(hours=hours_ago)
        job = HarvestingJob.objects.create(
            service=service or self.csw,
            date_created=happened - took, done_at=happened,
            total_records=max(import_errors, 1), phase=Phase(phase))
        for number in range(import_errors):
            TemporaryMdMetadataFile.objects.create(
                job=job, has_import_error=True, import_error="no record",
                md_metadata_file=SimpleUploadedFile(
                    f"record_{number}.xml", b"<record/>"))
        for number in range(short_pages):
            # the trace a page leaves which did not deliver the records it was asked
            # for - see HarvestingJob.log_missing_records
            job.log(
                description=f"0<{number + 1}",
                level=LogLevelEnum.WARNING.value,
                kind=LogKindEnum.COUNT_MISSMATCH.value)
        return job


class ServiceAlertsQueryTest(ServiceAlertsMixin, TestCase):
    """Tests the annotations which answer the alerts of the services.

    These annotations are the only place which decides whether a service needs
    attention, so every state behind an alert is asked of the queryset of its
    kind of service here - the endpoints only answer what this annotates.
    """

    def test_a_service_without_a_run_and_a_job_needs_no_attention(self):
        alerts = self.alerts(self.wms_one)
        self.assertFalse(alerts.has_alert)
        self.assertFalse(alerts.monitoring_failed)
        self.assertIsNone(alerts.monitoring_failed_at)
        self.assertIsNone(alerts.monitoring_failed_run)
        self.assertFalse(alerts.update_review_required)
        self.assertIsNone(alerts.update_review_required_at)
        self.assertIsNone(alerts.update_review_job)
        self.assertFalse(alerts.update_failed)
        self.assertIsNone(alerts.update_failed_at)
        self.assertIsNone(alerts.update_failed_job)

    def test_the_run_which_failed_is_answered_behind_the_alert(self):
        """An alert names the run a client has to look at"""
        run = self.monitoring_run(self.monitoring_setting(self.wms_one), False)
        self.assertEqual(
            self.alerts(self.wms_one).monitoring_failed_run, run.pk)
        # a service which is healthy again answers nothing behind its alert
        self.monitoring_run(
            self.monitoring_setting(self.wms_one), True, hours_ago=0)
        self.assertIsNone(
            self.alerts(self.wms_one).monitoring_failed_run)

    def test_the_job_which_failed_is_answered_behind_the_alert(self):
        failed = self.update_job(self.wms_one, JobState.ERROR, done_at=now())
        self.assertEqual(
            self.alerts(self.wms_one).update_failed_job, failed.pk)

    def test_the_job_which_waits_for_a_review_is_answered_behind_the_alert(
            self):
        waiting = self.update_job(self.wms_one, JobState.REVIEW_REQUIRED)
        self.assertEqual(
            self.alerts(self.wms_one).update_review_job, waiting.pk)
        waiting.finish(JobState.UPDATED)
        self.assertIsNone(self.alerts(self.wms_one).update_review_job)

    def test_a_dangling_candidate_waits_without_a_job_to_decide_about(self):
        """The decision of a candidate is asked at the service and not at a job"""
        WebMapService.objects.create(
            title="Candidate", service_url=self.wms_one.service_url,
            version=self.wms_one.version, origin=self.wms_one.origin,
            update_candidate_of=self.wms_one,
            metadata_contact=self.wms_one.metadata_contact,
            service_contact=self.wms_one.service_contact)
        alerts = self.alerts(self.wms_one)
        self.assertTrue(alerts.update_review_required)
        self.assertIsNone(alerts.update_review_job)

    def test_a_failing_monitoring_run_needs_attention(self):
        run = self.monitoring_run(self.monitoring_setting(self.wms_one), False)
        alerts = self.alerts(self.wms_one)
        self.assertTrue(alerts.monitoring_failed)
        self.assertTrue(alerts.has_alert)
        self.assertEqual(alerts.monitoring_failed_at, run.date_done)

    def test_only_the_newest_run_of_a_service_decides_its_monitoring(self):
        """A service is healthy again as soon as its newest run passes"""
        setting = self.monitoring_setting(self.wms_one)
        self.monitoring_run(setting, False, hours_ago=3)
        self.monitoring_run(setting, True, hours_ago=1)
        self.assertFalse(self.alerts(self.wms_one).has_alert)
        self.monitoring_run(setting, False, hours_ago=0)
        self.assertTrue(self.alerts(self.wms_one).monitoring_failed)

    def test_a_failing_update_needs_attention(self):
        self.update_job(self.wms_one, JobState.ERROR, done_at=now())
        alerts = self.alerts(self.wms_one)
        self.assertTrue(alerts.update_failed)
        self.assertTrue(alerts.has_alert)
        self.assertIsNotNone(alerts.update_failed_at)

    def test_only_the_newest_update_job_decides_the_update(self):
        """The service answers the state of its newest job and not of an old one"""
        failed = self.update_job(self.wms_one, JobState.ERROR, done_at=now())
        self.update_job(self.wms_one, JobState.WAITING_FOR_PROCESSING)
        # both jobs are created within the same microsecond, so the older one is
        # moved back in time to answer which of them is the newest
        WebMapServiceUpdateJob.objects.filter(pk=failed.pk).update(
            date_created=now() - timedelta(hours=1))
        alerts = self.alerts(self.wms_one)
        self.assertFalse(alerts.update_failed)
        self.assertIsNone(alerts.update_failed_at)
        self.assertFalse(alerts.has_alert)

    def test_an_update_which_waits_for_a_review_needs_attention(self):
        job = self.update_job(self.wms_one, JobState.REVIEW_REQUIRED)
        alerts = self.alerts(self.wms_one)
        self.assertTrue(alerts.update_review_required)
        self.assertIsNotNone(alerts.update_review_required_at)
        self.assertTrue(alerts.has_alert)
        # a service which is decided about does not answer the alert again
        job.finish(JobState.UPDATED)
        alerts = self.alerts(self.wms_one)
        self.assertFalse(alerts.update_review_required)
        self.assertIsNone(alerts.update_review_required_at)

    def test_an_update_which_is_still_running_needs_no_attention(self):
        self.update_job(self.wms_one, JobState.WAITING_FOR_PROCESSING)
        self.assertFalse(self.alerts(self.wms_one).has_alert)

    def test_an_aborted_harvesting_needs_attention(self):
        self.harvesting_job(phase=Phase.ABORTED)
        alerts = self.alerts(self.csw)
        self.assertTrue(alerts.harvest_aborted)
        self.assertFalse(alerts.harvest_incomplete)
        self.assertTrue(alerts.has_alert)
        self.assertIsNotNone(alerts.harvest_failed_at)

    def test_the_records_a_harvesting_left_behind_need_attention(self):
        self.harvesting_job(import_errors=2)
        alerts = self.alerts(self.csw)
        self.assertTrue(alerts.harvest_incomplete)
        self.assertFalse(alerts.harvest_aborted)
        self.assertTrue(alerts.has_alert)

    def test_a_harvesting_whose_pages_stayed_short_needs_attention(self):
        """A page which the catalogue refused or answered short leaves records missing, which is
        as little a complete snapshot as a record which broke on import (#690)"""
        self.harvesting_job(short_pages=1)
        alerts = self.alerts(self.csw)
        self.assertTrue(alerts.harvest_incomplete)
        self.assertFalse(alerts.harvest_aborted)
        self.assertTrue(alerts.has_alert)
        self.assertIsNotNone(alerts.harvest_failed_at)

    def test_the_short_harvesting_is_answered_as_the_deciding_job(self):
        """The alert links to the run which decided about it, and only as long as it is the
        newest one of the catalogue"""
        short = self.harvesting_job(short_pages=1)
        self.assertEqual(self.alerts(self.csw).harvest_job, short.pk)
        # a harvesting which came back complete answers nothing behind the alert
        self.harvesting_job(hours_ago=0)
        self.assertIsNone(self.alerts(self.csw).harvest_job)

    def test_the_harvesting_which_left_a_state_behind_is_answered(self):
        """The harvesting of a catalogue is answered as the job which ran"""
        aborted = self.harvesting_job(phase=Phase.ABORTED)
        self.assertEqual(self.alerts(self.csw).harvest_job, aborted.pk)
        # a harvesting which is done again answers nothing behind the alert
        self.harvesting_job(hours_ago=0)
        self.assertIsNone(self.alerts(self.csw).harvest_job)

    def test_a_harvesting_which_left_nothing_behind_needs_no_attention(self):
        self.harvesting_job()
        self.assertFalse(self.alerts(self.csw).has_alert)

    def test_files_which_imported_and_logs_of_another_kind_are_no_incomplete(self):
        """Neither of the two existence probes asks "did the job leave any-
        thing", it asks about failed imports and short pages (#1426)

        A file which stays behind without an import error, and a log line of
        another kind, belong to the archive of the run and not to its alert.
        """
        job = self.harvesting_job()
        TemporaryMdMetadataFile.objects.create(
            job=job, md_metadata_file=SimpleUploadedFile(
                "clean.xml", b"<record/>"))
        job.log(description="a page the catalogue refused",
                level=LogLevelEnum.WARNING.value,
                kind=LogKindEnum.REMOTE_ERROR.value)
        alerts = self.alerts(self.csw)
        self.assertFalse(alerts.harvest_incomplete)
        self.assertFalse(alerts.has_alert)

    def test_only_the_newest_harvesting_of_a_catalogue_decides(self):
        self.harvesting_job(phase=Phase.ABORTED, hours_ago=3)
        self.harvesting_job(hours_ago=1)
        self.assertFalse(self.alerts(self.csw).has_alert)

    def test_a_map_service_does_not_answer_the_state_of_a_harvesting(self):
        """Only the records of a catalogue are pulled by a harvesting job"""
        alerts = self.alerts(self.wms_one)
        self.assertFalse(hasattr(alerts, "harvest_aborted"))
        self.assertFalse(hasattr(alerts, "harvest_failed_at"))

    def test_a_service_does_not_answer_the_alerts_of_another_service(self):
        self.monitoring_run(self.monitoring_setting(self.wms_one), False)
        self.assertTrue(self.alerts(self.wms_one).has_alert)
        self.assertFalse(self.alerts(self.wms_two).has_alert)


class ServiceAlertsApiTest(ServiceAlertsMixin, TestCase):
    """Tests the alerts which the endpoints of the services answer.

    An alert is answered as an attribute of a service, which means that a client
    asks for it with the fields, the filters and the sort of a request - and that
    it is answered read only, like every attribute which the queries of a service
    answer instead of a column of a table.
    """

    def services(self, service_type, client=None, **query):
        """The services which the endpoint of their kind answers

        Args:
            service_type: the kind of service to ask for
            client: the client which asks, the admin asks per default
            **query: the query parameters of the request

        Returns:
            dict: the answered attributes of the services by their id
        """
        response = (client or self.client).get(
            reverse(SERVICE_ROUTE[service_type]), query)
        self.assertEqual(response.status_code, 200, response.content)
        return {
            resource["id"]: resource["attributes"]
            for resource in response.json()["data"]}

    def references(self, service_type, **query):
        """The answered relationships of the services of one kind

        Args:
            service_type: the kind of service to ask for
            **query: the query parameters of the request

        Returns:
            dict: the answered relationships of the services by their id
        """
        response = self.client.get(
            reverse(SERVICE_ROUTE[service_type]), query)
        self.assertEqual(response.status_code, 200, response.content)
        return {
            resource["id"]: resource.get("relationships", {})
            for resource in response.json()["data"]}

    def test_the_attributes_of_a_service_answer_its_alerts(self):
        self.monitoring_run(self.monitoring_setting(self.wms_one), False)
        answered = self.services(
            WebMapService,
            **{"fields[WebMapService]":
               "title,has_alert,monitoring_failed,monitoring_failed_at,"
               "update_review_required"})
        self.assertTrue(answered[WMS_ONE]["hasAlert"])
        self.assertTrue(answered[WMS_ONE]["monitoringFailed"])
        self.assertIsNotNone(answered[WMS_ONE]["monitoringFailedAt"])
        self.assertFalse(answered[WMS_ONE]["updateReviewRequired"])
        # the service which needs nothing to do answers nothing as an alert
        self.assertFalse(answered[WMS_TWO]["hasAlert"])

    def test_a_list_which_names_nothing_does_not_answer_the_alerts(self):
        """The list of a kind does not pay for alerts nobody reads

        The alerts are answered by a subquery per attribute, so a list which
        names none of them - and filters and sorts by none - must not pay for
        them, while the detail of a service still answers all of its
        attributes to a client which names none.
        """
        self.monitoring_run(self.monitoring_setting(self.wms_one), False)
        answered = self.services(WebMapService)
        self.assertNotIn("hasAlert", answered[WMS_ONE])
        self.assertNotIn("monitoringFailed", answered[WMS_ONE])
        # the list still answers the alerts which it names, filters or sorts
        named = self.services(
            WebMapService, **{"fields[WebMapService]": "title,has_alert"})
        self.assertTrue(named[WMS_ONE]["hasAlert"])
        detail = self.client.get(
            reverse("registry:wms-detail", kwargs={"pk": WMS_ONE}),
            HTTP_ACCEPT=JSONAPI)
        self.assertEqual(detail.status_code, 200, detail.content)
        self.assertTrue(
            detail.json()["data"]["attributes"]["hasAlert"])

    def test_the_alerts_of_a_service_are_answered_with_its_other_attributes(
            self):
        """A client which asks for single fields gets the alerts it asks for

        The fields of a sparse request are named as the database names them,
        which is what the clients of this deployment do - the frontend asks for
        `string_representation` and `total_records` - and the request is answered
        with the names the api gives the attributes.
        """
        self.update_job(self.wms_one, JobState.REVIEW_REQUIRED)
        answered = self.services(
            WebMapService,
            **{"fields[WebMapService]": "title,has_alert,update_review_required"})
        self.assertEqual(
            sorted(answered[WMS_ONE]),
            ["hasAlert", "title", "updateReviewRequired"])
        self.assertTrue(answered[WMS_ONE]["updateReviewRequired"])

    def test_the_services_which_need_attention_can_be_filtered(self):
        self.monitoring_run(self.monitoring_setting(self.wms_one), False)
        # `filter[hasAlert]` narrows by the stored rows of the alerts (#1824),
        # which the periodic refresh writes - the same rows the cross-service
        # endpoint of the alerts answers.
        self.refresh_alerts()
        answered = self.services(
            WebMapService, **{"filter[hasAlert]": "true"})
        self.assertEqual(sorted(answered), [WMS_ONE])
        healthy = self.services(
            WebMapService, **{"filter[monitoringFailed]": "false"})
        self.assertEqual(sorted(healthy), [WMS_TWO])

    def test_the_services_which_need_attention_can_be_sorted(self):
        for wms, hours_ago in ((self.wms_one, 3), (self.wms_two, 1)):
            self.monitoring_run(
                self.monitoring_setting(wms), False, hours_ago)
        answered = self.services(WebMapService, **{"sort": "-monitoringFailedAt"})
        self.assertEqual(list(answered), [WMS_TWO, WMS_ONE])

    def test_a_catalogue_answers_the_state_of_its_harvesting(self):
        self.harvesting_job(import_errors=1)
        answered = self.services(
            CatalogueService,
            **{"fields[CatalogueService]": "title,has_alert,harvest_incomplete"})
        self.assertTrue(answered[CSW_ONE]["harvestIncomplete"])
        self.assertTrue(answered[CSW_ONE]["hasAlert"])
        self.assertIsNotNone(self.references(
            CatalogueService,
            **{"fields[CatalogueService]": "harvest_job"}
        )[CSW_ONE]["harvestJob"]["data"])

    def test_the_alerts_answer_the_record_which_decided_them(self):
        """An alert names the run or job a client has to look at

        The reference is answered as a relationship to the record behind the
        alert, so that a client reads that record at the endpoint of its own
        kind, and a client which may not read it is answered nothing but the
        alert of its own service.
        """
        run = self.monitoring_run(self.monitoring_setting(self.wms_one), False)
        waiting = self.update_job(self.wms_one, JobState.REVIEW_REQUIRED)
        references = self.references(
            WebMapService,
            **{"fields[WebMapService]":
               "monitoring_failed_run,update_review_job,update_failed_job"})
        self.assertEqual(
            references[WMS_ONE]["monitoringFailedRun"]["data"],
            {"type": "WebMapServiceMonitoringRun", "id": str(run.pk)})
        self.assertEqual(
            references[WMS_ONE]["updateReviewJob"]["data"],
            {"type": "WebMapServiceUpdateJob", "id": str(waiting.pk)})
        # an alert which the service does not answer references no record
        self.assertIsNone(references[WMS_ONE]["updateFailedJob"]["data"])
        # a kind of service which has no harvesting answers no reference of it
        self.assertNotIn("harvestJob", references[WMS_ONE])

    def test_a_catalogue_answers_the_harvesting_behind_its_alert(self):
        job = self.harvesting_job(import_errors=1)
        self.assertEqual(
            self.references(
                CatalogueService,
                **{"fields[CatalogueService]": "harvest_job"}
            )[CSW_ONE]["harvestJob"]["data"],
            {"type": "HarvestingJob", "id": str(job.pk)})

    def test_the_alerts_of_a_service_cannot_be_written(self):
        self.monitoring_run(self.monitoring_setting(self.wms_one), False)
        # an alert always tells about the service it belongs to, so it is answered
        # read only to every client which may read that service - and no client
        # writes an alert, because the queries of the service answer it
        answered = self.services(
            WebMapService, client=self.user_client,
            **{"fields[WebMapService]": "title,has_alert"})
        self.assertEqual(sorted(answered), sorted([WMS_ONE, WMS_TWO]))
        self.assertTrue(answered[WMS_ONE]["hasAlert"])
        self.assertFalse(answered[WMS_TWO]["hasAlert"])

        response = self.client.patch(
            reverse("registry:wms-detail", kwargs={"pk": WMS_ONE}),
            json.dumps({
                "data": {"id": WMS_ONE, "type": "WebMapService",
                         "attributes": {"monitoringFailed": False}}}),
            content_type=JSONAPI)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(self.alerts(self.wms_one).monitoring_failed)


class AlertsRequestedTest(SimpleTestCase):
    """Tests which requests of a service want its alerts annotated.

    The alerts of a service are answered by a subquery per attribute, so they are
    only added to a query which asks for them. A request which does not want them
    must not pay for them.
    """

    def requested(self, list_view=False, **query):
        """Whether the alerts of a map service have to be annotated

        Args:
            list_view (bool): whether the request answers a list of services
            **query: the query parameters of the request

        Returns:
            bool: True if the request asks for the alerts
        """
        request = RequestFactory().get("/api/registry/wms/", query)
        return alerts_requested(
            request, "WebMapService", ALERT_ATTRIBUTES, list_view=list_view)

    def test_the_detail_of_a_service_wants_the_alerts(self):
        self.assertTrue(self.requested())
        self.assertTrue(self.requested(**{"sort": "title"}))

    def test_a_list_which_names_nothing_does_not_want_the_alerts(self):
        """The list of a resource answers what it names, not everything"""
        self.assertFalse(self.requested(list_view=True))
        # filters and sorts name the alerts regardless of the sparse fields
        self.assertTrue(
            self.requested(list_view=True, **{"filter[hasAlert]": "true"}))
        self.assertTrue(
            self.requested(list_view=True, **{"sort": "-monitoringFailedAt"}))

    def test_a_sparse_fieldset_without_alerts_does_not_want_them(self):
        self.assertFalse(
            self.requested(**{"fields[WebMapService]": "title,hits"}))
        self.assertFalse(
            self.requested(list_view=True,
                           **{"fields[WebMapService]": "title,hits"}))

    def test_a_sparse_fieldset_with_an_alert_wants_them(self):
        self.assertTrue(
            self.requested(**{"fields[WebMapService]": "title,hasAlert"}))
        # a client names the fields it wants as the api names them, but a request
        # may also name them as the database does
        self.assertTrue(
            self.requested(**{"fields[WebMapService]": "has_alert"}))

    def test_a_filter_or_a_sort_by_an_alert_wants_them(self):
        self.assertTrue(self.requested(
            **{"fields[WebMapService]": "title", "filter[hasAlert]": "true"}))
        self.assertTrue(self.requested(
            **{"fields[WebMapService]": "title",
               "sort": "-monitoringFailedAt"}))

    def test_the_reference_of_a_run_or_job_wants_the_alerts(self):
        """A client which asks which run decided an alert wants the alerts"""
        self.assertTrue(
            self.requested(**{"fields[WebMapService]": "monitoring_failed_run"}))
        self.assertTrue(
            self.requested(**{"fields[WebMapService]": "updateFailedJob"}))


class CrossServiceAlertsApiTest(ServiceAlertsMixin, TestCase):
    fixtures = ServiceAlertsMixin.fixtures + ["test_wfs.json"]

    def response(self, client=None, **query):
        # the endpoint answers the stored rows of the alerts (#1030): a test
        # which created a state refreshes the rows the way the beat schedule
        # and the invalidations do before it asks the endpoint
        self.refresh_alerts()
        response = (client or self.client).get(
            reverse('registry:service-alert-list'), query)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_cross_service_shape_filters_and_pagination(self):
        self.update_job(self.wms_one, JobState.REVIEW_REQUIRED)
        self.harvesting_job(phase=Phase.ABORTED)
        response = self.response(**{'page[size]': 1})
        self.assertEqual(response['meta']['pagination']['count'], 2)
        self.assertEqual(len(response['data']), 1)
        alert = response['data'][0]
        self.assertEqual(alert['type'], 'ServiceAlert')
        self.assertEqual(alert['attributes']['severity'], 'error')
        self.assertEqual(alert['attributes']['serviceType'], 'CatalogueService')
        self.assertIn('/show/HarvestingJob', alert['attributes']['targetPath'])
        response = self.response(**{'filter[severity]': 'warning'})
        self.assertEqual(len(response['data']), 1)
        self.assertEqual(response['data'][0]['attributes']['category'], 'update_review_required')
        self.assertEqual(self.response(**{'filter[service]': WMS_TWO})['data'], [])
        self.assertEqual(self.response(**{'filter[serviceType]': 'WebFeatureService'})['data'], [])
        self.assertEqual(self.response(**{'filter[category]': 'update_failed'})['data'], [])

    def test_a_dashboard_queue_counts_the_records_its_list_shows(self):
        """A queue of the dashboard counts what its list answers.

        The dashboard counts a queue with the sparsest request possible and links
        to the list which asks the very filter of that count, so the sparse fields
        of the count must never answer another amount than the filter alone.
        """
        self.update_job(self.wms_one, JobState.REVIEW_REQUIRED)
        self.update_job(self.wms_two, JobState.ERROR)
        queue = {'filter[category]': 'update_review_required'}
        counted = self.response(**queue, **{'page[size]': 1,
                                            'fields[ServiceAlert]': 'id'})
        self.assertEqual(counted['meta']['pagination']['count'], 1)
        self.assertEqual(len(counted['data']), 1)
        # the sparse fields ask nothing of the attributes of an alert, so the count
        # is answered without them and still names the alert it counted
        self.assertEqual(counted['data'][0].get('attributes', {}), {})
        self.assertEqual(
            self.response(**queue)['meta']['pagination']['count'],
            counted['meta']['pagination']['count'])

    def test_the_harvesting_queue_counts_the_harvest_categories_at_once(self):
        """The dashboard queue of the harvesting is one count of the api (#1086)

        The queue counts the states which the harvesting of a catalogue leaves
        behind with one request: the value of the category filter names the
        harvest categories comma separated, together with the kind of service
        which is harvested at all, and answers no other alert of it.
        """
        from registry.models.harvest import PeriodicHarvestingJob
        from registry.models.update import CatalogueServiceUpdateJob
        self.harvesting_job(phase=Phase.ABORTED)
        schedule = PeriodicHarvestingJob.objects.create(
            service=self.csw, crontab=self.crontab)
        PeriodicHarvestingJob.objects.filter(pk=schedule.pk).update(
            last_run_at=now() - timedelta(hours=1))
        # an alert of the catalogue which the harvesting did not leave behind
        # waits next to them and is not part of the queue
        CatalogueServiceUpdateJob.objects.create(
            service=self.csw, status=JobState.REVIEW_REQUIRED.value)
        queue = {
            'filter[category]': ('harvest_aborted,harvest_incomplete,'
                                 'harvest_overdue,harvest_schedule_too_tight'),
            'filter[serviceType]': 'CatalogueService',
        }
        response = self.response(**queue)
        self.assertEqual(response['meta']['pagination']['count'], 2)
        self.assertEqual(
            {row['attributes']['category'] for row in response['data']},
            {'harvest_aborted', 'harvest_overdue'})
        # and the count answers the records its list shows: a single one of
        # the categories holds only its own alert
        single = {'filter[category]': 'harvest_aborted',
                  'filter[serviceType]': 'CatalogueService'}
        self.assertEqual(
            self.response(**single)['meta']['pagination']['count'], 1)

    def test_resolved_alert_disappears_and_identity_is_stable(self):
        job = self.update_job(self.wms_one, JobState.REVIEW_REQUIRED)
        before = self.response()['data'][0]['id']
        self.assertEqual(self.response()['data'][0]['id'], before)
        job.finish(JobState.UPDATED)
        self.assertEqual(self.response()['data'], [])

    def test_permission_scoping_applies_before_count_and_filters(self):
        from guardian.shortcuts import assign_perm
        self.update_job(self.wms_one, JobState.ERROR)
        self.update_job(self.wms_two, JobState.ERROR)
        self.assertEqual(self.response(self.user_client)['data'], [])
        assign_perm('registry.view_webmapservice', self.user, self.wms_one)
        response = self.response(self.user_client, **{'page[size]': 1})
        self.assertEqual(response['meta']['pagination']['count'], 1)
        self.assertEqual(response['data'][0]['attributes']['service'], WMS_ONE)
        self.assertEqual(self.response(self.user_client, **{'filter[service]': WMS_TWO})['data'], [])

    def test_monitoring_recovery_and_newest_first(self):
        setting = self.monitoring_setting(self.wms_one)
        self.monitoring_run(setting, False, hours_ago=3)
        self.update_job(self.wms_two, JobState.ERROR, done_at=now())
        response = self.response(**{'filter[severity]': 'error', 'sort': '-occurred_at'})
        self.assertEqual([row['attributes']['service'] for row in response['data']], [WMS_TWO, WMS_ONE])
        self.monitoring_run(setting, True)
        self.assertEqual(len(self.response()['data']), 1)

    def test_the_generic_list_can_sort_the_alerts_by_id(self):
        """A generic list page always sends a sort - for the alerts it is `id`

        The frontend generates the attention list like every other list, so the
        endpoint has to answer `sort=id` next to the severity and the date it
        already answers (issue #943).
        """
        self.update_job(self.wms_one, JobState.ERROR)
        self.update_job(self.wms_two, JobState.ERROR)
        ascending = [row['id'] for row in
                     self.response(**{'sort': 'id'})['data']]
        self.assertEqual(len(ascending), 2)
        self.assertEqual(ascending, sorted(ascending))
        descending = [row['id'] for row in
                      self.response(**{'sort': '-id'})['data']]
        self.assertEqual(descending, list(reversed(ascending)))

    def test_sort_by_the_date_of_an_alert_answers_oldest_first(self):
        setting = self.monitoring_setting(self.wms_one)
        self.monitoring_run(setting, False, hours_ago=3)
        self.update_job(self.wms_two, JobState.ERROR, done_at=now())
        response = self.response(**{'sort': 'occurredAt'})
        self.assertEqual([row['attributes']['service'] for row in response['data']],
                         [WMS_ONE, WMS_TWO])

    def test_sort_by_a_field_an_alert_does_not_have_is_rejected(self):
        """The whitelist stays a whitelist: alerts have no `created_at`"""
        response = self.client.get(
            reverse('registry:service-alert-list'), {'sort': 'created_at'})
        self.assertEqual(response.status_code, 400, response.content)

    def test_overdue_enabled_setting_reuses_scheduling_rule(self):
        setting = self.monitoring_setting(self.wms_one)
        type(setting).objects.filter(pk=setting.pk).update(last_run_at=now() - timedelta(hours=1))
        response = self.response(**{'filter[category]': 'monitoring_overdue'})
        self.assertEqual(len(response['data']), 1)
        self.assertIn('/show/WebMapServiceMonitoringSetting', response['data'][0]['attributes']['targetPath'])
        type(setting).objects.filter(pk=setting.pk).update(enabled=False)
        self.assertEqual(self.response()['data'], [])

    def test_unknown_filter_and_sort_are_rejected(self):
        for query in ({'filter[unknown]': 'x'}, {'sort': 'unknown'},
                      {'filter[severity]': 'unknown'},
                      {'filter[category]': 'monitoring_failed,not_a_category'}):
            response = self.client.get(reverse('registry:service-alert-list'), query)
            self.assertEqual(response.status_code, 400, response.content)

    def test_endpoint_is_read_only_and_requires_authentication(self):
        response = APIClient().get(reverse('registry:service-alert-list'))
        self.assertIn(response.status_code, (401, 403))
        response = self.client.post(reverse('registry:service-alert-list'), {}, format='vnd.api+json')
        self.assertEqual(response.status_code, 405)


class ServiceAlertRowsParityTest(ServiceAlertsMixin, TestCase):
    """Tests that the stored rows of the alerts and the services cannot drift apart.

    The rows are written by `refresh_service_alerts()` over the union which
    `service_alert_rows()` builds from the very annotations which the services
    themselves answer - so the stored rows must be the rows which the
    annotations project, decided by the same rules.
    """
    fixtures = CrossServiceAlertsApiTest.fixtures

    def test_the_table_answers_the_projection_of_the_annotations(self):
        from registry.models.alerts import ServiceAlert
        from registry.models.service import WebFeatureService
        from registry.querys.alerts import ALERT_CATEGORIES, service_alert
        self.monitoring_run(self.monitoring_setting(self.wms_one), False)
        self.update_job(self.wms_one, JobState.REVIEW_REQUIRED)
        self.harvesting_job(phase=Phase.ABORTED)
        services = []
        for model in (WebMapService, WebFeatureService, CatalogueService):
            services += list(model.objects.filter(
                update_candidate_of__isnull=True))
        expected = {}
        for service in services:
            annotated = self.alerts(service)
            resource = type(service).__name__
            for category, (severity, at, target) in ALERT_CATEGORIES.items():
                if not getattr(annotated, category, False):
                    continue
                alert = service_alert(
                    service, category, severity, getattr(annotated, at),
                    target if target == 'HarvestingJob' else resource + target)
                if category == 'update_review_required' \
                        and getattr(annotated, 'alert_review_job_id', None) \
                        and resource != 'CatalogueService':
                    alert['resource_type'] = resource + 'UpdateJob'
                    alert['resource_id'] = str(annotated.alert_review_job_id)
                    alert['target_path'] = (
                        f"/{alert['resource_type']}/{alert['resource_id']}/show")
                expected[alert['id']] = alert
        self.refresh_alerts()
        answered = {row['id']: row for row in ServiceAlert.objects.values()}
        self.assertEqual(answered, expected)


class CrossServiceAlertSourcesTest(ServiceAlertsMixin, TestCase):
    fixtures = CrossServiceAlertsApiTest.fixtures
    response = CrossServiceAlertsApiTest.response

    # Keep source-specific cases separate from the API contract assertions.
    def test_wfs_and_csw_updates_share_the_same_projection(self):
        from registry.models.service import WebFeatureService
        from registry.models.update import CatalogueServiceUpdateJob, WebFeatureServiceUpdateJob
        wfs = WebFeatureService.objects.first()
        WebFeatureServiceUpdateJob.objects.create(service=wfs, status=JobState.REVIEW_REQUIRED.value)
        CatalogueServiceUpdateJob.objects.create(service=self.csw, status=JobState.ERROR.value)
        response = self.response()
        self.assertEqual({row['attributes']['serviceType'] for row in response['data']},
                         {'WebFeatureService', 'CatalogueService'})
        review = next(row for row in response['data'] if row['attributes']['category'] == 'update_review_required')
        self.assertIn('/WebFeatureServiceUpdateJob/', review['attributes']['targetPath'])

    def test_csw_review_alert_answers_the_waiting_job(self):
        """The review of a catalogue asks about its job, like a WMS and a WFS do

        The alert of a review which waits is decided about at the job which
        waits, and the screen of a CSW update job answers that job - the alert
        has to name it, otherwise an administrator is led to the catalogue
        instead of the decision which is asked for (issue #1084).
        """
        from registry.models.update import CatalogueServiceUpdateJob
        job = CatalogueServiceUpdateJob.objects.create(
            service=self.csw, status=JobState.REVIEW_REQUIRED.value)
        review = next(
            row for row in self.response()['data']
            if row['attributes']['category'] == 'update_review_required')
        self.assertEqual(review['attributes']['service'], CSW_ONE)
        self.assertEqual(review['attributes']['resourceType'],
                         'CatalogueServiceUpdateJob')
        self.assertEqual(review['attributes']['resourceId'], str(job.pk))
        self.assertEqual(review['attributes']['targetPath'],
                         f'/CatalogueServiceUpdateJob/{job.pk}/show')

    def test_csw_review_without_a_waiting_job_asks_about_the_catalogue(self):
        """A dangling candidate is asked about at the catalogue itself

        Nothing waits at a job then, so the alert of a catalogue keeps the
        target it has for every other category - the screen of the catalogue.
        """
        candidate = CatalogueService.objects.create(
            title='Candidate', service_url=self.csw.service_url,
            version=self.csw.version, origin=self.csw.origin,
            update_candidate_of=self.csw,
            metadata_contact=self.csw.metadata_contact,
            service_contact=self.csw.service_contact)
        review = next(
            row for row in self.response()['data']
            if row['attributes']['category'] == 'update_review_required')
        self.assertEqual(review['attributes']['resourceType'],
                         'CatalogueService')
        self.assertEqual(review['attributes']['resourceId'], str(self.csw.pk))
        self.assertIn('/CatalogueService/', review['attributes']['targetPath'])
        candidate.delete()
        self.assertEqual(self.response()['data'], [])

    def test_update_candidate_and_job_are_one_problem(self):
        candidate = WebMapService.objects.create(
            title='Candidate', service_url=self.wms_one.service_url,
            version=self.wms_one.version, origin=self.wms_one.origin,
            update_candidate_of=self.wms_one,
            metadata_contact=self.wms_one.metadata_contact,
            service_contact=self.wms_one.service_contact)
        # A dangling candidate still asks for attention, even without a job.
        self.assertEqual(len(self.response()['data']), 1)
        job = self.update_job(self.wms_one, JobState.REVIEW_REQUIRED)
        response = self.response()
        self.assertEqual(len(response['data']), 1)
        self.assertEqual(response['data'][0]['attributes']['service'], WMS_ONE)
        self.assertEqual(response['data'][0]['attributes']['resourceId'], str(job.pk))
        candidate.delete()
        job.finish(JobState.UPDATED)
        self.assertEqual(self.response()['data'], [])

    def test_overdue_harvesting_uses_the_shared_schedule_helper(self):
        from registry.models.harvest import PeriodicHarvestingJob
        setting = PeriodicHarvestingJob.objects.create(service=self.csw, crontab=self.crontab)
        PeriodicHarvestingJob.objects.filter(pk=setting.pk).update(last_run_at=now() - timedelta(hours=1))
        response = self.response(**{'filter[category]': 'harvest_overdue'})
        self.assertEqual(len(response['data']), 1)
        self.assertIsNotNone(response['data'][0]['attributes']['occurredAt'])
        self.assertIn('/show/PeriodicHarvestingJob', response['data'][0]['attributes']['targetPath'])
        PeriodicHarvestingJob.objects.filter(pk=setting.pk).update(enabled=False)
        self.assertEqual(self.response()['data'], [])

    def harvesting_schedule(self, minutes='*'):
        """Create a schedule which harvests the catalogue as often as given

        Args:
            minutes: the minute part of the crontab, which decides how often the
                catalogue is harvested

        Returns:
            PeriodicHarvestingJob: the schedule, with its harvesting already
                finished - because only a harvest which happened answers how long
                a harvest takes
        """
        from registry.models.harvest import PeriodicHarvestingJob
        crontab = CrontabSchedule.objects.create(
            minute=minutes, hour='*', day_of_week='*', day_of_month='*',
            month_of_year='*', timezone='UTC')
        setting = PeriodicHarvestingJob.objects.create(
            service=self.csw, crontab=crontab)
        return setting

    def tight_schedules(self):
        """The schedules which are tighter than the harvests of their catalogue

        Returns:
            list: the rows of the cross service alert of that kind
        """
        response = self.response(**{'filter[category]': 'harvest_schedule_too_tight'})
        self.assertEqual(response['meta']['pagination']['count'],
                         len(response['data']))
        return response['data']

    def test_a_harvesting_schedule_tighter_than_the_harvest_warns(self):
        """a schedule which fires more often than a harvest takes is answered (#693)

        The warning names both numbers it is decided by, so an administrator sees
        which schedule to loosen and how long the harvest really takes.
        """
        from registry.models.harvest import PeriodicHarvestingJob
        setting = self.harvesting_schedule()
        job = self.harvesting_job(took=timedelta(minutes=40))

        alerts = self.tight_schedules()
        self.assertEqual(len(alerts), 1)
        alert = alerts[0]
        self.assertEqual(alert['id'],
                         f'harvest_schedule_too_tight:CatalogueService:{setting.pk}')
        self.assertEqual(alert['attributes']['severity'], 'warning')
        self.assertEqual(alert['attributes']['service'], CSW_ONE)
        # the schedule as the api of the schedule answers it, and the measured
        # duration without words, so that the message is not mixed by language
        self.assertIn('* * * * *', alert['attributes']['message'])
        self.assertIn('0:40:00', alert['attributes']['message'])
        # the moment of the harvest which was measured, and the schedules
        self.assertEqual(
            datetime.fromisoformat(alert['attributes']['occurredAt']),
            job.done_at)
        self.assertIn('/show/PeriodicHarvestingJob', alert['attributes']['targetPath'])

        # the warning is about one schedule, so it disappears with it
        PeriodicHarvestingJob.objects.filter(pk=setting.pk).delete()
        self.assertEqual(self.tight_schedules(), [])

    def test_a_schedule_the_harvest_meets_answers_nothing(self):
        """a catalogue harvested once an hour does not ask for attention"""
        self.harvesting_schedule(minutes='0')
        self.harvesting_job(took=timedelta(minutes=40))
        self.assertEqual(self.tight_schedules(), [])

    def test_a_harvest_which_never_finished_answers_no_estimate(self):
        """an invented duration must not be mistaken for a measured one"""
        self.harvesting_schedule()
        self.harvesting_job(phase=Phase.ABORTED, took=timedelta(minutes=40))
        self.assertEqual(self.tight_schedules(), [])

    def test_a_disabled_harvesting_schedule_answers_nothing(self):
        """a schedule which does not fire cannot be too tight"""
        from registry.models.harvest import PeriodicHarvestingJob
        setting = self.harvesting_schedule()
        self.harvesting_job(took=timedelta(minutes=40))
        PeriodicHarvestingJob.objects.filter(pk=setting.pk).update(enabled=False)
        self.assertEqual(self.tight_schedules(), [])

    def test_a_harvesting_schedule_which_is_too_tight_is_still_saved(self):
        """a too tight schedule is a warning and never a rejected save (#693)

        How long a harvest takes drifts with the remote catalogue, so the schedule
        stays the decision of the administrator.
        """
        setting = self.harvesting_schedule(minutes='0')
        self.harvesting_job(took=timedelta(minutes=40))
        self.assertEqual(self.tight_schedules(), [])

        response = self.client.patch(
            reverse('registry:periodicharvestingjob-detail',
                    kwargs={'pk': setting.pk}),
            json.dumps({
                'data': {'id': str(setting.pk), 'type': 'PeriodicHarvestingJob',
                         'attributes': {'scheduling': '* * * * *'}}}),
            content_type=JSONAPI)
        self.assertEqual(response.status_code, 200, response.content)
        # the saved schedule is the tighter one and is warned about from now on
        self.assertEqual(
            [row['id'] for row in self.tight_schedules()],
            [f'harvest_schedule_too_tight:CatalogueService:{setting.pk}'])

    def test_overdue_updates_are_collected_for_every_protocol(self):
        from registry.models.service import WebFeatureService
        from registry.models.update import (
            CatalogueServiceUpdateSetting, WebFeatureServiceUpdateSetting, WebMapServiceUpdateSetting)
        for model, service in (
                (WebMapServiceUpdateSetting, self.wms_one),
                (WebFeatureServiceUpdateSetting, WebFeatureService.objects.first()),
                (CatalogueServiceUpdateSetting, self.csw)):
            setting = model.objects.create(service=service, crontab=self.crontab)
            model.objects.filter(pk=setting.pk).update(last_run_at=now() - timedelta(hours=1))
        response = self.response(**{'filter[category]': 'update_overdue'})
        self.assertEqual(len(response['data']), 3)
        self.assertEqual({row['attributes']['serviceType'] for row in response['data']},
                         {'WebMapService', 'WebFeatureService', 'CatalogueService'})
        self.assertTrue(all(row['attributes']['occurredAt'] for row in response['data']))

    def test_invalidation_waits_for_commit_and_contains_no_service_data(self):
        from unittest.mock import patch
        from registry.tasks.monitoring import finish_run
        with patch('notify.utils.send_msg') as send:
            with self.captureOnCommitCallbacks(execute=True):
                self.update_job(self.wms_one, JobState.ERROR)
                self.assertFalse(send.called)
            self.assertEqual(send.call_args.args[0] if send.call_args.args else send.call_args.kwargs['msg'], {
                'topic': 'resource/ServiceAlert',
                'event': {'type': 'created', 'payload': {'ids': []}},
            })
            send.reset_mock()
            with self.captureOnCommitCallbacks(execute=True):
                self.harvesting_job(phase=Phase.ABORTED)
                self.assertFalse(send.called)
            self.assertTrue(any(call.args and call.args[0].get('topic') == 'resource/ServiceAlert'
                                for call in send.call_args_list))
            send.reset_mock()
            run = self.monitoring_run(self.monitoring_setting(self.wms_one), False)
            with self.captureOnCommitCallbacks(execute=True):
                finish_run(None, run.pk)
                self.assertFalse(send.called)
            self.assertTrue(any(call.args and call.args[0].get('topic') == 'resource/ServiceAlert'
                                for call in send.call_args_list))


class ServiceAlertOrderingTest(TestCase):
    """The ordering which the endpoint answers is answered by the database.

    Two details of the python sort which the read applied before #1030 are
    pinned here: a row without a moment is the oldest one, and the identifier
    breaks every tie.
    """

    def create(self, row_id, occurred_at=None):
        from registry.models.alerts import ServiceAlert
        return ServiceAlert.objects.create(
            id=row_id, severity='warning', category='update_overdue',
            message='update_overdue', service_type='WebMapService',
            service=str(uuid4()), service_title='t',
            resource_type='WebMapService', resource_id='1',
            occurred_at=occurred_at, target_path='/x')

    def ids_sorted_by(self, sort):
        from registry.models.alerts import ServiceAlert
        from registry.views.alerts import ServiceAlertListView
        view = ServiceAlertListView()
        view.request = Request(RequestFactory().get('/', {'sort': sort}))
        return [row.id for row in view.filter_queryset(
            ServiceAlert.objects.all())]

    def test_overdue_schedule_and_run_timestamps_compare_as_instants(self):
        self.create('schedule',
                    datetime.fromisoformat('2026-10-22T10:00:00+02:00'))
        self.create('run',
                    datetime.fromisoformat('2026-10-22T09:00:00+00:00'))
        self.create('candidate')
        self.assertEqual(
            self.ids_sorted_by('-occurredAt'),
            ['run', 'schedule', 'candidate'])

    def test_a_row_without_a_moment_answers_oldest_when_ascending(self):
        self.create('schedule',
                    datetime.fromisoformat('2026-10-22T10:00:00+02:00'))
        self.create('run',
                    datetime.fromisoformat('2026-10-22T09:00:00+00:00'))
        self.create('candidate')
        # the schedule is the oldest instant - 10:00+02 is 08:00 UTC - and the
        # row without a moment is the oldest of all, as the python path
        # replaced the missing moment by datetime.min
        self.assertEqual(
            self.ids_sorted_by('occurredAt'),
            ['candidate', 'schedule', 'run'])

    def test_the_identifier_breaks_the_ties_ascending_in_every_order(self):
        """The python path sorted by id before the requested fields - the
        tie-breaker stayed ascending when the requested field descends"""
        self.create('b')
        self.create('a')
        self.assertEqual(
            self.ids_sorted_by('-severity'), ['a', 'b'])


class ServiceAlertRefreshTest(ServiceAlertsMixin, TestCase):
    """The read of the alerts is one bounded query of the stored rows (#1030).

    The header poll is the most frequent request of the deployment - every
    open tab asks for it every twenty seconds - so filters, sort and page
    have to reach the database in one statement, and the schedules which the
    settings answer must not be recalculated by the poll itself.
    """

    def test_the_poll_sorts_and_pages_inside_the_database(self):
        self.update_job(self.wms_one, JobState.ERROR, done_at=now())
        self.update_job(self.wms_two, JobState.REVIEW_REQUIRED)
        self.refresh_alerts()
        with CaptureQueriesContext(connections['default']) as queries:
            response = self.client.get(
                reverse('registry:service-alert-list'),
                {'page[size]': 1, 'sort': 'severity,-occurredAt'})
        self.assertEqual(response.status_code, 200, response.content)
        reads = [
            query['sql'] for query in queries
            if 'registry_servicealert' in query['sql']]
        self.assertTrue(reads, 'the poll must read the table of the alerts')
        self.assertTrue(
            any('ORDER BY' in sql and 'LIMIT' in sql for sql in reads),
            'the sort and the page belong into the statement of the read')

    def test_the_poll_asks_the_settings_of_the_schedules_no_more(self):
        """The schedules were the per-request cost of every poll: the settings
    rows they are decided by must be read by the refresh and not by the poll"""
        self.update_job(self.wms_one, JobState.ERROR, done_at=now())
        self.refresh_alerts()
        with CaptureQueriesContext(connections['default']) as queries:
            response = self.client.get(
                reverse('registry:service-alert-list'), {})
        self.assertEqual(response.status_code, 200, response.content)
        # the tables the schedule rows are calculated from - the settings of
        # monitoring, update and harvesting with their crontabs, which
        # `schedule_alert_rows()` reads while refreshing the rows
        schedules = ('monitoringsetting', 'updatesetting',
                     'periodicharvestingjob', 'django_celery_beat')
        self.assertFalse([
            query for query in queries
            if any(table in query['sql'] for table in schedules)])

    def test_an_invalidation_enqueues_the_refresh(self):
        """A subscriber refetches when it is told - the refetch has to read
        the new state, so the invalidation enqueues the refresh with it"""
        from unittest.mock import patch
        with patch('notify.utils.send_msg'), patch(
                'registry.tasks.alerts.refresh_service_alerts') as refresh:
            with self.captureOnCommitCallbacks(execute=True):
                self.update_job(self.wms_one, JobState.ERROR)
        self.assertTrue(refresh.apply_async.called)

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_an_invalidation_under_eager_tasks_rewrites_nothing_itself(self):
        """The enqueue is a hand over to a worker, never a call of the refresh.

        An app which runs its tasks eagerly would execute the whole rewrite of
        the table here, inside the transaction which is committing, and the
        postrun of the task closes the connections of the process - which took
        the connection of the harvesting tests with it and killed the unit
        tests pool of #1140. So the invalidation answers no rows there, and the
        read which asserts that is the second half of the test: a closed
        connection answers it with an error instead of an answer.
        """
        from unittest.mock import patch

        from registry.models.alerts import ServiceAlert

        self.refresh_alerts()
        before = list(
            ServiceAlert.objects.values_list('id', flat=True).order_by('id'))
        # the job of the service enqueues its own update task on commit, which
        # is not under test here - only the invalidation of the alerts is
        with patch('notify.utils.send_msg'), patch(
                'registry.tasks.update.run_wms_update.apply_async'):
            with self.captureOnCommitCallbacks(execute=True):
                # an update job which is an error is a row the refresh of the
                # new state would have added to the table
                self.update_job(self.wms_one, JobState.ERROR)
        self.assertEqual(
            list(ServiceAlert.objects.values_list(
                'id', flat=True).order_by('id')),
            before,
            'the invalidation of an app with eager tasks must not refresh the '
            'rows itself')

    def test_a_minute_passing_inside_a_test_changes_no_row(self):
        """Guards the moment `refresh_alerts()` holds, so it is not lost (#1186).

        `run_overdue()` asks the wall clock, nothing dispatches the settings of
        these tests, and their crontab fires every minute - so a refresh which
        asked the clock itself would answer a `monitoring_overdue` row sixty
        seconds after the setting was created, while the test which created it
        still runs. That is the flake of #1186, and it is the invisible kind:
        it only adds a warning row, so a test which filters a category never
        notices and the assertion which counts all rows fails on another day.
        This test jumps the clock over that boundary on purpose, which is what
        the wall clock does by itself. The refresh holds the moment of the
        test, so it answers the rows the state answers. Whoever simplifies the
        freeze away makes the second read gain the row and this test go red.
        """
        from registry.models.alerts import ServiceAlert

        setting = self.monitoring_setting(self.wms_one)
        self.monitoring_run(setting, False, hours_ago=3)
        self.monitoring_run(setting, True)          # recovered - no alert owed
        self.update_job(self.wms_two, JobState.ERROR, done_at=now())
        self.refresh_alerts()
        rows = list(ServiceAlert.objects.values_list('category', flat=True))
        self.assertEqual(rows, ['update_failed'])
        # a minute passes inside the test, as the wall clock does on its own
        with patch('django.utils.timezone.now', return_value=self.schedule_moment
                   + timedelta(seconds=90)):
            self.refresh_alerts()
        self.assertEqual(
            list(ServiceAlert.objects.values_list('category', flat=True)), rows,
            'a refresh answers the rows the state of the test answers, not the '
            'rows of the minute the test happens to run in')


class ServiceDetailAlertScanTest(ServiceAlertsMixin, TestCase):
    """A detail request must evaluate the alerts of its service alone (#1308).

    The annotations which answer the alerts cost a subquery per attribute of
    every service the statement reads. On the live rig a single detail request
    executed them over the whole service table - 14,189 services, 18.7 s per
    page, a gateway timeout under load - because the serializer context of the
    viewset evaluated the unfiltered queryset of the viewset to find the
    objects it had to prefetch permissions for. The tests below seed several
    services with runs and jobs of their own and inspect the captured SQL of a
    retrieve: the statement which reads the table of the kind must be narrowed
    to the requested service, and no other statement may read that table at
    its outermost select.
    """

    #: services beyond the fixture, each with its own runs and jobs, so that a
    #: full-table scan costs statements/rows the narrowed read does not
    SEED_COUNT = 6

    def setUp(self):
        super().setUp()
        self.wms_population = [self.wms_one, self.wms_two]
        for number in range(self.SEED_COUNT):
            extra = WebMapService.objects.create(
                title=f"Seeded WMS {number}",
                service_url=f"https://www.example.de/wms/seeded/{number}",
                version=self.wms_one.version, origin=self.wms_one.origin,
                metadata_contact=self.wms_one.metadata_contact,
                service_contact=self.wms_one.service_contact)
            self.wms_population.append(extra)
        for service in self.wms_population:
            setting = self.monitoring_setting(service)
            for passed in (True, False, True):
                self.monitoring_run(setting, passed)
            self.update_job(service, JobState.ERROR, done_at=now())
            self.update_job(service, JobState.REVIEW_REQUIRED)
        self.csw_population = [self.csw]
        for number in range(2):
            extra = CatalogueService.objects.create(
                title=f"Seeded CSW {number}",
                service_url=f"https://www.example.de/csw/seeded/{number}",
                version=self.csw.version, origin=self.csw.origin,
                metadata_contact=self.csw.metadata_contact,
                service_contact=self.csw.service_contact)
            self.csw_population.append(extra)
        for catalogue in self.csw_population:
            for hours_ago in (3, 1):
                self.harvesting_job(service=catalogue, hours_ago=hours_ago)
            CatalogueServiceUpdateJob.objects.create(
                service=catalogue, status=JobState.ERROR.value)

    @staticmethod
    def outer_reads(queries, table):
        """The captured statements which read ``table`` at their outer select.

        The annotations of the alerts are parenthesized subqueries; only the
        text outside the parentheses says whether the statement itself is
        narrowed or reads the whole table.
        """
        reads = []
        for query in queries:
            depth, outside = 0, []
            for char in query["sql"]:
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth = max(depth - 1, 0)
                elif depth == 0:
                    outside.append(char)
            outside = "".join(outside)
            if f'FROM "{table}"' in outside:
                reads.append(outside)
        return reads

    def assertReadsOneService(self, queries, table, pk):
        """Exactly the requested row of the service table may be read."""
        reads = self.outer_reads(queries, table)
        self.assertEqual(
            len(reads), 1,
            msg=f"the detail request read {table} {len(reads)} times at the "
                f"outer select, the alerts of other services must not be "
                f"evaluated for it: {reads}")
        self.assertIn(
            f'"{table}"."id" =', reads[0],
            f"the statement reads {table} without narrowing to the pk: "
            f"{reads[0][:400]}")
        # psycopg renders a uuid parameter without its dashes:
        # 'cd16cc1f3abb4625bb96fbe80dbe23e3'::uuid
        self.assertTrue(
            str(pk) in reads[0] or str(pk).replace("-", "") in reads[0],
            f"the statement which reads {table} is narrowed by another id "
            f"than the requested one: {reads[0][:400]}")
        # the narrowed statement still answers the alerts of the service
        self.assertIn('AS "has_alert"', reads[0])

    def detail(self, route, pk, user_client=False, **query):
        client = self.user_client if user_client else self.client
        with CaptureQueriesContext(connections["default"]) as queries:
            response = client.get(
                reverse(route, kwargs={"pk": pk}), query,
                HTTP_ACCEPT=JSONAPI)
        return response, queries

    def test_the_detail_of_a_map_service_reads_only_that_service(self):
        run = self.monitoring_run(
            self.monitoring_setting(self.wms_one), False, hours_ago=0)
        response, queries = self.detail("registry:wms-detail", WMS_ONE)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertReadsOneService(
            queries.captured_queries, "registry_webmapservice", WMS_ONE)
        attributes = response.json()["data"]["attributes"]
        self.assertTrue(attributes["hasAlert"])
        self.assertTrue(attributes["monitoringFailed"])
        self.assertEqual(
            response.json()["data"]["relationships"]["monitoringFailedRun"]
            ["data"]["id"], str(run.pk))

    def test_the_detail_of_a_catalogue_reads_only_that_catalogue(self):
        job = self.harvesting_job(service=self.csw, phase=Phase.ABORTED)
        response, queries = self.detail("registry:csw-detail", CSW_ONE)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertReadsOneService(
            queries.captured_queries, "registry_catalogueservice", CSW_ONE)
        data = response.json()["data"]
        self.assertTrue(data["attributes"]["hasAlert"])
        self.assertTrue(data["attributes"]["harvestAborted"])
        self.assertEqual(
            data["relationships"]["harvestJob"]["data"]["id"], str(job.pk))

    def test_a_detail_with_an_include_reads_only_that_service(self):
        """The very request shape of the slow dump: include=operationUrls"""
        response, queries = self.detail(
            "registry:wms-detail", WMS_ONE, include="operationUrls")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertReadsOneService(
            queries.captured_queries, "registry_webmapservice", WMS_ONE)
        self.assertTrue(response.json()["data"]["attributes"]["hasAlert"])

    def test_a_missing_service_answers_404_without_reading_the_table(self):
        response, queries = self.detail(
            "registry:wms-detail", "11111111-2222-3333-4444-555555555555")
        self.assertEqual(response.status_code, 404)
        self.assertFalse(
            [read for read in self.outer_reads(
                queries.captured_queries, "registry_webmapservice")
             if '"registry_webmapservice"."id" =' not in read])

    def test_the_detail_needs_the_same_queries_when_more_services_exist(self):
        """The cost of a detail may not grow with the size of the table.

        The absolute time belongs to the hardware - the shape of the read and
        its number of statements do not: a retrieve of one service asks the
        same statements however many other services the deployment holds.
        """
        _response, before = self.detail("registry:wms-detail", WMS_ONE)
        for number in range(4):
            extra = WebMapService.objects.create(
                title=f"Grown WMS {number}",
                service_url=f"https://www.example.de/wms/grown/{number}",
                version=self.wms_one.version, origin=self.wms_one.origin,
                metadata_contact=self.wms_one.metadata_contact,
                service_contact=self.wms_one.service_contact)
            setting = self.monitoring_setting(extra)
            for hours_ago in (5, 4, 3, 2, 1):
                self.monitoring_run(setting, False, hours_ago=hours_ago)
        response, after = self.detail("registry:wms-detail", WMS_ONE)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertReadsOneService(
            after.captured_queries, "registry_webmapservice", WMS_ONE)
        self.assertEqual(
            len(after.captured_queries), len(before.captured_queries),
            msg=f"the detail of one service asked "
                f"{len(before.captured_queries)} statements before and "
                f"{len(after.captured_queries)} after the table grew: "
                f"{[q['sql'][:80] for q in after.captured_queries]}")

    def test_a_user_gets_the_alerts_of_a_service_it_may_read(self):
        """Authorization and the answered permissions survive the narrowing."""
        self.monitoring_run(
            self.monitoring_setting(self.wms_one), False, hours_ago=0)
        response, queries = self.detail(
            "registry:wms-detail", WMS_ONE, user_client=True)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertReadsOneService(
            queries.captured_queries, "registry_webmapservice", WMS_ONE)
        data = response.json()["data"]
        self.assertTrue(data["attributes"]["hasAlert"])
        self.assertIn("allowedActions", data["attributes"])


@contextmanager
def off_seqscan():
    """EXPLAIN under ``enable_seqscan = off`` for one assertion block.

    The pattern ``tests_task_sql_harvesting`` documents: ``SET LOCAL`` lives
    and dies with the transaction of the test itself, and the question on a
    small fixture is whether the named index CAN answer this read shape - not
    the planner's mood on a cold table.
    """
    with connections["default"].cursor() as cursor:
        cursor.execute('SET LOCAL enable_seqscan = off')
    yield


class HarvestAlertJoinFanOutTest(ServiceAlertsMixin, SqlGuardMixin, TestCase):
    """The incomplete harvest annotation must not join files with logs (#1426).

    The question "did this job leave an incomplete record behind" is answered
    from the rows of the job over two paths: the files it could not import and
    the log lines naming a page which stayed short. When both paths are one
    OR over two joins of multi-valued relations, the database has to
    multiply them before the condition can apply to their product - on the
    live rig the newest job of a catalogue which delivered 116k records
    multiplied 116,150 files with 921 log rows: EXPLAIN walked 106,973,229
    join rows to answer an existence question and one detail request took
    24 s. The guards below pin the shape of the answer to it against a newest
    job with bulk: each path answers as an EXISTS probe, the mass of the files
    relation is read through the index of its job key, and no statement joins
    the files of a job with its logs.

    The rows of the fat job are seeded the way `ServiceDetailAlertBenchmark`
    seeds its population - a set-based SQL copy of the template shape which
    `harvesting_job()` creates, so the 200 files and 200 log lines stay two
    statements. Within each relation most rows are the non-matching kind: the
    probe has to find a matching row among the others, not be handed one.
    """

    #: rows of each multi-valued relation behind the fat newest job - the old
    #: shape multiplied these with each other per evaluation of the annotation
    RELATION_ROWS = 200

    def _fat_harvesting_job(self):
        """The newest job of the catalogue, shaped like a big harvest left it."""
        template = self.harvesting_job(hours_ago=0, import_errors=1,
                                       short_pages=1)
        template_file = TemporaryMdMetadataFile.objects.filter(
            job=template).first()
        template_log = HarvestingLog.objects.filter(
            harvesting_job=template).first()
        with connections["default"].cursor() as cursor:
            # a failed import is one row among many clean files - only every
            # 25th copy keeps the error flag
            cursor.execute(
                """
                INSERT INTO registry_temporarymdmetadatafile
                SELECT (jsonb_populate_record(
                            NULL::registry_temporarymdmetadatafile,
                            (to_jsonb(t) - 'id'
                             || jsonb_build_object(
                                    'id', nextval(
                                        'registry_temporarymdmetadatafile_id_seq'),
                                    'job_id', %s,
                                    'has_import_error', g %% 25 = 0)
                        ))).*
                FROM registry_temporarymdmetadatafile t, generate_series(1, %s) g
                WHERE t.id = %s
                """,
                [template.pk, self.RELATION_ROWS, template_file.pk])
            # and only every 25th log line names a short page, the others are
            # remote errors the incomplete state does not ask about
            cursor.execute(
                """
                INSERT INTO registry_harvestinglog
                SELECT (jsonb_populate_record(
                            NULL::registry_harvestinglog,
                            (to_jsonb(t) - 'id'
                             || jsonb_build_object(
                                    'id', nextval('registry_harvestinglog_id_seq'),
                                    'harvesting_job_id', %s,
                                    'kind', CASE WHEN g %% 25 = 0
                                                 THEN 1 ELSE 0 END)
                        ))).*
                FROM registry_harvestinglog t, generate_series(1, %s) g
                WHERE t.id = %s
                """,
                [template.pk, self.RELATION_ROWS, template_log.pk])
        return template

    def _detail_reads(self):
        """The admin's detail request, captured; its alert-annotated statements.

        Returns:
            tuple: the response and the sql of every captured statement which
                carries the annotation of the incomplete harvest
        """
        with CaptureQueriesContext(connections["default"]) as queries:
            response = self.client.get(
                reverse("registry:csw-detail", kwargs={"pk": CSW_ONE}),
                HTTP_ACCEPT=JSONAPI)
        self.assertEqual(response.status_code, 200, response.content)
        return response, [
            query["sql"] for query in queries.captured_queries
            if '"alert_incomplete_harvest"' in query["sql"]]

    def test_the_detail_never_joins_the_files_of_a_job_with_its_logs(self):
        """Both paths answer as probes - never as one join over both (#1426)."""
        self._fat_harvesting_job()
        response, reads = self._detail_reads()
        self.assertEqual(
            len(reads), 1,
            msg=f"the detail of one catalogue annotates the incomplete "
                f"harvest in one statement: {len(reads)} carry it")
        self.assertTrue(
            response.json()["data"]["attributes"]["harvestIncomplete"],
            "the job which left a failed file and short pages behind still "
            "answers its alert once the probes answer where joins answered")
        tables = (
            (TemporaryMdMetadataFile._meta.db_table, '"job_id"',
             'has_import_error'),
            (HarvestingLog._meta.db_table, '"harvesting_job_id"', '"kind"'),
        )
        for sql in reads:
            for table, key, condition in tables:
                joined = re.findall(
                    rf'\bjoin\s+"{table}"', sql, re.IGNORECASE)
                self.assertEqual(
                    joined, [],
                    msg=f"the relation {table} is only ever asked of as an "
                        f"existence probe - a JOIN of it multiplies the rows "
                        f"of the job with the rows of the other multi-valued "
                        f"relation the same condition ORs over: "
                        f"{sql[:300]}")
                probes = re.findall(
                    rf'EXISTS\s*\(SELECT 1 AS "a" FROM "{table}"',
                    sql, re.IGNORECASE)
                self.assertTrue(
                    probes,
                    msg=f"the annotation asks {table} as an EXISTS probe "
                        f"correlated to the job")
                reads_of_table = sql.lower().count(f'from "{table}"')
                self.assertEqual(
                    reads_of_table, len(probes),
                    msg=f"every read of {table} is inside such a probe - "
                        f"{len(probes)} probes against {reads_of_table} "
                        f"reads of the table")
                self.assertIn(key.lower(), sql.lower(),
                              f"the probe of {table} rides the key of the job")
                self.assertIn(condition.lower(), sql.lower(),
                              f"the probe of {table} asks its own condition")

    def test_the_failed_files_are_read_through_the_index_of_the_job_key(self):
        """The relation with the mass is index-read, not walked per job.

        #886 put a composite index on the job key and the import error of the
        temporary files for exactly this question, and this asks the planner -
        seq scan ruled out, as #1395 asks of the task plans - whether the
        probe of the failed files answers out of it. It is the relation which
        held 116k rows for the measured catalogue, so it is the one which must
        never be walked. The log relation is different in kind: small, and its
        `kind` is covered by no index, so the planner answers that probe with
        one scan over its own few rows. What that path has to keep is pinned
        above - the read stays inside the probe and joins neither the files
        nor anything else.
        """
        self._fat_harvesting_job()
        _response, reads = self._detail_reads()
        self.assertTrue(reads, "the detail annotates the incomplete harvest")
        with off_seqscan():
            self.assertPlanUsesIndex(
                reads[0], TemporaryMdMetadataFile._meta.db_table,
                index="job_id", label="the failed-file probe")


class ServiceListAlertScanTest(ServiceAlertsMixin, TestCase):
    """A list request must answer the alerts of its page alone (#1424).

    #1345 kept the alerts of a detail on the requested service; the list
    path still read them over the whole service table: the annotations
    answer a subquery per attribute of every row the statement reads, and
    the statement of a page reads every row which its filters keep - so a
    `page[size]=1` answer paid the derivation of the whole table, 22-29 s
    per request at 21.7k services on the live rig. The tests below seed a
    population which answers alerts of its own and ask the list with small
    pages: the statement which slices the page may not answer the
    attention, the statement which does answer it has to be narrowed to
    the identifiers of the page, and the COUNT of the page may not ask for
    the attention at all unless the request filters by it. The answer of
    the endpoint has to stay what a plain read of the annotations answers.

    A request which *filters* by an alert narrows by the stored rows of the
    alerts since #1824 - the same decision, read from the table the refresh
    writes - so those tests refresh the rows the way the beat schedule and the
    invalidations do before they ask the list. The truth they compare against
    stays a plain read of the annotations: `ServiceAlertRowsParityTest` pins
    the stored rows against exactly those annotations.
    """

    #: services beyond the fixture, each with runs and jobs of its own, so
    #: that a full-table derivation in the page statement costs rows which
    #: the narrowed answer of the page does not need
    SEED_COUNT = 6

    #: the attributes of a WMS page compared against the row which the
    #: plain annotations answer, named as the api names them
    WMS_ALERT_FIELDS = (
        ("hasAlert", "has_alert"),
        ("monitoringFailed", "monitoring_failed"),
        ("updateFailed", "update_failed"),
    )

    def setUp(self):
        super().setUp()
        self.wms_population = [self.wms_one, self.wms_two]
        for number in range(self.SEED_COUNT):
            self.wms_population.append(WebMapService.objects.create(
                title=f"Seeded WMS {number}",
                service_url=f"https://www.example.de/wms/seeded/{number}",
                version=self.wms_one.version, origin=self.wms_one.origin,
                metadata_contact=self.wms_one.metadata_contact,
                service_contact=self.wms_one.service_contact))
        # every map service answers one of two shapes: the even ones of the
        # population need attention - their newest run failed and their
        # newest update came back broken - while the odd ones only ever
        # passed; both halves keep one shape however often the page turns
        self.alerted = []
        for index, service in enumerate(self.wms_population):
            setting = self.monitoring_setting(service)
            self.monitoring_run(setting, True, hours_ago=12)
            if index % 2 == 0:
                # the failing run is the newest, and its moment orders the
                # alerted services apart for the sort test below
                self.monitoring_run(setting, False,
                                    hours_ago=1 + index // 2)
                self.update_job(service, JobState.ERROR, done_at=now())
                self.alerted.append(service)
        self.csw_population = [self.csw]
        for number in range(2):
            self.csw_population.append(CatalogueService.objects.create(
                title=f"Seeded CSW {number}",
                service_url=f"https://www.example.de/csw/seeded/{number}",
                version=self.csw.version, origin=self.csw.origin,
                metadata_contact=self.csw.metadata_contact,
                service_contact=self.csw.service_contact))
        self.harvesting_job(service=self.csw, phase=Phase.ABORTED)
        self.harvesting_job(service=self.csw_population[1], import_errors=1)
        self.harvesting_job(service=self.csw_population[2])
        # the tests which filter by an alert read the stored rows of the alerts
        # (#1824): write them the way the beat schedule and the invalidations
        # do, so the list narrows by the state this setup created
        self.refresh_alerts()

    def list_page(self, route, fields, resource, **query):
        """One small page of a list which names the alerts among its fields.

        Args:
            route (str): the name of the list route to ask
            fields (str): the sparse fields of the request
            resource (str): the resource the fields are named for
            **query: further query parameters, which win over the defaults

        Returns:
            tuple: the answered resources and the captured statements
        """
        params = {
            "page[size]": "1",
            "sort": "-id",
            f"fields[{resource}]": fields,
        }
        params.update(query)
        with CaptureQueriesContext(connections["default"]) as queries:
            response = self.client.get(
                reverse(route), params, HTTP_ACCEPT=JSONAPI)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["data"], queries

    def assertAlertsNarrowedToPage(self, queries, table, page):
        """Only the rows of the page may pay for the attention.

        The statement which slices the page reads the table without the
        annotations of the attention - their aliases would name them in
        its outer SELECT - and the one statement which does answer them
        reads the table narrowed to the identifiers of the page.
        """
        reads = ServiceDetailAlertScanTest.outer_reads(queries, table)
        sliced = [read for read in reads if "LIMIT" in read]
        self.assertEqual(
            len(sliced), 1,
            msg=f"the page statement is not identifiable among "
                f"the reads of {table}: {reads}")
        self.assertNotIn(
            'AS "has_alert"', sliced[0],
            msg=f"the page statement answers the attention over every row "
                f"it reads instead of over its page: {sliced[0][:400]}")
        answers = [read for read in reads if 'AS "has_alert"' in read]
        self.assertEqual(
            len(answers), 1,
            msg=f"the alerts of a page must be answered by exactly one "
                f"statement, {len(answers)} read {table} with them: "
                f"{[read[:200] for read in answers]}")
        self.assertIn(
            f'"{table}"."id" IN', answers[0],
            msg=f"the statement answering the alerts is not narrowed to "
                f"the page: {answers[0][:400]}")
        # the outer read is the text without its parentheses - the page
        # identifiers of the IN list are rendered within them, so they are
        # compared against the whole statement answering the attention
        answered = [
            query["sql"] for query in queries
            if 'AS "has_alert"' in query["sql"]
            and f'"{table}"."id" IN' in query["sql"]]
        self.assertEqual(
            len(answered), 1,
            msg=f"exactly the statement answering the alerts narrows "
                f"{table} to the page, {len(answered)} carry both marks")
        for resource in page:
            # psycopg renders a uuid parameter without its dashes:
            # 'cd16cc1f3abb4625bb96fbe80dbe23e3'::uuid
            self.assertTrue(
                resource["id"] in answered[0]
                or resource["id"].replace("-", "") in answered[0],
                msg=f"the statement answering the alerts is narrowed to "
                    f"other rows than the page row {resource['id']}: "
                    f"{answered[0][:400]}")

    def test_the_page_of_a_map_service_list_answers_only_its_own_alerts(self):
        page, queries = self.list_page(
            "registry:wms-list",
            "title,has_alert,monitoring_failed,monitoring_failed_at,"
            "update_failed", "WebMapService")
        self.assertEqual(len(page), 1)
        self.assertAlertsNarrowedToPage(
            queries.captured_queries, "registry_webmapservice", page)
        truth = self.alerts(WebMapService.objects.get(pk=page[0]["id"]))
        for answered, annotated in self.WMS_ALERT_FIELDS:
            self.assertEqual(page[0]["attributes"][answered],
                             getattr(truth, annotated))
        self.assertEqual(
            page[0]["attributes"]["monitoringFailedAt"] is not None,
            truth.monitoring_failed_at is not None)

    def test_the_count_of_a_list_answers_no_alerts_it_was_not_asked(self):
        """A request which merely names the alerts must not count them.

        The COUNT of the pagination narrows nothing by the attention here,
        so none of its subqueries may become part of that statement; the
        4.1 s the live rig measured in its COUNT belonged to a request
        which does filter by an alert, while naming alone must stay free.
        """
        _page, queries = self.list_page(
            "registry:wms-list",
            "title,has_alert,monitoring_failed", "WebMapService")
        counts = [
            query["sql"] for query in queries.captured_queries
            if "COUNT(*)" in query["sql"]
            and 'FROM "registry_webmapservice"' in query["sql"]]
        self.assertEqual(
            len(counts), 1,
            msg=f"the pagination must ask exactly one COUNT of the "
                f"service table: {counts}")
        for name in ALERT_ATTRIBUTES:
            self.assertNotIn(
                f'"{name}"', counts[0],
                msg=f"the COUNT evaluates the attention although no "
                    f"filter of the request names it: {counts[0][:400]}")

    def test_the_alert_tiles_count_the_number_the_annotations_answer(self):
        """The tiles above a list count what the attention really decides.

        The two tiles of every service list ask `filter[has_alert]` with the
        sparsest fieldset the api answers and show the pagination count of
        that answer. Since #1824 the condition reads the stored rows of the
        alerts instead of deriving over the service table, so the number a
        tile shows must stay the number the plain annotations answer - only
        its cost may have changed. `ServiceAlertRowsParityTest` pins the
        stored rows against the very annotations they are written from; this
        pins the count a client actually reads, of both arms and of the
        catalogue whose attention also answers the state of its harvesting.
        """
        for route, model, resource in (
                ("registry:wms-list", WebMapService, "WebMapService"),
                ("registry:csw-list", CatalogueService, "CatalogueService")):
            population = {str(service.pk) for service in model.objects.all()}
            self.assertTrue(population, f"{model.__name__} answers no service")
            attention = {str(service.pk) for service in model.objects.all()
                         if self.alerts(service).has_alert}
            for value, expected in (("true", attention),
                                    ("false", population - attention)):
                response = self.client.get(
                    reverse(route),
                    {"page[size]": "1",
                     f"fields[{resource}]": "id",
                     "filter[has_alert]": value},
                    HTTP_ACCEPT=JSONAPI)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(
                    response.json()["meta"]["pagination"]["count"],
                    len(expected),
                    msg=f"the tile of {model.__name__} with "
                        f"filter[has_alert]={value} counts another number "
                        f"than the attention answers; the annotations decide "
                        f"{sorted(expected)}")

    def test_an_alert_filter_still_decides_the_page(self):
        """The mask keeps the attention selectable where it was applied.

        The filters of the request name the annotations, so the statement
        of the page still evaluates them as its WHERE clause - only its
        SELECT is narrowed - and the page answers the services which the
        plain annotations answer.
        """
        page, _queries = self.list_page(
            "registry:wms-list", "title,has_alert", "WebMapService",
            **{"page[size]": str(len(self.wms_population)),
               "filter[hasAlert]": "true"})
        expected = {str(service.pk) for service in self.wms_population
                    if self.alerts(service).has_alert}
        self.assertEqual({resource["id"] for resource in page}, expected)
        for resource in page:
            self.assertTrue(resource["attributes"]["hasAlert"])

    def test_an_alert_sort_still_decides_the_page(self):
        page, _queries = self.list_page(
            "registry:wms-list", "title,monitoring_failed_at",
            "WebMapService",
            **{"page[size]": str(len(self.alerted)),
               "filter[hasAlert]": "true",
               "sort": "monitoringFailedAt"})
        expected = sorted(
            self.alerted,
            key=lambda service: self.alerts(service).monitoring_failed_at)
        self.assertEqual(
            [resource["id"] for resource in page],
            [str(service.pk) for service in expected])

    def test_the_page_of_a_catalogue_list_answers_only_its_own_alerts(self):
        """The harvest half of the attention is deferred as well."""
        page, queries = self.list_page(
            "registry:csw-list",
            "title,has_alert,harvest_aborted,harvest_incomplete",
            "CatalogueService")
        self.assertEqual(len(page), 1)
        self.assertAlertsNarrowedToPage(
            queries.captured_queries, "registry_catalogueservice", page)
        truth = self.alerts(
            CatalogueService.objects.get(pk=page[0]["id"]))
        self.assertEqual(
            page[0]["attributes"]["harvestAborted"], truth.harvest_aborted)
        self.assertEqual(
            page[0]["attributes"]["harvestIncomplete"],
            truth.harvest_incomplete)

    def test_the_page_needs_the_same_statements_when_more_services_exist(self):
        """The cost of a page belongs to its rows - not to the table.

        The same assertion which guards the detail (#1308), asked of the
        list: more services of the kind may not grow the statements which
        one small page of the kind answers.
        """
        fields = ("title,has_alert,monitoring_failed,update_failed")
        _page, before = self.list_page(
            "registry:wms-list", fields, "WebMapService",
            **{"filter[hasAlert]": "true"})
        for number in range(4):
            extra = WebMapService.objects.create(
                title=f"Grown WMS {number}",
                service_url=f"https://www.example.de/wms/grown/{number}",
                version=self.wms_one.version, origin=self.wms_one.origin,
                metadata_contact=self.wms_one.metadata_contact,
                service_contact=self.wms_one.service_contact)
            setting = self.monitoring_setting(extra)
            self.monitoring_run(setting, True, hours_ago=12)
            self.monitoring_run(setting, False, hours_ago=1)
            self.update_job(extra, JobState.ERROR, done_at=now())
        page, after = self.list_page(
            "registry:wms-list", fields, "WebMapService",
            **{"filter[hasAlert]": "true"})
        self.assertEqual(
            len(after.captured_queries), len(before.captured_queries),
            msg=f"one small page asked {len(before.captured_queries)} "
                f"statements before the table grew and "
                f"{len(after.captured_queries)} after it: "
                f"{[q['sql'][:80] for q in after.captured_queries]}")
        self.assertAlertsNarrowedToPage(
            after.captured_queries, "registry_webmapservice", page)

    def test_every_annotation_of_the_attention_can_be_deferred(self):
        """`defer_alert_annotations()` finds the attention by its names.

        The helpers which decide the alerts are named with the `alert_`
        prefix, the attributes of a kind by the kind itself; an annotation
        added outside both halves would silently stay in the SELECT of
        every page statement - the cost of #1424 for that name. This names
        the violation instead of letting it degrade the pages unnoticed.
        """
        for model in (WebMapService, CatalogueService):
            annotated = model.objects.with_alert_information()
            added = (set(annotated.query.annotations)
                     - set(model.objects.all().query.annotations))
            self.assertTrue(added)
            deferred = set(alert_annotation_names(annotated))
            self.assertEqual(
                added, deferred,
                msg=f"{sorted(added - deferred)} are annotated by "
                    f"`alert_annotations()` of {model.__name__} but "
                    f"`alert_annotation_names()` does not find them - the "
                    f"pages of the kind keep paying their derivation")


#: the scale of the measured live rig of #1308, which `seed_alert_scale()`
#: reproduces: map services and the monitoring runs each of them answers
SERVICES = 14189
RUNS_PER_SERVICE = 19


def seed_alert_scale(case):
    """Seed the scale of the measured live rig; answer (services, runs).

    The fixture both alert benchmarks measure against: 14,189 map services
    (the count of the measured live rig) on the PostGIS of the development
    stack, one monitoring setting (as two tables, like every real setting)
    and 19 monitoring runs with their probe results per service (about
    270,000 seeded rows), seeded with set-based SQL over the row shapes the
    ORM creates, then ANALYZE. `case` is the test which asks for it: the
    runs and jobs of the fixture are created through its helpers.
    """
    # the row shapes the seed copies: one setting and one run as the ORM
    # creates them, including the probe result of the run. The callback
    # which dispatches the run to a worker is dropped - a
    # `TransactionTestCase`, which both benchmarks are, has no
    # `captureOnCommitCallbacks()` to capture it with - because they measure
    # reads, they never monitor anything.
    with patch("django.db.transaction.on_commit"):
        setting = case.monitoring_setting(case.wms_one)
        template_run = case.monitoring_run(setting, True, hours_ago=1)
    with connections["default"].cursor() as cursor:
        # services: every column of the fixture service, its own id,
        # title and url - the seed is data, not an import, so history
        # and triggers of the ORM path are no part of it
        cursor.execute("""
            INSERT INTO registry_webmapservice
            SELECT (SELECT
                        jsonb_populate_record(
                            NULL::registry_webmapservice,
                            (to_jsonb(s) - 'id' - 'title' - 'service_url'
                             || jsonb_build_object(
                                    'id', gen_random_uuid(),
                                    'title', 'Bench WMS ' || g,
                                    'service_url',
                                    'https://bench.example.de/' || g)))).*
            FROM registry_webmapservice s, generate_series(1, %s) g
            WHERE s.id = %s
        """, [SERVICES - 2, case.wms_one.pk])
        # the settings inherit django_celery_beat's PeriodicTask over a
        # parent table - so a seeded setting is two rows: the task (whose
        # `name` is unique and carries the service id, which is how the
        # child rows find their parent) and the child row itself. `INSERT
        # INTO … SELECT` answers no column default, so the id of the task
        # comes from its own sequence.
        cursor.execute("""
            WITH new_tasks AS (
                INSERT INTO django_celery_beat_periodictask
                SELECT (SELECT
                            jsonb_populate_record(
                                NULL::django_celery_beat_periodictask,
                                (to_jsonb(t) - 'id' - 'name'
                                 || jsonb_build_object(
                                        'id', nextval(
                                            'django_celery_beat_periodictask'
                                            '_id_seq'),
                                        'name', 'bench-' || v.id)))).*
                FROM django_celery_beat_periodictask t,
                     registry_webmapservice v
                WHERE t.id = (SELECT periodictask_ptr_id
                              FROM registry_webmapservicemonitoringsetting
                              WHERE service_id = %s)
                  AND NOT EXISTS (
                      SELECT 1 FROM registry_webmapservicemonitoringsetting s
                      WHERE s.service_id = v.id)
                RETURNING id,
                          substring(name from '^bench-(.*)$')::uuid
                              AS service_id
            )
            INSERT INTO registry_webmapservicemonitoringsetting
                (periodictask_ptr_id, service_id)
            SELECT id, service_id FROM new_tasks
        """, [case.wms_one.pk])
        # runs: the row shape of the template run, 19 per seeded setting,
        # spread over the 30 days of the live rig's run history; the id of
        # a run is the sequence of its table, its setting the seeded task
        cursor.execute("""
            INSERT INTO registry_webmapservicemonitoringrun
                (date_created, date_done, background_process_id, setting_id)
            SELECT now() - interval '30 days' + r.n * interval '1 hour',
                   now() - interval '30 days' + r.n * interval '1 hour',
                   t.background_process_id,
                   c.periodictask_ptr_id
            FROM registry_webmapservicemonitoringsetting c
            JOIN django_celery_beat_periodictask p
              ON p.id = c.periodictask_ptr_id
            CROSS JOIN generate_series(1, %s) r(n)
            CROSS JOIN registry_webmapservicemonitoringrun t
            WHERE t.id = %s
              AND p.name LIKE 'bench-%%'
              AND NOT EXISTS (
                  SELECT 1 FROM registry_webmapservicemonitoringrun x
                  WHERE x.setting_id = c.periodictask_ptr_id)
        """, [RUNS_PER_SERVICE, template_run.pk])
        # the probe result of every seeded run - the subqueries of the
        # monitoring alert look these up per service. Like the task above, the
        # id comes from the sequence of its table: `INSERT INTO … SELECT`
        # answers no column default.
        cursor.execute("""
            INSERT INTO registry_getcapabilitiesproberesult
            SELECT (SELECT
                        jsonb_populate_record(
                            NULL::registry_getcapabilitiesproberesult,
                            (to_jsonb(t) - 'id' - 'run_id'
                             || jsonb_build_object(
                                    'id', nextval(
                                        'registry_getcapabilitiesproberesult'
                                        '_id_seq'),
                                    'run_id', r.id)))).*
            FROM registry_getcapabilitiesproberesult t,
                 registry_webmapservicemonitoringrun r
            WHERE t.run_id = %s
              AND NOT EXISTS (
                  SELECT 1 FROM registry_getcapabilitiesproberesult x
                  WHERE x.run_id = r.id)
        """, [template_run.pk])
        for table in ("registry_webmapservice",
                      "django_celery_beat_periodictask",
                      "registry_webmapservicemonitoringrun",
                      "registry_getcapabilitiesproberesult"):
            cursor.execute("ANALYZE " + table)
        cursor.execute(
            "SELECT (SELECT count(*) FROM registry_webmapservice), "
            "(SELECT count(*) FROM registry_webmapservicemonitoringrun)")
        services, runs = cursor.fetchone()
    return services, runs


class ServiceDetailAlertBenchmark(ServiceAlertsMixin, TransactionTestCase):
    """The measured benchmark of the detail request of a service (#1308).

    NOT A CI TEST - it is skipped unless the environment names it, because it
    measures seconds and not shapes; the shape which the measurement relies on
    is guarded by `ServiceDetailAlertScanTest` in every run. The AC of #1308
    ask for a fixed, documented fixture and a warm median instead of a
    wall-clock threshold on a tiny database.

    The fixture is `seed_alert_scale()`. The measurement: an
    admin retrieve of one fixed service, then 25 further retrieves; the
    reported numbers are the median and the p95 of those 25 and the number of
    SQL statements of one warm retrieve. The database is idle besides the
    requests of the measurement.

    The live rig measured 18.7 s on an idle rig of the same service count;
    that hardware is not this rig, so baseline and fix must be read on one
    machine - run the same command at the head of the fix and at the commit
    before it (``MRMAP_ALERT_DETAIL_BENCHMARK_RUNS`` lowers the repetition
    count while the slow head is measured):

        MRMAP_ALERT_DETAIL_BENCHMARK=1 docker compose ... run --rm \
            django-tests python manage.py test \
            tests.django.registry.tests_service_alerts.ServiceDetailAlertBenchmark \
            --noinput --keepdb
    """

    ITERATIONS = int(os.environ.get("MRMAP_ALERT_DETAIL_BENCHMARK_RUNS", "25"))

    @skipUnless(
        os.environ.get("MRMAP_ALERT_DETAIL_BENCHMARK") == "1",
        "opt-in benchmark of #1308; the shape guard runs in every CI run")
    def test_warm_median_and_statement_count_of_one_detail(self):
        from statistics import median

        services, runs = seed_alert_scale(self)
        url = reverse("registry:wms-detail", kwargs={"pk": WMS_ONE})
        for _ in range(3):  # warm-up: plan cache and relation caches
            self.assertEqual(self.client.get(
                url, HTTP_ACCEPT=JSONAPI).status_code, 200)

        durations = []
        for _ in range(self.ITERATIONS):
            started = perf_counter()
            self.assertEqual(self.client.get(
                url, HTTP_ACCEPT=JSONAPI).status_code, 200)
            durations.append(perf_counter() - started)
        durations.sort()
        with CaptureQueriesContext(connections["default"]) as queries:
            self.assertEqual(self.client.get(
                url, HTTP_ACCEPT=JSONAPI).status_code, 200)
        outer = ServiceDetailAlertScanTest.outer_reads(
            queries.captured_queries, "registry_webmapservice")
        narrowed = all(
            '"registry_webmapservice"."id" =' in read for read in outer)
        # the nearest-rank p95 of the sorted durations
        p95 = durations[max(0, math.ceil(0.95 * len(durations)) - 1)]
        print(
            "ALERT-DETAIL-BENCHMARK "
            f"services={services} runs={runs} iterations={self.ITERATIONS} "
            f"median_s={median(durations):.3f} p95_s={p95:.3f} "
            f"statements={len(queries.captured_queries)} "
            f"service_table_reads={len(outer)} reads_narrowed={narrowed}",
            flush=True)


class ServiceAlertTileBenchmark(ServiceAlertsMixin, TransactionTestCase):
    """The measured benchmark of the alert tiles of a service list (#1824).

    NOT A CI TEST - it is skipped unless the environment names it, because it
    measures seconds and not shapes; the shape the measurement relies on is
    guarded by `ServiceListAlertScanTest` and by
    `AlertCountShapeTest.test_the_alert_filter_of_a_one_row_page_asks_no_derivation`
    in every run.

    The fixture is `seed_alert_scale()`, plus one update
    job which waits and the stored rows of the alerts - a deployment whose
    refresh ran, which is the state the condition of `filter[has_alert]` reads
    since #1824. The measurement: the request the shipped tiles send,
    `page[size]=1` with the sparsest fieldset of the resource, once per state
    of attention; the reported numbers are the median and the p95 of 25 warm
    requests of each arm, their statement count, whether their COUNT still
    derives the attention, and whether a request of them crossed the threshold
    the slow-request middleware of #888, retired by #1782, dumped at
    (`MRMAP_SLOW_REQUEST_THRESHOLD_MS`,
    400 ms by default - the AC of #1824 ask for no dump of this query string).

    The live rig measured 5.4-6.0 s per tile request at 35,349 services, 98 %
    of it in one `COUNT(*)`; that hardware is not this rig, so read the numbers
    of one machine against each other - the same command at the head of the fix
    and at the commit before it (``MRMAP_ALERT_DETAIL_BENCHMARK_RUNS`` lowers
    the repetition count while the slow head is measured):

        MRMAP_ALERT_TILE_BENCHMARK=1 docker compose ... run --rm \
            django-tests python manage.py test \
            tests.django.registry.tests_service_alerts.ServiceAlertTileBenchmark \
            --noinput --keepdb
    """

    TILE_ITERATIONS = int(os.environ.get("MRMAP_ALERT_DETAIL_BENCHMARK_RUNS", "25"))
    SLOW_MS = int(os.environ.get("MRMAP_SLOW_REQUEST_THRESHOLD_MS", "400"))

    @skipUnless(
        os.environ.get("MRMAP_ALERT_TILE_BENCHMARK") == "1",
        "opt-in benchmark of #1824; the shape guard runs in every CI run")
    def test_tile_requests_of_a_list_are_no_slow_request(self):
        from statistics import median

        services, _runs = seed_alert_scale(self)
        # one service of the deployment needs attention, so that the tile of
        # the attention counts something - a 0 would make the arm meaningless.
        # The invalidation the write of the job triggers is dropped: the
        # refresh below writes the rows the request of the tile reads.
        with patch("django.db.transaction.on_commit"):
            self.update_job(self.wms_one, JobState.REVIEW_REQUIRED)
        self.refresh_alerts()

        url = reverse("registry:wms-list")
        tile = {"page[size]": "1", "fields[WebMapService]": "id"}
        reported = []
        for value in ("true", "false"):
            query = dict(tile, **{"filter[has_alert]": value})
            for _ in range(3):  # warm-up: plan cache and relation caches
                self.assertEqual(self.client.get(
                    url, query, HTTP_ACCEPT=JSONAPI).status_code, 200)
            durations = []
            for _ in range(self.TILE_ITERATIONS):
                started = perf_counter()
                response = self.client.get(url, query, HTTP_ACCEPT=JSONAPI)
                durations.append(perf_counter() - started)
                self.assertEqual(response.status_code, 200)
                self.assertGreater(
                    len(response.json()["data"]), 0,
                    f"filter[has_alert]={value} answers no row of the fixture")
            durations.sort()
            with CaptureQueriesContext(connections["default"]) as queries:
                self.assertEqual(self.client.get(
                    url, query, HTTP_ACCEPT=JSONAPI).status_code, 200)
            counts = [
                q["sql"] for q in queries.captured_queries
                if q["sql"].lstrip().lower().startswith("select count")
                and 'from "registry_webmapservice"' in q["sql"].lower()]
            p95 = durations[max(0, math.ceil(0.95 * len(durations)) - 1)]
            reported.append(
                f"has_alert={value} median_s={median(durations):.3f} "
                f"p95_s={p95:.3f} "
                f"statements={len(queries.captured_queries)} "
                f"counts={len(counts)} "
                f"count_derives_alerts="
                f"{any('monitoringrun' in c.lower() for c in counts)} "
                f"over_slow_threshold={p95 * 1000 > self.SLOW_MS}")
        print(
            "ALERT-TILE-BENCHMARK "
            f"services={services} iterations={self.TILE_ITERATIONS} "
            f"slow_threshold_ms={self.SLOW_MS} " + " | ".join(reported),
            flush=True)


class ServiceAlertRefreshScheduleTest(TestCase):
    """The schedule which keeps the stored rows current (#1030).

    The schedules which become overdue by the clock alone have to be answered
    without a write - beat rewrites the rows on the interval the header poll
    used to rely on for exactly this.
    """

    def test_the_refresh_is_scheduled(self):
        from django_celery_beat.models import IntervalSchedule, PeriodicTask
        from registry.apps import (SERVICE_ALERT_REFRESH_SECONDS,
                                   SERVICE_ALERT_REFRESH_TASK_NAME,
                                   create_service_alert_refresh_task)
        create_service_alert_refresh_task(sender=None)
        create_service_alert_refresh_task(sender=None)
        task = PeriodicTask.objects.get(
            name=SERVICE_ALERT_REFRESH_TASK_NAME)
        self.assertEqual(task.task,
                         'registry.tasks.alerts.refresh_service_alerts')
        self.assertEqual(
            task.interval,
            IntervalSchedule.objects.get(
                every=SERVICE_ALERT_REFRESH_SECONDS,
                period=IntervalSchedule.SECONDS))
        self.assertEqual(PeriodicTask.objects.filter(
            name=SERVICE_ALERT_REFRESH_TASK_NAME).count(), 1)
