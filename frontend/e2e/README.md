# Browser acceptance harness (issue #1034)

Playwright acceptance tests for the **built SPA served by nginx** — the same
image the production compose files build (`docker/nginx/nginx.Dockerfile`),
never the Vite development server. This is the final browser gate of the
frontend-walk epic #948: #941 (deep links), #942 (asset 404), #943 (#1035
included — sort contract and Language list), #944 (`sort` in the schema),
#945 (filter labels), #946 (boot transfer and caching), #947 (GeoJSON map
states) and #1036 (`/csw-client` routing), with #1034 (PortalSearch) as its
subject.

The directory is deliberately outside the application: `frontend/package.json`
scripts, the `tsconfig.json` include (`src/`), the ESLint run (`./src`) and the
Vite build never touch it. It has its own pinned `package.json` (+ lock file)
and runs inside the `mcr.microsoft.com/playwright` image.

## 1. The stack

A job-local, isolated stack per `AGENTS.md` ("Docker ownership and cleanup for
parallel agents"), built from the revision under test:

```bash
cd <worktree-root>
export MRMAP_AGENT_PROJECT=mrmap-agent-<issue>-<run-id>       # e.g. mrmap-agent-1034-1119
export COMPOSE_PROJECT_NAME=$MRMAP_AGENT_PROJECT
export COMPOSE_FILE="docker-compose.yml:docker-compose.dev.yml:docker-compose.prebuilt.yml"
export MRMAP_BACKEND_DEV_FP=$(python3 scripts/dev_image_id.py --resolve --image backend --build)
export EXTERNAL_BASE_URL=localhost EXTERNAL_PORT=18085 EXTERNAL_SCHEME=http
export MRMAP_BUILD_REVISION=$(git rev-parse HEAD)             # stamped into the bundle (#1579)

docker compose up -d postgis redis mapserver backend
docker compose up -d frontend        # builds the nginx image: npm install + vite build
curl --fail --silent --show-error --retry 30 --retry-connrefused --retry-delay 1 \
  --retry-max-time 120 "http://localhost:${EXTERNAL_PORT}/api/auth/session" -o /dev/null
```

`EXTERNAL_*` is what the bundle is built against and what the `frontend`
service publishes — port 18085 here, so the browser and the API share one
origin behind nginx. Pick a free host port if 18085 is taken. The backend
runs the dev overlay (`DJANGO_DEBUG=1`) of the standard development stack.
Wait for the API probe after starting nginx: nginx's health check alone does
not prove the backend has finished starting. The acceptance surface is the
nginx edge and the built bundle, identical to production for everything this
suite measures (compression, routing, cache, assets, SPA behaviour).

## 2. The fixtures

```bash
docker compose exec -T backend \
  python manage.py shell -c "$(cat frontend/e2e/acceptance_seed.py)"
```

Run the seed in the already-started backend so it does not start a second
container running migrations against the same database. The seed flushes the
disposable acceptance database and loads the
repository's own behave fixtures (`test_users`, `test_keywords`, `test_crs`,
`test_csw`, `test_wms`, `test_datasetmetadata`, `test_background`,
`test_harvesting_states`), so the browser gate sees the same deterministic rows
the Gherkin suite pins by PK. The last two seed the screens whose lists were
empty in the first acceptance run — a scenario that asserts rows on a screen
with no rows cannot fail, which is why they belong to the seed and not to a
scenario. It then creates the
login user `acceptance` (password `Acceptance-e2e` — a fixture-only local
credential, a superuser, which sees every seeded record through the audited
break-glass of decision Q6=A), points WMS1 at the compose mapserver (real
GetMap answers) and gives the dataset records the three geometry shapes of
#947: a valid polygon, an EMPTY MultiPolygon and no geometry at all. The PKs
and titles the specs assert are in `helpers/fixtures.ts`.

## 3. The run

```bash
docker run --rm --network host --ipc=host \
  -v "$PWD/frontend/e2e:/e2e" -w /e2e \
  -v mrmap-e2e-node-modules:/e2e/node_modules \
  -e E2E_BASE_URL=http://localhost:18085 \
  mcr.microsoft.com/playwright:v1.66.1-jammy \
  bash -lc 'npm ci --no-audit --no-fund && npx playwright test'
```

`--network host` reaches the published `frontend` port from the agent host's
network namespace; the browsers live in the image (`PLAYWRIGHT_BROWSERS_PATH`
is baked in), the test package is pinned to `@playwright/test` 1.66.1 matching
the image. `npm ci` installs the harness — including `typescript`, so
`npm run type-check` is a gate the package itself carries, not an import from
the application. Artifacts land in `.output/` (gitignored): `results.json`,
traces and screenshots of failures, and `boot-metrics.json` — the measured #946
numbers (transferred vs decoded bytes per large payload).

Before the run ends, `support/artifactReporter.ts` scrubs those artifacts
(#1688 "Artifact redaction"): every credential-shaped value in any JSON below
`.output/` is replaced and the login state of the setup project is deleted, so
the `sessionid` cookie and the `authorization` entry of the `acceptance`
superuser never leave the runner with a failure trace. A credential that
survives the scrub turns the run red — the check is an assertion, not a log
line, which is why it is a reporter's `onEnd` and not a worker `AfterAll`.

Environment caveats recorded at the first full green run (2026-11-19,
develop e68310921): the page's `index.html` also references two leaflet
scripts from the unpkg CDN — the harness needs outbound network, and tile
requests to openstreetmap.org shape the map's backdrop but no assertion
depends on them. The numbers of #946 are only comparable within this stack —
the issue's rule against comparing unlike environments applies.

## 4. The Gherkin layer (issue #1689)

`playwright-bdd` 9.2.1 compiles `features/*.feature` into `.features-gen/`
(gitignored) and the result runs as the `bdd` **project of this same config** —
one runner, one login state, one artifact directory for both layers. It is not
a second runtime: no Vite server, no second browser, no second stack.

```bash
# one command for everything: generated scenarios + the plain specs of #1034
bash -lc 'npm ci --no-audit --no-fund && npm test'

# the Gherkin layer alone, and the tiers of it
npm run type-check         # the package's own tsc gate, no application imports
npm run bdd:gen            # compile only — fails on an undefined step
npm run bdd:smoke          # the @smoke tier, i.e. everything but the canary
npm run bdd:test           # every scenario including the canary
npm run bdd:worker         # only the @worker tier — needs the stack's celery-worker (#1693)
npm run bdd:demonstrate    # the canary and the negative probes: must exit nonzero (#1689/#1690 AC)
npm run contract           # the selector contract of #1690, the step contract of #1691 and the record steps of #1692 — no stack, no login
npm run bdd:steps          # the step grammar as documentation
npm run bdd:discovery      # the vocabulary check of #1691 — no browsers, no stack
npm run docs:screenshots   # the documentation camera of #1602 — stack required, never a CI tier
npm run docs:check         # the published pictures against the capture plan — no stack
```

`npm test` generates before it runs — `bddgen && playwright test …` — because a
gate that stays green when `.features-gen/` is missing would not gate the
Gherkin layer at all: Playwright finds no `bdd` project and reports success. It
also excludes `@intentional-failure`: those scenarios assert something the
application never renders or never omits, which is the proof that a red scenario
fails the run loudly and leaves a trace. They are opt-in by name, never part of a
green tier. The `@worker` tier is excluded from the default runs the same way:
those scenarios wait for a real Celery worker to run a job, and the default
stack runs no worker — see the worker tier below (#1693). For the same reason
the documentation camera of #1602 carries `@docs`:
`specs/docs-screenshots.spec.ts` navigates the screens the tutorials describe
and publishes PNGs plus a provenance manifest under
`docs/source/images/tutorials/`, so it runs by hand before a docs release, with
the stack up — `npm run docs:check` verifies the published pictures against the
capture plan offline, without one.

Every run also writes the Cucumber-compatible reports of the Gherkin layer into
`cucumber-report/` (gitignored): `cucumber.json` for machine consumers and
`cucumber.html` as the readable report. They live beside, not inside, `.output/`
because Playwright wipes its `outputDir` when a run begins — the Cucumber
wrapper opens its stream while reporters are constructed, so a file inside
`.output/` is deleted again before anything is written to it. The trace of a red
scenario stays where Playwright puts it: `.output/<test-dir>/trace.zip`.

Where to put a scenario, and what a step may say, is specified by #1688 (step
grammar) and #1687 (waiting and assertion invariants): a step is one of
`Given/When/Then` of the grammar, all UI knowledge lives in
`support/adapters/`, and no step waits on a timeout or a CSS selector. The
authoritative text for both is
`docs/source/development/systemtest-bdd-architecture.rst`; the subsection below
is what #1691 added to prove the vocabulary half of it mechanically.

### A bounded vocabulary, checked by the generator (issue #1691)

The vocabulary is what `steps/` registers — `npm run bdd:steps` prints it, and a
step no feature file reaches is deleted rather than kept "for later". That page
states the rules in one place, including when a new step is justified and what no
step may take over from the adapter; this section is only how they are enforced.

`bddgen` already refuses an undefined step, so the interesting question is the
rest of what the generator knows:

| Case | What the generator reports |
| --- | --- |
| a step text no definition answers | `Missing step definitions`, plus the snippet |
| two definitions match one text (expression + overlapping regex) | `Multiple definitions matched scenario step.` |
| one pattern registered in two step files | the same message, naming both files |
| a definition which cannot receive the table a scenario supplies | `Found step definitions with incorrect arguments` |

```bash
npm run bdd:discovery      # discovery/check.mjs — one bddgen run per case
```

It spawns the native generator per case (`bddgen -c playwright.discovery.config.ts
--tags <case>`) and asserts the message the generator itself prints; it parses no
Gherkin and knows no grammar. The cases live in `discovery/features/` behind
their own config because the generator aborts the whole project at the first
problem — a scenario which demonstrates a broken step would otherwise stop every
real run before it reached a scenario. Nothing in `discovery/` is ever executed,
and no tier runs its `@discovery:` tags. Its positive case is the shipped
vocabulary itself, generated from `playwright.config.ts`.

One limit is part of the contract, and the check pins it: a Data Table is a step
*argument*, so its columns are invisible to discovery — `@discovery:data-table`
requires that a malformed table generates **cleanly**. The shape is therefore
validated by the step that consumes it: the two table steps,
`Then the screen shows the field values:` and the create step of #1692
`When I create a record of {word} with values:`, read their rows through
`fieldTableRows` (`support/dataTable.ts`), which demands
the header `field` and `value` as the *whole* header — a column named twice or a
third column beside the two is a table whose extra cells no pair reads — at
least one row, and no blank cell, and names the offending row when it does not
get them. Each accepted pair of the field-value step is then asserted as the
pairing it states, in one row of the show layout (`seesFieldValue` of the UI
adapter), never as two independent text lookups which a record showing the two
values under the other labels would satisfy; the create step resolves each
pair's value once — `{{uniqueName}}` answers differently per call, so
resolving it twice would remember one name and fill another — fills the
dialog with it and remembers the first row as the record's identity.
`specs/step-contract.spec.ts` proves both directions — the accepted pairing
and each refused shape — without a stack or a browser session, drives the
record steps' decisions (operation gate, table, wait before click) against a
mock world, all in the same `contract` project as the selector contract.

Reuse is demonstrated in a scenario, not in a table: the flow
`Two resource families answer the same step definitions` in
`features/resource-screens.feature` runs `wms` (the service datagrid) and
`dataset` (the metadata explorer) through identical step texts. What differs is
one entry per resource in `support/paths.ts`, which is the whole cost of a new
family.

### Waiting for background work (issue #1693)

Async server-side work — the update jobs of `notify.BackgroundProcess` — is
observed, never slept on. A scenario queues a job with
`When I queue the {word} job for the record named {string}` (the When resolves
the record by its seeded title, takes back any unfinished job of that record
through the API, and posts the trigger, asserting the `201` itself), and waits
with `Then the {word} background process reaches {state}`. Both delegate to the
single bounded waiter in `support/waiters.ts`, which is two chained
`expect.poll` phases against the JSON:API — resolve the job's process row by
`filter[processType]` + `filter[relatedId.in]` excluding the rows that already
existed when the job was queued (missing vs. pending, with its own deadline),
then poll that row by id on `attributes.state`. The state is read, never
re-derived: the derivation belongs to `OperationStateEnum.derive` on the server,
so the harness needs no mirror of it.

What the waiter guarantees, and `specs/worker-waiter-contract.spec.ts` pins
without a stack or a browser:

* **fail fast** — a terminal state other than the expected one throws inside the
  poll callback, which stops `expect.poll` immediately; a failed job is reported
  as failed, with its `errorSummary` and the last observed state, without
  burning the remaining deadline;
* **bounded** — every wait has a deadline; the never-settling case reports the
  last observation plus the correlation (`processType`, `relatedId`, process
  ids), the missing case says the job never produced a process at all;
* **no sleeps, no framework** — native retrying assertions only; there is no
  polling loop, custom DSL or scheduler to maintain, and no step takes a
  timeout parameter;
* **honest waits only** — `WAITABLE_STATES` restricts the wait to `queued` and
  the terminal states. A poll answers one state; observing `running` can never
  prove the process was ever in `retrying`, so a scenario asking for a
  transient state is refused by the waiter rather than satisfied by a state
  which says nothing about the one asked;
* **nothing retried away is invisible** — a read the API refused is recorded on
  the world (`recordPollRejection`) even though the poll simply retries it, so
  the Then "every API call of the scenario is answered below 400" sees the 500
  the retry hid; only the tolerated absence of a row (a plain JSON:API 404 on
  a collection or the detail row) stays unrecorded, because that is what the
  resolution phase exists to wait out. A deadline which ran out while every
  read of the final poll window was refused reports those wire answers itself
  instead of a bare "Timed out".

`queued` is monotonic — any later state of the vocabulary means the process was
queued and has moved on, so waiting for it cannot race a fast worker — while a
terminal expectation is matched exactly, which is what keeps a failed job from
ever satisfying `completed`. On `completed` the Then additionally reads back the
job record itself (a different row, via `filter[service]`) for its completion
stamp: the business outcome is verified independently of the process state.
The collection route both polls share is the one constant
`BACKGROUND_PROCESSES` of `support/waiters.ts`, mirrored from `notify/urls.py`
and pinned by value in the contract spec — a drift is red there, not a 404 on a
healthy stack.

The deterministic stack (`postgis redis mapserver backend frontend`) starts no
Celery worker, so it can only ever answer the states the API itself derives —
scenarios on it wait for `queued` and the HTTP answers, never for completion.
Scenarios that need a job actually executed carry `@worker`, are excluded from
every default tier, and run only via `npm run bdd:worker` against a stack that
includes `celery-worker` (`docker-compose.prebuilt.yml` pins it). A `@worker`
scenario silently passing on a workerless stack is impossible: the waiter
reports the job as missing at its deadline.

The bounded patience is configurable for slow runners: `E2E_WAIT_TIMEOUT`
(default 180 s per settle), `E2E_WAIT_INTERVAL` (1 s) and
`E2E_WAIT_RESOLUTION_TIMEOUT` (30 s for the answers the server itself makes —
the row appearing, the completion stamp landing). The wait step reserves the
matching harness deadline through `reserveWaitTimeout($testInfo)` for *every*
named state — additive, and the budget belongs to `support/waiters.ts` — so a
slow worker produces the waiter's diagnosis, never a bare harness timeout.

## 5. The generic screen layer (issue #1690)

A step names a **resource** and a **business action**; nothing in a feature file
names a route, a class or an index (contract "Selector policy"). Two modules turn
the name into a locator, and both are small on purpose — the review of the first
attempt asked for exactly that (#1690):

| Module | Owns |
| --- | --- |
| `support/paths.ts` | `SCREENS` (route of every screen a feature may name) and `RESOURCE_SCREEN`: for a resource, its screen, its list shape, how a record is opened (`show` / `edit` / `select`) and, for a datagrid, the `titleSource` — the `source` of the column whose cell carries the title. A resource is addressed by its table key or its route, nothing else — an alias no step can type is a second source of truth for nothing. |
| `support/adapters/ui.ts` | every locator of the Gherkin layer — the only module of the harness which knows how the SPA renders. |

A label is deliberately in neither module: it is something the app *renders*, so
the steps read it from the browser (`getByRole` / `getByLabel`) and no copy of a
translation catalog can drift here. There is no resource registry module, no label
table, no per-resource adapter class and no schema diagnostic — each was a second
source of truth for a fact `SCREENS` or the live DOM already answers.

Five rules hold the layer honest:

- **No counting of our own.** Every assertion is a native Playwright assertion on
  a strict locator, so a control that renders late is waited for and a control
  present twice is Playwright's own strict-mode error. Nothing calls `count()` to
  decide whether to proceed and nothing uses `first()` / `last()` to escape
  ambiguity — those two were the shape of the flakiness this issue exists to
  remove.
- **A row is its title cell, inside the region of the list, on the screen the
  step names.** Records go only through the row locators — `tbody.RaDatagrid-tbody
  > tr` and `[id^=dataset-result-]`, both scoped to `RaList-main`, the region
  `ListView` puts around the list and *not* around the aside of the screen — and
  the row is singled out by the cell of the column the resource renders its
  title in (`titleSource` of the mapping, rendered by `DatagridRow` as
  `column-<source>`) whose text *equals* the named value. The explorer renders no
  columns: its row is the one whose *title element* — the `subtitle1` `Typography`
  which `ExplorerView` renders inside the row's `ListItemButton` — reads exactly
  the named value. `hasText` across the row would let "WMS10" answer "WMS1", and
  a button-name prefix combined with an exact text anywhere in the row would let
  a row titled "WMS1 Ost" whose abstract reads "WMS1" answer "WMS1" — the title
  element alone decides both.
  The step asserts exactly one named row before looking for its action — also in
  `When I open the record …`, where two rows of one title of which only one
  renders the action would otherwise open the wrong record — and the resource's
  own route is asserted first, so a row assertion never runs on another screen.
  List-level controls live in the same region, because the toolbar of a list
  renders above the table.
- **The accessible role is the pinned component's, not a guess.** react-admin
  5.15's `ShowButton` / `EditButton` render `component={LinkBase}` — role `link`
  with the translated action word as `aria-label` — so the row action is looked
  up as a link and a same-named `<button>` is the wrong control. The explorer's
  row action is its `ListItemButton` (role `button`, named after the row
  content), kept separate from the row's show/edit links; its selection is the
  `Mui-selected` state class — a documented selector exception, because MUI 9.5
  answers no ARIA state for it.
- **A dialog is its own title, and a step word is data.** `dialogFor(action,
  identity)` matches the dialog whose *title element* — the one its
  `aria-labelledby` names, rendered by `DialogHeader` — reads exactly
  `"<action> <identity>"`: the localized action word and the record
  representation (the resource label for create), with the close button's label
  outside the match and no arbitrary suffix of the identity accepted. The exact
  text is matched on that element alone, never on the body: a dialog headed
  "Edit WMS10" whose body reads "Edit WMS1" is not the dialog of "WMS1", the
  sole dialog of another record is red, and a second dialog of the same title
  is Playwright's strict-mode error. Names are matched escaped and anchored
  ("export" beside "Exportieren", never one for the other), and the row and
  dialog action vocabularies are validated at runtime.
- **A field/value pair is one row of the show layout.** `seesFieldValue(field,
  value)` — the assertion of `Then the screen shows the field values:` — is
  answered by the single element which holds the label the app renders for the
  field *and* the value the scenario names: the row `SimpleShowLayout` builds
  around each of its fields (`RaSimpleShowLayout-row`, a documented selector
  exception) with the label of `Labeled` (`RaLabeled-label`) inside it and the
  value in a descendant which neither is that label nor contains it. Two
  `seesText` calls cannot state the association: they are satisfied by a record
  titled "Beta" whose abstract is "Alpha" answering Title="Alpha" (#1691
  review). Both halves are matched exactly and anchored, the lookup is scoped to
  `screenRegion()` — the rows of the chrome around the record are not its rows —
  and a field the screen renders twice is reported by the count, not resolved
  with `first()`.

The steps of this layer are `When I open the record … of <resource>`,
`When I switch the language to <language>` and the `Then … offers the … action` /
`… is missing` / `… is selected` / `the "…" dialog of (the record "…" of)
<resource> is open` / `the language control of the app bar reads <name>`
assertions — quoted parameters are `{string}`, resource and language names are
`{word}`; the scenarios which exercise them are
`features/resource-screens.feature` — the service datagrid (WMS), the metadata
explorer (dataset, including its selected state) and a term list (keyword,
language, English and German) through one set of steps.

### Generic record actions (issue #1692)

The same layer carries the record mutations, written for no resource in
particular: `When I create a record of <resource> with values:` (a
`field | value` Data Table), `When I open the record I created of <resource>`,
`When I delete the record I created of <resource>` and `When I submit the
create form of <resource>`; each browser mutation is closed by two independent
observations — `Then the notification confirms the record was created|deleted`
on the page *and* the API read-back behind it (`Then the record still exists`,
`Then the record is gone`), plus `Then the "…" dialog of the record I created
of <resource> is open`, `Then the list of <resource> holds no record I
created`, and the validation negative `Then the create form of <resource>
marks the field "…" invalid` with `Then no write request was sent`. What a
resource may do in the browser is a `operations` entry of `support/paths.ts`,
not a step: the steps refuse a resource the mapping does not grant by name —
before navigating — and the read-back and the deterministic `After` cleanup
hit the mapping's API collection outside the browser, so a toast which painted
over a failed write cannot make a scenario green. The created record is named
only by a `{{uniqueName}}` resolved at run time and referred to anonymously
afterwards ("the record I created"), so two nightly runs against one database
cannot collide. `features/record-crud.feature` proves the full lifecycle on
the keyword — whose `ListWithDialogs` screen offers the generic create dialog,
edit dialog and delete button — and the validation negative beside it; a
delete is proven on the real DELETE, which react-admin 5 dequeues only after
the notification's undo window, so the step's wait starts before the click.
WMS and dataset stay read-only in the Gherkin layer until their create paths
are confirmed against the built app.

### Proving a negative (the tier of #1689, extended)

A harness which can only prove presence lets a missing button pass. Two artifacts
close that gap, and both are red by construction:

- `features/selector-negatives.feature` asserts the *absence* of controls the
  seeded SPA does render. Each probe begins with the positive assertion of the
  same control — the same step and the same adapter method as
  `resource-screens.feature` — so the deliberate failure lands on the absence
  assertion, not on a screen which never rendered the row, and `bddgen` already
  fails the run on an undefined step, so "unknown step" cannot be the reason
  either. It carries `@intentional-failure @negative` exactly like the #1689
  canary, so it is excluded from `npm test` and `npm run bdd:smoke` and runs only
  under `npm run bdd:demonstrate`, which must exit nonzero.
- `specs/selector-contract.spec.ts` is the `contract` project of this config:
  browser tests against a DOM shaped like the output of the pinned components
  the adapter is written against (`ListView`'s `RaList-main`, the `column-<source>`
  cells of `DatagridRow`, the datagrid's links with their `aria-label`, the
  explorer's `ListItemButton` with its `MuiTypography-subtitle1` title and its
  state class, the `ListWithDialogs` dialog whose `aria-labelledby` names the
  title of `DialogHeader`, the `RaSimpleShowLayout-row` of `SimpleShowLayout`
  with the `RaLabeled-label` of `Labeled`, and — for the record steps of
  #1692 — the dialog's `TextInput` with its `MuiInputLabel` bound by `for`/`id`,
  the `aria-invalid` react-hook-form leaves on the input itself, the dialog's
  own `save`/`delete` buttons and the `MuiAlert` of the notification stack),
  covering the failure modes a healthy
  application cannot produce — absent, wrong role, a row of the aside rather
  than of the list region, a prefix title ("WMS1" beside "WMS10"), an abstract
  *exactly* equal to another title, an explorer row titled "WMS1 Ost" quoting
  "WMS1" in its abstract, two equal-name rows of which only one renders the
  action, duplicates, late rendering, the sole wrong dialog, a dialog of a
  longer-named record whose body reads the intended title exactly, two dialogs of
  one title, a value which sits under the label of another field, a field row
  whose label the field's own `Labeled` nests below the row, the list's filter
  form still mounted behind the dialog under the created field's own label, an
  input or button of another dialog answering for the intended one,
  `aria-invalid` on the wrapper rather than the input, the list toolbar's
  `save`, an error alert of the same `MuiAlert` shell, and step words
  outside the vocabulary. One of them runs every probe of the
  negative feature against the DOM of a healthy screen and asserts that the very
  locator whose absence the probe claims resolves to exactly one control there:
  a locator which matched nothing could otherwise turn a deliberate failure
  green.

That spec is the harness's own unit test, and it is the only place in the Gherkin
layer where a DOM is simulated: a mock can prove a failure mode, but it must not
stand in for proof that a real screen works, so the happy path of every one of
these locators lives in the scenarios above instead. Its tests are each
load-bearing — reverting the fix they cover (a `hasText` row filter, a `getByText`
over any descendant of the row, a page-scoped row locator, a `getByRole("button")`
row action, a `.first()` on the named row, an unescaped name, an explorer row
identified by a button-name prefix combined with an exact text anywhere in the
row, `getByRole("dialog")` matched by accessible name or by any descendant
instead of by the exact title of the element its `aria-labelledby` names) turns
exactly one of them red.

```bash
npm run contract           # playwright test --project=contract — no stack, no login
npm run bdd:demonstrate    # the canary and the negative probes: must exit nonzero
```

## 6. The accessibility audit (issue #1875)

One dependency does the auditing: `@axe-core/playwright` 4.14.1, which runs
axe-core ~4.14.1 in the page — no second rule engine, no scoring system, no
dashboard. Everything goes through `support/accessibility.ts`: the gate audits
the normative tags `wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa` and `wcag22aa`
(verified against the axe-core version the lock file pins), and a green
scenario claims exactly "axe found no automatically detectable A/AA violation
in this state" — never WCAG, EN 301 549 or BITV conformance.

**The Gherkin side.** One resource-neutral step of the grammar asserts the
gate — `Then the current page has no automatically detectable WCAG A or AA
violations` — and `features/accessibility.feature` runs it over the three
states the stack renders deterministically: the login of an anonymous visitor,
the authenticated wms and keyword lists with their navigation chrome, and the
keyword registration form. `Given I am an anonymous user` drops the inherited
login state (cookies included), so the login scan audits the form and not the
dashboard it would redirect to.

Every audit is preceded by the step which *observes* the state it audits
(#1875 review, P1): `Then the login form is shown`, `Then the list answers
with rows`, `Then the "create" dialog of keyword is open` — all existing
steps of the grammar. axe over a page whose content has not rendered yet is
green without having seen anything; `reducedMotion: reduce` stills animations
but never waits for the answers of the backend. The audited DOM is therefore
the one a reviewer screenshots.

**Reporting.** Per audit, two sanitised JSON attachments ride with the
scenario: the normative result (open violations plus the baseline-covered
findings with their linked defect) and the advisories (`best-practice`
heuristics and `incomplete` nodes — things axe could not decide). The
advisories never gate: they are evidence for the manual review, not WCAG
violations. Attachments carry rule id, impact, help URL and target only, and
the run-wide scrub of `support/artifactReporter.ts` remains the second net.

**The baseline.** `support/accessibilityBaseline.ts` is the only place a
detected violation may be excused, and it starts empty on purpose: the first
red audit is a finding to review, never a to-be-filed entry, and a *new*
violation is red. An entry is `{ fingerprint, dynamic_target?, reviewed_defect }`:
the fingerprint is one `<rule id>|<target>` pair (or the bare rule id, which
only a declared `dynamic_target: true` may carry — the case the linked defect
verifies as generated at runtime), and `reviewed_defect` is an absolute URL of
the project's issue tracker. `validateBaselineEntry` enforces this at load and
again on every audit, so a malformed entry fails the run instead of quietly
excusing its whole rule. One matcher (`isCoveredBy`) decides coverage for the
partition *and* for the `stale-axe-baseline` annotation of an entry which
stopped matching — the gate and the report can never mean different things by
one entry. No blanket rule suppression.

**The gate proves itself.** `specs/accessibility-gate.spec.ts` runs in the
`contract` project — no stack, no login — against DOM the harness controls:
the known-good form passes repeatedly, the known-bad form (unlabeled input) is
asserted red *inside the green tier*, and the baseline policy is unit-tested
as a pure partition. The `@intentional-failure` twin of the known-bad state
fails a run with a nonzero exit under its own tier:

```bash
npm run a11y:demonstrate   # known-bad fixture + snapshot regression: must exit nonzero
```

**Native pilots.** `specs/accessibility-pilots.spec.ts` brings the two native
assertions of #1875 — `toMatchAriaSnapshot` and `toHaveScreenshot` — to one
reviewed region of the real SPA, the keyword datagrid (deterministic seed,
sorted first page, the region the selector contract of #1690 already pins).
The inline ARIA tree is reviewed from the source which renders it —
`ListGuesser` (no bulk actions, the `stringRepresentation`/`id` schema
columns, the `Actions` `WrapperField` holding only the `EditButton` of a
resource without a show screen) and the `DatagridHeader`/`DatagridRow` of the
pinned ra-ui-materialui — and it pins the two first seeded rows with their
ids and edit links. The text of the two schema-driven column headers is not
pinned yet: it is an OpenAPI label the review adds on the first run. They
carry `@pilot` and are excluded from `npm test` and `npm run bdd:smoke`
until their baselines were generated once in the owning environment — the
pinned `mcr.microsoft.com/playwright:v1.66.1-jammy` image, Desktop Chrome
viewport, `reducedMotion: reduce` (set config-wide for exactly this), the en
locale, the light theme and the acceptance seed. That run is also where
`keyword-list-region.png` is created for the first time; neither the PNG nor
a hand-tuned tree exists before it. Regenerate, never hand-edit:

```bash
npm run a11y:pilot -- --update-snapshots   # fills the inline ARIA tree + the PNG
```

A deliberate snapshot regression (a row the seed does not hold) is part of the
`@intentional-failure` tier above, so a content change cannot pass a stale
baseline silently. The dashboard family stays with #1997/#1821 — no snapshot
harness is duplicated here for it.

**What the audit does not cover** — the manual gaps remain with the
reviewers: keyboard operability, focus order and focus visibility (axe checks
some of 2.4.x statically, never the tab sequence), the maps and the geometry
editor (leaflet canvases are opaque to axe), charts, media, reading order,
contrast of transient states, and every requirement beyond what axe
auto-detects of A/AA. Sonar: the `sonarcloud` job of the quality-assurance
workflow analyses the repository only where `vars.SONAR_ORGANIZATION`,
`vars.SONAR_PROJECT_KEY` and `SONAR_TOKEN` are configured (forks and PRs
without them skip it), and no accessibility-specific rules are visible from
this repository — the machine accessibility gate of the frontend is therefore
this axe audit, not the Sonar profile.

## 7. The migration of the plain specs (issue #1695)

Behaviour-oriented specs live as Gherkin scenarios; specs whose subject is the
network, the artifact or the harness itself stay plain Playwright. The
inventory of the migration, per source spec:

| Plain spec | Where its behaviour lives now | What stays in the spec, and why |
| --- | --- | --- |
| `deep-links.spec.ts` | `features/deep-links.feature` — the anonymous hard navigations, answered 200 at the edge up to the login form | the per-asset `content-type` assertions and the missing-bundle 404s of #942: transfer facts of the edge, not states a business reader observes; the `text/html` check of #1036 beside the boot of the same route |
| `map-geometry.spec.ts` | `features/map-geometry.feature` — the three show pages, the honest list, the MAP toggle with its zooms and legend, the service explorer over SEARCH THIS AREA, the viewer | nothing: the whole gate is behavioural; the GeoJSON watch moved into the world (`support/fixtures.ts` attaches it per scenario), the fixed 4 s wait of the area query became the state-based waiter on the logged `bbox_lat_lon__intersects` request |
| `lists-and-contracts.spec.ts` | `features/record-lists.feature` — sorted Language/Keyword/background-process queries, the title sort flip with its ordering, the EXPORT download, the human filter labels of #945 | the `/api/schema` audit that every paginated endpoint documents `sort` (#944): a schema fact read without a browser |
| `portal-search.spec.ts` | `features/portal-search.feature` — the result groups side by side, the term that filters and the cleared term that returns | the `/api/schema` check that `list_DatasetMetadataRecord` exists and `list_DatasetMetadata` does not (#1034), and the request-pattern polls the plain specs already assert |
| `boot-metrics.spec.ts` | not migrated — reporting and comparability of the #946 numbers are the point of the file | everything |
| `selector-contract.spec.ts`, `step-contract.spec.ts` | not migrated — they are the harness's own meta-gates of #1690/#1691 | everything |
| `accessibility-gate.spec.ts`, `accessibility-pilots.spec.ts` | not migrated — the axe audit and its baselines of #1875 | everything |
| `hostname-agnostic-boot.spec.ts`, `write-path-csrf.spec.ts` | not migrated — content-type/CSP/hostname and CSRF facts of #1873/#1910 are request/response assertions | everything |
| `auth.setup.ts` | not migrated — it produces the storage state both layers share | everything |

Two policies the table rests on:

- **Parity before removal.** The migrated specs stay until a green CI run of
  the generated scenarios proves the parity of each outcome (AC 4 of #1695).
  Only then is a source spec deleted, in its own commit; until that run the
  gate is intentionally redundant, never weaker.
- **Selection tiers.** The scenarios added by the migration carry `@smoke`,
  the tier `npm run bdd:smoke` selects and `npm test` runs — the regression
  tier is the whole `bdd` project (`npm run bdd:test`), whose only exclusions
  are the opt-in `@intentional-failure` canary and the `@pilot` baselines.
  No new tag was invented: a scenario either belongs to the gate or it is one
  of the two existing opt-in tiers.

The map scenarios are the harness's one documented selector exception: Leaflet
renders no roles and no accessible names, so `.leaflet-container` and the zoom
controls are observed through the named methods of the UI adapter
(`seesMap`, `zoomMap`, `seesCoverageLegend`) — inside `support/adapters/ui.ts`,
never in a step or a feature file.
