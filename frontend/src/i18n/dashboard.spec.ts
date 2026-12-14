import lodashGet from "lodash/get";
import { describe, expect, it } from "vitest";

import de from "./de";
import en from "./en";

/**
 * The screen of #1804 and its follow-ups answers every label from the blocks
 * below: the header, the tiles, the four diagrams and the two compact tables of
 * the dashboard (#1813 - #1821). A key which exists only in one language makes
 * the screen answer the raw key or the string of the other language right where
 * the user needs to read a count, a state or a scope — and the screen suites
 * cannot see that, since they answer `useTranslate` themselves. The guard is
 * the one the background activity (#1209) and the harvesting screens (#1085)
 * already use for their own vocabulary.
 */
const dashboardBlocks = ["dashboard", "historyChart"];

/** the kinds the tiles, the diagrams and the donut of the screen answer */
const inventoryKinds = [
  "WebMapService", "Layer", "WebFeatureService", "FeatureType",
  "CatalogueService", "DatasetMetadataRecord", "ServiceMetadataRecord",
];

/**
 * The name a card, series or arc of the screen carries for a kind: the name of
 * the dashboard, falling back to the plural of the resource, as the screen
 * reads it. Neither answer may be the technical name of the kind.
 */
const kindName = (messages: unknown, resource: string): string | undefined =>
  lodashGet(messages, `dashboard.activity.resourceNames.${resource}`)
  ?? lodashGet(messages, `resources.${resource}.plural`);

/** the words the screen borrows from the vocabulary of other screens */
const borrowedKeys = [
  // the four states a diagram of the screen answers with (#1814)
  "historyChart.asking", "historyChart.error", "historyChart.partial",
  "historyChart.noStatistics",
];

const leafPaths = (value: unknown, prefix = ""): string[] =>
  value !== null && typeof value === "object"
    ? Object.entries(value as Record<string, unknown>).flatMap(([key, child]) =>
        leafPaths(child, prefix === "" ? key : `${prefix}.${key}`),
      )
    : [prefix];

describe("dashboard translations", () => {
  it.each(dashboardBlocks)(
    "%s carries the same keys in English and German",
    block => {
      const english = lodashGet(en, block);
      const german = lodashGet(de, block);

      expect(english, `${block} is missing in en`).toBeDefined();
      expect(german, `${block} is missing in de`).toBeDefined();
      expect(leafPaths(german).sort()).toEqual(leafPaths(english).sort());
    },
  );

  it.each(dashboardBlocks)(
    "%s answers a non-empty string in both languages",
    block => {
      for (const [language, messages] of [["en", en], ["de", de]] as const) {
        for (const path of leafPaths(lodashGet(messages, block))) {
          const value = lodashGet(messages, `${block}.${path}`);
          expect(typeof value, `${block}.${path} of ${language}`).toBe("string");
          expect((value as string).trim(), `${block}.${path} of ${language}`).not.toBe("");
        }
      }
    },
  );

  it.each(borrowedKeys)("%s is answered in both languages", key => {
    for (const [language, messages] of [["en", en], ["de", de]] as const) {
      const value = lodashGet(messages, key);
      expect(typeof value, `${key} of ${language}`).toBe("string");
      expect((value as string).trim(), `${key} of ${language}`).not.toBe("");
    }
  });

  it.each(inventoryKinds)("%s is named, not named after its technical name", resource => {
    for (const [language, messages] of [["en", en], ["de", de]] as const) {
      const name = kindName(messages, resource);
      expect(typeof name, `${resource} of ${language}`).toBe("string");
      expect((name as string).trim(), `${resource} of ${language}`).not.toBe("");
      expect(name, `${resource} of ${language}`).not.toBe(resource);
    }
  });
});
