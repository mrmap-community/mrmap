# Detailed reference — backend/AGENTS.md

This is the detailed technical material retained from the former instruction file. Read only the sections relevant to the task. The current AGENTS.md files govern scope and execution; historical examples and local test commands apply only when the environment supports them.

# MrMap backend

Django / Django REST Framework backend using `rest_framework_json_api`,
`drf-spectacular`, PostgreSQL/PostGIS, django-simple-history, Celery and Django Channels.

Paths in this file are relative to `backend/`. The internals of the `registry` monolith are
described in `registry/AGENTS.md`.

## Architecture

Business logic should generally live in:

- model methods (`registry/models/`)
- QuerySets and managers (`registry/querys/`, `registry/managers/`)
- mapping and persistence classes (`registry/mappers/`)
- Celery tasks for long-running work (`registry/tasks/`)

Keep ViewSets and serializers thin. Put cross-app generic code in `extras/`
(`viewsets.py`, `permissions.py`, `schema.py`, `fields.py`, `managers.py`, `decorators.py`) instead
of duplicating it.

Use class-based views for HTTP endpoints. Extend an existing ViewSet or DRF generic view for
JSON:API resources, or Django's `View` for plain HTTP responses such as media and OGC endpoints.
Keep app-specific views in the owning app's view module. Put reusable views, viewsets and view
mixins in `extras/`, extending its existing abstractions before adding new ones. `MrMap/` holds
project configuration and URL routing; do not put view implementations there. URLconfs wire
views with `.as_view()` instead of defining request handlers.
The media views in `system/views.py` enforce the slow request dump policy of `system.logging`,
so they belong to `system/` rather than the generic `extras/` layer.
Declare the accepted verbs with `http_method_names` and implement the corresponding methods
(`get`, `post`, etc.), using the base class's dispatch. Django's `View` delegates HEAD to `get`
by default. Preserve each endpoint's existing method policy, including OPTIONS and its `Allow`
header, when refactoring; media views accept only `get` and `head` in development and production.


## Code navigation

`registry/` is the monolith holding the service registry; see `registry/AGENTS.md` for its
internals.

| Path | Contents |
| --- | --- |
| `registry/models/` | Models and lifecycle behavior |
| `registry/managers/`, `registry/querys/` | Managers and querysets (`querys/` spelling is intentional) |
| `registry/filters/`, `registry/serializers/`, `registry/views/` | API filtering, serialization, viewsets |
| `registry/mappers/` | Capabilities parsing, mapping and persistence per protocol version |
| `registry/tasks/` | Celery tasks: service build, harvesting, updates, monitoring |
| `registry/ows_lib/`, `registry/views_ows/`, `registry/proxy/` | OWS domain code, OWS endpoints, security proxy |
| `registry/helper/`, `registry/expressions/`, `registry/enums/` | Shared helpers, SQL/ORM expressions, enums |
| `notify/` | Background processes and WebSocket notifications (Channels consumers, routing, signals) |
| `accounts/` | Users, groups and guardian object permissions |
| `system/` | System status, status logging, periodic task scheduler |
| `extras/` | Shared DRF base classes, permissions, schema helpers, fields, managers, decorators |
| `csw/`, `mapbender_compatibility/` | OGC CSW endpoint, legacy MapBender endpoints |
| `MrMap/` | Project root: `settings.py`, `urls.py`, `celery.py`, `asgi.py` |
| `tests/django/` | Django unit tests, mirroring the app layout |
| `tests/behave/features/` | Acceptance scenarios (Gherkin) for API and workflow behavior |

Inspect the corresponding model, queryset, filter, serializer, viewset, and
relevant tests before changing API behavior. Follow existing abstractions and
naming, including `querys/`.

## API behavior

- Preserve JSON:API 1.1 resource types, relationships, filter names, pagination, errors, and response structure.
- Before adding a serializer field, search the aggregate's serializer module for a value that is already
  answered, and for a model property, queryset annotation or mixin that carries it
  (`registry/models/`, `registry/querys/`, `registry/expressions/`, `extras/fields.py`,
  `extras/schema.py`). Re-declared fields drift in label, help text and cost.
- Where a list serializer exists, the detail serializer inherits from it
  (`WebMapServiceListSerializer` → `WebMapServiceSerializer`): declare a field once on the base so both
  answer it, instead of declaring the field and its `get_*` method twice. Shared alert fields do the
  same through `ServiceAlertSerializerMixin`.
- A frontend screen that reuses an existing card may need a field the list endpoint did not answer yet.
  Add it to the list serializer and let JSON:API sparse fieldsets keep the cost off the screens that do
  not ask for it, rather than letting the frontend render a reduced copy of the card.
- Keep schema declarations compatible with `drf-spectacular`.
- Preserve permission checks and queryset visibility rules.
- Check frontend usage before changing API-facing behavior.
- Do not change API contracts unless explicitly requested.

## Queries, database and model lifecycle

- Put reusable database selection logic in existing querysets/managers (`registry/querys/`,
  `registry/managers/`, shared mixins in `extras/managers.py`).
- Give a Celery task (or any background consumer) with more than trivial database access a
  task-specific read plan on the owning model's QuerySet/Manager, named after its consumer; the
  naming, ownership and API contract and the reviewer checklist are in
  `docs/source/development/queryset-manager-conventions.rst`.
- Prefer ORM filtering and database-side annotations over Python-side processing when practical.
- Avoid unnecessary queries and N+1 patterns; reuse existing `select_related`/`prefetch_related` helpers.
- Keep querysets lazy unless evaluation is required.
- Models using django-simple-history must preserve history, also during bulk operations and
  deletion; inspect existing history managers and signals before changing these paths. Bulk writes
  keep history through
  `simple_history.utils.bulk_create_with_history` and `bulk_update_with_history`, used in
  `registry/mappers/persistence/handler.py` and `registry/models/update.py`.
- For service update changes, verify candidate and published-service behavior, including child objects and history. See `tests/django/registry/tests_update_candidates.py`.
- Create migrations only when the requested change requires a database schema change, and run the
  migration check described under "Pre-submit checks" before handing the change back.

## Verification and commands

Run Docker commands from the repository root. Test services are defined in
`docker-compose.dev.yml`; combine it with `docker-compose.yml`, as the existing
IDE tasks do. Commands require the project's configured environment files and Docker.

Follow the Docker ownership rules in `../AGENTS.md`: each job creates its own Compose stack, so a
run never shares PostgreSQL with another job and no host-wide lock is involved. Start the
dependencies this area needs once (`docker compose up -d postgis redis mapserver`) and add
`--no-deps` to the `run --rm` examples below. The isolation is for state; built images are
shared work. Preferred: run on the prebuilt dependency image instead of building anything; the
`-f docker-compose.yml -f docker-compose.dev.yml` prefix of the examples below is then set once via
`COMPOSE_FILE` and can be dropped from every command:

```bash
# from the repository root of the job's checkout, after choosing COMPOSE_PROJECT_NAME per ../AGENTS.md
export MRMAP_BACKEND_DEV_FP=$(python3 scripts/dev_image_id.py --resolve --image backend --build)
export COMPOSE_FILE="docker-compose.yml:docker-compose.dev.yml:docker-compose.prebuilt.yml"
docker compose up -d postgis redis mapserver
# targeted Django tests, cold and repeated (--keepdb reuses the created test database)
docker compose run --rm --no-deps -e MRMAP_USER=mrmap -e MRMAP_PASSWORD=mrmap \
  django-tests python manage.py test tests.django.registry.tests_update_candidates --noinput
docker compose run --rm --no-deps -e MRMAP_USER=mrmap -e MRMAP_PASSWORD=mrmap \
  django-tests python manage.py test tests.django.registry.tests_update_candidates --noinput --keepdb
# targeted Behave scenarios
docker compose run --rm --no-deps -e MRMAP_USER=mrmap -e MRMAP_PASSWORD=mrmap \
  behave /bin/sh -c "python manage.py behave --simple --noinput --no-skipped 'tests/behave/features/json:api/registry/service/wms'"
```

`docker-compose.prebuilt.yml` pins all six services sharing `docker/backend/alpine.Dockerfile` to
the immutable fingerprint tag and carries the standard parallel-run resets, so no job-local override
file is needed for this area's checks. Never add `--build` to a `run` with that file in
`COMPOSE_FILE` — with the `build:` sections reset it is a silent no-op. Without the file, the
local-build flow below works unchanged: build once per checkout and leave `--build` off, so further
stacks reuse the tag. See `docs/source/development/prebuilt-images.rst` for resolver semantics
(publish, pull, sanctioned fallback build) and measured timings.

Every Django and Behave command below also needs the admin credentials that the database was
migrated with: `accounts/apps.py` creates the superuser from `MRMAP_USER` and `MRMAP_PASSWORD`, and
`docker-compose.dev.yml` fills those from `DJANGO_ADMIN_USER` in `.env`. Behave steps and several
unit tests look the user up by name, so a run against a database that was created with other values
fails with `User matching query does not exist`. Pass the pair CI uses explicitly, before the
service name:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm --no-deps \
  -e MRMAP_USER=mrmap -e MRMAP_PASSWORD=mrmap django-tests \
  python manage.py test tests.django.registry.tests_update_candidates --noinput
```

Full Django suite (uses the service's coverage command). This is the heavier
job class measured by #1055. Before starting one, the operator/external execution
environment must admit its larger memory budget and limit concurrent workloads;
keep one database/test suite per isolated Compose project:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm django-tests
```

Targeted Django tests (overrides the default coverage command). A label can be a dotted module path
or a path on disk:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm django-tests python manage.py test tests.django.registry.tests_update_candidates --noinput
```

Use the path form for directories that cannot be imported as modules, for example the hyphenated
`tests/django/registry/mrmap-proxy`:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm django-tests python manage.py test tests/django/registry/mrmap-proxy --noinput
```

Repeat run of the same tests, reusing the already created test database:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm django-tests python manage.py test tests.django.registry.tests_update_candidates --noinput --keepdb
```

Drop `--keepdb` after changing models or migrations, or whenever a failure mentions the database
schema; a kept database is not brought up to date with model edits made after it was created.

What this loop costs, measured on this checkout:

- Targeted Django tests: ~18 s cold, ~92 s when a stale test database has to be dropped first,
  ~20 s with `--keepdb`. `--parallel` is worth nothing here and is not used: a documented example
  module (5 tests) measured 1.44 s with and without `--parallel=4`, same 94 s wall clock including
  a cold stack — the switch pays for the whole suite, where one process is the bottleneck.
- The full `tests/django` suite (1312 tests) takes **225 s** with `--parallel=4` where the same
  run in one process takes 655 s. Both numbers are from the same disposable stack, run
  back-to-back; the two-worker arm measured 356 s and 355 s on a repeat. Add ~110 s of wall clock
  for stack and database setup.
- `--parallel=4` is what `docker-compose.dev.yml` passes, and the number is deliberate rather than
  the runner's default (`cpu_count`): Django brings up **one PostGIS test database per worker**, so
  the default would clone the schema twenty times on a big host. Four workers did not cost memory
  either — peak usage inside the container's memory cgroup was 12.1 GiB against 12.5 GiB for the
  serial run, so the suite time is not paid for in RAM.
- Coverage of a parallel run needs two things that nothing enforces on its own: `concurrency =
  multiprocessing` in `[coverage:run]` (`backend/setup.cfg`), without which coverage does not trace
  a forked worker at all, and `COVERAGE_FILE` in the environment of the job, because a forked
  worker inherits the environment but not the `--data-file` argument. Missing either one does not
  fail the job — it silently uploads a report that lacks every line only a worker executed.
  `scripts/test_coverage_parallel_data.py` pins all of it, including that Behave's single-process
  job keeps producing the `.coverage.acceptance` file its upload step names.
- `--parallel` belongs to `manage.py test`. On `coverage xml` it fails with
  `no such option: --parallel`, and a series whose arms only read the test summary will happily
  report four serial runs under four parallel-sounding labels.
- Run only **one** `django-tests` container per stack. Every run creates the same `test_mrmap`
  database in its own PostgreSQL, so two runs in one stack drop each other's tables and fail with
  unrelated errors such as `relation "django_migrations" does not exist` or
  `source database "mrmap" is being accessed by other users`. Those failures are not real. Runs in
  separate stacks (see `../AGENTS.md`) do not interfere and may overlap.

Django code needs Docker on hosts without GDAL/GEOS, because `MrMap/settings.py` calls `gdal_info()`
at import time. Postgres and Redis are published on the host at `127.0.0.1:5555` and
`127.0.0.1:5556` (`docker-compose.yml`), which matches `MRMAP_DB_PORT` and `DJANGO_REDIS_PORT` in
`docker/backend/.mrmap.env` and the env recipe in `.vscode/launch.json`.

API/workflow integration suite:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm behave
```

Targeted Behave scenarios. Quote the feature path: most features live below
`tests/behave/features/json:api/` and the colon breaks unquoted arguments. Only the `@skip` tag is
used, which the service command excludes with `--tags=-skip`.

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm behave /bin/sh -c "python manage.py behave --simple --noinput --no-skipped 'tests/behave/features/json:api/registry/service/wms'"
```

### Pre-submit checks

CI runs `backend/.bash_scripts/pre_commit_check.sh` in the `pre-commit-check` service. It gates on
flake8, model/migration drift and the translation checks below, so run it before reporting a task as
done:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm pre-commit-check /bin/sh -c "/opt/mrmap/.bash_scripts/pre_commit_check.sh"
```

flake8 is the only linter configured (`.requirements/dev.txt` also lists autopep8, but no formatter
is wired up). `setup.cfg` mirrors the flags and exclusion CI passes in
`.bash_scripts/pre_commit_check.sh`, so a bare `flake8` reports what CI reports:

```bash
../.venv/bin/flake8 registry/models/service.py    # from backend/, ~1 s, same findings as CI
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm pre-commit-check flake8 --ignore E501,W503,W504 registry/models/service.py   # ~90 s
```

Use the host virtualenv for the loop and the container only when you also want the migration and
translation checks.

### Test and command rules

- Backend implementation changes: run relevant Django tests first.
- API/workflow changes: also run relevant Behave scenarios. Inspect existing feature files and the service command before choosing a targeted command.
- Follow existing Django `TestCase`, fixtures, and `APIRequestFactory` patterns where applicable.
- Test modules are named `test_*.py` under `tests/django/notify` and `tests/django/system` and
  `tests_*.py` under `tests/django/registry`; follow the convention of the folder you edit.
- Run Django management commands in the `backend` application service using the development Compose configuration. Its image entrypoint waits for the database and applies migrations when the hostname contains `backend`, so a one-off `run --rm backend python manage.py ...` migrates before running the command.
- Before creating migrations, verify that the requested change requires them.
- Report commands run, results, and any checks that could not run.

### Quality checks

Application flake8 and the Django suite are green. Do not treat historical violation or test counts
as an allowance for new failures. Scope lint and tests while iterating, then run the checks required
by the change. The full CI pre-submit check additionally validates migrations and translations.
Coverage data from Django and Behave is stored separately and combined from the same checkout;
see `../docs/source/development/code-quality.rst` for reports and the combined coverage gate.

## Translations

Backend strings are translated through Django's gettext toolchain in `locale/de/`. Adding or
changing a translatable string triggers a workflow enforced by the `pre-commit-check` CI job:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm backend python manage.py makemessages --locale=de
docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm backend python manage.py compilemessages --locale=de
```

- Fill every new `msgstr` in `locale/de/LC_MESSAGES/django.po`; empty translations fail CI.
- Both `django.po` and `django.mo` are committed and must stay in sync with the code.
- Frontend translations are separate and live in `frontend/src/i18n/`.


## Feature specifications

Application behavior is specified using Cucumber/Behave.

Feature files are located under:

    tests/behave/features/

Treat existing feature scenarios as authoritative descriptions of
expected application behavior.

When implementing new user-visible behavior:

1. Look for an existing feature covering the behavior.
2. Update or add scenarios when requirements change.
3. Implement the change.
4. Run the affected scenarios.

`tests/behave/AGENTS.md` describes that loop in detail: the run tiers and their commands, the step
vocabulary and where a new step belongs, how a scenario declares its fixtures with `@fixtures:` tags,
which assertions are enforced by the harness instead of the scenario, and which `/csw` scenarios are
still skipped and why. The suite is green on `main`, so Behave is a green/red gate.
