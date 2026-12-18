import { AxeBuilder } from "@axe-core/playwright";
import { expect, type Page, type TestInfo } from "@playwright/test";

import { ACCESSIBILITY_BASELINE, type BaselineEntry } from "./accessibilityBaseline";

// The accessibility audit of #1875: one shared helper around the single
// dependency of the harness (`@axe-core/playwright` 4.14.1, which runs
// axe-core ~4.14.1 in the page). Every axe entry point of the harness — the
// generic Gherkin step of `steps/then.ts` and the pilots of
// `specs/accessibility-pilots.spec.ts` — goes through `auditPage`, so the
// standard audited, the reporting shape and the baseline policy exist once.
//
// The audit is a *gate*, not a score: normative violations of the pinned WCAG
// 2.0/2.1/2.2 A and AA tags fail, everything axe reports besides them is
// reported separately and never fails. `best-practice` results are advice, not
// WCAG conformance, and `incomplete` nodes are "axe could not decide" —
// they are evidence for the manual review, not violations. No rule is
// suppressed blanket-wide: an exclusion needs a `reviewed_defect` in
// `accessibilityBaseline.ts`, and a new violation is red.
//
// This is a machine audit of the rendered state. It covers what axe can
// detect automatically and proves nothing about keyboard order, focus
// visibility, maps/geometry editors or the AA-and-below remainder of the
// standard — see README.md "What the audit does not cover".

/** The normative tags of the gate: WCAG 2.0 A/AA, 2.1 A/AA and 2.2 AA —
 *  verified against axe-core 4.14.1, the version `package-lock.json` pins. */
export const WCAG_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] as const;

/** Reported separately from the gate: axe's own heuristics, no WCAG SC behind them. */
export const ADVISORY_TAGS = ["best-practice"] as const;

export type AuditFinding = {
  /** `<rule id>|<css target>` — stable for a stable DOM, so a fixed violation
   *  cannot reappear under a different fingerprint unnoticed. */
  readonly fingerprint: string;
  readonly ruleId: string;
  readonly impact: string;
  readonly help: string;
  readonly helpUrl: string;
  readonly target: string;
};

export type AuditOutcome = {
  /** normative findings still open after the reviewed baseline; the gate */
  readonly violations: AuditFinding[];
  /** baseline entries that matched, with their linked defect */
  readonly covered: Array<AuditFinding & { reviewed_defect: string }>;
  readonly bestPractice: AuditFinding[];
  readonly incomplete: Array<{ ruleId: string; target: string }>;
  readonly url: string;
};

type AxeNodeLike = { target: string[] | string };
type AxeViolationLike = {
  id: string;
  impact?: string | null;
  help: string;
  helpUrl: string;
  nodes: AxeNodeLike[];
};
type AxeResultsLike = {
  violations: AxeViolationLike[];
  incomplete: AxeViolationLike[];
};

const findingsFrom = (violations: AxeViolationLike[]): AuditFinding[] =>
  violations.flatMap((violation) =>
    violation.nodes.map((node) => {
      const target = Array.isArray(node.target) ? node.target.join(" ") : node.target;
      return {
        fingerprint: `${violation.id}|${target}`,
        ruleId: violation.id,
        impact: violation.impact ?? "unknown",
        help: violation.help,
        helpUrl: violation.helpUrl,
        target,
      };
    }),
  );

/**
 * The baseline policy as one pure decision, so it is testable without a
 * browser (`specs/accessibility-gate.spec.ts`): a baseline entry excuses
 * exactly its fingerprint — or its whole rule when the entry is the bare rule
 * id, the shape reserved for verified-dynamic targets. Everything else stays
 * a violation: a second finding of a baselined rule is red, never excused by
 * proximity.
 */
export const partitionByBaseline = (
  findings: readonly AuditFinding[],
  baseline: readonly BaselineEntry[],
): { violations: AuditFinding[]; covered: Array<AuditFinding & { reviewed_defect: string }> } => {
  const violations: AuditFinding[] = [];
  const covered: Array<AuditFinding & { reviewed_defect: string }> = [];
  for (const finding of findings) {
    const entry = baseline.find((candidate) => candidate.fingerprint === finding.fingerprint || candidate.fingerprint === finding.ruleId);
    if (entry) covered.push({ ...finding, reviewed_defect: entry.reviewed_defect });
    else violations.push(finding);
  }
  return { violations, covered };
};

const slug = (url: string) =>
  (url.split("/").slice(3).join("-") || "root").replace(/[^A-Za-z0-9-]/g, "-").slice(0, 60);

const attach = async (testInfo: TestInfo, name: string, data: unknown) => {
  // Only rule id, impact, help, help URL and target — never page content,
  // never a request header. The run-wide scrub of `support/redaction.ts`
  // still covers the file as a second net.
  await testInfo.attach(name, {
    body: JSON.stringify(data, null, 2),
    contentType: "application/json",
  });
};

/**
 * Run axe against the current page and apply the gate.
 *
 * `scope` narrows the audit to one reviewed region (a `getByRole`-style
 * locator of the page); without it the audit covers the document, which is
 * what the generic Gherkin step asserts.
 */
export const auditPage = async (
  page: Page,
  testInfo: TestInfo,
  options: { scope?: Parameters<AxeBuilder["include"]>[0]; name?: string } = {},
): Promise<AuditOutcome> => {
  const builder = new AxeBuilder({ page }).withTags([...WCAG_TAGS]);
  if (options.scope) builder.include(options.scope);
  const results = (await builder.analyze()) as unknown as AxeResultsLike;

  // The same scan with only the advisory tag, reported but never gating.
  const advisory = (await new AxeBuilder({ page }).withTags([...ADVISORY_TAGS]).analyze()) as unknown as AxeResultsLike;

  const normative = findingsFrom(results.violations);
  const { violations, covered } = partitionByBaseline(normative, ACCESSIBILITY_BASELINE);
  const bestPractice = findingsFrom(advisory.violations);
  const incomplete = results.incomplete.flatMap((rule) =>
    rule.nodes.map((node) => ({
      ruleId: rule.id,
      target: Array.isArray(node.target) ? node.target.join(" ") : node.target,
    })),
  );

  const url = page.url();
  const label = options.name ?? slug(url);
  await attach(testInfo, `axe-${label}-violations.json`, {
    url,
    tags: WCAG_TAGS,
    violations,
    covered_by_baseline: covered,
  });
  await attach(testInfo, `axe-${label}-advisories.json`, {
    url,
    best_practice: bestPractice,
    incomplete,
  });

  // A baseline entry which matches nothing is a stale entry — the defect it
  // documents was fixed, or the target drifted. That is not a violation, but
  // it must not rot silently.
  const liveFingerprints = new Set(normative.map((finding) => finding.fingerprint));
  for (const entry of ACCESSIBILITY_BASELINE) {
    if (!liveFingerprints.has(entry.fingerprint) && !normative.some((f) => f.ruleId === entry.fingerprint))
      testInfo.annotations.push({ type: "stale-axe-baseline", description: entry.fingerprint });
  }
  return { violations, covered, bestPractice, incomplete, url };
};

/** The gate itself: an open normative violation fails with the actionable
 *  sanitised summary and the JSON attachment carries the full record. */
export const expectNoWcagViolations = async (
  page: Page,
  testInfo: TestInfo,
  options: { scope?: Parameters<AxeBuilder["include"]>[0]; name?: string } = {},
): Promise<AuditOutcome> => {
  const outcome = await auditPage(page, testInfo, options);
  expect(
    outcome.violations.map((finding) => `${finding.fingerprint} (${finding.impact}): ${finding.help} — ${finding.helpUrl}`),
    `axe found ${outcome.violations.length} unreviewed WCAG A/AA violation(s); best-practice and incomplete results are attached separately`,
  ).toEqual([]);
  return outcome;
};
