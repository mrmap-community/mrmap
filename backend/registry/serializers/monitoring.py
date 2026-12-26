from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from extras.fields import CrontabStringField
from extras.scheduling import run_overdue
from extras.serializers import (StringRepresentationSerializer,
                                SystemInfoSerializerMixin)
from registry.models.metadata import MimeType, ReferenceSystem
from registry.models.monitoring import (
    CatalogueServiceGetCapabilitiesProbe,
    CatalogueServiceGetCapabilitiesProbeResult,
    CatalogueServiceGetRecordsProbe,
    CatalogueServiceGetRecordsProbeResult,
    CatalogueServiceMonitoringRun, CatalogueServiceMonitoringSetting,
    GetCapabilitiesProbe,
    GetCapabilitiesProbeResult,
    GetMapProbe, GetMapProbeResult,
    WebFeatureServiceGetCapabilitiesProbe,
    WebFeatureServiceGetCapabilitiesProbeResult,
    WebFeatureServiceGetFeatureProbe,
    WebFeatureServiceGetFeatureProbeResult,
    WebFeatureServiceMonitoringRun,
    WebFeatureServiceMonitoringSetting,
    WebMapServiceMonitoringRun,
    WebMapServiceMonitoringSetting)
from registry.models.service import (CatalogueService, FeatureType, Layer,
                                     WebFeatureService, WebMapService)
from registry.serializers.schedule_warnings import (SCHEDULE_WARNING_ATTRIBUTES,
                                                    ScheduleWarningsSerializerMixin)
from rest_framework.fields import (CharField, DateTimeField, DurationField,
                                   IntegerField, SerializerMethodField)
from rest_framework_json_api.relations import ResourceRelatedField
from rest_framework_json_api.serializers import (BooleanField,
                                                 HyperlinkedIdentityField,
                                                 ModelSerializer)


class GetCapabilitiesProbeSerializer(
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webmapservicemonitoring-getcapabilities-probe-detail',
    )
    timeout = IntegerField(
        default=30
    )

    class Meta:
        model = GetCapabilitiesProbe
        fields = (
            'url',
            'setting',
            'timeout',
            "check_response_is_valid_xml",
            "check_response_does_contain",
            'check_response_does_not_contain',
        )


MONITORING_SETTING_LABEL = _("monitoring setting")

RUN_SETTING_HELP_TEXT = _("the setting which to used for this run.")


class GetMapProbeSerializer(
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webmapservicemonitoring-getmap-probe-detail',
    )
    timeout = IntegerField(
        default=30
    )
    layers = ResourceRelatedField(
        label=_("layers"),
        help_text=RUN_SETTING_HELP_TEXT,
        many=True,
        queryset=Layer.objects,
    )
    reference_system = ResourceRelatedField(
        label=_("reference system"),
        required=False,
        allow_null=True,
        queryset=ReferenceSystem.objects,
    )
    format = ResourceRelatedField(
        label=_("format"),
        required=False,
        allow_null=True,
        queryset=MimeType.objects,
    )

    class Meta:
        model = GetMapProbe
        fields = (
            'url',
            'setting',
            'timeout',
            'layers',
            'reference_system',
            'format',
            'height',
            'width',
            'bbox_lat_lon',
            "check_response_is_image",
            'check_response_does_not_contain',
        )


class MonitoringSettingSerializerMixin:
    """Mixin which reports the scheduled execution of a monitoring setting.

    Concrete serializers declare the `run_overdue` field themselves, as
    django-rest-framework only collects declared fields of serializer classes.
    """

    def get_run_overdue(self, obj) -> bool:
        return run_overdue(obj)


SCHEDULE_INTERVAL_HELP_TEXT = _("the schedule interval for this setting (e.g. '*/5 * * * *').")

SCHEDULE_INTERVAL_LABEL = _("schedule interval")


class WebMapServiceMonitoringSettingSerializer(
    ScheduleWarningsSerializerMixin,
    MonitoringSettingSerializerMixin,
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webmapservicemonitoringsetting-detail',
    )
    service = ResourceRelatedField(
        label=_("web map service"),
        help_text=_("the web map service for that this settings are."),
        queryset=WebMapService.objects,
    )
    schedule_interval = CrontabStringField(
        source='crontab',
        label=SCHEDULE_INTERVAL_LABEL,
        help_text=SCHEDULE_INTERVAL_HELP_TEXT,
    )
    get_capabilitites_probes = ResourceRelatedField(
        many=True,
        source='registry_getcapabilitiesprobes',
        required=False,
        read_only=True,
    )
    get_map_probes = ResourceRelatedField(
        many=True,
        source='registry_getmapprobes',
        required=False,
        read_only=True,
    )

    last_run_at = DateTimeField(read_only=True, allow_null=True)
    next_run_expected_at = DateTimeField(read_only=True, allow_null=True)
    run_overdue = SerializerMethodField()

    class Meta:
        model = WebMapServiceMonitoringSetting
        fields = ('url', 'service', 'schedule_interval',
                  "get_capabilitites_probes", "get_map_probes", "enabled",
                  "last_run_at", "next_run_expected_at", "run_overdue",
                  *SCHEDULE_WARNING_ATTRIBUTES)


GET_CAPABILITIES_RESULTS_HELP_TEXT = _("results for get capabilities requests")

GET_CAPABILITIES_RESULTS_LABEL = _("Get Capabilities Probe Results")

PROBE_FAILED_HELP_TEXT = _("false if any probe has failed")


class WebMapServiceMonitoringRunSerializer(
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webmapservicemonitoringrun-detail',
    )
    success = BooleanField(
        label=_("Success"),
        help_text=PROBE_FAILED_HELP_TEXT,
        read_only=True
    )
    setting = ResourceRelatedField(
        label=MONITORING_SETTING_LABEL,
        help_text=RUN_SETTING_HELP_TEXT,
        queryset=WebMapServiceMonitoringSetting.objects,
    )
    get_capabilitites_probe_results = ResourceRelatedField(
        source="registry_getcapabilitiesproberesults",
        many=True,
        queryset=GetCapabilitiesProbeResult.objects,
        label=GET_CAPABILITIES_RESULTS_LABEL,
        help_text=GET_CAPABILITIES_RESULTS_HELP_TEXT,
    )
    get_map_probe_results = ResourceRelatedField(
        source="registry_getmapproberesults",
        many=True,
        queryset=GetMapProbeResult.objects,
        label=_("Get Map Probe Results"),
        help_text=_("results for get map requests"),
    )

    class Meta:
        model = WebMapServiceMonitoringRun
        fields = (
            'url',
            'success',
            'setting',
            'get_capabilitites_probe_results',
            'get_map_probe_results',
            'date_created',
            'date_done'
        )


class ProbeResponseSerializerMixin(ModelSerializer):
    """Mixin which answers the execution summary of a probe result (#682).

    Every probe result shares the metadata of its request and response; the
    body of a response is never part of this answer - only its size, its
    content type and the url of the authenticated endpoint which answers the
    stored body. The model fields of the summary are declared read-only here
    because they are not editable and DRF would answer their values without
    the redaction the uri asks for. The mixin is a serializer class of its
    own because django-rest-framework only collects declared fields of
    serializer classes; like `ServiceAlertSerializerMixin` it is never used
    alone, concrete serializers inherit the declarations and list them in
    their own Meta.fields.
    """

    status_code = IntegerField(read_only=True, allow_null=True)
    monitored_uri = SerializerMethodField()
    request_duration = DurationField(read_only=True, allow_null=True)
    date_created = DateTimeField(read_only=True, allow_null=True)
    date_done = DateTimeField(read_only=True, allow_null=True)
    request_error = CharField(read_only=True, allow_null=True)
    error_detail = CharField(read_only=True, allow_null=True)
    response_size = IntegerField(read_only=True, allow_null=True)
    response_content_type = CharField(read_only=True)
    has_response_artifact = SerializerMethodField()
    response_artifact_url = SerializerMethodField()

    def get_monitored_uri(self, obj) -> str:
        """The uri which was monitored, without any credential it carries."""
        return obj.redacted_monitored_uri

    def get_has_response_artifact(self, obj) -> bool:
        return obj.has_response_artifact

    def get_response_artifact_url(self, obj):
        """The url answering the stored body, None where nothing is stored."""
        if not obj.has_response_artifact:
            return None
        return reverse(
            "registry:probe-result-response",
            kwargs={
                "probe_result_type": obj._meta.model_name,
                "pk": obj.pk,
            })


#: the execution summary every probe result answers, for its Meta.fields
PROBE_RESULT_EXECUTION_FIELDS = (
    'status_code',
    'monitored_uri',
    'request_duration',
    'date_created',
    'date_done',
    'request_error',
    'error_detail',
    'response_size',
    'response_content_type',
    'has_response_artifact',
    'response_artifact_url',
)


class GetCapabilitiesProbeResultSerializer(
    ProbeResponseSerializerMixin,
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webmapservicemonitoring-getcapabilities-probe-result-detail',
    )

    run = ResourceRelatedField(
        label=MONITORING_SETTING_LABEL,
        help_text=RUN_SETTING_HELP_TEXT,
        queryset=WebMapServiceMonitoringRun.objects,
    )

    class Meta:
        model = GetCapabilitiesProbeResult
        fields = (
            'url',
            'run',
            'check_response_is_valid_xml_success',
            'check_response_is_valid_xml_message',
            'check_response_does_not_contain_success',
            'check_response_does_not_contain_message',
            'check_response_does_contain_success',
            'check_response_does_contain_message'
        ) + PROBE_RESULT_EXECUTION_FIELDS


class GetMapProbeResultSerializer(
    ProbeResponseSerializerMixin,
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webmapservicemonitoring-getmap-probe-result-detail',
    )
    run = ResourceRelatedField(
        label=MONITORING_SETTING_LABEL,
        help_text=RUN_SETTING_HELP_TEXT,
        queryset=WebMapServiceMonitoringRun.objects,
    )

    class Meta:
        model = GetMapProbeResult
        fields = (
            'url',
            'run',
            'check_response_image_success',
            'check_response_image_message',
            'check_response_does_not_contain_success',
            'check_response_does_not_contain_message'
        ) + PROBE_RESULT_EXECUTION_FIELDS


class WebFeatureServiceMonitoringSettingSerializer(
    ScheduleWarningsSerializerMixin,
    MonitoringSettingSerializerMixin,
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webfeatureservicemonitoringsetting-detail',
    )
    service = ResourceRelatedField(
        label=_("web feature service"),
        help_text=_("the web feature service for that this settings are."),
        queryset=WebFeatureService.objects,
    )
    schedule_interval = CrontabStringField(
        source='crontab',
        label=SCHEDULE_INTERVAL_LABEL,
        help_text=SCHEDULE_INTERVAL_HELP_TEXT,
    )
    get_capabilities_probes = ResourceRelatedField(
        many=True,
        source='registry_webfeatureservicegetcapabilitiesprobes',
        required=False,
        read_only=True,
    )
    get_feature_probes = ResourceRelatedField(
        many=True,
        source='registry_webfeatureservicegetfeatureprobes',
        required=False,
        read_only=True,
    )

    last_run_at = DateTimeField(read_only=True, allow_null=True)
    next_run_expected_at = DateTimeField(read_only=True, allow_null=True)
    run_overdue = SerializerMethodField()

    class Meta:
        model = WebFeatureServiceMonitoringSetting
        fields = ('url', 'service', 'schedule_interval',
                  "get_capabilities_probes", "get_feature_probes", "enabled",
                  "last_run_at", "next_run_expected_at", "run_overdue",
                  *SCHEDULE_WARNING_ATTRIBUTES)


class WebFeatureServiceMonitoringRunSerializer(
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webfeatureservicemonitoringrun-detail',
    )
    success = BooleanField(
        label=_("Success"),
        help_text=PROBE_FAILED_HELP_TEXT,
        read_only=True
    )
    setting = ResourceRelatedField(
        label=MONITORING_SETTING_LABEL,
        help_text=RUN_SETTING_HELP_TEXT,
        queryset=WebFeatureServiceMonitoringSetting.objects,
    )
    get_capabilities_probe_results = ResourceRelatedField(
        source="registry_webfeatureservicegetcapabilitiesproberesults",
        many=True,
        queryset=WebFeatureServiceGetCapabilitiesProbeResult.objects,
        label=GET_CAPABILITIES_RESULTS_LABEL,
        help_text=GET_CAPABILITIES_RESULTS_HELP_TEXT,
    )
    get_feature_probe_results = ResourceRelatedField(
        source="registry_webfeatureservicegetfeatureproberesults",
        many=True,
        queryset=WebFeatureServiceGetFeatureProbeResult.objects,
        label=_("Get Feature Probe Results"),
        help_text=_("results for get feature requests"),
    )

    class Meta:
        model = WebFeatureServiceMonitoringRun
        fields = (
            'url',
            'success',
            'setting',
            'get_capabilities_probe_results',
            'get_feature_probe_results',
            'date_created',
            'date_done'
        )


class WebFeatureServiceGetCapabilitiesProbeSerializer(
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webfeatureservicemonitoring-getcapabilities-probe-detail',
    )
    timeout = IntegerField(
        default=30
    )

    class Meta:
        model = WebFeatureServiceGetCapabilitiesProbe
        fields = (
            'url',
            'setting',
            'timeout',
            "check_response_is_valid_xml",
            "check_response_does_contain",
            'check_response_does_not_contain',
        )


class WebFeatureServiceGetFeatureProbeSerializer(
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webfeatureservicemonitoring-getfeature-probe-detail',
    )
    timeout = IntegerField(
        default=30
    )
    feature_types = ResourceRelatedField(
        label=_("feature types"),
        help_text=_("the feature types which shall be requested."),
        many=True,
        queryset=FeatureType.objects,
    )
    reference_system = ResourceRelatedField(
        label=_("reference system"),
        help_text=_("the reference system of the requested features."),
        many=False,
        queryset=ReferenceSystem.objects,
        required=False,
        allow_null=True,
    )

    class Meta:
        model = WebFeatureServiceGetFeatureProbe
        fields = (
            'url',
            'setting',
            'timeout',
            'feature_types',
            'reference_system',
            'max_features',
            "check_response_is_valid_xml",
            "check_response_does_contain",
            'check_response_does_not_contain',
        )


MONITORING_RUN_HELP_TEXT = _("the run which executed the probe.")

MONITORING_RUN_LABEL = _("monitoring run")


class WebFeatureServiceGetCapabilitiesProbeResultSerializer(
    ProbeResponseSerializerMixin,
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webfeatureservicemonitoring-getcapabilities-probe-result-detail',
    )
    run = ResourceRelatedField(
        label=MONITORING_RUN_LABEL,
        help_text=MONITORING_RUN_HELP_TEXT,
        queryset=WebFeatureServiceMonitoringRun.objects,
    )

    class Meta:
        model = WebFeatureServiceGetCapabilitiesProbeResult
        fields = (
            'url',
            'run',
            'check_response_is_valid_xml_success',
            'check_response_is_valid_xml_message',
            'check_response_does_contain_success',
            'check_response_does_contain_message',
            'check_response_does_not_contain_success',
            'check_response_does_not_contain_message'
        ) + PROBE_RESULT_EXECUTION_FIELDS


class WebFeatureServiceGetFeatureProbeResultSerializer(
    ProbeResponseSerializerMixin,
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:webfeatureservicemonitoring-getfeature-probe-result-detail',
    )
    run = ResourceRelatedField(
        label=MONITORING_RUN_LABEL,
        help_text=MONITORING_RUN_HELP_TEXT,
        queryset=WebFeatureServiceMonitoringRun.objects,
    )

    class Meta:
        model = WebFeatureServiceGetFeatureProbeResult
        fields = (
            'url',
            'run',
            'check_response_is_valid_xml_success',
            'check_response_is_valid_xml_message',
            'check_response_does_contain_success',
            'check_response_does_contain_message',
            'check_response_does_not_contain_success',
            'check_response_does_not_contain_message'
        ) + PROBE_RESULT_EXECUTION_FIELDS


class CatalogueServiceMonitoringSettingSerializer(
    ScheduleWarningsSerializerMixin,
    MonitoringSettingSerializerMixin,
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:catalogueservicemonitoringsetting-detail',
    )
    service = ResourceRelatedField(
        label=_("catalogue service"),
        help_text=_("the catalogue service for that this settings are."),
        queryset=CatalogueService.objects,
    )
    schedule_interval = CrontabStringField(
        source='crontab',
        label=SCHEDULE_INTERVAL_LABEL,
        help_text=SCHEDULE_INTERVAL_HELP_TEXT,
    )
    get_capabilities_probes = ResourceRelatedField(
        many=True,
        source='registry_catalogueservicegetcapabilitiesprobes',
        required=False,
        read_only=True,
    )
    get_records_probes = ResourceRelatedField(
        many=True,
        source='registry_catalogueservicegetrecordsprobes',
        required=False,
        read_only=True,
    )

    last_run_at = DateTimeField(read_only=True, allow_null=True)
    next_run_expected_at = DateTimeField(read_only=True, allow_null=True)
    run_overdue = SerializerMethodField()

    class Meta:
        model = CatalogueServiceMonitoringSetting
        fields = ('url', 'service', 'schedule_interval',
                  "get_capabilities_probes", "get_records_probes", "enabled",
                  "last_run_at", "next_run_expected_at", "run_overdue",
                  *SCHEDULE_WARNING_ATTRIBUTES)


class CatalogueServiceMonitoringRunSerializer(
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:catalogueservicemonitoringrun-detail',
    )
    success = BooleanField(
        label=_("Success"),
        help_text=PROBE_FAILED_HELP_TEXT,
        read_only=True
    )
    setting = ResourceRelatedField(
        label=MONITORING_SETTING_LABEL,
        help_text=RUN_SETTING_HELP_TEXT,
        queryset=CatalogueServiceMonitoringSetting.objects,
    )
    get_capabilities_probe_results = ResourceRelatedField(
        source="registry_catalogueservicegetcapabilitiesproberesults",
        many=True,
        queryset=CatalogueServiceGetCapabilitiesProbeResult.objects,
        label=GET_CAPABILITIES_RESULTS_LABEL,
        help_text=GET_CAPABILITIES_RESULTS_HELP_TEXT,
    )
    get_records_probe_results = ResourceRelatedField(
        source="registry_catalogueservicegetrecordsproberesults",
        many=True,
        queryset=CatalogueServiceGetRecordsProbeResult.objects,
        label=_("Get Records Probe Results"),
        help_text=_("results for get records requests"),
    )

    class Meta:
        model = CatalogueServiceMonitoringRun
        fields = (
            'url',
            'success',
            'setting',
            'get_capabilities_probe_results',
            'get_records_probe_results',
            'date_created',
            'date_done'
        )


class CatalogueServiceGetCapabilitiesProbeSerializer(
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:catalogueservicemonitoring-getcapabilities-probe-detail',
    )
    timeout = IntegerField(
        default=30
    )

    class Meta:
        model = CatalogueServiceGetCapabilitiesProbe
        fields = (
            'url',
            'setting',
            'timeout',
            "check_response_is_valid_xml",
            "check_response_does_contain",
            'check_response_does_not_contain',
        )


class CatalogueServiceGetRecordsProbeSerializer(
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:catalogueservicemonitoring-getrecords-probe-detail',
    )
    timeout = IntegerField(
        default=30
    )

    class Meta:
        model = CatalogueServiceGetRecordsProbe
        fields = (
            'url',
            'setting',
            'timeout',
            'type_names',
            'result_type',
            'element_set_name',
            'max_records',
            "check_response_is_valid_xml",
            "check_response_does_contain",
            'check_response_does_not_contain',
        )


class CatalogueServiceGetCapabilitiesProbeResultSerializer(
    ProbeResponseSerializerMixin,
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:catalogueservicemonitoring-getcapabilities-probe-result-detail',
    )
    run = ResourceRelatedField(
        label=MONITORING_RUN_LABEL,
        help_text=MONITORING_RUN_HELP_TEXT,
        queryset=CatalogueServiceMonitoringRun.objects,
    )

    class Meta:
        model = CatalogueServiceGetCapabilitiesProbeResult
        fields = (
            'url',
            'run',
            'check_response_is_valid_xml_success',
            'check_response_is_valid_xml_message',
            'check_response_does_contain_success',
            'check_response_does_contain_message',
            'check_response_does_not_contain_success',
            'check_response_does_not_contain_message'
        ) + PROBE_RESULT_EXECUTION_FIELDS


class CatalogueServiceGetRecordsProbeResultSerializer(
    ProbeResponseSerializerMixin,
    StringRepresentationSerializer,
    SystemInfoSerializerMixin,
    ModelSerializer
):
    url = HyperlinkedIdentityField(
        view_name='registry:catalogueservicemonitoring-getrecords-probe-result-detail',
    )
    run = ResourceRelatedField(
        label=MONITORING_RUN_LABEL,
        help_text=MONITORING_RUN_HELP_TEXT,
        queryset=CatalogueServiceMonitoringRun.objects,
    )

    class Meta:
        model = CatalogueServiceGetRecordsProbeResult
        fields = (
            'url',
            'run',
            'check_response_is_valid_xml_success',
            'check_response_is_valid_xml_message',
            'check_response_does_contain_success',
            'check_response_does_contain_message',
            'check_response_does_not_contain_success',
            'check_response_does_not_contain_message'
        ) + PROBE_RESULT_EXECUTION_FIELDS
