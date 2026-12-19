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
  }: {
    records?: unknown[];
    extent?: number[] | null;
  }) => (
    <div data-testid="preview-map">
      {`records:${records?.length ?? 0}`}
      {extent ? ` extent:${extent.join(",")}` : ""}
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
});
