import { useState } from "react";
import { useRecordContext, useTranslate } from "react-admin";

import { Box, Skeleton, Typography, type SxProps, type Theme } from "@mui/material";

import { OwsContextBase } from "../../../../react-ows-lib/ContextProvider/OwsContextBase";
import ServiceThumbnail from "./ServiceThumbnail";

export const PreviewImage = ({
  src,
  alt,
  pending = false,
  loadingLabel,
  unavailableLabel,
  containerSx,
  imageSx,
}: {
  src?: string;
  alt: string;
  pending?: boolean;
  loadingLabel?: string;
  unavailableLabel?: string;
  containerSx?: SxProps<Theme>;
  imageSx?: SxProps<Theme>;
}) => {
  const translate = useTranslate();
  const [status, setStatus] = useState<"loading" | "loaded" | "error">(
    "loading",
  );
  const loading = pending || (Boolean(src) && status === "loading");

  return (
    <Box
      aria-busy={loading}
      sx={[{
        position: "relative",
        width: { xs: "100%", sm: 160 },
        height: 200,
        flexShrink: 0,
        borderRadius: 1,
        overflow: "hidden",
        bgcolor: "action.hover",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
      }, ...(Array.isArray(containerSx) ? containerSx : [containerSx ?? {}])]}
    >
      {(!src && !pending) || status === "error" ? (
        <Typography
          variant="body2"
          color="text.secondary"
          role="status"
          sx={{ px: 2, textAlign: "center" }}
        >
          {unavailableLabel ?? translate("serviceShow.previewUnavailable")}
        </Typography>
      ) : (
        <>
          {loading && (
            <Skeleton
              variant="rectangular"
              width="100%"
              height="100%"
              role="status"
              aria-label={loadingLabel ?? translate("serviceShow.previewLoading")}
              sx={{ position: "absolute", inset: 0 }}
            />
          )}
          {src && (
            <Box
              component="img"
              src={src}
              alt={alt}
              onLoad={() => setStatus("loaded")}
              onError={() => setStatus("error")}
              sx={[{
                display: "block",
                width: "100%",
                height: "100%",
                objectFit: "contain",
                visibility: loading ? "hidden" : "visible",
              }, ...(Array.isArray(imageSx) ? imageSx : [imageSx ?? {}])]}
            />
          )}
        </>
      )}
    </Box>
  );
};

/**
 * The thumbnail of a web map or web feature service: the browser draws it from the capabilities
 * document the api generates for the service, the way the map viewer itself renders it (#2311).
 * The api answers no image for a service any more; what the viewer cannot draw — a service whose
 * document is not reachable, or which advertises no renderable operation — the placeholder says.
 */
const ServicePreviewImage = ({
  protocol,
}: {
  protocol?: "WMS" | "WFS";
}) => {
  const record = useRecordContext();
  if (!record || (protocol !== "WMS" && protocol !== "WFS")) return null;

  return (
    <OwsContextBase key={`${protocol}:${String(record.id)}`}>
      <ServiceThumbnail service={record} protocol={protocol} />
    </OwsContextBase>
  );
};

export default ServicePreviewImage;
