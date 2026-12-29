import { useState } from "react";
import { useGetOne, useRecordContext, useTranslate } from "react-admin";

import { Box, FormControlLabel, Skeleton, Stack, Switch, Typography, type SxProps, type Theme } from "@mui/material";

import { API_BASE_URL } from "../../../../context/HttpClientContext";
import { prepareGetCapabilititesUrl } from "../../../../ows-lib/OwsContext/utils";
import { OwsContextBase } from "../../../../react-ows-lib/ContextProvider/OwsContextBase";
import { capabilitiesUrl } from "./capabilitiesUrl";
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

const ServicePreviewImage = ({
  protocol,
  version,
}: {
  protocol?: "WMS" | "WFS";
  version?: string;
}) => {
  const record = useRecordContext();
  const translate = useTranslate();
  const [proxy, setProxy] = useState(false);
  const resource = protocol === "WFS" ? "WebFeatureService" : "WebMapService";
  // A selected list row has a sparse fieldset. Load its endpoints only when the preview needs them.
  const needsEndpoints = Boolean(record && protocol && !proxy && record.operationUrls === undefined);
  const endpoints = useGetOne(resource, {
    id: record?.id,
    meta: { jsonApiParams: {
      include: "operationUrls",
      [`fields[${resource}]`]: "operation_urls",
      [`fields[${resource}OperationUrl]`]: "method,operation,url",
    } },
  }, { enabled: needsEndpoints });
  if (!record || !protocol) return null;

  const alt = translate("serviceShow.preview", { title: record.title ?? String(record.id) });
  const remoteHref = capabilitiesUrl(needsEndpoints ? endpoints.data : record, protocol, version);
  const proxyUrl = protocol === "WFS"
    ? `/mrmap-proxy/wfs/${record.id}?VERSION=2.0.0`
    : record.xmlBackupFileSecured ?? record.xml_backup_file_secured;
  let href = remoteHref;
  if (proxy) {
    try {
      href = proxyUrl ? prepareGetCapabilititesUrl(new URL(proxyUrl, API_BASE_URL).href, protocol).href : undefined;
    } catch {
      href = undefined;
    }
  }

  return (
    <Stack spacing={0.5} sx={{ minWidth: 0 }}>
      {proxy && record.isActive === false ? (
        <PreviewImage alt={alt} unavailableLabel={translate("serviceShow.deactivated")} />
      ) : needsEndpoints && endpoints.isPending ? (
        <PreviewImage alt={alt} pending />
      ) : (
        <OwsContextBase key={`${protocol}:${record.id}:${proxy}:${href}`}>
          <ServiceThumbnail alt={alt} service={record} href={href} proxy={proxy} protocol={protocol} />
        </OwsContextBase>
      )}
      <FormControlLabel
        control={<Switch size="small" checked={proxy} onChange={(_, checked) => setProxy(checked)} />}
        label={translate("serviceShow.useProxy")}
      />
    </Stack>
  );
};

export default ServicePreviewImage;
