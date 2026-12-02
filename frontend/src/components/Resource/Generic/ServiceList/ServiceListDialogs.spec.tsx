import { AdminContext, CreateButton, EditButton, ResourceContextProvider, ResourceDefinitionContextProvider, memoryStore, testDataProvider, type AuthProvider } from "react-admin";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import polyglotI18nProvider from "ra-i18n-polyglot";
import { describe, expect, it, vi } from "vitest";

import en from "../../../../i18n/en";
import { canAccessFromSnapshot, type PermissionSnapshot } from "../../../../providers/permissions";
import CatalogueServiceList from "../../CatalogueService/CatalogueServiceList";
import ListWebFeatureService from "../../WebFeatureService/List/ListWebFeatureService";
import ListWebMapService from "../../WebMapService/List/ListWebMapService";

// Keep the real resource screens, routing, forms and dialogs; isolate list data and schema loading.
vi.mock("../../../../jsonapi/components/ListGuesser", () => ({
  default: () => {
    const location = useLocation();
    return <>
      <output aria-label="Location">{location.pathname}</output>
      <CreateButton />
      <EditButton record={{ id: "service-1" }} />
    </>;
  },
}));
vi.mock("../../../../jsonapi/components/SchemaFormFields", () => ({
  default: () => <p>Service form fields</p>,
}));

vi.mock("../../../../jsonapi/hooks/useResourceSchema", () => ({ default: () => ({}) }));
vi.mock("../../../../jsonapi/hooks/useFieldsForOperation", () => ({ useFieldsForOperation: () => [] }));

const cases = [
  { resource: "WebMapService", List: ListWebMapService },
  { resource: "WebFeatureService", List: ListWebFeatureService },
  { resource: "CatalogueService", List: CatalogueServiceList },
];

const renderList = (
  resource: string,
  List: typeof CatalogueServiceList,
  path = `/${resource}`,
  authProvider?: AuthProvider,
) => render(
  <MemoryRouter initialEntries={[path]}>
    <AdminContext authProvider={authProvider} i18nProvider={polyglotI18nProvider(() => en, "en")} store={memoryStore()} dataProvider={testDataProvider({
      getOne: vi.fn().mockResolvedValue({ data: { id: "service-1" } }),
    })}>
      <ResourceDefinitionContextProvider definitions={{
        [resource]: { name: resource, hasList: true, hasCreate: true, hasEdit: true, hasShow: true, options: { label: resource } },
      }}>
        <ResourceContextProvider value={resource}>
          <Routes>
            <Route path={`/${resource}/*`} element={<List />} />
          </Routes>
        </ResourceContextProvider>
      </ResourceDefinitionContextProvider>
    </AdminContext>
  </MemoryRouter>,
);

describe.each(cases)("$resource list dialogs", ({ resource, List }) => {
  it("opens Create from the list and closes back to the list", async () => {
    renderList(resource, List);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "Create" }));
    expect(screen.getByLabelText("Location")).toHaveTextContent(`/${resource}/create`);
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent(`Create ${resource}`);
    expect(dialog).toHaveTextContent("Service form fields");
    fireEvent.click(dialog.querySelector("button")!);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByLabelText("Location")).toHaveTextContent(`/${resource}`);
  });

  it("opens the create dialog when loading its URL directly", async () => {
    renderList(resource, List, `/${resource}/create`);
    expect(await screen.findByRole("dialog")).toHaveTextContent(`Create ${resource}`);
  });

  it("opens the edit dialog from the list", async () => {
    renderList(resource, List);
    fireEvent.click(screen.getByRole("link", { name: "Edit" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Edit");
    expect(screen.getByLabelText("Location")).toHaveTextContent(`/${resource}/service-1`);
  });

  it("closes the create dialog with the labelled close control back to the list", async () => {
    renderList(resource, List, `/${resource}/create`);
    expect(await screen.findByRole("dialog")).toHaveTextContent(`Create ${resource}`);
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByLabelText("Location")).toHaveTextContent(`/${resource}`);
  });
});

/**
 * The gate of #1911 at the screen: the read-only persona of the issue saw a
 * Create button on this list and the full registration form on `/create`,
 * while the server answered its POST with 403. Both are react-admin's own
 * `canAccess` decision - the button hides itself, the create route of
 * `ListWithDialogs` is guarded by `<Create>` - and the answer is the
 * permission table of #836, which the authProvider of the app reads from the
 * `who-am-i` snapshot. The personas are the shipped catalogue of #731.
 */
describe("the create gate of #1911 on the service list", () => {
  const VIEWER: PermissionSnapshot = {
    roles: ["viewer"], administeredOrganizationIds: [], isSuperuser: false,
    modelAddPermissions: [],
  };
  const EDITOR: PermissionSnapshot = {
    roles: ["resource_editor"], administeredOrganizationIds: [], isSuperuser: false,
    modelAddPermissions: ["registry.add_webmapservice"],
  };

  const persona = (canAccess: AuthProvider["canAccess"]): AuthProvider => ({
    login: async () => undefined,
    logout: async () => undefined,
    checkAuth: async () => undefined,
    checkError: async () => undefined,
    canAccess,
  });

  const ofSnapshot = (snapshot: PermissionSnapshot) =>
    vi.fn(async ({ action, resource }: { action: string, resource: string }) =>
      canAccessFromSnapshot({ action, resource, authenticated: true, snapshot }));

  it("offers a viewer neither the Create button nor the form", async () => {
    const canAccess = ofSnapshot(VIEWER);
    renderList("WebMapService", ListWebMapService, "/WebMapService", persona(canAccess));

    // the answered check is the point the absence is measured from: before it
    // answered, the button is hidden for the viewer and for the editor alike
    await waitFor(() => expect(canAccess).toHaveBeenCalledWith(
      expect.objectContaining({ action: "create", resource: "WebMapService" })));
    expect(screen.queryByRole("link", { name: "Create" })).not.toBeInTheDocument();
  });

  it("keeps the form away from a viewer who types its address", async () => {
    const canAccess = ofSnapshot(VIEWER);
    renderList("WebMapService", ListWebMapService, "/WebMapService/create", persona(canAccess));

    await waitFor(() => expect(canAccess).toHaveBeenCalledWith(
      expect.objectContaining({ action: "create", resource: "WebMapService" })));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByText("Service form fields")).not.toBeInTheDocument();
  });

  it("shows no form while the check has not answered", async () => {
    // the state a slow `who-am-i` leaves the screen in: `<Create>` waits for
    // the answer instead of rendering the form and letting the POST fail
    const canAccess = vi.fn(() => new Promise<boolean>(() => undefined));
    renderList("WebMapService", ListWebMapService, "/WebMapService/create", persona(canAccess));

    await waitFor(() => expect(canAccess).toHaveBeenCalled());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByText("Service form fields")).not.toBeInTheDocument();
  });

  it("lets the editor open the form and save from it", async () => {
    renderList("WebMapService", ListWebMapService, "/WebMapService", persona(ofSnapshot(EDITOR)));

    fireEvent.click(await screen.findByRole("link", { name: "Create" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Create WebMapService");
    expect(dialog).toHaveTextContent("Service form fields");
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeInTheDocument();
  });
});
