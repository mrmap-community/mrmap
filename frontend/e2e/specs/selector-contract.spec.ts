import { test, expect } from "../support/fixtures";

// The selector contract of #1690, isolated from the application.
//
// What these four tests prove is the *failure* behaviour of the adapter, which
// the seeded SPA cannot show while its screens are healthy: a control that is
// absent must be red (not a pass), a control that is present twice must name the
// elements instead of picking one, a control that renders late must be waited
// for, and a control inside a second dialog must be resolved by the name of that
// dialog. Each case is therefore driven against DOM shaped like the react-admin
// output the adapter is written against — `<main id="main-content">`
// (`layout/Layout.tsx`), the `<tbody class="RaDatagrid-tbody">` of `DatagridBody`
// — with `page.setContent()`, and no assertion here runs against MrMap.
//
// The happy paths of these same locators are not duplicated here: they are the
// scenarios of `features/resource-screens.feature`, which run them against the
// built SPA and the seeded database. That split is deliberate — a mock may prove
// a failure mode, it must not stand in for proof that the real screen works
// (#1690 review, finding 5).
//
// The short timeouts below are not waits: they are how fast a red is *expected*
// to arrive so that the test can assert it. No step of the Gherkin layer passes a
// timeout.

const SCREEN = `<!doctype html><html><body>
  <button>english</button>
  <main id="main-content">
    <div role="toolbar"><button>EXPORT</button></div>
    <table><tbody class="RaDatagrid-tbody">
      <tr><td>WMS1</td><td><button>show</button><button>edit</button></td></tr>
    </tbody></table>
  </main>
</body></html>`;

/** The DOM of the same screen while the list request is still in flight. */
const LOADING = SCREEN.replace('<tbody class="RaDatagrid-tbody">', '<tbody>');

test("an absent control is red and names the control", async ({ world }) => {
  // The failure #1690 must not have: a control which is not there reading as
  // satisfied. The adapter's row locator resolves to nothing, so the native
  // assertion fails — with the resource's own message.
  await world.page.setContent(LOADING);
  const missing = world.ui.rowAction("datagrid", "WMS1", "show");
  let failure = "";
  try {
    await expect(missing, "the wms record WMS1 offers no show action").toBeVisible({ timeout: 1_500 });
  } catch (error) {
    failure = (error as Error).message;
  }
  expect(failure, "an absent control passed the assertion").toContain("offers no show action");
  // and the row of the loading skeleton is not a row: the documented exception of
  // `datagridRows()` separates "the backend answered" from "the page started".
  await expect(world.ui.listRows("datagrid")).toHaveCount(0);
});

test("an ambiguous control is reported, never silently picked", async ({ world }) => {
  // Two rows carry the same value, so the record is no longer identified by it.
  // Playwright's strict mode must say so and name the resolved elements; the
  // adapter has no `first()` which could hide the ambiguity (#1690 review,
  // finding 2).
  await world.page.setContent(
    SCREEN.replace(
      "</tbody>",
      '<tr><td>WMS1</td><td><button>show</button></td></tr></tbody>',
    ),
  );
  const ambiguous = world.ui.rowAction("datagrid", "WMS1", "show");
  await expect(ambiguous.click()).rejects.toThrow(/strict mode violation/i);
  await expect(ambiguous).toHaveCount(2);
});

test("a control which renders late is waited for, not missed", async ({ world }) => {
  // The race of finding 1: an immediate `count()` of a DOM which has not rendered
  // answers zero and reads as "the control does not exist". A native locator
  // waits, so the action succeeds once the list arrives — no sleep, no retry
  // loop of ours.
  await world.page.setContent(LOADING);
  await world.page.evaluate(() => {
    window.setTimeout(() => {
      document.querySelector("tbody")!.className = "RaDatagrid-tbody";
    }, 800);
  });
  await expect(world.ui.rowAction("datagrid", "WMS1", "show")).toBeVisible();
});

test("a control of the intended dialog is resolved by that dialog's name", async ({ world }) => {
  // Two dialogs at once — MUI portals both to the end of <body>, so they are
  // siblings. "the last dialog" or "the first dialog" proves nothing about the
  // intended target; the accessible name does (#1690 review, finding 2).
  await world.page.setContent(`<!doctype html><html><body>
    <main id="main-content"></main>
    <div role="dialog" aria-label="Edit WMS1"><button>save</button></div>
    <div role="dialog" aria-label="Delete confirmation"><button>delete</button></div>
  </body></html>`);
  await expect(world.ui.dialogControl(/^Edit/, "button", "save")).toBeVisible();
  await expect(world.ui.dialogControl(/^Delete/, "button", "delete")).toBeVisible();
  // the save button of the edit dialog is not reachable through the confirmation
  await expect(world.ui.dialogControl(/^Delete/, "button", "save")).toHaveCount(0);
});
