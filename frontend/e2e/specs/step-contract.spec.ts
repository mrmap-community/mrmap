import { DataTable } from "playwright-bdd";

import { assertFieldValues } from "../steps/then";
import { test, expect } from "../support/fixtures";
import { WMS_TITLE } from "../helpers/fixtures";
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
