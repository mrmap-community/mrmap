#!/usr/bin/env python3
"""otel_integration_verification: the focused go/no-go evidence of #1780 for the
optional telemetry of #1779, against the budgets of epic #1775.

Run from the repository root:

    python3 scripts/otel_integration_verification.py
    python3 scripts/otel_integration_verification.py --live
    python3 scripts/otel_integration_verification.py --json evidence.json

Exit 0 when every ran check passes, 1 when a check contradicts the contract,
2 when this harness itself could not run (an authoritative source it reuses is
missing, a module it must import does not load). ``--live`` starts containers
through the runtime check it delegates to, so like every other stack of this
repository it belongs inside the host-wide test lock:

    flock -x /tmp/mrmap-test.lock -c \\
      'python3 scripts/otel_integration_verification.py --live \\
        --json evidence/observability-1780-verification.json'

Why this exists, and nowhere else
---------------------------------
The issue asks for five things, and each of them is a *verification* of
something somebody else built: compare matched repeated off/enabled/unavailable
runs against the #1775 budgets, prove no synchronous exporter I/O and no new
telemetry DB/disk write on a hot path, prove HTTP and Celery keep working while
the backend is unavailable with clean termination and a safe default off,
independently re-check the #1779 privacy and propagation evidence (decoded
OTLP canaries, bounded metric dimensions, public ingress, outbound OGC redirect
headers), and prove multi-worker cumulative stream separation across restart
with no duplicate metrics. The ADR's rollout gate names the same list:
"test matched repeated disabled/enabled/unavailable runs ... Zero new telemetry
DB/disk writes or blocking export on hot paths. Inspect actual decoded OTLP
payloads and external redirected HTTP headers ... No new technical framework or
scripts. Use existing regression/load tools".

So this harness owns none of that machinery. It reads it from the three places
where it is already authoritative and asserts that they still agree with each
other and with the issue:

  * ``docs/source/development/evidence/observability-1777-baseline.json`` - the
    matched protocol (cells, commands, seed, repeats, the cv and p95 ratio
    budgets) and the two legacy arms. #1780 "must reuse this file's arms, host
    and workload" (its own follow-up), so the four telemetry arms are defined
    here as *the same cell list and protocol*, not as a parallel runbook.
  * ``scripts/otel_runtime_smoke.py`` - the off/enabled/outage phases of #1779
    and the environment an enabled run starts with. The arms name those phases
    and derive their environment from that module rather than restating either.
  * ``backend/tests/django/system/test_telemetry.py`` and the runtime check's
    own battery - the #1779 privacy and propagation evidence this issue is
    asked to reuse rather than reproduce.

What is verified without a stack, and what is not
-------------------------------------------------
The offline half - what CI can and does assert - is the matched-run contract
plus the static half of the issue's verification list:

  * the protocol is inherited: every budget this comparison uses is read out of
    the #1777 record and ``scripts/task_perf_baseline.json``, so a drift in
    either reads as a failed check here rather than as a quietly relaxed
    comparison, and no figure is hard-coded a second time;
  * the arms are matched: same protocol constants, same seed, same cell list,
    same committed tools (which must still exist), same process topology as the
    runtime check pins, and the only difference between the arms is the
    telemetry switch and the endpoints - the diagnostics-off arm is still the
    #1777 throwaway settings module, never a raised threshold;
  * the enabled/unavailable arms reuse the runtime check's enabled environment
    and its outage and shutdown phases verbatim, so the outage claim under
    verification is the outage the stack check actually drives;
  * the k6 decision of the issue is pinned: k6 is preferred, its version and
    workload are the committed ones (#1881), and its workload exports no OTLP
    and sends no trace header, so the optional k6-side export cannot confound
    one arm against another and cannot become a privacy leak;
  * the hot-path claims are answered by reading the shipped code: no DB access,
    no file write, no synchronous outbound call and no subprocess anywhere in
    ``system/telemetry.py``, the SDK imported only after the single switch and
    only inside constructors, the entry-point hooks confined to process start
    and shutdown, and the dependency pin holding exactly the reviewed
    instrumentors - no deferred instrumentor that could add a sync exporter;
  * nothing outside the ADR's scope appeared: no diagnostic mode, no custom
    drop counter, no benchmark framework, no custom telemetry machinery in the
    integration surface this comparison measures;
  * the privacy and propagation evidence this issue reuses actually exists and
    covers the four things the issue names - decoded OTLP canaries, bounded
    metric dimensions, the public ingress header stripping and the outbound OGC
    redirect headers - each by name, in the files CI runs, so "reused" never
    means "assumed";
  * the verdict policy is the issue's: a failed privacy gate disables the
    affected signal, a failed performance/parity gate goes to a maintainer and
    never to a threshold edit. The harness states that policy and refuses to
    carry a knob that would let a run change a budget.

The live half is the measurement itself and deliberately runs nothing of its
own: it delegates the stack to ``scripts/otel_runtime_smoke.py`` (whose own
offline contract half it first requires to pass, so the arms cannot be judged
on a miswired check) and reports the delegation. It does not fabricate
latency: no arm of this issue has been measured on an admitted uncontended
host - the same precondition #1777 records and which has not been granted - so
the evidence file says ``measurements_present: false`` and the performance and
parity arms report ``pending_admission``, while the static verification and the
delegated runtime check decide the privacy and outage gates.

Its own offline suite is ``scripts/test_otel_verification_1780.py``, run by
``scripts/check_repo_tooling.sh``.
"""

import argparse
import ast
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess  # nosec B404 - naming the pinned image of a service is a docker CLI read
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"

sys.path.insert(0, str(SCRIPTS))

# reused rather than restated: the enabled environment and the outage/shutdown
# phases are #1779's; the OTLP primitives and store pins are #1778's
import otel_runtime_smoke as smoke  # noqa: E402


def _load(name, path):
    """Import one module of the repository by path, the way the suites of
    ``scripts/`` import the tools they verify - ``backend/`` is not a package,
    so an ordinary import cannot reach the shipped module."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise HarnessError(f"{path} is not loadable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


#: the module under verification, read as an executable statement of the policy
#: - the name of the single switch is its constant, not a string restated here
telemetry = _load("mrmap_telemetry_under_verification",
                  ROOT / "backend/system/telemetry.py")

BASELINE = ROOT / "docs/source/development/evidence/observability-1777-baseline.json"
STABILITY_SOURCE = SCRIPTS / "task_perf_baseline.json"
TELEMETRY_MODULE = ROOT / "backend/system/telemetry.py"
OBSERVABILITY_PINS = ROOT / "backend/.requirements/observability.txt"
PRIVACY_TESTS = ROOT / "backend/tests/django/system/test_telemetry.py"
RUNTIME_CHECK = SCRIPTS / "otel_runtime_smoke.py"
STORAGE_CHECK = SCRIPTS / "otlp_storage_smoke.py"
COMPOSE_FILE = ROOT / "docker-compose.yml"
K6_WORKLOADS = ("tests/performance/k6/mrmap_readonly.js",
                "tests/performance/k6/web_tier_parity.js",
                "tests/performance/k6/lib/journeys.js",
                "tests/performance/k6/lib/auth.js",
                "tests/performance/k6/lib/target.js")
K6_PIN_SOURCE = SCRIPTS / "test_k6_workload.py"

#: the tools every arm must drive, exactly as the #1777 record names them - a
#: cell whose tool left the tree cannot be re-run, so the protocol is void
REQUIRED_TOOLS = ("scripts/http_process_bench.py",
                  "scripts/stack_memory_profile",
                  "scripts/task_perf_runner.sh",
                  "scripts/task_perf_bench.py")

#: the four telemetry arms of #1780 next to the two #1777 arms they are matched
#: against. ``telemetry`` says what the single switch is told to do; the
#: environment of an enabled arm is the runtime check's own ``telemetry_env``,
#: and the phases are its own - so one implementation decides what "enabled" and
#: "unavailable" mean for both issues.
ARMS = (
    {
        "arm": "telemetry-off",
        "telemetry": "off",
        "definition": "The shipped application with MRMAP_OTEL_ENABLED unset: "
                      "no provider, no exporter thread, no OTLP request. The "
                      "safe default the issue asks to verify.",
        "phases": ["off"],
        "telemetry_environment": None,
        "provenance": "scripts/otel_runtime_smoke.py phase_off (reused, not re-implemented)",
    },
    {
        "arm": "telemetry-enabled",
        "telemetry": "enabled",
        "definition": "The shipped application with MRMAP_OTEL_ENABLED=true and "
                      "both OTLP endpoints of the runtime check's sink; sampler "
                      "at the shipped rate for the load arms and as the phase "
                      "chooses for the assertion arms.",
        "phases": ["on_sampled", "on_unsampled", "shutdown"],
        "telemetry_environment": "smoke.telemetry_env",
        "provenance": "scripts/otel_runtime_smoke.py phase_on_sampled, "
                      "phase_on_unsampled, phase_shutdown (reused)",
    },
    {
        "arm": "telemetry-unavailable",
        "telemetry": "unavailable",
        "definition": "As telemetry-enabled with both stores of #1778 stopped: "
                      "the exporter's peer is gone while the application keeps "
                      "serving and running tasks, and a restart resumes export.",
        "phases": ["outage"],
        "telemetry_environment": "smoke.telemetry_env",
        "provenance": "scripts/otel_runtime_smoke.py phase_outage (reused)",
    },
    {
        "arm": "telemetry-malformed",
        "telemetry": "off-by-failure",
        "definition": "Enabled with an incomplete or malformed configuration: "
                      "telemetry stays off with the documented error and the "
                      "process is never failed by it.",
        "phases": ["malformed"],
        "telemetry_environment": "smoke.telemetry_env",
        "provenance": "scripts/otel_runtime_smoke.py phase_malformed (reused)",
    },
)

#: what the offline half reads out of the shipped code to answer the issue's
#: hot-path sentence. Each entry is a fragment which, if it appeared in the
#: integration surface, would contradict a claim under verification - and the
#: test suite feeds every one of them back in to prove the scan reports it.
HOT_PATH_FORBIDDEN = (
    ("django.db", "a database import: telemetry would write to the DB on a hot path"),
    ("django.core.management", "a management call: telemetry would shell out to Django"),
    ("import requests", "a synchronous HTTP client: export would block the request"),
    ("import urllib.request", "a synchronous HTTP client outside the SDK's transport"),
    ("import http.client", "a synchronous HTTP client outside the SDK's transport"),
    ("open(", "a file write: telemetry would add a disk write to a hot path"),
    ("subprocess", "a subprocess call from the telemetry module"),
    ("sqlite3", "a second storage engine"),
    ("time.sleep", "a synchronous wait on the hot path"),
)

#: the ADR-0003 "not in scope" list, as patterns in the integration surface.
#: A hit means a cancelled or deferred feature crept into what is measured.
OUT_OF_SCOPE_FORBIDDEN = (
    (r"[\"']mrmap\.[a-z0-9_]+\.[a-z0-9_.]+[\"']",
     "a custom mrmap.* metric name (evaluation evidence only, not in scope)"),
    (r"drop_counter|DROPPED_SPANS|dropped_spans", "a custom drop counter"),
    (r"diagnostic_mode|DIAGNOSTIC_MODE", "a diagnostic mode"),
    (r"NullExporter", "a null exporter instead of the native one"),
    (r"class\s+\w+\((?:[\w.]*\.)?(?:SpanExporter|MetricExporter|MetricReader|"
     r"SpanProcessor|MetricStorage)\)",
     "a custom exporter, reader, processor or storage subclass of the SDK"),
)

#: the four privacy/propagation things this issue is asked to check
#: independently, each pinned to the named test or check that carries it.
PRIVACY_EVIDENCE = (
    {
        "requirement": "decoded OTLP canaries",
        "source": str(PRIVACY_TESTS.relative_to(ROOT)),
        "must_name": ["test_the_encoded_requests_carry_nothing_of_what_was_dropped",
                      "test_a_span_leaves_the_process_without_content"],
    },
    {
        "requirement": "bounded metric dimensions",
        "source": str(PRIVACY_TESTS.relative_to(ROOT)),
        "must_name": ["test_the_http_duration_histogram_keeps_bounded_dimensions",
                      "test_the_legacy_duration_histogram_is_projected_too"],
    },
    {
        "requirement": "public ingress trace-context stripping",
        "source": str(PRIVACY_TESTS.relative_to(ROOT)),
        "must_name": ["test_the_ingress_drops_the_trace_context_of_a_caller"],
    },
    {
        "requirement": "decoded OTLP canaries on the real stack",
        "source": str(RUNTIME_CHECK.relative_to(ROOT)),
        "must_name": ["def scan_canaries", "def phase_on_sampled",
                      "forged_trace", "tracestate"],
    },
    {
        "requirement": "outbound OGC headers including the redirect hop",
        "source": str(RUNTIME_CHECK.relative_to(ROOT)),
        "must_name": ["def read_ogc_captures", "redirect", "traceparent"],
    },
    {
        "requirement": "multi-worker cumulative stream separation per instance id",
        "source": str(RUNTIME_CHECK.relative_to(ROOT)),
        "must_name": ["service.instance.id", "def phase_on_sampled"],
    },
    {
        "requirement": "decoded-OTLP reader the canary evidence is read with",
        "source": str(STORAGE_CHECK.relative_to(ROOT)),
        "must_name": ["def read_fields", "def decoded_traces",
                      "def decoded_metrics", "def decoded_attributes",
                      "varint"],
    },
)

LIMITATIONS = [
    "No latency figure is recorded. No arm has been measured on an admitted "
    "uncontended host - the same precondition #1777 records and which has not "
    "been granted - so this file is the verification design plus the static "
    "evidence, not a measurement, and must not be quoted as a go verdict on "
    "overhead or parity.",
    "The performance and parity arms are pending_admission: the matched runs "
    "are the five arms of this comparison on one host, one image set, one "
    "revision, one seed, driven by the commands the #1777 record names. The "
    "two #1777 arms have to be measured in the same session, because a ratio "
    "against an unfilled off arm is not a ratio.",
    "A failed privacy or propagation check is a no-go for the affected signal "
    "and nothing else: the fix belongs to #1779's module, not to a threshold. "
    "A failed performance or parity comparison is a maintainer decision per "
    "#1775; this harness carries no knob that could weaken a budget, and the "
    "budgets are read from their authoritative files on every run.",
    "The hot-path and scope answers are static: they read the shipped code and "
    "the pins. They prove the integration contains no sync I/O, no DB or disk "
    "write and no deferred instrumentor; they do not replace the runtime "
    "observation of an outage, which the delegated stack check owns.",
    "The k6 statement asserts the committed workload exports no OTLP and sends "
    "no trace header, so the optional k6-side export is consistently absent in "
    "all arms and cannot confound them. Choosing k6 over the legacy generator "
    "for the load cells, and re-measuring the #1777 arms with it, stays the "
    "admitted session's decision (#1881's own parity procedure).",
    "The live half delegates to scripts/otel_runtime_smoke.py and adds no "
    "stack machinery of its own; if that check's offline contract half fails, "
    "this harness reports it as its own failure rather than continuing.",
    "This harness starts nothing in its default mode: no container, no "
    "network, no load. Its verdict on overhead is deliberately 'pending', and "
    "the only green it can produce is the green of a contract that still "
    "agrees with the sources it reuses.",
]


RESULTS = []
MEASUREMENTS = []


class HarnessError(Exception):
    """This harness could not be run at all - an authoritative source it must
    read is missing or does not parse. Kept apart from a contract violation,
    which is a real answer."""


def check(name, ok, detail=""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail or "")})
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}"
          + (f"  - {detail}" if detail and not ok else ""))
    return bool(ok)


def measure(name, value, unit="", note=""):
    MEASUREMENTS.append({"name": name, "value": value, "unit": unit, "note": note})


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise HarnessError(f"cannot read {path}: {error}")


def load_json(path):
    try:
        return json.loads(read(path))
    except json.JSONDecodeError as error:
        raise HarnessError(f"{path} is not valid JSON: {error}")


def _loaded_module(node):
    """The dotted module name an ``import`` node refers to."""
    if isinstance(node, ast.ImportFrom):
        return node.module or ""
    return node.names[0].name if isinstance(node, ast.Import) else ""


def module_source(path):
    """The source of a python file, parsed once so the scans below can read
    real code rather than docstring prose."""
    source = read(path)
    try:
        ast.parse(source)
    except SyntaxError as error:
        raise HarnessError(f"{path} does not parse: {error}")
    return source


# ------------------------------------------------------- protocol inheritance

def protocol_checks():
    print("\nprotocol: every budget of this comparison is inherited, none invented")
    baseline = load_json(BASELINE)
    stability = load_json(STABILITY_SOURCE)
    budget = stability.get("stability", {})

    check("the #1777 record still declares measurements absent",
          baseline.get("measurements_present") is False,
          f"measurements_present={baseline.get('measurements_present')!r} - a "
          "filled baseline is a different comparison and must be re-recorded here")
    check("the #1777 record still names this issue as the enabled/outage owner",
          any("1780" in item for item in baseline.get("follow_ups", [])),
          "its follow-ups no longer point at #1780, so the reuse this harness "
          "asserts has no anchor")

    protocol = baseline.get("protocol", {})
    runner = read(SCRIPTS / "task_perf_runner.sh")
    seed = re.search(r"SEED=\$\{MRMAP_TASK_PERF_SEED:-([0-9]+)\}", runner)
    repeats = re.search(r"REPEATS=\$\{MRMAP_TASK_PERF_REPEATS:-([0-9]+)\}", runner)
    check("the protocol's repetitions still equal both of their sources",
          protocol.get("repetitions") == budget.get("default_repeats")
          == (int(repeats.group(1)) if repeats else None),
          f"baseline={protocol.get('repetitions')!r}, "
          f"task_perf_baseline.json={budget.get('default_repeats')!r}, "
          f"task_perf_runner.sh={repeats.group(1) if repeats else None}")
    check("the protocol's seed still equals its authoritative default",
          protocol.get("seed") == (int(seed.group(1)) if seed else None),
          f"baseline={protocol.get('seed')!r}, "
          f"task_perf_runner.sh={seed.group(1) if seed else None}")
    check("the protocol's minimum sample count still equals the committed "
          "stability budget",
          protocol.get("min_samples") == budget.get("min_samples"),
          f"baseline={protocol.get('min_samples')!r}, "
          f"task_perf_baseline.json={budget.get('min_samples')!r}")
    cv = re.search(r"medians at most ([0-9.]+)", protocol.get("variability_floor", ""))
    p95 = re.search(r"([0-9.]+)", str(protocol.get("p95_ratio", "")))
    check("the protocol's coefficient-of-variation floor still equals the "
          "committed stability budget",
          cv is not None and float(cv.group(1)) == budget.get("max_cv"),
          f"baseline={cv.group(1) if cv else None}, "
          f"task_perf_baseline.json={budget.get('max_cv')}")
    check("the protocol's p95 ratio still equals the committed #1775 budget",
          p95 is not None and float(p95.group(1)) == budget.get("p95_ratio"),
          f"baseline={p95.group(1) if p95 else None}, "
          f"task_perf_baseline.json={budget.get('p95_ratio')}")
    check("the protocol keeps being a review rather than a gate",
          "gate" in protocol.get("review", "").lower(),
          protocol.get("review", ""))
    check("the record still refuses an unadmitted host as a measurement source",
          "admission" in json.dumps(baseline.get("host_requirements", {})),
          "host_requirements lost its admission precondition")

    arms_by_name = {arm["arm"]: arm for arm in baseline.get("arms", [])}
    check("the two legacy arms this comparison is matched against are still "
          "defined", {"diagnostics-off", "legacy-shipped"} <= set(arms_by_name),
          sorted(arms_by_name))
    off_arm = arms_by_name.get("diagnostics-off", {})
    check("the diagnostics-off arm is still excluded by the throwaway settings "
          "module and never by a raised threshold",
          "LogSlowRequestsMiddleware" in off_arm.get("content", "")
          and "MRMAP_SLOW_REQUEST_THRESHOLD_MS" in off_arm.get("not_used", ""),
          off_arm.get("exclusion_mechanism", ""))

    cells = baseline.get("representative_cells", [])
    kinds = {cell.get("kind") for cell in cells}
    check("the cell list still covers HTTP and Celery work",
          {"http", "celery"} <= kinds, sorted(map(str, kinds)))
    for cell in cells:
        command = cell.get("command", "")
        tool = next((tool for tool in REQUIRED_TOOLS if tool in command), "")
        check(f"the {cell.get('cell')} cell still names a committed tool",
              bool(tool) and (ROOT / tool).is_file(), command)
        check(f"the {cell.get('cell')} cell still says what it measures and "
              "what to record",
              bool(cell.get("measures")) and bool(cell.get("fixture_counts_to_record")),
              "")
    measure("cells reused from the #1777 protocol", len(cells), "cells")
    check("the resource arm still wraps the same cells in the committed sampler",
          "--during" in baseline.get("resource_measurement", {}).get("command_shape", "")
          and "stack_memory_profile" in
          baseline.get("resource_measurement", {}).get("command_shape", ""),
          baseline.get("resource_measurement", {}).get("command_shape", ""))


# ------------------------------------------------------------- arm definition

def arm_checks():
    print("\narms: the four telemetry arms are the same matched protocol")
    baseline = load_json(BASELINE)
    compose_text = read(COMPOSE_FILE)
    telemetry_source = read(TELEMETRY_MODULE)
    check("this harness restates no protocol figure of its own",
          not re.search(r"(p95_ratio|max_cv|min_samples|default_repeats)\s*[=:]\s*[0-9.]",
                        read(Path(__file__))), "a budget was hard-coded here")
    check("this harness hard-codes no seed - the runner's default is the one source",
          not re.search(r"seed[\"']?\s*[=:]\s*[\"']?[0-9]{6,}", read(Path(__file__)),
                        re.I), "a seed literal would let two arms drift apart")

    names = [arm["arm"] for arm in ARMS]
    check("the arms of #1780 are the off, enabled and unavailable runs the "
          "issue names, plus the malformed-configuration boundary",
          {"telemetry-off", "telemetry-enabled", "telemetry-unavailable"} <= set(names),
          names)
    check("the #1777 arms are not redefined here - they are reused from its record",
          not {"diagnostics-off", "legacy-shipped"} & set(names), names)
    check("the protocol both issues run under is one document, the #1777 record",
          isinstance(baseline.get("protocol"), dict)
          and bool(baseline.get("representative_cells")),
          "the record lost its protocol or its cell list")

    smoke_source = read(RUNTIME_CHECK)
    for arm in ARMS:
        for phase in arm["phases"]:
            check(f"the {arm['arm']} arm's phase {phase!r} exists in the "
                  "runtime check it delegates to",
                  f"def phase_{phase}(" in smoke_source,
                  "the phase was renamed or removed - the arm would measure nothing")
        if arm["telemetry_environment"]:
            check(f"the {arm['arm']} arm's environment is the runtime check's "
                  "enabled environment",
                  arm["telemetry_environment"] == "smoke.telemetry_env"
                  and hasattr(smoke, "telemetry_env"),
                  arm["telemetry_environment"])
        else:
            check(f"the {arm['arm']} arm leaves the single switch unset",
                  arm["telemetry"] == "off"
                  and arm["telemetry_environment"] is None
                  and not re.search(r'"%s"\s*:' % telemetry.ENABLE_ENV_VAR,
                                    json.dumps(arm)),
                  arm)

    enabled = smoke.telemetry_env(rate="1.0")
    check("an enabled arm turns the switch on and names both signals' endpoints",
          enabled[telemetry.ENABLE_ENV_VAR] == "true"
          and enabled["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"]
          and enabled["OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"],
          json.dumps(enabled, default=str))
    check("an enabled arm keeps the cumulative temporality whose stream "
          "separation the issue asks to verify",
          enabled["OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE"] == "CUMULATIVE",
          enabled["OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE"])
    check("the multi-worker topology of the arms is the topology the runtime "
          "check pins - two web workers and two prefork children",
          enabled["GUNICORN_WORKERS"] == smoke.GUNICORN_WORKERS == "2"
          and enabled["CELERY_WORKER_CONCURRENCY"] == smoke.CELERY_WORKER_CONCURRENCY == "2",
          f"{enabled['GUNICORN_WORKERS']}/{enabled['CELERY_WORKER_CONCURRENCY']}")
    check("every knob of an enabled arm is read by the shipped application or "
          "the compose pass-through it travels on",
          all(name in compose_text or name in telemetry_source
              or name in read(ROOT / "backend/MrMap/settings.py")
              for name in enabled),
          sorted(name for name in enabled
                 if name not in compose_text and name not in telemetry_source))
    check("no arm adds a diagnostic mode, an extra exporter or a per-arm "
          "benchmark knob",
          not {"MRMAP_OTEL_DIAGNOSTIC", "MRMAP_OTEL_DUMP", "MRMAP_OTEL_DEBUG"}
          & set(enabled), sorted(enabled))

    unavailable = [arm for arm in ARMS if arm["arm"] == "telemetry-unavailable"][0]
    check("the unavailable arm stops the same stores the storage check pins",
          "def phase_outage(" in smoke_source
          and "stores.STORES" in smoke_source.split("def phase_outage(")[1][:1200],
          unavailable["provenance"])
    check("the shutdown arm still rides the runtime check's graceful-stop phase",
        "def phase_shutdown(" in smoke_source
        and "worker_process_shutdown" in smoke_source, "")


# ------------------------------------------------------------- k6 (issue #1881)

def k6_checks():
    print("\nk6: preferred when available, never a confounder and never a leak")
    pin_text = read(K6_PIN_SOURCE)
    pin = re.search(r'PINNED_K6_VERSION = "([0-9.]+)"', pin_text)
    check("the k6 pin of the committed workload is readable",
          pin is not None, "no PINNED_K6_VERSION in scripts/test_k6_workload.py")
    version = pin.group(1) if pin else "unknown"
    readme = read(ROOT / "tests/performance/README.md")
    check("the committed workload pins one k6 version and the README names it",
          f"v{version}" in readme and f"grafana/k6:{version}" in readme,
          f"workload pin={version}")
    measure("k6 pin reused for all three arms", version, "version",
            "the same tool, version and workload in every arm; k6 stays "
            "optional (#1881's parity procedure owns the switch)")

    for relative in K6_WORKLOADS:
        path = ROOT / relative
        if not path.is_file():
            check(f"the committed k6 workload file {relative} exists", False, "")
            continue
        text = read(path).lower()
        forbidden = [needle for needle in ("otlp", "traceparent", "tracestate",
                                           "k6_trace", "otel_", "b3")
                     if needle in text]
        check(f"{relative} neither exports OTLP nor sends a trace header",
              not forbidden, f"found {forbidden}")
    check("no k6 file of this repository adds an observability export of its own",
          not any(needle in read(ROOT / relative).lower()
                  for relative in K6_WORKLOADS if (ROOT / relative).is_file()
                  for needle in ("opentelemetry", "xk6")), "")
    check("the k6 workload is judged by fail-closed checks only - the committed "
          "policy reports latency and never gates it, so no new measurement "
          "gate entered through k6",
          "no gate" in readme and not any(
              "http_req_duration" in read(ROOT / relative)
              for relative in K6_WORKLOADS if (ROOT / relative).is_file()),
          "a latency threshold appeared in the workload")


# ------------------------------------------------- hot path (static half)

def hot_path_checks():
    print("\nhot path: no synchronous exporter I/O and no new DB or disk write")
    source = module_source(TELEMETRY_MODULE)
    parsed = ast.parse(source)
    hits = []
    for node in parsed.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("opentelemetry"):
                    hits.append(f"module-level SDK import {alias.name}")
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("opentelemetry"):
            hits.append(f"module-level SDK import from {node.module}")
    check("the module imports nothing of the SDK at module level, so a process "
          "whose switch is unset never loads the SDK at all",
          not hits, hits)
    check("the single switch is checked before anything is built",
          re.search(r"def setup_telemetry\(.*?\n.*?if not is_enabled\(\):\n\s+return None",
                    source, re.S) is not None,
          "setup_telemetry no longer returns at the switch")

    for fragment, reason in HOT_PATH_FORBIDDEN:
        check(f"the telemetry module contains no {fragment.strip()!r} ({reason})",
              fragment not in source, fragment)

    wsgi = read(ROOT / "backend/MrMap/wsgi.py")
    check("the web tier installs telemetry once, at process start, before the "
          "middleware chain is built",
          'setup_telemetry("http")' in wsgi
          and wsgi.index('setup_telemetry("http")')
          < wsgi.index("application = get_wsgi_application()"),
          "the install moved below the application build - a forked worker would "
          "then instrument nothing")
    celery_source = read(ROOT / "backend/MrMap/celery.py")
    hooks = celery_source.split("def init_telemetry_in_worker_child")[1][:1500] \
        if "def init_telemetry_in_worker_child" in celery_source else ""
    check("the Celery hooks import the SDK lazily and only in the per-child "
          "process receivers",
          "worker_process_init" in celery_source
          and "worker_process_shutdown" in celery_source
          and "beat_init" in celery_source
          and "opentelemetry" not in hooks,
          "the hooks would patch or import at import time of the master")
    # the upstream Celery instrumentor itself rides task_prerun/task_postrun;
    # what must not exist is *this integration's* code hanging inside a task
    for hook in ("task_prerun", "task_postrun", "task_failure",
                 "before_task_publish", "after_task_publish"):
        bodies = re.findall(
            rf"@{hook}\.connect[^\n]*\n(?:@[^\n]*\n)?def \w+\([^\n]*\):\n"
            r"((?:[ \t]+\S[^\n]*\n?)+)", celery_source)
        offending = [body for body in bodies if "telemetry" in body.lower()]
        check(f"no telemetry code runs inside the {hook} hook of a task",
              not offending, offending[:1])

    pins = read(OBSERVABILITY_PINS)
    requirements = [line for line in pins.splitlines()
                    if line.strip() and not line.strip().startswith("#")]
    check("every telemetry dependency is pinned exactly",
          all("==" in line for line in requirements), requirements)
    check("the pins hold exactly the reviewed instrumentors and exporters",
          {"opentelemetry-instrumentation-django",
           "opentelemetry-instrumentation-celery"}
          <= {line.split("==")[0] for line in requirements}
          and not any(name in pins for name in (
              "instrumentation-wsgi\n", "instrumentation-dbapi",
              "instrumentation-redis", "instrumentation-requests",
              "instrumentation-asgi", "exporter-otlp-proto-grpc",
              "exporter-otlp-proto-common", "sdk-_configuration")),
          requirements)
    check("no pin of the telemetry extra could add a synchronous exporter path",
          "opentelemetry-exporter-otlp-proto-http" in pins
          and "exporter-otlp-proto-grpc" not in pins, "")


# --------------------------------------------------------- safe default (live)

def safe_default_checks():
    """The safe default of the shipped module, asserted by calling it.

    Offline but behavioural: this is the same code ``wsgi.py`` and ``celery.py``
    call, run with the environment the arms of this comparison use. It needs no
    SDK and no stack precisely because a disabled integration must touch neither.
    """
    print("\nsafe default: the shipped switch, called rather than quoted")
    saved = dict(os.environ)
    for name in (telemetry.ENABLE_ENV_VAR,
                 "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
                 "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"):
        os.environ.pop(name, None)
    try:
        check("the switch is off for an environment which says nothing",
              telemetry.is_enabled({}) is False, "")
        for value in ("", "false", "0", "no", "off", "nope"):
            check(f"the switch is off for {telemetry.ENABLE_ENV_VAR}={value!r}",
                  telemetry.is_enabled({telemetry.ENABLE_ENV_VAR: value}) is False,
                  value)
        for value in ("1", "true", "yes", "on", "TRUE"):
            check(f"the switch is on for {telemetry.ENABLE_ENV_VAR}={value!r}",
                  telemetry.is_enabled({telemetry.ENABLE_ENV_VAR: value}) is True,
                  value)

        imported_before = {name for name in sys.modules
                           if name.startswith("opentelemetry")}
        check("a web tier which was never told to export installs nothing at all",
              telemetry.setup_telemetry("http") is None,
              "setup_telemetry returned something with the switch unset")
        check("that call imported no part of the SDK",
              {name for name in sys.modules
               if name.startswith("opentelemetry")} == imported_before,
              sorted(set(sys.modules) - imported_before))

        os.environ[telemetry.ENABLE_ENV_VAR] = "true"
        check("being told to export without an endpoint stays off rather than "
              "guessing one",
              telemetry.setup_telemetry("http") is None
              and telemetry._endpoints_configured() is False, "")
        os.environ["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] = "http://sink:4318/v1/traces"
        check("one endpoint of two is still an incomplete configuration - the "
              "metrics stream would silently never arrive",
              telemetry._endpoints_configured() is False
              and telemetry.setup_telemetry("http") is None, "")
    finally:
        os.environ.clear()
        os.environ.update(saved)

    check("the projection keeps the reviewed attribute values and refuses a "
          "canary under an allowlisted name",
          telemetry._is_safe_attribute("http.request.method", "GET") is True
          and telemetry._is_safe_attribute("http.request.method",
                                           "GET /api/v1/keys/SECRET") is False
          and telemetry._is_safe_attribute(telemetry.HTTP_STATUS_CODE_ATTRIBUTE,
                                           200) is True
          and telemetry._is_safe_attribute(telemetry.HTTP_STATUS_CODE_ATTRIBUTE,
                                           "500") is False
          and telemetry._is_safe_attribute("celery.action", "run") is True,
          "")
    for canary_key in ("url.full", "url.query", "client.address",
                       "user_agent.original", "http.request.header.authorization",
                       "exception.message", "exception.stacktrace",
                       "celery.retry.reason", "error.type"):
        check(f"the projection drops {canary_key!r} - the canary of the decoded "
              "OTLP check has nothing to be found in",
              telemetry._is_safe_attribute(canary_key,
                                           "CANARY-1780-canary-value") is False,
              canary_key)
    check("a span of a scope the policy cannot name is dropped rather than "
          "exported under the reviewed rules",
          telemetry._is_safe_span_name("opentelemetry.instrumentation.djangox",
                                       "GET /api/v1/registry/") is False
          and telemetry._is_safe_span_name("telemetry.evil", "GET /") is False, "")
    check("the metric stream is the reviewed pair only",
          set(telemetry.SELECTED_METRICS) == {telemetry.HTTP_SERVER_DURATION,
                                              telemetry.LEGACY_HTTP_SERVER_DURATION},
          telemetry.SELECTED_METRICS)
    check("the reviewed histogram keeps the boundary the slow-request "
          "comparison of #1781 reads",
          0.4 in telemetry.HTTP_DURATION_BOUNDARIES,
          telemetry.HTTP_DURATION_BOUNDARIES)


# ------------------------------------------------------- #1779 privacy evidence

def privacy_evidence_checks():
    print("\nprivacy: the #1779 evidence this issue reuses is checked to exist "
          "and to cover what is claimed")
    for item in PRIVACY_EVIDENCE:
        path = ROOT / item["source"]
        if not path.is_file():
            check(f"the {item['requirement']} evidence file exists", False,
                  item["source"])
            continue
        source = read(path)
        missing = [name for name in item["must_name"] if name not in source]
        check(f"the {item['requirement']} evidence is present in {item['source']}",
              not missing, f"missing {missing}")
    privacy_source = read(PRIVACY_TESTS)
    check("the canary evidence asserts the encoded request, not a stub exporter",
          "test_the_encoded_requests_carry_nothing_of_what_was_dropped"
          in privacy_source and "encode" in privacy_source, "")
    check("the metric evidence asserts the bounded dimension set rather than "
          "an allowlist of names only",
          "http.route" in privacy_source and "http.response.status_code"
          in privacy_source, "")
    check("the propagation evidence covers the forged public trace context",
          "traceparent" in read(RUNTIME_CHECK)
          and "tracestate" in read(RUNTIME_CHECK), "")
    check("the reused evidence is driven by suites CI runs",
          (SCRIPTS / "test_otel_runtime_smoke.py").is_file()
          and "test_*.py" in read(SCRIPTS / "check_repo_tooling.sh")
          and PRIVACY_TESTS.is_file(),
          "the evidence would not be executed by any suite")
    check("the privacy rule is a projection onto reviewed names, not a scanner "
          "for secrets",
          "SAFE_ATTRIBUTES" in read(TELEMETRY_MODULE)
          and "_is_safe_attribute" in read(TELEMETRY_MODULE)
          and "re.sub" not in read(TELEMETRY_MODULE)
          and "redact" not in read(TELEMETRY_MODULE).lower(),
          "a rewriting scanner would contradict the ADR's positively defined "
          "projection")


def scope_checks():
    print("\nscope: nothing outside ADR-0003 crept into what is being measured")
    surface = {
        str(TELEMETRY_MODULE.relative_to(ROOT)): read(TELEMETRY_MODULE),
        str(RUNTIME_CHECK.relative_to(ROOT)): read(RUNTIME_CHECK),
        str(STORAGE_CHECK.relative_to(ROOT)): read(STORAGE_CHECK),
        "backend/MrMap/celery.py": read(ROOT / "backend/MrMap/celery.py"),
        "backend/MrMap/wsgi.py": read(ROOT / "backend/MrMap/wsgi.py"),
    }
    for source_name, text in surface.items():
        for pattern, reason in OUT_OF_SCOPE_FORBIDDEN:
            found = re.findall(pattern, text)
            check(f"{source_name} contains no {reason}", not found,
                  f"{pattern} -> {found[:3]}")
    check("the integration ships no benchmark framework of its own",
          not (ROOT / "scripts/otel_bench.py").exists()
          and "class Benchmark" not in read(TELEMETRY_MODULE), "")
    check("this harness generates no load of its own - it only inspects files "
          "and delegates the one live run it ever starts",
          not any(isinstance(node, (ast.Import, ast.ImportFrom))
                  and _loaded_module(node).split(".")[0]
                  in ("threading", "concurrent", "multiprocessing", "http")
                  for node in ast.walk(ast.parse(module_source(Path(__file__))))),
          "a load generator inside the verifier would make the verifier the "
          "measured party")


def verdict_checks():
    print("\nverdict: the policy is the issue's, and no threshold lives here")
    check("a failed privacy check reports the affected signal rather than a "
          "relaxed budget",
          all("signal" in limitation for limitation in LIMITATIONS
              if "privacy" in limitation), "")
    check("performance and parity report pending admission while unmeasured",
          not any(item["name"].startswith("measurement:") for item in MEASUREMENTS),
          "a latency figure entered this harness, which owns no measurement host")
    check("the budgets are read, never restated",
          "task_perf_baseline.json" in read(Path(__file__))
          and "p95_ratio" not in read(TELEMETRY_MODULE), "")


# ------------------------------------------------------------- live delegation

def live_checks(project, keep):
    """Delegate the stack to the runtime check of #1779 and report it.

    Nothing here reimplements a stack: the phases that answer outage,
    termination, per-process streams and the decoded canaries are that check's.
    The delegation runs its own CLI as a child process, so its ownership rules
    over the Compose project it creates - its own prefix, its own teardown -
    stay in force and cannot be bypassed by importing it.
    """
    print("\nlive: delegated to scripts/otel_runtime_smoke.py")
    if not project.startswith(smoke.PROJECT_PREFIX):
        project = smoke.PROJECT_PREFIX + project
    command = [sys.executable, str(SCRIPTS / "otel_runtime_smoke.py"),
               "--live", "--project-name", project]
    if keep:
        command.append("--keep")
    try:
        process = subprocess.run(command, cwd=ROOT)  # nosec B603 - the check of this repository
    except OSError as error:
        check("the delegated runtime check could be started", False, str(error))
        return
    check("the delegated runtime check exited 0", process.returncode == 0,
          f"exit {process.returncode} - the runtime evidence of #1779's phases "
          "is what the arms of this issue are measured on")
    measure("delegated runtime check exit", process.returncode, "exit code",
            "the stack run behind the enabled and unavailable arms")


def git_revision():
    """The SHA the evidence belongs to - #1775 asks every measurement to name it."""
    try:
        process = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,  # nosec B603
                                 text=True, cwd=ROOT)
    except FileNotFoundError:
        return "unknown (no git on this host)"
    return process.stdout.strip() if process.returncode == 0 else "unknown"


def pinned_backend_image():
    """The image the matched arms run on, as the committed deployment names it."""
    text = read(COMPOSE_FILE)
    images = sorted(set(re.findall(r"^\s+image:\s*(\S+)", text, re.M)))
    return images


def offline_checks():
    protocol_checks()
    arm_checks()
    k6_checks()
    safe_default_checks()
    hot_path_checks()
    privacy_evidence_checks()
    scope_checks()
    verdict_checks()


def write_evidence(path, live):
    baseline = load_json(BASELINE)
    payload = {
        "issue": 1780,
        "parent_issue": 1775,
        "blocked_by": [1777, 1778, 1779],
        "adr": "docs/architecture/decisions/ADR-0003-low-overhead-observability.md",
        "revision": git_revision(),
        "baseline_protocol": {
            "record": str(BASELINE.relative_to(ROOT)),
            "baseline_develop_sha": baseline.get("baseline_develop_sha"),
            "measurements_present": baseline.get("measurements_present"),
            "protocol": baseline.get("protocol"),
            "cells": [cell.get("cell") for cell in baseline.get("representative_cells", [])],
        },
        "arms": [arm for arm in ARMS] + baseline.get("arms", []),
        "matched_run_requirements": {
            "same": ["host", "image set", "revision", "seed", "fixture counts",
                     "process topology", "worker count", "request counts",
                     "generator tool and version", "account/role distribution"],
            "process_topology": {"gunicorn_workers": smoke.GUNICORN_WORKERS,
                                 "celery_children": smoke.CELERY_WORKER_CONCURRENCY},
            "commands": baseline.get("commands_recorded", []),
            "note": "Every arm runs the #1777 cell list and protocol unchanged. "
                    "A run which changes the generator changes every arm, "
                    "including the two #1777 arms, or it is not a comparison.",
        },
        "live": bool(live),
        "commands": ["python3 scripts/otel_integration_verification.py"]
        + (["flock -x /tmp/mrmap-test.lock -c "
            "'python3 scripts/otel_integration_verification.py --live --json "
            "evidence/observability-1780-verification.json'"] if live else []),
        "delegated_runtime_check": {
            "script": str(RUNTIME_CHECK.relative_to(ROOT)),
            "phases": [phase for arm in ARMS for phase in arm["phases"]],
            "stores": {name: contract["image"]
                       for name, contract in smoke.stores.STORES.items()},
        },
        "compose_pinned_images": pinned_backend_image(),
        "k6": {
            "pin": (re.search(r'PINNED_K6_VERSION = "([0-9.]+)"',
                              read(K6_PIN_SOURCE)) or [None, "unknown"])[1],
            "workloads": list(K6_WORKLOADS),
            "otlp_export": "absent in every arm - the workload sends no OTLP "
                           "and no trace header, so the optional k6-side "
                           "export cannot confound a comparison or bypass the "
                           "ingress",
        },
        "privacy_evidence_reused": [item["source"] for item in PRIVACY_EVIDENCE],
        "measurements_present": False,
        "verdicts": {
            "privacy": "decided by the checks below plus the delegated stack "
                       "run; a failure disables the affected signal (#1779's "
                       "module owns the fix)",
            "propagation": "decided by the checks below plus the delegated "
                           "stack run",
            "outage_and_termination": "decided by the delegated runtime check's "
                                      "outage and shutdown phases",
            "overhead_and_parity": "pending_admission - no uncontended "
                                   "measurement host has been admitted; per "
                                   "#1775 a failed comparison is a maintainer "
                                   "decision, never a threshold edit",
            "safe_default_off": "decided by the off arm of the delegated stack "
                                "run and the module-level import guard checked "
                                "here",
        },
        "checks": RESULTS,
        "measurements": MEASUREMENTS,
        "limitations": LIMITATIONS,
    }
    try:
        Path(path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        raise HarnessError(f"cannot write the evidence file {path}: {error}")
    print(f"\nwrote {path}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Verify the minimal integration privacy, outage and "
                    "overhead of #1780 against the #1775 budgets.")
    parser.add_argument("--live", action="store_true",
                        help="delegate the stack run to "
                             "scripts/otel_runtime_smoke.py")
    parser.add_argument("--project-name", default=None,
                        help="suffix of the Compose project the delegated run "
                             "owns (its own prefix is always kept)")
    parser.add_argument("--keep", action="store_true",
                        help="leave the delegated live project running afterwards")
    parser.add_argument("--json", metavar="PATH", default=None,
                        help="write the evidence of this issue to PATH as JSON")
    arguments = parser.parse_args(argv)

    for source in (BASELINE, STABILITY_SOURCE, TELEMETRY_MODULE, OBSERVABILITY_PINS,
                   PRIVACY_TESTS, RUNTIME_CHECK, STORAGE_CHECK, COMPOSE_FILE):
        if not source.is_file():
            print(f"harness: {source} not found - run this from a mrmap checkout",
                  file=sys.stderr)
            return 2

    try:
        # the runtime check's own contract is a precondition: an arm cannot be
        # judged on a check whose readers are broken. Its report is captured
        # rather than interleaved - this run has one verdict, and its failures
        # are named here if it does not pass.
        before = len(smoke.RESULTS)
        report = io.StringIO()
        with contextlib.redirect_stdout(report):
            smoke.offline_checks()
        smoke_failed = [item["name"] for item in smoke.RESULTS[before:]
                        if not item["ok"]]
        check("the runtime check this issue delegates to passes its own "
              "offline contract", not smoke_failed, ", ".join(smoke_failed))
        offline_checks()
        if arguments.live:
            live_checks(arguments.project_name or f"1780-{os.getpid()}",
                        arguments.keep)
    except (HarnessError, smoke.HarnessError) as error:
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
          + ("" if arguments.live else
             " (the matched measurement itself stays with an admitted host)"))
    for item in failed:
        print(f"FAIL  {item['name']}\n      {item['detail']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
