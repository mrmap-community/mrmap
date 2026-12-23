.. _installation:


============
Installation
============

The MrMap project is full dockerized. All dependend services MrMap needs are also provided as docker containers. The only thing you have to install on your system is a docker enginge and docker compose. See the table below to get the right version of docker engine and docker compose.

**Requirements**

.. list-table::
   :widths: 50 50
   :header-rows: 1

   * - Dependency
     - Minimum Version
   * - `docker engine <https://docs.docker.com/engine/install>`_
     - >= 20.10.23
   * - `docker compose cli plugin <https://docs.docker.com/compose/install>`_
     - >= 2.17.2

.. warning::
    Make sure that the user you running docker-compose from, has managing rights for docker. For linux developers see `Post-installation steps for Linux <https://docs.docker.com/engine/install/linux-postinstall/>`_

Proxy pre setup
===============
If you need to communicate via proxy you'll need to configure your docker environment as well. 
You need two configuration files to tell the docker engine and the docker compose plugin which proxy shall be used.

Docker-Engine config
--------------------

.. code-block:: console

    $ cat /etc/systemd/system/docker.service.d/http-proxy.conf
    [Service]
    Environment="HTTP_PROXY=http://proxy:8080/"
    Environment="HTTPS_PROXY=http://proxy:8080/"
    Environment="FTP_PROXY=http://proxy:8080/"
    Environment="NO_PROXY=localhost,127.0.0.1/"


Docker client config file
-------------------------

.. code-block:: console

    $ cat ~/.docker/config.json
    {
      "proxies": {
          "default": {
              "httpProxy": "http://proxy:8080",
              "httpsProxy": "http://proxy:8080",
              "noProxy": "localhost"
          }
      }
    }


1. Download MrMap
=================

Download the project from `github <https://github.com/mrmap-community/mrmap/archive/refs/heads/master.zip>`_ and unzip it to any installation folder you like.

2. Create .env file
===================

create .env file under your mrmap path with the following variables. Please setup your own strong passwords! 

.. code-block:: bash

    EXTERNAL_BASE_URL=mrmap.example.com
    EXTERNAL_PORT=443
    EXTERNAL_SCHEME=https
    DB_USER=someuser
    DB_PASSWORD=supersecurepassword
    DJANGO_ADMIN_USER=mrmap
    DJANGO_ADMIN_PASSWORD=supersecurepassword
    DJANGO_SECRET_KEY=mrmap-dev-secret-key-change-me-in-production
    REDIS_PASSWORD=supersecurepassword
    # the frontend container of this file answers plain http on EXTERNAL_PORT
    # and the image runs with MRMAP_PRODUCTION=True, which would 301 every
    # request to https; remove this line once the TLS endpoint in front really
    # names the protocol it terminated (see below)
    DJANGO_SECURE_SSL_REDIRECT=False
    # and this one with it: the session and the CSRF cookie are TLS-only under
    # MRMAP_PRODUCTION, so a browser refuses to store the session over plain
    # http and no login sticks even once the redirect above is off. Both lines
    # belong to the same decision -- drop the pair together, when the stack
    # really is served over TLS.
    DJANGO_COOKIE_SECURE=False
    GRAFANA_ADMIN_USER=admin
    GRAFANA_ADMIN_PASSWORD=supersecurepassword
    PGADMIN_USER=admin@example.com
    PGADMIN_PASSWORD=supersecurepassword

``REDIS_PASSWORD`` (#1473) is the password of the redis instance which is the celery broker, the celery result backend and the Django cache of this deployment: the ``redis`` service only answers an authenticated client, so the value is required the way ``DB_PASSWORD`` is, and every consumer of the stack reads the same variable. See :ref:`development-environment` for what an empty value means and why an open broker is not an option.

The backend trusts the protocol and the host its edge reports (``X-Forwarded-Proto`` and ``Host``), so a deployment which terminates TLS in front of this stack has to *name* the protocol there: the nginx of ``docker/nginx/mrmap.conf`` fills the header with the protocol of its own connection when it did not arrive, and an edge of your own owes the same normalization, or the backend reads its https traffic as plain http and the redirect answers every request with a ``301`` to the https origin it just arrived on. ``EXTERNAL_SCHEME`` is what the frontend bundle is told; it does not inform the backend. Until such an edge exists -- which includes the plain-``http://localhost`` run below -- set ``DJANGO_SECURE_SSL_REDIRECT=False`` **and** ``DJANGO_COOKIE_SECURE=False``, as the example does: the redirect alone loops back onto an https origin the edge never speaks, and the cookie flag alone keeps the browser from storing a session over plain http, so a deployment which sets only the first of the two answers requests and still cannot keep a login. The per-variable opt-outs of the whole transport-security block are listed in :ref:`development-environment`; all of them are read from this same ``.env``, like the required values above -- ``docker-compose.yml`` passes each of them to the backend and to both celery services, so a line written here is what the container actually runs with. A variable which is not set at all is not set in the container either, which is what keeps the default of the deployment mode in force; only the value you write overrides it.

``PGADMIN_USER`` configures the pgadmin administrator login and falls back to ``admin@example.com`` if it is not set; pgadmin rejects an address without a fully qualified domain (for example ``admin@localhost``) at startup and then crash-loops, so keep this value a valid email address.

Beside these required variables ``.env`` accepts the optional ``DJANGO_ALLOWED_HOSTS``: a ``;`` or ``,`` separated list of additional names and addresses the deployment is reached by, for example ``DJANGO_ALLOWED_HOSTS=10.0.0.12,mrmap.internal``. The host of ``EXTERNAL_BASE_URL`` and the internal presets of the image (``localhost``, loopback addresses, the compose service names) are always allowed; every other name or address answers HTTP 400 until it is listed here. See :ref:`development-environment` for both variables.

..warning::
    If some of the environment variables are not configured, the docker compose command will fail with erro message like this: error while interpolating services.backend.environment.EXTERNAL_BASE_URL: required variable EXTERNAL_BASE_URL is missing a value: Please configure EXTERNAL_BASE_URL in the .env file.

2. Start MrMap
==============

Open a terminal and change working directory to the path you unzipped the project to. You can start all configured services with the command ``docker compose -f docker-compose.yml up --build frontend``. After that, MrMap should be reachable under http://localhost

That command is the deployment contract, and it is what this file documents: every service of ``docker-compose.yml`` starts, including the log store, its dashboard and the two operator UIs. A host which is short of memory instead of disk can leave that tier out - see :ref:`compose-profiles` for the opt-in ``docker-compose.lightweight.yml``, which services belong to which tier and what stops working when a tier is off. Nothing about the command above changes by adding that file, and nothing about it works without adding that file.


Docker health reporting
=======================

The status API reads container lifecycle and healthcheck results from Docker.
It does not run probes, maintain a background thread, or retrieve periodic tasks.
Periodic tasks remain available through their existing JSON:API resource.

The private ``docker-api`` proxy permits only GET requests to container list and
inspect endpoints. Only the proxy mounts the Docker socket; no proxy port is
published on the host. The backend connects over the internal ``docker-status``
network. Container inspection includes configuration metadata, so keep access to
this network restricted to the backend. The read-only socket mount itself is
not the authorization boundary: the proxy's method/path allowlist is.

Compose passes its project name to the backend as ``SYSTEM_STATUS_DOCKER_PROJECT``.
Containers are selected by Compose project/service labels, including stopped
containers and worker replicas, excluding one-off commands. Each worker uses
its unique container hostname and checks only its own Celery node. PostgreSQL
uses ``pg_isready`` and Redis uses an authenticated ``PING`` (#1473). Beat writes a local heartbeat after
successful scheduler iterations; its Docker healthcheck checks the file's age.

Recreate the backend, database, Redis, worker, and Beat containers to apply the
healthchecks and networking. Start ``docker-api`` before the backend. Recreating
workers or the database should be scheduled around active work; no schema
migration is required. Containers not yet recreated may show unknown health.

Missing containers or healthchecks report unknown; exited containers report
down; unhealthy or partially failed replicas report degraded. Docker API failure
reports unknown. Detection latency follows healthcheck intervals and retries;
a reported healthy container does not prove task execution succeeded.


Surviving a host reboot
=======================

Every service of ``docker-compose.yml`` declares ``restart: unless-stopped``, so
after a host reboot the docker engine starts the whole stack again by itself;
``docker compose up -d`` only has to converge it. Convergence is real, not a
race: after an unclean shutdown Postgres replays its write-ahead log before it
serves queries, which on a busy instance can take minutes, and during that
window the postmaster already listens on its port but refuses every connection.
The backend, worker and Beat containers therefore probe the database with
``pg_isready`` in their entrypoint (``backend/.bash_scripts/wait_db.sh``) - "up"
means "accepting connections", not "port open" - and the backend additionally
retries ``manage.py migrate``, the true readiness test, a bounded number of
times before exiting. The ``backend`` and Celery services gate on the
``postgis`` (``pg_isready``) and ``redis`` healthchecks via ``depends_on``, so a
plain ``docker compose up -d`` orders the stack as well.

``unless-stopped`` deliberately and not ``always``: a stack an operator stopped
with ``docker compose stop`` or ``down`` stays stopped across reboots, while
``always`` would bring it back against that decision. One-off containers started
with ``docker compose run`` never inherit a service's restart policy and never
come back on boot.

The wait and retry budgets are configurable (``WAIT_DB_ATTEMPTS``,
``WAIT_DB_DELAY``, ``MIGRATE_ATTEMPTS``, ``MIGRATE_RETRY_DELAY``); a container
that exhausts them exits non-zero and the restart policy tries the whole
sequence again.


Central log aggregation
=======================

MrMap emits RFC 5424 syslog records (records carrying detail include a
structured-data pointer to the per-request JSON dump under the media root).
VictoriaLogs is
the central log store: it receives that stream through its native syslog
receiver, parses the structured-data parameters (``metaSDID@Details.json``
etc.) into queryable fields and keeps 14 days of logs (``-retentionPeriod``).
VictoriaLogs publishes no HTTP port; only its loopback UDP port
(``127.0.0.1:5514/udp``) is exposed so that Docker's own ``syslog`` log-driver
can ship container stdout/stderr into it — add the same ``logging:`` block as
``postgis`` to any service, e.g. to get Postgres ``LOG: duration:`` statements
into the same store.

Grafana is the single authenticated web entry point, published under
``/grafana/``. It ships with the VictoriaLogs datasource and two dashboards
pre-provisioned from ``docker/grafana/``: "MrMap syslog streams" (log volume
by level, Postgres-side slow statements) and "MrMap HTTP latency" (request
rate, 5xx rate, p50/p95/p99 and the slow count strictly above 0.4 s); login
with ``GRAFANA_ADMIN_USER`` / ``GRAFANA_ADMIN_PASSWORD``.

* ``MRMAP_SYSLOG_HOST`` / ``MRMAP_SYSLOG_PORT`` point the backend syslog
  handler at any RFC 5424 receiver; the default is ``victoria-logs:5514``,
  the compose service. A receiver which does not resolve is not swallowed:
  the backend logs the documented fallback line and warns with it, naming the
  address it could not reach, so "no store asked for" and "store lost" can be
  told apart (:ref:`compose-profiles`).
* Slow HTTP requests are read on the "MrMap HTTP latency" dashboard, not from
  a log threshold: the ``MRMAP_SLOW_REQUEST_THRESHOLD_MS`` knob and the
  middleware which answered it were retired by #1782, and the histogram which
  replaced them counts every request strictly above 0.4 s. It is written by
  the optional OpenTelemetry path, so the panels only carry data when the
  deployment sets ``MRMAP_OTEL_ENABLED`` (see
  :doc:`../development/observability-integration` for the switch and the store
  profiles); an empty panel is missing telemetry, not a healthy deployment.
  Traces arrive at the 0.01 sampler rate, so an individual slow request is
  not individually evidenced by a trace - the dashboard shows the aggregate.
  ``Slow Request Detected`` records from before the retirement stay
  searchable in VictoriaLogs until its retention passes, and rolling back to
  the previous release brings the middleware back with them.
* To enable Postgres slow statement logging, run (hot, no restart):
  ``ALTER SYSTEM SET log_min_duration_statement = '400ms'; SELECT pg_reload_conf();``

Only records which carry verbose detail — records logged with an
exception, and warnings which pass structured data — leave those details as a JSON
file in ``<MEDIA_ROOT>/logs``; the syslog line of such a record carries the pointer
to the file, while an ordinary record is answered by its syslog line alone (#1033).
Nothing deleted the dumps while the formatter wrote one for every record, so a
deployment which ran for a few weeks held a few hundred thousand of them (#888).
The periodic task ``system.tasks.delete_old_slow_request_dumps`` takes them back:
it is created on migrate, beat hands it over hourly, and it deletes the dumps which
are older than ``MRMAP_SLOW_REQUEST_DUMP_RETENTION_DAYS`` days (default 14, the
retention of VictoriaLogs above) as well as everything beyond
``MRMAP_SLOW_REQUEST_DUMP_MAX_FILES`` dumps (default 0, which answers no limit and
leaves the age bound alone). It keeps sweeping the dumps the retired middleware
wrote until their retention passes. A dump which is gone costs the per-request SQL detail of
that one request; the syslog line which pointed at it stays in the log store for its
whole retention. ``MRMAP_SLOW_REQUEST_DUMP_RETENTION_DAYS=0`` keeps the dumps until
the cap is reached or until somebody reads them.

Those dumps carry complete SQL statements, the internal host names which answered the
request and its metadata, and only the syslog line points at them — no screen of
MrMap does. They are therefore not served over the media route: ``/media/logs/`` is
answered with 404 by the nginx of the stack (``docker/nginx/mrmap.conf``) and by the
backend itself for every origin it is reached from, so a deployment which serves the
backend without that nginx is not more open than one which serves it with it. Recreate
the ``frontend`` service, which runs that nginx, to apply the location. Read the dumps
on the filesystem of the backend, for as long as the task above keeps them:

.. code-block:: console

    docker compose exec backend ls /var/mrmap/backend/media/logs

Errors of the user's browser take the same route through the ``frontend``
service, which carries that ``logging:`` block as well: its access log and
error log are in the store too. The image injects ``error-beacon.js`` into the
built ``index.html`` before the app bundle, and that script reports uncaught
exceptions, unhandled promise rejections and failed resource loads to
``/api/system/error``. Nginx answers that url itself: the fields of a report
travel in the query string, so nginx has them at log time without ever reading
a request body, and one accepted report is one line of
``/var/log/nginx/frontend-error.log``, which is symlinked to stdout like the
``access.log`` of the image. The backend has no such endpoint, so a request
which reaches it without nginx is answered 404.

Such a line names the ``source`` (``error``, ``rejection`` or ``resource``),
the ``msg``, the ``url`` of the script which failed, the ``page`` the user was
on, the ``stack``, the ``ua``, the ``ip`` of the client and the ``answered``
status; every value is percent encoded as it arrived. To count them per
deployment:

.. code-block:: console

    "Frontend Error" | extract "source=\"<source>\"" | stats by (source) count() as n

Failing api calls are not reported from the browser: the access log of this
very nginx already knows the status code of every call, and a browser report
would have the beacon post at exactly the api that is down.

What one address may write is bounded. ``limit_req`` takes five reports a
second with a burst of 50 and answers 429 beyond that, and only an accepted
report with a message of its own writes a line — a probe, a GET and anything
over the limit stay silent. The refused attempts are still readable in the
nginx error log ("limiting requests"), which travels with the same block. One
report is one request line, so nginx refuses one above its 8k with a 414; the
beacon keeps itself below that, deduplicates identical reports for 30 seconds
and caps a page load at 20 reports.

Script, location and log driver come with the image of the ``frontend`` service,
so that container has to be recreated to apply them; a plain
``docker compose up -d --build frontend`` does exactly that — the app it then
serves is the content of the new image. What an upgrade does with the static
assets of a deployment in general, and the one-time cleanup an older one still
has to do, is :ref:`its own section <installation-static-assets>` below.

Reporting lives in nginx, so it exists where the built app is served behind it:
the development server of the frontend (``npm run dev``) answers without nginx
and reports nothing.

.. _installation-static-assets:

Static assets and upgrades
==========================

Static assets are build artifacts and live in the images, not in volumes. The
image of the ``frontend`` service carries the built SPA under
``/var/www/mrmap/frontend`` and the ``collectstatic`` output of the backend
under ``/var/www/mrmap/backend``, and its nginx serves both from the image. An
``docker compose up -d --build`` after an upgrade therefore always serves the
new version's statics, and files of old builds (``index-<old hash>.js`` and
every chunk nobody references) leave with the image that built them instead of
accumulating in a volume. Note that the ``collectstatic`` output travels in
the ``frontend`` image (see ``docker/nginx/nginx.Dockerfile``), so an upgrade
of the backend's statics builds that image too — a plain
``docker compose up -d --build`` covers every service with a ``build:``
section.

The API address is **not** build content. The SPA asks the origin the browser
used to open the page for ``/api``, ``/ws`` and ``/mrmap-proxy``, and the nginx
of the ``frontend`` service proxies exactly those paths to the backend — so
``EXTERNAL_BASE_URL``, ``EXTERNAL_PORT`` and ``EXTERNAL_SCHEME`` decide which
name the edge answers, never which name the bundle calls (issue ``#1873``). An
instance is therefore reachable under any name the edge accepts — the value of
``EXTERNAL_BASE_URL``, ``localhost``, a loopback address, a LAN address — with
one build; which names are accepted at all is the ``DJANGO_ALLOWED_HOSTS``
question of the section above. Nothing has to be rebuilt after editing the
three variables, and the ``frontend`` image needs no build argument to be
portable.

The image still accepts ``VITE_API_BASE_URL``, ``VITE_API_PORT`` and
``VITE_API_SCHEMA`` as an explicit override for a topology whose API really is
on another origin than the page; nothing of the shipped stack passes them, and
doing so pins the instance to that one hostname again, because the CSP
``connect-src 'self'`` of the edge is evaluated against the URL in the
browser's address bar. ``frontend/.env.development`` uses the override for the
dev server of ``npm run dev``, which proxies nothing.

Deployments created before issue ``#922`` are the exception, and they need one
manual step, once. Their compose file kept the two statics in the named
volumes ``frontend-static`` and ``backend-static``, and Docker fills a named
volume from the image only while it is still empty: such a volume shadows the
new image's content and keeps serving the previous version's assets however
often the container is recreated. Upgrade to the current compose file first —
it no longer mounts those volumes — which recreates the containers onto the
image content; the two volumes then hold nothing but the debris of old
versions (``docker volume ls`` names them after the project, ``<project>``
below is that prefix):

.. code-block:: console

    docker compose up -d --build
    docker volume rm <project>_frontend-static <project>_backend-static

Remove exactly these two volumes; the database, media, log and celery volumes
carry state and survive upgrades.

Database tuning
===============

The reference deployment ships Postgres with Just-in-Time compilation switched
off (``command: ["postgres", "-c", "jit=off"]`` on the ``postgis`` service), so a
fresh ``docker compose up`` is fast without any manual step.

The service-list endpoints (for example ``GET /api/registry/csw``) are answered by
one annotated query carrying correlated sub-selects (alert flags and the
monitoring/update state of every service). Its planner cost is far above
Postgres' default ``jit_above_cost = 100000``, so the stock image JIT-compiles that
plan on *every* request. These are one-shot OLTP queries whose plan is never reused,
so the compile time is pure overhead and has no chance to amortize: measured on the
reference stack the query dropped from ``721 ms`` to ``363 ms`` once JIT was off
(``EXPLAIN ANALYZE`` loses its ``JIT:`` section entirely, issue ``#871``).

The coverage of a service and the number of records a harvesting pulled for it are
deliberately *not* part of that statement. They are answered once per page, by one
grouped statement per source over the identifiers of the page, and only to a request
which names them in its sparse fieldset (``fields[CatalogueService]``) - or, for the
counters of a catalogue, to its detail endpoint. A list which names none of them
reads none of the rows behind them, so its cost no longer grows with the harvest
volume of the rows it happens to show (issue ``#1826``).

Nothing in mrmap loses a JIT speed-up by this: the genuinely heavy reads -- the
harvest day statistics and the ``tsvector`` search -- plan at a few thousand cost,
well under ``jit_above_cost``, so they were never JIT-compiled in the first place.
A raised ``jit_above_cost`` was rejected as brittle: the plan of a list whose
aggregates are annotated is not stable, so it would cross any fixed threshold again.

The setting is passed to the server process, not with ``ALTER SYSTEM`` (which would
write into the shared data directory and leak into the test databases). It therefore
applies to every database on that server. A deployment that wants JIT back removes
the ``command:`` line or raises ``jit_above_cost`` instead.

