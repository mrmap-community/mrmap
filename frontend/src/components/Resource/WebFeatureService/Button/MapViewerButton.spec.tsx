import type { ReactNode } from "react";

import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import WfsMapViewerButton from "./MapViewerButton";

const state = vi.hoisted(() => ({
  record: { id: "service" } as Record<string, unknown>,
  query: {
    data: undefined as Record<string, unknown> | undefined,
    isLoading: false,
  },
  context: { features: [] as object[] },
  getOne: vi.fn(),
  refetch: vi.fn(),
  addWFSByUrl: vi.fn(),
  resetContext: vi.fn(),
  navigate: vi.fn(),
}));

vi.mock("react-admin", () => ({
  Button: ({
    label,
    onClick,
    disabled,
    children,
  }: {
    label: string;
    onClick?: (event: React.MouseEvent<HTMLButtonElement>) => void;
    disabled?: boolean;
    children?: ReactNode;
  }) => (
    <button disabled={disabled} onClick={onClick}>
      {children}
      {label}
    </button>
  ),
  useGetOne: (resource: string, params: { id?: string }) => {
    state.getOne(resource, params);
    return { ...state.query, refetch: state.refetch };
  },
  useRecordContext: (props?: { record?: { id: string } }) => props?.record ?? state.record,
  useTranslate: () => (key: string) => key,
}));
vi.mock("react-router-dom", () => ({
  useNavigate: () => state.navigate,
}));
vi.mock("../../../../react-ows-lib/ContextProvider/OwsContextBase", () => ({
  useOwsContextBase: () => ({
    owsContext: state.context,
    addWFSByUrl: state.addWFSByUrl,
    resetContext: state.resetContext,
  }),
}));

const operationUrls = [
  { operation: 1, method: 1, url: "https://wfs.example.test/ows" },
];
const featuretypes = [
  { id: "ft1", identifier: "roads", title: "Roads" },
  { id: "ft2", identifier: "rivers", title: "Rivers" },
];
const service = { id: "service", title: "WFS", operationUrls, featuretypes };

/** a context shaped like the appended WFS tree, for inspecting the beforeSetHook */
const wfsContext = () =>
  ["roads", "rivers"].map((identifier) => {
    const operation: Record<string, unknown> = {
      href: `https://wfs.example.test/ows?TYPENAME=${identifier}`,
    };
    const properties: Record<string, unknown> = { folder: `/1/${identifier}` };
    return {
      properties,
      getWfsOffering: () => ({}),
      getWfsOperationByCode: () => operation,
      operation,
    };
  });

beforeEach(() => {
  vi.clearAllMocks();
  state.record = { id: "service", operationUrls };
  state.query.data = undefined;
  state.query.isLoading = false;
  state.context = { features: [] };
});

const clickAndLoad = () => {
  const view = render(<WfsMapViewerButton />);
  fireEvent.click(screen.getByRole("button", { name: "ra.action.mapviewer" }));
  expect(state.refetch).toHaveBeenCalledOnce();
  state.query.data = service;
  view.rerender(<WfsMapViewerButton />);
  return view;
};

describe("wfs map viewer button", () => {
  it("opens the selected type's document using its owning service from a list row", () => {
    state.record = featuretypes[0];
    state.query.data = service;
    const url = "https://registry.example/types/ft1/capabilities";
    render(<WfsMapViewerButton wfsRecord={service} element={featuretypes[0]} capabilititesUrl={url} />);
    expect(state.getOne).toHaveBeenCalledWith("WebFeatureService", expect.objectContaining({ id: service.id }));
    fireEvent.click(screen.getByRole("button", { name: "ra.action.mapviewer" }));
    expect(new URL(state.addWFSByUrl.mock.calls[0][0]).pathname).toBe("/types/ft1/capabilities");
    const features = wfsContext();
    state.addWFSByUrl.mock.calls[0][2]({ features });
    expect(features.map(feature => feature.operation.active)).toEqual([true, false]);
  });

  it("keeps service fetching and the viewer idle until clicked", () => {
    render(<WfsMapViewerButton />);

    expect(state.refetch).not.toHaveBeenCalled();
    expect(state.resetContext).not.toHaveBeenCalled();
    expect(state.addWFSByUrl).not.toHaveBeenCalled();
    expect(state.navigate).not.toHaveBeenCalled();
  });

  it("asks which feature types the viewer shall show and hands the chosen ones over", () => {
    clickAndLoad();

    // the schema-driven related list answers the selection, all types preselected
    expect(screen.getByText("Roads (roads)")).toBeInTheDocument();
    expect(screen.getByText("Rivers (rivers)")).toBeInTheDocument();

    fireEvent.click(screen.getByText("ra.action.add"));

    expect(state.resetContext).toHaveBeenCalledOnce();
    expect(state.addWFSByUrl).toHaveBeenCalledOnce();
    expect(state.navigate).toHaveBeenCalledWith("/viewer");
    const url = new URL(state.addWFSByUrl.mock.calls[0][0]);
    expect(url.searchParams.get("SERVICE")).toBe("wfs");
    expect(url.searchParams.get("REQUEST")).toBe("GetCapabilities");

    const features = wfsContext();
    const hook = state.addWFSByUrl.mock.calls[0][2];
    hook({ features });
    for (const feature of features) {
      expect(feature.operation).toEqual(
        expect.objectContaining({ "x-mrmap-service-id": "service" }),
      );
      expect(feature.properties.active).toBe(true);
    }
    const roads = features.find((feature) =>
      String(feature.operation.href).includes("roads"))!;
    expect(roads.operation["x-mrmap-feature-type-id"]).toBe("ft1");
    expect(roads.operation["x-mrmap-feature-type-properties"]).toEqual(
      featuretypes[0],
    );
  });

  it("keeps the types the user deselected inactive", () => {
    clickAndLoad();

    fireEvent.click(screen.getByText("Rivers (rivers)"));
    fireEvent.click(screen.getByText("ra.action.add"));

    const features = wfsContext();
    state.addWFSByUrl.mock.calls[0][2]({ features });
    const roads = features.find((feature) =>
      String(feature.operation.href).includes("roads"))!;
    const rivers = features.find((feature) =>
      String(feature.operation.href).includes("rivers"))!;
    expect(roads.properties.active).toBe(true);
    expect(rivers.properties.active).toBe(false);
  });

  it("activates a type the service announces qualified with a namespace prefix", () => {
    const view = render(<WfsMapViewerButton />);
    fireEvent.click(screen.getByRole("button", { name: "ra.action.mapviewer" }));
    // the database stores the local part, while the capabilities qualify the name (ms:Countries)
    state.query.data = {
      ...service,
      featuretypes: [{ id: "ft1", identifier: "countries", title: "Countries" }],
    };
    view.rerender(<WfsMapViewerButton />);

    expect(screen.getByText("Countries (countries)")).toBeInTheDocument();
    fireEvent.click(screen.getByText("ra.action.add"));

    const operation: Record<string, unknown> = {
      href: "https://wfs.example.test/ows?TYPENAME=ms%3ACountries",
    };
    const feature = {
      properties: { folder: "/1/0" } as Record<string, unknown>,
      getWfsOffering: () => ({}),
      getWfsOperationByCode: () => operation,
    };
    state.addWFSByUrl.mock.calls[0][2]({ features: [feature] });

    expect(feature.properties.active).toBe(true);
    expect(operation.active).toBe(true);
    expect(operation["x-mrmap-feature-type-id"]).toBe("ft1");
    expect(operation["x-mrmap-feature-type-properties"]).toEqual({
      id: "ft1",
      identifier: "countries",
      title: "Countries",
    });
  });

  it("waits for the existing map context to clear before adding the service", () => {
    state.context = { features: [{}] };
    const view = clickAndLoad();

    fireEvent.click(screen.getByText("ra.action.add"));

    expect(state.resetContext).toHaveBeenCalledOnce();
    expect(state.addWFSByUrl).not.toHaveBeenCalled();
    expect(state.navigate).not.toHaveBeenCalled();

    state.context = { features: [] };
    view.rerender(<WfsMapViewerButton />);

    expect(state.addWFSByUrl).toHaveBeenCalledOnce();
    expect(state.navigate).toHaveBeenCalledWith("/viewer");
  });

  it("opens the one type it is asked to show without asking which ones", () => {
    const view = render(<WfsMapViewerButton element={{ id: "ft2" }} />);
    fireEvent.click(screen.getByRole("button", { name: "ra.action.mapviewer" }));
    state.query.data = service;
    view.rerender(<WfsMapViewerButton element={{ id: "ft2" }} />);

    // the chooser would only ask what the click in the list already answered
    expect(screen.queryByText("Roads (roads)")).toBeNull();
    expect(state.addWFSByUrl).toHaveBeenCalledOnce();
    expect(state.navigate).toHaveBeenCalledWith("/viewer");

    const features = wfsContext();
    state.addWFSByUrl.mock.calls[0][2]({ features }, 1);
    const roads = features.find((feature) =>
      String(feature.operation.href).includes("roads"))!;
    const rivers = features.find((feature) =>
      String(feature.operation.href).includes("rivers"))!;
    expect(roads.properties.active).toBe(false);
    expect(rivers.properties.active).toBe(true);
    expect(rivers.operation["x-mrmap-feature-type-id"]).toBe("ft2");
  });

  it("asks which types to show when the service does not offer the named one", () => {
    const view = render(<WfsMapViewerButton element={{ id: "unknown" }} />);
    fireEvent.click(screen.getByRole("button", { name: "ra.action.mapviewer" }));
    state.query.data = service;
    view.rerender(<WfsMapViewerButton element={{ id: "unknown" }} />);

    // nothing is known about the type the caller named, so the user is asked again
    expect(screen.getByText("Roads (roads)")).toBeInTheDocument();
    expect(state.addWFSByUrl).not.toHaveBeenCalled();
  });
});
