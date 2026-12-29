import {
  advertisedValues,
  advertisedQueryables,
  isAdvertised,
  type CswCapabilities,
} from "./parseCapabilities";
import { CSW_VERSION, ISO_OUTPUT_SCHEMA, type CswBuildError, type CswQuery, type CswTypeName } from "./types";

/**
 * the presets of the request builder: each seeds one editable starting query
 * for a discovery task, never sends anything. Values which the catalogue
 * does not advertise are left out of the seeded query and answered by a note
 * instead, so a preset can not produce an invalid request by assumption.
 */

export type CswPresetId =
  | "getCapabilities"
  | "describeRecord"
  | "countRecords"
  | "allRecords"
  | "datasets"
  | "services"
  | "searchByKeyword"
  | "getRecordById"
  | "getDomain"
  | "custom";

export const PRESET_IDS: readonly CswPresetId[] = [
  "getCapabilities",
  "describeRecord",
  "countRecords",
  "allRecords",
  "datasets",
  "services",
  "searchByKeyword",
  "getRecordById",
  "getDomain",
  "custom",
];

export interface SeededPreset {
  readonly query: CswQuery;
  /** why the preset left a value out; translated by the UI through its message */
  readonly notes: readonly CswBuildError[];
}

const note = (
  field: CswBuildError["field"],
  message: string,
): CswBuildError => ({ field, code: "notAdvertised", message });

/** the advertised spelling of the record type property, e.g. `dc:type` */
const typeQueryable = (capabilities: CswCapabilities | null): string | undefined =>
  advertisedQueryables(capabilities).find((property) =>
    /^(\w+:)?type$/i.test(property),
  );

/** the advertised spelling of the free text property, e.g. `csw:AnyText` */
const anyTextQueryable = (
  capabilities: CswCapabilities | null,
): string | undefined =>
  advertisedQueryables(capabilities).find((property) =>
    /^(\w+:)?anytext$/i.test(property),
  );

const base = (
  operation: CswQuery["operation"],
  method: CswQuery["method"] = "GET",
): CswQuery => ({ operation, method, version: CSW_VERSION });

const recordsBase = (
  capabilities: CswCapabilities | null,
  typeNames: CswTypeName,
): CswQuery => {
  const advertisedTypeNames = advertisedValues(
    capabilities,
    "GetRecords",
    "typeNames",
  );
  const typeNamesIsAdvertised =
    !advertisedTypeNames ||
    [...advertisedTypeNames].some(
      (advertised) => advertised.toLowerCase() === typeNames.toLowerCase(),
    );
  return {
    ...base("GetRecords"),
    typeNames: typeNamesIsAdvertised ? typeNames : "csw:Record",
  };
};

/** the seeded query and the notes of one preset for one set of capabilities */
export const seedPreset = (
  preset: CswPresetId,
  capabilities: CswCapabilities | null,
  method: CswQuery["method"] = "GET",
): SeededPreset => {
  switch (preset) {
    case "getCapabilities":
      return { query: { ...base("GetCapabilities", method) }, notes: [] };

    case "describeRecord":
      return {
        query: { ...base("DescribeRecord", method), typeNames: "csw:Record" },
        notes: [],
      };

    case "countRecords":
      return {
        query: {
          ...recordsBase(capabilities, "gmd:MD_Metadata"),
          method,
          resultType: "hits",
          maxRecords: 10,
        },
        notes: [],
      };

    case "allRecords":
      return {
        query: {
          ...recordsBase(capabilities, "csw:Record"),
          method,
          resultType: "results",
          elementSetName: "summary",
          maxRecords: 10,
          startPosition: 1,
        },
        notes: [],
      };

    case "datasets":
    case "services": {
      const literal = preset === "datasets" ? "dataset" : "service";
      const property = typeQueryable(capabilities);
      const query = recordsBase(capabilities, "csw:Record");
      if (property === undefined) {
        return {
          query: { ...query, method, resultType: "results", elementSetName: "summary", maxRecords: 10 },
          notes: [
            note(
              "constraint",
              `the catalogue advertises no record type property, so records cannot be classified as ${literal}`,
            ),
          ],
        };
      }
      return {
        query: {
          ...query,
          method,
          resultType: "results",
          elementSetName: "summary",
          maxRecords: 10,
          constraintLanguage: "FILTER",
          constraint: {
            language: "FILTER",
            filter: {
              op: "PropertyIsEqualTo",
              propertyName: property,
              literal,
            },
          },
        },
        notes: [],
      };
    }

    case "searchByKeyword": {
      const property = anyTextQueryable(capabilities);
      const query = recordsBase(capabilities, "csw:Record");
      if (property === undefined) {
        return {
          query: {
            ...query,
            method,
            resultType: "results",
            elementSetName: "brief",
            maxRecords: 10,
          },
          notes: [
            note(
              "constraint",
              "the catalogue advertises no free text property, so the keyword cannot be searched",
            ),
          ],
        };
      }
      return {
        query: {
          ...query,
          method,
          resultType: "results",
          elementSetName: "brief",
          maxRecords: 10,
          constraintLanguage: "FILTER",
          constraint: {
            language: "FILTER",
            filter: {
              op: "PropertyIsLike",
              propertyName: property,
              literal: "keyword",
              wildCard: "%",
              singleChar: "_",
            },
          },
        },
        notes: [],
      };
    }

    case "getRecordById":
      return {
        query: {
          ...base("GetRecordById", method),
          ids: [],
          outputSchema: ISO_OUTPUT_SCHEMA,
          elementSetName: "full",
        },
        notes: [],
      };

    case "getDomain": {
      const advertised = advertisedValues(
        capabilities,
        "GetDomain",
        "ParameterName",
      );
      const preferred = ["GetRecords.typeNames", "GetRecords.ElementSetName"];
      const parameterName = advertised
        ? preferred.find((name) =>
            [...advertised].some(
              (value) => value.toLowerCase() === name.toLowerCase(),
            ),
          ) ?? [...advertised][0]
        : "GetRecords.typeNames";
      const notes: CswBuildError[] = [];
      if (!isAdvertised(capabilities, "GetDomain", method)) {
        notes.push(
          note("operation", "the catalogue does not advertise GetDomain; it is optional in CSW 2.0.2"),
        );
      }
      return {
        query: { ...base("GetDomain", method), domain: { parameterName } },
        notes,
      };
    }

    case "custom":
      return {
        query: { ...base("GetRecords", method), resultType: "results" },
        notes: [],
      };
  }
};
