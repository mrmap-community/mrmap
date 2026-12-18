import { expect, test } from "../support/fixtures";
import {
  expectNoWcagViolations,
  partitionByBaseline,
  type AuditFinding,
} from "../support/accessibility";
import type { BaselineEntry } from "../support/accessibilityBaseline";

// The audit gate proves itself, isolated from the application — the same
// method as the selector contract of #1690: the acceptance criteria of #1875
// ask for a repeatable pass on a known-good state and an intentional fail on a
// known-bad one. A DOM the harness controls is the only place the known-bad
// state exists, and the healthy-SPA scenarios of
// `features/accessibility.feature` are what prove the real screens.
//
// This file runs in the `contract` project: no stack, no login state, no
// seeded database — the gate's behaviour must not depend on any of them.

const fixtureDocument = (body: string) =>
  `<!doctype html><html lang="en"><head><title>Accessibility fixture</title></head><body><main>${body}</main></body></html>`;

/** A form a reviewer would sign off: every control labelled, focusable, in a
 *  labelled region, sufficient contrast (the UA default black on white). */
const knownGoodForm = fixtureDocument(`
  <form aria-labelledby="heading">
    <h1 id="heading">Register a term</h1>
    <label for="name">Name</label>
    <input id="name" name="name" type="text">
    <button type="submit">Save</button>
  </form>`);

/** The same form with the label removed — the canonical WCAG failure
 *  (`label`, A-level: 4.1.2 Name, Role, Value). Nothing about it is subtle:
 *  if the audit let this through, the audit would be worth nothing. */
const knownBadForm = fixtureDocument(`
  <form aria-labelledby="heading">
    <h1 id="heading">Register a term</h1>
    <input id="name" name="name" type="text">
    <button type="submit">Save</button>
  </form>`);

const finding = (ruleId: string, target: string): AuditFinding => ({
  fingerprint: `${ruleId}|${target}`,
  ruleId,
  impact: "serious",
  help: `${ruleId} help`,
  helpUrl: `https://dequeuniversity.com/rules/axe/4.14.1/${ruleId}`,
  target,
});

test("the known-good fixture passes the audit, repeatably (#1875)", async ({ world }) => {
  await world.page.setContent(knownGoodForm);
  const outcome = await expectNoWcagViolations(world.page, test.info(), { name: "fixture-known-good" });
  expect(outcome.violations).toEqual([]);
  expect(outcome.covered).toEqual([]);
});

test("the known-bad fixture cannot pass the audit (#1875)", async ({ world }) => {
  // The green tier asserts the gate is red on the known-bad state — the
  // `@intentional-failure` twin below shows the same state failing a run
  // with a nonzero exit. A gate which only ever proved passes is not a gate.
  await world.page.setContent(knownBadForm);
  const failure = await expectNoWcagViolations(world.page, test.info(), { name: "fixture-known-bad" }).then(
    () => undefined,
    (error: Error) => error,
  );
  expect(failure, "the audit let an unlabeled control through").toBeDefined();
  expect(String(failure?.message)).toContain("label|");
});

test("the baseline excuses its fingerprint and no more (#1875)", () => {
  const reviewed = finding("color-contrast", "main > div.RaDatagrid-root");
  const neighbour = finding("color-contrast", "main > div.RaList-actions");
  const other = finding("label", "main > input#name");
  const baseline: BaselineEntry[] = [
    { fingerprint: reviewed.fingerprint, reviewed_defect: "https://github.com/dmr/mrmap/issues/0000" },
  ];

  const without = partitionByBaseline([reviewed, neighbour, other], []);
  expect(without.violations.map((f) => f.fingerprint), "an empty baseline excuses nothing").toHaveLength(3);

  const with_ = partitionByBaseline([reviewed, neighbour, other], baseline);
  expect(with_.covered.map((f) => f.fingerprint)).toEqual([reviewed.fingerprint]);
  expect(with_.covered[0].reviewed_defect).toContain("/issues/");
  // the neighbouring violation of the *same rule* stays red — a baseline
  // entry excuses its fingerprint, never its rule
  expect(with_.violations.map((f) => f.fingerprint)).toEqual([neighbour.fingerprint, other.fingerprint]);
});

test("an intentional violation fails the run with a nonzero exit (#1875)", { tag: "@intentional-failure" }, async ({ world }) => {
  // Red on a healthy harness by design, excluded from every green tier by the
  // tag and run by name through `npm run a11y:demonstrate`, which must exit
  // nonzero. The throw carries the sanitised summary (fingerprint, impact,
  // help URL) and the JSON attachments of `support/accessibility.ts` ride
  // along with the failure artifacts.
  await world.page.setContent(knownBadForm);
  await expectNoWcagViolations(world.page, test.info(), { name: "fixture-known-bad" });
});
