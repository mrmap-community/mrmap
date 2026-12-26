import {
  CORE_OUTPUT_SCHEMA,
  ISO_OUTPUT_SCHEMA,
  type CswTypeName,
} from "./types";

/**
 * the namespace identifiers of the request documents, the same literals the
 * backend `registry/ows_lib/xml/consts.py` binds
 */
export const NAMESPACES = {
  csw: "http://www.opengis.net/cat/csw/2.0.2",
  // the ISO 19139 namespace identifier: it must be sent verbatim, as the
  // backend binds it in registry/ows_lib/xml/consts.py, so it is no link
  gmd: "http://www.isotc211.org/2005/gmd", // NOSONAR S5332 - XML namespace identifier, not a URL to fetch
  ogc: "http://www.opengis.net/ogc",
  gml: "http://www.opengis.net/gml",
  xsi: "http://www.w3.org/2001/XMLSchema-instance",
} as const;

/** the schemaLocation the POST documents declare for the discovery profile */
export const CSW_SCHEMA_LOCATION = `${NAMESPACES.csw} http://schemas.opengis.net/csw/2.0.2/CSW-discovery.xsd`;

/**
 * the prefixes a KVP request binds for the QNames of typeNames and of the
 * constraint property names, the exact spelling the backend client sends
 */
export const KVP_NAMESPACE = `xmlns(gmd=${NAMESPACES.gmd}),xmlns(csw=${NAMESPACES.csw})`;

/** the outputSchema the two record profiles answer with */
export const outputSchemaFor = (typeNames: CswTypeName): string =>
  typeNames === "gmd:MD_Metadata" ? ISO_OUTPUT_SCHEMA : CORE_OUTPUT_SCHEMA;

/** the record profiles whose classification queryables the presets use */
export const RECORD_TYPE_NAMES: readonly CswTypeName[] = [
  "csw:Record",
  "gmd:MD_Metadata",
];

/** the values the elementSetName and resultType selects offer */
export const ELEMENT_SET_NAMES = ["brief", "summary", "full"] as const;
export const RESULT_TYPES = ["results", "hits"] as const;
export const CONSTRAINT_LANGUAGES = ["FILTER", "CQL_TEXT"] as const;
export const METHODS = ["GET", "POST"] as const;
export const OPERATIONS = [
  "GetCapabilities",
  "DescribeRecord",
  "GetRecords",
  "GetRecordById",
  "GetDomain",
] as const;
