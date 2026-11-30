import { expect } from "@playwright/test";
import { createBdd } from "playwright-bdd";

import { test } from "../support/fixtures";
import { resourceScreen } from "../support/paths";
import type { E2EWorld } from "../support/world";
import { resolveNamedValue } from "../support/namedValues";
import { expectBackgroundProcessState } from "../support/waiters";

// The Then category of the step grammar (#1688). A Then either observes the UI
// (through the adapter, never through a selector) or asserts an API invariant
// (through the response log of the world, never through a re-request). The
// asynchronous shape carries its interval and deadline in code.

const { Then } = createBdd(test);

/**
 * The operation whose presence `components/MrMapFrontend.tsx` turns into
 * `hasCreate` / `hasEdit` for a resource. The mapping is written down once, next
 * to its only consumer; an unknown action is a typo in a feature file.
 */
const OPERATION_OF_ACTION: Record<string, string> = {
  create: "create",
  edit: "partial_update",
  delete: "destroy",
};

const expectRecordsReadBack = async (world: E2EWorld, status: number) => {
  const ids = world.created.flatMap((entry) => entry.ids);
  expect(ids.length, "the scenario created nothing to read back").toBeGreaterThan(0);
  for (const id of ids) {
    const response = await world.request.get(`/api/registry/dataset-metadata/${id}`, {
      headers: { Accept: "application/vnd.api+json" },
    });
    expect(response.status(), `read-back of ${id}`).toBe(status);
  }
};

Then("I should see {string}", async ({ world }, value) => {
  await world.ui.seesText(resolveNamedValue(value));
});

Then("I should not see {string}", async ({ world }, value) => {
  await world.ui.doesNotSeeText(resolveNamedValue(value));
});

Then("the list answers with rows", async ({ world }) => {
  // Shape-aware and non-vacuous (#1689 review, finding 1): the route table says
  // whether this screen renders a datagrid or the explorer result list, so a
  // summary tile, a facet counter or the empty-state card can never stand in for
  // a record.
  const rows = world.ui.listRows(world.screenShape);
  await expect(rows.first(), `${world.currentScreen} renders no list row`).toBeVisible({ timeout: 30_000 });
});

Then("the list shows the record named {string}", async ({ world }, value) => {
  // An unnamed "rows are visible" only proves the list request was answered; a
  // named record proves the seeded row the stack is supposed to have is there.
  // `-` keeps the example at the row assertion, which is the strongest claim a
  // screen without a stable business identity can make.
  if (value === "-") return;
  const text = resolveNamedValue(value);
  // Both branches go through the adapter, so the row predicate of the screen is
  // defined in exactly one place: the datagrid rows come from datagridRows(),
  // which excludes the loading skeleton of the react-admin Datagrid (#1689
  // review, finding 5).
  const row = world.ui.listRowContaining(world.screenShape, text);
  await expect(row.first(), `${world.currentScreen} has no row carrying "${text}"`).toBeVisible({ timeout: 30_000 });
});

Then("the list of {word} offers the {word} action", async ({ world }, resource, action) => {
  // A list-level control is looked up in the content region of the screen — the
  // toolbar of a list renders outside the table, so a row-scoped lookup cannot
  // reach it — and the records of the same screen stay reachable only through
  // the row locators (#1690 review, finding 2).
  const { screen } = resourceScreen(resource);
  await expect(
    world.ui.listControl("button", new RegExp(`^${action}$`, "i")),
    `${screen}: the ${resource} list offers no "${action}" action`,
  ).toBeVisible();
});

Then("the record {string} of {word} offers the {word} action", async ({ world }, value, resource, action) => {
  // The row action, scoped to the row of the named record: a control which the
  // app renders once per row can only be proven for the row the scenario named.
  const { shape } = resourceScreen(resource);
  const text = resolveNamedValue(value);
  await expect(
    world.ui.rowAction(shape, text, action as "show" | "edit" | "select"),
    `${resourceScreen(resource).screen}: the ${resource} record "${text}" has no "${action}" action`,
  ).toBeVisible();
});

Then("the {word} dialog of {word} is open", async ({ world }, action, resource) => {
  // The dialog is identified by its own accessible name, never by being "the last
  // dialog": a second dialog can open above it, and "some dialog is open" proves
  // nothing about the intended target (#1690 review, finding 2). MUI portals a
  // dialog to the end of <body>, so the accessible name is the scoping that
  // matters — the element is not nested under whatever opened it.
  //
  // The title of the create dialog of `jsonapi/components/ListWithDialogs.tsx`
  // is "<create label> <resource label>", so a prefix match is the name match;
  // the step names the *action*, not a label, and the same action word decides
  // which operation the schema is asked about when the dialog stays closed.
  const { screen } = resourceScreen(resource);
  const dialog = world.ui.dialog(new RegExp(`^${action}`, "i"));
  try {
    await expect(dialog, `${screen}: the ${resource} ${action} dialog never opened`).toBeVisible();
  } catch (error) {
    // The one targeted schema read of the harness, asked exactly the way
    // `components/MrMapFrontend.tsx` asks it — by `operationId` of the resource,
    // never by a path prefix, so a nested relationship such as
    // `/api/registry/wms/{id}/operations` cannot stand in for the parent's own
    // operation (#1690 review, finding 4). It only *explains* the red step: the
    // UI decides whether a screen has to work, and a missing operation is
    // reported as a missing operation instead of turning into a skipped
    // assertion.
    const operation = `${OPERATION_OF_ACTION[action]}_${screen}`;
    const offered = await world.ui.hasOperation(operation).catch(() => undefined);
    const why =
      offered === undefined
        ? `/api/schema could not be read`
        : offered
          ? `the schema does offer ${operation}, so the screen is not the reason`
          : `the schema has no ${operation} operation`;
    throw new Error(`${(error as Error).message} — ${why}`, { cause: error });
  }
});

Then("the {word} action of the record {string} of {word} is missing", async ({ world }, action, value, resource) => {
  // The negative probe of #1690: an absent control must be red. A native locator
  // asserts absence; a step which counted elements and treated "zero" as a
  // passable answer would let a screen that never rendered its rows through.
  const { shape } = resourceScreen(resource);
  const text = resolveNamedValue(value);
  await expect(
    world.ui.rowAction(shape, text, action as "show" | "edit" | "select"),
    `the ${resource} record "${text}" unexpectedly offers "${action}"`,
  ).toHaveCount(0);
});

Then("the language control of the app bar reads {word}", async ({ world }, name) => {
  // The label of the app-bar language control *is* the rendered catalog entry of
  // the active locale, so this asserts the language change in the visible UI
  // rather than in a storage key (#1690 review, finding 3).
  await expect(
    world.ui.languageButton(name),
    `the app bar has no language control reading "${name}"`,
  ).toBeVisible();
});

Then("the page title contains {string}", async ({ world }, expected) => {
  expect(await world.ui.pageTitle()).toContain(expected);
});

Then("every API call of the scenario is answered below 400", async ({ world }) => {
  world.expectNoRejectedApiCalls();
});

Then("no error alert appears", async ({ world }) => {
  await world.ui.expectsNoAlertMatching(/forbidden|not found|error|server communication/i);
});

Then("the error alert names {string}", async ({ world }, text) => {
  await world.ui.seesAlert(resolveNamedValue(text));
});

Then("a file is offered for download", async ({ world }) => {
  expect(world.lastExport ?? "", "the export step offered no download").not.toBe("");
});

Then("the write is refused", async ({ world }) => {
  // JSON:API answers a refused write with errors[].code; the UI renders the same
  // reason. Either proves the refusal — a silent 2xx would not.
  const rejected = world.responses.filter((entry) => entry.status >= 400);
  expect(rejected.map((entry) => `${entry.method} ${entry.url} -> ${entry.status}`), "no request was refused").not.toHaveLength(0);
});

Then("the {word} background process reaches {word}", async ({ world }, processType, state) => {
  await expectBackgroundProcessState(world, processType, state);
});

Then("the record still exists", async ({ world }) => {
  await expectRecordsReadBack(world, 200);
});

Then("the record is gone", async ({ world }) => {
  await expectRecordsReadBack(world, 404);
});

Then("a {word} request matching {string} is answered below 400", async ({ world }, method, pattern) => {
  const matching = world.lastResponsesFor(new RegExp(pattern)).filter((entry) => entry.method === method.toUpperCase());
  expect(matching.length, `no ${method.toUpperCase()} request matching ${pattern} was recorded`).toBeGreaterThan(0);
  for (const entry of matching) expect(entry.status, `${entry.method} ${entry.url}`).toBeLessThan(400);
});
