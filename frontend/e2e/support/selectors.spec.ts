import { expect, test } from "@playwright/test";

import {
  SelectorError,
  describeSelector,
  evidencePath,
  nameMatcher,
  requireCandidates,
  requireUnique,
  resolveScope,
  testIdValue,
  uniqueControl,
  UI_CONFIG,
  type EvidenceWriter,
  type ListRows,
  type SelectorContext,
  type SelectorKind,
  type SemanticQuery,
} from "./selectors";

// Unit tests of the selector resolution (#1690 acceptance: "unit tests exercise
// common success, absent, duplicate-label and nested-dialog cases").
//
// They run against a tiny in-process model of a screen rather than a browser: the
// behaviour under test is the *resolution* — how many elements answered, which
// scope was chosen, what a failure says — and that is exactly what must be
// deterministic and cheap. `ResourceAdapter` wires the same functions to a real
// Playwright `Locator`, which satisfies `SemanticQuery` structurally.

/** One element of the modelled screen, with the controls nested inside it. */
interface FakeElement {
  text: string;
  roles?: Partial<Record<SelectorKind, string[]>>;
  labels?: Record<string, number>;
}

class FakeQuery implements SemanticQuery<FakeQuery> {
  constructor(
    readonly elements: FakeElement[],
    private readonly log: string[] = [],
    private readonly label = "screen",
  ) {}

  count() {
    return Promise.resolve(this.elements.length);
  }

  allInnerTexts() {
    return Promise.resolve(this.elements.map((element) => element.text));
  }

  first() {
    return new FakeQuery(this.elements.slice(0, 1), this.log, `${this.label}/first`);
  }

  last() {
    return new FakeQuery(this.elements.slice(-1), this.log, `${this.label}/last`);
  }

  getByRole(role: SelectorKind, options?: { name?: RegExp | string }) {
    this.log.push(`role:${role}${options?.name instanceof RegExp ? `:${options.name.source}` : ""}`);
    const collected: FakeElement[] = [];
    for (const element of this.elements) {
      for (const name of element.roles?.[role] ?? []) {
        const matches = options?.name === undefined || (options.name instanceof RegExp ? options.name.test(name) : name === options.name);
        if (matches) collected.push({ text: name, roles: element.roles === undefined ? undefined : nestedOf(element, role) });
      }
    }
    return new FakeQuery(collected, this.log, `${this.label}[${role}]`);
  }

  getByLabel(label: string, _options?: { exact?: boolean }) {
    this.log.push(`label:${label}`);
    const count = this.elements.reduce((total, element) => total + (element.labels?.[label] ?? 0), 0);
    return new FakeQuery(Array.from({ length: count }, () => ({ text: label })), this.log, `${this.label}[label=${label}]`);
  }
}

/** The controls nested inside an element, minus the role the query already matched. */
const nestedOf = (element: FakeElement, matched: SelectorKind): Partial<Record<SelectorKind, string[]>> => {
  const rest: Partial<Record<SelectorKind, string[]>> = { ...element.roles };
  delete rest[matched];
  return rest;
};

/**
 * The screen a scenario stands on. Chrome controls live on the body element; each
 * open dialog is its own element, so a control of the page is genuinely *not*
 * inside a dialog — the nesting the resolution has to respect.
 */
const screen = (options: {
  dialogs?: Array<{ title: string; buttons?: string[] }>;
  buttons?: string[];
  labels?: Record<string, number>;
  main?: number;
} = {}) => {
  const body: FakeElement = {
    text: "body",
    roles: {
      button: options.buttons ?? [],
      main: Array.from({ length: options.main ?? 0 }, (_, index) => `main-${index}`),
    },
    labels: options.labels ?? {},
  };
  const dialogs: FakeElement[] = (options.dialogs ?? []).map((dialog) => ({
    text: dialog.title,
    roles: { dialog: [dialog.title], button: dialog.buttons ?? [] },
  }));
  return { host: new FakeQuery([body, ...dialogs], [], "screen"), dialogs: options.dialogs ?? [] };
};

const listRows = (datagrid: string[] = [], explorer: string[] = []): ListRows<FakeQuery> => ({
  datagrid: () => new FakeQuery(datagrid.map((text) => ({ text })), [], "datagrid"),
  explorer: () => new FakeQuery(explorer.map((text) => ({ text })), [], "explorer"),
});

const context = (over: Partial<SelectorContext> = {}): SelectorContext => ({
  resource: "wms (WebMapService)",
  control: "save button",
  kind: "button",
  candidates: ["Save", "Speichern"],
  path: "/WebMapService",
  ...over,
});

const fakePage = (captured: string[] = [], fail = false): EvidenceWriter => ({
  url: () => "http://localhost:18085/WebMapService/create",
  screenshot: ({ path }) => {
    if (fail) return Promise.reject(new Error("browser gone"));
    captured.push(path);
    return Promise.resolve(undefined);
  },
});

const rejected = async (attempt: Promise<unknown>) =>
  attempt.then(
    () => undefined,
    (reason: unknown) => reason,
  );

test("one matching control resolves to that control", async () => {
  const { host } = screen({ buttons: ["Save", "Cancel"] });
  const found = await uniqueControl(host, "button", "save button", ["Save", "Speichern"], { resource: "wms" }, "page");
  expect(await found.allInnerTexts()).toEqual(["Save"]);
});

test("a control which is absent fails with resource, control and the candidates tried", async () => {
  const captured: string[] = [];
  const { host } = screen({ buttons: ["Cancel"] });
  const reason = await rejected(requireUnique(host.getByRole("button", { name: nameMatcher(["Save", "Speichern"]) }), context(), fakePage(captured)));
  expect(reason).toBeInstanceOf(SelectorError);
  const failure = reason as SelectorError;
  expect(failure.failure).toBe("missing");
  expect(failure.message).toContain('resource "wms (WebMapService)"');
  expect(failure.message).toContain('"save button"');
  expect(failure.message).toContain('tried button named "Save", "Speichern"');
  expect(failure.message).toContain("screen /WebMapService");
  // the evidence #1690 asks for: a screenshot path is named and was written
  expect(failure.evidence).toBeTruthy();
  expect(captured).toHaveLength(1);
  expect(captured[0]).toContain("wms-webmapservice-save-button-missing");
});

test("a duplicated accessible name is ambiguous, never silently picked", async () => {
  // Two "Save" buttons: `first()` would be green and assert nothing, so the
  // resolution refuses it and names both matches.
  const { host } = screen({ buttons: ["Save", "Save"] });
  const failure = (await rejected(requireUnique(host.getByRole("button"), context(), fakePage()))) as SelectorError;
  expect(failure.failure).toBe("ambiguous");
  expect(failure.matches).toEqual(["Save", "Save"]);
  expect(failure.message).toContain("2 button elements");
  expect(failure.message).toContain("positional pick is forbidden");
});

test("an ambiguous lookup inside a scope names the scope", async () => {
  const { host } = screen({ buttons: ["Save", "Save"] });
  const failure = (await rejected(uniqueControl(host, "button", "save button", ["Save"], { resource: "wms" }, "dialog"))) as SelectorError;
  expect(failure.message).toContain("scope dialog");
});

test("an anchored matcher keeps a short label from matching a longer one", async () => {
  const matcher = nameMatcher(["Save"]);
  expect(matcher?.test("Save")).toBe(true);
  expect(matcher?.test("  save ")).toBe(true);
  expect(matcher?.test("Save & add another")).toBe(false);
  expect(nameMatcher(["Save", "Speichern"])?.test("Speichern")).toBe(true);
  expect(nameMatcher([])).toBeUndefined();
  expect(nameMatcher(["  "])).toBeUndefined();
  // regex characters of a label stay literal
  expect(nameMatcher(["Abort (50%)"])?.test("Abort (50%)")).toBe(true);
  expect(nameMatcher(["Abort (50%)"])?.test("Abort 50")).toBe(false);
});

test("a candidate list without an answer is a configuration bug, not a miss", () => {
  expect(() => requireCandidates([], context({ control: "export button" }))).toThrow(
    /no accessible name is configured for the button "export button"/,
  );
});

test("no dialog means the page scope, one dialog means the dialog scope", async () => {
  const plain = await resolveScope(screen({ buttons: ["Save"] }).host, listRows(["row"]), "page");
  expect(plain.name).toBe("page");

  const opened = screen({ buttons: ["Save"], dialogs: [{ title: "Edit WMS1", buttons: ["Save"] }] });
  const scoped = await resolveScope(opened.host, listRows(["row"]), "page");
  expect(scoped.name).toBe("dialog");
  expect(await scoped.locator.allInnerTexts()).toEqual(["Edit WMS1"]);
});

test("the control of the page scope is not reachable while a dialog is open", async () => {
  // The save button of the list behind the dialog must not satisfy the step —
  // the dialog owns the screen, and the page-level control is nested nowhere in it.
  const opened = screen({ buttons: ["Save"], dialogs: [{ title: "Edit WMS1", buttons: [] }] });
  const scoped = await resolveScope(opened.host, listRows(["row"]), "page");
  const failure = (await rejected(uniqueControl(scoped.locator, "button", "save button", ["Save"], { resource: "wms" }, "dialog"))) as SelectorError;
  expect(failure.failure).toBe("missing");
  expect(failure.context.scope).toBe("dialog");
});

test("the top of a nested dialog stack is the reachable one", async () => {
  // react-admin's edit dialog with a delete-confirm on top: two dialogs, and only
  // the last one answers. This is the nested-dialog case of #1690 — several
  // dialogs are not an ambiguity, "which one is on top" has one answer.
  const opened = screen({
    buttons: ["Save"],
    dialogs: [
      { title: "Edit WMS1", buttons: ["Save", "Delete"] },
      { title: "Delete WMS1", buttons: ["Delete", "Cancel"] },
    ],
  });
  const scope = await resolveScope(opened.host, listRows([]), "page");
  expect(await scope.locator.allInnerTexts()).toEqual(["Delete WMS1"]);

  const confirm = await uniqueControl(scope.locator, "button", "confirm delete", ["Delete"], { resource: "wms" }, "dialog");
  expect(await confirm.allInnerTexts()).toEqual(["Delete"]);
});

test("asking for a dialog which is not open fails instead of falling back to the page", async () => {
  const failure = (await rejected(resolveScope(screen({ buttons: ["Save"] }).host, listRows(["row"]), "dialog"))) as SelectorError;
  expect(failure).toBeInstanceOf(SelectorError);
  expect(failure.failure).toBe("missing");
  expect(failure.context.scope).toBe("dialog");
});

test("the list scope is the datagrid rows, the explorer keeps its own rows", async () => {
  const list = await resolveScope(screen().host, listRows(["WMS1"], ["dataset-result-1"]), "list");
  expect(list.name).toBe("list");
  expect(await list.locator.allInnerTexts()).toEqual(["WMS1"]);
  expect(await listRows(["WMS1"], ["dataset-result-1"]).explorer().allInnerTexts()).toEqual(["dataset-result-1"]);
});

test("the show scope uses the main region and survives a screen without one", async () => {
  const withMain = await resolveScope(screen({ main: 1 }).host, listRows(), "show");
  expect(withMain.name).toBe("show");
  expect(await withMain.locator.allInnerTexts()).toEqual(["main-0"]);

  const withoutMain = await resolveScope(screen().host, listRows(), "show");
  expect(await withoutMain.locator.allInnerTexts()).toEqual(["body"]);
});

test("a field is found by its label, and twice on screen is ambiguous", async () => {
  const unique = await requireUnique(screen({ labels: { Title: 1 } }).host.getByLabel("Title", { exact: true }), context({ control: 'field "Title"', kind: "textbox", candidates: ["Title"] }), fakePage());
  expect(await unique.allInnerTexts()).toEqual(["Title"]);

  const failure = (await rejected(requireUnique(screen({ labels: { Title: 2 } }).host.getByLabel("Title", { exact: true }), context({ control: 'field "Title"' })))) as SelectorError;
  expect(failure.failure).toBe("ambiguous");
});

test("a failing screenshot never hides the selector failure", async () => {
  const failure = (await rejected(requireUnique(screen().host.getByRole("button"), context(), fakePage([], true)))) as SelectorError;
  expect(failure.failure).toBe("missing");
  expect(failure.evidence).toBeUndefined();
  expect(failure.message).not.toContain("screenshot:");
});

test("the data-testid convention stays off unless the run activates it (#1688 policy)", () => {
  // production code carries no test ids, so a selector must never fall back to one;
  // the switch exists so adopting the convention is a run decision, not a rewrite
  expect(UI_CONFIG.testIdAttribute).toBe("");
  expect(testIdValue("wms", "save button")).toBeUndefined();
});

test("the evidence path names the resource, the control and the failure", () => {
  const path = evidencePath(context({ control: "add filter" }), "ambiguous", new Date("2026-11-29T10:00:00.000Z"));
  expect(path).toMatch(/^\.output\/evidence\/wms-webmapservice-add-filter-ambiguous-2026-11-29T10-00-00-000Z\.png$/);
});

test("a description without a page still names what was tried", () => {
  const message = describeSelector("missing", context({ locale: "de", scope: "list" }), []);
  expect(message).toContain("locale de");
  expect(message).toContain("scope list");
  expect(message).not.toContain("screenshot");
});
