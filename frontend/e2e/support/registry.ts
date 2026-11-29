// The resource registry (#1690): the one place of the Gherkin layer which knows
// how a MrMap resource is addressed — the React-Admin route of its screens, the
// JSON:API collection behind them, the business name of its records and the
// locale the screen renders them in.
//
// Why a registry and not more per-scenario selectors: the contract of #1688
// ("Resource adapters") lets an adapter know these four facts and nothing else,
// and forbids a feature file from naming a route, a class or an id. Reading the
// four facts off `components/Resource/Definition.tsx`, `registry/urls.py` and the
// two i18n catalogs is therefore the smallest thing that works — no second
// runner, no code generation and no schema mirror. `registry.spec.ts` fails when
// a copy drifts from the application files it names, which is what keeps this a
// table instead of a second source of truth.
//
// Two sources are deliberately NOT copied here:
// - the OpenAPI document decides which screens exist at all (`list_<Resource>`,
//   `create_<Resource>`, …) — the frontend enriches the same table that way in
//   `components/MrMapFrontend.tsx`, and `uiOperations()` asks the live document
//   rather than trusting this table;
// - the seeded records stay in `helpers/fixtures.ts`, which the behave fixtures
//   pin by primary key. A record is named here as a `{seed.*}` placeholder and
//   resolved by `support/namedValues.ts`.

/** How the results of a screen are rendered by the application. */
export type ListShape = "datagrid" | "explorer";

/**
 * One resource a feature file may name.
 *
 * `route` is the React-Admin resource route (`/<Resource>`), `collection` the
 * JSON:API collection of the API. They differ per resource on purpose: the route
 * is a frontend contract, the collection a backend one, and guessing one from the
 * other is how a step starts to assert on the wrong document.
 */
export interface ResourceDefinition {
  /** The React-Admin resource name, which is the URL segment of its screens. */
  readonly route: string;
  /** The URL prefix of the Django app which owns the collection. */
  readonly apiPrefix: "api/registry" | "api/notify";
  /** The collection path below that prefix. */
  readonly collection: string;
  /** Whether the list screen is a datagrid or the explorer result list. */
  readonly shape: ListShape;
  /** The `ra.action.*` key of the action which opens a record, when it has one. */
  readonly openAction?: "ra.action.show" | "ra.action.edit";
  /**
   * The names the application's catalog renders for a record of this resource,
   * per locale. An empty list is an answer, not a gap: react-admin falls back to
   * the resource name when the catalog is silent, and `resourceCandidates()`
   * models that fallback. `registry.spec.ts` pins these strings against the two
   * catalogs, so they are verified copies rather than hopes.
   */
  readonly names: Record<"en" | "de", string[]>;
  /** Records of the acceptance seed this resource has, as `{seed.*}` placeholders. */
  readonly seeded?: Record<string, string>;
}

/** `ra.action.show` for a screen with a show view, `ra.action.edit` for a dialog-only list. */
const SHOW: "ra.action.show" = "ra.action.show";
const EDIT: "ra.action.edit" = "ra.action.edit";

const REGISTRY = {
  wms: {
    route: "WebMapService",
    apiPrefix: "api/registry",
    collection: "wms",
    shape: "datagrid",
    openAction: SHOW,
    names: { en: ["Web Map Service", "Web Map Services"], de: ["Web Map Service", "Web Map Services"] },
    seeded: { title: "{seed.wms.title}" },
  },
  wfs: {
    route: "WebFeatureService",
    apiPrefix: "api/registry",
    collection: "wfs",
    shape: "datagrid",
    openAction: SHOW,
    names: { en: ["Web Feature Service", "Web Feature Services"], de: ["Web Feature Service", "Web Feature Services"] },
  },
  csw: {
    route: "CatalogueService",
    apiPrefix: "api/registry",
    collection: "csw",
    shape: "datagrid",
    openAction: SHOW,
    names: { en: ["Catalogue Service"], de: ["Katalogdienst", "Katalogdienste"] },
  },
  harvesting_job: {
    route: "HarvestingJob",
    apiPrefix: "api/registry",
    collection: "harvesting/harvesting-jobs",
    shape: "datagrid",
    openAction: SHOW,
    names: { en: ["Harvesting run", "Harvesting runs"], de: ["Datenübernahme", "Datenübernahmen"] },
  },
  background_process: {
    route: "BackgroundProcess",
    apiPrefix: "api/notify",
    collection: "background-processes",
    shape: "datagrid",
    openAction: SHOW,
    names: { en: [], de: [] },
  },
  // metadata records are the explorer list, and the record a scenario names is
  // the seeded title — the same constant helpers/fixtures.ts carries.
  dataset: {
    route: "DatasetMetadataRecord",
    apiPrefix: "api/registry",
    collection: "dataset-metadata",
    shape: "explorer",
    openAction: SHOW,
    names: { en: [], de: [] },
    seeded: { title: "{seed.dataset.title}" },
  },
  service_metadata: {
    route: "ServiceMetadataRecord",
    apiPrefix: "api/registry",
    collection: "service-metadata",
    shape: "explorer",
    openAction: SHOW,
    names: { en: [], de: [] },
  },
  application_metadata: {
    route: "ApplicationMetadataRecord",
    apiPrefix: "api/registry",
    collection: "application-metadata",
    shape: "explorer",
    openAction: SHOW,
    names: { en: [], de: [] },
  },
  keyword: {
    route: "Keyword",
    apiPrefix: "api/registry",
    collection: "keywords",
    shape: "datagrid",
    openAction: EDIT,
    names: { en: [], de: [] },
  },
  language: {
    route: "Language",
    apiPrefix: "api/registry",
    collection: "languages",
    shape: "datagrid",
    openAction: EDIT,
    names: { en: [], de: [] },
  },
} as const satisfies Record<string, ResourceDefinition>;

export type ResourceName = keyof typeof REGISTRY;

export const RESOURCE_NAMES = Object.keys(REGISTRY) as ResourceName[];

/** The business names a feature file may use for one resource. */
const ALIASES: Partial<Record<ResourceName, string[]>> = {
  dataset: ["datasetmetadatarecord", "datasetmetadata", "datasets"],
  service_metadata: ["servicemetadatarecord", "servicemetadata"],
  application_metadata: ["applicationmetadatarecord", "applicationmetadata"],
  background_process: ["backgroundprocess", "backgroundprocesses", "background_processes"],
  harvesting_job: ["harvestingjob", "harvestingjobs"],
  csw: ["catalogueservice", "catalogue_service", "catalogue"],
  wms: ["webmapservice"],
  wfs: ["webfeatureservice"],
};

const normalize = (value: string) => value.toLowerCase().replace(/[\s_-]+/g, "");

const lookup = new Map<string, ResourceName>();
for (const name of RESOURCE_NAMES) {
  lookup.set(normalize(name), name);
  lookup.set(normalize(REGISTRY[name].route), name);
  lookup.set(normalize(REGISTRY[name].collection), name);
  lookup.set(normalize(REGISTRY[name].collection.split("/").pop() ?? ""), name);
  for (const alias of ALIASES[name] ?? []) lookup.set(normalize(alias), name);
  // a step that names a record in the language of the screen ("the Web Map
  // Services list") resolves too — the catalog answers are aliases, not keys
  for (const locale of ["en", "de"] as const) for (const label of REGISTRY[name].names[locale]) lookup.set(normalize(label), name);
}

/**
 * The definition of a resource a feature file names — "WMS", "the wms list",
 * "DatasetMetadataRecord" and "dataset metadata" all resolve to one entry.
 * An unknown resource is a bug in the step or the registry, never a fallback.
 */
export const resourceDefinition = (name: string): ResourceDefinition => {
  const key = lookup.get(normalize(name));
  if (!key) {
    throw new Error(
      `unknown resource "${name}" — known: ${RESOURCE_NAMES.join(", ")} ` +
      `(each also answers with its React-Admin route and its JSON:API collection)`,
    );
  }
  return REGISTRY[key];
};

/** The resource behind a live URL: `/WebMapService/…` is the WMS resource. */
export const resourceOfPath = (path: string): ResourceDefinition => {
  const segment = path.replace(/^\/+|\/+$/g, "").split("/")[0] ?? "";
  const key = lookup.get(normalize(segment));
  if (!key) throw new Error(`no resource is registered behind the path "/${segment}"`);
  return REGISTRY[key];
};

/** The list screen of a resource. */
export const listPath = (name: string) => `/${resourceDefinition(name).route}`;

/** The create dialog of a resource, reached from its list. */
export const createPath = (name: string) => `${listPath(name)}/create`;

/** The edit dialog of one record of a resource. */
export const editPath = (name: string, id: string) => `${listPath(name)}/${encodeURIComponent(id)}`;

/** The show screen of one record of a resource, when its list opens a show screen. */
export const showPath = (name: string, id: string) => {
  const definition = resourceDefinition(name);
  if (definition.openAction !== SHOW) {
    throw new Error(`"${name}" has no show screen — its list opens ${definition.openAction ?? "nothing"}`);
  }
  return `${listPath(name)}/${encodeURIComponent(id)}/show`;
};

/** The JSON:API collection of a resource, with the API prefix. */
export const collectionPath = (name: string) => `/${resourceDefinition(name).apiPrefix}/${resourceDefinition(name).collection}`;

/** The detail document of one record. */
export const documentPath = (name: string, id: string) => `${collectionPath(name)}/${encodeURIComponent(id)}`;

/** The `{seed.*}` placeholder of one named record of the acceptance seed. */
export const seededName = (name: string, record = "title"): string => {
  const seeded = resourceDefinition(name).seeded;
  if (!seeded) {
    const withRecords = RESOURCE_NAMES.filter((resource) => resourceDefinition(resource).seeded !== undefined);
    throw new Error(`"${name}" has no seeded record — the acceptance seed names: ${withRecords.join(", ")}`);
  }
  const placeholder = seeded[record];
  if (!placeholder) throw new Error(`"${name}" has no seeded ${record} — known: ${Object.keys(seeded).join(", ")}`);
  return placeholder;
};

/**
 * The accessible name of the records of a resource in one locale.
 *
 * Both locales are consulted by the adapter, because a scenario which switched
 * the UI language must still reach the same control (#1690 acceptance: locale and
 * i18n dependent labels handled deterministically). The lists come from the two
 * catalogs; the test of this module pins them against `src/i18n/{en,de}.ts`.
 */
export const recordNames = (name: string, locale: "en" | "de" = "en"): string[] =>
  [...resourceDefinition(name).names[locale]];

/** A resource has to be present in the live schema to be addressable at all. */
export interface OpenApiDocument {
  paths?: Record<string, Record<string, unknown>>;
}

/**
 * The UI-relevant operations of one resource, read from the live OpenAPI document.
 *
 * `list` / `create` / `edit` / `delete` here answer what the application itself
 * asks before it renders a button: `components/MrMapFrontend.tsx` derives
 * `hasList` / `hasCreate` / `hasEdit` / `hasDelete` from the `list_`, `create_`,
 * `partial_update_` and `destroy_` operations of the resource. They are matched by
 * path and method rather than by `operationId`, so that renaming an operation id
 * cannot silently blind the harness; a renamed *path* still shows up as a missing
 * screen. A scenario can therefore not assert on a screen the deployment does not
 * have: a missing operation is reported as a missing operation, not as a missing
 * control.
 */
export const uiOperations = (document: OpenApiDocument, name: string) => {
  const definition = resourceDefinition(name);
  const base = `/${definition.apiPrefix}/${definition.collection}`;
  const paths = document.paths ?? {};
  const found: Record<"list" | "create" | "detail" | "edit" | "delete", boolean> = {
    list: false,
    create: false,
    detail: false,
    edit: false,
    delete: false,
  };
  for (const [path, operations] of Object.entries(paths)) {
    if (path !== base && !path.startsWith(`${base}/{`)) continue;
    const collectionLevel = path === base;
    if (collectionLevel) {
      if (operations.get) found.list = true;
      if (operations.post) found.create = true;
    } else {
      if (operations.get) found.detail = true;
      if (operations.patch) found.edit = true;
      if (operations.delete) found.delete = true;
    }
  }
  return found;
};

/** A resource whose list the deployment can render, as the application decides it. */
export const hasListScreen = (document: OpenApiDocument, name: string) => uiOperations(document, name).list;
