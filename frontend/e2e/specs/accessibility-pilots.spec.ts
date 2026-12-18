import { expect, test } from "../support/fixtures";
import { screenPath } from "../support/paths";
import type { E2EWorld } from "../support/world";

// The native assertion pilots of #1875: `toMatchAriaSnapshot` and
// `toHaveScreenshot` on ONE reviewed region of the real SPA — the keyword
// datagrid. It is the region the harness reviews most closely: its table,
// rows and cells are the subject of the selector contract (#1690), its rows
// are the deterministic seed of `acceptance_seed.py`, and its first page is
// sorted, so both baselines pin a fixed content.
//
// Fixed conditions these baselines depend on (#1875 review policy): the
// pinned `mcr.microsoft.com/playwright` image, the Desktop Chrome viewport of
// the config, `reducedMotion: reduce`, the en locale and light theme a fresh
// context boots with, and the seeded keyword fixture. Any of those changing
// invalidates the baselines — regenerate them, never edit them by hand:
//
//   npm run a11y:pilot -- --update-snapshots
//
// The tier is `@pilot`: excluded from the green gates until its baselines
// were generated once in the owning environment (the inline ARIA snapshot is
// rewritten into this file, the PNG lands beside it). The canary at the
// bottom proves a snapshot regression goes red with a nonzero exit.

const openKeywordList = async (world: E2EWorld) => {
  await world.ui.goto(screenPath("keyword_list"));
  // the adapter's own region: the same strict locator the Gherkin steps use,
  // not a second selector written next to it
  await expect(world.ui.listRegion().locator("tbody.RaDatagrid-tbody > tr").first()).toBeVisible();
};

test.describe("native snapshot pilots on the keyword list region (#1875)", () => {
  test("the region has the accessible structure it was reviewed with", { tag: "@pilot" }, async ({ world }) => {
    await openKeywordList(world);
    // The reviewed tree, derived from the source which renders it and from the
    // DOM model already reviewed in `selector-contract.spec.ts` (its
    // `termRow`): `ListGuesser` renders the grid as a `DatagridConfigurable`
    // without bulk actions (`bulkActionButtons={false}`), with one column per
    // schema field `list_Keyword` answers — `stringRepresentation` then `id`,
    // the fields of `useFieldsForOperation` — plus the actions `WrapperField`
    // labeled `ra.list.actions` ("Actions" of the en catalog). That field
    // holds only the `EditButton`: the Keyword resource definition declares
    // no show screen, so `hasShow` is false and no Show link renders.
    // `DatagridHeader` and `DatagridRow` (ra-ui-materialui 5.15.9, the lock
    // file's version) turn these into the two rowgroups below.
    //
    // The two rows are the first keywords of `test_keywords.json` in their
    // API order: the viewset's `ordering_fields` answer the `sort=id` of
    // react-admin's default list sort, and the fixture's rows enter the
    // flushed database as consecutive integer pks — so `meteorology` is id 1
    // and `climatology` id 2. The text of the two schema-driven column
    // headers is deliberately NOT pinned: it is a label the parser reads from
    // the OpenAPI document, not derivable from the frontend source, and the
    // first `--update-snapshots` review in the owning environment adds it.
    await expect(world.ui.listRegion()).toMatchAriaSnapshot(`
      - table:
        - rowgroup:
          - row:
            - columnheader "Actions"
        - rowgroup:
          - row:
            - cell "meteorology"
            - cell "1"
            - cell:
              - link "Edit":
                - /url: "/Keyword/1/edit"
          - row:
            - cell "climatology"
            - cell "2"
            - cell:
              - link "Edit":
                - /url: "/Keyword/2/edit"
    `);
  });

  test("the region looks like its reviewed baseline", { tag: "@pilot" }, async ({ world }) => {
    await openKeywordList(world);
    // element screenshot: no browser chrome, no scrollbar of the window —
    // only the reviewed region.
    await expect(world.ui.listRegion()).toHaveScreenshot("keyword-list-region.png");
  });

  test("a row the seed does not hold cannot match the snapshot", { tag: "@intentional-failure" }, async ({ world }) => {
    // The intentional snapshot regression of #1875: red on a healthy stack,
    // excluded from every green tier by the tag, run by name through
    // `npm run a11y:demonstrate` — which must exit nonzero. It pins that a
    // content change of the region cannot pass a stale baseline silently.
    await openKeywordList(world);
    await expect(world.ui.listRegion()).toMatchAriaSnapshot(`
      - table:
        - rowgroup:
          - row:
            - cell "this keyword is never part of the acceptance seed"
    `);
  });
});
