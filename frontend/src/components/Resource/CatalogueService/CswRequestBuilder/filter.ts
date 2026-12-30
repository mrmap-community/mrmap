import type {
  CswAnd,
  CswFilter,
  CswNot,
  CswOr,
  CswPropertyComparison,
  CswSpatialBbox,
} from "./types";

import { NAMESPACES } from "./constants";

/**
 * the FES 1.1 `ogc:Filter` document of a typed filter; every name and literal
 * is text-escaped on build, so hand-written XML never enters the request and
 * special characters cannot break out of their element.
 */

export const escapeXmlText = (value: string): string =>
  value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");

export const escapeXmlAttribute = (value: string): string =>
  escapeXmlText(value).replaceAll('"', "&quot;");

const element = (name: string, inner: string): string =>
  `<${name}>${inner}</${name}>`;

const NUMBER = /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$/;

const comparisonElement = (node: CswPropertyComparison): string => {
  const name = element("ogc:PropertyName", escapeXmlText(node.propertyName));
  if (node.op === "PropertyIsNull") {
    return element("ogc:PropertyIsNull", name);
  }
  const literal = element("ogc:Literal", escapeXmlText(node.literal ?? ""));
  if (node.op !== "PropertyIsLike") {
    return element(`ogc:${node.op}`, name + literal);
  }
  const attributes = [
    `wildCard="${escapeXmlAttribute(node.wildCard ?? "%")}"`,
    `singleChar="${escapeXmlAttribute(node.singleChar ?? "_")}"`,
    `escapeChar="${escapeXmlAttribute(node.escapeChar ?? "\\")}"`,
    ...(node.matchCase === undefined
      ? []
      : [`matchCase="${node.matchCase ? "true" : "false"}"`]),
  ].join(" ");
  return (
    `<ogc:PropertyIsLike ${attributes}>${name + literal}` +
    `</ogc:PropertyIsLike>`
  );
};

const bboxElement = (node: CswSpatialBbox): string => {
  const coordinates = node.envelope.map((value) => {
    if (!NUMBER.test(value.trim())) {
      throw new Error(`BBOX envelope carries the non numeric value '${value}'`);
    }
    return value.trim();
  });
  const lower = `${coordinates[0]} ${coordinates[1]}`;
  const upper = `${coordinates[2]} ${coordinates[3]}`;
  const envelopeAttributes = node.crs
    ? ` srsName="${escapeXmlAttribute(node.crs)}"`
    : "";
  const envelope =
    `<gml:Envelope${envelopeAttributes}>` +
    `<gml:lowerCorner>${escapeXmlText(lower)}</gml:lowerCorner>` +
    `<gml:upperCorner>${escapeXmlText(upper)}</gml:upperCorner>` +
    `</gml:Envelope>`;
  return element("ogc:BBOX", envelope);
};

const logicElement = (node: CswAnd | CswOr): string =>
  element(`ogc:${node.op}`, node.items.map(toFilterElement).join(""));

const notElement = (node: CswNot): string =>
  element("ogc:Not", toFilterElement(node.item));

const toFilterElement = (filter: CswFilter): string => {
  switch (filter.op) {
    case "And":
    case "Or":
      return logicElement(filter);
    case "Not":
      return notElement(filter);
    case "BBOX":
      return bboxElement(filter);
    case "PropertyIsEqualTo":
    case "PropertyIsNotEqualTo":
    case "PropertyIsLike":
    case "PropertyIsNull":
      return comparisonElement(filter);
  }
};

/**
 * the complete `ogc:Filter` element of a typed filter; the caller embeds it
 * into the `csw:Constraint` of the binding and binds the ogc and gml
 * namespaces on the document or on the filter root. The KVP binding passes
 * `bindNamespaces`, which declares the prefixes on the filter itself,
 * because the fragment travels without its document.
 */
/** the prefix declarations of a standalone fragment; gml only when needed */
const namespaceDeclarations = (filter: CswFilter): string => {
  let declarations = ` xmlns:ogc="${NAMESPACES.ogc}"`;
  if (usesGml(filter)) declarations += ` xmlns:gml="${NAMESPACES.gml}"`;
  return declarations;
};

export const buildOgcFilter = (
  filter: CswFilter,
  options: { bindNamespaces?: boolean } = {},
): string => {
  const declarations =
    options.bindNamespaces === false ? "" : namespaceDeclarations(filter);
  return `<ogc:Filter${declarations}>${toFilterElement(filter)}</ogc:Filter>`;
};

const usesGml = (filter: CswFilter): boolean => {
  switch (filter.op) {
    case "And":
    case "Or":
      return filter.items.some(usesGml);
    case "Not":
      return usesGml(filter.item);
    case "BBOX":
      return true;
    default:
      return false;
  }
};
