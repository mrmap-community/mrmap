import type { RaRecord } from "react-admin";

/**
 * The data behind the guided monitoring setup (#745): which probes a protocol
 * proposes, which payload each proposal carries and which key decides that an
 * equivalent probe already exists. The payload names follow the camelCase
 * members of the OpenAPI contract; relationships travel as `{ id }` records,
 * like `capsulateJsonApiPrimaryData` expects them.
 */

export interface ProbeSetupConfig {
  /** resource of the probe, e.g. `GetMapProbe` */
  resource: string;
  /** attribute of the setting record which lists the probes of this kind */
  source: string;
  /** translation key of the proposals label */
  labelKey: string;
}

export interface MonitoringSetupConfig {
  settingResource: string;
  serviceResource: string;
  /** layers or feature types listed under the service; absent for CSW */
  childResource?: string;
  /** the GetCapabilities request which every setup starts from */
  capabilitiesProbe: ProbeSetupConfig;
  /** the representative operation which answers the service itself */
  operationProbe: ProbeSetupConfig;
  /** field of a child record named in the operations label */
  childNameField: string;
  /** why an operation proposal cannot be built from a child record */
  childUnavailableKey: string;
}

const setupConfigs: Record<string, MonitoringSetupConfig> = {
  WebMapServiceMonitoringSetting: {
    settingResource: "WebMapServiceMonitoringSetting",
    serviceResource: "WebMapService",
    childResource: "Layer",
    capabilitiesProbe: {
      resource: "GetCapabilitiesProbe",
      source: "getCapabilititesProbes",
      labelKey: "monitoringSetup.proposals.getCapabilities",
    },
    operationProbe: {
      resource: "GetMapProbe",
      source: "getMapProbes",
      labelKey: "monitoringSetup.proposals.getMap",
    },
    childNameField: "name",
    childUnavailableKey: "monitoringSetup.proposals.unavailable.layer",
  },
  WebFeatureServiceMonitoringSetting: {
    settingResource: "WebFeatureServiceMonitoringSetting",
    serviceResource: "WebFeatureService",
    childResource: "FeatureType",
    capabilitiesProbe: {
      resource: "WebFeatureServiceGetCapabilitiesProbe",
      source: "getCapabilitiesProbes",
      labelKey: "monitoringSetup.proposals.getCapabilities",
    },
    operationProbe: {
      resource: "WebFeatureServiceGetFeatureProbe",
      source: "getFeatureProbes",
      labelKey: "monitoringSetup.proposals.getFeature",
    },
    childNameField: "name",
    childUnavailableKey: "monitoringSetup.proposals.unavailable.featureType",
  },
  CatalogueServiceMonitoringSetting: {
    settingResource: "CatalogueServiceMonitoringSetting",
    serviceResource: "CatalogueService",
    capabilitiesProbe: {
      resource: "CatalogueServiceGetCapabilitiesProbe",
      source: "getCapabilitiesProbes",
      labelKey: "monitoringSetup.proposals.getCapabilities",
    },
    operationProbe: {
      resource: "CatalogueServiceGetRecordsProbe",
      source: "getRecordsProbes",
      labelKey: "monitoringSetup.proposals.getRecords",
    },
    childNameField: "name",
    childUnavailableKey: "monitoringSetup.proposals.unavailable.records",
  },
};

export const getSetupConfig = (
  settingResource: string,
): MonitoringSetupConfig | undefined => setupConfigs[settingResource];

/** the values the guided setup pre-fills, none of which asks the services */
export const DEFAULT_TIMEOUT = 30;
export const DEFAULT_TYPE_NAMES = "gmd:MD_Metadata";
export const DEFAULT_RESULT_TYPE = "results";
export const DEFAULT_ELEMENT_SET_NAME = "summary";
export const DEFAULT_MAX_RECORDS = 1;
export const DEFAULT_MAX_FEATURES = 1;
export const DEFAULT_SCHEDULE = "0 3 * * *";
/** keeps the optional proposals from becoming an unbounded fan-out */
export const MAX_EXTRA_PROPOSALS = 10;

/** mirrors the backend's CRONTAB_TIME_REGEX (system/fields.py) */
export const CRONTAB_PATTERN =
  /^[\d*/,-]+(\s+[\d*/,-]+){4}(\s+\S+)?$/;

export interface ProbeProposal {
  /** stable identity of the row, independent of its adjustable values */
  key: string;
  probeResource: string;
  labelKey: string;
  /** values for the proposals label, e.g. the layers name */
  labelOptions?: Record<string, unknown>;
  /** payload without the setting relation */
  data: Record<string, unknown>;
  /** key which decides that an equivalent probe already exists */
  dedupeKey: string;
  /** set when the proposal cannot be built from the loaded records */
  unavailableKey?: string;
  /** the operator selects these; the representative ones come checked */
  optional: boolean;
}

/** ids of a relationship value however the provider handed it over */
export const toIds = (value: unknown): string[] => {
  if (value === undefined || value === null) return [];
  let list: unknown[];
  if (Array.isArray(value)) {
    list = value;
  } else if (
    typeof value === "object" &&
    Array.isArray((value as { data?: unknown }).data)
  ) {
    list = (value as { data: unknown[] }).data;
  } else {
    list = [value];
  }
  return list
    .map((item) => {
      if (typeof item === "string" || typeof item === "number") return String(item);
      if (typeof item === "object" && item !== null && "id" in item)
        return String((item as RaRecord).id);
      return "";
    })
    .filter(Boolean);
};

/** sort ids deterministically, independent of the platform's default collation */
const compareIds = (a: string, b: string): number => {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
};

/**
 * The identity of a probe of these settings: one GetCapabilities per setting,
 * one map request per layer and reference system, one feature request per
 * feature type and one records request per set of type names. Manual probes
 * with other values stay untouched beside the proposed ones.
 */
export const probeIdentity = (
  probeResource: string,
  record: Record<string, unknown>,
): string => {
  switch (probeResource) {
    case "GetMapProbe":
      return [
        probeResource,
        toIds(record.layers).sort(compareIds).join(","),
        toIds(record.referenceSystem).sort(compareIds).join(","),
      ].join("|");
    case "WebFeatureServiceGetFeatureProbe":
      return [
        probeResource,
        toIds(record.featureTypes).sort(compareIds).join(","),
      ].join("|");
    case "CatalogueServiceGetRecordsProbe":
      return [
        probeResource,
        typeof record.typeNames === "string"
          ? record.typeNames
          : DEFAULT_TYPE_NAMES,
      ].join("|");
    default:
      return probeResource;
  }
};

export interface ProposalOptions {
  timeout: number;
  typeNames: string;
}

/** the child record a GetMap proposal can actually be built from */
const isDrawable = (child: RaRecord): boolean =>
  typeof child.name === "string" &&
  child.name !== "" &&
  child.bboxLatLon !== undefined &&
  child.bboxLatLon !== null &&
  toIds(child.referenceSystems)[0] !== undefined;

/**
 * The proposals the dialog shows: always the GetCapabilities request, the
 * representative operation of the protocol and, per layer or feature type,
 * optional additional requests up to `MAX_EXTRA_PROPOSALS`.
 */
export const buildProposals = (
  config: MonitoringSetupConfig,
  children: RaRecord[],
  options: ProposalOptions,
): ProbeProposal[] => {
  const { capabilitiesProbe, operationProbe } = config;
  const proposals: ProbeProposal[] = [
    {
      key: `caps`,
      probeResource: capabilitiesProbe.resource,
      labelKey: capabilitiesProbe.labelKey,
      data: { timeout: options.timeout },
      dedupeKey: probeIdentity(capabilitiesProbe.resource, {}),
      optional: false,
    },
  ];

  if (config.childResource === undefined) {
    // the catalogue answers one GetRecords proposal with adjustable type names
    const data = {
      timeout: options.timeout,
      typeNames: options.typeNames,
      resultType: DEFAULT_RESULT_TYPE,
      elementSetName: DEFAULT_ELEMENT_SET_NAME,
      maxRecords: DEFAULT_MAX_RECORDS,
    };
    proposals.push({
      key: "records",
      probeResource: operationProbe.resource,
      labelKey: operationProbe.labelKey,
      data,
      dedupeKey: probeIdentity(operationProbe.resource, data),
      optional: false,
    });
    return proposals;
  }

  let representativeTaken = false;
  let extras = 0;
  children.forEach((child) => {
    const name = child[config.childNameField];
    const isGetMap = operationProbe.resource === "GetMapProbe";
    const usable = !isGetMap || isDrawable(child);
    if (!usable) {
      proposals.push({
        key: `op:${child.id}`,
        probeResource: operationProbe.resource,
        labelKey: operationProbe.labelKey,
        labelOptions: { name: String(name ?? child.id) },
        data: {},
        dedupeKey: "",
        unavailableKey: config.childUnavailableKey,
        optional: true,
      });
      return;
    }
    if (representativeTaken && extras >= MAX_EXTRA_PROPOSALS) return;
    const relationship = isGetMap
      ? {
          layers: [{ id: child.id }],
          referenceSystem: [{ id: toIds(child.referenceSystems)[0] }],
          bboxLatLon: child.bboxLatLon,
        }
      : { featureTypes: [{ id: child.id }], maxFeatures: DEFAULT_MAX_FEATURES };
    const data = { timeout: options.timeout, ...relationship };
    proposals.push({
      key: `op:${child.id}`,
      probeResource: operationProbe.resource,
      labelKey: operationProbe.labelKey,
      labelOptions: { name: String(name ?? child.id) },
      data,
      dedupeKey: probeIdentity(operationProbe.resource, data),
      optional: representativeTaken,
    });
    if (representativeTaken) extras += 1;
    representativeTaken = true;
  });

  return proposals;
};
