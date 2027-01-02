import type { PropsWithChildren } from "react";
import { DateField, useRecordContext, useTranslate } from "react-admin";
import { ReadyState } from "react-use-websocket";

import AutoGraphIcon from "@mui/icons-material/AutoGraph";
import SearchIcon from "@mui/icons-material/Search";
import WarningAmberIcon from "@mui/icons-material/WarningAmber";
import { Alert } from "@mui/material";

import { useHttpClientContext } from "../../../../context/HttpClientContext";
import CronInput from "../../../Input/CronInput";
import SchedulePreviewPanel from "../../Generic/Schedule/SchedulePreviewPanel";
import ServiceAttentionTab from "../../Generic/ServiceShow/ServiceAttentionTab";
import ServiceMetadataTab from "../../Generic/ServiceShow/ServiceMetadataTab";
import ServiceRelatedTab from "../../Generic/ServiceShow/ServiceRelatedTab";
import ServiceShow, {
  type ServiceTab,
} from "../../Generic/ServiceShow/ServiceShow";
import CswClientTab from "../CswClient/CswClientTab";
import HarvestingScheduleWarnings from "./HarvestingScheduleWarnings";
import HarvestStepSizeField from "./HarvestStepSizeField";
import MonitoringTab from "./MonitoringTab";
import Overview from "./Overview";
import Records from "./Records";

const HarvestingTab = ({ children }: PropsWithChildren) => {
  const service = useRecordContext();
  const translate = useTranslate();
  return service?.isHarvestable === false
    ? <Alert severity="info">{translate("harvestingSchedules.unavailable")}</Alert>
    : children;
};

/**
 * The runs of this catalogue. The moment a run was made is answered as `dateCreated`
 * - the tab declared it as `createdAt` for ages, a key no field of a harvesting job
 * answers, which left the column silently empty for every run (#1078). Its header is
 * titled through the translations here because the resource answers no titles of its
 * own yet (#1085), and a run whose start cannot be known shows the empty text.
 */
const HarvestingRunsTab = () => {
  const translate = useTranslate();
  const { realtimeIsReady } = useHttpClientContext();
  return (
    <HarvestingTab>
      <ServiceRelatedTab
        resource="HarvestingJob"
        realtime
        refetchInterval={realtimeIsReady === ReadyState.OPEN ? false : 20000}
        defaultSelectedColumns={["id", "phase", "progress", "dateCreated", "doneAt"]}
        updateFieldDefinitions={[
          {
            component: DateField,
            props: {
              source: "dateCreated",
              label: translate("harvestingActivity.started"),
              showTime: true,
              emptyText: "—",
            },
          },
        ]}
      />
    </HarvestingTab>
  );
};

/**
 * The harvesting schedules of this catalogue. The preview panel rides along
 * into the create and edit dialogs: harvesting saves the crontab together
 * with the job, so the pre-save answer belongs to this form (#1327).
 */
const HarvestingSchedulesTab = () => {
  const service = useRecordContext();
  return (
    <HarvestingTab>
      <ServiceRelatedTab
        resource="PeriodicHarvestingJob"
        header={<HarvestingScheduleWarnings />}
        defaultSelectedColumns={["enabled", "scheduling", "timeUntilNextRun"]}
        formFieldOverrides={[
          {
            component: CronInput,
            props: { source: "scheduling" },
          },
        ]}
        referenceInputs={[
          <SchedulePreviewPanel
            key="schedule-preview"
            operation="harvest"
            serviceKind="CatalogueService"
            serviceId={service?.id}
          />,
        ]}
      />
    </HarvestingTab>
  );
};

const tabs: ServiceTab[] = [
  {
    path: "",
    label: "serviceShow.overview",
    icon: <AutoGraphIcon />,
    content: <Overview />,
  },
  {
    path: "alerts",
    label: "serviceShow.attention",
    icon: <WarningAmberIcon />,
    content: <ServiceAttentionTab />,
  },
  {
    path: "metadata",
    label: "serviceShow.metadata",
    resource: "CatalogueService",
    operation: "partial_update_CatalogueService",
    content: (
      <ServiceMetadataTab
        updateFieldDefinitions={[
          {
            component: HarvestStepSizeField,
            props: { source: "maxStepSize" },
          },
        ]}
      />
    ),
  },
  {
    path: "CatalogueServiceOperationUrl/*",
    label: "serviceShow.operationUrls",
    resource: "CatalogueServiceOperationUrl",
    countSource: "operationUrls",
    operation: "list_related_CatalogueServiceOperationUrl_of_CatalogueService",
    content: (
      <ServiceRelatedTab
        resource="CatalogueServiceOperationUrl"
        defaultSelectedColumns={["operation", "url", "method"]}
      />
    ),
  },
  { path: "records/*", label: "serviceShow.records", content: <Records /> },
  {
    path: "csw-client",
    label: "serviceShow.cswClient",
    icon: <SearchIcon />,
    content: <CswClientTab />,
  },
  {
    path: "HarvestingJob/*",
    label: "serviceShow.harvesting",
    resource: "HarvestingJob",
    operation: "list_related_HarvestingJob_of_CatalogueService",
    content: <HarvestingRunsTab />,
  },
  {
    path: "PeriodicHarvestingJob/*",
    label: "serviceShow.schedules",
    resource: "PeriodicHarvestingJob",
    operation: "list_related_PeriodicHarvestingJob_of_CatalogueService",
    content: <HarvestingSchedulesTab />,
  },
  {
    path: "CatalogueServiceMonitoringSetting/*",
    label: "serviceShow.monitoring",
    resource: "CatalogueServiceMonitoringSetting",
    countSource: "catalogueServiceMonitoringSettings",
    operation:
      "list_related_CatalogueServiceMonitoringSetting_of_CatalogueService",
    content: <MonitoringTab />,
  },
];

export default function ShowCatalogueService() {
  return <ServiceShow tabs={tabs} />;
}
