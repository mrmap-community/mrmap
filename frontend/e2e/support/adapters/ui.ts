import { expect, type Locator, type Page } from "@playwright/test";

import type { ListShape, ResourceScreen } from "../paths";

// The UI adapter (#1688): the only place of the Gherkin layer that knows how the
// SPA renders. Steps call these methods; a step that reaches for a CSS selector
// is a failed review. When the UI changes, exactly this module changes.
//
// Every locator here is a react-admin contract: role based (`getByRole`) or the
// accessible text of a field label — not a generated class name. The exceptions
// are the documented ones of the #1688 *Selector policy* and each names itself
// at the method. They are all literal classes or ids of the *pinned* components,
// i.e. DOM contracts of the app rather than styling: `RaList-main` of `ListView`
// (the region of a list), `RaDatagrid-tbody` of `DatagridBody` and
// `column-<source>` of `DatagridRow` (the rows of a datagrid and the cell of a
// field), the `dataset-result-<pk>` anchor `ExplorerView` gives its own result
// rows, the `MuiTypography-subtitle1` title element `ExplorerView` renders in
// the row's `ListItemButton` (`explorerRowContaining`), the `Mui-selected` state
// class which is the only rendered fact of an explorer row's selection
// (`explorerRowSelected`), the element a dialog's `aria-labelledby` names
// (`dialogFor`), an ARIA reference rather than a class, the password input
// of react-admin's `LoginForm` (`loginForm`), whose field labels are translated
// and therefore name nothing a scenario may carry, and the
// `RaSimpleShowLayout-row` `SimpleShowLayout` gives each of its fields beside the
// `RaLabeled-label` element `Labeled` renders for it (`fieldValueRow`, which
// pairs a field with its value).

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

/**
 * An accessible name which *begins* with the business value the scenario names,
 * on a word boundary. The metadata explorer names the selecting `ListItemButton`
 * of a result after the whole content of its row — title, abstract, coverage
 * chip, date — so the title is the beginning of that name. The row itself is
 * identified by its title element (`explorerRowContaining`); this keeps the
 * select on the row's own selecting control (#1690 review, finding 1).
 */
const beginsWithName = (name: string) => new RegExp(`^${escapeRegExp(name)}(?:\\s|$)`, "i");

/** A column `source` is mapping content, never step content: a name which is
 *  not a single class token is a broken table row, reported as one. */
const columnClass = (source: string) => {
  if (!/^[A-Za-z0-9_-]+$/.test(source))
    throw new Error(`"${source}" is not a column source — expected a single class token`);
  return `column-${source}`;
};

/** The business row actions a step may name; anything else is a typo. */
const ROW_ACTIONS = ["show", "edit", "select"] as const;

/** The dialog actions a step may name; anything else is a typo. */
const DIALOG_ACTIONS = ["create", "edit", "delete"] as const;

/** The record-action notifications of the grammar (#1692) — the words of the
 * created / deleted messages of the pinned `ra-language-english`. */
export const NOTIFICATION_WORDS = ["created", "deleted"] as const;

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
   * list, inside the region of the list (`listRegion()`), and nothing else:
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
    return this.listRegion().locator("tbody.RaDatagrid-tbody > tr");
  }

  /** Documented exception (explorer rows): the app's own result-row anchor. */
  explorerRows(): Locator {
    return this.listRegion().locator("[id^='dataset-result-']");
  }

  /**
   * A datagrid row whose *title cell* carries exactly `text` — the record a
   * scenario names.
   *
   * `DatagridRow` gives every cell the class `column-<source>` of the field it
   * renders, so the lookup names the cell of the column the resource shows its
   * title in (`titleSource` of the mapping) and not "any descendant of any
   * row": a row whose abstract happens to equal another record's title, and a
   * title which is the prefix of another ("WMS1" beside "WMS10"), must not
   * identify the wrong row (#1690 review, finding 1). An exact match lands on
   * the element the field renders inside that cell, never on a sentence which
   * merely contains the value.
   */
  rowContaining(text: string, source: string): Locator {
    return this.datagridRows().filter({
      has: this.page.locator(`td.${columnClass(source)}`).getByText(exactName(text)),
    });
  }

  /**
   * An explorer result row whose *title element* carries exactly `text`.
   *
   * `ExplorerView` renders the title as a `Typography variant="subtitle1"`
   * inside the row's selecting `ListItemButton`, before the abstract, the
   * coverage chip and the date. Matching that one element by exact text is
   * what singles the row out (#1690 review): the button name of the row is
   * its whole content, so a name prefix combined with an exact text anywhere
   * in the row lets a row titled "WMS1 Ost" whose abstract reads "WMS1"
   * answer "WMS1" — its name begins with the value and the row holds the
   * value exactly, yet its title is neither. The abstract is a
   * `MuiTypography-body2` element and cannot answer a title lookup.
   *
   * Documented exception (explorer title): `MuiTypography-subtitle1` is the
   * literal class of the pinned MUI `Typography` which `ExplorerView` gives
   * the title, scoped to the `ListItemButton` it renders inside.
   */
  explorerRowContaining(text: string): Locator {
    return this.explorerRows().filter({
      has: this.page.locator(".MuiListItemButton-root .MuiTypography-subtitle1", {
        hasText: exactName(text),
      }),
    });
  }

  /** A row of the screen's shape whose title carries `text`. */
  listRowContaining(screen: ResourceScreen, text: string): Locator {
    return screen.shape === "explorer"
      ? this.explorerRowContaining(text)
      : this.rowContaining(text, screen.titleSource);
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
   * The content region of a screen: the `<main>` react-admin's `Layout.tsx`
   * renders, which holds the screen and excludes the app bar.
   *
   * Not the page: a region a screen does not have must fail the step, not widen
   * to the whole document.
   */
  screenRegion(): Locator {
    return this.page.getByRole("main");
  }

  /**
   * The region of one list: `ListView` renders `RaList-main` around the toolbar
   * above the records, the card which holds them and the pagination, and mounts
   * the aside of the screen *beside* it — so the changelog table of an aside, or
   * any other table a screen puts next to its list, can never answer a lookup
   * which is about the list (#1690 review, finding 1).
   *
   * Documented exception (list region): `RaList-main` (`ListView.tsx`) is a
   * literal class of the pinned react-admin and the only rendered fact which
   * divides the list from the aside of the same screen.
   *
   * A list-level control belongs here and never inside `listRows()`: the
   * toolbar of a list — `EXPORT`, `ADD FILTER`, the search box — renders above
   * the table, so a lookup inside the rows cannot reach it (#1690 review,
   * finding 2). Records go the other way: only through `listRows()` /
   * `listRowContaining()`, which name the row element of the screen's shape.
   */
  listRegion(): Locator {
    return this.screenRegion().locator(".RaList-main");
  }

  /**
   * A list-level control of the screen's list region — strict and auto-waiting.
   * The name is the label the scenario observes in the current language,
   * matched exactly ("export" beside "Exportieren", never one for the other).
   */
  listControl(kind: "button", name: string): Locator {
    return this.listRegion().getByRole(kind, { name: exactName(name) });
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
   *   coverage map, named after the content of the row. The row is identified
   *   by its title element (`explorerRowContaining`); matching the control's
   *   name against the record value (`beginsWithName`) keeps the lookup on that
   *   selecting control — the coverage chips are spans and the row's own
   *   show/edit actions are links, so neither can answer this lookup either.
   */
  rowAction(screen: ResourceScreen, text: string, opens: string): Locator {
    if (!(ROW_ACTIONS as readonly string[]).includes(opens))
      throw new Error(`unknown row action "${opens}" — known: ${ROW_ACTIONS.join(", ")}`);
    const row = this.listRowContaining(screen, text);
    return opens === "select"
      ? row.getByRole("button", { name: beginsWithName(text) })
      : row.getByRole("link", { name: exactName(opens) });
  }

  /**
   * The dialog the app opened for one action of one record, identified by the
   * exact text of its own title.
   *
   * The create and edit dialogs of `jsonapi/components/ListWithDialogs.tsx`
   * title themselves "<action> <identity>" — the create dialog names the
   * resource label, the edit dialog the record representation — and
   * `components/Dialog/DialogHeader.tsx` renders that text in the element the
   * dialog's `aria-labelledby` names, beside its close button. The exact text
   * is matched on *that element alone*: matching any descendant would let a
   * dialog headed "Edit WMS10" whose body reads "Edit WMS1" answer "WMS1",
   * and matching the dialog's accessible name would pull the close control's
   * label into the match. Anchoring both ends keeps a dialog of a longer-named
   * record out of it: "Edit WMS10" is not the dialog of "WMS1", and no
   * arbitrary suffix of the identity is accepted (#1690 review, finding 2). A
   * dialog which names another record, or no record at all, is not the
   * intended one, and two open dialogs of the same title are Playwright's
   * strict-mode error rather than a silent pick. MUI portals dialogs to the
   * end of `<body>`, so the lookup is page-scoped by role — the scoping that
   * matters is the title.
   */
  dialogFor(action: string, identity: string): Locator {
    if (!(DIALOG_ACTIONS as readonly string[]).includes(action))
      throw new Error(`unknown dialog action "${action}" — known: ${DIALOG_ACTIONS.join(", ")}`);
    return this.page.getByRole("dialog").filter({
      has: this.page.locator("xpath=./*[@id = ../@aria-labelledby]", {
        hasText: exactName(`${action} ${identity}`),
      }),
    });
  }

  /**
   * The input of `label` inside the dialog of a record (#1692), or of the
   * create dialog when no record is named.
   *
   * Scoped to the dialog on purpose: the list behind a `ListWithDialogs`
   * dialog renders a filter form whose fields carry the same labels, and a
   * page-wide lookup would answer two controls at once. The label is the
   * react-admin input label — the humanized source of the field, observed in
   * the browser rather than copied — so a step names the field the app shows
   * and a label the app never renders fails as a strict-mode violation naming
   * the control, not as a field silently left empty.
   */
  dialogField(action: string, identity: string, label: string): Locator {
    return this.dialogFor(action, identity).getByLabel(label);
  }

  /**
   * The dialog input which the form itself has marked invalid (#1692). A
   * react-hook-form required field renders `aria-invalid="true"` on its input
   * after a rejected submit, which is the browser-side fact a "the form marks
   * the field invalid" step asserts — asserted *first*, before the step looks
   * at the response log, because the mark is what keeps the submit from
   * firing a request at all.
   */
  invalidDialogField(action: string, identity: string, label: string): Locator {
    return this.dialogField(action, identity, label).and(this.page.locator('[aria-invalid="true"]'));
  }

  /**
   * A button of the dialog — its save or its delete (`ListWithDialogs.tsx`
   * renders `SaveButton` and, on edit, `DeleteButton` in the dialog actions).
   * Matched by role inside the dialog only, so a same-named control of the
   * list below can never be clicked instead of the dialog's own.
   */
  dialogButton(action: string, identity: string, name: string): Locator {
    return this.dialogFor(action, identity).getByRole("button", { name: new RegExp(escapeRegExp(name), "i") });
  }

  /**
   * The success notification of a record action (#1692) — react-admin's
   * Snackbar renders its notifications as `MuiAlert`, and the created /
   * deleted messages of the pinned `ra-language-english` say exactly those
   * words. Word-matched rather than whole-sentence: the sentence around the
   * word belongs to upstream, and the harness must not break when upstream
   * rephrases it.
   */
  successNotification(word: string): Locator {
    if (!(NOTIFICATION_WORDS as readonly string[]).includes(word))
      throw new Error(`unknown notification word "${word}" — known: ${NOTIFICATION_WORDS.join(", ")}`);
    return this.page.locator(".MuiAlert-root").filter({ hasText: new RegExp(word, "i") });
  }

  /** Wait until the dialog of a record is the thing the scenario is looking at. */
  async awaitDialog(action: string, identity: string) {
    await expect(this.dialogFor(action, identity)).toBeVisible({ timeout: 30_000 });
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

  /**
   * The row in which the screen shows one field of the shown record together
   * with `value` — the association a step asserts about a field, which the two
   * text lookups `seesText(field)` and `seesText(value)` cannot make: they are
   * satisfied by any screen that renders both strings anywhere, so a record
   * titled "Beta" whose abstract is "Alpha" answers a step naming Title="Alpha"
   * (#1691 review). Both halves of the claim are therefore decided by one
   * element, and the only element holding a field and its value together is the
   * row `SimpleShowLayout` builds around each of its children.
   *
   * Documented exception (show field row): the row is the class
   * `SimpleShowLayout` gives the `Labeled` it wraps each field in
   * (`RaSimpleShowLayout-row`) and its label is the element `Labeled` renders
   * for the field (`RaLabeled-label`) — both literal classes of the pinned
   * components, like the exceptions named at the top. `Labeled` puts no class of
   * its own on its root, so the row class is the only anchor the pair has, and a
   * field which brings its own `Labeled` — `RecordFields` and `ServiceDetailsCard`
   * do — nests the label one level deeper, which is why the label is looked for
   * *inside* the row rather than as its direct child.
   *
   * The label decides *which* row and is matched exactly: the row of a longer
   * label is not the row of the field the step names. The value is matched in a
   * descendant of that row which neither is the label nor contains it — a value
   * read out of the label itself, or out of an element whose text is the label
   * beside the answer, is the label being read back, not an answer the record
   * gave.
   *
   * Scoped to `screenRegion()`: a show screen renders exactly one record, so the
   * rows of the screen are the rows of that record, and a same-labelled row of
   * the chrome around it never answers. A field which renders twice answers its
   * own count for `seesFieldValue` to report — nothing here picks one with
   * `first()`.
   */
  fieldValueRow(field: string, value: string): Locator {
    const label = ".RaLabeled-label";
    return this.screenRegion()
      .locator(".RaSimpleShowLayout-row")
      .filter({ has: this.page.locator(label, { hasText: exactName(field) }) })
      .filter({
        has: this.page.locator(`*:not(${label}):not(:has(${label}))`, {
          hasText: exactName(value),
        }),
      });
  }

  /**
   * The assertion of one field/value pair: exactly one row of the show layout
   * answers it. The message and the render deadline stay with the rendering rule
   * they belong to, so the step which asks for the pair names neither a selector
   * nor a timeout — the same shape as `seesText`.
   */
  async seesFieldValue(field: string, value: string) {
    await expect(
      this.fieldValueRow(field, value),
      `the screen shows no value "${value}" of the field "${field}"`,
    ).toHaveCount(1, { timeout: 30_000 });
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

  /**
   * The credential form of the login screen.
   *
   * Documented exception (login form): the accessible names of its fields are
   * translated, so no name may identify the form for a scenario. `LoginPage.tsx`
   * renders react-admin's `LoginForm`, which is the only `<form>` of the SPA
   * holding a password input — the element the credential fields belong to is
   * therefore the locale independent rendered fact that the login screen
   * answered, which is what the axe audit of that state needs to wait for
   * (#1875 review, P1).
   */
  loginForm(): Locator {
    return this.page.locator('form:has(input[type="password"])');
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

  /**
   * The Leaflet surfaces of #947, migrated to the Gherkin layer in #1695.
   *
   * Documented exception (map): Leaflet renders no roles and no accessible
   * names for its container and its zoom controls, so the library's class
   * names are the only locale-independent rendered facts of a map. They live
   * here, inside the adapter — no feature file and no step names them, the
   * same policy that admits the `MuiAlert-root` class of the notifications.
   */
  async seesMap() {
    await expect(
      this.page.locator(".leaflet-container").first(),
      "no map was rendered",
    ).toBeVisible({ timeout: 30_000 });
  }

  /** The zoom control of the map, pressed `times` in one direction. */
  async zoomMap(direction: "in" | "out", times: number) {
    const control = this.page
      .locator(direction === "in" ? ".leaflet-control-zoom-in" : ".leaflet-control-zoom-out")
      .first();
    for (let press = 0; press < times; press += 1) await control.click();
  }

  /** The coverage legend the map of the mixed geometries answers with. */
  async seesCoverageLegend() {
    await expect(
      this.page.getByText(/datasets on this page/i).first(),
      "the map shows no coverage legend",
    ).toBeVisible();
  }

  /** The list/split/map toggle of the explorer header (#1695). */
  toggleMapView() {
    return this.clickButton("MAP");
  }

  /** The area query of the service explorer's map. */
  searchThisArea() {
    return this.clickButton("SEARCH THIS AREA");
  }

  /** The rendered text of the page — what the order of the record cards reads. */
  bodyText(): Promise<string> {
    return this.page.evaluate(() => document.body.innerText);
  }
}
