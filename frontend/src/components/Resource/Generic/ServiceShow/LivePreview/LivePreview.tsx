import type { OWSContext } from "../../../../../ows-lib/OwsContext/core";

import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useState,
} from "react";
import type { RaRecord } from "react-admin";
import {
  useGetList,
  useRecordContext,
  useTranslate,
} from "react-admin";
import { useNavigate } from "react-router-dom";

import ExpandMore from "@mui/icons-material/ExpandMore";
import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Alert,
  Button,
  LinearProgress,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from "@mui/material";

import { API_BASE_URL } from "../../../../../context/HttpClientContext";
import { unsupportedReasonLabel } from "../../../../../ows-lib/OwsContext/capabilities";
import {
  OwsContextBase,
  useOwsContextBase,
} from "../../../../../react-ows-lib/ContextProvider/OwsContextBase";
import MapPreview from "../../../../MapViewer/MapPreview";
import { MapViewerBase } from "../../../../MapViewer/MapViewerBase";
import { validExtent } from "../../../../MapViewer/utils";
import {
  activateElement,
  advertisedExtent,
  coverageExtent,
  elementCapabilitiesUrl,
  unsupportedOf,
} from "../singleLayerContext";
import PreviewMap from "./PreviewMap";
import {
  serviceResource,
  usePreview,
  type PreviewFailure,
  type PreviewLink,
  type PreviewResult,
  type Protocol,
} from "./usePreview";

/** Loading and error state of a preview or identify request, whatever it answers with. */
const PreviewStatus = ({
  query,
}: {
  query: {
    isFetching: boolean;
    error: PreviewFailure | null;
    refetch: () => void;
  };
}) => {
  const translate = useTranslate();
  return (
    <>
      {query.isFetching && (
        <LinearProgress aria-label={translate("livePreview.loading")} />
      )}
      {query.error && (
        <Alert
          severity="error"
          action={
            <Button onClick={() => query.refetch()}>
              {translate("ra.action.retry")}
            </Button>
          }
        >
          {translate(`livePreview.errors.${query.error.code}`, {
            _: translate("livePreview.errors.unavailable"),
          })}
        </Alert>
      )}
    </>
  );
};

/** States which service answered the preview and when it did. */
const PreviewSource = ({ result }: { result?: PreviewResult }) => {
  const translate = useTranslate();
  if (!result?.fetchedAt) return null;
  return (
    <Typography variant="caption" role="status">
      {translate("livePreview.source", {
        source: result.source,
        time: new Date(result.fetchedAt).toLocaleString(),
      })}
    </Typography>
  );
};

/**
 * The preview of one layer or feature type, asked by the service which owns it.
 *
 * The api answers a capabilities document for every element, generated out of the registry and
 * advertising that element alone. The preview appends this document to a context of its own and
 * lets the viewer render it: the same controls the full viewer mounts build the get map and the
 * get feature requests out of the operations the document advertises, ask them for the viewport
 * the map shows and report the attributes of the features the user clicks. A preview therefore
 * cannot drift away from the viewer it imitates, and mrmap answers nothing but the document
 * itself — which a secured service still answers camouflaged, so stored credentials and the
 * spatial rules of the requester stay on the server side of the proxy.
 */
const DataPreview = ({
  protocol,
  serviceId,
  initialSelection,
  onViewer,
}: {
  protocol: "WMS" | "WFS";
  serviceId: string;
  initialSelection?: string;
  onViewer?: (selection: string, extent?: number[]) => void;
}) => {
  const translate = useTranslate();
  const resource = protocol === "WMS" ? "Layer" : "FeatureType";
  const [selection, setSelection] = useState(initialSelection ?? "");
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const relatedResource = useMemo(
    () => ({ resource: serviceResource[protocol], id: serviceId }),
    [protocol, serviceId],
  );
  // the elements of the service, named and paged by the api: this list is what the
  // user chooses from, while the document of the chosen element makes the preview
  const choices = useGetList<RaRecord>(resource, {
    pagination: { page, perPage: 25 },
    sort: { field: "title", order: "ASC" },
    filter: search ? { search } : {},
    meta: { relatedResource },
  });
  // the chosen element alone, whatever page of the list it would be on: a linked
  // preview names its selection by identifier, and its record names the document
  const chosen = useGetList<RaRecord>(
    resource,
    {
      pagination: { page: 1, perPage: 1 },
      filter: { identifier: selection },
      meta: { relatedResource },
    },
    { enabled: Boolean(selection) },
  );
  const namedChoices = useMemo(
    () => choices.data?.filter((record) => record.identifier) ?? [],
    [choices.data],
  );
  const element = chosen.data?.[0];
  useEffect(() => {
    if (!selection && namedChoices[0])
      setSelection(String(namedChoices[0].identifier));
  }, [namedChoices, selection]);
  return (
    <Stack spacing={2}>
      <Typography variant="body2">
        {translate("livePreview.storedDiscovery")}
      </Typography>
      {choices.error && (
        <Alert
          severity="error"
          action={
            <Button onClick={() => choices.refetch()}>
              {translate("ra.action.retry")}
            </Button>
          }
        >
          {translate("livePreview.errors.discovery")}
        </Alert>
      )}
      {choices.isFetching && (
        <LinearProgress aria-label={translate("livePreview.loading")} />
      )}
      {!choices.isPending && !choices.error && choices.total === 0 && (
        <Alert severity="info">
          {translate("livePreview.emptySelections")}
        </Alert>
      )}
      <Stack direction={{ xs: "column", sm: "row" }} spacing={1}>
        <TextField
          size="small"
          label={translate("livePreview.search")}
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setPage(1);
          }}
        />
        <TextField
          select
          fullWidth
          size="small"
          label={translate(
            protocol === "WMS" ? "livePreview.layer" : "livePreview.featureType",
          )}
          value={selection}
          onChange={(event) => setSelection(event.target.value)}
        >
          <MenuItem value="">{translate("livePreview.select")}</MenuItem>
          {selection &&
            !namedChoices.some((record) => record.identifier === selection) && (
              <MenuItem value={selection}>{selection}</MenuItem>
            )}
          {namedChoices.map((record) => (
            <MenuItem key={record.id} value={String(record.identifier)}>
              {String(record.title || record.identifier)}
            </MenuItem>
          ))}
        </TextField>
        <Button
          disabled={page <= 1}
          onClick={() => setPage((value) => value - 1)}
        >
          {translate("ra.navigation.previous")}
        </Button>
        <Button
          disabled={page * 25 >= (choices.total ?? 0)}
          onClick={() => setPage((value) => value + 1)}
        >
          {translate("ra.navigation.next")}
        </Button>
      </Stack>
      {selection && !chosen.isPending && !element && (
        <Alert severity="warning">
          {translate("livePreview.errors.stale")}
        </Alert>
      )}
      {/* the document of one element is a state of its own, so the preview keeps a
          context provider of its own: the map the user has open next door is not
          touched by it and another element starts from an empty document instead of
          keeping the layers of the one before */}
      {element && (
        <OwsContextBase key={`${protocol}:${String(element.id)}`}>
          <PreviewOfElement
            element={element}
            onViewer={
              onViewer &&
              ((extent) => onViewer(selection, extent))
            }
          />
        </OwsContextBase>
      )}
    </Stack>
  );
};

/** The preview map of the element, fed by the document which advertises it alone. */
const PreviewOfElement = ({
  element,
  onViewer,
}: {
  element: RaRecord;
  onViewer?: (extent?: number[]) => void;
}) => {
  const translate = useTranslate();
  const { addServiceByUrl, isLoading, errorMessage, owsContext } =
    useOwsContextBase();
  const [attempt, setAttempt] = useState(0);

  const url = useMemo(() => elementCapabilitiesUrl(element), [element]);
  const stored = useMemo(() => coverageExtent(element), [element]);
  const href = url?.href;

  useEffect(() => {
    if (href === undefined) return;
    // the document of the registry answers the operations of a service it does not
    // secure at their upstream origin; the hook drops their unassigned credentials,
    // activates exactly the element the document was generated for and navigates to
    // the extent which is authoritative for it
    addServiceByUrl(href, undefined, activateElement(href, [element]));
  }, [href, element, addServiceByUrl, attempt]);

  if (url === undefined) {
    return (
      <Alert severity="warning">
        {translate("livePreview.errors.operation")}
      </Alert>
    );
  }

  // the area the map is navigated to: the document's own answer once it has arrived, which
  // ranks the stored extent of the element above the one the service states, and the stored
  // extent alone for as long as no document has arrived
  const active = owsContext.getActiveFeatures();
  const leaf = active.find((feature) => feature.children.length === 0);
  const area = leaf === undefined ? stored : advertisedExtent(leaf);
  const reasons = unsupportedOf(active);

  return (
    <Stack spacing={1}>
      {isLoading && (
        <LinearProgress aria-label={translate("livePreview.loading")} />
      )}
      {errorMessage !== undefined && (
        <Alert
          severity="error"
          action={
            <Button size="small" onClick={() => setAttempt((value) => value + 1)}>
              {translate("ra.action.retry")}
            </Button>
          }
        >
          {translate("livePreview.errors.unavailable")} {errorMessage}
        </Alert>
      )}
      {!isLoading && errorMessage === undefined && active.length === 0 && (
        <Alert severity="warning">
          {translate("livePreview.errors.notAdvertised")}
        </Alert>
      )}
      {reasons.length > 0 && (
        <Alert severity="warning">
          {translate("viewerUnsupported.resource")}{" "}
          {reasons
            .map((reason) => unsupportedReasonLabel(reason, translate))
            .join("; ")}
        </Alert>
      )}
      {onViewer && (
        <Button
          size="small"
          onClick={() => onViewer(area ?? undefined)}
          disabled={!validExtent(area)}
        >
          {translate("ra.action.mapviewer")}
        </Button>
      )}
      <MapViewerBase previewExtent={area}>
        <MapPreview />
      </MapViewerBase>
    </Stack>
  );
};

const CataloguePreview = ({ serviceId }: { serviceId: string }) => {
  const translate = useTranslate();
  const [positions, setPositions] = useState([1]);
  const [selected, setSelected] = useState(0);
  const [linked, setLinked] = useState<PreviewLink>();
  const start = positions[positions.length - 1];
  const query = usePreview("CSW", serviceId, { start });
  const records = query.data?.records ?? [];
  const record = records[selected];
  const changePage = (next: number[]) => {
    setPositions(next);
    setSelected(0);
    setLinked(undefined);
  };
  return (
    <Stack spacing={2}>
      {!query.supported && (
        <Alert severity="warning">
          {translate("livePreview.errors.operation")}
        </Alert>
      )}
      <Stack direction="row" spacing={1}>
        <Button disabled={query.isFetching} onClick={() => query.refetch()}>
          {translate("ra.action.refresh")}
        </Button>
        <Button
          disabled={positions.length <= 1 || query.isFetching}
          onClick={() => changePage(positions.slice(0, -1))}
        >
          {translate("ra.navigation.previous")}
        </Button>
        <Button
          disabled={!query.data?.next || query.isFetching}
          onClick={() => changePage([...positions, query.data!.next!])}
        >
          {translate("ra.navigation.next")}
        </Button>
      </Stack>
      <PreviewStatus query={query} />
      <PreviewSource result={query.data} />
      {query.data && (
        <Typography variant="body2">
          {translate("livePreview.pageScope", {
            start,
            count: records.length,
            total: query.data.matched,
          })}
        </Typography>
      )}
      {query.data && records.length === 0 && (
        <Alert severity="info">{translate("livePreview.emptyRecords")}</Alert>
      )}
      {records.length > 0 && (
        <TextField
          select
          size="small"
          label={translate("livePreview.record")}
          value={selected}
          onChange={(event) => {
            setSelected(Number(event.target.value));
            setLinked(undefined);
          }}
        >
          {records.map((item, index) => (
            <MenuItem key={`${item.identifier}-${index}`} value={index}>
              {item.title ||
                item.identifier ||
                translate("livePreview.untitled")}
            </MenuItem>
          ))}
        </TextField>
      )}
      {record && (
        <Stack spacing={1}>
          <Typography variant="subtitle2">{record.identifier}</Typography>
          <Typography>{record.abstract}</Typography>
          {!validExtent(record.extent) && (
            <Typography>{translate("livePreview.noCoverage")}</Typography>
          )}
          {record.previews.length === 0 && (
            <Typography>{translate("livePreview.noRegistered")}</Typography>
          )}
          {record.previews.map((link) => (
            <Button key={`${link.protocol}:${link.serviceId}:${link.selection}`} onClick={() => setLinked(link)}>
              {translate("livePreview.previewLinked", { title: link.title })}
            </Button>
          ))}
        </Stack>
      )}
      <PreviewMap
        records={records}
        selectedRecord={selected}
        onSelectRecord={(index) => {
          setSelected(index);
          setLinked(undefined);
        }}
        extent={record?.extent}
      />
      {linked && (
        <DataPreview
          key={`${linked.serviceId}-${linked.selection}`}
          protocol={linked.protocol}
          serviceId={linked.serviceId}
          initialSelection={linked.selection}
        />
      )}
    </Stack>
  );
};

/**
 * Marks the operations of the features below the new tree that serve exactly
 * the previewed layer as active.
 *
 * Nothing stamps an authentication id any more (#835): the operations of a
 * previewed service are delivered by this origin's security proxy, and a
 * request to this origin carries the browser session's cookie by itself. A
 * credential the viewer would have to attach by hand does not exist, and
 * advertising one which is absent would only make the viewer report the
 * operations as lacking credentials.
 */
const activateSelectedLayer = ({
  features,
  treeId,
  selection,
  wms,
}: {
  features: OWSContext["features"];
  treeId: number;
  selection: string;
  wms: boolean;
}) => {
  features
    .filter((feature) => feature.properties.folder?.startsWith(`/${treeId}`))
    .forEach((feature) => {
      const operation = wms
        ? feature.getWmsOperationByCode("GetMap")
        : feature.getWfsOperationByCode("GetFeature");
      if (!operation) return;
      const request = new URL(operation.href);
      const requested = [...request.searchParams.entries()].find(
        ([key]) => key.toLowerCase() === (wms ? "layers" : "typename"),
      )?.[1];
      const active = requested === selection;
      operation.active = active;
      feature.properties.active = active;
      feature.properties.offerings?.forEach((offering) =>
        offering.operations?.forEach((item) => {
          item.active = active;
        }),
      );
    });
};

const LivePreview = ({ protocol }: { protocol: Protocol }) => {
  const record = useRecordContext();
  const translate = useTranslate();
  const id = useId();
  const [expanded, setExpanded] = useState(false);
  const globalContext = useOwsContextBase();
  const navigate = useNavigate();
  // the viewer is handed the service through the security proxy: a registered service keeps its
  // stored credentials and its spatial security on the server side, because the camouflaged
  // operations of the delivered capabilities point back to this origin and the viewer will ask
  // the proxy, which bounds the requests, instead of the upstream service
  const transfer = useCallback(
    (selection: string, extent?: number[]) => {
      const wms = protocol === "WMS";
      const url = new URL(
        `/mrmap-proxy/${wms ? "wms" : "wfs"}/${record?.id}`,
        API_BASE_URL,
      );
      url.search = wms
        ? "SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0"
        : "SERVICE=WFS&REQUEST=GetCapabilities&VERSION=2.0.0";
      // The proxy answers on this very origin, so the viewer's requests carry
      // the browser session's cookie on their own (#835): no credential is
      // handed over, because there is none to hand over any more.
      const appendService = wms
        ? globalContext.addWMSByUrl
        : globalContext.addWFSByUrl;
      appendService(url.href, undefined, (context, treeId) => {
        activateSelectedLayer({
          features: context.features,
          treeId,
          selection,
          wms,
        });
        if (validExtent(extent)) {
          context.bbox = [...extent] as [number, number, number, number];
        }
        return context;
      });
      navigate("/viewer", { state: { previewExtent: extent } });
    },
    [
      protocol,
      record?.id,
      globalContext.addWMSByUrl,
      globalContext.addWFSByUrl,
      navigate,
    ],
  );
  if (!record) return null;
  return (
    <Accordion
      expanded={expanded}
      onChange={(_, value) => setExpanded(value)}
      sx={{ width: "100%" }}
    >
      <AccordionSummary
        expandIcon={<ExpandMore />}
        id={`${id}-summary`}
        aria-controls={`${id}-content`}
      >
        <Typography variant="h6">{translate("livePreview.title")}</Typography>
      </AccordionSummary>
      <AccordionDetails id={`${id}-content`}>
        {expanded && (
          <OwsContextBase key={`${protocol}:${record.id}`}>
            {protocol === "CSW" ? (
              <CataloguePreview serviceId={String(record.id)} />
            ) : (
              <DataPreview
                protocol={protocol}
                serviceId={String(record.id)}
                onViewer={transfer}
              />
            )}
          </OwsContextBase>
        )}
      </AccordionDetails>
    </Accordion>
  );
};

export default LivePreview;
