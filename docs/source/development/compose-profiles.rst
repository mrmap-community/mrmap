.. _compose-profiles:

=======================================
Compose profiles: full and lightweight
=======================================

.. sidebar:: Issue #1614 / #1622

   Part of epic #1612 (runtime memory), phase V1. The measured before-picture
   this split is designed against is
   :ref:`runtime-memory-baselines`; the operator or external execution
   environment decides whether a host fits another stack - nothing on this
   page overrides it. #1614 made the
   optional services a tier each; #1622 bounded the tier which a lightweight
   host switches back on and made the missing log sink loud. See
   `The memory ceiling of the tier`_.

.. sidebar:: This is not the new default

   ``docker-compose.yml`` alone is still the full deployment, with its logging,
   its dashboards and its start-up ordering, exactly as before #1614. The
   lightweight mode is a file you add.

MrMap ships one deployment of eleven services. Half of its idle footprint does
not serve a request: #1613 measured that the two operator UIs and the log store
are 61 % of the charged idle memory of a development stack, while the part an
OOM cannot take back barely moves when they are dropped. #1614 turned that
measurement into a supported choice: the services which only observe or
administer MrMap, and the containers which run its test suites, are now a tier
each, and the core runs without them. #1622 closed the other half: on a host
which switches a tier back on inside the lightweight mode, those observers run
under a memory ceiling, and the application says out loud when the log sink of
the tier it did not start is missing.

The service matrix
==================

Every service of the two committed Compose files belongs to one tier. The
classification is machine-checked by ``scripts/compose_profiles_smoke.py``: a
new service in no tier fails it.

.. list-table::
   :header-rows: 1
   :widths: 22 16 62

   * - service
     - tier
     - why there
   * - ``postgis``, ``redis``
     - core
     - the data and the broker; nothing in the matrix is measured to work
       without them
   * - ``backend``, ``celery-worker``, ``celery-beat``, ``frontend``
     - core
     - the application: HTTP, websocket, tasks, scheduling, the edge
   * - ``docker-api``
     - core
     - not a dashboard. The status UI of the ``system`` app reads container
       health through this socket proxy, so dropping it would trade memory for a
       broken status page
   * - ``mapserver``
     - core (dev)
     - a runtime dependency of the development stack and the exact dependency of
       the suites which assert OGC responses; started by name where it is needed
   * - ``victoria-logs``, ``victoria-metrics``, ``victoria-traces``, ``grafana``
     - ``observability``
     - the three stores and their UI. Optional for the application, required for
       central log search and for any metrics or trace to be kept at all.
       Bounded by #1622 when the tier runs in lightweight mode: see `The memory
       ceiling of the tier`_; #1778 adds the metrics and traces stores
   * - ``pgadmin``, ``flower``
     - ``admin``
     - two operator UIs over data the application's own API and status pages
       already expose. Also bounded by #1622
   * - ``pre-commit-check``, ``behave``, ``django-tests``, ``frontend-tests``
     - ``testing``
     - the one-off check containers of ``docker-compose.dev.yml``. They carry
       their work in their ``command``, so ``up`` used to boot whole test suites
       as background services

Running the modes
=================

The tiers are Compose profiles, which are **opt-in**: declaring one only removes
the service for the invocation which layered the file that declares it.

.. code:: console

    # the full deployment - the documented contract, unchanged: do not layer anything
    docker compose -f docker-compose.yml up -d

    # the full development stack of develop before #1614 - also unchanged
    docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d

    # the lightweight core, layered LAST
    docker compose -f docker-compose.yml -f docker-compose.lightweight.yml up -d

    # one tier back on, for the run which needs it
    docker compose -f docker-compose.yml -f docker-compose.lightweight.yml \
        --profile observability up -d

    # an agent or development stack: the prebuilt images of epic #959, then the tier
    export COMPOSE_FILE="docker-compose.yml:docker-compose.dev.yml:docker-compose.prebuilt.yml:docker-compose.lightweight.yml"
    docker compose up -d postgis redis mapserver
    docker compose run --rm --no-deps django-tests python manage.py test tests.django.notify --noinput

``COMPOSE_PROFILES`` in ``.env`` is the persistent switch for a host that always
wants (or never wants) a tier:

.. code:: bash

    # a monitoring host which always wants the log store and its UI
    COMPOSE_PROFILES=observability

Three things to know about the mechanism
----------------------------------------

* **Profiles gate what ``up`` creates; they never remove anything.** A stack
  which already runs the tier keeps running it after the file is layered. Take
  it down deliberately, in your own project only:

  .. code:: console

      docker compose stop grafana pgadmin flower victoria-logs \
          victoria-metrics victoria-traces
      docker compose rm -f grafana pgadmin flower victoria-logs \
          victoria-metrics victoria-traces

* **A tier which is not active is not part of the project's containers**, so no
  restart policy brings it back after a host reboot - see
  `Health, readiness and restart policy`_ below.
* **A missing tier is a hard error for a dependent service**, unless the edge
  says otherwise: see `The log store the backend waits for`_.

Docker Compose version
----------------------

``docker-compose.lightweight.yml`` needs ``depends_on.required`` (Compose
v2.20.2) and the ``!override`` merge tag (v2.24.4) - the same CLI floor
``docker-compose.prebuilt.yml`` already carries with its ``!reset`` tags. The
base file stays within the minimum of the :ref:`installation` document, so this
is a requirement of the opt-in mode only. The numbers on this page were measured
and verified against Compose v5.6.0 with Docker 29.8.2.

What the lightweight mode has to answer
=======================================

Dropping a service is easy; dropping a service something else talks to is the
work. Each of these is asserted by the smoke check, so a mode which stops
answering one of them goes red before it reaches a stack.

The log store the backend waits for
-----------------------------------

``docker-compose.yml`` gives ``backend`` a ``depends_on`` on
``victoria-logs`` with ``condition: service_started``, and that wait is
load-bearing: ``settings.py`` decides once, at import, whether the syslog
handler of the application attaches, by looking the log store up
(``MRMAP_SYSLOG_HOST``, default ``victoria-logs``). Start the backend before the
store and the process runs the whole time without its log handler.

With the tier profiled, that edge would be a configuration error while the tier
is off ("service ``backend`` depends on undefined service ``victoria-logs``"),
and simply deleting it would break the cold start whenever the tier is on. The
lightweight mode therefore merges ``required: false`` onto the edge:

.. code:: yaml

    backend:
      depends_on:
        victoria-logs:
          required: false

With the observability profile active, ``condition: service_started`` is honoured
exactly as in the full mode. With it off, the wait is skipped and
``settings.py`` prints "syslog server is not reachable. skipping syslog handler
setup." and logs to the console - the fallback #1614 relies on, which the
application already had.

That line is not the whole answer any more (#1622). The same missing receiver
is what a *broken* full deployment looks like, and a process which silently
loses its structured sink for its whole lifetime is exactly the kind of warning
a lightweight mode must not swallow: since #1622 the fallback of
``system/logging/fallback.py`` prints the documented line **and** raises a
``RuntimeWarning`` naming the address it could not resolve, so the warning
survives into the test runner's output and any warnings filter, and the reader
can tell "asked for no store" from "wanted one and lost it".

Container logs of ``postgis`` and ``frontend``
----------------------------------------------

Those two services ship their stdout/stderr into the log store through Docker's
syslog log driver, aimed at the host loopback port ``victoria-logs`` publishes.
A syslog driver writing into a sink which is not there does not fail: the
container starts, reports healthy and its output is gone without a word. So the
lightweight mode overrides the block instead of inheriting it, and says where its
container logs go:

.. code:: yaml

    postgis:
      logging: !override
        driver: json-file
        options:
          max-size: "10m"
          max-file: "2"

The output is then ``docker compose logs postgis``, capped at 2 x 10 MB per
container so the memory-cheap mode cannot be the reason a host runs out of disk
(the retention question itself belongs to #1497). The structured application
logs are not affected by this block: they reach the store over the project
network when the observability tier is on, without needing a published port.

The two operator UIs
--------------------

The edge proxies ``/grafana/``, ``/pgadmin/`` and ``/flower/`` to those service
names. Without the tier those three paths answer 502, and nothing else changes:
no page, API or configuration inside MrMap links to them (checked over the
frontend sources and the backend apps). The task history of the application's
own job drawer, and the Celery state it is built from, do not need Flower.

The memory ceiling of the tier
------------------------------

Switching a tier off is the big saving, and #1614 shipped it. #1622 covers the
other half of the same question: **a tier which is switched back on in
lightweight mode runs bounded**, because the point of layering the file was a
host which cannot afford the uncapped fleet of the full deployment. The six
observers carry a ``mem_limit`` in ``docker-compose.lightweight.yml`` and
nowhere else - the four of #1622 plus the two stores #1778 adds:

.. list-table::
   :header-rows: 1
   :widths: 22 14 20 44

   * - service
     - ceiling
     - measured committed p50 (#1613)
     - override
   * - ``grafana``
     - ``1g``
     - 345 M (1958 M charged, ~82 % reclaimable cache)
     - ``GRAFANA_MEM_LIMIT``
   * - ``pgadmin``
     - ``512m``
     - 231 M
     - ``PGADMIN_MEM_LIMIT``
   * - ``flower``
     - ``256m``
     - 50 M
     - ``FLOWER_MEM_LIMIT``
   * - ``victoria-logs``
     - ``256m``
     - 39 M
     - ``VICTORIA_LOGS_MEM_LIMIT``
   * - ``victoria-metrics``
     - ``512m``
     - no #1613 baseline
     - ``VICTORIA_METRICS_MEM_LIMIT``
   * - ``victoria-traces``
     - ``512m``
     - no #1613 baseline
     - ``VICTORIA_TRACES_MEM_LIMIT``

Four things about that table, each of which the smoke check asserts:

* **The full mode stays uncapped.** ``docker-compose.yml`` gains no ``mem_limit``
  at all, so the deployment of the installation document is byte for byte the
  contract it was - the acceptance line "Full logging, diagnostic links and
  dashboard auth preserved" is kept by *not* touching the full mode. A ceiling
  leaking into the base file fails ``scripts/compose_profiles_smoke.py``.
* **The numbers are the committed p50 with headroom, not the charge.** A cgroup
  counts page cache against the limit too, but cgroup v2 *reclaims* it before it
  kills: grafana's measured 1958 M charge is why its ceiling is 1 G and not
  2 G - the 345 M of anonymous memory are what has to fit. A container which
  really crosses the bound is OOM-killed and, with its ``restart:
  unless-stopped``, comes back; ``docker events`` and the restart count in
  ``docker inspect`` name it. That is loud, and it is the intended signal of a
  leak - not a silent degradation, and never a loss of application data: this
  tier only ever observes.
* **Each ceiling is a deployment knob**, read from ``.env`` exactly like
  ``REDIS_MAXMEMORY`` of #1618. The shipped value is the recommendation, not a
  ceiling the operator cannot lift; the smoke check accepts any value inside
  the documented band (default .. double the default) and fails one outside it,
  so a typo like ``64m`` for grafana - which would OOM-kill a *healthy*
  dashboard - is caught before a stack starts.
* **No ``mem_reservation``.** A soft reservation would keep charging the host
  for an observer which may idle for days; bounding the peak is the whole
  point, reserving the baseline is the opposite.

This is also the answer to "cache tuning/caps only where retention, search and
alerts remain safe" (#1622, acceptance): the caps above sit on services whose
*own* retention is not affected by being bounded (a restarted victoria-logs
re-reads ``/vlogs-data``; a restarted pgadmin re-reads ``servers.json``), while
the shared caches and queues which carry application state - Redis, the Celery
result backend, the Postgres shared buffers - keep the bounds their own issues
gave them (#1618, #1615, #1621) and are not touched here.

The metrics and traces stores of #1778
--------------------------------------

The two stores which came after ``victoria-logs`` follow the same rules on purpose:
``victoria-metrics`` and ``victoria-traces`` are in the ``observability`` tier, carry no
published port, keep their data on the named volumes ``vm-data`` and ``vt-data``, and are
read only by Grafana over ``mrmap-internal`` - through the two datasources provisioned
read-only from ``docker/grafana/provisioning/datasources/``, which is why the two
``victoriametrics-*`` plugins are pinned to an exact version and named explicitly in
``GF_PLUGINS_PREINSTALL_SYNC``. An OTLP/HTTP client which reaches either store directly has
to be inside that network, so nothing which crosses the edge can push a metric or a span
into them: there is no ingestion port to hit.

They are off unless the tier is on, and with the tier off ``docker compose config``
still resolves the deployment; no core service waits for them, so a disabled or an
unavailable store cannot stop the application. Each is overridable the way the ceilings
above are:

.. list-table::
   :header-rows: 1
   :widths: 30 22 48

   * - knob
     - default
     - what it bounds
   * - ``VICTORIA_METRICS_RETENTION``
     - ``90d``
     - how far back metrics go. Retention bounds *time*, never bytes
   * - ``VICTORIA_METRICS_MIN_FREE_DISK``
     - ``1073741824``
     - the free space VictoriaMetrics leaves on its volume; below it the store stops
       merging parts rather than filling the host's disk
   * - ``VICTORIA_TRACES_RETENTION``
     - ``7d``
     - how far back traces go
   * - ``VICTORIA_TRACES_MAX_DISK_USAGE``
     - ``10737418240``
     - the size of the trace volume. VictoriaTraces enforces this by dropping the
       *oldest* partition, which is the right trade for sampled traces - ADR-0003
       accepts losing a span - but it is a deletion policy rather than a quota, which
       is why the number is visible and overridable here instead of left at an
       upstream default
   * - ``VICTORIA_METRICS_MEM_LIMIT`` and
       ``VICTORIA_TRACES_MEM_LIMIT``
     - ``512m`` each
     - the ceiling of the lightweight mode only; the full mode stays uncapped, as
       above

Neither store promotes a resource attribute (``-opentelemetry.promoteResourceAttributes``
is set to *nothing*, not to an empty list - VictoriaMetrics counts the empty list as
*set* and refuses to start beside ``promoteAllResourceAttributes``), so no dimension a
caller controls becomes part of a metric name. That and the rest of the contract is
asserted by ``python3 scripts/otlp_storage_smoke.py``, whose ``--live`` half starts the
two stores in a Compose project of its own, exports a hand-written OTLP/HTTP histogram
and span and queries them back through the APIs Grafana uses.

The check containers
--------------------

Gating the testing tier removes the largest accidental memory line of a
development stack: ``up -d`` used to start ``django-tests`` and ``behave`` as
services, which means it started the suites. #1613 measured what that is worth -
a container peaking at 2885 M of almost purely anonymous memory for the full
unit suite, +3.3 GiB of charge over the idle stack.

They stay runnable, because ``docker compose run`` names the service explicitly
and Compose starts a named service regardless of its profile (verified against
Compose v5.6.0). This is what keeps ``.github/workflows/quality-assurance.yml``
untouched: its ``run --rm <service>`` lines need no profile and no flag. A
``docker compose up`` of a specific check service is now the one command which
refuses, and it is the command the repository's own instructions never use.

Health, readiness and restart policy
------------------------------------

* Healthchecks are unchanged for every service which runs. The core tier does
  not gain, lose or weaken one; ``pg_isready``, the Redis ``PING``, the Celery
  ``inspect ping`` and the beat heartbeat file all still gate what gated on them
  before.
* ``backend`` no longer waits for a log store which is not there, and still
  waits for it when it is (`The log store the backend waits for`_).
* Restart policy (#901) is kept for every always-on core service in every
  combination, which the smoke check asserts by name. What it cannot do is
  revive a tier: a profiled service which was never created has no container and
  therefore no restart policy, so after a host reboot a lightweight deployment
  comes back **as configured** - the core without the tier. An operator who
  wants the tier permanently on a host should set ``COMPOSE_PROFILES`` in
  ``.env`` and bring the stack up once with it, which creates the containers and
  gives them their ``unless-stopped`` policy.
* The status UI is not affected: ``backend/system/status.py`` reports the
  ``database`` / ``redis`` / ``workers`` / ``beat`` components, all core, and
  simply lists the containers the project has.

What still has to be configured
-------------------------------

Compose interpolates every service in the files it reads, including one a
profile switched off - so a lightweight ``.env`` still needs
``GRAFANA_ADMIN_USER``/``GRAFANA_ADMIN_PASSWORD`` and ``PGADMIN_PASSWORD``. The
tier does not run them, but the file still names them. Nothing about ``.env`` got
easier with #1614, and an agent's copied ``.env`` is already complete.

The budget
==========

The rows below are **derived from the measured per-container numbers of #1613**
by removing the tier's own measured rows - the same arithmetic that page uses
when it says that dropping the three UIs leaves 1613 M of charge. They are a
budget, not a second measurement: no stack of this branch was sampled, and the
row labelled "measured" says exactly what was.

.. list-table:: Warm idle, one development stack (M = MiB of the cgroup charge)
   :header-rows: 1
   :widths: 34 14 16 36

   * - combination
     - charge p50
     - committed p50
     - basis
   * - full (the 12-service stack of ``develop``)
     - 3949 M
     - 2005 M
     - **measured** in :ref:`#1613 <runtime-memory-baselines>`, warm idle, no
       traffic
   * - **lightweight default (core only)**
     - 1558 M
     - 1340 M
     - derived: 3949 M − 2391 M of charge, 2005 M − 665 M committed
   * - lightweight + ``observability``
     - 1613 M
     - 1379 M
     - derived; equals #1613's own "dropping all three UIs" row, which is the
       cross-check of the arithmetic. **Understated since #1778**: the row was
       measured with ``victoria-logs`` and ``grafana`` in the tier, and the two
       stores added there now cost up to 1 G of ceiling between them. #1780
       re-measures it; until then treat 1613 M as the floor of that mode, not
       its height
   * - lightweight + ``admin``
     - 1936 M
     - 1621 M
     - derived
   * - lightweight + both tiers
     - 3949 M
     - 2005 M
     - derived; equals the measured row by construction, which is the other
       half of the same cross-check

The tier costs 2391 M of charge and 665 M of committed: **61 % of the charge,
33 % of the reservation**. That lopsided split is the honest headline of this
page and it is #1613's, not a new claim - grafana's 1958 M were 82 % reclaimable
page cache. The lightweight mode is therefore worth most on a host which is
short of *addressable* memory and least on one which is merely short of free
cache, and it does not touch the reservation which dominates: the Celery prefork
pool and the server shape, which epic #1612 takes up in #1615 and #1617.

The ceilings of #1622 change the worst case, not the average. The rows above are
warm idle, where no bound is near - grafana's 345 M committed sits under a 1 G
limit with room nobody uses. What they buy is that a leak or a heavy log search
cannot take the host with it: the tier's charge is now bounded by 2 G instead of
by nothing, at the price that a workload which would have made uncapped grafana
*grow into its cache* instead gets a loud restart of the dashboard. That is the
visibility tradeoff of this issue in one sentence: **memory the tier can no
longer take, and a dashboard which can now visibly fail where it used to
silently swell** - which is the direction a lightweight host should be tuned in,
and why every bound is one ``.env`` value away from being lifted.

Startup was **not** measured for the core-only set. What supports saying
something about it without a measurement: #1613's boot to all-containers-up was
124 s for the 12-service stack, no service ``depends_on`` the admin tier, and
only ``victoria-logs`` is waited for at all (with ``service_started``) - so the
lightweight set cannot take longer than that, and the saving is the tail of
``grafana``'s own start, not a share of the 124 s.

To replace the derived rows with measured ones, the read-only sampler of #1613
takes the phase names, so a re-run extends the table instead of contradicting
it:

.. code:: console

    scripts/stack_memory_profile sample --project <compose-project> --phase lite-warm-idle \
        --duration 600 --out runs.jsonl
    scripts/stack_memory_profile sample --project <compose-project> --phase lite-boot \
        --during 'docker compose up -d' --out runs.jsonl
    scripts/stack_memory_profile report --in runs.jsonl

Re-measuring means starting a stack only after external admission, then running
it in a job-owned project and tearing that project down again. The repeatable
regression reporting which owns doing this on a schedule is #1623.

Upgrade behaviour
=================

Nothing to migrate, and that is the point of the shape:

* **The full deployment contract is unchanged.** ``docker-compose.yml`` carries
  no profile, no ``required: false``, no ``logging`` change and no ``mem_limit``.
  An existing
  deployment which pulls a new version and runs the command of the installation
  document gets what it got before, including the cold-start wait for the log
  store and the syslog shipping. The versioned migration path #1614 was asked to
  provide if it could not keep the contract, it does not need.
* **The new file is additive.** It changes the service set of an invocation that
  names it and of no other. A deployment that wants the low-memory mode adopts
  it by adding it to its ``COMPOSE_FILE`` / ``-f`` list, last, and takes the
  tiering decisions - which of the three tiers it wants - at that moment. Since
  #1622 the file decides one more thing for that invocation only: a tier it
  switches on runs under the ceilings above.
* **Rolling a mix of the two over the same volumes is safe.** The tiers share no
  state with the core except the log store's own volume (``vlogs-data``,
  ``grafana-data``), and both keep theirs when the tier is off; nothing prunes
  them. Dropping the observability tier does not delete a single log line which
  was already stored - and does not store new ones.
* **Rollout to the operator documentation is #1624's**, together with the
  runbook of the full memory work of epic #1612.

Validating the matrix
=====================

.. code:: console

    $ python3 scripts/compose_profiles_smoke.py
    OK    full deployment (the documented contract): runs backend celery-beat ...
    ...
    9 supported combination(s) agree with the matrix of #1614

It resolves each supported combination with
``docker compose config --no-interpolate --format json`` - ``.env`` stays out of
it, so it runs on a bare runner - and checks the active service set, the
classification of every service, that no running service depends on one no
profile activates, that no running service ships its container log to a log store
which is not running, that the always-on core keeps ``restart: unless-stopped``,
that the six observers of the optional tier carry their ``mem_limit`` of #1622
inside the documented band while the full mode carries none,
and that both halves of the ``depends_on`` seam are where they belong. It starts
nothing. Its rules are tested offline against synthetic configurations by
``scripts/test_compose_profiles_smoke.py``, which CI runs through
``scripts/check_repo_tooling.sh``; that suite also runs the real files where a
docker CLI is available.

Two sibling checks sweep every ``docker-compose*.yml`` in the checkout by glob,
so the new file is judged with them and needs no wiring:
``scripts/static_mounts_smoke.py`` (#922/#1027, nothing may mount the image's
static roots) and ``scripts/test_validator_retirement.py`` (#1529, no retired
validator may come back, and the shared networks must survive the resolution).

When to touch this
==================

A new service has to be classified: into ``TIERS`` of the smoke check plus the
matrix above, or into the core. Leaving it out is the drift this page's check
exists to catch, because an unclassified service is a service whose tier nobody
decided - and "which mode runs this" is the question #1614 exists to answer.
Raising a tier's memory budget, or moving a service between tiers, is a change
to this page and to the check's table together, not to one of them.
