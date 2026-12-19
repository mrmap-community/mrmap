import {
  AdminContext,
  Datagrid,
  ListContextProvider,
  ResourceContextProvider,
  testDataProvider,
  useList,
} from "react-admin";

import { render, screen, within } from "@testing-library/react";
import polyglotI18nProvider from "ra-i18n-polyglot";
import { describe, expect, it } from "vitest";

import en from "../../../../i18n/en";
import { type ElementListConfig } from "./config";
import {
  ELEMENT_LIST_PER_PAGE,
  ELEMENT_LIST_SORT,
  elementFacetsFor,
  elementListProps,
} from "./elementListProps";

import "@testing-library/jest-dom/vitest";

/**
 * The columns and the query of the screens which list the registered elements.
 *
 * An element is found by its name and ordered by the fields the api answers
 * ordered by (the `ordering_fields` of registry/views/service.py) — the specs
 * below ask exactly these two promises, plus the states the rows answer.
 */

const LAYER_FIELDS = [
  "id",
  "title",
  "abstract",
  "hits",
  "date_stamp",
  "is_active",
  "is_broken",
  "capabilities_url",
  "service",
];

const FEATURE_TYPE_FIELDS = [
  "id",
  "title",
  "abstract",
  "hits",
  "date_stamp",
  "service",
];

const LAYER_CONFIG: ElementListConfig = {
  resource: "Layer",
  fields: LAYER_FIELDS,
  declaredFilters: ["is_broken", "is_active"],
};

const FEATURE_TYPE_CONFIG: ElementListConfig = {
  resource: "FeatureType",
  fields: FEATURE_TYPE_FIELDS,
  declaredFilters: [],
};

/** the service as the api includes it, so the reference answers without asking */
const service = { id: "wms-1", string_representation: "Weather WMS" };

const records = [
  {
    id: "layer-1",
    title: "Topographic maps",
    abstract: "Relief of the north",
    hits: 12,
    dateStamp: "2026-12-01T10:00:00Z",
    isActive: true,
    isBroken: false,
    service,
  },
  {
    id: "layer-2",
    title: "Orthophotos",
    abstract: "Imagery of the coast",
    hits: 3,
    dateStamp: "2026-12-02T10:00:00Z",
    isActive: false,
    isBroken: true,
    service,
  },
  {
    id: "layer-3",
    title: "Broken but active",
    abstract: "Answers malformed",
    hits: 1,
    dateStamp: "2026-12-03T10:00:00Z",
    isActive: true,
    isBroken: true,
    service,
  },
];

const Columns = ({ config }: { config: ElementListConfig }) => {
  const list = useList({
    data: records,
    sort: { field: "title", order: "ASC" },
  });
  return (
    <ListContextProvider value={list}>
      <Datagrid bulkActionButtons={false} rowClick={false}>
        {elementListProps(config).columns}
      </Datagrid>
    </ListContextProvider>
  );
};

const renderColumns = (config: ElementListConfig) =>
  render(
    <AdminContext
      dataProvider={testDataProvider({})}
      i18nProvider={polyglotI18nProvider(() => en, "en")}
    >
      <ResourceContextProvider value={config.resource}>
        <Columns config={config} />
      </ResourceContextProvider>
    </AdminContext>,
  );

const headerOf = (label: string) =>
  screen
    .getAllByRole("columnheader")
    .find((cell) => cell.textContent === label) as HTMLElement;

const rowOf = (title: string) => screen.getByText(title).closest("tr")!;

const cellOf = (label: string, row: HTMLElement) =>
  within(row).getAllByRole("cell")[
    screen
      .getAllByRole("columnheader")
      .findIndex((cell) => cell.textContent === label)
  ];

describe("element list columns", () => {
  it("reads a layer by its name before its number", () => {
    renderColumns(LAYER_CONFIG);
    expect(
      screen.getAllByRole("columnheader").map((cell) => cell.textContent),
    ).toEqual([
      "Title",
      "Abstract",
      "Service",
      "Status",
      "Hits",
      "Last modified",
      "ID",
    ]);
  });

  it("orders only by the fields the api answers ordered by", () => {
    renderColumns(LAYER_CONFIG);
    for (const sortable of ["ID", "Title", "Abstract", "Hits", "Last modified"]) {
      expect(within(headerOf(sortable)).queryByRole("button")).not.toBeNull();
    }
    // the owning service is a relationship and the state a derived column —
    // neither is an ordering_field of registry/views/service.py
    for (const unsortable of ["Service", "Status"]) {
      expect(within(headerOf(unsortable)).queryByRole("button")).toBeNull();
    }
  });

  it("names the state of an element in the row, inactive before broken", () => {
    renderColumns(LAYER_CONFIG);
    expect(
      cellOf("Status", rowOf("Topographic maps")).textContent,
    ).toBe("Active");
    // not served at all, although it is broken too
    expect(cellOf("Status", rowOf("Orthophotos")).textContent).toBe(
      "Not active",
    );
    expect(cellOf("Status", rowOf("Broken but active")).textContent).toBe(
      "Broken",
    );
  });

  it("links the row to the screen of the owning service", () => {
    renderColumns(LAYER_CONFIG);
    const link = within(
      cellOf("Service", rowOf("Topographic maps")),
    ).getByRole("link");
    // the reference opens the show screen of the owning service — its title is
    // answered by the schema representation, which a test context has none of
    expect(link.getAttribute("href")).toContain("/WebMapService/wms-1/show");
    expect(link).toHaveTextContent("wms-1");
  });

  it("leaves the state out of the list whose filterset declares none", () => {
    renderColumns(FEATURE_TYPE_CONFIG);
    const labels = screen
      .getAllByRole("columnheader")
      .map((cell) => cell.textContent);
    expect(labels).not.toContain("Status");
    expect(labels).toEqual([
      "Title",
      "Abstract",
      "Service",
      "Hits",
      "Last modified",
      "ID",
    ]);
  });
});

describe("element list width", () => {
  /** the styling decisions of the datagrid of one list */
  const gridSx = (config: ElementListConfig) =>
    (elementListProps(config).dataGridProps?.sx ?? {}) as unknown as Record<
      string,
      Record<string, unknown> | undefined
    >

  const columnOf = (config: ElementListConfig, key: string) =>
    (
      elementListProps(config).columns as unknown as Array<{
        key?: string
        props: { sx?: Record<string, unknown> }
      }>
    )?.find((column) => column.key === key)

  it("lets the table take the width of the list instead of forcing its own", () => {
    for (const config of [LAYER_CONFIG, FEATURE_TYPE_CONFIG]) {
      const sx = gridSx(config)
      // a fixed table width cannot shrink with the screen: on a narrow screen
      // it turns the whole list into a horizontal scroll
      expect(sx["& .RaDatagrid-table"]).toBeUndefined()
      // what cannot shrink further is scrolled inside the list, never by the
      // page, which would take the aside of the details with it
      expect(sx["& .RaDatagrid-tableWrapper"]).toMatchObject({
        overflowX: "auto",
      })
    }
  });

  it("keeps the uuid of a row readable instead of forcing the table wider", () => {
    // the technical identifier is the last thing a reader reaches
    expect(
      (
        elementListProps(LAYER_CONFIG).columns as unknown as Array<{
          key?: string
        }>
      ).map((column) => column.key).at(-1),
    ).toBe("id")
    // a uuid is a single word which no browser may break: it wraps by force,
    // where an unbreakable word would set the minimum width of the table
    expect(columnOf(LAYER_CONFIG, "id")?.props.sx).toMatchObject({
      overflowWrap: "anywhere",
      whiteSpace: "normal",
    })
    // the title carries the row, which is why it is the first column to read
    expect(
      columnOf(LAYER_CONFIG, "title")?.props.sx?.["& span.MuiTypography-root"],
    ).toEqual({ fontWeight: 600 })
  });
});

describe("element list query", () => {
  it("pages, sorts and filters like the service lists it mirrors", () => {
    const props = elementListProps(LAYER_CONFIG);
    expect(props.perPage).toBe(ELEMENT_LIST_PER_PAGE);
    expect(props.sort).toBe(ELEMENT_LIST_SORT);
    // the update candidates are not served elements — the service lists keep
    // them out by the same permanent filter
    expect(props.filter).toEqual({ is_update_candidate: false });
  });

  it("answers the attributes the screen shows in a sparse fieldset", () => {
    const props = elementListProps(LAYER_CONFIG);
    expect(props.queryOptions?.meta?.jsonApiParams).toEqual({
      "fields[Layer]": LAYER_FIELDS.join(","),
    });
    expect(elementListProps(FEATURE_TYPE_CONFIG).queryOptions?.meta?.jsonApiParams).toEqual({
      "fields[FeatureType]": FEATURE_TYPE_FIELDS.join(","),
    });
  });

  it("offers only the facets the filterset of the resource declares", () => {
    expect(
      elementFacetsFor(["is_broken", "is_active"]).map((facet) => facet.key),
    ).toEqual(["broken", "inactive"]);
    // the filterset of the feature types declares neither state
    expect(elementFacetsFor([])).toEqual([]);
    expect(elementFacetsFor(["is_broken"]).map((facet) => facet.key)).toEqual([
      "broken",
    ]);
  });
});
