import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useTranslate, type RaRecord } from "react-admin";

import { Box, Button, Stack } from "@mui/material";

import { isRenderableResource } from "../../../../ows-lib/OwsContext/capabilities";
import { useOwsContextBase } from "../../../../react-ows-lib/ContextProvider/OwsContextBase";
import MapPreview from "../../../MapViewer/MapPreview";
import {
  MapViewerBase,
} from "../../../MapViewer/MapViewerBase";
import { PreviewImage } from "./ServicePreviewImage";
import { activateService, coverageExtent, isResource } from "./singleLayerContext";

const ServiceThumbnail = ({
  service,
  href,
  proxy,
  protocol,
  alt,
}: {
  alt: string;
  service: RaRecord;
  href?: string;
  proxy: boolean;
  protocol: "WMS" | "WFS";
}): ReactNode => {
  const translate = useTranslate();
  const { addServiceByUrl, isLoading, errorMessage, owsContext } =
    useOwsContextBase();
  const [attempt, setAttempt] = useState(0);
  const [requested, setRequested] = useState(false);

  const stored = useMemo(() => coverageExtent(service), [service]);

  useEffect(() => {
    if (href === undefined) return;
    setRequested(true);
    addServiceByUrl(href, undefined, activateService(href, service, proxy));
    // the record object changes on every refetch of the list while its document stays the same;
    // only a different document — or the deliberate retry — asks the api again
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [href, proxy, addServiceByUrl, attempt]);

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
        <MapPreview height="100%" wfsThumbnail={protocol === "WFS"} />
      </MapViewerBase>
    </Box>
  );
};

export default ServiceThumbnail;
