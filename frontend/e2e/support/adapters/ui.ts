import { expect, type Locator, type Page } from "@playwright/test";

import type { ListShape } from "../paths";

// The UI adapter (#1688): the only place of the Gherkin layer that knows how the
// SPA renders. Steps call these methods; a step that reaches for a CSS selector
// is a failed review. When the UI changes, exactly this module changes.
//
// Every locator here is a react-admin contract: role based (`getByRole`) or the
// accessible text of a field label — not a generated class name. The two
// exceptions are the documented ones of the #1688 *Selector policy* and name
// themselves at the method: the row selectors of `support/paths.ts` (which the
// list-answer steps of `steps/then.ts` consume), and the result-row anchor the
// metadata explorer itself uses to keep its compact result list and its map
// selection in sync (a DOM contract of the app, not a styling class).

/**
 * The two languages the application offers — `getLocales()` of
 * `providers/i18nProvider.ts`, whose `name` is what the app-bar button and the
 * language menu render. A scenario switches by naming the one which is *not*
 * current and asserting the label which changed.
 */
const LANGUAGES = { en: "english", de: "deutsch" } as const;

export class UiAdapter {
  constructor(private readonly page: Page) {}

  goto(path: string) {
    return this.page.goto(path);
  }

  /**
   * The rows a list screen renders.
   *
   * The shape comes from the route table (`support/paths.ts`) and is never
   * guessed from what happens to be on screen. A page always renders chrome —
   * summary tiles, facet cards, the empty-state card — so an assertion which
   * accepts "any card-like element" is satisfied on a healthy stack whose list
   * is empty, which #1688 calls a harness bug ("an assertion whose failure no
   * report can show"). Both branches therefore name the row element of their
   * list and nothing else:
   *
   * - `datagrid`: the body rows of the react-admin table, and only of the branch
   *   which holds records. `Datagrid` answers `isPending === true` with
   *   `DatagridLoading`, whose `<tbody>` carries `nbFakeLines = 5` placeholder
   *   rows and, being a bare MUI `TableBody`, none of the datagrid classes;
   *   `DatagridBody` alone adds `DatagridClasses.tbody`. A pending request
   *   therefore renders visible `<tbody><tr>`s which are not a list answer, so
   *   that class is what separates "the backend answered" from "the page started
   *   loading" — the #1688 non-vacuity rule, and the reason a bare
   *   `table tbody tr` is not enough. Nothing in the app sets
   *   `emptyWhileLoading`, so `ListView` does render the datagrid while the
   *   first `useList` of a screen is in flight.
   * - `explorer`: the result rows of the metadata explorer, which `ExplorerView
   *   .tsx` gives `id="dataset-result-<pk>"`. That screen renders no table at
   *   all — it is a result list beside a coverage map — and the only cards on it
   *   are its facet counters, which stay visible with zero results.
   */
  listRows(shape: ListShape): Locator {
    return shape === "explorer" ? this.explorerRows() : this.datagridRows();
  }

  /** Documented exception (list-answer steps): the row selector of a datagrid. */
  datagridRows(): Locator {
    // RaDatagrid-tbody (useDatagridStyles.tsx) is a literal class and exists
    // only on DatagridBody; the loading skeleton of DatagridLoading renders an
    // unclassed <tbody> with five placeholder rows, which must not count as a
    // list answer. rowContaining() inherits this through this method.
    return this.page.locator("tbody.RaDatagrid-tbody > tr");
  }

  /** Documented exception (explorer rows): the app's own result-row anchor. */
  explorerRows(): Locator {
    return this.page.locator("[id^='dataset-result-']");
  }

  /** A datagrid row whose cells carry `text` — the record a scenario names. */
  rowContaining(text: string): Locator {
    return this.datagridRows().filter({ hasText: text });
  }

  /** An explorer result row whose title or abstract carries `text`. */
  explorerRowContaining(text: string): Locator {
    return this.explorerRows().filter({ hasText: text });
  }

  /** A row of the screen's shape whose cells carry `text`. */
  listRowContaining(shape: ListShape, text: string): Locator {
    return shape === "explorer" ? this.explorerRowContaining(text) : this.rowContaining(text);
  }

  // ---- generic screen steps of #1690 -------------------------------------
  //
  // Everything below serves the resource-neutral steps of `steps/when.ts` and
  // `steps/then.ts`. Two rules decide their shape (#1690 review, findings 1 and
  // 2):
  //
  // - No counting of our own. `Locator` is strict and every action and assertion
  //   below waits for actionability, so a control which renders late is waited
  //   for and a control which is present twice is an error by itself. A locator
  //   that must be unique is asserted with `expect(…, message).toHaveCount(1)`
  //   or used directly; nothing calls `count()` to decide whether to proceed.
  // - A region is the element the *application* names, never a positional pick.
  //   A missing region is a red scenario with the region's name in the message —
  //   it never silently widens to the whole page, and nothing uses `first()` or
  //   `last()` to escape ambiguity.

  /**
   * The content region of a screen: react-admin's `<main id="main-content">`
   * (`layout/Layout.tsx`), which holds the list *and* the toolbar above it and
   * excludes the app bar and the menu.
   *
   * A list-level control belongs here and never inside `listRows()`: the
   * toolbar of a list — `EXPORT`, `ADD FILTER`, the search box — renders outside
   * the table, so a lookup inside the rows cannot reach it (#1690 review,
   * finding 2). Records go the other way: only through `listRows()` /
   * `listRowContaining()`, which name the row element of the screen's shape.
   *
   * Not the page: a region a screen does not have must fail the step, not widen
   * to the whole document.
   */
  screenRegion(): Locator {
    return this.page.getByRole("main");
  }

  /** A list-level control of the screen's region — strict and auto-waiting. */
  listControl(kind: "button" | "searchbox", name: RegExp): Locator {
    return this.screenRegion().getByRole(kind, { name });
  }

  /**
   * The app bar: MUI renders `AppBar` as a `<header>`, which is the `banner`
   * landmark, and react-admin mounts the language control in it
   * (`components/Layout/AppBarToolbar.tsx`). Two landmarks therefore divide the
   * screen — `main` for the screen under test, `banner` for the chrome around
   * it — so a control is never looked for in whichever half happens to hold a
   * control of that name.
   */
  appBarRegion(): Locator {
    return this.page.getByRole("banner");
  }

  /**
   * The control of one record which opens it.
   *
   * Scoped to the row identified by the business value the scenario named, so a
   * control which exists once per row can never resolve to "some row" (#1690
   * review, finding 2). Which control that is is a fact of the resource
   * (`support/paths.ts`), and the step asserts it exists before using it:
   *
   * - `show` / `edit`: the react-admin row button of that name, of a resource
   *   whose entry in `components/Resource/Definition.tsx` has (or lacks) a show
   *   view. The accessible name is exactly the action word, anchored.
   * - `select`: the metadata explorer opens no record screen — its row is one
   *   `ListItemButton` which selects the record for the coverage map, named
   *   after the content of the row. Matching that name against the record value
   *   is a name match, not a positional pick; the coverage chips a row also
   *   carries are named after their state and cannot match a title.
   */
  rowAction(shape: ListShape, text: string, opens: "show" | "edit" | "select"): Locator {
    const row = this.listRowContaining(shape, text);
    return opens === "select"
      ? row.getByRole("button", { name: text })
      : row.getByRole("button", { name: new RegExp(`^${opens}$`, "i") });
  }

  /**
   * The dialog the app opened, identified by its own accessible name.
   *
   * The create and edit dialogs of `jsonapi/components/ListWithDialogs.tsx` and
   * the delete confirmation of react-admin all carry a title, so a dialog is
   * named rather than counted: `dialogs.last()` would prove that *a* dialog is
   * open, never that the intended one is. MUI renders a dialog into a portal at
   * the end of `<body>`, which is why the lookup is page-scoped by role and not
   * nested under the region that opened it — the scoping that matters is the
   * accessible name.
   */
  dialog(name: RegExp): Locator {
    return this.page.getByRole("dialog", { name });
  }

  /** A control inside the named dialog — strict, auto-waiting, portal-safe. */
  dialogControl(name: RegExp, kind: "button" | "combobox" | "textbox" | "option", control: RegExp | string) {
    return this.dialog(name).getByRole(kind, { name: control, exact: typeof control === "string" });
  }

  /**
   * A field of the named dialog (or of the page, with no dialog) by its label.
   * `getByLabel` follows the label/`for` contract the app renders, so a form
   * control is found the way a user finds it.
   */
  dialogField(label: string, name?: RegExp): Locator {
    return (name ? this.dialog(name) : this.page).getByLabel(label, { exact: true });
  }

  /** The name the app bar shows for a locale, e.g. `de` → "deutsch". */
  languageName(locale: string): string {
    const name = LANGUAGES[locale as keyof typeof LANGUAGES];
    if (!name) throw new Error(`unknown language "${locale}" — known: ${Object.values(LANGUAGES).join(", ")}`);
    return name;
  }

  /**
   * The language control of the app bar — react-admin's `LocalesMenuButton`,
   * whose label is the name of the locale which is currently active.
   *
   * Switching the language means clicking this control and the language entry
   * inside the menu it opens: that is the path of a user, and it goes through
   * `i18nProvider.changeLocale`, which is the only place the catalog is swapped
   * (`providers/i18nProvider.ts`). Writing `RaStore.locale` into localStorage
   * would leave the rendered labels untouched, so the harness never does it
   * (#1690 review, finding 3).
   */
  languageButton(name: RegExp | string): Locator {
    return this.appBarRegion().getByRole("button", { name, exact: typeof name === "string" });
  }

  /** One entry of the language menu; the caller asserts the visible change. */
  languageEntry(name: string): Locator {
    return this.page.getByRole("menuitem", { name, exact: true });
  }

  /**
   * One operation id of the live OpenAPI document (#1690 review, finding 4).
   *
   * The single schema read of the harness, deliberately narrow: it answers one
   * question about one operation, exactly the way `components/MrMapFrontend.tsx`
   * asks it — by `operationId`, never by a path prefix, because a nested
   * relationship such as `/wms/{id}/operations` also begins with the detail path
   * of its parent. It is used to *explain* a missing screen in a failure
   * message, never to skip an assertion: the UI decides what must work.
   */
  async hasOperation(operationId: string): Promise<boolean> {
    const response = await this.page.request.get("/api/schema", {
      headers: { Accept: "application/json" },
    });
    if (!response.ok()) throw new Error(`/api/schema answered ${response.status()}`);
    const document = (await response.json()) as { paths?: Record<string, Record<string, { operationId?: string }>> };
    for (const methods of Object.values(document.paths ?? {}))
      for (const operation of Object.values(methods))
        if (operation?.operationId === operationId) return true;
    return false;
  }

  field(label: string): Locator {
    return this.page.getByLabel(label, { exact: true }).first();
  }

  async clickButton(name: string) {
    await this.page.getByRole("button", { name, exact: false }).first().click();
  }

  /** One result group of the portal search: the groups are accordions, so a
   *  group answers nothing until its summary is activated. */
  async expandGroup(name: string) {
    await this.page.getByRole("button", { name, exact: true }).click();
  }

  async selectOption(label: string, option: string) {
    await this.field(label).click();
    await this.page.getByRole("option", { name: option, exact: false }).first().click();
  }

  submitForm() {
    return this.clickButton("save");
  }

  text(): Promise<string> {
    return this.page.evaluate(() => document.body.innerText);
  }

  async seesText(text: string) {
    await expect(this.page.getByText(text, { exact: false }).first()).toBeVisible({ timeout: 30_000 });
  }

  async doesNotSeeText(text: string) {
    await expect(this.page.getByText(text, { exact: false }).first()).toHaveCount(0);
  }

  /** The form validation error of a field — the error a refused write answers with. */
  async formError(label: string): Promise<string> {
    const error = this.page.getByText(new RegExp(`^${label}`, "i")).locator("xpath=ancestor::*[self::div][1]").locator("p.MuiFormHelperText-root");
    return (await error.first().innerText({ timeout: 10_000 })) ?? "";
  }

  /** The Snackbar/MuiAlert text, which is how the app surfaces "403 Forbidden". */
  async alertText(): Promise<string> {
    const alerts = this.page.locator(".MuiAlert-root");
    if ((await alerts.count()) === 0) return "";
    return (await alerts.allInnerTexts()).join("\n");
  }

  async seesAlert(text: string) {
    await expect(this.page.locator(".MuiAlert-root").filter({ hasText: text }).first()).toBeVisible({ timeout: 30_000 });
  }

  async expectsNoAlertMatching(pattern: RegExp) {
    const offenders = (await this.alertText()).split("\n").filter((line) => pattern.test(line));
    expect(offenders, "no error alert appeared").toEqual([]);
  }

  pageTitle(): Promise<string> {
    return this.page.title();
  }

  currentPath() {
    return new URL(this.page.url()).pathname;
  }

  /** Login through the form — used by the one auth scenario that keeps UI login on purpose. */
  async login(username: string, password: string) {
    await this.page.goto("/login");
    await this.page.getByLabel(/user ?name/i).first().fill(username);
    await this.page.getByLabel(/password/i).first().fill(password);
    await this.page.getByRole("button", { name: /log ?in/i }).first().click();
    await this.page.waitForURL(/\/(dashboard|search|WebMapService|Keyword)/, { timeout: 30_000 });
  }

  async logout() {
    await this.page.request.delete("/api/auth/session");
    await this.page.goto("/login");
  }
}
