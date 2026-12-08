"""Behavioural tests of the optional OpenTelemetry integration (#1779).

These run the *real* pinned SDK: the real providers, the real sampler, the real
View projection, the real batch processor and the real instrumentor calls. Only
the OTLP/HTTP transport is replaced, by the SDK's own in-memory span collector
plus a recording subclass of the SDK's own ``MetricExporter`` - a unit test must
not open a socket to a store, and everything above the transport is production
code of ``system.telemetry``, including the privacy adapter of the exporter.

The enabled integration installs the *global* providers of the SDK, which are
write-once per process, so exactly one class brings them up. That class
unstruments what the upstream instrumentors patched and restores
``settings.MIDDLEWARE``, so the rest of the suite is unaffected. The other
classes only call functions.
"""

import builtins
import importlib
import os
import pathlib
import re
from unittest import skipUnless
from unittest.mock import patch

from celery.signals import (beat_init, worker_process_init,
                            worker_process_shutdown, worker_shutdown)
from django.test import SimpleTestCase

from system import telemetry

OTEL_INSTALLED = importlib.util.find_spec("opentelemetry.sdk.trace") is not None
OTEL_ENDPOINTS = {
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://traces.invalid:10428/traces",
    "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT": "http://metrics.invalid:8428/metrics",
}
# one level above the bind mount of the backend suite; present on a checkout,
# absent inside the QA image, which is why the deployment tests below skip
COMPOSE_FILE = pathlib.Path(__file__).resolve().parents[4] / "docker-compose.yml"
EDGE_CONF = (pathlib.Path(__file__).resolve().parents[4]
             / "docker" / "nginx" / "mrmap.conf")

# The two instrumentation scopes whose spans and metrics the privacy policy of
# ``system.telemetry`` allows out of the process. A tracer or meter named after this
# test module is a scope the policy cannot vouch for, so the shapes the policy is
# meant to keep are recorded through the scopes of the two reviewed instrumentors;
# the module scope stays what the drop tests of an unreviewed scope use.
DJANGO_SCOPE = "opentelemetry.instrumentation.django"
CELERY_SCOPE = "opentelemetry.instrumentation.celery"


def _collecting_exporters():
    """The SDK's span collector plus a recording metric exporter."""
    from opentelemetry.sdk.metrics.export import (
        MetricExportResult, MetricExporter)
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter)

    class RecordingSpanExporter(InMemorySpanExporter):
        def __init__(self):
            super().__init__()
            self.shutdown_called = False

        def shutdown(self):
            super().shutdown()
            self.shutdown_called = True

    class RecordingMetricExporter(MetricExporter):
        def __init__(self):
            super().__init__()
            self.exported = []
            self.shutdown_called = False

        def export(self, metrics_data, timeout_millis=10000, **kwargs):
            self.exported.append(metrics_data)
            return MetricExportResult.SUCCESS

        def force_flush(self, timeout_millis=10000, **kwargs):
            return True

        def shutdown(self, timeout_millis=30000, **kwargs):
            self.shutdown_called = True
            return None

    return RecordingSpanExporter(), RecordingMetricExporter()


class TelemetryPolicyTests(SimpleTestCase):
    """The switch, the tables and the policy - without any provider involved."""

    def test_the_switch_is_off_unless_a_deployment_says_otherwise(self):
        for value, expected in [(None, False), ("", False), ("false", False),
                                ("0", False), ("no", False), ("off", False),
                                ("1", True), ("true", True), ("TRUE", True),
                                ("on", True), (" yes ", True)]:
            with self.subTest(value=value):
                environ = {} if value is None else {telemetry.ENABLE_ENV_VAR: value}
                self.assertEqual(telemetry.is_enabled(environ), expected)

    def test_only_reviewed_attribute_names_may_travel(self):
        for key in ("http.request.method", "http.response.status_code",
                    "celery.action", "celery.task_name"):
            with self.subTest(key=key):
                self.assertIn(key, telemetry.SAFE_ATTRIBUTES)
        # a name of either instrumentor which identifies a caller, a request or a
        # task, or which carries text somebody else supplied - plus any name a
        # later release might add. ``error.type`` is on the rejected side on both
        # signals although the instrumentor writes it on every 5xx: ``wsgi`` sets
        # it to ``type(ex).__qualname__`` of whatever the application raised, and
        # a View cannot bound a value (test_the_http_dimensions_are_the_reviewed
        # _safe_ones).
        for key in ("url.full", "url.path", "url.query", "url.scheme", "http.url",
                    "http.target", "http.route", "http.host", "http.server_name",
                    "http.client_ip", "http.user_agent", "http.flavor",
                    "http.request_content_length", "http.response_content_length",
                    "net.host.name", "net.peer.ip", "net.sock.peer.addr",
                    "client.address", "server.port", "network.protocol.version",
                    "user_agent.original", "messaging.message_id",
                    "messaging.conversation_id", "messaging.destination",
                    "correlation_id", "task_id", "celery.id",
                    "celery.correlation_id", "celery.delivery_info",
                    "celery.routing_key", "celery.retry.reason", "error.type",
                    "exception.message", "exception.stacktrace", "exception.type",
                    "enduser.id", "db.statement", "db.query.text", "SQL", ""):
            with self.subTest(key=key):
                self.assertNotIn(key, telemetry.SAFE_ATTRIBUTES)

    def test_the_slow_request_boundary_is_an_explicit_bucket(self):
        boundaries = list(telemetry.HTTP_DURATION_BOUNDARIES)
        self.assertEqual(boundaries, sorted(set(boundaries)))
        self.assertIn(0.4, boundaries)

    def test_the_http_dimensions_are_the_reviewed_safe_ones(self):
        # a View projects attribute *keys*; it cannot constrain their values. So a
        # dimension survives only when the pinned instrumentor can write nothing but
        # a structurally safe value into it: ``http.route`` comes from the resolver
        # match of the middleware's ``process_view`` - a template of this project's
        # URLconf, never the request path - and ``http.response.status_code`` is the
        # integer of the response. Off the list although the semantic convention
        # names them: ``http.request.method`` (the method token of the request line,
        # text a caller chooses), ``error.type`` (the qualname of whatever the
        # application raised) and ``url.scheme``, which the instrumentor reads from
        # ``environ["wsgi.url_scheme"]`` - a value the WSGI server sets, but one
        # gunicorn overwrites with the ``X-Forwarded-Proto`` of a peer it trusts via
        # ``FORWARDED_ALLOW_IPS``, so it is not positively server-set. A failed
        # request stays identifiable by its status code.
        self.assertEqual(set(telemetry.HTTP_DURATION_ATTRIBUTE_KEYS),
                         {"http.route", "http.response.status_code"})
        self.assertNotIn("http.request.method",
                         telemetry.HTTP_DURATION_ATTRIBUTE_KEYS)
        self.assertNotIn("error.type", telemetry.HTTP_DURATION_ATTRIBUTE_KEYS)
        self.assertNotIn("url.scheme", telemetry.HTTP_DURATION_ATTRIBUTE_KEYS)

    def test_the_unsafe_streams_are_dropped_and_not_replaced(self):
        # an allowlist of what may leave the process, not a denylist of today's
        # names: see the comment on SELECTED_METRICS
        self.assertEqual(
            set(telemetry.SELECTED_METRICS),
            {telemetry.HTTP_SERVER_DURATION, telemetry.LEGACY_HTTP_SERVER_DURATION})
        for name in ("flower.task.runtime.seconds", "http.server.active_requests"):
            with self.subTest(name=name):
                self.assertNotIn(name, telemetry.SELECTED_METRICS)
        # the legacy twin of the duration histogram is *projected*, not dropped, so
        # the safe request-duration stream survives whichever way the native
        # semantic-convention opt-in of the deployment is set. Of the names that
        # convention's whitelist offers, only the integer status code identifies
        # nothing: the method, the URL, the target, the host, the server name, the
        # scheme and the port are all caller- or host-derived text.
        self.assertEqual(set(telemetry.LEGACY_HTTP_DURATION_ATTRIBUTE_KEYS),
                         {"http.status_code"})
        for name in ("http.method", "http.url", "http.target", "http.host",
                     "http.server_name", "http.scheme", "net.host.port"):
            with self.subTest(name=name):
                self.assertNotIn(name, telemetry.LEGACY_HTTP_DURATION_ATTRIBUTE_KEYS)
        self.assertEqual(list(telemetry.LEGACY_HTTP_DURATION_BOUNDARIES),
                         [boundary * 1000
                          for boundary in telemetry.HTTP_DURATION_BOUNDARIES])

    def test_span_names_are_verified_not_matched_on_a_prefix(self):
        """A prefix is not a contract; each part is checked against a registry.

        The route of a Django span name must be a template of this project's
        URLconf and the task of a Celery span name must be registered with the
        Celery app, so neither a raw request path nor the arbitrary sender
        string of an anonymous ``send_task`` can travel.
        """
        from registry.tasks.harvest import sweep_ended_harvest_temp_files

        task = sweep_ended_harvest_temp_files.name
        django = telemetry.DJANGO_INSTRUMENTATION_SCOPE
        celery = telemetry.CELERY_INSTRUMENTATION_SCOPE
        kept = [
            (django, "GET api/schema"),
            (django, "POST api/schema"),
            (django, "GET mrmap-proxy/wms/<uuid:pk>"),
            (django, "GET api/accounts/who-am-i/"),
            (django, "HTTP"),        # the instrumentor's sanitized-method name
            (django, "GET"),         # the bare method of an unresolved request
            (celery, "run/" + task),
            (celery, "apply_async/" + task),
        ]
        dropped = [
            # a raw path with a query string: what an unresolved or look-alike
            # span would carry, and what no prefix check can tell from a route
            (django, "GET /api/v3/services/42?api_key=secret"),
            (django, "GET /any/caller/controlled/path"),
            (django, "get api/schema"),            # not the sanitizer's set
            (django, "GET api/schema/extra"),      # not a template
            (django, "GET api/schema "),           # trailing whitespace
            (django, "telemetry.unverified"),      # only the adapter writes it
            (celery, "run/attacker.controlled.task"),
            (celery, "apply_async/evil/name"),
            (celery, "run/" + task + "/../../x"),
            (celery, "received/" + task),          # not one of the two shapes
            (celery, "run/"),                      # no name behind the prefix
        ]
        for scope, name in kept:
            with self.subTest(kept=name):
                self.assertTrue(telemetry._is_safe_span_name(scope, name))
        for scope, name in dropped:
            with self.subTest(dropped=name):
                self.assertFalse(telemetry._is_safe_span_name(scope, name))

    def test_the_route_templates_are_the_ones_django_would_match(self):
        """The projection reads the real URLconf, joins included.

        These are the exact strings ``request.resolver_match.route`` carries -
        a ``path()`` route of the root URLconf, one with a converter, one below
        an ``include()`` where the prefixes are joined, and the empty leaf of
        the admin index - so the join cannot silently drift from the pinned
        Django without a span of a working request disappearing.
        """
        routes = telemetry._verified_route_templates()
        for route in ("api/schema", "mrmap-proxy/wms/<uuid:pk>",
                      "api/accounts/who-am-i/", "django-admin/"):
            with self.subTest(route=route):
                self.assertIn(route, routes)

    def test_attribute_values_are_projected_from_closed_sets(self):
        """A safe name does not make an arbitrary value safe.

        The four surviving names each have a closed value set - the method
        tuple, an integer status, the two Celery action constants, and the
        task registry - so a secret or a piece of PII under an allowlisted
        name is refused by the projection rather than recognized by a scanner.
        """
        from registry.tasks.harvest import sweep_ended_harvest_temp_files

        task = sweep_ended_harvest_temp_files.name
        cases = [
            ("http.request.method", "GET", True),
            ("http.request.method", "get", False),
            ("http.request.method", "GET;sessionid=abc", False),
            ("http.request.method", ["GET"], False),
            ("http.response.status_code", 200, True),
            ("http.response.status_code", True, False),
            ("http.response.status_code", 999, False),
            ("http.response.status_code", "200", False),
            ("celery.action", "run", True),
            ("celery.action", "apply_async", True),
            ("celery.action", "retried", False),
            ("celery.task_name", task, True),
            ("celery.task_name", "Bearer eyJhbGciOiJIUzI1NiJ9.eyJhZG0iOjF9.sig",
             False),
            ("celery.task_name", task + "/../../x", False),
            ("celery.task_name", 42, False),
            # not even on the name list, so never reached - asserted anyway
            ("error.type", "ValueError", False),
        ]
        for key, value, safe in cases:
            with self.subTest(key=key, value=value):
                self.assertEqual(telemetry._is_safe_attribute(key, value), safe)

    def test_the_resource_is_written_attribute_by_attribute(self):
        """No detector runs, so no name this module does not write can travel.

        The resource rides on *every* span and every metric point of the process, so
        it is built here rather than filtered from what ``Resource.create`` and the
        SDK's entry point detectors assembled: neither a ``host.name``, ``process.*``
        or ``os.*`` of a detector nor anything a later release of one invents can
        reach a store, and the SDK metadata cannot be forged from the environment.
        """
        import uuid as uuid_module

        from opentelemetry.sdk.version import __version__ as sdk_version

        with patch.dict(os.environ, {}, clear=True):
            attributes = dict(telemetry._resource("worker").attributes)
        self.assertEqual(
            set(attributes),
            {"service.name", "service.instance.id", "service.version",
             "telemetry.sdk.name", "telemetry.sdk.language",
             "telemetry.sdk.version"})
        self.assertEqual(attributes["service.name"], "mrmap-worker")
        self.assertEqual(attributes["telemetry.sdk.name"], "opentelemetry")
        self.assertEqual(attributes["telemetry.sdk.language"], "python")
        self.assertEqual(attributes["telemetry.sdk.version"], sdk_version)
        # the application's own version, from the generated projection of the root
        # VERSION file - not from a variable a deployment could set
        from MrMap.version import VERSION

        self.assertEqual(attributes["service.version"], VERSION)
        # the native shape of the SDK's own detector, so a store cannot tell the
        # two apart
        self.assertEqual(uuid_module.UUID(attributes["service.instance.id"]).version,
                         4)

    def test_the_instance_id_is_generated_here_and_never_inherited(self):
        """A shared ``service.instance.id`` would collapse the cumulative streams.

        #1778 reads this identity to keep the writers of one role apart - the forked
        gunicorn children, the worker pool, the beat scheduler. A value read from the
        environment, or one provider shared by a fork, would silently merge their
        cumulative points, so the name is generated per call and per process.
        """
        import uuid as uuid_module

        with patch.dict(os.environ, {}, clear=True):
            first = telemetry._resource("worker").attributes
            second = telemetry._resource("worker").attributes
        self.assertNotEqual(first["service.instance.id"],
                            second["service.instance.id"])
        for attributes in (first, second):
            self.assertEqual(
                uuid_module.UUID(attributes["service.instance.id"]).version, 4)

    def test_the_operators_service_name_is_the_only_input_it_takes(self):
        """The one lever over the identity of the telemetry, and its boundary.

        ``OTEL_SERVICE_NAME`` is operator content of this process' own environment -
        the same environment which chooses the two endpoints and the sampler's rate,
        and which no caller of the application can write to. The SDK's
        ``OTEL_RESOURCE_ATTRIBUTES`` is deliberately *not* read: it names any
        attribute, so honouring it would let the environment override the SDK
        metadata and the instance id.
        """
        with patch.dict(os.environ, {
                telemetry.SERVICE_NAME_ENV_VAR: "  mrmap-fleet-a  ",
                "OTEL_RESOURCE_ATTRIBUTES": "service.name=from.attributes,"
                                            "telemetry.sdk.name=other,"
                                            "host.name=worker-7"}):
            attributes = dict(telemetry._resource("worker").attributes)
        self.assertEqual(attributes["service.name"], "mrmap-fleet-a")
        self.assertEqual(attributes["telemetry.sdk.name"], "opentelemetry")
        self.assertNotIn("host.name", attributes)
        with patch.dict(os.environ, {telemetry.SERVICE_NAME_ENV_VAR: "   "}):
            self.assertEqual(telemetry._service_name("beat"), "mrmap-beat")

    def test_no_request_is_instrumented_twice(self):
        # one role table, and no role for the ASGI server: it answers only /ws/,
        # whose tracing is deferred, while HTTP answers go to the WSGI server
        self.assertEqual(telemetry.PROCESS_INSTRUMENTORS,
                         {"http": ("django", "celery"),
                          "worker": ("celery",),
                          "beat": ("celery",)})

    def test_the_adapter_touches_no_private_state_of_the_sdk(self):
        """The whole integration goes through public seams.

        The first attempt at this issue reset the write-once provider flags of the
        SDK and edited the fields of a span in place. Both are gone, and a re-run
        of either would read as an unreadable provider or a half written span, so
        the source is checked for them rather than trusted.
        """
        source = pathlib.Path(
            importlib.util.find_spec("system.telemetry").origin
        ).read_text(encoding="utf-8")
        for private in ("_TRACER_PROVIDER_SET_ONCE", "_METER_PROVIDER_SET_ONCE",
                        "_SET_TRACE_APP", "span._attributes", "span._events",
                        "span._links", "span._status", "span._name",
                        "_at_fork_reinit", "_release_once"):
            with self.subTest(private=private):
                self.assertNotIn(private, source)

    def test_the_deferred_instrumentors_are_not_even_named(self):
        source = importlib.util.find_spec("system.telemetry")
        with open(source.origin, encoding="utf-8") as handle:
            text = handle.read()
        for deferred in ("opentelemetry.instrumentation.psycopg",
                         "opentelemetry.instrumentation.redis",
                         "opentelemetry.instrumentation.requests",
                         "opentelemetry.instrumentation.asgi",
                         "opentelemetry.instrumentation.wsgi",
                         "opentelemetry.exporter.otlp.proto.http.log_exporter"):
            with self.subTest(deferred=deferred):
                self.assertNotIn(deferred, text)
        # and the deferred ones are not even installed: the requirements pin
        # names only what the integration calls, so no deployment can enable one
        # of them by configuration alone. (``wsgi`` arrives as a hard dependency
        # of the Django instrumentor and is named above for that reason: the
        # module must not use it, not even by name.)
        for package in ("opentelemetry.instrumentation.psycopg",
                        "opentelemetry.instrumentation.psycopg2",
                        "opentelemetry.instrumentation.redis",
                        "opentelemetry.instrumentation.requests",
                        "opentelemetry.instrumentation.asgi"):
            with self.subTest(package=package):
                self.assertIsNone(importlib.util.find_spec(package))

    def test_the_sampler_is_parent_based_at_the_configured_rate(self):
        for value, rate in [(None, telemetry.DEFAULT_SAMPLE_RATE),
                            ("", telemetry.DEFAULT_SAMPLE_RATE),
                            ("1.0", 1.0), ("0.0", 0.0)]:
            environ = {} if value is None else {telemetry.SAMPLER_ARG_ENV_VAR: value}
            with self.subTest(value=value):
                with patch.dict("os.environ", environ, clear=True):
                    description = telemetry._sampler().get_description()
                self.assertIn("ParentBased", description)
                self.assertIn("TraceIdRatioBased{%s}" % rate, description)

    def test_an_unusable_rate_falls_back_to_the_starting_rate_and_says_so(self):
        for bad in ("0.01x", "on", "1,0", "1.5", "-1"):
            with self.subTest(value=bad):
                with patch.dict("os.environ",
                                {telemetry.SAMPLER_ARG_ENV_VAR: bad}):
                    with self.assertLogs("system.telemetry",
                                         level="WARNING") as logs:
                        sampler = telemetry._sampler()
                self.assertIn(telemetry.SAMPLER_ARG_ENV_VAR,
                              "\n".join(logs.output))
                self.assertIn("TraceIdRatioBased{%s}"
                              % telemetry.DEFAULT_SAMPLE_RATE,
                              sampler.get_description())

    def test_a_trusted_parent_is_kept_and_a_root_is_decided_by_the_rate(self):
        from opentelemetry.trace import (
            NonRecordingSpan, SpanContext, SpanKind, TraceFlags,
            set_span_in_context)

        with patch.dict("os.environ", {telemetry.SAMPLER_ARG_ENV_VAR: "0.0"}):
            sampler = telemetry._sampler()

        def decision(trace_id, sampled=None, remote=True):
            context = None
            if sampled is not None:
                parent = SpanContext(trace_id=trace_id, span_id=0x1,
                                     is_remote=remote,
                                     trace_flags=TraceFlags(
                                         TraceFlags.SAMPLED if sampled else 0))
                context = set_span_in_context(NonRecordingSpan(parent))
            return sampler.should_sample(context, trace_id, "GET",
                                         SpanKind.SERVER, {}, []).decision

        # the rate decides a local root, and a caller cannot override it
        dropped = decision(2 ** 127 - 1)
        self.assertFalse(dropped.is_sampled())
        self.assertFalse(dropped.is_recording())
        # a producer inside the deployment which was sampled stays sampled, and
        # one which was not stays dropped: internal correlation works, and an
        # empty traceparent from outside never reaches this sampler as sampled
        self.assertTrue(decision(2 ** 127 - 1, sampled=True).is_sampled())
        self.assertFalse(decision(1, sampled=False).is_sampled())

    def test_the_module_itself_imports_nothing_of_the_sdk(self):
        """The disabled path costs no import, so the switch needs no rebuild.

        Asserted on the source, because this test module imports the SDK itself
        and a ``sys.modules`` check would be vacuous here. The subprocess form of
        the same assertion is in the verification log of the pull request.
        """
        import ast

        source = importlib.util.find_spec("system.telemetry")
        with open(source.origin, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        top_level = []
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_level += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_level.append(node.module)
        self.assertEqual([name for name in top_level if "opentelemetry" in name],
                         [])

    def test_both_signals_need_an_endpoint_before_anything_is_built(self):
        for configured in ({}, dict(list(OTEL_ENDPOINTS.items())[:1])):
            with self.subTest(configured=sorted(configured)):
                with patch.dict("os.environ", configured, clear=True):
                    self.assertFalse(telemetry._endpoints_configured())
        with patch.dict("os.environ", OTEL_ENDPOINTS):
            self.assertTrue(telemetry._endpoints_configured())


class TelemetryDisabledTests(SimpleTestCase):
    """The disabled deployment stays out of the SDK entirely."""

    DISABLED = {name: "" for name in list(OTEL_ENDPOINTS)
                + [telemetry.ENABLE_ENV_VAR]}

    def setUp(self):
        # every test here starts from "this process installed nothing"
        telemetry._installed_process = None
        telemetry._install_failed = False

    def tearDown(self):
        telemetry._installed_process = None
        telemetry._install_failed = False

    @patch.dict("os.environ", DISABLED, clear=True)
    def test_setup_returns_none_and_patches_nothing(self):
        from opentelemetry.instrumentation.celery import CeleryInstrumentor
        from opentelemetry.instrumentation.django import DjangoInstrumentor

        before = (DjangoInstrumentor()._is_instrumented_by_opentelemetry,
                  CeleryInstrumentor()._is_instrumented_by_opentelemetry)
        self.assertIsNone(telemetry.setup_telemetry("http"))
        self.assertIsNone(telemetry.setup_telemetry("worker"))
        self.assertIsNone(telemetry.setup_telemetry("beat"))
        self.assertEqual(
            (DjangoInstrumentor()._is_instrumented_by_opentelemetry,
             CeleryInstrumentor()._is_instrumented_by_opentelemetry), before)
        self.assertIsNone(telemetry._installed_process)
        telemetry.shutdown_telemetry()  # a no-op, and it must not raise

    def test_enabled_without_an_endpoint_stays_off_rather_than_guessing(self):
        environment = dict(OTEL_ENDPOINTS)
        environment.pop("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT")
        environment[telemetry.ENABLE_ENV_VAR] = "true"
        with patch.dict("os.environ", environment, clear=True):
            with self.assertLogs("system.telemetry", level="ERROR") as logs:
                self.assertIsNone(telemetry.setup_telemetry("http"))
        self.assertIn("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
                      "\n".join(logs.output))
        self.assertIsNone(telemetry._installed_process)

    def test_enabled_without_the_packages_stays_off(self):
        # the fail-open promise is about the *first* SDK import, not only the
        # exporter: with the packages missing, no ImportError may reach the
        # process which asked for telemetry.
        real_import = builtins.__import__

        def no_opentelemetry(name, *args, **kwargs):
            if name == "opentelemetry" or name.startswith("opentelemetry."):
                raise ImportError("no module named %r" % name)
            return real_import(name, *args, **kwargs)

        with self.assertLogs("system.telemetry", level="ERROR") as logs:
            with patch.dict("os.environ", dict(
                    OTEL_ENDPOINTS, **{telemetry.ENABLE_ENV_VAR: "true"})):
                with patch("builtins.__import__", side_effect=no_opentelemetry):
                    self.assertIsNone(telemetry.setup_telemetry("http"))
        self.assertIn("observability.txt", "\n".join(logs.output))
        self.assertIsNone(telemetry._installed_process)

    def test_enabled_without_the_otlp_exporter_stays_off(self):
        with patch.dict("os.environ", dict(
                OTEL_ENDPOINTS, **{telemetry.ENABLE_ENV_VAR: "true"})):
            with patch("system.telemetry._native_exporters",
                       side_effect=ImportError):
                with self.assertLogs("system.telemetry", level="ERROR") as logs:
                    self.assertIsNone(telemetry.setup_telemetry("http"))
        self.assertIn("observability.txt", "\n".join(logs.output))
        self.assertIsNone(telemetry._installed_process)

    def test_an_unknown_role_is_a_programming_error(self):
        with patch.dict("os.environ", dict(
                OTEL_ENDPOINTS, **{telemetry.ENABLE_ENV_VAR: "true"})):
            with self.assertRaises(ValueError):
                telemetry.setup_telemetry("websocket")


@skipUnless(OTEL_INSTALLED, "the pinned OpenTelemetry packages are not installed")
class TelemetryStartupFailureTests(SimpleTestCase):
    """A failed start leaves no half pipeline and no process global behind.

    The providers of the SDK are write-once, so what a failed start must never
    do is leave one provider installed while the other is missing, or leave an
    instrumentor patched against providers which are gone. The two ``set_*``
    calls of the SDK are recorded here rather than executed: these tests keep
    the process globals of the suite untouched.
    """

    def setUp(self):
        telemetry._installed_process = None
        telemetry._install_failed = False

    def tearDown(self):
        telemetry._installed_process = None
        telemetry._install_failed = False

    def _enabled(self):
        return patch.dict("os.environ", dict(
            OTEL_ENDPOINTS, **{telemetry.ENABLE_ENV_VAR: "true"}))

    def test_a_provider_which_cannot_be_built_installs_no_global_at_all(self):
        # the second provider fails to construct: nothing may have been
        # installed by the first one in the meantime
        installed = []
        with self._enabled(), \
                patch("system.telemetry._native_exporters",
                      return_value=_collecting_exporters()), \
                patch("opentelemetry.trace.set_tracer_provider",
                      side_effect=installed.append), \
                patch("opentelemetry.metrics.set_meter_provider",
                      side_effect=installed.append), \
                patch("opentelemetry.sdk.metrics.MeterProvider",
                      side_effect=RuntimeError("simulated SDK change")), \
                patch("system.telemetry._uninstrument_quietly") as undone, \
                self.assertLogs("system.telemetry", level="ERROR"):
            self.assertIsNone(telemetry.setup_telemetry("http"))
        self.assertEqual(installed, [],
                         "a failed start installed a process global")
        self.assertIsNone(telemetry._installed_process)
        self.assertFalse(telemetry._install_failed,
                         "nothing was installed, so a later call may try again")
        undone.assert_called_once()

    def test_a_failure_after_the_installs_shuts_both_providers_down(self):
        # the instrumentor patching fails with both providers already installed:
        # the handler has to undo the instrumentors *and* drain both providers,
        # or the process keeps exporter threads nothing can stop
        exporters = _collecting_exporters()
        installed = []
        with self._enabled(), \
                patch("system.telemetry._native_exporters",
                      return_value=exporters), \
                patch("opentelemetry.trace.set_tracer_provider",
                      side_effect=installed.append), \
                patch("opentelemetry.metrics.set_meter_provider",
                      side_effect=installed.append), \
                patch("system.telemetry._instrument",
                      side_effect=RuntimeError("simulated instrumentor change")), \
                patch("system.telemetry._uninstrument_quietly") as undone, \
                self.assertLogs("system.telemetry", level="ERROR"):
            self.assertIsNone(telemetry.setup_telemetry("http"))
        self.assertEqual(len(installed), 2,
                         "both providers are built before either is installed")
        self.assertIsNone(telemetry._installed_process)
        undone.assert_called_once()
        # the drain reached both export pipelines: the batch processor hands
        # its shutdown to the exporter behind it, the reader hands its own
        self.assertTrue(exporters[0].shutdown_called,
                        "the span pipeline of the failed start was not drained")
        self.assertTrue(exporters[1].shutdown_called,
                        "the metric pipeline of the failed start was not drained")
        self.assertTrue(telemetry._install_failed,
                        "the drained providers stay as the process globals")

    def test_an_exporter_which_raises_for_another_reason_still_fails_open(self):
        """The promise covers more than a missing package.

        ``_native_exporters`` is where the two OTLP/HTTP constructors run, and a
        constructor can fail for reasons which are not an ``ImportError``: a change
        of the pinned exporter, a value its own environment validation rejects. None
        of them may reach the process which asked for telemetry, and none of them
        happens after a global was written, so this start is still retryable.
        """
        with self._enabled(), \
                patch("system.telemetry._native_exporters",
                      side_effect=RuntimeError("simulated exporter change")), \
                patch("opentelemetry.trace.set_tracer_provider") as set_traces, \
                patch("opentelemetry.metrics.set_meter_provider") as set_metrics, \
                self.assertLogs("system.telemetry", level="ERROR") as logs:
            self.assertIsNone(telemetry.setup_telemetry("http"))
        set_traces.assert_not_called()
        set_metrics.assert_not_called()
        self.assertIsNone(telemetry._installed_process)
        self.assertFalse(telemetry._install_failed,
                         "nothing was installed, so a later call may try again")
        # the operator sees what broke, not just that something did
        self.assertIn("Traceback", "\n".join(logs.output))

    def test_a_start_which_failed_after_the_installs_is_not_retried(self):
        """What the write-once globals leave a process after a late failure.

        The drained providers stay as this process' globals and the SDK will never
        replace them, so a second call must not build a set nothing would use: it is
        a logged no-op and the process runs without telemetry until it is restarted.
        """
        exporters = _collecting_exporters()
        with self._enabled(), \
                patch("system.telemetry._native_exporters",
                      return_value=exporters), \
                patch("opentelemetry.trace.set_tracer_provider"), \
                patch("opentelemetry.metrics.set_meter_provider"), \
                patch("system.telemetry._instrument",
                      side_effect=RuntimeError("simulated instrumentor change")), \
                patch("system.telemetry._uninstrument_quietly"), \
                self.assertLogs("system.telemetry", level="ERROR"):
            self.assertIsNone(telemetry.setup_telemetry("http"))
        self.assertTrue(telemetry._install_failed)

        with self._enabled(), \
                patch("system.telemetry._native_exporters") as native, \
                self.assertLogs("system.telemetry", level="WARNING") as logs:
            self.assertIsNone(telemetry.setup_telemetry("http"))
        native.assert_not_called()
        self.assertIn("write-once", "\n".join(logs.output))


@skipUnless(OTEL_INSTALLED, "the pinned OpenTelemetry packages are not installed")
class TelemetryEnabledTests(SimpleTestCase):
    """The enabled shape, against the real providers, Views and processor."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.conf import settings
        from registry.tasks.harvest import sweep_ended_harvest_temp_files

        # a name the Celery registry really knows, so the projection keeps it
        cls._task = sweep_ended_harvest_temp_files.name
        cls._middleware = list(settings.MIDDLEWARE)
        cls.exporters = _collecting_exporters()
        cls._environment = patch.dict("os.environ", dict(
            OTEL_ENDPOINTS, **{
                telemetry.ENABLE_ENV_VAR: "true",
                telemetry.SAMPLER_ARG_ENV_VAR: "1.0",
                # the role name, not a name of a deployment which happens to
                # share its environment with this test runner
                telemetry.SERVICE_NAME_ENV_VAR: "",
                # the reader thread is not what these tests observe; the metric
                # data is collected explicitly through force_flush()
                "OTEL_METRIC_EXPORT_INTERVAL": "3600000"}))
        cls._environment.start()
        cls._native = patch("system.telemetry._native_exporters",
                            return_value=cls.exporters)
        cls._native.start()
        telemetry._installed_process = None
        telemetry._install_failed = False
        cls.applied = telemetry.setup_telemetry("http")

    @classmethod
    def tearDownClass(cls):
        from django.conf import settings
        from opentelemetry.instrumentation.celery import CeleryInstrumentor
        from opentelemetry.instrumentation.django import DjangoInstrumentor

        # The drain is asserted here rather than in a test method, because these
        # providers *are* the process globals: a shutdown in the middle of the
        # class would take the batch processor of the later tests down with it.
        # A drain must also not reset the marker, which is what keeps a later
        # call from building a second export pipeline on top of the dead one.
        telemetry.shutdown_telemetry()
        if telemetry._installed_process != "http":
            raise AssertionError("draining the pipelines reset the process marker")
        if telemetry.setup_telemetry("http") is not None:
            raise AssertionError("a shutdown made room for a second provider set")

        # both instrumentors patched this process, and leaving them patched would
        # instrument every later test of this runner
        CeleryInstrumentor().uninstrument()
        DjangoInstrumentor().uninstrument()
        settings.MIDDLEWARE = cls._middleware
        cls._native.stop()
        cls._environment.stop()
        telemetry._installed_process = None
        telemetry._install_failed = False
        super().tearDownClass()

    def exported_spans(self):
        # the batch processor of the SDK owns the queue and its own schedule; a
        # test reads what it holds, so it asks for it rather than waiting
        from opentelemetry import trace

        trace.get_tracer_provider().force_flush()
        return self.exporters[0].get_finished_spans()

    def exported_metric_names(self):
        self.assertTrue(self.exporters[1].exported,
                        "nothing ever reached the metric exporter")
        return {metric.name
                for collected in self.exporters[1].exported
                for resource_metrics in collected.resource_metrics
                for scope in resource_metrics.scope_metrics
                for metric in scope.metrics}

    def test_it_installed_what_it_reports(self):
        self.assertIsNotNone(self.applied)
        self.assertEqual(self.applied["process"], "http")
        self.assertEqual(self.applied["service_name"], "mrmap-http")
        self.assertEqual(self.applied["instrumentors"], ["django", "celery"])
        self.assertEqual(self.applied["exported_metrics"],
                         [telemetry.HTTP_SERVER_DURATION,
                          telemetry.LEGACY_HTTP_SERVER_DURATION])
        self.assertEqual(self.applied["sampler"], "ParentBasedTraceIdRatio")

    def test_the_upstream_instrumentors_are_the_ones_in_place(self):
        from django.conf import settings
        from opentelemetry.instrumentation.celery import CeleryInstrumentor
        from opentelemetry.instrumentation.django import DjangoInstrumentor

        self.assertTrue(DjangoInstrumentor()._is_instrumented_by_opentelemetry)
        self.assertTrue(CeleryInstrumentor()._is_instrumented_by_opentelemetry)
        # the instrumentor's own name for the middleware it inserted, so this
        # cannot drift from the release it runs against
        self.assertIn(DjangoInstrumentor()._opentelemetry_middleware,
                      settings.MIDDLEWARE)

    def test_exporter_failures_land_in_the_application_log(self):
        """No second, unconfigured logging path in an enabled process.

        The native exporters hand their failures to the ``opentelemetry.*``
        logger names, which ``LOGGING`` does not cover; left alone, Python
        hands those records to ``logging.lastResort`` on stderr — past the
        handlers of the deployment and away from ``victoria-logs``, the one
        reader of the application logs (#1781). The enabled setup hands the
        two namespaces to the application's own handlers instead.
        """
        import logging

        for name in ("opentelemetry.exporter.otlp.proto",
                     "opentelemetry.exporter.otlp.proto.http"):
            sdk_logger = logging.getLogger(name)
            with self.subTest(name=name):
                self.assertTrue(sdk_logger.handlers,
                                "%s would fall back to lastResort" % name)
                self.assertFalse(sdk_logger.propagate,
                                 "%s would log twice" % name)

    def test_a_second_setup_is_ignored_rather_than_forced_through(self):
        # the global providers of the SDK are write-once, and this module never
        # resets their private "already set" flags to get a second set in
        with self.assertLogs("system.telemetry", level="WARNING"):
            self.assertIsNone(telemetry.setup_telemetry("worker"))
        self.assertEqual(telemetry._installed_process, "http")

    def test_a_span_leaves_the_process_without_content(self):
        from opentelemetry import trace
        from opentelemetry.trace import (SpanContext, SpanKind, Status,
                                         StatusCode, TraceState)

        span = trace.get_tracer(DJANGO_SCOPE).start_span(
            "GET api/schema", kind=SpanKind.SERVER)
        span.set_attributes({
            "url.full": "http://backend/api/v3/services/42?api_key=secret",
            "url.path": "/api/v3/services/42",
            "url.query": "api_key=secret",
            "http.target": "/api/v3/services/42?api_key=secret",
            "http.route": "api/v3/services/<int:pk>/",
            "http.request.method": "GET",
            "http.response.status_code": 500,
            # what `wsgi` writes next to the status code on a 5xx: the class of the
            # exception the application raised, whose instance text can be anything
            "error.type": "ValidationError: invalid email 'user@example.com'",
            "user_agent.original": "curl/8.0",
            "client.address": "10.0.0.5",
            "server.port": 8001,
            "messaging.message_id": "5f2f0a1c-0000-4000-8000-000000000001",
            "celery.task_name": "registry.tasks.harvest_record",
        })
        span.add_event("exception", {
            "exception.message": "psycopg.OperationalError: connection lost",
            "exception.stacktrace": "Traceback (most recent call last): ...",
        })
        # an event of an instrumentor this policy has not reviewed: not its name,
        # and nothing of the attributes it would have carried
        span.add_event("cache.miss", {"cache.key": "cache-key-canary"})
        # a link of the kind the Celery producer instrumentation writes: the
        # context of the publishing span, its trace state and its attributes
        remote_context = SpanContext(
            trace_id=0x7f0000000000000000000000000000f1,
            span_id=0x00000000deadc0de, is_remote=True,
            trace_state=TraceState([("session", "sid-4711")]))
        span.add_link(remote_context, attributes={
            "messaging.system": "redis",
            "messaging.destination.name": "celery",
            "messaging.message_id": "9e9e9e9e-0000-4000-8000-000000000001"})
        span.set_status(Status(StatusCode.ERROR, "divide by zero in serializer"))
        span.end()

        # the collector holds the spans of the earlier tests too; this count is
        # about the one span this test ended
        self.exporters[0].clear()
        finished = self.exported_spans()
        self.assertEqual(len(finished), 1)
        exported = finished[0]
        # the method survives as a member of the closed tuple and the status as
        # an integer; the task name is not in the Celery registry and goes with
        # everything else the policy cannot name positively
        self.assertEqual(dict(exported.attributes),
                         {"http.request.method": "GET",
                          "http.response.status_code": 500})
        # the event of the SDK keeps its name and nothing else: its attributes are
        # the exception type, its text and its traceback
        self.assertEqual([event.name for event in exported.events], ["exception"])
        for event in exported.events:
            self.assertEqual(dict(event.attributes or {}), {})
        # a link is not rewritten but left out: its context, its trace state and
        # its attributes are all values of the peer, and the correlation of #1781
        # reads the trace id of the span itself rather than a link
        self.assertEqual(list(exported.links), [])
        self.assertIsNone(exported.status.description)
        # the name of the instrumentor: the verified route template, never a path
        self.assertEqual(exported.name, "GET api/schema")
        readable = (str(exported.attributes) + str(exported.events)
                    + str(exported.links) + exported.name
                    + str(exported.resource.attributes))
        for secret in ("api_key", "secret", "curl", "10.0.0.5", "psycopg",
                       "5f2f0a1c", "Traceback", "8001", "divide by zero",
                       "/api/v3/services/42", "sid-4711", "deadc0de",
                       "9e9e9e9e", "messaging.", "ValidationError",
                       "cache.miss", "cache-key-canary", "harvest_record",
                       "user@example.com"):
            self.assertNotIn(secret, readable)

    def test_a_task_span_keeps_only_the_reviewed_celery_names(self):
        from opentelemetry import trace
        from opentelemetry.trace import SpanKind

        span = trace.get_tracer(CELERY_SCOPE).start_span(
            "run/" + self._task, kind=SpanKind.CONSUMER)
        span.set_attributes({
            "celery.action": "run",
            "celery.task_name": self._task,
            # the reason of a retry is the str() of the exception which caused it
            "celery.retry.reason": "connection reset by peer",
            "celery.id": "11111111-2222-3333-4444-555555555555",
            "celery.delivery_info": "{'exchange': 'default'}",
            "messaging.message_id": "11111111-2222-3333-4444-555555555555",
        })
        span.end()
        exported = self.exported_spans()[-1]
        self.assertEqual(set(dict(exported.attributes)),
                         {"celery.action", "celery.task_name"})
        # the name upstream gave it, which is what the correlation reads
        self.assertEqual(exported.name, "run/" + self._task)
        self.assertNotIn("11111111", str(exported.attributes))
        self.assertNotIn("connection reset", str(exported.attributes))

    def test_a_span_name_the_projection_cannot_verify_never_reaches_the_wire(self):
        """The name policy of the adapter, on the real export path.

        A prefix check would have kept all three of these: a raw request path
        under a method, a task name the Celery app does not know (the shape an
        anonymous ``send_task`` gives the publisher's sender string) and a
        look-alike of a real route. The verified control beside them proves
        the drop is the name policy and not an idle pipeline.
        """
        from opentelemetry import trace

        self.exported_spans()  # drain what an earlier test left in the queue
        self.exporters[0].clear()
        for scope, name in (
                (DJANGO_SCOPE, "GET /api/v3/services/42?api_key=secret"),
                (DJANGO_SCOPE, "GET api/schema/secret"),
                (CELERY_SCOPE, "run/registry.tasks.harvest_record"),
                (DJANGO_SCOPE, "GET api/schema")):
            trace.get_tracer(scope).start_span(name).end()
        self.assertEqual([span.name for span in self.exported_spans()],
                         ["GET api/schema"])

    def test_a_span_that_cannot_be_checked_leaves_without_any_content(self):
        # the guard of the privacy adapter: a read which raises costs the span its
        # content and its name rather than the batch of which it is part, and
        # rather than the request which created it - the adapter runs on the
        # export thread, but an exception escaping export() would still be the
        # loss of every span in that batch, silently
        from opentelemetry import trace

        # a name the projection verifies, so the drop below is provably the
        # unreadable attributes and not the name policy
        span = trace.get_tracer(DJANGO_SCOPE).start_span("GET api/schema")

        class Unreadable:
            def items(self):
                raise RuntimeError("simulated SDK change")

        span._attributes = Unreadable()
        # the filter runs on the export thread of the batch processor, so the
        # flush which reaches it belongs inside the log assertion
        with self.assertLogs("system.telemetry", level="ERROR"):
            span.end()
            exported = self.exported_spans()[-1]
        self.assertEqual(dict(exported.attributes), {})
        self.assertEqual(list(exported.events), [])
        self.assertEqual(list(exported.links), [])
        self.assertIsNone(exported.status.description)
        # the name is content too: an unreadable span loses it as well
        self.assertEqual(exported.name, telemetry.UNVERIFIED_SPAN_NAME)

    def test_the_http_duration_histogram_keeps_bounded_dimensions(self):
        from opentelemetry import metrics

        metrics.get_meter(DJANGO_SCOPE).create_histogram(
            name=telemetry.HTTP_SERVER_DURATION, unit="s",
            description="Duration of HTTP server requests.").record(0.4, {
                "http.request.method": "GET", "url.scheme": "http",
                "error.type": "django.exceptions.NotFound",
                "http.route": "api/schema",
                "http.response.status_code": 200,
                "client.address": "10.0.0.5",
                "user_agent.original": "curl/8.0",
                "url.path": "/api/v3/services/"})
        metrics.get_meter_provider().force_flush()

        self.assertIn(telemetry.HTTP_SERVER_DURATION,
                      self.exported_metric_names())
        points = [point
                  for collected in self.exporters[1].exported
                  for resource_metrics in collected.resource_metrics
                  for scope in resource_metrics.scope_metrics
                  for metric in scope.metrics
                  if metric.name == telemetry.HTTP_SERVER_DURATION
                  for point in metric.data.data_points]
        self.assertTrue(points)
        point = points[-1]
        # what survives is what the pinned instrumentor can only fill with a value
        # this module can name: the route of the resolver match and the integer
        # status. The rest of the semantic convention is projected away - the method
        # token a caller chooses, the qualname behind ``error.type``, the scheme the
        # instrumentor reads from ``wsgi.url_scheme`` after gunicorn may have let a
        # trusted proxy overwrite it, and every caller-identifying name.
        self.assertEqual(set(point.attributes),
                         {"http.route", "http.response.status_code"})
        self.assertEqual(list(point.explicit_bounds),
                         list(telemetry.HTTP_DURATION_BOUNDARIES))
        self.assertNotIn("10.0.0.5", str(point.attributes))
        self.assertNotIn("django.exceptions", str(point.attributes))
        self.assertNotIn("/api/v3/services", str(point.attributes))
        # 0.4 s is counted in the bucket above the 0.4 boundary, which is the
        # reading the slow-request comparison of #1781 takes
        self.assertEqual(sum(point.bucket_counts), 1)
        self.assertEqual(point.bucket_counts[7], 1)
        self.assertEqual([count for index, count in enumerate(point.bucket_counts)
                          if index != 7], [0] * (len(point.bucket_counts) - 1))

    def test_the_legacy_duration_histogram_is_projected_too(self):
        """The safe stream survives the semantic convention a deployment picks.

        With ``OTEL_SEMCONV_STABILITY_OPT_IN`` unset the instrumentor records the
        legacy millisecond histogram instead of the stable one, and the whitelist of
        that convention is host- and caller-derived almost throughout: ``http.method``,
        ``http.url``, ``http.target``, ``http.host``, ``http.server_name``,
        ``http.scheme`` and ``net.host.port``. The second View keeps the stream and
        projects it onto the one name of that set the instrumentor fills with an
        integer of its own.
        """
        from opentelemetry import metrics

        metrics.get_meter(DJANGO_SCOPE).create_histogram(
            name=telemetry.LEGACY_HTTP_SERVER_DURATION, unit="ms",
            description="Measures the duration of inbound HTTP requests.").record(
                400, {"http.method": "GET", "http.status_code": 200,
                      "http.scheme": "http", "http.host": "backend.internal:8001",
                      "http.server_name": "backend", "net.host.port": 8001,
                      "http.target": "/api/v3/services/42?api_key=secret"})
        metrics.get_meter_provider().force_flush()

        points = [point
                  for collected in self.exporters[1].exported
                  for resource_metrics in collected.resource_metrics
                  for scope in resource_metrics.scope_metrics
                  for metric in scope.metrics
                  if metric.name == telemetry.LEGACY_HTTP_SERVER_DURATION
                  for point in metric.data.data_points]
        self.assertTrue(points, "the legacy duration stream was dropped")
        point = points[-1]
        self.assertEqual(set(point.attributes), {"http.status_code"})
        self.assertEqual(list(point.explicit_bounds),
                         list(telemetry.LEGACY_HTTP_DURATION_BOUNDARIES))
        self.assertNotIn("42", str(point.attributes))
        self.assertNotIn("backend.internal", str(point.attributes))
        # 400 ms of the instrumentor's unit lands in the bucket above the 400 ms
        # boundary, the same reading as the 0.4 s entry of the stable stream
        self.assertEqual(point.bucket_counts[7], 1)

    def test_an_instrument_which_is_not_allowed_is_dropped(self):
        from opentelemetry import metrics

        # the two streams whose dimensions were judged unsafe in the review...
        metrics.get_meter(DJANGO_SCOPE).create_histogram(
            name="flower.task.runtime.seconds", unit="seconds",
            description="The time it took to run the task.").record(
                1.0, {"task": "registry.tasks.harvest_record",
                      "worker": "celery@mrmap-worker"})
        metrics.get_meter(DJANGO_SCOPE).create_up_down_counter(
            name="http.server.active_requests", unit="requests",
            description="The number of active HTTP requests.").add(
                1, {"http.request.method": "GET", "http.host": "backend:8001"})
        # ...and an instrument which exists in neither pinned instrumentor, which
        # is what a catch-all View buys: a name a later release introduces, or one
        # of a library which shares this meter provider
        metrics.get_meter(DJANGO_SCOPE).create_histogram(
            name="http.client.duration", unit="s",
            description="Duration of outbound requests.").record(
                0.2, {"url.full": "http://other/api?key=secret"})
        # a reader with nothing to collect never calls export(), so a stream
        # which survives the Views is recorded alongside it: without that control
        # the assertions below would pass on an empty collection rather than on a
        # dropped stream
        metrics.get_meter(DJANGO_SCOPE).create_histogram(
            name=telemetry.HTTP_SERVER_DURATION, unit="s",
            description="Duration of HTTP server requests.").record(
                0.1, {"http.request.method": "GET", "url.scheme": "http",
                      "http.response.status_code": 200})
        metrics.get_meter_provider().force_flush()
        names = self.exported_metric_names()
        self.assertIn(telemetry.HTTP_SERVER_DURATION, names)
        self.assertNotIn("flower.task.runtime.seconds", names)
        self.assertNotIn("http.server.active_requests", names)
        self.assertNotIn("http.client.duration", names)

    def test_a_histogram_of_another_meter_never_lands_in_a_reviewed_stream(self):
        """The reviewed buckets belong to the instrumentor they were measured for.

        A ``View`` matches on the meter name as well as the instrument name, and
        the global meter provider is shared: without the pin, a second library
        exporting ``http.server.duration`` would land in the buckets #1781 compares.
        """
        from opentelemetry import metrics

        self.exporters[1].exported.clear()
        metrics.get_meter(DJANGO_SCOPE + "x").create_histogram(
            name=telemetry.HTTP_SERVER_DURATION, unit="s",
            description="Duration of HTTP server requests.").record(
                0.1, {"http.request.method": "GET", "url.scheme": "http",
                      "http.response.status_code": 200})
        metrics.get_meter_provider().force_flush()
        names = {metric.name
                 for collected in self.exporters[1].exported
                 for resource_metrics in collected.resource_metrics
                 for scope in resource_metrics.scope_metrics
                 for metric in scope.metrics}
        self.assertNotIn(telemetry.HTTP_SERVER_DURATION, names)

    def test_a_look_alike_span_scope_is_not_matched_on_a_prefix(self):
        from opentelemetry import trace

        self.exporters[0].clear()
        # start_as_current_span would only return a context manager; an ended
        # span is what reaches the processor and the exporter at all
        for scope in (DJANGO_SCOPE + "x", DJANGO_SCOPE):
            tracer = trace.get_tracer(scope, "9.9.9")
            span = tracer.start_span("GET api/schema")
            span.end()
        scopes = [span.instrumentation_scope.name
                  for span in self.exported_spans()]
        self.assertEqual(scopes, [DJANGO_SCOPE])

    def test_the_resource_of_either_signal_is_the_reviewed_one(self):
        """One safe resource on both signals, read off what a store is handed.

        The adapter rebuilds the resource of every span, and the metric reader was
        handed the very same object; neither is taken on trust here. OTLP writes the
        resource of the provider into every request of either signal, so the two
        assertions below come from the finished span and the collected metric
        export — asserting them on the providers instead would reach into
        ``MeterProvider._sdk_config``, which is private, and the providers of the
        pinned SDK do not expose their resource the same way.

        * nothing the detectors or an operator's ``OTEL_RESOURCE_ATTRIBUTES`` put
          there leaves with a name the table in the documentation does not name —
          the ``host.*``/``os.*``/``process.*`` set is what the pinned SDK adds by
          default and the documented resource options invite an operator to extend;
        * and it is *one* identity: a metric provider left without the resource
          would report the SDK's own ``unknown_service`` while the spans of the same
          process say ``mrmap-http``, which no store can join (#1778).
        """
        from opentelemetry import metrics

        metrics.get_meter(DJANGO_SCOPE).create_histogram(
            name=telemetry.HTTP_SERVER_DURATION, unit="s",
            description="Duration of HTTP server requests.").record(
                0.1, {"http.request.method": "GET"})
        metrics.get_meter_provider().force_flush()
        metric_resources = [dict(resource_metrics.resource.attributes)
                            for collected in self.exporters[1].exported
                            for resource_metrics in collected.resource_metrics]
        self.assertTrue(metric_resources)
        span_resources = [dict(span.resource.attributes)
                          for span in self.exported_spans()]
        self.assertTrue(span_resources)

        for name, attributes in (("span", span_resources[-1]),
                                 ("metric", metric_resources[0])):
            with self.subTest(signal=name):
                # the whole table, not a denylist of what the pinned SDK adds by
                # default: no ``host.*``, ``os.*``, ``process.*`` or ``container.*``
                # of a detector, and nothing an operator's
                # ``OTEL_RESOURCE_ATTRIBUTES`` could have put there
                self.assertEqual(
                    set(attributes),
                    {"service.name", "service.instance.id", "service.version",
                     "telemetry.sdk.name", "telemetry.sdk.language",
                     "telemetry.sdk.version"})
                # the role marker of #1778's stores, which is what the dashboards
                # filter on
                self.assertEqual(attributes["service.name"], "mrmap-http")
        for attribute in ("service.name", "service.instance.id",
                          "telemetry.sdk.name"):
            with self.subTest(attribute=attribute):
                self.assertEqual({resource[attribute]
                                  for resource in metric_resources},
                                 {span_attributes[attribute]
                                  for span_attributes in span_resources})

    def test_the_encoded_requests_carry_nothing_of_what_was_dropped(self):
        """The privacy reading is taken off the bytes, not off the SDK objects.

        The adapter runs one step before the OTLP encoder, so an assertion against
        a ``ReadableSpan`` proves only what the encoder was *given*. It is the
        encoder which decides what a store sees, and the metric data point has
        fields an application never set: its exemplars, each of which carries a
        trace id, a span id and attributes of its own. Both signals are therefore
        encoded with the encoder of the pinned exporter, re-parsed to prove the
        bytes really are such a request, and searched as bytes.
        """
        from opentelemetry import metrics, trace
        from opentelemetry.exporter.otlp.proto.common.metrics_encoder import \
            encode_metrics
        from opentelemetry.exporter.otlp.proto.common.trace_encoder import \
            encode_spans
        from opentelemetry.proto.collector.metrics.v1 \
            import metrics_service_pb2
        from opentelemetry.proto.collector.trace.v1 import trace_service_pb2
        from opentelemetry.trace import (SpanContext, SpanKind, Status, TraceFlags,
                                         StatusCode, TraceState)

        canaries = (b"api_key=secret", b"Bearer tok3n", b"10.0.0.5", b"curl/8.0",
                    b"Traceback", b"psycopg", b"sid-4711", b"9e9e9e9e",
                    b"user@example.com", b"divide by zero", b"cache.miss",
                    b"cache-key-canary", b"tenant-canary")
        # a link whose context is searched as the bytes the encoder writes for it,
        # which is what an encoded link actually consists of
        link_trace_id = bytes.fromhex("7f0000000000000000000000000000f1")
        link_span_id = bytes.fromhex("00000000deadc0de")

        # the span of a caller which propagated its own context: what the encoder
        # writes for ``span.trace_state`` is whatever the propagated context carried
        propagated = SpanContext(
            trace_id=0x7f0000000000000000000000000000aa,
            span_id=0x0000000000000fee, is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
            trace_state=TraceState([("vendor", "tenant-canary")]))

        # the active context of ``use_span`` makes it the parent of the span
        # below, so a missing parent would make this prove nothing about state
        with trace.use_span(trace.NonRecordingSpan(propagated), end_on_exit=False):
            self._record_privacy_span(trace, metrics, SpanKind, Status,
                                      StatusCode, SpanContext, TraceState)

        metrics.get_meter_provider().force_flush()
        trace_request = trace_service_pb2.ExportTraceServiceRequest()
        trace_request.ParseFromString(
            encode_spans(self.exported_spans()).SerializeToString())
        metric_request = metrics_service_pb2.ExportMetricsServiceRequest()
        metric_request.ParseFromString(
            encode_metrics(self.exporters[1].exported[-1]).SerializeToString())

        for blob, name in ((trace_request.SerializeToString(), "traces"),
                           (metric_request.SerializeToString(), "metrics")):
            with self.subTest(signal=name):
                for canary in canaries:
                    self.assertNotIn(canary, blob)
                self.assertNotIn(link_trace_id, blob)
                self.assertNotIn(link_span_id, blob)
        # the same reading, structurally: what the encoder was asked to write
        spans = [span for resource_spans in trace_request.resource_spans
                 for scope_spans in resource_spans.scope_spans
                 for span in scope_spans.spans]
        self.assertTrue(spans)
        # the propagated parent really is on the exported span -- otherwise this
        # would prove only that an unparented span carries no vendor state
        self.assertIn(bytes.fromhex("0000000000000fee"),
                      [span.parent_span_id for span in spans])
        for exported in spans:
            with self.subTest(name=exported.name):
                self.assertEqual(list(exported.links), [])
                self.assertFalse(exported.trace_state)
                for event in exported.events:
                    self.assertEqual(dict(event.attributes), {})
                    self.assertIn(event.name, telemetry.SAFE_EVENT_NAMES)
        for data_point in self._metric_data_points(metric_request):
            self.assertFalse(list(data_point.exemplars),
                             "an exemplar of the process reached the metric request")

    def _record_privacy_span(self, trace, metrics, SpanKind, Status, StatusCode,
                             SpanContext, TraceState):
        """One server span with everything the policy must not export on it.

        Called with the context of a propagated caller active, so the span is a
        child of a foreign trace and inherits the state that caller sent.
        """
        span = trace.get_tracer(DJANGO_SCOPE).start_span(
            "GET api/schema", kind=SpanKind.SERVER)
        span.set_attributes({
            "url.full": "http://backend/api/v3/services/42?api_key=secret",
            "authorization": "Bearer tok3n",
            "http.request.method": "GET",
            "http.response.status_code": 500,
            "error.type": "ValidationError: invalid email 'user@example.com'",
            "client.address": "10.0.0.5",
            "user_agent.original": "curl/8.0",
            "celery.task_name": "registry.tasks.harvest_record",
        })
        # a metric recorded inside the span: this is where an SDK which sampled
        # exemplars would copy the trace context, and the attributes of the
        # recording, into the metric request
        with trace.use_span(span, end_on_exit=False):
            metrics.get_meter(DJANGO_SCOPE).create_histogram(
                name=telemetry.HTTP_SERVER_DURATION, unit="s",
                description="Duration of HTTP server requests.").record(
                    0.2, {"http.request.method": "GET",
                          "http.response.status_code": 500})
        span.add_event("exception", {
            "exception.message": "psycopg.OperationalError: connection lost",
            "exception.stacktrace": "Traceback (most recent call last): ...",
        })
        span.add_event("cache.miss", {"cache.key": "cache-key-canary"})
        span.add_link(SpanContext(
            trace_id=0x7f0000000000000000000000000000f1,
            span_id=0x00000000deadc0de, is_remote=True,
            trace_state=TraceState([("session", "sid-4711")])), attributes={
                "messaging.message_id": "9e9e9e9e-0000-4000-8000-000000000001"})
        span.set_status(Status(StatusCode.ERROR, "divide by zero in serializer"))
        span.end()

    @staticmethod
    def _metric_data_points(metric_request):
        for resource_metrics in metric_request.resource_metrics:
            for scope_metrics in resource_metrics.scope_metrics:
                for metric in scope_metrics.metrics:
                    for field in ("gauge", "sum", "histogram", "exponential_histogram"):
                        data = getattr(metric, field, None)
                        if data is None:
                            continue
                        for data_point in getattr(data, "data_points", ()):
                            yield data_point


class TelemetryEntryPointTests(SimpleTestCase):
    """Where the integration is installed, and what the deployment pins."""

    def test_the_web_tier_installs_before_django_builds_its_middleware(self):
        source = importlib.util.find_spec("MrMap.wsgi")
        with open(source.origin, encoding="utf-8") as handle:
            text = handle.read()
        self.assertLess(text.index('setup_telemetry("http")'),
                        text.index("get_wsgi_application()"))

    def test_the_celery_entry_point_imports(self):
        """The module which installs the Celery hooks has to be importable.

        Reading its source is not enough: a signal the pinned Celery does not
        export raises ``ImportError`` at import time, ``MrMap/__init__.py``
        imports that module and every Django test goes down with it (#1779
        review - a ``beat_shutdown`` which does not exist passed a test which
        only grepped the file).
        """
        module = importlib.import_module("MrMap.celery")
        self.assertEqual(module.app.main, "MrMap")

    def test_the_celery_hooks_are_the_per_child_ones(self):
        module = importlib.import_module("MrMap.celery")
        # connected to the live signal objects, which pins them to the Celery
        # release in .requirements rather than to a string in a file
        for signal, name in ((worker_process_init, "init_telemetry_in_worker_child"),
                             (worker_process_shutdown,
                              "shutdown_telemetry_in_worker_child"),
                             (beat_init, "init_telemetry_in_beat")):
            with self.subTest(signal=signal.name):
                receiver = getattr(module, name)
                self.assertIn(receiver, [found for _, found in signal.receivers],
                              "%s is not connected to %s" % (name, signal.name))
        # Beat has no shutdown signal of its own (see the comment in
        # MrMap.celery), so its drain is the atexit handler of the SDK and this
        # module must not answer a worker signal for it
        self.assertEqual(
            [getattr(found, "__name__", "") for _, found in worker_shutdown.receivers
             if getattr(found, "__module__", None) == "MrMap.celery"], [])
        source = importlib.util.find_spec("MrMap.celery").origin
        with open(source, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn('setup_telemetry("worker")', text)
        self.assertIn('setup_telemetry("beat")', text)
        # only the prefork children, which do have a shutdown signal, drain here
        self.assertEqual(text.count("shutdown_telemetry()"), 1)
        # the connection hygiene of the same module is untouched
        self.assertIn("close_old_connections()", text)
        self.assertIn("connections.close_all()", text)

    def test_the_asgi_server_installs_no_http_instrumentation(self):
        source = importlib.util.find_spec("MrMap.asgi")
        with open(source.origin, encoding="utf-8") as handle:
            self.assertNotIn("setup_telemetry", handle.read())

    def test_a_telemetry_enabled_web_tier_is_not_preloaded(self):
        """The providers must be built in each worker, not in a forking master."""
        script = pathlib.Path(importlib.util.find_spec("MrMap.wsgi").origin) \
            .parents[1] / ".bash_scripts" / "process_defaults.sh"
        if not script.is_file():
            self.skipTest(f"no {script} on this runner")
        source = script.read_text(encoding="utf-8")
        self.assertIn("MRMAP_OTEL_ENABLED", source)
        # refused, not silently ignored: a preloaded master would own exporter
        # threads its children can never drive
        self.assertRegex(source, r"MRMAP_OTEL_ENABLED.*?\n.*?exit 1")

    @staticmethod
    def _compose_environment_block():
        return COMPOSE_FILE.read_text(encoding="utf-8")

    def test_the_deployment_passes_the_native_variables_through(self):
        if not COMPOSE_FILE.is_file():
            self.skipTest(f"no {COMPOSE_FILE} on this runner")
        text = self._compose_environment_block()
        anchor = text.index("x-otel-env:")
        block = text[anchor:text.index("\nservices:", anchor)]
        for name in (telemetry.ENABLE_ENV_VAR,
                     "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
                     "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
                     "OTEL_EXPORTER_OTLP_TIMEOUT",
                     telemetry.SAMPLER_ARG_ENV_VAR,
                     "OTEL_BSP_MAX_QUEUE_SIZE",
                     "OTEL_METRIC_EXPORT_INTERVAL",
                     "OTEL_SEMCONV_STABILITY_OPT_IN",
                     "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE"):
            with self.subTest(name=name):
                self.assertRegex(block, r"(?m)^\s+%s:$" % re.escape(name))
        # a policy rather than a knob, so it carries a value
        self.assertRegex(block, r"(?m)^\s+OTEL_PROPAGATORS:\s*tracecontext\s*$")
        # the three processes which own an export pipeline
        self.assertEqual(text.count("*otel-env"), 3)
        # the deferred instrumentors cannot be enabled by configuration alone,
        # and neither can the one variable which would make the HTTP
        # instrumentor pass an arbitrary caller method through
        for deferred in ("OTEL_INSTRUMENTATION_CELERY",
                         "OTEL_PYTHON_REDIS",
                         "OTEL_PYTHON_DJANGO_INSTRUMENT",
                         "OTEL_PYTHON_INSTRUMENTATION_HTTP_CAPTURE_ALL_METHODS"):
            with self.subTest(deferred=deferred):
                self.assertNotIn(deferred, text)

    def test_the_ingress_drops_the_trace_context_of_a_caller(self):
        if not EDGE_CONF.is_file():
            self.skipTest(f"no {EDGE_CONF} on this runner")
        text = EDGE_CONF.read_text(encoding="utf-8")
        start = text.index('location ~ ^/(api|csw|django-admin')
        # the block alone: a header of a *later* proxy must not answer for this one
        end = text.index("\n    location ", start + 1)
        location = text[start:end]
        for header in ("Traceparent", "Tracestate", "Baggage"):
            with self.subTest(header=header):
                self.assertRegex(
                    location,
                    r'(?m)^\s*proxy_set_header\s+%s\s+"";\s*$' % header)
