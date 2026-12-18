import { createBdd } from "playwright-bdd";

import { test } from "../../support/fixtures";

// The definition behind `discovery/features/arity-mismatch.feature` (#1691).
//
// It is written the way the mistake is actually made: the author declares the
// fixtures and stops, so the table the scenario supplies has nowhere to arrive.
// The step is never executed and never meant to be — the point is the signature
// the generator compares against the invocation.

const { Given } = createBdd(test);

Given("a step which is given a table it cannot read:", async (_fixtures) => {
  // no second parameter: the table the scenario supplies is dropped, which is
  // what the generator reports and what no assertion of the scenario would show
});
