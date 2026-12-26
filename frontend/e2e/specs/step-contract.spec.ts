import { DataTable } from "playwright-bdd";

import { assertFieldValues } from "../steps/then";
import { createRecord, deleteCreatedRecord } from "../steps/when";
import { test, expect } from "../support/fixtures";
import { WMS_TITLE } from "../helpers/fixtures";
import { RESOURCE_SCREEN, collectionOf } from "../support/paths";
import type { E2EWorld } from "../support/world";

// The step-library contract of #1691, isolated from the application.
//
// The scenarios of `features/resource-screens.feature` prove the happy path of
// the one Data Table consumer; what they cannot prove is its *failure*
// behaviour, because a healthy feature file never misuses the table. The rule
// #1691 closes is that a malformed table is reported by the consuming step with
// the offending row — not by a locator which silently asserts nothing. The
// calls below therefore drive the step body itself against tables a scenario
// could actually be written with.
//
// The step talks to exactly one adapter method, so the world is reduced to it:
// no page, no browser, no stack — the same reason this spec is a project of its
// own in `playwright.config.ts`. What the mock answers with is a record of
// which value sits under which field, never a DOM: the DOM-level rule of the
// pair is `specs/selector-contract.spec.ts`, and a mock here which replicated
// the show layout would test the mock instead of the adapter.

/** What the screen the step is on shows: the value of each field it renders. */
type ShownFields = Record<string, string>;

/**
 * The step's only adapter call, recorded as the pair it names, and the text
 * lookups it must never make: `seesText(field)` beside `seesText(value)` is
 * satisfied by a screen showing both strings under the wrong labels, so a step
 * which read the association that way would be green on the record of the #1691
 * review. A pair the shown record does not carry raises; the wording of the
 * adapter's own failure is the contract of `selector-contract.spec.ts`, so this
 * mock reproduces that a pair which is absent is *red*, not how it reads.
 */
const worldShowing = (shown: ShownFields, seen: [field: string, value: string][], texts: string[]) =>
  ({
    ui: {
      seesText: async (text: string) => void texts.push(text),
      seesFieldValue: async (field: string, value: string) => {
        seen.push([field, value]);
        if (shown[field] !== value) throw new Error(`no row pairs "${field}" with "${value}"`);
      },
    },
  }) as unknown as E2EWorld;

const tableOf = (...rows: string[][]) => new DataTable(rows);

/** The record of the #1691 review: both strings are on the screen, under the
 *  other field each time. */
const SWAPPED: ShownFields = { Title: "Beta", Abstract: "Alpha" };

test("a field table pairs each label with the value the scenario names", async () => {
  const seen: [string, string][] = [];
  const texts: string[] = [];
  await assertFieldValues(
    worldShowing({ Title: "WMS1" }, seen, texts),
    tableOf(["field", "value"], ["Title", "WMS1"]),
  );
  expect(seen).toEqual([["Title", "WMS1"]]);
  expect(texts, "a field is not read by looking for its two strings anywhere").toEqual([]);
});

test("the value of another field does not answer the row", async () => {
  // Title="Beta" beside Abstract="Alpha" is the record; the table asks for the
  // value the other field carries. Two independent text lookups were satisfied
  // by exactly this screen — the pairing is what the step has to decide.
  const seen: [string, string][] = [];
  const texts: string[] = [];
  await expect(
    assertFieldValues(worldShowing(SWAPPED, seen, texts), tableOf(["field", "value"], ["Title", "Alpha"])),
  ).rejects.toThrow('no row pairs "Title" with "Alpha"');
  expect(seen).toEqual([["Title", "Alpha"]]);
  expect(texts, "a field is not read by looking for its two strings anywhere").toEqual([]);
});

test("the pairing the record actually shows is answered", async () => {
  const seen: [string, string][] = [];
  const texts: string[] = [];
  await assertFieldValues(
    worldShowing(SWAPPED, seen, texts),
    tableOf(["field", "value"], ["Title", "Beta"], ["Abstract", "Alpha"]),
  );
  expect(seen).toEqual([
    ["Title", "Beta"],
    ["Abstract", "Alpha"],
  ]);
  expect(texts, "a field is not read by looking for its two strings anywhere").toEqual([]);
});

test("a field table resolves the named values of the acceptance seed", async () => {
  // The scenario names `{seed.wms.title}`; the adapter has to be asked for the
  // string the stack actually seeded, which is the same constant the plain spec
  // suite reads (`helpers/fixtures.ts`).
  const seen: [string, string][] = [];
  const texts: string[] = [];
  await assertFieldValues(
    worldShowing({ Title: WMS_TITLE }, seen, texts),
    tableOf(["field", "value"], ["Title", "{seed.wms.title}"]),
  );
  expect(seen).toEqual([["Title", WMS_TITLE]]);
  expect(texts).toEqual([]);
});

test("a renamed column is reported by the step, naming the columns it needs", async () => {
  const seen: [string, string][] = [];
  const texts: string[] = [];
  await expect(
    assertFieldValues(worldShowing({}, seen, texts), tableOf(["name", "value"], ["Title", "WMS1"])),
  ).rejects.toThrow("a field table needs the columns 'field | value', got 'name | value'");
  expect(seen).toEqual([]);
  expect(texts).toEqual([]);
});

test("a column named twice is reported, not read by its first cell", async () => {
  // An `indexOf` lookup silently ignores the second `field` column and the value
  // in it; the table the scenario wrote is then not the table the step asserted.
  const seen: [string, string][] = [];
  const texts: string[] = [];
  await expect(
    assertFieldValues(
      worldShowing({ Title: "WMS1" }, seen, texts),
      tableOf(["field", "field", "value"], ["Title", "Abstract", "WMS1"]),
    ),
  ).rejects.toThrow("a field table needs the columns 'field | value', got 'field | field | value'");
  expect(seen).toEqual([]);
  expect(texts).toEqual([]);
});

test("a third column beside the two is reported, not ignored", async () => {
  const seen: [string, string][] = [];
  const texts: string[] = [];
  await expect(
    assertFieldValues(
      worldShowing({ Title: "WMS1" }, seen, texts),
      tableOf(["field", "value", "note"], ["Title", "WMS1", "the seeded one"]),
    ),
  ).rejects.toThrow("a field table needs the columns 'field | value', got 'field | value | note'");
  expect(seen).toEqual([]);
  expect(texts).toEqual([]);
});

test("a table without its header row is reported before anything is asserted", async () => {
  const seen: [string, string][] = [];
  const texts: string[] = [];
  await expect(
    assertFieldValues(worldShowing({}, seen, texts), tableOf(["Title", "WMS1"])),
  ).rejects.toThrow("needs the header row 'field | value'");
  expect(seen).toEqual([]);
  expect(texts).toEqual([]);
});

test("a row whose value cell is empty is reported as the row it is", async () => {
  const seen: [string, string][] = [];
  const texts: string[] = [];
  await expect(
    assertFieldValues(worldShowing({}, seen, texts), tableOf(["field", "value"], ["Title", ""])),
  ).rejects.toThrow('the field table row for "Title" has no value');
  expect(seen).toEqual([]);
  expect(texts).toEqual([]);
});

test("an unknown named value is reported by the step, listing the known ones", async () => {
  const seen: [string, string][] = [];
  const texts: string[] = [];
  await expect(
    assertFieldValues(worldShowing({}, seen, texts), tableOf(["field", "value"], ["Title", "{seed.nope}"])),
  ).rejects.toThrow(/^unknown named value "\{seed\.nope\}" — known: \{seed\./);
  expect(seen).toEqual([]);
  expect(texts).toEqual([]);
});

// The record steps of #1692, to the same standard as the field table above:
// what a scenario cannot produce is the *misuse* — a resource the mapping
// grants no operation, a table the step cannot read, a wait which resolves on
// a redirect instead of the answer, a `{{uniqueName}}` resolved twice into two
// different names. Those are decided before any control is looked for, so the
// mock below is a recorder of order, not a DOM: the step body drives against
// it and the assertions read what happened, in what order.

type FakeResponse = {
  request: () => { method: () => string };
  url: () => string;
  status: () => number;
  text: () => Promise<string>;
  json: () => Promise<unknown>;
};

const fakeResponse = (method: string, path: string, status: number, body: unknown = {}): FakeResponse => ({
  request: () => ({ method: () => method }),
  url: () => `https://mrmap.example${path}`,
  status: () => status,
  text: async () => JSON.stringify(body),
  json: async () => body,
});

/** The world of the record steps reduced to what they call, recording the
 *  *order* of their decisions — the order is the contract: gate and table
 *  before navigation, the write waited for before the click which fires it. */
const worldForRecordSteps = (
  write: { method: string; status: number; body?: unknown } = { method: "POST", status: 201, body: { data: { id: "42" } } },
) => {
  const events: string[] = [];
  const waits: { predicate: (response: FakeResponse) => boolean }[] = [];
  const remembered: { resource: string; id: string; name: string }[] = [];
  const world = {
    page: {
      waitForResponse: (predicate: (response: FakeResponse) => boolean) => {
        waits.push({ predicate });
        events.push("wait");
        return Promise.resolve(fakeResponse(write.method, "/api/registry/keywords", write.status, write.body));
      },
    },
    ui: {
      goto: async (path: string) => void events.push(`goto ${path}`),
      awaitDialog: async (action: string, identity: string) => void events.push(`dialog ${action} "${identity}"`),
      dialogField: (_action: string, _identity: string, label: string) => ({
        fill: async (value: string) => void events.push(`fill ${label}="${value}"`),
      }),
      dialogButton: (_action: string, _identity: string, name: string) => ({
        click: async () => void events.push(`click ${name}`),
      }),
    },
    remember: (resource: string, id: string, name: string) => {
      remembered.push({ resource, id, name });
      events.push("remember");
    },
    lastCreated: () => ({ resource: "keyword", id: "42", name: "e2e-run-1-abcde" }),
    expectOnScreen: (_screen: unknown, mode = "list") => void events.push(`on screen (${mode})`),
  } as unknown as E2EWorld;
  return { events, waits, remembered, world };
};

const CREATION = tableOf(["field", "value"], ["Keyword", "{{uniqueName}}"]);

test("the create step fills the create dialog and remembers the record the API returned", async () => {
  const { events, remembered, world } = worldForRecordSteps();
  await createRecord(world, "keyword", CREATION);
  expect(events).toEqual([
    "goto /Keyword/create",
    'dialog create "Keyword"',
    expect.stringMatching(/^fill Keyword="e2e-/),
    "wait",
    "click save",
    "remember",
  ]);
  // The `{{uniqueName}}` of the table is resolved once: the name remembered
  // for the later steps is the exact string the dialog was filled with —
  // resolved twice, the scenario would open and delete a row it never created.
  const filled = (events[2] as string).replace(/^fill Keyword="|"$/g, "");
  expect(remembered).toEqual([{ resource: "keyword", id: "42", name: filled }]);
});

test("the wait for the POST resolves on the collection's final answer only", async () => {
  const { waits, world } = worldForRecordSteps();
  await createRecord(world, "keyword", CREATION);
  const answers = (method: string, path: string, status: number) =>
    waits[0].predicate(fakeResponse(method, path, status));
  expect(answers("POST", "/api/registry/keywords", 201)).toBe(true);
  expect(answers("POST", "/api/registry/keywords/", 201), "the trailing slash is the same route").toBe(true);
  expect(answers("POST", "/api/registry/keywords", 400), "a refusal is an answer").toBe(true);
  expect(answers("POST", "/api/registry/keywords", 302), "a redirect is not the final answer").toBe(false);
  expect(answers("GET", "/api/registry/keywords", 200), "the list read is not the write").toBe(false);
  expect(answers("POST", "/api/registry/keywords/42", 201), "a record route is not the collection").toBe(false);
  expect(answers("POST", "/api/registry/languages", 201), "another collection is not this one").toBe(false);
});

test("a refused or contentless write fails the step with the response, not a locator timeout", async () => {
  const refused = worldForRecordSteps({ method: "POST", status: 422, body: { errors: [{ detail: "required" }] } });
  await expect(createRecord(refused.world, "keyword", CREATION)).rejects.toThrow(/answered 422/);
  const contentless = worldForRecordSteps({ method: "POST", status: 201, body: {} });
  await expect(createRecord(contentless.world, "keyword", CREATION)).rejects.toThrow(/carried no JSON:API id/);
});

test("a resource the mapping grants no operation to is refused before the screen moves", async () => {
  const { events, waits, world } = worldForRecordSteps();
  await expect(createRecord(world, "wms", CREATION)).rejects.toThrow(/wms is read-only/);
  await expect(deleteCreatedRecord(world, "wms")).rejects.toThrow(/wms is read-only/);
  await expect(createRecord(world, "nope", CREATION)).rejects.toThrow(/unknown resource "nope"/);
  expect(events, "the refusal is the mapping's, not a control which waited thirty seconds").toEqual([]);
  expect(waits).toEqual([]);
  expect(() => collectionOf("wms")).toThrow(/read-only/);
  expect(collectionOf("keyword")).toBe("keywords");
});

test("a resource which offers create but no delete is refused by name", async () => {
  // The two gates are separate decisions: create alone must not read as CRUD.
  // The probe is the mapping's own shape — the contract tests the gates, not
  // a fixture copy of them — and leaves the table as it found it.
  RESOURCE_SCREEN.contractprobe = {
    screen: "keyword_list",
    shape: "datagrid",
    opens: "edit",
    titleSource: "stringRepresentation",
    operations: { collection: "keywords", create: true },
  };
  try {
    const { events, world } = worldForRecordSteps();
    await expect(deleteCreatedRecord(world, "contractprobe")).rejects.toThrow(/offers no delete/);
    expect(events).toEqual([]);
    await createRecord(world, "contractprobe", CREATION);
    expect(events).toContain("click save");
  } finally {
    delete RESOURCE_SCREEN.contractprobe;
  }
});

test("a malformed table is reported by the step before the screen moves", async () => {
  const { events, world } = worldForRecordSteps();
  await expect(
    createRecord(world, "keyword", tableOf(["name", "value"], ["Keyword", "{{uniqueName}}"])),
  ).rejects.toThrow("a field table needs the columns 'field | value'");
  expect(events, "no half-open dialog stands where the table was refused").toEqual([]);
});

test("the delete step waits for the real DELETE before the click which queues it", async () => {
  const { events, waits, world } = worldForRecordSteps({ method: "DELETE", status: 204 });
  await deleteCreatedRecord(world, "keyword");
  expect(events).toEqual(["on screen (under)", "wait", "click delete"]);
  const answers = (method: string, path: string, status: number) =>
    waits[0].predicate(fakeResponse(method, path, status));
  expect(answers("DELETE", "/api/registry/keywords/42", 204)).toBe(true);
  expect(answers("DELETE", "/api/registry/keywords/42/", 204), "the trailing slash is the same route").toBe(true);
  expect(answers("DELETE", "/api/registry/keywords/42", 302), "a redirect is not the final answer").toBe(false);
  expect(answers("DELETE", "/api/registry/keywords", 405), "the collection is not a record").toBe(false);
  expect(answers("POST", "/api/registry/keywords/42", 201), "only the DELETE answers the delete step").toBe(false);
});

test("a refused delete fails the step, not the toast", async () => {
  const { world } = worldForRecordSteps({ method: "DELETE", status: 500 });
  await expect(deleteCreatedRecord(world, "keyword")).rejects.toThrow(/answered 500/);
});
