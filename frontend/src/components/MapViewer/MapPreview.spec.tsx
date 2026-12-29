import type { PropsWithChildren } from "react";

import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import MapPreview from "./MapPreview";

const state = vi.hoisted(() => ({
  setMap: vi.fn(),
}));

vi.mock("./MapViewerBase", () => ({
  useMapViewerBase: () => ({ setMap: state.setMap }),
}));

vi.mock("../MapContainer/GetMapControl", () => ({ default: () => <button>Identify</button> }));
vi.mock("../MapContainer/GetFeatureControl", () => ({ default: () => null }));
vi.mock("../MapContainer/ResizeAbleMapContainer", () => ({ default: () => null }));

vi.mock("react-leaflet", () => ({
  MapContainer: ({ children, ref }: PropsWithChildren<{ ref: unknown }>) => {
    state.setMap(ref);
    return <div data-testid="map" ref={ref as never}>{children}</div>;
  },
  ScaleControl: () => <div>Scale</div>,
}));

describe("MapPreview", () => {
  it("renders the map of the viewer with the controls of the document", () => {
    render(<MapPreview />);

    expect(screen.getByTestId("map")).toBeInTheDocument();
    // the viewer hands the leaflet instance to the context so the controls of the
    // document can ask every operation for the current viewport
    expect(state.setMap).toHaveBeenCalled();
  });

  it("omits raster identification and scale controls from the WFS thumbnail", () => {
    const preview = render(<MapPreview wfsThumbnail />);
    expect(screen.getByTestId("map")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Identify" })).toBeNull();
    expect(screen.queryByText("Scale")).toBeNull();

    preview.rerender(<MapPreview />);
    expect(screen.getByRole("button", { name: "Identify" })).toBeInTheDocument();
    expect(screen.getByText("Scale")).toBeInTheDocument();
  });

  it("accepts the height a card asks for", () => {
    render(<MapPreview height={640} />);

    const map = screen.getByTestId("map");
    // the box wrapping the map carries the requested height
    expect(map.parentElement).toHaveStyle({ height: "640px" });
  });
});
