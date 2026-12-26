# Issue #2000 — acceptance evidence status

Issue: <https://github.com/mrmap-eu/mrmap/issues/2000>
Evidence PR: <https://github.com/mrmap-eu/mrmap/pull/2017>
Owner area: frontend dashboard (#1813 umbrella)

## Status: partial — automated acceptance evidence outstanding

This PR is an **evidence record**, not a closure record. #2000 stays open and
this PR must **not** close it: #1813 may only be closed once the full
automated acceptance for the dashboard is implemented _and_ verified, and its
criteria 1–3 and 5–8 require a browser against a seeded full-stack stack that
this runner cannot provide.

Accordingly the PR description must use a non-closing reference
(`Refs #2000 …`), never `Closes #2000` / `Fixes #2000`. That body edit is an
open pre-merge item, not a satisfied fact — see "PR closure: required before
merge" below.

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
  an answer of another window;
- a single write mutation — a resource update or a deletion, the two mutation
  triggers the screen exposes — reaches the affected kind alone: a delete
  re-asks exactly that kind's shared count read (installed ra-core always
  refetches list reads after a delete), while a save in this app's only
  mutation mode, pessimistic, patches caches and asks nothing again — the
  counts answer a removed record, never a saved one — and either way every
  other kind keeps its deduplicated answer.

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
   unverified. The mutation triggers of the screen — `useUpdate` and
   `useDelete` — are covered at that same jsdom tier: a delete re-asks
   exactly the count read of its kind, a save re-asks nothing, and neither
   touches another kind's deduplicated answer nor a `Statistical` read, per
   the invalidation contract of the installed ra-core.
5. **Performance comparison vs. the pre-#1997 baseline** — requests,
   downloaded rows, duplicate queries and rendering time were not measured,
   because comparable runs require the stack above. Comparability is
   _unavailable on this runner_, not argued away; the measurement itself is
   outstanding.
6. **#1875 / PR #1996 coordination** — the shared axe helper and stable
   snapshot pilot are owned by #1875 and were not merged at the time of this
   PR, so no duplicate helper was added. The accessibility gate is therefore
   **not closed here**. This PR adds the dashboard's keyboard coverage at the
   jsdom tier — the period selector is chosen with focus and key presses
   alone, and the refresh button is focused and sent real key events; only its
   Enter activation, which is the native `<button>` behavior jsdom does not
   implement, is answered by the test with the click the browser would
   synthesize — driving the same reads as the pointer. It reuses the
   existing semantic checks of the frontend suite (for example the
   role of the circle, of its legend buttons and of the loading state in
   `Cards/InventoryDistributionCard.spec.tsx`). Beyond that, a genuine axe run
   is outstanding and owned by #1875. This document is the coordination
   record.
7. **Maintainer evidence review** — required before #1813 may be closed;
   pending by definition until items 1–6 are produced on a machine with
   fixture capacity and a browser.

## PR closure: required before merge

The PR body must use a non-closing reference — `Refs #2000 — acceptance stays
open per frontend/e2e/dashboard-acceptance-2000.md` — and must not begin with
`Closes #2000` or `Fixes #2000`, which would auto-close the issue on merge
against the record above. Editing the description is a human GitHub action;
until it is done, this is an open pre-merge item, not a satisfied fact.

## How to produce the missing evidence

Follow sections 1–3 of the [e2e README](README.md) on the revision under
test (record the exact `git rev-parse HEAD`), seed with
`frontend/e2e/acceptance_seed.py`, and extend the harness with
dashboard-specific scenarios per the matrix above — reusing, not duplicating,
the generic screen layer of #1690 and the axe helper of #1875 once merged.
Keep artifacts restricted and scrubbed via the existing reporter. Report any
reproduced `staleTime` failure back to this issue; the smallest targeted fix
plus a regression test belongs here, not a second cache framework.
