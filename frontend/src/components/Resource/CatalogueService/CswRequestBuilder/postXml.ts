import type { CswCapabilities } from "./parseCapabilities";

import { CSW_SCHEMA_LOCATION, NAMESPACES } from "./constants";
import { buildOgcFilter, escapeXmlAttribute, escapeXmlText } from "./filter";
import {
  CSW_VERSION,
  ISO_OUTPUT_SCHEMA,
  type CswBuildResult,
  type CswFilter,
  type CswQuery,
} from "./types";
import { validateQuery } from "./validate";

/**
 * the POST XML binding of a typed query: the document of docs/csw-client.md,
 * whose `csw:ElementSetName` is an element of the query and not an attribute
 * of the operation, whose constraint carries `version="1.1.0"`, and on which
 * every prefix the request uses is bound. The structure mirrors the backend
 * `CSWBuilder`; a spec compares the document semantically against the
 * backend fixture `get_records_post.xml`.
 */

const XML_DECLARATION = '<?xml version="1.0" encoding="UTF-8"?>';

const attr = (name: string, value: string | number): string =>
  ` ${name}="${escapeXmlAttribute(String(value))}"`;

const usesGmlFilter = (filter: CswFilter): boolean => {
  switch (filter.op) {
    case "And":
    case "Or":
      return filter.items.some(usesGmlFilter);
    case "Not":
      return usesGmlFilter(filter.item);
    case "BBOX":
      return true;
    default:
      return false;
  }
};

/** the prefixes the document binds: only those its content actually uses */
const boundPrefixes = (query: CswQuery): string[] => {
  const prefixes = ["csw"];
  const outputSchema =
    query.outputSchema ??
    (query.typeNames === "gmd:MD_Metadata" ? NAMESPACES.gmd : undefined);
  if (query.typeNames === "gmd:MD_Metadata" || outputSchema === NAMESPACES.gmd) {
    prefixes.push("gmd");
  }
  if (query.constraint?.language === "FILTER") {
    prefixes.push("ogc");
    if (usesGmlFilter(query.constraint.filter)) prefixes.push("gml");
  }
  prefixes.push("xsi");
  return prefixes;
};

const requestDocument = (
  operation: string,
  query: CswQuery,
  attributes: string,
  children: readonly string[],
): string => {
  const declarations = boundPrefixes(query)
    .map((prefix) => `    xmlns:${prefix}="${NAMESPACES[prefix as keyof typeof NAMESPACES]}"`)
    .concat(`    xsi:schemaLocation="${CSW_SCHEMA_LOCATION}"`)
    .join("\n");
  const head = `<csw:${operation}\n${declarations}\n    ${attributes.trimStart()}`;
  if (children.length === 0) return `${XML_DECLARATION}\n${head}/>`;
  const body = children.map((line) => `  ${line}`).join("\n");
  return `${XML_DECLARATION}\n${head}>\n${body}\n</csw:${operation}>`;
};

const getRecordsDocument = (query: CswQuery): string => {
  const attributes =
    attr("service", "CSW") +
    attr("version", CSW_VERSION) +
    attr("resultType", query.resultType ?? "results") +
    attr(
      "outputSchema",
      query.outputSchema ??
        (query.typeNames === "gmd:MD_Metadata" ? NAMESPACES.gmd : NAMESPACES.csw),
    ) +
    (query.maxRecords === undefined ? "" : attr("maxRecords", query.maxRecords)) +
    (query.startPosition === undefined ? "" : attr("startPosition", query.startPosition));

  const queryChildren: string[] = [];
  if (query.resultType !== "hits") {
    queryChildren.push(
      `<csw:ElementSetName>${escapeXmlText(query.elementSetName ?? "summary")}</csw:ElementSetName>`,
    );
  }
  if (query.constraint !== undefined) {
    const inner =
      query.constraint.language === "FILTER"
        ? buildOgcFilter(query.constraint.filter, { bindNamespaces: false })
        : `<csw:CqlText>${escapeXmlText(query.constraint.text)}</csw:CqlText>`;
    queryChildren.push(
      `<csw:Constraint version="1.1.0">\n  ${inner}\n</csw:Constraint>`,
    );
  }

  const children: string[] = [];
  const typeNamesAttribute = `typeNames="${escapeXmlAttribute(query.typeNames ?? "csw:Record")}"`;
  if (queryChildren.length === 0) {
    children.push(`<csw:Query ${typeNamesAttribute}/>`);
  } else {
    children.push(
      `<csw:Query ${typeNamesAttribute}>`,
      ...queryChildren.map((line) => `  ${line}`),
      `</csw:Query>`,
    );
  }
  return requestDocument("GetRecords", query, attributes, children);
};

const getRecordByIdDocument = (query: CswQuery): string => {
  const ids = (query.ids ?? [])
    .map((id) => id.trim())
    .filter((id) => id !== "");
  const attributes =
    attr("service", "CSW") +
    attr("version", CSW_VERSION) +
    attr("outputSchema", query.outputSchema ?? ISO_OUTPUT_SCHEMA);
  const children = [
    ...ids.map((id) => `<csw:Id>${escapeXmlText(id)}</csw:Id>`),
    `<csw:ElementSetName>${escapeXmlText(query.elementSetName ?? "full")}</csw:ElementSetName>`,
  ];
  return requestDocument("GetRecordById", query, attributes, children);
};

const getDomainDocument = (query: CswQuery): string => {
  const children = [
    `<csw:ParameterName>${escapeXmlText(query.domain?.parameterName ?? "")}</csw:ParameterName>`,
  ];
  if (query.domain?.propertyName !== undefined) {
    children.push(
      `<csw:PropertyName>${escapeXmlText(query.domain.propertyName)}</csw:PropertyName>`,
    );
  }
  const attributes = attr("service", "CSW") + attr("version", CSW_VERSION);
  return requestDocument("GetDomain", query, attributes, children);
};

const describeRecordDocument = (query: CswQuery): string => {
  const attributes =
    attr("service", "CSW") +
    attr("version", CSW_VERSION) +
    attr("outputFormat", query.outputFormat ?? "application/xml") +
    attr(
      "schemaLanguage",
      query.schemaLanguage ?? "http://www.w3.org/2001/XMLSchema",
    ) +
    (query.typeNames === undefined ? "" : attr("typeName", query.typeNames));
  return requestDocument("DescribeRecord", query, attributes, []);
};

const getCapabilitiesDocument = (query: CswQuery): string =>
  requestDocument("GetCapabilities", query, "", []);

/** the POST XML body of a typed query, ready to send as text/xml */
export const buildPostXml = (
  query: CswQuery,
  capabilities: CswCapabilities | null,
): CswBuildResult<string> => {
  const errors = validateQuery(query, capabilities);
  if (errors.length > 0) return { ok: false, errors };

  switch (query.operation) {
    case "GetCapabilities":
      return { ok: true, value: getCapabilitiesDocument(query) };
    case "DescribeRecord":
      return { ok: true, value: describeRecordDocument(query) };
    case "GetRecords":
      return { ok: true, value: getRecordsDocument(query) };
    case "GetRecordById":
      return { ok: true, value: getRecordByIdDocument(query) };
    case "GetDomain":
      return { ok: true, value: getDomainDocument(query) };
  }
};
