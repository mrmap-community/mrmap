/**
 * Typed contract of one CSW 2.0.2 request, shared by the KVP and the POST
 * builder. Mirrors the parameter matrix of docs/csw-client.md; the values are
 * the only ones the builders accept so an unadvertised combination can never
 * be generated silently.
 */

/** the only CSW version MrMap supports end to end */
export const CSW_VERSION = "2.0.2";

/** the record type names of the two discovery profiles */
export type CswTypeName = "csw:Record" | "gmd:MD_Metadata";

/** brief for a hit list, summary for titles and abstracts, full for records */
export type CswElementSetName = "brief" | "summary" | "full";

/** results returns records, hits only counts them (#1290) */
export type CswResultType = "results" | "hits";

/**
 * the outputSchema for csw:Record is the core profile itself, the one for
 * gmd:MD_Metadata the ISO 19139 schema (#1290); any other value is refused
 */
export const CORE_OUTPUT_SCHEMA = "http://www.opengis.net/cat/csw/2.0.2";
// the ISO 19139 namespace identifier: it must be sent verbatim, as the
// backend binds it in registry/ows_lib/xml/consts.py, so it is no link
export const ISO_OUTPUT_SCHEMA = "http://www.isotc211.org/2005/gmd"; // NOSONAR S5332 - XML namespace identifier, not a URL to fetch

/** the constraint languages the builder generates, CQL_TEXT only by advertisement */
export type CswConstraintLanguage = "FILTER" | "CQL_TEXT";
/** FES 1.1.0 is the only constraint version the CSW 2.0.2 profile binds */
export const CONSTRAINT_LANGUAGE_VERSION = "1.1.0";

/** one of the two OGC filter encodings a constraint can carry */
export type CswConstraint =
  | { readonly language: "CQL_TEXT"; readonly text: string }
  | { readonly language: "FILTER"; readonly filter: CswFilter };

/** a closed set of comparison / logic nodes, never hand-written XML */
export type CswFilter =
  | CswPropertyComparison
  | CswSpatialBbox
  | CswAnd
  | CswOr
  | CswNot;

export interface CswPropertyComparison {
  readonly op:
    | "PropertyIsEqualTo"
    | "PropertyIsNotEqualTo"
    | "PropertyIsLike"
    | "PropertyIsNull";
  readonly propertyName: string;
  readonly literal?: string;
  /** the wildcards of PropertyIsLike, "*" and "%" both accepted */
  readonly wildCard?: string;
  readonly singleChar?: string;
  readonly escapeChar?: string;
  readonly matchCase?: boolean;
}

export interface CswSpatialBbox {
  readonly op: "BBOX";
  /** a gml:Envelope in the advertised CRS, e.g. 43.5,7.0,43.8,7.5 */
  readonly envelope: readonly [string, string, string, string];
  readonly crs?: string;
}

export interface CswAnd {
  readonly op: "And";
  readonly items: readonly CswFilter[];
}
export interface CswOr {
  readonly op: "Or";
  readonly items: readonly CswFilter[];
}
export interface CswNot {
  readonly op: "Not";
  readonly item: CswFilter;
}

/**
 * the typed request; `operation` selects which fields are used, the others
 * are ignored per operation, never sent for another one
 */
export interface CswQuery {
  readonly operation:
    | "GetCapabilities"
    | "DescribeRecord"
    | "GetRecords"
    | "GetRecordById"
    | "GetDomain";
  /** the HTTP binding to generate the request for */
  readonly method: "GET" | "POST";
  /** validated against the advertised versions, only 2.0.2 is supported */
  readonly version: string;
  readonly typeNames?: CswTypeName;
  readonly outputSchema?: string;
  readonly elementSetName?: CswElementSetName;
  readonly resultType?: CswResultType;
  readonly startPosition?: number;
  readonly maxRecords?: number;
  /** comma or space separated, only for GetRecordById */
  readonly ids?: readonly string[];
  /** only for GetDomain */
  readonly domain?: CswDomain;
  /** only for DescribeRecord */
  readonly outputFormat?: string;
  readonly schemaLanguage?: string;
  /** the constraint language must have been advertised for GetRecords */
  readonly constraintLanguage?: CswConstraintLanguage;
  readonly constraint?: CswConstraint;
}

/** the three GetDomain parameter names the presets use; a capabilities
 * advertisement may allow further request parameters, validated against it */
export interface CswDomain {
  readonly parameterName: string;
  /** dotted property name of a record property, e.g. Theme */
  readonly propertyName?: string;
}

/** the builder rejects anything outside the matrix with these reasons */
export type CswBuildError = {
  readonly field:
    | "operation"
    | "method"
    | "version"
    | "typeNames"
    | "outputSchema"
    | "elementSetName"
    | "resultType"
    | "startPosition"
    | "maxRecords"
    | "ids"
    | "domain"
    | "constraintLanguage"
    | "constraint";
  /** stable code so the UI can explain it translated */
  readonly code:
    | "required"
    | "invalid"
    | "notAdvertised"
    | "tooMany"
    | "empty";
  readonly message: string;
};

export type CswBuildResult<T> =
  | { readonly ok: true; readonly value: T }
  | { readonly ok: false; readonly errors: readonly CswBuildError[] };
