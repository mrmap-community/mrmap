import type { PropsWithChildren } from "react";

import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import PreviewMap from "./PreviewMap";

const state = vi.hoisted(() => ({
  fit: vi.fn(),
  click: undefined as (() => void) | undefined,
  rectangles: [] as { bounds: number[]; color: string }[],
}));
vi.mock("react-admin", () => ({ useTranslate: () => (key: string) => key }));
vi.mock("../../../../MapContainer/ResizeAbleMapContainer", () => ({
  default: () => null,
}));
vi.mock("react-leaflet", () => ({
  MapContainer: ({ children }: PropsWithChildren) => <div>{children}</div>,
  useMap: () => ({
    fitBounds: state.fit,
  }),
  Rectangle: ({
    bounds,
    pathOptions,
    eventHandlers,
  }: {
    bounds: number[][];
    pathOptions: { color: string };
    eventHandlers: { click: () => void };
  }) => {
    state.rectangles.push({
      bounds: bounds[0] as number[],
      color: pathOptions.color,
    });
    state.click = eventHandlers.click;
    return <span>metadata extent</span>;
  },
}));
beforeEach(() => {
  vi.clearAllMocks();
  state.click = undefined;
  state.rectangles = [];
});
describe("preview geometry", () => {
  it("fits the selected metadata extent and labels current-page coverage", () => {
    render(
      <PreviewMap
        records={[{ identifier: "r", extent: [0, -2, 4, 0], previews: [] }]}
        selectedRecord={0}
        extent={[0, -2, 4, 0]}
      />,
    );
    expect(state.fit).toHaveBeenCalled();
    expect(screen.getByText("livePreview.coverage")).toBeInTheDocument();
    expect(state.rectangles[0]?.color).toBe("#c14400");
  });
  it("selects the record of a clicked rectangle", () => {
    const onSelectRecord = vi.fn();
    render(
      <PreviewMap
        records={[
          { identifier: "a", extent: [0, -2, 4, 0], previews: [] },
          { identifier: "b", extent: [4, 0, 8, 2], previews: [] },
        ]}
        selectedRecord={1}
        onSelectRecord={onSelectRecord}
        extent={[4, 0, 8, 2]}
      />,
    );
    expect(state.rectangles[1]?.color).toBe("#c14400");
    state.click?.();
    expect(onSelectRecord).toHaveBeenCalled();
  });
  it("grows the map on demand and shrinks it again", () => {
    render(<PreviewMap records={[]} extent={[0, -2, 4, 0]} />);
    fireEvent.click(screen.getByText("livePreview.expandMap"));
    expect(screen.getByText("livePreview.collapseMap")).toBeInTheDocument();
    fireEvent.click(screen.getByText("livePreview.collapseMap"));
    expect(screen.getByText("livePreview.expandMap")).toBeInTheDocument();
  });
  it("names a missing extent instead of fitting the map to it", () => {
    render(<PreviewMap records={[]} extent={null} />);
    expect(screen.getByText("livePreview.noExtent")).toBeInTheDocument();
    expect(state.fit).not.toHaveBeenCalled();
  });
});
