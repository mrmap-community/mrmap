import type { ReactNode } from "react";
import {
  AdminContext,
  type AuthProvider,
  ResourceContextProvider,
  testDataProvider,
  type RaRecord,
} from "react-admin";

import { render, screen, waitFor } from "@testing-library/react";
import polyglotI18nProvider from "ra-i18n-polyglot";
import { beforeEach, describe, expect, it, vi } from "vitest";

import en from "../../../../i18n/en";
import { SelectedRecordContextProvider } from "../../../../jsonapi/components/SelectedRecordContext";
import ElementListAside from "./ElementListAside";

import "@testing-library/jest-dom/vitest";

/**
 * The aside of the screens which list the registered elements: the details of
 * the selected element above the recent changes, and the cards the screen adds
 * below them.
 */

const state = vi.hoisted(() => ({ hasHistory: true }));
vi.mock("../../../../jsonapi/hooks/useOperation", () => ({
  default: () => (state.hasHistory ? {} : undefined),
}));
// the feed itself is the changelog machinery of the changelog screen — the
// aside spec asks when the card appears and what its subheader names
vi.mock("../History/HistoryList", () => ({
  default: ({ resource, related }: { resource?: string; related?: string }) => (
    <div>
      events of {resource} for {related}
    </div>
  ),
}));
// the reference of the owning service is answered by the schema machinery —
// the aside spec asks the identity, the state and the changelog
vi.mock("../../../../jsonapi/components/ReferenceField", () => ({
  default: () => <a href="#/WebMapService/wms-7/show">Weather WMS</a>,
}));

const selectedLayer = {
  id: "layer-1",
  title: "Topographic maps",
  abstract: "Relief of the north",
  isActive: true,
  isBroken: false,
  service: { id: "wms-7" },
};

const renderAside = ({
  resource = "Layer",
  record,
  children,
  authProvider,
}: {
  resource?: string;
  record?: RaRecord;
  children?: ReactNode;
  authProvider?: AuthProvider;
} = {}) =>
  render(
    <AdminContext
      authProvider={authProvider}
      dataProvider={testDataProvider({})}
      i18nProvider={polyglotI18nProvider(() => en, "en")}
    >
      <ResourceContextProvider value={resource}>
        <SelectedRecordContextProvider record={record}>
          <ElementListAside>{children}</ElementListAside>
        </SelectedRecordContextProvider>
      </ResourceContextProvider>
    </AdminContext>,
  );

beforeEach(() => {
  state.hasHistory = true;
});

describe("ElementListAside", () => {
  it("shows the identity, the description and the state of the selected element", () => {
    renderAside({ record: selectedLayer });
    expect(
      screen.getByText("Details of the selected element"),
    ).toBeInTheDocument();
    expect(screen.getByText("Topographic maps")).toBeInTheDocument();
    expect(screen.getByText("Identifier: layer-1")).toBeInTheDocument();
    expect(screen.getByText("Relief of the north")).toBeInTheDocument();
    expect(screen.getByText("Active")).toBeInTheDocument();
    expect(screen.getByText("Weather WMS")).toBeInTheDocument();
  });

  it("names the click which answers the details when nothing is selected", () => {
    renderAside();
    expect(
      screen.getByText("Select an element to see its details."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Topographic maps")).not.toBeInTheDocument();
  });

  it("asks the changelog of the selected element and names it", () => {
    renderAside({ record: selectedLayer });
    expect(screen.getByText("Recent changes")).toBeInTheDocument();
    expect(
      screen.getByText("Latest 10 changes to Topographic maps"),
    ).toBeInTheDocument();
    expect(screen.getByText("events of HistoricalLayer for Layer")).toBeInTheDocument();
  });

  it("asks the changelog of all elements while nothing is selected", () => {
    renderAside();
    expect(
      screen.getByText("Latest 10 changes across all elements"),
    ).toBeInTheDocument();
  });

  it("leaves the changelog out when the api answers none for the resource", () => {
    state.hasHistory = false;
    renderAside({ record: selectedLayer });
    expect(screen.queryByText("Recent changes")).not.toBeInTheDocument();
    expect(screen.queryByText("events of HistoricalLayer for Layer")).not.toBeInTheDocument();
    // the details stay — they answer the record, not the changelog
    expect(screen.getByText("Topographic maps")).toBeInTheDocument();
  });

  it("keeps a denied history feed closed when its endpoint exists", async () => {
    const canAccess = vi.fn().mockResolvedValue(false);
    renderAside({
      record: selectedLayer,
      authProvider: { login: vi.fn(), logout: vi.fn(), checkAuth: vi.fn(), checkError: vi.fn(), canAccess },
    });
    await waitFor(() => expect(canAccess).toHaveBeenCalledWith(
      expect.objectContaining({ action: "list", resource: "HistoricalLayer" }),
    ));
    expect(screen.queryByText("Recent changes")).not.toBeInTheDocument();
    expect(screen.getByText("Topographic maps")).toBeInTheDocument();
  });

  it("shows the cards of the screen below the changelog", () => {
    renderAside({
      record: selectedLayer,
      children: <div>viewer of the owning service</div>,
    });
    expect(screen.getByText("viewer of the owning service")).toBeInTheDocument();
  });
});
