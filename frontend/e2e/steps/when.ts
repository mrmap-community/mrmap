import { expect } from "@playwright/test";
import { createBdd, defineParameterType, type DataTable } from "playwright-bdd";

import { test } from "../support/fixtures";
import { fieldTableRows } from "../support/dataTable";
import { resolveFormValue } from "../support/formValues";
import { resolveNamedValue } from "../support/namedValues";
import { SCREENS, SCREEN_NAMES, collectionOf, deepLinkPath, resourceScreen, screenPath, writableScreen } from "../support/paths";
import type { E2EWorld } from "../support/world";
import { PROCESS_TYPES, queueJob, isProcessType } from "../support/waiters";

// The When category of the step grammar (#1688). Exactly one action per step,
// because an action with a different expected outcome belongs in a different
// scenario (rule R5: one mutation per scenario). A mutation is done over the API
// unless the mutation itself is what the UI is tested for — that exception is
// spelled out in the contract, not left to a reader's judgement.

const { When } = createBdd(test);

// The screen names a feature file may use, as a cucumber parameter type built
// from the same table the resolver reads. A step written with {word} would match
// "I open the wms list screen" too, and cucumber-expressions then refuses the
// ambiguity at load time; an enumerated type cannot overlap with {word}.
defineParameterType({
  name: "screen",
  // "the dataset list" reads with a space, the table keys it with an underscore.
  regexp: new RegExp(`(?:${[...SCREEN_NAMES].sort((a, b) => b.length - a.length).join("|")})`.replace(/_/g, "[\\s_]")),
});

When("I open the {screen} screen", async ({ world }, screen) => {
  world.resetResponses();
  await world.ui.goto(screenPath(screen));
});

When("I open the list of {word}", async ({ world }, resource) => {
  // The name of the step is resolved through the resource table; a step which
  // built `/${resource}` would put a route into the step library, which the
  // selector policy of #1688 forbids (#1690).
  world.resetResponses();
  await world.ui.goto(screenPath(resourceScreen(resource).screen));
});

When("I open the path {string}", async ({ world }, path) => {
  world.resetResponses();
  await world.ui.goto(path);
});

When("I search for {string}", async ({ world }, value) => {
  await world.ui.field("Search").fill(resolveFormValue(resolveNamedValue(value)));
});

When("I clear the search field", async ({ world }) => {
  // The refresh of the search page (#1034): the empty term returns the
  // records the filter had hidden.
  await world.ui.field("Search").fill("");
});

When("I expand the results of {word}", async ({ world }, group) => {
  await world.ui.expandGroup(group);
});

When("I sort by {word} {word}", async ({ world }, field, direction) => {
  await world.ui.clickButton(`sort by ${field}`);
  const flip = direction.toLowerCase() === "descending" ? `${field} descending` : `${field} ascending`;
  await world.page.getByRole("menuitem", { name: new RegExp(flip, "i") }).first().click();
});

When("I add the filter {string}", async ({ world }, filter) => {
  await world.ui.clickButton("ADD FILTER");
  await world.page.getByRole("option", { name: filter, exact: false }).first().click();
});

When("I export the current view", async ({ world }) => {
  const download = world.page.waitForEvent("download", { timeout: 30_000 });
  await world.ui.clickButton("EXPORT");
  const file = await download;
  world.lastExport = file.suggestedFilename();
  // the stream has to be consumed, or the download of the response body never finishes
  (await file.createReadStream()).resume();
});

When("I refresh the page", async ({ world }) => {
  world.resetResponses();
  await world.page.reload({ waitUntil: "domcontentloaded" });
});

When("I open the create form of {word}", async ({ world }, resource) => {
  world.resetResponses();
  await world.ui.goto(`${screenPath(resourceScreen(resource).screen)}/create`);
});

When("I open the record {string} of {word}", async ({ world }, value, resource) => {
  // The row action of the resource (support/paths.ts), scoped to the row which
  // carries the exact title the step names, on the screen the resource names.
  // The row has to answer *first*, as exactly one row: two rows of the same
  // title where only one renders the requested action would otherwise let the
  // click resolve to the right control of the wrong record (#1690 review,
  // finding 1). `click()` is then an actionability wait: a control which renders
  // late is waited for, and a control present twice is Playwright's own
  // strict-mode error — no `count()` of ours decides anything and nothing picks
  // `first()`.
  const screen = resourceScreen(resource);
  const text = resolveNamedValue(value);
  world.expectOnScreen(screen);
  await expect(
    world.ui.listRowContaining(screen, text),
    `${screen.screen}: the ${resource} list answers no single row named "${text}"`,
  ).toHaveCount(1, { timeout: 30_000 });
  await world.ui.rowAction(screen, text, screen.opens).click();
});

When("I switch the language to {word}", async ({ world }, language) => {
  // The real language control of the app bar. The click goes through
  // `i18nProvider.changeLocale`, which is the only place the catalog is swapped;
  // the scenario then asserts the label which changed (#1690 review, finding 3).
  // The button is identified by the two language names the application offers,
  // so the step does not have to assume which language is currently active — and
  // strictness still reports a second such button.
  const names = new RegExp(`^(${world.ui.languageName("en")}|${world.ui.languageName("de")})$`, "i");
  await world.ui.languageButton(names).click();
  await world.ui.languageEntry(language).click();
});

When("I fill the form field {string} with {string}", async ({ world }, label, value) => {
  await world.ui.field(label).fill(resolveFormValue(value));
});

When("I choose {string} for the form field {string}", async ({ world }, option, label) => {
  await world.ui.selectOption(label, option);
});

When("I submit the form", async ({ world }) => {
  world.resetResponses();
  await world.ui.submitForm();
});

When("I call the endpoint {string} with {word}", async ({ world }, path, method) => {
  world.resetResponses();
  const response = await world.request.fetch(path, { method: method.toUpperCase(), headers: { Accept: "application/vnd.api+json" } });
  expect(response.status(), `${method.toUpperCase()} ${path}`).toBeLessThan(400);
});

When("I queue the {word} job for the record named {string}", async ({ world }, processType, name) => {
  // The one mutation which starts background work (#1693): the step queues the
  // job over the API — the queueing itself is not what a UI test observes — and
  // records the correlation the matching Then waits on. The record is addressed
  // by its name through the API, never by a fixture constant in the step.
  if (!isProcessType(processType))
    throw new Error(`unknown process type "${processType}" — known: ${PROCESS_TYPES.join(", ")}`);
  const queued = await queueJob(world, processType, resolveNamedValue(name));
  world.rememberQueuedJob(processType, queued.relatedId, queued.knownJobIds);
});

When("I log out", async ({ world }) => {
  await world.ui.logout();
});

// The generic record actions of #1692. One set of steps drives create and
// delete for every resource the mapping in `support/paths.ts` grants them —
// there is no per-resource CRUD step, and a resource which offers no operation
// is refused by the mapping gate before a single control is looked for. The
// record a scenario created is referred to anonymously ("the record I
// created"): its generated unique name is decided once, in the create step,
// and lives in the world, so no feature file ever carries a value it cannot
// know in advance.

/** The response of a write to a collection or one of its records, matched on
 * the *path* alone with the trailing slash tolerated — `POST /api/registry/
 * keywords` and `.../keywords/` are the same collection route, and the 3xx a
 * redirect answers with is deliberately excluded so the wait resolves on the
 * browser's final answer, success or refusal, never on the redirect itself. */
const apiWriteWaiting = (world: E2EWorld, pattern: RegExp, method: string) =>
  world.page.waitForResponse(
    (response) =>
      response.request().method() === method &&
      pattern.test(new URL(response.url()).pathname) &&
      (response.status() < 300 || response.status() >= 400),
    { timeout: 30_000 },
  );

/** The body of the create step, exported for `specs/step-contract.spec.ts`
 * (same reason `assertFieldValues` is): the order of its decisions — gate,
 * table, navigation, wait before click — is the contract, and a scenario
 * cannot misuse it into proving the failures. */
export const createRecord = async (world: E2EWorld, resource: string, table: DataTable) => {
  // Everything the step can decide without a browser is decided first: the
  // operation gate of the mapping and the Data Table contract both answer
  // before the screen moves, so a misuse is reported as itself rather than as
  // a control that never appeared below a half-open dialog (#1692).
  const screen = writableScreen(resource, "create");
  // The table is resolved once, here, into the strings the dialog will be
  // filled with: `{{uniqueName}}` answers differently per call, so resolving
  // it twice would remember one name and fill another. The first row carries
  // the name the record will be known by — the same title fact the list
  // assertions of #1690 look up in the `titleSource` column. It is remembered,
  // so the later steps which open and delete "the record I created" read this
  // very value from the world.
  const rows = fieldTableRows(table).map(
    ([field, raw]) => [field, resolveFormValue(resolveNamedValue(raw))] as const,
  );
  const name = rows[0][1];
  const identity = SCREENS[screen.screen].slice(1);
  await world.ui.goto(`${screenPath(screen.screen)}/create`);
  await world.ui.awaitDialog("create", identity);
  for (const [field, value] of rows) await world.ui.dialogField("create", identity, field).fill(value);
  // The POST is waited for from before the click on: react-admin fires the
  // mutation from the click and answers with its notification, and the step
  // must see the created record's id, not the notification's wording.
  const posted = apiWriteWaiting(world, new RegExp(`^/api/registry/${collectionOf(resource)}/?$`), "POST");
  await world.ui.dialogButton("create", identity, "save").click();
  const created = await posted;
  if (created.status() >= 400)
    throw new Error(`creating a ${resource} answered ${created.status()}: ${(await created.text()).slice(0, 300)}`);
  const id = String((await created.json())?.data?.id ?? "");
  if (!id) throw new Error(`the created ${resource} carried no JSON:API id`);
  world.remember(resource, id, name);
};

When("I create a record of {word} with values:", async ({ world }, resource, table: DataTable) =>
  createRecord(world, resource, table),
);

When("I open the record I created of {word}", async ({ world }, resource) => {
  const screen = writableScreen(resource);
  const record = world.lastCreated(resource);
  world.expectOnScreen(screen);
  // The row must answer as exactly one row first (#1690 review): clicking
  // into nothing would otherwise wait thirty seconds for a control of a row
  // the list does not have. The click then opens whatever the mapping says a
  // record of this resource opens — the Thens assert what stood up.
  await expect(
    world.ui.listRowContaining(screen, record.name),
    `${screen.screen}: the ${resource} list answers no single row named "${record.name}"`,
  ).toHaveCount(1, { timeout: 30_000 });
  await world.ui.rowAction(screen, record.name, screen.opens).click();
});

/** The body of the delete step, exported for the step contract for the same
 * reason as `createRecord`. */
export const deleteCreatedRecord = async (world: E2EWorld, resource: string) => {
  const screen = writableScreen(resource, "delete");
  const record = world.lastCreated(resource);
  world.expectOnScreen(screen, "under");
  // react-admin 5.15 deletes a record "undoable": the click removes the row
  // optimistically and queues the DELETE, which fires only when the
  // notification auto-hides and dequeues it. The wait therefore starts before
  // the click and spans the undo window; the step asserts the real request,
  // not the optimistic paint and not the toast (#1692).
  const removed = apiWriteWaiting(world, new RegExp(`^/api/registry/${collectionOf(resource)}/[^/]+/?$`), "DELETE");
  await world.ui.dialogButton("edit", record.name, "delete").click();
  const response = await removed;
  if (response.status() >= 400)
    throw new Error(`deleting the ${resource} "${record.name}" answered ${response.status()}`);
};

When("I delete the record I created of {word}", async ({ world }, resource) =>
  deleteCreatedRecord(world, resource),
);

When("I submit the create form of {word}", async ({ world }, resource) => {
  // The negative of the create path: `ListWithDialogs` renders its save
  // button `alwaysEnable`, so an invalid form is refused client-side —
  // react-hook-form never fires `onSubmit` and no request leaves the page.
  // The step performs the click and nothing else; the Thens assert the mark
  // the form leaves and the silence of the response log.
  const screen = writableScreen(resource, "create");
  world.resetResponses();
  await world.ui.dialogButton("create", SCREENS[screen.screen].slice(1), "save").click();
});

// The navigations and map surfaces migrated from the plain spec suite (#1695).
// The route of a deep link is the table's fact (`support/paths.ts`) and the
// Leaflet interaction is the adapter's — the feature file names neither a URL,
// a uuid nor a class.

When("I open the deep link {string}", async ({ world }, name) => {
  world.resetResponses();
  const response = await world.page.goto(deepLinkPath(name));
  world.lastNavigationStatus = response?.status();
});

When("I open the filter options", async ({ world }) => {
  await world.ui.clickButton("ADD FILTER");
});

When("I toggle the map view of the list", async ({ world }) => {
  await world.ui.toggleMapView();
});

When("I zoom the map {word} {int} time(s)", async ({ world }, direction, times) => {
  if (direction !== "in" && direction !== "out")
    throw new Error(`unknown zoom direction "${direction}" — the map control zooms in and out`);
  await world.ui.zoomMap(direction, times);
});

When("I search this area", async ({ world }) => {
  await world.ui.searchThisArea();
  // The state-based replacement of the spec's fixed 4 s wait (#1695): the
  // click has had its effect when the response log carries the area query —
  // `ServiceExplorer.tsx` turns the button into a `bbox_lat_lon__intersects`
  // filter of the dataset list, and the log of the world is the authority on
  // which requests the page really made. The poll is Playwright's native one:
  // the merged waiters module (#1693) no longer exports the generic pollUntil.
  await expect
    .poll(() => world.lastResponsesFor(/bbox_lat_lon__intersects/).length, {
      timeout: 20_000,
      intervals: [500],
      message: "the area query did not reach the dataset list",
    })
    .toBeGreaterThan(0);
});
