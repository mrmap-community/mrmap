from django.urls import path
from extras.routers import NestedDefaultRouter
from registry.views import harvesting as harvesting_views
from registry.views import historical as historical_views
from registry.views import mapcontext as mapcontext_views
from registry.views import metadata as metadata_views
from registry.views import monitoring as monitoring_views
from registry.views import ows_import as ows_import_views
from registry.views import scheduling as scheduling_views
from registry.views import security as security_views
from registry.views import service as service_views
from registry.views import statistical as stats_views
from registry.views import update as update_views
from registry.views.alerts import ServiceAlertListView

app_name = 'registry'

router = NestedDefaultRouter(trailing_slash=False)
wms_routes = router.register(
    r'wms', service_views.WebMapServiceViewSet, basename='wms')
wms_routes.register(r'layers', service_views.NestedLayerViewSet,
                    basename='wms-layers', parents_query_lookups=['service'])
wms_routes.register(r'service-contact', metadata_views.NestedServiceContactViewSet,
                    basename='wms-service-contact', parents_query_lookups=['service_contact_webmapservice_metadata'])
wms_routes.register(r'metadata-contact', metadata_views.NestedMetadataContactViewSet,
                    basename='wms-metadata-contact', parents_query_lookups=['metadata_contact_webmapservice_metadata'])
wms_routes.register(r'keywords', metadata_views.NestedKeywordViewSet,
                    basename='wms-keywords', parents_query_lookups=['webmapservice_metadata'])
wms_routes.register(r'proxy-settings', security_views.NestedWebMapServiceProxySettingViewSet,
                    basename='wms-proxy-settings', parents_query_lookups=['secured_service'])
wms_routes.register(r'allowed-wms-operations', security_views.NestedAllowedWebMapServiceOperationViewSet,
                    basename='wms-allowedwmsoperation', parents_query_lookups=['secured_service'])
wms_routes.register(r'operation-urls', service_views.NestedWebMapServiceOperationUrlViewSet,
                    basename='wms-operationurls', parents_query_lookups=['service'])
wms_routes.register(r'update-settings', update_views.NestedWebMapServiceUpdateSettingViewSet,
                    basename='wms-update-settings', parents_query_lookups=['service'])
wms_routes.register(r'update-jobs', update_views.NestedWebMapServiceUpdateJobViewSet,
                    basename='wms-update-jobs', parents_query_lookups=['service'])
wms_routes.register(r'monitoring-settings', monitoring_views.NestedWebMapServiceMonitoringSettingViewSet,
                    basename='wms-monitoringsetting', parents_query_lookups=['service'])
wms_routes.register(r'monitoring-runs', monitoring_views.NestedWebMapServiceMonitoringRunViewSet,
                    basename='wms-monitoringrun', parents_query_lookups=['setting__service'])

wms_op_urls_routes = router.register(
    r'wms-operation-urls', service_views.WebMapServiceOperationUrlViewSet, basename='wms-operationurl')
wms_op_urls_routes.register('mime-types', metadata_views.NestedMimeTypeViewSet,
                            basename='wms-operationurl-mimetype', parents_query_lookups=['operation_url'])

layers_routes = router.register(
    r'layers', service_views.LayerViewSet, basename='layer')
layers_routes.register(r'styles', metadata_views.NestedStyleViewSet,
                       basename='layer-styles', parents_query_lookups=['layer'])
layers_routes.register(r'referencesystems', metadata_views.NestedReferenceSystemViewSet,
                       basename='layer-referencesystems', parents_query_lookups=['layer'])
layers_routes.register(r'keywords', metadata_views.NestedKeywordViewSet,
                       basename='layer-keywords', parents_query_lookups=['layer_metadata'])
layers_routes.register(r'dataset-metadata', metadata_views.NestedDatasetMetadataViewSet,
                       basename='layer-datasetmetadata', parents_query_lookups=['self_pointing_layers'])

wfs_routes = router.register(
    r'wfs', service_views.WebFeatureServiceViewSet, basename='wfs')
wfs_routes.register(r'featuretypes', service_views.NestedFeatureTypeViewSet,
                    basename='wfs-featuretypes', parents_query_lookups=['service'])
wfs_routes.register(r'service-contact', metadata_views.NestedServiceContactViewSet,
                    basename='wfs-service-contact', parents_query_lookups=['service_contact_webfeatureservice_metadata'])
wfs_routes.register(r'metadata-contact', metadata_views.NestedMetadataContactViewSet,
                    basename='wfs-metadata-contact', parents_query_lookups=['metadata_contact_webfeatureservice_metadata'])
wfs_routes.register(r'keywords', metadata_views.NestedKeywordViewSet,
                    basename='wfs-keywords', parents_query_lookups=['webfeatureservice_metadata'])
wfs_routes.register(r'proxy-settings', security_views.NestedWebFeatureServiceProxySettingViewSet,
                    basename='wfs-proxy-settings', parents_query_lookups=['secured_service'])
wfs_routes.register(r'allowed-wfs-operations', security_views.NestedAllowedWebFeatureServiceOperationViewSet,
                    basename='wfs-allowedwfsoperation', parents_query_lookups=['secured_service'])
wfs_routes.register(r'update-settings', update_views.NestedWebFeatureServiceUpdateSettingViewSet,
                    basename='wfs-update-settings', parents_query_lookups=['service'])
wfs_routes.register(r'update-jobs', update_views.NestedWebFeatureServiceUpdateJobViewSet,
                    basename='wfs-update-jobs', parents_query_lookups=['service'])
wfs_routes.register(r'monitoring-settings', monitoring_views.NestedWebFeatureServiceMonitoringSettingViewSet,
                    basename='wfs-monitoringsetting', parents_query_lookups=['service'])
wfs_routes.register(r'monitoring-runs', monitoring_views.NestedWebFeatureServiceMonitoringRunViewSet,
                    basename='wfs-monitoringrun', parents_query_lookups=['setting__service'])

feature_types_routes = router.register(
    r'featuretypes', service_views.FeatureTypeViewSet, basename='featuretype')
feature_types_routes.register(r'referencesystems', metadata_views.NestedReferenceSystemViewSet,
                              basename='featuretype-referencesystems', parents_query_lookups=['featuretype'])
feature_types_routes.register(r'keywords', metadata_views.NestedKeywordViewSet,
                              basename='featuretype-keywords', parents_query_lookups=['featuretype_metadata'])
feature_types_routes.register(r'dataset-metadata', metadata_views.NestedDatasetMetadataViewSet,
                              basename='featuretype-datasetmetadata', parents_query_lookups=['self_pointing_feature_types'])

csw_routes = router.register(
    r'csw', service_views.CatalogueServiceViewSet, basename='csw')
csw_routes.register(r'dataset-metadata', metadata_views.NestedDatasetMetadataViewSet,
                    basename='csw-datasetmetadata', parents_query_lookups=['harvested_through'])
# the records tab of the catalogue lists the application records harvested through it
# beside the dataset ones; every harvested record carries the catalogue in
# `harvested_through` (update_relations in registry/models/harvest.py), the same
# lookup the dataset route above answers with (#1279)
csw_routes.register(r'application-metadata', metadata_views.NestedApplicationMetadataViewSet,
                    basename='csw-applicationmetadata', parents_query_lookups=['harvested_through'])
csw_routes.register(r'keywords', metadata_views.NestedKeywordViewSet,
                    basename='csw-keywords', parents_query_lookups=['catalogueservice_metadata'])
csw_routes.register(r'service-contact', metadata_views.NestedServiceContactViewSet,
                    basename='csw-service-contact', parents_query_lookups=['service_contact_catalogueservice_metadata'])
csw_routes.register(r'metadata-contact', metadata_views.NestedMetadataContactViewSet,
                    basename='csw-metadata-contact', parents_query_lookups=['metadata_contact_catalogueservice_metadata'])
csw_routes.register(r'operation-urls', service_views.NestedCatalogueServiceOperationUrlViewSet,
                    basename='csw-operationurls', parents_query_lookups=['service'])
csw_routes.register(r'harvesting-jobs', harvesting_views.NestedHarvestingJobViewSet,
                    basename='csw-harvesting-jobs', parents_query_lookups=['service'])
csw_routes.register(r'periodic-harvesting-jobs', harvesting_views.NestedPeriodicHarvestingJobViewSet,
                    basename='csw-periodicharvestingjobs', parents_query_lookups=['service'])
csw_routes.register(r'update-jobs', update_views.NestedCatalogueServiceUpdateJobViewSet,
                    basename='csw-update-jobs', parents_query_lookups=['service'])
csw_routes.register(r'monitoring-settings', monitoring_views.NestedCatalogueServiceMonitoringSettingViewSet,
                    basename='csw-monitoringsetting', parents_query_lookups=['service'])
csw_routes.register(r'monitoring-runs', monitoring_views.NestedCatalogueServiceMonitoringRunViewSet,
                    basename='csw-monitoringrun', parents_query_lookups=['setting__service'])

csw_op_urls_routes = router.register(
    r'csw-operation-urls', service_views.CatalogueServiceOperationUrlViewSet, basename='csw-operationurl')
csw_op_urls_routes.register('mime-types', metadata_views.NestedMimeTypeViewSet,
                            basename='csw-operationurl-mimetype', parents_query_lookups=['operation_url'])

harvesting_jobs_routes = router.register(
    r'harvesting/harvesting-jobs', harvesting_views.HarvestingJobViewSet, basename='harvestingjob')
harvesting_jobs_routes.register(r'temporary-md-metadata-files', harvesting_views.NestedTemporaryMdMetadataFileViewSet,
                                basename='harvestingjob-temporarymdmetadatafiles', parents_query_lookups=['job'])
harvesting_jobs_routes.register(r'harvested-metadata-records', harvesting_views.NestedHarvestedMetadataRelationViewSet,
                                basename='harvestingjob-harvestedmetadatarelations', parents_query_lookups=['harvesting_job'])
harvesting_jobs_routes.register(r'harvested-dataset-metadata-records', metadata_views.NestedDatasetMetadataViewSet,
                                basename='harvestingjob-harvesteddatasetmetadata', parents_query_lookups=['harvested_dataset_metadata_relation__harvesting_job'])
harvesting_jobs_routes.register(r'harvested-service-metadata-records', metadata_views.NestedServiceMetadataViewSet,
                                basename='harvestingjob-harvestedservicemetadata', parents_query_lookups=['harvested_service_metadata_relation__harvesting_job'])
harvesting_jobs_routes.register(r'harvested-application-metadata-records', metadata_views.NestedApplicationMetadataViewSet,
                                basename='harvestingjob-harvestedapplicationmetadata', parents_query_lookups=['harvested_application_metadata_relation__harvesting_job'])
harvesting_jobs_routes.register(r'harvesting-logs', harvesting_views.NestedHarvestingLogViewSet,
                                basename='harvestingjob-harvestinglog', parents_query_lookups=['harvesting_job'])

map_context_routes = router.register(
    r'mapcontexts', mapcontext_views.MapContextViewSet, basename='mapcontext')
map_context_routes.register(r'mapcontextlayers', mapcontext_views.NestedMapContextLayerViewSet,
                            basename='mapcontext-mapcontextlayers', parents_query_lookups=['map_context'])

dataset_metadata_routes = router.register(
    r'dataset-metadata', metadata_views.DatasetMetadataViewSet, basename='datasetmetadata')
dataset_metadata_routes.register(r'keywords', metadata_views.NestedKeywordViewSet,
                                 basename='datasetmetadata-keywords', parents_query_lookups=['datasetmetadatarecord_metadata'])
dataset_metadata_routes.register(r'licence', metadata_views.NestedLicenceViewSet,
                                 basename='datasetmetadata-licence', parents_query_lookups=['datasetmetadatarecord'])
dataset_metadata_routes.register(r'dataset-contact', metadata_views.NestedDatasetContactViewSet,
                                 basename='datasetmetadata-datasetcontact', parents_query_lookups=['datasetmetadatarecord_dataset_contact'])
dataset_metadata_routes.register(r'metadata-contact', metadata_views.NestedMetadataContactViewSet,
                                 basename='datasetmetadata-metadatacontact', parents_query_lookups=['datasetmetadatarecord_metadata_contact'])
dataset_metadata_routes.register(r'referencesystems', metadata_views.NestedReferenceSystemViewSet,
                                 basename='datasetmetadata-referencesystems', parents_query_lookups=['datasetmetadatarecord'])
dataset_metadata_routes.register(r'csws', service_views.NestedCatalogueServiceViewSet, basename='datasetmetadata-csws',
                                 parents_query_lookups=['registry_datasetmetadatarecord_metadata_record'])
dataset_metadata_routes.register(r'layers', service_views.NestedLayerViewSet, basename='datasetmetadata-layers',
                                 parents_query_lookups=['metadata_relation__dataset_metadata'])
dataset_metadata_routes.register(r'featuretypes', service_views.NestedFeatureTypeViewSet,
                                 basename='datasetmetadata-featuretypes', parents_query_lookups=['metadata_relation__dataset_metadata'])

service_metadata_routes = router.register(
    r'service-metadata', metadata_views.ServiceMetadataViewSet, basename='servicemetadata')
service_metadata_routes.register(r'csws', service_views.NestedCatalogueServiceViewSet,
                                 basename='servicemetadata-csws', parents_query_lookups=['registry_servicemetadatarecord_metadata_record'])

service_metadata_routes.register(r'keywords', metadata_views.NestedKeywordViewSet,
                                 basename='servicemetadata-keywords', parents_query_lookups=['servicemetadatarecord_metadata'])
service_metadata_routes.register(r'licence', metadata_views.NestedLicenceViewSet,
                                 basename='servicemetadata-licence', parents_query_lookups=['servicemetadatarecord'])
service_metadata_routes.register(r'metadata-contact', metadata_views.NestedMetadataContactViewSet,
                                 basename='servicemetadata-metadatacontact', parents_query_lookups=['servicemetadatarecord_metadata_contact'])
service_metadata_routes.register(r'referencesystems', metadata_views.NestedReferenceSystemViewSet,
                                 basename='servicemetadata-referencesystems', parents_query_lookups=['servicemetadatarecord'])
service_metadata_routes.register(r'wms', service_views.NestedWebMapServiceViewSet,
                                 basename='servicemetadata-wms', parents_query_lookups=['metadata_relation__service_metadata'])
service_metadata_routes.register(r'wfs', service_views.NestedWebFeatureServiceViewSet,
                                 basename='servicemetadata-wfs', parents_query_lookups=['metadata_relation__service_metadata'])

application_metadata_routes = router.register(
    r'application-metadata', metadata_views.ApplicationMetadataViewSet, basename='applicationmetadata')
application_metadata_routes.register(r'keywords', metadata_views.NestedKeywordViewSet,
                                     basename='applicationmetadata-keywords', parents_query_lookups=['applicationmetadatarecord_metadata'])
application_metadata_routes.register(r'licence', metadata_views.NestedLicenceViewSet,
                                     basename='applicationmetadata-licence', parents_query_lookups=['applicationmetadatarecord'])
application_metadata_routes.register(r'application-contact', metadata_views.NestedApplicationContactViewSet,
                                     basename='applicationmetadata-applicationcontact', parents_query_lookups=['applicationmetadatarecord_application_contact'])
application_metadata_routes.register(r'metadata-contact', metadata_views.NestedMetadataContactViewSet,
                                     basename='applicationmetadata-metadatacontact', parents_query_lookups=['applicationmetadatarecord_metadata_contact'])
application_metadata_routes.register(r'referencesystems', metadata_views.NestedReferenceSystemViewSet,
                                     basename='applicationmetadata-referencesystems', parents_query_lookups=['applicationmetadatarecord'])
application_metadata_routes.register(r'csws', service_views.NestedCatalogueServiceViewSet,
                                     basename='applicationmetadata-csws', parents_query_lookups=['registry_applicationmetadatarecord_metadata_record'])


wms_monitoring_routes = router.register(r'monitoring/wms-monitoring-settings',
                                        monitoring_views.WebMapServiceMonitoringSettingViewSet, basename='webmapservicemonitoringsetting')
wms_monitoring_routes.register(r'get-capabilities-probes', monitoring_views.NestedGetCapabilitiesProbeViewSet,
                               basename='webmapservicemonitoringsetting-getcap-probes', parents_query_lookups=['setting'])
wms_monitoring_routes.register(r'get-map-probes', monitoring_views.NestedGetMapProbeViewSet,
                               basename='webmapservicemonitoringsetting-getmap-probes', parents_query_lookups=['setting'])

wms_monitoring_runs_routes = router.register(r'monitoring/wms-monitoring-runs',
                                             monitoring_views.WebMapServiceMonitoringRunViewSet, basename='webmapservicemonitoringrun')
wms_monitoring_runs_routes.register(r'get-cap-probe-results',
                                    monitoring_views.NestedGetCapabilitiesProbeResultViewSet,
                                    basename='webmapservicemonitoringsetting-getcap-probe-results',
                                    parents_query_lookups=['run'])
wms_monitoring_runs_routes.register(r'get-map-probe-results',
                                    monitoring_views.NestedGetMapProbeResultViewSet,
                                    basename='webmapservicemonitoringsetting-getmap-probe-results',
                                    parents_query_lookups=['run'])

wfs_monitoring_routes = router.register(r'monitoring/wfs-monitoring-settings',
                                        monitoring_views.WebFeatureServiceMonitoringSettingViewSet,
                                        basename='webfeatureservicemonitoringsetting')
wfs_monitoring_routes.register(r'get-capabilities-probes',
                               monitoring_views.NestedWebFeatureServiceGetCapabilitiesProbeViewSet,
                               basename='webfeatureservicemonitoringsetting-getcap-probes',
                               parents_query_lookups=['setting'])
wfs_monitoring_routes.register(r'get-feature-probes',
                               monitoring_views.NestedWebFeatureServiceGetFeatureProbeViewSet,
                               basename='webfeatureservicemonitoringsetting-getfeature-probes',
                               parents_query_lookups=['setting'])

wfs_monitoring_runs_routes = router.register(r'monitoring/wfs-monitoring-runs',
                                             monitoring_views.WebFeatureServiceMonitoringRunViewSet,
                                             basename='webfeatureservicemonitoringrun')
wfs_monitoring_runs_routes.register(r'get-cap-probe-results',
                                    monitoring_views.NestedWebFeatureServiceGetCapabilitiesProbeResultViewSet,
                                    basename='webfeatureservicemonitoringsetting-getcap-probe-results',
                                    parents_query_lookups=['run'])
wfs_monitoring_runs_routes.register(r'get-feature-probe-results',
                                    monitoring_views.NestedWebFeatureServiceGetFeatureProbeResultViewSet,
                                    basename='webfeatureservicemonitoringsetting-getfeature-probe-results',
                                    parents_query_lookups=['run'])

csw_monitoring_routes = router.register(r'monitoring/csw-monitoring-settings',
                                        monitoring_views.CatalogueServiceMonitoringSettingViewSet,
                                        basename='catalogueservicemonitoringsetting')
csw_monitoring_routes.register(r'get-capabilities-probes',
                               monitoring_views.NestedCatalogueServiceGetCapabilitiesProbeViewSet,
                               basename='catalogueservicemonitoringsetting-getcap-probes',
                               parents_query_lookups=['setting'])
csw_monitoring_routes.register(r'get-records-probes',
                               monitoring_views.NestedCatalogueServiceGetRecordsProbeViewSet,
                               basename='catalogueservicemonitoringsetting-getrecords-probes',
                               parents_query_lookups=['setting'])

csw_monitoring_runs_routes = router.register(r'monitoring/csw-monitoring-runs',
                                             monitoring_views.CatalogueServiceMonitoringRunViewSet,
                                             basename='catalogueservicemonitoringrun')
csw_monitoring_runs_routes.register(r'get-cap-probe-results',
                                    monitoring_views.NestedCatalogueServiceGetCapabilitiesProbeResultViewSet,
                                    basename='catalogueservicemonitoringsetting-getcap-probe-results',
                                    parents_query_lookups=['run'])
csw_monitoring_runs_routes.register(r'get-records-probe-results',
                                    monitoring_views.NestedCatalogueServiceGetRecordsProbeResultViewSet,
                                    basename='catalogueservicemonitoringsetting-getrecords-probe-results',
                                    parents_query_lookups=['run'])

router.register(r'harvesting/temporary-md-metadata-file',
                harvesting_views.TemporaryMdMetadataFileViewSet, basename='temporarymdmetadatafile')
router.register(r'harvesting/harvested-metadata-records',
                harvesting_views.HarvestedMetadataRelationViewSet, basename='harvestedmetadatarelation')
router.register(r'harvesting/periodic-harvesting-jobs',
                harvesting_views.PeriodicHarvestingJobViewSet, basename='periodicharvestingjob')
router.register(r'harvesting/harvesting-logs',
                harvesting_views.HarvestingLogViewSet, basename='harvestinglog')


# map context
router.register(r'mapcontextlayers',
                mapcontext_views.MapContextLayerViewSet, basename='mapcontextlayer')

# metadata
router.register(r'keywords', metadata_views.KeywordViewSet,
                basename='keyword')
router.register(r'mime-types', metadata_views.MimeTypeViewSet,
                basename='mime-type')
router.register(r'licences', metadata_views.LicenceViewSet,
                basename='licence')
# the authoring profiles of the records (#1240); the editor follows the
# profile link of a record here and fetches sections and rules with it
router.register(r'metadata-profiles',
                metadata_views.MetadataProfileViewSet, basename='metadataprofile')
router.register(r'referencesystems',
                metadata_views.ReferenceSystemViewSet, basename='referencesystem')
router.register(r'styles', metadata_views.StyleViewSet, basename='style')
router.register(r'metadata-contacts',
                metadata_views.MetadataContactViewSet, basename='metadatacontact')

# security
router.register(r'security/wms-authentication',
                security_views.WebMapServiceAuthenticationViewSet, basename='wmsauth')
router.register(r'security/wms-operations',
                security_views.WebMapServiceOperationViewSet, basename='wmsoperation')
router.register(r'security/wfs-authentication',
                security_views.WebFeatureServiceAuthenticationViewSet, basename='wfsauth')
router.register(r'security/wfs-operations',
                security_views.WebFeatureServiceOperationViewSet, basename='wfsoperation')

router.register(r'security/allowed-wms-operations',
                security_views.AllowedWebMapServiceOperationViewSet, basename='allowedwmsoperation')
router.register(r'security/allowed-wfs-operations',
                security_views.AllowedWebFeatureServiceOperationViewSet, basename='allowedwfsoperation')

router.register(r'security/wms-proxy-settings',
                security_views.WebMapServiceProxySettingViewSet, basename='webmapserviceproxysetting')
router.register(r'security/wfs-proxy-settings',
                security_views.WebFeatureServiceProxySettingViewSet, basename='webfeatureserviceproxysetting')

# updating
router.register(r'update/webmapservice-update-settings',
                update_views.WebMapServiceUpdateSettingViewSet, basename='webmapserviceupdatesetting')
wms_update_jobs_routes = router.register(r'update/webmapservice-update-jobs',
                                         update_views.WebMapServiceUpdateJobViewSet, basename='webmapserviceupdatejob')
wms_update_jobs_routes.register(r'layer-mappings', update_views.NestedLayerMappingViewSet,
                                basename='wms-update-jobs-layer-mappings', parents_query_lookups=['job'])
router.register(r'update/layer-mappings',
                update_views.LayerMappingViewSet, basename='layermapping')

router.register(r'update/webfeatureservice-update-settings',
                update_views.WebFeatureServiceUpdateSettingViewSet, basename='webfeatureserviceupdatesetting')
wfs_updating_routes = router.register(
    r"update/webfeatureservice-update-jobs",
    update_views.WebFeatureServiceUpdateJobViewSet,
    basename="webfeatureserviceupdatejob",
)
wfs_updating_routes.register(r'featuretype-mappings', update_views.NestedFeatureTypeMappingViewSet,
                             basename='wfs-update-jobs-featuretype-mappings', parents_query_lookups=['job'])
router.register(r'update/featuretype-mappings',
                update_views.FeatureTypeMappingViewSet, basename='featuretypemapping')

router.register(r'update/catalogueservice-update-settings',
                update_views.CatalogueServiceUpdateSettingViewSet, basename='catalogueserviceupdatesetting')
router.register(r'update/catalogueservice-update-jobs',
                update_views.CatalogueServiceUpdateJobViewSet, basename='catalogueserviceupdatejob')


# monitoring
router.register(r'monitoring/wms-monitoring-get-capabilities-probes',
                monitoring_views.GetCapabilitiesProbeViewSet, basename='webmapservicemonitoring-getcapabilities-probe')
router.register(r'monitoring/wms-monitoring-get-map-probes',
                monitoring_views.GetMapProbeViewSet, basename='webmapservicemonitoring-getmap-probe')
router.register(r'monitoring/wms-monitoring-get-capabilitites-probe-results',
                monitoring_views.GetCapabilitiesProbeResultViewSet, basename='webmapservicemonitoring-getcapabilities-probe-result')
router.register(r'monitoring/wms-monitoring-get-map-probe-results',
                monitoring_views.GetMapProbeResultViewSet, basename='webmapservicemonitoring-getmap-probe-result')
router.register(r'monitoring/wfs-monitoring-get-capabilities-probes',
                monitoring_views.WebFeatureServiceGetCapabilitiesProbeViewSet,
                basename='webfeatureservicemonitoring-getcapabilities-probe')
router.register(r'monitoring/wfs-monitoring-get-feature-probes',
                monitoring_views.WebFeatureServiceGetFeatureProbeViewSet,
                basename='webfeatureservicemonitoring-getfeature-probe')
router.register(r'monitoring/wfs-monitoring-get-capabilities-probe-results',
                monitoring_views.WebFeatureServiceGetCapabilitiesProbeResultViewSet,
                basename='webfeatureservicemonitoring-getcapabilities-probe-result')
router.register(r'monitoring/wfs-monitoring-get-feature-probe-results',
                monitoring_views.WebFeatureServiceGetFeatureProbeResultViewSet,
                basename='webfeatureservicemonitoring-getfeature-probe-result')
router.register(r'monitoring/csw-monitoring-get-capabilities-probes',
                monitoring_views.CatalogueServiceGetCapabilitiesProbeViewSet,
                basename='catalogueservicemonitoring-getcapabilities-probe')
router.register(r'monitoring/csw-monitoring-get-records-probes',
                monitoring_views.CatalogueServiceGetRecordsProbeViewSet,
                basename='catalogueservicemonitoring-getrecords-probe')
router.register(r'monitoring/csw-monitoring-get-capabilities-probe-results',
                monitoring_views.CatalogueServiceGetCapabilitiesProbeResultViewSet,
                basename='catalogueservicemonitoring-getcapabilities-probe-result')
router.register(r'monitoring/csw-monitoring-get-records-probe-results',
                monitoring_views.CatalogueServiceGetRecordsProbeResultViewSet,
                basename='catalogueservicemonitoring-getrecords-probe-result')


router.register(r'time-extents', metadata_views.TimeExtentViewSet, basename='timeextent')
router.register(r'languages', metadata_views.LanguageViewSet, basename='language')
router.register(r'iso-categories', metadata_views.IsoCategoryViewSet, basename='isocategory')
router.register(r'metadata-relations', metadata_views.MetadataRelationViewSet, basename='metadatarelation')
router.register(r'historical-dataset-metadata', historical_views.DatasetMetadataRecordHistoricalViewSet, basename='datasetmetadata-historical')
router.register(r'historical-service-metadata', historical_views.ServiceMetadataRecordHistoricalViewSet, basename='servicemetadata-historical')

# historical
router.register(r'historical-wms',
                historical_views.WebMapServiceHistoricalViewSet, basename='wms-historical')
router.register(r'historical-layers',
                historical_views.LayerHistoricalViewSet, basename='layer-historical')
router.register(r'historical-wfs',
                historical_views.WebFeatureServiceHistoricalViewSet, basename='wfs-historical')
router.register(r'historical-featuretypes',
                historical_views.FeatureTypeHistoricalViewSet, basename='featuretype-historical')
router.register(r'historical-csw',
                historical_views.CatalogueServiceHistoricalViewSet, basename='csw-historical')

urlpatterns = router.urls + [
    path('service-alerts', ServiceAlertListView.as_view(), name='service-alert-list'),
    # the side-effect-free draft preview of a proposed schedule, asked before
    # the screen saves (#1327)
    path(
        route=r'scheduling/preview',
        view=scheduling_views.SchedulingPreviewView.as_view(),
        name='scheduling-preview'
    ),
    # the stored response body of one probe result, answered as a plain file
    # and not as a json:api resource (#682)
    path(
        route=r'monitoring/probe-results/<str:probe_result_type>/<int:pk>/response',
        view=monitoring_views.ProbeResponseContentView.as_view(),
        name='probe-result-response'
    ),
    # the transient OWS Context of one external ATOM feed; plain JSON in both
    # directions, nothing of it is persisted (#1891)
    path(
        route=r'ows-context-imports/atom',
        view=ows_import_views.AtomFeedImportView.as_view(),
        name='atom-feed-import'
    ),
    path(
        route=r'statistical/webmapservices',
        view=stats_views.StatisticalWebMapServiceListView.as_view(),
        name='statistical-webmapservice'
    ),
    path(
        route=r'statistical/layers',
        view=stats_views.StatisticalLayerListView.as_view(),
        name='statistical-layer'
    ),
    path(
        route=r'statistical/layers-per-service',
        view=stats_views.StatisticalLayerPerServiceListView.as_view(),
        name='statistical-layer-per-service'
    ),
    path(
        route=r'statistical/webfeatureservices',
        view=stats_views.StatisticalWebFeatureServiceListView.as_view(),
        name='statistical-webfeatureservice'
    ),
    path(
        route=r'statistical/featuretypes',
        view=stats_views.StatisticalFeatureTypeListView.as_view(),
        name='statistical-featuretype'
    ),
    path(
        route=r'statistical/featuretypes-per-service',
        view=stats_views.StatisticalFeatureTypePerServiceListView.as_view(),
        name='statistical-featuretype-per-service'
    ),
    path(
        route=r'statistical/catalogueservices',
        view=stats_views.StatisticalCatalogueServiceListView.as_view(),
        name='statistical-catalogueservice'
    ),
    path(
        route=r'statistical/dataset-metadata-records',
        view=stats_views.StatisticalDatasetMetadataRecordListView.as_view(),
        name='statistical-dataset-metadata-records'
    ),
    path(
        route=r'statistical/service-metadata-records',
        view=stats_views.StatisticalServiceMetadataRecordListView.as_view(),
        name='statistical-service-metadata-records'
    ),
    path(
        route=r'statistical/harvested-metadata-relations',
        view=stats_views.StatisticalHarvestedMetadataRelationListView.as_view(),
        name='statistical-harvested-metadata-relations'
    ),
]
