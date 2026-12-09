/**
 * The create gate of #1911 at the screen: the read-only persona of the issue
 * saw a Create button on this list and the full registration form on
 * `/create`, while the server answered its POST with 403. Both are
 * react-admin's own `canAccess` decision - the native `CreateButton` hides
 * itself, the create route of `ListWithDialogs` mounts its dialog only on a
 * completed `useCanAccess` grant - and the answer is the permission table of
 * #836, which the authProvider of the app fills from the `who-am-i` snapshot.
 *
 * The list data stays isolated (the mocked `ListGuesser` keeps the native
 * button and a probe of the very `useCanAccess` the button judges); the
 * registration form renders for real: `SchemaFormFields` builds the
 * `getCapabilitiesUrl` field from the schema the backend documents for the
 * create operation, so the validation helper the issue found broken
 * ("[object Object]") is asserted where a user reads it.
 */
import { AdminContext, CreateButton, ResourceContextProvider, ResourceDefinitionContextProvider, memoryStore, testDataProvider, useCanAccess, useResourceContext, type AuthProvider } from "react-admin";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import polyglotI18nProvider from "ra-i18n-polyglot";
import { describe, expect, it, vi } from "vitest";

import en from "../../../../i18n/en";
import { canAccessFromSnapshot, type PermissionSnapshot } from "../../../../providers/permissions";
import ListWebMapService from "../../WebMapService/List/ListWebMapService";

const state = vi.hoisted(() => ({
  setOpen: vi.fn(),
  track: vi.fn(),
}));

// Keep the real resource screen, routing, form and dialog; isolate list data.
vi.mock("../../../../jsonapi/components/ListGuesser", () => ({
  default: () => {
    const location = useLocation();
    return <>
      <output aria-label="Location">{location.pathname}</output>
      <CreateButton />
      <CreateAccessProbe />
    </>;
  },
}));
// The create form asks the openapi document whether the backend answers the
// registration with a background process, which is the decision of #1910.
// `AsyncCreateMixin` declares the 202 of the `BackgroundProcess` on exactly
// `create_WebMapService`, so that is what this spec answers.
vi.mock("../../../../context/HttpClientContext", () => ({
  useHttpClientContext: () => ({
    api: {
      getOperation: (operationId: string) =>
        operationId === "create_WebMapService" ? { responses: { "201": {}, "202": {} } } : undefined,
    },
  }),
}));
// the job center is mounted by the layout, which a list screen spec does not render
vi.mock("../../../../components/Resource/BackgroundProcess/JobCenter/BackgroundJobCenterContext", () => ({
  useBackgroundJobCenter: () => ({ setOpen: state.setOpen, track: state.track }),
}));

// The create operation's fields as the api documents them: the required
// capabilities url of the WMS registration, mapped by the real schema
// mapping of `utils` - the code path whose helper text the issue found
// broken (registry/serializers/service.py: format uri, description "a valid
// get capabilities url.").
vi.mock("../../../../jsonapi/hooks/useFieldsForOperation", async () => {
  const { getFieldForFormat } = await import("../../../../jsonapi/utils");
  const wmsCreateFields = [getFieldForFormat(
    "getCapabilitiesUrl",
    { type: "string", format: "uri", description: "a valid get capabilities url." },
    true,
    false,
    true,
  )];
  return {
    useFieldsForOperation: ({ operationId }: { operationId: string }) =>
      operationId === "create_WebMapService" ? wmsCreateFields : [],
  };
});

/** The same `useCanAccess` the native `CreateButton` judges itself by - its
 *  text names the *completed* answer, so an absence is measured from a
 *  settled denial and never from the pending state the button hides in. */
const CreateAccessProbe = () => {
  const resource = useResourceContext();
  const { canAccess, isPending } = useCanAccess({ action: "create", resource });
  return <output aria-label="Create access">{isPending ? "pending" : String(canAccess)}</output>;
};

/** The personas of the shipped catalogue of #731, as `who-am-i` answers them
 *  (the snapshots of `permissions.spec`): the read-only `viewer` holds no
 *  add, the `resource_editor` holds the WMS registration. */
const VIEWER: PermissionSnapshot = {
  roles: ["viewer"], administeredOrganizationIds: [], isSuperuser: false,
  modelAddPermissions: [],
};
const EDITOR: PermissionSnapshot = {
  roles: ["resource_editor"], administeredOrganizationIds: [], isSuperuser: false,
  modelAddPermissions: ["registry.add_webmapservice", "registry.add_webfeatureservice"],
};

/** The authProvider of the app answers `canAccess` from the snapshot table;
 *  this is that answer, with the completed result of every check captured so
 *  a denial can be awaited rather than merely invoked. */
const persona = (snapshot: PermissionSnapshot) => {
  const answers = new Map<string, Promise<boolean>>();
  const canAccess = vi.fn((params: { action: string, resource: string }) => {
    const answer = Promise.resolve(
      canAccessFromSnapshot({ ...params, authenticated: true, snapshot }));
    answers.set(`${params.action}:${params.resource}`, answer);
    return answer;
  });
  const authProvider: AuthProvider = {
    login: async () => undefined,
    logout: async () => undefined,
    checkAuth: async () => undefined,
    checkError: async () => undefined,
    canAccess,
  };
  const answered = async (action: string, resource: string) => {
    const key = `${action}:${resource}`;
    await waitFor(() => expect(answers.has(key)).toBe(true));
    return answers.get(key)!;
  };
  return { authProvider, answered };
};

/** the process the `202` of the registration answers with: the record the POST
 *  asked for does not exist yet, only the process which brings it (#1910) */
const acceptedProcess = { id: "79907", status: "pending", processType: "registration" };

const renderList = (
  path: string,
  authProvider?: AuthProvider,
  create = vi.fn().mockResolvedValue({ data: { id: "wms-new" } }),
  createAccepted = vi.fn().mockResolvedValue({ data: acceptedProcess, accepted: true }),
) => render(
  <MemoryRouter initialEntries={[path]}>
    <AdminContext authProvider={authProvider} i18nProvider={polyglotI18nProvider(() => en, "en")} store={memoryStore()} dataProvider={Object.assign(
      testDataProvider({
        getOne: vi.fn().mockResolvedValue({ data: { id: "service-1" } }),
        create,
      }),
      { createAccepted },
    )}>
      <ResourceDefinitionContextProvider definitions={{
        WebMapService: { name: "WebMapService", hasList: true, hasCreate: true, hasEdit: true, hasShow: true, options: { label: "WebMapService" } },
      }}>
        <ResourceContextProvider value="WebMapService">
          <Routes>
            <Route path="/WebMapService/*" element={<ListWebMapService />} />
          </Routes>
        </ResourceContextProvider>
      </ResourceDefinitionContextProvider>
    </AdminContext>
  </MemoryRouter>,
);

/** the helper text MUI links to an input by `aria-describedby` */
const helperTextOf = (input: HTMLElement) =>
  document.getElementById(input.getAttribute("aria-describedby") ?? "")?.textContent;

/** wait until the create check has *settled* into `answer` - the same
 *  `useCanAccess` the native `CreateButton` judges itself by */
const settledCreateAccess = async (answer: "true" | "false" | "pending") => {
  await waitFor(() => expect(screen.getByLabelText("Create access")).toHaveTextContent(answer));
};

describe("the create gate of #1911 on the WMS list", () => {
  it("offers the viewer neither the Create button nor the form", async () => {
    const { authProvider, answered } = persona(VIEWER);
    renderList("/WebMapService", authProvider);

    // the denial has *arrived* - the button is not merely still hidden from
    // a check which has not answered
    expect(await answered("create", "WebMapService")).toBe(false);
    await settledCreateAccess("false");
    expect(screen.queryByRole("link", { name: "Create" })).not.toBeInTheDocument();
  });

  it("keeps the form away from a viewer who types its address", async () => {
    const { authProvider, answered } = persona(VIEWER);
    renderList("/WebMapService/create", authProvider);

    expect(await answered("create", "WebMapService")).toBe(false);
    await settledCreateAccess("false");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
  });

  it("shows no form while the check has not answered", async () => {
    // the state a slow `who-am-i` leaves the screen in: `<Create>` waits for
    // the answer instead of rendering the form and letting the POST fail
    const canAccess = vi.fn(() => new Promise<boolean>(() => undefined));
    const authProvider: AuthProvider = {
      login: async () => undefined,
      logout: async () => undefined,
      checkAuth: async () => undefined,
      checkError: async () => undefined,
      canAccess,
    };
    renderList("/WebMapService/create", authProvider);

    await waitFor(() => expect(canAccess).toHaveBeenCalled());
    await settledCreateAccess("pending");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("lets the editor open the real registration form and save from it", async () => {
    const { authProvider, answered } = persona(EDITOR);
    const create = vi.fn();
    const createAccepted = vi.fn().mockResolvedValue({ data: acceptedProcess, accepted: true });
    renderList("/WebMapService", authProvider, create, createAccepted);

    expect(await answered("create", "WebMapService")).toBe(true);
    await settledCreateAccess("true");
    fireEvent.click(screen.getByRole("link", { name: "Create" }));
    expect(screen.getByLabelText("Location")).toHaveTextContent("/WebMapService/create");

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Create WebMapService");
    const url = within(dialog).getByRole("textbox", { name: "getCapabilitiesUrl" });
    expect(helperTextOf(url)).toBe("a valid get capabilities url.");

    fireEvent.change(url, { target: { value: "https://example.com/wms" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    // the schema names the 202 for this create, so the registration is
    // accepted and followed as a process rather than answered as a record
    await waitFor(() => expect(createAccepted).toHaveBeenCalledWith("WebMapService", expect.objectContaining({
      data: expect.objectContaining({ getCapabilitiesUrl: "https://example.com/wms" }),
    })));
    expect(create).not.toHaveBeenCalled();
    // the drawer follows the process this registration started
    await waitFor(() => expect(state.track).toHaveBeenCalledWith(expect.objectContaining({ id: "79907" })));
  });

  it("renders the schema's own words under an invalid getCapabilitiesUrl, never an object", async () => {
    const { authProvider, answered } = persona(EDITOR);
    const create = vi.fn();
    const createAccepted = vi.fn();
    renderList("/WebMapService/create", authProvider, create, createAccepted);

    expect(await answered("create", "WebMapService")).toBe(true);
    await settledCreateAccess("true");
    const dialog = await screen.findByRole("dialog");
    const url = within(dialog).getByRole("textbox", { name: "getCapabilitiesUrl" });

    fireEvent.change(url, { target: { value: "not-a-url" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    // the feedback of the refused value, rendered: the description of the
    // schema names the format - the "[object Object]" of a JSON-serialized
    // RegExp is the bug this pins away
    await waitFor(() => expect(url).toHaveAttribute("aria-invalid", "true"));
    expect(helperTextOf(url)).toBe("a valid get capabilities url.");
    expect(helperTextOf(url)).not.toContain("[object Object]");
    expect(create).not.toHaveBeenCalled();
    expect(createAccepted).not.toHaveBeenCalled();
  });

  it("submits the internal capabilities address of the issue unchanged (#1930)", async () => {
    // the address the issue could not register: the IP of the stack, the path
    // of the mapfile and the OGC query - all of which the hand-written regex
    // of the `uri` format refused as a format error, before a request was sent
    const capabilitiesUrl = "http://172.23.0.5/cgi-bin/mapserv?map=/etc/mapserver/mapfiles/wfs_test_data.map&SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0";
    const { authProvider, answered } = persona(EDITOR);
    const create = vi.fn();
    const createAccepted = vi.fn().mockResolvedValue({ data: acceptedProcess, accepted: true });
    renderList("/WebMapService/create", authProvider, create, createAccepted);

    expect(await answered("create", "WebMapService")).toBe(true);
    await settledCreateAccess("true");
    const dialog = await screen.findByRole("dialog");
    const url = within(dialog).getByRole("textbox", { name: "getCapabilitiesUrl" });

    fireEvent.change(url, { target: { value: capabilitiesUrl } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    // the registration is started and the value arrives at the api as it was
    // typed: the query string and its encoding are left alone by the validator
    await waitFor(() => expect(createAccepted).toHaveBeenCalledWith("WebMapService", expect.objectContaining({
      data: expect.objectContaining({ getCapabilitiesUrl: capabilitiesUrl }),
    })));
    expect(url).not.toHaveAttribute("aria-invalid", "true");
    expect(create).not.toHaveBeenCalled();
  });
});
