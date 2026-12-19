"""The optional OpenTelemetry integration of the serving processes (#1779).

MrMap keeps its authoritative operational evidence where it always was: the
per-attempt collector of ``system.capacity_telemetry``, the task profiling, the
slow request dumps, the worker healthcheck and the console logging. What this
module adds on top is the technical half of the picture, and it adds it by
delegating: the official Python SDK supplies the providers, the batch span
processor, the periodic metric reader, the sampler, the Views and the OTLP/HTTP
exporters, and the upstream Django and Celery instrumentors supply the spans and
the HTTP server metrics. Nothing below reimplements, subclasses or wraps those,
and nothing below parses a configuration the SDK does not read itself.

*Configuration before code.* Everything an operator may decide is a standard
``OTEL_*`` variable which the pinned SDK reads on its own: the two endpoints, the
sampler's rate, the queue bounds of the batch processor, the interval of the
metric reader, the export timeout, the temporality and the span limits.
:func:`setup_telemetry` resolves exactly one variable by hand -- the sampler's
rate, because a manually constructed ``TracerProvider`` only consults the
environment when the argument is omitted, and its fallback there is
``AlwaysOnSampler``. There is no configuration parser here, and the declarative
config of ``opentelemetry.sdk._configuration`` is the extra feature this
integration deliberately does not use.

*One switch, off by default.* With ``MRMAP_OTEL_ENABLED`` unset the function
returns before its first ``opentelemetry`` import: no library is patched, no
provider is created, no exporter thread is started, no name is resolved and no
socket is opened.

*Nothing leaves that the policy cannot name positively.* What the SDK cannot be
configured to omit is the *content* the two instrumentors write by default: the
full URL with its query string, the client address, the task identifiers, and on
a failure the exception text with its traceback. :class:`PrivacyFilteredSpanExporter`
is the one small adapter which closes that gap -- the exporter decorator of the
SDK's own documentation, composing the native exporter and rebuilding every span
through the public ``ReadableSpan`` constructor. It keeps no content on trust: a
span name survives only in one of the shapes the two reviewed instrumentors
produce *and* with a route of this deployment's URLconf or a task of the Celery
registry; an attribute value survives only as a member of a closed value set; the
resource is written from constants -- the version of the application and of the
SDK, the fixed identity the SDK reports for itself and a process-owned instance
id. It is a projection onto verified names, not a scanner for bad
content: whatever the policy cannot positively describe is dropped rather than
examined. The table of what survives is in
``docs/source/development/observability-integration.rst``.

*Failure never reaches the process.* A missing package, an exporter constructor
which raises or a malformed value leaves telemetry off with one logged error.
Both providers are built completely before either becomes a process global, and a
failure after that point drains them and undoes the instrumentor patching; what it
cannot do is undo the SDK's write-once globals, which is why such a start marks
this process and is not retried (see :func:`setup_telemetry`).
"""

import logging
import os
import uuid

logger = logging.getLogger(__name__)

#: The single MrMap-specific setting. Off unless it says otherwise.
ENABLE_ENV_VAR = "MRMAP_OTEL_ENABLED"

#: The one variable resolved by hand, for the reason named on :func:`_sampler`.
#: ``OTEL_TRACES_SAMPLER`` is deliberately *not* passed through by
#: ``docker-compose.yml``: a name which could select ``always_on`` could select
#: all of the public traffic.
SAMPLER_ARG_ENV_VAR = "OTEL_TRACES_SAMPLER_ARG"

#: The starting rate ADR-0003 proposes. A starting hypothesis, not a measured
#: tuning value.
DEFAULT_SAMPLE_RATE = 0.01

#: The one operator input the resource takes. It is the operator's own lever over
#: the identity of their telemetry, and its trust boundary is the deployment's
#: environment -- the same environment which decides the two endpoints and the
#: sampler's rate, and which no caller of the application can write to.
SERVICE_NAME_ENV_VAR = "OTEL_SERVICE_NAME"

#: The attribute which carries the status code of a response. Three parts of the
#: projection name it -- the keep-list below, the View of the request-duration
#: histogram and the value check of :func:`_is_safe_attribute` -- and one constant
#: keeps the three from drifting apart.
HTTP_STATUS_CODE_ATTRIBUTE = "http.response.status_code"

#: The attribute names which may leave this process, whatever instrumentor wrote
#: them. A keep-list, because the SDK has no switch which omits what the upstream
#: instrumentors collect: ``url.full`` and ``url.query`` carry the query string,
#: ``client.address`` / ``server.port`` / ``user_agent.original`` identify the
#: caller, the ``messaging.*`` and remaining ``celery.*`` names carry task
#: identifiers and delivery information, and ``exception.*`` plus
#: ``celery.retry.reason`` carry exception text. ``error.type`` is absent although
#: the Django instrumentor writes it next to every 5xx: one of its two producers
#: fills it with ``type(ex).__qualname__`` of whatever the application raised.
#: What the policy cannot name, it drops -- so an instrumentor of a later release
#: cannot widen what is exported by adding a name of its own.
SAFE_ATTRIBUTES = (
    "http.request.method", HTTP_STATUS_CODE_ATTRIBUTE,
    "celery.action", "celery.task_name",
)

#: The closed value set of ``http.request.method`` and of the method part of a
#: Django span name: exactly what ``opentelemetry.util.http.sanitize_method`` of
#: the pinned release can emit (its ``_OTHER`` branch produces the constant
#: ``"HTTP"`` below). The one variable which would make the instrumentor pass an
#: arbitrary method through,
#: ``OTEL_PYTHON_INSTRUMENTATION_HTTP_CAPTURE_ALL_METHODS``, is not set by the
#: deployment and is asserted absent from it. The request line of a caller is not
#: a contract; membership in this tuple is.
SAFE_HTTP_METHODS = (
    "CONNECT", "DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT",
    "TRACE", "QUERY",
)

#: The closed value set of ``celery.action`` and the two span-name shapes of the
#: pinned Celery instrumentor. A prefix alone proves nothing: the task name behind
#: it is verified against the registry (:func:`_registered_task_names`), because
#: ``apply_async/<name>`` of an anonymous ``send_task`` carries whatever string the
#: publisher chose.
SAFE_CELERY_ACTIONS = ("apply_async", "run")
CELERY_SPAN_NAME_PREFIXES = ("apply_async", "run")

#: The instrumentation scopes whose spans may leave the process at all, matched
#: exactly rather than by prefix so a look-alike scope of another library cannot
#: export under the reviewed policy; a span of a scope this cannot name is dropped.
#: The same two names are the meter names of the two instrumentors -- an
#: instrumentor names its meter after its own package -- which is the second half
#: of what a ``View`` matches on: the HTTP duration histograms are pinned to *their*
#: instrumentor rather than to "a meter of this process", because a second library
#: sharing the global meter provider would otherwise land in the reviewed buckets
#: of a stream #1781 compares.
SAFE_INSTRUMENTATION_SCOPES = (
    "opentelemetry.instrumentation.django",
    "opentelemetry.instrumentation.celery",
)
DJANGO_INSTRUMENTATION_SCOPE = SAFE_INSTRUMENTATION_SCOPES[0]
CELERY_INSTRUMENTATION_SCOPE = SAFE_INSTRUMENTATION_SCOPES[1]

#: The event names which may leave the process. An event is content too, and the
#: two reviewed instrumentors write exactly one of them -- ``record_exception``,
#: whose attributes (``exception.type``, ``exception.message``,
#: ``exception.stacktrace``) never survive. The name alone keeps a failed request
#: identifiable; any other name goes with the attributes it would have carried.
SAFE_EVENT_NAMES = ("exception",)

#: The two names the resource of this process carries besides the version of the
#: application, the version of the SDK and the SDK's own identity: the role, and the
#: per-process identity which keeps the cumulative streams of the several processes
#: of one role -- the forked gunicorn children, the worker pool, the beat scheduler
#: -- apart at the store (#1778). All of them are named on :func:`_resource`; no
#: other name can reach a store, because the resource is built there rather than
#: filtered from what a detector produced.
SERVICE_NAME_ATTRIBUTE = "service.name"
SERVICE_INSTANCE_ID_ATTRIBUTE = "service.instance.id"

#: The name of a span whose content could not be read at all, so that neither its
#: attributes nor its name -- which is content too -- reach the store.
UNVERIFIED_SPAN_NAME = "telemetry.unverified"

#: The stable HTTP semantic convention metric of the request duration, which the
#: Django instrumentor records for every request, sampled or not. It is the stream
#: the comparison against the slow request dumps (#1781) reads, which is why its
#: buckets are pinned below rather than left to the instrumentor's advisory.
HTTP_SERVER_DURATION = "http.server.request.duration"

#: The duration buckets of ADR-0003, in seconds; the implicit final bucket is
#: +Inf. Written out rather than derived because they are a specification: the
#: 0.4 s entry is the boundary the slow-request comparison of #1781 needs, and a
#: test asserts the legacy twin below is exactly these values scaled to
#: milliseconds.
HTTP_DURATION_BOUNDARIES = (
    0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.4, 0.5, 0.75, 1, 2.5, 5, 7.5,
    10)

#: The dimensions of that histogram which survive *before* aggregation, which is
#: where the memory a View saves is saved. A ``View`` filters attribute keys and
#: cannot constrain values, so a name is on this list only when the pinned
#: instrumentor can write nothing else into it: ``http.route`` is set by the
#: middleware's ``process_view`` from ``request.resolver_match.route`` -- a
#: template of this project's URLconf, never the request path -- and
#: ``http.response.status_code`` is the integer of the response. Off the list
#: although the semantic convention names them: ``http.request.method`` (the method
#: token of the request line, text a caller chooses), ``error.type`` (the qualname
#: of whatever the application raised) and ``url.scheme``, which the instrumentor
#: takes from ``environ["wsgi.url_scheme"]`` -- a value the WSGI server sets, but
#: one gunicorn overwrites with the ``X-Forwarded-Proto`` of a peer it trusts
#: (``FORWARDED_ALLOW_IPS``), so it is not positively server-set on the pinned
#: release. A failed request stays identifiable by its status code.
HTTP_DURATION_ATTRIBUTE_KEYS = frozenset({
    "http.route", HTTP_STATUS_CODE_ATTRIBUTE})

#: The cardinality bound of the pinned SDK is *not* configured here on purpose:
#: ``PeriodicExportingMetricReader`` takes it as a ``cardinality_limits`` argument
#: with no environment variable behind it, its default already caps every
#: instrument at 2000 series, and a limit which is too low drops whole routes into
#: the SDK's ``otel.metric.overflow`` series. Losing a route from the stream #1781
#: compares is worse than the caller address a View already projects away, so the
#: projection is the operative bound and the cap stays at the release default.

#: The same instrument records a second, *legacy* duration histogram in
#: milliseconds when ``OTEL_SEMCONV_STABILITY_OPT_IN`` is not ``http`` -- the value
#: the reference deployment pins, but one a deployment may still change. Rather
#: than let that choice silently remove the request-duration stream, the legacy
#: twin is projected by its own View onto the one name of its own convention the
#: instrumentor provably fills with an integer (its whitelist also offers
#: ``http.method``, ``http.url``, ``http.target``, ``http.host``,
#: ``http.server_name``, ``http.scheme`` and ``net.host.port``, all of them
#: caller- or host-derived text) with the same buckets scaled to its unit. Only
#: the stream the opt-in selects is ever recorded.
LEGACY_HTTP_SERVER_DURATION = "http.server.duration"
LEGACY_HTTP_DURATION_ATTRIBUTE_KEYS = frozenset({"http.status_code"})
LEGACY_HTTP_DURATION_BOUNDARIES = (
    5.0, 10.0, 25.0, 50.0, 75.0, 100.0, 250.0, 400.0, 500.0, 750.0, 1000.0,
    2500.0, 5000.0, 7500.0, 10000.0)

#: The instruments which may leave the process, as far as their name: the two
#: duration histograms above are the only instruments the two reviewed instrumentors
#: create, and :func:`_meter_provider` ends its View list with a catch-all
#: ``DropAggregation``, so what is exported is exactly this table plus nothing -- an
#: instrument a later release introduces, or one of a library which shares this
#: meter provider, is dropped *before* aggregation rather than discovered in a
#: store. The two streams whose dimensions the review judged unsafe,
#: ``flower.task.runtime.seconds`` of the Celery instrumentor (which labels every
#: observation with the task name and the *worker hostname*) and
#: ``http.server.active_requests`` of the Django one (a concurrency gauge whose
#: legacy dimensions include the ``Host`` a caller sends), are therefore not on it.
#: Neither is replaced: ``system.capacity_telemetry`` owns the task evidence
#: authoritatively already, and a second collector measuring it differently is what
#: the review of the first attempt rejected.
SELECTED_METRICS = (HTTP_SERVER_DURATION, LEGACY_HTTP_SERVER_DURATION)

#: Which upstream instrumentor each serving role installs, by direct call and
#: once. ``http`` and ``beat`` publish tasks, so they carry the Celery *producer*
#: instrumentation which is what makes the internal HTTP-to-task and
#: schedule-to-task correlation work; ``worker`` consumes, where the same
#: instrumentor's signals open the child span. There is no role for the websocket
#: server: it answers only ``/ws/``, whose tracing is deferred, and HTTP answers go
#: to the WSGI server alone, so no request is instrumented twice. No
#: ``opentelemetry-instrument`` auto-instrumentation runs alongside any of this.
PROCESS_INSTRUMENTORS = {
    "http": ("django", "celery"),
    "worker": ("celery",),
    "beat": ("celery",),
}

#: The role this process installed telemetry for, or ``None``. The global
#: providers of the SDK are write-once, so one provider set per process is the
#: contract, and this marker is what makes a second call a logged no-op: the
#: module never touches the write-once state of the SDK to force a second set.
_installed_process = None

#: Whether an installation attempt failed *after* the SDK's write-once globals were
#: written. Such a start drained its pipelines but left the providers it had
#: installed as this process' globals, which the SDK will never replace; the marker
#: makes that visible to a later call instead of letting it build a second set
#: nothing would use.
_install_failed = False

#: Cache of :func:`_verified_route_templates`; ``None`` until first use.
_verified_routes = None


def is_enabled(environ=None) -> bool:
    """Whether this process is told to export telemetry at all."""
    value = (os.environ if environ is None else environ).get(ENABLE_ENV_VAR)
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def setup_telemetry(process: str):
    """Install the providers, the Views and the instrumentors of one process.

    Call it in the process which serves, never in a master which forks: the batch
    span processor and the periodic metric reader each own a thread, and a thread
    does not survive a fork. Call it *before* Django builds its middleware chain,
    because that is what the upstream Django instrumentor inserts into. The three
    entry points are the top of ``MrMap.wsgi`` for the gunicorn HTTP workers and the
    ``worker_process_init`` / ``beat_init`` receivers of ``MrMap.celery``; the ASGI
    websocket server installs nothing, and ``.bash_scripts/process_defaults.sh``
    refuses a preloaded web tier rather than boot a master which owns the only
    export pipeline its children cannot drive.

    ``process`` names the role and becomes the default ``service.name``; everything
    else comes from the standard ``OTEL_*`` variables, listed with the defaults of
    the pinned release in ``docs/source/development/observability-integration.rst``.
    Returns what was installed as a dict, or ``None`` when telemetry is disabled
    here, has no endpoint, is missing its packages, failed to install or is already
    installed. Each of those is logged and leaves telemetry off: this integration is
    additive and never fails the process which asked for it.

    What a failed start leaves behind is bounded by the SDK, not by this module: a
    failure before the two ``set_*`` calls -- a missing package, an exporter
    constructor which raises -- installs nothing and a later call may try again,
    while a failure after them drains both pipelines and unpatches the instrumentors
    but cannot take the drained providers out of the process globals again. Those
    setters are write-once and this module never resets their private flags, so such
    a start sets :data:`_install_failed` and every later call in the same process is
    a logged no-op: the process runs without telemetry until it is restarted.
    """
    global _installed_process  # noqa: PLW0603 - one set per process
    if not is_enabled():
        return None
    if process not in PROCESS_INSTRUMENTORS:
        raise ValueError("unknown telemetry process %r, expected one of %s"
                         % (process, ", ".join(sorted(PROCESS_INSTRUMENTORS))))
    if _installed_process is not None:
        logger.warning("telemetry already installed in this process (%s); the "
                       "request for '%s' is ignored", _installed_process, process)
        return None
    if _install_failed:
        logger.warning("telemetry stays off in this process: an earlier attempt "
                       "failed after the SDK's global providers were set, and "
                       "those are write-once, so it is not retried here")
        return None
    if not _endpoints_configured():
        logger.error(
            "%s is set but not every signal has a complete URL to go to, so "
            "telemetry stays off here. Set OTEL_EXPORTER_OTLP_TRACES_ENDPOINT "
            "and OTEL_EXPORTER_OTLP_METRICS_ENDPOINT; see "
            "docs/source/development/observability-integration.rst.",
            ENABLE_ENV_VAR)
        return None

    # Everything below imports the SDK, so the switch above is what keeps the
    # packages out of a deployment which does not ask for telemetry. The imports
    # are inside this guard and not above it: with the switch on and the packages
    # missing, the *first* import is what fails, and the fail-open promise is only
    # kept if that first failure is the one handled. The two failures are told
    # apart because only one of them is the operator's fault: a missing package is
    # the message which names the requirements file, anything else is reported as
    # a failed installation. Neither reaches the process, and neither has touched
    # a global yet, so a later call may try again.
    try:
        from opentelemetry import metrics, trace
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        span_exporter, metric_exporter = _native_exporters()
    except ImportError:
        logger.error(
            "%s is set but the OpenTelemetry packages are not installed, so "
            "telemetry stays off. They are pinned in "
            "backend/.requirements/observability.txt.", ENABLE_ENV_VAR)
        return None
    except Exception:  # noqa: BLE001 - telemetry never fails the process
        logger.exception("%s is set but the export pipeline could not be built "
                         "in this process; telemetry stays off here",
                         ENABLE_ENV_VAR)
        return None

    # Plain constructors, and two arguments: the sampler and the resource, both
    # below. The limits, the batch bounds and the reader interval are not passed
    # at all -- their environment handling is in the SDK already. The resource is
    # the one both providers and the adapter are handed, so it is decided once
    # rather than trusted per signal (see :func:`_resource`).
    provider = meter_provider = None
    globals_set = False
    try:
        resource = _resource(process)
        provider = TracerProvider(sampler=_sampler(), resource=resource)
        provider.add_span_processor(BatchSpanProcessor(
            PrivacyFilteredSpanExporter(span_exporter, resource)))
        meter_provider = _meter_provider(metric_exporter, resource)
        # Nothing above touched the process globals. The SDK's set_* is write-once,
        # so both providers are built before either is installed: a failure lands
        # in the handler below rather than between the two calls.
        trace.set_tracer_provider(provider)
        metrics.set_meter_provider(meter_provider)
        globals_set = True
        _diagnostics_keep_working()
        _instrument(process)
    except Exception:  # noqa: BLE001 - telemetry never fails the process
        logger.exception("%s is set but telemetry could not be installed in this "
                         "process; it stays off here and the process carries on "
                         "without it", ENABLE_ENV_VAR)
        _discard_failed_install(globals_set, provider, meter_provider)
        return None

    _installed_process = process
    applied = {
        "process": process,
        "service_name": resource.attributes.get(SERVICE_NAME_ATTRIBUTE),
        "sampler": type(provider.sampler).__name__,
        "instrumentors": list(PROCESS_INSTRUMENTORS[process]),
        "exported_metrics": list(SELECTED_METRICS),
    }
    logger.info("opentelemetry enabled for '%s': %s", process, applied)
    return applied


def _discard_failed_install(globals_set: bool, *providers) -> None:
    """Undo everything a failed installation can still be made to undo.

    Where the failure happened decides what is left: before the two ``set_*``
    calls of :func:`setup_telemetry` nothing was installed and a later call may
    try again, after them the drained providers stay as this process' globals --
    the SDK's setters are write-once and no shutdown undoes them -- so a second
    attempt here would build a set nothing uses, and the process says so once
    instead of building one. Either way the instrumentors are unpatched and
    every pipeline which was built is drained, so a failed start keeps no
    exporter thread the process cannot stop.
    """
    global _install_failed  # noqa: PLW0603 - one set per process
    if globals_set:
        # Only such a failure ends the retries of this process.
        _install_failed = True
    _uninstrument_quietly()
    for created in providers:
        if created is not None:
            try:
                created.shutdown()
            except Exception:  # noqa: BLE001 - teardown of a failed start
                pass


#: The two namespaces the native exporters log their failures to. The second is the
#: transport of the first; both are named because either can be the one which fails.
_EXPORTER_LOG_NAMESPACES = ("opentelemetry.exporter.otlp.proto",
                            "opentelemetry.exporter.otlp.proto.http")


def _diagnostics_sinks() -> list:
    """The handlers an exporter failure has to land in; empty when unconfigured.

    The first logger which owns handlers wins, in this order: this module's own
    logger, ``settings.ROOT_LOGGER_NAME`` -- the application's root logger, which
    ``LOGGING`` names and gives the console, syslog and admin mail handlers -- and
    then the ancestors of this module's logger. The last of those is the harness'
    root logger, which ``LOGGING`` leaves unconfigured: it owns handlers only where
    an unrelated import logged before this ran and made ``logging.basicConfig()``
    put one there, which no entry point of MrMap does. That is why the ancestor walk
    alone cannot be relied on to find the handlers of the deployment at all.
    """
    from django.conf import settings

    sources = [logger]
    root_name = getattr(settings, "ROOT_LOGGER_NAME", None)
    if root_name:
        sources.append(logging.getLogger(root_name))
    source = logger.parent
    while source is not None:
        sources.append(source)
        source = source.parent
    for source in sources:
        if source.handlers:
            return list(source.handlers)
    return []


def _diagnostics_keep_working() -> None:
    """Do not let a broken or missing exporter silence the application's logs.

    Both native exporters hand their failures to ``logging.getLogger(__name__)`` of
    the ``opentelemetry.*`` packages, which ``LOGGING`` does not cover; left alone,
    Python hands those records to ``logging.lastResort`` on stderr, past the
    handlers of the deployment and away from ``victoria-logs``, the one reader of
    the application logs (#1781). An exporter which fails has to fail where the
    deployment can see it: this hands the diagnostics of those namespaces to the
    handlers of :func:`_diagnostics_sinks` and stops them propagating further, so
    they land in the application's log files once.
    """
    sinks = _diagnostics_sinks()
    if not sinks:  # nothing configured for this process to join
        return
    for name in _EXPORTER_LOG_NAMESPACES:
        sdk_logger = logging.getLogger(name)
        if sdk_logger.handlers:
            continue
        for handler in sinks:
            sdk_logger.addHandler(handler)
        sdk_logger.propagate = False


def shutdown_telemetry() -> None:
    """Flush and stop the export pipelines of this process.

    Called from ``worker_process_shutdown``, so the buffered spans and the last
    cumulative metric point of a worker child survive a clean stop. Beat needs no
    hook of its own: the SDK registers the same ``shutdown`` of both providers with
    ``atexit`` by default, which a SIGTERM does reach (see ``MrMap.celery``). What
    the pinned SDK guarantees for either path is one bounded shutdown per provider
    and no deadline; nothing here claims one, and a hard kill loses the buffer
    exactly as the un-flushed attempt buffer of ``capacity_telemetry`` does. The
    gunicorn HTTP workers do not call it: ``graceful_timeout`` already lets a worker
    finish the request in flight, and the batch processor's at most one schedule
    interval of buffered spans rides in that same window.

    A drain is not a reset: ``_installed_process`` stays as it was, because the
    providers of this process still are.
    """
    if _installed_process is None:
        return
    from opentelemetry import metrics, trace

    for provider in (trace.get_tracer_provider(), metrics.get_meter_provider()):
        try:
            provider.shutdown()
        except Exception:  # noqa: BLE001 - teardown must not fail the process
            logger.warning("telemetry shutdown failed for %s; the buffered data "
                           "of this process is lost", type(provider).__name__)


class PrivacyFilteredSpanExporter:
    """Export only what the policy can name positively, without touching SDK state.

    The pre-export boundary ADR-0003 requires: sensitive content may not be sent
    somewhere else to be cleaned, so it is dropped in the process which produced
    it. This is the exporter decorator the OpenTelemetry documentation describes for
    exactly that -- it *composes* the native OTLP/HTTP exporter and hands it freshly
    built ``ReadableSpan`` objects, so nothing here edits a field, a write-once flag
    or any other state of the SDK, and nothing here queues, retries or buffers: the
    bounds of the batch processor in front of it and the timeout of the exporter
    behind it are the contract. It runs on the export thread of the batch processor,
    and only for a span the sampler kept.

    The policy is a projection onto verified names, not a scanner: the span name
    must be one of the shapes of the two reviewed instrumentors
    (:func:`_is_safe_span_name`), an attribute a reviewed name *and* a value from
    its closed set (:func:`_is_safe_attribute`), an event keeps its name but never
    its attributes, a link survives only if every one of its names and values passes
    and its context carries no vendor state, the status keeps its code and loses its
    description, and the resource is the process' own one. Nothing here looks for
    secrets, because nothing which could carry one survives the projection; the
    table of what does is in the documentation.

    An exporter must never break what it exports, and a failure here must not read
    as a silently missing span either, so a read which raises exports the span with
    no content at all and the fixed :data:`UNVERIFIED_SPAN_NAME`, next to a logged
    error which says so.
    """

    def __init__(self, delegate, resource):
        from opentelemetry.sdk.trace import Event, ReadableSpan, Status
        from opentelemetry.sdk.util.instrumentation import InstrumentationScope

        self._delegate = delegate
        self._resource = resource
        # bound here rather than inside ``_filtered``: an import which failed in
        # the middle of a batch would raise out of ``export`` and take the whole
        # batch down, which is exactly what this adapter exists to prevent
        self._event = Event
        self._readable_span = ReadableSpan
        self._status = Status
        self._scope = InstrumentationScope

    def export(self, spans):
        from opentelemetry.sdk.trace.export import SpanExportResult

        filtered = [span for span in (self._filtered(s) for s in spans)
                    if span is not None]
        if not filtered:
            return SpanExportResult.SUCCESS
        return self._delegate.export(filtered)

    def shutdown(self):
        return self._delegate.shutdown()

    def force_flush(self, timeout_millis=30000):
        return self._delegate.force_flush(timeout_millis)

    def _filtered(self, span):
        """The span as far as the policy can name it positively, or ``None``.

        A span from a scope which is not one of the two reviewed instrumentors, or
        whose name is not one of their verified shapes, is dropped rather than
        exported with content the table in the documentation cannot describe.
        Surviving attributes are kept by name *and* by value, the vendor state of
        every context is removed, and the resource is the process' own one rather
        than whatever the span carries.
        """
        try:
            # of the scope, only its name is kept: its version and schema URL
            # belong to whatever object produced the span
            scope = getattr(span.instrumentation_scope, "name", None) or ""
            if scope not in SAFE_INSTRUMENTATION_SCOPES:
                return None
            name = span.name
            if not isinstance(name, str) or not _is_safe_span_name(scope, name):
                return None
            scope = self._scope(name=scope)
            attributes = {key: value
                          for key, value in (span.attributes or {}).items()
                          if key in SAFE_ATTRIBUTES
                          and _is_safe_attribute(key, value)}
            links = [link for link in (span.links or ())
                     if not _trace_state(link)
                     and all(key in SAFE_ATTRIBUTES
                             and _is_safe_attribute(key, value)
                             for key, value in (link.attributes or {}).items())]
            # the name of an allowed event survives, its attributes never
            events = [self._event(name=event.name, attributes={},
                                  timestamp=event.timestamp)
                      for event in (span.events or ())
                      if event.name in SAFE_EVENT_NAMES]
            status = self._status(span.status.status_code)
        except Exception:  # noqa: BLE001 - telemetry never breaks an export
            logger.exception("telemetry dropped the content of a span which "
                             "could not be checked")
            return self._readable_span(
                name=UNVERIFIED_SPAN_NAME,
                context=_without_vendor_state(span.context),
                parent=_without_vendor_state(span.parent),
                resource=self._resource, kind=span.kind,
                start_time=span.start_time, end_time=span.end_time)
        return self._readable_span(
            name=name, context=_without_vendor_state(span.context),
            parent=_without_vendor_state(span.parent),
            resource=self._resource, attributes=attributes, events=events,
            links=links, kind=span.kind, status=status,
            start_time=span.start_time, end_time=span.end_time,
            instrumentation_scope=scope)


def _without_vendor_state(context):
    """The span context without the vendor state of whoever propagated it.

    ``tracestate`` is the one part of a span context an outside caller can fill with
    arbitrary text of its own, and the OTLP encoder writes whatever a context
    carries. The ingress of the reference deployment answers a ``tracestate`` with
    the empty value and both reviewed instrumentors only propagate what they
    extracted from the request, but the export boundary relies on neither: what
    leaves never carries vendor state. ``trace_id``, ``span_id``, ``is_remote`` and
    the sampled flag are what the stores join on and stay.
    """
    from opentelemetry.trace import SpanContext

    if context is None:
        return None
    return SpanContext(
        trace_id=context.trace_id, span_id=context.span_id,
        is_remote=context.is_remote, trace_flags=context.trace_flags)


def _resource(process: str):
    """The one resource of this process, built from content this module can name.

    A resource is attached to *every* span and every metric point of the process, so
    it is built attribute by attribute here rather than filtered from what
    ``Resource.create`` and the SDK's detectors assembled: an attribute this module
    does not write cannot reach a store, not even one an operator puts into
    ``OTEL_RESOURCE_ATTRIBUTES`` or a detector of a later release invents. No
    detector runs at all, so no host, process, OS or cloud name is ever read.

    ``service.name`` is the role or the operator's own name (:func:`_service_name`).
    ``service.instance.id`` is a UUID4 generated *here*, never read from the
    environment: it is what keeps the cumulative streams of the several processes of
    one role apart at the store (#1778), and an inherited or fleet-wide constant --
    one ``service.instance.id`` in a shared ``OTEL_RESOURCE_ATTRIBUTES``, or a
    provider built before a fork -- would silently merge the points of every process
    which carries it. Its shape is the native one of the SDK's own detector, so a
    store cannot tell the two apart. The two versions and the ``telemetry.sdk.*``
    pair name what produced a data point, which is what a store needs when a point
    of an upgrade reads wrong; both come from a constant of the code which produced
    it, never from the environment, so neither can be forged. ADR-0003 also names
    ``deployment.environment.name``, and it is left out: its only source would be
    the environment.
    """
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.version import __version__ as sdk_version

    return Resource(attributes={
        SERVICE_NAME_ATTRIBUTE: _service_name(process),
        SERVICE_INSTANCE_ID_ATTRIBUTE: str(uuid.uuid4()),
        "service.version": _application_version(),
        "telemetry.sdk.language": "python",
        "telemetry.sdk.name": "opentelemetry",
        "telemetry.sdk.version": sdk_version,
    })


def _application_version() -> str:
    """The version of this deployment, from the constant which carries it.

    ``MrMap.version`` is generated from the root ``VERSION`` file and CI fails on
    its drift (#1579), so it is the same value the application reports about itself
    elsewhere. Read here rather than at import: the module stays free of the
    project's own package until telemetry is actually asked for.
    """
    from MrMap.version import VERSION

    return VERSION


def _service_name(process: str) -> str:
    """The role name, unless the deployment named itself.

    ``OTEL_SERVICE_NAME`` is read straight from the environment: naming the role
    unconditionally would outrank a fleet which prefers one name. The name written
    there is operator content from the process' own environment, and that is its
    trust boundary -- the environment of this process is chosen by the operator who
    also chooses the two endpoints and the sampler's rate, and no caller of the
    application can write to it. ``OTEL_RESOURCE_ATTRIBUTES`` is deliberately *not*
    read: it names any attribute, so honouring it would let the environment override
    the SDK metadata and the instance id below, which is exactly what a resource may
    not inherit (:func:`_resource`).
    """
    named = os.environ.get(SERVICE_NAME_ENV_VAR)
    if isinstance(named, str) and named.strip():
        return named.strip()
    return "mrmap-%s" % process


def _is_safe_attribute(key, value) -> bool:
    """Whether an attribute *value* is one the policy can state positively.

    A name of :data:`SAFE_ATTRIBUTES` alone is not enough, because a secret also
    fits under an allowlisted name -- a ``celery.task_name`` of ``"Bearer eyJ..."``
    is a token. So each surviving name has a closed value set: the method tuple, an
    integer status, the two Celery action constants, and for the task name the
    membership of the Celery registry, the one authoritative contract for what a
    task of this deployment is called. Anything else -- another string, a sequence,
    an object -- is refused without being read, because the safe answer for content
    this projection cannot name is that it does not leave the process.
    """
    if key == "http.request.method":
        return value in SAFE_HTTP_METHODS
    if key == HTTP_STATUS_CODE_ATTRIBUTE:
        return (isinstance(value, int) and not isinstance(value, bool)
                and 100 <= value <= 599)
    if key == "celery.action":
        return value in SAFE_CELERY_ACTIONS
    if key == "celery.task_name":
        return isinstance(value, str) and value in _registered_task_names()
    return False


def _is_safe_span_name(scope, name) -> bool:
    """Whether a span *name* is one of the shapes of its reviewed instrumentor.

    A prefix is not a contract -- arbitrary text after ``run/`` or after a method is
    still arbitrary text -- so each part is verified against the deployment's own
    registries. The Django middleware names a span ``"<METHOD> <route>"`` from the
    resolver match, the bare method when nothing resolved, and the constant
    ``"HTTP"`` for a method it sanitizes away; the route survives only as a template
    of this project's URLconf (:func:`_verified_route_templates`), so a raw request
    path can never travel, and the instrumentor's fourth shape, ``"<METHOD>
    <url_name>"`` of a match without a route, is not one the policy can verify and
    goes with its span. The Celery instrumentor names a publish
    ``apply_async/<task>`` and a run ``run/<task>``, and the task survives only when
    registered with the Celery app, which excludes the arbitrary sender string of an
    anonymous ``send_task``. Nothing else leaves: neither a view method name, a
    foreign instrumentor nor a publisher from outside the deployment can introduce a
    new naming shape.
    """
    if scope == DJANGO_INSTRUMENTATION_SCOPE:
        if name == "HTTP" or name in SAFE_HTTP_METHODS:
            return True
        method, space, route = name.partition(" ")
        return bool(space) and method in SAFE_HTTP_METHODS \
            and route in _verified_route_templates()
    if scope == CELERY_INSTRUMENTATION_SCOPE:
        prefix, slash, task = name.partition("/")
        return bool(slash) and prefix in CELERY_SPAN_NAME_PREFIXES \
            and task in _registered_task_names()
    return False


def _verified_route_templates():
    """The route templates of this deployment's URLconf, as a frozenset.

    The same strings ``request.resolver_match.route`` carries, which is what the
    Django instrumentor writes into its span name. Django has no public API which
    enumerates them -- the resolver joins an ``include()`` prefix with its child
    through the private ``URLResolver._join_route`` -- so the tree is walked over the
    public ``url_patterns`` and ``pattern`` attributes and joined the way the pinned
    resolver joins them. Built once on first use, the URLconf being fixed after
    startup, and read on the export thread. A span whose route is not in this set is
    not a resolved request of this application.
    """
    global _verified_routes  # noqa: PLW0603 - built once; the URLconf is static
    if _verified_routes is None:
        from django.urls import get_resolver
        from django.urls.resolvers import URLPattern

        def join(prefix, route):
            # URLResolver._join_route of the pinned Django: the prefix wins and
            # the child loses only its regex anchor
            return route if not prefix else prefix + route.removeprefix("^")

        routes = set()

        def walk(resolver, prefix):
            for entry in resolver.url_patterns:
                route = str(entry.pattern)
                if isinstance(entry, URLPattern):
                    routes.add(join(prefix, route))
                else:
                    walk(entry, join(prefix, route))

        walk(get_resolver(), "")
        _verified_routes = frozenset(routes)
    return _verified_routes


def _registered_task_names():
    """The task names registered with this deployment's Celery app.

    The registry, read live on the export thread: it is the authoritative contract
    for what a task of this deployment is called, and a name a publisher invented is
    by definition not in it.
    """
    from celery import current_app

    return current_app.tasks


def _trace_state(link) -> bool:
    """Whether a link carries a vendor trace state.

    The one part of a propagated context an outside caller can fill with text of its
    own choosing (see :func:`_without_vendor_state`). The two reviewed instrumentors
    never produce one -- a link only joins a Celery run span to the producer span of
    the same deployment -- so a link which carries one is not internal and goes.
    """
    context = getattr(link, "context", None)
    return bool(getattr(context, "trace_state", None))


def _endpoints_configured() -> bool:
    """Whether both signals this process exports have a complete URL.

    No exporter and no reader is created for a signal nobody configured, and there
    is no third endpoint: OTLP logs are deferred.
    """
    return all((os.environ.get(name) or "").strip() for name in (
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"))


def _native_exporters():
    """The two native OTLP/HTTP exporters, constructed plainly.

    No subclass, no retry loop, no null exporter and no own buffer. The
    ``ImportError`` is left to the caller, which can tell "not installed" apart from
    a misconfiguration, and so is any other failure: neither exporter owns a thread
    or a socket before its first export -- the batch processor and the periodic
    reader own the threads, and the HTTP transport connects on the first request --
    so a pair of which only the first was built leaves nothing behind to clean up.
    """
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
        OTLPMetricExporter)
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        OTLPSpanExporter)

    return OTLPSpanExporter(), OTLPMetricExporter()


def _sampler():
    """Parent-based head sampling, at the rate of the native variable.

    A parent decided by a trusted internal producer is honoured, which is what makes
    the HTTP-to-task and Beat-to-task correlation work; a local root is decided by
    the rate. Trusting *only* an internal parent is the ingress' job and is enforced
    there: ``docker/nginx/mrmap.conf`` answers a caller's trace context with the
    empty value, so a public request cannot arrive as "sampled" and cannot name its
    own trace. That is why the application carries no propagator of its own: the
    ingress is the boundary, and a propagator which repeated the rule there would be
    a second source of truth for one decision.
    """
    from opentelemetry.sdk.trace.sampling import ParentBasedTraceIdRatio

    raw = (os.environ.get(SAMPLER_ARG_ENV_VAR) or "").strip()
    try:
        rate = float(raw) if raw else DEFAULT_SAMPLE_RATE
        if not 0.0 <= rate <= 1.0:
            raise ValueError(rate)
    except (TypeError, ValueError):
        # never a raise: this runs while the WSGI module is imported and while a
        # worker child starts, and telemetry is not worth either of those
        logger.warning("invalid %s %r; using the shipped starting rate %s",
                       SAMPLER_ARG_ENV_VAR, raw, DEFAULT_SAMPLE_RATE)
        rate = DEFAULT_SAMPLE_RATE
    return ParentBasedTraceIdRatio(rate)


def _meter_provider(metric_exporter, resource):
    """One periodic reader, and the Views which bound the content first.

    The SDK resolves Views most-recently-added-first, so the catch-all is the rule
    and the two projections are its exceptions: everything outside
    :data:`SELECTED_METRICS` is dropped *before* aggregation, which is where the
    memory a View saves is saved and where an unreviewed instrumentor stops being a
    data source. A ``View`` matches a meter by name -- for an instrumentor, its own
    package name -- and the metric resource is the very object the spans carry.

    Exemplars are switched off by the SDK's own filter rather than left at its
    default: that default is ``trace_based``, which records the trace id and span
    id of a sampled request *inside the metric request*, so a metric of an
    unrecorded request would still name a trace. The correlation this deployment
    reads runs the other way -- ``otel_trace_id`` of the slow request dump names the
    span of the same id -- and no store of #1778 asks a histogram which trace its
    0.4 s bucket contains.
    """
    from opentelemetry.sdk.metrics import (
        AlwaysOffExemplarFilter, MeterProvider)
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.metrics.view import (
        DropAggregation, ExplicitBucketHistogramAggregation, View)

    def projection(name, attribute_keys, boundaries):
        # the frozensets are handed over as they are: the SDK only tests
        # membership of ``attribute_keys``, a copy would change nothing
        return View(instrument_name=name,
                    meter_name=DJANGO_INSTRUMENTATION_SCOPE,
                    attribute_keys=attribute_keys,
                    aggregation=ExplicitBucketHistogramAggregation(
                        boundaries=boundaries))

    views = [
        projection(HTTP_SERVER_DURATION, HTTP_DURATION_ATTRIBUTE_KEYS,
                   HTTP_DURATION_BOUNDARIES),
        projection(LEGACY_HTTP_SERVER_DURATION,
                   LEGACY_HTTP_DURATION_ATTRIBUTE_KEYS,
                   LEGACY_HTTP_DURATION_BOUNDARIES),
        View(instrument_name="*", aggregation=DropAggregation())]
    return MeterProvider(
        metric_readers=[PeriodicExportingMetricReader(metric_exporter)],
        views=views,
        exemplar_filter=AlwaysOffExemplarFilter(),
        resource=resource)


def _instrument(process: str) -> None:
    """Call the upstream instrumentors this role needs, directly and once.

    The Django instrumentor inserts its middleware into ``settings.MIDDLEWARE``,
    which is why the entry points call this before Django builds the chain, and it
    reads ``OTEL_PYTHON_DJANGO_EXCLUDED_URLS`` itself: an operator narrows the
    server instrumentation by naming a regex list there, matched against the
    absolute URL of the request. No SQL commentor and no request/response header
    capture is asked for, and the defaults of both are off.

    The Celery instrumentor connects its signals -- the same ones ``MrMap.celery``
    already uses for its connection hygiene -- and that is the whole propagation
    path from a publishing process to the worker which runs the task. With client
    instrumentation deferred no outbound request, the OGC fetches and their
    redirects included, ever carries a trace header: nothing injects one. Baggage
    is never propagated either; the deployment pins ``OTEL_PROPAGATORS`` to
    ``tracecontext``, which is also why no propagator is constructed here.
    """
    from opentelemetry import metrics, trace

    roles = PROCESS_INSTRUMENTORS[process]
    tracer_provider = trace.get_tracer_provider()
    meter_provider = metrics.get_meter_provider()
    if "django" in roles:
        from opentelemetry.instrumentation.django import DjangoInstrumentor

        instrumentor = DjangoInstrumentor()
        # a fresh pipeline must not inherit the middleware of a previous one, and
        # the pinned instrumentor refuses a second instrument() while it still
        # thinks it is instrumented -- which is exactly the state a drained
        # provider leaves behind in a long-lived process
        instrumentor.uninstrument()
        instrumentor.instrument(tracer_provider=tracer_provider,
                                meter_provider=meter_provider)
    if "celery" in roles:
        from opentelemetry.instrumentation.celery import CeleryInstrumentor

        instrumentor = CeleryInstrumentor()
        instrumentor.uninstrument()
        instrumentor.instrument(tracer_provider=tracer_provider,
                                meter_provider=meter_provider)


def _uninstrument_quietly() -> None:
    """Undo whatever :func:`_instrument` had patched, on its failure path.

    A failed start must not leave one instrumentor patched against providers which
    are about to be shut down. Both calls are attempted, each behind its own guard:
    this runs precisely when something in the stack is broken, and a cleanup which
    raises would fail the process telemetry promised never to fail.
    """
    for module_name, class_name in (
            ("opentelemetry.instrumentation.django", "DjangoInstrumentor"),
            ("opentelemetry.instrumentation.celery", "CeleryInstrumentor")):
        try:
            import importlib

            instrumentor = getattr(
                importlib.import_module(module_name), class_name)()
            instrumentor.uninstrument()
        except Exception:  # noqa: BLE001 - cleanup after a failed start
            pass
