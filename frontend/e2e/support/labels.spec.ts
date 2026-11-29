import { expect, test } from "@playwright/test";
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";

import { ACTION_LABELS, SUPPORTED_LOCALES, actionCandidates, localeFromStorage, resourceCandidates } from "./labels";

// Unit tests of the label layer (#1690): the German answers are verified against
// the application's own catalog, because that catalog is hand-translated and is
// where an accessible name silently drifts. The English answers of react-admin's
// own catalog are pinned by their shape instead — the harness has no dependency on
// `ra-language-english` (README §1: no application imports), so a copy would be a
// third source of truth; what is checked here is that every action names at least
// one candidate per locale and that the catalog key it comes from is a real
// `ra.action.*` key.

const MARKER = "frontend/src/i18n/de.ts";

const repoRoot = () => {
  let dir = resolve(process.cwd());
  for (let up = 0; up < 8; up += 1) {
    if (existsSync(join(dir, MARKER))) return dir;
    dir = resolve(dir, "..");
  }
  throw new Error(`no repository root above ${process.cwd()} — ${MARKER} is missing`);
};

const germanCatalog = () => readFileSync(join(repoRoot(), MARKER), "utf8");

test("every action label answers a candidate in every supported locale", () => {
  for (const action of Object.keys(ACTION_LABELS) as (keyof typeof ACTION_LABELS)[]) {
    for (const locale of SUPPORTED_LOCALES) {
      expect(ACTION_LABELS[action].candidates[locale].length, `${action} has no ${locale} candidate`).toBeGreaterThan(0);
    }
    expect(ACTION_LABELS[action].key, `${action} must name its catalog key`).toMatch(/^ra\./);
  }
});

test("the German candidates are still the answers of the German catalog", () => {
  const catalog = germanCatalog();
  const drift: string[] = [];
  let verified = 0;
  for (const action of Object.keys(ACTION_LABELS) as (keyof typeof ACTION_LABELS)[]) {
    const { key } = ACTION_LABELS[action];
    // Only a key the catalog actually owns can drift. The application overrides
    // `ra.action.*` and `resources.*`; everything else — `ra.sort.sort_by_field`
    // is the one here — comes from react-admin's own English catalog, so asserting
    // it against the German file would test a translation that does not exist.
    if (!catalog.includes(`${key.split(".").pop()}:`)) continue;
    verified += 1;
    const answers = ACTION_LABELS[action].candidates.de;
    if (!answers.some((answer) => catalog.includes(`"${answer}"`))) drift.push(`${action}: ${answers.join(" / ")}`);
  }
  // a check which verified nothing would pass by accident
  expect(verified, "no label was verified against the German catalog").toBeGreaterThan(5);
  expect(drift, "i18n/de.ts no longer answers these labels").toEqual([]);
});

test("the candidates of both locales merge into the lookup set", () => {
  const save = actionCandidates("save");
  expect(save).toContain("Save");
  expect(save).toContain("Speichern");
  // de-duplicated, so a label which is identical in both languages is one candidate
  expect(new Set(save).size).toBe(save.length);
});

test("the locale is read the way the application's provider stores it", () => {
  expect(localeFromStorage("de")).toBe("de");
  expect(localeFromStorage("en")).toBe("en");
  // an unset locale is what i18nProvider.getLocale() answers — English
  expect(localeFromStorage(null)).toBe("en");
  expect(localeFromStorage("fr")).toBe("en");
});

test("resource names fall back to the resource name when the catalog is silent", () => {
  // The fallback of react-admin: an untranslated key answers the key itself, and
  // matching that against the screen would never find anything.
  expect(resourceCandidates("WebMapService", {})).toEqual(["WebMapService"]);
  expect(resourceCandidates("WebMapService", { name: "resources.WebMapService.name" })).toEqual(["WebMapService"]);
  // the order is the order react-admin asks the catalog in: name, singular, plural
  expect(resourceCandidates("WebMapService", { plural: "Web Map Services", singular: "Web Map Service" })).toEqual([
    "WebMapService",
    "Web Map Service",
    "Web Map Services",
  ]);
  expect(new Set(resourceCandidates("WebMapService", { name: "WebMapService" })).size).toBe(1);
});
