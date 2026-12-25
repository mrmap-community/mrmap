import { test, expect } from "../support/fixtures";
import { RESOURCE_SCREEN, type ResourceScreen } from "../support/paths";

// The selector contract of #1690 and #1691, isolated from the application.
//
// What these tests prove is the *failure* behaviour of the adapter, which the
// seeded SPA cannot show while its screens are healthy: a control that is
// absent, of the wrong accessible role, of another row, outside the region of
// the list, of another record, or a value which sits under the label of another
// field must be red — never a pass, never a silent pick. Each case is driven
// against DOM shaped like the output of the pinned
// components the adapter is written against (`ListView`'s `RaList-main`,
// `DatagridBody`'s `<tbody class="RaDatagrid-tbody">` and the `column-<source>`
// cells of `DatagridRow`, the `<a>` with the action's `aria-label` that
// react-admin 5.15's `ShowButton`/`EditButton` render through `LinkBase`, the
// explorer's `ListItemButton` with its `MuiTypography-subtitle1` title and its
// `Mui-selected` state, the `ListWithDialogs` dialog whose `aria-labelledby`
// names the title of `DialogHeader`, and the `RaSimpleShowLayout-row` of
// `SimpleShowLayout` with the `RaLabeled-label` of `Labeled` which carries the
// field of an asserted value pair) — and no
// assertion here runs against MrMap.
//
// The happy paths of these same locators are not duplicated here: they are the
// scenarios of `features/resource-screens.feature`, which run them against the
// built SPA and the seeded database. A mock may prove a failure mode, it must
// not stand in for proof that the real screen works (#1690 review, finding 5).
//
// The short timeouts below are not waits: they are how fast a red is *expected*
// to arrive so that the test can assert it. No step of the Gherkin layer passes
// a timeout.

/** One datagrid row as `DatagridRow` renders it: one `column-<source>` cell per
 *  field and the show/edit links of `ShowButton`/`EditButton` (role link,
 *  `aria-label` of the translated action word) in the actions cell. */
const row = (title: string, pk: string, abstract = "A seeded service") => `
  <tr class="RaDatagrid-row">
    <td class="column-title RaDatagrid-rowCell"><span>${title}</span></td>
    <td class="column-abstract RaDatagrid-rowCell"><span>${abstract}</span></td>
    <td class="column-id RaDatagrid-rowCell"><span>${pk}</span></td>
    <td class="column-undefined RaDatagrid-rowCell">
      <a href="/WebMapService/${pk}/show" aria-label="Show"><span>Show</span></a>
      <a href="/WebMapService/${pk}/edit" aria-label="Edit"><span>Edit</span></a>
    </td>
  </tr>`;

/** A term row: the generic list of a resource which declares no columns renders
 *  the schema's `stringRepresentation` and `id` beside its actions. */
const termRow = (name: string, pk: string) => `
  <tr class="RaDatagrid-row">
    <td class="column-stringRepresentation RaDatagrid-rowCell"><span>${name}</span></td>
    <td class="column-id RaDatagrid-rowCell"><span>${pk}</span></td>
    <td class="column-undefined RaDatagrid-rowCell">
      <a href="/Keyword/${pk}/edit" aria-label="Edit"><span>Edit</span></a>
    </td>
  </tr>`;

/**
 * The list screen as `ListView` renders it: `RaList-main` holds the toolbar
 * above the card with the records, and the aside of the screen is its
 * *sibling* — which is what keeps a table of the aside out of the list.
 */
const screen = (rows: string, toolbar = "", aside = "") => `<!doctype html><html><body>
  <header><button>english</button></header>
  <main class="RaLayout-contentWithSidebar">
    <nav><a href="/WebMapService">WMS</a></nav>
    <div id="main-content" class="RaLayout-content">
      <div class="RaList-root list-page">
        <div class="RaList-main">
          <div class="RaList-actions"><div role="toolbar"><button>EXPORT</button>${toolbar}</div></div>
          <div class="MuiCard-root RaList-content">
            <table class="RaDatagrid-table"><tbody class="datagrid-body RaDatagrid-tbody">${rows}</tbody></table>
          </div>
        </div>
        ${aside}
      </div>
    </div>
  </main>
</body></html>`;

/** The same screen while the list request is still in flight: `DatagridLoading`
 *  renders an unclassed `<tbody>` of placeholder rows. */
const loadingScreen = (rows: string) =>
  screen(rows).replace('class="datagrid-body RaDatagrid-tbody"', "");

/** One explorer result as `ExplorerView.tsx` renders it: the app's own
 *  `dataset-result-<pk>` anchor, the selecting `ListItemButton` (role button,
 *  named after the row content) holding the title as its `subtitle1`
 *  `Typography` element and the abstract as `body2`, and the row's show/edit
 *  links. */
const explorerRow = (pk: string, title: string, abstract: string, selected = false) => `
  <li id="dataset-result-${pk}">
    <div role="button" class="MuiButtonBase-root MuiListItemButton-root${selected ? " Mui-selected" : ""}">
      <p class="MuiTypography-root MuiTypography-subtitle1">${title}</p><p class="MuiTypography-root MuiTypography-body2">${abstract}</p><span><span>Has coverage</span></span>
    </div>
    <input type="checkbox" aria-label="Select this record" />
    <a href="/DatasetMetadataRecord/${pk}/show" aria-label="Show"></a>
    <a href="/DatasetMetadataRecord/${pk}/edit" aria-label="Edit"></a>
  </li>`;

const explorerScreen = (rows: string) => `<!doctype html><html><body>
  <header><button>english</button></header>
  <main class="RaLayout-contentWithSidebar">
    <div id="main-content" class="RaLayout-content">
      <div class="RaList-root list-page">
        <div class="RaList-main"><ul>${rows}</ul></div>
      </div>
    </div>
  </main>
</body></html>`;

/** One dialog as `ListWithDialogs` + `DialogHeader` render it: `aria-labelledby`
 *  names the title element, which carries the title text *and* the close
 *  button — the close control's label is therefore never part of the match. */
const dialog = (id: string, title: string, body = "") => `
  <div role="dialog" aria-labelledby="${id}-title">
    <div class="MuiDialogTitle-root" id="${id}-title"><span>${title}</span><button aria-label="Close"></button></div>
    <div>${body}</div>
  </div>`;

/**
 * One field of a show screen as `SimpleShowLayout` + `Labeled` render it: the row
 * class of `SimpleShowLayout` on the element which holds the label `Labeled`
 * renders for the field (`RaLabeled-label`) beside the element which holds the
 * record's answer. Only the two classes the adapter is written against are
 * reproduced; the `Mui*` classes around them are the ones MUI puts on a styled
 * `Stack` and a `Typography` and carry no meaning for the pair.
 */
const fieldRow = (field: string, value: string) => `
  <div class="MuiStack-root RaSimpleShowLayout-row">
    <span class="MuiTypography-root MuiTypography-body2 RaLabeled-label">${field}</span>
    <span class="MuiTypography-root MuiTypography-body2"><span>${value}</span></span>
  </div>`;

/** The same row for a field which brings its own `Labeled` — what `RecordFields`
 *  and `ServiceDetailsCard` hand to `SimpleShowLayout`: the outer `Labeled` of the
 *  row skips its own label for such a child, so the label of the field sits two
 *  levels below the row instead of beside the value (#1691 review). */
const nestedFieldRow = (field: string, value: string) => `
  <div class="MuiStack-root RaSimpleShowLayout-row">
    <div class="MuiStack-root"><div class="MuiStack-root">
      <span class="MuiTypography-root MuiTypography-body2 RaLabeled-label">${field}</span>
      <span class="MuiTypography-root MuiTypography-body2"><span>${value}</span></span>
    </div></div>
  </div>`;

/** A show screen: the rows inside `<main>`, which is the region the adapter
 *  looks in, and — as `outside` — rows of the chrome around it, which must never
 *  answer for the shown record. */
const showScreen = (rows: string, outside = "") => `<!doctype html><html><body>
  <header>${outside}</header>
  <main class="RaLayout-contentWithSidebar">
    <div id="main-content" class="RaLayout-content">
      <div class="RaSimpleShowLayout-root">${rows}</div>
    </div>
  </main>
</body></html>`;

const wms = RESOURCE_SCREEN.wms;
const keyword = RESOURCE_SCREEN.keyword;
const dataset = RESOURCE_SCREEN.dataset;

/** The three probes of `features/selector-negatives.feature`, as the mapping
 *  and the seeded values the scenarios name them with. */
const PROBES: { screen: ResourceScreen; value: string; action: string; dom: string }[] = [
  { screen: wms, value: "WMS1", action: "show", dom: screen(row("WMS1", "pk-a")) },
  { screen: keyword, value: "meteorology", action: "edit", dom: screen(termRow("meteorology", "pk-k")) },
  {
    screen: dataset,
    value: "Niederschlag an RBSN Stationen",
    action: "select",
    dom: explorerScreen(explorerRow("pk-1", "Niederschlag an RBSN Stationen", "Regenmesswerte der Stationen")),
  },
];

test("an absent control is red and names the control", async ({ world }) => {
  // The failure #1690 must not have: a control which is not there reading as
  // satisfied. The adapter's row locator resolves to nothing, so the native
  // assertion fails — with the resource's own message.
  await world.page.setContent(loadingScreen(row("WMS1", "pk-a")));
  const missing = world.ui.rowAction(wms, "WMS1", "show");
  let failure = "";
  try {
    await expect(missing, "the wms record WMS1 offers no show action").toBeVisible({ timeout: 1_500 });
  } catch (error) {
    failure = (error as Error).message;
  }
  expect(failure, "an absent control passed the assertion").toContain("offers no show action");
  // and the row of the loading skeleton is not a row: the documented exception
  // of `datagridRows()` separates "the backend answered" from "the page started".
  await expect(world.ui.listRows("datagrid")).toHaveCount(0);
});

test("a deliberate negative probe is red because the same locator finds the control", async ({ world }) => {
  // The hole #1690 review, finding 4: `… is missing` asserts `toHaveCount(0)` of
  // the very locator `… offers the … action` asserts, so a broken locator which
  // matches nothing would turn the deliberate failure green. Against the DOM of
  // a healthy screen every probe's locator resolves to exactly one control — the
  // absence assertion of the probe therefore cannot pass while the screen is
  // healthy, and the tier of `npm run bdd:demonstrate` stays red.
  for (const probe of PROBES) {
    await world.page.setContent(probe.dom);
    const action = world.ui.rowAction(probe.screen, probe.value, probe.action);
    await expect(action, `the ${probe.action} of "${probe.value}" is not located`).toHaveCount(1);
    let failure = "";
    try {
      await expect(action, `the ${probe.screen.screen} record unexpectedly offers "${probe.action}"`)
        .toHaveCount(0, { timeout: 1_500 });
    } catch (error) {
      failure = (error as Error).message;
    }
    expect(failure, `the negative probe of ${probe.action} passed on a healthy screen`).toContain(
      `unexpectedly offers "${probe.action}"`,
    );
  }
});

test("a control of the wrong accessible role is not the row action", async ({ world }) => {
  // The pinned `ShowButton`/`EditButton` are links (`component={LinkBase}`),
  // so a `<button>` of the same name is a different control and must not
  // satisfy the step — a button-or-link fallback would hide a screen which
  // stopped rendering the react-admin row action (#1690 review, finding 1).
  await world.page.setContent(
    screen('<tr><td class="column-title RaDatagrid-rowCell"><span>WMS1</span></td><td><button aria-label="Show">show</button></td></tr>')
  );
  await expect(world.ui.listRowContaining(wms, "WMS1")).toHaveCount(1);
  await expect(world.ui.rowAction(wms, "WMS1", "show")).toHaveCount(0);
});

test("a prefix of another title does not identify the record", async ({ world }) => {
  // "WMS1" beside "WMS10": a `hasText` across the row matches both, so the
  // action of WMS1 would be ambiguous or wrong. The exact title cell resolves
  // exactly the one row the scenario named.
  await world.page.setContent(screen(row("WMS1", "pk-a") + row("WMS10", "pk-b")));
  await expect(world.ui.listRowContaining(wms, "WMS1")).toHaveCount(1);
  const action = world.ui.rowAction(wms, "WMS1", "show");
  await expect(action).toHaveCount(1);
  await expect(action).toHaveAttribute("href", "/WebMapService/pk-a/show");
});

test("a title mentioned in another row's abstract does not identify that row", async ({ world }) => {
  // The abstract of one record quoting another's title must not move the action
  // lookup into the quoting row — not even when the abstract is *exactly* the
  // sought title, which is what a `getByText` over any descendant of the row
  // would have accepted (#1690 review, finding 1).
  await world.page.setContent(
    screen(row("Klimadatensatz", "pk-a", "WMS1") + row("WMS1", "pk-b"))
  );
  await expect(world.ui.listRowContaining(wms, "WMS1")).toHaveCount(1);
  await expect(world.ui.rowAction(wms, "WMS1", "show")).toHaveAttribute("href", "/WebMapService/pk-b/show");
});

test("a duplicate name is reported, never silently picked", async ({ world }) => {
  // Two rows carry the same title, so the record is no longer identified by
  // it. The step's "exactly one named row" assertion fails on the count, and
  // an action click through the duplicate is Playwright's strict-mode error —
  // the adapter has no `first()` which could hide the ambiguity.
  await world.page.setContent(screen(row("WMS1", "pk-a") + row("WMS1", "pk-b")));
  await expect(world.ui.listRowContaining(wms, "WMS1"), "a duplicate name must not read as one row").toHaveCount(2);
  await expect(world.ui.rowAction(wms, "WMS1", "show").click()).rejects.toThrow(/strict mode violation/i);
});

test("two equal-name rows do not open the one which happens to render the action", async ({ world }) => {
  // The case the review names: only one of the two rows of the same title
  // renders the requested action, so the action locator alone resolves to one
  // control — of the wrong record. The "exactly one intended row" assertion of
  // the open-record step is what stops it before the click (#1690 review,
  // finding 1).
  await world.page.setContent(screen(
    '<tr class="RaDatagrid-row"><td class="column-title RaDatagrid-rowCell"><span>WMS1</span></td></tr>'
    + row("WMS1", "pk-b")
  ));
  await expect(world.ui.rowAction(wms, "WMS1", "show"), "the lone action must not read as an identified record")
    .toHaveCount(1);
  await expect(world.ui.listRowContaining(wms, "WMS1"), "the open-record step must reject the duplicate row")
    .toHaveCount(2);
});

test("a row of another region is not a row of the list", async ({ world }) => {
  // The aside of a list screen is a sibling of `RaList-main` and holds tables of
  // its own — the changelog card of every resource list, for one. A row there
  // is never a record of the list, and the lookup never widens out of the
  // region to find one (#1690 review, finding 1).
  const aside = '<div class="aside"><table><tbody class="datagrid-body RaDatagrid-tbody">'
    + row("WMS1", "pk-aside") + "</tbody></table></div>";
  await world.page.setContent(screen(row("Other", "pk-a"), "", aside));
  await expect(world.page.locator("tbody.RaDatagrid-tbody > tr"), "the aside row is in the document")
    .toHaveCount(2);
  await expect(world.ui.listRows("datagrid"), "a row of the aside is not a row of the list").toHaveCount(1);
  await expect(world.ui.listRowContaining(wms, "WMS1")).toHaveCount(0);
  await expect(world.ui.listRowContaining(wms, "Other")).toHaveCount(1);
});

test("an action outside the row does not satisfy the record", async ({ world }) => {
  // A stray show link in the toolbar is not the record's action: the lookup is
  // row-scoped and never widens to the region or the page (#1690 review,
  // finding 1).
  await world.page.setContent(
    screen('<tr><td class="column-title RaDatagrid-rowCell"><span>WMS1</span></td><td><a href="/WebMapService/pk-a/edit" aria-label="Edit"></a></td></tr>',
      '<a href="/WebMapService/pk-a/show" aria-label="Show">stray</a>')
  );
  await expect(world.ui.listRowContaining(wms, "WMS1")).toHaveCount(1);
  await expect(world.ui.rowAction(wms, "WMS1", "show")).toHaveCount(0);
});

test("a list-level control is found in the list region and not on the page", async ({ world }) => {
  // `EXPORT` belongs to the toolbar of the list; a same-named control of the
  // menu or of the app bar is not it, and a screen without the region answers
  // nothing rather than falling back to the document (#1690 review, finding 2).
  await world.page.setContent(screen(row("WMS1", "pk-a")));
  await expect(world.ui.listControl("button", "export")).toHaveCount(1);
  await expect(world.ui.listControl("button", "EXPORT!")).toHaveCount(0);
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar"><button>EXPORT</button></main>
  </body></html>`);
  await expect(world.ui.listControl("button", "export"), "no list region means no list control")
    .toHaveCount(0);
});

test("a control which renders late is waited for, not missed", async ({ world }) => {
  // The race of finding 1: an immediate `count()` of a DOM which has not
  // rendered answers zero and reads as "the control does not exist". A native
  // locator waits, so the action succeeds once the list arrives — no sleep, no
  // retry loop of ours.
  await world.page.setContent(loadingScreen(row("WMS1", "pk-a")));
  await world.page.evaluate(() => {
    window.setTimeout(() => {
      document.querySelector("tbody")!.className = "datagrid-body RaDatagrid-tbody";
    }, 800);
  });
  await expect(world.ui.rowAction(wms, "WMS1", "show")).toBeVisible();
});

test("the explorer select is the row's own button and its selection is observed", async ({ world }) => {
  // The explorer's row action selects the record for the coverage map: the
  // row's `ListItemButton`, not the row's show/edit links and not a button of
  // another row whose abstract quotes the title. The selected state is the
  // class the application itself puts on that button.
  await world.page.setContent(explorerScreen(
    explorerRow("pk-1", "Niederschlag an RBSN Stationen", "Regenmesswerte der Stationen")
    + explorerRow("pk-2", "Andere Platte", "Niederschlag an RBSN Stationen")
    + explorerRow("pk-3", "Niederschlag an RBSN Stationen Ost", "Regenmesswerte")
  ));
  const select = world.ui.rowAction(dataset, "Niederschlag an RBSN Stationen", "select");
  await expect(select, "the abstract of one row and the prefix of another title must not answer")
    .toHaveCount(1);
  expect(
    await select.evaluate((el) => el.closest("li")?.id),
    "the select resolved to a button of another row"
  ).toBe("dataset-result-pk-1");
  await expect(world.ui.explorerRowSelected("Niederschlag an RBSN Stationen")).toHaveCount(0);
  await world.page.evaluate(() => {
    document.querySelector("#dataset-result-pk-1 [role=button]")!.classList.add("Mui-selected");
  });
  await expect(world.ui.explorerRowSelected("Niederschlag an RBSN Stationen")).toBeVisible();
});

test("an explorer row quoting the title in its abstract is not the record", async ({ world }) => {
  // The combined counterexample of #1690 review: this row satisfied *both* old
  // filters of `explorerRowContaining` for "WMS1" — its button name begins with
  // "WMS1" (the title is "WMS1 Ost") and the row holds the exact text "WMS1"
  // (the abstract). Only the title element decides: the row is titled
  // "WMS1 Ost", so the record "WMS1" is the other one.
  await world.page.setContent(explorerScreen(
    explorerRow("pk-1", "WMS1 Ost", "WMS1")
    + explorerRow("pk-2", "WMS1", "Regenmesswerte")
  ));
  await expect(world.ui.listRowContaining(dataset, "WMS1"), "the quoting row must not answer")
    .toHaveCount(1);
  const select = world.ui.rowAction(dataset, "WMS1", "select");
  await expect(select, "the select must resolve to the row titled WMS1").toHaveCount(1);
  expect(
    await select.evaluate((el) => el.closest("li")?.id),
    "the select resolved to a button of another row"
  ).toBe("dataset-result-pk-2");
  await expect(world.ui.listRowContaining(dataset, "WMS1 Ost"), "the prefix row keeps its own title")
    .toHaveCount(1);
});

test("the intended dialog is resolved by its title among several", async ({ world }) => {
  // Two dialogs at once — MUI portals both to the end of <body>, so they are
  // siblings. "a dialog is open" proves nothing about the intended target; the
  // title which names the action *and* the record does, and a dialog of another
  // record or of another action is not the intended one. The close button of
  // `DialogHeader` sits inside the title element and is never part of the match
  // (#1690 review, finding 2).
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar"></main>
    ${dialog("d1", "Edit meteorology", '<p>the record "meteorology" is being edited</p>')}
    ${dialog("d2", "Delete confirmation", "")}
  </body></html>`);
  await expect(world.ui.dialogFor("edit", "meteorology")).toHaveCount(1);
  await expect(world.ui.dialogFor("edit", "WMS1")).toHaveCount(0);
  await expect(world.ui.dialogFor("create", "Keyword")).toHaveCount(0);
  // the close control's accessible name is neither required nor accepted
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar"></main>
    <div role="dialog" aria-labelledby="d3-title"><div id="d3-title"><span>Edit meteorology</span><button aria-label="Schließen"></button></div></div>
  </body></html>`);
  await expect(world.ui.dialogFor("edit", "meteorology")).toHaveCount(1);
});

test("a dialog of a longer-named record is not the intended one", async ({ world }) => {
  // "Edit WMS10" is open and its body happens to read exactly "Edit WMS1": the
  // dialog of "WMS1" is not open, and neither the prefix of the heading nor
  // the exact text of the body may identify it — only the title element named
  // by `aria-labelledby` decides (#1690 review, finding 2). An unescaped
  // identity stays literal data too.
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar"></main>
    ${dialog("d1", "Edit WMS10", '<p>Edit WMS1</p>')}
    ${dialog("d2", "Delete confirmation", "")}
  </body></html>`);
  await expect(world.ui.dialogFor("edit", "WMS1"), "neither a prefix of the heading nor body text may match")
    .toHaveCount(0);
  await expect(world.ui.dialogFor("edit", "WMS10")).toHaveCount(1);
  await expect(world.ui.dialogFor("delete", "confirmation")).toHaveCount(1);
  // a regex character in the identity stays data: `confirm.mation` must not
  // reach the matcher as syntax and answer "confirmation" through the dot.
  await expect(world.ui.dialogFor("delete", "confirm.mation")).toHaveCount(0);
});

test("two dialogs of the same title are reported, never silently picked", async ({ world }) => {
  // The nested-dialog case: a second dialog above the intended one is
  // Playwright's strict-mode error, not a `first()` of ours (#1690 review,
  // finding 2).
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar"></main>
    ${dialog("d1", "Edit meteorology", '<button>save</button>')}
    ${dialog("d2", "Edit meteorology", '<button>save</button>')}
  </body></html>`);
  await expect(world.ui.dialogFor("edit", "meteorology")).toHaveCount(2);
  await expect(world.ui.dialogFor("edit", "meteorology").getByRole("button", { name: "save" }).click())
    .rejects.toThrow(/strict mode violation/i);
});

test("an action word outside the vocabulary is a typo, reported as one", async ({ world }) => {
  // Runtime validation of the limited vocabularies (#1690 review, finding 3):
  // a misnamed action fails loudly at the step, not as a locator which
  // silently matches nothing.
  await world.page.setContent(screen(row("WMS1", "pk-a")));
  expect(() => world.ui.rowAction(wms, "WMS1", "deletes")).toThrow(/unknown row action "deletes"/);
  expect(() => world.ui.rowAction(dataset, "WMS1", "drop")).toThrow(/unknown row action/);
  expect(() => world.ui.dialogFor("remove", "WMS1")).toThrow(/unknown dialog action "remove"/);
});

test("the pair of a field is answered by the row which holds label and value together", async ({ world }) => {
  // The defect #1691 review names: two independent text lookups on the screen
  // are satisfied by any record which renders both strings, so the swapped
  // record below — Title="Beta" beside Abstract="Alpha" — answered a table
  // naming Title="Alpha". One element has to hold the pair.
  await world.page.setContent(showScreen(fieldRow("Title", "Beta") + fieldRow("Abstract", "Alpha")));
  await expect(world.ui.fieldValueRow("Title", "Beta"), "the pairing the record shows").toHaveCount(1);
  await expect(world.ui.fieldValueRow("Abstract", "Alpha"), "the pairing the record shows").toHaveCount(1);
  await expect(
    world.ui.fieldValueRow("Title", "Alpha"),
    "the value of another field may not answer for Title",
  ).toHaveCount(0);
  await expect(
    world.ui.fieldValueRow("Abstract", "Beta"),
    "the value of another field may not answer for Abstract",
  ).toHaveCount(0);
});

test("neither half of a pair is read as a substring", async ({ world }) => {
  // A prefix of the label would move the pair into the row of a longer-named
  // field; a prefix of the value would let a shorter answer stand in for the
  // one the scenario names. Both are matched exactly, and a step word keeps
  // its regex characters as data (#1690 review, finding 3, same rule as the
  // names of controls).
  await world.page.setContent(
    showScreen(fieldRow("Title", "WMS1") + fieldRow("Metadata title", "WMS10")),
  );
  await expect(world.ui.fieldValueRow("Title", "WMS1")).toHaveCount(1);
  await expect(world.ui.fieldValueRow("Metadata title", "WMS10")).toHaveCount(1);
  await expect(world.ui.fieldValueRow("Title", "WMS"), "a prefix of the value").toHaveCount(0);
  await expect(world.ui.fieldValueRow("Metadata", "WMS10"), "a prefix of the field").toHaveCount(0);
  await expect(world.ui.fieldValueRow("Title", "WM.1"), "a step word is data, not a pattern").toHaveCount(0);
});

test("a field which brings its own Labeled answers its pair", async ({ world }) => {
  // `RecordFields` and `ServiceDetailsCard` hand `SimpleShowLayout` children
  // which are themselves a `Labeled`; the outer one skips its label for such a
  // child, so the label of the field is no direct child of the row. A locator
  // which required it to be would be red on the screens of the only consumer of
  // the step (#1691 review).
  await world.page.setContent(
    showScreen(nestedFieldRow("License", "CC0-1.0") + fieldRow("Title", "WMS1")),
  );
  await expect(world.ui.fieldValueRow("License", "CC0-1.0")).toHaveCount(1);
  await expect(
    world.ui.fieldValueRow("License", "WMS1"),
    "the value of the row beside it",
  ).toHaveCount(0);
});

test("the label does not read back as its own value's carrier", async ({ world }) => {
  // The only element of a row whose text is the label *and* the answer is a
  // container of both: accepting it would satisfy a pair whose value the record
  // never gave, the same way the two independent text lookups did.
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar">
      <div class="RaSimpleShowLayout-root">
        <div class="MuiStack-root RaSimpleShowLayout-row">
          <div class="MuiStack-root">
            <span class="MuiTypography-root RaLabeled-label">Title</span>
            <span class="MuiTypography-root">WMS1</span>
          </div>
        </div>
      </div>
    </main>
  </body></html>`);
  await expect(
    world.ui.fieldValueRow("Title", "WMS1"),
    "the value is the answer of the field, not text shared with its label",
  ).toHaveCount(1);
  await expect(world.ui.fieldValueRow("Title", "Title WMS1")).toHaveCount(0);
});

test("a row outside the region of the screen never answers for the shown record", async ({ world }) => {
  // A same-labelled row of the chrome around the record — the app bar, a card
  // of the layout — is not the shown record. The pair is looked for in the
  // region of the screen alone, which is what `screenRegion()` is for (#1690
  // review, finding 2).
  await world.page.setContent(
    showScreen(fieldRow("Title", "WMS1"), fieldRow("Title", "Another record")),
  );
  await expect(world.ui.fieldValueRow("Title", "WMS1")).toHaveCount(1);
  await expect(
    world.ui.fieldValueRow("Title", "Another record"),
    "a row outside <main> is not a row of the shown record",
  ).toHaveCount(0);
});

test("a field the screen renders twice is reported, never silently picked", async ({ world }) => {
  // Two rows carry the same label and the same answer, so the association is no
  // longer one the scenario can use. The adapter has no `first()` which could
  // hide it: the locator answers both, and it is the count of `seesFieldValue`
  // which turns that into the failure (#1691 review, same rule as a duplicate
  // list row).
  await world.page.setContent(showScreen(fieldRow("Title", "WMS1") + fieldRow("Title", "WMS1")));
  await expect(
    world.ui.fieldValueRow("Title", "WMS1"),
    "a duplicate field row must not read as one",
  ).toHaveCount(2);
});

// The dialog controls of the generic record steps of #1692. The dialogs
// themselves are the contract of #1690 (above); what the record steps add on
// top is the input of the dialog, the invalid mark its form leaves on that
// input, the dialog's own save and delete buttons, and the notification which
// closes a record action. All of them share one rule: the page around and
// behind a `ListWithDialogs` dialog renders same-labelled controls — the list
// filter form above all — and none of them may answer for the dialog's.

/** One `TextInput` as react-admin renders it: the `MuiInputLabel` bound to the
 *  input by `for`/`id`, and the `aria-invalid` react-hook-form marks on the
 *  input itself once the field fails its validation. */
const input = (id: string, label: string, invalid = false) => `
  <div class="MuiFormControl-root MuiTextField-root">
    <label class="MuiFormLabel-root MuiInputLabel-root" for="${id}">${label}</label>
    <div class="MuiInputBase-root MuiOutlinedInput-root"><input id="${id}" aria-invalid="${invalid}" /></div>
  </div>`;

test("the input of a dialog is looked for in that dialog, never on the page behind it", async ({ world }) => {
  // The list behind a `ListWithDialogs` dialog keeps its filter form mounted,
  // and the filter of a field carries that field's label — the exact label the
  // create dialog's input answers to. A page-wide lookup would find two
  // controls and fill the wrong one, or take a `first()` nobody authorised.
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar">
      <form><div role="toolbar">${input("filter-q", "Keyword")}</div></form>
    </main>
    ${dialog("d1", "Create Keyword", input("create-keyword", "Keyword"))}
    ${dialog("d2", "Edit meteorology", "")}
  </body></html>`);
  await expect(world.page.getByLabel("Keyword"), "the label answers more than one control on the page")
    .not.toHaveCount(1);
  await expect(world.ui.dialogField("create", "Keyword", "Keyword")).toHaveCount(1);
  await expect(
    world.ui.dialogField("edit", "meteorology", "Keyword"),
    "the input of another dialog — or of the filter behind it — is not this dialog's field",
  ).toHaveCount(0);
});

test("only the field the form itself marked invalid is an invalid field", async ({ world }) => {
  // `aria-invalid` is the attribute react-hook-form leaves on the input after
  // a refused submit — the browser-side fact of a validation negative. It has
  // to sit on the input the label resolves to: a mark on the wrapper would
  // paint a valid input invalid, and an unmarked input of a dialog which was
  // never submitted is not a refused field.
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar"></main>
    ${dialog("d1", "Create Keyword", input("k1", "Keyword", true))}
    ${dialog("d2", "Edit meteorology", input("k2", "Keyword"))}
  </body></html>`);
  await expect(world.ui.invalidDialogField("create", "Keyword", "Keyword")).toHaveCount(1);
  await expect(
    world.ui.invalidDialogField("edit", "meteorology", "Keyword"),
    "a field of a dialog nobody submitted is not an invalid field",
  ).toHaveCount(0);
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar"></main>
    <div role="dialog" aria-labelledby="d3-title">
      <div id="d3-title"><span>Create Keyword</span></div>
      <div class="MuiFormControl-root" aria-invalid="true">
        <label for="k3">Keyword</label><input id="k3" />
      </div>
    </div>
  </body></html>`);
  await expect(world.page.locator("#k3"), "the input is there, only unmarked").toHaveCount(1);
  await expect(
    world.ui.invalidDialogField("create", "Keyword", "Keyword"),
    "the mark has to sit on the input itself",
  ).toHaveCount(0);
});

test("the dialog's buttons are its own, never the list's", async ({ world }) => {
  // Same rule as the fields, for the controls which mutate: a `save` of the
  // list's toolbar or of another dialog is never the intended dialog's
  // `SaveButton`/`DeleteButton` of `ListWithDialogs` — a click is not a
  // lookup which may take the first answer.
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar">
      <div role="toolbar"><button>save</button></div>
    </main>
    ${dialog("d1", "Create Keyword", "")}
    ${dialog("d2", "Edit meteorology", "<button>save</button><button>delete</button>")}
  </body></html>`);
  await expect(
    world.ui.dialogButton("create", "Keyword", "save"),
    "the toolbar's save and another dialog's save are not this dialog's button",
  ).toHaveCount(0);
  await expect(world.ui.dialogButton("edit", "meteorology", "save")).toHaveCount(1);
  await expect(world.ui.dialogButton("edit", "meteorology", "delete")).toHaveCount(1);
});

test("the notification of a record action is word-matched and its vocabulary is closed", async ({ world }) => {
  // The created / deleted messages of the pinned `ra-language-english` say
  // exactly those words; an error alert of the same `MuiAlert` shell says
  // neither. An unknown word is a typo in the feature file and fails at the
  // step, not as a locator silently matching nothing (#1690 review, finding 3
  // — the same rule as the row and dialog action words).
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar"></main>
    <div class="MuiAlert-root">The keyword with id 42 was created</div>
  </body></html>`);
  await expect(world.ui.successNotification("created")).toHaveCount(1);
  await expect(
    world.ui.successNotification("deleted"),
    "a created notification does not confirm a deletion",
  ).toHaveCount(0);
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar"></main>
    <div class="MuiAlert-root MuiAlert-severityError">HTTP 400: Bad Request</div>
  </body></html>`);
  await expect(
    world.ui.successNotification("created"),
    "an error alert is not a confirmation",
  ).toHaveCount(0);
  expect(() => world.ui.successNotification("updated")).toThrow(/unknown notification word "updated"/);
  expect(() => world.ui.successNotification("Created")).toThrow(/unknown notification word/);
});

test("a dialog which mounts late is waited for, not missed", async ({ world }) => {
  // `awaitDialog` is the step's entry into the dialog after navigation; the
  // react-admin form behind it arrives with its own render pass. A native
  // wait, no sleep of ours (same rule as the late list above).
  await world.page.setContent(`<!doctype html><html><body>
    <main class="RaLayout-contentWithSidebar"></main>
  </body></html>`);
  await world.page.evaluate(() => {
    window.setTimeout(() => {
      document.body.insertAdjacentHTML("beforeend", `<div role="dialog" aria-labelledby="late-title">
        <div id="late-title"><span>Create Keyword</span><button aria-label="Close"></button></div>
      </div>`);
    }, 800);
  });
  await world.ui.awaitDialog("create", "Keyword");
});
