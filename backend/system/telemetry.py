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

What the SDK cannot be configured to omit is the *content* the two instrumentors
write by default: the full URL with its query string, the client address, the user
agent, the task identifiers, and on a failure the exception text with its
traceback. :class:`PrivacyFilteredSpanExporter` is the one small adapter which
closes that gap: the exporter decorator of the SDK's own documentation, composing
the native exporter and rebuilding every span through the public ``ReadableSpan``
constructor with only what the keep-list allows. It runs on the export thread of
the batch processor, not on the request thread.
"""

import logging
import os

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
#: ``exception.*`` plus ``celery.retry.reason`` carry exception text. Everything a
#: policy cannot name, it drops — so an instrumentor of a later release cannot
#: widen what is exported by adding a name of its own.
SAFE_ATTRIBUTES = (
    "http.request.method", "http.response.status_code", "error.type",
    "celery.action", "celery.task_name",
)

#: The name of a span whose content could not be read at all, so that neither its
#: attributes nor its name — which is content too — reach the store.
UNVERIFIED_SPAN_NAME = "telemetry.unverified"

#: The resource attribute the role name below is a default for, and the name the
#: initialization reports back.
SERVICE_NAME_ATTRIBUTE = "service.name"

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
#: *before* aggregation, which is where the memory a View saves is saved.
HTTP_DURATION_ATTRIBUTE_KEYS = frozenset({
    "http.request.method", "url.scheme", "http.route",
    "http.response.status_code", "error.type"})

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
#: twin is projected by its own View onto the three names of its own convention
#: which identify nothing (its whitelist also offers ``http.url``,
#: ``http.target``, ``http.host``, ``http.server_name`` and ``net.host.port``) with
#: the same buckets, scaled to its unit. Both streams are then safe, and only the
#: one the opt-in selects is ever recorded.
LEGACY_HTTP_SERVER_DURATION = "http.server.duration"
LEGACY_HTTP_DURATION_ATTRIBUTE_KEYS = frozenset({
    "http.method", "http.status_code", "http.scheme"})
#: The stable boundaries above scaled to the milliseconds of the legacy
#: instrument. Written out instead of multiplied at import: they are a fixed
#: specification, and a test asserts they still match the tuple above.
LEGACY_HTTP_DURATION_BOUNDARIES = (
    5.0, 10.0, 25.0, 50.0, 75.0, 100.0, 250.0, 400.0, 500.0, 750.0, 1000.0,
    2500.0, 5000.0, 7500.0, 10000.0)

#: Metrics of the two instrumentors which are dropped by a native
#: ``DropAggregation`` View, with what each would export. Dropped before
#: aggregation rather than exported and cleaned afterwards, and not replaced:
#: ``system.capacity_telemetry`` owns the task evidence authoritatively already,
#: and a second collector measuring it differently is what the review of the first
#: attempt at this issue rejected.
#:
#: ``flower.task.runtime.seconds`` labels every observation with the task name and
#: the *worker hostname*, and it is not replaced: the task evidence stays with the
#: existing collector of ``system.capacity_telemetry``.
#: ``http.server.active_requests`` is the concurrency gauge of the Django
#: instrumentor: no question of this deployment is answered by an active-request
#: series, and with the stable opt-in off its dimensions include ``http.host``,
#: which is a value the caller sends.
DROPPED_METRICS = ("flower.task.runtime.seconds",
                   "http.server.active_requests")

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
    here, has no endpoint to export to, is missing its packages, or is already
    installed. A missing package or endpoint is logged and leaves telemetry off:
    this integration is additive and never fails the process which asked for it.
    """
    global _installed_process  # noqa: PLW0603 - one provider set per process
    if not is_enabled():
        return None
    if process not in PROCESS_INSTRUMENTORS:
        raise ValueError("unknown telemetry process %r, expected one of %s"
                         % (process, ", ".join(sorted(PROCESS_INSTRUMENTORS))))

    # Everything below imports the SDK, so the switch above is what keeps the
    # packages out of a deployment which does not ask for telemetry.
    from opentelemetry import metrics, trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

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
        span_exporter, metric_exporter = _native_exporters()
    except ImportError:
        logger.error(
            "%s is set but the OpenTelemetry packages are not installed, so "
            "telemetry stays off. They are pinned in "
            "backend/.requirements/observability.txt.", ENABLE_ENV_VAR)
        return None

    # Plain constructors, and two arguments: the sampler and the resource, both
    # below. The limits, the batch bounds and the reader interval are not passed
    # at all — their environment handling is in the SDK already, including the
    # per-process identity which keeps the cumulative metric streams of the
    # several workers apart at the store (#1778).
    resource = Resource.create(_role_attributes(process))
    provider = TracerProvider(sampler=_sampler(), resource=resource)
    provider.add_span_processor(BatchSpanProcessor(
        PrivacyFilteredSpanExporter(span_exporter)))
    trace.set_tracer_provider(provider)
    metrics.set_meter_provider(_meter_provider(metric_exporter))

    _instrument(process)
    _installed_process = process
    applied = {
        "process": process,
        "service_name": resource.attributes.get(SERVICE_NAME_ATTRIBUTE),
        "sampler": type(provider.sampler).__name__,
        "instrumentors": list(PROCESS_INSTRUMENTORS[process]),
        "dropped_metrics": list(DROPPED_METRICS),
    }
    logger.info("opentelemetry enabled for '%s': %s", process, applied)
    return applied


def shutdown_telemetry() -> None:
    """Flush and stop the export pipelines of this process.

    Called from ``worker_process_shutdown``, so the buffered spans and the last
    cumulative metric point of a worker child survive a clean stop. What the
    pinned SDK guarantees there is one bounded shutdown per provider, and no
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
    """Export only what the policy allows, without touching SDK state.

    The pre-export boundary ADR-0003 requires: sensitive content may not be sent
    somewhere else to be cleaned, so it is dropped in the process which produced
    it. This is the exporter decorator the OpenTelemetry documentation describes
    for exactly that — it *composes* the native OTLP/HTTP exporter and hands it
    freshly built ``ReadableSpan`` objects, so nothing here edits a field, a
    write-once flag or any other state of the SDK, and nothing here queues,
    retries or buffers: the bounds of the batch processor in front of it and the
    timeout of the exporter behind it are the contract.

    It runs on the export thread of the batch processor, and only for a span the
    sampler kept. The policy covers the whole exported shape and not only the
    headers — attributes are kept by name, an event keeps its name but never its
    attributes (which are the exception type, text and traceback), a link survives
    only if every one of its attribute names is safe, the status keeps its code and
    loses its description, and the span name stays what upstream produced, because
    those names are what the correlation reads. The table of what that leaves is in
    ``docs/source/development/observability-integration.rst``.

    An exporter must never break what it exports, and a failure here must not read
    as a silently missing span either, so a read which raises exports the span with
    no content at all and the fixed :data:`UNVERIFIED_SPAN_NAME`, next to an
    ``logger.error`` saying so.
    """

    def __init__(self, delegate):
        self._delegate = delegate

    def export(self, spans):
        return self._delegate.export([self._filtered(span) for span in spans])

    def shutdown(self):
        return self._delegate.shutdown()

    def force_flush(self, timeout_millis=30000):
        return self._delegate.force_flush(timeout_millis)

    def _filtered(self, span):
        from opentelemetry.sdk.trace import Event, ReadableSpan, Status

        try:
            attributes = {key: value
                          for key, value in dict(span.attributes or {}).items()
                          if key in SAFE_ATTRIBUTES}
            links = [link for link in (span.links or ())
                     if all(key in SAFE_ATTRIBUTES
                            for key in dict(link.attributes or {}))]
            # the name of the event survives, its attributes never
            events = [Event(name=event.name, attributes={},
                            timestamp=event.timestamp)
                      for event in (span.events or ())]
            status = Status(span.status.status_code)
        except Exception:  # noqa: BLE001 - telemetry never breaks an export
            logger.exception("telemetry dropped the content of a span which "
                             "could not be checked")
            return ReadableSpan(
                name=UNVERIFIED_SPAN_NAME, context=span.context,
                parent=span.parent, resource=span.resource, kind=span.kind,
                start_time=span.start_time, end_time=span.end_time,
                instrumentation_scope=span.instrumentation_scope)
        return ReadableSpan(
            name=span.name, context=span.context, parent=span.parent,
            resource=span.resource, attributes=attributes, events=events,
            links=links, kind=span.kind, status=status,
            start_time=span.start_time, end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope)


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


def _meter_provider(metric_exporter):
    """One periodic reader, and the Views which bound the dimensions first."""
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.metrics.view import (
        DropAggregation, ExplicitBucketHistogramAggregation, View)

    views = [View(
        instrument_name=HTTP_SERVER_DURATION,
        attribute_keys=set(HTTP_DURATION_ATTRIBUTE_KEYS),
        aggregation=ExplicitBucketHistogramAggregation(
            boundaries=HTTP_DURATION_BOUNDARIES)),
        View(
            instrument_name=LEGACY_HTTP_SERVER_DURATION,
            attribute_keys=set(LEGACY_HTTP_DURATION_ATTRIBUTE_KEYS),
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=LEGACY_HTTP_DURATION_BOUNDARIES))]
    views += [View(instrument_name=name, aggregation=DropAggregation())
              for name in DROPPED_METRICS]
    return MeterProvider(
        metric_readers=[PeriodicExportingMetricReader(metric_exporter)],
        views=views)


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

        DjangoInstrumentor().instrument(
            tracer_provider=tracer_provider, meter_provider=meter_provider)
    if "celery" in roles:
        from opentelemetry.instrumentation.celery import CeleryInstrumentor

        CeleryInstrumentor().instrument(
            tracer_provider=tracer_provider, meter_provider=meter_provider)
