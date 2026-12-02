import { test, expect } from "../support/fixtures";

// The selector contract of #1690, isolated from the application.
//
// What these tests prove is the *failure* behaviour of the adapter, which the
// seeded SPA cannot show while its screens are healthy: a control that is
// absent, of the wrong accessible role, outside the row, or of another record
// must be red — never a pass, never a silent pick. Each case is driven against
// DOM shaped like the output of the pinned components the adapter is written
// against (`DatagridBody`'s `<tbody class="RaDatagrid-tbody">`, the `<a>` with
// the action's `aria-label` that react-admin 5.15's `ShowButton`/`EditButton`
// render through `LinkBase`, the explorer's `ListItemButton` div and its
// `Mui-selected` state, the `ListWithDialogs` dialog whose title carries the
// action, the record and the close button) — and no assertion here runs
// against MrMap.
//
// The happy paths of these same locators are not duplicated here: they are the
// scenarios of `features/resource-screens.feature`, which run them against the
// built SPA and the seeded database. A mock may prove a failure mode, it must
// not stand in for proof that the real screen works (#1690 review, finding 5).
//
// The short timeouts below are not waits: they are how fast a red is *expected*
// to arrive so that the test can assert it. No step of the Gherkin layer passes
// a timeout.

/** One datagrid row as `ListGuesser` renders it: exact-text cells and the
 *  show/edit links of `ShowButton`/`EditButton` (role link, aria-label). */
const row = (title: string, pk: string, abstract = "A seeded service") => `
  <tr>
    <td class="RaDatagrid-cell column-title">${title}</td>
    <td class="RaDatagrid-cell column-abstract">${abstract}</td>
    <td class="RaDatagrid-cell column-id">${pk}</td>
    <td class="RaDatagrid-cell column-actions">
      <a href="/WebMapService/${pk}/show" aria-label="Show"><svg aria-hidden="true"></svg></a>
      <a href="/WebMapService/${pk}/edit" aria-label="Edit"><svg aria-hidden="true"></svg></a>
    </td>
  </tr>`;

const screen = (rows: string, toolbar = "") => `<!doctype html><html><body>
  <header><button>english</button></header>
  <main id="main-content">
    <div role="toolbar"><button>EXPORT</button>${toolbar}</div>
    <table><tbody class="RaDatagrid-tbody">${rows}</tbody></table>
  </main>
</body></html>`;

/** The same screen while the list request is still in flight: `DatagridLoading`
 *  renders an unclassed `<tbody>` of placeholder rows. */
const loadingScreen = (rows: string) => screen(rows).replace('<tbody class="RaDatagrid-tbody">', "<tbody>");

/** One explorer result as `ExplorerView.tsx` renders it: the app's own
 *  `dataset-result-<pk>` anchor, the selecting `ListItemButton` (a div with
 *  role button, named after the row content) and the show/edit links. */
const explorerRow = (pk: string, title: string, abstract: string, selected = false) => `
  <li id="dataset-result-${pk}">
    <div role="button" class="MuiButtonBase-root MuiListItemButton-root${selected ? " Mui-selected" : ""}">
      <p>${title}</p><p>${abstract}</p><span>Has coverage</span>
    </div>
    <input type="checkbox" aria-label="Select row" />
    <a href="/DatasetMetadataRecord/${pk}/show" aria-label="Show"></a>
    <a href="/DatasetMetadataRecord/${pk}/edit" aria-label="Edit"></a>
  </li>`;

/** One dialog as `ListWithDialogs` + `DialogHeader` render it: the accessible
 *  name is the title text *plus* the close button's label. */
const dialog = (id: string, title: string, action: string) => `
  <div role="dialog" aria-labelledby="${id}-title">
    <h2 id="${id}-title"><span>${title}</span><button aria-label="Close"></button></h2>
    <button>${action}</button>
  </div>`;

test("an absent control is red and names the control", async ({ world }) => {
  // The failure #1690 must not have: a control which is not there reading as
  // satisfied. The adapter's row locator resolves to nothing, so the native
  // assertion fails — with the resource's own message.
  await world.page.setContent(loadingScreen(row("WMS1", "pk-a")));
  const missing = world.ui.rowAction("datagrid", "WMS1", "show");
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

test("a control of the wrong accessible role is not the row action", async ({ world }) => {
  // The pinned `ShowButton`/`EditButton` are links (`component={LinkBase}`),
  // so a `<button>` of the same name is a different control and must not
  // satisfy the step — a button-or-link fallback would hide a screen which
  // stopped rendering the react-admin row action (#1690 review, finding 1).
  await world.page.setContent(
    screen('<tr><td class="RaDatagrid-cell column-title">WMS1</td><td><button aria-label="Show">show</button></td></tr>')
  );
  await expect(world.ui.listRowContaining("datagrid", "WMS1")).toHaveCount(1);
  await expect(world.ui.rowAction("datagrid", "WMS1", "show")).toHaveCount(0);
});

test("a prefix of another title does not identify the record", async ({ world }) => {
  // "WMS1" beside "WMS10": a `hasText` across the row matches both, so the
  // action of WMS1 would be ambiguous or wrong. The exact title cell resolves
  // exactly the one row the scenario named.
  await world.page.setContent(screen(row("WMS1", "pk-a") + row("WMS10", "pk-b")));
  const action = world.ui.rowAction("datagrid", "WMS1", "show");
  await expect(action).toHaveCount(1);
  await expect(action).toHaveAttribute("href", "/WebMapService/pk-a/show");
});

test("a title mentioned in another row's abstract does not identify that row", async ({ world }) => {
  // The abstract of one record quoting another's title must not move the
  // action lookup into the quoting row (#1690 review, finding 1).
  await world.page.setContent(
    screen(row("Klimadatensatz", "pk-a", "Copied from WMS1 on 2026-01-01") + row("WMS1", "pk-b"))
  );
  await expect(world.ui.listRowContaining("datagrid", "WMS1")).toHaveCount(1);
  await expect(world.ui.rowAction("datagrid", "WMS1", "show")).toHaveAttribute("href", "/WebMapService/pk-b/show");
});

test("a duplicate name is reported, never silently picked", async ({ world }) => {
  // Two rows carry the same title, so the record is no longer identified by
  // it. The step's "exactly one named row" assertion fails on the count, and
  // an action click through the duplicate is Playwright's strict-mode error —
  // the adapter has no `first()` which could hide the ambiguity.
  await world.page.setContent(screen(row("WMS1", "pk-a") + row("WMS1", "pk-b")));
  await expect(world.ui.listRowContaining("datagrid", "WMS1"), "a duplicate name must not read as one row").toHaveCount(2);
  await expect(world.ui.rowAction("datagrid", "WMS1", "show").click()).rejects.toThrow(/strict mode violation/i);
});

test("an action outside the row does not satisfy the record", async ({ world }) => {
  // A stray show link in the toolbar is not the record's action: the lookup is
  // row-scoped and never widens to the region or the page (#1690 review,
  // finding 1).
  await world.page.setContent(
    screen('<tr><td class="RaDatagrid-cell column-title">WMS1</td><td><a href="/WebMapService/pk-a/edit" aria-label="Edit"></a></td></tr>',
      '<a href="/WebMapService/pk-a/show" aria-label="Show">stray</a>')
  );
  await expect(world.ui.listRowContaining("datagrid", "WMS1")).toHaveCount(1);
  await expect(world.ui.rowAction("datagrid", "WMS1", "show")).toHaveCount(0);
});

test("a control which renders late is waited for, not missed", async ({ world }) => {
  // The race of finding 1: an immediate `count()` of a DOM which has not
  // rendered answers zero and reads as "the control does not exist". A native
  // locator waits, so the action succeeds once the list arrives — no sleep, no
  // retry loop of ours.
  await world.page.setContent(loadingScreen(row("WMS1", "pk-a")));
  await world.page.evaluate(() => {
    window.setTimeout(() => {
      document.querySelector("tbody")!.className = "RaDatagrid-tbody";
    }, 800);
  });
  await expect(world.ui.rowAction("datagrid", "WMS1", "show")).toBeVisible();
});

test("the explorer select is the row's own button and its selection is observed", async ({ world }) => {
  // The explorer's row action selects the record for the coverage map: the
  // row's `ListItemButton`, not the row's show/edit links and not a button of
  // another row whose abstract quotes the title. The selected state is the
  // class the application itself puts on that button.
  await world.page.setContent(`<!doctype html><html><body><main id="main-content"><ul>
    ${explorerRow("pk-1", "Niederschlag an RBSN Stationen", "Regenmesswerte der Stationen")}
    ${explorerRow("pk-2", "Andere Platte", "erwähnt Niederschlag an RBSN Stationen")}
  </ul></main></body></html>`);
  const select = world.ui.rowAction("explorer", "Niederschlag an RBSN Stationen", "select");
  await expect(select).toHaveCount(1);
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

test("the intended dialog is resolved by its title among several", async ({ world }) => {
  // Two dialogs at once — MUI portals both to the end of <body>, so they are
  // siblings. "a dialog is open" proves nothing about the intended target;
  // the title which names the action *and* the record does, and a dialog of
  // another record or of another action is not the intended one (#1690 review,
  // finding 2).
  await world.page.setContent(`<!doctype html><html><body>
    <main id="main-content"></main>
    ${dialog("d1", "Edit meteorology", "save")}
    ${dialog("d2", "Delete confirmation", "delete")}
  </body></html>`);
  await expect(world.ui.dialogFor("edit", "meteorology")).toHaveCount(1);
  await expect(world.ui.dialogFor("edit", "WMS1")).toHaveCount(0);
  await expect(world.ui.dialogFor("create", "Keyword")).toHaveCount(0);
});

test("the sole wrong dialog is red for the intended record", async ({ world }) => {
  // Only the wrong dialog is open: the step's assertion must fail rather than
  // accept "some dialog is open" — and a regex character in the record name
  // stays data, never pattern syntax.
  await world.page.setContent(`<!doctype html><html><body>
    <main id="main-content"></main>
    ${dialog("d2", "Delete confirmation", "delete")}
  </body></html>`);
  await expect(world.ui.dialogFor("edit", "meteorology")).toHaveCount(0);
  // An unescaped identity would reach the matcher as syntax: `confirm.mation`
  // must stay literal data and not match "confirmation" through the dot.
  await expect(world.ui.dialogFor("delete", "confirm.mation")).toHaveCount(0);
  await expect(world.ui.dialogFor("delete", "confirmation")).toHaveCount(1);
});

test("an action word outside the vocabulary is a typo, reported as one", async ({ world }) => {
  // Runtime validation of the limited vocabularies (#1690 review, finding 3):
  // a misnamed action fails loudly at the step, not as a locator which
  // silently matches nothing.
  await world.page.setContent(screen(row("WMS1", "pk-a")));
  expect(() => world.ui.rowAction("datagrid", "WMS1", "deletes")).toThrow(/unknown row action "deletes"/);
  expect(() => world.ui.rowAction("explorer", "WMS1", "drop")).toThrow(/unknown row action/);
  expect(() => world.ui.dialogFor("remove", "WMS1")).toThrow(/unknown dialog action "remove"/);
});
