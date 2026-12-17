import {
  AdminContext,
  ResourceDefinitionContextProvider,
  memoryStore,
  testDataProvider,
} from "react-admin";

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import polyglotI18nProvider from "ra-i18n-polyglot";
import { describe, expect, it, vi } from "vitest";

import en from "../../../../i18n/en";
import ListGuesser from "../../../../jsonapi/components/ListGuesser";
import ElementDetailsCard from "./ElementDetailsCard";
import { elementListProps } from "./elementListProps";
import { LAYER_LIST_FIELDS } from "./ListLayer";

import "@testing-library/jest-dom/vitest";

/**
 * The screen which lists the registered layers, rendered as a whole: which
 * columns answer a reader in which order, whether the table stays inside its
 * container instead of pushing the page sideways on a narrow screen, and
 * whether clicking a row answers the details panel with the element.
 */

vi.mock("../../../../context/HttpClientContext", () => ({ useHttpClientContext: () => ({}) }));
vi.mock("../../../../jsonapi/hooks/useResourceSchema", () => ({ default: () => ({ operation: {} }) }));
vi.mock("../../../../jsonapi/hooks/useFieldsForOperation", () => ({
  useFieldsForOperation: () => [],
}));
vi.mock("../../../../jsonapi/hooks/useFilterInputForOperation", () => ({ useFilterInputForOperation: () => [] }));
vi.mock("../../../../jsonapi/hooks/useJsonApiQuery", () => ({ default: () => ({}) }));
vi.mock("../../../../jsonapi/hooks/useOnError", () => ({ default: () => undefined }));

// the link to the owning service is answered by the schema machinery
vi.mock("../../../../jsonapi/components/ReferenceField", () => ({
  default: () => <a href="#/WebMapService/wms-7/show">Weather WMS</a>,
}));

const layer = {
  id: "b2a0ba52-2d34-4e11-a79b-8b3edf9f7f4b",
  title: "Topographic maps",
  abstract: "Relief of the north",
  identifier: "topographic-maps",
  hits: 12,
  dateStamp: "2026-12-01T09:00:00Z",
  isActive: true,
  isBroken: false,
  service: { id: "wms-7" },
};

const relations = {
  id: layer.id,
  keywords: [{ id: "1", stringRepresentation: "inspire" }],
  referenceSystems: [{ id: "3", stringRepresentation: "EPSG:25832" }],
  bbox: {
    type: "Polygon",
    coordinates: [[[6, 49], [7, 49], [7, 50], [6, 50], [6, 49]]],
  },
};

const renderScreen = (getList = vi.fn().mockResolvedValue({ data: [layer], total: 1 })) => {
  const getOne = vi.fn().mockResolvedValue({ data: relations });
  render(
    <AdminContext
      i18nProvider={polyglotI18nProvider(() => en, "en")}
      store={memoryStore()}
      dataProvider={testDataProvider({ getList, getOne })}
    >
      <ResourceDefinitionContextProvider definitions={{
        Layer: { name: "Layer", hasList: true, hasShow: true, hasEdit: true, hasCreate: false },
        WebMapService: { name: "WebMapService", hasList: true },
      }}>
        <ListGuesser
          {...elementListProps({
            resource: "Layer",
            fields: LAYER_LIST_FIELDS,
            declaredFilters: ["is_broken", "is_active"],
          })}
          resource="Layer"
          aside={<ElementDetailsCard />}
          filters={[]}
          actions={false}
          disableAuthentication
          disableSyncWithLocation
        />
      </ResourceDefinitionContextProvider>
    </AdminContext>,
  );
  return { getList, getOne };
};

describe("element screen", () => {
  it("answers a reader with the title first and the uuid last", async () => {
    renderScreen();
    await screen.findByText("Topographic maps");
    expect(screen.getAllByRole("columnheader").map(cell => cell.textContent)).toEqual([
      "Title", "Abstract", "Service", "Status", "Hits", "Last modified", "ID", "Actions",
    ]);
    // the technical identifier is a value which is looked up — it is the last
    // column of a row and it breaks instead of widening the table
    const uuid = screen.getByText(layer.id);
    const uuidCell = uuid.closest("td")!;
    expect(uuidCell.className).toMatch("column-id");
    expect(window.getComputedStyle(uuidCell).minWidth).toBe("120px");
    expect(window.getComputedStyle(uuid).overflowWrap).toBe("anywhere");
  });

  it("keeps the table inside its container instead of promising a width", async () => {
    renderScreen();
    await screen.findByText("Topographic maps");
    const table = document.querySelector('table[class*="RaDatagrid-table"]')!;
    expect(window.getComputedStyle(table).minWidth).toBe("auto");
    // a table which is wider than its container is scrolled by the list, not
    // by the page — this is what a narrow screen relies on
    const wrapper = table.parentElement!;
    expect(window.getComputedStyle(wrapper).overflowX).toBe("auto");
  });

  it("answers the clicked row in the details panel", async () => {
    const { getOne } = renderScreen();
    // without a click the panel names the click which would answer it
    expect(screen.getByText("Select an element to see its details.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Copy UUID" })).not.toBeInTheDocument();

    fireEvent.click(await screen.findByText("Topographic maps"));

    // the panel asks the relations of the clicked element only
    await waitFor(() => expect(getOne).toHaveBeenCalledWith("Layer", expect.objectContaining({
      id: layer.id,
      meta: { jsonApiParams: { include: "keywords,referenceSystems" } },
    })));
    // the panel answers the clicked element by its name, its keywords, the
    // system its geometries are stated in and the degrees of its extent
    await screen.findByText("inspire");
    expect(screen.getByRole("heading", { name: "Topographic maps" })).toBeInTheDocument();
    expect(screen.getByText("EPSG:25832")).toBeInTheDocument();
    expect(screen.getByText("49.0000, 6.0000, 50.0000, 7.0000")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy UUID" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy resource identifier" })).toBeInTheDocument();
  });
});
