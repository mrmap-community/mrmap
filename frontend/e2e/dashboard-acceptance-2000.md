# Dashboard acceptance record — issue #2000 (parent #1813)

Status: **acceptance open**. This PR does **not** satisfy issue #2000 as a
whole and must not close it; the issue stays open until the maintainer has
reviewed real-browser evidence for the criteria listed as blocked below.
Green CI and the component tests of this PR are explicitly insufficient
evidence per the issue itself ("mocks alone are insufficient", "green CI
alone is insufficient").

## PR closure (pre-merge requirement)

The pull request body must **not** carry a closing keyword (`Closes`/`Fixes`/
`Resolves` + `#2000`): merging would auto-close the open acceptance task
while items 1–7 below still have no evidence, bypassing the mandated
maintainer evidence review and misleading the #1813 closure chain. The body
references the issue non-closing instead:

> Refs #2000 — acceptance stays open per frontend/e2e/dashboard-acceptance-2000.md

#2000 is closed only by the maintainer, after the real-browser evidence for
items 1–6 has been produced and reviewed.

## What this PR delivers

The code deliverable of the issue: the integration-level spec
`frontend/src/components/Dashboard/useDashboardInventory.queries.spec.tsx`
("the one refresh re-asks the shared reads of the screen"), which pins the
testable half of acceptance criterion 4 — the `staleTime: Infinity` /
one-refresh contract of #1997 and #1820:

- initial count-only reads are deduplicated across tile, donut and line
  (one request per kind, plus one `Statistical<Kind>` read per verified kind);
- the single header refresh re-asks every shared read exactly once, and
  tiles, donut arcs and the line all answer the refreshed numbers;
- switching the 7/30/90-day period asks nothing of its own and no card keeps
  an answer of another window.

The verified-kind set is derived from the authoritative
`hasDashboardHistory` contract in `dashboardStatistics.ts`, so the spec
cannot drift from the production decision of which kinds pay a
`Statistical` read.

## What is blocked and why

This work ran on the delegated CI/agent runner, which per the repository's
execution rules provides no Docker, no browser and no disposable full-stack
deployment ("Do not install system dependencies or start services unless the
execution environment explicitly permits it"; integration stacks run in
GitHub CI). The disposable full-stack browser harness of
[`frontend/e2e`](README.md) therefore could not be executed, and no
measurement was invented in its place. The following acceptance criteria of
#2000 have **no evidence yet** and remain open:

1. **Browser-harness evidence record** — no seeded full-stack run, hence no
   recorded SHA/commands/role fixtures/viewport matrix, no EN/DE light/dark
   screenshots at wide desktop (~1728×864), tablet and mobile, and no
   spike / zero / large-count / partial-history / job-progress state shots.
   The harness, its deterministic seed (`acceptance_seed.py`) and its
   artifact redaction (`support/artifactReporter.ts`) exist and are the
   intended vehicle; they were not run here.
2. **Permission-matrix verification against the real API** — viewer /
   resource editor / harvester / admin checks that unauthorized resources are
   never queried or displayed, that counts and filtered links match the real
   lists, that update candidates are excluded, and that permission/account
   changes plus cache isolation show no stale authorized data across users.
3. **7/30/90-day consistency and exact stock/donut semantics in a real
   browser**, including loading/error/zero/partial states with no fabricated
   health or progress values.
4. **`staleTime: Infinity` in a real browser at scale** — the dedup and
   refresh contract is proven only against a mocked `testDataProvider` in
   jsdom (this PR); its real-browser behavior under #1997's cache settings is
   unverified.
5. **Performance comparison vs. the pre-#1997 baseline** — requests,
   downloaded rows, duplicate queries and rendering time were not measured,
   because comparable runs require the stack above. Comparability is
   *unavailable on this runner*, not argued away; the measurement itself is
   outstanding.
6. **#1875 / PR #1996 coordination** — the shared axe helper and stable
   snapshot pilot are owned by #1875 and were not merged at the time of this
   PR, so no duplicate helper was added. The accessibility gate is therefore
   **not closed here**; only the existing semantic/keyboard checks of the
   frontend suite apply. This document is the coordination record.
7. **Maintainer evidence review** — required before #1813 may be closed;
   pending by definition until items 1–6 are produced on a machine with
   fixture capacity and a browser.

## How to produce the missing evidence

Follow sections 1–3 of the [e2e README](README.md) on the revision under
test (record the exact `git rev-parse HEAD`), seed with
`frontend/e2e/acceptance_seed.py`, and extend the harness with
dashboard-specific scenarios per the matrix above — reusing, not duplicating,
the generic screen layer of #1690 and the axe helper of #1875 once merged.
Keep artifacts restricted and scrubbed via the existing reporter. Report any
reproduced `staleTime` failure back to this issue; the smallest targeted fix
plus a regression test belongs here, not a second cache framework.
