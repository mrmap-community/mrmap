import { expect, request as pwRequest, type APIRequestContext, type Page } from "@playwright/test";

import { UiAdapter } from "./adapters/ui";
import { SCREENS, resourceAtRoute, routeShape, type ListShape, type ResourceScreen } from "./paths";

// The world of one scenario (#1688, "Scenario-state lifetimes" scope 3): the
// adapters a step may talk to, the response log the API assertions read, and the
// bookkeeping that lets a scenario assert what it created. Steps receive this
// fixture instead of the raw page — that is what keeps a step free of selectors
// and transport details.

export type RecordedResponse = { url: string; method: string; status: number; headers: Record<string, string> };

// Only headers that cannot identify a session are kept: the artifact of a failed
// run leaves the runner, and a recorded Authorization header is a live credential.
const HEADER_ALLOW_LIST = ["content-type", "content-length", "allow", "deprecation", "warning"];

const sanitizeHeaders = (headers: Record<string, string>) => {
  const kept: Record<string, string> = {};
  for (const [name, value] of Object.entries(headers)) {
    if (HEADER_ALLOW_LIST.includes(name.toLowerCase())) kept[name] = value;
  }
  return kept;
};

/** One record the scenario brought into existence through the browser (#1692). */
export type CreatedRecord = { readonly resource: string; readonly id: string; readonly name: string };

export class E2EWorld {
  readonly responses: RecordedResponse[] = [];
  readonly created: { resource: string; ids: string[] }[] = [];
  private readonly latest = new Map<string, CreatedRecord>();
  lastAsyncObservation?: unknown;
  lastExport?: string;
  /** The HTTP status the last navigation answered at the edge (#1695). */
  lastNavigationStatus?: number;
  private readonly geojsonErrors: string[] = [];
  private readonly tokens = new Map<string, string>();
  readonly ui: UiAdapter;

  constructor(
    readonly page: Page,
    readonly request: APIRequestContext
  ) {
    this.ui = new UiAdapter(page);
    page.on("response", (response) => {
      const url = response.url();
      if (!url.includes("/api/") && !url.includes("/csw")) return;
      this.responses.push({
        url,
        method: response.request().method(),
        status: response.status(),
        headers: sanitizeHeaders(response.headers()),
      });
    });
  }

  resetResponses() {
    this.responses.length = 0;
  }

  /** The screen the browser is on, for the message of a list assertion. */
  get currentScreen(): string {
    return new URL(this.page.url()).pathname;
  }

  /**
   * The list shape of that screen. Read from the live route rather than from a
   * step's memory, so the three "I open …" steps of the grammar and a reload
   * all agree on what the row assertion expects.
   */
  get screenShape(): ListShape {
    return routeShape(this.currentScreen);
  }

  /**
   * The resource whose list the browser is on, for the assertions which name a
   * record: they need the shape *and* the column the title of that resource
   * renders in, and both are the mapping's, never a step's memory. A screen
   * which is not a record list of the mapping is reported as one rather than
   * guessed at (#1690 review, finding 1).
   */
  get screenResource(): ResourceScreen {
    const resource = resourceAtRoute(this.currentScreen);
    if (!resource)
      throw new Error(`${this.currentScreen} is not a resource list of the mapping in support/paths.ts`);
    return resource;
  }

  /**
   * The scenario must be on the screen it names before a row or dialog
   * assertion runs: an assertion about one resource's list which silently
   * executes on another screen would report that screen's DOM as a missing
   * control (#1690 review, finding 1). `under` also accepts the dialog routes
   * the list mounts below itself (`ListWithDialogs` opens on `<route>/<id>`).
   */
  expectOnScreen(resource: ResourceScreen, mode: "list" | "under" = "list") {
    const path = this.currentScreen;
    const route = SCREENS[resource.screen];
    const onScreen = mode === "list" ? path === route : path === route || path.startsWith(`${route}/`);
    expect(onScreen, `${resource.screen}: expected the browser on ${route}, found ${path}`).toBe(true);
  }

  /** Bookkeep a record the scenario created, so a later Then can read it back. */
  remember(resource: string, id: string, name = "") {
    const entry = this.created.find((item) => item.resource === resource);
    if (entry) entry.ids.push(id);
    else this.created.push({ resource, ids: [id] });
    this.latest.set(resource, { resource, id, name });
  }

  /**
   * The record the scenario created last of this resource (#1692). The steps
   * which open or delete "the record I created" name no value: a scenario
   * creates a record under a generated unique name and refers to it
   * anonymously afterwards, so the name is decided once, in the create step,
   * and every later step reads the very same one from here.
   */
  lastCreated(resource: string): CreatedRecord {
    const record = this.latest.get(resource);
    if (!record)
      throw new Error(`no ${resource} was created by this scenario — the create step of ${resource} must run first`);
    return record;
  }

  /**
   * Every record the scenario created, forgotten at once. The cleanup hook of
   * #1692 takes the list at the end of a scenario, so a second scenario — or a
   * second nightly run against one database — never inherits a row a previous
   * scenario left behind, and a record is never deleted twice.
   */
  takeCreated(): { resource: string; id: string }[] {
    const taken = this.created.flatMap((entry) => entry.ids.map((id) => ({ resource: entry.resource, id })));
    this.created.length = 0;
    this.latest.clear();
    return taken;
  }

  createdIds(resource?: string) {
    return this.created
      .filter((entry) => !resource || entry.resource === resource)
      .flatMap((entry) => entry.ids);
  }

  rememberToken(role: string, token: string) {
    this.tokens.set(role, token);
  }

  /** A client authenticated with the remembered machine token of a role (#835). */
  async asRole(role: string) {
    const token = this.tokens.get(role);
    if (!token) throw new Error(`no token remembered for role "${role}" — run the "the <role> role has a token" Given first`);
    return pwRequest.newContext({ extraHTTPHeaders: { Authorization: `Token ${token}` } });
  }

  lastResponsesFor(pattern: RegExp) {
    return this.responses.filter((entry) => pattern.test(entry.url));
  }

  expectNoRejectedApiCalls() {
    const rejected = this.responses.filter((entry) => entry.status >= 400);
    expect(
      rejected.map((entry) => `${entry.method} ${entry.url} -> ${entry.status}`),
      "no API call of the scenario answered 4xx/5xx"
    ).toEqual([]);
  }

  /**
   * One face of the #947 defect seen by the page: the `watchGeoJsonErrors`
   * collectors of the plain spec live here between scenarios, so a Gherkin
   * scenario asserts the same rendered fact — neither the console error nor
   * the uncaught exception may say "Invalid GeoJSON object." The listeners
   * that feed this are attached once per scenario in `support/fixtures.ts`;
   * matching is the spec's own, over the whole message.
   */
  recordGeoJsonError(kind: string, text: string) {
    if (/invalid geojson/i.test(text)) this.geojsonErrors.push(`${kind}: ${text}`);
  }

  resetGeoJsonErrors() {
    this.geojsonErrors.length = 0;
  }

  expectNoGeoJsonErrors() {
    expect(this.geojsonErrors, 'the page reported an "Invalid GeoJSON" error').toEqual([]);
  }
}
