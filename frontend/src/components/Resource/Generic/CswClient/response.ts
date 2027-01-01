/**
 * The response model of the CSW client's inspection layer (#1540).
 *
 * One transport answer — the original text as received, its HTTP facts and its
 * headers — is parsed in a single pass into a discriminated model which the
 * viewer renders. The vocabulary follows the states table of
 * `docs/csw-client.md`: not XML is `not-xml` (the backend `format`), a parsed
 * but wrong document is `schema`, paging attributes that disagree with the
 * records they describe are `malformed`, an `ows:ExceptionReport` or
 * `ServiceExceptionReport` is `exception` even when the transport answered
 * 200, and a `hits` answer is read by its count path alone: a server spells it
 * with `numberOfRecordsMatched` and no children while its sibling attributes
 * still speak of a page (`hits.xml` names 10 returned and position 11), so
 * the page path must never be asked to relax into believing it and the count
 * path never compares anything with the children that are not there.
 *
 * Parsing is browser-only `DOMParser` (bounded, `parsererror` checked), the
 * lookup helpers of `ows-lib/XMLParser` match by localName so the prefix
 * spellings of a catalogue never matter, and every displayed value is plain
 * text read through `textContent` — a record document can never inject
 * executable markup into the viewer. Nothing here sends a request, stores a
 * response or touches the registry.
 */

/** Records per page; the same bound `catalogue_preview` answers with. */
export const PAGE_SIZE = 25;

const NS_CSW = "http://www.opengis.net/cat/csw/2.0.2";
const NS_GMD = "http://www.isotc211.org/2005/gmd"; // NOSONAR normative ISO 19139 gmd namespace identifier, only parsed by DOMParser - not a network endpoint

/** What the transport observed about one request, as far as it observed it. */
export interface CswTransport {
  status: number;
  statusText?: string;
  durationMs: number;
  sizeBytes: number;
  contentType?: string;
  retrievedAt: string;
}

export interface CswHeader {
  name: string;
  value: string;
}

/**
 * One answered request: the original text is kept untouched, because the
 * download offers these bytes and the raw tab shows them — the parse never
 * rewrites them.
 */
export interface CswResponse {
  text: string;
  transport: CswTransport;
  headers: CswHeader[];
  /** the 1-based position this answer was asked for (`startPosition`) */
  requestStart?: number;
}

export interface CswExceptionReport {
  reportType: "ExceptionReport" | "ServiceExceptionReport";
  exceptionCode?: string;
  locator?: string;
  message?: string;
  statusCode?: string;
}

export type CswRecordProfile = "iso19139" | "csw" | "unrecognized";

/** The navigation summary of one record document of an answer. */
export interface CswRecordSummary {
  /** the document identifier: `fileIdentifier` of an ISO document, `dc:identifier` of a core record */
  documentId?: string;
  title?: string;
  type?: string;
  profile: CswRecordProfile;
}

export interface CswPaging {
  matched: number;
  returned: number;
  /** the server's own next position; `null` when the answer names none */
  nextRecord: number | null;
  requestStart: number;
}

export type CswResponseModel =
  | {
      kind: "records";
      /** the answer's own paging numbers — only a `GetRecordsResponse` names any */
      responseElement: "GetRecordsResponse";
      records: CswRecordSummary[];
      paging: CswPaging;
    }
  | {
      kind: "records";
      /** a `GetRecordByIdResponse` carries no paging attributes, so the model
       *  invents none: how many documents arrived is the viewer's own view */
      responseElement: "GetRecordByIdResponse";
      records: CswRecordSummary[];
    }
  | { kind: "counted"; matched: number }
  | { kind: "empty"; matched: number }
  | { kind: "exception"; exception: CswExceptionReport }
  | { kind: "not-xml"; empty: boolean }
  | { kind: "malformed"; reason: string; truncated: boolean }
  | { kind: "schema"; rootName: string }
  | { kind: "limit"; children: number };

const textOf = (element: Element | undefined): string | undefined => {
  const text = element?.textContent?.trim();
  return text || undefined;
};

/**
 * First descendant by localName, whatever prefix or namespace it spells
 * itself with — the tolerance the capabilities parsers of `ows-lib` use for
 * the same reason.
 */
const descendant = (
  parent: Element | undefined,
  localName: string,
): Element | undefined =>
  parent?.getElementsByTagNameNS("*", localName)[0] ?? undefined;

const integerAttribute = (
  element: Element,
  name: string,
): number | undefined => {
  const raw = element.getAttribute(name);
  if (raw === null) return undefined;
  const value = Number(raw);
  return Number.isInteger(value) && value >= 0 ? value : Number.NaN;
};

const summaryOfRecord = (element: Element): CswRecordSummary => {
  if (element.localName === "MD_Metadata" && element.namespaceURI === NS_GMD) {
    // the paths the registry's ISO mapper reads (registry/mappers/configs):
    // fileIdentifier and the citation title under either identification kind
    const documentId =
      textOf(
        descendant(descendant(element, "fileIdentifier"), "CharacterString"),
      ) ?? textOf(descendant(element, "fileIdentifier"));
    const identification = descendant(element, "identificationInfo");
    const title =
      textOf(
        descendant(descendant(identification, "title"), "CharacterString"),
      ) ?? textOf(descendant(identification, "title"));
    const scope = descendant(
      descendant(element, "hierarchyLevel"),
      "MD_ScopeCode",
    );
    // like the backend's _detect_hierarchy_level: codeListValue first, then
    // the element text, and the answer is a lowercased vocabulary value
    const scopeValue =
      scope?.getAttribute("codeListValue")?.trim() || textOf(scope);
    const type = scopeValue ? scopeValue.toLowerCase() : undefined;
    return { documentId, title, type, profile: "iso19139" };
  }
  if (element.localName === "Record" && element.namespaceURI === NS_CSW) {
    return {
      documentId: textOf(descendant(element, "identifier")),
      title: textOf(descendant(element, "title")),
      type: textOf(descendant(element, "type")),
      profile: "csw",
    };
  }
  return { profile: "unrecognized" };
};

const parseExceptionReport = (
  root: Element,
): CswResponseModel & { kind: "exception" } => {
  if (root.localName === "ServiceExceptionReport") {
    const service = root.getElementsByTagNameNS("*", "ServiceException")[0];
    return {
      kind: "exception",
      exception: {
        reportType: "ServiceExceptionReport",
        exceptionCode: service?.getAttribute("code")?.trim() || undefined,
        locator: service?.getAttribute("locator")?.trim() || undefined,
        message: textOf(service),
        statusCode: root.getAttribute("statusCode")?.trim() || undefined,
      },
    };
  }
  const exception = root.getElementsByTagNameNS("*", "Exception")[0];
  const messages = Array.from(
    root.getElementsByTagNameNS("*", "ExceptionText"),
  ).map(textOf);
  const message = messages.filter((part): part is string => !!part).join(" — ");
  return {
    kind: "exception",
    exception: {
      reportType: "ExceptionReport",
      exceptionCode:
        exception?.getAttribute("exceptionCode")?.trim() || undefined,
      locator: exception?.getAttribute("locator")?.trim() || undefined,
      message: message || undefined,
    },
  };
};

const malformed = (reason: string, truncated = false): CswResponseModel => ({
  kind: "malformed",
  reason,
  truncated,
});

const parseSearchResults = (
  search: Element,
  root: Element,
  requestStart: number,
): CswResponseModel => {
  const matched = integerAttribute(search, "numberOfRecordsMatched");
  const returned = integerAttribute(search, "numberOfRecordsReturned");
  const nextRecord = integerAttribute(search, "nextRecord");
  if (matched === undefined || Number.isNaN(matched)) {
    return malformed(
      "numberOfRecordsMatched is absent or not a non-negative integer",
    );
  }
  const children = Array.from(search.children);
  if (children.length === 0) {
    // the count path: a hits answer is believed by its count attribute alone.
    // A server spells it with sibling attributes which speak of a page it never
    // carries — hits.xml names 10 returned and position 11 — so neither is
    // compared with the absent children here (docs/csw-client.md, and
    // HarvestingJob.probe_max_step_size reads the same answer the same way)
    return matched === 0
      ? { kind: "empty", matched: 0 }
      : { kind: "counted", matched };
  }
  if (
    returned === undefined ||
    Number.isNaN(returned) ||
    Number.isNaN(nextRecord)
  ) {
    return malformed(
      "the paging attributes are absent or not non-negative integers",
    );
  }
  if (children.length > PAGE_SIZE) {
    return { kind: "limit", children: children.length };
  }
  if (returned !== children.length) {
    return malformed(
      "numberOfRecordsReturned disagrees with the records the answer carries",
    );
  }
  if (matched < returned) {
    return malformed("fewer records are matched than returned");
  }
  const next = nextRecord ?? null;
  if (next !== null && next !== 0 && next <= requestStart) {
    return malformed("the next position does not lie behind this page");
  }
  const records = children.map(summaryOfRecord);
  if (records.every((record) => record.profile === "unrecognized")) {
    return { kind: "schema", rootName: root.localName };
  }
  return {
    kind: "records",
    responseElement: "GetRecordsResponse",
    records,
    paging: {
      matched,
      returned,
      nextRecord: next,
      requestStart,
    },
  };
};

/** The record documents of a `GetRecordByIdResponse`, answered in place. */
const parseRecordByIdResponse = (root: Element): CswResponseModel => {
  const children = Array.from(root.children);
  if (children.length === 0) {
    return { kind: "empty", matched: 0 };
  }
  const records = children.map(summaryOfRecord);
  if (records.every((record) => record.profile === "unrecognized")) {
    return { kind: "schema", rootName: root.localName };
  }
  return {
    kind: "records",
    responseElement: "GetRecordByIdResponse",
    records,
  };
};

/**
 * Parse one answered request into the viewer's model — the response's single
 * parsing pass. The text is never rewritten; callers which display or
 * download the answer keep using the original.
 */
export const parseCswResponse = (
  text: string,
  requestStart = 1,
): CswResponseModel => {
  const trimmed = text.trim();
  if (trimmed === "") {
    return { kind: "not-xml", empty: true };
  }
  if (!trimmed.startsWith("<")) {
    return { kind: "not-xml", empty: false };
  }
  let document: Document;
  try {
    document = new DOMParser().parseFromString(trimmed, "application/xml");
  } catch {
    return malformed("the document could not be parsed", true);
  }
  const error = document.getElementsByTagName("parsererror")[0];
  if (error) {
    const reason = error.textContent?.trim().slice(0, 300) || "invalid XML";
    const truncated = /premature end|unclosed|no element found|syntax/i.test(
      reason,
    );
    return malformed(reason, truncated);
  }
  const root = document.documentElement;
  if (!root) {
    return { kind: "not-xml", empty: false };
  }
  if (root.localName === "html") {
    // a gateway or login page is an answer in another format, not a broken
    // XML document — it stays inspectable as not-xml
    return { kind: "not-xml", empty: false };
  }
  if (
    root.localName === "ExceptionReport" ||
    root.localName === "ServiceExceptionReport"
  ) {
    return parseExceptionReport(root);
  }
  if (root.localName === "GetRecordsResponse") {
    const search = Array.from(root.children).find(
      (child) => child.localName === "SearchResults",
    );
    if (!search) {
      return malformed("the response carries no SearchResults element");
    }
    return parseSearchResults(search, root, requestStart);
  }
  if (root.localName === "GetRecordByIdResponse") {
    return parseRecordByIdResponse(root);
  }
  return { kind: "schema", rootName: root.localName };
};

/** The server's own next position, or `null` when this answer ends the page stack. */
export const nextPositionOf = (model: CswResponseModel): number | null => {
  if (
    model.kind !== "records" ||
    model.responseElement !== "GetRecordsResponse"
  ) {
    return null;
  }
  const next = model.paging.nextRecord;
  return next !== null && next > 0 ? next : null;
};
