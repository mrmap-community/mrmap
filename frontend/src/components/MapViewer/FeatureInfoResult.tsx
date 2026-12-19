import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslate } from "react-admin";

import ExpandMore from "@mui/icons-material/ExpandMore";
import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Button,
  Link,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableRow,
  Typography,
} from "@mui/material";

import { propertyText } from "../Resource/Generic/ServiceShow/LivePreview/propertyText";

const parseIdentify = (text: string): unknown => {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
};

const entries = (value: unknown) =>
  value && typeof value === "object" && !Array.isArray(value)
    ? Object.entries(value as Record<string, unknown>)
    : [];

const identifyFeatures = (value: unknown) => {
  const features = (value as { features?: unknown })?.features;
  return Array.isArray(features) ? features : undefined;
};

/** Extract only text and table structure; upstream nodes never enter the live DOM. */
const readIdentifyHtml = (text: string) => {
  const document = new DOMParser().parseFromString(text, "text/html");
  document
    .querySelectorAll(
      "script, style, template, noscript, iframe, object, embed, svg, math, form",
    )
    .forEach((node) => node.remove());
  const tables = Array.from(document.querySelectorAll("table"), (table, tableIndex) => ({
    id: `t${tableIndex}`,
    caption: table.caption?.textContent?.trim(),
    rows: Array.from(table.rows, (row, rowIndex) =>
      Array.from(row.cells, (cell, cellIndex) => ({
        id: `t${tableIndex}r${rowIndex}c${cellIndex}`,
        text: cell.textContent?.trim() ?? "",
        header: cell.tagName === "TH",
      })),
    ).filter((row) => row.some((cell) => cell.text)),
  })).filter((table) => table.rows.length > 0);
  document.querySelectorAll("table").forEach((node) => node.remove());
  document.body
    .querySelectorAll("br, p, div, li, h1, h2, h3, h4, h5, h6")
    .forEach((node) => node.append("\n"));
  return { tables, text: document.body.textContent?.trim() ?? "" };
};

/** Presents service data as React text and tables, with the original available on demand. */
export const FeatureInfoResult = ({
  text,
  contentType,
  paginate = false,
}: {
  text: string;
  contentType: string;
  paginate?: boolean;
}) => {
  const translate = useTranslate();
  const [featureIndex, setFeatureIndex] = useState(0);
  useEffect(() => setFeatureIndex(0), [text]);
  const [url, setUrl] = useState<string>();
  useEffect(() => {
    const next = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    setUrl(next);
    return () => URL.revokeObjectURL(next);
  }, [text]);
  const mediaType = contentType.split(";")[0].trim().toLowerCase();
  const html = useMemo(
    () =>
      mediaType === "text/html" || mediaType === "application/xhtml+xml"
        ? readIdentifyHtml(text)
        : undefined,
    [mediaType, text],
  );
  const parsed =
    mediaType === "application/json" || mediaType === "application/geo+json"
      ? parseIdentify(text)
      : undefined;
  const features = parsed === undefined ? undefined : identifyFeatures(parsed);

  let result: ReactNode;
  if (html) {
    result = (
      <>
        {!html.tables.length && !html.text && (
          <Typography variant="body2" color="text.secondary">
            {translate("livePreview.noFeatures")}
          </Typography>
        )}
        {html.text && (
          <Typography
            variant="body2"
            sx={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
          >
            {html.text}
          </Typography>
        )}
        {html.tables.map((table) => (
          <TableContainer key={table.id} sx={{ maxHeight: 300 }}>
            <Table
              size="small"
              sx={{
                "& td, & th": {
                  verticalAlign: "top",
                  minWidth: 100,
                  maxWidth: 280,
                  overflowWrap: "anywhere",
                },
              }}
            >
              {table.caption && (
                <caption style={{ captionSide: "top" }}>
                  {table.caption}
                </caption>
              )}
              <TableBody>
                {table.rows.map((row) => (
                  <TableRow key={row[0].id}>
                    {row.map((cell) => (
                      <TableCell
                        key={cell.id}
                        component={cell.header ? "th" : "td"}
                        sx={
                          cell.header
                            ? { fontWeight: "bold", bgcolor: "action.hover" }
                            : undefined
                        }
                      >
                        {cell.text}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
        ))}
      </>
    );
  } else if (features) {
    result =
      features.length === 0 ? (
        <Typography variant="body2" color="text.secondary">
          {translate("livePreview.noFeatures")}
        </Typography>
      ) : (
        <Stack spacing={1}>
          {paginate && (
            <Stack direction="row" sx={{ alignItems: "center" }} spacing={1}>
              <Typography variant="caption" sx={{ flex: 1 }}>
                {translate("viewerFeatureInfo.featurePage", {
                  current: Math.min(featureIndex + 1, features.length),
                  total: features.length,
                })}
              </Typography>
              <Button
                size="small"
                disabled={featureIndex === 0}
                onClick={() => setFeatureIndex((index) => index - 1)}
                aria-label={translate("ra.navigation.previous")}
              >
                ‹
              </Button>
              <Button
                size="small"
                disabled={featureIndex >= features.length - 1}
                onClick={() => setFeatureIndex((index) => index + 1)}
                aria-label={translate("ra.navigation.next")}
              >
                ›
              </Button>
            </Stack>
          )}
          {(paginate
            ? features.slice(featureIndex, featureIndex + 1)
            : features
          ).map((feature) => (
            <Stack
              key={features.indexOf(feature)}
              sx={{
                border: paginate ? 0 : 1,
                borderColor: "divider",
                p: paginate ? 0 : 1,
              }}
            >
              {(entries((feature as { properties?: unknown })?.properties)
                .length
                ? entries((feature as { properties?: unknown }).properties)
                : entries(feature)
              ).map(([key, value]) => (
                <Typography
                  key={key}
                  component="div"
                  variant="body2"
                  sx={
                    paginate
                      ? {
                          display: "grid",
                          gridTemplateColumns:
                            "minmax(90px, .8fr) minmax(0, 1.2fr)",
                          gap: 1,
                          py: 1,
                          borderTop: 1,
                          borderColor: "divider",
                          overflowWrap: "anywhere",
                        }
                      : undefined
                  }
                >
                  {paginate ? (
                    <>
                      <span>{key}</span>
                      <span>{propertyText(value)}</span>
                    </>
                  ) : (
                    <>
                      {key}:{" "}
                      {propertyText(value)}
                    </>
                  )}
                </Typography>
              ))}
            </Stack>
          ))}
        </Stack>
      );
  } else {
    result = (
      <Typography
        component="pre"
        sx={{ whiteSpace: "pre-wrap", maxHeight: 200, overflow: "auto" }}
      >
        {parsed === undefined ? text : JSON.stringify(parsed, null, 2)}
      </Typography>
    );
  }

  return (
    <Stack spacing={1} sx={{ minWidth: 0, overflowWrap: "anywhere" }}>
      {result}
      <Accordion
        slotProps={{ transition: { unmountOnExit: true } }}
        disableGutters
        elevation={0}
        sx={{
          "&:before": { display: "none" },
          borderTop: 1,
          borderColor: "divider",
        }}
      >
        <AccordionSummary expandIcon={<ExpandMore />}>
          <Typography variant="body2">
            {translate("livePreview.rawResponse")}
          </Typography>
        </AccordionSummary>
        <AccordionDetails>
          {url && (
            <Link href={url} download="getfeatureinfo.txt">
              {translate("livePreview.featureInfo")}
            </Link>
          )}
          <Typography
            component="pre"
            sx={{
              fontFamily: "monospace",
              fontSize: "0.75rem",
              whiteSpace: "pre",
              maxHeight: 200,
              overflow: "auto",
            }}
          >
            {text}
          </Typography>
        </AccordionDetails>
      </Accordion>
    </Stack>
  );
};
