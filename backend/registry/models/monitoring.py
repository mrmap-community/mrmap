import json
import math
from datetime import timedelta
from io import BytesIO
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from uuid import uuid4

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.contrib.gis.db import models
from django.contrib.gis.db import models as gis_models
from django.contrib.gis.gdal import GDALException
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.db.models.fields import BooleanField, CharField
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_celery_beat.models import PeriodicTask
from epsg_cache.utils import get_epsg_srid
from extras.scheduling import next_run_expected_at
from MrMap import celery_queues
from notify.enums import ProcessNameEnum, ProcessStatusEnum
from registry.helper.xml import parse_untrusted
from PIL import Image, UnidentifiedImageError
from registry.managers.monitoring import (MonitoringRunManager,
                                          ProbeManager,
                                          ProbeResultManager)
from registry.models.metadata import MimeType, ReferenceSystem
from registry.models.service import (CatalogueService, FeatureType, Layer,
                                     WebFeatureService, WebMapService)
from registry.ows_lib.wms.wms import CRS_84, EPSG_4326
from requests import Request, Response
from requests.exceptions import ConnectTimeout, ReadTimeout, RequestException
from system.retention_selection import select_eligible

#: content types whose response body a probe keeps as an artifact of the
#: execution (#682). Everything else stays out of the storage on purpose:
#: the artifact endpoint serves what it stores inline and a stored document
#: must never carry active content, so html, svg and unknown types are not
#: kept even though their size would fit
STORED_RESPONSE_CONTENT_TYPES = frozenset({
    "image/png",
    "image/jpeg",
    "image/gif",
    "application/xml",
    "text/xml",
    "application/gml+xml",
    "application/json",
    "text/plain",
})

#: query parameters whose value names the caller rather than the request;
#: the uri of a probe is answered to the monitoring UI with these values
#: replaced (#682)
SENSITIVE_QUERY_PARAMS = frozenset({
    "token", "apikey", "api_key", "api-key", "key", "password", "passwd",
    "secret", "bearer", "signature",
})


def probe_response_artifact_path(instance, filename):
    """Where the stored response body of one probe result lives.

    The name below the result directory is fixed: nothing derived from a
    remote response - neither its filename nor its content type - reaches the
    path of the storage, the route names the result and the stored content
    type names the body (#682).
    """
    return 'probe_responses/{0}.{1}/{2}/response'.format(
        instance._meta.app_label, instance._meta.model_name, instance.pk)


class MonitoringSettingMixin:
    """Shared behaviour of the monitoring settings of a registered service.

    Concrete settings are based on django_celery_beat's `PeriodicTask` and are
    always bound to one service. The task to create a monitoring run and the
    queue to run it in are configured by the concrete setting.
    """

    #: dotted path of the task which creates a monitoring run for the setting
    MONITORING_TASK = None

    @property
    def next_run_expected_at(self):
        return next_run_expected_at(self)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if not self.pk:
            if not self.task:
                self.task = self.MONITORING_TASK
            if not self.queue:
                # the queue of the monitoring work, named by the one module
                # which holds the names; it must stay what the task behind
                # MONITORING_TASK declares (#1455)
                self.queue = celery_queues.MONITORING
            if not self.name:
                self.name = str(uuid4())
            if not self.kwargs or self.kwargs == '{}':
                self.kwargs = json.dumps({
                    "name": str(self.name),
                })


MONITORED_SERVICE_HELP_TEXT = _("this is the service which shall be monitored")


class WebMapServiceMonitoringSetting(MonitoringSettingMixin, PeriodicTask):
    MONITORING_TASK = "registry.tasks.monitoring.create_wms_monitoring_run"

    service: WebMapService = models.ForeignKey(
        to=WebMapService,
        on_delete=models.CASCADE,
        related_name="web_map_service_monitorings",
        related_query_name="web_map_service_monitoring",
        verbose_name=_("web map service"),
        help_text=MONITORED_SERVICE_HELP_TEXT)


class WebFeatureServiceMonitoringSetting(MonitoringSettingMixin, PeriodicTask):
    MONITORING_TASK = "registry.tasks.monitoring.create_wfs_monitoring_run"

    service: WebFeatureService = models.ForeignKey(
        to=WebFeatureService,
        on_delete=models.CASCADE,
        related_name="web_feature_service_monitorings",
        related_query_name="web_feature_service_monitoring",
        verbose_name=_("web feature service"),
        help_text=MONITORED_SERVICE_HELP_TEXT)


class CatalogueServiceMonitoringSetting(MonitoringSettingMixin, PeriodicTask):
    MONITORING_TASK = "registry.tasks.monitoring.create_csw_monitoring_run"

    service: CatalogueService = models.ForeignKey(
        to=CatalogueService,
        on_delete=models.CASCADE,
        related_name="catalogue_service_monitorings",
        related_query_name="catalogue_service_monitoring",
        verbose_name=_("catalogue service"),
        help_text=MONITORED_SERVICE_HELP_TEXT)


class MonitoringRun(models.Model):
    """Baseclass of one monitoring run of a registered service.

    A run is created by the periodic task of a monitoring setting and dispatches
    the execution of its probes as soon as it is created.
    """

    date_created = models.DateTimeField(
        # Do not use this setting.
        # From django docs: Automatically set the field to now when the object is first created.
        # Useful for creation of timestamps. Note that the current date is always used;
        # it’s not just a default value that you can override.
        # So even if you set a value for this field when creating the object, it will be ignored.
        # If you want to be able to modify this field, set the following instead of auto_now_add=True:
        # auto_now_add=True,
        default=now,
        verbose_name=_('Created DateTime'),
        help_text=_('Datetime field when the run was created in UTC'),
        null=True,
        blank=True)
    date_done = models.DateTimeField(
        # Do not use this setting.
        # From django docs: Automatically set the field to now when the object is first created.
        # Useful for creation of timestamps. Note that the current date is always used;
        # it’s not just a default value that you can override.
        # So even if you set a value for this field when creating the object, it will be ignored.
        # If you want to be able to modify this field, set the following instead of auto_now_add=True:
        # auto_now_add=True,
        default=now,
        verbose_name=_('Done DateTime'),
        help_text=_('Datetime field when the run was done in UTC'),
        null=True,
        blank=True)

    objects = MonitoringRunManager()

    background_process = models.ForeignKey(
        to="notify.BackgroundProcess",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        # the field is defined on an abstract base model, so the names of the
        # relations have to be unique per concrete model
        related_name='%(class)s_processes',
        related_query_name='%(class)s_process',
        verbose_name=_('background process'),
        help_text=_('the background process which reports this run'))

    class Meta:
        abstract = True

    def dispatch_run(self) -> None:
        """Dispatch the celery task which executes the probes of this run."""
        raise NotImplementedError

    @classmethod
    def failing_probe_checks(cls) -> dict:
        """Describe the probe results which decide about the success of a run.

        Returns:
            dict: mapping of an annotation name to the result model and the
                query which matches failing results of this kind.
        """
        raise NotImplementedError

    def save(self, *args, **kwargs) -> None:
        adding = self._state.adding
        if adding and self.background_process_id is None:
            self.background_process = self.build_process()
        ret = super().save(*args, **kwargs)
        if adding:
            transaction.on_commit(
                lambda: self.dispatch_run()
            )
        return ret

    def build_process(self):
        """Build the process which reports this run in the background activity.

        Returns:
            BackgroundProcess: a pending process naming the monitored service
        """
        # imported here, because the process only reports this run and is not a
        # part of its result
        from notify.models import BackgroundProcess

        service = self.setting.service if self.setting_id else None
        title = getattr(service, 'title', None)
        return BackgroundProcess.objects.create(
            phase="Background process created",
            process_type=ProcessNameEnum.MONITORING.value,
            description=f"Monitoring of the service {title}"[:512] if title
            else "Monitoring of a registered service",
            related_resource_type=ContentType.objects.get_for_model(service)
            if service else None,
            related_id=service.pk if service else None)

    def report_process(self, status, phase=None, total_steps=None,
                       step_done=False):
        """Mirror the state of this run in the process which reports it.

        Args:
            status (ProcessStatusEnum): the status to report
            phase (str): current phase of the run, optional
            total_steps (int): amount of steps the run is made of, optional
            step_done (bool): whether a step of the run was done, optional

        Returns:
            int: amount of processes which were updated
        """
        from notify.models import BackgroundProcess

        return BackgroundProcess.objects.report(
            self.background_process_id, status, phase=phase,
            total_steps=total_steps, step_done=step_done)

    def fail_process(self, error):
        """Report that the checks of this run cannot be executed at all.

        A probe which raises does not reach the task which finishes a run, so
        without this report the run would stay as running in the overview
        of the background activity although it ended.
        """
        from notify.models import BackgroundProcess

        BackgroundProcess.objects.log(
            self.background_process_id, f"An error occurred: {error}")
        return self.report_process(
            ProcessStatusEnum.FAILED,
            phase=f"An error occurred: {str(error)[:400]}")

    @classmethod
    def for_retention(cls, *, cutoff, age_seconds=None, cap=None, floor=0,
                      limit=None, pks=None, scope_offset=0):
        """The runs one bounded retention batch may consider (#1504).

        The read plan of ``system.retention_cleanup`` on the runs of one
        monitoring setting, which is the scope the cap and the floor are
        counted in (#1397). The arithmetic — age OR cap, the floor, the stable
        ``(timestamp, pk)`` order, the paging over settings — is
        :func:`system.retention_selection.select_eligible`; what is this
        table's business and lives here are the four holds of
        :func:`_run_retention_guards`, each named so the preview of #1499 can
        tell an operator why a run stayed: the run which has not closed, the
        newest successful and the newest failing run of the setting, and the
        run whose results still name stored response artifacts.

        Taking a run takes its probe results with it, which is right for a
        whole history rolling off: a run without results annotates as
        successful, so only the selection of the results themselves
        (:meth:`ProbeResult.for_retention`) must never cut the failing checks
        out of a run which stays.

        Args:
            cutoff (datetime): the one instant the fire decides against.
            age_seconds (int|None): the age bound, None when age does not bound.
            cap (int|None): newest runs per setting the count protects.
            floor (int): newest runs per setting the protected floor protects.
            limit (int|None): the most ids this batch may answer.
            pks (iterable|None): the ids to re-check under the lock instead of
                choosing new ones.
            scope_offset (int): the first setting scope of the page.

        Returns:
            system.retention_selection.RetentionSelection: the eligible ids and
            the counts of what each hold answered.
        """
        return select_eligible(
            cls.objects.all(),
            scope_field="setting",
            time_field="date_created",
            protected=_run_retention_guards(cls),
            cutoff=cutoff, age_seconds=age_seconds, cap=cap, floor=floor,
            limit=limit, pks=pks, scope_offset=scope_offset)


class WebMapServiceMonitoringRun(MonitoringRun):
    setting: WebMapServiceMonitoringSetting = models.ForeignKey(
        to=WebMapServiceMonitoringSetting,
        on_delete=models.CASCADE,
    )

    class Meta:
        # the newest run of one service answers its monitoring alerts - the
        # join over the setting leaves the index of this run table sorted for
        # the `ORDER BY date_created DESC LIMIT 1` of the top-N (#1030)
        indexes = [models.Index(fields=["setting", "-date_created"])]

    def dispatch_run(self) -> None:
        from registry.tasks.monitoring import run_wms_monitoring

        run_wms_monitoring.apply_async(args=(self.pk,))

    @classmethod
    def failing_probe_checks(cls) -> dict:
        return {
            "is_get_capabilities_failed": (
                GetCapabilitiesProbeResult,
                models.Q(check_response_is_valid_xml_success=False) |
                models.Q(check_response_does_contain_success=False) |
                models.Q(check_response_does_not_contain_success=False)
            ),
            "is_get_map_failed": (
                GetMapProbeResult,
                models.Q(check_response_image_success=False) |
                models.Q(check_response_does_not_contain_success=False)
            ),
        }


class WebFeatureServiceMonitoringRun(MonitoringRun):
    setting: WebFeatureServiceMonitoringSetting = models.ForeignKey(
        to=WebFeatureServiceMonitoringSetting,
        on_delete=models.CASCADE,
    )

    class Meta:
        # the newest run of one service answers its monitoring alerts - the
        # join over the setting leaves the index of this run table sorted for
        # the `ORDER BY date_created DESC LIMIT 1` of the top-N (#1030)
        indexes = [models.Index(fields=["setting", "-date_created"])]

    def dispatch_run(self) -> None:
        from registry.tasks.monitoring import run_wfs_monitoring

        run_wfs_monitoring.apply_async(args=(self.pk,))

    @classmethod
    def failing_probe_checks(cls) -> dict:
        return {
            "is_get_capabilities_failed": (
                WebFeatureServiceGetCapabilitiesProbeResult,
                models.Q(check_response_is_valid_xml_success=False) |
                models.Q(check_response_does_contain_success=False) |
                models.Q(check_response_does_not_contain_success=False)
            ),
            "is_get_feature_failed": (
                WebFeatureServiceGetFeatureProbeResult,
                models.Q(check_response_is_valid_xml_success=False) |
                models.Q(check_response_does_contain_success=False) |
                models.Q(check_response_does_not_contain_success=False)
            ),
        }


class CatalogueServiceMonitoringRun(MonitoringRun):
    setting: CatalogueServiceMonitoringSetting = models.ForeignKey(
        to=CatalogueServiceMonitoringSetting,
        on_delete=models.CASCADE,
    )

    class Meta:
        # the newest run of one service answers its monitoring alerts - the
        # join over the setting leaves the index of this run table sorted for
        # the `ORDER BY date_created DESC LIMIT 1` of the top-N (#1030)
        indexes = [models.Index(fields=["setting", "-date_created"])]

    def dispatch_run(self) -> None:
        from registry.tasks.monitoring import run_csw_monitoring

        run_csw_monitoring.apply_async(args=(self.pk,))

    @classmethod
    def failing_probe_checks(cls) -> dict:
        return {
            "is_get_capabilities_failed": (
                CatalogueServiceGetCapabilitiesProbeResult,
                models.Q(check_response_is_valid_xml_success=False) |
                models.Q(check_response_does_contain_success=False) |
                models.Q(check_response_does_not_contain_success=False)
            ),
            "is_get_records_failed": (
                CatalogueServiceGetRecordsProbeResult,
                models.Q(check_response_is_valid_xml_success=False) |
                models.Q(check_response_does_contain_success=False) |
                models.Q(check_response_does_not_contain_success=False)
            ),
        }


class ProbeResult(models.Model):
    status_code: int = models.SmallIntegerField(
        editable=False,
        null=True,
        blank=True,
        default=None,
        verbose_name=_("HTTP status code"),
        help_text=_("The http status code of the response"))
    monitored_uri: str = models.URLField(
        max_length=4096,
        editable=False,
        verbose_name=_("monitored uri"),
        help_text=_("This is the url which was monitored"))
    request_duration: timedelta = models.DurationField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("request duration"),
        help_text=_("elapsed time of the request"))
    date_created = models.DateTimeField(
        # Do not use this setting.
        # From django docs: Automatically set the field to now when the object is first created.
        # Useful for creation of timestamps. Note that the current date is always used;
        # it’s not just a default value that you can override.
        # So even if you set a value for this field when creating the object, it will be ignored.
        # If you want to be able to modify this field, set the following instead of auto_now_add=True:
        # auto_now_add=True,
        default=now,
        verbose_name=_('Created DateTime'),
        help_text=_('Datetime field when the task result was created in UTC'))
    date_done = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Completed DateTime'),
        help_text=_('Datetime field when the task was completed in UTC'))

    response_body = models.FileField(
        upload_to=probe_response_artifact_path,
        max_length=1024,
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("response body"),
        help_text=_(
            "the body of the response as the service answered it at "
            "execution time, if it was safe and small enough to keep"))
    response_content_type = models.CharField(
        max_length=256,
        blank=True,
        default="",
        editable=False,
        verbose_name=_("response content type"),
        help_text=_("the content type the service answered with"))
    response_size = models.BigIntegerField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("response size"),
        help_text=_("the amount of bytes the response body carried"))
    request_error = models.TextField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("request error"),
        help_text=_(
            "the failure which prevented the request from being answered"))
    error_detail = models.TextField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("error detail"),
        help_text=_(
            "an excerpt of the body which answered a failed request"))

    # the sweep over the stored response artifacts reads through this plan;
    # every concrete result model inherits the manager from the base
    objects = ProbeResultManager()

    class Meta:
        abstract = True
        ordering = ['-date_done', ]
        get_latest_by = ('date_done')

    @property
    def has_response_artifact(self) -> bool:
        """Whether the body of this response is stored as an artifact.

        The stored name answers this; whether the storage still holds the
        file is the question of the artifact endpoint itself (#1150 showed
        that a name without a file happens).
        """
        return bool(self.response_body)

    @property
    def response_artifact_expired(self) -> bool:
        """Whether the retention of the stored artifact has passed.

        The sweep which takes the artifacts back runs on its schedule, so
        between the retention moment and the sweep the artifact is still
        there but already of no use; the artifact endpoint refuses it as
        gone. A retention of 0 keeps the artifacts until an operator
        removes them.
        """
        retention_days = settings.MONITORING_PROBE_RESPONSE_RETENTION_DAYS
        if retention_days <= 0 or not self.has_response_artifact:
            return False
        if self.date_created is None:
            return False
        return self.date_created < now() - timedelta(days=retention_days)

    @classmethod
    def for_retention(cls, *, cutoff, age_seconds=None, cap=None, floor=0,
                      limit=None, pks=None, scope_offset=0):
        """The results one bounded retention batch may consider (#1504).

        The read plan of ``system.retention_cleanup`` on the results of one
        run, which is the scope the cap and the floor are counted in (#1397),
        built with :func:`system.retention_selection.select_eligible`. Next to
        the holds of its run (:func:`_result_retention_guards` asks them as
        membership of subqueries of the run table, so a result never outlives
        the protection of its run) this table owns two more, each named for
        the preview of #1499:

        *   a failing check is what makes its run read as failed —
            ``registry/managers/monitoring.py`` annotates the success of a run
            by the **absence** of failing results, so taking the failing
            results of a run which stays fabricates a healthy service. The
            history of a failure leaves with its run, never row by row.
        *   a result which still names its stored response body is file
            lifecycle work: the sweep of the ``probe_responses`` namespace
            (#682, #1501) takes the bytes and clears the name first, because
            deleting the row alone would drop the file without a deletion
            intent and leave the inventory pointing at a row which is gone.

        Args:
            cutoff (datetime): the one instant the fire decides against.
            age_seconds (int|None): the age bound, None when age does not bound.
            cap (int|None): newest results per run the count protects.
            floor (int): newest results per run the protected floor protects.
            limit (int|None): the most ids this batch may answer.
            pks (iterable|None): the ids to re-check under the lock instead of
                choosing new ones.
            scope_offset (int): the first run scope of the page.

        Returns:
            system.retention_selection.RetentionSelection: the eligible ids and
            the counts of what each hold answered.
        """
        run_model = cls._meta.get_field("run").related_model
        return select_eligible(
            cls.objects.all(),
            scope_field="run",
            time_field="date_created",
            protected=_result_retention_guards(cls, run_model),
            cutoff=cutoff, age_seconds=age_seconds, cap=cap, floor=floor,
            limit=limit, pks=pks, scope_offset=scope_offset)

    @property
    def redacted_monitored_uri(self) -> str:
        """The uri which was monitored, without the values which name a caller.

        The uri of a probe is the request an inspector may want to copy; a
        service may carry its credentials in the userinfo of the authority
        or in a query parameter, and those values do not belong into the
        answer of an api (#682).
        """
        if not self.monitored_uri:
            return ""
        parsed = urlparse(self.monitored_uri)
        netloc = parsed.netloc
        if "@" in netloc:
            userinfo, _, host = netloc.rpartition("@")
            user, sep, password = userinfo.partition(":")
            if sep and password:
                # the user may stay to name the account which hit the
                # service, the password never: without the separator there
                # is no secret in the userinfo to hide (#682)
                netloc = f"{user}:***@{host}"
            else:
                netloc = f"{userinfo}@{host}"
        if parsed.query:
            pairs = parse_qsl(parsed.query, keep_blank_values=True)
            query = urlencode([
                (name, "***" if name.lower() in SENSITIVE_QUERY_PARAMS
                 else value)
                for name, value in pairs])
            parsed = parsed._replace(query=query)
        return urlunparse(parsed._replace(netloc=netloc))


class XmlContentCheckResult(models.Model):
    """Mixin of probe results which validate the xml content of a response."""

    check_response_is_valid_xml_success = BooleanField(
        null=True, blank=True, default=None)
    check_response_is_valid_xml_message = models.TextField(
        null=True, blank=True, default=None)

    check_response_does_contain_success = BooleanField(
        null=True, blank=True, default=None)
    check_response_does_contain_message = models.TextField(
        null=True, blank=True, default=None)

    class Meta:
        abstract = True


class ExceptionResponseCheckResult(models.Model):
    """Mixin of probe results which reject error messages in a response."""

    check_response_does_not_contain_success = BooleanField(
        null=True, blank=True, default=None)
    check_response_does_not_contain_message = models.TextField(
        null=True, blank=True, default=None)

    class Meta:
        abstract = True


RELATED_SETTING = "%(app_label)s_%(class)s"

RELATED_SETTING_PLURAL = "%(app_label)s_%(class)ss"


class WebMapServiceProbeResult(ProbeResult):
    run = models.ForeignKey(
        to=WebMapServiceMonitoringRun,
        on_delete=models.CASCADE,
        related_name=RELATED_SETTING_PLURAL,
        related_query_name=RELATED_SETTING,
        verbose_name=_("Run"),
    )

    class Meta(ProbeResult.Meta):
        abstract = True


class GetCapabilitiesProbeResult(
        WebMapServiceProbeResult,
        XmlContentCheckResult,
        ExceptionResponseCheckResult):

    class Meta(WebMapServiceProbeResult.Meta):
        # Inheritate meta
        pass


class GetMapProbeResult(
        WebMapServiceProbeResult,
        ExceptionResponseCheckResult):
    check_response_image_success = BooleanField(
        null=True, blank=True, default=None)
    check_response_image_message = models.TextField(
        null=True, blank=True, default=None)

    class Meta(WebMapServiceProbeResult.Meta):
        # Inheritate meta
        pass


class WebFeatureServiceProbeResult(ProbeResult):
    run = models.ForeignKey(
        to=WebFeatureServiceMonitoringRun,
        on_delete=models.CASCADE,
        related_name=RELATED_SETTING_PLURAL,
        related_query_name=RELATED_SETTING,
        verbose_name=_("Run"),
    )

    class Meta(ProbeResult.Meta):
        abstract = True


class WebFeatureServiceGetCapabilitiesProbeResult(
        WebFeatureServiceProbeResult,
        XmlContentCheckResult,
        ExceptionResponseCheckResult):

    class Meta(WebFeatureServiceProbeResult.Meta):
        # Inheritate meta
        pass


class WebFeatureServiceGetFeatureProbeResult(
        WebFeatureServiceProbeResult,
        XmlContentCheckResult,
        ExceptionResponseCheckResult):

    class Meta(WebFeatureServiceProbeResult.Meta):
        # Inheritate meta
        pass


class CatalogueServiceProbeResult(ProbeResult):
    run = models.ForeignKey(
        to=CatalogueServiceMonitoringRun,
        on_delete=models.CASCADE,
        related_name=RELATED_SETTING_PLURAL,
        related_query_name=RELATED_SETTING,
        verbose_name=_("Run"),
    )

    class Meta(ProbeResult.Meta):
        abstract = True


class CatalogueServiceGetCapabilitiesProbeResult(
        CatalogueServiceProbeResult,
        XmlContentCheckResult,
        ExceptionResponseCheckResult):

    class Meta(CatalogueServiceProbeResult.Meta):
        # Inheritate meta
        pass


class CatalogueServiceGetRecordsProbeResult(
        CatalogueServiceProbeResult,
        XmlContentCheckResult,
        ExceptionResponseCheckResult):

    class Meta(CatalogueServiceProbeResult.Meta):
        # Inheritate meta
        pass


class Probe(models.Model):
    """Baseclass of a probe which validates one request of a service.

    Concrete probes define the request to send and the checks to apply on the
    response. The result of a probe is stored in the `result_model`.
    """

    timeout = models.IntegerField(
        default=30,
        blank=True,
    )

    check_response_does_not_contain = models.CharField(
        max_length=256,
        default="ExceptionReport>,ServiceException>",
        blank=True,
        verbose_name=_("Check response does not contain"),
        help_text=_(
            "comma seperated search strings like: ExceptionReport>,ServiceException>")
    )

    #: model which stores the result of this kind of probe
    result_model = None

    objects = ProbeManager()

    class Meta:
        abstract = True

    def build_request(self, client) -> Request:
        """Build the request which is send to the monitored service."""
        raise NotImplementedError

    def run_response_checks(self, response: Response) -> None:
        """Apply the configured checks on the response of the probe."""
        raise NotImplementedError

    #: the amount of characters of a failed response body which are kept as
    #: the detail of the failure; an inspector reads an excerpt, the whole
    #: body belongs to the artifact when it is stored as one
    ERROR_DETAIL_MAX_LENGTH = 2048

    def store_response_artifact(self, result: ProbeResult, response: Response) -> None:
        """Keep what the service answered, as far as it is safe to keep.

        The size and the content type of the response are always recorded -
        they answer why a body was not kept. The body itself is stored only
        for the content types the inspector renders and only up to the
        configured maximum size; the stored bytes are exactly the bytes the
        probe saw, so an inspector looks at the execution and not at whatever
        the service answers today (#682).
        """
        body = response.content or b""
        result.response_size = len(body)
        content_type = response.headers.get(
            "Content-Type", "").split(";")[0].strip().lower()
        result.response_content_type = content_type
        if not body or content_type not in STORED_RESPONSE_CONTENT_TYPES:
            return
        if len(body) > settings.MONITORING_PROBE_RESPONSE_MAX_SIZE:
            return
        result.response_body = ContentFile(body, name="response")

    def check_does_not_contain(self, response: Response):
        body = self._response_text(response)
        self.result.check_response_does_not_contain_message = ""
        for string in self.check_response_does_not_contain.split(','):
            if body.find(string) > -1:
                self.result.check_response_does_not_contain_success = False
                self.result.check_response_does_not_contain_message += f"{string} is part of the response. "  # noqa

        if self.result.check_response_does_not_contain_success is not False:
            self.result.check_response_does_not_contain_success = True
            self.result.check_response_does_not_contain_message = "OK"

    def check_does_contain(self, response: Response):
        body = self._response_text(response)
        self.result.check_response_does_contain_message = ""
        for string in self.check_response_does_contain.split(','):
            if body.find(string) < 0:
                self.result.check_response_does_contain_success = False
                self.result.check_response_does_contain_message += f"{string} is not part of the response. "  # noqa

        if self.result.check_response_does_contain_success is not False:
            self.result.check_response_does_contain_success = True
            self.result.check_response_does_contain_message = "OK"

    def _response_text(self, response: Response) -> str:
        """The decoded body of the response, decoded once per probe run.

        ``requests.Response.text`` is not cached by the library: every read of
        it decodes the whole content again. A GetCapabilities probe reads it
        once per searched string across its two contains checks and once more
        for the error excerpt of a refusing service, which put a second full
        copy of a capped 5 MiB response behind each read in the worker (#1620).
        The first read of the run is kept on the response - the response is the
        probe's own local, discarded with the check - under the same decoding
        the property answers with.
        """
        cached = getattr(response, "_mrmap_text", None)
        if cached is None:
            cached = response.text
            try:
                response._mrmap_text = cached
            except AttributeError:
                # a response object which refuses the attribute (a test double
                # with __slots__) simply decodes per read, as before
                pass
        return cached

    def check_is_valid_xml(self, response: Response):
        try:
            parse_untrusted(response.content)
            self.result.check_response_is_valid_xml_success = True
            self.result.check_response_is_valid_xml_message = "OK"
        except Exception as e:
            self.result.check_response_is_valid_xml_success = False
            self.result.check_response_is_valid_xml_message = f"response is not a valide xml. {e}"  # noqa

    def run_checks(self, run: MonitoringRun, *args, **kwargs) -> ProbeResult:
        """Execute the probe and store the outcome in the result model.

        Args:
            run (MonitoringRun): the monitoring run which belongs to the setting
                of this probe

        Returns:
            ProbeResult: the result of this probe
        """

        result = self.result_model.objects.create(
            run=run,
        )
        # the response checks below write onto the result through this
        # attribute; nothing is saved here: the result already names its run,
        # and the probe row is shared configuration which must not be written
        # once per check (#1393)
        self.result = result
        try:
            client = self.setting.service.client
            request = self.build_request(client)
            result.monitored_uri = request.url

            response = client.send_request(
                request=request, timeout=self.timeout)

            if response.status_code != 200:
                # an excerpt of the body which refused: the full body is only
                # kept where it is safe to keep it, see store_response_artifact
                result.error_detail = (
                    (self._response_text(response) or "")[:self.ERROR_DETAIL_MAX_LENGTH]
                    or None)
            result.status_code = response.status_code

            self.run_response_checks(response=response)

            result.monitored_uri = response.url
            result.request_duration = response.elapsed if response else None
            self.store_response_artifact(result=result, response=response)

        except ConnectTimeout:
            result.request_error = f"The request timed out in {self.timeout} seconds while trying to connect to the remote server."  # noqa
        except ReadTimeout:
            result.request_error = f"The server did not send any data in the allotted amount of time ({self.timeout} seconds)."  # noqa
        except RequestException as exception:
            result.request_error = str(exception)
        finally:
            result.save()
        return result


CHECK_RESPONSE_CONTAINS_VERBOSE_NAME = _("Check response does contain")


class CapabilitiesProbe(Probe):
    """Probe which requests and validates the capabilities of a service."""

    check_response_is_valid_xml = BooleanField(default=True)

    check_response_does_contain = CharField(
        max_length=256,
        default="Title>,Abstract>",
        blank=True,
        verbose_name=CHECK_RESPONSE_CONTAINS_VERBOSE_NAME,
        help_text=_("comma seperated search strings like: Title>,Abstract>")
    )

    class Meta:
        abstract = True

    def build_request(self, client) -> Request:
        return client.get_capabilities_request()

    def run_response_checks(self, response: Response) -> None:
        if self.check_response_is_valid_xml:
            self.check_is_valid_xml(response=response)

        if self.check_response_does_contain:
            self.check_does_contain(response=response)

        if self.check_response_does_not_contain:
            self.check_does_not_contain(response=response)


RELATED_SETTING_HELP_TEXT = _('The related setting object')


class WebMapServiceProbe(Probe):
    setting = models.ForeignKey(
        to=WebMapServiceMonitoringSetting,
        on_delete=models.CASCADE,
        related_name=RELATED_SETTING_PLURAL,
        related_query_name=RELATED_SETTING,
        verbose_name=_('Setting'),
        help_text=RELATED_SETTING_HELP_TEXT
    )

    class Meta:
        abstract = True


class GetCapabilitiesProbe(WebMapServiceProbe, CapabilitiesProbe):
    result_model = GetCapabilitiesProbeResult


def _valid_lat_lon_bbox(polygon) -> tuple | None:
    """The (minx, miny, maxx, maxy) of a geographic polygon or ``None`` when
    the geometry does not describe a usable extent."""
    if polygon is None:
        return None
    try:
        bbox = tuple(float(value) for value in polygon.extent)
    except (AttributeError, GDALException, TypeError, ValueError):
        return None
    if (len(bbox) != 4
            or not all(math.isfinite(value) for value in bbox)
            or bbox[0] >= bbox[2]
            or bbox[1] >= bbox[3]):
        return None
    return bbox


class GetMapProbe(WebMapServiceProbe):
    #: the coordinate reference systems a probe without a configured one
    #: prefers among the systems the service advertises
    PREFERRED_CRS = (CRS_84, EPSG_4326, "EPSG:3857")

    #: the image formats a probe without a configured one prefers among the
    #: formats the service advertises for GetMap
    PREFERRED_FORMATS = ("image/png", "image/jpeg", "image/gif")

    layers = models.ManyToManyField(to=Layer)
    format = models.ForeignKey(
        to=MimeType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    reference_system = models.ForeignKey(
        to=ReferenceSystem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    height = models.IntegerField(default=256)
    width = models.IntegerField(default=256)
    bbox_lat_lon = gis_models.PolygonField(
        null=True,  # to support inherited bbox from ancestor layer null=True
        blank=True,
        verbose_name=_("bounding box"),
    )

    check_response_is_image = BooleanField(default=True)

    def check_is_image(self, response: Response):
        try:
            Image.open(BytesIO(response.content))
            self.result.check_response_image_success = True
            self.result.check_response_image_message = "OK"
        except UnidentifiedImageError:
            self.result.check_response_image_success = False
            self.result.check_response_image_message = "Could not create image from response."

    result_model = GetMapProbeResult

    def run_response_checks(self, response: Response) -> None:
        if self.check_response_is_image:
            self.check_is_image(response=response)

        if self.check_response_does_not_contain:
            self.check_does_not_contain(response=response)

    def build_request(self, client) -> Request:
        # the scoped CTE read happens once and its rows are reused for the
        # identifiers, the extent fallback and the styles count (#1393): the
        # rows are exactly the layers this probe checks and nothing else in
        # this request reads the relation again
        layers: list[Layer] = list(
            self.layers.with_inherited_attributes_cte())
        if not layers:
            raise ValueError("GetMap probe without layers cannot be executed")

        crs = self._requested_crs(client)
        bbox = self._requested_bbox(layers)
        if client.is_yx_order(crs):
            # the service expects the extent in lat/lon order
            bbox = (bbox[1], bbox[0], bbox[3], bbox[2])

        return client.get_map_request(
            layers=[layer.identifier for layer in layers],
            crs=crs,
            # FUTURE: use configured styles instead
            styles=[""] * len(layers),
            height=self.height,
            width=self.width,
            format=self._requested_format(client),
            bbox=bbox,
        )

    def _requested_crs(self, client) -> str:
        """The coordinate reference system to request the map in.

        The configured system is used as it is, but only when it names a
        system at all: an incomplete configuration must fail the check
        instead of asking the server for ``None``. Without a configuration,
        one of the systems the service advertises is used, preferring the
        geographic and the web Mercator systems.
        """
        if self.reference_system is not None:
            crs = str(self.reference_system).strip()
            authority, code = get_epsg_srid(crs)
            if not authority or not authority.isalnum() or type(code) is not int:
                raise ValueError("Configured reference system of the GetMap probe is invalid")
            return crs

        advertised = client.advertised_crs_names()
        if not advertised:
            raise ValueError("GetMap probe has no reference system and the service advertises none to fall back on")
        for preferred in self.PREFERRED_CRS:
            if preferred in advertised:
                return preferred
        return min(advertised)

    def _requested_bbox(self, layers: list) -> tuple:
        """The extent to request the map of.

        The configured extent of the probe wins; otherwise the first valid
        inherited extent of the scoped layers is used. A GetMap request is
        never sent without an extent, so a probe without any usable extent
        fails instead of asking for an unbounded map.
        """
        for polygon in [self.bbox_lat_lon] + [
                layer.bbox_lat_lon_inherited for layer in layers]:
            bbox = _valid_lat_lon_bbox(polygon)
            if bbox is not None:
                return bbox
        raise ValueError("GetMap probe has no valid bounding box and none of its layers inherits one")

    def _requested_format(self, client) -> str:
        """The image format to request, falling back on a format the service
        advertises for GetMap instead of one assumed by the probe."""
        if self.format is not None:
            return str(self.format)

        advertised = {
            value for value in client.advertised_get_map_formats()
            if value.startswith("image/")}
        if not advertised:
            raise ValueError("GetMap probe has no image format and the service advertises none to fall back on")
        for preferred in self.PREFERRED_FORMATS:
            if preferred in advertised:
                return preferred
        return min(advertised)


class WebFeatureServiceProbe(Probe):
    setting = models.ForeignKey(
        to=WebFeatureServiceMonitoringSetting,
        on_delete=models.CASCADE,
        related_name=RELATED_SETTING_PLURAL,
        related_query_name=RELATED_SETTING,
        verbose_name=_('Setting'),
        help_text=RELATED_SETTING_HELP_TEXT
    )

    class Meta:
        abstract = True


class WebFeatureServiceGetCapabilitiesProbe(
        WebFeatureServiceProbe, CapabilitiesProbe):
    result_model = WebFeatureServiceGetCapabilitiesProbeResult


#: the smallest amount of features or records a probe may ask the monitored
#: service for. The ows clients forward the configured bound as they get it,
#: so a bound which is not a positive amount would answer a request without
#: any bound at all (#742)
MIN_PROBE_LIMIT = 1


def _bounded_probe_limit(bound, field: str) -> int:
    """The positive amount of features or records a probe request shall ask for.

    Args:
        bound (int): the bound configured at the probe
        field (str): the name of the bound's field, named in the error

    Returns:
        int: the bound, when it bounds the request

    Raises:
        ValueError: when the bound does not bound the request at all
    """
    if bound is None or bound < MIN_PROBE_LIMIT:
        raise ValueError(
            f"{field} must be at least {MIN_PROBE_LIMIT} to keep the request "
            f"of the probe bounded")
    return bound


class WebFeatureServiceGetFeatureProbe(WebFeatureServiceProbe):
    """Probe which requests features of the monitored web feature service."""

    feature_types = models.ManyToManyField(to=FeatureType)

    max_features = models.IntegerField(
        default=1,
        verbose_name=_("max features"),
        help_text=_(
            "the maximum number of features the request shall return"))

    reference_system = models.ForeignKey(
        to=ReferenceSystem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    check_response_is_valid_xml = BooleanField(default=True)

    check_response_does_contain = CharField(
        max_length=256,
        default="FeatureCollection",
        blank=True,
        verbose_name=CHECK_RESPONSE_CONTAINS_VERBOSE_NAME,
        help_text=_("comma seperated search strings like: FeatureCollection")
    )

    result_model = WebFeatureServiceGetFeatureProbeResult

    def run_response_checks(self, response: Response) -> None:
        if self.check_response_is_valid_xml:
            self.check_is_valid_xml(response=response)

        if self.check_response_does_contain:
            self.check_does_contain(response=response)

        if self.check_response_does_not_contain:
            self.check_does_not_contain(response=response)

    def build_request(self, client) -> Request:
        """Build the get feature request of this probe.

        Raises:
            ValueError: when no feature type with an identifier or no positive
                bound is configured. Either would make the request ask the
                service for all features it has (#742)
        """
        type_names = [
            identifier
            for identifier in (
                feature_type.identifier
                for feature_type in self.feature_types.all())
            if (identifier or "").strip()]
        if not type_names:
            raise ValueError(
                f"{type(self).__name__} {self.pk} has no feature type with an "
                f"identifier, so the request would name no feature type at all")
        return client.get_feature_kvp_request(
            type_names=type_names,
            max_features=_bounded_probe_limit(
                self.max_features, "max_features of the get feature probe"),
            srs_name=str(self.reference_system) if self.reference_system else None,
        )


class CatalogueServiceProbe(Probe):
    setting = models.ForeignKey(
        to=CatalogueServiceMonitoringSetting,
        on_delete=models.CASCADE,
        related_name=RELATED_SETTING_PLURAL,
        related_query_name=RELATED_SETTING,
        verbose_name=_('Setting'),
        help_text=RELATED_SETTING_HELP_TEXT
    )

    class Meta:
        abstract = True


class CatalogueServiceGetCapabilitiesProbe(
        CatalogueServiceProbe, CapabilitiesProbe):
    result_model = CatalogueServiceGetCapabilitiesProbeResult


class CatalogueServiceGetRecordsProbe(CatalogueServiceProbe):
    """Probe which requests records of the monitored catalogue service."""

    type_names = models.CharField(
        max_length=256,
        default="gmd:MD_Metadata",
        blank=True,
        verbose_name=_("type names"),
        help_text=_(
            "the type names of the records which shall be requested"))

    result_type = models.CharField(
        max_length=100,
        default="results",
        verbose_name=_("result type"),
        help_text=_("the result type of the get records request"))

    element_set_name = models.CharField(
        max_length=100,
        default="summary",
        verbose_name=_("element set name"),
        help_text=_(
            "the element set name of the records which shall be returned"))

    max_records = models.IntegerField(
        default=1,
        verbose_name=_("max records"),
        help_text=_(
            "the maximum number of records the request shall return"))

    check_response_is_valid_xml = BooleanField(default=True)

    check_response_does_contain = CharField(
        max_length=256,
        default="GetRecordsResponse",
        blank=True,
        verbose_name=CHECK_RESPONSE_CONTAINS_VERBOSE_NAME,
        help_text=_("comma seperated search strings like: GetRecordsResponse")
    )

    result_model = CatalogueServiceGetRecordsProbeResult

    def run_response_checks(self, response: Response) -> None:
        if self.check_response_is_valid_xml:
            self.check_is_valid_xml(response=response)

        if self.check_response_does_contain:
            self.check_does_contain(response=response)

        if self.check_response_does_not_contain:
            self.check_does_not_contain(response=response)

    def build_request(self, client) -> Request:
        """Build the get records request of this probe.

        Raises:
            ValueError: when no positive bound is configured, since such a
                request would ask the service for all records it has (#742)
        """
        return client.get_records_request(
            type_names=self.type_names,
            result_type=self.result_type,
            element_set_name=self.element_set_name,
            max_records=_bounded_probe_limit(
                self.max_records, "max_records of the get records probe"),
        )


#: every concrete probe result model which can carry a response artifact;
#: the retention sweep walks it and the artifact route answers bodies for it
PROBE_RESULT_MODELS = (
    GetCapabilitiesProbeResult,
    GetMapProbeResult,
    WebFeatureServiceGetCapabilitiesProbeResult,
    WebFeatureServiceGetFeatureProbeResult,
    CatalogueServiceGetCapabilitiesProbeResult,
    CatalogueServiceGetRecordsProbeResult,
)

#: the result models by the lowercased model name which the artifact route
#: addresses them with; the serializers reverse their artifact url through it
PROBE_RESULT_MODELS_BY_NAME = {
    model._meta.model_name: model for model in PROBE_RESULT_MODELS}

#: rows per page of the artifact sweep; the page is also the statement bound
#: of the sweep's batched clear (#1394)
PROBE_ARTIFACT_CLEANUP_PAGE_SIZE = 500


def _purge_result_model(result_model, cutoff) -> int:
    """Clears one result model's expired bodies, in bounded pages.

    Returns:
        int: how many rows of this model were cleared
    """
    storage = result_model._meta.get_field('response_body').storage
    named = result_model.objects.for_cleanup_batch().filter(
        date_created__lt=cutoff).order_by('pk')
    purged = 0
    while True:
        # what a page clears drops out of the plan's filter, so the
        # sweep walks forward by clearing - no separate cursor
        page = list(named[:PROBE_ARTIFACT_CLEANUP_PAGE_SIZE])
        if not page:
            break
        for name in {name for _pk, name in page}:
            try:
                storage.delete(name)
            except OSError:
                pass  # the storage does not hold it - which is what to clear
        result_model.objects.filter(
            pk__in=[pk for pk, _name in page]).update(
            response_body=None)
        purged += len(page)
        if len(page) < PROBE_ARTIFACT_CLEANUP_PAGE_SIZE:
            # a short page is the last one - reading after it would ask
            # the table one more SELECT to learn what the LIMIT already
            # answered
            break
    return purged


def purge_expired_probe_response_artifacts(retention_days=None) -> dict:
    """Takes back the stored probe responses whose retention has passed.

    The rows of the probe results stay: the lists of the monitoring history
    answer their checks and the recorded content type and size of the
    response, only the body and its name in the storage go (#682). A row
    whose file the storage does not hold anymore (#1150) is cleared as well -
    the name of a missing file guards nothing worth keeping. A retention of
    0 keeps every artifact until an operator removes it.

    The sweep reads the names of one result model in bounded pages of
    ``PROBE_ARTIFACT_CLEANUP_PAGE_SIZE`` and clears a page with ONE update,
    where it once saved every expired row: a purge touching 100 k rows pays
    pages of statements, not 100 k UPDATEs (#1394). The file goes before the
    row which names it goes - the rows are the durable index and a file
    left behind by a crash is found by the next fire, the order #1208
    established for the process purge.
    """
    days = (settings.MONITORING_PROBE_RESPONSE_RETENTION_DAYS
            if retention_days is None else retention_days)
    if days <= 0:
        return {"retention_days": days, "purged": 0}

    cutoff = now() - timedelta(days=days)
    purged = 0
    for result_model in PROBE_RESULT_MODELS:
        purged += _purge_result_model(result_model, cutoff)
    return {"retention_days": days, "purged": purged}


def _result_models_of(run_model):
    """The concrete probe result tables whose rows belong to one run model.

    The enumeration is the one the artifact sweep of
    :func:`purge_expired_probe_response_artifacts` owns — the tables whose rows
    can name a stored body — narrowed to this run model by the ``run`` foreign
    key of each table, so no retention guard ever invents a list of tables of
    its own (#1504).

    Args:
        run_model (type): the concrete monitoring run model.

    Returns:
        tuple: the result models whose ``run`` points at ``run_model``.
    """
    return tuple(
        model for model in PROBE_RESULT_MODELS
        if model._meta.get_field("run").related_model is run_model)


def _unopened_run_q(run_model):
    """The query of the runs of one model which are still live work.

    The background process is the authority for this, never ``date_done``: the
    column has ``default=now``, so a run carries a completion timestamp from
    the moment it was created, and ``fail_process()`` reports an errored run by
    aborting its process without touching the timestamp either. A run is live
    while the process manager can still move its process away from itself —
    which covers the probe still executing and the delayed dispatch waiting in
    the queue of the beat — and a run whose process row the purge of #1208 took
    back is ended, because that purge only ever takes processes which ended.

    Args:
        run_model (type): the concrete monitoring run model.

    Returns:
        Q: matches the runs which are not finished.
    """
    # imported here, because the process only reports a run and is not a part
    # of its stored history (cf. build_process())
    from notify.managers import BackgroundProcessManager

    return Q(
        background_process__status__in=BackgroundProcessManager.ACTIVE_STATUS)


def _newest_run_ids(run_model, *, successful):
    """The runs of one model which are the newest of their setting in one state.

    Both states the preview of #1499 reads: the newest successful run is what
    ``registry/querys/alerts.py`` answers the healthy state of a service from,
    the newest failing one what keeps its monitoring alert raised — of a
    service nobody has looked at for a long time too. The pk-set is spelled as
    one self-contained subquery, whose correlation stays within the run table,
    so both the run selection and the result selection can ask for it as a
    plain membership test without any outer reference of their own.

    "Newest" is the run which has no strictly newer one of the same state in
    the same setting, in the ``(date_created, pk)`` order the selection itself
    uses; a run without a ``date_created`` has no comparable timestamp and is
    never the newer one of a pair.

    Args:
        run_model (type): the concrete monitoring run model.
        successful (bool): which state of runs to answer.

    Returns:
        QuerySet: the ``pk`` values of the newest runs of each setting.
    """
    newer = (
        run_model.objects.with_is_successful()
        .filter(success=successful)
        .filter(
            Q(date_created__gt=OuterRef("date_created"))
            | Q(date_created=OuterRef("date_created"), pk__gt=OuterRef("pk")),
        )
    )
    return (
        run_model.objects.with_is_successful()
        .filter(
            setting_id=OuterRef("setting_id"),
            success=successful,
        )
        .exclude(Exists(newer))
        .values("pk")
    )


def _run_retention_guards(run_model):
    """The named guards which hold a monitoring run row back from retention.

    Each guard is named for what breaks when it is ignored — that name is what
    the preview of #1499 reports, and the executor only ever excludes them.
    No guard joins the many results below a run to its rows: every hold over
    a child table is an ``EXISTS``, because the scope counts of the selection
    count rows and must not count join copies (#1504).

    Args:
        run_model (type): the concrete monitoring run model the guards decide
            the success of; they read it through its own
            ``failing_probe_checks()`` and ``with_is_successful()``.

    Returns:
        tuple: ``(reason, Q)`` pairs for ``select_eligible``.
    """
    artifacts = None
    for result_model in _result_models_of(run_model):
        stored = (
            result_model.objects
            .filter(run_id=OuterRef("pk"))
            .exclude(response_body="")
            .exclude(response_body=None)
        )
        hold = Exists(stored)
        artifacts = hold if artifacts is None else artifacts | hold
    # a run model without any result table cannot have rows naming artifacts,
    # so that hold has nothing to answer for and drops out of the contract
    return tuple((reason, query) for reason, query in (
        (
            "run which has not closed: its background process is still "
            "pending or running — the probe executing and the delayed "
            "dispatch waiting in the queue of the beat are live work — while "
            "an errored run is terminal in its process status although "
            "fail_process never touched its completion timestamp",
            _unopened_run_q(run_model),
        ),
        (
            "newest successful run of the setting: what reads the service as "
            "healthy in registry/querys/alerts.py, also of a service nobody "
            "has looked at for a long time",
            Q(pk__in=_newest_run_ids(run_model, successful=True)),
        ),
        (
            "newest failing run of the setting: what keeps the monitoring "
            "alert of the service raised until a newer run answers",
            Q(pk__in=_newest_run_ids(run_model, successful=False)),
        ),
        (
            "run whose results still name stored response artifacts: the file "
            "lifecycle of #1501 owns those bytes, and deleting the run "
            "cascades over the results without ever naming the files for the "
            "storage",
            artifacts,
        ),
    ) if query is not None)


def _result_retention_guards(result_model, run_model):
    """The named guards which hold a probe result row back from retention.

    The three holds of the run this result belongs to — each asked as
    membership of a subquery of the run table, so no join reaches the selected
    rows — plus the two which are this table's own business (#1504). A result
    never outlives the protection of its run, and never leaves it row by row.

    Args:
        result_model (type): the concrete probe result model being selected.
        run_model (type): its run model.

    Returns:
        tuple: ``(reason, Q)`` pairs for ``select_eligible``.
    """
    # the success of a run is annotated by the ABSENCE of failing results
    # (registry/managers/monitoring.py), so this guard is the failing check of
    # the asked row itself — the check its own model answers in the
    # failing_probe_checks() of its run
    failing = None
    for _check, (checked_model, query) in (
            run_model.failing_probe_checks().items()):
        if checked_model is not result_model:
            continue
        check = Exists(
            checked_model.objects.filter(pk=OuterRef("pk")).filter(query))
        failing = check if failing is None else failing | check
    # a result model which no check of its run answers for this table cannot
    # hold a failing row of its own, so that hold drops out of the contract
    return tuple((reason, query) for reason, query in (
        (
            "result of a run which has not closed: a result is never taken "
            "from under live probes, nor from under a run the retention holds "
            "for the alerts of the service",
            Q(run__in=run_model.objects.filter(
                _unopened_run_q(run_model)).values("pk")),
        ),
        (
            "result of the newest successful run of the setting: the run "
            "which reads the service as healthy keeps its detail",
            Q(run__in=_newest_run_ids(run_model, successful=True)),
        ),
        (
            "result of the newest failing run of the setting: the run the "
            "monitoring alert of the service is built on keeps its detail",
            Q(run__in=_newest_run_ids(run_model, successful=False)),
        ),
        (
            "failing probe check: the success of the run is annotated by the "
            "absence of its failing results, so the row of a failure may only "
            "leave together with its run — taking it alone would fabricate a "
            "healthy service",
            failing,
        ),
        (
            "result which still names its stored response body: the sweep of "
            "the probe_responses namespace clears the name before the row may "
            "go, because deleting the row alone would drop the file without a "
            "deletion intent",
            ~Q(response_body="") & ~Q(response_body=None),
        ),
    ) if query is not None)
