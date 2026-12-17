import type { ReactNode } from "react";
import {
  type AuthProvider,
  type I18nProvider,
  CoreAdminContext, ListBase, ResourceDefinitionContextProvider,
  testDataProvider, useListContext,
} from "react-admin";

import { QueryClient } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import RESOURCES from "../Resource/Definition";
import ResourceListCard from "./Cards/ResourceListCard";
import DashboardHeader from "./DashboardHeader";
import { dashboardToday } from "./dashboardStatistics";
import {
  inventoryKpiResources,
  useDashboardCounts,
  useDashboardInventory,
} from "./useDashboardInventory";
import { useDashboardPeriod } from "./useDashboardPeriod";

vi.mock("../../context/HttpClientContext", () => ({
  useHttpClientContext: () => ({ api: { getOperation: () => ({}) }, isPending: false }),
}));
// the tile answers its number in the subtitle of its card; the card itself is the
// subject of its own spec, here it is only where the read of the tile surfaces
vi.mock("./Cards/CardWithIcon", () => ({
  default: ({ title, subtitle }: { title: string; subtitle: ReactNode }) => (
    <div data-testid={`tile:${title}`}>{subtitle}</div>
  ),
}));

const PERIOD = 30 as const;

/**
 * The three complementary charts of #1820 read the inventory together with the
 * KPI tiles of #1817, so the screen must not pay one request per card. The
 * charts ask the very query of the tile — count-only, `id` fields only — which
 * is what lets react-query answer tile, line, bars and circle from one read.
 */
describe("the inventory reads of the screen", () => {
  const Chart = ({ resource }: { resource: string }) => {
    const sources = useDashboardInventory([resource], PERIOD);
    return <div data-testid="chart">{sources[0]?.status}</div>;
  };
  const Donut = ({ resource }: { resource: string }) => {
    const sources = useDashboardCounts([resource]);
    return <div data-testid="donut">{sources.map(source => source.status).join(",")}</div>;
  };
  const Tile = () => {
    const count = useListContext();
    return <div data-testid="tile">{count.total ?? "pending"}</div>;
  };

  const answer = (resource: string) =>
    resource.startsWith("Statistical")
      ? { data: [{ id: dashboardToday(), day: dashboardToday(), new: 3, updated: 2, deleted: 1 }], total: 1 }
      : { data: [{ id: "layer" }], total: 41 };

  it("asks each read once for the tile, the line and the circle", async () => {
    const dataProvider = { getList: vi.fn().mockImplementation(async (resource: string) => answer(resource)) };
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<CoreAdminContext dataProvider={testDataProvider(dataProvider)} queryClient={queryClient}>
      <ListBase resource="CatalogueService" perPage={1} queryOptions={{ meta: { jsonApiParams: { "fields[CatalogueService]": "id" } } }} disableSyncWithLocation>
        <Tile />
      </ListBase>
      <Chart resource="CatalogueService" />
      <Donut resource="CatalogueService" />
      <Donut resource="Layer" />
    </CoreAdminContext>);
    await waitFor(() => expect(screen.getByTestId("chart")).toHaveTextContent("ready"));
    await waitFor(() => expect(screen.getAllByTestId("donut")[0]).toHaveTextContent("ready"));
    expect(screen.getByTestId("tile")).toHaveTextContent("41");
    const asked = dataProvider.getList.mock.calls.map(call => call[0]).sort();
    // the tile of the KPI row, the line of the inventory chart and the arc of
    // the donut answer one read of the count of CatalogueService, and nothing on
    // the screen asks the api the same thing twice (#1814)
    expect(asked).toEqual(["CatalogueService", "Layer", "StatisticalCatalogueService"]);
  });
});

/** the kinds whose list screens keep the update candidates of a service hidden,
 *  which the resource definition of #1091 decides and nothing else */
const CANDIDATE_KINDS = ["WebMapService", "Layer", "WebFeatureService", "FeatureType"];

/** the seven kinds as the application declares them, so the screen is verified
 *  against the filters its list screens really apply */
const definitions = Object.fromEntries(
  inventoryKpiResources.map(kind => [kind, {
    name: kind,
    options: RESOURCES.find(resource => resource.name === kind)?.options,
  }])
);

const TOTALS: Record<string, number> = {
  WebMapService: 41,
  Layer: 7,
  WebFeatureService: 3,
  FeatureType: 12,
  CatalogueService: 5,
  DatasetMetadataRecord: 88,
  ServiceMetadataRecord: 4,
};

const authProvider: AuthProvider = {
  login: async () => undefined,
  logout: async () => undefined,
  checkAuth: async () => undefined,
  checkError: async () => undefined,
  canAccess: async () => true,
};

/**
 * The tile of a kind, the arc of the donut and the line of the inventory are
 * three answers about one collection, so they answer one request: the params of
 * the read are derived from one definition, and a tile which asked its own
 * variant of them would pay a second request and could name another number than
 * the circle beside it (#1814).
 */
describe("the count of a kind is one read of the whole screen", () => {
  const Donut = ({ resources }: { resources: string[] }) => {
    const sources = useDashboardCounts(resources);
    return (
      <div data-testid="donut">
        {sources.map(source => `${source.resource}:${source.count ?? source.status}`).join(" ")}
      </div>
    );
  };
  const Line = ({ resources }: { resources: string[] }) => {
    const sources = useDashboardInventory(resources, PERIOD);
    return (
      <div data-testid="line">
        {sources.map(source => `${source.resource}:${source.count ?? source.status}`).join(" ")}
      </div>
    );
  };

  const mount = async () => {
    // one day of the window verifies the whole stock, so the provable stock of a
    // kind is its count and the line answers the number of the tile
    const dataProvider = {
      getList: vi.fn().mockImplementation(async (resource: string) => (
        resource.startsWith("Statistical")
          ? {
            data: [{
              id: dashboardToday(),
              day: dashboardToday(),
              new: TOTALS[resource.replace("Statistical", "")],
              updated: 0,
              deleted: 0,
            }],
            total: 1,
          }
          : { data: [{ id: "one" }], total: TOTALS[resource] }
      )),
      subscribe: async () => undefined,
      unsubscribe: async () => undefined,
    };
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<CoreAdminContext
      dataProvider={testDataProvider(dataProvider)}
      queryClient={queryClient}
      authProvider={authProvider}
    >
      <ResourceDefinitionContextProvider definitions={definitions}>
        {inventoryKpiResources.map(resource => (
          <ResourceListCard key={resource} resource={resource} withList={false} compact />
        ))}
        <Donut resources={[...inventoryKpiResources]} />
        <Line resources={[...inventoryKpiResources]} />
      </ResourceDefinitionContextProvider>
    </CoreAdminContext>);
    // every card of the screen has answered before the reads are counted: while a
    // card is still pending its read is not asked at all, so counting earlier
    // would answer the harness and not the screen
    await waitFor(() => expect(screen.getByTestId("donut"))
      .toHaveTextContent(inventoryKpiResources.map(kind => `${kind}:${TOTALS[kind]}`).join(" ")));
    await waitFor(() => {
      for (const kind of inventoryKpiResources) {
        expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(String(TOTALS[kind]));
      }
    });
    return dataProvider.getList;
  };

  it("asks the count of each kind exactly once", async () => {
    const getList = await mount();
    for (const kind of inventoryKpiResources) {
      // the tile, the arc and the chart of the kind all ask the very same read
      expect(getList.mock.calls.filter(call => call[0] === kind), `the count read of ${kind}`)
        .toHaveLength(1);
    }
    // and nothing beyond the seven counts and the three verified series
    const asked = getList.mock.calls.map(call => call[0]);
    expect(asked.filter(resource => !resource.startsWith("Statistical")).sort())
      .toEqual([...inventoryKpiResources].sort());
    expect(asked.filter(resource => resource.startsWith("Statistical")).sort()).toEqual([
      "StatisticalCatalogueService",
      "StatisticalDatasetMetadataRecord",
      "StatisticalServiceMetadataRecord",
    ]);
  });

  it("asks the count of a kind the way the list screens of that kind ask it", async () => {
    const getList = await mount();
    for (const kind of inventoryKpiResources) {
      const [, params] = getList.mock.calls.find(call => call[0] === kind) ?? [];
      expect(params, `the count read of ${kind}`).toEqual({
        pagination: { page: 1, perPage: 1 },
        sort: { field: "id", order: "ASC" },
        filter: CANDIDATE_KINDS.includes(kind) ? { is_update_candidate: false } : {},
        meta: { jsonApiParams: { [`fields[${kind}]`]: "id" } },
      });
    }
  });

  it("names the same number in the tile and in the circle of one kind", async () => {
    await mount();
    for (const kind of inventoryKpiResources) {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(String(TOTALS[kind]));
      expect(screen.getByTestId("donut")).toHaveTextContent(`${kind}:${TOTALS[kind]}`);
    }
    // the stock of the window is the same read: what is provable answers the
    // number of the kind, and a kind without verified statistics answers that
    // nothing is verified, never a number of its own (#1817)
    expect(screen.getByTestId("line")).toHaveTextContent(
      "CatalogueService:5 DatasetMetadataRecord:88 ServiceMetadataRecord:4"
    );
    for (const kind of CANDIDATE_KINDS) {
      expect(screen.getByTestId("line")).toHaveTextContent(`${kind}:unsupported`);
    }
  });
});

/** the totals a refresh answers: none of them is a number of `TOTALS`, so a card
 *  which kept the answer of the earlier read can never pass as one which asked
 *  the api again */
const REFRESHED_TOTALS: Record<string, number> = {
  WebMapService: 42,
  Layer: 8,
  WebFeatureService: 4,
  FeatureType: 13,
  CatalogueService: 6,
  DatasetMetadataRecord: 89,
  ServiceMetadataRecord: 5,
};

/** the answer of the api for one read of the screen, with the totals a caller chooses */
const answerWith = (totals: Record<string, number>) =>
  async (resource: string) => (resource.startsWith("Statistical")
    ? {
      data: [{
        id: dashboardToday(),
        day: dashboardToday(),
        new: totals[resource.replace("Statistical", "")],
        updated: 0,
        deleted: 0,
      }],
      total: 1,
    }
    : { data: [{ id: "one" }], total: totals[resource] });

/** the keys of the reads of the screen are the resource of the read — which is
 *  what lets the one refresh of the header invalidate them by name (#1820) */
const VERIFIED_KINDS = ["CatalogueService", "DatasetMetadataRecord", "ServiceMetadataRecord"];

/** the dashboard of the screen without its layout: the header of #1820 drives the
 *  real period state, the cards, the circle and the line read the shared reads */
const Screen = () => {
  const { period, setPeriod, refresh, refreshedAt } = useDashboardPeriod();
  const resources = [...inventoryKpiResources];
  const sources = useDashboardInventory(resources, period);
  const counts = useDashboardCounts(resources);
  return (
    <>
      <DashboardHeader
        period={period}
        onPeriodChange={setPeriod}
        onRefresh={refresh}
        refreshedAt={refreshedAt}
      />
      {resources.map(kind => (
        <ResourceListCard key={kind} resource={kind} withList={false} compact period={period} />
      ))}
      <div data-testid="donut">
        {counts.map(source => `${source.resource}:${source.count ?? source.status}`).join(" ")}
      </div>
      <div data-testid="line">
        {sources.map(source => `${source.resource}:${source.count ?? source.status}`).join(" ")}
      </div>
    </>
  );
};

const i18nProvider: I18nProvider = {
  translate: key => key,
  changeLocale: async () => undefined,
  getLocale: () => "en",
};

const askEveryKind = async (totals: Record<string, number>) => {
  const getList = vi.fn().mockImplementation(answerWith(totals));
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <CoreAdminContext
      dataProvider={testDataProvider({ getList })}
      authProvider={authProvider}
      i18nProvider={i18nProvider}
      queryClient={queryClient}
    >
      <ResourceDefinitionContextProvider definitions={definitions}>
        <Screen />
      </ResourceDefinitionContextProvider>
    </CoreAdminContext>
  );
  await waitFor(() => expect(screen.getByTestId("donut"))
    .toHaveTextContent(inventoryKpiResources.map(kind => `${kind}:${totals[kind]}`).join(" ")));
  await waitFor(() => {
    for (const kind of inventoryKpiResources) {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(String(totals[kind]));
    }
  });
  return getList;
};

const askedOf = (getList: ReturnType<typeof vi.fn>, resource: string) =>
  getList.mock.calls.filter(call => call[0] === resource).length;

const clickRefresh = async () => {
  fireEvent.click(screen.getByRole("button", { name: "dashboard.header.refresh" }));
};

/**
 * The counts of the screen are read with `staleTime: Infinity` (#1814), so a
 * count is never asked again by the age of its answer: the one refresh of the
 * header is what re-reads the deployment. If its invalidation ever stopped
 * reaching one of the shared reads, the card of that kind would answer the
 * number of the last click forever — beside the cards which did re-read, and
 * with the header naming the moment of the click as if everything answered again.
 */
describe("the one refresh re-asks the shared reads of the screen", () => {
  it("asks every read of the screen exactly once before anything is refreshed", async () => {
    const getList = await askEveryKind(TOTALS);
    for (const kind of inventoryKpiResources) {
      expect(askedOf(getList, kind), `the count read of ${kind}`).toBe(1);
    }
    for (const kind of VERIFIED_KINDS) {
      expect(askedOf(getList, `Statistical${kind}`)).toBe(1);
    }
    expect(getList).toHaveBeenCalledTimes(inventoryKpiResources.length + VERIFIED_KINDS.length);
  });

  it("asks the api again for every kind whose answer the header claims to have refreshed", async () => {
    const getList = await askEveryKind(TOTALS);
    await clickRefresh();
    // the count of a kind is never asked twice by one click, and never left out
    await waitFor(() => {
      for (const kind of inventoryKpiResources) {
        expect(askedOf(getList, kind), `the count read of ${kind}`).toBe(2);
      }
      for (const kind of VERIFIED_KINDS) {
        expect(askedOf(getList, `Statistical${kind}`)).toBe(2);
      }
    });
    expect(getList).toHaveBeenCalledTimes(2 * (inventoryKpiResources.length + VERIFIED_KINDS.length));
  });

  it("answers the new number in the tile, the circle and the line of a kind", async () => {
    const getList = await askEveryKind(TOTALS);
    getList.mockImplementation(answerWith(REFRESHED_TOTALS));
    await clickRefresh();
    for (const kind of inventoryKpiResources) {
      const refreshed = REFRESHED_TOTALS[kind];
      await waitFor(() => {
        expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(String(refreshed));
        expect(screen.getByTestId("donut")).toHaveTextContent(`${kind}:${refreshed}`);
      });
    }
    // the verified stock answers the number of the refresh too, or the line of
    // the window would draw the stock of the click before it
    expect(screen.getByTestId("line")).toHaveTextContent(
      VERIFIED_KINDS.map(kind => `${kind}:${REFRESHED_TOTALS[kind]}`).join(" ")
    );
  });

  it("names the window of the header without paying for it and answers every window of it", async () => {
    const getList = await askEveryKind(TOTALS);
    const askedBefore = getList.mock.calls.length;
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "dashboard.header.period" }));
    fireEvent.click(screen.getAllByRole("option")[0]);
    // the shortest window of the screen: the widest read of the daily statistics
    // already holds its days, so a new window asks nothing of its own
    expect(getList.mock.calls).toHaveLength(askedBefore);
    // and the whole screen still answers one number per kind — no card keeps an
    // answer of another window beside it
    for (const kind of inventoryKpiResources) {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(String(TOTALS[kind]));
      expect(screen.getByTestId("donut")).toHaveTextContent(`${kind}:${TOTALS[kind]}`);
    }
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "dashboard.header.period" }));
    fireEvent.click(screen.getAllByRole("option")[2]);
    expect(getList.mock.calls).toHaveLength(askedBefore);
    for (const kind of inventoryKpiResources) {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(String(TOTALS[kind]));
    }
  });
});
