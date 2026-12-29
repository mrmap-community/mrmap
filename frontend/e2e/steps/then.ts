import { expect } from "@playwright/test";
import { createBdd, defineParameterType, type DataTable } from "playwright-bdd";

import { test } from "../support/fixtures";
import { expectNoWcagViolations } from "../support/accessibility";
import { fieldTableRows } from "../support/dataTable";
import { SCREENS, collectionOf, resourceScreen, writableScreen } from "../support/paths";
import type { E2EWorld } from "../support/world";
import { resolveNamedValue } from "../support/namedValues";
import {
  OPERATION_STATES,
  PROCESS_TYPES,
  expectBackgroundProcessState,
  expectJobRecordCompleted,
  isOperationState,
  isProcessType,
  reserveWaitTimeout,
} from "../support/waiters";

// The Then category of the step grammar (#1688). A Then either observes the UI
// (through the adapter, never through a selector) or asserts an API invariant
// (through the response log of the world, never through a re-request). The
// asynchronous shape carries its interval and deadline in code.

const { Then } = createBdd(test);

const expectRecordsReadBack = async (world: E2EWorld, status: number) => {
  // Read back each record the scenario created through its own resource's
  // API collection (#1692): the browser action is verified outside the
  // browser, so a notification which painted over a failed write cannot make
  // the assertion pass. The collection route is the mapping's fact, never a
  // step's memory.
  const entries = world.created;
  expect(entries.length, "the scenario created nothing to read back").toBeGreaterThan(0);
  for (const entry of entries) {
    const collection = collectionOf(entry.resource);
    for (const id of entry.ids) {
      const response = await world.request.get(`/api/registry/${collection}/${id}`, {
        headers: { Accept: "application/vnd.api+json" },
      });
      expect(response.status(), `read-back of ${entry.resource} ${id}`).toBe(status);
    }
  }
};

Then("I should see {string}", async ({ world }, value) => {
  await world.ui.seesText(resolveNamedValue(value));
});

Then("I should not see {string}", async ({ world }, value) => {
  await world.ui.doesNotSeeText(resolveNamedValue(value));
});

/**
 * The one Data Table consumer of the grammar (#1691).
 *
 * The table is validated by THIS step and nowhere else — a scenario which
 * renames a column or forgets the header gets the offending row in the failure,
 * not a vacuously green assertion (the #1688 non-vacuity rule). Nothing is
 * observed before the whole table is read and every named value of it resolved:
 * a typo in one row has to fail as a malformed table, not as a screen which
 * apparently showed the fields before it.
 *
 * Each accepted pair is then observed on the screen the scenario is on as the
 * pairing it states: one row of the show layout has to carry the label the app
 * renders for the field *and* the value the scenario names, which the two
 * independent text lookups `seesText(field)` and `seesText(value)` never
 * asserted — a screen showing Title="Beta" beside Abstract="Alpha" answered a
 * row naming Title="Alpha" (#1691 review). The row which holds the pair together
 * is a rendering fact, so the adapter locates it and states the count a pair
 * needs; the step names neither a selector nor a timeout.
 */
export const assertFieldValues = async (world: E2EWorld, table: DataTable) => {
  const pairs = fieldTableRows(table).map(
    ([field, value]) => [field, resolveNamedValue(value)] as const,
  );
  for (const [field, value] of pairs) {
    await world.ui.seesFieldValue(field, value);
  }
};

Then("the screen shows the field values:", async ({ world }, table: DataTable) => {
  await assertFieldValues(world, table);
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
  const screen = world.screenResource;
  // Exactly one row carries the name — the row predicate (the exact cell of the
  // resource's title column, loading skeleton excluded, inside the region of the
  // list) lives in the adapter alone. A duplicate is an identity the scenario
  // cannot use, and it is reported as one rather than picked through with a
  // `first()` (#1690 review, finding 1).
  await expect(
    world.ui.listRowContaining(screen, text),
    `${screen.screen} does not answer exactly one row carrying "${text}"`,
  ).toHaveCount(1, { timeout: 30_000 });
});

Then("the list of {word} offers the {string} action", async ({ world }, resource, action) => {
  // A list-level control is looked up in the content region of the screen — the
  // toolbar of a list renders outside the table, so a row-scoped lookup cannot
  // reach it — and the records of the same screen stay reachable only through
  // the row locators (#1690 review, finding 2). The name is matched exactly:
  // the German scenario names "Exportieren" and the English one "export", and
  // neither stands in for the other.
  const screen = resourceScreen(resource);
  world.expectOnScreen(screen);
  await expect(
    world.ui.listControl("button", action),
    `${screen.screen}: the ${resource} list offers no "${action}" action`,
  ).toBeVisible({ timeout: 30_000 });
});

Then("the record {string} of {word} offers the {string} action", async ({ world }, value, resource, action) => {
  // The row action, scoped to the row which carries the exact title the step
  // names. The row must answer first — exactly one of it — before its action
  // is looked for, so neither this step nor its negative counterpart can pass
  // on a screen which never rendered its rows (#1690 review, finding 1).
  const screen = resourceScreen(resource);
  const text = resolveNamedValue(value);
  world.expectOnScreen(screen);
  await expect(
    world.ui.listRowContaining(screen, text),
    `${screen.screen}: the ${resource} list answers no single row named "${text}"`,
  ).toHaveCount(1, { timeout: 30_000 });
  await expect(
    world.ui.rowAction(screen, text, action),
    `${screen.screen}: the ${resource} record "${text}" has no "${action}" action`,
  ).toBeVisible({ timeout: 30_000 });
});

Then("the record {string} of {word} is selected", async ({ world }, value, resource) => {
  // The explorer's own selection: the row the scenario named is the result the
  // coverage map follows. The rendered fact is the state class the application
  // puts on the row's ListItemButton — the adapter's documented exception.
  const screen = resourceScreen(resource);
  const text = resolveNamedValue(value);
  world.expectOnScreen(screen);
  await expect(
    world.ui.listRowContaining(screen, text),
    `${screen.screen}: the ${resource} list answers no single row named "${text}"`,
  ).toHaveCount(1, { timeout: 30_000 });
  await expect(
    world.ui.explorerRowSelected(text),
    `${screen.screen}: the ${resource} record "${text}" is not the selected result`,
  ).toBeVisible({ timeout: 30_000 });
});

Then("the {string} dialog of the record {string} of {word} is open", async ({ world }, action, value, resource) => {
  // The dialog is identified by its own accessible title — "<action> <record>"
  // as the application renders it — never by being "a dialog": the sole open
  // dialog of another record, or a second dialog above the intended one, is
  // reported rather than accepted (#1690 review, finding 2). The route still
  // has to be the resource's, so a dialog of another screen cannot answer.
  const screen = resourceScreen(resource);
  const text = resolveNamedValue(value);
  world.expectOnScreen(screen, "under");
  await expect(
    world.ui.dialogFor(action, text),
    `${screen.screen}: the ${resource} ${action} dialog of the record "${text}" never opened`,
  ).toBeVisible({ timeout: 30_000 });
});

Then("the {string} dialog of {word} is open", async ({ world }, action, resource) => {
  // The shape without a record: the create dialog of `ListWithDialogs` titles
  // itself "<action> <resource label>", so the resource names the identity.
  const screen = resourceScreen(resource);
  world.expectOnScreen(screen, "under");
  await expect(
    world.ui.dialogFor(action, SCREENS[screen.screen].slice(1)),
    `${screen.screen}: the ${resource} ${action} dialog never opened`,
  ).toBeVisible({ timeout: 30_000 });
});

Then("the {string} dialog of the record I created of {word} is open", async ({ world }, action, resource) => {
  // The dialog of the anonymous record the scenario created (#1692): its
  // generated unique name is read from the world, never typed in the feature
  // file, and the identity is the same one the create step remembered.
  const screen = writableScreen(resource);
  const record = world.lastCreated(resource);
  world.expectOnScreen(screen, "under");
  await expect(
    world.ui.dialogFor(action, record.name),
    `${screen.screen}: the ${resource} ${action} dialog of the record the scenario created never opened`,
  ).toBeVisible({ timeout: 30_000 });
});

Then("the {string} action of the record {string} of {word} is missing", async ({ world }, action, value, resource) => {
  // The negative probe of #1690: an absent control must be red. The row of the
  // named record has to answer first — an absence assertion below a row which
  // is not there would pass vacuously, which is exactly the accident this tier
  // exists to exclude (#1690 review, finding 1).
  const screen = resourceScreen(resource);
  const text = resolveNamedValue(value);
  world.expectOnScreen(screen);
  await expect(
    world.ui.listRowContaining(screen, text),
    `${screen.screen}: the ${resource} list answers no single row named "${text}"`,
  ).toHaveCount(1, { timeout: 30_000 });
  await expect(
    world.ui.rowAction(screen, text, action),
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

// The observable states a scenario may name, as a cucumber parameter type built
// from the same vocabulary the waiter reads (`notify/enums.py`). Longest first so
// `running_indeterminate` is not swallowed by `running` — `{word}` cannot serve
// here, it matches neither of the underscored states. The whole vocabulary is
// accepted so a mistake reaches the waiter's message about what it can honestly
// observe rather than an undefined-step error; `WAITABLE_STATES` is what the
// wait itself is restricted to (#1693 review, P3).
defineParameterType({
  name: "state",
  regexp: new RegExp(`(?:${[...OPERATION_STATES].sort((a, b) => b.length - a.length).join("|")})`),
});

Then("the {word} background process reaches {state}", async ({ world, $testInfo }, processType, state) => {
  // The generic async Then of #1693: it delegates the waiting to the single
  // bounded waiter of the support layer — native `expect.poll` against the
  // observable API, fail-fast on a foreign terminal state, bounded tolerance
  // of progress. Nothing here sleeps, retries unboundedly or re-derives the
  // state: the derivation belongs to `OperationStateEnum.derive` on the server.
  if (!isProcessType(processType))
    throw new Error(`unknown process type "${processType}" — known: ${PROCESS_TYPES.join(", ")}`);
  if (!isOperationState(state))
    // unreachable through the {state} parameter type — the loud message is for
    // a vocabulary drift between this file and the waiter.
    throw new Error(`"${state}" is not an observable state — known: ${OPERATION_STATES.join(", ")}`);
  // Reserve the wait's harness deadline before waiting, for *any* named wait
  // (#1693 review, P3): a bounded wait can legitimately consume more than
  // Playwright's default test timeout — a "reaches queued" whose rows never
  // appear would otherwise die with the generic harness timeout instead of the
  // waiter's diagnosis, exactly like a terminal one. Additive, and the budget
  // is owned by `support/waiters.ts`: no hard-coded millisecond budget here.
  reserveWaitTimeout($testInfo);
  const queued = world.queuedJob(processType);
  await expectBackgroundProcessState(world, processType, queued.relatedId, state, {
    knownJobIds: queued.knownJobIds,
  });
  if (state === "completed")
    // Independent verification of the business outcome: the job record itself —
    // a different row than the process — has to answer its completion stamp.
    await expectJobRecordCompleted(world, processType, queued.relatedId);
});

Then("a {word} request matching {string} is answered with {int}", async ({ world }, method, pattern, status) => {
  // The observable HTTP result of the scenario's own calls (#1693): read from
  // the response log, like every other API Then — the step never re-issues the
  // request it asserts on.
  const matching = world.lastResponsesFor(new RegExp(pattern)).filter((entry) => entry.method === method.toUpperCase());
  expect(matching.length, `no ${method.toUpperCase()} request matching ${pattern} was recorded`).toBeGreaterThan(0);
  for (const entry of matching) expect(entry.status, `${entry.method} ${entry.url}`).toBe(status);
});

Then("the record still exists", async ({ world }) => {
  await expectRecordsReadBack(world, 200);
});

Then("the record is gone", async ({ world }) => {
  await expectRecordsReadBack(world, 404);
});

Then("a {word} request matching {string} is answered below 400", async ({ world }, method, pattern) => {
  const matching = world.lastResponsesFor(new RegExp(resolveNamedValue(pattern))).filter((entry) => entry.method === method.toUpperCase());
  expect(matching.length, `no ${method.toUpperCase()} request matching ${pattern} was recorded`).toBeGreaterThan(0);
  for (const entry of matching) expect(entry.status, `${entry.method} ${entry.url}`).toBeLessThan(400);
});

Then("the login form is shown", async ({ world }) => {
  // The state the axe audit of the anonymous screen is about: react-admin
  // renders the login page shell before its form mounts, and an audit of that
  // shell sees nothing to fail (#1875 review, P1). The identity of the form is
  // its password input — the field labels are translated, so the adapter names
  // the element they belong to.
  await expect(
    world.ui.loginForm(),
    "the login screen shows no credential form",
  ).toBeVisible({ timeout: 30_000 });
});

Then("the current page has no automatically detectable WCAG A or AA violations", async ({ world }) => {
  // The one accessibility assertion of the grammar (#1875): resource-neutral,
  // so any feature may audit the state it just reached. The standard audited,
  // the reporting and the baseline policy are decisions of
  // `support/accessibility.ts`, not of this step — best-practice and
  // incomplete results are attached but never gate, and the step says nothing
  // about what axe cannot detect (README "What the audit does not cover").
  await expectNoWcagViolations(world.page, test.info());
});

// The observations which close a generic record action of #1692. Each browser
// mutation of `when.ts` is answered by two independent facts: the notification
// the page shows *and* the state the API reports afterwards — a toast which
// painted over a failed write is exactly the accident this pair excludes.

Then("the notification confirms the record was {word}", async ({ world }, word) => {
  // The success notification proper, word-matched against the created /
  // deleted messages of the pinned react-admin language pack ("created" and
  // "deleted" are the vocabulary `ui.ts` validates). Asserted *beside* the
  // independent read-back, never instead of it.
  await expect(
    world.ui.successNotification(word),
    `no notification confirmed that the record was ${word}`,
  ).toBeVisible({ timeout: 30_000 });
});

Then("the create form of {word} marks the field {string} invalid", async ({ world }, resource, field) => {
  // The functional negative of the create path (#1692): not a screenshot of a
  // red squiggle but the attribute the form itself sets — react-hook-form
  // marks a field which failed its validation `aria-invalid`. The assertion
  // runs *before* any look at the response log: the mark is the cause of the
  // silence that follows, and only after it can "no write request was sent"
  // tell a refused submit apart from a button nobody clicked.
  const screen = writableScreen(resource, "create");
  await expect(
    world.ui.invalidDialogField("create", SCREENS[screen.screen].slice(1), field),
    `the create form of ${resource} does not mark the field "${field}" invalid`,
  ).toBeVisible({ timeout: 10_000 });
});

Then("no write request was sent", async ({ world }) => {
  // The other half of the negative: the response log the world keeps of every
  // /api/ call answers for the whole scenario window since the last reset —
  // a form refused client-side leaves it empty of state-changing methods.
  const writes = world.responses.filter((entry) => ["POST", "PUT", "PATCH", "DELETE"].includes(entry.method));
  expect(
    writes.map((entry) => `${entry.method} ${entry.url} -> ${entry.status}`),
    "the page sent a state-changing request",
  ).toEqual([]);
});

Then("the list of {word} holds no record I created", async ({ world }, resource) => {
  const screen = writableScreen(resource);
  const record = world.lastCreated(resource);
  world.expectOnScreen(screen);
  // The absence must not be vacuous (#1690 review, finding 1): the list has
  // to answer rows at all — the records of the seed — before a row missing
  // from it means anything. Then, and only then, the deleted record's row.
  await expect(
    world.ui.listRows(screen.shape).first(),
    `${screen.screen}: the ${resource} list answers no rows at all`,
  ).toBeVisible({ timeout: 30_000 });
  await expect(
    world.ui.listRowContaining(screen, record.name),
    `${screen.screen}: the ${resource} list still holds the record "${record.name}"`,
  ).toHaveCount(0);
});

// The observations of the map and boot gates migrated from the plain spec
// suite (#1695). The map facts are the adapter's Leaflet observations, the
// GeoJSON watch is the world's, and the ordering compares the rows the sort
// step of the contract suite has already proven ordered.

Then("the document is answered at the edge with {int}", async ({ world }, status) => {
  expect(world.lastNavigationStatus, "the navigation never answered at the edge").toBe(status);
});

Then("the map is rendered", async ({ world }) => {
  await world.ui.seesMap();
});

Then("the map reports the datasets on the page", async ({ world }) => {
  await world.ui.seesCoverageLegend();
});

Then("no invalid GeoJSON was reported", async ({ world }) => {
  world.expectNoGeoJsonErrors();
});

Then("the list orders {string} before {string}", async ({ world }, first, second) => {
  // The order of the record cards as the business reader states it: the
  // rendered page names the first title before the second. The sort is a
  // refetch, so the comparison runs under the waiter — the deadline of the
  // spec's own poll, moved into code (#1687 invariant 2).
  const before = resolveNamedValue(first);
  const after = resolveNamedValue(second);
  // The waiter stays in code (polling with a deadline, no fixed sleep), built
  // on Playwright's native poll: the merged waiters module (#1693) no longer
  // exports the generic pollUntil of the UI steps.
  await expect
    .poll(
      async () => {
        const text = await world.ui.bodyText();
        const firstIndex = text.indexOf(before);
        const secondIndex = text.indexOf(after);
        return firstIndex >= 0 && secondIndex >= 0 && firstIndex < secondIndex;
      },
      {
        timeout: 10_000,
        intervals: [500],
        message: `the page does not order "${before}" before "${after}"`,
      },
    )
    .toBe(true);
});
