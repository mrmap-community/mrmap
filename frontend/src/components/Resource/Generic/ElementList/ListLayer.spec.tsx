import {
  AdminContext,
  RecordContextProvider,
  ResourceContextProvider,
  testDataProvider,
  type RaRecord,
} from "react-admin";

import { render, screen } from "@testing-library/react";
import polyglotI18nProvider from "ra-i18n-polyglot";
import { describe, expect, it, vi } from "vitest";

import en from "../../../../i18n/en";
import { SelectedRecordContextProvider } from "../../../../jsonapi/components/SelectedRecordContext";
import ElementMapViewerButton from "./ElementMapViewerButton";
import { FEATURE_TYPE_LIST_FIELDS } from "./ListFeatureType";
import { LAYER_LIST_FIELDS } from "./ListLayer";

import "@testing-library/jest-dom/vitest";

/**
 * The row action which opens one layer in the map viewer.
 *
 * The layer must be opened by its own secured capabilities document, which the
 * api answers per layer (`registry/helper/resource_capabilities.py`), while the
 * tree of the viewer keeps adding the owning service. A layer which the api
 * did not answer a document for cannot be opened alone — the button says
 * nothing instead of opening the whole service behind its users.
 */

interface ViewerProps {
  capabilititesUrl?: string;
  wmsRecord?: RaRecord;
  element?: RaRecord;
  protocol?: string;
}

// the real button drives the whole ows context — the spec asks which document
// and which service the button is handed, not what the viewer makes of them
vi.mock("../../WebMapService/Button/MapViewerButton", () => ({
  default: ({ capabilititesUrl, wmsRecord, element }: ViewerProps) => (
    <div
      data-testid="viewer"
      data-url={capabilititesUrl}
      data-service={wmsRecord?.id}
      data-layer={element?.id}
    />
  ),
}));
vi.mock("../../WebFeatureService/Button/MapViewerButton", () => ({
  default: ({ capabilititesUrl, wfsRecord, element }: ViewerProps & { wfsRecord?: RaRecord }) => (
    <span data-testid="wfs" data-url={capabilititesUrl} data-service={wfsRecord?.id} data-type={element?.id} />
  ),
}));
vi.mock("../../Generic/ServiceShow/SelectedElementViewerCard", () => ({
  default: () => <div>viewer of the service</div>,
}));
// the screens themselves are composed of the schema driven list machinery —
// this spec is about the button alone
vi.mock("./ElementList", () => ({ default: () => null }));
vi.mock("./ElementListAside", () => ({ default: () => null }));

const layer = {
  id: "layer-1",
  title: "Topographic maps",
  capabilitiesUrl:
    "https://registry.example/api/layers/layer-1/getcapabilities/",
  service: { id: "wms-7" },
};

const tree = ({
  rowRecord,
  selectedRecord,
  namedRecord,
  resource = "Layer",
}: {
  rowRecord?: RaRecord;
  selectedRecord?: RaRecord;
  namedRecord?: RaRecord;
  resource?: string;
} = {}) => (
  <AdminContext
    dataProvider={testDataProvider({})}
    i18nProvider={polyglotI18nProvider(() => en, "en")}
  >
    <ResourceContextProvider value={resource}>
      <SelectedRecordContextProvider record={selectedRecord}>
        <RecordContextProvider value={rowRecord}>
          <ElementMapViewerButton record={namedRecord} size="small" />
        </RecordContextProvider>
      </SelectedRecordContextProvider>
    </ResourceContextProvider>
  </AdminContext>
);

const renderButton = (
  records?: Parameters<typeof tree>[0],
) => render(tree(records));

describe("ElementMapViewerButton", () => {
  it.each(["rowRecord", "selectedRecord"])("opens the WFS document of the %s", (source) => {
    const type = { id: "type-1", service: { id: "wfs-2" }, capabilitiesUrl: "/type-1/capabilities" };
    renderButton({ resource: "FeatureType", [source]: type });
    const button = screen.getByTestId("wfs");
    expect(button).toHaveAttribute("data-url", type.capabilitiesUrl);
    expect(button).toHaveAttribute("data-service", type.service.id);
    expect(button).toHaveAttribute("data-type", type.id);
  });

  it("opens the layer of the row by its own capabilities document", () => {
    renderButton({ rowRecord: layer });
    const viewer = screen.getByTestId("viewer");
    expect(viewer.getAttribute("data-url")).toBe(layer.capabilitiesUrl);
    // the tree of the viewer still adds the owning service — the button asks
    // it for its operations while the document names the single layer
    expect(viewer.getAttribute("data-service")).toBe("wms-7");
    expect(viewer.getAttribute("data-layer")).toBe("layer-1");
  });

  it("opens the selected layer when it stands outside a row", () => {
    // a caller outside the row can name the current selection explicitly
    renderButton({ selectedRecord: layer });
    const viewer = screen.getByTestId("viewer");
    expect(viewer.getAttribute("data-url")).toBe(layer.capabilitiesUrl);
    expect(viewer.getAttribute("data-service")).toBe("wms-7");
  });

  it("hands the document of the layer which the panel selects next", () => {
    // the aside keeps its action mounted while its user picks the next layer,
    // so the button is never remounted: it has to name the document of the
    // layer which is selected now, not the one of the layer before it.
    const other = {
      id: "layer-2",
      title: "Chlorophyll",
      capabilitiesUrl:
        "https://registry.example/api/layers/layer-2/getcapabilities/",
      service: { id: "wms-8" },
    };
    const view = renderButton({ selectedRecord: layer });
    expect(screen.getByTestId("viewer").getAttribute("data-url")).toBe(
      layer.capabilitiesUrl,
    );

    view.rerender(tree({ selectedRecord: other }));

    const viewer = screen.getByTestId("viewer");
    expect(viewer.getAttribute("data-url")).toBe(other.capabilitiesUrl);
    expect(viewer.getAttribute("data-service")).toBe("wms-8");
    expect(viewer.getAttribute("data-layer")).toBe("layer-2");
  });

  it("prefers the record it is handed over row and selection", () => {
    renderButton({
      rowRecord: { id: "other", capabilitiesUrl: "https://x/other", service: { id: "s" } },
      namedRecord: layer,
    });
    expect(screen.getByTestId("viewer").getAttribute("data-url")).toBe(
      layer.capabilitiesUrl,
    );
  });

  it("says nothing when the api answered no capabilities document", () => {
    // without the per-layer document the viewer could only open the whole
    // service — which the row button must never silently do
    renderButton({
      rowRecord: { id: "layer-1", title: "x", service: { id: "wms-7" } },
    });
    expect(screen.queryByTestId("viewer")).not.toBeInTheDocument();
  });

  it("says nothing when the row answers no owning service", () => {
    renderButton({
      rowRecord: { id: "layer-1", capabilitiesUrl: "https://x/layer" },
    });
    expect(screen.queryByTestId("viewer")).not.toBeInTheDocument();
  });

  it("says nothing without any record at all", () => {
    renderButton();
    expect(screen.queryByTestId("viewer")).not.toBeInTheDocument();
  });
});

describe("sparse fieldset of the element screens", () => {
  /**
   * The rows are answered by a sparse fieldset, so every attribute the columns
   * and the details panel read has to be named in it — an attribute which is
   * left out simply never appears, without an error anywhere.
   */
  const shownToAReader = [
    "id",
    "title",
    "abstract",
    "string_representation",
    "identifier",
    "hits",
    "date_stamp",
    "service",
  ];

  it("answers the layers the rows and the panel show", () => {
    // the states give the status column its chip, capabilities_url the row
    // button its own document
    expect(LAYER_LIST_FIELDS).toEqual(
      expect.arrayContaining([...shownToAReader, "is_active", "is_broken", "capabilities_url"]),
    );
  });

  it("answers the feature types the rows and the panel show", () => {
    expect(FEATURE_TYPE_LIST_FIELDS).toEqual(
      expect.arrayContaining([...shownToAReader, "is_active", "is_broken", "capabilities_url"]),
    );
  });
});
