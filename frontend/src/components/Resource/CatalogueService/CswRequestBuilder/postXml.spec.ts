import type { CswCapabilities } from "./parseCapabilities";
import type { CswQuery } from "./types";

import { describe, expect, it } from "vitest";

import getRecordsPost from "../../../../../../backend/tests/django/test_data/csw/get_records_post.xml?raw";
import { CSW_SCHEMA_LOCATION, NAMESPACES } from "./constants";
import { buildPostXml } from "./postXml";

const cswTypes = (
  operations: Record<
    string,
    { methods?: ("GET" | "POST")[]; parameters?: Record<string, string[]> }
  >,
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
});

const expectXml = (
  query: CswQuery,
  capabilities: CswCapabilities | null = null,
): string => {
  const result = buildPostXml(query, capabilities);
  if (!result.ok) {
    throw new Error(
      `unexpected build errors: ${JSON.stringify(result.errors)}`,
    );
  }
  return result.value;
};

const parse = (xml: string): Document => {
  const doc = new DOMParser().parseFromString(xml, "text/xml");
  expect(doc.getElementsByTagName("parsererror")).toHaveLength(0);
  return doc;
};

/** structural shape of a node: tags, sorted attributes, trimmed text */
const shape = (node: Node): unknown => {
  if (node.nodeType === Node.TEXT_NODE) {
    const text = (node.textContent ?? "").trim();
    return text === "" ? null : { text };
  }
  if (node.nodeType !== Node.ELEMENT_NODE) {
    return null;
  }
  const element = node as Element;
  return {
    tag: element.tagName,
    attrs: Array.from(element.attributes)
      .map((a) => `${a.name}=${a.value}`)
      .sort(),
    children: Array.from(element.childNodes)
      .map(shape)
      .filter((child) => child !== null),
  };
};

/** compare two documents ignoring indentation, attribute order and comments */
const expectEquivalent = (actual: string, expected: string): void => {
  const actualRoot = shape(parse(actual).documentElement);
  const expectedRoot = shape(parse(expected).documentElement);
  expect(actualRoot).toEqual(expectedRoot);
};

describe("buildPostXml", () => {
  it("reproduces the backend fixture of a filtered GetRecords", () => {
    const xml = expectXml({
      operation: "GetRecords",
      method: "POST",
      version: "2.0.2",
      typeNames: "gmd:MD_Metadata",
      elementSetName: "full",
      maxRecords: 25,
      startPosition: 1,
      constraintLanguage: "FILTER",
      constraint: {
        language: "FILTER",
        filter: {
          op: "PropertyIsEqualTo",
          propertyName: "type",
          literal: "dataset",
        },
      },
    });
    expect(xml.startsWith('<?xml version="1.0" encoding="UTF-8"?>')).toBe(
      true,
    );
    expectEquivalent(xml, getRecordsPost);
  });

  it("binds exactly the prefixes the request uses", () => {
    const root = parse(
      expectXml({
        operation: "GetRecords",
        method: "POST",
        version: "2.0.2",
        typeNames: "gmd:MD_Metadata",
        constraintLanguage: "FILTER",
        constraint: {
          language: "FILTER",
          filter: { op: "PropertyIsEqualTo", propertyName: "type", literal: "dataset" },
        },
      }),
    ).documentElement;
    expect(root.getAttribute("xmlns:csw")).toBe(NAMESPACES.csw);
    expect(root.getAttribute("xmlns:gmd")).toBe(NAMESPACES.gmd);
    expect(root.getAttribute("xmlns:ogc")).toBe(NAMESPACES.ogc);
    expect(root.getAttribute("xmlns:xsi")).toBe(NAMESPACES.xsi);
    // no BBOX in the filter, so gml stays unbound
    expect(root.hasAttribute("xmlns:gml")).toBe(false);
    expect(root.getAttribute("xsi:schemaLocation")).toBe(
      CSW_SCHEMA_LOCATION,
    );
  });

  it("binds gml only when a BBOX needs it", () => {
    const root = parse(
      expectXml({
        operation: "GetRecords",
        method: "POST",
        version: "2.0.2",
        constraintLanguage: "FILTER",
        constraint: {
          language: "FILTER",
          filter: { op: "BBOX", envelope: ["8.5", "49", "8.7", "49.2"] },
        },
      }),
    ).documentElement;
    expect(root.getAttribute("xmlns:gml")).toBe(NAMESPACES.gml);
    const envelope = root.querySelector("Envelope");
    expect(envelope?.namespaceURI).toBe(NAMESPACES.gml);
    expect(envelope?.querySelector("lowerCorner")?.textContent).toBe(
      "8.5 49",
    );
  });

  it("keeps the element set an element of the query, not an attribute", () => {
    const root = parse(
      expectXml({
        operation: "GetRecords",
        method: "POST",
        version: "2.0.2",
      }),
    ).documentElement;
    expect(root.hasAttribute("elementSetName")).toBe(false);
    const elementSet = root.querySelector("ElementSetName");
    expect(elementSet?.namespaceURI).toBe(NAMESPACES.csw);
    expect(elementSet?.textContent).toBe("summary");
  });

  it("omits the element set when counting hits", () => {
    const root = parse(
      expectXml({
        operation: "GetRecords",
        method: "POST",
        version: "2.0.2",
        typeNames: "gmd:MD_Metadata",
        resultType: "hits",
        elementSetName: "full",
        maxRecords: 10,
      }),
    ).documentElement;
    expect(root.getAttribute("resultType")).toBe("hits");
    expect(root.querySelector("ElementSetName")).toBeNull();
    expect(root.getAttribute("outputSchema")).toBe(NAMESPACES.gmd);
  });

  it("wraps the filter in a constraint of version 1.1.0", () => {
    const root = parse(
      expectXml({
        operation: "GetRecords",
        method: "POST",
        version: "2.0.2",
        constraintLanguage: "FILTER",
        constraint: {
          language: "FILTER",
          filter: { op: "PropertyIsNull", propertyName: "subject" },
        },
      }),
    ).documentElement;
    const constraint = root.querySelector("Constraint");
    expect(constraint?.namespaceURI).toBe(NAMESPACES.csw);
    expect(constraint?.getAttribute("version")).toBe("1.1.0");
    // the filter is bound by the document, not redeclared on its root
    const filter = constraint?.querySelector("Filter");
    expect(filter?.getAttribute("xmlns:ogc")).toBeNull();
  });

  it("sends CQL_TEXT only when the catalogue advertises it", () => {
    const query: CswQuery = {
      operation: "GetRecords",
      method: "POST",
      version: "2.0.2",
      constraintLanguage: "CQL_TEXT",
      constraint: { language: "CQL_TEXT", text: "type = 'dataset'" },
    };
    expect(buildPostXml(query, null).ok).toBe(false);
    const root = parse(
      expectXml(
        query,
        cswTypes({
          GetRecords: { parameters: { CONSTRAINTLANGUAGE: ["FILTER", "CQL_TEXT"] } },
        }),
      ),
    ).documentElement;
    const cql = root.querySelector("CqlText");
    expect(cql?.namespaceURI).toBe(NAMESPACES.csw);
    expect(cql?.textContent).toBe("type = 'dataset'");
  });

  it("escapes identifiers and texts on serialization", () => {
    const root = parse(
      expectXml({
        operation: "GetRecordById",
        method: "POST",
        version: "2.0.2",
        ids: ['a&b<c>"d"'],
      }),
    ).documentElement;
    const id = root.querySelector("Id");
    expect(id?.textContent).toBe('a&b<c>"d"');
    // the raw markup never appears between the tags
    expect(
      expectXml({
        operation: "GetRecordById",
        method: "POST",
        version: "2.0.2",
        ids: ["a<b"],
      }),
    ).toContain("<csw:Id>a&lt;b</csw:Id>");
  });

  it("repeats one Id element per identifier", () => {
    const root = parse(
      expectXml({
        operation: "GetRecordById",
        method: "POST",
        version: "2.0.2",
        ids: ["id-1", " id-2 ", ""],
      }),
    ).documentElement;
    expect(
      Array.from(root.querySelectorAll("Id")).map((n) => n.textContent),
    ).toEqual(["id-1", "id-2"]);
    expect(root.querySelector("ElementSetName")?.textContent).toBe("full");
  });

  it("names the parameter and property of GetDomain", () => {
    const root = parse(
      expectXml({
        operation: "GetDomain",
        method: "POST",
        version: "2.0.2",
        domain: { parameterName: "GetRecords.typeNames", propertyName: "Theme" },
      }),
    ).documentElement;
    expect(root.tagName).toBe("csw:GetDomain");
    expect(root.querySelector("ParameterName")?.textContent).toBe(
      "GetRecords.typeNames",
    );
    expect(root.querySelector("PropertyName")?.textContent).toBe("Theme");
  });

  it("describes records with defaults and a self closing document", () => {
    const xml = expectXml({
      operation: "DescribeRecord",
      method: "POST",
      version: "2.0.2",
      typeNames: "csw:Record",
    });
    const root = parse(xml).documentElement;
    expect(root.tagName).toBe("csw:DescribeRecord");
    expect(root.getAttribute("outputFormat")).toBe("application/xml");
    expect(root.getAttribute("schemaLanguage")).toBe(
      "http://www.w3.org/2001/XMLSchema",
    );
    expect(root.getAttribute("typeName")).toBe("csw:Record");
    expect(root.childNodes).toHaveLength(0);
  });

  it("closes GetCapabilities without children or identity attributes", () => {
    const xml = expectXml({
      operation: "GetCapabilities",
      method: "POST",
      version: "2.0.2",
    });
    expect(xml).toContain("<csw:GetCapabilities");
    expect(xml.trimEnd().endsWith("/>")).toBe(true);
    expect(xml).not.toContain("service=");
  });

  it("refuses an invalid query as an error list", () => {
    const result = buildPostXml(
      {
        operation: "GetRecordById",
        method: "POST",
        version: "2.0.2",
        ids: [],
      },
      null,
    );
    expect(result.ok).toBe(false);
    if (result.ok) return;
    expect(result.errors.map((e) => [e.field, e.code])).toContainEqual([
      "ids",
      "required",
    ]);
  });
});
