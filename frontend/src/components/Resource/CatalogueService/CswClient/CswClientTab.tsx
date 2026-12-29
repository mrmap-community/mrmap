import { useCallback, useEffect, useRef, useState } from "react";
import {
  useGetOne,
  useNotify,
  useRecordContext,
  useTranslate,
  type RaRecord,
} from "react-admin";

import ContentCopyIcon from "@mui/icons-material/ContentCopy";
import SendIcon from "@mui/icons-material/Send";
import StopIcon from "@mui/icons-material/Stop";
import { Alert, Box, Button, Chip, Grid, Stack, Typography } from "@mui/material";

import CswResponseViewer from "../../Generic/CswClient/CswResponseViewer";
import {
  parseCswResponse,
  type CswHeader,
  type CswRecordSummary,
  type CswResponse,
  type CswResponseModel,
} from "../../Generic/CswClient/response";
import CswRequestBuilder, {
  type BuilderRequest,
  type BuilderSeed,
} from "../CswRequestBuilder/CswRequestBuilder";
import {
  CSW_VERSION,
  ISO_OUTPUT_SCHEMA,
  type CswQuery,
} from "../CswRequestBuilder/types";

/**
 * the catalogue client workspace of the show page (#1541): the request
 * builder of #1538 on the left, the response viewer of #1540 on the right,
 * and between them the explicit send which no part of either component
 * performs on its own. Nothing here sends by navigation, by editing the
 * form or by turning a page of another request: the answer shown is always
 * the answer of the request sent, and a page turned is a request the user
 * executes again.
 */

/** a request which left the browser and what came back from it */
interface SentPair {
  readonly request: BuilderRequest;
  readonly response: CswResponse | null;
  readonly model: CswResponseModel | null;
  readonly error: "network" | "timeout" | null;
}

const REQUEST_TIMEOUT_MS = 30000;

/** what to say about the last request when it has no response to show */
const sentErrorLabel = (
  sent: SentPair | null,
  t: (key: string) => string,
): string => {
  if (sent?.error === "timeout") {
    return t("timeout");
  }
  if (sent?.error === "network") {
    return t("networkError");
  }
  return t("noResponse");
};

/** the stored numbers of OGCOperationEnum and HttpMethodEnum behind the
 * JSON:API representation, which may also answer the labels themselves */
const OPERATION_VALUES: Record<CswQuery["operation"], number> = {
  GetCapabilities: 1,
  GetRecords: 50,
  DescribeRecord: 51,
  GetRecordById: 52,
  GetDomain: 53,
};

const rowMatches = (
  row: RaRecord,
  operation: CswQuery["operation"],
  method: "GET" | "POST",
): boolean =>
  (row.operation === OPERATION_VALUES[operation] ||
    row.operation === operation) &&
  (method === "GET" ? row.method === 1 || row.method === "Get" : row.method === 2 || row.method === "Post");

/** the request of a page of the sent one: the KVP parameter for GET, the
 * document attribute for POST, both on the request as it was actually sent */
const pageRequest = (request: BuilderRequest, start: number): BuilderRequest => {
  if (request.method === "GET") {
    const url = new URL(request.url);
    const name =
      [...url.searchParams.keys()].find(
        (key) => key.toLowerCase() === "startposition",
      ) ?? "startPosition";
    url.searchParams.set(name, String(start));
    return { ...request, url: url.toString() };
  }
  const document = new DOMParser().parseFromString(request.body ?? "", "text/xml");
  if (
    document.documentElement === null ||
    document.getElementsByTagName("parsererror").length > 0
  ) {
    return request;
  }
  if (document.documentElement.getAttribute("startPosition") === String(start)) {
    return request;
  }
  document.documentElement.setAttribute("startPosition", String(start));
  return { ...request, body: new XMLSerializer().serializeToString(document) };
};

/** closes the quoting, inserts one literal quote, reopens the quoting */
const SHELL_LITERAL_QUOTE = `'"'"'`;

/** a shell quoting which hands the URL or document to curl unaltered and
 * names no credentials, so the copied command is safe to paste */
const quoteForShell = (value: string): string =>
  `'${value.replaceAll("'", SHELL_LITERAL_QUOTE)}'`;

const curlOf = (request: BuilderRequest): string =>
  request.method === "GET"
    ? `curl ${quoteForShell(request.url)}`
    : `curl -X POST -H ${quoteForShell("Content-Type: application/xml")} --data-binary ${quoteForShell(request.body ?? "")} ${quoteForShell(request.url)}`;

const CswClientTab = () => {
  const record = useRecordContext();
  const translate = useTranslate();
  const notify = useNotify();
  const t = (key: string, options?: Record<string, unknown>): string =>
    translate(`cswClient.${key}`, options);

  const [latest, setLatest] = useState<BuilderRequest | null>(null);
  const [sent, setSent] = useState<SentPair | null>(null);
  const [pending, setPending] = useState(false);
  const [seed, setSeed] = useState<BuilderSeed | null>(null);

  const abortController = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const seedTokens = useRef(0);

  // the endpoint a request goes to is the registered operation URL row of
  // the catalogue, never a caller-supplied address; GetRecords on GET is
  // the row the harvesting itself uses
  const { data: catalogue } = useGetOne(
    "CatalogueService",
    {
      id: record?.id,
      meta: {
        jsonApiParams: {
          include: "operationUrls",
          "fields[CatalogueService]": "operation_urls",
          "fields[CatalogueServiceOperationUrl]": "url,method,operation",
        },
      },
    },
    { enabled: record?.id !== undefined },
  );
  const operationUrls: RaRecord[] = Array.isArray(catalogue?.operationUrls)
    ? (catalogue.operationUrls as RaRecord[])
    : [];
  const serviceUrl = String(
    operationUrls.find((row) => rowMatches(row, "GetRecords", "GET"))?.url ??
      operationUrls.find((row) => rowMatches(row, "GetRecordById", "GET"))?.url ??
      operationUrls.find((row) => rowMatches(row, "GetCapabilities", "GET"))?.url ??
      operationUrls[0]?.url ??
      "",
  );

  // the answer shown belongs to the catalogue it was requested of: another
  // catalogue opens as a fresh workspace, no request of the old one survives
  const recordId = record?.id;
  useEffect(
    () => () => {
      generation.current += 1;
      abortController.current?.abort();
      abortController.current = null;
      setPending(false);
      setSent(null);
      setLatest(null);
      setSeed(null);
    },
    [recordId],
  );

  const send = useCallback(async (request: BuilderRequest, start: number) => {
    const own = (generation.current += 1);
    const controller = new AbortController();
    abortController.current = controller;
    setPending(true);
    const started = Date.now();
    const page = pageRequest(request, start);
    let timedOut = false;
    const timer = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, REQUEST_TIMEOUT_MS);
    try {
      const answer = await fetch(page.url, {
        method: page.method,
        signal: controller.signal,
        credentials: "omit",
        ...(page.method === "POST" && {
          headers: { "Content-Type": "application/xml" },
          body: page.body ?? "",
        }),
      });
      const text = await answer.text();
      if (generation.current !== own) return;
      const headers: CswHeader[] = [];
      answer.headers.forEach((value, name) => headers.push({ name, value }));
      const contentType = answer.headers.get("content-type");
      const response: CswResponse = {
        text,
        transport: {
          status: answer.status,
          ...(answer.statusText !== "" && { statusText: answer.statusText }),
          durationMs: Date.now() - started,
          sizeBytes: new TextEncoder().encode(text).length,
          ...(contentType !== null && { contentType }),
          retrievedAt: new Date().toISOString(),
        },
        headers,
        requestStart: start,
      };
      setSent({
        request: page,
        response,
        model: parseCswResponse(text, start),
        error: null,
      });
    } catch {
      if (generation.current !== own) return;
      setSent({
        request: page,
        response: null,
        model: null,
        error: timedOut ? "timeout" : "network",
      });
    } finally {
      window.clearTimeout(timer);
      if (abortController.current === controller) {
        abortController.current = null;
        setPending(false);
      }
    }
  }, []);

  const cancel = useCallback(() => {
    // the cancelled request answers nothing: its pair is dropped, the last
    // completed one stays on the screen
    generation.current += 1;
    abortController.current?.abort();
    abortController.current = null;
    setPending(false);
  }, []);

  const handleRequestChange = useCallback(
    (request: BuilderRequest | null) => setLatest(request),
    [],
  );

  const handleSend = useCallback(() => {
    if (latest !== null && !pending) void send(latest, 1);
  }, [latest, pending, send]);

  // a page is the sent request with its position moved, executed explicitly;
  // it never rewrites what the builder currently shows
  const handleRequestPage = useCallback(
    (start: number) => {
      if (sent !== null && !pending) void send(sent.request, start);
    },
    [sent, pending, send],
  );

  // the viewer's detail ask seeds the builder with the record's identifier;
  // like every other request of this workspace it goes out on Send only
  const handleGetRecordById = useCallback(
    (summary: CswRecordSummary) => {
      const base = latest?.query ?? sent?.request.query;
      if (base === undefined || summary.documentId === undefined) return;
      seedTokens.current += 1;
      setSeed({
        token: seedTokens.current,
        query: {
          operation: "GetRecordById",
          method: base.method,
          version: CSW_VERSION,
          outputSchema: ISO_OUTPUT_SCHEMA,
          elementSetName: "full",
          ids: [summary.documentId],
        },
      });
    },
    [latest, sent],
  );

  const copy = useCallback(
    async (value: string) => {
      try {
        await navigator.clipboard.writeText(value);
        notify(t("copyDone"), { type: "success" });
      } catch {
        notify(t("copyFailed"), { type: "warning" });
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [notify],
  );

  // edits which never went out are named as such: the answer on the screen
  // belongs to the request sent, not to what the form shows meanwhile
  const unsentChanges =
    !pending &&
    sent !== null &&
    latest !== null &&
    JSON.stringify(latest) !== JSON.stringify(sent.request);

  return (
    <Stack spacing={2} sx={{ p: 2 }}>
      <Stack
        direction={{ xs: "column", md: "row" }}
        spacing={1}
        sx={{ alignItems: { xs: "stretch", md: "center" } }}
      >
        <Button
          variant="contained"
          startIcon={<SendIcon />}
          disabled={latest === null || pending}
          onClick={handleSend}
        >
          {t("send")}
        </Button>
        <Button
          startIcon={<StopIcon />}
          disabled={!pending}
          onClick={cancel}
        >
          {t("cancel")}
        </Button>
        {unsentChanges && (
          <Chip size="small" color="warning" label={t("unsentChanges")} />
        )}
        {pending && (
          <Chip size="small" color="info" label={t("pendingRequest")} />
        )}
        <Box sx={{ flex: 1 }} />
        <Button
          size="small"
          startIcon={<ContentCopyIcon />}
          disabled={latest === null || latest.method !== "GET"}
          onClick={() => latest !== null && void copy(latest.url)}
        >
          {t("copyUrl")}
        </Button>
        <Button
          size="small"
          startIcon={<ContentCopyIcon />}
          disabled={latest === null}
          onClick={() => latest !== null && void copy(curlOf(latest))}
        >
          {t("copyCurl")}
        </Button>
      </Stack>
      {serviceUrl === "" && (
        <Alert severity="warning">{t("noUrl")}</Alert>
      )}
      <Grid container spacing={2}>
        <Grid size={{ xs: 12, md: 6 }}>
          <CswRequestBuilder
            serviceUrl={serviceUrl}
            onRequestChange={handleRequestChange}
            seed={seed ?? undefined}
          />
        </Grid>
        <Grid size={{ xs: 12, md: 6 }}>
          <Stack spacing={1}>
            <Typography variant="subtitle2">{t("liveSource")}</Typography>
            {sent?.response !== null && sent?.response !== undefined ? (
              <>
                <Typography variant="body2" color="text.secondary">
                  {t("receivedAt", {
                    at: new Date(
                      sent.response.transport.retrievedAt,
                    ).toLocaleString(),
                    status: sent.response.transport.status,
                  })}
                </Typography>
                <CswResponseViewer
                  response={sent.response}
                  model={sent.model ?? undefined}
                  busy={pending}
                  onRequestPage={handleRequestPage}
                  onGetRecordById={handleGetRecordById}
                />
              </>
            ) : (
              <Typography variant="body2" color="text.secondary">
                {sentErrorLabel(sent, t)}
              </Typography>
            )}
          </Stack>
        </Grid>
      </Grid>
    </Stack>
  );
};

export default CswClientTab;
