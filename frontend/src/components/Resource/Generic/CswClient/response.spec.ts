import { describe, expect, it } from "vitest";

import exceptionXml from "./exception.xml?raw";
import getRecordByIdXml from "./get_record_by_id.xml?raw";
import getRecordsCoreXml from "./get_records_core.xml?raw";
import getRecordsIsoXml from "./get_records_iso.xml?raw";
import hitsXml from "./hits.xml?raw";
import maliciousXml from "./malicious.xml?raw";
import { nextPositionOf, parseCswResponse } from "./response";
import serviceExceptionXml from "./service_exception.xml?raw";
import unknownSchemaXml from "./unknown_schema.xml?raw";

const parse = (
  text: string,
  requestStart = 1,
): ReturnType<typeof parseCswResponse> => parseCswResponse(text, requestStart);

describe("parseCswResponse", () => {
  it("parses an ISO 19139 GetRecords answer with its own paging numbers", () => {
    const model = parse(getRecordsIsoXml);
    expect(model.kind).toBe("records");
    if (model.kind !== "records") return;
    expect(model.responseElement).toBe("GetRecordsResponse");
    if (model.responseElement !== "GetRecordsResponse") return;
    expect(model.paging).toEqual({
      matched: 3,
      returned: 2,
      nextRecord: 3,
      requestStart: 1,
    });
    expect(model.records).toHaveLength(2);
    expect(model.records[0]).toEqual({
      documentId: "urn:example:iso:dataset-1",
      title: "Altlandschaft Hessen",
      type: "dataset",
      profile: "iso19139",
    });
    expect(model.records[1]).toEqual({
      documentId: "urn:example:iso:service-2",
      title: "Dienst Gewaesserkarte",
      type: "service",
      profile: "iso19139",
    });
  });

  it("reads hierarchyLevel from the codeListValue attribute and falls back to its text", () => {
    const model = parse(getRecordByIdXml);
    if (model.kind !== "records") {
      expect(model.kind).toBe("records");
      return;
    }
    // the fixture's MD_ScopeCode has no codeListValue, so its text decides —
    // like the backend's _detect_hierarchy_level
    expect(model.records[0].type).toBe("non hierarchical dataset");
    expect(model.records[0].documentId).toBe("urn:example:iso:dataset-1");
  });

  it("parses a CSW core GetRecords answer", () => {
    const model = parse(getRecordsCoreXml);
    expect(model.kind).toBe("records");
    if (model.kind !== "records") return;
    expect(model.responseElement).toBe("GetRecordsResponse");
    if (model.responseElement !== "GetRecordsResponse") return;
    expect(model.paging.matched).toBe(2);
    expect(model.paging.nextRecord).toBe(0);
    expect(model.records[0]).toEqual({
      documentId: "urn:example:core:record-1",
      title: "Bodenrichtwerte 2024",
      type: "dataset",
      profile: "csw",
    });
    expect(model.records[1].type).toBe("catalog");
  });

  it("tells a hits answer apart from an empty result", () => {
    const hits = parse(hitsXml);
    expect(hits).toEqual({ kind: "counted", matched: 447773 });
    // the fixture is the real answer, not a sanitized one: its sibling
    // attributes name a page the answer never carries
    expect(hitsXml).toContain('numberOfRecordsMatched="447773"');
    expect(hitsXml).toContain('numberOfRecordsReturned="10"');
    expect(hitsXml).toContain('nextRecord="11"');

    const empty = parse(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2">
  <csw:SearchResults numberOfRecordsMatched="0" numberOfRecordsReturned="0"
                     nextRecord="0"/>
</csw:GetRecordsResponse>`);
    expect(empty).toEqual({ kind: "empty", matched: 0 });
  });

  it("believes a hits answer whose sibling attributes speak of a page", () => {
    // docs/csw-client.md documents this answer for a hits request, and
    // backend/tests/django/test_data/csw/hits.xml spells it: the count is
    // there, the records are not, and the sibling attributes still name a page.
    // The count path believes the count and compares nothing with the children
    // which are not there — not even the numbers the page path refuses
    const pageless = (attributes: string, requestStart?: number) =>
      parse(
        `<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2">
  <csw:SearchStatus timestamp="2022-01-27T13:13:54" />
  <csw:SearchResults ${attributes} />
</csw:GetRecordsResponse>`,
        requestStart,
      );
    expect(
      pageless(
        'numberOfRecordsMatched="447773" numberOfRecordsReturned="10" elementSet="summary" nextRecord="11"',
      ),
    ).toEqual({ kind: "counted", matched: 447773 });
    // a page would refuse these: returned contradicts the counted records, and
    // the next position does not lie behind position 11
    expect(
      pageless(
        'numberOfRecordsMatched="447773" numberOfRecordsReturned="0" nextRecord="1"',
        11,
      ),
    ).toEqual({ kind: "counted", matched: 447773 });
    // the count alone is enough — no returned, no nextRecord, never malformed
    expect(pageless('numberOfRecordsMatched="7"')).toEqual({
      kind: "counted",
      matched: 7,
    });
  });

  it("reads a GetRecordById document without inventing paging numbers", () => {
    const model = parse(getRecordByIdXml);
    expect(model.kind).toBe("records");
    if (model.kind !== "records") return;
    expect(model.responseElement).toBe("GetRecordByIdResponse");
    // the answer names no paging attributes, so the model names none either —
    // the viewer says no catalogue number for this answer
    expect(model).not.toHaveProperty("paging");
    expect(model.records).toHaveLength(1);
    expect(nextPositionOf(model)).toBeNull();
  });

  it("reports a GetRecordById answer without a document as empty", () => {
    const model = parse(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordByIdResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"/>`);
    expect(model).toEqual({ kind: "empty", matched: 0 });
  });

  it("recognizes an OGC ExceptionReport even on an HTTP 200", () => {
    const model = parse(exceptionXml, 1);
    expect(model).toEqual({
      kind: "exception",
      exception: {
        reportType: "ExceptionReport",
        exceptionCode: "OperationNotSupported",
        locator: "GetRecords",
        message: "Operation GetRecords is not supported by this catalogue.",
      },
    });
  });

  it("recognizes a ServiceExceptionReport and its statusCode", () => {
    const model = parse(serviceExceptionXml);
    expect(model.kind).toBe("exception");
    if (model.kind !== "exception") return;
    expect(model.exception.reportType).toBe("ServiceExceptionReport");
    expect(model.exception.exceptionCode).toBe("InvalidParameterValue");
    expect(model.exception.locator).toBe("maxRecords");
    expect(model.exception.statusCode).toBe("NoApplicableCode");
    expect(model.exception.message).toContain("maxRecords");
  });

  it("names an unexpected but well-formed document as its own schema state", () => {
    const model = parse(unknownSchemaXml);
    expect(model).toEqual({ kind: "schema", rootName: "WMS_Capabilities" });
  });

  it("names non-XML answers and an empty body", () => {
    expect(parse("<!DOCTYPE html><html><body>gateway</body></html>")).toEqual({
      kind: "not-xml",
      empty: false,
    });
    expect(parse("<html><body>login form</body></html>")).toEqual({
      kind: "not-xml",
      empty: false,
    });
    expect(parse("   ")).toEqual({ kind: "not-xml", empty: true });
    expect(parse("")).toEqual({ kind: "not-xml", empty: true });
  });

  it("names a truncated document as malformed and says so", () => {
    const model = parse(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
                        xmlns:dc="http://purl.org/dc/elements/1.1/">
  <csw:SearchResults numberOfRecordsMatched="2" numberOfRecordsReturned="2"
                     nextRecord="0">
    <csw:Record><dc:identifier>x</dc:identifier>`);
    expect(model.kind).toBe("malformed");
    if (model.kind !== "malformed") return;
    expect(model.truncated).toBe(true);
    expect(model.reason).toBeTruthy();
  });

  it("names contradictory paging numbers as malformed", () => {
    // nextRecord not behind the requested page (the ISO answer names 3)
    const backwards = parse(getRecordsIsoXml, 3);
    expect(backwards.kind).toBe("malformed");

    // a page whose returned names records it does not carry — the refusal of
    // the page path, which the count path of a childless answer never applies
    const phantom = parse(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
                        xmlns:dc="http://purl.org/dc/elements/1.1/">
  <csw:SearchResults numberOfRecordsMatched="5" numberOfRecordsReturned="2"
                     nextRecord="3">
    <csw:Record>
      <dc:identifier>a</dc:identifier>
    </csw:Record>
  </csw:SearchResults>
</csw:GetRecordsResponse>`);
    expect(phantom.kind).toBe("malformed");

    // matched smaller than the records carried
    const undershot = parse(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2">
  <csw:SearchResults numberOfRecordsMatched="1" numberOfRecordsReturned="2"
                     nextRecord="0">
    <csw:Record xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:identifier>a</dc:identifier>
    </csw:Record>
    <csw:Record xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:identifier>b</dc:identifier>
    </csw:Record>
  </csw:SearchResults>
</csw:GetRecordsResponse>`);
    expect(undershot.kind).toBe("malformed");

    // records do not match the announced count
    const mismatch = parse(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2">
  <csw:SearchResults numberOfRecordsMatched="4" numberOfRecordsReturned="3"
                     nextRecord="0">
    <csw:Record xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:identifier>a</dc:identifier>
    </csw:Record>
  </csw:SearchResults>
</csw:GetRecordsResponse>`);
    expect(mismatch.kind).toBe("malformed");
  });

  it("refuses a document carrying more records than one page holds", () => {
    const records = Array.from(
      { length: 26 },
      (_, i) =>
        `    <csw:Record xmlns:dc="http://purl.org/dc/elements/1.1/">
      <dc:identifier>record-${i}</dc:identifier>
    </csw:Record>`,
    ).join("\n");
    const model = parse(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2">
  <csw:SearchResults numberOfRecordsMatched="26" numberOfRecordsReturned="26"
                     nextRecord="0">
${records}
  </csw:SearchResults>
</csw:GetRecordsResponse>`);
    expect(model).toEqual({ kind: "limit", children: 26 });
  });

  it("keeps malicious record content as plain text", () => {
    const model = parse(maliciousXml);
    expect(model.kind).toBe("records");
    if (model.kind !== "records") return;
    // the parser sees the escaped text verbatim; it never executes or markup-
    // parses record content, and the viewer renders it as text
    expect(model.records[0].title).toBe(
      '<script>alert("record says hello")</script>',
    );
    expect(model.records[0].documentId).toContain("<img");
  });

  it("names missing paging attributes as malformed", () => {
    const model = parse(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2">
  <csw:SearchResults/>
</csw:GetRecordsResponse>`);
    expect(model.kind).toBe("malformed");

    // a page — unlike a count — has to name what it returned and where it ends
    const pageWithoutAttributes = parse(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
                        xmlns:dc="http://purl.org/dc/elements/1.1/">
  <csw:SearchResults numberOfRecordsMatched="1">
    <csw:Record>
      <dc:identifier>a</dc:identifier>
    </csw:Record>
  </csw:SearchResults>
</csw:GetRecordsResponse>`);
    expect(pageWithoutAttributes.kind).toBe("malformed");

    const pageWithJunk = parse(`<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecordsResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
                        xmlns:dc="http://purl.org/dc/elements/1.1/">
  <csw:SearchResults numberOfRecordsMatched="1" numberOfRecordsReturned="1"
                     nextRecord="eleven">
    <csw:Record>
      <dc:identifier>a</dc:identifier>
    </csw:Record>
  </csw:SearchResults>
</csw:GetRecordsResponse>`);
    expect(pageWithJunk.kind).toBe("malformed");
  });

  it("does not mistake a foreign namespace's SearchResults for the CSW one", () => {
    const model = parse(`<?xml version="1.0" encoding="UTF-8"?>
<GetRecordsResponse xmlns="urn:somewhere:else">
  <SearchResults numberOfRecordsMatched="9" numberOfRecordsReturned="1"
                 nextRecord="0">
    <Record/>
  </SearchResults>
</GetRecordsResponse>`);
    expect(model).toEqual({ kind: "schema", rootName: "GetRecordsResponse" });
  });
});

describe("nextPositionOf", () => {
  const recordsModel = (nextRecord: number | null) => ({
    kind: "records" as const,
    responseElement: "GetRecordsResponse" as const,
    records: [],
    paging: { matched: 10, returned: 2, nextRecord, requestStart: 1 },
  });

  it("offers the server's own next position", () => {
    expect(nextPositionOf(recordsModel(3))).toBe(3);
  });

  it("offers nothing at the end of the results", () => {
    expect(nextPositionOf(recordsModel(0))).toBeNull();
    expect(nextPositionOf(recordsModel(null))).toBeNull();
  });
});
