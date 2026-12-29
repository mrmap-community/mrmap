import type { CswCapabilities } from "./parseCapabilities";

import { describe, expect, it } from "vitest";

import { PRESET_IDS, seedPreset } from "./presets";
import { CSW_VERSION, ISO_OUTPUT_SCHEMA } from "./types";

const capabilities = (
  operations: Record<
    string,
    { methods?: ("GET" | "POST")[]; parameters?: Record<string, string[]> }
  >,
  queryables: string[] = [],
): CswCapabilities => ({
  versions: new Set([CSW_VERSION]),
  operations: new Map(
    Object.entries(operations).map(([name, advertised]) => [
      name,
      {
        name,
        methods: new Set<"GET" | "POST">(advertised.methods ?? ["GET", "POST"]),
        parameters: new Map(
          Object.entries(advertised.parameters ?? {}).map(([p, values]) => [
            p,
            new Set(values),
          ]),
        ),
      },
    ]),
  ),
  constraintNames: new Set<string>(),
  isoQueryables: new Set<string>(),
  dcQueryables: new Set(queryables),
  additionalQueryables: new Set<string>(),
  xpathQueryablesAllowed: false,
  spatialOperators: new Set<string>(),
  bboxCrs: new Set<string>(),
});

/** a catalogue which advertises everything the presets want to seed */
const rich = capabilities(
  {
    GetCapabilities: {},
    DescribeRecord: {},
    GetRecords: {},
    GetRecordById: {},
    GetDomain: { parameters: { ParameterName: ["GetRecords.typeNames"] } },
  },
  ["dc:title", "dc:type", "csw:AnyText"],
);

describe("seedPreset", () => {
  it("knows exactly the presets of the design", () => {
    expect(PRESET_IDS).toEqual([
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
    ]);
  });

  it("seeds the identity trio on every preset", () => {
    for (const preset of PRESET_IDS) {
      const { query } = seedPreset(preset, null);
      expect(query.version).toBe(CSW_VERSION);
      expect(query.operation).not.toBeUndefined();
    }
  });

  it("seeds discovery operations without record parameters", () => {
    expect(seedPreset("getCapabilities", null).query).toEqual({
      operation: "GetCapabilities",
      method: "GET",
      version: CSW_VERSION,
    });
    expect(seedPreset("describeRecord", null).query).toEqual({
      operation: "DescribeRecord",
      method: "GET",
      version: CSW_VERSION,
      typeNames: "csw:Record",
    });
  });

  it("seeds the hit count as an ISO count request", () => {
    const { query, notes } = seedPreset("countRecords", rich);
    expect(notes).toEqual([]);
    expect(query).toMatchObject({
      operation: "GetRecords",
      typeNames: "gmd:MD_Metadata",
      resultType: "hits",
      maxRecords: 10,
    });
    // counting answers no records, so no element set is preselected
    expect(query.elementSetName).toBeUndefined();
  });

  it("seeds a paged summary listing", () => {
    expect(seedPreset("allRecords", rich).query).toMatchObject({
      operation: "GetRecords",
      typeNames: "csw:Record",
      resultType: "results",
      elementSetName: "summary",
      maxRecords: 10,
      startPosition: 1,
    });
  });

  describe("classification by the advertised type property", () => {
    for (const [preset, literal] of [
      ["datasets", "dataset"],
      ["services", "service"],
    ] as const) {
      it(`classifies ${literal} on the advertised property`, () => {
        const { query, notes } = seedPreset(preset, rich);
        expect(notes).toEqual([]);
        expect(query.constraint).toEqual({
          language: "FILTER",
          filter: {
            op: "PropertyIsEqualTo",
            propertyName: "dc:type",
            literal,
          },
        });
        expect(query.constraintLanguage).toBe("FILTER");
      });

      it(`leaves ${literal} classification out without an advertised type`, () => {
        const { query, notes } = seedPreset(preset, capabilities({ GetRecords: {} }));
        expect(query.constraint).toBeUndefined();
        expect(notes).toHaveLength(1);
        expect(notes[0]).toMatchObject({ field: "constraint", code: "notAdvertised" });
        expect(notes[0].message).toContain("no record type property");
        // the listing itself stays usable
        expect(query.operation).toBe("GetRecords");
      });
    }
  });

  it("searches the keyword on the advertised free text property", () => {
    const { query, notes } = seedPreset("searchByKeyword", rich);
    expect(notes).toEqual([]);
    expect(query.constraint).toEqual({
      language: "FILTER",
      filter: {
        op: "PropertyIsLike",
        propertyName: "csw:AnyText",
        literal: "keyword",
        wildCard: "%",
        singleChar: "_",
      },
    });
  });

  it("leaves the keyword out without a free text property", () => {
    const { query, notes } = seedPreset(
      "searchByKeyword",
      capabilities({ GetRecords: {} }),
    );
    expect(query.constraint).toBeUndefined();
    expect(notes[0].message).toContain("no free text property");
  });

  it("seeds GetRecordById with a full ISO record", () => {
    expect(seedPreset("getRecordById", null).query).toEqual({
      operation: "GetRecordById",
      method: "GET",
      version: CSW_VERSION,
      ids: [],
      outputSchema: ISO_OUTPUT_SCHEMA,
      elementSetName: "full",
    });
  });

  describe("GetDomain", () => {
    it("prefers an advertised parameter name", () => {
      const { query, notes } = seedPreset("getDomain", rich);
      expect(notes).toEqual([]);
      expect(query.domain).toEqual({ parameterName: "GetRecords.typeNames" });
    });

    it("falls back to a common parameter and explains the unadvertised operation", () => {
      const { query, notes } = seedPreset(
        "getDomain",
        capabilities({ GetRecords: {} }),
      );
      expect(query.domain).toEqual({ parameterName: "GetRecords.typeNames" });
      expect(notes).toHaveLength(1);
      expect(notes[0]).toMatchObject({ field: "operation", code: "notAdvertised" });
      expect(notes[0].message).toContain("does not advertise GetDomain");
    });

    it("uses an advertised parameter when the preferred one is absent", () => {
      const { query } = seedPreset(
        "getDomain",
        capabilities({
          GetDomain: {
            parameters: { ParameterName: ["GetRecords.ElementSetName"] },
          },
        }),
      );
      expect(query.domain?.parameterName).toBe("GetRecords.ElementSetName");
    });
  });

  it("falls back to the advertised record profile", () => {
    // countRecords wants the ISO profile, the catalogue answers core only
    const { query } = seedPreset(
      "countRecords",
      capabilities({
        GetRecords: { parameters: { typeNames: ["csw:Record"] } },
      }),
    );
    expect(query.typeNames).toBe("csw:Record");
  });

  it("seeds the custom request as an open record listing", () => {
    const { query, notes } = seedPreset("custom", null);
    expect(notes).toEqual([]);
    expect(query).toMatchObject({
      operation: "GetRecords",
      resultType: "results",
    });
    expect(query.constraint).toBeUndefined();
  });

  it("honours the requested binding", () => {
    expect(seedPreset("allRecords", rich, "POST").query.method).toBe("POST");
    expect(seedPreset("getCapabilities", null, "POST").query.method).toBe(
      "POST",
    );
  });
});
