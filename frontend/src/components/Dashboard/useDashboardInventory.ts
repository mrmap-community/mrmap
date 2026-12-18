import type { InventoryCountSource, InventorySource } from "./dashboardInventory";
import type { DashboardPeriod } from "./dashboardStatistics";

import { useMemo } from "react";
import { useGetList, useResourceDefinition, type SortPayload } from "react-admin";

import { useDashboardStatistics } from "./useDashboardStatistics";

/** the seven inventory kinds of the dashboard, in the order the mockup answers them */
export const inventoryKpiResources = [
  "WebMapService",
  "Layer",
  "WebFeatureService",
  "FeatureType",
  "CatalogueService",
  "DatasetMetadataRecord",
  "ServiceMetadataRecord",
] as const;

/** the permanent filter of the list screens one resource declares for itself */
interface DeclaredListOptions {
  list?: { filter?: Record<string, unknown> };
}

/** The terms which decide which records the list screens of a resource answer:
 *  `options.list.filter` of its definition, which is what `ListGuesser` merges
 *  into every query of a list. A count which left them out would answer records
 *  the list of the resource keeps hidden - the update candidates of a service
 *  for instance - and the tiles, the donut and the charts of one screen would
 *  name different numbers for the very same kind. */
export const declaredListFilter = (
  options?: DeclaredListOptions
): Record<string, unknown> => options?.list?.filter ?? {};

/** A count is the answer of the screen, not of one card: the tile of a kind mounts
 *  with its own access check and therefore later than the donut and the charts,
 *  which ask the very same collection. The answer of the first read is what the
 *  others take, or the screen pays one request per card and the tile can name
 *  another number than the arc beside it. The refresh of the header invalidates
 *  the queries of the screen, so it is what asks the api again (#1814). */
const COUNT_STALE_MS = Infinity;

/** the params one count-only read of a resource is asked with */
export interface CountOnlyRead {
  pagination: { page: number; perPage: number };
  sort: SortPayload;
  filter: Record<string, unknown>;
  meta: { jsonApiParams: Record<string, string> };
  queryOptions: { staleTime: number };
}

/**
 * The one count-only read of a resource: its whole collection asked for a single
 * row of ids, ordered by the index of the api.
 *
 * The permanent filter of the list of the resource belongs to it, so no read of
 * the screen ever counts a record its own list would hide.
 */
export const countOnlyRead = (
  resource: string,
  listFilter: Record<string, unknown> = {}
): CountOnlyRead => ({
  pagination: { page: 1, perPage: 1 },
  sort: { field: "id", order: "ASC" },
  filter: listFilter,
  meta: { jsonApiParams: { [`fields[${resource}]`]: "id" } },
  queryOptions: { staleTime: COUNT_STALE_MS },
});

/**
 * The count of one resource, as the list screens of that resource count it.
 *
 * The tile of a kind (#1817), the arc of the donut and the lines and bars of the
 * inventory (#1820) and the activity chart (#1818) all mount this one read, which
 * is what lets them answer one another's number instead of one number per card.
 */
export const useInventoryCount = (resource: string, resources: string[]) => {
  const { options } = useResourceDefinition({ resource });
  const { queryOptions, ...params } = useMemo(
    () => countOnlyRead(resource, declaredListFilter(options)),
    [resource, options]
  );
  return useGetList(resource, params, {
    ...queryOptions,
    enabled: resources.includes(resource),
  });
};

const useInventorySource = (
  resource: string,
  resources: string[],
  period: DashboardPeriod,
): InventorySource => {
  const enabled = resources.includes(resource);
  const count = useInventoryCount(resource, resources);
  const statistics = useDashboardStatistics(resource, count, period, enabled);
  if (statistics.status !== "ready") return { resource, status: statistics.status };
  return { resource, status: "ready", days: statistics.days, count: count.total };
};

/**
 * The verified stock and the registered counts of every inventory kind.
 *
 * The three complementary charts of the dashboard (#1820) read their numbers
 * from mounts of this hook, which asks the same two queries per resource the
 * KPI cards (#1817) and the activity chart (#1818) ask: the count-only list of
 * the resource and the daily statistics of it. One screen therefore reads each
 * of them once, whatever it draws.
 */
export const useDashboardInventory = (
  resources: string[],
  period: DashboardPeriod,
): InventorySource[] => {
  const services = useInventorySource("WebMapService", resources, period);
  const layers = useInventorySource("Layer", resources, period);
  const features = useInventorySource("WebFeatureService", resources, period);
  const featureTypes = useInventorySource("FeatureType", resources, period);
  const catalogue = useInventorySource("CatalogueService", resources, period);
  const dataset = useInventorySource("DatasetMetadataRecord", resources, period);
  const records = useInventorySource("ServiceMetadataRecord", resources, period);
  return [services, layers, features, featureTypes, catalogue, dataset, records]
    .filter(source => resources.includes(source.resource));
};

const useInventoryCountSource = (
  resource: string,
  resources: string[],
): InventoryCountSource => {
  const { total, isPending, error } = useInventoryCount(resource, resources);
  if (!resources.includes(resource)) return { resource, status: "unsupported" };
  if (isPending) return { resource, status: "loading" };
  if (error) return { resource, status: "error" };
  if (total === undefined) return { resource, status: "partial" };
  return { resource, status: "ready", count: total };
};

/**
 * The registered counts of every inventory kind today.
 *
 * The donut answers an inventory, not a history: a resource without verified
 * statistics (#1817) still counts today, so this reads the count-only list of
 * each kind alone. Those are the very queries the KPI cards ask, which is why
 * the donut costs the screen nothing of its own.
 */
export const useDashboardCounts = (resources: string[]): InventoryCountSource[] => {
  const services = useInventoryCountSource("WebMapService", resources);
  const layers = useInventoryCountSource("Layer", resources);
  const features = useInventoryCountSource("WebFeatureService", resources);
  const featureTypes = useInventoryCountSource("FeatureType", resources);
  const catalogue = useInventoryCountSource("CatalogueService", resources);
  const dataset = useInventoryCountSource("DatasetMetadataRecord", resources);
  const records = useInventoryCountSource("ServiceMetadataRecord", resources);
  return [services, layers, features, featureTypes, catalogue, dataset, records]
    .filter(source => resources.includes(source.resource));
};
