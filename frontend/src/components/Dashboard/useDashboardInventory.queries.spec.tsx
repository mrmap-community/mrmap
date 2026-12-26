import type { ReactNode } from "react";
import {
  type AuthProvider,
  type DeleteResult,
  type I18nProvider,
  type UpdateResult,
  CoreAdminContext,
  ListBase,
  ResourceDefinitionContextProvider,
  testDataProvider,
  useDelete,
  useListContext,
  useUpdate,
} from "react-admin";

import { QueryClient } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import RESOURCES from "../Resource/Definition";
import ResourceListCard from "./Cards/ResourceListCard";
import DashboardHeader from "./DashboardHeader";
import { dashboardToday, hasDashboardHistory } from "./dashboardStatistics";
import {
  inventoryKpiResources,
  useDashboardCounts,
  useDashboardInventory,
} from "./useDashboardInventory";
import { useDashboardPeriod } from "./useDashboardPeriod";

vi.mock("../../context/HttpClientContext", () => ({
  useHttpClientContext: () => ({
    api: { getOperation: () => ({}) },
    isPending: false,
  }),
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
    return (
      <div data-testid="donut">
        {sources.map((source) => source.status).join(",")}
      </div>
    );
  };
  const Tile = () => {
    const count = useListContext();
    return <div data-testid="tile">{count.total ?? "pending"}</div>;
  };

  const answer = (resource: string) =>
    resource.startsWith("Statistical")
      ? {
          data: [
            {
              id: dashboardToday(),
              day: dashboardToday(),
              new: 3,
              updated: 2,
              deleted: 1,
            },
          ],
          total: 1,
        }
      : { data: [{ id: "layer" }], total: 41 };

  it("asks each read once for the tile, the line and the circle", async () => {
    const dataProvider = {
      getList: vi
        .fn()
        .mockImplementation(async (resource: string) => answer(resource)),
    };
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <CoreAdminContext
        dataProvider={testDataProvider(dataProvider)}
        queryClient={queryClient}
      >
        <ListBase
          resource="CatalogueService"
          perPage={1}
          queryOptions={{
            meta: { jsonApiParams: { "fields[CatalogueService]": "id" } },
          }}
          disableSyncWithLocation
        >
          <Tile />
        </ListBase>
        <Chart resource="CatalogueService" />
        <Donut resource="CatalogueService" />
        <Donut resource="Layer" />
      </CoreAdminContext>,
    );
    await waitFor(() =>
      expect(screen.getByTestId("chart")).toHaveTextContent("ready"),
    );
    await waitFor(() =>
      expect(screen.getAllByTestId("donut")[0]).toHaveTextContent("ready"),
    );
    expect(screen.getByTestId("tile")).toHaveTextContent("41");
    const asked = dataProvider.getList.mock.calls.map((call) => call[0]).sort();
    // the tile of the KPI row, the line of the inventory chart and the arc of
    // the donut answer one read of the count of CatalogueService, and nothing on
    // the screen asks the api the same thing twice (#1814)
    expect(asked).toEqual([
      "CatalogueService",
      "Layer",
      "StatisticalCatalogueService",
    ]);
  });
});

/** the kinds whose list screens keep the update candidates of a service hidden,
 *  which the resource definition of #1091 decides and nothing else */
const CANDIDATE_KINDS = [
  "WebMapService",
  "Layer",
  "WebFeatureService",
  "FeatureType",
];

/** the kinds whose stock the screen verifies with a Statistical read, as
 *  dashboardStatistics decides — the spec never hardcodes the same rule twice */
const VERIFIED_KINDS = inventoryKpiResources.filter(hasDashboardHistory);

/** the seven kinds as the application declares them, so the screen is verified
 *  against the filters its list screens really apply */
const definitions = Object.fromEntries(
  inventoryKpiResources.map((kind) => [
    kind,
    {
      name: kind,
      options: RESOURCES.find((resource) => resource.name === kind)?.options,
    },
  ]),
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
        {sources
          .map(
            (source) => `${source.resource}:${source.count ?? source.status}`,
          )
          .join(" ")}
      </div>
    );
  };
  const Line = ({ resources }: { resources: string[] }) => {
    const sources = useDashboardInventory(resources, PERIOD);
    return (
      <div data-testid="line">
        {sources
          .map(
            (source) => `${source.resource}:${source.count ?? source.status}`,
          )
          .join(" ")}
      </div>
    );
  };

  const mount = async () => {
    // one day of the window verifies the whole stock, so the provable stock of a
    // kind is its count and the line answers the number of the tile
    const dataProvider = {
      getList: vi.fn().mockImplementation(async (resource: string) =>
        resource.startsWith("Statistical")
          ? {
              data: [
                {
                  id: dashboardToday(),
                  day: dashboardToday(),
                  new: TOTALS[resource.replace("Statistical", "")],
                  updated: 0,
                  deleted: 0,
                },
              ],
              total: 1,
            }
          : { data: [{ id: "one" }], total: TOTALS[resource] },
      ),
      subscribe: async () => undefined,
      unsubscribe: async () => undefined,
    };
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <CoreAdminContext
        dataProvider={testDataProvider(dataProvider)}
        queryClient={queryClient}
        authProvider={authProvider}
      >
        <ResourceDefinitionContextProvider definitions={definitions}>
          {inventoryKpiResources.map((resource) => (
            <ResourceListCard
              key={resource}
              resource={resource}
              withList={false}
              compact
            />
          ))}
          <Donut resources={[...inventoryKpiResources]} />
          <Line resources={[...inventoryKpiResources]} />
        </ResourceDefinitionContextProvider>
      </CoreAdminContext>,
    );
    // every card of the screen has answered before the reads are counted: while a
    // card is still pending its read is not asked at all, so counting earlier
    // would answer the harness and not the screen
    await waitFor(() =>
      expect(screen.getByTestId("donut")).toHaveTextContent(
        inventoryKpiResources
          .map((kind) => `${kind}:${TOTALS[kind]}`)
          .join(" "),
      ),
    );
    await waitFor(() => {
      for (const kind of inventoryKpiResources) {
        expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(
          String(TOTALS[kind]),
        );
      }
    });
    return dataProvider.getList;
  };

  it("asks the count of each kind exactly once", async () => {
    const getList = await mount();
    for (const kind of inventoryKpiResources) {
      // the tile, the arc and the chart of the kind all ask the very same read
      expect(
        getList.mock.calls.filter((call) => call[0] === kind),
        `the count read of ${kind}`,
      ).toHaveLength(1);
    }
    // and nothing beyond the seven counts and the three verified series
    const asked = getList.mock.calls.map((call) => call[0]);
    expect(
      asked.filter((resource) => !resource.startsWith("Statistical")).sort(),
    ).toEqual([...inventoryKpiResources].sort());
    expect(
      asked.filter((resource) => resource.startsWith("Statistical")).sort(),
    ).toEqual(VERIFIED_KINDS.map((kind) => `Statistical${kind}`).sort());
  });

  it("asks the count of a kind the way the list screens of that kind ask it", async () => {
    const getList = await mount();
    for (const kind of inventoryKpiResources) {
      const [, params] =
        getList.mock.calls.find((call) => call[0] === kind) ?? [];
      expect(params, `the count read of ${kind}`).toEqual({
        pagination: { page: 1, perPage: 1 },
        sort: { field: "id", order: "ASC" },
        filter: CANDIDATE_KINDS.includes(kind)
          ? { is_update_candidate: false }
          : {},
        meta: { jsonApiParams: { [`fields[${kind}]`]: "id" } },
      });
    }
  });

  it("names the same number in the tile and in the circle of one kind", async () => {
    await mount();
    for (const kind of inventoryKpiResources) {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(
        String(TOTALS[kind]),
      );
      expect(screen.getByTestId("donut")).toHaveTextContent(
        `${kind}:${TOTALS[kind]}`,
      );
    }
    // the stock of the window is the same read: what is provable answers the
    // number of the kind, and a kind without verified statistics answers that
    // nothing is verified, never a number of its own (#1817)
    expect(screen.getByTestId("line")).toHaveTextContent(
      VERIFIED_KINDS.map((kind) => `${kind}:${TOTALS[kind]}`).join(" "),
    );
    for (const kind of CANDIDATE_KINDS) {
      expect(screen.getByTestId("line")).toHaveTextContent(
        `${kind}:unsupported`,
      );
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
const answerWith =
  (totals: Record<string, number>) => async (resource: string) =>
    resource.startsWith("Statistical")
      ? {
          data: [
            {
              id: dashboardToday(),
              day: dashboardToday(),
              new: totals[resource.replace("Statistical", "")],
              updated: 0,
              deleted: 0,
            },
          ],
          total: 1,
        }
      : { data: [{ id: "one" }], total: totals[resource] };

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
      {/* the window the header chose: observable, so a spec can prove a key on
          the selector really moved the state of the screen */}
      <div data-testid="period">{period}</div>
      {resources.map((kind) => (
        <ResourceListCard
          key={kind}
          resource={kind}
          withList={false}
          compact
          period={period}
        />
      ))}
      <div data-testid="donut">
        {counts
          .map(
            (source) => `${source.resource}:${source.count ?? source.status}`,
          )
          .join(" ")}
      </div>
      <div data-testid="line">
        {sources
          .map(
            (source) => `${source.resource}:${source.count ?? source.status}`,
          )
          .join(" ")}
      </div>
    </>
  );
};

const i18nProvider: I18nProvider = {
  translate: (key) => key,
  changeLocale: async () => undefined,
  getLocale: () => "en",
};

/** what a caller adds to the screen of the harness: mounted triggers and the
 *  api answers of the interactions those triggers perform */
interface ScreenExtras {
  children?: ReactNode;
  dataProvider?: Parameters<typeof testDataProvider>[0];
}

const askEveryKind = async (
  totals: Record<string, number>,
  extras?: ScreenExtras,
) => {
  const getList = vi.fn().mockImplementation(answerWith(totals));
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <CoreAdminContext
      dataProvider={testDataProvider({ getList, ...extras?.dataProvider })}
      authProvider={authProvider}
      i18nProvider={i18nProvider}
      queryClient={queryClient}
    >
      <ResourceDefinitionContextProvider definitions={definitions}>
        <Screen />
        {extras?.children}
      </ResourceDefinitionContextProvider>
    </CoreAdminContext>,
  );
  await waitFor(() =>
    expect(screen.getByTestId("donut")).toHaveTextContent(
      inventoryKpiResources.map((kind) => `${kind}:${totals[kind]}`).join(" "),
    ),
  );
  await waitFor(() => {
    for (const kind of inventoryKpiResources) {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(
        String(totals[kind]),
      );
    }
  });
  return getList;
};

const askedOf = (getList: ReturnType<typeof vi.fn>, resource: string) =>
  getList.mock.calls.filter((call) => call[0] === resource).length;

const clickRefresh = async () => {
  fireEvent.click(
    screen.getByRole("button", { name: "dashboard.header.refresh" }),
  );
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
    expect(getList).toHaveBeenCalledTimes(
      inventoryKpiResources.length + VERIFIED_KINDS.length,
    );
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
    expect(getList).toHaveBeenCalledTimes(
      2 * (inventoryKpiResources.length + VERIFIED_KINDS.length),
    );
  });

  it("answers the new number in the tile, the circle and the line of a kind", async () => {
    const getList = await askEveryKind(TOTALS);
    getList.mockImplementation(answerWith(REFRESHED_TOTALS));
    await clickRefresh();
    for (const kind of inventoryKpiResources) {
      const refreshed = REFRESHED_TOTALS[kind];
      await waitFor(() => {
        expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(
          String(refreshed),
        );
        expect(screen.getByTestId("donut")).toHaveTextContent(
          `${kind}:${refreshed}`,
        );
      });
    }
    // the verified stock answers the number of the refresh too, or the line of
    // the window would draw the stock of the click before it
    expect(screen.getByTestId("line")).toHaveTextContent(
      VERIFIED_KINDS.map((kind) => `${kind}:${REFRESHED_TOTALS[kind]}`).join(
        " ",
      ),
    );
  });

  it("names the window of the header without paying for it and answers every window of it", async () => {
    const getList = await askEveryKind(TOTALS);
    const askedBefore = getList.mock.calls.length;
    fireEvent.mouseDown(
      screen.getByRole("combobox", { name: "dashboard.header.period" }),
    );
    fireEvent.click(screen.getAllByRole("option")[0]);
    // the shortest window of the screen: the widest read of the daily statistics
    // already holds its days, so a new window asks nothing of its own
    expect(getList.mock.calls).toHaveLength(askedBefore);
    // and the whole screen still answers one number per kind — no card keeps an
    // answer of another window beside it
    for (const kind of inventoryKpiResources) {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(
        String(TOTALS[kind]),
      );
      expect(screen.getByTestId("donut")).toHaveTextContent(
        `${kind}:${TOTALS[kind]}`,
      );
    }
    fireEvent.mouseDown(
      screen.getByRole("combobox", { name: "dashboard.header.period" }),
    );
    fireEvent.click(screen.getAllByRole("option")[2]);
    expect(getList.mock.calls).toHaveLength(askedBefore);
    for (const kind of inventoryKpiResources) {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(
        String(TOTALS[kind]),
      );
    }
  });
});

/**
 * The acceptance of #2000 holds for keyboard users too: the header controls
 * must drive the very same shared reads with focus and keys alone which the
 * pointer drives. The tests focus the real controls and press the real keys.
 * Only where the platform owes the activation does the test answer the
 * browser: jsdom activates no native <button> with Enter, and MUI leaves that
 * activation to the browser instead of synthesizing one. The options of the
 * period selector are list items which MUI activates from the key itself, so
 * they need no such stand-in.
 */
describe("the header answers the keyboard like the pointer", () => {
  const pressEnter = (element: Element) => {
    fireEvent.keyDown(element, { key: "Enter" });
    fireEvent.keyUp(element, { key: "Enter" });
  };

  it(
    "re-asks every shared read when the focused refresh button is activated, as jsdom lets the test trigger it",
    async () => {
      const getList = await askEveryKind(TOTALS);
      const button = screen.getByRole("button", {
        name: "dashboard.header.refresh",
      });
      button.focus();
      // a keyboard user reaches this control with the tab key alone
      expect(document.activeElement).toBe(button);
      pressEnter(button);
      button.click();
      await waitFor(() => {
        for (const kind of inventoryKpiResources) {
          expect(askedOf(getList, kind), `the count read of ${kind}`).toBe(2);
        }
        for (const kind of VERIFIED_KINDS) {
          expect(askedOf(getList, `Statistical${kind}`)).toBe(2);
        }
      });
      expect(getList).toHaveBeenCalledTimes(
        2 * (inventoryKpiResources.length + VERIFIED_KINDS.length),
      );
      // the header names the moment of the key as honestly as the moment of the click
      await waitFor(() =>
        expect(screen.getByRole("status")).toHaveTextContent(
          "dashboard.header.refreshed",
        ),
      );
    },
  );

  it("chooses every window of the selector with focus and keys alone", async () => {
    const getList = await askEveryKind(TOTALS);
    const askedBefore = getList.mock.calls.length;
    const chooseByKeyboard = async (index: number) => {
      const combobox = screen.getByRole("combobox", {
        name: "dashboard.header.period",
      });
      combobox.focus();
      fireEvent.keyDown(combobox, { key: "ArrowDown" });
      const option = (await screen.findAllByRole("option"))[index];
      option.focus();
      pressEnter(option);
    };
    // the shortest and the widest window of the screen, as the pointer test
    // above chooses them — the state must follow the keys, not the mouse
    await chooseByKeyboard(0);
    await waitFor(() =>
      expect(screen.getByTestId("period")).toHaveTextContent("7"),
    );
    await chooseByKeyboard(2);
    await waitFor(() =>
      expect(screen.getByTestId("period")).toHaveTextContent("90"),
    );
    // and both windows answer from the shared reads: keys pay nothing more than
    // the pointer paid for the same two windows (#1814)
    expect(getList.mock.calls).toHaveLength(askedBefore);
    for (const kind of inventoryKpiResources) {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(
        String(TOTALS[kind]),
      );
      expect(screen.getByTestId("donut")).toHaveTextContent(
        `${kind}:${TOTALS[kind]}`,
      );
    }
  });
});

/** the trigger of one mutation: the hooks of react-admin, which the record
 *  screens of #1091 use, decide the invalidation — the screen only mounts them */
const Mutate = ({
  kind,
  action,
}: {
  kind: string;
  action: "update" | "delete";
}) => {
  const [update, updateResult] = useUpdate();
  const [remove, deleteResult] = useDelete();
  const { status } = action === "update" ? updateResult : deleteResult;
  return (
    <>
      <button
        onClick={() =>
          action === "update"
            ? update(kind, {
                id: "one",
                data: { id: "one" },
                previousData: { id: "one" },
              })
            : remove(kind, { id: "one" })
        }
      >
        {`mutate ${action} of ${kind}`}
      </button>
      {/* the settled state of the mutation, observable: a spec may only count
          the reads of the screen once the side effects of the mutation ran */}
      <div data-testid={`mutation:${kind}:${action}`}>{status}</div>
    </>
  );
};

/**
 * #1814 shares the count read of a kind between its tile, its circle and its
 * line, so the invalidation which react-admin applies after a mutation decides
 * how much of the screen one record screen makes the api answer again. The
 * installed ra-core answers for both hooks: a delete always invalidates the
 * list reads of its kind ("For deletion, we always refetch after error or
 * success"), while an update in the only mutation mode of this app,
 * pessimistic, patches the caches and asks nothing again — which is right for
 * the screen, since the save of one record changes no count. Either way a
 * mutation must reach its kind alone: seven re-reads for one form would pay
 * the whole screen for a single record.
 */
describe("a mutation reaches the shared reads of its kind alone", () => {
  const removeKind = async (kind: string) => {
    const getList = await askEveryKind(TOTALS, {
      children: <Mutate kind={kind} action="delete" />,
      dataProvider: {
        update: async (): Promise<UpdateResult> => ({ data: { id: "one" } }),
        delete: async (): Promise<DeleteResult> => ({ data: { id: "one" } }),
      },
    });
    const askedBefore = getList.mock.calls.length;
    // the api answers another number for every kind afterwards, so only a read
    // which really asked again can show the new number of its kind
    getList.mockImplementation(answerWith(REFRESHED_TOTALS));
    fireEvent.click(
      screen.getByRole("button", { name: `mutate delete of ${kind}` }),
    );
    await waitFor(() => {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(
        String(REFRESHED_TOTALS[kind]),
      );
      expect(screen.getByTestId("donut")).toHaveTextContent(
        `${kind}:${REFRESHED_TOTALS[kind]}`,
      );
    });
    expect(askedOf(getList, kind)).toBe(2);
    for (const other of inventoryKpiResources) {
      if (other === kind) continue;
      expect(askedOf(getList, other), `the count read of ${other} stays`).toBe(
        1,
      );
    }
    // the daily statistics verify the stock of the window, not the record of the
    // mutation: a kind keeps its answer, also the mutated one
    for (const verified of VERIFIED_KINDS) {
      expect(
        askedOf(getList, `Statistical${verified}`),
        `the statistics of ${verified}`,
      ).toBe(1);
    }
    expect(getList).toHaveBeenCalledTimes(askedBefore + 1);
  };

  it("re-reads the count of the kind which a delete removed", async () => {
    await removeKind("Layer");
  });

  it("re-reads the count of a deleted kind without disturbing its statistics", async () => {
    await removeKind("DatasetMetadataRecord");
  });

  it("leaves every read of the screen alone when a record of a kind is saved", async () => {
    const getList = await askEveryKind(TOTALS, {
      children: <Mutate kind="CatalogueService" action="update" />,
      dataProvider: {
        update: async (): Promise<UpdateResult> => ({ data: { id: "one" } }),
        delete: async (): Promise<DeleteResult> => ({ data: { id: "one" } }),
      },
    });
    const askedBefore = getList.mock.calls.length;
    fireEvent.click(
      screen.getByRole("button", {
        name: "mutate update of CatalogueService",
      }),
    );
    await waitFor(() =>
      expect(
        screen.getByTestId("mutation:CatalogueService:update"),
      ).toHaveTextContent("success"),
    );
    // the pessimistic update patches the caches of its kind and settles: no
    // read of the screen, not even the patched one, asks the api again — the
    // count of a kind answers a removed record, never a saved one
    expect(getList.mock.calls).toHaveLength(askedBefore);
    for (const kind of inventoryKpiResources) {
      expect(screen.getByTestId(`tile:${kind}`)).toHaveTextContent(
        String(TOTALS[kind]),
      );
      expect(screen.getByTestId("donut")).toHaveTextContent(
        `${kind}:${TOTALS[kind]}`,
      );
    }
  });
});
