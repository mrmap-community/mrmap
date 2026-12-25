import { createBdd } from "playwright-bdd";

import { test } from "../support/fixtures";
import { collectionOf } from "../support/paths";

// Hooks of the Gherkin layer (#1688, "No hidden seeding").
//
// Nothing here seeds data: the stack is seeded deterministically before the run
// (acceptance_seed.py), and a scenario that needs its own row creates it through
// a step that names it.
//
// Artifact redaction is NOT here. An `AfterAll` of this kind is worker-scoped: it
// fires after the last scenario of the worker, before the reporters write their
// files, and a throw in it is not necessarily red. The redaction of the run now
// lives in support/artifactReporter.ts, which runs once after the run and can
// turn the run red (#1689 review, finding 3).

const { Before, After } = createBdd(test);

// Every scenario starts with an empty response log: the API assertions of a
// scenario only see the calls that scenario made.
Before(async ({ world }) => {
  world.resetResponses();
  world.resetGeoJsonErrors();
});

// Deterministic cleanup of the records a scenario created in the browser
// (#1692). It goes over the API, not the UI: the rows are removed whichever
// outcome the scenario had — a red assertion in the middle of a lifecycle
// must not leak its row into the next scenario or the next nightly run — and
// the API is the mechanism the contract already allows for state outside the
// browser (the independent read-backs do the same). A record the scenario
// deleted itself is already gone; that answer is tolerated, anything else is
// surfaced without turning the scenario red for a cleanup hiccup — the
// scenario's own assertions decided its outcome, not the sweeper.
After(async ({ world }) => {
  for (const record of world.takeCreated()) {
    const response = await world.request.delete(`/api/registry/${collectionOf(record.resource)}/${record.id}`, {
      headers: { Accept: "application/vnd.api+json" },
    });
    if (!response.ok() && response.status() !== 404)
      console.warn(`cleanup: DELETE /api/registry/${collectionOf(record.resource)}/${record.id} answered ${response.status()}`);
  }
});
