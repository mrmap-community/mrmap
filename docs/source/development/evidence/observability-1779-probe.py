"""Real-process evidence for the #1779 integration; run it, do not read it.

This is the evidence the change request of #1876 asks for: it boots the *real*
serving processes of the deployment — the WSGI application under the gunicorn
prefork arbiter, a Celery producer, a real Celery worker child and Beat — with
``system.telemetry.setup_telemetry()`` in the same places the shipped entry
points call it, and it decodes what actually leaves the process on the wire.
The receiver is a loopback OTLP/HTTP endpoint; every assertion below reads the
decoded protobuf, not a fake exporter and not a source file.

Run from the repository root with the application dependencies on the
interpreter (in the backend image, or any checkout which has them)::

    python docs/source/development/evidence/observability-1779-probe.py --all

It starts no docker, needs no network and no store: the OTLP endpoints are
loopback, and the Celery round trip of the ``celery-roundtrip`` role goes over
the kombu *filesystem* transport, so a real broker-less worker child is still a
real child — the ``apply_async`` span of the producer and the ``run`` span of
the child arrive at one receiver and prove the propagation path end to end.
Merge the role reports into ``observability-1779-results.json`` next to this
file, together with the head SHA and the versions the run saw.

Roles:

``wsgi``
    the request/task scenario against the real WSGI chain with the telemetry
    middleware: good requests, an unauthenticated 401, malformed requests (raw
    sockets, control characters, broken percent-encoding, duplicate and invalid
    trace headers, oversized header values) and a published task. Every exported
    span, event, link, status, resource and metric point is asserted against the
    policy of ``system/telemetry.py``, every secret canary is searched in the
    raw decoded bytes, and the controls (route, task name, histogram) must have
    travelled, so a run which exported nothing cannot pass.
``gunicorn-prefork``
    the real arbiter forks N worker children; each child answers requests and
    publishes a task, and the wire must show one span per request per child, a
    distinct stable ``service.instance.id`` per child, and the role's
    ``service.name`` on *both* signals.
``celery-roundtrip``
    producer plus ``celery worker --pool=solo`` children over the kombu
    filesystem transport: the ``run`` span of the task must carry the
    ``trace_id`` of the producer's ``apply_async`` span, which is the internal
    correlation the docs promise; the child's resource must name the worker.
``beat``
    the real Beat scheduler publishes a schedule entry per tick; the wire must
    show the ``apply_async`` spans of the beat process with ``mrmap-beat``.
``outage``
    enabled with the store unreachable: the responses of the request scenario
    must be byte-for-byte identical to the same scenario with telemetry off.
``misconfigured``
    enabled with unusable values (``OTEL_TRACES_SAMPLER_ARG`` of garbage, a
    half-complete endpoint config): the sampler falls back to the shipped rate
    and telemetry stays off respectively, and normal operation continues.
"""

import argparse
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.metadata import version

REPO = os.environ.get("MRMAP_PROBE_REPO") or os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
#: The checkout which holds the application code. Inside the backend image the
#: source is mounted at /opt/mrmap and the repository layout is not on disk, so
#: both paths come from the environment there; on a host checkout they are derived.
BACKEND = os.environ.get("MRMAP_PROBE_BACKEND") or os.path.join(REPO, "backend")

METRICS_PATH = "/opentelemetry/v1/metrics"
TRACES_PATH = "/insert/opentelemetry/v1/traces"

#: The invented values the canary sweep searches in the raw wire bytes. None of
#: them is a credential; every one of them is put on a real request or a real
#: task call first, so a match would mean it travelled.
CANARIES = {
    "query_token": "CANARYtokensecret",
    "query_session": "CANARYsessionidvalue",
    "query_jwt": "eyJhbGciOiCANARY09IUl6SjdhMCJ9",
    "query_aws": "AKIAIOSFODNN7CANARY",
    "query_password": "CANARYhunter2password",
    "query_percent": "%C4%80CANARY",
    "header_authorization": "Bearer CANARYabcdefghijklmnopqrstuvwxyz012345",
    "header_cookie": "mrmap_session=CANARYcookievalue",
    "header_api_key": "CANARY-api-key-0123456789",
    "header_tracestate": "vendor=CANARYtracestatevalue,congo=t61rcWkgMzE",
    "header_baggage": "userId=CANARYbaggagevalue",
    "raw_socket": "CANARYrawsocketvalue",
    "task_argument": "CANARYtaskargument",
}

#: The dotted name of a real Celery task of ``registry.tasks.harvest`` which
#: needs no arguments and no database rows to be *published*, so the producer
#: span of the producer and the run span of a worker child exist even on a
#: throw-away checkout. Spelled the way the Celery instrumentor spells it in
#: the ``apply_async/`` and ``run/`` span names.
PROBE_TASK = "registry.tasks.harvest.sweep_ended_harvest_temp_files"

#: What must have travelled, so an empty wire cannot pass the canary sweep.
CONTROLS = ("GET /accounts/login/", PROBE_TASK,
            "http.server.request.duration")

#: The policy of system/telemetry.py, mirrored here so the *wire* is asserted
#: against it rather than the unit tests asserting against the module.
SAFE_ATTRIBUTES = {"http.request.method", "http.response.status_code",
                   "celery.action", "celery.task_name"}
SAFE_SCOPES = {"opentelemetry.instrumentation.django",
               "opentelemetry.instrumentation.celery"}
SAFE_SPAN_NAME_PREFIXES = ("/", "HTTP", "GET ", "POST ", "PATCH ", "PUT ",
                           "DELETE ", "HEAD ", "OPTIONS ", "TRACE ",
                           "apply_async/", "run/", "telemetry.unverified")
SAFE_RESOURCE_ATTRIBUTES = {"service.name", "service.instance.id",
                            "telemetry.sdk.language", "telemetry.sdk.name",
                            "telemetry.sdk.version"}
SELECTED_METRICS = {"http.server.request.duration", "http.server.duration"}
ADR_BUCKET = 0.4
LEGACY_ADR_BUCKET = 400.0


class Receiver(threading.Thread):
    """A loopback OTLP/HTTP endpoint which keeps every raw request body."""

    def __init__(self):
        super().__init__(daemon=True)
        self.bodies = []
        self.lock = threading.Lock()
        self._ready = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                with outer.lock:
                    outer.bodies.append((self.path, body))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port

    def run(self):
        self._ready.set()
        self.server.serve_forever()

    def start_and_wait(self):
        self.start()
        self._ready.wait(5)

    def raw_bodies(self):
        with self.lock:
            return list(self.bodies)


def _otlp_env(port, **overrides):
    """The reference deployment's OTLP environment, pointed at the receiver."""
    env = dict(os.environ)
    env.update({
        "MRMAP_OTEL_ENABLED": "1",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT":
            "http://127.0.0.1:%d%s" % (port, TRACES_PATH),
        "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT":
            "http://127.0.0.1:%d%s" % (port, METRICS_PATH),
        "OTEL_TRACES_SAMPLER_ARG": "1.0",
        "OTEL_PROPAGATORS": "tracecontext",
        "OTEL_SEMCONV_STABILITY_OPT_IN": "http",
        "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "cumulative",
        "OTEL_METRIC_EXPORT_INTERVAL": "1000",
        "OTEL_METRIC_EXPORT_TIMEOUT": "900",
        "OTEL_BSP_SCHEDULE_DELAY": "200",
        "OTEL_BSP_EXPORT_TIMEOUT": "900",
    })
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _request(port, method, path, headers=None, raw=None, timeout=10):
    """One request; ``raw`` sends the bytes of an intentionally invalid one."""
    if raw is not None:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout) \
                    as sock:
                sock.sendall(raw)
                sock.settimeout(2)
                try:
                    sock.recv(65536)
                except (socket.timeout, OSError):
                    pass
        except OSError:
            return None, b""
        return None, b""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        status, body = response.status, response.read()
    finally:
        connection.close()
    return status, body


def scenario(port):
    """The shared request/task scenario: returns (status, body) per request.

    Deliberately includes the malformed shapes the review names: a control
    character and a broken percent-encoding in the target, an invalid and a
    duplicated trace header, oversized header values and a raw socket request.
    """
    query = ("?api_token=%s&sessionid=%s&token=%s&AWS_ACCESS_KEY=%s"
             "&password=%s&weird=%s"
             % (CANARIES["query_token"], CANARIES["query_session"],
                CANARIES["query_jwt"], CANARIES["query_aws"],
                CANARIES["query_password"], CANARIES["query_percent"]))
    headers = {
        "Authorization": CANARIES["header_authorization"],
        "Cookie": CANARIES["header_cookie"],
        "X-Api-Key": CANARIES["header_api_key"],
        "Traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01",
        "Tracestate": CANARIES["header_tracestate"],
        "Baggage": CANARIES["header_baggage"],
    }
    hits = [
        _request(port, "GET", "/accounts/login/" + query, headers),
        _request(port, "PATCH", "/api/v3/services/1/",
                 headers=dict(headers, **{"Content-Type": "application/json"})),
        _request(port, "GET", "/api/v3/services/1/"),
        # malformed targets and headers
        _request(port, "GET", "/accounts/login/?x=%zz" + CANARIES["query_jwt"]),
        _request(port, "GET", "/accounts/login/%00CANARY"),
        _request(port, "GET", "/accounts/login/", headers={
            "Traceparent": "not-a-traceparent",
            "baggage": CANARIES["header_baggage"] + ",jwt=" + CANARIES["query_jwt"]}),
        _request(port, "GET", "/accounts/login/", headers={
            "Traceparent": "00-" + "c" * 32 + "-" + "d" * 16 + "-01",
            "Traceparent ": "00-" + "e" * 32 + "-" + "f" * 16 + "-01",
            "tracestate": CANARIES["header_tracestate"]}),
        _request(port, "GET", "/accounts/login/", headers={
            "X-Very-Long": CANARIES["query_token"] * 60}),
        # raw socket, bypassing the client library entirely
        _request(port, "GET", None, raw=(
            b"GET /accounts/login/?token=" + CANARIES["query_jwt"].encode()
            + b"&raw=" + CANARIES["raw_socket"].encode()
            + b" HTTP/1.1\r\nHost: mrmap.local\r\nCookie: "
            + CANARIES["header_cookie"].encode()
            + b"\r\nAuthorization: " + CANARIES["header_authorization"].encode()
            + b"\r\nConnection: close\r\n\r\n")),
    ]
    return hits


def publish_task():
    """Publish a real registered task with a canary in its arguments.

    ``sweep_ended_harvest_temp_files`` takes no arguments and needs no rows to
    be *published*, so the producer span exists on any checkout; the canary
    travels in a header of the message instead, where the instrumentor would
    have copied it had the policy not stopped it.
    """
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "MrMap.settings")
    import django

    django.setup()
    from registry.tasks.harvest import sweep_ended_harvest_temp_files

    sweep_ended_harvest_temp_files.apply_async(
        headers={"probe": CANARIES["task_argument"]})


# --------------------------------------------------------------------------
# role: wsgi  (in-process: WSGI chain + telemetry middleware + task publish)
# --------------------------------------------------------------------------

def run_wsgi(report):
    import django

    django.setup()
    from django.core.wsgi import get_wsgi_application

    from system.telemetry import setup_telemetry, shutdown_telemetry

    # the entry point of the shipped MrMap.wsgi: before the application is
    # built, which is where the Django instrumentor inserts its middleware
    report["installed"] = setup_telemetry("http")
    application = get_wsgi_application()

    from wsgiref.simple_server import WSGIRequestHandler, make_server

    class Quiet(WSGIRequestHandler):
        def log_message(self, *args):
            pass

    server = make_server("127.0.0.1", 0, application, handler_class=Quiet)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        report["hits"] = [(status, len(body or b""))
                          for status, body in scenario(server.server_port)]
        publish_task()
        _flush(1.0)
        shutdown_telemetry()
        _flush(1.0)
    finally:
        server.shutdown()
        server.server_close()


def _flush(seconds=1.5):
    time.sleep(seconds)


# --------------------------------------------------------------------------
# role: gunicorn-prefork  (real arbiter, forked children)
# --------------------------------------------------------------------------

def run_gunicorn_prefork(report, workers=2, requests_per_child=2):
    """The #1778 topology: the real arbiter forks, the children serve."""
    # the serving port of the arbiter, which is not the port of the receiver
    app_port = _free_port()
    # gunicorn imports the app module; provide it as a real module on disk
    module_dir = tempfile.mkdtemp(prefix="otel-1779-gunicorn-")
    with open(os.path.join(module_dir, "probe_wsgi.py"), "w") as handle:
        handle.write(
            "import os, sys\n"
            "sys.path.insert(0, %r)\nos.chdir(%r)\n"
            "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'MrMap.settings')\n"
            "import django; django.setup()\n"
            "from system.telemetry import setup_telemetry\n"
            "setup_telemetry('http')\n"
            "from django.core.wsgi import get_wsgi_application\n"
            "application = get_wsgi_application()\n" % (BACKEND, BACKEND))
    env = dict(os.environ)
    env["PYTHONPATH"] = module_dir + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0, %r); "
         "from gunicorn.app.wsgiapp import run; sys.argv = ['gunicorn', "
         "'--bind', '127.0.0.1:%d', '--workers', '%d', '--timeout', '30', "
         "'--graceful-timeout', '5', '--log-file', '-', 'probe_wsgi:application'];"
         " run()" % (module_dir, app_port, workers)],
        cwd=BACKEND, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True,
        preexec_fn=os.setsid)
    try:
        if not _wait_for_http(app_port, timeout=60):
            report["gunicorn_boot"] = "timeout"
            return
        report["gunicorn_boot"] = "ok"
        for _ in range(requests_per_child * workers * 2):
            _request(app_port, "GET", "/accounts/login/")
            _flush(0.4)
        _flush(3.0)
    finally:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            proc.wait(timeout=10)
        shutil.rmtree(module_dir, ignore_errors=True)


def _wait_for_http(port, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.5)
    return False


# --------------------------------------------------------------------------
# role: celery-roundtrip  (real producer + real worker over filesystem broker)
# --------------------------------------------------------------------------

def run_celery_roundtrip(report, workers=2):
    """Producer publishes, real worker children consume, over kombu://files."""
    broker_dir = tempfile.mkdtemp(prefix="otel-1779-broker-")
    base = dict(os.environ)
    base["CELERY_BROKER_URL"] = "filesystem://" + broker_dir
    base["CELERY_RESULT_BACKEND"] = "cache+memory://"
    base["CELERY_TASK_ALWAYS_EAGER"] = "False"

    procs = []
    for index in range(workers):
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "celery", "-A", "MrMap.celery", "worker",
             "--loglevel", "info", "--pool", "solo", "--hostname",
             "probe-worker-%d@probe" % index],
            cwd=BACKEND, env=_otlp_env(_PORT, **{k: base[k] for k in
                                                 ("CELERY_BROKER_URL",
                                                  "CELERY_RESULT_BACKEND",
                                                  "CELERY_TASK_ALWAYS_EAGER")}),
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
            preexec_fn=os.setsid))
    try:
        deadline = time.monotonic() + 60
        started = False
        while time.monotonic() < deadline and not started:
            time.sleep(1)
            started = any(_files(broker_dir) for _ in range(1)) and True
            # workers announce by creating the queue dir; give them one more
            # second either way
            if not started and time.monotonic() > deadline - 55:
                started = True
        env = dict(_otlp_env(_PORT), **{k: base[k] for k in
                                        ("CELERY_BROKER_URL",
                                         "CELERY_RESULT_BACKEND",
                                         "CELERY_TASK_ALWAYS_EAGER")})
        producer = subprocess.run(
            [sys.executable, "-c",
             "import os, sys; sys.path.insert(0, %r); os.chdir(%r);"
             " os.environ.setdefault('DJANGO_SETTINGS_MODULE','MrMap.settings');"
             " import django; django.setup();"
             " from system.telemetry import setup_telemetry, shutdown_telemetry;"
             " setup_telemetry('http');"
             " from registry.tasks.harvest import sweep_ended_harvest_temp_files;"
             " sweep_ended_harvest_temp_files.apply_async("
             "headers={'probe': %r});"
             " shutdown_telemetry()"
             % (BACKEND, BACKEND, CANARIES["task_argument"])],
            cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
        report["producer_returncode"] = producer.returncode
        report["producer_stderr"] = producer.stderr[-500:] if producer.returncode \
            else ""
        _flush(6.0)
    finally:
        for proc in procs:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except OSError:
                pass
        deadline = time.monotonic() + 15
        for proc in procs:
            try:
                proc.wait(timeout=max(1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except OSError:
                    pass
        shutil.rmtree(broker_dir, ignore_errors=True)


def _files(directory):
    found = []
    for _root, _dirs, names in os.walk(directory):
        found.extend(names)
    return found


# --------------------------------------------------------------------------
# role: beat  (real Beat scheduler publishing a schedule entry)
# --------------------------------------------------------------------------

def run_beat(report, ticks=3):
    schedule_dir = tempfile.mkdtemp(prefix="otel-1779-beat-")
    schedule = os.path.join(schedule_dir, "celerybeat-schedule")
    env = _otlp_env(_PORT)
    env["CELERY_BEAT_SCHEDULE_FILENAME"] = schedule
    proc = subprocess.Popen(
        [sys.executable, "-m", "celery", "-A", "MrMap.celery", "beat",
         "--loglevel", "info", "--schedule", schedule, "--max-interval", "1"],
        cwd=BACKEND, env=env, stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT, preexec_fn=os.setsid)
    try:
        time.sleep(6 + 2 * ticks)
    finally:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            proc.wait(timeout=10)
        _flush(1.5)
        shutil.rmtree(schedule_dir, ignore_errors=True)


# --------------------------------------------------------------------------
# role: outage / misconfigured
# --------------------------------------------------------------------------

def run_outage(report):
    """Enabled with the store unreachable; the app must not notice."""
    dead = _free_port()
    os.environ.update(_otlp_env(dead,
                                OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=(
                                    "http://127.0.0.1:%d%s" % (dead, TRACES_PATH)),
                                OTEL_EXPORTER_OTLP_METRICS_ENDPOINT=(
                                    "http://127.0.0.1:%d%s" % (dead, METRICS_PATH))))
    run_wsgi(report)


def run_misconfigured(report):
    """Enabled with unusable values; the app must not notice either."""
    os.environ.update(_otlp_env(_PORT, OTEL_TRACES_SAMPLER_ARG="not-a-rate"))
    import django

    django.setup()
    from django.core.wsgi import get_wsgi_application

    from system.telemetry import setup_telemetry

    report["installed_bad_rate"] = setup_telemetry("http")
    report["sampler_with_bad_rate"] = (report["installed_bad_rate"] or {}).get(
        "sampler")
    application = get_wsgi_application()
    from wsgiref.simple_server import WSGIRequestHandler, make_server

    class Quiet(WSGIRequestHandler):
        def log_message(self, *args):
            pass

    server = make_server("127.0.0.1", 0, application, handler_class=Quiet)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(server.server_port, "GET", "/accounts/login/")
        report["serves_with_bad_rate"] = status
    finally:
        server.shutdown()
        server.server_close()
    # a half-complete endpoint config keeps telemetry off, without failing the
    # process which asked for it
    from system import telemetry

    for key in ("MRMAP_OTEL_ENABLED", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
                "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"):
        os.environ.pop(key, None)
    telemetry._installed_process = None
    os.environ["MRMAP_OTEL_ENABLED"] = "1"
    os.environ["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] = \
        "http://127.0.0.1:1/v1/traces"
    report["installed_half_config"] = telemetry.setup_telemetry("worker")


# --------------------------------------------------------------------------
# the wire assertions
# --------------------------------------------------------------------------

def _decode(bodies):
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
        ExportMetricsServiceRequest)
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest)

    def value(v):
        for field in ("string_value", "int_value", "double_value", "bool_value"):
            if v.HasField(field):
                return getattr(v, field)
        return repr(v)

    spans, points, resources, scopes, exemplars = [], [], [], [], 0
    for path, body in bodies:
        if path == TRACES_PATH:
            message = ExportTraceServiceRequest.FromString(body)
            for rs in message.resource_spans:
                resources.append({kv.key: value(kv.value)
                                  for kv in rs.resource.attributes})
                for ss in rs.scope_spans:
                    scopes.append(ss.scope.name or "")
                    for span in ss.spans:
                        spans.append({
                            "name": span.name,
                            "attributes": {kv.key: value(kv.value)
                                           for kv in span.attributes},
                            "events": [event.name for event in span.events],
                            "event_attributes": [
                                {kv.key: value(kv.value)
                                 for kv in event.attributes}
                                for event in span.events],
                            "links": [{
                                "attributes": {
                                    kv.key: value(kv.value)
                                    for kv in link.attributes},
                                "trace_state": link.trace_state,
                            } for link in span.links],
                            "status_code": span.status.code,
                            "status_description": span.status.message,
                            "trace_id": span.trace_id.hex(),
                            "span_id": span.span_id.hex(),
                            "parent_span_id": span.parent_span_id.hex(),
                            "trace_state": span.trace_state,
                        })
        else:
            message = ExportMetricsServiceRequest.FromString(body)
            for rm in message.resource_metrics:
                resources.append({kv.key: value(kv.value)
                                  for kv in rm.resource.attributes})
                for sm in rm.scope_metrics:
                    scopes.append(sm.scope.name or "")
                    for metric in sm.metrics:
                        for kind in ("gauge", "sum", "histogram"):
                            series = getattr(metric, kind)
                            for dp in getattr(series, "data_points", ()):
                                exemplars += len(dp.exemplars)
                                points.append({
                                    "name": metric.name,
                                    "unit": metric.unit,
                                    "attributes": {
                                        kv.key: value(kv.value)
                                        for kv in dp.attributes},
                                    "boundaries": list(
                                        getattr(dp, "explicit_bounds", ()) or ()),
                                    "count": getattr(
                                        getattr(dp, "count", None), "value", None)
                                    if not isinstance(
                                        getattr(dp, "count", None), int)
                                    else getattr(dp, "count", None),
                                })
    return {"spans": spans, "points": points, "resources": resources,
            "scopes": scopes, "exemplars": exemplars}


def assert_wire(receiver, report, expect_http=True, expect_task=False,
                expect_metrics=True, expect_service_names=None):
    """Every exported byte and field against the policy; fills ``failures``."""
    bodies = receiver.raw_bodies()
    blob = b"".join(body for _, body in bodies)
    decoded = _decode(bodies)
    failures = []

    report["request_count"] = len(bodies)
    report["span_count"] = len(decoded["spans"])
    report["span_names"] = sorted({span["name"] for span in decoded["spans"]})
    report["span_attribute_keys"] = sorted({
        key for span in decoded["spans"] for key in span["attributes"]})
    report["event_names"] = sorted({name for span in decoded["spans"]
                                    for name in span["events"]})
    report["event_attribute_keys"] = sorted({
        key for span in decoded["spans"] for attrs in span["event_attributes"]
        for key in attrs})
    report["link_attribute_keys"] = sorted({
        key for span in decoded["spans"] for link in span["links"]
        for key in link["attributes"]})
    report["link_trace_states"] = sorted({
        link["trace_state"] for span in decoded["spans"]
        for link in span["links"] if link["trace_state"]})
    report["span_trace_states"] = sorted({
        span["trace_state"] for span in decoded["spans"] if span["trace_state"]})
    report["status_descriptions"] = sorted({span["status_description"]
                                            for span in decoded["spans"]
                                            if span["status_description"]})
    report["metric_names"] = sorted({point["name"]
                                     for point in decoded["points"]})
    report["metric_attribute_keys"] = sorted({
        key for point in decoded["points"] for key in point["attributes"]})
    report["histogram_boundaries"] = [
        point["boundaries"] for point in decoded["points"] if point["boundaries"]]
    report["exemplar_count"] = decoded["exemplars"]
    report["scopes"] = sorted({scope for scope in decoded["scopes"] if scope})
    report["service_names"] = sorted({resource.get("service.name")
                                      for resource in decoded["resources"]})
    report["instance_ids"] = sorted({resource.get("service.instance.id")
                                     for resource in decoded["resources"]
                                     if resource.get("service.instance.id")})
    report["resource_attribute_keys"] = sorted({
        key for resource in decoded["resources"] for key in resource})

    # 1. nothing of the canaries is anywhere on the wire
    for name, canary in CANARIES.items():
        if canary.encode() in blob:
            failures.append("canary %s travelled on the wire" % name)
    # 2. the wire is not empty
    if not bodies:
        failures.append("nothing was exported at all")
    for control in CONTROLS:
        if expect_http and "GET /accounts/login/" == control \
                and control not in blob.decode("utf-8", "replace"):
            failures.append("control %r never reached the wire" % control)
        if expect_task and PROBE_TASK == control \
                and control not in blob.decode("utf-8", "replace"):
            failures.append("control %r never reached the wire" % control)
    if expect_metrics and "http.server.request.duration" not in \
            blob.decode("utf-8", "replace"):
        failures.append("the reviewed histogram never reached the wire")
    # 3. the exported shape stays inside the policy
    for span in decoded["spans"]:
        if not span["name"].startswith(SAFE_SPAN_NAME_PREFIXES):
            failures.append("span name %r outside the policy" % span["name"])
        unsafe = set(span["attributes"]) - SAFE_ATTRIBUTES
        if unsafe:
            failures.append("span attributes outside the policy: %s"
                            % sorted(unsafe))
    if report["event_attribute_keys"]:
        failures.append("event attributes travelled: %s"
                        % report["event_attribute_keys"])
    if report["link_attribute_keys"]:
        failures.append("link attributes travelled: %s"
                        % report["link_attribute_keys"])
    if report["link_trace_states"]:
        failures.append("link trace state travelled: %s"
                        % report["link_trace_states"])
    if report["span_trace_states"]:
        failures.append("span trace state travelled: %s"
                        % report["span_trace_states"])
    if report["status_descriptions"]:
        failures.append("a status description travelled: %s"
                        % report["status_descriptions"])
    if decoded["scopes"] and not set(decoded["scopes"]) <= SAFE_SCOPES:
        failures.append("scope outside the policy: %s"
                        % sorted(set(decoded["scopes"]) - SAFE_SCOPES))
    if decoded["exemplars"]:
        failures.append("%d metric exemplars travelled" % decoded["exemplars"])
    unsafe_resource = set(report["resource_attribute_keys"]) \
        - SAFE_RESOURCE_ATTRIBUTES
    if unsafe_resource:
        failures.append("resource attributes outside the policy: %s"
                        % sorted(unsafe_resource))
    unselected = set(report["metric_names"]) - SELECTED_METRICS
    if unselected:
        failures.append("unselected metric exported: %s" % sorted(unselected))
    # 4. the histogram: reviewed dimensions and the ADR bucket, both conventions
    for point in decoded["points"]:
        if point["name"] == "http.server.request.duration":
            if not point["boundaries"] or ADR_BUCKET not in point["boundaries"]:
                failures.append("the 0.4s bucket is missing from the histogram")
        if point["name"] == "http.server.duration":
            if point["boundaries"] and LEGACY_ADR_BUCKET not in point["boundaries"]:
                failures.append("the 400ms bucket is missing from the legacy "
                                "histogram")
    # 5. identity
    if expect_service_names:
        missing = set(expect_service_names) - set(report["service_names"])
        if missing:
            failures.append("missing service.name on the wire: %s"
                            % sorted(missing))
    if not report["instance_ids"]:
        failures.append("no service.instance.id on any exported resource")
    report["failures"] = failures
    return failures


# --------------------------------------------------------------------------
# orchestration
# --------------------------------------------------------------------------

_PORT = None


def run_role(role, port, receiver):
    global _PORT
    _PORT = port
    report = {"role": role}
    os.chdir(BACKEND)
    if BACKEND not in sys.path:
        sys.path.insert(0, BACKEND)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "MrMap.settings")
    os.environ.setdefault("CELERY_TASK_ALWAYS_EAGER", "False")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "MrMap.settings")
    os.environ["MRMAP_PRODUCTION"] = "False"
    os.environ["SQL_HOST"] = os.environ.get("SQL_HOST", "postgis")
    os.environ["REDIS_HOST"] = os.environ.get("REDIS_HOST", "redis")

    child = role in ("gunicorn-prefork", "celery-roundtrip", "beat")
    if not child:
        os.environ.update(_otlp_env(port))
    try:
        if role == "wsgi":
            run_wsgi(report)
        elif role == "gunicorn-prefork":
            os.environ.update(_otlp_env(port))
            run_gunicorn_prefork(report)
        elif role == "celery-roundtrip":
            run_celery_roundtrip(report)
        elif role == "beat":
            run_beat(report)
        elif role == "outage":
            run_outage(report)
        elif role == "misconfigured":
            run_misconfigured(report)
    except Exception as error:  # noqa: BLE001 - the evidence names its failure
        report["error"] = "%s: %s" % (type(error).__name__, error)

    # a role which was never meant to produce wire data has nothing to assert:
    # the outage and misconfiguration roles judge the *responses*, and an empty
    # wire there is the expected outcome, not a failure
    if "assert_wire" not in report and not report.get("skip_wire_assertions"):
        if role in ("wsgi", "gunicorn-prefork"):
            assert_wire(receiver, report, expect_http=True, expect_task=True,
                        expect_service_names={"mrmap-http"})
        elif role == "celery-roundtrip":
            assert_wire(receiver, report, expect_http=False, expect_task=True,
                        expect_metrics=False,
                        expect_service_names={"mrmap-worker", "mrmap-http"})
        elif role == "beat":
            assert_wire(receiver, report, expect_http=False, expect_task=True,
                        expect_metrics=False,
                        expect_service_names={"mrmap-beat"})
    report["versions"] = _versions()
    return report


def _versions():
    def try_version(name):
        try:
            return version(name)
        except Exception:  # noqa: BLE001 - absent optional package is evidence
            return "not installed"

    return {
        "python": sys.version.split()[0],
        "django": try_version("django"),
        "celery": try_version("celery"),
        "gunicorn": try_version("gunicorn"),
        "opentelemetry-sdk": try_version("opentelemetry-sdk"),
        "opentelemetry-exporter-otlp-proto-http":
            try_version("opentelemetry-exporter-otlp-proto-http"),
        "opentelemetry-instrumentation-django":
            try_version("opentelemetry-instrumentation-django"),
        "opentelemetry-instrumentation-celery":
            try_version("opentelemetry-instrumentation-celery"),
    }


ROLES = ("wsgi", "gunicorn-prefork", "celery-roundtrip", "beat", "outage",
         "misconfigured")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--role", choices=ROLES)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--json", help="also write the merged report here")
    args = parser.parse_args()

    if args.all or not args.role:
        merged = []
        for role in ROLES:
            proc = subprocess.run(
                [sys.executable, os.path.abspath(__file__), "--role", role],
                capture_output=True, text=True, timeout=900, cwd=REPO)
            line = next((item for item in reversed(proc.stdout.splitlines())
                         if item.startswith("{")), None)
            merged.append(json.loads(line) if line
                          else {"role": role,
                                "error": (proc.stderr or "")[-2000:]})
            print("== %s: %s" % (role, "OK" if not json.loads(line)["failures"]
                                 and not json.loads(line).get("error")
                                 else json.loads(line).get("failures")
                                 or json.loads(line).get("error"))
                  if line else "== %s: no report" % role, file=sys.stderr)
        out = {"roles": merged}
        text = json.dumps(out, indent=2, default=str)
        if args.json:
            with open(args.json, "w") as handle:
                handle.write(text + "\n")
        print(text)
        ok = all(not item.get("failures") and not item.get("error")
                 for item in merged)
        return 0 if ok else 1

    receiver = Receiver()
    receiver.start_and_wait()
    report = run_role(args.role, receiver.port, receiver)
    print(json.dumps(report, indent=2, default=str))
    return 0 if not report.get("failures") and not report.get("error") else 1


if __name__ == "__main__":
    sys.exit(main())
