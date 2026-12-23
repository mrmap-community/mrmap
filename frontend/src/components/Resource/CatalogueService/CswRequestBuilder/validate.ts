import {
  ELEMENT_SET_NAMES,
  METHODS,
  OPERATIONS,
  RECORD_TYPE_NAMES,
  RESULT_TYPES,
  outputSchemaFor,
} from "./constants";
import {
  advertisedValues,
  isQueryable,
  type CswCapabilities,
} from "./parseCapabilities";
import {
  CORE_OUTPUT_SCHEMA,
  ISO_OUTPUT_SCHEMA,
  CSW_VERSION,
  type CswBuildError,
  type CswFilter,
  type CswQuery,
} from "./types";

/**
 * the authoritative parameter matrix of the builder: which fields an
 * operation uses, which values are valid at all, and which of them the
 * catalogue must positively advertise. The KVP and the POST builder both
 * run it before generating anything, so an invalid request can only exist
 * as a reported error list.
 */

const error = (
  field: CswBuildError["field"],
  code: CswBuildError["code"],
  message: string,
): CswBuildError => ({ field, code, message });

const isPositiveInteger = (value: number): boolean =>
  Number.isSafeInteger(value) && value >= 1;

/** the queryables advertisement is case sensitive, request parameters are not */
const advertisesValue = (
  capabilities: CswCapabilities | null,
  operation: string,
  parameter: string,
  value: string,
): boolean => {
  const values = advertisedValues(capabilities, operation, parameter);
  if (values === undefined) return false;
  const wanted = value.toLowerCase();
  return [...values].some((advertised) => advertised.toLowerCase() === wanted);
};

const advertisesParameter = (
  capabilities: CswCapabilities | null,
  operation: string,
  parameter: string,
): boolean => {
  const values = advertisedValues(capabilities, operation, parameter);
  return values !== undefined;
};

const collectFilterErrors = (
  filter: CswFilter,
  capabilities: CswCapabilities | null,
  errors: CswBuildError[],
): void => {
  switch (filter.op) {
    case "And":
    case "Or":
      if (filter.items.length === 0) {
        errors.push(
          error("constraint", "empty", `${filter.op} carries no condition`),
        );
      }
      filter.items.forEach((item) =>
        collectFilterErrors(item, capabilities, errors),
      );
      break;
    case "Not":
      collectFilterErrors(filter.item, capabilities, errors);
      break;
    case "BBOX": {
      if (filter.envelope.length !== 4) {
        errors.push(
          error("constraint", "invalid", "BBOX needs four envelope numbers"),
        );
      } else if (
        filter.envelope.some(
          (value) => value.trim() === "" || !Number.isFinite(Number(value)),
        )
      ) {
        errors.push(
          error("constraint", "invalid", "BBOX envelope carries a non numeric value"),
        );
      }
      if (capabilities) {
        if (!capabilities.spatialOperators.has("BBOX")) {
          errors.push(
            error(
              "constraint",
              "notAdvertised",
              "the catalogue does not advertise the BBOX operator",
            ),
          );
        }
        if (
          filter.crs !== undefined &&
          capabilities.bboxCrs.size > 0 &&
          !capabilities.bboxCrs.has(filter.crs)
        ) {
          errors.push(
            error(
              "constraint",
              "notAdvertised",
              `the CRS ${filter.crs} is not advertised for BBOX`,
            ),
          );
        }
      }
      break;
    }
    default: {
      if (
        filter.op !== "PropertyIsNull" &&
        (filter.literal === undefined || filter.literal === "")
      ) {
        errors.push(
          error("constraint", "required", `${filter.op} needs a literal`),
        );
      }
      if (filter.propertyName.trim() === "") {
        errors.push(
          error("constraint", "required", "the condition names no property"),
        );
      } else if (capabilities && !isQueryable(capabilities, filter.propertyName)) {
        errors.push(
          error(
            "constraint",
            "notAdvertised",
            `the catalogue does not advertise ${filter.propertyName} as a queryable property`,
          ),
        );
      }
    }
  }
};

export const validateQuery = (
  query: CswQuery,
  capabilities: CswCapabilities | null,
): CswBuildError[] => {
  const errors: CswBuildError[] = [];
  const push = (...items: CswBuildError[]) => errors.push(...items);

  if (!OPERATIONS.includes(query.operation)) {
    push(error("operation", "invalid", `${query.operation} is not a supported operation`));
    return errors;
  }
  if (!METHODS.includes(query.method)) {
    push(error("method", "invalid", `${query.method} is not a supported method`));
  } else if (capabilities) {
    const advertised = capabilities.operations.get(query.operation);
    if (!advertised) {
      push(
        error(
          "operation",
          "notAdvertised",
          `the catalogue does not advertise ${query.operation}`,
        ),
      );
    } else if (!advertised.methods.has(query.method)) {
      push(
        error(
          "method",
          "notAdvertised",
          `${query.operation} is not advertised for ${query.method}`,
        ),
      );
    }
  }
  if (query.version !== CSW_VERSION) {
    push(
      error(
        "version",
        "invalid",
        `only the version ${CSW_VERSION} is built; the catalogue answers ` +
          `${capabilities && capabilities.versions.size > 0 ? [...capabilities.versions].join(", ") : "no advertised versions"}`,
      ),
    );
  }

  switch (query.operation) {
    case "GetCapabilities":
      break;

    case "DescribeRecord": {
      if (query.typeNames !== undefined && !RECORD_TYPE_NAMES.includes(query.typeNames)) {
        push(error("typeNames", "invalid", `${query.typeNames} is not a supported record type`));
      }
      if (
        query.outputFormat !== undefined &&
        advertisedValues(capabilities, "DescribeRecord", "outputFormat") !== undefined &&
        !advertisesValue(capabilities, "DescribeRecord", "outputFormat", query.outputFormat)
      ) {
        push(
          error("outputSchema", "notAdvertised", `the catalogue does not answer ${query.outputFormat} for DescribeRecord`),
        );
      }
      if (
        query.schemaLanguage !== undefined &&
        advertisedValues(capabilities, "DescribeRecord", "schemaLanguage") !== undefined &&
        !advertisesValue(capabilities, "DescribeRecord", "schemaLanguage", query.schemaLanguage)
      ) {
        push(
          error("outputSchema", "notAdvertised", `the catalogue does not answer ${query.schemaLanguage} as a schema language`),
        );
      }
      break;
    }

    case "GetRecords": {
      const typeNames = query.typeNames ?? "csw:Record";
      if (!RECORD_TYPE_NAMES.includes(typeNames)) {
        push(error("typeNames", "invalid", `${typeNames} is not a supported record type`));
      } else if (
        advertisedValues(capabilities, "GetRecords", "typeNames") !== undefined &&
        !advertisesValue(capabilities, "GetRecords", "typeNames", typeNames)
      ) {
        push(
          error("typeNames", "notAdvertised", `the catalogue does not advertise ${typeNames}`),
        );
      }
      if (query.outputSchema !== undefined) {
        const expected = outputSchemaFor(typeNames);
        if (query.outputSchema !== expected) {
          push(
            error(
              "outputSchema",
              "invalid",
              `${typeNames} is answered with ${expected}, not ${query.outputSchema}`,
            ),
          );
        } else if (
          advertisedValues(capabilities, "GetRecords", "outputSchema") !== undefined &&
          !advertisesValue(capabilities, "GetRecords", "outputSchema", query.outputSchema)
        ) {
          push(
            error("outputSchema", "notAdvertised", `the catalogue does not advertise the outputSchema ${query.outputSchema}`),
          );
        }
      }
      if (query.elementSetName !== undefined) {
        if (!ELEMENT_SET_NAMES.includes(query.elementSetName)) {
          push(error("elementSetName", "invalid", `${query.elementSetName} is not a known element set`));
        } else if (
          !advertisesValue(capabilities, "GetRecords", "ElementSetName", query.elementSetName) &&
          advertisesParameter(capabilities, "GetRecords", "ElementSetName")
        ) {
          push(
            error("elementSetName", "notAdvertised", `the catalogue does not answer the element set ${query.elementSetName}`),
          );
        }
      }
      if (query.resultType !== undefined) {
        if (!RESULT_TYPES.includes(query.resultType)) {
          push(error("resultType", "invalid", `${query.resultType} is not a known result type`));
        } else if (
          advertisesValue(capabilities, "GetRecords", "resultType", query.resultType) === false &&
          advertisesParameter(capabilities, "GetRecords", "resultType")
        ) {
          push(
            error("resultType", "notAdvertised", `the catalogue does not answer the result type ${query.resultType}`),
          );
        }
      }
      if (query.startPosition !== undefined && !isPositiveInteger(query.startPosition)) {
        push(error("startPosition", "invalid", "startPosition is a position counted from 1"));
      }
      if (query.maxRecords !== undefined) {
        if (!isPositiveInteger(query.maxRecords)) {
          push(error("maxRecords", "invalid", "maxRecords is a count of at least 1"));
        } else if (
          capabilities?.maxRecordDefault !== undefined &&
          query.maxRecords > capabilities.maxRecordDefault
        ) {
          push(
            error(
              "maxRecords",
              "tooMany",
              `the catalogue pages at most ${capabilities.maxRecordDefault} records`,
            ),
          );
        }
      }
      if (query.constraint !== undefined && query.constraintLanguage === undefined) {
        push(error("constraintLanguage", "required", "a constraint needs its language"));
      }
      if (query.constraintLanguage !== undefined) {
        const language = query.constraintLanguage;
        if (language !== "FILTER" && language !== "CQL_TEXT") {
          push(error("constraintLanguage", "invalid", `${language} is not a supported constraint language`));
        } else if (capabilities) {
          if (!advertisesValue(capabilities, "GetRecords", "CONSTRAINTLANGUAGE", language)) {
            push(
              error(
                "constraintLanguage",
                "notAdvertised",
                `the catalogue does not advertise the constraint language ${language}`,
              ),
            );
          }
        } else if (language === "CQL_TEXT") {
          push(
            error(
              "constraintLanguage",
              "notAdvertised",
              "CQL_TEXT is only generated when the catalogue advertises it",
            ),
          );
        }
      }
      if (query.constraint !== undefined) {
        if (query.constraint.language === "FILTER") {
          collectFilterErrors(query.constraint.filter, capabilities, errors);
        } else if (query.constraint.text.trim() === "") {
          push(error("constraint", "required", "the CQL_TEXT constraint is empty"));
        } else if (query.constraintLanguage === "CQL_TEXT" && capabilities) {
          if (!advertisesValue(capabilities, "GetRecords", "CONSTRAINTLANGUAGE", "CQL_TEXT")) {
            push(
              error("constraint", "notAdvertised", "the catalogue does not advertise CQL_TEXT"),
            );
          }
        }
      } else if (query.constraintLanguage !== undefined) {
        push(error("constraint", "required", "the chosen language carries no constraint"));
      }
      break;
    }

    case "GetRecordById": {
      if (query.ids === undefined || query.ids.length === 0) {
        push(error("ids", "required", "GetRecordById needs at least one record identifier"));
      } else if (query.ids.every((id) => id.trim() === "")) {
        push(error("ids", "empty", "the record identifiers are empty"));
      }
      if (
        query.outputSchema !== undefined &&
        query.outputSchema !== CORE_OUTPUT_SCHEMA &&
        query.outputSchema !== ISO_OUTPUT_SCHEMA
      ) {
        push(
          error("outputSchema", "invalid", `only ${CORE_OUTPUT_SCHEMA} and ${ISO_OUTPUT_SCHEMA} are built`),
        );
      }
      if (query.elementSetName !== undefined && !ELEMENT_SET_NAMES.includes(query.elementSetName)) {
        push(error("elementSetName", "invalid", `${query.elementSetName} is not a known element set`));
      }
      break;
    }

    case "GetDomain": {
      if (query.domain === undefined || query.domain.parameterName.trim() === "") {
        push(error("domain", "required", "GetDomain needs the parameter it asks the values of"));
      } else if (
        advertisesParameter(capabilities, "GetDomain", "ParameterName") &&
        !advertisesValue(capabilities, "GetDomain", "ParameterName", query.domain.parameterName)
      ) {
        push(
          error(
            "domain",
            "notAdvertised",
            `the catalogue does not answer values for ${query.domain.parameterName}`,
          ),
        );
      }
      if (query.domain?.propertyName !== undefined) {
        if (query.domain.propertyName.trim() === "") {
          push(error("domain", "invalid", "the property name is empty"));
        } else if (capabilities && !isQueryable(capabilities, query.domain.propertyName)) {
          push(
            error(
              "domain",
              "notAdvertised",
              `the catalogue does not advertise ${query.domain.propertyName} as a queryable property`,
            ),
          );
        }
      }
      break;
    }
  }

  return errors;
};
