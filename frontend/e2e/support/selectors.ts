// Semantic selector resolution of the Gherkin layer (#1690).
//
// Two rules of the #1688 contract make this a module of its own: a step may not
// reach for a CSS or XPath selector, and an assertion whose failure no report can
// show is a harness bug. Every control a step asks for is therefore resolved here,
// and a control which is missing or matched twice fails loudly — naming the
// resource, the control, the scope and the candidates that were tried — and leaves
// a screenshot behind.
//
// The resolution is written against `SemanticQuery`, the structural surface of a
// Playwright `Locator`, rather than against the class: that is what lets
// `selectors.spec.ts` cover the absent, duplicate-label and nested-dialog cases
// without a browser, which is what #1690 asks for. `ResourceAdapter` supplies the
// real locator, which satisfies the interface.

/** The kinds of control a step may ask for, as ARIA roles. */
const SELECTOR_KINDS = [
  "button",
  "checkbox",
  "combobox",
  "dialog",
  "gridcell",
  "heading",
  "link",
  "main",
  "option",
  "radio",
  "row",
  "switch",
  "tab",
  "textbox",
] as const;

export type SelectorKind = (typeof SELECTOR_KINDS)[number];

/** The region a control is looked up in; #1690 "scoped dialog/list/show contexts". */
export type ScopeName = "page" | "list" | "dialog" | "show";

/**
 * Support configuration of the selector layer, and nothing else: these are the
 * values a *UI widget* needs, never an API or a business fact (those live in
 * `registry.ts` and `waiters.ts`). They exist so that no scenario hardcodes them
 * and so an optional `data-testid` convention can be adopted by setting one
 * environment variable instead of editing adapters — #1688 keeps a test-id
 * contract as the last resort of this issue, and `testIdAttribute` is the switch
 * that would turn it on.
 */
export const UI_CONFIG = {
  /** Attribute to fall back to when a control has no accessible name; "" = never. */
  testIdAttribute: process.env.E2E_TEST_ID_ATTRIBUTE ?? "",
  /** Where the evidence of a failed selector is written, relative to the run. */
  evidenceDir: process.env.E2E_EVIDENCE_DIR ?? ".output/evidence",
} as const;

/** What a step was trying to reach — the message of a failed resolution. */
export interface SelectorContext {
  /** The resource the control belongs to, e.g. `wms (WebMapService)`. */
  readonly resource: string;
  /** The control the step named, e.g. `save button`. */
  readonly control: string;
  readonly kind: SelectorKind;
  /** The accessible names that were tried, in the order they were tried. */
  readonly candidates: readonly string[];
  /** The locale the screen is rendered in, when the adapter knew it. */
  readonly locale?: string;
  /** The screen the browser was on. */
  readonly path?: string;
  /** The region the lookup ran in. */
  readonly scope?: ScopeName;
}

export type SelectorFailure = "missing" | "ambiguous";

/**
 * A control which is not exactly one element.
 *
 * One class for both failure shapes, so a step never has to branch: `missing`
 * means no element answered, `ambiguous` means more than one did. Both carry the
 * candidates that were tried and the text of what did answer, which is what makes a
 * red scenario reviewable without a debugger.
 */
export class SelectorError extends Error {
  constructor(
    readonly failure: SelectorFailure,
    readonly context: SelectorContext,
    readonly matches: string[],
    readonly evidence?: string,
  ) {
    super(describeSelector(failure, context, matches, evidence));
    this.name = "SelectorError";
  }
}

const textList = (values: readonly string[]) =>
  values.map((value) => `"${value.replace(/\s+/g, " ").trim()}"`).join(", ");

/**
 * The failure message of a selector, as a reviewer reads it. Pure — no page, no
 * Playwright — so its shape is testable without a browser.
 */
export const describeSelector = (
  failure: SelectorFailure,
  context: SelectorContext,
  matches: readonly string[],
  evidence?: string,
): string => {
  const where = [
    `resource "${context.resource}"`,
    context.scope ? `scope ${context.scope}` : undefined,
    context.path ? `screen ${context.path}` : undefined,
    context.locale ? `locale ${context.locale}` : undefined,
  ]
    .filter((part): part is string => part !== undefined)
    .join(", ");
  const tried = `tried ${context.kind} named ${textList(context.candidates)}`;
  const head =
    failure === "missing"
      ? `no ${context.kind} of ${where} carries one of the accessible names the application renders for "${context.control}" — ${tried}`
      : `${matches.length} ${context.kind} elements of ${where} match "${context.control}" — ${tried}`;
  const detail =
    matches.length === 0
      ? ""
      : ` — matched: ${textList(matches)}${
          failure === "ambiguous"
            ? "; a positional pick is forbidden (#1688 selector policy), so name the control more precisely or scope it to a dialog/list/show context"
            : ""
        }`;
  return `${head}${detail}${evidence ? ` — screenshot: ${evidence}` : ""}`;
};

const slug = (value: string) => value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

/** The file a failed resolution writes its evidence to. */
export const evidencePath = (context: SelectorContext, failure: SelectorFailure, at = new Date()) =>
  `${UI_CONFIG.evidenceDir}/${slug(context.resource)}-${slug(context.control)}-${failure}-${at.toISOString().replace(/[:.]/g, "-")}.png`;

/**
 * The structural surface of a Playwright `Locator`: only the methods the resolution
 * uses, so a real locator satisfies it and a test can answer it in-process.
 * Deliberately no `nth()` and no `locator(css)` — the resolution must never gain a
 * positional or CSS escape hatch.
 */
export interface SemanticQuery<T = unknown> {
  count(): Promise<number>;
  allInnerTexts(): Promise<string[]>;
  first(): T;
  last(): T;
  getByRole(role: SelectorKind, options?: { name?: RegExp | string }): T;
  getByLabel(label: string, options?: { exact?: boolean }): T;
}

/** Minimal page surface the resolution needs for its evidence. */
export interface EvidenceWriter {
  screenshot(options: { path: string; fullPage?: boolean }): Promise<unknown>;
  url(): string;
}

const cleanText = (value: string) => value.replace(/\s+/g, " ").trim();

/**
 * Assert that a semantic query answers exactly one element and return it.
 *
 * `page` is optional: without it the failure still names everything a reviewer
 * needs, it just carries no screenshot. A capture which itself fails never hides
 * the selector failure — the reason the resolution exists.
 */
export const requireUnique = async <T extends SemanticQuery<T>>(
  found: T,
  context: SelectorContext,
  page?: EvidenceWriter,
): Promise<T> => {
  const count = await found.count();
  if (count === 1) return found;
  const matches = count === 0 ? [] : (await found.allInnerTexts()).map(cleanText);
  const withPath: SelectorContext = context.path || !page ? context : { ...context, path: new URL(page.url()).pathname };
  let evidence: string | undefined;
  if (page) {
    evidence = evidencePath(withPath, count === 0 ? "missing" : "ambiguous");
    try {
      await page.screenshot({ path: evidence, fullPage: true });
    } catch {
      evidence = undefined;
    }
  }
  throw new SelectorError(count === 0 ? "missing" : "ambiguous", withPath, matches, evidence);
};

const escapeRegExp = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/**
 * The accessible-name matcher of a set of candidates.
 *
 * Anchored and case-insensitive: `Save` must not resolve to "Save & add another",
 * and a candidate may arrive in another case than the screen renders it (the
 * catalog answers `Export`, the button renders `EXPORT`).
 */
export const nameMatcher = (candidates: readonly string[]): RegExp | undefined => {
  const body = candidates.map((value) => escapeRegExp(value.trim())).filter((value) => value.length > 0).join("|");
  return body.length === 0 ? undefined : new RegExp(`^\\s*(?:${body})\\s*$`, "i");
};

/**
 * The matcher of a candidate list, refusing to build an empty one.
 *
 * An empty alternation would match everything, which turns a missing label into a
 * silently over-broad query; the configuration bug is named instead.
 */
export const requiredMatcher = (candidates: readonly string[], context: Pick<SelectorContext, "kind" | "control" | "resource">): RegExp => {
  const matcher = nameMatcher(candidates);
  if (!matcher) {
    throw new Error(
      `no accessible name could be built for the ${context.kind} "${context.control}" of "${context.resource}" — check the candidate set in support/labels.ts`,
    );
  }
  return matcher;
};

/** A candidate list which answers nothing is a configuration bug, not an empty page. */
export const requireCandidates = (candidates: readonly string[], context: SelectorContext): readonly string[] => {
  if (candidates.length === 0) {
    throw new Error(
      `no accessible name is configured for the ${context.kind} "${context.control}" of "${context.resource}" — add it to support/labels.ts or name it in the step`,
    );
  }
  return candidates;
};

/**
 * The value the optional `data-testid` convention would give a control.
 *
 * Production code carries no test ids today (#1688 "Selector policy"), so the
 * convention stays unactivated: `UI_CONFIG.testIdAttribute` is empty by default and
 * nothing consults this. It exists so adopting the convention is one environment
 * variable plus the production PR #1688 asks for, not a rewrite of the adapters.
 */
export const testIdValue = (resource: string, control: string) =>
  UI_CONFIG.testIdAttribute === "" ? undefined : `${resource}:${slug(control)}`;

/** The two row shapes of the application, as `UiAdapter` renders them (#1689). */
export interface ListRows<T> {
  /** Body rows of a react-admin datagrid, excluding its loading skeleton. */
  datagrid(): T;
  /** Result rows of the metadata explorer. */
  explorer(): T;
}

/**
 * The region a control is looked up in, decided from the live screen.
 *
 * `dialog` wins whenever a modal dialog is open: a control of the list behind it is
 * not reachable, and finding it there would be a false green. The top of the stack
 * is the *last* dialog — a confirm dialog over an edit dialog is the normal nested
 * case, so "several dialogs open" is not an ambiguity here; "which one is on top"
 * has a deterministic answer. Asking for a dialog when none is open is.
 */
export const resolveScope = async <T extends SemanticQuery<T>>(
  host: T,
  listRows: ListRows<T>,
  preferred: ScopeName = "page",
): Promise<{ name: ScopeName; locator: T }> => {
  const dialogs = host.getByRole("dialog");
  const open = await dialogs.count();
  if (preferred === "dialog") {
    if (open === 0) {
      throw new SelectorError("missing", { resource: "", control: "dialog", kind: "dialog", candidates: [], scope: "dialog" }, []);
    }
    return { name: "dialog", locator: dialogs.last() };
  }
  if (open > 0) return { name: "dialog", locator: dialogs.last() };
  if (preferred === "list") return { name: "list", locator: listRows.datagrid() };
  if (preferred === "show") {
    const main = host.getByRole("main");
    return { name: "show", locator: (await main.count()) > 0 ? main.first() : host };
  }
  return { name: "page", locator: host };
};

/**
 * Exactly one control of a role by accessible name, inside a scope.
 *
 * The candidates go into a single anchored query rather than a try-each loop, so a
 * screen which renders two of them is caught as ambiguous instead of silently
 * picking the first.
 */
export const uniqueControl = async <T extends SemanticQuery<T>>(
  region: T,
  kind: SelectorKind,
  control: string,
  candidates: readonly string[],
  context: Omit<SelectorContext, "control" | "kind" | "candidates">,
  scope: ScopeName,
  page?: EvidenceWriter,
): Promise<T> => {
  const full: SelectorContext = { ...context, control, kind, candidates, scope };
  requireCandidates(candidates, full);
  return requireUnique(region.getByRole(kind, { name: requiredMatcher(candidates, full) }), full, page);
};
