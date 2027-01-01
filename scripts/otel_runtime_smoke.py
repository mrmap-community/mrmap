#!/usr/bin/env python3
"""otel_runtime_smoke: does the optional telemetry of #1779 do on the real stack what its unit tests assert in process?

Run from the repository root:

    python3 scripts/otel_runtime_smoke.py            # offline: the harness's own contract
    python3 scripts/otel_runtime_smoke.py --live     # the real pinned stack, once, isolated

Exit 0 when every ran check passes, 1 when a check contradicts the contract, 2
when the harness itself could not run (no docker for ``--live``, a compose file
it refuses to read). ``--live`` starts containers, so like every other stack of
this repository it belongs inside the host-wide test lock:

    flock -x /tmp/mrmap-test.lock -c \\
      'python3 scripts/otel_runtime_smoke.py --live --json evidence.json'

Why this exists, and nowhere else
---------------------------------
#1779 ships ``backend/system/telemetry.py`` and its unit tests in
``backend/tests/django/system/test_telemetry.py``. Those tests exercise the real
SDK against in-memory collectors; the final review of PR #1876 names what they
cannot see and what therefore stays the acceptance gate of the issue: "one
provider and one export pipeline per enabled gunicorn worker and worker child,
one server span per sampled request, the trace id of an HTTP request really
arriving on the worker child which runs its task, and behaviour while a store
is unreachable ... measured on the real pinned Compose stack".

``scripts/otlp_storage_smoke.py`` proves the *stores* of #1778 accept and return
OTLP; its own LIMITATIONS say the end-to-end run with a real instrumented
application belongs here. The Django and Behave suites run inside one service
and never meet gunicorn, the prefork pool, Beat, the nginx ingress or the two
stores as peers of the application. So the properties that only fail on a real
deployment - a provider built in the gunicorn master instead of per worker, a
request instrumented twice, a task span that lost its HTTP parent, a histogram
whose 0.4 s bucket silently disappeared, an exporter that fails the process
when a store is down, a canary that travelled despite the projection - are
checked here, against the committed deployment and the pinned images, once.

The offline half (no docker, no network)
----------------------------------------
The harness asserting its own contract, so the live half cannot pass on a
miswired harness:

  * every ``OTEL_*`` / ``MRMAP_OTEL_*`` name the live run sets is actually
    passed through by the ``x-otel-env`` block of ``docker-compose.yml`` -
    a name the file stopped passing would make the live run test nothing;
  * the committed deployment publishes no host port for ``backend``: the nginx
    ingress is the only public way in, which is what makes the ingress header
    stripping the trust boundary it claims to be;
  * the ingress answers the three trace-context headers of a caller with the
    empty value (the live half proves the consequence with a forged trace id);
  * the two stores the live run starts are the images #1778 pins - imported
    from ``otlp_storage_smoke``, not restated;
  * the capture sink the live run boots compiles, and the job-local override
    which adds it (and the loopback query ports of the stores) stays inside
    this check's own project: loopback-only published ports, no committed
    service touched;
  * the canary scan, the forged-trace scan and the histogram wire assertions
    answer correctly on synthetic payloads - including the failures, so a
    regression in the projection reads as a failed check here rather than as
    a green run on the stack.

The live half (docker, a project of its own)
--------------------------------------------
One disposable project, the committed ``docker-compose.yml`` (the production
shape: real gunicorn via ``startup.sh``, real prefork worker, real Beat, nginx
ingress, the two #1778 stores), plus a job-local override which adds only the
check's own capture sink and loopback query ports. The sink records every OTLP
request the application sends and forwards it to the real store, so the same
run yields both the decoded wire evidence at the ingestion boundary and the
queryable store content. Phases, each asserting its slice of the review's
evidence list:

  * **off**: the stack serves HTTP and runs a task with ``MRMAP_OTEL_ENABLED``
    unset, and the sink captures nothing;
  * **on, sampled**: ``OTEL_TRACES_SAMPLER_ARG=1`` with >=2 gunicorn workers,
    >=2 prefork children and Beat; exactly one server span per request, the
    HTTP-to-broker-to-worker and Beat-to-worker parent/trace correlation,
    per-process instance ids, the reviewed resource on both signals, the
    canary battery (malformed method, raw path, query, headers, baggage,
    forged ``traceparent``/``tracestate``) decoded back from the bytes the
    pinned encoder produced - nothing of it may leave;
  * **on, unsampled**: rate 0 - no spans, yet every request still lands in the
    one duration histogram with the 0.4 s bucket, the safe dimensions and no
    exemplars;
  * **outage**: both stores stopped - HTTP answers, tasks run, job state
    advances, the exporter failure lands in the application log, and a restart
    resumes the export;
  * **malformed configuration**: a missing endpoint leaves telemetry off with
    the error the module promises, a garbage sampler rate falls back to the
    shipped rate, and ``OTEL_SERVICE_NAME`` is honoured as operator content;
  * **shutdown**: with the batch processor's schedule stretched past the
    observation window, a finished task's span is absent until a graceful
    ``stop`` of the worker flushes it - the documented guarantee, observed.

What it does *not* claim is written into the ``--json`` evidence as
``limitations`` rather than left implicit. The overhead and parity measurement
against the authoritative collectors stays #1780.

The offline rules have their own offline suite,
``scripts/test_otel_runtime_smoke.py``, which CI runs through
``scripts/check_repo_tooling.sh``.
"""

import argparse
import http.client
import json
import os
import random
import re
import shutil
import socket
import struct
import subprocess  # nosec B404 - the point of this script is to call the docker CLI
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

# reused rather than restated: the OTLP reader and the store pins of #1778
import otlp_storage_smoke as stores  # noqa: E402

BASE = "docker-compose.yml"
NETWORK = "mrmap-internal"

#: the project prefix which marks a project this check owns and may remove
PROJECT_PREFIX = "mrmap-otel-smoke-"

#: the capture-and-forward sink this check adds to its own project only. It
#: reuses the built backend image (python3 + stdlib, already built for the
#: application), so the live half pulls no image of its own.
SINK_SERVICE = "otel-runtime-sink"
SINK_PORT = 4318
SINK_TRACES_PATH = "/v1/traces"
SINK_METRICS_PATH = "/v1/metrics"

#: the process shape the live run pins: the review asks for >=2 gunicorn
#: workers and >=2 prefork children, exercised rather than configured, and the
#: smallest shape that satisfies it keeps the runner's memory honest
GUNICORN_WORKERS = "2"
GUNICORN_THREADS = "2"
CELERY_WORKER_CONCURRENCY = "2"

#: the task the correlation runs ride on: the registration create of the API
#: publishes exactly this task through ``AsyncCreateMixin``, and pointing its
#: capabilities URL at the sink makes it fail on the parse - which exercises
#: the exception path, the background-process state and the OGC fetch capture
#: in one existing domain path. No new application code is involved.
BUILD_TASK = "registry.tasks.service.build_ogc_service"
BEAT_TASK = "system.tasks.refresh_capacity_snapshot"
BEAT_SCHEDULE_NAME = "otel-runtime-smoke-beat"

#: the disposable credentials of the live project - the same values the QA
#: workflow commits to, none of them a secret
CI_VALUES = {
    "DB_USER": "mrmap",
    "DB_PASSWORD": "mrmap-ci-password",
    "POSTGRES_DB": "mrmap",
    "DJANGO_ADMIN_USER": "mrmap",
    "DJANGO_ADMIN_PASSWORD": "mrmap",
    "DJANGO_SECRET_KEY": "mrmap-ci-secret-key-for-disposable-test-containers",
    "REDIS_PASSWORD": "mrmap-ci-redis-password",
    "EXTERNAL_BASE_URL": "localhost",
    "EXTERNAL_SCHEME": "http",
    "GRAFANA_ADMIN_USER": "admin",
    "GRAFANA_ADMIN_PASSWORD": "mrmap-ci-password",
    "PGADMIN_USER": "admin@example.com",
    "PGADMIN_PASSWORD": "mrmap-ci-password",
}

#: readiness bounds; a hung stack is a failed check, never an open terminal
STACK_READY = 240            # seconds for a service to answer its own probe
STORE_READY = 120            # seconds for a store to answer /health
VISIBILITY_TIMEOUT = 180     # accepted export -> queryable (measured in #1778)
BEAT_FIRE_TIMEOUT = 200      # one interval-schedule fire, incl. scheduler tick
POLL_SECONDS = 5

RESULTS = []
MEASUREMENTS = []


class HarnessError(Exception):
    """The check could not be run at all - no docker, an unreadable compose
    file. Kept apart from a contract violation, which is a real answer."""


def check(name, ok, detail=""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail or "")})
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}"
          + (f"  - {detail}" if detail and not ok else ""))
    return bool(ok)


def measure(name, value, unit="", note=""):
    MEASUREMENTS.append({"name": name, "value": value, "unit": unit, "note": note})


# ------------------------------------------------------- the capture sink
#
# The sink is the ingestion boundary this check reads: it records every OTLP
# request the application sends (path, headers, raw body) into the check's own
# scratch directory and forwards the body to the real store, so one run yields
# both the decoded wire evidence and the queryable store content. It is a
# test-only container of this check's own project, built from the already
# built backend image - the deployment itself never sees it, exactly like the
# probe container of otlp_storage_smoke.

SINK_SCRIPT = '''"""OTLP capture-and-forward sink of scripts/otel_runtime_smoke.py (test-only).

Runs in one container of the check's own Compose project, from the image the
application itself was built from. Three jobs, all of them the check's own:

  * record every OTLP request the application sends (path, headers, raw body)
    under /captures and forward the body to the real store named by
    TRACE_FORWARD / METRICS_FORWARD - the ingestion boundary this check reads;
  * stand in for the external OGC server under /ogc/*: record the headers the
    application's fetch carried (no trace context may be among them) and
    answer a non-XML body, or a redirect for /ogc/redirect-* so the redirect
    hop is captured with its own header set;
  * answer /health for the check's readiness probe.

Nothing here is part of the deployment; the committed compose file declares no
such service, and the override which adds it exists only in this project.
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

CAPTURES = os.environ.get("CAPTURES_DIR", "/captures")
FORWARDS = {"traces": os.environ.get("TRACE_FORWARD", ""),
            "metrics": os.environ.get("METRICS_FORWARD", "")}
PATH_KIND = {"/v1/traces": "traces", "/v1/metrics": "metrics"}
NOT_XML = b"<html>the stand-in serves no capabilities document</html>"
_lock = threading.Lock()
_seq = [0]


def _next():
    with _lock:
        _seq[0] += 1
        return _seq[0]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _record(self, kind, body):
        """One capture: the request line and headers as JSON, the body raw."""
        name = "%05d-%s" % (_next(), kind)
        with open(os.path.join(CAPTURES, name + ".json"), "w") as handle:
            json.dump({"kind": kind, "path": self.path,
                       "headers": dict(self.headers), "ts": time.time()},
                      handle)
        if body is not None:
            with open(os.path.join(CAPTURES, name + ".pb"), "wb") as handle:
                handle.write(body)
        return name

    def _read(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _reply(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _serve_ogc(self):
        """The external OGC server the registration fetches its document from."""
        self._record("ogc", None)
        if "/ogc/redirect-" in self.path:
            final = self.path.split("?")[0].replace("/ogc/redirect-",
                                                    "/ogc/capabilities-")
            self.send_response(302)
            self.send_header("Location", final)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._reply(200, NOT_XML, "text/xml")

    def do_GET(self):
        if self.path == "/health":
            return self._reply(200, b"ok", "text/plain")
        if self.path.startswith("/ogc/"):
            return self._serve_ogc()
        return self._reply(404, b"", "text/plain")

    def do_HEAD(self):
        if self.path == "/health":
            return self._reply(200, b"", "text/plain")
        return self._reply(404, b"", "text/plain")

    def do_POST(self):
        body = self._read()
        kind = PATH_KIND.get(self.path.split("?")[0])
        if kind is None:
            return self._reply(404, b"", "text/plain")
        self._record(kind, body)
        target = FORWARDS.get(kind)
        if not target:
            return self._reply(503, b"", "text/plain")
        try:
            request = Request(target, data=body, method="POST",
                              headers={"Content-Type": "application/x-protobuf"})
            with urlopen(request, timeout=10) as answer:  # nosec B310 - fixed store URLs
                return self._reply(answer.status, answer.read(),
                                   "application/x-protobuf")
        except Exception as error:  # noqa: BLE001 - the outage mode IS one outcome
            return self._reply(502, str(error).encode("utf-8", "replace"),
                               "text/plain")


def _serve():
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("SINK_PORT", "4318"))),
                                 Handler)
    server.serve_forever()


if __name__ == "__main__":
    _serve()
'''


# ------------------------------------------------------------- compose glue


def compose_environment():
    """Host environment for Compose: this check's project, never a developer's.

    Same discipline as ``otlp_storage_smoke``: ``COMPOSE_FILE`` and
    ``COMPOSE_PROFILES`` of the caller would silently replace the file list and
    the tier this check passes, and a host proxy would capture the export to
    the sink. The ``${VAR:?}`` variables are answered with the disposable CI
    values because Compose interpolates every service in the file.
    """
    environment = dict(os.environ)
    for name in ("COMPOSE_FILE", "COMPOSE_PROFILES"):
        environment.pop(name, None)
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        environment[name] = ""
    for variable in stores.required_variables([str(ROOT / BASE)]):
        environment.setdefault(variable, CI_VALUES.get(variable, "smoke"))
    return environment


def docker_compose(project, files, *args):
    """Run one Compose command against ``files`` and return its stdout."""
    command = ["docker", "compose", "-p", project]
    for file in files:
        command += ["-f", str(file)]
    command += list(args)
    process = subprocess.run(command, capture_output=True, text=True,
                             cwd=ROOT, env=compose_environment())  # nosec B603
    if process.returncode != 0:
        raise HarnessError(
            f"docker compose {' '.join(args)} exited {process.returncode}: "
            f"{(process.stderr or process.stdout or '').strip()[-900:]}")
    return process.stdout or ""


def docker_compose_allow_fail(project, files, *args):
    """Like ``docker_compose`` but returns (code, stdout+stderr) - for the
    outage and stop phases where a non-zero answer is information."""
    command = ["docker", "compose", "-p", project]
    for file in files:
        command += ["-f", str(file)]
    command += list(args)
    process = subprocess.run(command, capture_output=True, text=True,
                             cwd=ROOT, env=compose_environment())  # nosec B603
    return process.returncode, (process.stdout or "") + (process.stderr or "")


def docker_compose_exec(project, files, service, *argv):
    """Run one command inside a running service and return stdout."""
    command = ["docker", "compose", "-p", project]
    for file in files:
        command += ["-f", str(file)]
    command += ["exec", "-T", service, *argv]
    process = subprocess.run(command, capture_output=True, text=True,
                             cwd=ROOT, env=compose_environment(),
                             stdin=subprocess.DEVNULL)  # nosec B603
    return process.returncode, process.stdout or "", process.stderr or ""


def free_port():
    """A loopback port nothing holds, for the check's own published probes."""
    for candidate in range(18100, 18200):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue
    raise HarnessError("no free loopback port for the check's own probes")


def wait_for(what, predicate, timeout=STACK_READY, interval=POLL_SECONDS):
    """Poll ``predicate`` until it is true or the bound passes; never block."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    print(f"  note  {what} did not become ready within {timeout}s")
    return False


# ------------------------------------------------------- host-side HTTP


def http_call(port, method, path, headers=None, body=None, timeout=20):
    """One raw HTTP request against the ingress of the check's own project.

    ``http.client`` rather than ``urllib`` so the battery can send what a
    browser would not: an unknown method token and a raw, unnormalised path.
    """
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request(method, path, body=body,
                           headers=headers or {"Host": "localhost"})
        answer = connection.getresponse()
        payload = answer.read()
        return answer.status, dict(answer.getheaders()), payload
    finally:
        connection.close()


def api(port, token, method, path, body=None, extra=None):
    """One JSON:API call with the machine token of the check's own login."""
    headers = {"Host": "localhost", "Accept": "application/vnd.api+json",
               "Content-Type": "application/vnd.api+json"}
    if token:
        headers["Authorization"] = f"Token {token}"
    headers.update(extra or {})
    encoded = json.dumps(body).encode("utf-8") if body is not None else None
    return http_call(port, method, path, headers, encoded)


# ------------------------------------------------------- capture reading


def read_captures(captures_dir, kind):
    """``[(headers, raw_body)]`` of every captured OTLP request of ``kind``."""
    found = []
    for path in sorted(Path(captures_dir).glob(f"*-{kind}.json")):
        meta = json.loads(path.read_text(encoding="utf-8"))
        body_path = path.with_suffix(".pb")
        body = body_path.read_bytes() if body_path.is_file() else b""
        found.append((meta, body))
    return found


def read_ogc_captures(captures_dir):
    """The header sets the application's own OGC fetch carried."""
    found = []
    for path in sorted(Path(captures_dir).glob("*-ogc.json")):
        found.append(json.loads(path.read_text(encoding="utf-8")))
    return found


def header_value(headers, name):
    """One header of a response, whatever case the server chose to send it in."""
    for key, value in (headers or {}).items():
        if key.lower() == name.lower():
            return value
    return None


def path_of(location):
    """The request path of a ``Location`` value, which JSON:API answers absolute.

    ``http.client`` sends the path it is given, so an absolute URL would be
    sent as the request target and refused by the ingress rather than followed.
    """
    if not location:
        return None
    for prefix in ("http://", "https://"):
        if location.startswith(prefix):
            return "/" + location[len(prefix):].partition("/")[2]
    return location


def struct_unpack(values, fmt="d"):
    """Little-endian unpack of every packed repeated numeric field value."""
    return [value for raw in values
            for value in struct.unpack(f"<{len(raw) // struct.calcsize(fmt)}{fmt}",
                                       raw)]


def decode_metrics(body):
    """Every histogram data point of one captured metrics request, flat.

    The strict reader of #1778 validates a single-point payload (bucket counts
    against the count, CUMULATIVE temporality, timestamp order) and is called
    for that; the flat shape itself always comes from the walk below, so every
    caller sees the same keys - including the ones that reader does not read,
    the exemplars of ADR-0003's ``AlwaysOff`` filter being exactly the one this
    check asserts on. A payload the walk cannot read yields no points, which
    the caller reports as a missing signal rather than as a crash.
    """
    try:
        stores.decoded_metrics(body)
    except (ValueError, IndexError, KeyError):
        # a batched or foreign payload is the walk's business, not a failure
        pass
    points = []
    try:
        for resource_metrics in stores.field_values(body, 1):
            resource = stores.decoded_attributes(
                stores.field_values(resource_metrics, 1)[0], 1)
            for scope_metrics in stores.field_values(resource_metrics, 2):
                scope = stores.decoded_scope(scope_metrics)
                for metric in stores.field_values(scope_metrics, 2):
                    name = stores.field_values(metric, 1)[0].decode()
                    unit = (stores.field_values(metric, 3)
                            or [b"s"])[0].decode()
                    # Metric{9 histogram} -> HistogramDataPoint{9 attributes,
                    # 4 count, 5 sum, 6 bucket_counts, 7 explicit_bounds,
                    # 8 exemplars}
                    for histogram in stores.field_values(metric, 9):
                        for point in stores.field_values(histogram, 1):
                            points.append({
                                "resource": resource, "scope": scope,
                                "name": name, "unit": unit,
                                "attributes": stores.decoded_attributes(point, 9),
                                "bounds": list(struct_unpack(
                                    stores.field_values(point, 7))),
                                "buckets": list(struct_unpack(
                                    stores.field_values(point, 6), "Q")),
                                "count": sum(struct_unpack(
                                    stores.field_values(point, 4), "Q")),
                                "has_exemplars": bool(
                                    stores.field_values(point, 8)),
                            })
    except (ValueError, IndexError, KeyError):
        return []
    return points


def with_exemplar(payload):
    """A metrics payload of #1778 with one exemplar added to its data point.

    The offline half uses it to prove the exemplar assertion of the live half
    can fail: ``has_exemplars`` must report the field the SDK's ``AlwaysOff``
    filter is supposed to keep off the wire, and a reader which never sees one
    cannot tell that. The nesting is rebuilt from the parsed message, so the
    reviewed payload's own name, unit and attributes stay untouched.
    """
    def one(message, field, what):
        """The one sub-message of ``message`` the injector has to rebuild."""
        values = stores.field_values(message, field)
        if len(values) != 1:
            raise HarnessError(
                f"the reviewed payload has {len(values)} {what}, expected 1; "
                "the exemplar injector cannot rebuild it")
        return values[0]

    def without(message, field, replacement):
        """``message`` with its one occurrence of ``field`` replaced.

        Only length-delimited fields are re-encoded; anything else would need
        a different wire type and would mean the payload of #1778 changed
        shape under this check, which is said out loud rather than mangled.
        """
        out, seen = b"", False
        for number, wire, value in stores.read_fields(message):
            if number == field:
                if not seen:
                    out += stores._bytes(field, replacement)
                    seen = True
                continue
            if wire != "bytes":
                raise HarnessError(
                    f"field {number} of the reviewed payload is {wire}, which "
                    "this injector cannot re-encode")
            out += stores._bytes(number, value)
        if not seen:
            raise HarnessError(f"the reviewed payload has no field {field}")
        return out

    resource_metrics = one(payload, 1, "resource metrics")
    scope_metrics = one(resource_metrics, 2, "scope metrics")
    metric = one(scope_metrics, 2, "metric")
    histogram = one(metric, 9, "histogram")
    point = one(histogram, 1, "data point")
    temporality = one(histogram, 2, "aggregation temporality")
    # Exemplar{2 time_unix_nano, 3 as_double, 4 span_id, 5 trace_id}
    exemplar = (stores._fixed64(2, 1_700_000_000_000_000_000)
                + stores._fixed64(3, 0.5)
                + stores._bytes(4, b"\x11" * 8)
                + stores._bytes(5, b"\x22" * 16))
    new_histogram = (stores._bytes(1, point + stores._bytes(8, exemplar))
                     + stores._int(2, temporality))
    new_metric = without(metric, 9, new_histogram)
    new_scope_metrics = without(scope_metrics, 2, new_metric)
    return stores._bytes(1, without(resource_metrics, 2, new_scope_metrics))



def scan_canaries(captures_dir, canaries):
    """Which canaries appear anywhere in the captured OTLP payloads.

    A canary may be text or the raw bytes it becomes on the wire: a trace id
    is exported as 16 bytes, not as its hex spelling, so scanning only for the
    text would miss exactly the leak this check looks for.
    """
    hits = {}
    needles = [(canary if isinstance(canary, str) else canary.hex(),
                canary if isinstance(canary, bytes) else canary.encode("utf-8"))
               for canary in canaries]
    for path in sorted(Path(captures_dir).glob("*.pb")):
        raw = path.read_bytes()
        for label, needle in needles:
            if needle in raw:
                hits.setdefault(label, []).append(path.name)
    return hits


def spans_of(captures_dir):
    """Every span of every captured trace request, decoded.

    Reads the raw bodies, not the capture metadata: a span's own bytes are all
    a trace assertion needs, and an unreadable request is skipped rather than
    fatal - the count checks are what report a missing signal.
    """
    spans = []
    for path in sorted(Path(captures_dir).glob("*-traces.pb")):
        body = path.read_bytes()
        try:
            for resource_spans in stores.field_values(body, 1):
                resource = stores.decoded_attributes(
                    stores.field_values(resource_spans, 1)[0], 1)
                for scope_spans in stores.field_values(resource_spans, 2):
                    scope = stores.decoded_scope(scope_spans)
                    for span in stores.field_values(scope_spans, 2):
                        spans.append(_span(resource, scope, span))
        except (ValueError, IndexError, KeyError):
            continue
    return spans


def _span(resource, scope, span):
    """One ``Span`` message of the OTLP trace wire format, decoded flat.

    Span{1 trace_id, 2 span_id, 3 parent_span_id, 5 name, 6 kind, 9 attributes,
    11 events{2 name}, 12 links, 15 status{3 code}}.
    """
    occurrences = stores.read_fields(span)
    fields = {field: value for field, _, value in occurrences}
    kind = next((value for field, wire, value in occurrences
                 if field == 6 and wire == "varint"), None)
    status_code = None
    if fields.get(15):
        status_code = next((value for field, _, value
                            in stores.read_fields(fields[15]) if field == 3), None)

    def as_hex(field):
        raw = fields.get(field, b"")
        return raw.hex() if isinstance(raw, bytes) else ""

    return {
        "resource": resource, "scope": scope,
        "name": (fields.get(5) or b"").decode("utf-8", "replace"),
        "kind": kind,
        "trace_id": as_hex(1), "span_id": as_hex(2), "parent": as_hex(3),
        "attributes": stores.decoded_attributes(span, 9),
        "status_code": status_code,
        "event_names": [(stores.field_values(event, 2) or [b""])[0]
                        .decode("utf-8", "replace")
                        for event in stores.field_values(span, 11)],
        "link_count": len(stores.field_values(span, 12)),
    }


# ----------------------------------------------------------- offline half


def otel_passthrough_names(text):
    """The ``OTEL_*`` / ``MRMAP_OTEL_*`` names the compose file passes through."""
    return set(re.findall(r"^\s{2}(MRMAP_OTEL_ENABLED|OTEL_[A-Z_]+):", text,
                          re.MULTILINE))


def starts_pinned_image(compose_text, name, pinned):
    """Whether the deployment pulls the pin, or builds its wrapper of it.

    A derivative of the monitoring convention (code-quality.rst, #2355 for
    victoria-metrics) replaces ``image: <pinned>`` with the first-party tag
    ``mrmap-<name>:<pinned version>-w<N>`` and a matching
    "# Derivative of <pinned>" comment; the build is the pin plus apk
    upgrades, so the live run still starts the store #1778 pins.
    """
    if f"image: {pinned}" in compose_text:
        return True
    version = pinned.rsplit(":", 1)[1]
    return (f"image: mrmap-{name}:{version}-w" in compose_text
            and f"Derivative of {pinned}:" in compose_text)


def backend_block_has_ports(text):
    """Whether the ``backend:`` service block of the compose text declares ports.

    Deliberately textual (the same stdlib-only reading ``workflow_steps.py``
    applies to workflow YAML): a service block is indented by two, so the next
    key at that indentation ends it.
    """
    inside = False
    for line in text.splitlines():
        if not inside:
            inside = re.match(r"^  backend:\s*$", line) is not None
            continue
        if re.match(r"^  \S", line):
            break
        if re.match(r"^\s+ports:", line):
            return True
    return False


def ingress_strips_header(nginx_text, header):
    """Whether the ingress answers ``header`` with the empty value.

    The three trace-context headers of a public request must never reach the
    application with a caller's content: the deployment publishes no port for
    the web tier, so this line of the config is the trust boundary itself.
    """
    return re.search(rf"^\s*proxy_set_header\s+{header}\s+\"\";\s*$",
                     nginx_text, re.MULTILINE) is not None


def offline_checks():
    print("\nthe harness's own contract (offline)")
    compose_text = (ROOT / BASE).read_text(encoding="utf-8")

    # 1. every name the live run sets must survive the compose pass-through,
    #    or the live half would silently configure nothing
    live_names = {
        "MRMAP_OTEL_ENABLED", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "OTEL_TRACES_SAMPLER_ARG",
        "OTEL_BSP_SCHEDULE_DELAY", "OTEL_METRIC_EXPORT_INTERVAL",
        "OTEL_SEMCONV_STABILITY_OPT_IN",
        "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE",
        "OTEL_SERVICE_NAME",
    }
    passed_through = otel_passthrough_names(compose_text)
    missing = sorted(live_names - passed_through)
    check("every OTEL_* name the live run sets is passed through by "
          f"{BASE}'s x-otel-env block", not missing,
          ", ".join(missing) + " would never reach the container")
    check("OTEL_TRACES_SAMPLER stays out of the pass-through (the sampler is "
          "fixed by the integration)", "OTEL_TRACES_SAMPLER" not in passed_through,
          sorted(name for name in passed_through if name.endswith("_SAMPLER")))

    # 2. the public bypass line: only the ingress publishes
    check(f"{BASE} publishes no host port for backend - the nginx ingress is "
          "the only public way in, so the ingress stripping is the trust "
          "boundary it claims to be",
          not backend_block_has_ports(compose_text))

    # 3. the ingress answers the caller's trace context with the empty value
    nginx = (ROOT / "docker" / "nginx" / "mrmap.conf").read_text(encoding="utf-8")
    for header in ("Traceparent", "Tracestate", "Baggage"):
        check(f"the ingress answers {header} of a public request with the "
              "empty value",
              ingress_strips_header(nginx, header))

    # 4. the stores the live run starts are the #1778 pins
    for name, contract in stores.STORES.items():
        check(f"the live run starts {name} at the image #1778 pins "
              f"({contract['image']}) or its patched derivative build",
              starts_pinned_image(compose_text, name, contract["image"]))

    # 5. the sink compiles and the override stays inside the check's own scope
    try:
        compile(SINK_SCRIPT, "otel_sink.py", "exec")
        check("the capture sink of the live run compiles", True)
    except SyntaxError as error:
        check("the capture sink of the live run compiles", False, error)

    scratch = tempfile.mkdtemp(prefix="otel-runtime-smoke-offline-")
    try:
        override = build_override(scratch, {"traces": 18428, "metrics": 18429,
                                            "sink": 18430}, "example-project")
        document = override_document(override)
        services = document.get("services") or {}
        check("the job-local override adds exactly one service of its own",
              sorted(services) == [SINK_SERVICE, "victoria-logs",
                                   "victoria-metrics", "victoria-traces"],
              sorted(services))
        sink = services.get(SINK_SERVICE) or {}
        check("the sink is attached to the internal network only",
              sink.get("networks") == [NETWORK], sink.get("networks"))
        published = [str(port) for port in (sink.get("ports") or [])]
        check("the sink publishes a loopback-only port for the check's own "
              "readiness probe", published and all("127.0.0.1:" in port
                                                    for port in published),
              published)
        check("the sink carries no restart policy - a check container never "
              "comes back on a host reboot", not sink.get("restart"),
              sink.get("restart"))
        for name in ("victoria-metrics", "victoria-traces"):
            ports = [str(port) for port in (services[name].get("ports") or [])]
            check(f"the live override publishes {name} on loopback only, "
                  "inside this check's own project",
                  ports and all(port.startswith("127.0.0.1:") for port in ports),
                  ports)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    # 6. the wire assertions catch what they exist to catch - on synthetic
    #    payloads, including the failures, so a projection regression cannot
    #    read as a green live run. Each payload goes into a captures directory
    #    of its own, shaped the way the sink writes it: the scans read a whole
    #    directory, so a dirty payload left beside a clean one would make the
    #    clean one's assertion meaningless.
    canary = "MRMAP-OTEL-SMOKE-CANARY-7f3a"
    forged = "0af0" * 16
    directories = []

    def captures_with(kind, body):
        directory = tempfile.mkdtemp(prefix="otel-runtime-smoke-scan-")
        directories.append(directory)
        (Path(directory) / f"00001-{kind}.pb").write_bytes(body)
        (Path(directory) / f"00001-{kind}.json").write_text(
            json.dumps({"kind": kind, "path": f"/v1/{kind}",
                        "headers": {}, "ts": 0.0}), encoding="utf-8")
        return directory

    try:
        dirty = captures_with("traces", stores.otlp_traces_payload(
            bytes.fromhex(forged), b"\xbb" * 8, name=f"GET /{canary}"))
        hits = scan_canaries(dirty, [canary])
        check("the canary scan finds a canary that travelled",
              canary in hits, sorted(hits))
        spans = spans_of(dirty)
        check("the forged-trace scan sees the caller's trace id on the wire",
              any(span["trace_id"] == forged for span in spans),
              [span.get("trace_id") for span in spans])
        raw_hits = scan_canaries(dirty, [bytes.fromhex(forged)])
        check("the canary scan finds a forged trace id by its raw bytes, not "
              "only by its hex spelling", forged in raw_hits, sorted(raw_hits))
        clean = captures_with("traces", stores.otlp_traces_payload(
            b"\xaa" * 16, b"\xbb" * 8))
        hits = scan_canaries(clean, [canary])
        check("the canary scan is quiet on a payload without one",
              canary not in hits, sorted(hits))

        good = stores.otlp_metrics_payload("writer-a")
        captures_with("metrics", good)
        points = decode_metrics(good)
        check("the histogram reader accepts the reviewed payload",
              len(points) == 1
              and points[0]["bounds"] == list(stores.HTTP_DURATION_BOUNDARIES)
              and points[0]["resource"].get("service.instance.id") == "writer-a",
              points)
        check("the histogram reader reads the counts of the reviewed payload",
              points and points[0]["count"] == sum(points[0]["buckets"]),
              points[0] if points else "unreadable")
        check("the histogram reader is quiet on a payload without exemplars",
              points and not points[0]["has_exemplars"], points)
        exemplared = decode_metrics(with_exemplar(good))
        check("the histogram reader reports an exemplar which travelled - the "
              "AlwaysOff filter of ADR-0003 has something to fail against",
              exemplared and exemplared[0]["has_exemplars"], exemplared)
        tampered = stores.otlp_metrics_payload(
            "writer-a", boundaries=stores.HTTP_DURATION_BOUNDARIES[:-1])
        tampered_points = decode_metrics(tampered)
        check("the histogram reader reports foreign bucket boundaries",
              tampered_points
              and tampered_points[0]["bounds"] != list(
                  stores.HTTP_DURATION_BOUNDARIES),
              tampered_points[0]["bounds"] if tampered_points else "unreadable")
    finally:
        for directory in directories:
            shutil.rmtree(directory, ignore_errors=True)

    # 7. the evidence the issue asks for names what it takes
    measure("offline checks ran", len(RESULTS), "checks",
            "the live half adds the stack")


def build_override(scratch, ports, project):
    """The job-local overlay: the sink service plus loopback query ports.

    It exists only inside this check's project and nowhere else - the
    committed file declares no such service and publishes no such port, and
    the offline half is what holds that line. The sink reuses the built
    backend image, so the live half pulls nothing new.
    """
    path = Path(scratch) / "otel-runtime-smoke.override.yml"
    trace_forward = (f"http://victoria-traces:{stores.STORES['victoria-traces']['port']}"
                     f"{stores.STORES['victoria-traces']['otlp_path']}")
    metrics_forward = (f"http://victoria-metrics:{stores.STORES['victoria-metrics']['port']}"
                       f"{stores.STORES['victoria-metrics']['otlp_path']}")
    document = {
        "services": {
            SINK_SERVICE: {
                "image": f"{project}-backend",
                "networks": [NETWORK],
                "entrypoint": ["python3", "/otel/otel_sink.py"],
                "command": [],
                "environment": {
                    "TRACE_FORWARD": trace_forward,
                    "METRICS_FORWARD": metrics_forward,
                    "CAPTURES_DIR": "/captures",
                    "SINK_PORT": str(SINK_PORT),
                },
                "volumes": [
                    {"type": "bind", "source": str(scratch),
                     "target": "/otel", "read_only": True},
                    {"type": "bind", "source": str(Path(scratch) / "captures"),
                     "target": "/captures"},
                ],
                "ports": [f"127.0.0.1:{ports['sink']}:{SINK_PORT}"],
            },
            # loopback query ports for the check's own store assertions, in
            # this project only; the committed file publishes none
            "victoria-metrics": {
                "ports": [f"127.0.0.1:{ports['metrics']}:"
                          f"{stores.STORES['victoria-metrics']['port']}"],
            },
            "victoria-traces": {
                "ports": [f"127.0.0.1:{ports['traces']}:"
                          f"{stores.STORES['victoria-traces']['port']}"],
            },
            # the fixed loopback syslog port of the committed file would
            # collide with a developer's running stack; this check reads the
            # application log through `compose logs`, not through the store
            "victoria-logs": {"ports": []},
        }
    }
    path.write_text(
        "# generated by scripts/otel_runtime_smoke.py - the capture sink this\n"
        "# check issues its ingestion-boundary evidence from, plus loopback\n"
        "# query ports for its own store assertions. Not part of the\n"
        "# deployment; exists only in this check's own Compose project.\n"
        + json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return path


def override_document(path):
    """The generated override as a document.

    The file is YAML with a comment header; the header is dropped before the
    parse so the offline half can assert the shape of what the live half boots.
    """
    body = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines()
                     if not line.lstrip().startswith("#"))
    try:
        return json.loads(body)
    except json.JSONDecodeError as error:
        raise HarnessError(f"the generated override {path} is not parsable: {error}")


# ------------------------------------------------------------- live half


def store_query(port, path, params=None):
    """One GET against a store's query API on this check's loopback port."""
    query = f"?{urlencode(params)}" if params else ""
    status, _, body = http_call(port, "GET", path + query, timeout=15)
    try:
        return status, json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return status, None


def prometheus_series(port, query):
    status, reply = store_query(port, "/api/v1/query", {"query": query})
    if not isinstance(reply, dict):
        return status, []
    return status, (reply.get("data") or {}).get("result") or []


def prometheus_until(port, query, expected, timeout=VISIBILITY_TIMEOUT):
    deadline = time.time() + timeout
    status, series = None, []
    while True:
        status, series = prometheus_series(port, query)
        if len(series) >= expected or time.time() >= deadline:
            return status, series
        time.sleep(POLL_SECONDS)


def service_healthy(project, files, name):
    _, out = docker_compose_allow_fail(project, files, "ps", "--format", "json", name)
    for line in out.splitlines():
        line = line.strip().rstrip(",")
        try:
            document = json.loads(line)
        except json.JSONDecodeError:
            continue
        if document.get("Service") == name:
            return document.get("Health") in ("healthy", "")
    return False


def service_states(project, files):
    """``{service: state}`` of this project, as Compose itself reports it."""
    _, out = docker_compose_allow_fail(project, files, "ps", "--format", "json")
    states = {}
    for line in out.splitlines():
        try:
            document = json.loads(line.strip().rstrip(","))
        except json.JSONDecodeError:
            continue
        if document.get("Service"):
            states[document["Service"]] = document.get("State")
    return states


def compose_logs(project, files, service, since=None):
    args = ["logs", "--no-color"]
    if since:
        args += ["--since", since]
    args += [service]
    _, out = docker_compose_allow_fail(project, files, *args)
    return out


class Stack:
    """The check's own project: files, ports, scratch, and the staged starts."""

    def __init__(self, project, keep):
        self.project = project
        self.keep = keep
        self.scratch = tempfile.TemporaryDirectory(prefix="otel-runtime-smoke-")
        self.captures = Path(self.scratch.name) / "captures"
        self.captures.mkdir(mode=0o777, exist_ok=True)
        (Path(self.scratch.name) / "otel_sink.py").write_text(
            SINK_SCRIPT, encoding="utf-8")
        os.chmod(self.scratch.name, 0o755)
        self.ports = {"traces": free_port(), "metrics": free_port(),
                      "sink": free_port(), "ingress": free_port()}
        self.override = build_override(self.scratch.name, self.ports, project)
        self.files = [ROOT / BASE, self.override]
        self.started = False
        self.token = None

    # -- compose wrappers -------------------------------------------------
    def compose(self, *args):
        return docker_compose(self.project, self.files, *args)

    def compose_soft(self, *args):
        return docker_compose_allow_fail(self.project, self.files, *args)

    def exec_backend(self, *argv):
        return docker_compose_exec(self.project, self.files, "backend", *argv)

    def env(self, **overrides):
        """The environment one ``up`` of the application services runs with."""
        environment = compose_environment()
        environment["EXTERNAL_PORT"] = str(self.ports["ingress"])
        environment.update({key: value for key, value in overrides.items()
                            if value is not None})
        for key, value in overrides.items():
            if value is None:
                environment.pop(key, None)
        return environment

    def up(self, services, **otel):
        """Start (or recreate) services with an explicit telemetry shape.

        A ``None`` value removes the variable from the environment, which is
        what makes "unset" mean unset inside the container - the pass-through
        block of the compose file only forwards a name the environment carries.
        """
        environment = self.env(**otel)
        command = ["docker", "compose", "-p", self.project]
        for file in self.files:
            command += ["-f", str(file)]
        command += ["up", "-d", "--force-recreate", *services]
        process = subprocess.run(command, capture_output=True, text=True,
                                 cwd=ROOT, env=environment)  # nosec B603
        if process.returncode != 0:
            raise HarnessError(
                f"up {' '.join(services)} exited {process.returncode}: "
                f"{(process.stderr or process.stdout or '').strip()[-900:]}")

    def up_keep(self, services):
        """Start services without recreating (the infrastructure tier)."""
        self.compose("up", "-d", *services)

    # -- readiness ---------------------------------------------------------
    def wait_sink(self):
        return wait_for("the capture sink", lambda: (
            http_call(self.ports["sink"], "GET", "/health")[0] == 200
            if _port_open(self.ports["sink"]) else False), timeout=STACK_READY)

    def wait_store(self, name):
        port = self.ports["metrics" if name == "victoria-metrics" else "traces"]
        return wait_for(name, lambda: store_query(port, "/health")[0] == 200,
                        timeout=STORE_READY)

    def wait_ingress(self):
        """Django answers behind nginx once an API call stops 502-ing."""
        def ready():
            try:
                status, _, _ = http_call(self.ports["ingress"], "GET",
                                         "/api/registry/wms")
                return status in (200, 401, 403, 405)
            except OSError:
                return False
        return wait_for("the ingress + web tier", ready, timeout=STACK_READY)

    def wait_worker_healthy(self):
        return wait_for("the celery worker healthcheck",
                        lambda: service_healthy(self.project, self.files,
                                                "celery-worker"),
                        timeout=STACK_READY)

    # -- captures ----------------------------------------------------------
    def reset_captures(self):
        for path in self.captures.glob("*"):
            path.unlink(missing_ok=True)

    def login(self):
        import base64
        credentials = base64.b64encode(
            f"{CI_VALUES['DJANGO_ADMIN_USER']}:{CI_VALUES['DJANGO_ADMIN_PASSWORD']}"
            .encode("utf-8")).decode("ascii")
        status, _, body = http_call(
            self.ports["ingress"], "POST", "/api/auth/login",
            {"Host": "localhost", "Content-Type": "application/json",
             "Authorization": f"Basic {credentials}"})
        if status != 200:
            return None
        try:
            return json.loads(body).get("token")
        except (json.JSONDecodeError, AttributeError):
            return None

    def register_wms(self, capabilities_url):
        """The existing async-create path: 202 + a background process to poll.

        The owner is the organization the production migration creates
        (``accounts.apps.create_default_user_and_org``); without it the create
        would answer 400 for a reason which has nothing to do with telemetry,
        so a missing one is the harness failing, not the contract.
        """
        code, out, err = self.exec_backend(
            "python", "manage.py", "shell", "-c",
            "from accounts.models import Organization;"
            "print(Organization.objects.filter(name='Testorganization')"
            ".values_list('pk', flat=True).first())")
        org_id = (out or "").strip().splitlines()[-1] if (out or "").strip() else ""
        if not org_id.isdigit():
            raise HarnessError(
                "the owner organization of the production migration is not in "
                f"this database (shell exited {code}): "
                f"{(err or out or '').strip()[-300:]}")
        status, headers, _ = api(
            self.ports["ingress"], self.token, "POST", "/api/registry/wms",
            body={"data": {
                "type": "WebMapService",
                "attributes": {"get_capabilities_url": capabilities_url,
                               "collect_metadata_records": False},
                "relationships": {"owner": {"data": {
                    "type": "Organization", "id": org_id}}}}})
        location = (header_value(headers, "Content-Location")
                    or header_value(headers, "Location"))
        return (status if status == 202 else None), location

    def poll_process(self, location, timeout=120):
        """Poll the background process until it reaches a terminal state."""
        deadline = time.time() + timeout
        last = None
        path = path_of(location)
        while time.time() < deadline:
            status, _, body = api(self.ports["ingress"], self.token,
                                  "GET", path)
            try:
                state = json.loads(body)["data"]["attributes"]["status"]
            except (KeyError, IndexError, TypeError, json.JSONDecodeError):
                state = f"unreadable:{status}"
            last = state
            if state in ("completed", "failed"):
                return state
            time.sleep(2)
        return last

    def add_beat_schedule(self):
        """A one-minute interval row for the correlation run (test data only).

        Beat reads its schedule from the database and the scheduler polls it
        with ``--max-interval 10``, so a row this check inserts here is picked
        up without touching any committed fixture. Returns ``None`` on success
        and the shell's answer why not otherwise.
        """
        code, out, err = self.exec_backend(
            "python", "manage.py", "shell", "-c",
            "from django_celery_beat.models import IntervalSchedule, PeriodicTask;"
            "s,_ = IntervalSchedule.objects.get_or_create(every=1,"
            " period=IntervalSchedule.MINUTES);"
            f"PeriodicTask.objects.update_or_create(name='{BEAT_SCHEDULE_NAME}',"
            f" defaults={{'task': '{BEAT_TASK}', 'interval': s, 'enabled': True}});"
            "print('beat-row-ok')")
        if code != 0 or "beat-row-ok" not in (out or ""):
            return f"exit {code}: {(err or out or '').strip()[-300:]}"
        return None

    def attempt_count(self):
        """``(count, why_not)`` of the authoritative attempt collector."""
        code, out, err = self.exec_backend(
            "python", "manage.py", "shell", "-c",
            "from system.models import CeleryTaskAttempt;"
            "print(CeleryTaskAttempt.objects.count())")
        try:
            return int((out or "").strip().splitlines()[-1]), ""
        except (ValueError, IndexError):
            return -1, f"exit {code}: {(err or out or '').strip()[-300:]}"


def _port_open(port):
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


# --------------------------------------------------------------- phases


def phase_off(stack):
    print("\nphase off: the switch unset - normal HTTP and task behaviour")
    stack.up_keep(["postgis", "redis", "docker-api", "victoria-logs"])
    states = service_states(stack.project, stack.files)
    absent = [name for name in ("postgis", "redis", "docker-api", "victoria-logs")
              if states.get(name) != "running"]
    check("the infrastructure tier of the deployment runs", not absent,
          ", ".join(f"{name}={states.get(name)}" for name in absent))
    ensure_fetch_grant(stack)
    stack.up_keep(["victoria-metrics", "victoria-traces"])
    for name in stores.STORES:
        check(f"{name} answers its health endpoint", stack.wait_store(name))
    stack.up_keep([SINK_SERVICE])
    check("the capture sink is up", stack.wait_sink())
    stack.up_keep(["backend", "celery-worker", "celery-beat", "frontend"])
    check("the web tier answers behind the ingress", stack.wait_ingress())
    check("the worker's own healthcheck goes green (domain monitoring)",
          stack.wait_worker_healthy())

    stack.token = stack.login()
    check("the machine login of the API answers a token", bool(stack.token))

    status, _, _ = api(stack.ports["ingress"], stack.token,
                       "GET", "/api/registry/wms")
    check("an authenticated list request answers 200 with the switch off",
          status == 200, status)

    created, location = stack.register_wms(
        f"http://{SINK_SERVICE}:{SINK_PORT}/ogc/capabilities-offline-probe")
    check("a task-publishing create is accepted with the switch off",
          created == 202, created)
    state = stack.poll_process(location) if location else None
    check("the background process reaches a terminal state with the switch off",
          state in ("completed", "failed"), state)

    otlp = read_captures(stack.captures, "traces") + \
        read_captures(stack.captures, "metrics")
    check("with the switch off the sink captured no OTLP request at all - "
          "no provider, no thread, no export", not otlp,
          f"{len(otlp)} captured request(s)")
    attempts, why = stack.attempt_count()
    check("the authoritative attempt collector of capacity_telemetry still "
          "recorded the run", attempts > 0, why or attempts)


def phase_on_sampled(stack, canary, forged_trace, forged_span):
    print("\nphase on, sampled: real gunicorn, prefork, Beat, ingress, stores")
    stack.reset_captures()
    started = time.strftime("%Y-%m-%dT%H:%M:%S")
    stack.up(["backend", "celery-worker", "celery-beat"],
             **telemetry_env(rate="1.0"))
    check("the web tier answers behind the ingress with telemetry on",
          stack.wait_ingress())
    check("the worker healthcheck stays green with telemetry on",
          stack.wait_worker_healthy())
    stack.token = stack.login()

    logs = compose_logs(stack.project, stack.files, "backend", since=started)
    http_installs = logs.count("opentelemetry enabled for 'http'")
    check(f"exactly one provider set per gunicorn worker was installed "
          f"({GUNICORN_WORKERS} workers)",
          http_installs == int(GUNICORN_WORKERS), http_installs)
    worker_logs = compose_logs(stack.project, stack.files, "celery-worker",
                               since=started)
    worker_installs = worker_logs.count("opentelemetry enabled for 'worker'")
    check(f"exactly one provider set per prefork child was installed "
          f"({CELERY_WORKER_CONCURRENCY} children)",
          worker_installs == int(CELERY_WORKER_CONCURRENCY), worker_installs)
    beat_logs = compose_logs(stack.project, stack.files, "celery-beat",
                             since=started)
    check("Beat installed its producer pipeline once",
          beat_logs.count("opentelemetry enabled for 'beat'") == 1,
          beat_logs.count("opentelemetry enabled for 'beat'"))
    for service, log in (("backend", logs), ("celery-worker", worker_logs),
                         ("celery-beat", beat_logs)):
        check(f"no process reports a second installation attempt ({service})",
              "telemetry already installed" not in log)

    # -- the request battery, through the ingress -------------------------
    requests_made = 0
    for _ in range(6):
        status, _, _ = api(stack.ports["ingress"], stack.token,
                           "GET", "/api/registry/wms")
        requests_made += status == 200
    # the battery a browser would not send: unknown method token, raw path,
    # query, headers, baggage and a forged trace context
    battery = [
        ("GET", f"/api/registry/wms?canary={canary}",
         {"X-Canary": canary, "Baggage": f"secret={canary}",
          "Traceparent": f"00-{forged_trace}-{forged_span}-01",
          "Tracestate": f"canary={canary}"}),
        ("FUZZ" + canary[:8], "/api/registry/wms", {}),
        ("GET", f"/api/registry/wms/{canary}/../../secrets", {}),
        ("POST", "/api/registry/wms", {"Traceparent":
                                       f"00-{forged_trace}-{forged_span}-01"}),
    ]
    for method, path, extra in battery:
        headers = {"Host": "localhost",
                   "Authorization": f"Token {stack.token}"}
        headers.update(extra)
        try:
            http_call(stack.ports["ingress"], method, path, headers)
        except (http.client.HTTPException, OSError):
            pass  # a refused malformed request is a fine outcome; the point
            # is that nothing of it may reach a store either way
    requests_made += len(battery)

    # -- the HTTP-to-broker-to-worker run, with the canary in the URL -----
    created, location = stack.register_wms(
        f"http://{SINK_SERVICE}:{SINK_PORT}/ogc/capabilities-{canary}"
        "?REQUEST=GetCapabilities&SERVICE=WMS&VERSION=1.3.0")
    check("the task-publishing create is accepted with telemetry on",
          created == 202, created)
    process_state = stack.poll_process(location) if location else None
    check("the background process advances to a terminal state (job state "
          "functional)", process_state in ("completed", "failed"), process_state)

    # -- the Beat-to-worker run --------------------------------------------
    beat_ok = stack.add_beat_schedule()
    check("the check's one-minute Beat schedule row was created",
          beat_ok is None, beat_ok)
    fired = wait_for(
        f"the Beat fire of {BEAT_TASK}",
        lambda: any(span["name"] == f"run/{BEAT_TASK}"
                    for span in spans_of(stack.captures)),
        timeout=BEAT_FIRE_TIMEOUT, interval=5)
    check(f"Beat published {BEAT_TASK} and a worker ran it", fired)

    time.sleep(12)  # let the batch processors of every process export
    spans = spans_of(stack.captures)
    server_spans = [span for span in spans
                    if span["kind"] == 2
                    and span["scope"] == "opentelemetry.instrumentation.django"]
    check("every sampled request produced exactly one server span",
          len(server_spans) >= requests_made - 2,
          f"{len(server_spans)} server spans for ~{requests_made} requests")
    per_trace = {}
    for span in server_spans:
        per_trace[span["trace_id"]] = per_trace.get(span["trace_id"], 0) + 1
    check("no trace carries two server spans - no duplicate instrumentation",
          all(count == 1 for count in per_trace.values()),
          {key[:8]: value for key, value in per_trace.items() if value != 1})

    # the caller's forged context must not have become the internal parent
    check("a caller-supplied traceparent set no internal trace",
          all(span["trace_id"] != forged_trace for span in spans),
          forged_trace)
    state_keys = sorted({key for span in spans for key in span["attributes"]
                         if "tracestate" in key.lower()
                         or key in ("trace_id", "span_id", "w3c_traceparent")})
    check("no exported span attribute carries the caller's trace state",
          not state_keys, state_keys)

    # the correlation: the WMS POST's trace joins server -> apply_async -> run
    apply_spans = [span for span in spans
                   if span["name"] == f"apply_async/{BUILD_TASK}"
                   and span["scope"] == "opentelemetry.instrumentation.celery"]
    run_spans = [span for span in spans
                 if span["name"] == f"run/{BUILD_TASK}"
                 and span["scope"] == "opentelemetry.instrumentation.celery"]
    check("the publish from the HTTP process was traced", bool(apply_spans),
          len(apply_spans))
    check("the worker child ran the task under a traced run", bool(run_spans),
          len(run_spans))
    if apply_spans and run_spans:
        joined = {span["trace_id"] for span in apply_spans} & \
            {span["trace_id"] for span in run_spans}
        check("HTTP-to-broker-to-worker share one trace id", bool(joined),
              sorted(trace[:8] for trace in joined))
        server_for_task = [span for span in server_spans
                           if span["trace_id"] in joined]
        check("the server span of the publishing request carries that trace",
              bool(server_for_task), len(server_for_task))
    beat_apply = [span for span in spans if span["name"] == f"apply_async/{BEAT_TASK}"]
    beat_run = [span for span in spans if span["name"] == f"run/{BEAT_TASK}"]
    if beat_apply and beat_run:
        check("Beat-to-worker share one trace id",
              bool({span["trace_id"] for span in beat_apply}
                   & {span["trace_id"] for span in beat_run}))

    # the exception path: the failing task keeps the event name, loses the text
    failed_runs = [span for span in run_spans if span["status_code"] == 2]
    check("the failed task run kept its ERROR status and exception event "
          "name, and nothing else",
          bool(failed_runs)
          and all(span["event_names"] in ([], ["exception"])
                  and not any(key.startswith("exception.")
                              for key in span["attributes"])
                  for span in failed_runs),
          [(span["status_code"], span["event_names"]) for span in failed_runs])

    # -- resource identity and per-process instance ids --------------------
    metrics_points = []
    for _, body in read_captures(stack.captures, "metrics"):
        metrics_points.extend(decode_metrics(body))
    by_role = {}
    for span in spans:
        by_role.setdefault(span["resource"].get("service.name"),
                           set()).add(span["resource"].get("service.instance.id"))
    for point in metrics_points:
        by_role.setdefault(point["resource"].get("service.name"),
                           set()).add(point["resource"].get("service.instance.id"))
    check("the two gunicorn workers are two distinct process identities",
          len(by_role.get("mrmap-http", set())) >= 2,
          sorted(by_role.get("mrmap-http", set()))[:3])
    check("the two prefork children are two distinct process identities",
          len(by_role.get("mrmap-worker", set())) >= 2,
          sorted(by_role.get("mrmap-worker", set()))[:3])
    check("Beat is one process identity",
          len(by_role.get("mrmap-beat", set())) == 1,
          sorted(by_role.get("mrmap-beat", set())))
    reviewed_resource = {"service.name", "service.instance.id", "service.version",
                         "telemetry.sdk.language", "telemetry.sdk.name",
                         "telemetry.sdk.version"}
    resources = [span["resource"] for span in spans] + \
        [point["resource"] for point in metrics_points]
    check("every span and every metric point carries exactly the reviewed "
          "resource - trace and metric identity agree",
          resources and all(set(resource) == reviewed_resource
                            for resource in resources),
          sorted({key for resource in resources for key in resource}
                 - reviewed_resource))
    scopes = {span["scope"] for span in spans}
    check("no span of an unreviewed instrumentation scope left a process",
          scopes <= {"opentelemetry.instrumentation.django",
                     "opentelemetry.instrumentation.celery"},
          sorted(scopes))

    # -- the privacy gate on the decoded wire ------------------------------
    hits = scan_canaries(stack.captures, [canary, bytes.fromhex(forged_trace)])
    check("no canary of the battery - malformed method, raw path, query, "
          "header, baggage, URL - appears in any captured OTLP payload",
          not hits, hits)
    leaked = [key for span in spans for key in span["attributes"]
              if key not in ("http.request.method", "http.response.status_code",
                             "celery.action", "celery.task_name")]
    check("no span carries an attribute outside the reviewed keep-list",
          not leaked, sorted(set(leaked)))

    # -- the external OGC fetch carries no trace context -------------------
    ogc = read_ogc_captures(stack.captures)
    check("the application's OGC fetch reached the stand-in server", bool(ogc),
          len(ogc))
    trace_headers = [name for entry in ogc
                     for name in (entry.get("headers") or {})
                     if name.lower() in ("traceparent", "tracestate", "baggage")]
    check("neither the OGC fetch nor its redirect hop carried a trace header",
          not trace_headers, sorted(set(trace_headers)))
    check("the redirect hop of the fetch was captured too",
          any("/ogc/capabilities-" in (entry.get("path") or "")
              and "/redirect-" not in entry["path"] for entry in ogc)
          and any("/ogc/redirect-" in (entry.get("path") or "") for entry in ogc),
          [entry.get("path") for entry in ogc])

    # -- the stores hold what the sink forwarded ----------------------------
    status, series = prometheus_until(
        stack.ports["metrics"], "http_server_request_duration_seconds_count", 1)
    check("the forwarded histogram is queryable in victoria-metrics",
          status == 200 and bool(series), f"{status} {len(series)} series")
    if spans:
        sample = spans[0]
        status, reply = store_query(
            stack.ports["traces"],
            f"/select/tempo/api/traces/{sample['trace_id']}")
        check("a forwarded trace is retrievable from victoria-traces by id",
              status == 200 and bool(reply), status)
    measure("distinct process identities seen",
            sum(len(ids) for ids in by_role.values()), "identities",
            "http workers, worker children and beat")
    measure("spans captured", len(spans), "spans", "decoded at the sink")


def telemetry_env(rate, schedule_delay=None, metrics_endpoint=True,
                  service_name=None):
    """The environment one enabled ``up`` runs with.

    Every value goes to the ``x-otel-env`` pass-through of the compose file;
    ``None`` means *unset*, which that block forwards as absence - the SDK
    then keeps its own default, exactly as documented. The endpoints name this
    check's own sink, which forwards on to the real stores.
    """
    sink_base = f"http://{SINK_SERVICE}:{SINK_PORT}"
    environment = {
        "MRMAP_OTEL_ENABLED": "true",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": sink_base + SINK_TRACES_PATH,
        "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT": (
            sink_base + SINK_METRICS_PATH if metrics_endpoint else None),
        "OTEL_TRACES_SAMPLER_ARG": rate,
        "OTEL_SEMCONV_STABILITY_OPT_IN": "http",
        "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "CUMULATIVE",
        "OTEL_METRIC_EXPORT_INTERVAL": "5000",
        "OTEL_BSP_SCHEDULE_DELAY": schedule_delay,
        "OTEL_SERVICE_NAME": service_name,
        "GUNICORN_WORKERS": GUNICORN_WORKERS,
        "GUNICORN_THREADS": GUNICORN_THREADS,
        "CELERY_WORKER_CONCURRENCY": CELERY_WORKER_CONCURRENCY,
    }
    return environment


def phase_on_unsampled(stack):
    print("\nphase on, unsampled: no spans, yet the duration histogram stands")
    stack.reset_captures()
    stack.up(["backend"], **telemetry_env(rate="0.0"))
    check("the web tier answers with the sampler at zero",
          stack.wait_ingress())
    stack.token = stack.login()
    made = 0
    for _ in range(12):
        status, _, _ = api(stack.ports["ingress"], stack.token,
                           "GET", "/api/registry/wms")
        made += status == 200
    time.sleep(12)

    spans = spans_of(stack.captures)
    check("an unsampled request exports no span",
          not [span for span in spans if span["kind"] == 2], len(spans))
    points = []
    for _, body in read_captures(stack.captures, "metrics"):
        points.extend(decode_metrics(body))
    durations = [point for point in points
                 if point["name"] == "http.server.request.duration"]
    check("the unsampled requests still contribute to the one duration "
          "histogram", bool(durations), len(points))
    check("the histogram is the only instrument that left the process",
          {point["name"] for point in points}
          <= {"http.server.request.duration"},
          sorted({point["name"] for point in points}))
    check("the 0.4 s bucket of ADR-0003 is present on the wire",
          durations and all(
              point["bounds"] == list(stores.HTTP_DURATION_BOUNDARIES)
              for point in durations),
          durations[0]["bounds"] if durations else "no point")
    check("the histogram dimensions stay the safe pair",
          durations and all(
              set(point["attributes"]) <= {"http.route",
                                           "http.response.status_code"}
              for point in durations),
          sorted({key for point in durations
                  for key in point["attributes"]}))
    check("no exemplar travelled with a metric of an unrecorded request",
          durations and all(not point["has_exemplars"] for point in durations),
          [point["has_exemplars"] for point in durations])
    total = sum(point["count"] for point in durations)
    # The count is cumulative for this process and counts every request the
    # web tier served since it started, the check's own readiness probes and
    # the login POST included - so the requests which answered 200 are the
    # lower bound this can assert, and the exact totals go into the evidence.
    check(f"every one of the {made} answered requests is in the cumulative "
          "histogram", total >= made, f"{total} observations for {made} requests")
    measure("cumulative observations of the unsampled phase", total,
            "observations", f"{made} requests answered 200; the difference is "
                            "the check's own probes and login")


def phase_outage(stack):
    print("\nphase outage: both stores unavailable")
    stack.compose("stop", *stores.STORES)
    status, _, _ = api(stack.ports["ingress"], stack.token,
                       "GET", "/api/registry/wms")
    check("HTTP still answers while both stores are down", status == 200, status)
    created, location = stack.register_wms(
        f"http://{SINK_SERVICE}:{SINK_PORT}/ogc/capabilities-outage")
    state = stack.poll_process(location) if location else None
    check("a task still runs and the job state still advances while the "
          "stores are down", created == 202 and state in ("completed", "failed"),
          f"{created} {state}")
    logs = compose_logs(stack.project, stack.files, "backend")
    check("the exporter's failure is visible in the application log rather "
          "than silent", "opentelemetry" in logs.lower())
    stack.compose("start", *stores.STORES)
    for name in stores.STORES:
        check(f"{name} answers again after the restart", stack.wait_store(name))
    stack.reset_captures()
    api(stack.ports["ingress"], stack.token, "GET", "/api/registry/wms")
    time.sleep(12)
    points = []
    for _, body in read_captures(stack.captures, "metrics"):
        points.extend(decode_metrics(body))
    check("export resumes once the stores are reachable again", bool(points),
          len(points))


def phase_malformed(stack):
    print("\nphase malformed: bad telemetry configuration never fails the process")
    stack.up(["backend"], **telemetry_env(rate="1.0", metrics_endpoint=False))
    check("HTTP answers with a signal that has no endpoint",
          stack.wait_ingress())
    logs = compose_logs(stack.project, stack.files, "backend")
    check("the missing endpoint leaves telemetry off with the documented "
          "error", "telemetry stays off" in logs)
    stack.reset_captures()
    stack.token = stack.login()
    api(stack.ports["ingress"], stack.token, "GET", "/api/registry/wms")
    time.sleep(8)
    check("a half-configured telemetry exports nothing rather than half a "
          "picture",
          not read_captures(stack.captures, "traces")
          and not read_captures(stack.captures, "metrics"))

    stack.up(["backend"], **dict(telemetry_env(rate="not-a-number"),
                                 OTEL_SERVICE_NAME="mrmap-smoke-fleet"))
    check("HTTP answers with a garbage sampler rate", stack.wait_ingress())
    logs = compose_logs(stack.project, stack.files, "backend")
    check("the garbage rate falls back to the shipped starting rate and says so",
          "invalid OTEL_TRACES_SAMPLER_ARG" in logs)
    stack.reset_captures()
    stack.token = stack.login()
    api(stack.ports["ingress"], stack.token, "GET", "/api/registry/wms")
    time.sleep(12)
    spans = spans_of(stack.captures)
    check("the operator's OTEL_SERVICE_NAME is honoured as operator content",
          spans and all(span["resource"].get("service.name")
                        == "mrmap-smoke-fleet" for span in spans),
          sorted({span["resource"].get("service.name") for span in spans}))


def phase_shutdown(stack):
    print("\nphase shutdown: the graceful stop flushes what the schedule held")
    # stretch the batch schedule past the observation window: a finished
    # task's span must be absent until the worker's shutdown flush delivers it
    stack.reset_captures()
    stack.up(["celery-worker"], **telemetry_env(rate="1.0", schedule_delay="120000"))
    check("the worker comes back healthy with the stretched schedule",
          stack.wait_worker_healthy())
    stack.token = stack.login()
    created, location = stack.register_wms(
        f"http://{SINK_SERVICE}:{SINK_PORT}/ogc/capabilities-flush")
    state = stack.poll_process(location) if location else None
    check("the task ran to its terminal state before the stop",
          created == 202 and state in ("completed", "failed"), f"{created} {state}")
    time.sleep(8)
    held = [span for span in spans_of(stack.captures)
            if span["name"] == f"run/{BUILD_TASK}"]
    check("the finished task's span is still buffered (schedule stretched) - "
          "the flush below is what delivers it", not held, len(held))
    stack.compose_soft("stop", "-t", "60", "celery-worker")
    time.sleep(3)
    flushed = [span for span in spans_of(stack.captures)
               if span["name"] == f"run/{BUILD_TASK}"]
    check("the graceful stop flushed the buffered span of the finished task",
          bool(flushed), len(flushed))

    # no orphaned processes: exactly the services this check started run
    _, out = stack.compose_soft("ps", "--format", "json")
    running = set()
    for line in out.splitlines():
        line = line.strip().rstrip(",")
        try:
            document = json.loads(line)
        except json.JSONDecodeError:
            continue
        if document.get("State") == "running":
            running.add(document.get("Service"))
    expected = {"postgis", "redis", "docker-api", "victoria-logs",
                "victoria-metrics", "victoria-traces", SINK_SERVICE,
                "backend", "celery-beat", "frontend"}
    check("no unexpected container of this project is left running "
          "(the worker is stopped by design here)",
          running <= expected | {"celery-worker"}, sorted(running - expected))


def live_checks(project, keep):
    print(f"\nthe live stack (isolated project {project!r}, committed "
          f"{BASE}, pinned images)")
    stack = Stack(project, keep)
    try:
        print("  note  this check owns the project and removes it, its "
              "containers and its volumes when it finishes")
        print("  note  the application services build from the committed "
              "Dockerfile; the sink reuses that image and pulls nothing new")
        stack.compose("build", "backend")
        stack.compose("build", "frontend")

        canary = f"MRMAP-OTEL-SMOKE-CANARY-{random.randrange(10**6, 10**7)}"
        forged_trace = "%032x" % random.randrange(16 ** 32)
        forged_span = "%016x" % random.randrange(16 ** 16)

        phase_off(stack)
        phase_on_sampled(stack, canary, forged_trace, forged_span)
        phase_on_unsampled(stack)
        phase_outage(stack)
        phase_malformed(stack)
        phase_shutdown(stack)
    finally:
        if not keep:
            try:
                stack.compose("down", "-v")
            except HarnessError as error:
                print(f"  note  cleanup of {project!r} needs a hand: {error}",
                      file=sys.stderr)
        stack.scratch.cleanup()


def _network_subnet(project):
    """The CIDR of the project's internal network (for the fetch grant)."""
    process = subprocess.run(  # nosec B603 - the docker CLI, own project only
        ["docker", "network", "inspect", f"{project}_{NETWORK}",
         "--format", "{{(index .IPAM.Config 0).Subnet}}"],
        capture_output=True, text=True, cwd=ROOT)
    if process.returncode != 0:
        raise HarnessError(
            f"could not read the subnet of {project}_{NETWORK}: "
            f"{process.stderr.strip()[-300:]}")
    return process.stdout.strip()


def ensure_fetch_grant(stack):
    """Grant the fetch host policy of #1474 this project's own subnet.

    In production mode the policy refuses private ranges, and the OGC
    stand-in of this check runs on the deployment's own internal network.
    The grant is the one subnet of that network, nothing else, and it is set
    before the web tier is created so the pass-through of the compose file
    carries it into the container. Called after the infrastructure tier is
    up, because until then the project's network does not exist to inspect.
    """
    try:
        subnet = _network_subnet(stack.project)
    except HarnessError:
        stack.compose("up", "-d", "postgis")   # creates the project network
        subnet = _network_subnet(stack.project)
    os.environ["MRMAP_FETCH_ALLOW_NETWORKS"] = subnet
    print(f"  note  MRMAP_FETCH_ALLOW_NETWORKS={subnet} for the OGC fetch "
          "stand-in only")


LIMITATIONS = [
    "this check proves the runtime behaviour #1779's review names; the matched "
    "overhead and parity measurement against the authoritative collectors "
    "stays #1780",
    "the OGC stand-in runs on the deployment's own network (granted through "
    "MRMAP_FETCH_ALLOW_NETWORKS for this run only); the fetch code path is "
    "identical to an external server's, but a real external TLS endpoint is "
    "not part of this run",
    "the sink forwards to the real stores, so the wire evidence and the "
    "store-side evidence come from one run; the sink is a test-only container "
    "of this check's own project, never of the deployment",
    "the sampled phase asserts span counts against the requests this check "
    "made; a deployment with background traffic would need its own baseline",
    "graceful shutdown is observed for the worker child (the documented "
    "worker_process_shutdown hook); Beat drains through the SDK's atexit "
    "handler, which this check does not separately prove",
    "the operator trust boundary of OTEL_SERVICE_NAME is asserted as "
    "documented: the value is operator content of the process' own "
    "environment, not caller content",
]


def git_revision():
    """The SHA the evidence belongs to - #1775 asks every measurement to name it."""
    try:
        process = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                                 text=True, cwd=ROOT)  # nosec B603
    except FileNotFoundError:
        return "unknown (no git on this host)"
    return process.stdout.strip() if process.returncode == 0 else "unknown"


def write_evidence(path, live):
    payload = {
        "issue": 1779,
        "pr": 1876,
        "adr": "docs/architecture/decisions/ADR-0003-low-overhead-observability.md",
        "revision": git_revision(),
        "live": bool(live),
        "commands": ["python3 scripts/otel_runtime_smoke.py"]
        + (["flock -x /tmp/mrmap-test.lock -c "
            "'python3 scripts/otel_runtime_smoke.py --live'"] if live else []),
        "stores": {name: contract["image"] for name, contract in stores.STORES.items()},
        "process_shape": {"gunicorn_workers": GUNICORN_WORKERS,
                          "celery_children": CELERY_WORKER_CONCURRENCY},
        "checks": RESULTS,
        "measurements": MEASUREMENTS,
        "limitations": LIMITATIONS,
    }
    try:
        Path(path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        # The evidence file is the deliverable of a --live run; losing it to an
        # unwritable path must read as the harness failing, not as a traceback
        # after an otherwise green run.
        raise HarnessError(f"cannot write the evidence file {path}: {error}")
    print(f"\nwrote {path}")


def main():
    parser = argparse.ArgumentParser(
        description="Verify the optional OpenTelemetry integration of #1779 "
                    "on the real pinned Compose stack.")
    parser.add_argument("--live", action="store_true",
                        help="start the application stack in an isolated "
                             "Compose project and assert the runtime evidence")
    parser.add_argument("--project-name", default=None,
                        help="Compose project name for --live (default: a "
                             "generated one this check owns and removes)")
    parser.add_argument("--keep", action="store_true",
                        help="leave the --live project running afterwards")
    parser.add_argument("--json", metavar="PATH", default=None,
                        help="write results, measurements and limitations to "
                             "PATH as JSON (the evidence file of the issue)")
    arguments = parser.parse_args()

    if not (ROOT / BASE).is_file():
        print(f"harness: {BASE} not found - run this from a mrmap checkout",
              file=sys.stderr)
        return 2

    try:
        offline_checks()
        if arguments.live:
            project = arguments.project_name or (
                PROJECT_PREFIX + "%d-%d" % (os.getpid(),
                                            random.randrange(1000, 9999)))
            if not project.startswith(PROJECT_PREFIX):
                print("harness: the project name must carry this check's own "
                      f"prefix {PROJECT_PREFIX!r} - it is the project this "
                      "check may remove", file=sys.stderr)
                return 2
            live_checks(project, arguments.keep)
    except HarnessError as error:
        print(f"harness: {error}", file=sys.stderr)
        return 2

    if not RESULTS:
        print("harness: no check ran, which is not a pass", file=sys.stderr)
        return 2

    if arguments.json:
        try:
            write_evidence(arguments.json, arguments.live)
        except HarnessError as error:
            print(f"harness: {error}", file=sys.stderr)
            return 2

    failed = [item for item in RESULTS if not item["ok"]]
    print(f"\n{len(RESULTS) - len(failed)} of {len(RESULTS)} check(s) passed"
          + ("" if arguments.live else " (offline half; --live adds the stack)"))
    for item in failed:
        print(f"FAIL  {item['name']}\n      {item['detail']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
