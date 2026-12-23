import type {
  CswAnd,
  CswFilter,
  CswNot,
  CswOr,
  CswSpatialBbox,
} from "./types";

type ComparisonNode = Exclude<
  CswFilter,
  CswAnd | CswOr | CswNot | CswSpatialBbox
>;

/**
 * CQL_TEXT of a typed filter, generated from its nodes and never assembled
 * from user typed text: a literal reaches the string only single quoted with
 * its quotes doubled, so a keyword or quote can never act as syntax.
 */

const quoteLiteral = (value: string): string =>
  `'${value.replace(/'/g, "''")}'`;

/** a property name of a CQL predicate: bare word or double quoted */
const quoteProperty = (property: string): string => {
  if (/^[A-Za-z_][A-Za-z0-9_]*$/.test(property)) return property;
  return `"${property.replace(/"/g, '""')}"`;
};

const LIKE_ESCAPE = "\\";

const escapeLike = (value: string, wildCard: string, singleChar: string): string =>
  value
    .split(LIKE_ESCAPE)
    .join(LIKE_ESCAPE + LIKE_ESCAPE)
    .split(wildCard)
    .join(LIKE_ESCAPE + wildCard)
    .split(singleChar)
    .join(LIKE_ESCAPE + singleChar);

const comparison = (node: ComparisonNode): string => {
  const property = quoteProperty(node.propertyName);
  switch (node.op) {
    case "PropertyIsEqualTo":
      return `${property} = ${quoteLiteral(node.literal ?? "")}`;
    case "PropertyIsNotEqualTo":
      return `${property} <> ${quoteLiteral(node.literal ?? "")}`;
    case "PropertyIsNull":
      return `${property} IS NULL`;
    case "PropertyIsLike": {
      const wildCard = node.wildCard ?? "%";
      const singleChar = node.singleChar ?? "_";
      const escaped = escapeLike(node.literal ?? "", wildCard, singleChar);
      const casePart = node.matchCase === false ? " CASEINSENSITIVE" : "";
      return `${property} LIKE '${escaped}' ESCAPE '${LIKE_ESCAPE}'${casePart}`;
    }
    default:
      throw new Error(`no CQL_TEXT for ${node.op}`);
  }
};

const toCql = (filter: CswFilter): string => {
  switch (filter.op) {
    case "And":
      return `(${filter.items.map(toCql).join(" AND ")})`;
    case "Or":
      return `(${filter.items.map(toCql).join(" OR ")})`;
    case "Not":
      return `NOT (${toCql(filter.item)})`;
    case "BBOX":
      throw new Error("BBOX has no CQL_TEXT form here; use the FILTER language");
    default:
      return comparison(filter);
  }
};

/** the CQL_TEXT for a typed filter, without a language or version wrapper */
export const buildCqlText = (filter: CswFilter): string => toCql(filter);

/** the dataset / service classification CQL for one advertised property */
export const classificationCql = (
  propertyName: string,
  value: string,
): string =>
  `${quoteProperty(propertyName)} = ${quoteLiteral(value)}`;
