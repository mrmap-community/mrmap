import type { PropsWithChildren } from "react";
import {
  AdminContext,
  RecordContextProvider,
  testDataProvider,
} from "react-admin";

import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import appI18nProvider from "../../../../providers/i18nProvider";
import ServicePreviewImage, { PreviewImage } from "./ServicePreviewImage";

const WMS_CODE = "http://www.opengis.net/spec/owc-geojson/1.0/req/wms";
const WFS_CODE = "http://www.opengis.net/spec/owc-geojson/1.0/req/wfs";

/** A layer of an appended document which the viewer can draw with its GetMap. */
const renderableLayer = {
  properties: {
    name: "roads",
    folder: "/1",
    active: true,
    offerings: [
      {
        code: WMS_CODE,
        operations: [
          {
            code: "GetMap",
            method: "GET",
            href: "https://upstream.test/wms?REQUEST=GetMap&LAYERS=roads",
            active: true,
          },
        ],
      },
    ],
  },
};

/** A feature type answered as GeoJSON in WGS 84: drawable in the browser. */
const renderableFeatureType = {
  properties: {
    name: "buildings",
    folder: "/1",
    active: true,
    offerings: [
      {
        code: WFS_CODE,
        defaultCrs: "EPSG:4326",
        outputFormats: ["application/json", "gml3.2"],
        operations: [
          {
            code: "GetFeature",
            method: "GET",
            href: "https://upstream.test/wfs?REQUEST=GetFeature",
            active: true,
          },
        ],
      },
    ],
  },
};

/** A feature type the api answers only as GML: the browser cannot draw it. */
const gmlOnlyFeatureType = {
  properties: {
    name: "buildings",
    folder: "/1",
    active: true,
    offerings: [
      {
        code: WFS_CODE,
        defaultCrs: "EPSG:4326",
        outputFormats: ["gml3.2"],
        operations: [
          {
            code: "GetFeature",
            method: "GET",
            href: "https://upstream.test/wfs?REQUEST=GetFeature",
            active: true,
          },
        ],
      },
    ],
  },
};

const state = vi.hoisted(() => ({
  addServiceByUrl: vi.fn(),
  active: [] as unknown[],
  loading: false,
  errorMessage: undefined as string | undefined,
  previewExtent: undefined as number[] | null | undefined,
}));

vi.mock("../../../../context/HttpClientContext", () => ({
  API_BASE_URL: "https://mrmap.test",
}));
vi.mock("../../../../react-ows-lib/ContextProvider/OwsContextBase", () => ({
  OwsContextBase: ({ children }: PropsWithChildren) => (
    <div data-testid="isolated-context">{children}</div>
  ),
  useOwsContextBase: () => ({
    addServiceByUrl: state.addServiceByUrl,
    isLoading: state.loading,
    errorMessage: state.errorMessage,
    owsContext: { getActiveFeatures: () => state.active },
  }),
}));
vi.mock("../../../MapViewer/MapPreview", () => ({
  default: () => <div data-testid="map-preview" />,
}));
vi.mock("../../../MapViewer/MapViewerBase", () => ({
  MapViewerBase: ({
    children,
    previewExtent,
  }: PropsWithChildren<{ previewExtent?: number[] | null }>) => {
    state.previewExtent = previewExtent;
    return <div data-testid="viewer-base">{children}</div>;
  },
}));

const i18nProvider = {
  translate: (key: string) => key,
  changeLocale: async () => {},
  getLocale: () => "en",
};

const wmsRecord = {
  id: "wms-1",
  title: "Topographic maps",
  operationUrls: [{ operation: 1, method: 1, url: "https://upstream.test/wms" }],
  xmlBackupFileSecured: "https://mrmap.test/mrmap-proxy/wms/1",
};
const wfsRecord = { id: "wfs-1", title: "Buildings", operationUrls: [{ operation: 1, method: 1, url: "https://upstream.test/wfs" }] };

const prepare = (
  record: Parameters<typeof RecordContextProvider>[0]["value"],
  protocol?: "WMS" | "WFS",
  provider: typeof appI18nProvider = i18nProvider,
) =>
  render(
    <AdminContext dataProvider={testDataProvider()} i18nProvider={provider}>
      <RecordContextProvider value={record}>
        <ServicePreviewImage protocol={protocol} />
      </RecordContextProvider>
    </AdminContext>,
  );

beforeEach(() => {
  vi.clearAllMocks();
  state.active = [];
  state.loading = false;
  state.errorMessage = undefined;
  state.previewExtent = undefined;
});

describe("the thumbnail of a service", () => {
  it("renders nothing without a record", () => {
    const { container } = prepare(undefined, "WMS");
    expect(container).toBeEmptyDOMElement();
    expect(state.addServiceByUrl).not.toHaveBeenCalled();
  });

  it("renders nothing for a protocol the browser does not draw", () => {
    const { container } = prepare(wmsRecord, undefined);
    expect(container).toBeEmptyDOMElement();
    expect(state.addServiceByUrl).not.toHaveBeenCalled();
  });

  it("asks the api for the secured capabilities document of a web map service", () => {
    prepare(wmsRecord, "WMS");
    expect(screen.getByTestId("isolated-context")).toBeInTheDocument();
    expect(state.addServiceByUrl).toHaveBeenCalledTimes(1);
    expect(state.addServiceByUrl.mock.calls[0][0]).toContain("upstream.test/wms");
    fireEvent.click(screen.getByLabelText("serviceShow.useProxy"));
    const [href, headers, beforeSetHook] = state.addServiceByUrl.mock.calls[1];
    expect(href).toContain("mrmap-proxy/wms/1");
    expect(href).toContain("SERVICE=WMS");
    expect(href).toContain("REQUEST=GetCapabilities");
    // no headers: the session cookie of the browser travels with the request on its own
    expect(headers).toBeUndefined();
    // the activation of the whole service, not of a hand-built single request
    expect(beforeSetHook).toBeTypeOf("function");
  });

  it("asks the wfs proxy of the api for the document of a web feature service", () => {
    prepare(wfsRecord, "WFS");
    expect(state.addServiceByUrl).toHaveBeenCalledTimes(1);
    expect(state.addServiceByUrl.mock.calls[0][0]).toContain("upstream.test/wfs");
    fireEvent.click(screen.getByLabelText("serviceShow.useProxy"));
    const [href] = state.addServiceByUrl.mock.calls[1];
    expect(href).toContain("/mrmap-proxy/wfs/wfs-1");
    expect(href).toContain("SERVICE=WFS");
    expect(href).toContain("REQUEST=GetCapabilities");
  });

  it("falls back to the stored GetCapabilities operation url", () => {
    prepare(
      {
        id: "wms-2",
        title: "Without a secured document",
        operationUrls: [
          { method: 1, operation: 1, url: "https://upstream.test/wms?service=WMS" },
        ],
      },
      "WMS",
    );
    expect(state.addServiceByUrl).toHaveBeenCalledTimes(1);
    const [href] = state.addServiceByUrl.mock.calls[0];
    expect(href).toContain("upstream.test/wms");
    expect(href).toContain("REQUEST=GetCapabilities");
  });

  it("shows the placeholder when the stored document url cannot be read", () => {
    prepare(
      {
        id: "wms-4",
        title: "Unparseable",
        operationUrls: [{ method: 1, operation: 1, url: "http://[" }],
      },
      "WMS",
    );
    expect(state.addServiceByUrl).not.toHaveBeenCalled();
    expect(screen.getByText("serviceShow.previewNotAdvertised")).toBeInTheDocument();
  });

  it("names the service in the placeholder when it stores no document at all", () => {
    prepare({ id: "wms-3", title: "Broken", operationUrls: [] }, "WMS");
    expect(state.addServiceByUrl).not.toHaveBeenCalled();
    expect(screen.getByText("serviceShow.previewNotAdvertised")).toBeInTheDocument();
  });

  it("announces loading while the document arrives", () => {
    state.loading = true;
    prepare(wmsRecord, "WMS");
    expect(screen.getByRole("status", { name: "serviceShow.previewLoading" })).toBeInTheDocument();
  });

  it.each([["en", "Retry"], ["de", "Erneut versuchen"]])("offers a translated retry in %s", async (locale, label) => {
    await appI18nProvider.changeLocale(locale);
    state.errorMessage = "The upstream service did not answer.";
    prepare(wmsRecord, "WMS", appI18nProvider);
    fireEvent.click(screen.getByRole("button", { name: label }));
    expect(state.addServiceByUrl).toHaveBeenCalledTimes(2);
  });

  it("does not ask again when the record is refetched with the same document", () => {
    const first = prepare(wmsRecord, "WMS");
    expect(state.addServiceByUrl).toHaveBeenCalledTimes(1);
    // a refetch of the list hands over a new object for the same service
    first.rerender(
      <AdminContext dataProvider={testDataProvider()} i18nProvider={i18nProvider}>
        <RecordContextProvider value={{ ...wmsRecord, title: "Renamed" }}>
          <ServicePreviewImage protocol="WMS" />
        </RecordContextProvider>
      </AdminContext>,
    );
    expect(state.addServiceByUrl).toHaveBeenCalledTimes(1);
  });

  it("draws the viewer when the document advertises a renderable layer", () => {
    state.active = [renderableLayer];
    prepare(
      { ...wmsRecord, bboxLatLon: { type: "Polygon", coordinates: [[[-10, -20], [30, -20], [30, 40], [-10, 40], [-10, -20]]] } },
      "WMS",
    );
    expect(screen.getByTestId("viewer-base")).toBeInTheDocument();
    expect(screen.getByTestId("map-preview")).toBeInTheDocument();
    // the map is navigated to the coverage stored for the service
    expect(state.previewExtent).toEqual([-10, -20, 30, 40]);
  });

  it("draws the viewer for a feature type advertised as GeoJSON", () => {
    state.active = [renderableFeatureType];
    prepare(wfsRecord, "WFS");
    expect(screen.getByTestId("map-preview")).toBeInTheDocument();
  });

  it("shows the placeholder instead of a map for a GML only feature type", () => {
    state.active = [gmlOnlyFeatureType];
    prepare(wfsRecord, "WFS");
    expect(screen.queryByTestId("map-preview")).toBeNull();
    expect(screen.getByText("serviceShow.previewNotAdvertised")).toBeInTheDocument();
  });

  it("shows the placeholder when the document arrived without any activated resource", () => {
    state.active = [];
    prepare(wmsRecord, "WMS");
    expect(screen.queryByTestId("map-preview")).toBeNull();
    expect(screen.getByText("serviceShow.previewNotAdvertised")).toBeInTheDocument();
  });
});

describe("the placeholder image itself", () => {
  const placeholder = (props: Parameters<typeof PreviewImage>[0]) =>
    render(
      <AdminContext dataProvider={testDataProvider()} i18nProvider={i18nProvider}>
        <PreviewImage {...props} />
      </AdminContext>,
    );

  it("shows an image which loaded", () => {
    placeholder({ src: "https://example.com/map.png", alt: "a map" });
    const image = screen.getByAltText("a map");
    expect(image).toHaveAttribute("src", "https://example.com/map.png");
    // the skeleton announces loading until the image reports itself loaded
    expect(screen.getByRole("status", { name: "serviceShow.previewLoading" })).toBeInTheDocument();
    fireEvent.load(image);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("announces loading until the image loaded", () => {
    placeholder({
      src: "https://example.com/map.png",
      alt: "a map",
      loadingLabel: "loading it",
    });
    expect(screen.getByRole("status", { name: "loading it" })).toBeInTheDocument();
    fireEvent.load(screen.getByAltText("a map"));
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("says the label of unavailability when the image failed", () => {
    placeholder({
      src: "https://example.com/map.png",
      alt: "a map",
      unavailableLabel: "no image",
    });
    fireEvent.error(screen.getByAltText("a map"));
    expect(screen.getByText("no image")).toBeInTheDocument();
    expect(screen.queryByAltText("a map")).toBeNull();
  });

  it("says the label of unavailability when it has no source at all", () => {
    placeholder({ alt: "a map", unavailableLabel: "never advertised" });
    expect(screen.getByText("never advertised")).toBeInTheDocument();
  });
});
