import type { CswCapabilities } from "./parseCapabilities";

import { KVP_NAMESPACE, outputSchemaFor } from "./constants";
import { buildOgcFilter } from "./filter";
import {
  CSW_VERSION,
  ISO_OUTPUT_SCHEMA,
  type CswBuildResult,
  type CswQuery,
} from "./types";
import { validateQuery } from "./validate";

/**
 * the GET KVP binding of a typed query: every value goes through
 * `URLSearchParams`, so special characters are percent-encoded by the
 * browser's own encoder and a keyword can never smuggle a parameter
 * separator. Parameter names mirror the backend `CatalogueServiceClient`.
 */

const setIf = (
  params: URLSearchParams,
  name: string,
  value: string | number | undefined,
): void => {
  if (value !== undefined && `${value}` !== "") {
    params.set(name, `${value}`);
  }
};

/** the query parameters of a typed request, in the order the client sends them */
export const buildKvpParams = (
  query: CswQuery,
  capabilities: CswCapabilities | null,
): CswBuildResult<URLSearchParams> => {
  const errors = validateQuery(query, capabilities);
  if (errors.length > 0) return { ok: false, errors };

  const params = new URLSearchParams();
  params.set("SERVICE", "CSW");
  params.set("REQUEST", query.operation);
  params.set("VERSION", CSW_VERSION);

  switch (query.operation) {
    case "GetCapabilities":
      break;

    case "DescribeRecord": {
      setIf(params, "TypeName", query.typeNames);
      setIf(params, "OutputFormat", query.outputFormat ?? "application/xml");
      setIf(
        params,
        "SchemaLanguage",
        query.schemaLanguage ?? "http://www.w3.org/2001/XMLSchema",
      );
      break;
    }

    case "GetRecords": {
      const typeNames = query.typeNames ?? "csw:Record";
      params.set("typeNames", typeNames);
      // KVP requests must bind the QName prefixes used by typeNames
      params.set("NAMESPACE", KVP_NAMESPACE);
      setIf(params, "resultType", query.resultType ?? "results");
      params.set("outputSchema", query.outputSchema ?? outputSchemaFor(typeNames));
      setIf(params, "elementSetName", query.elementSetName);
      if (query.resultType === "hits") {
        // a count answers no records; the element set names nothing then
        params.delete("elementSetName");
      }
      setIf(params, "maxRecords", query.maxRecords);
      setIf(params, "startPosition", query.startPosition);
      if (query.constraint !== undefined && query.constraintLanguage !== undefined) {
        params.set("constraintLanguage", query.constraintLanguage);
        params.set("CONSTRAINT_LANGUAGE_VERSION", "1.1.0");
        params.set(
          "Constraint",
          query.constraint.language === "FILTER"
            ? buildOgcFilter(query.constraint.filter)
            : query.constraint.text,
        );
      }
      break;
    }

    case "GetRecordById": {
      const ids = (query.ids ?? []).map((id) => id.trim()).filter((id) => id !== "");
      params.set("id", ids.join(","));
      setIf(params, "outputSchema", query.outputSchema ?? ISO_OUTPUT_SCHEMA);
      setIf(params, "elementSetName", query.elementSetName ?? "full");
      break;
    }

    case "GetDomain": {
      params.set("ParameterName", query.domain?.parameterName ?? "");
      setIf(params, "PropertyName", query.domain?.propertyName);
      break;
    }
  }

  return { ok: true, value: params };
};

/** the full request URL of a typed query on its endpoint */
export const buildKvpUrl = (
  endpoint: string,
  query: CswQuery,
  capabilities: CswCapabilities | null,
): CswBuildResult<string> => {
  const params = buildKvpParams(query, capabilities);
  if (!params.ok) return params;
  let url: URL;
  try {
    url = new URL(endpoint);
  } catch {
    return {
      ok: false,
      errors: [
        {
          field: "operation",
          code: "invalid",
          message: `the service endpoint '${endpoint}' is not an absolute URL`,
        },
      ],
    };
  }
  // the parameters of the endpoint itself are kept, the request overwrites
  // its own names, the same merge the backend update_queryparams performs
  const merged = new URLSearchParams(url.search);
  params.value.forEach((value, name) => merged.set(name, value));
  url.search = merged.toString();
  return { ok: true, value: url.toString() };
};
