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
  mcr.microsoft.com/playwright:v1.65.1-jammy \
  bash -lc 'npm ci --no-audit --no-fund && npx playwright test'
```

`--network host` reaches the published `frontend` port from the agent host's
network namespace; the browsers live in the image (`PLAYWRIGHT_BROWSERS_PATH`
is baked in), the test package is pinned to `@playwright/test` 1.65.1 matching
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
npm run bdd:demonstrate    # the canary alone: must exit nonzero (#1689 AC)
npm run bdd:steps          # the step grammar as documentation
```

`npm test` generates before it runs — `bddgen && playwright test …` — because a
gate that stays green when `.features-gen/` is missing would not gate the
Gherkin layer at all: Playwright finds no `bdd` project and reports success. It
also excludes `@intentional-failure`: that scenario asserts text the
application never renders, which is the proof that a red scenario fails the run
loudly and leaves a trace. It is opt-in by name, never part of a green tier.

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
`support/adapters/`, and no step waits on a timeout or a CSS selector.

## 5. The selector layer (issue #1690)

Three modules decide how a step reaches a control, so that no feature file ever
names a route, a class or an index:

| Module | Owns | Verified by |
| --- | --- | --- |
| `support/registry.ts` | the resource: its React-Admin route, its JSON:API collection, the shape of its list, the names its records carry, its seeded records | `support/registry.spec.ts` (resolution + drift guards against `Definition.tsx`, the URL confs and `i18n/de.ts`) |
| `support/labels.ts` | the accessible names of the screen chrome, per locale | `support/labels.spec.ts` (the German answers against the app's catalog) |
| `support/selectors.ts` | the resolution: scoped `page`/`dialog`/`list`/`show` lookup, one element or a loud failure | `support/selectors.spec.ts` (success, absent, duplicate-label, nested dialogs) |

`support/adapters/resource.ts` is the only thing a step talks to for one resource;
`E2EWorld.resource(name)` hands it out, resolving the business name of the step
through the registry. Row selectors stay in `adapters/ui.ts` (#1689).

The OpenAPI document is consulted at exactly one point — `ResourceAdapter.operations()`
asks whether the deployment has the operations whose presence `components/MrMapFrontend.tsx`
derives `hasList` / `hasCreate` / `hasEdit` / `hasDelete` from (`list_`, `create_`,
`partial_update_`, `destroy_` of the resource, matched here by path and method so a
renamed `operationId` cannot blind the harness) — and only to fail early when the
deployment has no such screen. No form control is ever guessed from the schema: a field is found by
the label the screen renders, and a control which is missing or present twice
raises a `SelectorError` naming the resource, the control, the scope and the
candidates that were tried, with a screenshot under `.output/evidence/`.

The unit project needs no stack and no browser:

```bash
npm run unit               # playwright test --project=unit
```
