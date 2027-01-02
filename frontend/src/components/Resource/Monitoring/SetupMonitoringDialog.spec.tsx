import {
  AdminContext,
  RecordContext,
  ResourceContext,
  testDataProvider,
  type RaRecord,
} from "react-admin";

import { QueryClient } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import lodashGet from "lodash/get";
import { describe, expect, it, vi } from "vitest";

import de from "../../../i18n/de";
import en from "../../../i18n/en";
import ServiceMonitoringTab from "./ServiceMonitoringTab";
import SetupMonitoringDialog from "./SetupMonitoringDialog";

/**
 * The guided setup of #745 answers its labels from the `monitoringSetup`
 * block, so the unmocked i18n provider of the AdminContext returns the raw
 * keys — the assertions below name them.
 */

const layer = (
  id: string,
  name: string,
  overrides: Partial<RaRecord> = {},
): RaRecord => ({
  id,
  name,
  bboxLatLon: { type: "Polygon", coordinates: [[[0, 0], [1, 0], [1, 1], [0, 0]]] },
  referenceSystems: [{ id: `crs-${id}` }],
  ...overrides,
});

interface Fixture {
  settingResource?: string;
  settings?: RaRecord[];
  children?: RaRecord[];
  /** existing probes per probe resource, answered for every setting */
  probes?: Record<string, RaRecord[]>;
  /** existing probes per setting id and probe resource, per-setting answer */
  probesBySetting?: Record<string, Record<string, RaRecord[]>>;
  /** resources whose list fails; the settings list itself uses "settings" */
  failing?: string[];
  create?: ReturnType<typeof vi.fn>;
  onClose?: () => void;
}

const renderSetup = ({
  settingResource = "WebMapServiceMonitoringSetting",
  settings = [],
  children = [],
  probes = {},
  probesBySetting,
  failing = [],
  create,
  onClose = vi.fn(),
}: Fixture = {}) => {
  const childResource =
    settingResource === "WebMapServiceMonitoringSetting"
      ? "Layer"
      : settingResource === "WebFeatureServiceMonitoringSetting"
        ? "FeatureType"
        : undefined;
  const getList = vi.fn().mockImplementation(
    (
      resource: string,
      params?: { meta?: { relatedResource?: { id?: string } } },
    ) => {
      if (failing.includes(resource === settingResource ? "settings" : resource))
        return Promise.reject(new Error("Offline"));
      if (resource === settingResource)
        return Promise.resolve({ data: settings, total: settings.length });
      if (childResource !== undefined && resource === childResource)
        return Promise.resolve({ data: children, total: children.length });
      const settingId = params?.meta?.relatedResource?.id;
      const records =
        probesBySetting !== undefined && settingId !== undefined
          ? (probesBySetting[settingId] ?? {})[resource] ?? []
          : (probes[resource] ?? []);
      return Promise.resolve({ data: records, total: records.length });
    },
  );
  const createMock =
    create ??
    vi
      .fn()
      .mockImplementation((resource: string) =>
        Promise.resolve({ data: { id: `created-${resource}` } }),
      );
  render(
    <AdminContext
      queryClient={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
      dataProvider={
        testDataProvider({
          getList: getList as never,
          create: createMock as never,
        })
      }
    >
      <SetupMonitoringDialog
        settingResource={settingResource}
        serviceId="svc1"
        onClose={onClose}
      />
    </AdminContext>,
  );
  return { getList, create: createMock, onClose };
};

const applyButton = () =>
  screen.getByRole("button", { name: "monitoringSetup.apply" }) as HTMLButtonElement;

const clickApply = async () => {
  await screen.findByRole("checkbox", {
    name: "monitoringSetup.proposals.getCapabilities",
  });
  await waitFor(() => expect(applyButton()).toBeEnabled());
  fireEvent.click(applyButton());
};

const payloadsOf = (create: ReturnType<typeof vi.fn>, resource: string) =>
  create.mock.calls
    .filter((call: unknown[]) => call[0] === resource)
    .map((call: unknown[]) => (call[1] as { data: Record<string, unknown> }).data);

describe("setup monitoring dialog", () => {
  it("proposes the GetCapabilities and one representative GetMap of WMS and creates only the selection", async () => {
    const { create, onClose } = renderSetup({
      children: [layer("l1", "layer_one"), layer("l2", "layer_two")],
    });
    await screen.findByRole("checkbox", {
      name: "monitoringSetup.proposals.getCapabilities",
    });

    // the two mandatory proposals come checked, the optional extra does not
    const operationBoxes = screen.getAllByRole("checkbox", {
      name: "monitoringSetup.proposals.getMap",
    });
    expect(
      screen.getByRole("checkbox", {
        name: "monitoringSetup.proposals.getCapabilities",
      }),
    ).toBeChecked();
    expect(operationBoxes[0]).toBeChecked();
    expect(operationBoxes[1]).not.toBeChecked();

    await clickApply();
    await waitFor(() => expect(onClose).toHaveBeenCalled());

    // the new setting is created deactivated with the prefilled crontab
    expect(payloadsOf(create, "WebMapServiceMonitoringSetting")).toEqual([
      {
        enabled: false,
        scheduleInterval: "0 3 * * *",
        service: { id: "svc1" },
      },
    ]);
    expect(payloadsOf(create, "GetCapabilitiesProbe")).toEqual([
      { timeout: 30, setting: { id: "created-WebMapServiceMonitoringSetting" } },
    ]);
    // only the representative layer; the optional one stays uncreated
    expect(payloadsOf(create, "GetMapProbe")).toEqual([
      {
        timeout: 30,
        bboxLatLon: layer("l1", "layer_one").bboxLatLon,
        layers: [{ id: "l1" }],
        referenceSystem: [{ id: "crs-l1" }],
        setting: { id: "created-WebMapServiceMonitoringSetting" },
      },
    ]);
  });

  it("takes the adjusted timeout into the payloads", async () => {
    const { create } = renderSetup({ children: [layer("l1", "layer_one")] });
    fireEvent.change(screen.getByLabelText("monitoringSetup.proposals.timeout"), {
      target: { value: "45" },
    });
    await clickApply();
    await waitFor(() => expect(create).toHaveBeenCalled());
    for (const data of payloadsOf(create, "GetCapabilitiesProbe"))
      expect(data.timeout).toBe(45);
    for (const data of payloadsOf(create, "GetMapProbe"))
      expect(data.timeout).toBe(45);
  });

  it("proposes one GetFeature with maxFeatures 1 per feature type of WFS", async () => {
    const { create } = renderSetup({
      settingResource: "WebFeatureServiceMonitoringSetting",
      children: [layer("ft1", "type_one")],
    });
    await clickApply();
    await waitFor(() => expect(create).toHaveBeenCalled());
    expect(payloadsOf(create, "WebFeatureServiceGetFeatureProbe")).toEqual([
      {
        timeout: 30,
        maxFeatures: 1,
        featureTypes: [{ id: "ft1" }],
        setting: { id: "created-WebFeatureServiceMonitoringSetting" },
      },
    ]);
    expect(payloadsOf(create, "WebFeatureServiceGetCapabilitiesProbe")).toHaveLength(
      1,
    );
  });

  it("proposes one GetRecords of the CSW whose type names the operator may adjust", async () => {
    const { create } = renderSetup({
      settingResource: "CatalogueServiceMonitoringSetting",
    });
    fireEvent.change(screen.getByLabelText("monitoringSetup.proposals.typeNames"), {
      target: { value: "csw:Record" },
    });
    await clickApply();
    await waitFor(() => expect(create).toHaveBeenCalled());
    expect(payloadsOf(create, "CatalogueServiceGetRecordsProbe")).toEqual([
      {
        timeout: 30,
        typeNames: "csw:Record",
        resultType: "results",
        elementSetName: "summary",
        maxRecords: 1,
        setting: { id: "created-CatalogueServiceMonitoringSetting" },
      },
    ]);
  });

  it("defaults to the first existing setting and never touches its enabled flag", async () => {
    const { create, onClose } = renderSetup({
      settings: [{ id: "s1", enabled: true, scheduleInterval: "0 0 * * *" }],
      children: [layer("l1", "layer_one")],
    });
    const radios = await screen.findAllByRole("radio");
    expect((radios[0] as HTMLInputElement).value).toBe("s1");
    expect(radios[0]).toBeChecked();

    await clickApply();
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    // the setting itself is not created, so nothing can activate it
    expect(create).not.toHaveBeenCalledWith(
      "WebMapServiceMonitoringSetting",
      expect.anything(),
      expect.anything(),
    );
    for (const [, { data }] of create.mock.calls as [
      string,
      { data: Record<string, unknown> },
    ][])
      expect(data.enabled).not.toBe(true);
    expect(payloadsOf(create, "GetCapabilitiesProbe")[0].setting).toEqual({
      id: "s1",
    });
  });

  it("marks equivalent probes as configured and applies an already applied setup without creating", async () => {
    const { create, onClose } = renderSetup({
      settings: [{ id: "s1", enabled: false, scheduleInterval: "0 3 * * *" }],
      children: [layer("l1", "layer_one")],
      probes: {
        GetCapabilitiesProbe: [{ id: "p-caps" }],
        GetMapProbe: [
          { id: "p-map", layers: [{ id: "l1" }], referenceSystem: [{ id: "crs-l1" }] },
        ],
      },
    });
    expect(
      await screen.findAllByText("monitoringSetup.proposals.alreadyConfigured"),
    ).toHaveLength(2);

    await clickApply();
    // applying twice stays idempotent: the equivalent probes are skipped
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(create).not.toHaveBeenCalled();
  });

  it("creates the proposals under an explicitly chosen new setting although equivalents exist under another setting", async () => {
    const { create, onClose } = renderSetup({
      settings: [
        { id: "s1", enabled: false, scheduleInterval: "0 3 * * *" },
        { id: "s2", enabled: false, scheduleInterval: "0 4 * * *" },
      ],
      children: [layer("l1", "layer_one")],
      probesBySetting: {
        s1: {
          GetCapabilitiesProbe: [{ id: "p-caps" }],
          GetMapProbe: [
            {
              id: "p-map",
              layers: [{ id: "l1" }],
              referenceSystem: [{ id: "crs-l1" }],
            },
          ],
        },
      },
    });
    // under the default target s1 both proposals are already configured
    expect(
      await screen.findAllByText("monitoringSetup.proposals.alreadyConfigured"),
    ).toHaveLength(2);

    // an untouched new setting dedupes against nothing, not against s1
    fireEvent.click(
      screen.getByRole("radio", { name: "monitoringSetup.target.new" }),
    );
    await waitFor(() =>
      expect(
        screen.queryAllByText("monitoringSetup.proposals.alreadyConfigured"),
      ).toHaveLength(0),
    );

    await clickApply();
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    // no empty setting reported as success: the setting is created and every
    // selected probe is attached to it instead of being skipped
    expect(payloadsOf(create, "WebMapServiceMonitoringSetting")).toHaveLength(1);
    expect(payloadsOf(create, "GetCapabilitiesProbe")).toHaveLength(1);
    expect(payloadsOf(create, "GetMapProbe")).toHaveLength(1);
    for (const data of [
      ...payloadsOf(create, "GetCapabilitiesProbe"),
      ...payloadsOf(create, "GetMapProbe"),
    ])
      expect(data.setting).toEqual({
        id: "created-WebMapServiceMonitoringSetting",
      });
  });

  it("creates probes under the selected existing setting although an equivalent exists under another one", async () => {
    const { create, onClose } = renderSetup({
      settings: [
        { id: "s1", enabled: false, scheduleInterval: "0 3 * * *" },
        { id: "s2", enabled: false, scheduleInterval: "0 4 * * *" },
      ],
      children: [layer("l1", "layer_one")],
      probesBySetting: {
        s1: {
          GetCapabilitiesProbe: [{ id: "p-caps" }],
          GetMapProbe: [
            {
              id: "p-map",
              layers: [{ id: "l1" }],
              referenceSystem: [{ id: "crs-l1" }],
            },
          ],
        },
      },
    });
    expect(
      await screen.findAllByText("monitoringSetup.proposals.alreadyConfigured"),
    ).toHaveLength(2);

    // the s1 probes neither mark the proposals as configured for s2 nor skip
    const radios = await screen.findAllByRole("radio");
    fireEvent.click(radios[1]);
    await waitFor(() =>
      expect(
        screen.queryAllByText("monitoringSetup.proposals.alreadyConfigured"),
      ).toHaveLength(0),
    );

    await clickApply();
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(create).not.toHaveBeenCalledWith(
      "WebMapServiceMonitoringSetting",
      expect.anything(),
      expect.anything(),
    );
    expect(payloadsOf(create, "GetCapabilitiesProbe")[0].setting).toEqual({
      id: "s2",
    });
    expect(payloadsOf(create, "GetMapProbe")[0].setting).toEqual({ id: "s2" });
  });

  it("reuses the created setting when retrying a partially failed apply", async () => {
    let mapAttempts = 0;
    const create = vi.fn().mockImplementation((resource: string) => {
      if (resource === "GetMapProbe" && ++mapAttempts === 1)
        return Promise.reject(new Error("Offline"));
      return Promise.resolve({ data: { id: `created-${resource}` } });
    });
    const { onClose } = renderSetup({
      children: [layer("l1", "layer_one")],
      create,
    });

    await clickApply();
    // the failed probe keeps the dialog open with an explained error
    expect(
      await screen.findByText("monitoringSetup.error.create"),
    ).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();

    await clickApply();
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    // exactly one setting was created and the retry completed it: the caps
    // probe of the first run is skipped, the failed map probe is attached
    expect(payloadsOf(create, "WebMapServiceMonitoringSetting")).toHaveLength(1);
    const caps = payloadsOf(create, "GetCapabilitiesProbe");
    expect(caps).toHaveLength(1);
    expect(caps[0].setting).toEqual({
      id: "created-WebMapServiceMonitoringSetting",
    });
    const maps = payloadsOf(create, "GetMapProbe");
    expect(maps).toHaveLength(2);
    expect(maps[1].setting).toEqual({
      id: "created-WebMapServiceMonitoringSetting",
    });
  });

  it("keeps a manual probe with other values beside the proposed ones", async () => {
    const { create } = renderSetup({
      settings: [{ id: "s1", enabled: false, scheduleInterval: "0 3 * * *" }],
      children: [layer("l1", "layer_one")],
      probes: {
        GetMapProbe: [
          { id: "p-manual", layers: [{ id: "l9" }], referenceSystem: [{ id: "crs-l9" }] },
        ],
      },
    });
    // the manual probe answers for s1 before apply: nothing is configured,
    // the chip check runs while the proposals are still uncreated
    expect(
      await screen.findByRole("checkbox", {
        name: "monitoringSetup.proposals.getCapabilities",
      }),
    ).toBeEnabled();
    await waitFor(() => expect(applyButton()).toBeEnabled());
    expect(
      screen.queryByText("monitoringSetup.proposals.alreadyConfigured"),
    ).not.toBeInTheDocument();

    fireEvent.click(applyButton());
    await waitFor(() => expect(create).toHaveBeenCalled());
    // the manual probe under another layer is not deduped away
    expect(payloadsOf(create, "GetMapProbe")).toHaveLength(1);
    expect(payloadsOf(create, "GetMapProbe")[0].layers).toEqual([{ id: "l1" }]);
  });

  it("shows why a layer without capabilities metadata cannot be proposed", async () => {
    const { create } = renderSetup({
      settings: [{ id: "s1", enabled: false, scheduleInterval: "0 3 * * *" }],
      children: [
        layer("l1", "layer_one"),
        layer("l2", "layer_two", { bboxLatLon: null, referenceSystems: [] }),
      ],
    });
    expect(
      await screen.findByText("monitoringSetup.proposals.unavailable.layer"),
    ).toBeInTheDocument();

    await clickApply();
    await waitFor(() => expect(create).toHaveBeenCalled());
    for (const data of payloadsOf(create, "GetMapProbe"))
      expect(data.layers).not.toEqual([{ id: "l2" }]);
  });

  it("offers only the GetCapabilities when the service has no layers", async () => {
    const { create } = renderSetup({ children: [] });
    await screen.findByText("monitoringSetup.proposals.emptyChildren");
    expect(
      screen.queryAllByRole("checkbox", {
        name: "monitoringSetup.proposals.getMap",
      }),
    ).toHaveLength(0);
    await clickApply();
    await waitFor(() => expect(create).toHaveBeenCalled());
    expect(payloadsOf(create, "GetCapabilitiesProbe")).toHaveLength(1);
  });

  it("blocks the apply while the already configured probes cannot be loaded", async () => {
    renderSetup({
      settings: [{ id: "s1", enabled: false, scheduleInterval: "0 3 * * *" }],
      children: [layer("l1", "layer_one")],
      failing: ["GetCapabilitiesProbe"],
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "monitoringSetup.error.load",
    );
    expect(applyButton()).toBeDisabled();
  });

  it("refuses to create a new setting with a schedule the backend would refuse", async () => {
    renderSetup({ children: [layer("l1", "layer_one")] });
    await screen.findByText("monitoringSetup.proposals.title");
    fireEvent.change(screen.getByLabelText("monitoringSetup.target.schedule"), {
      target: { value: "every night" },
    });
    expect(screen.getByText("monitoringSetup.target.scheduleInvalid")).toBeInTheDocument();
    expect(applyButton()).toBeDisabled();
  });

  it("cancels without creating anything", async () => {
    const { create, onClose } = renderSetup({
      children: [layer("l1", "layer_one")],
    });
    await screen.findByRole("checkbox", {
      name: "monitoringSetup.proposals.getCapabilities",
    });
    fireEvent.click(screen.getByRole("button", { name: "ra.action.cancel" }));
    expect(onClose).toHaveBeenCalled();
    expect(create).not.toHaveBeenCalled();
  });
});

const renderTab = (canAccess: boolean) => {
  const getList = vi.fn().mockImplementation((resource: string) =>
    Promise.resolve({
      data:
        resource === "WebMapServiceMonitoringSetting"
          ? [{ id: "s1", enabled: false, scheduleInterval: "0 3 * * *" }]
          : [],
      total: 0,
    }),
  );
  const authProvider = {
    canAccess: vi.fn().mockResolvedValue(canAccess),
    login: vi.fn(),
    logout: vi.fn(),
    checkAuth: vi.fn(),
    checkError: vi.fn(),
    checkPermissions: vi.fn(),
  };
  render(
    <AdminContext
      queryClient={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
      dataProvider={testDataProvider({ getList: getList as never })}
      authProvider={authProvider}
    >
      <ResourceContext value="WebMapService">
        <RecordContext value={{ id: "svc1" }}>
          <ServiceMonitoringTab
            settingResource="WebMapServiceMonitoringSetting"
            ListComponent={() => null}
          />
        </RecordContext>
      </ResourceContext>
    </AdminContext>,
  );
  return authProvider;
};

describe("setup monitoring entry point", () => {
  it("shows the button only when every create the setup needs is granted", async () => {
    const authProvider = renderTab(true);
    expect(
      await screen.findByRole("button", { name: "monitoringSetup.button" }),
    ).toBeInTheDocument();
    const checked = new Set(
      authProvider.canAccess.mock.calls.map(
        (call: unknown[]) => (call[0] as { resource: string }).resource,
      ),
    );
    expect(checked).toEqual(
      new Set([
        "WebMapServiceMonitoringSetting",
        "GetCapabilitiesProbe",
        "GetMapProbe",
      ]),
    );
  });

  it("hides the button while a create permission is denied", async () => {
    const authProvider = renderTab(false);
    await waitFor(() =>
      expect(authProvider.canAccess.mock.calls.length).toBeGreaterThanOrEqual(3),
    );
    expect(
      screen.queryByRole("button", { name: "monitoringSetup.button" }),
    ).not.toBeInTheDocument();
  });
});

const leafPaths = (value: unknown, prefix = ""): string[] =>
  value !== null && typeof value === "object"
    ? Object.entries(value as Record<string, unknown>).flatMap(([key, child]) =>
        leafPaths(child, prefix === "" ? key : `${prefix}.${key}`),
      )
    : [prefix];

describe("monitoringSetup translations", () => {
  it("carries the same keys in English and German", () => {
    const english = lodashGet(en, "monitoringSetup");
    const german = lodashGet(de, "monitoringSetup");
    expect(english, "monitoringSetup is missing in en").toBeDefined();
    expect(german, "monitoringSetup is missing in de").toBeDefined();
    expect(leafPaths(german).sort()).toEqual(leafPaths(english).sort());
  });

  it("answers a non-empty string in both languages", () => {
    for (const [language, messages] of [["en", en], ["de", de]] as const) {
      for (const path of leafPaths(lodashGet(messages, "monitoringSetup"))) {
        const value = lodashGet(messages, `monitoringSetup.${path}`);
        expect(typeof value, `monitoringSetup.${path} of ${language}`).toBe("string");
        expect((value as string).trim(), `monitoringSetup.${path} of ${language}`).not.toBe("");
      }
    }
  });
});
