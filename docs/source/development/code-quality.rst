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
image or mount the Docker socket. Each image scan is followed by one advisory native-binary
pass, described below. Dependency findings use the separate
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

Closing a ledger issue is not a tool action: the triage workflow never closes anything, and a
one-shot glance at the alert list is not enough evidence either - a manual cleanup in
December 2026 closed 33 issues from a stale snapshot while their alerts were open the whole
time, and the next triage run legitimately recreated them. Cleanup therefore runs through
``scripts/vuln_ledger_cleanup.py``, which encodes the evidence rules: the open-alert list is
read twice and must agree; the newest successful monitoring run is cross-checked against its
uploaded artifacts and any disagreement aborts the run; an issue may close as fixed only when
its findings are absent from the artifacts of two consecutive successful runs, where the
issue's own scan category must have produced an artifact in both runs (a C key names no
category, so it is derived from the alerts still open on that image and any ambiguity defers),
or as moved only when exactly one other ledger issue demonstrably tracks each still-open
finding; everything undecidable is deferred to a human. The summary issue is never cleaned,
and nothing mutates without ``--apply``. Consolidated umbrella issues close when their PR
merges, but GitHub does not read closing keywords across issues, so the residual ledger
children are reconciled with the ``--umbrella`` evidence file: it names the merged PR, the
merge time and the verified children, only those children may close, their body rules must
agree with the file, and both evidence runs must postdate the merge - a scan from before the
merge cannot show the merge fixed anything. Repeat runs are a no-op because closed children
are no longer owned. The monitoring prefixes every scan result's location with its category,
which keeps each Code Scanning alert owned by exactly one scanned target (GitHub identifies
alerts by tool, rule and location rather than by category, so without the prefix identical
rules in different images shared one alert whose reported lane flipped with the scan order).
When a lane retires, the plan also uploads an empty SARIF under the retired category (a
tombstone): GitHub closes alerts per tool and upload category only when that category uploads
again, and a category that simply disappears would otherwise leave its alerts open forever.

Dependency Graph, Dependabot alerts and automated security fixes are repository settings which
a maintainer owns. Renovate remains the update bot; monitoring does not change that strategy.
The pinned Trivy FS result currently detects both npm lockfiles. Python coverage is separate:
``backend/requirements.txt`` includes ``.requirements/base.txt``, ``dev.txt`` and ``docs.txt``;
these requirements are not demonstrated coverage targets of the current Trivy FS report.
Python dependency-file coverage is unsupported until an exported lock or compatible scanner
is verified. This does not mean binary scanning or a release gate
has been implemented.

Derivative images of third-party bases
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A Compose service that declares both ``build:`` and ``image:`` is a derivative
of a third-party base. The daily monitoring builds it from its Dockerfile and
scans the result as one target (``develop-wrapper-<service>``), which covers
the base layers and the patched layers together and therefore replaces the
upstream pull scan instead of duplicating it. The stable lane keeps scanning
the published release's upstream pins, because that is what operators run.

``docker/postgis/Dockerfile`` is the first derivative: it replaces the
vendored ``gosu`` binary of ``postgis/postgis:19-3.7-alpine``. Upstream builds
gosu as a copied-in Go binary on a toolchain whose embedded standard library
carries the open crypto/tls findings (CVE-2025-68121, CVSS 10.0) that the
monitoring reported against ``develop-compose-postgis``. gosu only execve's a
command after dropping privileges and never speaks TLS, the upstream
maintainer does not consider the class reachable, and the newest gosu release
is still built on the affected toolchain - so no vendor update resolves it.
Building the same gosu release on a fixed toolchain takes that binary from 66
findings to one LOW (verified with the workflow's pinned Trivy); the
``vuln-expires`` marker in the Dockerfile retires the replacement once
upstream ships a fixed build.

The second patch in the same Dockerfile covers the other class the monitoring
distinguishes: apk packages whose fixed build already sits in the alpine
repository while the upstream image still ships the vulnerable one. The
krb5-libs patch of issue #2037 (17 HIGH findings on ``1.22.2-r1``) is that
case - ``RUN apk upgrade --no-cache krb5-libs`` takes the repository build
under a ``vuln-expires`` marker, dropped once upstream ships an image with
the fixed package. The consolidated patch of issue #2353 (merging #2039,
#2041, #2042, #2043, #2255, #2256, #2257, #2258 and #2259 - 31 CVEs) applies
the same recipe to ``busybox``, ``busybox-binsh``, ``libcrypto3``,
``libexpat``, ``libssl3``, ``libxml2``, ``libxslt``, ``sqlite-libs`` and
``ssl_client`` in one apk transaction, because ``busybox-binsh`` and
``ssl_client`` pin ``busybox`` at its exact version and ``libcrypto3`` and
``libssl3`` are one openssl build. ``scripts/test_postgis_wrapper.py`` pins
the contract between the Compose service and these patches offline.

``docker/pgadmin/Dockerfile`` is the second derivative: it rebuilds the
``krb5-libs`` apk package of ``dpage/pgadmin4:9.20``, whose 1.22.2-r1 carries
the open HIGH CVE class (#2225, CVE-2026-40355 and 16 more) that the
monitoring reported against ``develop-compose-pgadmin``, together with the
Alpine userland the same lane reports against that base - ``shadow``,
``busybox``, ``busybox-binsh``, ``sqlite-libs`` and ``ssl_client`` (#2112,
#2230, #2231, #2232, #2233, consolidated in #2352). Alpine already ships the
fixes, but no pgAdmin release has rebuilt its image against the fixed packages,
so no upstream bump clears the classes and Renovate cannot close them by moving
the pin. One ``apk upgrade --no-cache`` of exactly those packages takes them
from open to gone at the root without forking pgAdmin (and the Dockerfile
re-drops to the base's uid 5050 after the root patch); ``busybox-binsh`` and
``ssl_client`` are named with ``busybox`` because they depend on it at its exact
version. Building the derivative moves the service out of the retired
``develop-compose-pgadmin`` pull lane into the new ``develop-wrapper-pgadmin``
build lane, and the ``vuln-expires`` marker in the Dockerfile retires the
wrapper - back to a plain upstream ``image:`` - once upstream ships a build
carrying every patched package fixed.

That Dockerfile carries the second patch too: issue #2351 consolidates the six
per-package ledger issues of the same class - ``busybox`` (#2223),
``busybox-binsh`` (#2224), ``libcrypto3`` (#2226), ``libssl3`` (#2227),
``sqlite-libs`` (#2228) and ``ssl_client`` (#2229), 17 CVEs between them - in
one image change rather than six wrappers. The recipe is the same
``apk upgrade --no-cache``, and all six packages are named in a single
transaction because ``busybox-binsh`` and ``ssl_client`` pin ``busybox`` at its
exact version and ``libssl3`` pins ``libcrypto3``: upgrading one of a pair
alone leaves the old version installed beside the new one, which is why
``docker/flower/Dockerfile`` upgrades the whole installed set. Every patch
retires under its own ``vuln-expires`` marker, and
``scripts/test_pgadmin_wrapper.py`` pins that each apk upgrade in the file
names its packages, runs as root and precedes the final privilege drop.

``docker/flower/Dockerfile`` is the third derivative: it upgrades the Alpine
package set ``mher/flower:2.2`` was built with. That tag's busybox is
1.38.0-r9, which carries CVE-2026-124747 (fixed upstream in 1.38.0-r12), and
Flower publishes no patched release to move to - 2.2 is its newest tag, built
automatically from the upstream branch - so waiting on the vendor means
waiting on an idle release cycle. The blanket ``apk upgrade`` refreshes the
whole installed set, but the scan of that first (w1) build still reported
``busybox-binsh`` (#2252), ``sqlite-libs`` (#2253) and ``ssl_client`` (#2254):
those two busybox children pin busybox at its exact version, so a blanket pass
that resolves the family inconsistently leaves them at the pinned revision,
and ``sqlite-libs`` needed its own forced bump. The patch therefore names the
family and ``sqlite-libs`` explicitly - one ``apk upgrade`` of the whole
group, so apk resolves their exact-version dependencies together - and keeps
the blanket upgrade behind it for the rest of the set; the ``vuln-expires``
marker in the Dockerfile retires the derivative once an upstream auto-build
carries all of the fixed packages.

``docker/grafana/Dockerfile`` is the fourth derivative: it apk-upgrades the
busybox family and the OpenSSL libraries of ``grafana/grafana:13.4.0-slim``,
whose busybox 1.37.0-r31 carries three high findings (CVE-2026-12447,
CVE-2026-29310, CVE-2026-33412) that Alpine fixes in r35 while Grafana
republishes a release tag only with a base move of its own. The monitor later
reported the same class for busybox-binsh, ssl_client - which pin busybox at
its exact version, so they must move with it - and for libcrypto3 and
libssl3; #2347 consolidated those five packages (#2116, #2117, #2237, #2238,
#2239) into the one ``apk upgrade`` line. That single
``apk upgrade --no-cache`` of the pinned base is the smallest fix, the same
OS-package rule #1958 pinned for the first-party images; the
``vuln-expires`` marker retires the wrapper once upstream ships the fixed
image, and each widened patch set bumps the Compose ``-w<N>`` suffix so a
deployment can tell the wrapper builds apart.

``docker/redis/Dockerfile`` is the fifth derivative, and the one where the
patch is a package *set*: the broker image ``library/redis:8.12.2-alpine``
carries nine findings across ``busybox`` (#2248), ``busybox-binsh`` (#2249)
and ``ssl_client`` (#2250). The two latter packages are built from the busybox
source and depend on busybox at its exact version, so the three are upgraded
in one ``apk upgrade --no-cache`` transaction - patching busybox alone would
leave a version-pinned tree behind, the same reason the flower derivative
names the set. Redis republishes a release tag only with a base move of its
own, so no pin bump reaches the fixed builds and the ``vuln-expires`` marker
retires the wrapper. It also shows when a derivative needs no ``USER`` pair:
the official Redis image declares no user at all and steps down with gosu in
its entrypoint, so the patch already builds as root and declaring a ``USER``
would freeze a runtime identity upstream does not ship (the entrypoint's
step-down requires starting as uid 0).

``docker/docker-api/Dockerfile`` is the fifth derivative: it upgrades the
busybox package set of ``haproxy:3.5-alpine``. The monitoring reported one
open CVE for each of ``busybox``, ``busybox-binsh`` and ``ssl_client``
(#2245, #2246, #2247) - three issues, one wrapper, because the three are one
source package's installables and the latter two pin ``busybox`` at its exact
version, so patching them separately cannot work and patching one of them
alone leaves a version-pinned tree behind (the flower lesson above). Alpine
ships the fixes in later -r builds of the same 1.38.0 series while HAProxy
rebuilds its image only for a HAProxy release, so ``apk upgrade --no-cache``
of the named set is again the smallest fix and the ``vuln-expires`` marker
retires the wrapper once upstream ships the fixed image.
``scripts/test_haproxy_wrapper.py`` pins the contract between the Compose
service and these patches offline.

``docker/victoria-metrics/Dockerfile`` is the sixth derivative: it apk-upgrades
the busybox family - ``busybox``, ``busybox-binsh`` and ``ssl_client``, the two
children pinning busybox at its exact version so all three move together - of
``victoriametrics/victoria-metrics:v1.158.0``, on which the monitoring reported
one open CVE per package (#2260, #2261, #2262, consolidated into the one
wrapper change #2355) while Alpine ships the fixes and no newer release exists
to move to. Unlike the flower and grafana wrappers this one carries no ``USER``
instruction: the upstream release Dockerfile ships none, so the image runs as
root and changing the runtime user would reach past the patched packages. The
``vuln-expires`` marker retires the wrapper once upstream ships the fixed
image, and ``scripts/test_victoria_metrics_wrapper.py`` pins the Compose
service, the lockstep tag pair and the patch set offline.

Renovate maintains only the base side of a derivative: its dockerfile manager
bumps the Dockerfile ``FROM``, while the Compose ``image:
mrmap-<service>:<version>-w<N>`` tag names a local build no registry
resolves, so no bot can bump it. Moving a wrapper base is therefore a one-PR
two-file change - the Dockerfile ``FROM`` plus the Compose tag (and the
service's ``# Derivative of <upstream>:<version>`` comment).
``scripts/test_pgadmin_wrapper.py`` keeps the pgadmin copies in lockstep and
``scripts/test_postgis_wrapper.py`` pins postgis's base/tag pair, so a bump PR
that moves only a Dockerfile stays red until the human step in this paragraph
is taken.

Native binary lane (Early Light)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Trivy decides from package inventories, which leaves one class of code in the first-party
images undecided: a native shared library bundled into a wheel (``pillow.libs/libbrotli*.so``)
is not an OS or Python package any package list names. The benchmark in
:doc:`security-scanner-benchmark` measured the candidates for exactly that class and selected
Early Light (``ghcr.io/defectdojo/earlylight``) as the one complement to Trivy. The lane is
advisory: it complements the Trivy backbone and never replaces it, and it is not a release gate.

``scripts/vuln_native_scan.py`` owns the whole lane: the pinned scanner image and its
verification, the container call, the verdict, the SARIF, the retained evidence and the exact
workflow wiring. The pin is authoritative in that file alone, and the same tag and digests are
recorded in the benchmark evidence, so the decision and the code that acts on it cannot drift.
The image is pulled by digest and verified with ``gh attestation verify`` against the Sigstore
attestation of the ``v0.7.1`` release before a scan starts; a failed verification is a scan
failure, never a scan that ran anyway.

The container runs as it does for the Trivy lane: the ``docker save`` archive of the already
scanned image is mounted read-only, the report directory (mode ``0700``) is the only writable
mount, the network is disabled, the container runs as the job's own uid — never as root, never
with access to the Docker socket — and nothing from the scanned image is ever executed. The
scanner's own report decides the verdict; the
script maps a settled scan to ``clean``, ``findings``, ``unknown`` (a target the scanner could
not settle) or ``failure`` (it could not run). Only ``clean`` and ``findings`` publish SARIF,
under the separate driver ``Early Light`` and the upload category ``earlylight-<category>``,
so this lane can neither open nor close a Trivy alert: GitHub identifies code scanning alerts
by tool and upload category, and an empty upload from a lane that failed would silently close
the previous day's alerts. An ``unknown`` or ``failed`` scan writes no SARIF at all, records
the state in the job summary and keeps the job green, because a red daily schedule would stop
the triage trigger; the retained ``native-scan.json`` and the summary carry the reason.

Each scan retains the scanner's JSON report, the SARIF, the scan record (verdict, gaps,
scanner version, database and signature freshness, attestation result) and a per-image summary.
The offline suite ``python3 scripts/test_vuln_native_scan.py`` covers the verdict mapping, the
SARIF, the wiring and the alert-classification interaction without a container runtime.

Coverage that the lane does not provide, and never claims: statically linked or fully stripped
binaries, and any verdict that needs a distribution vulnerability database, which this scanner
does not carry. Findings are knowledge-snapshot based, so a finding may lag a disclosure. The
cost is bounded and deliberate: one extra bounded container per image matrix entry, no volume
mounts, no network, and it reuses the archive the Trivy lane already exported instead of
saving the image twice.

The lane is not wired into ``.github`` by an agent: ``.github`` is maintainer-owned, and the
benchmark page leaves "may an advisory lane join the monitoring workflow" as an open maintainer
decision. The script emits the exact wiring instead, and CI checks it in place without writing:

.. code-block:: console

   python3 scripts/vuln_native_scan.py workflow-patch           # print the patch to apply
   python3 scripts/vuln_native_scan.py workflow-patch --check   # fail unless wired, or held back

``--check`` is fail-closed, so "not wired" can never read green by silence: a workflow that
carries the lane but deviates from the script's template in any checked way exits 1, and a
workflow without the lane exits 1 too unless the committed holdback window
``scripts/native_lane_holdback.json`` is present, complete (issue, open gates, removal
condition, ISO expiry) and not expired. The window — not silence — is what keeps the lane out
of the protected workflow while the Early Light rows C4 and C6 of
:doc:`security-scanner-benchmark` are ``not_run``; a malformed, misattributed or expired window
fails the check like any other unwired state, and a lane that is applied with the window still
committed fails as stale. A maintainer applies the patch and deletes the window in the same
change. Reverting is the mirror image: drop the ``Early Light native binary scan`` step (or
revert the hunks of that patch), which retires the lane without touching the Trivy backbone;
the ``earlylight-*`` categories then stop uploading and their alerts stay open until a
maintainer retires them deliberately.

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

.. _third-party-image-triage:

Third-party Compose image triage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Third-party images are triaged per service and per finding, not per CVE record:
an image is either ``fixed`` by a compatible upstream release, ``not-affected``
by what was reported, ``unfixed`` because no upstream release fixes it, or of
``unknown`` status because the evidence does not decide it. The table is that
decision for the nine external services of `monitoring run 48522677645
<https://github.com/mrmap-community/mrmap/actions/runs/48522677645>`_, which
scanned the production Compose configuration of the latest published stable
release; the categories are ``stable-compose-<service key>`` and a service's
findings are the ``trivy-stable-compose-<service key>`` artifact of that run.
Counts are reported findings, which GitHub may group, so a count is never a
number of unique CVEs; an image with no HIGH or CRITICAL finding is not a clean
image.

The assessed reference of a row is the tag the run pulled together with the
digest of that pull, which is the value the job's ``digests.json`` reports: the
scan step writes that file from ``docker image inspect``, retains it in the
service's artifact and prints it into the step summary. Tags are mutable, so the
digest is the only identifier of what was scanned, and a row that quoted the tag
alone could describe an image nobody scanned. The ``Repository``, ``Assessed
reference`` and ``Reported by`` cells of every row are therefore compared by
``scripts/test_third_party_image_triage.py`` against the evidence fixture
``scripts/third_party_image_triage_baseline.json``, which holds the digest, the
job and the artifact of the run and nothing else; the fixture is what a second
reader verifies, not the prose. Any reference to an image the run did not scan —
the pending pin of ``develop``, a newer upstream release — is a separate claim:
it names the date it was observed and where it was observed, and until a scan
reports on it its status is ``unknown``, like every other reference without
evidence.

.. list-table:: Triage of the nine external stable Compose services
   :header-rows: 1
   :widths: 10 18 24 14 12 22

   * - Service
     - Repository
     - Assessed reference (the scanned artifact)
     - Reported by
     - Pending release (``develop``)
     - Decision and basis
   * - ``postgis``
     - ``postgis/postgis``
     - ``postgis/postgis:18-3.6-alpine@sha256:c53a483fc274072dfa02cd491efa79f3c8ae0a10774a0ece6c9c53b6a632cdef``
     - artifact ``16392569470`` · job ``149069376753`` of run 48522677645:
       1 CRITICAL and 65 HIGH findings
     - —
     - Status: ``unfixed``. The reported CRITICAL is a Go standard library
       finding of ``gosu``, the one non-distribution binary the parent
       ``docker-library/postgres`` Dockerfile installs at a pinned
       ``GOSU_VERSION``: the published ``gosu-amd64`` binaries of ``1.19``, the
       version the assessed build used, and of ``1.20``, the version the current
       Dockerfile pins, both carry the ``go1.24.6`` build version, read from the
       binaries on 2026-12-16, which predates the ``1.24.13`` release that fixes
       `CVE-2025-68121
       <https://osv.dev/GO-2026-4337>`_. No published ``gosu`` release remediates
       it, and `tianon/gosu#176 <https://github.com/tianon/gosu/issues/176>`_ is
       open on it. The HIGH findings are distribution findings.

       ``develop`` pins the assessed reference: this image is a derivative built
       by ``docker/postgis/Dockerfile``, and that Dockerfile builds FROM major
       ``18``, the major version of the volume of the Compose service, because
       PostgreSQL supports no in-place major upgrade. ``Decision pending`` —
       `#2298 <https://github.com/mrmap-community/mrmap/issues/2298>`_ tracks the
       operator decision to adopt the newer major line ``19-3.7-alpine``, which
       moves that pin together with a fresh major-version volume and the backup
       and restore steps of :ref:`release-operator-runbook`; it is not a base
       image bump, and nothing here adopts it. The tag list of Docker Hub listed
       ``18-3.7-alpine`` of the assessed major and ``19-3.7-alpine`` on
       2026-12-21; both are unscanned candidates, so their status is ``unknown``.
       `#1975 <https://github.com/mrmap-community/mrmap/issues/1975>`_ accepted
       the release gate exception for the assessed image alone. Next action: the
       next scheduled monitoring run scans the pin of each branch, and it scans a
       new major before an operator moves a volume to it.
   * - ``redis``
     - ``library/redis``
     - ``library/redis:8.12.2-alpine@sha256:1393c3a0ca1888254b6129002eec13320610ba7ca96932c8681d2ecf0cfd4740``
     - artifact ``16393406584`` · job ``149069376825`` of run 48522677645:
       3 HIGH findings
     - —
     - Status: ``unfixed``. The findings of this digest are Go findings of the
       ``gosu`` the parent ``docker-library/redis`` Dockerfile installs; the
       ``postgis`` row reads the toolchain off the published ``gosu`` binaries
       and shows why no release of it carries a Go fix, and `tianon/gosu#176
       <https://github.com/tianon/gosu/issues/176>`_ is open on it. No newer
       ``redis`` build could ship a fixed ``gosu`` either: the registry's tag
       list of 2026-12-16 goes no further than the ``8.12.2-alpine`` line, whose
       newest variant is ``8.12.2-alpine3.23``, and ``8.12.3-alpine`` and
       ``8.13.0-alpine`` are not published. This is the pin of the released
       baseline and ``develop`` runs the same tag, so nothing is pending here.
       Reachability is bounded: the file maps no host port for the broker and
       the server requires ``REDIS_PASSWORD``. Next action: the next scheduled
       monitoring run re-reports the service on the pin of each branch; no
       status other than ``unfixed`` is supported before that.
   * - ``docker-api``
     - ``library/haproxy``
     - ``library/haproxy:3.5-alpine@sha256:41a4f3b35868f48abfb9627e7a4d488da2b81874a3c9d2e53b0d3493a09e31a1``
     - artifact ``16392089602`` · job ``149069376763`` of run 48522677645: no
       HIGH or CRITICAL finding
     - —
     - Status: ``not-affected``. The report for this digest raised no finding of
       the triaged severity, so nothing here is pending. The service proxies the
       read-only Docker socket of the status endpoint; Renovate owns the 3.5
       branch and its base image, and that read-only mount is the property to
       re-check on any HAProxy change.
   * - ``victoria-logs``
     - ``victoriametrics/victoria-logs``
     - ``victoriametrics/victoria-logs:v1.55.0@sha256:7bec543b83cbff641e4b568c6f28d8e9cd779e4eab3add9f8806c32af23ea1e1``
     - artifact ``16391744869`` · job ``149069376830`` of run 48522677645: no
       HIGH or CRITICAL finding
     - ``v1.56.0`` — unscanned; status ``unknown``
     - Status: ``not-affected``. The report for this digest raised no finding of
       the triaged severity. The develop pin ``v1.56.0`` was published on
       2026-12-11, after the run (observed on Docker Hub on 2026-12-16), and has
       not been scanned: a newer release of an image that showed nothing to
       triage is not a fix and says nothing about itself. Renovate owns the
       release line and the next scheduled monitoring run scans the pin.
   * - ``victoria-metrics``
     - ``victoriametrics/victoria-metrics``
     - ``victoriametrics/victoria-metrics:v1.158.0@sha256:ba4d76cc1259e3cd11333778b303a9ba3e0929c7d6331888596abb056b31e4af``
     - artifact ``16391852630`` · job ``149069376807`` of run 48522677645: no
       HIGH or CRITICAL finding
     - —
     - Status: ``not-affected``. The report for this digest raised no finding of
       the triaged severity, and both branches run the same pin. Unchanged;
       Renovate owns the upstream release line, and
       ``scripts/otlp_storage_smoke.py`` pins the same release for its smoke.
   * - ``victoria-traces``
     - ``victoriametrics/victoria-traces``
     - ``victoriametrics/victoria-traces:v0.13.0@sha256:3018df8f99429d7d3029167ab9f70848bf0a778c31c49dff16c86c7e34759fbd``
     - artifact ``16393276907`` · job ``149069376742`` of run 48522677645: no
       HIGH or CRITICAL finding
     - —
     - Status: ``not-affected``. The report for this digest raised no finding of
       the triaged severity, and both branches run the same pin. Unchanged;
       Renovate owns the upstream release line.
   * - ``grafana``
     - ``grafana/grafana``
     - ``grafana/grafana:13.4.0@sha256:0dcf4655bb133fe9f477dadc16c89b28d3da234b4598221ea693c391ac0d68b2``
     - artifact ``16393701461`` · job ``149069376661`` of run 48522677645:
       9 HIGH findings
     - ``13.4.0-slim`` — unscanned; status ``unknown``
     - Status: ``unknown``. The findings were reported for the non-slim tag
       ``13.4.0``; ``develop`` runs the ``13.4.0-slim`` variant of that same
       upstream version, a different artifact with its own digest that this run
       did not scan, so the pin resolves nothing. Moving to a slim variant is an
       image choice, not a security claim. Nothing newer is available to point at
       either: on 2026-12-16 the registry's tag list named no ``13.4.1-slim`` and
       no ``13.5.0-slim``. Next action: the
       next scheduled monitoring run scans the pin of each branch, and that scan
       is the evidence.
   * - ``pgadmin``
     - ``dpage/pgadmin4``
     - ``dpage/pgadmin4:9.19@sha256:3591b3d02910dcd817dec6fcaa681c278ba6966945283dd0ea0042731c330c83``
     - artifact ``16392851827`` · job ``149069376784`` of run 48522677645:
       37 HIGH findings
     - ``9.20`` — unscanned; status ``unknown``
     - Status: ``unknown``. The findings were reported for ``9.19``, the pin of
       the released baseline; ``develop`` runs ``9.20``, the tag the registry's
       list of 2026-12-16 puts above it, which this run did not scan, so nothing
       here decides its status. Whether that image clears the
       findings is a question for a scan of its digest: `the upstream
       releases <https://github.com/pgadmin-org/pgadmin4/releases>`_ list what
       the vendor set out to ship, which is a different claim, and the vendor
       ships the bundled web and Python dependencies with its own releases. Next
       action: the next scheduled monitoring run scans the pin of each branch
       and decides this row for both baselines.
   * - ``flower``
     - ``mher/flower``
     - ``mher/flower:2.2@sha256:780b5a985a995519a891da55f1553b026f2e088d29cb0aaf90e44445843f2025``
     - artifact ``16392702054`` · job ``149069376775`` of run 48522677645:
       3 HIGH findings
     - —
     - Status: ``unknown``, and deliberately not ``unfixed``: that word would
       claim the scanned artifact is still exposed, and a mutable tag gives no
       evidence for such a claim. The findings were reported against the
       dependencies of the image, and the `upstream issues
       <https://github.com/mher/flower/issues>`_ named none of them on
       2026-12-16. The tag ``2.2`` was re-published on 2026-12-14,
       after the run (observed on Docker Hub on 2026-12-16), so those findings
       may already be gone — which is a possibility, not a fact this ledger may
       record. Whether an unauthenticated task UI is intended behind the edge
       proxy is a separate maintainer decision (``docker/nginx/mrmap.conf``).
       Next action: the next scheduled monitoring run re-reports the service and
       its ``digests.json`` decides the row.

Four of the nine services were reported without a HIGH or CRITICAL finding, the
two ``unfixed`` rows have no upstream build to move to because the reported
finding belongs to a binary their parent images pin, and the three ``unknown``
rows are the price of a mutable tag: two of them run a ``develop`` pin no scan
reported on, a newer release or another variant, and in the third the vendor
re-published the tag the run had pulled, so what that tag points at today is not
what was scanned. No image change follows from this triage, and none of it turns
on a tag that was merely rebuilt. The published release itself is never
re-pointed: ``v0.3.0`` keeps the images its operators pulled, and remediation
lands on ``develop`` for the next release.

Two rules keep the ledger trustworthy, and ``python3
scripts/test_third_party_image_triage.py`` enforces them offline against the
evidence fixture ``scripts/third_party_image_triage_baseline.json``: every
external image of the production Compose file has exactly one row keyed by its
service, that row's repository, assessed digest, artifact and job equal the
fixture's record of the run, and no cell quotes a digest the fixture does not
carry; and the pending ``develop`` pin of a row names what kind of change it is,
so a pin that is a major version line is not readable as a patch and an unscanned
pin is called ``unknown``. A row is never proof that an image is free of flaws, a
finding is never closed here by asserting that a reported version is unreachable,
and no status is earned by a release nobody scanned.

Repository settings
-------------------

The workflow checks fail on errors. To enforce them at merge time, maintainers must add the
quality jobs as required status checks in the branch ruleset after their first successful run.
Workflow files alone do not configure branch protection.

After onboarding, the ``sonarcloud`` check can also be required for branches whose pull
requests have access to the analysis token. Do not require a SonarCloud result for fork or
Dependabot pull requests that cannot run analysis. GitHub cannot enforce the SonarCloud gate
from this configuration alone; maintainers must configure the applicable branch rules.
