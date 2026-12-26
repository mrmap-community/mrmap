import { useMemo, useState } from "react";
import { useTranslate } from "react-admin";

import {
  Alert,
  Box,
  Button,
  Checkbox,
  Chip,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from "@mui/material";

import {
  CONSTRAINT_LANGUAGES,
  ELEMENT_SET_NAMES,
  METHODS,
  OPERATIONS,
  RECORD_TYPE_NAMES,
  RESULT_TYPES,
} from "./constants";
import { buildKvpUrl } from "./kvp";
import {
  advertisedQueryables,
  advertisedValues,
  parseCapabilities,
} from "./parseCapabilities";
import { buildPostXml } from "./postXml";
import { PRESET_IDS, seedPreset, type CswPresetId } from "./presets";
import {
  CORE_OUTPUT_SCHEMA,
  CSW_VERSION,
  ISO_OUTPUT_SCHEMA,
  type CswBuildError,
  type CswBuildResult,
  type CswFilter,
  type CswPropertyComparison,
  type CswQuery,
} from "./types";

/**
 * the standards-aware request builder of the catalogue client: presets seed
 * one editable query per discovery task, the form exposes exactly the
 * parameters of the chosen operation, and the panel answers the generated
 * GET URL or POST document without ever sending it. Every choice which the
 * capabilities do not positively advertise is answered by an explanation
 * instead of a silent query (#1538).
 */

interface CswRequestBuilderProps {
  /** the catalogue endpoint the generated URL is built on */
  readonly serviceUrl: string;
  /** the stored GetCapabilities document, when the catalogue has one */
  readonly capabilitiesXml?: string | null;
}

const ERROR_ALERT_SEVERITY = (code: CswBuildError["code"]) =>
  code === "notAdvertised" ? "warning" : "error";

/** the four corners of a gml:Envelope, the identities of the tuple's slots */
const ENVELOPE_CORNERS = ["lowerX", "lowerY", "upperX", "upperY"] as const;

const SelectField = ({
  label,
  value,
  onChange,
  children,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  children: React.ReactNode;
}) => (
  <TextField
    select
    size="small"
    label={label}
    value={value}
    onChange={(event) => onChange(event.target.value)}
  >
    {children}
  </TextField>
);

const NumberField = ({
  label,
  value,
  onChange,
}: {
  label: string;
  value: number | undefined;
  onChange: (value: number | undefined) => void;
}) => (
  <TextField
    size="small"
    type="number"
    label={label}
    value={value ?? ""}
    onChange={(event) =>
      onChange(
        event.target.value === ""
          ? undefined
          : Number(event.target.value),
      )
    }
  />
);

const Errors = ({ errors }: { errors: readonly CswBuildError[] }) => (
  <Box role="alert">
    {errors.map((error, index) => (
      <Alert
        key={`${error.field}-${error.code}-${String(index)}`}
        severity={ERROR_ALERT_SEVERITY(error.code)}
        sx={{ mb: 0.5 }}
      >
        {`${error.field}: ${error.message}`}
      </Alert>
    ))}
  </Box>
);

/** the value a raw request names for a parameter, whatever case the request
 *  spelled the name in: OGCRequest answers a KVP name case-insensitively, so
 *  a pasted lower case request is a request the endpoint serves */
const rawParam = (url: URL, name: string): string | undefined => {
  for (const [key, value] of url.searchParams) {
    if (key.toLowerCase() === name.toLowerCase()) {
      return value;
    }
  }
  return undefined;
};

/** the request a raw discovery editor validates against its binding */
const validateRaw = (
  text: string,
  query: CswQuery,
): readonly CswBuildError[] => {
  const errors: CswBuildError[] = [];
  if (text.trim() === "") {
    return [
      { field: "operation", code: "empty", message: "the raw request is empty" },
    ];
  }
  if (query.method === "GET") {
    let url: URL;
    try {
      url = new URL(text);
    } catch {
      return [
        {
          field: "operation",
          code: "invalid",
          message: "the raw GET request is not an absolute URL",
        },
      ];
    }
    if ((rawParam(url, "SERVICE") ?? "").toLowerCase() !== "csw") {
      errors.push({
        field: "operation",
        code: "invalid",
        message: "SERVICE is not CSW",
      });
    }
    if (
      (rawParam(url, "REQUEST") ?? "").toLowerCase() !==
      query.operation.toLowerCase()
    ) {
      errors.push({
        field: "operation",
        code: "invalid",
        message: `REQUEST is not ${query.operation}`,
      });
    }
    if (
      (rawParam(url, "VERSION") ?? "").toLowerCase() !==
      CSW_VERSION.toLowerCase()
    ) {
      errors.push({
        field: "version",
        code: "invalid",
        message: `VERSION is not ${CSW_VERSION}`,
      });
    }
    return errors;
  }
  const document = new DOMParser().parseFromString(text, "text/xml");
  if (
    document.getElementsByTagName("parsererror").length > 0 ||
    !document.documentElement
  ) {
    return [
      {
        field: "operation",
        code: "invalid",
        message: "the raw POST request is not well-formed XML",
      },
    ];
  }
  const root = document.documentElement.localName;
  if (root !== query.operation) {
    errors.push({
      field: "operation",
      code: "invalid",
      message: `the document asks ${root}, the form ${query.operation}`,
    });
  }
  const version = document.documentElement.getAttribute("version");
  if (version !== null && version !== CSW_VERSION) {
    errors.push({
      field: "version",
      code: "invalid",
      message: `version is ${version}, only ${CSW_VERSION} is built`,
    });
  }
  return errors;
};

const CswRequestBuilder = ({
  serviceUrl,
  capabilitiesXml,
}: CswRequestBuilderProps) => {
  const translate = useTranslate();
  const t = (key: string, options?: Record<string, unknown>): string =>
    translate(`cswRequestBuilder.${key}`, options);

  const capabilities = useMemo(
    () => parseCapabilities(capabilitiesXml),
    [capabilitiesXml],
  );

  const [preset, setPreset] = useState<CswPresetId>("allRecords");
  const [query, setQuery] = useState<CswQuery>(
    () => seedPreset("allRecords", capabilities).query,
  );
  const [notes, setNotes] = useState<readonly CswBuildError[]>(
    () => seedPreset("allRecords", capabilities).notes,
  );
  const [rawMode, setRawMode] = useState(false);
  const [rawText, setRawText] = useState<string>("");
  const [rawDirty, setRawDirty] = useState(false);

  const patch = (changes: Partial<CswQuery>) =>
    setQuery((current) => ({ ...current, ...changes }));

  const applyPreset = (next: CswPresetId) => {
    const seeded = seedPreset(next, capabilities, query.method);
    setPreset(next);
    setQuery(seeded.query);
    setNotes(seeded.notes);
    setRawDirty(false);
  };

  const setMethod = (method: "GET" | "POST") => {
    setQuery((current) => ({ ...current, method }));
    setRawDirty(false);
  };

  const setOperation = (operation: CswQuery["operation"]) => {
    setQuery((current) => ({
      operation,
      method: current.method,
      version: CSW_VERSION,
    }));
    setNotes([]);
    setRawDirty(false);
  };

  const reset = () => {
    const seeded = seedPreset(preset, capabilities, query.method);
    setQuery(seeded.query);
    setNotes(seeded.notes);
    setRawText("");
    setRawDirty(false);
  };

  const generated: CswBuildResult<string> =
    query.method === "GET"
      ? buildKvpUrl(serviceUrl, query, capabilities)
      : buildPostXml(query, capabilities);

  const generatedText = generated.ok ? generated.value : "";
  const rawErrors = rawMode && rawDirty ? validateRaw(rawText, query) : [];
  const outOfSync =
    rawMode && rawDirty && generated.ok && rawText !== generatedText;

  const queryables = advertisedQueryables(capabilities);
  // CQL_TEXT is never assumed: it enters the picker only where the
  // catalogue advertises it; FILTER is the language every CSW 2.0.2
  // GetRecords with a Constraint must answer
  const advertisedConstraint = advertisedValues(
    capabilities,
    "GetRecords",
    "CONSTRAINTLANGUAGE",
  );
  const constraintLanguages = (CONSTRAINT_LANGUAGES as readonly string[]).filter(
    (language) =>
      language === "FILTER" ||
      advertisedConstraint?.has("CQL_TEXT") === true,
  );

  const asComparison = (
    filter: CswFilter,
  ): CswPropertyComparison | undefined =>
    filter.op === "And" ||
    filter.op === "Or" ||
    filter.op === "Not" ||
    filter.op === "BBOX"
      ? undefined
      : filter;

  const comparison =
    query.constraint?.language === "FILTER"
      ? asComparison(query.constraint.filter)
      : undefined;
  const bbox =
    query.constraint?.language === "FILTER" &&
    query.constraint.filter.op === "BBOX"
      ? query.constraint.filter
      : undefined;

  const setConstraintFilter = (filter: CswFilter | undefined) => {
    if (filter === undefined) {
      patch({ constraint: undefined, constraintLanguage: undefined });
    } else {
      patch({ constraint: { language: "FILTER", filter }, constraintLanguage: "FILTER" });
    }
  };

  const bboxAdvertised =
    capabilities === null
      ? false
      : capabilities.spatialOperators.has("BBOX");

  const renderGetRecords = () => {
    const typeNames = query.typeNames ?? "csw:Record";
    return (
      <>
        <SelectField
          label={t("fields.typeNames")}
          value={typeNames}
          onChange={(value) =>
            patch({ typeNames: value as CswQuery["typeNames"] })
          }
        >
          {RECORD_TYPE_NAMES.map((name) => (
            <MenuItem key={name} value={name}>
              {name}
            </MenuItem>
          ))}
        </SelectField>
        <SelectField
          label={t("fields.resultType")}
          value={query.resultType ?? "results"}
          onChange={(value) =>
            patch({ resultType: value as CswQuery["resultType"] })
          }
        >
          {RESULT_TYPES.map((name) => (
            <MenuItem key={name} value={name}>
              {name}
            </MenuItem>
          ))}
        </SelectField>
        {query.resultType !== "hits" && (
          <SelectField
            label={t("fields.elementSetName")}
            value={query.elementSetName ?? "summary"}
            onChange={(value) =>
              patch({ elementSetName: value as CswQuery["elementSetName"] })
            }
          >
            {ELEMENT_SET_NAMES.map((name) => (
              <MenuItem key={name} value={name}>
                {name}
              </MenuItem>
            ))}
          </SelectField>
        )}
        <NumberField
          label={t("fields.maxRecords")}
          value={query.maxRecords}
          onChange={(value) => patch({ maxRecords: value })}
        />
        <NumberField
          label={t("fields.startPosition")}
          value={query.startPosition}
          onChange={(value) => patch({ startPosition: value })}
        />
        {renderConstraint()}
      </>
    );
  };

  // a constraint is only worth offering where the catalogue positively
  // advertises something to constrain with: a filterable property, BBOX or
  // CQL_TEXT; without any of them the picker is replaced by its explanation
  const constraintPossible =
    capabilities === null ||
    queryables.length > 0 ||
    bboxAdvertised ||
    constraintLanguages.includes("CQL_TEXT");

  const renderConstraint = () => {
    if (!constraintPossible) {
      return (
        <Typography variant="body2" sx={{ gridColumn: "1 / -1" }}>
          {t("constraint.unadvertised")}
        </Typography>
      );
    }
    const language = query.constraint?.language;
    return (
      <Stack
        direction="row"
        useFlexGap
        spacing={1}
        sx={{ mb: 1, gridColumn: "1 / -1", flexWrap: "wrap" }}
      >
        <SelectField
          label={t("fields.constraintLanguage")}
          value={language ?? "NONE"}
          onChange={(value) => {
            if (value === "NONE") setConstraintFilter(undefined);
            else if (value === "CQL_TEXT")
              patch({
                constraintLanguage: "CQL_TEXT",
                constraint: { language: "CQL_TEXT", text: "" },
              });
            else
              setConstraintFilter({
                op: "PropertyIsEqualTo",
                propertyName: queryables[0] ?? "",
                literal: "",
              });
          }}
        >
          <MenuItem value="NONE">{t("constraint.none")}</MenuItem>
          {constraintLanguages.map((option) => (
            <MenuItem key={option} value={option}>
              {option}
            </MenuItem>
          ))}
        </SelectField>
        {language === "FILTER" && (
          <>
            <SelectField
              label={t("fields.constraintOperator")}
              value={comparison?.op ?? "BBOX"}
              onChange={(value) => {
                if (value === "BBOX")
                  setConstraintFilter({
                    op: "BBOX",
                    envelope: ["", "", "", ""],
                  });
                else
                  setConstraintFilter({
                    op: value as "PropertyIsEqualTo",
                    propertyName: comparison?.propertyName ?? queryables[0] ?? "",
                    literal: "",
                  });
              }}
            >
              {["PropertyIsEqualTo", "PropertyIsNotEqualTo", "PropertyIsLike", "PropertyIsNull"].map(
                (op) => (
                  <MenuItem key={op} value={op}>
                    {op}
                  </MenuItem>
                ),
              )}
              {bboxAdvertised && (
                <MenuItem value="BBOX">BBOX</MenuItem>
              )}
            </SelectField>
            {comparison !== undefined && (
              <>
                {capabilities === null ? (
                  <TextField
                    size="small"
                    label={t("fields.constraintProperty")}
                    value={comparison.propertyName}
                    onChange={(event) =>
                      setConstraintFilter({
                        ...comparison,
                        propertyName: event.target.value,
                      })
                    }
                  />
                ) : (
                  <SelectField
                    label={t("fields.constraintProperty")}
                    value={comparison.propertyName}
                    onChange={(value) =>
                      setConstraintFilter({ ...comparison, propertyName: value })
                    }
                  >
                    {queryables.map((property) => (
                      <MenuItem key={property} value={property}>
                        {property}
                      </MenuItem>
                    ))}
                  </SelectField>
                )}
                {comparison.op !== "PropertyIsNull" && (
                  <TextField
                    size="small"
                    label={t("fields.literal")}
                    value={comparison.literal ?? ""}
                    onChange={(event) =>
                      setConstraintFilter({
                        ...comparison,
                        literal: event.target.value,
                      })
                    }
                  />
                )}
              </>
            )}
            {bbox !== undefined && (
              <>
                {bbox.envelope.map((value, index) => (
                  <TextField
                    key={ENVELOPE_CORNERS[index]}
                    size="small"
                    label={`${t("fields.bbox")} ${String(index + 1)}`}
                    value={value}
                    sx={{ width: 90 }}
                    onChange={(event) => {
                      const envelope = [...bbox.envelope] as [
                        string,
                        string,
                        string,
                        string,
                      ];
                      envelope[index] = event.target.value;
                      setConstraintFilter({ ...bbox, envelope });
                    }}
                  />
                ))}
                {capabilities !== null && capabilities.bboxCrs.size > 0 && (
                  <SelectField
                    label={t("fields.bboxCrs")}
                    value={bbox.crs ?? ""}
                    onChange={(value) =>
                      setConstraintFilter({
                        ...bbox,
                        crs: value === "" ? undefined : value,
                      })
                    }
                  >
                    <MenuItem value="">{t("constraint.defaultCrs")}</MenuItem>
                    {[...capabilities.bboxCrs].map((crs) => (
                      <MenuItem key={crs} value={crs}>
                        {crs}
                      </MenuItem>
                    ))}
                  </SelectField>
                )}
              </>
            )}
          </>
        )}
        {language === "CQL_TEXT" && (
          <TextField
            size="small"
            label={t("fields.cqlText")}
            value={
              query.constraint?.language === "CQL_TEXT"
                ? query.constraint.text
                : ""
            }
            onChange={(event) =>
              patch({
                constraint: { language: "CQL_TEXT", text: event.target.value },
                constraintLanguage: "CQL_TEXT",
              })
            }
          />
        )}
      </Stack>
    );
  };

  const renderFields = () => {
    switch (query.operation) {
      case "GetCapabilities":
        return null;
      case "DescribeRecord":
        return (
          <>
            <SelectField
              label={t("fields.typeNames")}
              value={query.typeNames ?? ""}
              onChange={(value) =>
                patch({
                  typeNames:
                    value === "" ? undefined : (value as CswQuery["typeNames"]),
                })
              }
            >
              <MenuItem value="">{t("constraint.none")}</MenuItem>
              {RECORD_TYPE_NAMES.map((name) => (
                <MenuItem key={name} value={name}>
                  {name}
                </MenuItem>
              ))}
            </SelectField>
            <TextField
              size="small"
              label={t("fields.outputFormat")}
              value={query.outputFormat ?? "application/xml"}
              onChange={(event) =>
                patch({ outputFormat: event.target.value })
              }
            />
          </>
        );
      case "GetRecords":
        return renderGetRecords();
      case "GetRecordById":
        return (
          <>
            <TextField
              size="small"
              label={t("fields.ids")}
              value={(query.ids ?? []).join(", ")}
              onChange={(event) =>
                patch({
                  ids: event.target.value
                    .split(/[,\s]+/)
                    .map((id) => id.trim())
                    .filter((id) => id !== ""),
                })
              }
            />
            <SelectField
              label={t("fields.outputSchema")}
              value={query.outputSchema ?? ISO_OUTPUT_SCHEMA}
              onChange={(value) => patch({ outputSchema: value })}
            >
              <MenuItem value={ISO_OUTPUT_SCHEMA}>ISO 19139</MenuItem>
              <MenuItem value={CORE_OUTPUT_SCHEMA}>CSW core</MenuItem>
            </SelectField>
            <SelectField
              label={t("fields.elementSetName")}
              value={query.elementSetName ?? "full"}
              onChange={(value) =>
                patch({ elementSetName: value as CswQuery["elementSetName"] })
              }
            >
              {ELEMENT_SET_NAMES.map((name) => (
                <MenuItem key={name} value={name}>
                  {name}
                </MenuItem>
              ))}
            </SelectField>
          </>
        );
      case "GetDomain": {
        const advertised =
          advertisedValues(capabilities, "GetDomain", "ParameterName");
        return (
          <>
            {advertised ? (
              <SelectField
                label={t("fields.parameterName")}
                value={query.domain?.parameterName ?? ""}
                onChange={(value) =>
                  patch({ domain: { ...query.domain, parameterName: value } })
                }
              >
                {[...advertised].map((name) => (
                  <MenuItem key={name} value={name}>
                    {name}
                  </MenuItem>
                ))}
              </SelectField>
            ) : (
              <TextField
                size="small"
                label={t("fields.parameterName")}
                value={query.domain?.parameterName ?? ""}
                onChange={(event) =>
                  patch({
                    domain: { ...query.domain, parameterName: event.target.value },
                  })
                }
              />
            )}
            {queryables.length > 0 && (
              <SelectField
                label={t("fields.propertyName")}
                value={query.domain?.propertyName ?? ""}
                onChange={(value) =>
                  patch({
                    domain: {
                      parameterName: query.domain?.parameterName ?? "",
                      propertyName: value === "" ? undefined : value,
                    },
                  })
                }
              >
                <MenuItem value="">{t("constraint.none")}</MenuItem>
                {queryables.map((property) => (
                  <MenuItem key={property} value={property}>
                    {property}
                  </MenuItem>
                ))}
              </SelectField>
            )}
          </>
        );
      }
    }
  };

  return (
    <Box sx={{ p: 1 }}>
      <Stack direction="row" useFlexGap spacing={0.5} sx={{ mb: 1, flexWrap: "wrap" }}>
        {PRESET_IDS.map((id) => (
          <Chip
            key={id}
            size="small"
            label={t(`presets.${id}`)}
            color={preset === id ? "primary" : "default"}
            variant={preset === id ? "filled" : "outlined"}
            onClick={() => applyPreset(id)}
          />
        ))}
      </Stack>
      <Stack direction="row" useFlexGap spacing={1} sx={{ mb: 1 }}>
        <SelectField
          label={t("fields.operation")}
          value={query.operation}
          onChange={(value) =>
            setOperation(value as CswQuery["operation"])
          }
        >
          {OPERATIONS.map((operation) => (
            <MenuItem key={operation} value={operation}>
              {operation}
            </MenuItem>
          ))}
        </SelectField>
        <SelectField
          label={t("fields.method")}
          value={query.method}
          onChange={(value) => setMethod(value as "GET" | "POST")}
        >
          {METHODS.map((method) => (
            <MenuItem key={method} value={method}>
              {method}
            </MenuItem>
          ))}
        </SelectField>
        <Button size="small" onClick={reset}>
          {t("reset")}
        </Button>
        <Stack direction="row" spacing={0.5} sx={{ alignItems: "center" }}>
          <Typography variant="body2">{t("rawMode")}</Typography>
          <Checkbox
            size="small"
            checked={rawMode}
            onChange={(event) => {
              setRawMode(event.target.checked);
              if (!event.target.checked) {
                setRawText("");
                setRawDirty(false);
              }
            }}
            slotProps={{ input: { "aria-label": t("rawMode") } }}
          />
        </Stack>
      </Stack>
      {notes.length > 0 && <Errors errors={notes} />}
      <Stack spacing={1} sx={{ mb: 1 }}>{renderFields()}</Stack>
      <Typography variant="subtitle2">{t("generated")}</Typography>
      {!generated.ok && <Errors errors={generated.errors} />}
      {generated.ok && !rawMode && (
        <Box
          component="pre"
          sx={{
            whiteSpace: "pre-wrap",
            wordBreak: "break-all",
            p: 1,
            bgcolor: "action.hover",
            fontSize: "0.8rem",
          }}
        >
          {generated.value}
        </Box>
      )}
      {rawMode && (
        <Stack spacing={0.5}>
          {outOfSync && (
            <Alert
              severity="warning"
              action={
                <Button
                  size="small"
                  onClick={() => {
                    setRawText(generatedText);
                    setRawDirty(false);
                  }}
                >
                  {t("rawSync")}
                </Button>
              }
            >
              {t("rawOutOfSync")}
            </Alert>
          )}
          <TextField
            multiline
            minRows={4}
            label={t("rawEdit")}
            value={rawDirty ? rawText : generatedText}
            onChange={(event) => {
              setRawText(event.target.value);
              setRawDirty(true);
            }}
            sx={{ fontFamily: "monospace" }}
          />
          {rawErrors.length > 0 && <Errors errors={rawErrors} />}
          <Box>
            <Button
              size="small"
              onClick={() => {
                setRawText(generatedText);
                setRawDirty(false);
              }}
            >
              {t("rawReset")}
            </Button>
          </Box>
        </Stack>
      )}
    </Box>
  );
};

export default CswRequestBuilder;
