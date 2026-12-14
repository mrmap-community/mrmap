import type { ActivitySource } from "./dashboardActivity";
import type { DashboardPeriod } from "./dashboardStatistics";

import { useInventoryCount } from "./useDashboardInventory";
import { useDashboardStatistics } from "./useDashboardStatistics";

const useActivitySource = (resource: string, resources: string[], period: DashboardPeriod): ActivitySource => {
  const enabled = resources.includes(resource);
  // the very count-only read of the tile of the kind and of the donut, so the
  // activity chart costs the screen no request of its own (#1814)
  const count = useInventoryCount(resource, resources);
  const statistics = useDashboardStatistics(resource, count, period, enabled);
  return { resource, statistics };
};

/** Keep observers mounted when filters change; the KPI cards share these query keys. */
export const useDashboardActivity = (resources: string[], period: DashboardPeriod): ActivitySource[] => {
  const catalogue = useActivitySource("CatalogueService", resources, period);
  const dataset = useActivitySource("DatasetMetadataRecord", resources, period);
  const service = useActivitySource("ServiceMetadataRecord", resources, period);
  return [catalogue, dataset, service].filter(source => resources.includes(source.resource));
};
