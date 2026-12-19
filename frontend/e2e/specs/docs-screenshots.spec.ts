import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { expect } from "@playwright/test";

import { test } from "../support/fixtures";
import { resourceScreen, screenPath, type Screen } from "../support/paths";
import { resolveNamedValue } from "../support/namedValues";
import { expectNoForbiddenAlert } from "../helpers/session";
import type { E2EWorld } from "../support/world";

// Documentation screenshots (#1602).
//
// The documentation portal (#1597) may show screenshots of the live UI, and this
// harness is the one place the UI is already driven against a deterministically
// seeded stack (`acceptance_seed.py`) with a known login. So this spec is a
// *camera*: it navigates the screens the tutorials describe and saves each as a
// PNG. The assertions are not a second test suite — they only keep the
// documentation from publishing a picture of a broken or wrong screen.
//
// What it deliberately is not:
//   - no scenario discovery and no generated tests. The captured screens are the
//     list below, each naming the scenario whose state it pictures; a new
//     picture is added by a human editing this file;
//   - no second harness. The route table (`support/paths.ts`), the named seed
//     values (`support/namedValues.ts`), the page objects (`support/adapters/
//     ui.ts` through the `world` fixture) and the alert gate
//     (`helpers/session.ts`) are imported, never re-implemented — which is also
//     why the captures speak the feature files' language;
//   - no CI tier. Like `@pilot` this is opt-in: the green gates exclude the tag,
//     and a human runs `npm run docs:screenshots` before a docs release. Taking
//     pictures is the purpose here, unlike the config's failure-only retention.
//
// Where a picture goes: `docs/source/images/tutorials/` is the publish location
// and holds committed, reviewed PNGs only. Each capture also lands in the
// harness-owned staging directory (`.output-docs/`, gitignored, outside the
// `outputDir` Playwright wipes), and the manifest beside the published pictures
// records its provenance — the scenario and feature file it depicts, the seed
// value it shows, its digest and pixel size. `scripts/docs_tutorials.py` checks
// the published pictures against that manifest, so a stale or hand-edited
// picture is caught offline instead of on the docs build. Whether a picture is
// fit to publish stays a human judgment: a replaced picture is annotated
// `CHANGED — review` and is committed only after someone looked at it.

/** One entry per published screenshot, and the manifest entry it writes. */
interface Capture {
  /** file name under docs/source/images/tutorials/, without the suffix */
  readonly id: string;
  /** what a human sees — the alt text of the published picture */
  readonly title: string;
  /** the harness screen the capture starts from (a key of `SCREENS`) */
  readonly screen: Screen;
  /** provenance: the feature file of the scenario this state belongs to */
  readonly feature: string;
  /** provenance: the scenario whose state the picture shows */
  readonly scenario: string;
  /** the resource of the row the picture shows, when it shows one */
  readonly resource?: string;
  /** the seeded record the picture must show, as a `{seed.*}` name */
  readonly record?: string;
  /** open the record's row action before the picture is taken */
  readonly opens?: boolean;
  /** fill the search field and expand one result group before the picture */
  readonly search?: { readonly term: string; readonly group: string };
  /** the pixel size written to the manifest — observed from the PNG, not set */
  readonly sha256?: string;
  readonly width?: number;
  readonly height?: number;
  readonly captured_at?: string;
}

const CAPTURES: readonly Capture[] = [
  {
    id: "01-search-results",
    title: "The search screen answers with the seeded dataset record",
    screen: "search",
    feature: "features/portal-search.feature",
    scenario: "The seeded dataset is found by its title",
    search: { term: "{seed.dataset.searchterm}", group: "DatasetMetadataRecord" },
  },
  {
    id: "02-wms-list",
    title: "The WMS list with the seeded service",
    screen: "wms_list",
    feature: "features/resource-screens.feature",
    scenario: "A service record opens its show screen",
    resource: "wms",
    record: "{seed.wms.title}",
  },
  {
    id: "03-wms-show",
    title: "The show screen of the seeded WMS record",
    screen: "wms_list",
    feature: "features/resource-screens.feature",
    scenario: "A service record opens its show screen",
    resource: "wms",
    record: "{seed.wms.title}",
    opens: true,
  },
  {
    id: "04-keyword-list",
    title: "The keyword list with the seeded term",
    screen: "keyword_list",
    feature: "features/resource-screens.feature",
    scenario: "A term record opens its edit dialog, identified by its own title",
    resource: "keyword",
    record: "{seed.keyword}",
  },
  {
    id: "05-keyword-edit",
    title: "The edit dialog of the seeded keyword",
    screen: "keyword_list",
    feature: "features/resource-screens.feature",
    scenario: "A term record opens its edit dialog, identified by its own title",
    resource: "keyword",
    record: "{seed.keyword}",
    opens: true,
  },
  {
    id: "06-dataset-list",
    title: "The dataset explorer with the seeded record",
    screen: "dataset_list",
    feature: "features/resource-screens.feature",
    scenario: "Selecting an explorer result marks that row as the selected one",
    resource: "dataset",
    record: "{seed.dataset.title}",
  },
  {
    id: "07-dataset-selected",
    title: "The seeded dataset record selected for the coverage map",
    screen: "dataset_list",
    feature: "features/resource-screens.feature",
    scenario: "Selecting an explorer result marks that row as the selected one",
    resource: "dataset",
    record: "{seed.dataset.title}",
    opens: true,
  },
] as const;

// the harness is always run from this package (README), as Playwright itself is
// with the config's relative outputDir
const E2E_DIR = process.cwd();
const REPO_ROOT = path.resolve(E2E_DIR, "..", "..");
const STAGING_DIR = path.join(E2E_DIR, ".output-docs");
const DOCS_IMG_DIR = path.join(REPO_ROOT, "docs", "source", "images", "tutorials");
const MANIFEST_PATH = path.join(DOCS_IMG_DIR, "captured.json");

const sha256 = (buffer: Buffer) => createHash("sha256").update(buffer).digest("hex");

/** The pixel size of a PNG, read from its IHDR chunk — observed, never declared. */
const pngSize = (buffer: Buffer) => {
  expect(buffer.subarray(1, 8).toString("ascii"), "the capture is a PNG").toBe("PNG\r\n\x1a\n");
  return { width: buffer.readUInt32BE(16), height: buffer.readUInt32BE(20) };
};

const readManifest = (): Capture[] => {
  try {
    const parsed = JSON.parse(fs.readFileSync(MANIFEST_PATH, "utf-8")) as unknown;
    return Array.isArray(parsed) ? (parsed as Capture[]) : [];
  } catch {
    return [];
  }
};

/** Navigate to the state the picture shows, asserting what it must contain. */
const reach = async (world: E2EWorld, capture: Capture) => {
  await world.ui.goto(screenPath(capture.screen));
  if (capture.search) {
    const term = resolveNamedValue(capture.search.term);
    await world.ui.field("Search").fill(term);
    await world.ui.expandGroup(capture.search.group);
    await world.ui.seesText(term);
    return;
  }
  if (!capture.record) return;
  const record = resolveNamedValue(capture.record);
  const resource = resourceScreen(capture.resource ?? "");
  world.expectOnScreen(resource);
  await expect(
    world.ui.listRowContaining(resource, record),
    `${capture.screen}: the list answers no single row named "${record}"`,
  ).toHaveCount(1, { timeout: 30_000 });
  if (!capture.opens) return;
  await world.ui.rowAction(resource, record, resource.opens).click();
  // The observation is the one the pictured scenario makes, through the same
  // adapter methods its steps call — `paths.ts` decides which of the three
  // opening behaviours a resource has, so the camera never decides it here.
  switch (resource.opens) {
    case "show":
      await world.ui.seesText(record);
      break;
    case "select":
      await expect(
        world.ui.explorerRowSelected(record),
        `${capture.screen}: "${record}" is not the selected result`,
      ).toBeVisible({ timeout: 30_000 });
      break;
    case "edit":
      world.expectOnScreen(resource, "under");
      await expect(
        world.ui.dialogFor(resource.opens, record),
        `${capture.screen}: the ${resource.opens} dialog of "${record}" never opened`,
      ).toBeVisible({ timeout: 30_000 });
  }
};

test.describe("documentation screenshots (#1602)", () => {
  test.describe.configure({ mode: "serial" });

  // The camera's own unit test: a capture needs the acceptance stack, so what
  // can fail without it — a published manifest that no longer agrees with the
  // plan below — is checked offline. This run navigates nothing and writes
  // nothing; `npm run docs:check` runs exactly this test, without the stack.
  test("the published manifest agrees with the capture plan", async () => {
    // Nothing is published before the first capture run, and the docs build
    // tolerates that (the tutorials render as prose). A published picture may
    // not disagree with the plan above: an entry nobody planned, a picture
    // beside a manifest which no longer describes it, or a screen other than
    // the planned one all fail here, so the docs release catches them instead
    // of publishing a wrong walkthrough.
    test.skip(!fs.existsSync(MANIFEST_PATH), "no picture is published yet — npm run docs:screenshots");
    const published = readManifest();
    expect(new Set(published.map((entry) => entry.id)).size, "the manifest holds no duplicate id").toBe(
      published.length,
    );
    for (const entry of published) {
      const capture = CAPTURES.find((candidate) => candidate.id === entry.id);
      expect(capture, `${entry.id} is a planned picture`).toBeDefined();
      expect(entry?.screen, `${entry.id} names the planned screen`).toBe(capture?.screen);
      expect(entry?.scenario, `${entry.id} names the planned scenario`).toBe(capture?.scenario);
      const png = path.join(DOCS_IMG_DIR, `${entry.id}.png`);
      expect(fs.existsSync(png), `${entry.id}.png sits beside the manifest`).toBe(true);
      expect(entry?.sha256, `${entry.id} carries a digest`).toMatch(/^[0-9a-f]{64}$/);
      expect(
        sha256(fs.readFileSync(png)),
        `${entry.id}.png is the picture the manifest describes`,
      ).toBe(entry?.sha256);
      const { width, height } = pngSize(fs.readFileSync(png));
      expect({ width, height }, `${entry.id} carries its pixel size`).toEqual({
        width: entry?.width,
        height: entry?.height,
      });
    }
    expect(new Set(CAPTURES.map((capture) => capture.id)).size, "ids are unique").toBe(
      CAPTURES.length,
    );
  });

  for (const capture of CAPTURES) {
    test(capture.id, { tag: "@docs" }, async ({ world }) => {
      // the login state of the setup project is what makes these authenticated
      // pictures — the same state the green gates run with
      await reach(world, capture);
      await expectNoForbiddenAlert(world.page);

      const buffer = await world.page.screenshot({ fullPage: true });
      const { width, height } = pngSize(buffer);

      fs.mkdirSync(STAGING_DIR, { recursive: true });
      fs.writeFileSync(path.join(STAGING_DIR, `${capture.id}.png`), buffer);
      const target = path.join(DOCS_IMG_DIR, `${capture.id}.png`);
      const previous = fs.existsSync(target) ? sha256(fs.readFileSync(target)) : undefined;
      fs.mkdirSync(DOCS_IMG_DIR, { recursive: true });
      fs.writeFileSync(target, buffer);

      const entry: Capture = {
        ...capture,
        sha256: sha256(buffer),
        width,
        height,
        captured_at: new Date().toISOString().slice(0, 10),
      };
      const written = [...readManifest().filter((m) => m.id !== capture.id), entry].sort((a, b) =>
        a.id.localeCompare(b.id),
      );
      fs.writeFileSync(MANIFEST_PATH, `${JSON.stringify(written, null, 2)}\n`);

      const status =
        previous === entry.sha256
          ? "unchanged"
          : previous === undefined
            ? "captured"
            : "CHANGED — review before committing";
      test.info().annotations.push({
        type: "docs-screenshot",
        description: `${capture.id}: ${status} → ${path.relative(REPO_ROOT, target)}`,
      });
    });
  }
});
