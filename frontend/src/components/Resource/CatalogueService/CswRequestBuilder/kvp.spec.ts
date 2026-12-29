import type { CswQuery } from "./types";

import { describe, expect, it } from "vitest";

import { KVP_NAMESPACE } from "./constants";
import { buildKvpParams, buildKvpUrl } from "./kvp";

const caps = (
  operations: Record<
    string,
    { methods?: ("GET" | "POST")[]; parameters?: Record<string, string[]> }
  >,
  maxRecordDefault?: number,
) => ({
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
  ...(maxRecordDefault === undefined ? {} : { maxRecordDefault }),
});

const records = (
  overrides: Partial<CswQuery> = {},
): CswQuery => ({
  operation: "GetRecords",
  method: "GET",
  version: "2.0.2",
  ...overrides,
});

const expectParams = (
  query: CswQuery,
  capabilities = null,
): URLSearchParams => {
  const result = buildKvpParams(query, capabilities);
  if (!result.ok) {
    throw new Error(
      `unexpected build errors: ${JSON.stringify(result.errors)}`,
    );
  }
  return result.value;
};

describe("buildKvpParams", () => {
  it("sends the identity trio for GetCapabilities", () => {
    const params = expectParams({
      operation: "GetCapabilities",
      method: "GET",
      version: "2.0.2",
    });
    expect(params.get("SERVICE")).toBe("CSW");
    expect(params.get("REQUEST")).toBe("GetCapabilities");
    expect(params.get("VERSION")).toBe("2.0.2");
    expect([...params.keys()]).toEqual(["SERVICE", "REQUEST", "VERSION"]);
  });

  it("sends the GetRecords defaults with the bound namespace prefixes", () => {
    const params = expectParams(records());
    expect(params.get("typeNames")).toBe("csw:Record");
    expect(params.get("NAMESPACE")).toBe(KVP_NAMESPACE);
    expect(params.get("resultType")).toBe("results");
    expect(params.get("outputSchema")).toBe(
      "http://www.opengis.net/cat/csw/2.0.2",
    );
    expect(params.has("elementSetName")).toBe(false);
    expect(params.has("maxRecords")).toBe(false);
    expect(params.has("startPosition")).toBe(false);
    expect(params.has("Constraint")).toBe(false);
  });

  it("derives the outputSchema from the record profile", () => {
    const params = expectParams(
      records({ typeNames: "gmd:MD_Metadata" }),
    );
    expect(params.get("outputSchema")).toBe(
      "http://www.isotc211.org/2005/gmd",
    );
  });

  it("drops the element set when only counting hits", () => {
    const params = expectParams(
      records({ resultType: "hits", elementSetName: "summary", maxRecords: 10 }),
    );
    expect(params.get("resultType")).toBe("hits");
    expect(params.has("elementSetName")).toBe(false);
    expect(params.get("maxRecords")).toBe("10");
  });

  it("carries a FES filter constraint with its version", () => {
    const params = expectParams(
      records({
        constraintLanguage: "FILTER",
        constraint: {
          language: "FILTER",
          filter: {
            op: "PropertyIsLike",
            propertyName: "AnyText",
            literal: "Verkehr & Netze",
          },
        },
      }),
    );
    expect(params.get("constraintLanguage")).toBe("FILTER");
    expect(params.get("CONSTRAINT_LANGUAGE_VERSION")).toBe("1.1.0");
    const constraint = params.get("Constraint");
    expect(constraint).toContain('xmlns:ogc="http://www.opengis.net/ogc"');
    // the decoder hands back exactly what was typed in
    expect(
      params.get("Constraint")?.includes("Verkehr &amp; Netze"),
    ).toBe(true);
  });

  it("percent-encodes a keyword so it cannot smuggle parameters", () => {
    const query = records({
      constraintLanguage: "FILTER",
      constraint: {
        language: "FILTER",
        filter: {
          op: "PropertyIsEqualTo",
          propertyName: "Title",
          literal: "a&SERVICE=Evil&REQUEST=Foo",
        },
      },
    });
    const params = expectParams(query);
    const encoded = params.toString();
    expect(encoded).not.toContain("SERVICE=Evil");
    expect(encoded.match(/SERVICE=/g)).toHaveLength(1);
    expect(params.get("Constraint")).toContain("a&amp;SERVICE=Evil");
    // a URL parsed back keeps exactly one SERVICE parameter
    const url = new URL(
      `https://example.org/csw?${encoded}`,
    );
    expect(url.searchParams.getAll("SERVICE")).toEqual(["CSW"]);
    expect(url.searchParams.getAll("REQUEST")).toEqual(["GetRecords"]);
  });

  it("joins the identifiers of GetRecordById with commas", () => {
    const params = expectParams({
      operation: "GetRecordById",
      method: "GET",
      version: "2.0.2",
      ids: [" uuid-1 ", "uuid-2", "   "],
    });
    expect(params.get("id")).toBe("uuid-1,uuid-2");
    expect(params.get("outputSchema")).toBe(
      "http://www.isotc211.org/2005/gmd",
    );
    expect(params.get("elementSetName")).toBe("full");
  });

  it("names the parameter and property of GetDomain", () => {
    const params = expectParams({
      operation: "GetDomain",
      method: "GET",
      version: "2.0.2",
      domain: { parameterName: "GetRecords.typeNames", propertyName: "Theme" },
    });
    expect(params.get("ParameterName")).toBe("GetRecords.typeNames");
    expect(params.get("PropertyName")).toBe("Theme");
  });

  it("defaults outputFormat and schemaLanguage of DescribeRecord", () => {
    const params = expectParams({
      operation: "DescribeRecord",
      method: "GET",
      version: "2.0.2",
      typeNames: "csw:Record",
    });
    expect(params.get("TypeName")).toBe("csw:Record");
    expect(params.get("OutputFormat")).toBe("application/xml");
    expect(params.get("SchemaLanguage")).toBe(
      "http://www.w3.org/2001/XMLSchema",
    );
  });

  it("refuses an invalid query as an error list", () => {
    const result = buildKvpParams(
      records({ version: "3.0.0" }),
      caps({ GetRecords: {} }),
    );
    expect(result.ok).toBe(false);
    if (result.ok) return;
    expect(result.errors.map((e) => [e.field, e.code])).toContainEqual([
      "version",
      "invalid",
    ]);
  });

  it("refuses more records than the catalogue pages", () => {
    const result = buildKvpParams(
      records({ maxRecords: 5000 }),
      caps({ GetRecords: {} }, 1000),
    );
    expect(result.ok).toBe(false);
    if (result.ok) return;
    expect(result.errors.map((e) => [e.field, e.code])).toContainEqual([
      "maxRecords",
      "tooMany",
    ]);
  });
});

describe("buildKvpUrl", () => {
  it("keeps the parameters of the endpoint and adds its own", () => {
    const result = buildKvpUrl(
      "https://example.org/csw?lang=de&SERVICE=Other",
      { operation: "GetCapabilities", method: "GET", version: "2.0.2" },
      null,
    );
    expect(result.ok).toBe(true);
    if (!result.ok) return;
    const url = new URL(result.value);
    expect(url.searchParams.get("lang")).toBe("de");
    // the request overwrites its own names
    expect(url.searchParams.get("SERVICE")).toBe("CSW");
    expect(url.searchParams.get("REQUEST")).toBe("GetCapabilities");
  });

  it("reports a relative endpoint as invalid", () => {
    const result = buildKvpUrl(
      "csw.py",
      { operation: "GetCapabilities", method: "GET", version: "2.0.2" },
      null,
    );
    expect(result.ok).toBe(false);
    if (result.ok) return;
    expect(result.errors[0]).toMatchObject({
      field: "operation",
      code: "invalid",
    });
  });
});
