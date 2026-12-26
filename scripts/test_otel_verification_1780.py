#!/usr/bin/env python3
"""Offline tests for `scripts/otel_integration_verification.py` (issue #1780).

Run from the repository root:  python3 scripts/test_otel_verification_1780.py

Needs no docker, no network and no telemetry SDK: every rule of the harness is
answered against a synthetic input - a tampered copy of the #1777 record, a
renamed arm, a telemetry module with a synchronous import grafted in, a k6
workload which suddenly exports OTLP - so the drift the harness exists to
catch is reproduced here rather than hoped never to happen.

Why a verification harness needs its own tests at all: its whole product is
checks, and a check which cannot fail reads as evidence. Each rule below is
therefore answered in both directions - the tree as it is must pass it, the
regression it names must make it report - and the exit codes of the harness
itself (0 contract, 1 violation, 2 could-not-run) are asserted, because a
CI job which confuses "the harness broke" with "the contract failed" turns an
incident into a green tick.

Exit code 0 = all ran checks passed, 1 = a check failed, 2 = the suite itself
could not run (a module is missing or not loadable, or no check ran at all).
"""

import contextlib
import copy
import importlib.util
import io
import json
import re
import subprocess  # nosec B404 - running the harness as CI runs it is the point
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TARGET = SCRIPTS / "otel_integration_verification.py"

_spec = importlib.util.spec_from_file_location("otel_integration_verification",
                                               TARGET)
if _spec is None or _spec.loader is None:
    print(f"suite cannot run: {TARGET} is not loadable", file=sys.stderr)
    sys.exit(2)
verif = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verif)

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


@contextlib.contextmanager
def patched(obj, **attrs):
    """Set attributes on a module, restore them afterwards - the harness reads
    every authoritative path and reused object through its own globals, so
    pointing one at a synthetic input is what feeds it a regression."""
    saved = {key: getattr(obj, key) for key in attrs}
    for key, value in attrs.items():
        setattr(obj, key, value)
    try:
        yield
    finally:
        for key, value in saved.items():
            setattr(obj, key, value)


def run_quietly(function, **patches):
    """Run one check group of the harness with patched globals, discard its
    own report, and return the names of the checks which failed."""
    before = len(verif.RESULTS)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            with patched(verif, **patches):
                function()
    except verif.HarnessError as error:
        return [f"<could not run: {error}>"]
    return [item["name"] for item in verif.RESULTS[before:] if not item["ok"]]


def expect_fail(group, name_fragment, patches, label):
    """The regression direction: the tampered input must produce a failure
    whose name contains the fragment."""
    failures = run_quietly(group, **patches)
    check(f"{label} is reported",
          any(name_fragment in name for name in failures),
          f"looking for {name_fragment!r} in {failures}")


def expect_clean(group, patches, label):
    """The passing direction: the synthetic input must produce no failure."""
    failures = run_quietly(group, **patches)
    check(f"{label} passes clean", not failures, f"failures were {failures}")


def tampered(mutate):
    """A temp file holding the real #1777 record mutated by ``mutate``."""
    baseline = json.loads(verif.BASELINE.read_text(encoding="utf-8"))
    mutate(baseline)
    path = Path(tempfile.mkdtemp()) / "tampered.json"
    path.write_text(json.dumps(baseline), encoding="utf-8")
    return path


def edit_field(section, field, value):
    """A ``mutate`` which sets one field of one section of the record."""
    def mutate(baseline):
        baseline[section][field] = value
    return mutate


# ------------------------------------------------------------- the whole tree

def whole_tree_checks():
    print("\nthe harness as it runs today: green on every one of its checks")
    failures = run_quietly(verif.offline_checks)
    check("the harness agrees with the current tree on all of its checks",
          not failures, f"failed: {failures[:4]}")
    ran = [item["name"] for item in verif.RESULTS]
    check("the offline half runs a real battery and not a stub",
          len(ran) >= 100, f"{len(ran)} checks ran")
    check("check names are unique - two checks saying one thing would let one "
          "fix silence both",
          len(ran) == len(set(ran)),
          sorted({name for name in ran if ran.count(name) > 1})[:3])


# ------------------------------------------------------------------- protocol

def protocol_checks_tests():
    print("\nprotocol inheritance: a drift in #1777 or in the budgets is a "
          "failure here, not a quieter comparison")
    expect_fail(verif.protocol_checks, "declares measurements absent",
                {"BASELINE": tampered(
                    lambda b: b.update(measurements_present=True))},
                "a baseline which suddenly claims measurements")
    expect_fail(verif.protocol_checks, "names this issue as the enabled/outage owner",
                {"BASELINE": tampered(lambda b: b.update(follow_ups=["#1999 x"]))},
                "a record whose follow-ups no longer anchor #1780")
    for section, field, value, fragment, label in (
            ("protocol", "seed", 1,
             "seed still equals its authoritative default", "a changed seed"),
            ("protocol", "repetitions", 3,
             "repetitions still equal both of their sources",
             "changed repetitions"),
            ("protocol", "min_samples", 5,
             "minimum sample count still equals", "a changed min_samples"),
            ("protocol", "p95_ratio", "1.00 (relaxed)",
             "p95 ratio still equals", "a relaxed p95 ratio"),
            ("protocol", "review", "enforced automatically on every run",
             "a review rather than a gate", "a protocol which became a gate"),
            ("resource_measurement", "command_shape", "python3 scripts/whatever.py",
             "the resource arm still wraps",
             "a resource arm without the committed sampler"),
    ):
        expect_fail(verif.protocol_checks, fragment,
                    {"BASELINE": tampered(edit_field(section, field, value))},
                    label)

    expect_fail(verif.protocol_checks, "refuses an unadmitted host",
                {"BASELINE": tampered(
                    lambda b: b.update(host_requirements={"note": "any host"}))},
                "host requirements without admission")

    def threshold_off(baseline):
        for arm in baseline["arms"]:
            if arm["arm"] == "diagnostics-off":
                arm["content"] = "MRMAP_SLOW_REQUEST_THRESHOLD_MS=100000"
                arm["not_used"] = ""
    expect_fail(verif.protocol_checks, "never by a raised threshold",
                {"BASELINE": tampered(threshold_off)},
                "a diagnostics-off arm which became a raised threshold")

    expect_fail(verif.protocol_checks, "still covers HTTP and Celery work",
                {"BASELINE": tampered(
                    lambda b: b.update(representative_cells=[
                        cell for cell in b["representative_cells"]
                        if cell["kind"] != "celery"]))},
                "a cell list which lost the Celery cells")

    def lost_tools(baseline):
        for cell in baseline["representative_cells"]:
            command = cell.get("command", "")
            for tool in verif.REQUIRED_TOOLS:
                command = command.replace(tool, "scripts/gone.py")
            cell["command"] = command
    expect_fail(verif.protocol_checks, "still names a committed tool",
                {"BASELINE": tampered(lost_tools)},
                "cells whose committed tools no longer exist")


# ----------------------------------------------------------------------- arms

def arm_checks_tests():
    print("\narms: renaming, re-arming or smuggling a knob is a failure")
    real = verif.ARMS

    def arms_with(mutate):
        arms = copy.deepcopy(list(real))
        mutate(arms)
        return tuple(arms)

    expect_fail(verif.arm_checks, "the off, enabled and unavailable runs",
                {"ARMS": arms_with(lambda arms: arms[1].update(arm="enabled"))},
                "a renamed telemetry arm")
    expect_fail(verif.arm_checks, "are not redefined here",
                {"ARMS": arms_with(lambda arms: arms.append(
                    {"arm": "diagnostics-off", "telemetry": "off",
                     "definition": "restated", "phases": ["off"],
                     "telemetry_environment": None, "provenance": "restated"}))},
                "a #1777 arm restated as one of #1780's")
    expect_fail(verif.arm_checks, "exists in the runtime check",
                {"ARMS": arms_with(
                    lambda arms: arms[2].update(phases=["outage_but_newer"]))},
                "an arm naming a phase the runtime check does not have")
    expect_fail(verif.arm_checks, "telemetry-off",
                {"ARMS": arms_with(lambda arms: arms[0].update(
                    telemetry_environment={"MRMAP_OTEL_ENABLED": "true"}))},
                "an off arm which carries the switch")

    real_env = verif.smoke.telemetry_env

    def env_mutating(mutate):
        def environment(**kwargs):
            values = dict(real_env(**kwargs))
            mutate(values)
            return values
        return environment

    with patched(verif.smoke, telemetry_env=env_mutating(
            lambda values: values.update(MRMAP_OTEL_DEBUG="1"))):
        expect_fail(verif.arm_checks, "no arm adds a diagnostic mode",
                    {}, "a diagnostic knob smuggled into the enabled environment")
    with patched(verif.smoke, telemetry_env=env_mutating(
            lambda values: values.update(GUNICORN_WORKERS="8"))):
        expect_fail(verif.arm_checks, "multi-worker topology",
                    {}, "an enabled environment with a different topology")
    with patched(verif.smoke, telemetry_env=env_mutating(
            lambda values: values.update(
                OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE="DELTA"))):
        expect_fail(verif.arm_checks, "cumulative temporality",
                    {}, "a delta temporality where stream separation is verified")


# ------------------------------------------------------------------------- k6

K6_CLEAN = {
    "scripts/test_k6_workload.py": 'PINNED_K6_VERSION = "9.9.9"\n',
    "tests/performance/README.md":
        "Runs grafana/k6:9.9.9 (pinned as v9.9.9). Latency is reported and "
        "never judged: no gate.\n",
    "tests/performance/k6/w.js":
        "import http from 'k6/http';\nexport default function () {\n"
        "  http.get('http://localhost/api/');\n}\n",
}


def k6_tree(append=None, replace=None):
    root = Path(tempfile.mkdtemp())
    for relative, text in K6_CLEAN.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if replace and relative in replace:
            text = replace[relative]
        path.write_text(text + (append or {}).get(relative, ""),
                        encoding="utf-8")
    return root


def k6_patches(root):
    return {"ROOT": root,
            "K6_PIN_SOURCE": root / "scripts/test_k6_workload.py",
            "K6_WORKLOADS": ("tests/performance/k6/w.js",)}


def k6_checks_tests():
    print("\nk6: the workload stays a plain load tool - one version, no "
          "export, no gate")
    expect_clean(verif.k6_checks, k6_patches(k6_tree()),
                 "a clean synthetic k6 tree")
    expect_fail(verif.k6_checks, "neither exports OTLP nor sends a trace header",
                k6_patches(k6_tree(append={
                    "tests/performance/k6/w.js":
                        "\n// sends otlp and traceparent\n"})),
                "a workload which grew OTLP export")
    expect_fail(verif.k6_checks, "neither exports OTLP nor sends a trace header",
                k6_patches(k6_tree(append={
                    "tests/performance/k6/w.js":
                        "\nimport propagator from 'b3';\n"})),
                "a workload which grew a trace propagator")
    expect_fail(verif.k6_checks, "fail-closed",
                k6_patches(k6_tree(append={
                    "tests/performance/k6/w.js":
                        "\nthresholds: { http_req_duration: [] }\n"})),
                "a latency threshold in the workload")
    expect_fail(verif.k6_checks, "fail-closed",
                k6_patches(k6_tree(replace={
                    "tests/performance/README.md":
                        "Runs grafana/k6:9.9.9 (pinned as v9.9.9). "
                        "Latency gates here.\n"})),
                "a README which dropped the no-gate policy")
    expect_fail(verif.k6_checks, "names it",
                k6_patches(k6_tree(replace={
                    "tests/performance/README.md":
                        "Latency is reported and never judged: no gate.\n"})),
                "a README which lost the pinned version")
    root = k6_tree()
    (root / "tests/performance/k6/w.js").unlink()
    expect_fail(verif.k6_checks, "exists", k6_patches(root),
                "a workload file which vanished")


# ------------------------------------------------------------------- hot path

TELEMETRY_CLEAN = '''
"""A stand-in for the shipped module: everything the scans want to see."""
import logging

logger = logging.getLogger(__name__)
ENABLE_ENV_VAR = "MRMAP_OTEL_ENABLED"
SAFE_ATTRIBUTES = ("http.request.method",)


def _is_safe_attribute(key, value):
    return key in SAFE_ATTRIBUTES


def is_enabled(environ=None):
    return False


def setup_telemetry(process):
    if not is_enabled():
        return None
    from opentelemetry import trace
    return trace


def shutdown_telemetry():
    return None
'''


def telemetry_file(body):
    path = Path(tempfile.mkdtemp()) / "telemetry.py"
    path.write_text(body, encoding="utf-8")
    return path


def hot_path_checks_tests():
    print("\nhot path: every forbidden thing is reported when it appears")
    expect_clean(verif.hot_path_checks,
                 {"TELEMETRY_MODULE": telemetry_file(TELEMETRY_CLEAN)},
                 "a clean synthetic telemetry module")

    grafted = telemetry_file(TELEMETRY_CLEAN.replace(
        "import logging",
        "import logging\nfrom opentelemetry import trace  # at module level\n"))
    expect_fail(verif.hot_path_checks, "imports nothing of the SDK",
                {"TELEMETRY_MODULE": grafted}, "a module-level SDK import")

    for needle, label in (
            ("def _a():\n    import django.db\n", "database import"),
            ("def _b():\n    import django.core.management\n", "management call"),
            ("def _c():\n    import requests\n", "synchronous HTTP client"),
            ("def _d():\n    import urllib.request\n", "urllib client"),
            ("def _e():\n    import http.client\n", "http.client"),
            ("def _f():\n    open('x', 'w')\n", "file write"),
            ("def _g():\n    import subprocess\n", "subprocess"),
            ("def _h():\n    import sqlite3\n", "sqlite3"),
            ("def _i():\n    import time\n    time.sleep(1)\n", "sleep"),
    ):
        expect_fail(verif.hot_path_checks, "contains no",
                    {"TELEMETRY_MODULE": telemetry_file(TELEMETRY_CLEAN + needle)},
                    label)

    expect_fail(verif.hot_path_checks, "single switch is checked before",
                {"TELEMETRY_MODULE": telemetry_file(TELEMETRY_CLEAN.replace(
                    "    if not is_enabled():\n        return None\n", ""))},
                "a setup which no longer returns at the switch")

    real_read = verif.read

    def wsgi_installed_later(*args, **kwargs):
        text = real_read(*args, **kwargs)
        if str(args[0]).endswith("wsgi.py"):
            text = (text.replace('setup_telemetry("http")\n\n', "").rstrip()
                    + '\n\nsetup_telemetry("http")\n')
        return text
    failures = run_quietly(verif.hot_path_checks, read=wsgi_installed_later)
    check("a web install moved below the application build is reported",
          any("process start" in name for name in failures), failures)

    def loose_pins(*args, **kwargs):
        text = real_read(*args, **kwargs)
        if str(args[0]).endswith("observability.txt"):
            text = text.replace("==", ">=")
        return text
    failures = run_quietly(verif.hot_path_checks, read=loose_pins)
    check("a range pin instead of an exact pin is reported",
          any("pinned exactly" in name for name in failures), failures)


# --------------------------------------------------------------- safe default

class FakeTelemetry:
    """The shipped module's face, with one rule regressed at a time."""

    ENABLE_ENV_VAR = "MRMAP_OTEL_ENABLED"
    HTTP_STATUS_CODE_ATTRIBUTE = "http.status_code"
    HTTP_SERVER_DURATION = "http.server.duration"
    LEGACY_HTTP_SERVER_DURATION = "django.http.requests"
    SELECTED_METRICS = (HTTP_SERVER_DURATION, LEGACY_HTTP_SERVER_DURATION)
    HTTP_DURATION_BOUNDARIES = (0.005, 0.4, 10.0)
    SPAN_NAMES_KEPT = ("opentelemetry.instrumentation.django",
                       "opentelemetry.instrumentation.celery")

    def __init__(self):
        self.always_enabled = False
        self.setup_returns = None
        self.endpoints_configured = False
        self.attribute_rulings = {}

    def is_enabled(self, environ=None):
        if self.always_enabled:
            return True
        environ = {} if environ is None else environ
        return (environ.get(self.ENABLE_ENV_VAR) or "").strip().lower() in (
            "1", "true", "yes", "on")

    def setup_telemetry(self, process):
        return self.setup_returns

    def _endpoints_configured(self):
        return self.endpoints_configured

    def _is_safe_attribute(self, key, value):
        if key in self.attribute_rulings:
            return self.attribute_rulings[key]
        if key == "http.request.method":
            return value in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD",
                             "OPTIONS", "TRACE")
        if key == self.HTTP_STATUS_CODE_ATTRIBUTE:
            return isinstance(value, int) and not isinstance(value, bool)
        if key == "celery.action":
            return value in ("run", "retry")
        return False

    def _is_safe_span_name(self, scope, name):
        return scope in self.SPAN_NAMES_KEPT


def safe_default_checks_tests():
    print("\nsafe default: the switch, the projection and the streams are "
          "answered by the real module and regressed with a fake")
    expect_clean(verif.safe_default_checks, {"telemetry": FakeTelemetry()},
                 "a fake module which keeps every reviewed rule")

    always_on = FakeTelemetry()
    always_on.always_enabled = True
    expect_fail(verif.safe_default_checks,
                "off for an environment which says nothing",
                {"telemetry": always_on}, "a switch which defaults to on")

    leaks = FakeTelemetry()
    leaks.attribute_rulings = {"url.full": True}
    expect_fail(verif.safe_default_checks, "url.full", {"telemetry": leaks},
                "a projection which keeps url.full under a canary value")

    sloppy = FakeTelemetry()
    sloppy.HTTP_DURATION_BOUNDARIES = (0.005, 0.5, 10.0)
    expect_fail(verif.safe_default_checks, "boundary the slow-request",
                {"telemetry": sloppy}, "a histogram which lost the 0.4 boundary")

    one_metric = FakeTelemetry()
    one_metric.SELECTED_METRICS = (FakeTelemetry.HTTP_SERVER_DURATION,)
    expect_fail(verif.safe_default_checks, "reviewed pair only",
                {"telemetry": one_metric},
                "a metric stream which is no longer the reviewed pair")

    three_metrics = FakeTelemetry()
    three_metrics.SELECTED_METRICS = FakeTelemetry.SELECTED_METRICS + (
        "mrmap.slow_requests.count",)
    expect_fail(verif.safe_default_checks, "reviewed pair only",
                {"telemetry": three_metrics},
                "a third metric added to the reviewed stream")

    installs_anyway = FakeTelemetry()
    installs_anyway.setup_returns = object()
    expect_fail(verif.safe_default_checks, "never told to export installs nothing",
                {"telemetry": installs_anyway},
                "a disabled setup which returns a provider anyway")

    wrong_span = FakeTelemetry()
    wrong_span.SPAN_NAMES_KEPT = FakeTelemetry.SPAN_NAMES_KEPT + (
        "opentelemetry.instrumentation.djangox",)
    expect_fail(verif.safe_default_checks, "scope the policy cannot name",
                {"telemetry": wrong_span},
                "a projection which keeps an unreviewed span scope")

    real = verif.telemetry
    check("the shipped switch is off for an environment which says nothing",
          real.is_enabled({}) is False, "")
    check("the shipped projection refuses every canary name it must refuse",
          all(real._is_safe_attribute(name, "CANARY-1780") is False for name in
              ("url.full", "url.query", "client.address", "exception.message",
               "user_agent.original", "http.request.header.authorization")), "")


# ------------------------------------------------------------- privacy proofs

def privacy_evidence_checks_tests():
    print("\nprivacy evidence: a reused proof which is not actually there is "
          "a failure, not a citation")
    expect_fail(verif.privacy_evidence_checks, "is present in",
                {"PRIVACY_EVIDENCE": (
                    {"requirement": "a proof which does not exist",
                     "source": "scripts/otel_runtime_smoke.py",
                     "must_name": ["def no_such_reader("]},)},
                "an evidence entry naming a function that is not there")
    expect_fail(verif.privacy_evidence_checks, "evidence file exists",
                {"PRIVACY_EVIDENCE": (
                    {"requirement": "a proof in a vanished file",
                     "source": "scripts/gone.py", "must_name": ["x"]},)},
                "an evidence entry whose file left the tree")

    scanner = telemetry_file(TELEMETRY_CLEAN + "\n"
                             "def scrub(value):\n"
                             "    import re\n"
                             "    return re.sub('secret', '*', value)\n")
    scanner_text = scanner.read_text(encoding="utf-8")
    real_read = verif.read

    def read_as_scanner(path):
        return (scanner_text if Path(path) == verif.TELEMETRY_MODULE
                else real_read(path))
    failures = run_quietly(verif.privacy_evidence_checks, read=read_as_scanner)
    check("a privacy rule which became a rewriting scanner is reported",
          any("projection" in name for name in failures), failures)


# ---------------------------------------------------------------------- scope

def scope_checks_tests():
    print("\nscope: the ADR's cancelled features are reported if they reappear")

    def hits(text):
        return any(re.findall(pattern, text)
                   for pattern, _reason in verif.OUT_OF_SCOPE_FORBIDDEN)

    for text, label in (
            ('name="mrmap.slow_requests.count"', "a custom mrmap metric"),
            ("drop_counter = 3", "a custom drop counter"),
            ("DROPPED_SPANS = 1", "a custom dropped-spans counter"),
            ("MRMAP_DIAGNOSTIC_MODE = 1", "a diagnostic mode"),
            ("class Quiet(NullExporter):", "a null exporter"),
            ("class Leak(SpanExporter):", "a custom exporter subclass"),
            ("class Leak(opentelemetry.sdk.metrics.export.MetricReader):",
             "a custom metric reader subclass"),
    ):
        check(f"{label} is matched by the scope scan", hits(text), text)
    for text, label in (
            ('"docker/nginx/mrmap.conf"', "an nginx file name"),
            ("mrmap_readonly", "a workload file name"),
            ("from opentelemetry.sdk.metrics.export import "
             "PeriodicExportingMetricReader", "the native periodic reader"),
            ("class PrivacyFilteredSpanExporter:", "the reviewed projection"),
    ):
        check(f"{label} is not a scope violation", not hits(text), text)

    check("a benchmark framework in the integration surface would be reported",
          not (ROOT / "scripts/otel_bench.py").exists()
          and "class Benchmark" not in verif.read(verif.TELEMETRY_MODULE), "")


# ---------------------------------------------------------- exit codes, JSON

def cli_checks_tests():
    print("\nexit codes and evidence: the harness reports 0, 1 and 2 apart")
    # the harness judges every check in its own RESULTS, and the groups above
    # left the failures of their tampered runs in it - each main() call below
    # answers the tree as it is, so it starts from an empty battery
    verif.RESULTS.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        check("a green tree exits 0", verif.main([]) == 0, "")

    process = subprocess.run(  # nosec B603 - the CI invocation of the harness
        [sys.executable, str(TARGET)], cwd=ROOT, capture_output=True, text=True)
    check("the harness exits 0 as CI runs it", process.returncode == 0,
          (process.stdout + process.stderr)[-400:])

    with patched(verif, BASELINE=Path(tempfile.mkdtemp()) / "not-here.json"):
        with contextlib.redirect_stdout(io.StringIO()):
            code = verif.main([])
    check("a missing authoritative source exits 2, not 1", code == 2, f"exit {code}")

    broken = tuple(
        {**arm, "arm": "renamed"} if arm["arm"] == "telemetry-enabled" else arm
        for arm in verif.ARMS)
    with patched(verif, ARMS=broken):
        with contextlib.redirect_stdout(io.StringIO()):
            code = verif.main([])
    check("a contract violation exits 1, not 2", code == 1, f"exit {code}")

    with patched(verif, check=lambda *a, **k: False,
                 offline_checks=lambda: None):
        with patched(verif.smoke, offline_checks=lambda: None):
            verif.RESULTS.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                code = verif.main([])
    check("no check ran at all exits 2", code == 2, f"exit {code}")

    path = Path(tempfile.mkdtemp()) / "evidence.json"
    with contextlib.redirect_stdout(io.StringIO()):
        code = verif.main(["--json", str(path)])
    check("--json still exits 0 on a green tree", code == 0, f"exit {code}")
    evidence = json.loads(path.read_text(encoding="utf-8"))
    check("the evidence names the issue, its parent and its blockers",
          evidence["issue"] == 1780 and evidence["parent_issue"] == 1775
          and evidence["blocked_by"] == [1777, 1778, 1779], "")
    check("the evidence records the revision it was written on",
          bool(evidence.get("revision")), evidence.get("revision"))
    check("the evidence says plainly that no measurement is present",
          evidence["measurements_present"] is False
          and not [item for item in evidence["measurements"]
                   if str(item["name"]).startswith("measurement:")],
          evidence["measurements"])
    check("the evidence keeps the four telemetry arms and the two reused ones",
          [arm["arm"] for arm in evidence["arms"]][:4]
          == [arm["arm"] for arm in verif.ARMS]
          and {"diagnostics-off", "legacy-shipped"}
          <= {arm["arm"] for arm in evidence["arms"]},
          [arm["arm"] for arm in evidence["arms"]])
    check("the evidence reports overhead and parity as pending admission",
          "pending_admission" in evidence["verdicts"]["overhead_and_parity"]
          and "maintainer" in evidence["verdicts"]["overhead_and_parity"], "")
    check("the evidence delegates the outage and shutdown to the named phases "
          "and pinned stores of #1778 and #1779",
          set(evidence["delegated_runtime_check"]["phases"])
          == {phase for arm in verif.ARMS for phase in arm["phases"]}
          and bool(evidence["delegated_runtime_check"]["stores"]), "")
    check("the evidence inherits the protocol of the #1777 record rather than "
          "restating one",
          evidence["baseline_protocol"]["protocol"]
          == json.loads(verif.BASELINE.read_text(encoding="utf-8"))["protocol"]
          and evidence["baseline_protocol"]["record"].endswith(
              "observability-1777-baseline.json"), "")
    check("the evidence states its limitations and never hides them",
          bool(evidence["limitations"])
          and any("measurement" in item.lower() for item in evidence["limitations"]),
          "")
    check("the evidence carries every check with its outcome",
          bool(evidence["checks"])
          and all("ok" in item and "name" in item for item in evidence["checks"]), "")
    check("the evidence records the matched dimensions a re-run must repeat",
          {"seed", "revision", "process topology", "worker count"}
          <= set(evidence["matched_run_requirements"]["same"]),
          evidence["matched_run_requirements"]["same"])


def main():
    for group in (whole_tree_checks, protocol_checks_tests, arm_checks_tests,
                  k6_checks_tests, hot_path_checks_tests,
                  safe_default_checks_tests, privacy_evidence_checks_tests,
                  scope_checks_tests, cli_checks_tests):
        group()
    if not RESULTS:
        print("suite: no check ran, which is not a pass", file=sys.stderr)
        return 2
    failed = [item for item in RESULTS if not item[1]]
    print(f"\n{len(RESULTS) - len(failed)} of {len(RESULTS)} check(s) passed")
    for name, _ok, detail in failed:
        print(f"FAIL  {name}\n      {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
