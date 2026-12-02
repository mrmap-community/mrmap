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
 * A resource a generic screen step may name: the screen of its list and how a
 * record of it is opened.
 *
 * Two facts only, because they are the two the steps cannot derive: which route
 * the name of the step stands for, and whether the row of this resource offers
 * the show or the edit action. `components/Resource/Definition.tsx` gives a
 * service a show view, so its row offers the show button; a resource without one
 * is edited in a dialog, so its row offers the edit button. Both are asserted
 * against the running SPA by `features/resource-screens.feature`, not copied
 * from a source file (#1690 review, finding 5) — which is also why no label and
 * no collection lives here: the browser answers those.
 *
 * The list *region* is not here either: `UiAdapter.screenRegion()` and the row
 * locators find those by the roles and classes the application renders.
 */
export interface ResourceScreen {
  readonly screen: Screen;
  readonly shape: ListShape;
  readonly opens: "show" | "edit" | "select";
}

/**
 * The exercised resources of #1690: three distinct families — a service
 * datagrid, the metadata explorer and a term list — resolved by the same steps
 * and the same adapter, plus the two lists which were already in the smoke
 * matrix. Extend on demand: one row, no new code.
 */
export const RESOURCE_SCREEN: Record<string, ResourceScreen> = {
  wms: { screen: "wms_list", shape: "datagrid", opens: "show" },
  csw: { screen: "csw_list", shape: "datagrid", opens: "show" },
  dataset: { screen: "dataset_list", shape: "explorer", opens: "select" },
  keyword: { screen: "keyword_list", shape: "datagrid", opens: "edit" },
  language: { screen: "language_list", shape: "datagrid", opens: "edit" },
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

const resourceOfRoute = (path: string): ResourceScreen | undefined => {
  const route = path.replace(/\/+$/, "") || "/";
  return Object.values(RESOURCE_SCREEN).find((entry) => SCREENS[entry.screen] === route);
};

/** How the results of a route are rendered; anything without a list is `datagrid`. */
export const routeShape = (path: string): ListShape =>
  resourceOfRoute(path)?.shape ?? "datagrid";

