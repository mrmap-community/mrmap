// Locale-aware labels of the selector layer (#1690).
//
// A React-Admin screen renders its chrome from the i18n catalog, so an accessible
// name is only stable per locale: the same save button answers "Save" after
// `ra-language-english` and "Speichern" after the `ra.action` branch of
// `frontend/src/i18n/de.ts`. A selector which hardcodes one of them is red the
// moment a scenario — or an operator — switches the language, which is the
// failure mode #1690 lists as "locale/i18n-dependent labels handled
// deterministically".
//
// The harness stays outside the application (own pinned package.json, no app
// imports — README §1), so the catalogs cannot be imported here. Instead every
// label is a candidate *set* per locale, and the selector layer matches any
// candidate anchored and case-insensitively. `labels.spec.ts` pins the German
// candidates against `frontend/src/i18n/de.ts` — the hand-translated file where a
// name actually drifts — so a renamed label turns the unit project red instead of
// turning a scenario into a timeout. The English answers come from react-admin's
// own `ra-language-english`, which the harness has no dependency on and therefore
// does not copy: only the keys and the shape of the set are asserted there.

export type Locale = "en" | "de";

export const SUPPORTED_LOCALES: Locale[] = ["en", "de"];

/** The storage key the i18n provider of the application reads and writes. */
export const LOCALE_STORAGE_NAME = "RaStore.locale";

/**
 * The catalog keys of the chrome a scenario interacts with.
 *
 * `action` keys are `ra.action.*` of react-admin's catalog, `resource` keys are
 * `resources.<Route>.<field>` of the application's own catalog. Keeping the key
 * rather than only the string is what lets a test verify the string still exists
 * in the catalog it came from.
 */
export interface LabelKey {
  readonly key: string;
  readonly candidates: Record<Locale, string[]>;
}

/** English answers of react-admin's own catalog; German of the app's `ra.action`. */
export const ACTION_LABELS = {
  save: { key: "ra.action.save", candidates: { en: ["Save", "Save & add another"], de: ["Speichern"] } },
  create: { key: "ra.action.create", candidates: { en: ["Create"], de: ["Erstellen", "Neu"] } },
  edit: { key: "ra.action.edit", candidates: { en: ["Edit"], de: ["Bearbeiten"] } },
  show: { key: "ra.action.show", candidates: { en: ["Show"], de: ["Anzeigen", "Details"] } },
  delete: { key: "ra.action.delete", candidates: { en: ["Delete"], de: ["Löschen"] } },
  cancel: { key: "ra.action.cancel", candidates: { en: ["Cancel"], de: ["Abbrechen"] } },
  close: { key: "ra.action.close", candidates: { en: ["Close"], de: ["Schließen"] } },
  export: { key: "ra.action.export", candidates: { en: ["Export", "Export CSV"], de: ["Exportieren"] } },
  addFilter: { key: "ra.action.add_filter", candidates: { en: ["Add filter"], de: ["Filter hinzufügen"] } },
  // the sort control of a react-admin list is a button whose label is the
  // translated field plus the direction; the app's catalog carries the German word
  // the de catalog answers no `ra.sort` key, so a German screen renders the
  // English answer — which is exactly what a candidate set has to survive
  sort: { key: "ra.sort.sort_by_field", candidates: { en: ["Sort", "Sort by"], de: ["Sort", "Sort by"] } },
  confirm: { key: "ra.action.confirm", candidates: { en: ["OK", "Confirm"], de: ["Bestätigen"] } },
} as const satisfies Record<string, LabelKey>;

export type ActionLabel = keyof typeof ACTION_LABELS;

/**
 * The catalog fields which can name the records of a resource.
 *
 * React-Admin asks `resources.<name>.name`, then `.singular`, then `.plural`
 * (and falls back to the resource name itself when the catalog answers nothing,
 * which is why the route is always a candidate too). `resourceLabels()` collects
 * them; the application's `Definition.tsx` may override the whole label through
 * `options.label`, which is a catalog key as well and therefore a candidate.
 */
const RESOURCE_NAME_FIELDS = ["name", "singular", "plural"] as const;

/**
 * The candidate accessible names of the chrome of one action, both locales
 * merged. Merged because the harness starts in the locale the storage state
 * carries (`RaStore.locale`), and a scenario which never touched the language
 * switch must not depend on which one that is.
 */
export const actionCandidates = (action: ActionLabel): string[] => {
  const { candidates } = ACTION_LABELS[action];
  return [...new Set(SUPPORTED_LOCALES.flatMap((locale) => candidates[locale]))];
};

/**
 * The candidate accessible names of a resource, given the catalog answers of the
 * application for it.
 *
 * `catalog` is what the page's own translate of `resources.<route>.<field>`
 * answered (see `ResourceAdapter.resourceLabels`); an untranslated key answers
 * the key itself, exactly as `providers/i18nProvider.ts` does, and such an answer
 * is dropped here rather than matched against the screen.
 */
export const resourceCandidates = (route: string, catalog: Record<string, string> = {}): string[] => {
  const answered = RESOURCE_NAME_FIELDS.map((field) => catalog[field])
    .filter((value) => value !== undefined && value !== "" && !value.startsWith("resources."));
  return [...new Set([route, ...answered])];
};

/** The current UI locale of a page, as the application's provider stores it. */
export const localeFromStorage = (stored: string | null): Locale => (stored === "de" ? "de" : "en");
