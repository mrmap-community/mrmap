import { DataTable } from "playwright-bdd";

import { assertFieldValues } from "../steps/then";
import { test, expect } from "../support/fixtures";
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
// own in `playwright.config.ts`.

/** The step's only adapter call: the text the screen is expected to render. */
const worldObserving = (seen: string[]) =>
  ({ ui: { seesText: async (text: string) => void seen.push(text) } }) as unknown as E2EWorld;

const tableOf = (...rows: string[][]) => new DataTable(rows);

test("a field table pairs each label with the value the scenario names", async () => {
  const seen: string[] = [];
  await assertFieldValues(worldObserving(seen), tableOf(["field", "value"], ["Title", "WMS1"]));
  expect(seen).toEqual(["Title", "WMS1"]);
});

test("a field table resolves the named values of the acceptance seed", async () => {
  const seen: string[] = [];
  await assertFieldValues(worldObserving(seen), tableOf(["field", "value"], ["Title", "{seed.wms.title}"]));
  expect(seen[1]).not.toContain("{seed.");
});

test("a renamed column is reported by the step, naming the columns it needs", async () => {
  const seen: string[] = [];
  await expect(assertFieldValues(worldObserving(seen), tableOf(["name", "value"], ["Title", "WMS1"]))).rejects.toThrow(
    "a field table needs the columns 'field | value', got 'name | value'",
  );
  expect(seen).toEqual([]);
});

test("a table without its header row is reported before anything is asserted", async () => {
  const seen: string[] = [];
  await expect(assertFieldValues(worldObserving(seen), tableOf(["Title", "WMS1"]))).rejects.toThrow(
    "needs the header row 'field | value'",
  );
  expect(seen).toEqual([]);
});

test("a row whose value cell is empty is reported as the row it is", async () => {
  const seen: string[] = [];
  await expect(assertFieldValues(worldObserving(seen), tableOf(["field", "value"], ["Title", ""]))).rejects.toThrow(
    'the field table row for "Title" has no value',
  );
  expect(seen).toEqual([]);
});

test("an unknown named value is reported by the step, listing the known ones", async () => {
  const seen: string[] = [];
  await expect(
    assertFieldValues(worldObserving(seen), tableOf(["field", "value"], ["Title", "{seed.nope}"])),
  ).rejects.toThrow(/^unknown named value "\{seed\.nope\}" — known: \{seed\./);
  expect(seen).toEqual([]);
});
