import type { ServiceTab } from "../../Generic/ServiceShow/ServiceShow";

import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ShowCatalogueService from "./ShowCatalogueService";

/** The props one related-tab screen of the tabs is rendered with. */
interface RelatedTabProps {
  resource?: string
  realtime?: boolean
  refetchInterval?: number | false
  defaultSelectedColumns?: string[]
  updateFieldDefinitions?: { props: { source: string } & Record<string, unknown> }[]
}

const state = vi.hoisted(() => ({ isHarvestable: true, ready: 0 }));
/** The props the harvesting and schedule screens of the tabs are rendered with. */
const relatedTabs = vi.hoisted(() => ({
  props: [] as RelatedTabProps[],
}));
/** Every tab the show page registers, whatever screen it renders. */
const declaredTabs = vi.hoisted(() => ({
  tabs: [] as ServiceTab[],
}));
vi.mock("../../../../context/HttpClientContext", () => ({
  useHttpClientContext: () => ({ realtimeIsReady: state.ready }),
}));
vi.mock("react-admin", async importOriginal => ({
  ...await importOriginal<typeof import("react-admin")>(),
  useRecordContext: () => ({ id: "catalogue", isHarvestable: state.isHarvestable }),
  useTranslate: () => (key: string) => key,
}));
vi.mock("../../Generic/ServiceShow/ServiceShow", () => ({
  default: ({ tabs }: { tabs: ServiceTab[] }) => {
    declaredTabs.tabs = tabs;
    return tabs
      .filter(tab => ["HarvestingJob", "PeriodicHarvestingJob"].includes(tab.resource ?? ""))
      .map(tab => <section key={tab.resource}>{tab.content}</section>);
  },
}));
vi.mock("../../Generic/ServiceShow/ServiceRelatedTab", () => ({
  default: (props: RelatedTabProps) => {
    relatedTabs.props.push(props);
    return <button>Create related job</button>;
  },
}));

beforeEach(() => {
  relatedTabs.props = [];
  declaredTabs.tabs = [];
  state.ready = 0;
});

describe("catalogue harvesting tabs", () => {
  it("blocks both harvesting and schedule configuration for the internal catalogue", () => {
    state.isHarvestable = false;
    render(<ShowCatalogueService />);
    expect(screen.queryByRole("button", { name: "Create related job" })).not.toBeInTheDocument();
    expect(screen.getAllByText("harvestingSchedules.unavailable")).toHaveLength(2);
  });

  it("keeps the existing configuration screens for external catalogues", () => {
    state.isHarvestable = true;
    render(<ShowCatalogueService />);
    expect(screen.getAllByRole("button", { name: "Create related job" })).toHaveLength(2);
    expect(screen.queryByText("harvestingSchedules.unavailable")).not.toBeInTheDocument();
  });

  it("declares the harvesting runs by the creation time the api answers, titled in the user's language", () => {
    state.isHarvestable = true;
    render(<ShowCatalogueService />);
    const runs = relatedTabs.props.find(props => props.resource === "HarvestingJob");
    // `createdAt` is no field of a harvesting job - the column it declared stayed
    // empty for every run (#1078)
    expect(runs?.defaultSelectedColumns).toEqual(
      expect.arrayContaining(["id", "phase", "progress", "dateCreated", "doneAt"]),
    );
    expect(runs?.defaultSelectedColumns).not.toContain("createdAt");
    const dateCreated = runs?.updateFieldDefinitions
      ?.find(definition => definition.props.source === "dateCreated");
    expect(dateCreated?.props.label).toBe("harvestingActivity.started");
    expect(dateCreated?.props.emptyText).toBe("—");
  });

  it("polls the runs only while the realtime bus is down", () => {
    state.isHarvestable = true;
    render(<ShowCatalogueService />);
    const runs = relatedTabs.props.find(props => props.resource === "HarvestingJob");
    expect(runs?.realtime).toBe(true);
    // the bus carries every change of a run - the interval is the fallback
    expect(runs?.refetchInterval).toBe(20000);
    state.ready = 1; // ReadyState.OPEN
    relatedTabs.props = [];
    render(<ShowCatalogueService />);
    const openRuns = relatedTabs.props.find(props => props.resource === "HarvestingJob");
    expect(openRuns?.refetchInterval).toBe(false);
  });

  it("registers the catalogue client right after the stored records tab", () => {
    state.isHarvestable = true;
    render(<ShowCatalogueService />);
    const paths = declaredTabs.tabs.map(tab => tab.path);
    expect(paths).toEqual(
      expect.arrayContaining(["records/*", "csw-client"]),
    );
    expect(paths.indexOf("csw-client")).toBe(paths.indexOf("records/*") + 1);
    const client = declaredTabs.tabs.find(tab => tab.path === "csw-client");
    expect(client?.label).toBe("serviceShow.cswClient");
    expect(client?.resource).toBeUndefined();
    expect(client?.content).toBeDefined();
  });
});
