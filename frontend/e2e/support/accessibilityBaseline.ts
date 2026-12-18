// The reviewed baseline of #1875 — the only place a machine-detected WCAG A/AA
// violation may be excused, and every entry needs a verified defect to link to.
// There are none, on purpose: the harness starts with an empty baseline so the
// first red audit is a finding and not a to-be-filed entry, and so a *new*
// violation can never pass silently.
//
// Policy (validated by `validateBaselineEntry`, which `support/accessibility.ts`
// runs over the entries it is given and which runs over this table at load):
// - `fingerprint` is `<axe rule id>|<css target>` as axe reports it, so an entry
//   excuses one finding of one reviewed state and never its rule.
// - The bare rule id is the one exception and needs `dynamic_target` on the
//   entry: it excuses the rule across targets, which is only reviewable where
//   the linked defect states that the target is generated at runtime.
// - `reviewed_defect` is an absolute URL of this project's issue tracker. An
//   excuse a reviewer cannot open is not an excuse.
// - An entry matching nothing is reported as a `stale-axe-baseline` annotation
//   and must be removed once its defect is fixed.
//
// Example of the shape (never activate without a real, verified defect):
//   {
//     fingerprint: "color-contrast|main > div.RaDatagrid-root",
//     reviewed_defect: "https://github.com/mrmap-community/mrmap/issues/0000",
//   }

/** The tracker a reviewed defect is recorded on — the project's own. */
export const ISSUE_TRACKER = "https://github.com/mrmap-community/mrmap";

const REVIEWED_DEFECT = new RegExp(`^${ISSUE_TRACKER.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}/(issues|pull)/\\d+$`);

export type BaselineEntry = {
  /** `<rule id>|<target>` of the axe report; the bare rule id only together
   *  with `dynamic_target`. */
  readonly fingerprint: string;
  /** Declared on a bare rule id whose target the linked defect verifies as
   *  generated at runtime — the single case a rule may be excused across
   *  targets. An entry which names a target may not declare it. */
  readonly dynamic_target?: true;
  /** Absolute URL of the issue or PR which records the accepted defect. */
  readonly reviewed_defect: string;
};

/**
 * The one decision about what a well-formed excuse looks like, so a malformed
 * entry cannot quietly widen it: a fingerprint without a target and without the
 * marker would excuse its whole rule, and a `reviewed_defect` which is not an
 * issue of this project documents nothing anyone can review.
 */
export const validateBaselineEntry = (entry: BaselineEntry): BaselineEntry => {
  if (!entry || typeof entry !== "object")
    throw new Error("invalid axe baseline entry: expected an object with a fingerprint and a reviewed_defect");
  const problems: string[] = [];
  const fingerprint = typeof entry.fingerprint === "string" ? entry.fingerprint : "";
  const separator = fingerprint.indexOf("|");
  const ruleId = separator < 0 ? fingerprint : fingerprint.slice(0, separator);
  const target = separator < 0 ? undefined : fingerprint.slice(separator + 1);

  if (!ruleId) problems.push(`fingerprint ${JSON.stringify(entry.fingerprint)} names no axe rule`);
  if (target === "") problems.push(`fingerprint "${fingerprint}" names an empty target`);
  if (target === undefined && entry.dynamic_target !== true)
    problems.push(
      `fingerprint "${fingerprint}" is the bare rule id, which excuses the rule for every target and needs "dynamic_target: true" — the case the linked defect has to verify`,
    );
  if (target !== undefined && entry.dynamic_target === true)
    problems.push(`fingerprint "${fingerprint}" names a target and cannot declare dynamic_target`);
  if (typeof entry.reviewed_defect !== "string" || !REVIEWED_DEFECT.test(entry.reviewed_defect))
    problems.push(
      `reviewed_defect ${JSON.stringify(entry.reviewed_defect)} is not an absolute issue URL of ${ISSUE_TRACKER}`,
    );

  if (problems.length > 0)
    throw new Error(`invalid axe baseline entry: ${problems.join("; ")}`);
  return entry;
};

/** The entries a reviewer has signed off. Extend only with a real defect. */
const BASELINE: readonly BaselineEntry[] = [];

/** The table as the audit reads it: a malformed entry fails here, at load,
 *  before it can excuse anything. */
export const ACCESSIBILITY_BASELINE: readonly BaselineEntry[] = Object.freeze(
  BASELINE.map(validateBaselineEntry),
);
