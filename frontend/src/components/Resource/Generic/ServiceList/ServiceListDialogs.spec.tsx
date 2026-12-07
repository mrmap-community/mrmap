import { AdminContext, CreateButton, EditButton, Notification, ResourceContextProvider, ResourceDefinitionContextProvider, memoryStore, testDataProvider, TextInput } from "react-admin";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import polyglotI18nProvider from "ra-i18n-polyglot";
import { beforeEach, describe, expect, it, vi } from "vitest";

import en from "../../../../i18n/en";
import CatalogueServiceList from "../../CatalogueService/CatalogueServiceList";
import ListWebFeatureService from "../../WebFeatureService/List/ListWebFeatureService";
import ListWebMapService from "../../WebMapService/List/ListWebMapService";

const state = vi.hoisted(() => ({
  /** the operations of the openapi document, by id; the `202` of a create is
   *  what tells the backend's `AsyncCreateMixin` ones from the synchronous */
  operations: {} as Record<string, { responses: Record<string, unknown> }>,
  create: vi.fn(),
  createAccepted: vi.fn(),
  setOpen: vi.fn(),
  track: vi.fn(),
}));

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
  default: () => <>
    <p>Service form fields</p>
    <TextInput source="title" validate={(value) => (value ? undefined : "A title is required")} />
  </>,
}));

vi.mock("../../../../jsonapi/hooks/useResourceSchema", () => ({ default: () => ({}) }));
vi.mock("../../../../jsonapi/hooks/useFieldsForOperation", () => ({ useFieldsForOperation: () => [] }));
// the create asks the openapi document whether the backend answers it with a
// background process, which is the decision of #1910
vi.mock("../../../../context/HttpClientContext", () => ({
  useHttpClientContext: () => ({ api: { getOperation: (id: string) => state.operations[id] } }),
}));
// the job center is mounted by the layout, which a list screen spec does not render
vi.mock("../../../../components/Resource/BackgroundProcess/JobCenter/BackgroundJobCenterContext", () => ({
  useBackgroundJobCenter: () => ({ setOpen: state.setOpen, track: state.track }),
}));

const cases = [
  { resource: "WebMapService", List: ListWebMapService },
  { resource: "WebFeatureService", List: ListWebFeatureService },
  { resource: "CatalogueService", List: CatalogueServiceList },
];

/** what the shipped catalog answers to an accepted registration */
const ACCEPTED = "The registration was accepted and runs in the background. The job center follows its progress.";

/** the process a `202` registration answers with: the `BackgroundProcess`
 *  which will bring the service into the world */
const acceptedProcess = { id: "79907", status: "pending", processType: "registration" };

const renderList = (
  resource: string,
  List: typeof CatalogueServiceList,
  path = `/${resource}`,
) => render(
  <MemoryRouter initialEntries={[path]}>
    <AdminContext
      i18nProvider={polyglotI18nProvider(() => en, "en")}
      store={memoryStore()}
      dataProvider={Object.assign(
        testDataProvider({
          getOne: vi.fn().mockResolvedValue({ data: { id: "service-1" } }),
        }),
        { create: state.create, createAccepted: state.createAccepted },
      )}
    >
      <ResourceDefinitionContextProvider definitions={{
        [resource]: { name: resource, hasList: true, hasCreate: true, hasEdit: true, hasShow: true, options: { label: resource } },
      }}>
        <ResourceContextProvider value={resource}>
          <Routes>
            <Route path={`/${resource}/*`} element={<List />} />
          </Routes>
        </ResourceContextProvider>
      </ResourceDefinitionContextProvider>
      {/* the toasts of the app: without this component the answer of a
          submission is queued but never told to the user */}
      <Notification />
    </AdminContext>
  </MemoryRouter>,
);

/** the save button of the dialog header: a `SaveButton type="button"`, which
 *  saves through the save context instead of submitting the form around it */
const headerSaveButton = async () => {
  const dialog = await screen.findByRole("dialog");
  const save = within(dialog).getByRole("button", { name: "Save" });
  expect(save).toHaveAttribute("type", "button");
  return save;
};

const fillTitle = async (title: string) => {
  const dialog = await screen.findByRole("dialog");
  fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: title } });
};

beforeEach(() => {
  vi.clearAllMocks();
  state.operations = {};
});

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

  /**
   * The services of the backend are registered asynchronously
   * (`AsyncCreateMixin`): the dialog must send one accepted request, tell the
   * user the registration was accepted and hand the answered process to the
   * job center - never run react-admin's create, whose cache would hold a
   * service which does not exist yet (#1910).
   */
  it("registers through one accepted request from the header save button", async () => {
    state.operations[`create_${resource}`] = { responses: { "202": {} } };
    state.createAccepted.mockResolvedValue({ data: acceptedProcess, accepted: true });
    renderList(resource, List, `/${resource}/create`);
    await fillTitle("a new service");
    fireEvent.click(await headerSaveButton());

    expect(await screen.findByText(ACCEPTED)).toBeVisible();
    expect(state.createAccepted).toHaveBeenCalledTimes(1);
    expect(state.createAccepted).toHaveBeenCalledWith(
      resource,
      expect.objectContaining({ data: expect.objectContaining({ title: "a new service" }) }),
    );
    expect(state.create).not.toHaveBeenCalled();
    // the drawer follows the very process of this registration
    expect(state.track).toHaveBeenCalledWith(expect.objectContaining({ id: "79907" }));
    expect(state.setOpen).toHaveBeenCalledWith(true);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByLabelText("Location")).toHaveTextContent(`/${resource}`);
  });

  it("keeps the header save button busy while the registration runs", async () => {
    state.operations[`create_${resource}`] = { responses: { "202": {} } };
    let resolveSubmission: (value: { data: typeof acceptedProcess; accepted: boolean }) => void = () => undefined;
    state.createAccepted.mockReturnValue(new Promise((resolve) => { resolveSubmission = resolve; }));
    renderList(resource, List, `/${resource}/create`);
    await fillTitle("a new service");
    fireEvent.click(await headerSaveButton());

    expect(await screen.findByRole("progressbar")).toBeInTheDocument();
    resolveSubmission({ data: acceptedProcess, accepted: true });
    await screen.findByText(ACCEPTED);
  });

  it("tells the reason of a refused registration and keeps the dialog open", async () => {
    state.operations[`create_${resource}`] = { responses: { "202": {} } };
    state.createAccepted.mockRejectedValue(Object.assign(
      new Error("CSRF Failed: Origin checking failed"),
      { status: 403, body: { errors: { root: { serverError: "CSRF Failed: Origin checking failed" } } } },
    ));
    renderList(resource, List, `/${resource}/create`);
    await fillTitle("a new service");
    fireEvent.click(await headerSaveButton());

    expect(await screen.findByText("CSRF Failed: Origin checking failed")).toBeVisible();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.queryByText(ACCEPTED)).not.toBeInTheDocument();
    expect(state.track).not.toHaveBeenCalled();
    expect(state.setOpen).not.toHaveBeenCalled();
  });

  it("does not ask the api while a required field is missing", async () => {
    state.operations[`create_${resource}`] = { responses: { "202": {} } };
    renderList(resource, List, `/${resource}/create`);
    fireEvent.click(await headerSaveButton());

    expect(await screen.findByText("A title is required")).toBeVisible();
    expect(state.createAccepted).not.toHaveBeenCalled();
    expect(state.create).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
});

/**
 * A resource the backend creates synchronously keeps react-admin's create: its
 * record is answered by the POST itself and belongs in the cache.
 */
describe("the create dialog of a synchronously created resource", () => {
  it("runs the standard create from the header save button", async () => {
    state.operations["create_WebMapService"] = { responses: { "201": {} } };
    state.create.mockResolvedValue({ data: { id: "42", title: "a new service" } });
    renderList("WebMapService", ListWebMapService, "/WebMapService/create");
    await fillTitle("a new service");
    fireEvent.click(await headerSaveButton());

    await waitFor(() => expect(state.create).toHaveBeenCalledTimes(1));
    expect(state.create).toHaveBeenCalledWith(
      "WebMapService",
      expect.objectContaining({ data: expect.objectContaining({ title: "a new service" }) }),
    );
    expect(state.createAccepted).not.toHaveBeenCalled();
    expect(state.track).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
});
