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
    // Placeholder until the first `--update-snapshots` run fills the real
    // tree into this file; the shape asserted here is the reviewed one:
    // a table of rows, each with the term cell and its actions.
    await expect(world.ui.listRegion()).toMatchAriaSnapshot("- table");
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
