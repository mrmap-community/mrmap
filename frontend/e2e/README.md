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
parallel agents"), built from the revision under test, and — since #1694 —
**with the real background workers**: `celery-worker` and `celery-beat` boot
beside the API, so registration, update, harvesting and monitoring jobs run to
completion by a worker of this stack instead of being described around a stack
which has none. `frontend/e2e/stack.sh` is the executable form of every
command in this section; the notes below explain what it does and why.

### Before booting: the host capacity check

The stack is postgis + redis + mapserver + gunicorn + worker + beat + nginx +
two browsers. `capacity` refuses to start a job the host cannot carry, which is
the failure mode of concurrent acceptance runs on one runner:

```bash
cd <worktree-root>
export MRMAP_AGENT_PROJECT=mrmap-agent-<issue>-<run-id>       # e.g. mrmap-agent-1694-1119
frontend/e2e/stack.sh capacity
```

It checks the docker daemon's memory (>= 6 GiB, `E2E_MIN_MEM_GB`), the CPU
count (>= 2), free disk under the docker root (>= 10 GiB, `E2E_MIN_DISK_GB`)
and that the run's `EXTERNAL_PORT` is free — and prints why it refuses.

### Cold and warm boot

Cold boot (fresh host, or after `down`) is `up` followed by `seed`:

```bash
# the project name of the capacity check above stays exported; the compose
# layers are NOT exported: stack.sh passes one --file per layer itself
export MRMAP_BACKEND_DEV_FP=$(python3 scripts/dev_image_id.py --resolve --image backend --build)
export EXTERNAL_BASE_URL=localhost EXTERNAL_PORT=18085 EXTERNAL_SCHEME=http
export MRMAP_BUILD_REVISION=$(git rev-parse HEAD)             # stamped into the bundle (#1579)
frontend/e2e/stack.sh up         # postgis redis mapserver backend celery-worker celery-beat frontend
frontend/e2e/stack.sh seed
frontend/e2e/stack.sh down       # job-owned teardown, volumes included
```

A warm boot is `up` on the existing volumes followed by `readiness` — the seed
is idempotent, so `seed` may also rerun to return the data to the same rows.
`stack.sh` layers the compose files as explicit `--file` arguments — one per
layer, in the order of `docker compose config` — exports
`COMPOSE_PROJECT_NAME=$MRMAP_AGENT_PROJECT`, and derives
`E2E_TEST_REVISION` from `MRMAP_BUILD_REVISION`; without the prebuilt layer
(no `MRMAP_BACKEND_DEV_FP`) it boots the locally built images, and without
`EXTERNAL_PORT` it derives a per-project port so two stacks are addressable at
once. Root `.env` supplies the stack credentials (`DB_USER`, `DB_PASSWORD`,
`REDIS_PASSWORD`, `DJANGO_SECRET_KEY`, `DJANGO_ADMIN_*`): disposable per-job
values, never personal credentials (#1694 AC 4).

`up` waits by probing the three faces a green run depends on — nginx's
healthcheck alone proves none of them:

| Probe | What it rules out |
| --- | --- |
| `GET /api/auth/session` on the nginx edge | the API finished starting and nginx proxies to it (not just that nginx is up) |
| `celery inspect ping` in `celery-worker` | the worker of *this* project consumes its queues — the #1694 half: a job which is never picked up is not "slow", it is dead |
| WMS `GetCapabilities` on the compose mapserver, CSW `GetCapabilities` on the backend's own `/csw` | the local OGC endpoints answer without a `ServiceException`, from inside the project network |

### Isolation

Two jobs on one host share nothing. The `COMPOSE_PROJECT_NAME` prefixes the
network, the containers and every named volume — separate data is native, not
scheduled. `docker-compose.e2e.yml` adds the other half: `mem_limit`/`cpus`
caps per service (all overridable, `E2E_MEM_*`/`E2E_CPUS_*`), so a runaway
worker or a leaking postgis planner fails one oversized job instead of
starving its neighbour's stack, and `!reset []` on the development overlay's
published ports plus a per-project backend container name, so a second stack
can start while the first holds 5555/5556/8001/8090. Redis is the exception:
its memory is bounded by `--maxmemory` (`REDIS_MAXMEMORY`, #1618) and not by a
container cap, because a cap below that bound gets the broker OOM-killed and
takes this job's queues with it — see the comment in the file, and
`scripts/test_redis_memory_bounds.py` for the guard. The acceptance browser
only needs the nginx edge; everything else is reachable on the project network.
The caps are a job bound, not a production sizing — production server and
process configuration is documented with the deployment, not here.

`EXTERNAL_*` is what the bundle is built against and what the `frontend`
service publishes — one origin behind nginx for browser and API. The backend
runs the dev overlay (`DJANGO_DEBUG=1`) of the standard development stack. The
acceptance surface is the nginx edge and the built bundle, identical to
production for everything this suite measures (compression, routing, cache,
assets, SPA behaviour).

Tearing anything down goes through `stack.sh down`, which refuses a project
name without the `mrmap-agent-` ownership prefix: no flush, no `down -v` can
reach a stack this job did not create (AGENTS.md "Docker ownership and
cleanup", no `--remove-orphans`).

### The failure path

Both checks are assertions, not narration: `capacity` and `readiness` exit
nonzero and say what is missing, so a job which cannot carry the stack fails
before the first scenario instead of producing a red suite nobody can
attribute. The recovery of every boot failure is the same pair — `stack.sh
down` then a cold boot — because the only state a run may rely on is the state
the seed creates. In particular: no PONG from `celery inspect ping` means the
worker or redis of *this project* is broken, and faking a job's completion in a
scenario to get past it would defeat the issue the worker is here for; a
`ServiceException` from either OGC probe means the mapfile or the `/csw`
fixture data drifted, which is a fixture bug to fix at its source.

## 2. The fixtures

```bash
frontend/e2e/stack.sh seed       # = compose exec -T -e E2E_DISPOSABLE_STACK=yes
                                 #   -e E2E_TEST_REVISION="$E2E_TEST_REVISION"
                                 #   backend python manage.py shell -c "$(cat frontend/e2e/acceptance_seed.py)"
```

Run the seed in the already-started backend so it does not start a second
container running migrations against the same database. **Seeding is
destructive**: the seed flushes the database, so it refuses to run unless the
operator names the stack disposable (`E2E_DISPOSABLE_STACK=yes`, which
`stack.sh seed` sets only for a project prefixed `mrmap-agent-`). Never run it
against an existing deployment (#1881). Rerunning it is safe: every step is a
flush-and-reload or an upsert keyed by a stable identifier, and the seed prints
one `SEED-OK` line with the revision and the row counts it produced, so a
fixture which failed to load is visible in the boot log instead of in a later
flaky assertion. Loading those fixtures does not make the rows durable, though:
`flush` truncates with `RESTART IDENTITY`, so every sequence starts at 1 again,
while the fixtures pin integer PKs — and `loaddata` inserts those PKs
explicitly, which never advances a sequence. The next pk-less INSERT therefore
gets a PK a fixture row already holds. That is not hypothetical:
`MonitoringRun.save` creates its `BackgroundProcess` row before the run exists,
which is exactly such an INSERT against the PKs of `test_background.json`, and
the monitoring spec could never trigger a run. The seed therefore resets the
sequence of every model after the loaddata loop (step 2b), the statements
`manage.py sqlsequencereset` prints, so each sequence points just past the
highest loaded PK — seeding is idempotent *and* what it enables (runs, jobs,
processes) stays creatable.

It loads the repository's own behave fixtures (`test_users`, `test_keywords`,
`test_crs`, `test_csw`, `test_wms`, `test_datasetmetadata`, `test_background`,
`test_harvesting_states`, `test_monitoring`), so the browser gate sees the same
deterministic rows the Gherkin suite pins by PK. The middle two seed the
screens whose lists were empty in the first acceptance run — a scenario that
asserts rows on a screen with no rows cannot fail, which is why they belong to
the seed and not to a scenario. `test_monitoring` is the #1694 addition: the
WMS monitoring setting with its GetCapabilities and GetMap probes and the
periodic task which drives them. A seeded setting alone proves nothing, so
`specs/monitoring-lifecycle.spec.ts` triggers a run of that setting over the
same JSON:API the SPA uses and asserts what only the worker can produce — both
probe results of that run, every check true, which means the queue was
consumed and the compose mapserver answered GetCapabilities *and* GetMap. Two
fixture details belong here: the seed replaces the two probe check fields it
stores as JSON lists with real comma separated search strings (they are
CharFields whose checks split on `,`, and a list only survives as its `str()`
repr), and the fixture's `PeriodicTask` is loaded but cannot succeed — its
kwargs do not fit `create_wms_monitoring_run` — so beat ticks fail loudly and
the spec asserts only on the run it created itself. The seed then creates the
login user `acceptance` (password `Acceptance-e2e` — a fixture-only local
credential, a superuser, which sees every seeded record through the audited
break-glass of decision Q6=A), points the seeded WMS rows at the compose
mapserver (real GetMap answers) and gives the dataset records the three geometry
shapes of #947: a valid polygon, an EMPTY MultiPolygon and no geometry at all.
The PKs and titles the specs assert are in `helpers/fixtures.ts`.

Two things make the fixtures *deterministic* rather than merely seeded
(#1694 AC 2 and AC 4). Every OGC endpoint a job under test contacts lives
inside the stack, and the decisive one is the **stored capabilities document**:
`OgcClient` composes every request URL from that document
(`get_operation_url_by_name_and_method`), so without it `service.client` raises
`CapabilitiesBackupMissing` and no job runs at all, while a document taken from
a live endpoint would send every job back out to that endpoint. The seed
therefore attaches rewritten copies of the repository's own documents — the
identical XML `tests/django/registry/tasks/tests_harvesting.py` and
`tests/django/test_csw_harvest_roundtrip.py` prove the harvester parses — to
every live WMS and every catalogue row, so that every operation `xlink:href`
names one stack-local base: the compose mapserver for the WMS rows
(`docker/mapserver/mapfiles/wfs_test_data.map` renders the monitored layer by
the identifier `node1`, which is what `GetMapProbe.build_request` sends as
`LAYERS=`) and the backend's own `/csw` for the catalogues, the same
exception-report-speaking service the behave suite pins. So GetRecord,
GetCapabilities and GetMap all land on a service this stack provides and which
answers — and the seed *asserts* that no live OGC service lacks a document,
because such a service is a broken fixture, not a degraded run. Two
things the fixtures cannot ship at all are attached the same way: the stack's
own `/csw` record, which the flush removed and which every deployment gets from
a data migration, is restored by calling that migration's
`registry.migrations.0002_data.load_initial_data` rather than by repeating its
values; and the two RBSN metadata records get the stored documents
`tests/behave/environment.py` attaches for the very same PKs, because
`GetRecords` composes its response from them (#912). The URL columns are
repointed to agree: `origin_url` of every seeded catalogue — including the
harvesting states of `test_harvesting_states` — away from the `example.com`
URLs of the behave fixtures, and the GetCapabilities operation URL rows both
`Service.get_capabilities_url` and the update jobs read. `MRMAP_CSW_PK` is
excluded from that repoint because the `/csw` endpoint answers from that row,
and historical rows keep what was originally registered. No acceptance job of
this suite dials a live CSW or WMS endpoint, and no fixture carries a personal
credential. And the data is a function of the seed, not of a previous run: the
repointing runs after the flush, the geometry copy keeps the exact PK
`helpers/fixtures.ts` pins it by (the step deletes its own `record_name` first,
so a rerun updates that row instead of inserting a fresh random UUID beside it),
and the twenty synthetic identities of #1881 — `e2e-identity-01` … `-20`, PKs
derived by `uuid5` from one fixed namespace, unusable passwords,
`@example.invalid` addresses — get round-robin membership in the three
deterministic groups `acceptance_readers` / `_writers` / `_admins`. Stable IDs
for lists, owners and role memberships, with the single `acceptance` user
remaining the only login. Reset is `stack.sh seed` again; teardown is
`stack.sh down`.

**Scale is opt-in (#1881).** These twenty identities are the shared fixture
every scenario may rely on. The large production-like corpus — on the order of
30 000 records — is *not* part of this seed and never runs in a tier a normal
run executes: it belongs in a separate opt-in job against its own project name
and the caps overlay. No second seeding framework and no second load generator
here; anyone scaling up composes on these stable PKs and the same fixtures.

Every run also stamps its own identity into the artifacts (#1694 AC 1): the
`E2E_TEST_REVISION` the seed echoes in `SEED-OK` and the `MRMAP_BUILD_REVISION`
the bundle carries (#1579) are written to `.output/e2e-environment.json` by the
reporter below, and `specs/environment-contract.spec.ts` (the `contract`
project) pins that the stamp is complete-or-`unknown`, deterministic, and
untouched by the redaction pass. A green run which cannot name its revision is
a contract violation, not a cosmetic gap.

## 3. The run

```bash
docker run --rm --network host --ipc=host \
  -v "$PWD/frontend/e2e:/e2e" -w /e2e \
  -v ${MRMAP_AGENT_PROJECT}-e2e-node-modules:/e2e/node_modules \
  -e E2E_BASE_URL=http://localhost:18085 \
  -e E2E_TEST_REVISION -e MRMAP_BUILD_REVISION -e MRMAP_AGENT_PROJECT \
  mcr.microsoft.com/playwright:v1.66.1-jammy \
  bash -lc 'npm ci --no-audit --no-fund && npx playwright test'
```

The three bare `-e` flags pass the run's identity through from the boot
environment of section 1; the report of section 2 names anything they do not
carry as `unknown` rather than guessing it.

`--network host` reaches the published `frontend` port from the agent host's
network namespace; the browsers live in the image (`PLAYWRIGHT_BROWSERS_PATH`
is baked in), the test package is pinned to `@playwright/test` 1.66.1 matching
the image. The npm cache volume carries the project name for the same reason
the stack does — two concurrent jobs running `npm ci` into one shared volume is
a race over each other's `node_modules`, not a cache (#1694 AC 3). `npm ci`
installs the harness — including `typescript`, so `npm run type-check` is a gate
the package itself carries, not an import from the application. Artifacts land
in `.output/` (gitignored): `results.json`, traces and screenshots of failures,
`boot-metrics.json` — the measured #946 numbers (transferred vs decoded bytes
per large payload) — and `e2e-environment.json`, the revision stamp of the run
(section 2).

Before the run ends, `support/artifactReporter.ts` scrubs those artifacts
(#1688 "Artifact redaction"): every credential-shaped value in any JSON below
`.output/` is replaced and the login state of the setup project is deleted, so
the `sessionid` cookie and the `authorization` entry of the `acceptance`
superuser never leave the runner with a failure trace. The environment stamp is
written *before* that scan, so it is itself covered by the scrub. A credential
that survives the scrub turns the run red — the check is an assertion, not a log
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
npm run bdd:demonstrate    # the canary and the negative probes: must exit nonzero (#1689/#1690 AC)
npm run contract           # the selector contract of #1690, the step contract of #1691 and the environment contract of #1694 — no stack, no login
npm run bdd:steps          # the step grammar as documentation
npm run bdd:discovery      # the vocabulary check of #1691 — no browsers, no stack
```

`npm test` generates before it runs — `bddgen && playwright test …` — because a
gate that stays green when `.features-gen/` is missing would not gate the
Gherkin layer at all: Playwright finds no `bdd` project and reports success. It
also excludes `@intentional-failure`: those scenarios assert something the
application never renders or never omits, which is the proof that a red scenario
fails the run loudly and leaves a trace. They are opt-in by name, never part of a
green tier.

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
validated by the step that consumes it: `Then the screen shows the field values:`
reads its rows through `fieldTableRows` (`support/dataTable.ts`), which demands
the header `field` and `value` as the *whole* header — a column named twice or a
third column beside the two is a table whose extra cells no pair reads — at
least one row, and no blank cell, and names the offending row when it does not
get them. Each accepted pair is then asserted as the pairing it states, in one
row of the show layout (`seesFieldValue` of the UI adapter), never as two
independent text lookups which a record showing the two values under the other
labels would satisfy. `specs/step-contract.spec.ts` proves both directions — the
accepted pairing and each refused shape — without a stack or a browser session,
in the same `contract` project as the selector contract.

Reuse is demonstrated in a scenario, not in a table: the flow
`Two resource families answer the same step definitions` in
`features/resource-screens.feature` runs `wms` (the service datagrid) and
`dataset` (the metadata explorer) through identical step texts. What differs is
one entry per resource in `support/paths.ts`, which is the whole cost of a new
family.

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
  with the `RaLabeled-label` of `Labeled`), covering the failure modes a healthy
  application cannot produce — absent, wrong role, a row of the aside rather
  than of the list region, a prefix title ("WMS1" beside "WMS10"), an abstract
  *exactly* equal to another title, an explorer row titled "WMS1 Ost" quoting
  "WMS1" in its abstract, two equal-name rows of which only one renders the
  action, duplicates, late rendering, the sole wrong dialog, a dialog of a
  longer-named record whose body reads the intended title exactly, two dialogs of
  one title, a value which sits under the label of another field, a field row
  whose label the field's own `Labeled` nests below the row, and step words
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
