import {
  CSW_PK,
  DATASET_ABSENT_GEOMETRY_PK,
  DATASET_EMPTY_GEOMETRY_PK,
  DATASET_TITLE_ABSENT,
  DATASET_TITLE_EMPTY,
  DATASET_TITLE_VALID,
  DATASET_VALID_GEOMETRY_PK,
  KEYWORD_NAME,
  SEARCH_TERM,
  WMS_PK,
  WMS_TITLE,
} from "../helpers/fixtures";

// Named values of the step grammar (#1688, "Directory layout"): a feature file
// names a value, never a uuid or a string a fixture happens to carry. The seeded
// values come from helpers/fixtures.ts — the same source the plain spec suite
// reads — so the Gherkin layer and the spec layer can never disagree about what
// the acceptance stack is seeded with.

export const NAMED_VALUES: Record<string, string> = {
  "{seed.dataset.title}": DATASET_TITLE_VALID,
  "{seed.dataset.title.empty}": DATASET_TITLE_EMPTY,
  "{seed.dataset.title.absent}": DATASET_TITLE_ABSENT,
  "{seed.dataset.searchterm}": SEARCH_TERM,
  "{seed.wms.title}": WMS_TITLE,
  "{seed.keyword}": KEYWORD_NAME,
  // The ids the deep links and the mixed-geometry routes of #1695 address. A
  // feature file still names no uuid: it names the route, and this table —
  // like every other seed fact — reads the row the acceptance stack pins.
  "{seed.dataset.pk}": DATASET_VALID_GEOMETRY_PK,
  "{seed.dataset.pk.empty}": DATASET_EMPTY_GEOMETRY_PK,
  "{seed.dataset.pk.absent}": DATASET_ABSENT_GEOMETRY_PK,
  "{seed.csw.pk}": CSW_PK,
  "{seed.wms.pk}": WMS_PK,
  // The requests the sort contract of #943/#944/#1035 is proven on. A feature
  // file names the request; the API path stays in code (the same invariant
  // that keeps the routes out of the Gherkin layer).
  "{query.sorted languages}": "/api/registry/languages.*sort=",
  "{query.sorted keywords}": "/api/registry/keywords.*sort=",
  "{query.sorted background processes}": "/api/notify/background-processes.*sort=",
  "{query.titles descending}": "/api/registry/dataset-metadata.*sort=-title",
};

export const NAMED_VALUE_NAMES = Object.keys(NAMED_VALUES);

/** Resolve `{seed.*}` and `{query.*}` placeholders inside a step argument; an unknown name fails loudly. */
export const resolveNamedValue = (value: string): string => {
  const direct = NAMED_VALUES[value];
  if (direct !== undefined) return direct;
  return value.replace(/\{(?:seed|query)\.[a-z. -]+\}/gi, (placeholder) => {
    const named = NAMED_VALUES[placeholder.toLowerCase()];
    if (named === undefined) throw new Error(`unknown named value "${placeholder}" — known: ${NAMED_VALUE_NAMES.join(", ")}`);
    return named;
  });
};
