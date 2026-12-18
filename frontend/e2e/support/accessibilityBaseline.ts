// The reviewed baseline of #1875 — the only place a machine-detected WCAG A/AA
// violation may be excused, and every entry needs a verified defect to link to
// (an issue or an ADR which records the acceptance). There are none, on purpose:
// the harness starts with an empty baseline so the first red audit is a finding
// and not a to-be-filed entry, and so a *new* violation can never pass silently.
//
// Policy (enforced by `support/accessibility.ts`):
// - `fingerprint` is `<axe rule id>|<css target>` as axe reports it; the bare
//   rule id is allowed only when the target is genuinely dynamic, and that is
//   what the linked defect must state.
// - No blanket rule suppression: an entry excuses one finding of one reviewed
//   state, and the audit runs the full tag set regardless.
// - An entry matching nothing is reported as a `stale-axe-baseline` annotation
//   and must be removed once its defect is fixed.
//
// Example of the shape (never activate without a real, verified defect):
//   { fingerprint: "color-contrast|main > div.RaDatagrid-root", reviewed_defect: "https://github.com/dmr/mrmap/issues/0000" }

export type BaselineEntry = {
  /** `<rule id>|<target>` of the axe report, or the bare rule id for a
   *  verified-dynamic target. */
  readonly fingerprint: string;
  /** URL of the issue/ADR that records the accepted defect. */
  readonly reviewed_defect: string;
};

export const ACCESSIBILITY_BASELINE: readonly BaselineEntry[] = [];
