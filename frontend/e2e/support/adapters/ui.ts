import { expect, type Locator, type Page } from "@playwright/test";

import type { ListShape } from "../paths";

// The UI adapter (#1688): the only place of the Gherkin layer that knows how the
// SPA renders. Steps call these methods; a step that reaches for a CSS selector
// is a failed review. When the UI changes, exactly this module changes.
//
// Every locator here is a react-admin contract: role based (`getByRole`) or the
// accessible text of a field label — not a generated class name. The three
// exceptions are the documented ones of the #1688 *Selector policy* and name
// themselves at the method: the row selectors `datagridRows()` and
// `explorerRows()` (the `RaDatagrid-tbody` class of `DatagridBody` and the
// `dataset-result-<pk>` anchor the metadata explorer itself uses to keep its
// compact result list and its map selection in sync — DOM contracts of the
// app, not styling classes), and the `Mui-selected` state class which is the
// only rendered fact of an explorer row's selection (`explorerRowSelected`).

/**
 * The two languages the application offers — `getLocales()` of
 * `providers/i18nProvider.ts`, whose `name` is what the app-bar button and the
 * language menu render. A scenario switches by naming the one which is *not*
 * current and asserting the label which changed.
 */
const LANGUAGES = { en: "english", de: "deutsch" } as const;

/** Escape a word from a step before it anchors a name match — a step argument
 *  is data, never a pattern. */
const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/**
 * The exact accessible name of a control, anchored and escaped. Case is not
 * significant because MUI renders toolbar labels uppercased through CSS
 * (`EXPORT` is the rendered name of the label "export") — an unanchored or
 * unescaped match would let "Exportieren" stand in for "export" or a step word
 * with a regex character reach the matcher as syntax (#1690 review, finding 3).
 */
const exactName = (name: string) => new RegExp(`^${escapeRegExp(name)}$`, "i");

/** The business row actions a step may name; anything else is a typo. */
const ROW_ACTIONS = ["show", "edit", "select"] as const;

/** The dialog actions a step may name; anything else is a typo. */
const DIALOG_ACTIONS = ["create", "edit", "delete"] as const;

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

  /**
   * A datagrid row whose *own cell* carries exactly `text` — the record a
   * scenario names. Not `hasText` across the row: a row whose abstract
   * mentions another record's title, and a title which is the prefix of
   * another ("WMS1" beside "WMS10"), must not identify the wrong row (#1690
   * review, finding 1). An exact match lands on the cell element the app
   * renders (the `<td>` of a `TextField` column, the title `Typography` of an
   * explorer row), never on a sentence which merely contains the value.
   */
  rowContaining(text: string): Locator {
    return this.datagridRows().filter({ has: this.page.getByText(text, { exact: true }) });
  }

  /** An explorer result row whose title element carries exactly `text`. */
  explorerRowContaining(text: string): Locator {
    return this.explorerRows().filter({ has: this.page.getByText(text, { exact: true }) });
  }

  /** A row of the screen's shape whose title cell carries `text`. */
  listRowContaining(shape: ListShape, text: string): Locator {
    return shape === "explorer" ? this.explorerRowContaining(text) : this.rowContaining(text);
  }

  /**
   * The explorer row the scenario named, in its selected state.
   *
   * Documented exception (explorer selection state): MUI 9.5's `ListItemButton`
   * renders its `selected` prop as the `Mui-selected` class and answers no ARIA
   * state for it, so the class the application itself puts on the row is the
   * rendered fact of "this record is the result selected for the coverage map"
   * (`ExplorerView.tsx`). Absence of the class is absence of the selection.
   */
  explorerRowSelected(text: string): Locator {
    return this.explorerRowContaining(text).locator(".MuiListItemButton-root.Mui-selected");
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

  /**
   * A list-level control of the screen's region — strict and auto-waiting.
   * The name is the label the scenario observes in the current language,
   * matched exactly ("export" beside "Exportieren", never one for the other).
   */
  listControl(kind: "button", name: string): Locator {
    return this.screenRegion().getByRole(kind, { name: exactName(name) });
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
   * Scoped to the row identified by the business value the scenario names
   * (exact title cell, `listRowContaining`), so a control which exists once per
   * row can never resolve to "some row" and an action rendered outside the row
   * — in the toolbar or an aside — never satisfies it (#1690 review, finding 1).
   * The vocabulary is validated at runtime: an unknown action is a typo in a
   * feature file, reported as one rather than as a locator silently matching
   * nothing.
   *
   * Which control opens a record is a fact of the pinned components:
   *
   * - `show` / `edit`: react-admin 5.15's `ShowButton` and `EditButton`
   *   (`ra-ui-materialui/src/button/`) render `component={LinkBase}` — an `<a>`
   *   whose `aria-label` is exactly the translated action word. The accessible
   *   role is therefore `link`, never `button`; a `<button>` of that name is
   *   the wrong control and must not resolve.
   * - `select`: the metadata explorer opens no record screen — its row is one
   *   MUI `ListItemButton` (role `button`) which selects the record for the
   *   coverage map, named after the content of the row. Matching that name
   *   against the record value is a name match on the control the application
   *   itself names; the coverage chips are spans and the row's own show/edit
   *   actions are links, so neither can answer this lookup.
   */
  rowAction(shape: ListShape, text: string, opens: string): Locator {
    if (!(ROW_ACTIONS as readonly string[]).includes(opens))
      throw new Error(`unknown row action "${opens}" — known: ${ROW_ACTIONS.join(", ")}`);
    const row = this.listRowContaining(shape, text);
    return opens === "select"
      ? row.getByRole("button", { name: text })
      : row.getByRole("link", { name: exactName(opens) });
  }

  /**
   * The dialog the app opened for one action of one record, identified by its
   * own accessible title.
   *
   * The create and edit dialogs of `jsonapi/components/ListWithDialogs.tsx`
   * title themselves "<action> <identity>" — the create dialog names the
   * resource label, the edit dialog the record representation — and
   * `components/Dialog/DialogHeader.tsx` adds its close button inside the
   * title, so the accessible name begins with the localized action word and
   * contains the identity the scenario names. Matching that name is the strict
   * scoping: a dialog which names another record, or no record at all, is not
   * the intended one, and two open dialogs of the same name are Playwright's
   * strict-mode error rather than a silent pick. MUI portals dialogs to the
   * end of `<body>`, so the lookup is page-scoped by role — the scoping that
   * matters is the name (#1690 review, finding 2).
   */
  dialogFor(action: string, identity: string): Locator {
    if (!(DIALOG_ACTIONS as readonly string[]).includes(action))
      throw new Error(`unknown dialog action "${action}" — known: ${DIALOG_ACTIONS.join(", ")}`);
    return this.page.getByRole("dialog", {
      name: new RegExp(`^${escapeRegExp(action)}\\b[\\s\\S]*${escapeRegExp(identity)}`, "i"),
    });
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
