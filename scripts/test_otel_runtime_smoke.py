#!/usr/bin/env python3
"""Offline tests for `scripts/otel_runtime_smoke.py` (issue #1779).

Run from the repository root:  python3 scripts/test_otel_runtime_smoke.py

Needs no docker and no network: every rule is answered against a synthetic
input - a compose fragment, an nginx fragment, an OTLP payload built with the
primitives of #1778 - so the drift the runtime check exists to catch is
reproduced here rather than on somebody's stack.

Why a runtime check needs its own tests at all: the live half of
`otel_runtime_smoke.py` asserts properties of a deployment nobody can run in
CI, so the only thing standing between a broken reader and a green acceptance
run is the reader itself. Each rule below is answered in both directions - the
passing shape and the regression it must report - because a check which cannot
fail is worse than no check: it reads as evidence.

Exit code 0 = all ran checks passed, 1 = a check failed, 2 = the suite itself
could not run (the module is missing, or no check ran at all).
"""

import importlib.util
import json
import os
import shutil
import subprocess  # nosec B404 - running the check as CI runs it is the point
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TARGET = SCRIPTS / "otel_runtime_smoke.py"

_spec = importlib.util.spec_from_file_location("otel_runtime_smoke", TARGET)
if _spec is None or _spec.loader is None:
    print(f"harness cannot run: {TARGET} is not loadable", file=sys.stderr)
    sys.exit(2)
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)

# the OTLP primitives and the store pins are the ones the check itself uses
stores = smoke.stores

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def compose_fragment(names=(), backend_ports=False, extra_services=""):
    """A compose text carrying an ``x-otel-env`` pass-through block.

    ``names`` are the keys of that block, ``backend_ports`` whether the backend
    service declares a ``ports:`` list - both are what the offline half reads
    out of the real file, so the readers answer the same shape.
    """
    block = "\n".join(f'  {name}: "${{{name}:-}}"' for name in names)
    ports = ("    ports:\n      - 127.0.0.1:8001:8000\n" if backend_ports else "")
    return (
        "x-otel-env: &x-otel-env\n"
        f"{block}\n"
        "services:\n"
        "  postgis:\n"
        "    image: postgis/postgis\n"
        "  backend:\n"
        "    image: example/backend\n"
        f"{ports}"
        "    environment:\n"
        "      <<: *x-otel-env\n"
        f"{extra_services}"
    )


def nginx_fragment(headers=("Traceparent", "Tracestate", "Baggage"),
                   value='""'):
    lines = ["location /api/ {"]
    lines += [f'    proxy_set_header {header} {value};' for header in headers]
    lines.append("}")
    return "\n".join(lines) + "\n"


def pass_through_checks():
    names = ("MRMAP_OTEL_ENABLED", "OTEL_TRACES_SAMPLER_ARG",
             "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    found = smoke.otel_passthrough_names(compose_fragment(names=names))
    check("the pass-through reader finds the names of the x-otel-env block",
          found == set(names), sorted(found))
    check("a name the file stopped passing is absent from the reading - the "
          "live run would configure nothing and say nothing",
          "OTEL_BSP_SCHEDULE_DELAY" not in found, sorted(found))
    check("an empty block reads as no name passed through",
          smoke.otel_passthrough_names(compose_fragment()) == set(),
          smoke.otel_passthrough_names(compose_fragment()))
    check("a name which is not in the block is not invented by the reader",
          smoke.otel_passthrough_names(
              "services:\n  backend:\n    environment:\n"
              '      OTEL_TRACES_SAMPLER_ARG: "1"\n') == set())
    real = (ROOT / smoke.BASE).read_text(encoding="utf-8")
    check("the real docker-compose.yml still passes every name the live run "
          "sets",
          smoke.otel_passthrough_names(real) >= {
              "MRMAP_OTEL_ENABLED", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
              "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "OTEL_TRACES_SAMPLER_ARG",
              "OTEL_BSP_SCHEDULE_DELAY", "OTEL_METRIC_EXPORT_INTERVAL"},
          sorted(smoke.otel_passthrough_names(real)))


def ingress_checks():
    nginx = nginx_fragment()
    for header in ("Traceparent", "Tracestate", "Baggage"):
        check(f"the ingress reading accepts a stripped {header}",
              smoke.ingress_strips_header(nginx, header))
    check("the ingress reading reports a header the config stopped stripping",
          not smoke.ingress_strips_header(
              nginx_fragment(headers=("Tracestate", "Baggage")), "Traceparent"))
    check("a header passed through with a value is not read as stripped",
          not smoke.ingress_strips_header(
              nginx_fragment(headers=("Traceparent",), value="$http_traceparent"),
              "Traceparent"))
    check("a commented-out strip is not a strip",
          not smoke.ingress_strips_header(
              '#    proxy_set_header Traceparent "";\n', "Traceparent"))

    check("the committed deployment shape (no backend ports) is accepted",
          not smoke.backend_block_has_ports(
              compose_fragment(names=("MRMAP_OTEL_ENABLED",))))
    check("a backend which grew a published port is reported - the ingress "
          "would no longer be the only way in",
          smoke.backend_block_has_ports(
              compose_fragment(names=("MRMAP_OTEL_ENABLED",), backend_ports=True)))
    check("another service's ports are not read as the backend's",
          not smoke.backend_block_has_ports(compose_fragment(
              names=("MRMAP_OTEL_ENABLED",),
              extra_services="  frontend:\n    ports:\n"
                             "      - 127.0.0.1:8000:80\n")))
    check("the real docker-compose.yml still publishes no port for backend",
          not smoke.backend_block_has_ports(
              (ROOT / smoke.BASE).read_text(encoding="utf-8")))


def override_checks():
    scratch = tempfile.mkdtemp(prefix="otel-runtime-smoke-suite-")
    try:
        try:
            path = smoke.build_override(
                scratch, {"traces": 18428, "metrics": 18429, "sink": 18430},
                "example-project")
            document = smoke.override_document(path)
        except smoke.HarnessError as error:
            # a generated override which cannot be read back is the failure
            # this suite exists to catch - reported, never a traceback
            check("the override the live half boots is parsable after its "
                  "comment header", False, str(error))
            return
        services = document.get("services") or {}
        sink = services.get(smoke.SINK_SERVICE) or {}
        check("the override the live half boots is parsable after its comment "
              "header", bool(sink), sorted(services))
        check("the sink of the override reuses the image the application was "
              "built from - the check pulls nothing new",
              sink.get("image") == "example-project-backend", sink.get("image"))
        check("the sink is on the internal network only",
              sink.get("networks") == [smoke.NETWORK], sink.get("networks"))
        check("the sink listens on the port the endpoints name",
              sink.get("environment", {}).get("SINK_PORT") == str(smoke.SINK_PORT),
              sink.get("environment"))
        check("the sink forwards to the two stores by their service names",
              "victoria-traces" in sink.get("environment", {}).get("TRACE_FORWARD", "")
              and "victoria-metrics" in sink.get("environment", {}).get(
                  "METRICS_FORWARD", ""),
              sink.get("environment"))
        check("the override adds no restart policy anywhere",
              not any(service.get("restart") for service in services.values()),
              {name: service.get("restart") for name, service in services.items()
               if service.get("restart")})
        published = [str(port) for service in services.values()
                     for port in (service.get("ports") or [])]
        check("every port the override publishes is loopback-only",
              bool(published) and all(port.startswith("127.0.0.1:")
                                      for port in published), published)
        check("the override silences the fixed syslog port of the committed "
              "file so it cannot collide with a developer's stack",
              services.get("victoria-logs", {}).get("ports") == [],
              services.get("victoria-logs"))

        broken = Path(scratch) / "broken.yml"
        broken.write_text("this is not json\n", encoding="utf-8")
        try:
            smoke.override_document(broken)
            check("an unparsable override is a harness failure, not a pass",
                  False, "override_document returned for garbage")
        except smoke.HarnessError as error:
            check("an unparsable override is a harness failure, not a pass",
                  True, str(error))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def wire_checks():
    scratch = tempfile.mkdtemp(prefix="otel-runtime-smoke-suite-")
    try:
        forged = "0af0" * 16
        canary = "MRMAP-OTEL-SMOKE-CANARY-1"
        dirty = stores.otlp_traces_payload(bytes.fromhex(forged), b"\xbb" * 8,
                                           name=f"GET /{canary}")
        (Path(scratch) / "00001-traces.pb").write_bytes(dirty)
        (Path(scratch) / "00001-traces.json").write_text(
            json.dumps({"kind": "traces", "path": "/v1/traces",
                        "headers": {}, "ts": 0.0}), encoding="utf-8")

        spans = smoke.spans_of(scratch)
        check("one span of the reviewed payload decodes to one flat span",
              len(spans) == 1, spans)
        span = spans[0] if spans else {}
        check("the reader reads the identity, kind and status of a span",
              span.get("trace_id") == forged
              and span.get("span_id") == "bb" * 8
              and span.get("kind") == 2
              and span.get("status_code") == 1, span)
        check("the reader reads the resource of a span (the per-process "
              "identity assertion depends on it)",
              "service.name" in (span.get("resource") or {}), span.get("resource"))
        check("the reader reads the attributes of a span (the keep-list "
              "assertion depends on it)",
              "http.request.method" in (span.get("attributes") or {}),
              span.get("attributes"))
        check("the canary scan finds a canary in a span name",
              canary in smoke.scan_canaries(scratch, [canary]))
        check("the canary scan finds a trace id by its raw bytes, not only by "
              "its hex spelling",
              forged in smoke.scan_canaries(scratch, [bytes.fromhex(forged)]))
        check("the canary scan is quiet on a payload holding neither",
              smoke.scan_canaries(scratch, ["NOPE", b"\x01\x02\x03"]) == {})

        unreadable = Path(scratch) / "00002-traces.pb"
        unreadable.write_bytes(b"\xff" * 9)
        check("an unreadable capture is skipped, not fatal - the count checks "
              "are what report a missing signal",
              len(smoke.spans_of(scratch)) == 1, smoke.spans_of(scratch))
        unreadable.unlink()

        good = stores.otlp_metrics_payload("writer-a")
        points = smoke.decode_metrics(good)
        check("the histogram reader reads one point of the reviewed payload",
              len(points) == 1, points)
        point = points[0] if points else {}
        check("the reader reads the reviewed bucket boundaries",
              point.get("bounds") == list(stores.HTTP_DURATION_BOUNDARIES),
              point.get("bounds"))
        check("the reader reads count and buckets consistently",
              bool(point) and point.get("count") == sum(point.get("buckets") or []),
              (point.get("count"), point.get("buckets")))
        check("the reader reports no exemplar for the reviewed payload",
              point.get("has_exemplars") is False, point)
        exemplared = smoke.decode_metrics(smoke.with_exemplar(good))
        check("the reader reports an exemplar once one is on the wire - the "
              "AlwaysOff filter has something to fail against",
              len(exemplared) == 1 and exemplared[0]["has_exemplars"] is True,
              exemplared)
        check("adding the exemplar left the rest of the payload alone",
              bool(exemplared) and exemplared[0]["bounds"] == point.get("bounds")
              and exemplared[0]["attributes"] == point.get("attributes"),
              exemplared[0] if exemplared else "unreadable")
        foreign = stores.otlp_metrics_payload(
            "writer-a", boundaries=stores.HTTP_DURATION_BOUNDARIES[:-1])
        foreign_points = smoke.decode_metrics(foreign)
        check("foreign bucket boundaries are reported, not normalised away",
              bool(foreign_points) and foreign_points[0]["bounds"]
              != list(stores.HTTP_DURATION_BOUNDARIES),
              foreign_points[0]["bounds"] if foreign_points else "unreadable")
        check("a body which is no metrics payload at all yields no points "
              "rather than an exception",
              smoke.decode_metrics(b"\x00\x01\x02") == [])
        check("two processes are told apart by service.instance.id",
              smoke.decode_metrics(stores.otlp_metrics_payload("b"))[0][
                  "resource"].get("service.instance.id") == "b")

        no_histogram = stores._bytes(1, stores._bytes(
            2, stores._bytes(2, stores._string(1, "http.server.request.duration"))))
        try:
            smoke.with_exemplar(no_histogram)
            check("the exemplar injector refuses a payload it cannot rebuild",
                  False, "it returned for a payload without a histogram")
        except smoke.HarnessError as error:
            check("the exemplar injector refuses a payload it cannot rebuild",
                  True, str(error))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def helper_checks():
    check("an absolute Location becomes the path http.client can send",
          smoke.path_of("http://localhost/api/notify/background-processes/7")
          == "/api/notify/background-processes/7")
    check("a Location with a query keeps it",
          smoke.path_of("http://localhost/api/x?format=json") == "/api/x?format=json")
    check("a relative Location stays as it is",
          smoke.path_of("/api/registry/wms") == "/api/registry/wms")
    check("no Location is no path, and never a crash",
          smoke.path_of(None) is None and smoke.path_of("") is None)
    check("a header is found whatever case the server sent it in",
          smoke.header_value({"content-location": "/a"}, "Content-Location") == "/a"
          and smoke.header_value({"Location": "/b"}, "location") == "/b")
    check("an absent header is None, not a KeyError",
          smoke.header_value({"X": "1"}, "Y") is None
          and smoke.header_value(None, "Y") is None)
    check("struct_unpack reads packed doubles and packed uint64",
          smoke.struct_unpack([b"\x00\x00\x00\x00\x00\x00\xe0?"]) == [0.5]
          and smoke.struct_unpack([b"\x02\x00\x00\x00\x00\x00\x00\x00"], "Q") == [2])

    enabled = smoke.telemetry_env(rate="1.0")
    check("the enabled shape names the switch, the sampler rate and both "
          "endpoints",
          enabled.get("MRMAP_OTEL_ENABLED") == "true"
          and enabled.get("OTEL_TRACES_SAMPLER_ARG") == "1.0"
          and enabled.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").endswith(
              smoke.SINK_TRACES_PATH)
          and enabled.get("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "").endswith(
              smoke.SINK_METRICS_PATH),
          enabled)
    check("an unset value stays None so the pass-through forwards absence, not "
          "an empty string",
          enabled.get("OTEL_SERVICE_NAME") is None
          and enabled.get("OTEL_BSP_SCHEDULE_DELAY") is None, enabled)
    check("a signal with no endpoint is asked for as absence, which is what "
          "the malformed phase asserts on",
          smoke.telemetry_env(rate="1.0", metrics_endpoint=False)[
              "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"] is None)
    check("the process shape of the live run satisfies the review's minimum",
          int(smoke.GUNICORN_WORKERS) >= 2
          and int(smoke.CELERY_WORKER_CONCURRENCY) >= 2,
          (smoke.GUNICORN_WORKERS, smoke.CELERY_WORKER_CONCURRENCY))
    check("the project name of a live run carries the prefix which marks it "
          "as this check's own to remove",
          smoke.PROJECT_PREFIX.startswith("mrmap-")
          and smoke.PROJECT_PREFIX.endswith("-"), smoke.PROJECT_PREFIX)
    check("the tasks the correlation runs ride on are named as the Celery "
          "instrumentor will name them",
          smoke.BUILD_TASK.startswith("registry.tasks.")
          and smoke.BEAT_TASK.startswith("system.tasks."),
          (smoke.BUILD_TASK, smoke.BEAT_TASK))


def stack_env_checks():
    """``Stack.env`` decides what one ``up`` of the application services runs
    with; a None must mean *absent in the container*, which is the whole
    meaning of the off phase inside a compose pass-through."""
    stack = smoke.Stack("mrmap-otel-smoke-suite", keep=True)
    # the off phase means *absent in the container*, and the host may well
    # carry these names itself (a developer's shell, a CI job's proxy); the
    # only way to prove the removal is to have something to remove
    inherited = {"MRMAP_OTEL_ENABLED": "true", "OTEL_TRACES_SAMPLER_ARG": "0.5",
                 "COMPOSE_FILE": "docker-compose.dev.yml",
                 "COMPOSE_PROFILES": "testing",
                 "http_proxy": "http://127.0.0.1:9",
                 "HTTPS_PROXY": "http://127.0.0.1:9"}
    previous = {name: os.environ.get(name) for name in inherited}
    os.environ.update(inherited)
    try:
        environment = stack.env(MRMAP_OTEL_ENABLED=None,
                                OTEL_TRACES_SAMPLER_ARG=None,
                                MRMAP_OTEL_SMOKE_PROBE="kept")
        check("a None value removes a variable the host environment carries",
              "MRMAP_OTEL_ENABLED" not in environment
              and "OTEL_TRACES_SAMPLER_ARG" not in environment,
              {name: environment.get(name) for name in inherited})
        check("the caller's COMPOSE_FILE can never leak into this project",
              "COMPOSE_FILE" not in environment
              and "COMPOSE_PROFILES" not in environment,
              {name: environment.get(name)
               for name in ("COMPOSE_FILE", "COMPOSE_PROFILES")})
        check("a host proxy can never capture the export of the check",
              all(not environment.get(name) for name in
                  ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")),
              {name: environment.get(name) for name in inherited
               if "proxy" in name.lower()})
        check("a set value reaches the environment of the up",
              environment.get("MRMAP_OTEL_SMOKE_PROBE") == "kept")
        environment = stack.env(OTEL_TRACES_SAMPLER_ARG="1.0")
        check("a value the phase sets overrides what the host carries",
              environment.get("OTEL_TRACES_SAMPLER_ARG") == "1.0",
              environment.get("OTEL_TRACES_SAMPLER_ARG"))
        check("the ingress of the check's own project is the port the web "
              "tier is published on",
              environment.get("EXTERNAL_PORT") == str(stack.ports["ingress"]),
              environment.get("EXTERNAL_PORT"))
        check("the check's compose files are the committed deployment plus its "
              "own override, in that order",
              [Path(file).name for file in stack.files]
              == [smoke.BASE, "otel-runtime-smoke.override.yml"],
              [str(file) for file in stack.files])
        check("the sink script the live run boots compiles",
              compile(smoke.SINK_SCRIPT, "otel_sink.py", "exec") is not None)
        check("the sink serves the OGC stand-in and the two OTLP paths",
              all(marker in smoke.SINK_SCRIPT for marker in
                  ("/v1/traces", "/v1/metrics", "/ogc/", "/health")),
              [marker for marker in ("/v1/traces", "/v1/metrics", "/ogc/",
                                     "/health") if marker not in smoke.SINK_SCRIPT])
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        stack.scratch.cleanup()


def evidence_checks():
    """The evidence file is what the issue hands to a reviewer; a run whose
    evidence names nothing is no evidence."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "evidence.json"
        smoke.RESULTS.append({"name": "a probe check", "ok": True, "detail": ""})
        smoke.MEASUREMENTS.append({"name": "a probe measure", "value": 1,
                                   "unit": "spans", "note": ""})
        try:
            smoke.write_evidence(path, live=False)
            payload = json.loads(path.read_text(encoding="utf-8"))
        finally:
            smoke.RESULTS.pop()
            smoke.MEASUREMENTS.pop()
        check("the evidence names the issue, the PR and the ADR it belongs to",
              payload.get("issue") == 1779 and payload.get("pr") == 1876
              and "ADR-0003" in payload.get("adr", ""),
              {key: payload.get(key) for key in ("issue", "pr", "adr")})
        check("the evidence names the revision it was produced on (#1775)",
              bool(payload.get("revision")), payload.get("revision"))
        check("the evidence carries the checks, the measurements and the "
              "limitations",
              bool(payload.get("checks")) and bool(payload.get("measurements"))
              and len(payload.get("limitations") or []) >= 3,
              (len(payload.get("checks") or []),
               len(payload.get("measurements") or []),
               len(payload.get("limitations") or [])))
        check("the evidence says which stores the run started, by pin",
              set(payload.get("stores") or {}) == set(stores.STORES),
              payload.get("stores"))
        check("the offline evidence does not claim a stack was started",
              payload.get("live") is False
              and not any("--live" in command
                          for command in payload.get("commands") or []),
              payload.get("commands"))
        check("the evidence names the process shape it measured",
              payload.get("process_shape") == {
                  "gunicorn_workers": smoke.GUNICORN_WORKERS,
                  "celery_children": smoke.CELERY_WORKER_CONCURRENCY},
              payload.get("process_shape"))
        # The evidence of a --live run is the deliverable; a path which cannot
        # be written must read as the harness failing. A raw OSError here would
        # escape as a traceback after an otherwise green run, which is the
        # reading this repository's suites must never produce.
        try:
            smoke.write_evidence(Path(scratch) / "gone" / "evidence.json", True)
        except smoke.HarnessError as error:
            check("an unwritable evidence path is a harness failure, not a "
                  "traceback", "evidence file" in str(error), str(error)[:120])
        except OSError as error:
            check("an unwritable evidence path is a harness failure, not a "
                  "traceback", False, f"{type(error).__name__}: {error}")
        else:
            check("an unwritable evidence path is a harness failure, not a "
                  "traceback", False, "write_evidence accepted an unwritable path")


def offline_half_checks():
    """The offline half of the check, run the way CI runs it."""
    process = subprocess.run(  # nosec B603 - a fixed argv, this repository only
        [sys.executable, str(TARGET)], capture_output=True, text=True, cwd=ROOT)
    ran = [line for line in process.stdout.splitlines()
           if line.strip().startswith("ok ")]
    check("the offline half of the runtime check passes on this checkout",
          process.returncode == 0, (process.stdout + process.stderr)[-900:])
    check("and it ran checks rather than reporting an empty pass",
          len(ran) >= 15, f"{len(ran)} checks")
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "evidence.json"
        write = subprocess.run(  # nosec B603 - a fixed argv, this repository only
            [sys.executable, str(TARGET), "--json", str(path)],
            capture_output=True, text=True, cwd=ROOT)
        check("--json writes the evidence file of the issue",
              write.returncode == 0 and path.is_file(),
              (write.stdout + write.stderr)[-400:])


def main():
    print(f"otel_runtime_smoke tests, on {ROOT}")
    groups = (pass_through_checks, ingress_checks, override_checks, wire_checks,
              helper_checks, stack_env_checks, evidence_checks,
              offline_half_checks)
    crashed = []
    for group in groups:
        try:
            group()
        except Exception as error:  # noqa: BLE001 - a crash is reported, not dumped
            # A suite which dies mid-group would read as a traceback and hide
            # the checks which did run; the exit code says the suite itself
            # could not run, which is what happened.
            check(f"the {group.__name__} group completed", False,
                  f"{type(error).__name__}: {error}")
            crashed.append(group.__name__)
            break

    if not RESULTS:
        print("harness cannot run: no check ran, which is not a pass",
              file=sys.stderr)
        return 2
    width = max(len(name) for name, _, _ in RESULTS)
    failed = [(name, detail) for name, ok, detail in RESULTS if not ok]
    for name, ok, detail in RESULTS:
        line = f"{'PASS' if ok else 'FAIL'}  {name:<{width}}"
        if not ok and detail:
            line += f"   <- {detail}"
        print(line)
    if failed:
        print(f"FAILED ({len(failed)} of {len(RESULTS)} checks)"
              + (f"; the suite itself could not run: {', '.join(crashed)}"
                 if crashed else ""), file=sys.stderr)
        return 2 if crashed else 1
    print(f"OK ({len(RESULTS)} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
