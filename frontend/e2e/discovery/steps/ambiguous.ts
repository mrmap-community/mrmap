import { createBdd } from "playwright-bdd";

import { test } from "../../support/fixtures";

// The two definitions behind `discovery/features/ambiguous-step.feature` (#1691).
//
// Both are individually valid and both match the step text of that scenario:
// the first is a cucumber expression, the second the regular expression whose
// `.*` covers the same text. Loaded together they are an ambiguity, and the
// generator — not a reader of the feature file — is what says so. The bodies
// never run; discovery is a generation-time question.

const { Given } = createBdd(test);

Given("the wms record {string} is opened", async () => {});

Given(/^the wms record ".*" is opened$/, async () => {});
