import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslate, type RaRecord } from "react-admin";

import { Box, Button, Stack } from "@mui/material";

import { API_BASE_URL } from "../../../../context/HttpClientContext";
import { isRenderableResource } from "../../../../ows-lib/OwsContext/capabilities";
import { prepareGetCapabilititesUrl } from "../../../../ows-lib/OwsContext/utils";
import { useOwsContextBase } from "../../../../react-ows-lib/ContextProvider/OwsContextBase";
import MapPreview from "../../../MapViewer/MapPreview";
import {
  MapViewerBase,
} from "../../../MapViewer/MapViewerBase";
import { PreviewImage } from "./ServicePreviewImage";
import { activateService, coverageExtent, isResource } from "./singleLayerContext";

/**
 * The thumbnail of a service drawn by the browser: the same map the live preview of an element
 * uses, fed by the capabilities document the api generates for the whole service out of the
 * registry. The document answers the operations of a service it secures camouflaged (see
 * singleLayerContext), so the thumbnail of a secured service asks the mrmap security proxy with
 * the session of the browser and never learns the stored credentials; a service which is not
 * secured is answered at its upstream origin.
 *
 * Nothing is rendered and no request is made when the document advertises nothing the viewer can
 * draw — a feature type answered only as GML has no thumbnail, which the placeholder says instead
 * of a conversion the browser cannot do.
 */

/** the GetCapabilities operation url of a service, however the api coded it */
const isGetCapabilitiesUrl = (opUrl: RaRecord) =>
  (opUrl.method === 1 || opUrl.method === "Get") &&
  (opUrl.operation === 1 || opUrl.operation === "GetCapabilities");

/**
 * The document of the whole service: the secured capabilities file for a web map service and the
 * wfs proxy of the api for a web feature service, exactly the chain the map viewer button of the
 * card opens with, falling back to the GetCapabilities operation url stored for the service.
 */
const serviceDocument = (
  service: RaRecord,
  protocol: "WMS" | "WFS",
): string | undefined => {
  const stored =
    (protocol === "WMS"
      ? (service.xmlBackupFileSecured ?? service.xml_backup_file_secured)
      : undefined) ??
    (protocol === "WFS" && service.id !== undefined
      ? // the wfs proxy answers the document of every service, secured or not, out of the
        // registry
        `/mrmap-proxy/wfs/${String(service.id)}?SERVICE=WFS&REQUEST=GetCapabilities&VERSION=2.0.0`
      : undefined) ??
    (Array.isArray(service.operationUrls)
      ? service.operationUrls.find(isGetCapabilitiesUrl)?.url
      : undefined);
  if (typeof stored !== "string" || stored.trim().length === 0) return undefined;
  try {
    return prepareGetCapabilititesUrl(
      new URL(stored, API_BASE_URL).href,
      protocol,
    ).href;
  } catch {
    return undefined;
  }
};

const ServiceThumbnail = ({
  service,
  protocol,
}: {
  service: RaRecord;
  protocol: "WMS" | "WFS";
}): ReactNode => {
  const translate = useTranslate();
  const { addServiceByUrl, isLoading, errorMessage, owsContext } =
    useOwsContextBase();
  const [attempt, setAttempt] = useState(0);
  const [requested, setRequested] = useState(false);

  const href = useMemo(() => serviceDocument(service, protocol), [service, protocol]);
  const stored = useMemo(() => coverageExtent(service), [service]);

  useEffect(() => {
    if (href === undefined) return;
    setRequested(true);
    addServiceByUrl(href, undefined, activateService(href, service));
    // the record object changes on every refetch of the list while its document stays the same;
    // only a different document — or the deliberate retry — asks the api again
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [href, addServiceByUrl, attempt]);

  const alt = translate("serviceShow.preview", {
    title: service.title ?? String(service.id),
  });

  if (href === undefined) {
    return (
      <PreviewImage alt={alt} unavailableLabel={translate("serviceShow.previewNotAdvertised")} />
    );
  }
  if (isLoading || !requested) {
    return (
      <PreviewImage
        alt={alt}
        pending
        loadingLabel={translate("serviceShow.previewLoading")}
      />
    );
  }
  if (errorMessage !== undefined) {
    return (
      <Stack spacing={0.5} sx={{ alignItems: "flex-start" }}>
        <PreviewImage alt={alt} unavailableLabel={translate("serviceShow.previewUnavailable")} />
        <Button size="small" onClick={() => setAttempt((value) => value + 1)}>
          {translate("ra.action.retry")}
        </Button>
      </Stack>
    );
  }
  const active = owsContext.getActiveFeatures().filter(isResource);
  if (active.length === 0 || !active.some(isRenderableResource)) {
    // the document arrived but asks for nothing the viewer draws: no layer or feature type at
    // all, or only ones without a GetMap or a GeoJSON GetFeature answer
    return (
      <PreviewImage alt={alt} unavailableLabel={translate("serviceShow.previewNotAdvertised")} />
    );
  }
  return (
    <Box
      aria-label={alt}
      sx={{
        position: "relative",
        width: { xs: "100%", sm: 160 },
        height: 200,
        flexShrink: 0,
        borderRadius: 1,
        overflow: "hidden",
        bgcolor: "action.hover",
      }}
    >
      <MapViewerBase previewExtent={stored ?? undefined}>
        <MapPreview height={"100%"} />
      </MapViewerBase>
    </Box>
  );
};

export default ServiceThumbnail;
