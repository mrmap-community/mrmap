import { expect, type Locator, type Page } from "@playwright/test";

import {
  ACTION_LABELS,
  LOCALE_STORAGE_NAME,
  SUPPORTED_LOCALES,
  actionCandidates,
  localeFromStorage,
  resourceCandidates,
  type ActionLabel,
  type Locale,
} from "../labels";
import {
  collectionPath,
  createPath,
  documentPath,
  editPath,
  listPath,
  recordNames,
  resourceDefinition,
  showPath,
  uiOperations,
  type OpenApiDocument,
  type ResourceDefinition,
} from "../registry";
import {
  requiredMatcher,
  requireCandidates,
  requireUnique,
  resolveScope,
  uniqueControl,
  type ListRows,
  type ScopeName,
  type SelectorContext,
  type SelectorKind,
} from "../selectors";
import { UiAdapter } from "./ui";

// The resource adapter (#1690). #1688's "Resource adapters" section lets exactly
// one place know how one MrMap resource is opened, listed and verified in the
// browser; this is that place, and it knows it from the resource registry
// (`support/registry.ts`) plus the live screen — never from a selector written
// into a step.
//
// The three decisions behind the acceptance criteria of #1690:
//
// 1. **The schema informs, the screen decides.** `operations()` answers which
//    screens a deployment has at all, reading the same operation ids the
//    application's own `components/MrMapFrontend.tsx` derives `hasList` /
//    `hasCreate` / `hasEdit` / `hasDelete` from. That is the *only* place the
//    OpenAPI document is consulted, and it is consulted to fail early rather than
//    to pass a test: every control is still read from the rendered screen, because
//    a schema which disagrees with the screen is what this class must catch (#1687
//    invariant 2). No form control is ever guessed from the API alone — a field is
//    found by the label the screen renders, and its absence is a red scenario.
// 2. **Accessible names, both locales.** Chrome labels come from
//    `support/labels.ts` as per-locale candidate sets (`labels.spec.ts` pins them
//    against the two catalogs of the application), matched anchored and
//    case-insensitively; the locale of the screen is read from the storage key the
//    application's own i18n provider uses. A scenario running in German reaches the
//    same save button as one running in English.
// 3. **Absence and ambiguity fail loudly.** Every lookup ends in
//    `requireUnique()` / `uniqueControl()`: zero or several matches throw a
//    `SelectorError` naming the resource, the control, the scope and the candidates
//    tried, and write a screenshot. Nothing here takes an index or a class name.
//
// Row selectors are not re-implemented here: they stay with `UiAdapter` (#1689),
// the one place that owns the datagrid/explorer distinction.

export type { ScopeName };

export interface ScopedRegion {
  readonly name: ScopeName;
  readonly locator: Locator;
}

export class ResourceAdapter {
  private readonly definition: ResourceDefinition;

  private readonly ui: UiAdapter;

  constructor(
    private readonly page: Page,
    readonly resource: string,
  ) {
    this.definition = resourceDefinition(resource);
    this.ui = new UiAdapter(page);
  }

  get route() {
    return this.definition.route;
  }

  get shape() {
    return this.definition.shape;
  }

  // ---- routes -------------------------------------------------------------

  listUrl() {
    return listPath(this.resource);
  }

  createUrl() {
    return createPath(this.resource);
  }

  showUrl(id: string) {
    return showPath(this.resource, id);
  }

  editUrl(id: string) {
    return editPath(this.resource, id);
  }

  collectionUrl() {
    return collectionPath(this.resource);
  }

  documentUrl(id: string) {
    return documentPath(this.resource, id);
  }

  // ---- the screens the deployment actually has ----------------------------

  /** The operations the application derives its buttons from. */
  async operations(): Promise<ReturnType<typeof uiOperations>> {
    const response = await this.page.request.get("/api/schema", { headers: { Accept: "application/json" } });
    if (!response.ok()) throw new Error(`/api/schema answered ${response.status()} — cannot read the operations of "${this.resource}"`);
    return uiOperations((await response.json()) as OpenApiDocument, this.resource);
  }

  /**
   * Fail before a click when the deployment does not even have the screen.
   *
   * This turns "the button is missing" into "the API has no create operation",
   * which is the difference between a UI regression and a scenario asking for
   * something the product never promised.
   */
  async expectScreen(screen: "list" | "create" | "detail") {
    const found = await this.operations();
    if (!found[screen]) {
      throw new Error(
        `the OpenAPI document has no "${screen}" operation for "${this.resource}" (${this.collectionUrl()}) — ` +
          "the application renders no such screen, so a scenario may not ask for one",
      );
    }
    return found;
  }

  // ---- locale -------------------------------------------------------------

  /** The locale the screen renders in, as the application's i18n provider stores it. */
  async locale(): Promise<Locale> {
    const stored = await this.page
      .evaluate((key: string) => localStorage.getItem(key), LOCALE_STORAGE_NAME)
      .catch(() => null);
    return localeFromStorage(stored);
  }

  /** Switch the locale the way the user does; the next render reads it. */
  async setLocale(locale: Locale) {
    if (!SUPPORTED_LOCALES.includes(locale)) {
      throw new Error(`unknown locale "${locale}" — the application offers ${SUPPORTED_LOCALES.join(", ")}`);
    }
    await this.page.evaluate(
      (args: { key: string; value: string }) => localStorage.setItem(args.key, args.value),
      { key: LOCALE_STORAGE_NAME, value: locale },
    );
  }

  // ---- scoped contexts ----------------------------------------------------

  isDialogOpen() {
    return this.page.getByRole("dialog").count().then((count) => count > 0);
  }

  /** The dialog on top of the stack; the target of a control when dialogs nest. */
  topDialog(): Locator {
    return this.page.getByRole("dialog").last();
  }

  /** The rows of this resource's list, through the one owner of the two shapes. */
  listRows(): Locator {
    return this.ui.listRows(this.definition.shape);
  }

  /** The row of this screen which displays `text`. */
  rowNamed(text: string): Locator {
    return this.ui.listRowContaining(this.definition.shape, text);
  }

  /**
   * The region a control is looked up in (#1690 "scoped dialog/list/show
   * contexts"). The dialog wins while one is open; `resolveScope` owns that rule
   * and `selectors.spec.ts` covers it, including the nested case.
   */
  async scope(preferred: ScopeName = "page"): Promise<ScopedRegion> {
    const rows: ListRows<Locator> = {
      datagrid: () => this.ui.datagridRows(),
      explorer: () => this.ui.explorerRows(),
    };
    const region = await resolveScope(this.page.locator("body"), rows, preferred);
    return { name: region.name, locator: region.locator };
  }

  // ---- semantic controls --------------------------------------------------

  private context(control: string, kind: SelectorKind, candidates: readonly string[]): SelectorContext {
    return {
      resource: `${this.resource} (${this.definition.route})`,
      control,
      kind,
      candidates,
      path: new URL(this.page.url()).pathname,
    };
  }

  /** Exactly one control of a role by accessible name, inside a scope. */
  async control(kind: SelectorKind, control: string, candidates: readonly string[], scope: ScopeName = "page"): Promise<Locator> {
    requireCandidates(candidates, this.context(control, kind, candidates));
    const region = await this.scope(scope);
    return uniqueControl(
      region.locator,
      kind,
      control,
      candidates,
      {
        resource: this.context(control, kind, []).resource,
        locale: await this.locale().catch(() => "en" as const),
        path: new URL(this.page.url()).pathname,
      },
      region.name,
      this.page,
    );
  }

  button(control: string, candidates: readonly string[], scope: ScopeName = "page") {
    return this.control("button", control, candidates, scope);
  }

  /** The button of a catalog action ("save", "delete", "addFilter"), both locales. */
  actionButton(action: ActionLabel, scope: ScopeName = "page") {
    return this.button(ACTION_LABELS[action].key, actionCandidates(action), scope);
  }

  /**
   * A form control by the label the screen renders.
   *
   * Scoped, because the same label can exist twice on a screen which has a dialog
   * open — precisely the case a step must not resolve silently.
   */
  async field(label: string, scope: ScopeName = "page"): Promise<Locator> {
    const region = await this.scope(scope);
    return requireUnique(
      region.locator.getByLabel(label, { exact: true }),
      this.context(`field "${label}" in ${region.name}`, "textbox", [label]),
      this.page,
    );
  }

  /** An option of an open listbox / autocomplete popup. */
  option(name: string, scope: ScopeName = "page") {
    return this.control("option", `option "${name}"`, [name], scope);
  }

  /**
   * Every name a record of this resource may be addressed by: the registry's
   * catalog answers for the current locale plus react-admin's fallback to the
   * resource name. A scenario can therefore name a record in prose and the adapter
   * resolves it without a per-resource table.
   */
  async recordLabels(): Promise<string[]> {
    const locale = await this.locale();
    const [name, ...rest] = recordNames(this.resource, locale);
    return resourceCandidates(this.definition.route, name === undefined ? {} : { name, plural: rest.join(" ") });
  }

  // ---- navigation ---------------------------------------------------------

  async openList() {
    await this.expectScreen("list");
    await this.page.goto(this.listUrl());
    return this;
  }

  /** Open the create dialog of this resource and prove that it opened. */
  async openCreate() {
    await this.expectScreen("create");
    await this.page.goto(this.createUrl());
    await this.expectDialog("create");
    return this;
  }

  /** Open one record through the button of its own row. */
  async openRecord(name: string) {
    await this.expectScreen("detail");
    const row = await requireUnique(this.rowNamed(name), this.context(`row "${name}"`, "row", [name]), this.page);
    const editing = this.definition.openAction === "ra.action.edit";
    const candidates = actionCandidates(editing ? "edit" : "show");
    const control = `${editing ? "edit" : "show"} of row "${name}"`;
    const button = await requireUnique(
      row.getByRole("button", { name: requiredMatcher(candidates, this.context(control, "button", candidates)) }),
      this.context(control, "button", candidates),
      this.page,
    );
    await button.click();
    return this;
  }

  /** Assert the dialog of an action opened, naming the action when it did not. */
  async expectDialog(what: string) {
    const dialogs = this.page.getByRole("dialog");
    await expect(
      dialogs.first(),
      `${this.resource}: ${what} opened no dialog at ${new URL(this.page.url()).pathname}`,
    ).toBeVisible({ timeout: 15_000 });
    return dialogs.last();
  }

  /** Dismiss the top dialog through its own accessible close control. */
  async closeDialog() {
    const candidates = [...actionCandidates("close"), ...actionCandidates("cancel")];
    const control = "close of the top dialog";
    const button = await requireUnique(
      this.topDialog().getByRole("button", { name: requiredMatcher(candidates, this.context(control, "button", candidates)) }),
      this.context(control, "button", candidates),
      this.page,
    );
    await button.click();
  }
}

export default ResourceAdapter;
