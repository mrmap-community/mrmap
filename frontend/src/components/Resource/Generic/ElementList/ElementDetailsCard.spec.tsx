import type { ReactNode } from "react";
import {
  AdminContext,
  ResourceContextProvider,
  testDataProvider,
  type RaRecord,
} from "react-admin";

import { fireEvent, render, screen } from "@testing-library/react";
import polyglotI18nProvider from "ra-i18n-polyglot";
import { beforeEach, describe, expect, it, vi } from "vitest";

import en from "../../../../i18n/en";
import { SelectedRecordContextProvider } from "../../../../jsonapi/components/SelectedRecordContext";
import ElementDetailsCard from "./ElementDetailsCard";

import "@testing-library/jest-dom/vitest";

/**
 * The details panel of a screen which lists the registered elements: what it
 * reads of the selected element and what it copies of it.
 */

const state = vi.hoisted(() => ({
  relations: undefined as RaRecord | undefined,
  asked: undefined as
    | { resource: string; id: unknown; meta: unknown; options: unknown }
    | undefined,
}));

vi.mock("react-admin", async () => ({
  ...(await vi.importActual<typeof import("react-admin")>("react-admin")),
  useGetOne: vi.fn(
    (
      resource: string,
      params: { id: unknown; meta?: unknown },
      options?: unknown,
    ) => {
      state.asked = {
        resource,
        id: params.id,
        meta: params.meta,
        options,
      };
      return { data: state.relations, isPending: false, error: undefined };
    },
  ),
}));

// the link to the owning service is answered by the schema machinery — the
// panel spec asks the described values and the copy actions
vi.mock("../../../../jsonapi/components/ReferenceField", () => ({
  default: () => <a href="#/WebMapService/wms-7/show">Weather WMS</a>,
}));

const writeText = vi.fn();

/** the row as the sparse fieldset of the list answers it */
const selectedLayer: RaRecord = {
  id: "layer-1",
  title: "Topographic maps",
  abstract: "Relief of the north",
  identifier: "topographic-maps-1",
  isActive: true,
  isBroken: false,
  service: { id: "wms-7" },
};

const renderCard = ({
  resource = "Layer",
  record = selectedLayer,
  footer,
}: {
  resource?: string;
  /** `null` for the screen state without a selection */
  record?: RaRecord | null;
  footer?: ReactNode;
} = {}) =>
  render(
    <AdminContext
      dataProvider={testDataProvider({})}
      i18nProvider={polyglotI18nProvider(() => en, "en")}
    >
      <ResourceContextProvider value={resource}>
        <SelectedRecordContextProvider record={record ?? undefined}>
          <ElementDetailsCard footer={footer} />
        </SelectedRecordContextProvider>
      </ResourceContextProvider>
    </AdminContext>,
  );

const chipLabels = (container: HTMLElement) =>
  Array.from(container.querySelectorAll(".MuiChip-label")).map(
    (label) => label.textContent,
  );

beforeEach(() => {
  state.relations = undefined;
  state.asked = undefined;
  writeText.mockReset();
  writeText.mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
});

describe("ElementDetailsCard", () => {
  it("asks the relations of the selected element only", () => {
    renderCard();
    expect(state.asked).toMatchObject({
      resource: "Layer",
      id: "layer-1",
      meta: { jsonApiParams: { include: "keywords,referenceSystems" } },
      options: { enabled: true },
    });
  });

  it("asks nothing while no element is selected", () => {
    renderCard({ record: null });
    expect(state.asked).toMatchObject({ options: { enabled: false } });
    expect(
      screen.getByText("Select an element to see its details."),
    ).toBeInTheDocument();
  });

  it("describes the element with its keywords, its reference systems and its extent", () => {
    state.relations = {
      id: "layer-1",
      keywords: [
        { id: "1", stringRepresentation: "inspire" },
        { id: "2", stringRepresentation: "topography" },
      ],
      referenceSystems: [{ id: "3", stringRepresentation: "EPSG:25832" }],
      bbox: {
        type: "Polygon",
        coordinates: [[[6, 49], [7, 49], [7, 50], [6, 50], [6, 49]]],
      },
    };
    const { container } = renderCard();

    expect(screen.getByText("Keywords")).toBeInTheDocument();
    expect(screen.getByText("Reference systems")).toBeInTheDocument();
    expect(screen.getByText("Bounding box")).toBeInTheDocument();
    // the four degrees of the corners, which is what a reader hands a client
    expect(screen.getByText("49.0000, 6.0000, 50.0000, 7.0000")).toBeInTheDocument();
    expect(chipLabels(container)).toEqual(
      expect.arrayContaining(["inspire", "topography", "EPSG:25832"]),
    );
  });

  it("leaves a described value out when the element does not have it", () => {
    state.relations = { id: "layer-1", keywords: [], referenceSystems: [] };
    renderCard();
    expect(screen.queryByText("Keywords")).not.toBeInTheDocument();
    expect(screen.queryByText("Reference systems")).not.toBeInTheDocument();
    expect(screen.queryByText("Bounding box")).not.toBeInTheDocument();
    // the identity the row already answered stays — the panel is never empty
    expect(screen.getByText("Topographic maps")).toBeInTheDocument();
  });

  it("leads a feature type with the system it answers a GetFeature in", () => {
    state.relations = {
      id: "type-1",
      referenceSystems: [
        { id: "3", stringRepresentation: "EPSG:25832" },
        { id: "4", stringRepresentation: "EPSG:4326" },
      ],
      defaultReferenceSystem: { id: "4", stringRepresentation: "EPSG:4326" },
    };
    const { container } = renderCard({
      resource: "FeatureType",
      record: { ...selectedLayer, id: "type-1", service: { id: "wfs-3" } },
    });

    expect(state.asked).toMatchObject({
      resource: "FeatureType",
      meta: {
        jsonApiParams: {
          include: "keywords,referenceSystems,defaultReferenceSystem",
        },
      },
    });
    const labels = chipLabels(container);
    expect(labels.indexOf("EPSG:4326")).toBeLessThan(
      labels.indexOf("EPSG:25832"),
    );
  });

  it("copies the technical values a reader hands a client", () => {
    renderCard();
    fireEvent.click(screen.getByRole("button", { name: "Copy UUID" }));
    expect(writeText).toHaveBeenCalledWith("layer-1");

    fireEvent.click(
      screen.getByRole("button", { name: "Copy resource identifier" }),
    );
    expect(writeText).toHaveBeenCalledWith("topographic-maps-1");
    expect(
      screen.getByText("Name in the service: topographic-maps-1"),
    ).toBeInTheDocument();
  });

  it("offers no name to copy for an element the service named none", () => {
    renderCard({
      record: { ...selectedLayer, identifier: undefined },
    });
    expect(
      screen.queryByRole("button", { name: "Copy resource identifier" }),
    ).not.toBeInTheDocument();
    // the uuid is the primary key — it is always there to copy
    expect(screen.getByRole("button", { name: "Copy UUID" })).toBeInTheDocument();
  });

  it("hands the buttons of the caller to the card below the description", () => {
    renderCard({ footer: <button type="button">Open in map viewer</button> });
    expect(
      screen.getByRole("button", { name: "Open in map viewer" }),
    ).toBeInTheDocument();
  });
});
