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
metric reader, the export timeout, the temporality, the resource identity and the
span limits. :func:`setup_telemetry` resolves exactly one variable by hand — the
sampler's rate, because a manually constructed ``TracerProvider`` only consults
the environment when the argument is omitted, and its fallback there is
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
is the one small adapter which closes that gap — the exporter decorator of the
SDK's own documentation, composing the native exporter and rebuilding every span
through the public ``ReadableSpan`` constructor. It keeps no content on trust: a
span name survives only when it is one of the shapes the two reviewed
instrumentors produce *and* its route is a template of this deployment's URLconf
or its task is a name of the Celery registry; an attribute value survives only
when it is one of the closed value sets below; the resource is rebuilt from the
reviewed names alone with a process-owned ``service.instance.id``. It is a
projection onto verified names, not a scanner for bad content: whatever the
policy cannot positively describe is dropped rather than examined. The table of
what survives is in ``docs/source/development/observability-integration.rst``.

*Failure never reaches the process.* A missing package or endpoint, a malformed
value or a constructor which raises leaves telemetry off with one logged error;
both providers are built completely before either becomes a process global, and
a failure after that point shuts them down again rather than leaving a half
pipeline installed.
"""

import logging
import os
import re
import uuid

logger = logging.getLogger(__name__)

#: The single MrMap-specific setting. Off unless it says otherwise.
ENABLE_ENV_VAR = "MRMAP_OTEL_ENABLED"

#: The one variable resolved by hand, for the reason named on
#: :func:`_sampler`. ``OTEL_TRACES_SAMPLER`` is deliberately *not* passed through
#: by ``docker-compose.yml``: a name which could select ``always_on`` could select
#: all of the public traffic.
SAMPLER_ARG_ENV_VAR = "OTEL_TRACES_SAMPLER_ARG"

#: The starting rate ADR-0003 proposes. A starting hypothesis, not a measured
#: tuning value.
DEFAULT_SAMPLE_RATE = 0.01

#: The resource is the operator's, decided by these two native names. They are
#: read only to decide whether the role name below is a default or an override.
SERVICE_NAME_ENV_VAR = "OTEL_SERVICE_NAME"
RESOURCE_ATTRIBUTES_ENV_VAR = "OTEL_RESOURCE_ATTRIBUTES"

#: The attribute names which may leave this process, whatever instrumentor wrote
#: them. A keep-list, because the SDK has no switch which omits what the upstream
#: instrumentors collect: ``url.full`` and ``url.query`` carry the query string,
#: ``client.address`` / ``server.port`` / ``user_agent.original`` identify the
#: caller, ``messaging.message_id``, ``correlation_id`` and the remaining
#: ``celery.*`` names carry task identifiers and delivery information, and
#: ``exception.*`` plus ``celery.retry.reason`` carry exception text. ``error.type``
#: is absent although the Django instrumentor writes it next to every 5xx status:
#: one of its two producers is ``wsgi``, which fills it with
#: ``type(ex).__qualname__`` of whatever the application raised. A failed request
#: stays identifiable by its status code and by the name of the ``exception``
#: event. Everything a policy cannot name, it drops — so an instrumentor of a
#: later release cannot widen what is exported by adding a name of its own.
SAFE_ATTRIBUTES = (
    "http.request.method", "http.response.status_code",
    "celery.action", "celery.task_name",
)

#: The closed value set of ``http.request.method`` and the closed method part of
#: a Django span name: exactly what ``opentelemetry.util.http.sanitize_method``
#: of the pinned release can emit (its ``_OTHER`` branch produces the constant
#: ``"HTTP"`` below, and the deployment never sets
#: ``OTEL_PYTHON_INSTRUMENTATION_HTTP_CAPTURE_ALL_METHODS``, which is the one
#: variable that would make the instrumentor pass an arbitrary method through).
#: The request line of a caller is not a contract; membership in this tuple is.
SAFE_HTTP_METHODS = (
    "CONNECT", "DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT",
    "TRACE", "QUERY",
)

#: The closed value set of ``celery.action``: the two constants the pinned Celery
#: instrumentor writes (``apply_async`` on a publish, ``run`` on the task run).
SAFE_CELERY_ACTIONS = ("apply_async", "run")

#: The two name shapes the Celery instrumentor gives its spans, as the prefix
#: before the task name. The prefix alone proves nothing — the name behind it is
#: verified against the task registry (:func:`_registered_task_names`), because
#: ``apply_async/<name>`` of an anonymous ``send_task`` carries whatever string
#: the publisher chose.
CELERY_SPAN_NAME_PREFIXES = ("apply_async", "run")

#: The instrumentation scopes whose spans may leave the process at all. A span
#: from a scope this policy cannot name is dropped rather than exported with its
#: name and links: an upstream instrumentor which starts producing spans in a
#: later release is not reviewed by that release, and its span names are content
#: the table in the documentation cannot vouch for.
SAFE_INSTRUMENTATION_SCOPES = (
    "opentelemetry.instrumentation.django",
    "opentelemetry.instrumentation.celery",
)

#: The same two names as the meter names of the two instrumentors: an instrumentor
#: names its meter after its own package, which is the second half of what a ``View``
#: matches on. The HTTP duration histograms are pinned to *their* instrumentor rather
#: than to "a meter of this process", because a second library sharing the global meter
#: provider would otherwise land in the reviewed buckets of a stream #1781 compares.
DJANGO_INSTRUMENTATION_SCOPE = SAFE_INSTRUMENTATION_SCOPES[0]
CELERY_INSTRUMENTATION_SCOPE = SAFE_INSTRUMENTATION_SCOPES[1]

#: The resource attributes which may leave the process. The resource is *rebuilt*
#: from these alone rather than forwarded, because it is content too: the SDK's
#: detectors and an operator's ``OTEL_RESOURCE_ATTRIBUTES`` put ``host.name``,
#: ``process.*``, ``os.*`` or any other name on every span and every metric point
#: of the process, and none of them answers a question of this deployment.
#: ``service.name`` names the role; ``service.instance.id`` is the per-process
#: identity which keeps the cumulative streams of the several processes of one
#: role -- the forked gunicorn children, the worker pool, the beat scheduler --
#: apart at the store (#1778), and it is *never* taken from the environment but
#: generated per process (see :func:`_safe_resource`). The ``telemetry.sdk.*``
#: names of the SDK's own detector are what they claim to be: the version of the
#: exporter which produced a data point, which is what a store needs when a point
#: of an upgrade reads wrong.
SAFE_RESOURCE_ATTRIBUTES = ("service.name", "service.instance.id",
                            "telemetry.sdk.language", "telemetry.sdk.name",
                            "telemetry.sdk.version")

#: The grammar a surviving resource *value* must match in full: a short, flat,
#: printable token. It makes a URL, a credential shape or any other text the
#: policy has no reading for impossible by construction rather than by
#: recognition; a value outside the grammar is dropped, not sanitized.
SAFE_RESOURCE_VALUE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")

#: The event names which may leave the process. An event is content too, and the
#: two reviewed instrumentors write exactly one of them — ``record_exception`` of
#: the Django middleware, whose attributes (``exception.type``,
#: ``exception.message``, ``exception.stacktrace``) never survive. The name alone
#: keeps a failed request identifiable; any other name is not something this
#: policy can describe and goes with the attributes it would have carried.
SAFE_EVENT_NAMES = ("exception",)

#: The resource attribute the role name below is a default for, and the name the
#: initialization reports back.
SERVICE_NAME_ATTRIBUTE = "service.name"

#: The name of a span whose content could not be read at all, so that neither its
#: attributes nor its name — which is content too — reach the store.
UNVERIFIED_SPAN_NAME = "telemetry.unverified"

#: The stable HTTP semantic convention metric of the request duration, which the
#: Django instrumentor records for every request, sampled or not. It is the stream
#: the comparison against the slow request dumps (#1781) reads, which is why its
#: buckets are pinned below rather than left to the instrumentor's advisory.
HTTP_SERVER_DURATION = "http.server.request.duration"

#: The duration buckets of ADR-0003, in seconds; the implicit final bucket is
#: +Inf. Written out rather than derived because they are a specification: the
#: 0.4 s entry is the boundary the slow-request comparison of #1781 needs, and the
#: tests assert the legacy twin below is exactly these values scaled to
#: milliseconds.
HTTP_DURATION_BOUNDARIES = (
    0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.4, 0.5, 0.75, 1, 2.5, 5, 7.5,
    10)

#: The dimensions of that histogram which may identify a caller or raise the
#: cardinality of the store without answering a question are projected away
#: *before* aggregation, which is where the memory a View saves is saved. What
#: survives is chosen by the *value* each name can carry, because a ``View``
#: filters attribute keys and cannot constrain values: ``http.route`` is a
#: template of the URLconf (the instrumentor takes it from the resolver match,
#: never from the path), ``http.response.status_code`` is an integer and
#: ``url.scheme`` is set by the WSGI server. ``http.request.method`` is not on
#: the list although the semantic convention names it: its value is the method
#: token of the request line, text a caller chooses, and no View can bound a
#: value. ``error.type`` is not on it either — its value is
#: ``type(ex).__qualname__`` of whatever the application raised, the same reason
#: the span policy above drops the name. A failed request stays identifiable by
#: its status code.
HTTP_DURATION_ATTRIBUTE_KEYS = frozenset({
    "url.scheme", "http.route", "http.response.status_code"})

#: The cardinality bound of the pinned SDK is *not* configured here on purpose:
#: ``PeriodicExportingMetricReader`` takes it as a ``cardinality_limits`` argument
#: with no environment variable behind it, its default already caps every
#: instrument at 2000 series, and a limit which is too low drops whole routes into
#: the SDK's ``otel.metric.overflow`` series. Losing a route from the stream #1781
#: compares is worse than the caller address a View already projects away, so the
#: projection is the operative bound and the cap stays at the release default.

#: The same instrument records a second, *legacy* duration histogram in
#: milliseconds when ``OTEL_SEMCONV_STABILITY_OPT_IN`` is not ``http`` - the value
#: the reference deployment pins, but a value a deployment may still change. Rather
#: than let that choice silently remove the request-duration stream, the legacy
#: twin is projected by its own View onto the two names of its own convention whose
#: values identify nothing (its whitelist also offers ``http.method``, ``http.url``,
#: ``http.target``, ``http.host``, ``http.server_name`` and ``net.host.port``, all
#: caller- or host-derived text) with the same buckets, scaled to its unit. Both
#: streams are then safe, and only the one the opt-in selects is ever recorded.
LEGACY_HTTP_SERVER_DURATION = "http.server.duration"
LEGACY_HTTP_DURATION_ATTRIBUTE_KEYS = frozenset({
    "http.status_code", "http.scheme"})
#: The stable boundaries above scaled to the milliseconds of the legacy
#: instrument. Written out instead of multiplied at import: they are a fixed
#: specification, and a test asserts they still match the tuple above.
LEGACY_HTTP_DURATION_BOUNDARIES = (
    5.0, 10.0, 25.0, 50.0, 75.0, 100.0, 250.0, 400.0, 500.0, 750.0, 1000.0,
    2500.0, 5000.0, 7500.0, 10000.0)

#: The instruments which may leave the process, as far as their name. An allowlist
#: rather than a denylist of today's names, because a View can also match everything
#: a release does not know yet: :func:`_meter_provider` ends its View list with a
#: catch-all ``DropAggregation``, so what is exported is exactly this table plus
#: nothing, and an instrument a later release of either instrumentor introduces -- or
#: one of a library which shares this meter provider -- is dropped *before*
#: aggregation rather than discovered in a store.
#:
#: These two are the only instruments the two reviewed instrumentors create. The
#: streams whose dimensions the review judged unsafe -- ``flower.task.runtime.seconds``
#: of the Celery instrumentor, which labels every observation with the task name and
#: the *worker hostname*, and ``http.server.active_requests``, the concurrency gauge
#: of the Django one whose legacy dimensions include the ``Host`` a caller sends --
#: are therefore not on it. None of them is replaced: ``system.capacity_telemetry``
#: owns the task evidence authoritatively already, and a second collector measuring
#: it differently is what the review of that first attempt rejected.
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
    entry points of this deployment are the top of ``MrMap.wsgi`` for the gunicorn
    HTTP workers, and the ``worker_process_init`` and ``beat_init`` receivers of
    ``MrMap.celery``; the ASGI websocket server installs nothing, and the shipped
    shape does not preload the web tier — ``.bash_scripts/process_defaults.sh``
    refuses that combination rather than boot a master which owns the only export
    pipeline its children cannot drive.

    ``process`` names the role and becomes the default ``service.name``, so the
    three kinds of process are distinguishable at the store. It is the only value
    the SDK is not configured from by itself; everything else comes from the
    standard ``OTEL_*`` variables, listed with the defaults of the pinned release
    in ``docs/source/development/observability-integration.rst``.

    Returns what was installed as a dict, or ``None`` when telemetry is disabled
    here, has no endpoint to export to, is missing its packages, failed to
    install, or is already installed. Every one of those is logged and leaves
    telemetry off: this integration is additive and never fails the process which
    asked for it. Both providers are constructed completely before either becomes
    a process global, and a failure after that point shuts them down and undoes
    the instrumentor patching again, so a failed start leaves no half pipeline
    behind.
    """
    global _installed_process  # noqa: PLW0603 - one provider set per process
    if not is_enabled():
        return None
    if process not in PROCESS_INSTRUMENTORS:
        raise ValueError("unknown telemetry process %r, expected one of %s"
                         % (process, ", ".join(sorted(PROCESS_INSTRUMENTORS))))

    # Everything below imports the SDK, so the switch above is what keeps the
    # packages out of a deployment which does not ask for telemetry. The imports
    # are inside the guard below and not above it: with the switch on and the
    # packages missing, the *first* import is what fails, and the documented
    # fail-open promise is only kept if that first failure is the one handled.
    if _installed_process is not None:
        logger.warning("telemetry already installed in this process (%s); the "
                       "request for '%s' is ignored", _installed_process, process)
        return None
    if not _endpoints_configured():
        logger.error(
            "%s is set but not every signal has a complete URL to go to, so "
            "telemetry stays off here. Set OTEL_EXPORTER_OTLP_TRACES_ENDPOINT "
            "and OTEL_EXPORTER_OTLP_METRICS_ENDPOINT; see "
            "docs/source/development/observability-integration.rst.",
            ENABLE_ENV_VAR)
        return None
    try:
        from opentelemetry import metrics, trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        span_exporter, metric_exporter = _native_exporters()
    except ImportError:
        logger.error(
            "%s is set but the OpenTelemetry packages are not installed, so "
            "telemetry stays off. They are pinned in "
            "backend/.requirements/observability.txt.", ENABLE_ENV_VAR)
        return None

    # Plain constructors, and two arguments: the sampler and the resource, both
    # below. The limits, the batch bounds and the reader interval are not passed
    # at all — their environment handling is in the SDK already.
    #
    # The resource of the process is the *safe* one, and it is what both providers
    # and the adapter are handed: a resource is attached to every span and every
    # metric point, so filtering it once here — rather than trusting whatever the
    # detectors and ``OTEL_RESOURCE_ATTRIBUTES`` produced — is what keeps
    # ``host.*``/``process.*``/``os.*`` off both signals.
    provider = meter_provider = None
    try:
        resource = _safe_resource(Resource.create(_role_attributes(process)))
        provider = TracerProvider(sampler=_sampler(), resource=resource)
        provider.add_span_processor(BatchSpanProcessor(
            PrivacyFilteredSpanExporter(span_exporter, resource)))
        meter_provider = _meter_provider(metric_exporter, resource)
        # Nothing above touched the process globals. The SDK's set_* is write-once,
        # so both providers are built before either is installed: a failure lands
        # in the handler below rather than between the two calls.
        trace.set_tracer_provider(provider)
        metrics.set_meter_provider(meter_provider)
        _diagnostics_keep_working()
        _instrument(process)
    except Exception:  # noqa: BLE001 - telemetry never fails the process
        logger.exception("%s is set but telemetry could not be installed in this "
                         "process; it stays off here and the process carries on "
                         "without it", ENABLE_ENV_VAR)
        _uninstrument_quietly()
        for created in (provider, meter_provider):
            if created is not None:
                try:
                    created.shutdown()
                except Exception:  # noqa: BLE001 - teardown of a failed start
                    pass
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


def _diagnostics_keep_working() -> None:
    """Do not let a broken or missing exporter silence the application's logs.

    Both native exporters hand their failures to ``logging.getLogger(__name__)``
    of the ``opentelemetry.*`` packages. Nothing in this deployment configures those
    names — ``LOGGING`` covers the ``django`` and ``celery`` hierarchies and the root
    logger of the application — so with the SDK imported and no handler for them,
    Python hands their records to ``logging.lastResort``, a ``StreamHandler`` on
    stderr at WARNING which does not honour the root configuration. That is a second,
    unconfigured logging path in an enabled process: it bypasses the configured
    handlers of the deployment, and its records never reach ``victoria-logs``, which
    is the one reader of the application logs (#1781).

    An exporter which fails therefore has to fail where the deployment can see it.
    This hands the diagnostics of those two namespaces to the handlers this
    integration's own logger resolves to — the ones ``LOGGING`` configured for the
    application — and lets them propagate no further, so they land in the
    application's log files exactly once and the fallback handler stays out.
    """
    source = logger
    while source is not None and not source.handlers:
        source = source.parent
    if source is None:  # nothing configured for this process to join
        return
    for name in ("opentelemetry.exporter.otlp.proto",
                 "opentelemetry.exporter.otlp.proto.http"):
        sdk_logger = logging.getLogger(name)
        if sdk_logger.handlers:
            continue
        for handler in source.handlers:
            sdk_logger.addHandler(handler)
        sdk_logger.propagate = False


def shutdown_telemetry() -> None:
    """Flush and stop the export pipelines of this process.

    Called from ``worker_process_shutdown``, so the buffered spans and the last
    cumulative metric point of a worker child survive a clean stop. Beat is not
    called from here and needs no hook of its own: it has no shutdown signal, and
    the SDK registers the same ``shutdown`` of both providers with ``atexit`` by
    default, which a SIGTERM does reach (see ``MrMap.celery``). What the pinned
    SDK guarantees for either path is one bounded shutdown per provider, and no
    deadline; nothing here claims one, and a hard kill loses the buffer exactly as
    the un-flushed attempt buffer of ``capacity_telemetry`` does.

    The gunicorn HTTP workers deliberately do not call it: ``graceful_timeout``
    already lets a worker finish the request in flight, and the batch processor's
    at most one schedule interval of buffered spans rides in that same window.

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
    it. This is the exporter decorator the OpenTelemetry documentation describes
    for exactly that — it *composes* the native OTLP/HTTP exporter and hands it
    freshly built ``ReadableSpan`` objects, so nothing here edits a field, a
    write-once flag or any other state of the SDK, and nothing here queues,
    retries or buffers: the bounds of the batch processor in front of it and the
    timeout of the exporter behind it are the contract.

    It runs on the export thread of the batch processor, and only for a span the
    sampler kept. The policy is a projection onto verified names, not a scanner:
    the span name must be one of the shapes of the two reviewed instrumentors
    (:func:`_is_safe_span_name`), an attribute must be a reviewed name *and* a
    value from its closed set (:func:`_is_safe_attribute`), an event keeps its
    name but never its attributes (which are the exception type, text and
    traceback), a link survives only if every one of its attribute names and
    values passes and its context carries no vendor state, the status keeps its
    code and loses its description, and the resource is the process' own rebuilt
    one. What the policy cannot positively describe does not leave — there is
    nothing here which looks for secrets, because nothing which could carry one
    survives the projection. The table of what does is in
    ``docs/source/development/observability-integration.rst``.

    An exporter must never break what it exports, and a failure here must not read
    as a silently missing span either, so a read which raises exports the span with
    no content at all and the fixed :data:`UNVERIFIED_SPAN_NAME`, next to an
    ``logger.error`` saying so.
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
        every context is removed, and the resource is the process' own rebuilt one
        rather than whatever the span carries.
        """
        try:
            # the scope name is the only thing kept of the scope: it is allowlisted
            # to the two reviewed package names below, and its version and schema
            # URL belong to whatever object produced the span
            scope = getattr(span.instrumentation_scope, "name", None) or ""
            # the exact package name, not a prefix of it: ``startswith`` would let a
            # look-alike scope of another library export under the reviewed policy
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
            # the name of an allowed event survives, its attributes never; an event
            # whose name the policy cannot describe is dropped with them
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
    carries (``span.trace_state``, ``parent_span_id`` beside it). The ingress of the
    reference deployment answers a ``tracestate`` with the empty value, and both
    reviewed instrumentors only propagate what they extracted from the request, but
    the export boundary does not rely on either: what leaves never carries vendor
    state. ``trace_id``, ``span_id``, ``is_remote`` and the sampled flag are what the
    stores join on and stay.
    """
    from opentelemetry.trace import SpanContext

    if context is None:
        return None
    return SpanContext(
        trace_id=context.trace_id, span_id=context.span_id,
        is_remote=context.is_remote, trace_flags=context.trace_flags)


def _safe_resource(resource):
    """The process' resource, rebuilt from the allowlisted names alone.

    A resource is attached to *every* span and every metric point of the process, and
    the SDK fills it from the environment: the ``otel`` detector reads
    ``OTEL_RESOURCE_ATTRIBUTES`` and the host, process and OS detectors add
    ``host.name``, ``process.pid``, ``process.executable_path`` and friends. None of
    those answer a question of this deployment, so the resource is not filtered in
    place but rebuilt, which means an attribute the table in
    ``docs/source/development/observability-integration.rst`` does not name cannot
    reach a store even when an operator writes it into the environment. Surviving
    values must match :data:`SAFE_RESOURCE_VALUE` in full, so no name the policy
    allows through can carry a value the policy cannot read.

    ``service.instance.id`` is never copied from the incoming resource but generated
    fresh per process: it is what keeps the cumulative streams of the several
    processes of one role apart at the store, and an inherited or operator-supplied
    constant -- a ``service.instance.id`` in a shared ``OTEL_RESOURCE_ATTRIBUTES``,
    a provider built before a fork -- would silently merge the cumulative points of
    every process which carries it. The shape is the native one of the SDK's own
    detector, so a store cannot tell the two apart.
    """
    from opentelemetry.sdk.resources import Resource

    attributes = {}
    for name in SAFE_RESOURCE_ATTRIBUTES:
        if name == "service.instance.id":
            continue  # process-owned, never inherited -- see above
        value = resource.attributes.get(name)
        if value is not None and _is_safe_resource_value(value):
            attributes[name] = value
    attributes["service.instance.id"] = str(uuid.uuid4())
    return Resource(attributes=attributes)


def _is_safe_resource_value(value) -> bool:
    """Whether a resource *value* is a flat token the policy can describe.

    The resource names are allowlisted; this is the matching value check. A
    credential, URL or any other text outside the grammar is refused outright
    rather than examined for what it might be.
    """
    return isinstance(value, str) and SAFE_RESOURCE_VALUE.match(value) is not None


def _is_safe_attribute(key, value) -> bool:
    """Whether an attribute *value* is one the policy can state positively.

    Names are allowlisted by :data:`SAFE_ATTRIBUTES`; a name alone is not enough,
    because a secret also fits under an allowlisted name -- a ``celery.task_name``
    of ``"Bearer eyJ..."`` is a token. So each surviving name has a closed value
    set: the method tuple, an integer status, the two Celery action constants, and
    for the task name the membership of the Celery registry, which is the one
    authoritative contract for what a task of this deployment is called. Anything
    else -- another string, a sequence, an object -- is refused without being
    read, because the safe answer for content this projection cannot name is that
    it does not leave the process.
    """
    if key == "http.request.method":
        return value in SAFE_HTTP_METHODS
    if key == "http.response.status_code":
        return (isinstance(value, int) and not isinstance(value, bool)
                and 100 <= value <= 599)
    if key == "celery.action":
        return value in SAFE_CELERY_ACTIONS
    if key == "celery.task_name":
        return isinstance(value, str) and value in _registered_task_names()
    return False


def _is_safe_span_name(scope, name) -> bool:
    """Whether a span *name* is one of the shapes of its reviewed instrumentor.

    A prefix is not a contract -- arbitrary text after ``run/`` or after a method
    is still arbitrary text -- so each part is verified against the deployment's
    own registries:

    * the Django middleware names a span ``"<METHOD> <route>"`` from the resolver
      match, the bare method when nothing resolved, and the constant ``"HTTP"``
      for a method it sanitizes away. The route survives only when it is a
      template of this project's URLconf (:func:`_verified_route_templates`), so
      a raw request path -- which is what an unresolved or look-alike span would
      carry -- can never travel.
    * the Celery instrumentor names a publish ``apply_async/<task>`` and a run
      ``run/<task>``. The task survives only when it is registered with the
      Celery app (:func:`_registered_task_names`), which excludes the arbitrary
      sender string the instrumentor uses for anonymous ``send_task`` calls.

    Anything else is dropped: neither a view method name, a foreign instrumentor
    nor a publisher from outside the deployment can introduce a new naming shape.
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
    Django instrumentor writes into its span name: the ``_route`` of every
    ``URLPattern``, joined over the ``include()`` prefixes exactly the way
    Django's own resolver joins them. Built once on first use -- the URLconf is
    fixed after startup -- and read on the export thread. A span whose route is
    not in this set is not a resolved request of this application.
    """
    global _verified_routes  # noqa: PLW0603 - built once, the URLconf is static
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

    The registry, read live on the export thread: it is the authoritative
    contract for what a task of this deployment is called, and a name a
    publisher invented is by definition not in it.
    """
    from celery import current_app

    return current_app.tasks


def _trace_state(link) -> bool:
    """Whether a link carries a vendor trace state.

    ``tracestate`` is the one part of a propagated context an outside caller can fill
    with arbitrary text of its own choosing, and a link keeps the state of the context
    it came from. The two reviewed instrumentors never produce one — a link only ever
    joins a Celery run span to the producer span of the same deployment — so a link
    which carries one is not internal and goes with it.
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


def _role_attributes(process: str) -> dict:
    """The resource attributes of this role, unless the deployment named one.

    ``service.name`` is the only thing this module puts on the resource, and it is
    a default: ``Resource.create`` ranks the attributes it is *passed* above those
    the ``otel`` detector reads from ``OTEL_SERVICE_NAME`` and
    ``OTEL_RESOURCE_ATTRIBUTES``, so naming the role unconditionally would outrank
    an operator who wants one name for the whole fleet.
    """
    if (os.environ.get(SERVICE_NAME_ENV_VAR) or "").strip():
        return {}
    keys = (attribute.split("=", 1)[0].strip() for attribute in
            (os.environ.get(RESOURCE_ATTRIBUTES_ENV_VAR) or "").split(","))
    if SERVICE_NAME_ATTRIBUTE in keys:
        return {}
    return {SERVICE_NAME_ATTRIBUTE: "mrmap-%s" % process}


def _native_exporters():
    """The two native OTLP/HTTP exporters, constructed plainly.

    No subclass, no retry loop, no null exporter and no own buffer. The ``ImportError``
    is left to the caller, which can tell "not installed" apart from a
    misconfiguration.
    """
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
        OTLPMetricExporter)
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        OTLPSpanExporter)

    return OTLPSpanExporter(), OTLPMetricExporter()


def _sampler():
    """Parent-based head sampling, at the rate of the native variable.

    A parent decided by a trusted internal producer is honoured, which is what
    makes the HTTP-to-task and Beat-to-task correlation work; a local root is
    decided by the rate. Trusting *only* an internal parent is the ingress' job and
    is enforced there: ``docker/nginx/mrmap.conf`` answers a caller's trace context
    with the empty value, so a public request cannot arrive as "sampled" and cannot
    name its own trace. That is why the application carries no propagator of its
    own: the ingress is the boundary, and a propagator which repeated the rule
    there would be a second source of truth for one decision.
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

    The Views are resolved by the SDK most-recently-added-first, so the last entry
    is the rule and the ones before it are its exceptions: everything outside
    :data:`SELECTED_METRICS` is dropped *before* aggregation, which is where the
    memory a View saves is saved and where an unreviewed instrumentor stops being a
    data source. The two projections are the only exceptions, so this list and that
    table are one decision rather than two: a stream which is not named there cannot
    be exported, and a name added there without a projection of its own would arrive
    with the buckets of the SDK rather than those of ADR-0003. A ``View`` matches a
    meter by its name, which for an instrumentor is its package name. The metric
    resource is the same rebuilt resource as the spans carry, because a metric point
    carries a resource too.

    A ``View`` projects attribute *keys*; it cannot constrain their values. That
    is why the two projections above keep only names whose value is structurally
    safe -- a URLconf template, an integer, a server-set scheme -- and drop the
    method and ``error.type`` names whose values the caller or the application
    chooses.

    Exemplars are switched off by the SDK's own filter rather than left at its
    default: that default is ``trace_based``, which records the trace id and span id
    of a sampled request *inside the metric request*, so a metric of an unrecorded
    request would still name a trace. The correlation this deployment reads is the
    other way round — ``otel_trace_id`` of the slow request dump and the span which
    carries the same id — and no store of #1778 asks a histogram which trace its
    0.4 s bucket contains.
    """
    from opentelemetry.sdk.metrics import (
        AlwaysOffExemplarFilter, MeterProvider)
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.metrics.view import (
        DropAggregation, ExplicitBucketHistogramAggregation, View)

    def django(**kwargs):
        return View(meter_name=DJANGO_INSTRUMENTATION_SCOPE, **kwargs)

    def projection(name, attribute_keys, boundaries):
        return django(
            instrument_name=name,
            # the frozensets are handed over as they are: the SDK only tests
            # membership of ``attribute_keys``, a copy would change nothing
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
    reads ``OTEL_PYTHON_DJANGO_EXCLUDED_URLS`` itself: the native form is left in
    place rather than duplicated, so an operator narrows the server instrumentation
    by naming a regex list there, matched against the absolute URL of the request.
    No SQL commentor and no request/response header capture is asked for, and the
    defaults of both are off.

    The Celery instrumentor connects its signals — the same ones ``MrMap.celery``
    already uses for its connection hygiene — and that is the whole propagation
    path from a publishing process to the worker which runs the task. With client
    instrumentation deferred, no outbound request, the OGC fetches and their
    redirects included, ever carries a trace header: nothing injects one.

    Baggage is never propagated. ``OTEL_PROPAGATORS`` would default to
    ``tracecontext,baggage``, and baggage is what would let whoever publishes a
    task name a key that travels to the worker and back into a response; the
    reference deployment pins that variable to ``tracecontext`` in
    ``docker-compose.yml``, which is also why no propagator is constructed here.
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

    A failed start must not leave one instrumentor patched against providers
    which are about to be shut down. Both calls are attempted, each behind its
    own guard: this runs precisely when something in the stack is broken, and a
    cleanup which raises would fail the process telemetry promised never to fail.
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
