// The screens a scenario is allowed to name (#1689), and — since #1690 — the
// resource facts a generic screen step needs. "the dataset list" is
// business-readable; the route behind it is not a fact a feature file should
// carry (contract "Selector policy": no URL fragment in Gherkin). Every screen
// literal lives here, the step resolves the name and the UiAdapter navigates.
//
// One table for both: `SCREENS` was already the route table of the harness, and
// a resource is addressed by its route, so a resource is a screen with one
// extra fact: how a record of it is opened. A second registry next to this table
// would be a second source of truth for the same route (#1690 review, "Required
// simplification"), which is why the resource entries were folded in here.
//
// What is deliberately NOT here: the labels of the screen chrome. A label is
// something the app renders and the harness therefore *observes* — the steps of
// `ui.ts` read it from the browser, so nothing can drift here.

import {
  CSW_PK,
  DATASET_ABSENT_GEOMETRY_PK,
  DATASET_EMPTY_GEOMETRY_PK,
  DATASET_VALID_GEOMETRY_PK,
} from "../helpers/fixtures";

export const SCREENS = {
  portal: "/",
  search: "/search",
  login: "/login",
  dataset_list: "/DatasetMetadataRecord",
  wms_list: "/WebMapService",
  csw_list: "/CatalogueService",
  keyword_list: "/Keyword",
  language_list: "/Language",
  harvesting_list: "/HarvestingJob",
  background_processes: "/BackgroundProcess",
  csw_client: "/csw-client",
} as const;

export type Screen = keyof typeof SCREENS;

export const SCREEN_NAMES = Object.keys(SCREENS);

/** `datagrid` — a react-admin table; `explorer` — the dataset result list. */
export type ListShape = "datagrid" | "explorer";

/**
 * The record operations the harness drives in the browser for a resource
 * (#1692). A resource without this entry is read-only in the Gherkin layer:
 * the record steps refuse it by name rather than guessing a control the
 * screen may not offer. `collection` is the API collection of the resource —
 * the one route fact these steps carry, because the assertions which verify a
 * browser action independently (`the record still exists`, `the record is
 * gone`) and the deterministic cleanup hit the API directly, not the UI.
 */
export type ResourceOperations = {
  /** The API collection of the resource — the route the independent read-back
   * of a browser action and the deterministic cleanup address (#1692). */
  readonly collection: string;
  /** Whether the screen offers creating a record at all (its "create" button
   * and CreateGuesser dialog, mounted only when the app's access check says
   * yes — `ListWithDialogs.tsx`). */
  readonly create?: boolean;
  /** Whether the harness drives deleting a record of this resource. */
  readonly delete?: boolean;
};

/**
 * A resource a generic screen step may name: the screen of its list, how a
 * record of it is opened, and where its title renders.
 *
 * Three facts only, because they are the three the steps cannot derive: which
 * route the name of the step stands for; whether the row of this resource
 * offers the show, the edit or the select action (`components/Resource/
 * Definition.tsx` gives a service a show view, so its row offers the show
 * button; a resource without one is edited in a dialog, so its row offers the
 * edit button); and which column of the datagrid carries the title the
 * scenario names — `DatagridRow` renders the cell of a `TextField` as
 * `column-<source>`, so `titleSource` is the `source` of that column. The
 * explorer renders no columns at all: `ExplorerView.tsx` renders the title as
 * its own `Typography` element inside the row's selecting control, which is
 * why it needs no `titleSource`.
 *
 * All three are asserted against the running SPA by
 * `features/resource-screens.feature`, not copied from a source file (#1690
 * review, finding 5) — which is also why no label lives here: the browser
 * answers those. The list *region* is not here either:
 * `UiAdapter.listRegion()` finds it by the element the application names.
 *
 * A writable resource carries one further fact — `operations` (#1692): the
 * resource table decides *whether* a generic record step may drive create or
 * delete at all, so an unsupported operation fails as "this screen offers no
 * create" rather than as a control which silently never appears.
 */
export type ResourceScreen = { readonly operations?: ResourceOperations } & (
  | {
      readonly screen: Screen;
      readonly shape: "datagrid";
      readonly opens: "show" | "edit";
      readonly titleSource: string;
    }
  | {
      readonly screen: Screen;
      readonly shape: "explorer";
      readonly opens: "select";
    }
);

/**
 * The exercised resources of #1690: three distinct families — a service
 * datagrid, the metadata explorer and a term list — resolved by the same steps
 * and the same adapter, plus the two lists which were already in the smoke
 * matrix. Extend on demand: one row, no new code.
 */
export const RESOURCE_SCREEN: Record<string, ResourceScreen> = {
  wms: { screen: "wms_list", shape: "datagrid", opens: "show", titleSource: "title" },
  csw: { screen: "csw_list", shape: "datagrid", opens: "show", titleSource: "title" },
  dataset: { screen: "dataset_list", shape: "explorer", opens: "select" },
  keyword: {
    screen: "keyword_list",
    shape: "datagrid",
    opens: "edit",
    titleSource: "stringRepresentation",
    operations: { collection: "keywords", create: true, delete: true },
  },
  language: { screen: "language_list", shape: "datagrid", opens: "edit", titleSource: "stringRepresentation" },
};

/**
 * The resource a step named — "wms" or "WebMapService", in any case.
 * Resolution only: the facts stay in `RESOURCE_SCREEN` and the accepted names
 * are exactly the table key and the route it stands for, so a new row is one
 * line and cannot be registered inconsistently. Multi-word spellings are not
 * accepted: the step grammar names a resource with `{word}`, and an alias no
 * step can type is a second source of truth for nothing (#1690 review).
 */
export const resourceScreen = (name: string): ResourceScreen => {
  const normalize = (value: string) => value.toLowerCase().replace(/[\s_]+/g, "");
  const wanted = normalize(name);
  const known = Object.keys(RESOURCE_SCREEN);
  for (const key of known) {
    const route = SCREENS[RESOURCE_SCREEN[key].screen].slice(1);
    if (normalize(key) === wanted || normalize(route) === wanted) return RESOURCE_SCREEN[key];
  }
  throw new Error(`unknown resource "${name}" — known: ${known.join(", ")}`);
};

const screenKey = (screen: string): Screen =>
  screen.toLowerCase().replace(/[\s-]+/g, "_") as Screen;

/** The route of a screen a feature file may name; an unknown screen is a bug. */
export const screenPath = (screen: string): string => {
  const path = SCREENS[screenKey(screen)];
  if (!path) throw new Error(`unknown screen "${screen}" — known: ${SCREEN_NAMES.join(", ")}`);
  return path;
};

/**
 * The resource whose list a route renders, read from the live route rather than
 * from a step's memory. A screen which is not a record list of the mapping
 * answers nothing — `undefined`, never a guessed shape.
 */
export const resourceAtRoute = (path: string): ResourceScreen | undefined => {
  const route = path.replace(/\/+$/, "") || "/";
  return Object.values(RESOURCE_SCREEN).find((entry) => SCREENS[entry.screen] === route);
};

/** How the results of a route are rendered; anything without a list is `datagrid`. */
export const routeShape = (path: string): ListShape =>
  resourceAtRoute(path)?.shape ?? "datagrid";

/**
 * The resource a generic *record* step may drive (#1692), gated on the
 * operation it performs. The table is the single authority for whether an
 * operation exists: a read-only resource answers "offers no create", a typo
 * answers with the known names, and nothing is guessed at a control which may
 * not be on the screen — the failure is the mapping's clear message, not a
 * locator which silently waits for a button nobody rendered.
 */
export const writableScreen = (
  name: string,
  action?: "create" | "delete"
): ResourceScreen & { readonly operations: ResourceOperations } => {
  const resource = resourceScreen(name);
  const operations = resource.operations;
  if (!operations)
    throw new Error(`${name} is read-only in the harness — it carries no operations entry in support/paths.ts`);
  if (action && !operations[action])
    throw new Error(`${name} offers no ${action} — the record steps of #1692 drive only operations the mapping grants`);
  return resource as ResourceScreen & { readonly operations: ResourceOperations };
};

/** The API collection a resource's records live in, for the assertions and the
 * cleanup which verify a browser action outside the browser (#1692). */
export const collectionOf = (name: string): string => writableScreen(name).operations.collection;

/**
 * The routes the harness hard-navigates to, as the names a feature file may
 * use (#941, #947, #1035 — migrated to the Gherkin layer in #1695). The routes
 * — including the seeded PKs some of them address — live here and in
 * helpers/fixtures.ts alone, so the Gherkin layer stays free of URLs and uuids
 * alike. `/service-explorer` and `/viewer` are the map surfaces of #947: the
 * gate boots them by URL, and no menu names them.
 */
export const DEEP_LINKS = {
  "dataset record": `/DatasetMetadataRecord/${DATASET_VALID_GEOMETRY_PK}`,
  "dataset show": `/DatasetMetadataRecord/${DATASET_VALID_GEOMETRY_PK}/show`,
  "dataset show empty": `/DatasetMetadataRecord/${DATASET_EMPTY_GEOMETRY_PK}/show`,
  "dataset show absent": `/DatasetMetadataRecord/${DATASET_ABSENT_GEOMETRY_PK}/show`,
  "dataset create": "/DatasetMetadataRecord/create",
  "wms create": "/WebMapService/create",
  "csw harvesting job": `/CatalogueService/${CSW_PK}/show/HarvestingJob`,
  "background process": "/BackgroundProcess/1/show",
  "failed background processes": "/BackgroundProcess?filter=%7B%22status%22%3A%22failed%22%7D",
  "csw client": "/csw-client",
  "service explorer": "/service-explorer",
  viewer: "/viewer",
} as const;

export type DeepLink = keyof typeof DEEP_LINKS;

/** The route of a deep link a feature file may name; an unknown link is a bug. */
export const deepLinkPath = (name: string): string => {
  const link = DEEP_LINKS[name.toLowerCase() as DeepLink];
  if (!link)
    throw new Error(`unknown deep link "${name}" — known: ${Object.keys(DEEP_LINKS).join(", ")}`);
  return link;
};

