import { expect, test } from "../support/fixtures";
import {
  expectNoWcagViolations,
  partitionByBaseline,
  type AuditFinding,
} from "../support/accessibility";
import {
  ACCESSIBILITY_BASELINE,
  ISSUE_TRACKER,
  validateBaselineEntry,
  type BaselineEntry,
} from "../support/accessibilityBaseline";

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

/** The shell of a screen whose content arrives later: the frame of the create
 *  form, with the controls expected in the slot the SPA fills once the schema
 *  answered. Whatever the harness puts there is invisible to an audit which ran
 *  before — which is exactly what `reducedMotion: reduce` cannot synchronise
 *  with, since it only stills animations. */
const formShellAwaitingContent = fixtureDocument(`
  <form aria-labelledby="heading">
    <h1 id="heading">Register a term</h1>
    <div id="slot"></div>
  </form>`);

/** The known-bad control of `knownBadForm`, injected only on a signal — the
 *  stand-in for content which renders after the route did. */
const UNLABELED_INPUT = `
  <input id="name" name="name" type="text">
  <button type="submit">Save</button>`;

const finding = (ruleId: string, target: string): AuditFinding => ({
  fingerprint: `${ruleId}|${target}`,
  ruleId,
  impact: "serious",
  help: `${ruleId} help`,
  helpUrl: `https://dequeuniversity.com/rules/axe/4.14.1/${ruleId}`,
  target,
});

const defect = (issue: number) => `${ISSUE_TRACKER}/issues/${issue}`;

/** The message of what `act` throws, or "" when it does not throw — so a
 *  rejection can be asserted on its content, which names the rule it breaks. */
const thrownMessage = (act: () => unknown) => {
  try {
    act();
    return "";
  } catch (error) {
    return String((error as Error).message);
  }
};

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

test("the audit of a state which has not rendered is green, so a Then has to observe it (#1875 review, P1)", async ({
  world,
}) => {
  // The reason `features/accessibility.feature` asserts the rows of a list, the
  // dialog of a create form or the credential form of the login *before* its
  // axe step. `reducedMotion: reduce` stills animations; it does not wait for
  // the backend, so auditing the shell of a screen which renders its content
  // later reports "no violations" for a page axe never saw. If axe ever stopped
  // seeing anything at all, this test — the pass of the same audit after
  // `reveal()` is red — is what would say so.
  await world.page.setContent(formShellAwaitingContent);
  await expect(world.page.getByRole("textbox")).toHaveCount(0);
  const before = await expectNoWcagViolations(world.page, test.info(), { name: "fixture-not-yet-rendered" });
  expect(before.violations, "the audit of an empty shell is vacuously green").toEqual([]);

  // The moment the state does render, the very same audit is red — which is
  // what makes the assertions of the feature file load-bearing rather than
  // decorative.
  await world.page.evaluate((content) => {
    const slot = document.getElementById("slot");
    if (slot) slot.innerHTML = content;
  }, UNLABELED_INPUT);
  await expect(world.page.getByRole("textbox")).toBeVisible();
  const after = await expectNoWcagViolations(world.page, test.info(), { name: "fixture-rendered" }).then(
    () => undefined,
    (error: Error) => error,
  );
  expect(String(after?.message), "the same audit once the content rendered").toContain("label|");
});

test("the baseline excuses its fingerprint and no more (#1875)", () => {
  const reviewed = finding("color-contrast", "main > div.RaDatagrid-root");
  const neighbour = finding("color-contrast", "main > div.RaList-actions");
  const other = finding("label", "main > input#name");
  const baseline: BaselineEntry[] = [{ fingerprint: reviewed.fingerprint, reviewed_defect: defect(1875) }];

  const without = partitionByBaseline([reviewed, neighbour, other], []);
  expect(without.violations.map((f) => f.fingerprint), "an empty baseline excuses nothing").toHaveLength(3);

  const with_ = partitionByBaseline([reviewed, neighbour, other], baseline);
  expect(with_.covered.map((f) => f.fingerprint)).toEqual([reviewed.fingerprint]);
  expect(with_.covered[0].reviewed_defect).toContain("/issues/");
  // the neighbouring violation of the *same rule* stays red — a baseline
  // entry excuses its fingerprint, never its rule
  expect(with_.violations.map((f) => f.fingerprint)).toEqual([neighbour.fingerprint, other.fingerprint]);
});

test("an entry excuses its rule across targets only as a verified dynamic target (#1875 review, P2)", () => {
  // The one hole a fingerprint cannot close: a generated element id makes the
  // target unquotable, so the entry has to say out loud that it excuses the
  // rule for *every* target — and that is only reviewable through the defect
  // it links. Without the marker the bare rule id excuses nothing.
  const first = finding("region", "main > div.RaDatagrid-root-7f3a");
  const second = finding("region", "main > div.RaDatagrid-root-9c1b");
  const otherRule = finding("label", "main > input#name");
  const unmarked: BaselineEntry[] = [{ fingerprint: "region", reviewed_defect: defect(1875) }];
  const marked: BaselineEntry[] = [{ fingerprint: "region", dynamic_target: true, reviewed_defect: defect(1875) }];

  expect(thrownMessage(() => partitionByBaseline([first, second, otherRule], unmarked)), "a bare rule id is no excuse").toContain(
    "dynamic_target",
  );
  const excused = partitionByBaseline([first, second, otherRule], marked);
  expect(excused.covered.map((f) => f.fingerprint)).toEqual([first.fingerprint, second.fingerprint]);
  expect(excused.violations.map((f) => f.fingerprint), "and never the rule of another finding").toEqual([
    otherRule.fingerprint,
  ]);
});

test("a malformed baseline entry never excuses anything (#1875 review, P2)", () => {
  // Each of these would widen the gate silently: no defect to review, a defect
  // nobody can open, a bare rule id without saying so, or a rule id missing.
  const rejected: Array<[string, BaselineEntry, string]> = [
    ["no defect at all", { fingerprint: "label|main > input#name" } as unknown as BaselineEntry, "reviewed_defect"],
    ["a defect which is not a URL", { fingerprint: "label|main > input#name", reviewed_defect: "not-a-url" }, "issue URL"],
    ["a defect on another tracker", { fingerprint: "label|main > input#name", reviewed_defect: "https://example.com/issues/1" }, "issue URL"],
    ["a bare rule id without the marker", { fingerprint: "label", reviewed_defect: defect(1875) }, "dynamic_target"],
    ["no rule id", { fingerprint: "|main > input#name", reviewed_defect: defect(1875) }, "names no axe rule"],
    ["an empty target", { fingerprint: "label|", reviewed_defect: defect(1875) }, "empty target"],
    [
      "a target together with the dynamic marker",
      { fingerprint: "label|main > input#name", dynamic_target: true, reviewed_defect: defect(1875) },
      "cannot declare dynamic_target",
    ],
  ];
  for (const [what, entry, problem] of rejected) {
    // The same decision at both entry points: naming the entry is enough to
    // reject it, and a run cannot get around it by going through the partition.
    expect(thrownMessage(() => validateBaselineEntry(entry)), what).toContain(problem);
    expect(thrownMessage(() => partitionByBaseline([finding("label", "main > input#name")], [entry])), what).toContain(
      problem,
    );
  }
});

test("a malformed entry fails the audit instead of excusing the fixture (#1875 review, P2)", async ({ world }) => {
  // The same validation where it matters: an entry which does not parse cannot
  // reach the partition, even as the baseline of a run.
  await world.page.setContent(knownBadForm);
  const failure = await expectNoWcagViolations(world.page, test.info(), {
    name: "fixture-malformed-baseline",
    baseline: [{ fingerprint: "label", reviewed_defect: defect(1875) }],
  }).then(
    () => undefined,
    (error: Error) => error,
  );
  expect(String(failure?.message), "the bare rule id is rejected before it excuses the known-bad fixture").toContain(
    "invalid axe baseline entry",
  );
});

test("the shipped baseline is empty and validates (#1875)", () => {
  // The harness starts with no excuse at all, so the first red audit is a
  // finding and not a to-be-filed entry. The map keeps that true for whatever
  // is added later: an entry which does not validate fails here, at load.
  expect(ACCESSIBILITY_BASELINE.map(validateBaselineEntry)).toEqual([]);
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
