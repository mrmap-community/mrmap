"""The optional OpenTelemetry integration of the serving processes (#1779).

MrMap keeps its authoritative operational evidence where it always was: the
per-attempt collector of ``system.capacity_telemetry``, the task profiling, the
slow request dumps, the worker healthcheck and the console logging. What this
module adds on top is the technical half of the picture, and it adds it by
*delegating*: the official Python SDK supplies the providers, the batch span
processor, the periodic metric reader, the sampler, the Views and the OTLP/HTTP
exporters, and the upstream Django and Celery instrumentors supply the spans and
the HTTP server metrics. Nothing below reimplements, subclasses or wraps any of
those.

Two rules hold it together, both from the scope clarification of #1779:

*Configuration before code.* Everything an operator may decide is a standard
``OTEL_*`` variable which the pinned SDK reads itself: the two endpoints, the
sampler and its rate, the queue bounds of the batch processor, the interval of
the metric reader, the export timeout, the temporality, the resource identity,
the span limits and the URLs the server stays out of. :func:`setup_telemetry`
reads exactly one of them by hand, because a manual setup does not ask the SDK
for it - the sampler. There is no configuration parser here, and the declarative
config of ``opentelemetry.sdk._configuration`` is the extra feature this
integration deliberately does not use.

*One switch, off by default.* With ``MRMAP_OTEL_ENABLED`` unset the function
returns before its first ``opentelemetry`` import: no library is patched, no
provider is created, no exporter thread is started, no name is resolved and no
socket is opened.

What the SDK cannot be configured to omit is the *content* the two upstream
instrumentors write by default: the full URL with its query string, the client
address, the user agent, the message and correlation identifiers of a task, and
on a failure the exception text with its traceback.
:class:`PrivacySpanProcessor` is the one small adapter which closes that gap
through the public ``add_span_processor`` seam, and the only policy code here. It
is a keep-list, not a framework: content which was not reviewed does not leave
the process.
"""

import logging
import os

logger = logging.getLogger(__name__)

#: The single MrMap-specific setting. Off unless it says otherwise.
ENABLE_ENV_VAR = "MRMAP_OTEL_ENABLED"

#: The one variable read by hand: ``TracerProvider`` consults the environment for
#: the sampler only when the argument is omitted, and its fallback there is
#: ``AlwaysOnSampler``. Sampling 100 % of a public deployment is not a default to
#: boot a process with, so the rate is resolved here and nothing else is.
SAMPLER_ARG_ENV_VAR = "OTEL_TRACES_SAMPLER_ARG"

#: The starting rate ADR-0003 proposes. A starting hypothesis, not a measured
#: tuning value; ``OTEL_TRACES_SAMPLER_ARG`` overrides it.
DEFAULT_SAMPLE_RATE = 0.01

#: Read together with the sampler, for the same reason: ``Resource.create`` lets the
#: attributes it is *passed* outrank the ones the ``otel`` detector reads, so naming
#: the role unconditionally would outrank the deployment's own name. The role is a
#: default, and these two lines are what keep it one.
SERVICE_NAME_ENV_VAR = "OTEL_SERVICE_NAME"
RESOURCE_ATTRIBUTES_ENV_VAR = "OTEL_RESOURCE_ATTRIBUTES"

#: Attribute names which may leave this process, whatever instrumentor wrote
#: them. A keep-list, because the SDK has no switch which omits what the upstream
#: instrumentors collect: ``url.full``, ``url.path``, ``url.query``, the client
#: address, the user agent and the port identify a request and its caller,
#: ``messaging.*`` and the remaining ``celery.*`` names carry task identifiers and
#: user-supplied arguments, and the ``exception.*`` names carry the text and the
#: traceback. Everything the policy cannot name, it drops - so an instrumentor of
#: a later release cannot widen what is exported by adding an attribute of its
#: own.
SAFE_ATTRIBUTES = (
    "http.request.method", "http.response.status_code", "error.type",
    "celery.action", "celery.task_name", "celery.retry.reason",
)

#: The name of a span whose content could not be read at all, so that neither its
#: attributes nor its name - which is content too - reach the store. A fixed
#: literal keeps such a span visible in the store as the failure it is.
UNVERIFIED_SPAN_NAME = "telemetry.unverified"

#: The stable HTTP semantic convention metric of the request duration, which the
#: Django instrumentor records for every request, sampled or not. It is the stream
#: the comparison against the slow-request dump (#1781) reads, which is why its
#: buckets are pinned below rather than left to the instrumentor's advisory.
HTTP_SERVER_DURATION = "http.server.request.duration"

#: The duration buckets of ADR-0003, in seconds. The 0.4 s entry is the boundary
#: that comparison needs; the implicit final bucket is +Inf.
HTTP_DURATION_BOUNDARIES = (
    0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.4, 0.5, 0.75, 1, 2.5, 5, 7.5,
    10)

#: The dimensions of that histogram which may identify a caller or raise the
#: cardinality of the store without answering a question: the client address, the
#: user agent, the negotiated protocol and the port are projected away *before*
#: aggregation, which is where the memory a View saves is saved. A cardinality cap
#: is therefore not configured on top of this list.
HTTP_DURATION_ATTRIBUTE_KEYS = frozenset({
    "http.request.method", "url.scheme", "http.route",
    "http.response.status_code", "error.type"})

#: Metrics of the upstream instrumentors whose dimensions a View cannot make safe,
#: with what each would leak. Dropped natively instead of exported and cleaned
#: afterwards, and not replaced: ``system.capacity_telemetry`` owns that evidence
#: authoritatively already, and a second collector measuring it differently is
#: what the review of #1847 rejected.
UNSAFE_METRICS = {
    # opentelemetry-instrumentation-celery 0.66b2 labels every task runtime
    # observation with the task name and the worker hostname.
    "flower.task.runtime.seconds": "task name and worker hostname",
}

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

#: The role this process installed telemetry for, or ``None``. The global providers
#: of the SDK are write-once, so one provider set per process is the contract, and
#: this marker is what makes a second call a logged no-op: the module never touches
#: the SDK's private "already set" flags to force a second set through.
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
    ``MrMap.celery``; the ASGI websocket server installs nothing.

    ``process`` names the role and becomes ``service.name``, so the three kinds of
    process are distinguishable at the store. It is the only value the SDK is not
    configured from by itself; everything else comes from the standard ``OTEL_*``
    variables, listed with their pinned defaults in
    ``docs/source/development/observability-integration.rst``.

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
    # below. The limits, the batch bounds and the reader interval are not passed at
    # all: their environment handling is in the SDK already.
    resource = Resource.create(_role_attributes(process))
    provider = TracerProvider(sampler=_sampler(), resource=resource)
    # Added first, so it runs before the batch processor hands the span to the
    # exporter: what leaves the process is what the adapter below left behind.
    provider.add_span_processor(PrivacySpanProcessor())
    provider.add_span_processor(BatchSpanProcessor(span_exporter))
    trace.set_tracer_provider(provider)
    metrics.set_meter_provider(_meter_provider(metric_exporter))

    _instrument(process)
    _installed_process = process
    applied = {
        "process": process,
        "service_name": resource.attributes.get("service.name"),
        "sampler": type(provider.sampler).__name__,
        "instrumentors": list(PROCESS_INSTRUMENTORS[process]),
        "dropped_metrics": sorted(UNSAFE_METRICS),
    }
    logger.info("opentelemetry enabled for '%s': %s", process, applied)
    return applied


def shutdown_telemetry() -> None:
    """Flush and stop the export pipelines of this process.

    Called from ``worker_process_shutdown``, so the buffered spans and the last
    cumulative metric point of a worker child survive a clean stop. What the pinned
    SDK guarantees there is one bounded shutdown per provider, and no deadline;
    nothing here claims one, and a hard kill loses the buffer exactly as the
    un-flushed attempt buffer of ``capacity_telemetry`` does.

    The gunicorn HTTP workers deliberately do not call it: ``graceful_timeout``
    already lets a worker finish the request in flight and the batch processor's
    at most one schedule interval of buffered spans rides in that same window, so a
    second, own shutdown would only trade a possibly unbounded wait for the seconds
    of coverage a kill costs.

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


class PrivacySpanProcessor:
    """Drop every span attribute, event and link which may carry content.

    The one adapter of this integration, and the last place inside the process
    where it can still be done: ADR-0003 does not allow sending raw telemetry
    somewhere else to be cleaned, and the SDK cannot be configured to omit what the
    two upstream instrumentors write. It is registered through the public
    ``add_span_processor`` *ahead of* the batch processor and acts on ``on_end``,
    which the SDK calls with the readable span as it ends, before handing it on -
    the only moment after which nothing is added any more, since the instrumentors
    fill the span while the request or the task runs. It never samples: the
    processors of the SDK already drop an unsampled span before an exporter sees it,
    so this filters content only.

    The policy, on the whole exported shape and not only the headers:

    *   an attribute survives only if :data:`SAFE_ATTRIBUTES` names it;
    *   an event keeps its name - the only one the instrumentors add is the SDK's
        ``exception`` event, whose name is a fixed literal - and never its
        attributes, which are the exception type, its text and its traceback;
    *   a link survives only when every one of its attribute names is safe, which
        today means no link at all: the Celery instrumentor adds links only when
        ``use_span_links`` is asked for, and it is not;
    *   the status description is dropped, because the SDK puts
        ``"<ExceptionType>: <text>"`` there;
    *   the span name stays what upstream gave it. A Django server span is named
        ``"<METHOD> <route template>"`` from the resolver, never from the request
        path, and a Celery span ``"run/<task name>"`` - registered first-party
        names, which the policy allows as content anyway and whose rewrite would
        break the correlation they exist for;
    *   the resource keeps what :func:`setup_telemetry` and the operator's own
        variables put there: no host, cloud or process detector is enabled, so no
        address, container id or user name enters it either.

    A span processor must never break the request or the task it observes, so a
    read which raises costs the span its content instead of propagating: no
    attributes, no event, no link, no status description, and the fixed
    :data:`UNVERIFIED_SPAN_NAME` in place of a name which was not verified either.
    The failure goes to ``logger.error`` and not to the SDK's own diagnostics, which
    would re-enter this processor while the span's fields were only half read.

    The span is filtered rather than dropped, because raising here would leave the
    batch processor after it never called - which drops the span, but as a silent
    hole in the data rather than as one row a reader can see is a redaction failure.
    """

    def on_start(self, span, parent_context=None) -> None:
        # Nothing to remove yet: the instrumentors have only just started to
        # collect and add the rest while the span records.
        return None

    def on_end(self, span) -> None:
        from opentelemetry.sdk.trace import (
            BoundedAttributes, BoundedList, Event, Status)

        try:
            attributes = {key: value
                          for key, value in dict(span.attributes or {}).items()
                          if key in SAFE_ATTRIBUTES}
            links = [link for link in (span.links or ())
                     if all(key in SAFE_ATTRIBUTES
                            for key in dict(link.attributes or {}))]
            events = [Event(name=event.name, attributes={},
                            timestamp=event.timestamp)
                      for event in (span.events or ())]
            # Replace the fields rather than edit them: the span froze its own
            # collections before ``on_end`` ran, the attributes of an event are
            # immutable by design, and the SDK offers no seam for a filtered
            # readable span. These names are the known, deliberate dependency of
            # this method on the pinned SDK.
            span._attributes = BoundedAttributes(maxlen=None, attributes=attributes)
            span._events = BoundedList.from_seq(len(events), events)
            span._links = BoundedList.from_seq(len(links), links)
            status = span.status
            if status is not None and status.description:
                span._status = Status(status.status_code)
        except Exception:  # noqa: BLE001 - telemetry never breaks a request
            logger.error("telemetry dropped the content of a span which could "
                         "not be checked", exc_info=True)
            # Letting this raise would leave the batch processor never called,
            # which is a dropped span - but it would also propagate into the
            # request or task which created it, and telemetry is never worth
            # that. So the span leaves with nothing on it: no attributes, no
            # event, no link, no status description, and not its name either,
            # since that is content which was not verified either.
            span._attributes = BoundedAttributes(maxlen=None, attributes={})
            span._events = BoundedList(0)
            span._links = BoundedList(0)
            span._status = Status()
            span._name = UNVERIFIED_SPAN_NAME

    def _on_ending(self, span) -> None:
        # Nothing to remove at this moment which ``on_end`` will not see anyway.
        return None

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis=30000) -> bool:
        return True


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

    ``service.name`` is the only thing this module puts on the resource, and it is a
    default: ``Resource.create`` ranks the attributes it is *passed* above those the
    ``otel`` detector reads from ``OTEL_SERVICE_NAME`` and
    ``OTEL_RESOURCE_ATTRIBUTES``, so naming the role unconditionally would outrank an
    operator who wants one name for the whole fleet. The per-process
    ``service.instance.id`` which keeps the cumulative streams of the several workers
    apart at the store (#1778) is added by the SDK itself, so nothing here has to.
    """
    if (os.environ.get(SERVICE_NAME_ENV_VAR) or "").strip():
        return {}
    keys = (attribute.split("=", 1)[0].strip() for attribute in
            (os.environ.get(RESOURCE_ATTRIBUTES_ENV_VAR) or "").split(","))
    if "service.name" in keys:
        return {}
    return {"service.name": "mrmap-%s" % process}


def _native_exporters():
    """The two native OTLP/HTTP exporters, constructed plainly.

    No subclass, no retry loop, no null exporter and no own buffer: the queue
    bounds, the timeout and the failure behaviour of the pinned SDK are the
    contract, and the SDK's own diagnostics are the operator's diagnostics. The
    ``ImportError`` is left to the caller, which can tell "not installed" apart from
    a misconfiguration.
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
    a second source of truth for one decision. Baggage is never propagated either -
    see :func:`_instrument`.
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
            boundaries=list(HTTP_DURATION_BOUNDARIES)))]
    views += [View(instrument_name=name, aggregation=DropAggregation())
              for name in sorted(UNSAFE_METRICS)]
    return MeterProvider(
        metric_readers=[PeriodicExportingMetricReader(metric_exporter)],
        views=views)


def _instrument(process: str) -> None:
    """Call the upstream instrumentors this role needs, directly and once.

    The Django instrumentor inserts its middleware into ``settings.MIDDLEWARE``,
    which is why the entry points call this before Django builds the chain, and it
    reads ``OTEL_PYTHON_DJANGO_EXCLUDED_URLS`` itself when no ``excluded_urls``
    argument is passed: the native form is left in place rather than duplicated, so
    an operator narrows the server instrumentation by naming a regex list there and
    matching it against the absolute URL the middleware builds.

    The Celery instrumentor connects its signals, the same ones ``MrMap.celery``
    already uses for its connection hygiene, and that is the whole propagation path
    from a publishing process to the worker which runs the task. With client
    instrumentation deferred, no outbound request - the OGC fetches included - ever
    carries a trace header: nothing injects one.

    Baggage is never propagated. The SDK's own ``OTEL_PROPAGATORS`` would default to
    ``tracecontext,baggage``, and baggage is what would let whoever publishes a task
    name a key that travels to the worker and back into a response; the reference
    deployment therefore pins that variable to ``tracecontext`` in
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
