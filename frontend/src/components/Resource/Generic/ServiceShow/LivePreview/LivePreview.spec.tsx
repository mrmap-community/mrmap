import type { PropsWithChildren } from "react";
import {
  AdminContext,
  RecordContextProvider,
  testDataProvider,
} from "react-admin";

import { QueryClient } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import LivePreview from "./LivePreview";

const WMS_CODE = "http://www.opengis.net/spec/owc-geojson/1.0/req/wms";
const WFS_CODE = "http://www.opengis.net/spec/owc-geojson/1.0/req/wfs";

type ActiveProps = {
  name: string;
  folder?: string;
  active?: boolean;
  offerings?: {
    code: string;
    operations?: { code: string; method: string; href: string; active?: boolean }[];
  }[];
};
type ActiveFeature = {
  properties: ActiveProps;
  children: unknown[];
  getWmsOperationByCode?: (code: string) => { code: string; method: string; href: string; active?: boolean } | undefined;
  getWfsOperationByCode?: (code: string) => { code: string; method: string; href: string; active?: boolean } | undefined;
};

const state = vi.hoisted(() => ({
  addServiceByUrl: vi.fn(),
  addWMSByUrl: vi.fn(),
  addWFSByUrl: vi.fn(),
  navigate: vi.fn(),
  refetch: vi.fn(),
  active: [] as Record<string, unknown>[],
  loading: false,
  errorMessage: undefined as string | undefined,
  query: undefined as unknown,
  previewArgs: [] as unknown[],
}));

vi.mock("../../../../../context/HttpClientContext", () => ({
  API_BASE_URL: "https://mrmap.test",
}));
vi.mock("../../../../../react-ows-lib/ContextProvider/OwsContextBase", () => ({
  OwsContextBase: ({ children }: PropsWithChildren) => (
    <div data-testid="isolated-context">{children}</div>
  ),
  useOwsContextBase: () => ({
    addServiceByUrl: state.addServiceByUrl,
    addWMSByUrl: state.addWMSByUrl,
    addWFSByUrl: state.addWFSByUrl,
    isLoading: state.loading,
    errorMessage: state.errorMessage,
    owsContext: { getActiveFeatures: () => state.active },
  }),
}));
vi.mock("../../../../MapViewer/MapPreview", () => ({
  default: () => <div data-testid="map-preview" />,
}));
vi.mock("../../../../MapViewer/MapViewerBase", () => ({
  MapViewerBase: ({ children }: PropsWithChildren) => (
    <div data-testid="viewer-base">{children}</div>
  ),
}));
vi.mock("./PreviewMap", () => ({
  default: ({
    records,
    extent,
    onSelectRecord,
  }: {
    records?: unknown[];
    extent?: number[] | null;
    onSelectRecord?: (index: number) => void;
  }) => (
    <div data-testid="preview-map">
      {`records:${records?.length ?? 0}`}
      {extent ? ` extent:${extent.join(",")}` : ""}
      {onSelectRecord && (
        <button onClick={() => onSelectRecord(1)}>select-record</button>
      )}
    </div>
  ),
}));
vi.mock("./usePreview", () => {
  class PreviewFailure extends Error {
    constructor(public code: string) {
      super(code);
    }
  }
  return {
    PreviewFailure,
    serviceResource: {
      WMS: "WebMapService",
      WFS: "WebFeatureService",
      CSW: "CatalogueService",
    },
    usePreview: (...args: unknown[]) => {
      state.previewArgs = args;
      return state.query;
    },
  };
});
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => state.navigate,
}));

const polygon = {
  type: "Polygon",
  coordinates: [
    [
      [-10, -20],
      [30, -20],
      [30, 40],
      [-10, 40],
      [-10, -20],
    ],
  ],
};
const element = {
  id: "el1",
  identifier: "roads",
  title: "Roads",
  capabilitiesUrl: "/api/layer/el1/capabilities",
  bboxLatLon: polygon,
};
const i18nProvider = {
  translate: (key: string) => key,
  changeLocale: async () => {},
  getLocale: () => "en",
};

type ListFn = NonNullable<Parameters<typeof testDataProvider>[0]>["getList"];

const tree = (protocol: "WMS" | "WFS" | "CSW", getList?: unknown) => (
  <AdminContext
    dataProvider={testDataProvider({
      getList: (getList ??
        vi.fn().mockResolvedValue({ data: [element], total: 1})) as ListFn,
    })}
    i18nProvider={i18nProvider}
    queryClient={
      new QueryClient({ defaultOptions: { queries: { retry: false } } })
    }
  >
    <RecordContextProvider value={{ id: "service", title: "Service" }}>
      <LivePreview protocol={protocol} />
    </RecordContextProvider>
  </AdminContext>
);

const prepare = (
  protocol: "WMS" | "WFS" | "CSW",
  getList?: unknown,
) => render(tree(protocol, getList));

const expand = () => fireEvent.click(screen.getByText("livePreview.title"));

beforeEach(() => {
  vi.clearAllMocks();
  state.active = [];
  state.loading = false;
  state.errorMessage = undefined;
  state.previewArgs = [];
  state.query = {
    data: undefined,
    isFetching: false,
    error: null,
    refetch: state.refetch,
    supported: true,
  };
});

// the document request and the react-query round trips of the selection wait on
// promises which exceed the default timeout once the whole suite shares the CPU
vi.setConfig({ testTimeout: 20000 });

describe("live previews of a service", () => {
  it("asks the registry for the document of the chosen element alone", async () => {
    prepare("WMS");
    expect(screen.queryByTestId("isolated-context")).toBeNull();
    expand();
    expect(screen.getByTestId("isolated-context")).toBeInTheDocument();
    const calls = await waitFor(() => {
      expect(state.addServiceByUrl).toHaveBeenCalled();
      return state.addServiceByUrl.mock.calls;
    });
    const [href, headers, hook] = calls[0] as [
      string,
      unknown,
      (context: unknown, treeId: number) => unknown,
    ];
    // the element names its own document, and the preview asks for nothing else
    expect(href).toBe("https://mrmap.test/api/layer/el1/capabilities");
    expect(headers).toBeUndefined();
    expect(typeof hook).toBe("function");
    // the list the user chooses from is the registry's, not a discovery of the service
    expect(screen.getByText("livePreview.storedDiscovery")).toBeInTheDocument();
  });
  it("activates exactly the element of the document and navigates to the stored coverage", async () => {
    prepare("WMS");
    expand();
    const [, , hook] = (await waitFor(() => {
      expect(state.addServiceByUrl).toHaveBeenCalled();
      return state.addServiceByUrl.mock.calls[0];
    })) as [string, unknown, (context: unknown, treeId: number) => unknown];
    // while no document has arrived the preview names its state instead of guessing one
    expect(
      await screen.findByText("livePreview.errors.notAdvertised"),
    ).toBeInTheDocument();

    const leaf: { properties: Record<string, unknown>; children: unknown[] } = {
      properties: {
        name: "el1",
        title: "Roads",
        folder: "/1",
        offerings: [
          {
            code: WMS_CODE,
            operations: [
              { code: "GetMap", method: "GET", href: "https://upstream.test/wms" },
            ],
          },
        ],
      },
      children: [],
    };
    const context = { features: [leaf], bbox: null as number[] | null };
    (hook as (context: unknown, treeId: number) => unknown)(context, 1);
    expect(leaf.properties.active).toBe(true);
    expect(
      (
        (leaf.properties.offerings as Record<string, unknown>[])[0]
          .operations as Record<string, unknown>[]
      )[0].active,
    ).toBe(true);
    // what the registry stores about the element outranks the world the document could state
    expect(context.bbox).toEqual([-10, -20, 30, 40]);
  });
  it("hands the service to the viewer through the security proxy of this deployment", async () => {
    state.active = [
      {
        properties: {
          name: "el1",
          title: "Roads",
          folder: "/1",
          bbox: [-10, -20, 30, 40],
          offerings: [
            {
              code: WMS_CODE,
              operations: [
                { code: "GetMap", method: "GET", href: "https://upstream.test/wms" },
              ],
            },
          ],
        },
        children: [],
      },
    ];
    prepare("WMS");
    expand();
    await waitFor(() => expect(state.addServiceByUrl).toHaveBeenCalled());
    expect(screen.getByTestId("map-preview")).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", { name: "ra.action.mapviewer" }),
    );
    await waitFor(() => expect(state.addWMSByUrl).toHaveBeenCalledTimes(1));
    const [proxyHref, proxyHeaders] = state.addWMSByUrl.mock.calls[0] as [
      string,
      unknown,
    ];
    const proxy = new URL(proxyHref);
    expect(proxy.pathname).toBe("/mrmap-proxy/wms/service");
    expect(proxy.searchParams.get("REQUEST")).toBe("GetCapabilities");
    // no credential is handed over: the proxy answers on this origin (#835)
    expect(proxyHeaders).toBeUndefined();
    expect(state.navigate).toHaveBeenCalledWith("/viewer", {
      state: { previewExtent: [-10, -20, 30, 40] },
    });
  });
  it("names why the advertised feature type cannot be rendered here", async () => {
    state.active = [
      {
        properties: {
          title: "roads",
          folder: "/1",
          offerings: [
            {
              code: WFS_CODE,
              outputFormats: ["gml32"],
              operations: [
                { code: "GetFeature", method: "GET", href: "https://upstream.test/wfs" },
              ],
            },
          ],
        },
        children: [],
      },
    ];
    prepare("WFS");
    expand();
    await waitFor(() => expect(state.addServiceByUrl).toHaveBeenCalled());
    expect(
      await screen.findByText(/viewerUnsupported.resource/),
    ).toBeInTheDocument();
    expect(screen.getByText(/viewerUnsupported.format/)).toBeInTheDocument();
    // the feature type list asks by its own name
    expect(screen.getByLabelText("livePreview.featureType")).toBeInTheDocument();
  });
  it("names an element which carries no capabilities document", async () => {
    const getList = vi.fn().mockResolvedValue({
      data: [{ id: "el1", identifier: "roads", title: "Roads" }],
      total: 1,
    });
    prepare("WMS", getList);
    expand();
    expect(
      await screen.findByText("livePreview.errors.operation"),
    ).toBeInTheDocument();
    expect(state.addServiceByUrl).not.toHaveBeenCalled();
  });
  it("names a selection the registry does not know any longer", async () => {
    const getList = vi.fn(
      (
        _resource: string,
        { filter }: { filter?: Record<string, unknown> },
      ) =>
        filter?.identifier
          ? Promise.resolve({ data: [], total: 0 })
          : Promise.resolve({ data: [element], total: 1 }),
    );
    prepare("WMS", getList);
    expand();
    expect(
      await screen.findByText("livePreview.errors.stale"),
    ).toBeInTheDocument();
    expect(state.addServiceByUrl).not.toHaveBeenCalled();
  });
  it("reports a document which failed to arrive and asks for it again on retry", async () => {
    state.errorMessage = "upstream refused";
    prepare("WMS");
    expand();
    expect(
      await screen.findByText(/livePreview.errors.unavailable/),
    ).toBeInTheDocument();
    expect(screen.getByText(/upstream refused/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "ra.action.retry" }));
    await waitFor(() => expect(state.addServiceByUrl).toHaveBeenCalledTimes(2));
  });
  it("reports that the registry could not name the elements and offers a retry", async () => {
    const getList = vi.fn().mockRejectedValue(new Error("unreachable"));
    prepare("WFS", getList);
    expand();
    expect(
      await screen.findByText("livePreview.errors.discovery"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "ra.action.retry" }));
    await waitFor(() => expect(getList).toHaveBeenCalledTimes(2));
  });
  it("pages the catalogue through the preview operation and hands a registered link to the data preview", async () => {
    state.query = {
      data: {
        source: "Catalogue",
        fetchedAt: "2026-10-13T12:00:00Z",
        records: [
          {
            identifier: "rec1",
            title: "Live record",
            abstract: "abstract text",
            extent: [0, 0, 4, 8],
            previews: [
              { protocol: "WMS", serviceId: "svc2", selection: "roads", title: "Roads" },
            ],
          },
        ],
        start: 1,
        next: 0,
        matched: 1,
      },
      isFetching: false,
      error: null,
      refetch: state.refetch,
      supported: true,
    };
    const getList = vi
      .fn()
      .mockResolvedValue({ data: [element], total: 1 });
    prepare("CSW", getList);
    expand();
    expect(state.previewArgs?.[0]).toBe("CSW");
    expect(state.previewArgs?.[1]).toBe("service");
    expect(await screen.findByTestId("preview-map")).toHaveTextContent(
      "records:1",
    );
    expect(screen.getByText("rec1")).toBeInTheDocument();
    expect(screen.getByText("abstract text")).toBeInTheDocument();
    // a registered link opens the preview of its service through its own document
    fireEvent.click(
      await screen.findByRole("button", { name: "livePreview.previewLinked" }),
    );
    await waitFor(() =>
      expect(
        getList.mock.calls.some(
          ([, args]) =>
            (args as { meta?: { relatedResource?: { id?: string } } }).meta
              ?.relatedResource?.id === "svc2",
        ),
      ).toBe(true),
    );
  });
  it("names a failed catalogue page and retries it through the query", async () => {
    const { PreviewFailure } = await import("./usePreview");
    state.query = {
      data: undefined,
      isFetching: false,
      error: new PreviewFailure("denied"),
      refetch: state.refetch,
      supported: true,
    };
    prepare("CSW");
    expand();
    expect(
      await screen.findByText("livePreview.errors.denied"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "ra.action.retry" }));
    expect(state.refetch).toHaveBeenCalled();
  });
  it("narrow the elements of the list by their name", async () => {
    const getList = vi.fn().mockResolvedValue({ data: [element], total: 1 });
    prepare("WMS", getList);
    expand();
    await waitFor(() =>
      expect(getList).toHaveBeenCalledWith(
        "Layer",
        expect.objectContaining({
          filter: {},
          meta: {
            relatedResource: { resource: "WebMapService", id: "service" },
          },
        }),
      ),
    );
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "road" },
    });
    await waitFor(() =>
      expect(getList).toHaveBeenCalledWith(
        "Layer",
        expect.objectContaining({
          pagination: { page: 1, perPage: 25 },
          filter: expect.objectContaining({ search: "road" }),
        }),
      ),
    );
  });
  it("asks the registry for the element a changed selection names", async () => {
    const river = {
      id: "el2",
      identifier: "rivers",
      title: "Rivers",
      capabilitiesUrl: "/api/layer/el2/capabilities",
    };
    const getList = vi
      .fn()
      .mockResolvedValue({ data: [element, river], total: 2 });
    prepare("WMS", getList);
    expand();
    // the first named element becomes the selection and names the document
    await waitFor(() =>
      expect(getList).toHaveBeenCalledWith(
        "Layer",
        expect.objectContaining({
          pagination: { page: 1, perPage: 1 },
          filter: { identifier: "roads" },
        }),
      ),
    );
    fireEvent.mouseDown(screen.getByRole("combobox"));
    fireEvent.click(await screen.findByRole("option", { name: "Rivers" }));
    await waitFor(() =>
      expect(getList).toHaveBeenCalledWith(
        "Layer",
        expect.objectContaining({
          pagination: { page: 1, perPage: 1 },
          filter: { identifier: "rivers" },
        }),
      ),
    );
  });
  it("pages the element list of the data preview", async () => {
    const getList = vi.fn().mockResolvedValue({ data: [element], total: 30 });
    prepare("WMS", getList);
    expand();
    await waitFor(() => expect(screen.getByTestId("map-preview")).toBeInTheDocument());

    const next = screen.getByRole("button", { name: "ra.navigation.next" });
    expect(next).toBeEnabled();
    fireEvent.click(next);
    await waitFor(() =>
      expect(getList).toHaveBeenCalledWith(
        "Layer",
        expect.objectContaining({ pagination: { page: 2, perPage: 25 } }),
      ),
    );
    const previous = screen.getByRole("button", {
      name: "ra.navigation.previous",
    });
    expect(previous).toBeEnabled();
    fireEvent.click(previous);
    await waitFor(() =>
      expect(getList).toHaveBeenCalledWith(
        "Layer",
        expect.objectContaining({ pagination: { page: 1, perPage: 25 } }),
      ),
    );
  });
  it("shows a linked selection the list of elements does not name", async () => {
    state.query = {
      data: {
        source: "Catalogue",
        fetchedAt: "2026-10-13T12:00:00Z",
        records: [
          {
            identifier: "rec1",
            title: "Live record",
            abstract: "abstract text",
            extent: [0, 0, 4, 8],
            previews: [
              { protocol: "WMS", serviceId: "svc2", selection: "rivers", title: "Rivers" },
            ],
          },
        ],
        start: 1,
        next: 0,
        matched: 1,
      },
      isFetching: false,
      error: null,
      refetch: state.refetch,
      supported: true,
    };
    const getList = vi.fn().mockResolvedValue({ data: [element], total: 1 });
    prepare("CSW", getList);
    expand();
    fireEvent.click(
      await screen.findByRole("button", { name: "livePreview.previewLinked" }),
    );
    const select = await screen.findByRole("combobox", {
      name: "livePreview.layer",
    });
    // the linked selection is kept although no element of the list bears its name
    expect(select).toHaveTextContent("rivers");
    // and the preview asks the registry of the linked service for exactly it
    await waitFor(() =>
      expect(getList).toHaveBeenCalledWith(
        "Layer",
        expect.objectContaining({
          filter: { identifier: "rivers" },
          meta: {
            relatedResource: { resource: "WebMapService", id: "svc2" },
          },
        }),
      ),
    );
  });
  it("walks the positions of the discovery and points at the records of a page", async () => {
    state.query = {
      data: {
        source: "Catalogue",
        fetchedAt: "2026-10-13T12:00:00Z",
        records: [
          {
            identifier: "rec1",
            title: "Live record",
            abstract: "abstract text",
            extent: [0, 0, 4, 8],
            previews: [],
          },
          {
            identifier: "rec2",
            title: "Second record",
            abstract: "other text",
            extent: null,
            previews: [],
          },
        ],
        start: 1,
        next: 3,
        matched: 4,
      },
      isFetching: false,
      error: null,
      refetch: state.refetch,
      supported: true,
    };
    prepare("CSW");
    expand();
    expect(await screen.findByTestId("preview-map")).toHaveTextContent("records:2");
    expect(screen.getByTestId("preview-map")).toHaveTextContent("extent:0,0,4,8");
    // a record without a coverage or without a registered service says so
    fireEvent.mouseDown(screen.getByRole("combobox"));
    fireEvent.click(await screen.findByRole("option", { name: "Second record" }));
    expect(await screen.findByText("rec2")).toBeInTheDocument();
    expect(screen.getByText("livePreview.noCoverage")).toBeInTheDocument();
    expect(screen.getByText("livePreview.noRegistered")).toBeInTheDocument();
    expect(screen.getByTestId("preview-map")).not.toHaveTextContent("extent:");

    // the map hands its record back to the selection
    fireEvent.click(screen.getByRole("button", { name: "select-record" }));
    expect(screen.getByText("rec2")).toBeInTheDocument();

    // the announced position opens the next page from its own start
    const next = screen.getByRole("button", { name: "ra.navigation.next" });
    expect(next).toBeEnabled();
    fireEvent.click(next);
    await waitFor(() => expect(state.previewArgs?.[2]).toEqual({ start: 3 }));
    expect(await screen.findByText("rec1")).toBeInTheDocument();

    const previous = screen.getByRole("button", {
      name: "ra.navigation.previous",
    });
    expect(previous).toBeEnabled();
    fireEvent.click(previous);
    await waitFor(() => expect(state.previewArgs?.[2]).toEqual({ start: 1 }));

    // the refresh asks the stored discovery again for the very position
    fireEvent.click(screen.getByRole("button", { name: "ra.action.refresh" }));
    await waitFor(() => expect(state.refetch).toHaveBeenCalled());
  });
  it("activates exactly the features which serve the previewed layer", async () => {
    state.active = [
      {
        properties: {
          name: "el1",
          title: "Roads",
          folder: "/1",
          bbox: [-10, -20, 30, 40],
          offerings: [
            {
              code: WMS_CODE,
              operations: [
                { code: "GetMap", method: "GET", href: "https://upstream.test/wms" },
              ],
            },
          ],
        },
        children: [],
      },
    ];
    prepare("WMS");
    expand();
    await waitFor(() => expect(state.addServiceByUrl).toHaveBeenCalled());
    fireEvent.click(
      screen.getByRole("button", { name: "ra.action.mapviewer" }),
    );
    await waitFor(() => expect(state.addWMSByUrl).toHaveBeenCalledTimes(1));
    const onLoaded = state.addWMSByUrl.mock.calls[0][2] as (
      context: unknown,
      treeId: number,
    ) => unknown;

    const serving: ActiveFeature = {
      properties: {
        name: "roads",
        folder: "/1",
        offerings: [
          {
            code: WMS_CODE,
            operations: [
              { code: "GetMap", method: "GET", href: "https://upstream.test/wms?LAYERS=roads" },
            ],
          },
        ],
      },
      children: [],
      getWmsOperationByCode: (code: string) =>
        code === "GetMap"
          ? { code: "GetMap", method: "GET", href: "https://upstream.test/wms?LAYERS=roads" }
          : undefined,
    };
    const otherLayer: ActiveFeature = {
      properties: {
        name: "paths",
        folder: "/1",
        offerings: [
          {
            code: WMS_CODE,
            operations: [
              { code: "GetMap", method: "GET", href: "https://upstream.test/wms?layers=paths" },
            ],
          },
        ],
      },
      children: [],
      getWmsOperationByCode: (code: string) =>
        code === "GetMap"
          ? { code: "GetMap", method: "GET", href: "https://upstream.test/wms?layers=paths" }
          : undefined,
    };
    const outside: ActiveFeature = {
      properties: {
        name: "roads",
        folder: "/2",
        offerings: [
          {
            code: WMS_CODE,
            operations: [
              { code: "GetMap", method: "GET", href: "https://upstream.test/wms?layers=roads" },
            ],
          },
        ],
      },
      children: [],
      getWmsOperationByCode: (code: string) =>
        code === "GetMap"
          ? { code: "GetMap", method: "GET", href: "https://upstream.test/wms?layers=roads" }
          : undefined,
    };
    const withoutOperation: ActiveFeature = {
      properties: { name: "roads", folder: "/1", offerings: [] },
      children: [],
      getWmsOperationByCode: () => undefined,
    };
    const context = {
      features: [serving, otherLayer, outside, withoutOperation],
      bbox: null as number[] | null,
    };
    expect(onLoaded(context, 1)).toBe(context);
    // the feature which serves the previewed layer, however the world names its parameter
    expect(serving.properties.active).toBe(true);
    expect(
      (serving.properties.offerings as Record<string, unknown>[])[0]
        .operations,
    ).toEqual([expect.objectContaining({ active: true })]);
    // a feature of another layer stays inactive, as does one below another tree
    expect(otherLayer.properties.active).toBe(false);
    expect(outside.properties.active).toBeUndefined();
    expect(withoutOperation.properties.active).toBeUndefined();
    // the viewer navigates to the extent the preview showed
    expect(context.bbox).toEqual([-10, -20, 30, 40]);
  });
  it("hands a feature type to the viewer through the proxy and activates it", async () => {
    state.active = [
      {
        properties: {
          name: "roads",
          title: "Roads",
          folder: "/1",
          bbox: [0, 0, 4, 8],
          offerings: [
            {
              code: WFS_CODE,
              operations: [
                { code: "GetFeature", method: "GET", href: "https://upstream.test/wfs" },
              ],
            },
          ],
        },
        children: [],
      },
    ];
    prepare("WFS");
    expand();
    await waitFor(() => expect(state.addServiceByUrl).toHaveBeenCalled());
    fireEvent.click(
      screen.getByRole("button", { name: "ra.action.mapviewer" }),
    );
    await waitFor(() => expect(state.addWFSByUrl).toHaveBeenCalledTimes(1));
    const [proxyHref] = state.addWFSByUrl.mock.calls[0] as [string];
    const proxy = new URL(proxyHref);
    expect(proxy.pathname).toBe("/mrmap-proxy/wfs/service");
    expect(proxy.searchParams.get("SERVICE")).toBe("WFS");

    const getFeature: { code: string; method: string; href: string; active?: boolean } = {
      code: "GetFeature",
      method: "GET",
      href: "https://upstream.test/wfs?TYPENAME=roads",
    };
    const leaf: ActiveFeature = {
      properties: {
        name: "roads",
        folder: "/1",
        offerings: [{ code: WFS_CODE, operations: [getFeature] }],
      },
      children: [],
      getWfsOperationByCode: (code: string) =>
        code === "GetFeature" ? getFeature : undefined,
    };
    const context = { features: [leaf], bbox: null as number[] | null };
    const onLoaded = state.addWFSByUrl.mock.calls[0][2] as (
      context: unknown,
      treeId: number,
    ) => unknown;
    expect(onLoaded(context, 1)).toBe(context);
    expect(leaf.properties.active).toBe(true);
    expect(getFeature.active).toBe(true);
    expect(context.bbox).toEqual([0, 0, 4, 8]);
  });
});
