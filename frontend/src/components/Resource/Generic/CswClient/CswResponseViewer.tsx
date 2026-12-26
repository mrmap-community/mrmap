import type {
  CswRecordProfile,
  CswRecordSummary,
  CswResponse,
  CswResponseModel,
} from "./response";

import { useState } from "react";
import { useTranslate } from "react-admin";

import DownloadIcon from "@mui/icons-material/Download";
import NavigateBeforeIcon from "@mui/icons-material/NavigateBefore";
import NavigateNextIcon from "@mui/icons-material/NavigateNext";
import {
  Alert,
  Box,
  Button,
  Chip,
  LinearProgress,
  List,
  ListItem,
  ListItemText,
  Stack,
  Tab,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  Tabs,
  Tooltip,
  Typography,
} from "@mui/material";

import { formatXml } from "./formatXml";
import { PAGE_SIZE, nextPositionOf } from "./response";

const TABS = ["records", "formatted", "raw", "headers"] as const;
type TabId = (typeof TABS)[number];

/**
 * Header values whose content belongs to the transport, not to the screen:
 * credentials and session material of a catalogue are never rendered, only
 * named.
 */
const SENSITIVE_HEADER =
  /authorization|cookie|token|secret|api[-_]?key|proxy-|www-authenticate/i;
const HEADER_VALUE_LIMIT = 1000;

const truncateHeaderValue = (value: string): string =>
  value.length > HEADER_VALUE_LIMIT
    ? `${value.slice(0, HEADER_VALUE_LIMIT)} …`
    : value;

/** The record profile's translation key, so the row reads one flat label. */
const PROFILE_LABELS: Record<CswRecordProfile, string> = {
  iso19139: "cswClient.viewer.record.profile.iso",
  csw: "cswClient.viewer.record.profile.csw",
  unrecognized: "cswClient.viewer.record.profile.unknown",
};

const monospace = {
  component: "pre" as const,
  sx: {
    m: 0,
    p: 1,
    overflow: "auto",
    maxHeight: 480,
    bgcolor: "grey.100",
    fontFamily: "monospace",
    fontSize: "0.8rem",
    whiteSpace: "pre-wrap",
    wordBreak: "break-word",
  },
};

const KIB = 1024;
const MIB = KIB * 1024;

/** The transport's size figure in a unit which stays readable at 8 MiB; the
 * units are spelled as the monitoring inspector spells them. */
const formatBytes = (bytes: number): string => {
  if (bytes < KIB) return `${bytes} B`;
  if (bytes < MIB) return `${Math.round(bytes / KIB)} KB`;
  return `${(bytes / MIB).toFixed(1)} MB`;
};

/**
 * The extension of the downloaded file follows what the transport says
 * arrived: a gateway's HTML page is handed out as .html, never as an .xml
 * which the next tool would fail to read.
 */
const EXTENSIONS: Record<string, string> = {
  "application/xml": "xml",
  "text/xml": "xml",
  "application/gml+xml": "gml",
  "text/html": "html",
  "application/json": "json",
  "text/plain": "txt",
};

const extensionFor = (contentType?: string): string => {
  // no type at all means the blob is typed XML too, so the name says XML
  if (!contentType) return "xml";
  const type = contentType.split(";")[0].trim().toLowerCase();
  return EXTENSIONS[type] ?? "txt";
};

interface CswResponseViewerProps {
  /** the answered request, or `undefined` while it is still on its way */
  response?: CswResponse;
  /** the single parse pass of `response`, computed by the calling screen */
  model?: CswResponseModel;
  /** ask the caller for the page at this server-provided position */
  onRequestPage?: (start: number) => void;
  /** seed a GetRecordById request with this record — sending stays the curator's explicit act */
  onGetRecordById?: (record: CswRecordSummary) => void;
  /** a request is on its way; controls wait for it */
  busy?: boolean;
}

const statusColorOf = (status: number): "error" | "warning" | "success" => {
  if (status >= 500) {
    return "error";
  }
  if (status >= 400) {
    return "warning";
  }
  return "success";
};

const TransportSummary = ({
  transport,
}: {
  transport: CswResponse["transport"];
}) => {
  const translate = useTranslate();
  const statusColor = statusColorOf(transport.status);
  return (
    <Stack
      direction="row"
      spacing={1}
      useFlexGap
      sx={{ flexWrap: "wrap", alignItems: "center" }}
    >
      <Chip
        size="small"
        color={statusColor}
        label={`${translate("cswClient.viewer.status")}: ${transport.status}${
          transport.statusText ? ` ${transport.statusText}` : ""
        }`}
      />
      <Chip
        size="small"
        variant="outlined"
        label={`${translate("cswClient.viewer.duration")}: ${transport.durationMs} ms`}
      />
      <Chip
        size="small"
        variant="outlined"
        label={`${translate("cswClient.viewer.size")}: ${formatBytes(transport.sizeBytes)}`}
      />
      <Chip
        size="small"
        variant="outlined"
        label={`${translate("cswClient.viewer.contentType")}: ${
          transport.contentType ||
          translate("cswClient.viewer.contentTypeMissing")
        }`}
      />
      <Typography variant="caption" color="text.secondary">
        {translate("cswClient.viewer.retrievedAt")} {transport.retrievedAt}
      </Typography>
    </Stack>
  );
};

const ExceptionNotice = ({
  model,
}: {
  model: CswResponseModel & { kind: "exception" };
}) => {
  const translate = useTranslate();
  const { exception } = model;
  return (
    <Alert severity="error">
      <Stack spacing={0.5}>
        <Typography variant="subtitle2">
          {exception.reportType === "ExceptionReport"
            ? translate("cswClient.viewer.exception.report")
            : translate("cswClient.viewer.exception.serviceReport")}
        </Typography>
        {exception.exceptionCode && (
          <Typography variant="body2">
            {translate("cswClient.viewer.exception.code")}:{" "}
            {exception.exceptionCode}
          </Typography>
        )}
        {exception.locator && (
          <Typography variant="body2">
            {translate("cswClient.viewer.exception.locator")}:{" "}
            {exception.locator}
          </Typography>
        )}
        {exception.statusCode && (
          <Typography variant="body2">
            {translate("cswClient.viewer.exception.statusCode")}:{" "}
            {exception.statusCode}
          </Typography>
        )}
        {exception.message && (
          <Typography variant="body2">
            {translate("cswClient.viewer.exception.message")}:{" "}
            {exception.message}
          </Typography>
        )}
      </Stack>
    </Alert>
  );
};

/** The records of one answer, as text rows; the page's own lines are the
 * caller's, because only a `GetRecordsResponse` names paging numbers. */
const RecordList = ({
  records,
  onGetRecordById,
}: {
  records: CswRecordSummary[];
  onGetRecordById?: (record: CswRecordSummary) => void;
}) => {
  const translate = useTranslate();
  return (
    <List dense>
      {records.map((record, index) => (
        <ListItem
          key={`${record.documentId ?? "record"}-${index}`}
          disableGutters
          secondaryAction={
            onGetRecordById && (
              <Tooltip
                title={
                  record.documentId
                    ? translate("cswClient.viewer.record.getRecordByIdHint")
                    : translate("cswClient.viewer.record.noIdentifier")
                }
              >
                <span>
                  <Button
                    size="small"
                    disabled={!record.documentId}
                    onClick={() => onGetRecordById(record)}
                  >
                    {translate("cswClient.viewer.record.getRecordById")}
                  </Button>
                </span>
              </Tooltip>
            )
          }
        >
          <ListItemText
            primary={
              record.title ?? translate("cswClient.viewer.record.noTitle")
            }
            secondary={
              <>
                {translate("cswClient.viewer.record.documentId")}:{" "}
                {record.documentId ??
                  translate("cswClient.viewer.record.noIdentifier")}
                {" · "}
                {translate("cswClient.viewer.record.type")}:{" "}
                {record.type ?? translate("cswClient.viewer.unknown")}
                {" · "}
                {translate(PROFILE_LABELS[record.profile])}
              </>
            }
          />
        </ListItem>
      ))}
    </List>
  );
};

const RecordsTab = ({
  model,
  positions,
  onNext,
  onPrev,
  canPage,
  onGetRecordById,
}: {
  model: CswResponseModel;
  positions: number[];
  onNext: () => void;
  onPrev: () => void;
  canPage: boolean;
  onGetRecordById?: (record: CswRecordSummary) => void;
}) => {
  const translate = useTranslate();
  switch (model.kind) {
    case "records": {
      // a GetRecordById answer names no paging attributes at all, so the viewer
      // says no catalogue number for it and offers no page to turn
      if (model.responseElement === "GetRecordByIdResponse") {
        return (
          <RecordList
            records={model.records}
            onGetRecordById={onGetRecordById}
          />
        );
      }
      const next = nextPositionOf(model);
      const pageLabel = translate("cswClient.viewer.recordsPage", {
        returned: model.paging.returned,
        matched: model.paging.matched,
      });
      const nextLabel =
        next === null
          ? translate("cswClient.viewer.nextNone")
          : translate("cswClient.viewer.nextPosition", { start: next });
      return (
        <Stack spacing={1}>
          <Typography variant="body2" color="text.secondary">
            {pageLabel}
          </Typography>
          <Typography variant="body2" color="text.secondary">
            {nextLabel}
          </Typography>
          <RecordList
            records={model.records}
            onGetRecordById={onGetRecordById}
          />
          <Stack direction="row" spacing={1}>
            <Button
              size="small"
              startIcon={<NavigateBeforeIcon />}
              disabled={!canPage || positions.length <= 1}
              onClick={onPrev}
            >
              {translate("cswClient.viewer.previous")}
            </Button>
            <Button
              size="small"
              endIcon={<NavigateNextIcon />}
              disabled={!canPage || next === null}
              onClick={onNext}
            >
              {translate("cswClient.viewer.next")}
            </Button>
          </Stack>
        </Stack>
      );
    }
    case "counted":
      return (
        <Alert severity="info">
          {translate("cswClient.viewer.counted")}{" "}
          <Typography
            component="span"
            variant="body2"
            sx={{ fontWeight: "bold" }}
          >
            {model.matched}
          </Typography>
        </Alert>
      );
    case "empty":
      return (
        <Alert severity="info">{translate("cswClient.viewer.empty")}</Alert>
      );
    case "exception":
      return <ExceptionNotice model={model} />;
    case "not-xml":
      return (
        <Alert severity="warning">
          {model.empty
            ? translate("cswClient.viewer.emptyBody")
            : translate("cswClient.viewer.notXml")}
        </Alert>
      );
    case "malformed":
      return (
        <Alert severity="error">
          {model.truncated
            ? translate("cswClient.viewer.malformedTruncated")
            : translate("cswClient.viewer.malformed")}{" "}
          <Typography component="span" variant="body2">
            {model.reason}
          </Typography>
        </Alert>
      );
    case "schema":
      return (
        <Alert severity="warning">
          {translate("cswClient.viewer.schemaRoot", { root: model.rootName })}
        </Alert>
      );
    case "limit":
      return (
        <Alert severity="error">
          {translate("cswClient.viewer.limit", { max: PAGE_SIZE })}
        </Alert>
      );
    default:
      return null;
  }
};

const HeadersTab = ({ response }: { response: CswResponse }) => {
  const translate = useTranslate();
  if (response.headers.length === 0) {
    return (
      <Typography variant="body2" color="text.secondary">
        {translate("cswClient.viewer.headers.empty")}
      </Typography>
    );
  }
  return (
    <Table size="small">
      <TableHead>
        <TableRow>
          <TableCell>{translate("cswClient.viewer.headers.name")}</TableCell>
          <TableCell>{translate("cswClient.viewer.headers.value")}</TableCell>
        </TableRow>
      </TableHead>
      <TableBody>
        {response.headers.map((header, index) => (
          <TableRow key={`${header.name}-${index}`}>
            <TableCell component="th" scope="row">
              {header.name}
            </TableCell>
            <TableCell>
              {SENSITIVE_HEADER.test(header.name)
                ? translate("cswClient.viewer.headers.redacted")
                : truncateHeaderValue(header.value)}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
};

/**
 * The CSW client's response inspection screen (#1540).
 *
 * Four tabs over one answered request: the parsed records with the page's
 * own numbers, a formatted reprint of the XML, the raw response exactly as it
 * arrived, and the transport's headers with credentials named but not shown.
 * Every number on the screen is the catalogue's or the transport's own — the
 * viewer computes no totals and assumes no stability between requests, and
 * the original text stays untouched: the download hands out exactly these
 * bytes through a throwaway object URL, and a truncated answer says so in
 * its own label. The screen receives everything through props; it sends no
 * request and stores nothing.
 */
const CswResponseViewer = ({
  response,
  model,
  onRequestPage,
  onGetRecordById,
  busy,
}: CswResponseViewerProps) => {
  const translate = useTranslate();
  const [tab, setTab] = useState<TabId>("records");
  const start = response?.requestStart ?? 1;
  const [positions, setPositions] = useState<number[]>([start]);
  const [lastStart, setLastStart] = useState(start);
  if (lastStart !== start) {
    setLastStart(start);
    if (start !== positions[positions.length - 1]) {
      // a page reached without this viewer's own paging starts the stack over
      setPositions([start]);
    }
  }
  if (!response || !model) {
    return (
      <Stack spacing={1}>
        <Typography variant="subtitle1">
          {translate("cswClient.viewer.title")}
        </Typography>
        <LinearProgress aria-label={translate("cswClient.viewer.loading")} />
        <Typography variant="body2" color="text.secondary">
          {translate("cswClient.viewer.loading")}
        </Typography>
      </Stack>
    );
  }
  const truncated = model.kind === "malformed" && model.truncated;
  const download = () => {
    const blob = new Blob([response.text], {
      type: response.transport.contentType || "application/xml",
    });
    const url = URL.createObjectURL(blob);
    const link = window.document.createElement("a");
    link.href = url;
    const extension = extensionFor(response.transport.contentType);
    link.download = truncated
      ? `csw-response-incomplete.${extension}`
      : `csw-response.${extension}`;
    window.document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };
  const formatted = tab === "formatted" ? formatXml(response.text) : null;
  const tabId = (id: TabId) => `csw-viewer-tab-${id}`;
  return (
    <Stack spacing={1}>
      <Stack
        direction="row"
        spacing={1}
        useFlexGap
        sx={{ alignItems: "center" }}
      >
        <Typography variant="subtitle1">
          {translate("cswClient.viewer.title")}
        </Typography>
        <Box sx={{ flexGrow: 1 }} />
        <Button
          size="small"
          startIcon={<DownloadIcon />}
          disabled={response.text === ""}
          onClick={download}
        >
          {truncated
            ? translate("cswClient.viewer.downloadIncomplete")
            : translate("cswClient.viewer.download")}
        </Button>
      </Stack>
      <TransportSummary transport={response.transport} />
      {model.kind === "exception" && response.transport.status < 400 && (
        <Typography variant="caption" color="text.secondary">
          {translate("cswClient.viewer.httpOkNote", {
            status: response.transport.status,
          })}
        </Typography>
      )}
      <Tabs
        value={tab}
        onChange={(_event, value: TabId) => setTab(value)}
        aria-label={translate("cswClient.viewer.title")}
      >
        {TABS.map((id) => (
          <Tab
            key={id}
            value={id}
            label={translate(`cswClient.viewer.tabs.${id}`)}
            id={tabId(id)}
            aria-controls={`csw-viewer-panel-${id}`}
          />
        ))}
      </Tabs>
      <Box
        role="tabpanel"
        id={`csw-viewer-panel-${tab}`}
        aria-labelledby={tabId(tab)}
      >
        {tab === "records" && (
          <RecordsTab
            model={model}
            positions={positions}
            canPage={!!onRequestPage && !busy}
            onNext={() => {
              const next = nextPositionOf(model);
              if (next === null) return;
              setPositions([...positions, next]);
              onRequestPage?.(next);
            }}
            onPrev={() => {
              if (positions.length <= 1) return;
              const target = positions[positions.length - 2];
              setPositions(positions.slice(0, -1));
              onRequestPage?.(target);
            }}
            onGetRecordById={onGetRecordById}
          />
        )}
        {tab === "formatted" &&
          (formatted !== null ? (
            <Typography variant="body2" {...monospace}>
              {formatted}
            </Typography>
          ) : (
            <Alert severity="warning">
              {translate("cswClient.viewer.formatted.unavailable")}
            </Alert>
          ))}
        {tab === "raw" && (
          <Typography variant="body2" {...monospace}>
            {response.text}
          </Typography>
        )}
        {tab === "headers" && <HeadersTab response={response} />}
      </Box>
    </Stack>
  );
};

export default CswResponseViewer;
