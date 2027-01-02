import { useQuery } from "@tanstack/react-query";

import {
  API_BASE_URL,
  useHttpClientContext,
} from "../../../../../context/HttpClientContext";
import useOperation from "../../../../../jsonapi/hooks/useOperation";

export type Protocol = "WMS" | "WFS" | "CSW";
export const serviceResource = {
  WMS: "WebMapService",
  WFS: "WebFeatureService",
  CSW: "CatalogueService",
};
export interface PreviewLink {
  protocol: "WMS" | "WFS";
  serviceId: string;
  selection: string;
  title: string;
}
export interface LiveRecord {
  identifier: string;
  title?: string;
  abstract?: string;
  extent: number[] | null;
  previews: PreviewLink[];
}
export interface PreviewResult {
  source?: string;
  fetchedAt?: string;
  records?: LiveRecord[];
  start?: number;
  next?: number;
  matched?: number;
  pageSize?: number;
}

export class PreviewFailure extends Error {
  constructor(public code: string) {
    super(code);
  }
}

/**
 * Requests the backend proxy operation of a service and normalizes its answer.
 *
 * Only the catalogue preview is built on it: the backend asks the upstream CSW and paginates
 * the records of the answer, which the browser cannot do for a record based search interface.
 * The live previews of layers and feature types are not asked here: the browser builds them
 * from the capabilities document the api generates for every element, the way the map viewer
 * itself renders a service.
 */
export const usePreview = (
  protocol: Protocol,
  id: string,
  params: Record<string, string | number>,
  enabled = true,
) => {
  const { api } = useHttpClientContext();
  const operationId = `preview_${serviceResource[protocol]}`;
  const operation = useOperation(operationId);
  const query = useQuery<PreviewResult, PreviewFailure>({
    queryKey: ["livePreview", protocol, id, params],
    enabled: enabled && Boolean(api && operation),
    retry: false,
    gcTime: 0,
    staleTime: 0,
    queryFn: async ({ signal }) => {
      // Debounce rapid page changes and cancel the timer with obsolete work.
      await new Promise<void>((resolve, reject) => {
        const timer = setTimeout(() => {
          signal.removeEventListener("abort", cancel);
          resolve();
        }, 250);
        const cancel = () => {
          clearTimeout(timer);
          reject(new DOMException("Aborted", "AbortError"));
        };
        signal.addEventListener("abort", cancel, { once: true });
      });
      if (!api || signal.aborted)
        throw new DOMException("Aborted", "AbortError");
      const config = api.getAxiosConfigForOperation(operationId, [
        { id, ...params },
        undefined,
        { signal },
      ]);
      const endpoint = new URL(
        config.url ?? "",
        config.baseURL ?? API_BASE_URL,
      );
      if (endpoint.origin !== new URL(API_BASE_URL).origin)
        throw new PreviewFailure("denied");
      // same-origin of the guard above, so the browser session's cookie is
      // already on this request (#835) - a header would only re-introduce a
      // credential JavaScript has to hold for it
      config.headers = {
        Accept: "application/json",
      };
      try {
        const response = await api.client.request<PreviewResult>(config);
        if (signal.aborted) throw new DOMException("Aborted", "AbortError");
        return response.data;
      } catch (error) {
        if (signal.aborted) throw error;
        const response = (
          error as { response?: { status?: number; data?: { error?: string } } }
        ).response;
        throw new PreviewFailure(
          response?.data?.error ??
            (response?.status === 403 || response?.status === 401
              ? "denied"
              : "unavailable"),
        );
      }
    },
  });
  return { ...query, supported: Boolean(operation) };
};
