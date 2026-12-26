import type { CswBuildError, CswQuery } from "./types";

import { describe, expect, it } from "vitest";

import { parseCapabilities, type CswCapabilities } from "./parseCapabilities";
import { CORE_OUTPUT_SCHEMA, ISO_OUTPUT_SCHEMA } from "./types";
import { validateQuery } from "./validate";

const codes = (errors: readonly CswBuildError[]): [string, string][] =>
  errors.map((error) => [error.field, error.code]);

const capabilities = (
  operations: Record<
    string,
    { methods?: ("GET" | "POST")[]; parameters?: Record<string, string[]> }
  >,
  extra: Partial<CswCapabilities> = {},
): CswCapabilities => ({
  versions: new Set(["2.0.2"]),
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
  dcQueryables: new Set<string>(),
  additionalQueryables: new Set<string>(),
  xpathQueryablesAllowed: false,
  spatialOperators: new Set<string>(),
  bboxCrs: new Set<string>(),
  ...extra,
});

const records = (overrides: Partial<CswQuery> = {}): CswQuery => ({
  operation: "GetRecords",
  method: "GET",
  version: "2.0.2",
  ...overrides,
});

/** the pycsw document doubles as a fully advertising catalogue */
const advertisingCaps = (): CswCapabilities =>
  parseCapabilities(
    `<?xml version="1.0" encoding="UTF-8"?>
     <csw:Capabilities xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
         xmlns:ows="http://www.opengis.net/ows"
         xmlns:ogc="http://www.opengis.net/ogc">
       <ows:OperationsMetadata>
         <ows:Operation name="GetRecords">
           <ows:DCP><ows:HTTP>
             <ows:Get/>
             <ows:Post/>
           </ows:HTTP></ows:DCP>
           <ows:Parameter name="typeNames">
             <ows:Value>csw:Record</ows:Value>
           </ows:Parameter>
           <ows:Parameter name="ElementSetName">
             <ows:Value>brief</ows:Value>
             <ows:Value>summary</ows:Value>
           </ows:Parameter>
           <ows:Parameter name="CONSTRAINTLANGUAGE">
             <ows:Value>FILTER</ows:Value>
           </ows:Parameter>
         </ows:Operation>
         <ows:Parameter name="version"><ows:Value>2.0.2</ows:Value></ows:Parameter>
         <ows:Constraint name="MaxRecordDefault"><ows:Value>10</ows:Value></ows:Constraint>
         <ows:Constraint name="SupportedDublinCoreQueryables">
           <ows:Value>Title,Abstract,Type</ows:Value>
         </ows:Constraint>
       </ows:OperationsMetadata>
       <ogc:Filter_Capabilities>
         <ogc:Spatial_Capabilities>
           <ogc:GeometryOperands>
             <ogc:GeometryOperand name="EPSG:4326"/>
           </ogc:GeometryOperands>
           <ogc:SpatialOperators><ogc:SpatialOperator name="BBOX"/></ogc:SpatialOperators>
         </ogc:Spatial_Capabilities>
       </ogc:Filter_Capabilities>
     </csw:Capabilities>`,
  ) ?? (() => { throw new Error("fixture did not parse"); })();

describe("validateQuery", () => {
  it("accepts a plain GetCapabilities", () => {
    expect(
      validateQuery(
        { operation: "GetCapabilities", method: "GET", version: "2.0.2" },
        null,
      ),
    ).toEqual([]);
  });

  it("rejects an unknown operation and version alone", () => {
    const errors = validateQuery(
      { operation: "Transaction" as CswQuery["operation"], method: "GET", version: "2.0.2" },
      null,
    );
    expect(codes(errors)).toEqual([["operation", "invalid"]]);
    expect(
      codes(
        validateQuery(
          { operation: "GetCapabilities", method: "GET", version: "3.0.0" },
          null,
        ),
      ),
    ).toEqual([["version", "invalid"]]);
  });

  it("reports operations and bindings the catalogue does not advertise", () => {
    const caps = capabilities({ GetRecords: { methods: ["GET"] } });
    expect(
      codes(validateQuery(records({ operation: "GetDomain" }), caps)),
    ).toContainEqual(["operation", "notAdvertised"]);
    expect(
      codes(validateQuery(records({ method: "POST" }), caps)),
    ).toContainEqual(["method", "notAdvertised"]);
  });

  describe("GetRecords", () => {
    it("pairs each record profile with its outputSchema", () => {
      expect(
        codes(
          validateQuery(
            records({ typeNames: "gmd:MD_Metadata", outputSchema: CORE_OUTPUT_SCHEMA }),
            null,
          ),
        ),
      ).toContainEqual(["outputSchema", "invalid"]);
      expect(
        validateQuery(
          records({ typeNames: "gmd:MD_Metadata", outputSchema: ISO_OUTPUT_SCHEMA }),
          null,
        ),
      ).toEqual([]);
    });

    it("refuses unadvertised type names and element sets", () => {
      // the catalogue answers the core profile and two element sets only
      const caps = capabilities({
        GetRecords: {
          parameters: {
            typeNames: ["csw:Record"],
            ElementSetName: ["brief", "summary"],
          },
        },
      });
      expect(
        codes(
          validateQuery(
            records({ typeNames: "gmd:MD_Metadata", elementSetName: "full" }),
            caps,
          ),
        ),
      ).toEqual(
        expect.arrayContaining([
          ["typeNames", "notAdvertised"],
          ["elementSetName", "notAdvertised"],
        ]),
      );
    });

    it("refuses unknown element sets and result types", () => {
      expect(
        codes(
          validateQuery(
            records({
              elementSetName: "all" as CswQuery["elementSetName"],
              resultType: "counts" as CswQuery["resultType"],
            }),
            null,
          ),
        ),
      ).toEqual(
        expect.arrayContaining([
          ["elementSetName", "invalid"],
          ["resultType", "invalid"],
        ]),
      );
    });

    it("needs positive page numbers within the advertised page size", () => {
      expect(
        codes(
          validateQuery(
            records({ startPosition: 0, maxRecords: 1.5 }),
            null,
          ),
        ),
      ).toEqual(
        expect.arrayContaining([
          ["startPosition", "invalid"],
          ["maxRecords", "invalid"],
        ]),
      );
      const caps = capabilities({ GetRecords: {} }, { maxRecordDefault: 10 });
      expect(
        codes(validateQuery(records({ maxRecords: 11 }), caps)),
      ).toEqual([["maxRecords", "tooMany"]]);
    });

    it("pairs each constraint with its language", () => {
      expect(
        codes(
          validateQuery(
            records({
              constraint: { language: "FILTER", filter: { op: "PropertyIsNull", propertyName: "Title" } },
            }),
            null,
          ),
        ),
      ).toEqual([["constraintLanguage", "required"]]);
      expect(
        codes(validateQuery(records({ constraintLanguage: "FILTER" }), null)),
      ).toEqual([["constraint", "required"]]);
    });

    it("generates CQL_TEXT only on advertisement", () => {
      const cql: Partial<CswQuery> = {
        constraintLanguage: "CQL_TEXT",
        constraint: { language: "CQL_TEXT", text: "Title = 'x'" },
      };
      // without capabilities the language may not be assumed
      expect(codes(validateQuery(records(cql), null))).toContainEqual([
        "constraintLanguage",
        "notAdvertised",
      ]);
      // with capabilities only an advertised language passes
      expect(codes(validateQuery(records(cql), capabilities({ GetRecords: {} })))).toContainEqual([
        "constraintLanguage",
        "notAdvertised",
      ]);
      expect(
        validateQuery(
          records(cql),
          capabilities({
            GetRecords: { parameters: { CONSTRAINTLANGUAGE: ["CQL_TEXT"] } },
          }),
        ),
      ).toEqual([]);
      // an empty CQL text is never sent
      expect(
        codes(
          validateQuery(
            records({
              constraintLanguage: "CQL_TEXT",
              constraint: { language: "CQL_TEXT", text: "   " },
            }),
            capabilities({
              GetRecords: { parameters: { CONSTRAINTLANGUAGE: ["CQL_TEXT"] } },
            }),
          ),
        ),
      ).toContainEqual(["constraint", "required"]);
    });

    it("checks filter nodes against the queryables advertisement", () => {
      const caps = advertisingCaps();
      expect(
        validateQuery(
          records({
            constraintLanguage: "FILTER",
            constraint: {
              language: "FILTER",
              filter: { op: "PropertyIsEqualTo", propertyName: "Type", literal: "dataset" },
            },
          }),
          caps,
        ),
      ).toEqual([]);
      const errors = validateQuery(
        records({
          constraintLanguage: "FILTER",
          constraint: {
            language: "FILTER",
            filter: {
              op: "And",
              items: [
                { op: "PropertyIsEqualTo", propertyName: "Nope", literal: "" },
                { op: "PropertyIsNull", propertyName: "  " },
              ],
            },
          },
        }),
        caps,
      );
      // one unadvertised property, one missing literal, one empty name
      expect(codes(errors)).toEqual(
        expect.arrayContaining([
          ["constraint", "notAdvertised"],
          ["constraint", "required"],
          ["constraint", "required"],
        ]),
      );
    });

    it("needs the BBOX operator and an advertised CRS", () => {
      const caps = advertisingCaps();
      const bbox = (crs?: string): CswQuery =>
        records({
          constraintLanguage: "FILTER",
          constraint: {
            language: "FILTER",
            filter: {
              op: "BBOX",
              envelope: ["8.5", "49", "8.7", "49.2"],
              ...(crs === undefined ? {} : { crs }),
            },
          },
        });
      expect(validateQuery(bbox(), caps)).toEqual([]);
      // an advertised coordinate system passes, an unadvertised one does not
      expect(validateQuery(bbox("EPSG:4326"), caps)).toEqual([]);
      expect(codes(validateQuery(bbox("EPSG:31467"), caps))).toContainEqual([
        "constraint",
        "notAdvertised",
      ]);
      // a catalogue without spatial operators refuses BBOX
      expect(
        codes(validateQuery(bbox(), capabilities({ GetRecords: {} }))),
      ).toContainEqual(["constraint", "notAdvertised"]);
      expect(
        codes(
          validateQuery(
            records({
              constraintLanguage: "FILTER",
              constraint: {
                language: "FILTER",
                filter: { op: "BBOX", envelope: ["8.5", "x", "8.7", "49.2"] },
              },
            }),
            null,
          ),
        ),
      ).toContainEqual(["constraint", "invalid"]);
    });
  });

  describe("GetRecordById", () => {
    it("needs usable identifiers and known schemas", () => {
      const base: CswQuery = {
        operation: "GetRecordById",
        method: "GET",
        version: "2.0.2",
      };
      expect(codes(validateQuery(base, null))).toEqual([["ids", "required"]]);
      expect(codes(validateQuery({ ...base, ids: [" "] }, null))).toEqual([
        ["ids", "empty"],
      ]);
      expect(
        codes(
          validateQuery(
            {
              ...base,
              ids: ["id"],
              outputSchema: "http://example.org/schema",
              elementSetName: "all" as CswQuery["elementSetName"],
            },
            null,
          ),
        ),
      ).toEqual(
        expect.arrayContaining([
          ["outputSchema", "invalid"],
          ["elementSetName", "invalid"],
        ]),
      );
    });
  });

  describe("GetDomain", () => {
    it("asks only for advertised parameters and properties", () => {
      const base: CswQuery = {
        operation: "GetDomain",
        method: "GET",
        version: "2.0.2",
      };
      expect(codes(validateQuery(base, null))).toEqual([
        ["domain", "required"],
      ]);
      const caps = capabilities(
        {
          GetDomain: {
            parameters: { ParameterName: ["GetRecords.typeNames"] },
          },
        },
        { dcQueryables: new Set(["Type"]) },
      );
      expect(
        validateQuery(
          { ...base, domain: { parameterName: "GetRecords.typeNames", propertyName: "Type" } },
          caps,
        ),
      ).toEqual([]);
      expect(
        codes(
          validateQuery(
            { ...base, domain: { parameterName: "GetRecords.unknown", propertyName: "Nope" } },
            caps,
          ),
        ),
      ).toEqual(
        expect.arrayContaining([
          ["domain", "notAdvertised"],
          ["domain", "notAdvertised"],
        ]),
      );
      expect(
        codes(validateQuery({ ...base, domain: { parameterName: "GetRecords.typeNames", propertyName: " " } }, caps)),
      ).toContainEqual(["domain", "invalid"]);
    });
  });

  describe("DescribeRecord", () => {
    it("checks advertised formats", () => {
      const base: CswQuery = {
        operation: "DescribeRecord",
        method: "GET",
        version: "2.0.2",
      };
      expect(
        validateQuery({ ...base, outputFormat: "application/xml" }, null),
      ).toEqual([]);
      expect(
        codes(
          validateQuery(
            { ...base, outputFormat: "text/plain" },
            capabilities({
              DescribeRecord: { parameters: { outputFormat: ["application/xml"] } },
            }),
          ),
        ),
      ).toContainEqual(["outputSchema", "notAdvertised"]);
    });
  });
});
