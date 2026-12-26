import { describe, expect, it } from "vitest";

import pycswCapabilities from "../../../../../../backend/tests/django/test_data/capabilities/csw/2.0.2.xml?raw";
import {
  advertisedQueryables,
  advertisedValues,
  isAdvertised,
  isQueryable,
  parseCapabilities,
} from "./parseCapabilities";

const pycsw = parseCapabilities(pycswCapabilities);

describe("parseCapabilities", () => {
  it("returns null when there is no capabilities document", () => {
    expect(parseCapabilities(undefined)).toBeNull();
    expect(parseCapabilities(null)).toBeNull();
    expect(parseCapabilities("   ")).toBeNull();
    expect(parseCapabilities("<html><body>nope</body></html>")).toBeNull();
    expect(parseCapabilities("<this is not xml")).toBeNull();
  });

  describe("the pycsw reference document", () => {
    it("reads the advertised versions and page size", () => {
      expect(pycsw).not.toBeNull();
      if (!pycsw) return;
      expect(pycsw.versions).toEqual(new Set(["2.0.2", "3.0.0"]));
      expect(pycsw.maxRecordDefault).toBe(1000);
    });

    it("reads operations with their bindings", () => {
      if (!pycsw) return;
      expect([...pycsw.operations.keys()]).toEqual([
        "GetCapabilities",
        "DescribeRecord",
        "GetDomain",
        "GetRecords",
        "GetRecordById",
        "GetRepositoryItem",
      ]);
      expect(pycsw.operations.get("GetRecords")?.methods).toEqual(
        new Set(["GET", "POST"]),
      );
      expect(isAdvertised(pycsw, "GetRecords", "POST")).toBe(true);
      expect(isAdvertised(pycsw, "GetTransaction", "GET")).toBe(false);
    });

    it("reads the request parameters of each operation", () => {
      if (!pycsw) return;
      expect(
        [...(advertisedValues(pycsw, "GetRecords", "CONSTRAINTLANGUAGE") ?? [])],
      ).toEqual(expect.arrayContaining(["CQL_TEXT", "FILTER"]));
      expect(
        [...(advertisedValues(pycsw, "GetDomain", "ParameterName") ?? [])],
      ).toContain("GetRecords.typeNames");
      // a parameter of another operation is not visible here
      expect(
        advertisedValues(pycsw, "GetRecords", "ParameterName"),
      ).toBeUndefined();
      expect(advertisedValues(pycsw, "GetRecords", "Nope")).toBeUndefined();
    });

    it("splits the comma separated queryables of each section", () => {
      if (!pycsw) return;
      expect(pycsw.isoQueryables.has("apiso:Abstract")).toBe(true);
      expect(pycsw.dcQueryables.has("csw:AnyText")).toBe(true);
      expect(pycsw.dcQueryables.has("dc:creator")).toBe(true);
      expect(pycsw.additionalQueryables.has("apiso:AccessConstraints")).toBe(
        true,
      );
      expect(isQueryable(pycsw, "apiso:Abstract")).toBe(true);
      // an unadvertised property may not be assumed queryable
      expect(isQueryable(pycsw, "apiso:Nope")).toBe(false);
      expect(advertisedQueryables(pycsw)).toEqual(
        expect.arrayContaining(["apiso:Abstract", "csw:AnyText"]),
      );
    });

    it("treats geometry operands as no CRS advertisement", () => {
      if (!pycsw) return;
      expect(pycsw.spatialOperators.has("BBOX")).toBe(true);
      expect(pycsw.spatialOperators.has("Beyond")).toBe(true);
      // the fixture answers gml:Point as element text: those are geometry
      // operands, not CRSs, and must not appear as BBOX coordinate systems
      expect([...pycsw.bboxCrs]).toEqual([]);
    });

    it("reads the XPathQueryables permission", () => {
      if (!pycsw) return;
      expect(pycsw.xpathQueryablesAllowed).toBe(true);
    });
  });

  describe("a document advertising a CRS for BBOX", () => {
    const caps = parseCapabilities(`
      <csw:Capabilities xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
          xmlns:ows="http://www.opengis.net/ows"
          xmlns:ogc="http://www.opengis.net/ogc">
        <ows:OperationsMetadata>
          <ows:Operation name="GetRecords">
            <ows:DCP><ows:HTTP><ows:Get/></ows:HTTP></ows:DCP>
          </ows:Operation>
          <ows:Parameter name="version"><ows:Value>2.0.2</ows:Value></ows:Parameter>
        </ows:OperationsMetadata>
        <ogc:Filter_Capabilities>
          <ogc:Spatial_Capabilities>
            <ogc:GeometryOperands>
              <ogc:GeometryOperand name="CRS:84"/>
              <ogc:GeometryOperand name="EPSG:4326"/>
            </ogc:GeometryOperands>
            <ogc:SpatialOperators>
              <ogc:SpatialOperator name="BBOX"/>
            </ogc:SpatialOperators>
          </ogc:Spatial_Capabilities>
        </ogc:Filter_Capabilities>
      </csw:Capabilities>`);

    it("collects the name attributes as BBOX coordinate systems", () => {
      expect(caps).not.toBeNull();
      if (!caps) return;
      expect(caps.bboxCrs).toEqual(new Set(["CRS:84", "EPSG:4326"]));
      expect(caps.versions).toEqual(new Set(["2.0.2"]));
      // GetRecords is advertised on GET only
      expect(isAdvertised(caps, "GetRecords", "GET")).toBe(true);
      expect(isAdvertised(caps, "GetRecords", "POST")).toBe(false);
    });
  });

  describe("without any advertisement", () => {
    const caps = parseCapabilities(
      `<csw:Capabilities xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"/>`,
    );

    it("answers unknown, never support", () => {
      expect(caps).not.toBeNull();
      if (!caps) return;
      expect(isQueryable(caps, "apiso:Abstract")).toBe(false);
      expect(advertisedQueryables(caps)).toEqual([]);
      expect(advertisedValues(caps, "GetRecords", "typeNames")).toBeUndefined();
      expect(isAdvertised(caps, "GetRecords", "GET")).toBe(false);
      expect(caps.maxRecordDefault).toBeUndefined();
      // a document which is not even well formed XML — here the prefix is
      // never declared — stays the distinguishable "no capabilities" result
      expect(parseCapabilities("<csw:Capabilities/>")).toBeNull();
    });

    it("treats a missing capabilities as unknown but permitted", () => {
      expect(isAdvertised(null, "GetRecords", "GET")).toBe(true);
      expect(isQueryable(null, "apiso:Abstract")).toBe(false);
      expect(advertisedQueryables(null)).toEqual([]);
    });
  });
});
