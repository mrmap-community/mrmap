import { createBdd } from "playwright-bdd";

import { test } from "../../support/fixtures";

// The original of `discovery/features/duplicate-step.feature` (#1691); the copy
// is in `duplicate_b.ts`. Together they are the case, so neither file may be
// removed on its own — deleting one makes the other an orphan step of a
// discovery project which demonstrates nothing.

const { Given } = createBdd(test);

Given("a step which is registered in two files", async () => {});
