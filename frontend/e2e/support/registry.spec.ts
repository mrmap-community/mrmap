import { expect, test } from "@playwright/test";
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";

import {
  RESOURCE_NAMES,
  collectionPath,
  createPath,
  documentPath,
  editPath,
  hasListScreen,
  listPath,
  recordNames,
  resourceDefinition,
  resourceOfPath,
  seededName,
  showPath,
  uiOperations,
  type OpenApiDocument,
} from "./registry";

// Unit tests of the resource registry (#1690). Two jobs: the resolution itself
// (success, unknown resource, unknown record, screen-less resource), and the drift
// guard — the table copies facts which live in the application and in the URL
// conf, so every copy is pinned against the file that owns it. A renamed
// collection or a renamed catalog label turns the `unit` project red instead of
// turning a scenario into a 30 second timeout.

// The repository root, found by walking up rather than by counting directories:
// the run documents `playwright test` from `frontend/e2e`, but a reviewer starts
// it from elsewhere and a guessed depth would then read the wrong file.
const MARKER = "frontend/src/components/Resource/Definition.tsx";

const repoRoot = () => {
  let dir = resolve(process.cwd());
  for (let up = 0; up < 8; up += 1) {
    if (existsSync(join(dir, MARKER))) return dir;
    dir = resolve(dir, "..");
  }
  throw new Error(`no repository root above ${process.cwd()} — ${MARKER} is missing`);
};

const read = (relative: string) => readFileSync(join(repoRoot(), relative), "utf8");

const APPLICATION_SOURCE = {
  resources: "frontend/src/components/Resource/Definition.tsx",
  registryUrls: "backend/registry/urls.py",
  notifyUrls: "backend/notify/urls.py",
  german: "frontend/src/i18n/de.ts",
};

test("three distinct resource families resolve from one generic table", () => {
  // The acceptance criterion "≥3 distinct current resources including WMS and
  // metadata": a service, a term list and a metadata record family — each with its
  // own route, its own API prefix and its own list shape — and no per-resource
  // code anywhere below the registry table.
  expect(listPath("wms")).toBe("/WebMapService");
  expect(collectionPath("wms")).toBe("/api/registry/wms");
  expect(listPath("dataset")).toBe("/DatasetMetadataRecord");
  expect(collectionPath("dataset")).toBe("/api/registry/dataset-metadata");
  expect(resourceDefinition("dataset").shape).toBe("explorer");
  expect(listPath("background process")).toBe("/BackgroundProcess");
  expect(collectionPath("background process")).toBe("/api/notify/background-processes");
  expect(resourceDefinition("language").shape).toBe("datagrid");
});

test("a resource is addressable by its business name, its route and its collection", () => {
  for (const name of ["wms", "WMS", "WebMapService", "web map service", "Web Map Services"]) {
    expect(resourceDefinition(name).route, name).toBe("WebMapService");
  }
  for (const name of ["dataset", "DatasetMetadataRecord", "dataset metadata", "datasets"]) {
    expect(resourceDefinition(name).route, name).toBe("DatasetMetadataRecord");
  }
});

test("an unknown resource fails with the resource and the known set", () => {
  expect(() => resourceDefinition("HarvestingUnicorn")).toThrow(/unknown resource "HarvestingUnicorn"/);
  expect(() => resourceDefinition("HarvestingUnicorn")).toThrow(/known: wms, wfs/);
});

test("routes address the list, create dialog, edit dialog and show screen", () => {
  expect(createPath("wms")).toBe("/WebMapService/create");
  expect(editPath("wms", "cd16cc1f/1")).toBe("/WebMapService/cd16cc1f%2F1");
  expect(showPath("wms", "cd16cc1f")).toBe("/WebMapService/cd16cc1f/show");
  expect(documentPath("language", "1")).toBe("/api/registry/languages/1");
});

test("a resource without a show screen refuses one rather than inventing a route", () => {
  expect(() => showPath("language", "1")).toThrow(/"language" has no show screen/);
});

test("the live URL decides which resource a screen belongs to", () => {
  expect(resourceOfPath("/WebMapService/abc/show").collection).toBe("wms");
  expect(resourceOfPath("/DatasetMetadataRecord").shape).toBe("explorer");
  expect(() => resourceOfPath("/NotARegisteredResource")).toThrow(/no resource is registered behind the path/);
});

test("a seeded record is named as a placeholder, never as a uuid", () => {
  expect(seededName("wms")).toBe("{seed.wms.title}");
  expect(seededName("dataset", "title")).toBe("{seed.dataset.title}");
  expect(() => seededName("keyword")).toThrow(/"keyword" has no seeded record/);
  expect(() => seededName("wms", "abstract")).toThrow(/"wms" has no seeded abstract/);
});

test("the record names of both locales are configured where the catalog has them", () => {
  expect(recordNames("wms", "en")).toContain("Web Map Service");
  expect(recordNames("csw", "de")).toContain("Katalogdienst");
  // An empty list is the answer of a silent catalog: react-admin falls back to the
  // resource name, which resourceCandidates() models.
  expect(recordNames("language", "de")).toEqual([]);
});

// A minimal OpenAPI document with one operation set of one resource.
const document = (options: { list?: boolean; create?: boolean; detail?: boolean; edit?: boolean; remove?: boolean }): OpenApiDocument => {
  const listOps: Record<string, unknown> = {};
  const detailOps: Record<string, unknown> = {};
  if (options.list) listOps.get = {};
  if (options.create) listOps.post = {};
  if (options.detail) detailOps.get = {};
  if (options.edit) detailOps.patch = {};
  if (options.remove) detailOps.delete = {};
  return {
    paths: {
      "/api/registry/wms": listOps,
      "/api/registry/wms/{id}": detailOps,
      "/api/registry/languages": { get: {} },
      "/api/notify/background-processes": { get: {} },
    },
  };
};

test("the schema answers which screens exist — and which do not", () => {
  const full = document({ list: true, create: true, detail: true, edit: true, remove: true });
  expect(uiOperations(full, "wms")).toEqual({ list: true, create: true, detail: true, edit: true, delete: true });
  expect(hasListScreen(full, "wms")).toBe(true);

  const readOnly = document({ list: true, detail: true });
  expect(uiOperations(readOnly, "wms")).toEqual({ list: true, create: false, detail: true, edit: false, delete: false });

  expect(uiOperations(full, "language").create).toBe(false);
  expect(uiOperations(document({}), "wms").list).toBe(false);
  expect(uiOperations({}, "wms").list).toBe(false);
});

// ---- drift guards ---------------------------------------------------------
// The table copies four sources. Each check below reads the source and fails when
// the copy no longer says the same thing.

test("every registered route is registered as a resource of the frontend", () => {
  const source = read(APPLICATION_SOURCE.resources);
  for (const name of RESOURCE_NAMES) {
    const { route } = resourceDefinition(name);
    expect(source, `${route} is no longer declared in Definition.tsx`).toMatch(
      new RegExp(`\\{\\s*name:\\s*"${route}"`),
    );
  }
});

test("every collection is a route of the Django URL conf that owns it", () => {
  const registry = read(APPLICATION_SOURCE.registryUrls);
  const notify = read(APPLICATION_SOURCE.notifyUrls);
  for (const name of RESOURCE_NAMES) {
    const definition = resourceDefinition(name);
    const source = definition.apiPrefix === "api/notify" ? notify : registry;
    const quoted = definition.collection.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    expect(source, `${definition.collection} is not registered under ${definition.apiPrefix}`).toMatch(
      new RegExp(`register\\(\\s*r?'${quoted}'`),
    );
  }
});

test("the German record names are still the answers of the German catalog", () => {
  const german = read(APPLICATION_SOURCE.german);
  for (const name of RESOURCE_NAMES) {
    for (const label of resourceDefinition(name).names.de) {
      expect(german, `the de catalog no longer answers "${label}" (${name})`).toContain(`"${label}"`);
    }
  }
});
