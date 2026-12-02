# Detailed reference — backend/tests/behave/AGENTS.md

This is the detailed technical material retained from the former instruction file. Read only the sections relevant to the task. The current AGENTS.md files govern scope and execution; historical examples and local test commands apply only when the environment supports them.

# Backend Behave scenarios

Gherkin scenarios are the executable specification of the JSON:API and of the OGC endpoints.
`backend/AGENTS.md` says to treat them as authoritative descriptions of expected behaviour, so a
change to user visible behaviour starts here, not in the viewset.

Paths below are relative to `backend/tests/behave/`, commands run from the repository root.

## What lives where

| Path | Contents |
| --- | --- |
| `features/csw/`, `features/json:api/<area>/...` | the scenarios, one file per endpoint or workflow |
| `steps/steps.py` | the generic vocabulary: endpoint, payload, query params, headers, cookies, one step per HTTP method, status / JSON / XPath assertions |
| `steps/manual_updates.py` | the pattern for domain steps: state setup and state assertions of one workflow |
| `steps/periodic_updates.py` | periodic WFS/CSW job creation and unfinished-job reuse assertions |
| `steps/automatic_updates.py` | WMS/WFS additions, removals and reviewed identifier renames |
| `steps/service_alerts.py` | failed update and object visibility setup for cross-service attention |
| `steps/object_permissions.py` | global and group object grants of the service and application record change scenarios, plus the title revert they owe the shared fixture |
| `steps/statistical.py` | Service-specific feature type history for daily statistics assertions |
| `steps/harvesting.py` | Two runs of one catalogue with known starts, for the ordering and the time range of the harvesting job list; rolled back like `statistical.py` does |
| `steps/wfs_preview_image.py` | Automatic WFS thumbnail setup, PNG response and bounded read assertions |
| `steps/shares.py` | Registry shares of #740: organizations, role memberships and owned services as setup, share/revoke/list requests of one service, publish-request acceptance and the grant-row assertions |
| `environment.py` | fixture loading from the `@fixtures:` tags of a feature (`before_all`, `before_feature`), teardown of the mixed `/csw` set and of the #1080 harvesting set (`after_feature`), a fresh API client per scenario (`before_scenario`), refusal of a run whose runner truncates the seeded rows (`assert_seeded_users`), failure dump (`after_step`) |
| `../../../docker-compose.dev.yml` (`behave` service) | how the suite is executed, incl. the coverage wrapper |
| `../../../.github/workflows/quality-assurance.yml` (`acceptance-tests`) | the CI gate that runs all features except `@skip` and uploads `backend/acceptance-tests-coverage-report.xml`, which the service writes into its bind mount `/opt/mrmap` |

`behave-django` runs the scenarios through Django's test client inside a `TestCase` (`--simple`): no
browser, no live server, no Celery worker. A run migrates a `test_mrmap` database from the current
models unless `--keepdb` reuses it. There is no frontend and no HTTP server involved — the
`http://localhost:8000` prefix in a feature is just a path the test client strips.

## Running scenarios

Pick the cheapest tier that covers the change. Measured on this checkout: starting the container and
importing Django costs ~15 s in every tier, so T0 for the **whole** suite takes 21 s without ever
touching a database, a warm `--keepdb` scenario takes 23 s, a cold run that has to migrate
`test_mrmap` first takes 91 s, and the complete suite takes 3 min.

```bash
# T0 - wiring only: reports undefined or mismatching steps without running any scenario
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm behave /bin/sh -c \
  "python manage.py behave --noinput --dry-run 'tests/behave/features/json:api/registry/service/wms/manual_update.feature'"

# T1 - a single scenario, the red/green loop
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm behave /bin/sh -c \
  "python manage.py behave --simple --noinput --keepdb 'tests/behave/features/json:api/registry/service/wms/manual_update.feature:12'"

# T2 - one area
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm behave /bin/sh -c \
  "python manage.py behave --simple --noinput --keepdb --no-skipped 'tests/behave/features/json:api/registry/service/wms'"

# T3 - what CI runs (default command of the service, coverage included)
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm behave
```

Rules that these commands encode:

- **Quote the path.** Most features live below `features/json:api/`; the colon is parsed as
  `FILE:LINE` otherwise. `feature.feature:12` runs a single scenario and is the fastest loop.
- **One behave run per stack.** It uses the same `test_mrmap` database as a `django-tests` container
  in that stack; overlapping runs drop each other's tables and fail with unrelated errors. Behave
  runs of other jobs are unaffected, they run in their own stack (see `../../../AGENTS.md`);
  the stacks share the built image — the isolation is for the database, not for images.
- **`--simple` is not a style choice.** Without it behave-django runs a scenario in a
  `TransactionTestCase`, which flushes the whole database when the scenario ends — while this suite
  loads its fixtures once per feature in `before_feature` and never restores them. So the scenarios
  after the first ask an empty database and the next feature aborts in `loaddata`, whose natural
  keys point at the users of `before_all`. `environment.py` refuses such a run by name
  (`assert_seeded_users`). The flag can not be defaulted in `backend/behave.ini`: it belongs to the
  `behave` management command rather than to behave itself (see
  `behave_django/management/commands/behave.py`), which picks the Django test runner before behave
  reads any config file.
- **`--keepdb` (`-k`) is Django's**, not behave's, and is the difference between minutes and seconds
  on a repeat run. Drop it after any model or migration change, or when a failure mentions the
  database schema — a kept database is not migrated.
- **A kept database also accumulates rows.** `loaddata` only writes the fields a fixture names, so a
  value a fixture dropped stays in the table, and `before_all` creates its users again on every run,
  which pushes the integer pks forward. A scenario that addresses a fixed pk — the `Organization` `1`
  in `add_webmapservices.feature` — can then fail with `Invalid pk "1" - object does not exist`
  although nothing is broken. Recreate the database instead of arguing with it; a `--simple` run never
  creates one, so do it in two steps:

  ```bash
  docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm -e SQL_DATABASE=postgres behave /bin/sh -c \
    "python -c \"import os,psycopg; psycopg.connect(host=os.environ['SQL_HOST'],user=os.environ['SQL_USER'],password=os.environ['SQL_PASSWORD'],dbname='postgres',autocommit=True).execute('DROP DATABASE IF EXISTS test_mrmap WITH (FORCE)')\""
  docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm -e SQL_DATABASE=mrmap behave /bin/sh -c \
    "python manage.py shell -c \"from django.test.utils import setup_databases; setup_databases(verbosity=0, interactive=False)\""
  ```

  The T3 command has no `--keepdb` and destroys the test database itself, which is why CI can not see
  any of this.
- **The suite authenticates as `mrmap` with the password `mrmap`.** The step `I am logged in as …` and
  `login.feature` both use that pair, and the superuser behind it is seeded by `accounts/apps.py`
  from `MRMAP_USER` and `MRMAP_PASSWORD`, which `docker-compose.dev.yml` fills from
  `DJANGO_ADMIN_USER` and `DJANGO_ADMIN_PASSWORD` of the `.env`. A checkout carrying any other admin
  password answers `403` on `login.feature:12` and raises `can't log in user mrmap with password
  mrmap` wherever a scenario grants permissions first — measured as 9 red scenarios on an otherwise
  green checkout, while the tiers of #1640 were being verified. Export the password named above as
  `DJANGO_ADMIN_PASSWORD` for the run — that is what CI's `.env` carries — before reading such a run
  as a regression.
- **`--dry-run` runs without a test database.** behave-django switches to
  `ExistingDatabaseTestRunner`, and behave skips all environment hooks during a dry run — that is why
  no fixture is loaded there. Keep every hook free of writes you would not want in the development
  database, because that is the database such a run is connected to. A dry run leaves every step
  `untested` and still reports one feature as `failed` although no step failed (its
  `Scenario Outline` is not expanded there) while exiting with 0 — read the exit code and the step
  counts, not the feature count.
- **Flags that clash with the Django management command are renamed.** `-c`, `-k`, `-r`, `-S`, `-v`,
  `--no-color`, `--runner`, `--simple` and `--version` must be passed to behave as `--behave-*`
  (see `behave_django/management/commands/behave.py`). `--tags`, `--name`, `--format`, `--outfile`,
  `--dry-run` and `--no-skipped` pass through unchanged.
- **Machine readable output**: add `--format=json --outfile=/tmp/behave.json --behave-no-color` to
  get a parseable result instead of ANSI coloured text. The exit code is the gate; `after_step`
  already prints the body of the response that failed.
- Only the `@skip` tag has a meaning in CI (`--tags=-skip`). Everything else is descriptive.
- `backend/behave.ini` holds the defaults: the feature path and `-@skip`. That is why
  `python manage.py behave --dry-run` needs no argument here. CI and the VS Code task pass their own
  options, and a command line option always wins over the config file.

## The suite is green

State of `tests/behave/features` on this checkout:

| | passed | failed | error | skipped |
| --- | --- | --- | --- | --- |
| features (73) | 73 | 0 | 0 | 0 |
| scenarios | 542 | 0 | 0 | 0 |

Behave **is** therefore a green/red gate: a red T3 run belongs to the change that made it red, and
`definition_of_done.rst` is answered by the four counts. No scenario is skipped; how a refused
`/csw` request is asserted is answered by the section at the end of this file.

Two conventions keep it green, and the harness enforces both so that no scenario has to repeat them:

- **The send steps negotiate JSON.** `steps/steps.py` adds `HTTP_ACCEPT: application/vnd.api+json`
  to every request unless the scenario sets that header itself. Without it DRF answers with the
  browsable API renderer (`extras.utils.BrowsableAPIRendererWithoutForms` is first in
  `DEFAULT_RENDERER_CLASSES`) and `context.response.json()` raises
  `ValueError: Content-Type header is "text/html; charset=utf-8", not "application/json"`.
- **Endpoints that are not JSON:API say so.** `LoginView` and `LogoutView` set
  `renderer_classes = [JSONRenderer]` and the schema view answers with `application/json`, so
  `features/json:api/auth/*.feature` and `retreive_schema.feature` override the header in their
  `Background:`. A `406` in a new scenario means endpoint and scenario disagree about the media
  type: decide which one is wrong instead of silencing it.

Never "repair" a red scenario by deleting its assertion, and never widen the Accept default to make
a `406` disappear — it is the only thing that catches a view that stopped serving JSON:API.

`after_step` prints the failing step with its file and line, the status and the content type, the
response body, and for an HTML response the hint instead of the whole page — so a red run explains
itself without drowning the log.

### How the `/csw` refusals are answered

`/csw` answers every refused request with the `ows:ExceptionReport` of OWS Common
at HTTP 400 (`registry/ows_lib/response/exceptions.py` builds it; OGC 07-006r1,
10.3.7). The scenarios assert the parts which carry a refusal — the report's
`version` and the `exceptionCode`, `locator` and `ExceptionText` of its
`Exception` — instead of pinning the whole document. One exception per refusal,
built from the request it answers, whatever the refusal is found in: the view,
the request analysis or the handler names `code` and `locator` and hands over
`ogc_request=`, and the exception reads the identity of the report out of the
request. #908 un-skipped the five exception-report scenarios of the two
`features/csw/` files and #866 completed what they waited for: no report of the
machinery is answered empty — a skeleton which declares no element to fill
raises instead of answering a childless root — and the KVP request the CSW
builder synthesizes carries its `typeNames`, constraint `version` and Envelope
`srsName` as the attributes they name. The `VERSION` refusals of `GetRecords`
(#910) and the parsing reports of the POST binding (#912) are asserted the same
way; the view answers the `VERSION` ones before the metadata search runs.

## Writing or changing a scenario

1. Look for a feature that already covers the behaviour — the file is named after the endpoint, so
   `grep -rn "<api path>" features/` answers it in one step.
2. Write or extend the scenario **before** the implementation, run T0 to see the undefined steps,
   then implement steps and production code until the scenario is green.
3. Placement mirrors the API path: `features/json:api/registry/<area>/<resource>/<verb>_<resource>.feature`.
   A workflow that crosses resources goes into the folder of the resource it is about.
4. The `Feature:` title is an identifier: `<Resource> <Verb> Endpoint`, unique across the suite
   (titles are used to pick fixtures, see below).
5. `Background:` holds the endpoint, the `HTTP_ACCEPT` header of an endpoint that does not serve
   JSON:API (see "The suite is green"), the content type and the payload template of the endpoints
   that take one, plus the login or the mock that *every* scenario in the file needs
   (`logout.feature`, `add_webmapservices.feature`). Nothing else: request parameters that carry the
   behaviour belong to the scenario, because a `filter[...]` in a `Background` hides what the
   assertions are counting. Login stays in the scenario whenever "anonymous" is the behaviour under
   test.
6. One scenario per observable behaviour, named after the behaviour
   ("Anonymous users cannot queue updates"), not after the status code. Use `Scenario Outline` +
   `Examples` for permission or filter matrices instead of copy-paste scenarios.
7. Assert what carries the behaviour: the status code *and* the payload attribute, plus a domain
   `Then` if the promise is made in the database.
8. Scenarios must not depend on one another. Behave pushes a context layer per scenario, so
   everything a scenario or its `Background` puts on `context` is gone in the next one — but the
   fixtures are loaded **once per feature and are not restored**: setup that changes rows has to be
   reverted by its own domain step (`remove_update_settings` does that) instead of relying on
   scenario order. Features run in alphabetical path order; do not exploit it.

9. A denial asserts *why* it was denied, not only the status code. A JSON:API endpoint answers a 4xx
   with `{"errors": [{"detail": ..., "status": "403", "code": ...}]}` — there is no `title` — so the
   status step is followed by the code that names the reason:

   ```gherkin
   Scenario: Can't delete as anonymous user
       Given I am an anonymous user
       When I send the request with DELETE method
       Then I expect the response status is 403
       Then I expect that response json has an attribute "errors.[0].code" with value "not_authenticated"
   ```

   `not_authenticated` is a client that never identified itself, `permission_denied` a client that may
   not do this, `not_found` a resource that is gone. Naming the actor with `I am an anonymous user`,
   instead of leaving the login out, is what lets a table column carry it. `auth/login`, `auth/logout`
   and `/api/schema` answer plain `application/json` (see "The suite is green"), so they have no
   `errors` array. A scenario that deletes something reads the resource back afterwards, so that its
   204 is followed by a 404.

## Scenario outlines

An endpoint is usually probed with the same steps once per search, filter or include parameter. Those
families are `Scenario Outline`s with one `Examples` table, so covering a new parameter means adding a
row:

```gherkin
Scenario Outline: Can <action>
    Given I set a queryparam "<param>" with value "<value>"
    When I send the request with GET method
    Then I expect the response status is 200
    Then I expect that response json has an attribute "meta.pagination.count" with value "<count>"

    Examples:
        | action          | param                   | value | count |
        | search by title | filter[search]          | WMS1  | 1     |
        | filter by title | filter[title.icontains] | WMS1  | 1     |
```

- Name the columns after what varies and put the readable case name into the first one: behave
  substitutes `<action>` when it prints `Scenario Outline: Can search by title -- @1.1`, so the report
  stays as readable as the files that had one scenario per row.
- One row is one scenario, run with all `Background` steps. **An outline saves no runtime and no HTTP
  calls**, it only removes the duplicated text. `feature.feature:12` still addresses a single row, and
  every row inserted above it shifts that line number.
- Fold only scenarios that are the same behaviour over different inputs. A scenario that asserts more
  than the outline does — a query count, a second attribute, an attribute path that differs per case —
  stays on its own, because a table column can not make a step optional. The same holds when similar
  shapes carry different meanings, such as a group filter and a user filter that keeps shared rules.
- A request payload can not become a column, since it is a docstring and a cell is one line. Keep the
  payload the scenarios share in the `Background` and let the scenarios that deviate set their own.
- Keep a value out of the table when it is wider than the table is long — the GeoJSON polygon of a
  `filter[bboxLatLon.contains]` — and leave that scenario on its own, with a comment saying why.

## Filter and sort scenarios

A list endpoint with a filterset advertises dozens of `filter[...]` parameters, and the schema
documents fewer `sort` fields than the endpoint accepts. One scenario per parameter would be hundreds
of scenarios that all run the same code, so the suite covers **one row per filter class and per
hand written method**, not one row per parameter:

| Code path | Covered in | Measured detail |
| --- | --- | --- |
| auto generated `exact`, `contains`, `icontains`, `in` | `registry/service/wms/list_webmapservices.feature`, `notify/backgroundprocess/list_backgroundprocesses.feature` | `contains` is case sensitive and `icontains` is not, which is why both are listed next to each other |
| typed filters (`CharFilter`, `NumberFilter`, `BooleanFilter`, `UUIDFilter`, `DateTimeFilter` with `gte` / `lte` / `range`) | `registry/service/wms/list_webmapservices.feature`, `registry/service/wms/list_historical_webmapservices.feature`, `registry/harvesting/list_harvestingjobs.feature`, `registry/harvesting/filter_harvestingjobs.feature`, `registry/harvesting/list_harvestinglogs.feature` | `filter[historyDate.range]` takes two ISO 8601 values separated by a comma |
| collection filters (`NumberInFilter`, `UUIDInFilter`) | `registry/security/list_related_allowedwebmapserviceoperations.feature`, `registry/harvesting/list_harvestingjobs.feature`, `registry/harvesting/filter_harvestingjobs.feature` (`phase__in`), `registry/harvesting/list_harvestinglogs.feature` (`harvesting_job__in`, `kind__in`) | the allowed-operations filterset declares its lookups inside the field name (`filter[id.in]`), the others as lookups of a parameter |
| GIS lookups `contains`, `covers`, `intersects`, `equals` | `registry/service/wms/layer/list_layers.feature`, `registry/service/wms/list_webmapservices.feature` | one whole-world polygon and one small rectangle is what separates the four; the counts differ per lookup |
| choice and relation filters | `registry/security/list_related_allowedwebmapserviceoperations.feature`, `notify/backgroundprocess/list_backgroundprocesses.feature` | a filter whose model field has choices answers `invalid_choice`, not an empty list |
| hand written `method=` filters | `registry/service/wms/list_historical_webmapservices.feature` (`delta`, `delta_size__gt`, `changed_or_created`, `changed_or_deleted`), `registry/harvesting/list_harvestingjobs.feature` (`is_unready`), `registry/harvesting/filter_harvestingjobs.feature` (`is_running`, `has_import_error`, `unhandled_records`), `registry/security/list_related_allowedwebmapserviceoperations.feature` (`access_group`, `access_user`) | these carry logic of their own, so each gets its own scenario and asserts a count instead of a `200` |
| `sort` | `registry/security/list_webmapserviceoperations.feature`, `registry/security/list_related_allowedwebmapserviceoperations.feature`, `registry/service/wms/list_historical_webmapservices.feature`, `registry/service/wms/layer/list_layers.feature`, `registry/harvesting/list_harvestingjobs.feature`, `registry/harvesting/sort_harvestingjobs.feature` (`±progress`), `registry/harvesting/list_harvestinglogs.feature` (`±timestamp`), `registry/harvesting/list_temporarymdmetadatafiles.feature` (`±request_id`), `registry/harvesting/list_periodicharvestingjobs.feature` (`id`, `±service`, and the refusal of `name`), `registry/metadata/list_datasetmetadata.feature`, `registry/metadata/list_keywords.feature` (`±stringRepresentation`), `notify/backgroundprocess/list_backgroundprocesses.feature` | asserts `data.[0].id`, so the order and not only the answer, plus one scenario with a field that does not exist; the keyword list names the **display string** instead, because a keyword's `id` is the surrogate whichever loaddata created first and shifts with the fixtures the run loads (#1640) |

Three rules make such a table worth having:

- Assert the **count or the first id**. A filter that is wired to the wrong column answers `200` with
  everything, and a sort that is ignored answers `200` in table order. `meta.pagination.count == 2`
  on a list of two rows says nothing about the order the scenario claims to test.
- Take every value from the fixture the feature already loads. A made-up uuid asserts that the lookup
  returns nothing, which is exactly what a broken lookup returns.
- Sort scenarios follow a caller. `grep -rn "sort=" ../../../frontend/src` is the short list of fields
  that have to keep working; do not add a scenario for a column nobody orders by.

A rejected parameter belongs to the contract, so an endpoint that got a new filter also gets one
scenario that asks for a parameter which does not exist. The code names where the value failed:

| Value refused | `errors.[0].code` | Example |
| --- | --- | --- |
| a `filter[...]` or `sort` that was never configured | `invalid` | `filter[not_a_field]`, `sort=not_a_field` |
| a value outside the choices of the field | `invalid_choice` | `filter[processType]` with free text |
| anything but a complete uuid for a uuid filter | `invalid` | `filter[id.contains]` with eight hex digits — the uuid validator runs before the lookup, so a uuid filter can not search *inside* a uuid |

**A generated test over the whole schema was tried and dropped.** Looping the parameters of
`/api/schema` through one scenario can only assert "answered", which is the one thing a filter
scenario must not assert, and it turns every schema edit into a red suite without naming a behaviour.

Two gaps are worth knowing before reading too much into a green list scenario:

- `sort` is validated against `ordering_fields`, and where a viewset does not set it, the accepted set
  is broader than the `sort` enum of the schema — the same field can be sortable on one endpoint and
  refused on the next (`wms-operations` and `wfs-operations` differ in their sort surface).
- Two number filters that look the same are not: `contains` on a generated filterset falls back to a
  char filter and compares the integer primary key as text, so `filter[id.contains]` with `2` finds the
  second harvesting job. The allowed operations declare `id__contains` by hand as a `NumberInFilter`,
  which parses the value into a list, and there the same parameter answers with nothing. Both are
  asserted with their measured count, because a schema reader can not tell the two apart.

- A declared filter can break the endpoint instead of refusing the value.
  `registry/filters/security.py` declares `id__exact` of the allowed operations as a `NumberInFilter`
  with `lookup_expr="exact"`, so the list it produces reaches a lookup that expects one number and
  `filter[id.exact]` answers `500` with `TypeError: int() argument must be ... not 'list'`. The scenario
  that would cover it is written out as a comment in
  `features/json:api/registry/security/list_related_allowedwebmapserviceoperations.feature`; assert it
  as a `200` together with the fix, never as a `500`.

Since #1015 the default (progress) formatter survives a run without any flag. It used to die at the
first scenario with `TypeError: not all arguments converted during string formatting`: the
`post_migrate` handler in `registry/apps.py` logged `logger.info("metadata orphans:", count)`, and the
`flush` of the default runner's `TransactionTestCase` re-fires that handler inside the log records
behave captures for a scenario — behave formats the captured records itself when it closes the
capture scope, so the broken record stopped the run whatever formatter was chosen (`-f plain` alone
died too; only `--simple`, which does not flush, or `--no-capture` avoided it). The green invocation
stays `manage.py behave --simple` for a different reason: the default runner runs a scenario in a
`TransactionTestCase` and flushes the whole database when the scenario ends, which deletes the rows
`before_all` and `before_feature` have committed, so the sibling scenarios of a fixture-tagged
feature ask an empty database and the next feature aborts in its loaddata with
`HOOK-ERROR in before_feature`. #1025 turned that trap into a stated refusal: `assert_seeded_users`
compares the users `before_all` loaded before every feature and scenario and names the `--simple`
command to run instead, so nobody reads the empty database as broken fixtures (see the `--simple`
rule under "Running scenarios").

## Step vocabulary

Search before adding a step: `grep -rn "<wording>" steps/`. Reuse beats invention, and a step that
reads like the existing ones is what keeps the scenarios reviewable.

| Vocabulary (`steps/steps.py`) | Steps |
| --- | --- |
| request target | `I use the endpoint {url}`, `I set the content type of the request to {content_type}`, `I set the request payload to:`, `I set a queryparam "{param}" with value "{value}"`, `I set the header "{name}" with value "{value}"`, `I set the cookie "{name}" with value "{value}"` |
| authentication | `I am logged in as {user} with password {password}`, `I am an anonymous user`, `I use token based authentication for user "{user}"`, `I use token authentication as {user}`, `I enforce csrf checks`, `I logout the current user` |
| execution | `I send the request with GET/POST/PATCH/DELETE method` |
| assertions | `I expect the response status is {status}`, `I expect that response json has an attribute "{path}"[ with value "{value}"]`, `I expect that response json does not have an attribute "{attribute}"`, `I expect that response header "{name}" contains "{value}"`, `I expect that there is a xpath "{xpath}"[ with value "{value}"]`, `I expect that response xml content is:`, `I expect that "{n}" queries where made` |
| mocking | `I mock the function "{func}" of the module "{module}" with return value as object` (stopped in `after_scenario`) |

- Add a **generic** step to `steps.py` only when it works without knowledge of a model.
- Add a **domain** step to `steps/<domain>.py`, one module per area mirroring the feature folder;
  `manual_updates.py` is the template: `Given` steps that create rows and permissions
  (`assign_perm`), `Then` steps that compare database state.
- Parse style is `{param}` or `"param"`; stack `@given`/`@then` decorators on one function when the
  same wording is both setup and assertion, as the existing steps do.
- Everything stored on `context` beyond the table above is domain state and belongs next to the
  domain step that reads it.

## Test data

- `before_all` loads `accounts/fixtures/test_users.json`: `User1` and `User2` (password equals the
  username) plus the groups `Group1`, `Group2` and `Default-Permissions`. The admin superuser and
  guardian's `AnonymousUser` row come from `post_migrate` while the test database is created; the
  credentials are `DJANGO_ADMIN_USER` / `DJANGO_ADMIN_PASSWORD` from `.env`, which is what the
  `Basic` header in `auth/login.feature` encodes.
- Feature fixtures live in `registry/fixtures/`, `notify/fixtures/` and `accounts/fixtures/`:
  `test_wms.json` (2 WMS, 9 layers, operation urls), `test_wfs.json` (2 WFS, 5 featuretypes),
  `test_csw.json` (3 CSW, 2 harvesting jobs), `test_harvesting_states.json` (2 CSW, 3 harvesting
  runs in the phases the run facets of #1080 narrow, 4 log lines, 2 temporary files, 2 schedules —
  its own pks `1080xxx` and uuids `aaaa1080…`/`bbbb1080…` keep every count of the `test_csw.json`
  features untouched, and `environment.py` removes its rows in `after_feature` for the same
  reason), `test_mapcontext.json` (2 mapcontexts, 11 layers,
  group object permissions), `test_datasetmetadata.json` (plus the XML files under
  `tests/django/test_data/`), `test_keywords.json` (159 keywords), `test_crs.json`,
  `test_monitoring.json`, `test_allowed_wms_operation.json`, `test_allowed_wfs_operation.json`,
  `test_background.json` and `test_csw_mixed_records.json` (one service and one application
  metadata record for the mixed `/csw` features, whose stored documents
  `environment.py` attaches from `tests/django/test_data/csw/` and whose rows it removes
  again in `after_feature`, so a feature loading it does not move its siblings' counts).
- A feature declares its data with one tag per file: `@fixtures:test_keywords.json
  @fixtures:test_wms.json`, in the order `loaddata` should read them — that order is what resolves
  foreign keys between fixture files, so copy it when a new feature needs the same set.
  `@no_fixtures` says the scenarios need nothing beyond those users. `before_feature` refuses a feature
  with neither tag, and one with both, so a feature can no longer run against an empty database and
  pass on `meta.pagination.count == 0` without testing anything. These tags replaced a mapping that
  picked the files out of the `Feature:` title; with that mapping gone, a title no longer has to stay
  unique for the suite to work.
- The tags were generated from what each feature actually loaded, which was not always what its title
  suggested: `mapcontextlayer/list_mapcontextlayers.feature` never matched the old mapping (its title
  reads `MapContexLayers`) and therefore still runs without `test_mapcontext.json`. Adding that fixture
  means re-measuring every count in that feature, so do it on its own.
- Fixture UUIDs are referenced by scenarios and by steps (the WMS
  `cd16cc1f-3abb-4625-bb96-fbe80dbe23e3` is also `SERVICE_ID` in `steps/manual_updates.py`), and some
  scenarios address integer pks such as `mapcontextlayers/9`. Changing a fixture therefore means
  grepping for the old value in `features/` and `steps/`.
- Fixture files reference each other by natural key, so list them in dependency order:
  `@fixtures:test_keywords.json` **before** `test_wms.json`, `test_wfs.json` or `test_csw.json`,
  which otherwise abort the feature with
  `DeserializationError: Keyword matching query does not exist`. The tags are loaded in the order
  they are written on the feature.
- The other way a fixture depends on another is a plain primary key, and that one is invisible until
  it is loaded first: `test_datasetmetadata.json` used to name `MetadataContact` 1, a row only
  `test_wms.json` and `test_wfs.json` declared, so every feature or test class listing it had to load
  one of those before it. The two `/csw` features are alphabetically first and were the first to
  abort with `IntegrityError: ... violates foreign key constraint
  "registr_datasetmeta_dataset_contact_id..."` once they were un-skipped (`loaddata` defers its
  constraint checks to the end of the run, so the violation names the fixture, not the feature). It
  names the contact it declares itself now. When a fixture names a pk, grep that table's rows in the
  other fixtures before assuming the file is self-contained.
- These fixtures are shared with the Django unit tests: check `grep -rl <fixture-name> ../../django`
  before editing one.

## Green is not always asserted

- `I expect that "{n}" queries where made` counts the queries of the request performed by the last
  send step (`CaptureQueriesContext` in `steps/steps.py`); a scenario that never sent a request fails
  with `AttributeError: context.queries`. The count is everything the request touched: session and
  permission lookups, the queryset, the count for pagination and the `include`d relations. The
  numbers in the 14 scenarios that carry it were measured, not guessed — a jump is the endpoint
  having gained queries, so fix the endpoint or write down in the pull request why the extra query
  is justified.
- `... with value "false"` compares `str(bool(value))` with the expected word, so an assertion on a
  falsy value can fail. Everything else goes through `assertJSONEqual` first and a string comparison
  after it, so write the value the way the renderer prints it (`0`, `null`, `WebMapService`).
- JSON paths are dotted and index lists with `data.[0].id`; `_traverse_json` falls back to the
  response root when an intermediate value is falsy, so assert on leaf values.
- There is no Celery worker and no network in a scenario. Mock with the step above or create the
  state a task would have created; never wait for background work.
- `--use-existing-database` is not a shortcut: it points the run at the configured database, and the
  hooks then load their fixtures into it.

## Where scenarios are missing

Roughly two thirds of the route prefixes registered in `../../registry/urls.py` are not addressed by
any scenario. Nothing covers the WFS and CSW update jobs and settings, `layer-mappings` and
`featuretype-mappings`, the `*-proxy-settings` and `*-authentication` records, the monitoring probes,
probe results and `wms-monitoring-runs`, the harvesting sub-resources, `service-metadata`,
`metadata-contacts`, `mime-types`, `licences`, `referencesystems`, `historical-wfs`, `historical-csw`
and `historical-featuretypes`. Of the proxy settings only the WMS add endpoint answers a scenario
(`add_webmapserviceproxysettings.feature`, since #1148); its update, list and retrieve endpoints and
the whole WFS side are still open. `/csw` answers its `GetRecords` in `features/csw/get_records.feature`
since #855 and every refused `/csw` request since #908 (see above); #907 added
`features/csw/describe_record.feature` for the mandatory `DescribeRecord` and
`features/csw/operation_dispatch.feature` for the unknown-operation fallback and
the case-insensitive KVP `REQUEST` value; #910 added the `GetCapabilities` document itself —
content assertions for the default response, the `Sections`, `AcceptVersions` and `AcceptFormats`
negotiation, and the `VERSION` refusals of `GetRecords`; #912 added
`features/csw/post_binding.feature` for POST XML dispatch, constraints and parsing reports;
#829 added `features/csw/get_records_mixed_types.feature` (all three record kinds in one paged
stream and the `type` filter over them, on the `test_csw_mixed_records.json` fixture whose rows
an `after_feature` hook removes again for the sibling features) and
`features/csw/get_record_by_id.feature` (the by-id lookup over that mixed set).

Inside the endpoints that *do* have a list scenario, the open part is narrower and known (see "Filter
and sort scenarios"): no fixture row exists for an update job or a monitoring run, so the two sort
fields of the frontend that order those lists — `sort=doneAt` of `ServiceUpdateJobsCard` and
`sort=dateDone` of `MonitoringRunsCard` — are not asserted anywhere. The harvesting lists closed their
gap with #1080: `filter_harvestingjobs.feature`, `list_harvestinglogs.feature`,
`list_temporarymdmetadatafiles.feature` and `list_periodicharvestingjobs.feature` assert the facets
of the four harvesting collections on the `test_harvesting_states.json` fixture. What is left there
is a fixture row for an update job. The creation of a run became orderable with #1079, which filled
the column, and `sort=dateCreated` is asserted by the two runs `steps/harvesting.py` writes and
rolls back in `list_harvestingjobs.feature` — not from a fixture row, because the loaded jobs belong
to two different catalogues while the harvesting screens are about the runs of one. That assertion
is about the endpoint: the card itself still orders by `doneAt`, which is the value its throughput
measure is about. The `sort=progress` of #1130 is asserted by `sort_harvestingjobs.feature`, which
loads the states fixture rather than joining `list_harvestingjobs.feature`: the progress of a run is
an annotation of its steps (#1071), and only the states fixture answers a run which is half way
through them — `test_harvesting_states.json` is removed again by `after_feature`, so the counts of
the `test_csw.json` feature stay what they are.

To re-check that list without a database:

```bash
cd backend && python3 - <<'PY'
import glob, re
src = open('registry/urls.py').read()
segments = set(re.findall(r"register\(\s*[r]?['\"]{1}([^'\"]+)['\"]", src))
features = ''.join(open(f).read() for f in
                   glob.glob('tests/behave/features/**/*.feature', recursive=True))
missing = sorted(s for s in segments if s.strip('/').split('/')[-1] not in features)
print(f'{len(segments) - len(missing)} of {len(segments)} registered route'
      ' segments appear in a feature')
print(', '.join(sorted(missing)))
PY
```

That heuristic counts a route as covered when a scenario names it; it is a starting point for
choosing work, not a coverage report.

## Definition of done for a scenario change

- The scenario was red before the production change and green after it, with the T1 command and its
  exit code in the report.
- The T2 run of the touched area and the T3 run were executed before the pull request; their counts
  are compared against the baseline above, as `definition_of_done.rst` asks for.
- New or changed steps went into the right module and the table in this file was updated.
- `../.venv/bin/flake8 tests/behave/environment.py tests/behave/steps/<module>.py` from `backend/`
  reports nothing new for the files you touched. CI excludes `tests/` from its tree-wide run, and
  `steps/steps.py` carries pre-existing `F811` findings from its `step_impl` naming — do not add to
  them, and do not rename them on the side.
- Every new `Feature:` carries `@fixtures:` tags or `@no_fixtures`, its scenarios and outlines read as
  the rules above say, and no `@skip` was added without a tracked reason.


