import {
  AdminContext,
  type ListControllerResult,
  ListContextProvider,
  ResourceContextProvider,
  testDataProvider,
} from "react-admin";

import { QueryClient } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import polyglotI18nProvider from "ra-i18n-polyglot";
import { beforeEach, describe, expect, it, vi } from "vitest";

import en from "../../../../i18n/en";
import { ELEMENT_FACETS } from "./elementListProps";
import ElementSummaryTiles, {
  filterOfElementTile,
  elementSummaryTiles,
} from "./ElementSummaryTiles";

import "@testing-library/jest-dom/vitest";

/**
 * The tiles above the lists of the registered elements.
 *
 * A tile answers a count of the api, so what a spec asks is which filters a
 * tile is counted by and which list its link opens — the number itself is the
 * answer of the api and nothing the screen calculates.
 */

/** the filter the element lists apply on their own, as elementListProps does */
const OWN_FILTER = { is_update_candidate: false };

const getList = vi.fn();
const countParentServices = vi.fn();
const dataProvider = {
  ...testDataProvider({ getList }),
  countParentServices,
};

/**
 * A query client of its own per test, so a count of one test is not the cached
 * answer of another, and so a count which the api refuses is answered as
 * refused at once.
 */
let queryClient: QueryClient;

/**
 * The tiles above a list of elements which answers the given query.
 *
 * The list controller answers the filter the list applies on its own and the
 * filters a user chose apart, exactly like the controller of a real list does.
 */
const renderTiles = (
  resource: "Layer" | "FeatureType",
  filter: Record<string, unknown> = OWN_FILTER,
  filterValues: Record<string, unknown> = {},
  facets = ELEMENT_FACETS,
) =>
  render(
    <AdminContext
      dataProvider={dataProvider}
      i18nProvider={polyglotI18nProvider(() => en, "en")}
      queryClient={queryClient}
    >
      <ResourceContextProvider value={resource}>
        <ListContextProvider
          value={
            {
              data: [],
              total: 0,
              isPending: false,
              isFetching: false,
              isEmpty: true,
              error: null,
              resource,
              filter,
              filterValues,
              displayedFilters: {},
              setFilters: vi.fn(),
              sort: { field: "title", order: "ASC" },
              setSort: vi.fn(),
              setPage: vi.fn(),
              page: 1,
              perPage: 25,
              refetch: vi.fn(),
            } as unknown as ListControllerResult
          }
        >
          <ElementSummaryTiles facets={facets} />
        </ListContextProvider>
      </ResourceContextProvider>
    </AdminContext>,
  );

/** the filters the given resource was counted by, in the order of the tiles */
const filtersOf = (resource: string): Record<string, unknown>[] =>
  getList.mock.calls
    .filter(([counted]) => counted === resource)
    .map(([, params]) => params.filter);

/** the list the link of the tile with the given label opens */
const linkedList = (label: string) => {
  const link = within(
    screen.getByText(label).parentElement as HTMLElement,
  ).getByRole("link");
  const [path, search] = (link.getAttribute("href") ?? "#")
    .replace(/^#\/?/, "")
    .split("?");
  return {
    resource: path,
    filter: JSON.parse(
      new URLSearchParams(search ?? "").get("filter") ?? "{}",
    ),
  };
};

beforeEach(() => {
  getList.mockReset();
  getList.mockResolvedValue({ data: [], total: 0 });
  countParentServices.mockReset();
  countParentServices.mockResolvedValue(0);
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
});

describe("ElementSummaryTiles", () => {
  it("names every tile by the state and the scope it counts", async () => {
    renderTiles("Layer");
    expect(
      await screen.findByText("Elements in this view"),
    ).toBeInTheDocument();
    expect(screen.getByText("Broken")).toBeInTheDocument();
    expect(screen.getByText("Not active")).toBeInTheDocument();
  });

  it.each(["Layer", "FeatureType"] as const)("counts each %s status within the current search", async (resource) => {
    renderTiles(resource, OWN_FILTER, { search: "weather" });
    await screen.findByText("Elements in this view");
    expect(filtersOf(resource)).toEqual([
      // the total tile answers the search and the permanent filter of the list
      { is_update_candidate: false, search: "weather" },
      // and each state tile narrows that query to its own state
      { is_update_candidate: false, search: "weather", is_broken: true },
      { is_update_candidate: false, search: "weather", is_active: false },
    ]);
  });

  it.each(["Layer", "FeatureType"] as const)(
    "counts distinct parent services for the current %s filters",
    async (resource) => {
      countParentServices.mockResolvedValue(4);
      renderTiles(resource, OWN_FILTER, {
        search: "weather",
        is_active: false,
      });

      expect(
        await screen.findByText("Parent services in this view"),
      ).toBeInTheDocument();
      await waitFor(() =>
        expect(countParentServices).toHaveBeenCalledWith(resource, {
          is_update_candidate: false,
          search: "weather",
          is_active: false,
        }),
      );
      expect(screen.getByText("4")).toBeInTheDocument();
    },
  );

  it("drops the states a user already chose from the scope of the tiles", async () => {
    // a tile counts the elements of its own state — a state chosen by a facet
    // of another tile would count them away and make the tiles disagree
    renderTiles("Layer", OWN_FILTER, { is_broken: true });
    await screen.findByText("Elements in this view");
    expect(filtersOf("Layer")).toEqual([
      { is_update_candidate: false },
      { is_update_candidate: false, is_broken: true },
      { is_update_candidate: false, is_active: false },
    ]);
  });

  it("opens the list filtered to the state of the tile from its count", async () => {
    renderTiles("Layer", OWN_FILTER, { search: "weather" });
    await screen.findByText("Elements in this view");
    expect(linkedList("Broken")).toEqual({
      resource: "Layer",
      filter: { is_update_candidate: false, search: "weather", is_broken: true },
    });
    expect(linkedList("Not active")).toEqual({
      resource: "Layer",
      filter: {
        is_update_candidate: false,
        search: "weather",
        is_active: false,
      },
    });
    expect(linkedList("Elements in this view")).toEqual({
      resource: "Layer",
      filter: { is_update_candidate: false, search: "weather" },
    });
  });

  it("marks a count the api refuses instead of answering it as none", async () => {
    getList.mockRejectedValue(new Error("unreachable"));
    countParentServices.mockRejectedValue(new Error("unreachable"));
    renderTiles("Layer");
    expect(
      await screen.findByText("Elements in this view"),
    ).toBeInTheDocument();
    // the count is marked as refused — a tile never reads a refused count as
    // a zero, which would hide that the api did not answer at all; each count
    // fails with its own query, so the spec waits for all four marks
    await waitFor(() =>
      expect(screen.getAllByTestId("ErrorIcon")).toHaveLength(4),
    );
    expect(screen.queryByText("0")).not.toBeInTheDocument();
  });
});

describe("elementSummaryTiles", () => {
  it("mirrors the facets of the resource behind its state tiles", () => {
    expect(elementSummaryTiles(ELEMENT_FACETS).map((tile) => tile.key)).toEqual([
      "total",
      "parentServices",
      "broken",
      "inactive",
    ]);
    expect(elementSummaryTiles([]).map((tile) => tile.key)).toEqual([
      "total",
      "parentServices",
    ]);
  });

  it("narrows the scope of the list by the state of the tile alone", () => {
    expect(
      filterOfElementTile(
        { key: "broken", filter: { is_broken: true }, icon: () => null, color: "warning" },
        { is_update_candidate: false, search: "weather" },
      ),
    ).toEqual({ is_update_candidate: false, search: "weather", is_broken: true });
  });
});
