.. _observability-integration:

========================================
OpenTelemetry integration (HTTP, Celery)
========================================

The operator contract of the **optional** technical telemetry of #1779, the one
application issue of epic #1775 which ships code. It says what the single switch
does, which environment variables a deployment may set, which processes export,
what leaves the process and what never does. The decision behind it is the
maintainer scope revision of
:doc:`ADR-0003 <../design/decisions/ADR-0003-low-overhead-observability>`;
what MrMap already measures, and what stays authoritative, is
:doc:`observability-inventory`.

The whole integration is one module - ``backend/system/telemetry.py`` - plus the
four entry points named below. It is additive technical telemetry: the
per-attempt Celery collector of :doc:`celery-capacity-telemetry`, the task
profiling, the slow request dumps of ``system.logging``, the worker healthcheck
and the console logging are untouched and stay authoritative. Nothing here
migrates, replaces or shadows them.

The one switch
==============

``MRMAP_OTEL_ENABLED`` (``1``, ``true``, ``yes`` or ``on``, case insensitive)
turns the integration on for a process. **Unset means off**, and off is the
shipped shape: the initialization function returns before it imports
``opentelemetry``, so a disabled deployment patches no library, creates no
provider, starts no exporter thread, resolves no name and opens no socket. The
packages ship installed (``backend/.requirements/observability.txt``) precisely so
that the switch is an operator decision and not a rebuild of the image.

Enabling it is a restart, not a migration: no database write, no schedule change,
no route, and no existing setting is read or rewritten.

A failed start never fails the process. A missing package, a missing endpoint, a
malformed value or a constructor which raises leaves telemetry off in that process
with one logged error - the missing packages are named, anything else is logged
with its traceback. What such a start leaves behind is bounded by the SDK, not by
this integration: both providers are constructed completely before either becomes a
process global, so a failure up to that point installs nothing at all and a later
call may try again. A failure after the two ``set_*`` calls of the SDK drains both
providers and undoes the instrumentor patching again, so no half pipeline and no
orphaned exporter thread is left behind - but those setters are write-once and the
integration never resets their private state, so the drained providers stay as this
process' globals. Such a start is therefore marked and *not* retried in the same
process, where a second attempt would only build a provider set nothing would use:
the process runs without telemetry until it is restarted.

A deployment enables it with the values ADR-0003 proposes as a *starting
hypothesis* - they are a starting point, not measured tuning:

.. code-block:: ini

   # .env of the deployment
   MRMAP_OTEL_ENABLED=true
   OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://victoria-traces:10428/insert/opentelemetry/v1/traces
   OTEL_EXPORTER_OTLP_METRICS_ENDPOINT=http://victoria-metrics:8428/opentelemetry/v1/metrics
   OTEL_TRACES_SAMPLER_ARG=0.01
   OTEL_BSP_MAX_QUEUE_SIZE=512
   OTEL_BSP_MAX_EXPORT_BATCH_SIZE=128
   OTEL_BSP_SCHEDULE_DELAY=5000
   OTEL_METRIC_EXPORT_INTERVAL=30000
   OTEL_EXPORTER_OTLP_TIMEOUT=1
   OTEL_SEMCONV_STABILITY_OPT_IN=http
   OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=CUMULATIVE

The stores behind those two endpoints are the optional ``victoria-metrics`` and
``victoria-traces`` services of #1778 (see :doc:`compose-profiles`). They publish
no host port, and MrMap neither starts nor requires them: with a store down, the
exporters fail on their own bounded schedule and nothing else changes - HTTP still
answers, tasks still run and are acknowledged, and job state is unaffected. There
is no disk spool and no database fallback. If telemetry cannot be exported,
coverage is simply unknown, and an absent series is never a healthy zero.

What runs where
===============

One provider set per serving process, installed in the process which does the
work, because the batch span processor and the periodic metric reader each own a
thread and a thread does not survive a fork.

.. list-table::
   :header-rows: 1
   :widths: 24 30 46

   * - Process
     - Entry point
     - Installs
   * - HTTP workers (gunicorn)
     - top of ``MrMap/wsgi.py``, before ``get_wsgi_application()``
     - Django server instrumentation (middleware, spans and HTTP server
       metrics) and the Celery *producer* instrumentation, so a task published
       from a request carries the trace
   * - Celery worker children
     - ``worker_process_init`` / ``worker_process_shutdown`` of ``MrMap/celery.py``
     - the Celery instrumentor, whose signals open the child span of the task;
       also the drain on a clean stop
   * - Beat scheduler
     - ``beat_init`` of ``MrMap/celery.py``
     - the Celery *producer* instrumentation, so a scheduled task carries the
       trace from the schedule to the worker. There is no shutdown hook and none
       is needed: Celery sends no shutdown signal at the end of
       ``celery.beat.Service.start`` (5.7 has no ``beat_shutdown``, and
       ``worker_shutdown`` belongs to the worker alone), so Beat drains through
       the ``atexit`` handler the SDK registers for both providers by default.
       ``celery.apps.beat`` turns SIGTERM - the stop signal Compose sends - into
       ``SystemExit`` out of that tick loop, so the interpreter does exit
       normally and the handler does run.
   * - websocket server (uvicorn/ASGI)
     - none
     - nothing: it answers only ``/ws/``, whose tracing is deferred, and HTTP
       answers go to the WSGI server alone - so no request is ever instrumented
       twice

Two consequences of that shape are worth knowing before tuning anything:

*No preloading of a telemetry-enabled web tier.* ``GUNICORN_PRELOAD`` is refused
by ``backend/.bash_scripts/process_defaults.sh`` while ``MRMAP_OTEL_ENABLED`` is
on, because a master which imports ``MrMap.wsgi`` would create the exporter
threads and hand its children a pipeline none of them can drive. The default
(shipped, preload off) is unaffected, and so is every deployment which leaves the
telemetry switch off.

*The web tier and Beat publish, the worker consumes.* The three processes each
own their own export pipeline, so the worker child never buffers spans on behalf
of a master it does not share a thread with.

Supported settings
==================

The SDK reads all of these itself. ``docker-compose.yml`` passes them through for
``backend``, ``celery-worker`` and ``celery-beat`` from the deployment's ``.env``;
a name which stays unset stays unset inside the container, so the SDK keeps its
own default. Defaults below are those of the pinned release, not of MrMap.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Variable
     - Effect, and the default of the pinned SDK (1.45.2 / contrib 0.66b2)
   * - ``MRMAP_OTEL_ENABLED``
     - The only MrMap-specific name. Off unless one of ``1/true/yes/on``.
   * - ``OTEL_EXPORTER_OTLP_TRACES_ENDPOINT``,
       ``OTEL_EXPORTER_OTLP_METRICS_ENDPOINT``
     - The complete URLs of the two stores. A signal without one of them is not
       exported at all: if either is missing, the process logs an error and
       telemetry stays off, rather than exporting half a picture. There is no
       third endpoint - OTLP logs are deferred.
   * - ``OTEL_TRACES_SAMPLER_ARG``
     - The rate of the parent-based head sampler; ``0.01`` is the shipped
       starting value. The sampler itself is fixed by the integration and
       ``OTEL_TRACES_SAMPLER`` is deliberately not passed through: a deployment
       which could select ``always_on`` could select 100 % of its public traffic.
   * - ``OTEL_SERVICE_NAME``
     - The one operator input the resource takes. The integration supplies
       ``service.name`` itself (``mrmap-http`` / ``mrmap-worker`` / ``mrmap-beat``)
       and an explicit ``OTEL_SERVICE_NAME`` wins over the role name, which is what
       a fleet that prefers one name has to set. That name is operator content of
       this process' own environment, and that is its trust boundary: the same
       environment chooses the two endpoints and the sampler's rate, and no caller
       of the application can write to it. ``OTEL_RESOURCE_ATTRIBUTES`` is
       deliberately *not* read and no detector runs at all — the resource is
       written attribute by attribute, so neither a ``host.*``, ``process.*`` or
       ``os.*`` of a detector nor an attribute which would override the SDK
       metadata can reach a store. What leaves is exactly six names:
       ``service.name``, ``service.instance.id``, ``service.version`` (the generated
       projection of the root ``VERSION`` file, #1579) and the three
       ``telemetry.sdk.*`` of the installed SDK. ``service.instance.id`` is never
       taken from the environment but generated fresh per process (a UUID4, the
       native shape of the SDK's own detector): it is what keeps the cumulative
       streams of the several workers of one deployment apart at the store (#1778
       reads it), and one constant shared through a fleet-wide variable — or a
       provider built before a fork — would silently merge them.
   * - ``OTEL_BSP_MAX_QUEUE_SIZE``, ``OTEL_BSP_MAX_EXPORT_BATCH_SIZE``,
       ``OTEL_BSP_SCHEDULE_DELAY``
     - The bounds of the batch span processor: 2048, 512 and 5000 ms by default,
       of which the ADR proposes 512 / 128 / 5000 as a starting point.
   * - ``OTEL_METRIC_EXPORT_INTERVAL``
     - The interval of the single periodic metric reader; 60000 ms by default,
       30000 proposed.
   * - ``OTEL_EXPORTER_OTLP_TIMEOUT``
     - The timeout of one OTLP/HTTP request, in **seconds** - 10 by default, and
       the ``1`` of the sketch above is one second. The unit is worth stating
       because the batch and reader bounds around it are in milliseconds.
   * - ``OTEL_SEMCONV_STABILITY_OPT_IN``
     - ``http`` selects the stable HTTP semantic conventions, i.e.
       ``http.server.request.duration`` in seconds and the ``http.*`` /
       ``url.*`` attribute names the privacy list below is written against.
       Unset, the instrumentor records the deprecated ``http.server.duration`` in
       milliseconds instead.
   * - ``OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE``
     - ``CUMULATIVE``, which is also the SDK default, so that the restart of one
       worker does not read as a counter reset of the whole fleet.
   * - ``OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT``,
       ``OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT``,
       ``OTEL_SPAN_EVENT_COUNT_LIMIT``, ``OTEL_SPAN_LINK_COUNT_LIMIT``
     - The span budget of the ADR, 128 / unlimited / 128 / 128 by default. The SDK
       applies these while the request or task records, i.e. *before* the privacy
       adapter of the exporter filters; they bound the work the instrumentors do,
       and exception text is dropped outright rather than truncated.
   * - ``OTEL_PYTHON_DJANGO_EXCLUDED_URLS``
     - The URLs the HTTP instrumentation stays out of, read by the upstream
       Django instrumentor itself: a comma-separated list of regular expressions
       matched (as a search) against the absolute URL of the request. Unset,
       nothing is excluded; the reference deployment runs no HTTP healthcheck
       against the web tier, so a deployment which adds one names its probe path
       here.

What the deployment pins, rather than passes through
----------------------------------------------------

``OTEL_PROPAGATORS`` is set to ``tracecontext`` for the three exporting services.
That is a policy and not a knob, which is why it carries a value where the names
above carry none: the SDK default is ``tracecontext,baggage``, and baggage is what
would let whoever publishes a task name a key that travels to the worker and back
out through a response header. Nothing in MrMap needs it.

What leaves the process, and what never does
============================================

The pre-export boundary of ADR-0003: sensitive content may not be sent somewhere
else to be cleaned, so it is dropped in the process which produced it.

Two of the decisions below exist because the SDK cannot be configured to omit what
the two upstream instrumentors write by default, and a metric View filters *metric*
dimensions only. The single ``PrivacyFilteredSpanExporter`` of
``system/telemetry.py`` closes that gap: it is the exporter decorator the
OpenTelemetry documentation describes for this case, composing the native OTLP/HTTP
exporter and rebuilding each span through the public ``ReadableSpan`` constructor
with only what the projection can name positively. It runs on the export thread of the batch
processor rather than on the request thread, it does not queue, retry or buffer, and
it reads no state of the SDK it does not own. It is the only custom policy code in
the integration.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Part of a span
     - What leaves the process
   * - Attributes
     - A projection, not a scanner: a name survives only when
       ``system.telemetry.SAFE_ATTRIBUTES`` lists it *and* its value is a member
       of that name's closed set - ``http.request.method`` one of
       ``SAFE_HTTP_METHODS`` (exactly what the pinned instrumentor's
       ``sanitize_method`` can emit), ``http.response.status_code`` an integer
       100-599, ``celery.action`` one of ``apply_async`` / ``run``, and
       ``celery.task_name`` a name registered with the Celery app. Everything
       else is dropped without being read - the full URL and its query string,
       the client address, the user agent, the port, the negotiated protocol,
       the message and correlation identifiers of a task, the delivery
       information, the exception type, text and traceback, and
       ``celery.retry.reason``, which upstream fills with ``str()`` of the
       exception that caused the retry. Also dropped is the ``error.type`` the
       instrumentor writes next to a 5xx status: one of its two producers is
       ``wsgi``, which sets it to ``type(ex).__qualname__`` of whatever the
       application raised, so the class of an exception carrying user input
       would travel with the span. A failed request stays identifiable by its
       status code and by the name of the ``exception`` event; the class of the
       exception belongs to the log, which stays in this process. Because the
       value sets are closed, a secret cannot hide under an allowlisted name -
       a ``celery.task_name`` of ``"Bearer eyJ..."`` is simply not a registered
       task - and there is nothing here which looks for secrets.
   * - Events
     - The name only. The one event either instrumentor adds is the SDK's
       ``exception`` event, and its attributes are exactly the text and the
       traceback.
   * - Links
     - Only when every attribute of the link passes the name-and-value
       projection above *and* the linked context carries no vendor
       ``tracestate`` - the one part of a propagated context an outside caller
       fills with text of its own. Which today means none: the Celery
       instrumentor adds links solely when ``use_span_links`` is asked for, and
       it is not.
   * - Status
     - The status code; the description is dropped, because the SDK writes
       ``"<ExceptionType>: <text>"`` into it.
   * - Span name
     - Only a name the projection can verify, kept unchanged so the correlation
       the names exist for survives. A Django server span must be
       ``"<METHOD> <route>"`` with the method in the closed set and the route a
       template of *this deployment's* URLconf (the same strings
       ``request.resolver_match.route`` carries, joined the way Django's own
       resolver joins them), or the instrumentor's own ``"HTTP"`` / bare-method
       shapes; a Celery span must be ``"run/<task>"`` or ``"apply_async/<task>"``
       with the task registered with the Celery app. A prefix is not a contract:
       a raw request path, a look-alike route and the arbitrary sender string of
       an anonymous ``send_task`` are dropped with their span rather than
       matched on a prefix. Spans of any other instrumentation scope are dropped
       outright.
   * - Resource
     - Written attribute by attribute rather than filtered from what a detector
       assembled: the ``telemetry.sdk.*`` of the installed SDK, the
       ``service.version`` of the application, the role name of
       ``service.name`` (or the operator's ``OTEL_SERVICE_NAME``, the one
       environment value it takes), and a ``service.instance.id`` generated fresh
       per process - never inherited, so no shared constant can merge the
       cumulative streams of several workers. No address, container id or user
       name, because no detector runs, ``OTEL_RESOURCE_ATTRIBUTES`` is not read
       and no other name can reach a store.
   * - Metric dimensions
     - The HTTP duration histogram is projected by a native View to
       ``http.route`` and ``http.response.status_code``, with the
       explicit buckets of ``HTTP_DURATION_BOUNDARIES`` including the **0.4 s**
       boundary the slow-request comparison of #1781 reads. The choice is by
       *provenance*, because a ``View`` filters attribute keys and cannot constrain
       values: ``http.route`` is a template of the URLconf (the instrumentor
       takes it from the resolver match, never from the path) and the status code
       is the integer of the response.
       ``http.request.method`` is off the list although the semantic convention
       names it - its value is the method token of the request line, text a
       caller chooses - so is ``error.type``, the qualname of whatever the
       application raised, and so is ``url.scheme``: the instrumentor reads it
       from ``environ["wsgi.url_scheme"]``, which gunicorn overwrites with the
       ``X-Forwarded-Proto`` of a peer it trusts through ``FORWARDED_ALLOW_IPS``,
       so it is not positively server-set on the pinned release. A failed request
       stays identifiable by its status code. The projection happens before
       aggregation, which is where the memory a View saves is saved. It is also
       the only cardinality bound this integration configures: the pinned SDK caps
       each instrument at 2000 series through the ``cardinality_limits`` argument
       of ``PeriodicExportingMetricReader``, which has no environment variable, and
       a capped request-duration histogram would drop whole routes rather than one
       caller's address - so the bound comes from projecting the dimensions away,
       not from a limit which discards what is left. The legacy millisecond twin
       ``http.server.duration`` - the stream the instrumentor records when
       ``OTEL_SEMCONV_STABILITY_OPT_IN`` is not ``http`` - has a View of its own
       onto the one name of that convention the instrumentor fills with an integer
       (``http.status_code``; the whitelist of that convention also offers
       ``http.method``, ``http.url``, ``http.target``, ``http.host``,
       ``http.server_name``, ``http.scheme`` and ``net.host.port``, all of them
       caller- or host-derived text) and the same buckets scaled to milliseconds, so
       a deployment which leaves that variable
       unset neither loses its request durations nor exports a host name.

       - What may leave the process is an allowlist: the two duration histograms
         above are the only instruments either pinned instrumentor creates, and a
         catch-all ``DropAggregation`` View drops everything else before
         aggregation. ``flower.task.runtime.seconds`` of the Celery instrumentor
         and ``http.server.active_requests`` of the Django one are thereby dropped,
         together with any instrument a later release introduces. The first labels
         every observation with the task name and the **worker hostname**; the
         second is a concurrency gauge whose legacy dimensions include the caller's
         ``Host``, and no question of this deployment is answered by an
         active-request series. Neither is replaced - ``system.capacity_telemetry``
         already owns attempt, wait, retry and quality evidence authoritatively,
         and a second collector measuring the same thing differently is what a
         review is there to prevent.

       - Exemplars are off, through the native ``exemplar_filter`` of
         ``MeterProvider``. The SDK default is ``trace_based``, which stores the
         trace id and span id of a sampled request inside the metric request, so a
         duration aggregate of an *unrecorded* request would still name a trace and
         make a store query it for a span that was never exported. The correlation
         this deployment reads runs the other way - ``otel_trace_id`` of the slow
         request dump names the span whose id it carries - and no question of
         #1778 asks a histogram which trace fell into its 0.4 s bucket.

A caller cannot decide any of this either. ``docker/nginx/mrmap.conf`` answers
``Traceparent``, ``Tracestate`` and ``Baggage`` of a public request with the empty
value, so no external request can name its own trace, arrive as "sampled", or push
a baggage key onwards; the WSGI server starts a local root span and the local
sampler decides. That is the trust boundary ADR-0003 names, and the reason the
application carries no custom propagator to enforce it a second time. Internal
propagation between these processes stays intact - it is what an HTTP-triggered
task and a Beat-triggered task are correlated by.

No outbound request carries a trace header. The client-side instrumentors are not
installed at all, so nothing injects one into an OGC request, a harvest fetch or a
redirect of either.

The HTTP latency dashboard (#1781)
==================================

The metrics side of this integration becomes readable through one provisioned
Grafana dashboard: ``docker/grafana/provisioning/dashboards/jsons/mrmap_http_latency.json``,
uid ``mrmap-http-latency``, picked up by the file provider of
``docker/grafana/provisioning/dashboards/mrmap.yml`` and addressed to the
``victoriametrics`` datasource of ``docker/grafana/provisioning/datasources/vm.yml``.
That file is the only provisioning change of #1781: no custom panel backend, no
API, no alert rule - the native query support of the store answers every panel.

What it reads is the stream the live half of ``scripts/otlp_storage_smoke.py``
proves is ingested: the seconds histogram ``http.server.request.duration`` of
#1779 arrives at the OTLP receiver of VictoriaMetrics and is stored under its
Prometheus-compatible names ``http_server_request_duration_seconds_bucket``,
``_sum`` and ``_count``, with the View's two dimensions as the labels
``http_route`` and ``http_response_status_code`` and the bucket boundary as
``le``. Nothing else is queried - no method, no raw path, no user - because
the View of #1779 projects those two dimensions and nothing else.

.. list-table:: the panels and the one formula family they run
   :header-rows: 1
   :widths: 30 70

   * - Panel
     - Query, all on the histogram family, and every selector of every panel
       carries ``service_name="mrmap-http"``
   * - Request rate
     - ``sum(rate(..._count[$__rate_interval]))``
   * - Error rate (5xx)
     - the same rate under ``http_response_status_code=~"5.."``
   * - p50, p95, p99 (stats, and all three again as one timeseries)
     - ``histogram_quantile(q, sum(rate(..._bucket[$__rate_interval])) by (le))``
   * - Slow rate (> 0.4 s)
     - ``sum(rate(..._count[...])) - sum(rate(..._bucket{le="0.4"}[...]))``
   * - Slow requests in range (> 0.4 s)
     - the same subtraction over ``increase(...[$__range])``
   * - Slow rate by route (> 0.4 s)
     - the rate subtraction grouped ``by (http_route)``, as a table

The service label is a literal of the JSON rather than a dashboard variable, so
no reader can empty it into a wildcard - and it is the *default* role name.
``OTEL_SERVICE_NAME`` wins over that name, as the settings table above says, so
a deployment which names its web tier differently has to write that name into
the panels; until it does, its requests are not on this dashboard.

The slow panels carry the dashboard's one business rule: the cumulative
``le="0.4"`` bucket counts what is *at or below* 0.4 s, so the total count
minus that bucket is what is *strictly above* it. The boundary is the one the
middleware of #888 drew at 400 ms with ``request_duration_ms > threshold_ms``
until #1782 retired it, so this panel continues those records without a gap.
That equality was owed to the View of #1779, which pins ``0.4`` among the
explicit buckets precisely for this comparison; a request of exactly 0.4 s is
at-or-below on both sides.

Reading a pre-retirement ``Slow Request Detected`` record - still searchable
in VictoriaLogs until the store's retention passes - against these panels has
to know the four boundaries on which the two streams differed:

* the instrumentor inserts its own middleware at the front of ``MIDDLEWARE``
  (``OTEL_PYTHON_DJANGO_MIDDLEWARE_POSITION``, which this deployment leaves
  unset and which defaults to ``0``), so its clock runs over every other
  middleware of this project and the view. The retired middleware was the
  *last* entry of ``MIDDLEWARE``, so its clock ran over the view call alone:
  time spent outside the view was slow on the dashboard and silent in the old
  log line;
* a view which raised never reached the middleware's warning branch - it warns
  only after ``get_response`` returned - while Django turns the exception into
  a ``500`` response before the instrumentor's response phase runs, so such a
  request is counted here and was never counted there;
* both clocks stopped at the returned response object, so neither timed a
  streaming body beyond its headers. That is a limitation the two shared, not
  a difference between them;
* they were not the same clock either: the instrumentor records
  ``timeit.default_timer()`` seconds into the buckets, the middleware
  subtracted ``timezone.now()`` and kept whole milliseconds.

The histogram is not sampled: it is recorded for every request the
instrumentor sees - the 0.01 sampler rate applies to spans only - apart from
the paths an operator names in ``OTEL_PYTHON_DJANGO_EXCLUDED_URLS``. Each
expression sums over the replicas of the role, so the panels are the whole
population of the fleet, not one worker's share. This is the slow-request view
now that #1782 has retired the middleware - a readable aggregate, not the
record - and it only exists on the optional telemetry path: a deployment
which never enabled ``MRMAP_OTEL_ENABLED`` writes nothing here, which is
missing visibility rather than a healthy zero. Detail records stay with the
dumps of ``system.logging``, which the formatter still writes for records
carrying detail beyond their code position, and the periodic sweep of #888
keeps taking the historical slow-request dumps back until their retention
passes.

No-data never renders as a healthy zero, which ADR-0003 requires of any
reader of this stream: no expression calls ``vector()``, and every stat leaves
no-data as ``N/A`` rather than as a value. The error rate is the one panel
which does answer zero, and it asks twice to keep that zero honest: the 5xx
rate divided by ``(total > 0)`` - a filter which drops the division when no
request was counted at all - and, as the ``or`` alternative, that same
``(total > 0)`` multiplied by zero. Traffic without a single 5xx therefore
reads an exact 0 %, while no traffic and no telemetry leave both branches
empty and read ``N/A``. The stats are instant queries, so a writer which
stopped exporting reads ``N/A`` once the window of its own expression has
rolled past the last sample the store accepted; until then ``rate()`` answers
from the samples still inside the window, which is the store's arithmetic
rather than a dashboard which smiles.

The panels carry no trace links. Exemplars are off by design (#1779) and
traces arrive at the 0.01 sampler rate, so a link from a percentile to "the"
trace would name a coincidence. The slow-request records of the retired
middleware were no link either: they named their path, duration, status,
method and the SQL of the request, and carried no trace identifier, so the
historical streams can only be matched by route and by time rather than by an
id. The dashboard's own
text panel says both of these, so the reader learns it where they would
otherwise look for the link.

These rules are executable, not prose. The offline half of
``scripts/otlp_storage_smoke.py`` needs neither docker nor network, is run in CI
through ``scripts/check_repo_tooling.sh``, reads the committed JSON through the
provider's directory and rejects a foreign metric, a look-alike counter family,
a bare family reference (which the Prometheus-compatible API of the store does
not serve at all), a fabricated zero, a stat which renders no-data as a value,
a quantile without ``by (le)``, a slow formula without the ``le="0.4"`` term,
and a target on another datasource. Its live half does not re-check those
shapes - it runs them. It lays down a schedule it has predicted point by point
(nine cumulative points per series, fifteen seconds apart, two writers of which
one restarts inside the window, a successful and a failed series each, carrying
observations of 0.05 s, of exactly 0.4 s and of 0.9 s) under the service name
the dashboard selects, and then asks the store the committed expressions
themselves, verbatim and with their window resolved. The answers have to be the
rate of that schedule, the count of the observations strictly above the cutoff
- and not the count which would also read the ones of exactly 0.4 s as slow -
the same count over ``increase()``, the quantiles the buckets interpolate and
the failed share of the total; the restarted writer has to read as the writer it
is rather than as one whose traffic stopped, and the per-route table has to
group by the route it was exported with. Three further streams pin the empty
end of the same expressions: traffic without any 5xx answers an exact zero, a
counter which never grew answers nothing, and a service which never exported
answers nothing. ``scripts/test_otlp_storage_smoke.py`` pins that each offline
rule fires on the defect it forbids.

The live half starts containers, so it belongs inside the host-wide test lock
and it is the step which needs a docker daemon: on a runner without one it
cannot run, and the acceptance of this section is then an open item for a
maintainer machine rather than a passed check. Neither half renders the panels
in Grafana; that stays the manual look, recorded in the harness's own
``LIMITATIONS``.

::

    python3 scripts/otlp_storage_smoke.py             # offline: compose contract, payloads, dashboard rules
    flock -x /tmp/mrmap-test.lock -c \
      'python3 scripts/otlp_storage_smoke.py --live --json evidence.json'

Deferred, and what to do about it
=================================

Deliberately not in this integration, per the maintainer scope revision of
ADR-0003. Each row is a gap relative to the historical evaluation of that ADR and
to #1779, listed so that a later issue reads a decision rather than an oversight.

.. list-table::
   :header-rows: 1
   :widths: 34 28 38

   * - Deferred
     - Replaced by
     - Note
   * - SQL / database instrumentation
     - nothing
     - not installed, so it cannot be enabled by configuration alone. The SQL
       evidence of a slow request stays with the existing dumps and the task SQL
       guards - #1780 measured the parity of the HTTP signal and #1782 retired
       the legacy SQL capture rather than replacing it here.
   * - Redis instrumentation
     - nothing
     - as above; the broker and the cache stay untraced.
   * - ``requests`` / OGC client instrumentation
     - nothing
     - as above, and its absence is what proves no trace header leaves towards an
       external service.
   * - ASGI / WebSocket tracing
     - nothing
     - the uvicorn server of this deployment answers only ``/ws/``.
   * - OTLP log export
     - the console logging of ``MrMap/settings.py``
     - there is no third endpoint.
   * - Custom ``mrmap.*`` metric contract
     - the native HTTP metrics and ``system.capacity_telemetry``
     - the contract of the historical evaluation stays evaluation evidence; no
       parallel naming registry ships.
   * - Custom task metrics, drop counters, diagnostic timers
     - ``system.capacity_telemetry``, ``system.capacity_measures``
     - the authoritative collectors are kept rather than mirrored.
   * - Exporter retry wrappers, own buffering, null exporters
     - the native batch processor and OTLP/HTTP exporters
     - their queue bounds and timeout are the contract; the SDK's own diagnostics
       are the operator's diagnostics, and no hard delivery deadline is claimed
       that the SDK does not guarantee.
   * - Automatic diagnostic expiry, telemetry UI, new API or models
     - nothing
     - no new persistence, no migration, and no telemetry reader of its own.
   * - Declarative configuration (``opentelemetry.sdk._configuration``)
     - direct constructors
     - the SDK's own auto-configuration does not cover a manual setup of this
       shape, and the one variable it would have to duplicate (the sampler) is
       read directly by ``system/telemetry.py``.
   * - An optional internal Collector
     - direct OTLP export
     - it would remove no application code here, so the ADR's condition for one is
       not met. Direct export is simpler and stays within the pre-export trust
       boundary.

Verification
============

The behavioural tests are ``backend/tests/django/system/test_telemetry.py``, run
by the ordinary unit-test job; they exercise the real SDK, the real Views and the
real privacy policy against the SDK's in-memory collectors - including the
decoded OTLP request, re-parsed from the bytes the pinned encoder produced and
searched for everything the policy dropped - and they pin the deployment side
too: the ingress header stripping, the per-child Celery hooks, the refusal to
preload, the pass-through block, the absence of the caller-controlled method
flag and of the deferred instrumentors from both the pins and the configuration.

What they cannot assert from inside a test container is the shape of a real
process: one provider and one export pipeline per enabled gunicorn worker and
worker child, one server span per sampled request, the trace id of an HTTP request
really arriving on the worker child which runs its task, and behaviour while a
store is unreachable. That is the acceptance evidence of #1779 itself, measured on
the real pinned Compose stack by ``scripts/otel_runtime_smoke.py``. The overhead and
parity measurement against the authoritative collectors is the separate work of
#1780. Treat any statement about overhead, parity or store-side content here as
unmeasured until those runs report.

Runtime acceptance check
------------------------

``scripts/otel_runtime_smoke.py`` runs the committed ``docker-compose.yml`` - the
production shape: real gunicorn through ``startup.sh``, real prefork worker, real
Beat, the nginx ingress, the two stores of #1778 at their pins - in one Compose
project of its own, and asserts that list against what actually crosses the wire.
It is the same shape as ``scripts/otlp_storage_smoke.py`` and reuses that check's
OTLP reader and store pins rather than restating them. The Django and Behave
suites cannot cover this: they run inside one service and never meet gunicorn,
the prefork pool, Beat, the ingress or the two stores as peers of the application.

::

    python3 scripts/otel_runtime_smoke.py             # offline: the harness's own contract
    flock -x /tmp/mrmap-test.lock -c \
      'python3 scripts/otel_runtime_smoke.py --live --json evidence.json'

Exit 0 when every ran check passes, 1 when a check contradicts the contract, 2
when the harness itself could not run. Because ``--live`` starts containers it
belongs inside the host-wide test lock, like every other stack of this repository.

The offline half needs neither docker nor network, and CI runs it through
``scripts/check_repo_tooling.sh`` together with its own suite
``scripts/test_otel_runtime_smoke.py``. It asserts the harness's own contract, so
the live half cannot pass on a miswired harness: every ``OTEL_*`` name the live run
sets is still passed through by the ``x-otel-env`` block of the compose file, the
deployment still publishes no host port for ``backend`` and still answers the three
trace-context headers of a public request with the empty value, the stores are the
#1778 pins, and the canary scan, the forged-trace scan and the histogram reader
answer correctly on synthetic payloads - including the failures, so a projection
regression reads as a failed check here rather than as a green stack run.

The live half starts one disposable project (its own name, its own network and
volumes, removed when it finishes) and walks six phases, each asserting its slice:

* **off** - with ``MRMAP_OTEL_ENABLED`` unset the stack serves HTTP and runs a
  task, the authoritative attempt collector of ``capacity_telemetry`` still records
  it, and the sink captures no OTLP request at all: no provider, no thread.
* **on, sampled** - two gunicorn workers, two prefork children and Beat. Exactly
  one provider set per process and no second installation attempt, one server span
  per sampled request and no trace carrying two of them, the HTTP-to-broker-to-worker
  and Beat-to-worker parent/child correlation, one ``service.instance.id`` per
  process, the reviewed resource on both signals, and the canary battery (an
  unknown method token, a raw path, a query, a header, baggage, a forged
  ``traceparent`` and ``tracestate``) searched for in the bytes the pinned encoder
  produced - nothing of it may leave the process.
* **on, unsampled** - rate 0: no spans, yet every request still lands in the one
  duration histogram with the 0.4 s bucket of ADR-0003, the safe dimensions and no
  exemplars.
* **outage** - both stores stopped: HTTP answers, tasks run, the job state
  advances, the exporter's failure lands in the application log rather than being
  silent, and a restart resumes the export.
* **malformed configuration** - a missing endpoint leaves telemetry off with the
  documented error and exports nothing rather than half a picture; a garbage
  sampler rate falls back to the shipped rate and says so; ``OTEL_SERVICE_NAME`` is
  honoured as the operator content it is.
* **shutdown** - with the batch schedule stretched past the observation window, a
  finished task's span is absent until the graceful ``stop`` of the worker flushes
  it.

The check adds exactly one container of its own, a capture-and-forward sink,
through a job-local override that exists only inside its own project: the sink
records every OTLP request the application sends and forwards it to the real
store, so one run yields both the decoded wire evidence at the ingestion boundary
and the queryable store content. The committed file declares no such service and
publishes no such port, and the offline half is what holds that line. The sink
also stands in for the external OGC server a registration fetches its capabilities
from, which is what proves the application's own outbound fetch carries no trace
context; the fetch host policy of #1474 is granted exactly the project's own
subnet, for that run only.

What the run does not claim is written into the ``--json`` evidence as
``limitations`` rather than left implicit, next to the revision it ran on, the
commands, the checks and the measurements.

No authorized run of that stack has been possible on the runners available so
far, so the runtime gate is **not yet passed**: what exists is a command and its
evidence format, not a green check. The job below is therefore proposed rather
than added - a job which starts a stack is admitted to the runners by a person,
per "Resource ownership before starting another stack" in ``AGENTS.md``. Its
single command is the one above, so the workflow cannot drift from the check.

.. code-block:: yaml

    # proposed: .github/workflows/otel-runtime-acceptance.yml (#1779)
    name: OTel runtime acceptance
    on:
      workflow_dispatch:
      pull_request:
        branches: [master, develop, 'epic/**']
        types: [opened, synchronize, reopened]
        paths:
          - 'backend/system/telemetry.py'
          - 'backend/MrMap/wsgi.py'
          - 'backend/MrMap/celery.py'
          - 'backend/.requirements/observability.txt'
          - 'docker-compose.yml'
          - 'docker/nginx/mrmap.conf'
          - 'scripts/otel_runtime_smoke.py'
          - 'scripts/otlp_storage_smoke.py'
          - '.github/workflows/otel-runtime-acceptance.yml'

    concurrency:
      group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}
      cancel-in-progress: true

    permissions:
      contents: read

    # the same disposable values the QA workflow commits to; no deployment secret
    env:
      EXTERNAL_BASE_URL: localhost
      EXTERNAL_SCHEME: http
      DB_USER: mrmap
      DB_PASSWORD: mrmap-ci-password
      DJANGO_ADMIN_USER: mrmap
      DJANGO_ADMIN_PASSWORD: mrmap
      DJANGO_SECRET_KEY: mrmap-ci-secret-key-for-disposable-test-containers
      REDIS_PASSWORD: mrmap-ci-redis-password
      GRAFANA_ADMIN_USER: admin
      GRAFANA_ADMIN_PASSWORD: mrmap-ci-password
      PGADMIN_USER: admin@example.com
      PGADMIN_PASSWORD: mrmap-ci-password

    jobs:
      otel-runtime:
        name: otel-runtime-acceptance
        runs-on: ubuntu-latest
        timeout-minutes: 45
        steps:
          - uses: actions/checkout@v7

          - name: offline half (the harness's own contract)
            run: python3 scripts/otel_runtime_smoke.py

          - name: live half (one disposable project, pinned images)
            # the host-wide test lock, as for every other stack-starting job
            run: |
              flock -x /tmp/mrmap-test.lock -c \
                'python3 scripts/otel_runtime_smoke.py --live --json otel-runtime-evidence.json'

          - name: upload the evidence
            if: always()
            uses: actions/upload-artifact@v4
            with:
              name: otel-runtime-evidence
              path: otel-runtime-evidence.json

There is no second probe script: what a probe once collected is asserted by the
focused decoded-payload tests of ``backend/tests/django/system/test_telemetry.py``
and by this stack run, not by a parallel harness.

Integration verification (#1780)
--------------------------------

``scripts/otel_integration_verification.py`` verifies the integration around those
checks without reinventing any of them: it inherits the matched protocol, budgets
and arm content of the #1777 record, defines the off, enabled, unavailable and
legacy arms as phases and environment of ``scripts/otel_runtime_smoke.py``, reuses
the privacy proofs of #1779 by name, scans the hot path of ``system/telemetry.py``
and the install points for synchronous work, and answers the safe default against
the shipped module. It runs no load and measures nothing itself; the matched
off/enabled comparison and the live halves belong to an admitted uncontended host
and to the commands above. Its offline half runs in CI through
``scripts/check_repo_tooling.sh`` with its own suite
``scripts/test_otel_verification_1780.py``, and
``docs/source/development/evidence/observability-1780-verification.json`` records
what has and has not been verified on the revision it was written on.
