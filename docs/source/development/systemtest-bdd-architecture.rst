.. _systemtest-bdd-architecture:

=====================================================
System testing architecture: the BDD contract (#1688)
=====================================================

.. sidebar:: Issue #1688

   Foundation issue of epic #1687 (Gherkin-based full-stack E2E system
   tests). This page is the RFC/ADR its sub-issues #1689 - #1702 build
   against: the boundaries of the four test classes, the layout of the
   browser BDD harness, its generic step grammar, scenario-state
   lifetimes, resource adapters, fixtures, tags, artifact redaction, CI
   tiers and anti-duplication. Where a later sub-issue needs to change
   this contract, its PR edits this page in the same change - not the
   other way round.

The page audits what already exists and fixes the contract around it. It
delivers no runner code; #1689 (the Playwright-BDD runner) is the first
consumer. Every count in "The existing baseline" was measured with the
command named next to it, at the base SHA of the PR that adds this page.

The four test classes and their boundaries
==========================================

Four kinds of automated checking exist or are planned. Each user-visible
promise has exactly one class that *asserts* it; the others may only
*exercise* it.

.. list-table::
   :header-rows: 1
   :widths: 20 27 30 23

   * - Class
     - Substrate
     - Binding question
     - Owner of the assertion
   * - API contract
     - ``backend/tests/behave`` - behave-django, in-process Django test
       client: no browser, no live server, no Celery worker
     - status codes, JSON:API shapes, filter/sort facets, OGC documents,
       database state after a request
     - Behave feature files (the authoritative spec per
       ``backend/AGENTS.md``)
   * - Browser BDD (this epic)
     - Playwright-BDD over the **built SPA behind nginx** - the same
       image the production compose files build, never the Vite dev
       server
     - what a user sees and can do end to end, including background jobs
       that finish out-of-process
     - Gherkin features under ``frontend/e2e/features`` (#1689)
   * - Performance / platform plain Playwright
     - plain ``*.spec.ts`` under ``frontend/e2e/specs``
     - measured or platform facts: transferred vs decoded bytes (#946),
       asset caching, deep-link boot, asset 404s
     - the existing specs (#948/#1034); they stay plain - a measured byte
       budget does not belong in a Gherkin step
   * - Exploratory live testing
     - the pinned Playwright MCP server (``opencode.json``,
       ``@playwright/mcp@0.0.85``); #1699 adds the recording workflow
       around it
     - "what happens when a human pokes this" - discovery, not assertion
     - recordings and notes; a finding becomes a *proposed* scenario
       (#1701), never an auto-merged test

Boundary rules that make the split real:

- A facet an API Behave scenario already pins (a ``filter[...]`` lookup,
  an error code) is not re-asserted per-row in the browser. The browser
  scenario asserts that the facet *renders, is selectable and its rows
  appear* - one scenario, not a matrix. The matrix stays Behave's job.
- Backend worker/OGC/Celery processing cannot run inside a Behave
  scenario (no worker, no network - ``backend/tests/behave/AGENTS.md``).
  Any promise ending "and then the background process finished" belongs
  to the browser class, where the worker really runs (#1696).
- Performance assertions never move into Gherkin. A step vocabulary that
  carries byte budgets stops being business-readable (#1687 invariant 1).
- Exploratory findings are inputs, never authority: an AI-generated step
  or assertion needs human review before merge (#1687 invariant 8).
- One behaviour, one owning scenario class. A PR that adds a browser
  scenario never deletes the Behave scenario behind it, and vice versa.

The existing baseline (audited, not estimated)
==============================================

Reproduce every row with its command from the repository root.

.. list-table::
   :header-rows: 1
   :widths: 24 46 30

   * - Surface
     - Measured state
     - Command shape
   * - Behave features
     - 97 ``.feature`` files, 439 scenario declarations, 94 of them
       ``Scenario Outline`` entries
     - count the feature files under ``backend/tests/behave/features``,
       then count the ``Scenario Outline:`` and ``Scenario:`` lines in
       them
   * - Behave step vocabulary
     - 116 step declarations across 18 modules; 21 of them the generic
       vocabulary of ``steps/steps.py`` (endpoint, payload, queryparam,
       header, cookie, one step per verb, status / JSON / XPath /
       query-count assertions, mocking)
     - ``grep -rc '@given' backend/tests/behave/steps`` and the same for
       ``@when`` and ``@then``
   * - Browser harness (#1034, epic #948)
     - 5 specs plus 1 auth setup project; 20 chromium test declarations,
       two of them loop-expanded (6 deep links, 3 geometry shapes);
       1 worker, 0 retries; trace and screenshot on failure, video off;
       JSON report and ``boot-metrics.json`` under ``.output/``
       (gitignored)
     - ``grep -rn '^  test(' frontend/e2e/specs/*.spec.ts``
   * - Seed
     - ``acceptance_seed.py`` flushes the disposable acceptance database
       and loads the behave fixtures (``test_users``, ``test_keywords``,
       ``test_crs``, ``test_csw``, ``test_wms``,
       ``test_datasetmetadata``) - the browser gate and the Behave suite
       speak about the same primary keys
     - ``head frontend/e2e/acceptance_seed.py``
   * - CI
     - no e2e job exists: the harness runs manually and its green
       baseline is not machine-enforced; the QA job covers unit tests,
       Behave and vitest, the release gates cover the contract diff
     - ``grep -n e2e .github/workflows/quality-assurance.yml`` (empty)
   * - Selectors
     - 29 semantic reads (``getByRole``, ``getByLabel``, ``getByText``)
       against 8 CSS locators, every one of them a third-party widget
       surface: the leaflet map container and its zoom controls (#947)
       and one ``table tbody tr`` row count
     - ``grep -rn 'page.locator(' frontend/e2e/specs``
   * - Fixed identifiers
     - ids and titles come from ``helpers/fixtures.ts`` (one source), yet
       a spec still hardcodes a ``BackgroundProcess/1`` path and the
       geometry specs repeat raw UUIDs
     - ``grep -rn '/1/show' frontend/e2e/specs``
   * - Waits
     - exactly one ``page.waitForTimeout(4000)`` survives
       (``map-geometry.spec.ts``); everything else is state-based
       ``expect`` or ``waitForResponse``
     - ``grep -rn waitForTimeout frontend/e2e/specs``
   * - Provenance
     - ``MRMAP_BUILD_REVISION`` (#1579) is already stamped into the
       bundle, so "which SHA did this browser run exercise" is answered
       by the artifact itself
     - ``grep -n MRMAP_BUILD_REVISION docker-compose.yml``
   * - MCP
     - one pinned Playwright MCP server in ``opencode.json`` (headless,
       isolated, network caps). No second playwright config and no
       competing MCP setup exists - keep it that way (#1687)
     - read the ``mcp.servers`` keys of ``opencode.json``

The gaps this contract exists to close: no Gherkin layer over the
browser, no CI tier for the harness at all, no tag vocabulary, no
redaction policy, and the drift the audit already shows - a hardcoded
path inside a spec, the surviving fixed sleep, raw UUIDs in a spec
instead of ``helpers/fixtures.ts``.

Directory layout (contract for #1689)
=====================================

Inside the existing harness, which stays deliberately outside the
application build (own pinned ``package.json``, outside the
``tsconfig.json`` include, outside the ESLint run and the Vite build):

.. code-block:: text

   frontend/e2e/
     features/     Gherkin .feature files, one per business journey
     steps/        step definitions, one file per Gherkin keyword plus the
                   hook file; the seven categories below are how a step is
                   judged, not the file layout
     support/      shared plumbing: world and context, adapters, waiters,
                   redaction, the Data Table contract; no selector an
                   adapter owns is duplicated here
     specs/        existing plain specs (performance and platform boot),
                   preserved per "Anti-duplication"
     discovery/    the step-discovery cases of #1691 and the check which
                   runs them through the generator; deliberately broken,
                   never executed, never part of a scenario tier
     helpers/      fixtures.ts (seeded ids and titles), session.ts
     acceptance_seed.py
     playwright.config.ts   gains the BDD project beside setup/chromium
     playwright.discovery.config.ts   the same generator over
                   ``discovery/features`` alone, so a case which documents a
                   broken vocabulary cannot turn a real run red

Gherkin files carry no UUID, no CSS selector and no timeout. Those live
in ``helpers/fixtures.ts``, the adapters and the step layer - which is
what makes the surviving hardcoded values above debt for #1695: a
migrated scenario reads ``the record "WMS1"``, the adapter resolves the
id, the feature stays readable.

Generic step grammar (contract for #1691/#1692/#1693)
=====================================================

Seven categories, a closed set - the same discipline that keeps
``backend/tests/behave/steps/steps.py`` small: search before adding a
step, reuse beats invention.

The complete vocabulary is generated, not maintained: ``npm run
bdd:steps`` (``bddgen export``) prints every registered signature
straight from ``steps/*.ts`` - the sole authority, 56 definitions at the
SHA of this page. A step which the export does not list does not exist,
and no step may be documented here before it is defined. The table is
the export's reading map, not a second catalogue: each signature is
copied verbatim from the export, grouped by category, and the table
carries the wordings a scenario writes today or an open issue is
contractually owed; a registered signature which is neither written nor
owed is answerable to the export and to the unused-step rule below, not
to this page. What a step *does* belongs to the layers below it -
``support/paths.ts`` resolves a resource to a screen, the adapter of
"Resource adapters" owns the selectors - so this page names neither a
route nor a selector.

.. list-table::
   :header-rows: 1
   :widths: 14 46 40

   * - Category
     - Executable signature
     - Written by a scenario today
   * - Given-auth
     - ``Given the acceptance stack answers``;
       ``Given I am authenticated as {word} through the API``;
       ``Given I am an anonymous user``;
       ``Given the {word} role has a token``
     - ``Given the acceptance stack answers`` everywhere and
       ``Given I am an anonymous user`` in the anonymous probe of
       #1875; the authenticated-as and token steps stay unwritten - a
       refused authorisation journey needs a restricted seeded realm
       the acceptance stack does not have, which #1692 reported
       rather than worked around
   * - Given-state
     - ``Given the seed data is visible to me``;
       ``Given the title of the seeded {word} is known to me``
     - *(none yet - the record flow of #1692 creates its own state
       through the steps below, so these await a scenario which reads
       the seed without the browser)*
   * - When-nav
     - ``When I open the {screen} screen``;
       ``When I open the list of {word}``;
       ``When I open the record {string} of {word}``;
       ``When I open the record I created of {word}``;
       ``When I open the path {string}``;
       ``When I search for {string}``;
       ``When I clear the search field``;
       ``When I open the deep link {string}``;
       ``When I open the filter options``;
       ``When I toggle the map view of the list``;
       ``When I zoom the map {word} {int} time(s)``;
       ``When I search this area``
     - ``When I open the record "{seed.wms.title}" of wms`` and
       ``When I open the record I created of keyword``; the deep-link,
       filter-options and map steps are #1695's migration of the plain
       specs, whose routes live in ``DEEP_LINKS`` of ``support/paths.ts``
   * - When-form
     - ``When I open the create form of {word}``;
       ``When I fill the form field {string} with {string}``;
       ``When I choose {string} for the form field {string}``;
       ``When I submit the form``;
       ``When I create a record of {word} with values:`` (Data Table);
       ``When I submit the create form of {word}``;
       ``When I delete the record I created of {word}``
     - ``When I create a record of keyword with values:`` and
       ``When I submit the create form of keyword`` of
       ``record-crud.feature``
   * - When-async
     - ``When I queue the {word} job for the record named {string}``
     - ``When I queue the update job for the record named "{seed.wms.title}"``
   * - Then-outcome
     - ``Then I should see {string}``;
       ``Then the list answers with rows``;
       ``Then the list shows the record named {string}``;
       ``Then the screen shows the field values:`` (Data Table);
       ``Then the {string} dialog of the record {string} of {word} is open``;
       ``Then the record {string} of {word} is selected``;
       ``Then the {string} dialog of the record I created of {word} is open``;
       ``Then the list of {word} holds no record I created``;
       ``Then the notification confirms the record was {word}``;
       ``Then the create form of {word} marks the field {string} invalid``;
       ``Then the record still exists``;
       ``Then the record is gone``;
       ``Then the document is answered at the edge with {int}``;
       ``Then the map is rendered``;
       ``Then the map reports the datasets on the page``;
       ``Then no invalid GeoJSON was reported``;
       ``Then the list orders {string} before {string}``
     - ``Then the list shows the record named "{seed.dataset.title}"``
       and ``Then the notification confirms the record was created``;
       the edge-status and map steps are #1695's, read from the boot
       status and the GeoJSON watch of the world
   * - Then-async
     - ``Then every API call of the scenario is answered below 400``;
       ``Then a {word} request matching {string} is answered below 400``;
       ``Then a {word} request matching {string} is answered with {int}``;
       ``Then the {word} background process reaches {state}``
     - ``Then every API call of the scenario is answered below 400``;
       the wait and the answer check are written by
       ``async-processing.feature`` (#1693), where ``{state}`` is the
       observable vocabulary of ``notify/enums.py``
   * - Then-never
     - ``Then I should not see {string}``;
       ``Then the {string} action of the record {string} of {word} is missing``;
       ``Then no error alert appears``; ``Then the write is refused``;
       ``Then no write request was sent``
     - ``Then no error alert appears``; the absence probe of
       ``selector-negatives.feature`` writes the pair
       ``Then the record "<record>" of <resource> offers the "<action>" action``
       and its negative counterpart

A row whose third column names an issue is the executable form of what
that issue is contractually owed - the step is registered so its
consumer writes the same English, and the discovery check below keeps it
resolvable. It is the one exception to "added with its consumer" below,
and it does not survive that issue: a definition still unwritten after
#1692 and #1693 have landed is deleted, not documented - the Given-auth
row names the steps #1692 left unwritten and why they cannot be
written against the current seed.

Reuse is what the grammar is for, and it is demonstrated rather than
claimed: ``frontend/e2e/features/resource-screens.feature`` runs one
scenario over the service datagrid (``wms``) and the metadata explorer
(``dataset``) in which not one step is written for either family - the
same ``When I open the list of {word}``, the same
``Then the list shows the record named {string}``, the same
``Then the screen shows the field values:``. A second resource family
costs an entry in ``support/paths.ts`` - together with its
``operations`` gate - not a second vocabulary: the record flow #1692
added drives the keyword's full lifecycle through
``When I create a record of {word} with values:`` and its anonymous
companions without one keyword-specific step, and #1693 adds the
asynchronous assertions over the steps that are already here.

**Data Tables belong to the step which consumes them.** A table is a step
argument, not part of the step text, so nothing in the Gherkin layer can
say whether it is well-formed - see "Step discovery" below. A step which
takes a table therefore validates its shape itself and names the
offending row, which is the only way a broken table becomes a readable
failure instead of an assertion about nothing. The two shipped table
steps, ``Then the screen shows the field values:`` and #1692's
``When I create a record of {word} with values:``, read their rows
through ``fieldTableRows`` in ``support/dataTable.ts``, which requires
the header ``field`` and ``value``, at least one row beneath it, and no
blank cell; the pairs of the first are then observed on the screen the
scenario is on through the adapter's text observation, the second
fills its pairs into the create dialog and remembers the first row's
value as the record's name - the identity every later anonymous step
reads back from the world - each value going through the same
named-value and generated-value resolution as every other step
argument. Any further table step validates itself through this one
helper rather than inventing a second header rule.
``specs/step-contract.spec.ts`` proves both the accepted and the
refused shape without a stack, and drives the record steps' decisions
- operation gate, table contract, the write waited for before the
click which queues it - against a mock world.

**Step discovery is the generator's job.** ``npm run bdd:discovery``
runs ``bddgen`` - the native generator, not a parser this harness owns -
once per case over ``discovery/features`` and asserts the failure the
generator itself reports for a vocabulary which cannot work:

- a step text no definition answers: ``Missing step definitions``, with
  the snippet the author would have had to write;
- two definitions which both match one text, whether as two cucumber
  expressions or as an expression and the regular expression it overlaps:
  ``Multiple definitions matched scenario step.``, naming both files;
- one pattern registered in two step files, which the registry keeps
  silently until a scenario matches it: the same message, and the reason
  a copied assertion is a red check rather than a coin flip on load order;
- a definition whose signature cannot receive what the scenario supplies,
  the table of "Data Tables" above arriving nowhere:
  ``Found step definitions with incorrect arguments``.

The check needs neither browsers nor the stack - a vocabulary problem is
a generation-time fact - and it is the reason the broken cases live in
``discovery/`` behind ``playwright.discovery.config.ts`` instead of in
``features/``: the generator aborts the whole project at the first
problem, so a scenario which demonstrates a broken step would stop every
real run before it reached a scenario. Its positive case is the shipped
vocabulary itself, generated from ``playwright.config.ts``; the case
``@discovery:data-table`` asserts the documented limit of discovery by
requiring that a malformed table *does* generate cleanly.

Rules which keep the grammar small:

- A step is **resource-neutral**. ``When I register a WMS`` is not a
  generic step - the create-form, fill-field and submit steps of the
  table above compose it. A domain step needs a named reason the
  composition cannot express, exactly as ``steps/steps.py`` differs from
  ``steps/manual_updates.py`` in the Behave suite.
- Step text is English a reviewer who never saw the DOM can verify
  against a screenshot of the run. A sentence naming a widget class or a
  URL fragment sits in the wrong layer.
- Duplication guard (#1691): the step registry lists every defined step
  (``npm run bdd:steps``) and the discovery check above refuses a text
  which is claimed twice. A new step whose wording differs from an
  existing one by a synonym needs its commit message to name the
  considered step and why it does not fit - the gate
  ``frontend/src/components/AGENTS.md`` enforces for components, applied
  to steps.
- A step is added **with its consumer**, never in anticipation - the one
  exception being a row of the table above whose third column names the
  issue that owes it. A definition no feature file reaches outside that
  exception is deleted, not documented: an unused step is a second way to
  say something which has no second way yet, and the next author reads it
  as a decision.
- The assertion lives in the step, not in the feature file. A scenario
  never chooses a locator, a timeout or a retry; those are the adapter's
  and the world's, which is what makes the same step true for a screen
  written tomorrow.

**Reserved for #1875.** One step text is reserved by this page and is
deliberately *not* implemented here, so the accessibility assertion keeps
one owner and this contract cannot be half-implemented by the issue that
documents it. The reserved text::

    Then the current page has no automatically detectable WCAG A or AA violations

#1875 owns the axe-core helper, the fixture which injects it, the tag
which routes it, and the exemption list for findings the application
cannot fix yet. Until that PR lands, no feature file may write the step,
no step file may define a partial version of it, and the discovery case
for a missing step uses a different text on purpose - the reserved step
is not a demonstration of "missing".

Scenario-state lifetimes
========================

Three scopes, one owner and one reset each:

1. **Stack** - the disposable compose stack and its seeded database.
   One stack per run under a job-unique project name (root
   ``AGENTS.md``), seeded once by ``acceptance_seed.py``, destroyed by
   ``down -v`` at the end. Nothing reaches outside the stack; no
   production access (#1687 invariant 5).
2. **Database** - rows a scenario commits survive it, because the seed
   is loaded once per feature. A scenario that mutates a seeded row
   either reverts it in its own teardown step or creates a uniquely
   named record of its own. Scenarios never depend on execution order -
   the rule Behave states for its own fixtures applies unchanged here.
3. **Browser context** - one context per scenario. The storage states
   (anonymous, the acceptance user) are read-only seeds; a scenario that
   logs out or switches language gets a fresh context and cannot leak
   into the next one. This is the Playwright analogue of Behave's
   per-scenario context layer.

Resource adapters (contract for #1690)
======================================

One adapter per JSON:API resource family (service, metadata record,
harvesting run, background process, ...) under ``support/adapters/``.
An adapter is the only place that knows:

- how its resource is named in menus and screens, in both locales;
- which seeded rows represent it (imported from ``helpers/fixtures.ts``,
  the file whose primary keys the behave fixtures pin);
- how to open its list and show page **by name**, resolving the id there.

A scenario speaks resource nouns and record names; everything below the
noun belongs to the adapter. Adapters may read the OpenAPI and
React-Admin conventions for orientation, but assertions run against the
live UI: a schema that disagrees with the screen is precisely what this
class must catch (#1687 invariant 2).

Fixtures and cleanup (contract for #1694)
=========================================

- Seed keeps the ``acceptance_seed.py`` shape: flush the disposable
  database, load the behave fixtures, then create e2e-only rows.
  Deterministic, non-sensitive, never production data. A new fixture row
  gets its own reserved pk and uuid block - the
  ``test_harvesting_states.json`` pattern - so counts asserted elsewhere
  stay unchanged.
- OGC answers come from the compose services (mapserver is wired and
  ``acceptance_seed.py`` already points WMS1 at it), so the registration
  and update journeys exercise real GetMap and GetCapabilities. The two
  documented outbound dependencies of the bundle (the unpkg leaflet
  scripts, the OSM tiles) stay assertion-free; whether #1694 mocks or
  vendors them is its decision to record on this page.
- Credentials: the fixture-only local pair stays. No credential may
  appear in a feature, a step, a report title or an issue body.
- Cleanup follows the ``trap`` / ``finally`` discipline of the root
  ``AGENTS.md``: teardown runs on success, failure and interruption;
  shared images and volumes survive, this project's containers, networks
  and volumes do not.

Tag vocabulary (contract for #1698)
===================================

Tags are the CI routing, so the set is closed. Behave gets by with one
meaningful tag (``@skip``); this list is equally short:

- ``@smoke`` - runs in the PR tier; a handful of journeys, budget fixed
  by #1698.
- ``@journey`` - full business journeys including worker completion;
  nightly and pre-release tiers.
- ``@negative`` - failure paths: invalid capabilities, refused
  permissions, missing geometry.
- ``@exploratory`` - candidate scenarios recorded via #1699; excluded
  from CI until promoted through #1701.
- ``@wip`` - scenario of an open PR under review; CI excludes it.

A tag with no job and no documented meaning is drift. #1698's tier table
and this list change together, never alone.

The ``@discovery:`` prefix of #1691 is the one tag family which is not CI
routing: those tags route a *generation* case, not a tier. Each names the
single scenario the step-discovery check generates in one ``bddgen`` run,
they exist only under ``discovery/features``, and no tier executes them.
A tag outside both lists - the five above and that prefix - is drift.

Selector policy
===============

Preferred order: ``getByRole`` by accessible name, then ``getByLabel``,
then visible text. Forbidden in Gherkin: any CSS or XPath selector - the
step grammar gives a feature file no way to express one. Allowed in the
step layer as *documented* exceptions, matching what the audit found:
third-party widget surfaces without an accessible contract (the leaflet
map and its zoom controls), and one generic row-count selector *inside*
the adapter's ``listRows()`` - the locator behind
``Then the list answers with rows`` - rather than scattered across specs.
``data-testid`` is unused in production code today (all 236 hits are
inside unit-spec mocks); adopting a test-id contract is the last resort
of #1690 and needs a PR that amends this page at the same time.

Artifact redaction
==================

Traces, screenshots and video are retained on failure - and, in
exploratory sessions, on request - then redacted before the artifact
leaves the runner: strip the ``sessionid`` and ``csrftoken`` cookies and
the ``Authorization`` header from every request under a
session-authenticated path, and never ship a storage state together with
an artifact. Video stays off by default, as today; "retention on failure"
is the policy and "on request" belongs to the exploratory tier. Redaction
lives in ``support/`` so all tiers share one implementation.

CI tiers (contract for #1698)
=============================

- **PR smoke** - ``@smoke`` only, against the built stack. Must stay
  clearly cheaper than the QA suite; a docs-only or scripts-only PR never
  waits on it (#1687 invariant 7).
- **Nightly / pre-release** - the full ``@journey`` and ``@negative``
  set; redacted reports and the traces of failures downloadable from the
  run.
- **Interactive** - not a CI job: the exploratory workflow of #1699 on
  demand, against the same stack recipe.
- Stack class: full compose plus workers plus the built SPA is a heavy
  stack, so the admission question is the capacity gate with
  ``--need suite``; one stack per job, never beside another (root
  ``AGENTS.md``).
- Provenance: each run stamps ``MRMAP_BUILD_REVISION`` (#1579) and
  repeats the tested SHA in its report, so a report always names the
  commit it is evidence about.

Decision records: expected behaviour vs recorded clicks
=======================================================

Two kinds of Gherkin exist and they carry different authority:

- **Test-driven expectation** (the Behave tradition): written from the
  issue or a recorded decision, stating what *must* happen before the
  implementation is green. Only these become CI gates.
- **Recorded observation** (#1699 exploratory): mechanically recorded
  clicks and what the application did. These are proposals; #1701 turns
  a session into a draft scenario for human review. A recorded step may
  not assert a defect as if it were the promise - it becomes either a
  reviewed expectation or an issue.

Silent assertions are prohibited. A scenario without a ``Then`` naming an
outcome is not a scenario, and "the page did not error" only counts as an
assertion when it is the explicit ``Then no error alert appears`` over the
known ``FORBIDDEN_ALERTS`` list. An empty expectation list, or an
assertion whose failure no report can show, is a harness bug.

Anti-duplication
================

- **#1589 / #1602 (auto-docs)** own autonomous scenario discovery and the
  documentation screenshot pipeline with its capture manifest (source
  SHA, role, locale, step, digest). This epic consumes those primitives
  and never re-implements them: #1699's capture workflow builds on the
  same pinned Playwright MCP server and reuses #1602's naming and digest
  scheme. A PR in either epic that copies the other's capture helper is
  exactly the drift this rule forbids.
- **#948 / #1034 (frontend-walk)** own the harness and its specs. The
  boot and platform checks (deep-link boot, asset 404, transfer and
  caching #946) stay plain Playwright. Behavioural specs migrate to
  Gherkin only through #1695, one parity-checked scenario at a time: the
  old spec is deleted in the same PR that lands its green feature, never
  before.
- **Behave** keeps every API contract; a browser scenario is never a
  reason to delete a Behave scenario, and the QA suite does not shrink
  because the browser gate grew.

Known gaps and open decisions
=============================

- The harness has no CI job at all until #1698 adds the tiers; until
  then "green" means a documented manual run at a named SHA.
- ``map-geometry.spec.ts``'s ``waitForTimeout(4000)`` is the one
  time-based wait; #1695 replaces it with the state-based waiter.
- Fixed identifiers inside ``deep-links.spec.ts`` and
  ``lists-and-contracts.spec.ts`` are debt for #1695's adapters.
- Whether the bundle's two outbound CDN and tile dependencies get mocked
  or vendored is #1694's decision, recorded here.
- Whether the seeded row selector gains an accessible contract is #1690's
  decision; until then it stays the second documented exception.
- The accessibility assertion is reserved by name for #1875 in "Generic
  step grammar" above; until that PR lands the harness has no WCAG check,
  which means an accessible-name regression is caught here only where a
  step selects a control by its name.

When to touch this page
=======================

Any PR of #1689 - #1702 that moves a boundary: a new step category, a
new tag, a new locator exception, a tier's budget, the redaction scope,
or the four-class split. The contract changes with its implementation in
the same PR, so a reader of ``develop`` can always tell what the harness
guarantees.

