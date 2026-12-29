import type { ServiceProtocol } from "./ServiceDetailsCard";

import { prepareGetCapabilititesUrl } from "../../../../ows-lib/OwsContext/utils";

export const capabilitiesUrl = (
  record: Record<string, unknown> | undefined,
  protocol: ServiceProtocol,
  version?: string,
): string | undefined => {
  const urls = record?.operationUrls;
  if (!Array.isArray(urls)) return undefined;
  const endpoint = urls.find(
    (url) => (url?.operation === 1 || url?.operation === "GetCapabilities") &&
      (url?.method === 1 || url?.method === "Get"),
  );
  if (typeof endpoint?.url !== "string") return undefined;
  try {
    return prepareGetCapabilititesUrl(endpoint.url, protocol, version).href;
  } catch {
    return undefined;
  }
};
