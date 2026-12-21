import { createBdd } from "playwright-bdd";

import { test } from "../../support/fixtures";

// The copy of `duplicate_a.ts` (#1691). Identical pattern, another file — the
// way a duplicate actually enters a step library: by adding a screen and pasting
// the assertion that already exists.

const { Given } = createBdd(test);

Given("a step which is registered in two files", async () => {});
