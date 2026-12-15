.. _development-code-quality:

Code quality
============

Quality checks run locally through VS Code tasks and in GitHub Actions. Local checks do not
require a SonarCloud account. The authoritative configurations are
``frontend/eslint.config.mjs``, ``frontend/tsconfig.json``, ``frontend/vite.config.mjs``,
``backend/setup.cfg`` and ``.github/workflows/quality-assurance.yml``.

Editor feedback
---------------

Install the workspace extension recommendations and select the project Python environment.
See :ref:`development-vscode-cfg` for save actions and Docker-only editor setup.
Flake8 checks Python; autopep8 formats it. ESLint checks frontend code and owns import sorting.
TypeScript checks remain strict. Formatting cannot fix every lint or type error.

Local Git hooks
---------------

Enable the tracked hooks once from the repository root (Python 3 and Git are required):

.. code-block:: bash

   python3 scripts/git_checks.py install

The installer puts executable wrappers in Git's hooks directory, which is shared by linked
worktrees. It refuses to overwrite custom hooks or redirect an existing ``core.hooksPath``;
integrate the tracked wrappers manually if you already have either setup. Re-running the
installer updates only MrMap's wrappers. Remove them with ``python3 scripts/git_checks.py uninstall``.
The checks themselves live in ``scripts/git_checks.py`` and follow the checked-out branch;
no hook framework or tracked executable-bit changes are needed. On older branches without
that runner, the wrappers print a skip message so other worktrees can still commit and push.

``pre-commit`` lints changed, staged backend Python and frontend JavaScript/TypeScript files.
It uses the existing Flake8 and ESLint configurations; changing a lint configuration or its
dependency manifest runs the corresponding full lint. Backend tests retain the existing CI
Flake8 exclusion. An available ``.venv/bin/flake8`` or ``flake8`` on ``PATH`` avoids Docker for
Python lint; frontend lint and the Python fallback use the existing dependency images.

``pre-push`` runs the existing backend pre-submit check (lint, migration drift and translations)
when backend files changed, and frontend lint, strict type checking and translation tests when frontend files
changed. Deletions and renames count as changes. Documentation-only changes skip application
checks and do not start Docker. The optional agent Sonar setup below adds static analysis before
pushing. Full tests and coverage remain in CI; run relevant tests locally as described below.
Hooks can be bypassed, so they do not replace required CI checks.

Checks run on a temporary export of the index or the actual pushed tree, including when a ref
other than the checked-out branch is pushed. Partially staged edits and working files are left
untouched. Existing remote refs are compared with the remote object Git supplies. A new ref uses
the merge base with the fetched remote default branch (or ``<remote>/develop``); without that
baseline, its entire tree is checked. Fetch the remote if a comparison object is missing.
Deleted remote refs need no checks. Each updated ref is checked separately.

Docker checks require the usual ``.env`` and ``docker/backend/.mrmap.env`` in this checkout.
Prepare the immutable dependency images before the first code check, and again after dependency
changes, using the resolver described in :doc:`prebuilt-images`:

.. code-block:: bash

   python3 scripts/dev_image_id.py --resolve --image backend --build
   python3 scripts/dev_image_id.py --resolve --image frontend --build

Hooks reuse or pull matching images; they never build an image or install host Node/GDAL.
Every invocation requires external admission before starting Docker, creates a separate
Compose project with no published dependency ports, and removes its containers, networks and
volumes afterwards, including on failure or interruption. Cached images remain available.
The frontend image seeds its disposable dependency volume, so no ``npm ci`` is needed for each
check. Hooks do not use or restart the developer's services. Missing prerequisites and failed
checks stop the Git operation with an error.

To invoke the commit checks directly, run ``python3 scripts/git_checks.py commit``. Push checks
read Git's ref-update records from standard input and normally run through ``git push``.
The offline hook regression suite is ``python3 scripts/test_git_checks.py`` and is included in
``scripts/check_repo_tooling.sh``.

Agent Sonar setup
~~~~~~~~~~~~~~~~~

Provision the official `SonarScanner CLI
<https://docs.sonarsource.com/sonarqube-cloud/analyzing-source-code/scanners/sonarscanner-cli>`_
on the agent's ``PATH`` through the external agent bootstrap. The launcher or secret manager
must inject ``SONAR_TOKEN`` into the agent process environment. The token needs Execute Analysis
permission on the existing SonarQube Cloud project. Do not put it in Git, a tracked environment
file, a command argument or the agent's chat. GitHub Actions secrets cannot be read back for local use.

With the token already injected, enable the agent hooks once per checkout:

.. code-block:: bash

   # The launcher has already injected SONAR_TOKEN into this process environment.
   sonar-scanner --version
   python3 scripts/git_checks.py install --sonar

Setup checks for the token, scanner and full Git history before installing. It stores only
``mrmap.sonarPrePush=true`` in the local Git configuration, shared by linked worktrees. Every
subsequent branch push with application changes requires a token and scanner; missing credentials,
scanner failures, timeouts and a failing static quality gate stop the push. Documentation-only
updates and remote ref deletions need no scan. Uninstalling the managed hooks clears the requirement.
The presence of ``SONAR_TOKEN`` also enables scanning without the persisted requirement.

The defaults are organization ``mrmap-community``, project ``mrmap-community_mrmap`` and target
branch ``develop``. Set ``SONAR_ORGANIZATION``, ``SONAR_PROJECT_KEY`` or ``SONAR_TARGET_BRANCH`` in
the launcher if those differ. These identifiers are public; the token stays in the environment
and is never saved by the hooks. Setup does not create a token or change project permissions.

After the ordinary pre-push checks succeed, SonarScanner analyzes a temporary local clone of the
actual pushed commit with its Git history. The existing ``sonar-project.properties`` supplies
the analysis scope. Results are sent to a separate ``pre-push/<destination-branch>`` branch in
SonarQube Cloud, targeted at ``SONAR_TARGET_BRANCH``; the scanner waits up to 300 seconds for its
quality gate. This requires branch analysis support and an existing target-branch analysis.
The temporary clone is removed after success, failure or interruption.

This is a static preflight, not the full CI gate: source files are excluded from coverage only
for this separate preview analysis, because the quick checks do not generate full-suite reports.
Static rules and duplication remain checked. The real branch and PR results, their coverage
thresholds and the CI workflow are untouched. A code push therefore also needs the full CI
analysis before merging. API-created commits do not invoke Git hooks; an agent publishing through
an API must run the pre-push runner explicitly with Git's ref-update input before publishing.

Frontend checks
---------------

Run these commands from the repository root, after configuring the development environment
files described in :ref:`development`:

.. code-block:: bash

   # Initialize or refresh the dedicated dependency volume after lockfile changes.
   docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm frontend-tests npm ci --no-audit --no-fund
   docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm frontend-tests npm run lint
   docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm frontend-tests npm run type-check
   docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm frontend-tests npm run test-coverage

``lint`` is read-only. Use ``lint:fix`` to apply ESLint fixes deliberately, preferably with a
specific file path through ``npx eslint --fix <path>`` during scoped work. ``format`` rewrites
files with Prettier and is separate from the required checks.

Frontend translation tests run with ``npm run test -- --run src/i18n`` in ``frontend-tests``.
They check matching English/German keys, non-empty strings and consistent ``%{placeholder}``
names for all MrMap application messages. React-Admin's built-in ``ra`` catalog is separate;
it includes framework defaults and intentionally blank options. The same tests run in the
pre-push hook for frontend changes and in the existing CI frontend suite.

Vitest includes untested application files in coverage, excludes specs, fixtures and type
declarations, and writes ``frontend/coverage/index.html``, ``lcov.info`` and
``coverage-summary.json``. CI publishes the directory as the ``frontend-coverage`` artifact
and writes the totals into the workflow summary, including when a test fails.

The initial coverage floors are 52% lines, 51% statements, 49% branches and 48% functions.
These are rollout floors below the measured baseline, not target levels for well-tested code.
Raise them as coverage improves; do not lower them to make a failing check pass. Coverage
measures execution rather than assertion quality, so meaningful tests remain required.

Backend coverage
----------------

Run backend suites sequentially: they share the same test database. Both services use the
coverage configuration in ``backend/setup.cfg`` and exclude tests, generated migrations and
``manage.py`` from measurement:

.. code-block:: bash

   docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm django-tests
   docker compose -f docker-compose.yml -f docker-compose.dev.yml run --rm behave

The suites write ``backend/.coverage.unit`` and ``backend/.coverage.acceptance`` respectively,
plus separate XML reports. Both data files must be collected from the same checkout. Do not
average their coverage percentages or combine reports from different source revisions.

To combine and inspect the results without rerunning Django or requiring host GDAL:

.. code-block:: bash

   cd backend
   ../.venv/bin/python -m coverage combine --keep .coverage.unit .coverage.acceptance
   ../.venv/bin/python -m coverage xml
   ../.venv/bin/python -m coverage html
   ../.venv/bin/python -m coverage report --fail-under=75

Coverage.py is already pinned in the development requirements. This reporting command can also
run in the backend test image by overriding its command. HTML is written to
``backend/coverage/html/index.html`` and combined XML to ``backend/coverage/coverage.xml``.
CI combines only artifacts from its own workflow run, publishes ``backend-coverage`` and gates
on 75% of the combined statement and branch opportunities (Coverage.py's total). This is
not a separate 75% line or branch threshold.

SonarCloud analysis
-------------------

SonarQube Cloud (formerly SonarCloud) complements the existing checks with code quality and
security findings, duplication metrics, coverage and a quality gate. Its ``sonarcloud`` job
in ``.github/workflows/quality-assurance.yml`` waits for ``backend-coverage`` and
``frontend-tests``, then downloads their artifacts from the same workflow run. It does not
rerun either test suite. ``sonar-project.properties`` defines the analysis scope and report
locations. Tests are classified separately; generated migrations, fixtures, static assets,
templates, declarations and coverage output are excluded from application analysis.

For feedback before pushing, install the recommended SonarQube for IDE extension and configure
its connected mode to bind this workspace to the ``mrmap-community_mrmap`` SonarQube Cloud
project. Keep authentication tokens in the extension's credential storage. Connected mode
synchronizes the project's quality profile, but not every server-side analysis can run locally;
see the `supported rules documentation
<https://docs.sonarsource.com/sonarqube-for-vs-code/using/rules>`_. The Git hooks do not submit
SonarCloud analyses unless the agent Sonar setup above is enabled. The CI analysis remains the
full quality gate including coverage.

Coverage reports contain paths relative to ``backend/`` and ``frontend/``. The analysis job
adjusts only its downloaded copies so those paths resolve from the repository root: the lcov
``SF:`` records gain the ``frontend/`` prefix, and in the cobertura report every
``<class filename>`` attribute gains the ``backend/`` prefix while its ``<sources>`` element is
dropped. The python coverage sensor keeps a file name that resolves below exactly one base
directory and discards ambiguous ones, so announcing the same directory twice costs the whole
python coverage without failing the job - see issue #757. The adjusted entries are checked
against the checkout and the job fails when one of them does not exist. The
original artifacts and existing coverage thresholds remain unchanged.

To enable analysis, a repository administrator must:

1. Sign in at `SonarQube Cloud <https://sonarcloud.io/>`_ with GitHub and import
   ``mrmap-community/mrmap`` as a public project. Select the free **OSS plan** for the
   open-source organization and grant the SonarQube Cloud GitHub app repository access.
   See the `subscription plans documentation
   <https://docs.sonarsource.com/sonarqube-cloud/administering-sonarcloud/managing-subscription/subscription-plans>`_.
2. Set the project's main branch to ``master`` and select **GitHub Actions / CI-based
   analysis**. Disable automatic analysis, which cannot import these coverage reports and
   cannot run alongside CI-based analysis.
3. In GitHub **Settings > Secrets and variables > Actions**, create repository variables
   ``SONAR_ORGANIZATION`` and ``SONAR_PROJECT_KEY`` using the exact keys shown by SonarCloud.
   Create an analysis token with permission to analyze the project and store it as the
   repository secret ``SONAR_TOKEN``. Never commit the token. The workflow uses the EU
   SonarCloud service at ``https://sonarcloud.io``.
   The README badge uses the historical project key ``mrmap-community_mrmap``; update
   its image and dashboard URLs if the imported project's key differs.
4. After merging the workflow, run **Quality Assurance** on ``master`` using
   ``workflow_dispatch`` to establish the initial analysis. Configure the project's new-code definition and quality gate in
   SonarCloud so new changes can be assessed against that baseline.
5. Check that Python and TypeScript coverage appear in the dashboard and that an eligible
   pull request receives SonarCloud feedback before making its checks required.

Without both repository variables, the analysis job is skipped. Once enabled, a missing or
invalid token fails analysis. Pull requests from forks and runs by Dependabot skip this job
because they do not receive the analysis secret; their existing QA checks still
run. The workflow uses ``pull_request`` and does not run fork code with privileged credentials.
Renovate pull requests from branches in this repository can run analysis normally.

The scanner waits for the SonarCloud quality gate and fails the job if it fails. Use a gate
focused on new code to improve quality gradually; retain the existing CI coverage floors.
For eligibility and available features, see `SonarQube for OSS
<https://www.sonarsource.com/open-source-editions/>`_.

Findings that are false positives for a reason visible in the source are suppressed in place with
a ``NOSONAR`` comment that states that reason, for example the normative ``http`` namespace
identifiers of the ISO, OGC, INSPIRE and GDI-DE schemas and the ``::4326`` suffix of the
``urn:ogc:def:crs:EPSG::4326`` CRS identifier. The comment goes on the reported line, names the
identifier or context it refers to and keeps the justification with the code instead of only in the
SonarCloud issue history, where it is lost as soon as the file is analyzed again. Remove such a
comment when the annotated code changes. Suppressions that hide a genuine finding are a quality
gate failure, not a fix: resolve those in the report or change the code.

Vulnerability monitoring
------------------------

The ``Vulnerability monitoring`` workflow runs on ``develop`` and for manual dispatch.
It scans the latest stable published backend and frontend digests, the external images in
the stable release Compose configuration (including optional profiles), and both npm lockfiles
under ``frontend/``. Stable image scans use ``linux/amd64`` archives and do not execute the
image or mount the Docker socket. Dependency findings use the separate
``trivy-develop-dependencies`` category.

The workflow uploads SARIF to GitHub Code Scanning only after the complete Trivy command
succeeded. Missing npm lockfiles, unknown targets and conversion failures stop the run and
must not be treated as a clean result. A report with at least one analyzed target is uploaded
even when that target has zero vulnerabilities, so GitHub can close findings that disappeared
for the same logical target. Empty or missing Results inventories and failed scans do not
produce an empty or misleading SARIF upload.

Maintainers should triage open findings at the repository's Code Scanning alerts page. The
matching workflow run and ``trivy-<category>`` artifact provide the target, installed/fixed
versions and full JSON/SARIF/table evidence. Triage data is not a reason to add blanket CVE
ignores or duplicate per-CVE issues; remediate the package/image and rerun the workflow.

Dependency Graph, Dependabot alerts and automated security fixes are repository settings which
a maintainer owns. Renovate remains the update bot; monitoring does not change that strategy.
The pinned Trivy FS result currently detects both npm lockfiles. Python coverage is separate:
``backend/requirements.txt`` includes ``.requirements/base.txt``, ``dev.txt`` and ``docs.txt``;
these requirements are not demonstrated coverage targets of the current Trivy FS report.
Python dependency-file coverage is unsupported until an exported lock or compatible scanner
is verified. This does not mean binary scanning or a release gate
has been implemented.

Alert lifecycle verification
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The maintainer's 2026-12-10 verification used the actual GitHub REST API alert and
instance exports on ``refs/heads/develop`` and the retained reports from
`monitoring run 48522677645 <https://github.com/mrmap-community/mrmap/actions/runs/48522677645>`_.
The run scanned both published MrMap images, the nine external stable Compose
services (PostGIS, Redis, HAProxy, VictoriaLogs, VictoriaMetrics, VictoriaTraces,
Grafana, pgAdmin and Flower), and both npm lockfiles. Other architectures,
unpublished candidate images and development-only images are outside this run's scope.

GitHub may group findings with the same rule, package and location across
categories. The most recent instance alone is therefore not a per-container
inventory. The following actual alert instances demonstrate independent states
under the same alert:

* `Alert 146 (BusyBox) <https://github.com/mrmap-community/mrmap/security/code-scanning/146>`_:
  ``trivy-stable-backend`` and ``trivy-stable-frontend`` were fixed; the PostGIS,
  Redis, Grafana and pgAdmin categories remained open.
* `Alert 136 (SQLite) <https://github.com/mrmap-community/mrmap/security/code-scanning/136>`_:
  the backend category was fixed while PostGIS, pgAdmin and Flower remained open.
* `Alert 211 (OpenFGA) <https://github.com/mrmap-community/mrmap/security/code-scanning/211>`_
  and `alert 375 (Go x/net) <https://github.com/mrmap-community/mrmap/security/code-scanning/375>`_
  showed fixed Grafana instances.

The fixed instances report revision ``fae6278``, while the sampled open instances
report ``4c462f9``. All sampled instances use the same workflow analysis key
and develop ref. The evidence supports automatic per-category closure, not an
exhaustive audit of every finding or a verification of individual SARIF
fingerprint values.

For a complete per-container assessment, inspect the raw JSON/SARIF artifacts
and the alert's instances rather than counting only top-level alert records.
For example, the following read-only command lists an alert's instances:

.. code-block:: console

   gh api --paginate 'repos/mrmap-community/mrmap/code-scanning/alerts/146/instances?per_page=100'

The `failed dependency scan 148412095210 <https://github.com/mrmap-community/mrmap/actions/runs/48334584919/job/148412095210>`_
shows that SARIF generation and publication were both skipped after the scan
step failed. The offline regression suite (``python3 scripts/test_vulnerability_monitoring.py``)
checks the inventory and lockfile guards, including complete zero-finding
reports and missing or empty inventories. It runs in the existing Script tests
workflow and requires ``jq``. These checks do not prove every possible scanner
failure mode. Synthetic findings must not be published under stable monitoring
categories; failed, empty or target-missing scans must not mark alerts resolved.

Third-party Compose image triage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Third-party images are triaged per service and per finding, not per CVE record:
an image is either fixed by a compatible upstream release, not affected by what
was reported, still exposed because no upstream release fixes it, or of unknown
status because the evidence does not decide it. The table is that decision for
the nine external services of `monitoring run 48522677645
<https://github.com/mrmap-community/mrmap/actions/runs/48522677645>`_, which
scanned the production Compose configuration of the latest published stable
release; the categories are ``stable-compose-<service key>`` and a service's
findings are the ``trivy-stable-compose-<service key>`` artifact of that run.
Counts are reported findings, which GitHub may group, so a count is never a
number of unique CVEs; an image with no HIGH or CRITICAL finding is not a clean
image.

The assessed reference is the tag the run resolved together with the manifest
digest it resolved to, re-read from the registry on 2026-12-14. Tags are
mutable: ``mher/flower:2.2`` was rebuilt the same day after the run, so the
authoritative record of what was scanned stays the artifact's ``digests.json``.

.. list-table:: Triage of the nine external stable Compose services
   :header-rows: 1
   :widths: 13 22 14 10 41

   * - Service
     - Assessed reference
     - Reported by the triaged run
     - Disposition
     - Evidence and next action
   * - ``postgis``
     - ``postgis/postgis:18-3.6-alpine``, Alpine 3.24.3 with gosu 1.19
       (assessed digest ``sha256:c53a483fc2742a75cd2c01f9193b13377738c755ec932233fe8fc6436808981b``,
       resolved 2026-12-14)
     - artifact ``trivy-stable-compose-postgis`` (16392569470): 1 CRITICAL
       and 65 HIGH findings
     - ``unfixed``
     - ``develop`` already carries the newest compatible upstream release,
       ``postgis/postgis:19-3.7-alpine`` (current digest
       ``sha256:28de087c364208a30115fb97b82e9c21294498dee8c0d2ca804340974e2f1862``,
       Alpine 3.24.4, the newest release of the 3.24 branch on the Alpine
       release host). The parent ``docker-library/postgres`` Dockerfile adds the
       image's one non-distribution binary, ``gosu``, at ``GOSU_VERSION``
       (1.19 at the assessed build, 1.20 now); the released ``gosu-amd64``
       binaries of 1.19 and 1.20 both report the Go 1.24.6 toolchain, and the
       vendor builds with ``golang:1.24.6-trixie``, so no published gosu build
       carries a Go fix after 1.24.6. Nothing left to bump: the open question is
       a maintainer decision to accept the risk, wait for a gosu rebuild, or
       carry a patched build.
   * - ``redis``
     - ``library/redis:8.12.2-alpine``, Alpine 3.23.8 (assessed digest
       ``sha256:7c001f908c1fde42792d656f3f2cc79c5499f66f33589a8852e736096c218963``,
       resolved 2026-12-14)
     - artifact ``trivy-stable-compose-redis`` (16393406584): 3 HIGH findings
     - ``unfixed``
     - ``8.12.2`` is the newest ``8.x`` release of the official image — ``8.12.3``
       is not published and the next tag is ``8.13.0`` — and Alpine 3.23.8 is the
       newest release of the 3.23 branch, so no upstream build of this line
       remediates the reported findings; a rebase to ``8.13``/``8.14``/``9.0`` is
       a version jump of its own. Reachability is bounded: the production file
       maps no host port for the broker and the server answers no unauthenticated
       client (``--requirepass`` is required from ``REDIS_PASSWORD``). Decide the
       major-line jump; re-scan on the next scheduled run.
   * - ``docker-api``
     - ``haproxy:3.5-alpine`` (assessed digest
       ``sha256:41a4f3b35868f48abfb9627e7a4d488da2b81874a3c9d2e53b0d3493a09e31a1``,
       resolved 2026-12-14)
     - artifact ``trivy-stable-compose-docker-api`` (16392089602): no HIGH or
       CRITICAL finding
     - ``not-affected``
     - Nothing of HIGH or CRITICAL severity was reported for the assessed
       reference, so nothing here is pending; the pin stays. Renovate owns the
       3.5 branch and its base image, and the service mounts the Docker socket
       read-only for the status endpoint, which is the property to re-check on
       any HAProxy change.
   * - ``victoria-logs``
     - ``victoriametrics/victoria-logs:v1.56.0`` (assessed digest
       ``sha256:66f069eca6c23ac2480e4344df62e70875834d90659d54897ab8ab46380ab673``,
       resolved 2026-12-14)
     - artifact ``trivy-stable-compose-victoria-logs`` (16391744869): no HIGH or
       CRITICAL finding
     - ``not-affected``
     - No finding of the triaged severity was reported for the assessed
       reference. Unchanged; Renovate owns the upstream release line.
   * - ``victoria-metrics``
     - ``victoriametrics/victoria-metrics:v1.158.0`` (assessed digest
       ``sha256:ba4d76cc1259e3cd11333778b303a9ba3e0929c7d6331888596abb056b31e4af``,
       resolved 2026-12-14)
     - artifact ``trivy-stable-compose-victoria-metrics`` (16391852630): no HIGH
       or CRITICAL finding
     - ``not-affected``
     - No finding of the triaged severity was reported for the assessed
       reference. Unchanged; Renovate owns the upstream release line, and
       ``scripts/otlp_storage_smoke.py`` pins the same release for its smoke.
   * - ``victoria-traces``
     - ``victoriametrics/victoria-traces:v0.13.0`` (assessed digest
       ``sha256:3018df8f99429d7d3029167ab9f70848bf0a778c31c49dff16c86c7e34759fbd``,
       resolved 2026-12-14)
     - artifact ``trivy-stable-compose-victoria-traces`` (16393276907): no HIGH
       or CRITICAL finding
     - ``not-affected``
     - No finding of the triaged severity was reported for the assessed
       reference. Unchanged; Renovate owns the upstream release line.
   * - ``grafana``
     - ``grafana/grafana:13.4.0``, Alpine 3.24.4 (assessed digest
       ``sha256:0dcf4655bb13e8c2d85442b1415c9f271df573739c4674155eda0bc50390540c``,
       resolved 2026-12-14)
     - artifact ``trivy-stable-compose-grafana`` (16393701461): 9 HIGH findings
     - ``unknown``
     - ``develop`` no longer builds the assessed reference: it runs
       ``grafana/grafana:13.4.0-slim`` (current digest
       ``sha256:d9396b0512fbc30b7512e230982ca9be6462c4db0da3fa541da7f8b346ac82e2``),
       which this run did not scan, so the run says nothing about the image the
       project ships today. ``13.4.1-slim`` and ``13.5.0-slim`` are published
       upstream. Decide nothing on assumption: the next scheduled scan of the
       current pin is the evidence, Renovate brings the two available releases.
   * - ``pgadmin``
     - ``dpage/pgadmin4:9.19``, Alpine 3.24.3 with Python 3.15.2 (assessed
       digest ``sha256:3591b3d0291043d8177c87d09f60230db506976b4f3b0754184c16529d68db93``,
       resolved 2026-12-14)
     - artifact ``trivy-stable-compose-pgadmin`` (16392851827): 37 HIGH findings
     - ``unknown``
     - ``develop`` no longer builds the assessed reference: it runs
       ``dpage/pgadmin4:9.20`` (current digest
       ``sha256:e0fab578103eda5718737d8ab33a876e7354e26216434f23e88e016f293c1372``,
       Alpine 3.25.0 — the current release of that branch — with Python 3.15.2),
       which this run did not scan. ``9.20`` is the newest tag published
       upstream, and the vendor ships its bundled web and Python dependencies
       with its own releases, so a re-scan of the current pin is the evidence
       and no self-built variant is warranted.
   * - ``flower``
     - ``mher/flower:2.2``, Alpine 3.25.0 with Python 3.15.3 (assessed digest
       ``sha256:d07ecdb1b545da63a2ebd7c277cecc1de248c3cb776899dbe9a000359798c81e``,
       resolved 2026-12-14)
     - artifact ``trivy-stable-compose-flower`` (16392702054): 3 HIGH findings
     - ``unfixed``
     - ``2.2`` is the newest published tag — there is no ``2.3`` — and Alpine
       3.25.0 is the current release of that branch, so no upstream release of
       this line remediates the reported findings. The vendor rebases ``2.2`` in
       place: the manifest resolved on 2026-12-14 was built that day, after the
       run, so the findings may already be gone and the next scheduled scan is
       the evidence. Reachability is not bounded by this project: the edge proxy
       serves ``/flower/`` with no authentication of its own
       (``docker/nginx/mrmap.conf``), so whether an unauthenticated task UI is
       intended in a public deployment is a separate maintainer decision.

Four of the nine services were reported without a HIGH or CRITICAL finding, and
the three rows that remain ``unfixed`` have no upstream release to move to, so
no image change is part of this triage; the two ``unknown`` rows are the price
of a mutable tag changing between the release and ``develop``. The published
release itself is never re-pointed: ``v0.3.0`` keeps the images its operators
pulled, and remediation lands on ``develop`` for the next release.

Two rules keep the ledger trustworthy, and ``python3
scripts/test_third_party_image_triage.py`` enforces both offline: every image of
the production Compose file has exactly one row that names its repository as the
assessed reference and names the pin ``develop`` runs today, and every row
carries the assessed digest, the artifact it was read from, a disposition of the
enumeration, and — for ``unfixed`` and ``unknown`` — the upstream tracking and
the next action that decides it. A row is never proof that an image is free of
flaws, and a finding is never closed here by asserting that a reported version
is unreachable.

Repository settings
-------------------

The workflow checks fail on errors. To enforce them at merge time, maintainers must add the
quality jobs as required status checks in the branch ruleset after their first successful run.
Workflow files alone do not configure branch protection.

After onboarding, the ``sonarcloud`` check can also be required for branches whose pull
requests have access to the analysis token. Do not require a SonarCloud result for fork or
Dependabot pull requests that cannot run analysis. GitHub cannot enforce the SonarCloud gate
from this configuration alone; maintainers must configure the applicable branch rules.
