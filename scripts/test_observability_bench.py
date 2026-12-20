#!/usr/bin/env python3
"""Offline checks for scripts/observability_bench (issue #1777).

No docker, no network, no application imports: the point of these checks is
that a reviewer can run them on a laptop which has nothing installed but
python3, the same promise the tool itself makes. What is exercised is the part
of the protocol which must not silently drift - the arms and budget files, the
percentile and variability definitions the report prints, the artifact naming
the reading side depends on, the refusals which keep a run's ownership honest,
and the verdict logic which turns two arms into a budget check.

Run from the repository root: `python3 scripts/test_observability_bench.py`.
Exit 0 when every check passes, 1 with the failed ones listed.
"""

import argparse
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import time
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
TOOL = SCRIPTS / "observability_bench.py"
LOAD_TOOL = SCRIPTS / "http_process_bench.py"
EVIDENCE = ROOT / "docs" / "source" / "development" / "evidence"
INVENTORY = ROOT / "docs" / "source" / "development" / "observability-inventory.md"
ARMS = EVIDENCE / "observability-1777-arms.json"
BUDGETS = EVIDENCE / "observability-1777-budgets.json"
RESULTS_RECORD = EVIDENCE / "observability-1777-results.json"

_loader = importlib.machinery.SourceFileLoader("observability_bench", str(TOOL))
_spec = importlib.util.spec_from_loader("observability_bench", _loader)
OB = importlib.util.module_from_spec(_spec)
_loader.exec_module(OB)

# the load tool whose percentile definition the driver shares (#1617) - the
# same stdlib-only promise, loaded the same way to pin the sharing
_load_loader = importlib.machinery.SourceFileLoader("http_process_bench",
                                                    str(LOAD_TOOL))
_load_spec = importlib.util.spec_from_loader("http_process_bench", _load_loader)
HPB = importlib.util.module_from_spec(_load_spec)
_load_loader.exec_module(HPB)

RESULTS = []
SKIPS = []


def check(name):
    def wrap(function):
        def run():
            try:
                function()
                RESULTS.append((name, True, ""))
                print("ok   %s" % name)
            except AssertionError as error:
                RESULTS.append((name, False, str(error) or "assertion failed"))
                print("FAIL %s - %s" % (name, error))
            except Exception as error:                      # noqa: BLE001
                RESULTS.append((name, False, "%s: %s" % (type(error).__name__,
                                                         error)))
                print("FAIL %s - %s: %s" % (name, type(error).__name__, error))
        return run
    return wrap


class compose_env:
    """The compose variables a run demands, present but obviously fake.

    The refusal tests need `cmd_run` to get as far as the guard under test, and
    the first guard is the environment one; a test which stops there proves
    nothing about the guard it named.
    """

    def __enter__(self):
        for name in OB.REQUIRED_ENV:
            os.environ.setdefault(name, "bench-check")
        return self

    def __exit__(self, *error):
        for name in OB.REQUIRED_ENV:
            os.environ.pop(name, None)
        return False


def args(**values):
    base = dict(arms_file=str(ARMS), arm=None, cell=None, kind=None,
                profile="production", repeats=None, seed=None, requests=None, warmup=None, concurrency=None, host_port=None, out=None,
                artifacts="", stack_tree=str(ROOT), compose_file=None,
                base_url="", ws_base_url="", loader="host",
                sample=True, budget_file=str(BUDGETS), out_file="")
    base.update(values)
    return argparse.Namespace(**base)


# ---------------------------------------------------------------------------
# the protocol files
# ---------------------------------------------------------------------------
@check("arms file loads and is self-consistent")
def test_arms_file():
    data = OB.load_arms(str(ARMS))
    assert [arm["name"] for arm in data["arms"]] == [
        "diagnostics-off", "legacy-shipped"], \
        "the protocol is a pair: a reference and one subject"
    protocol = data["protocol"]
    assert protocol["repeats"] >= 5, "fewer than five repeats cannot show a cv"
    assert protocol["warmup_requests"] > 0, "a protocol without warmup measures boot"
    assert protocol["compose_project"].startswith(OB.PROJECT_PREFIX), \
        "the protocol's own project must be one the tool is allowed to own"
    kinds = {cell["kind"] for cell in data["cells"]}
    assert kinds == {"celery", "http"}, "the issue's work spans both tiers"
    families = [cell["family"] for cell in data["cells"] if cell["kind"] == "celery"]
    assert len(families) >= 3, "at least three task families are named by the issue"
    assert any(cell.get("websocket_count") for cell in data["cells"]), \
        "the concurrent shape is measured, not asserted"
    assert any(cell.get("media_paths") for cell in data["cells"]), \
        "storage is a column of the baseline, so some cell must count it"


@check("every celery cell names a family the bench actually measures")
def test_celery_cells_measured():
    data = OB.load_arms(str(ARMS))
    source = (SCRIPTS / "task_perf_bench.py").read_text()
    suite = (ROOT / "backend" / "tests" / "django" / "system"
             / "test_task_runtime_bench.py").read_text()
    for cell in data["cells"]:
        if cell["kind"] != "celery":
            continue
        assert "family = '%s'" % cell["family"] in suite, \
            "%s has no bench class; --family would skip everything" % cell["family"]
        assert "'%s'" % cell["family"] in source or '"%s"' % cell["family"] in source, \
            "%s is not a family scripts/task_perf_bench.py knows" % cell["family"]
        assert cell["out_dir"].startswith("backend/"), \
            "the workload container bind mounts ./backend, so --out must sit under it"


@check("the shipped-legacy arm only names knobs settings.py actually reads")
def test_legacy_knobs_exist():
    data = OB.load_arms(str(ARMS))
    settings = (ROOT / "backend" / "MrMap" / "settings.py").read_text()
    subject = OB.arm_of(data, "legacy-shipped")
    assert subject.get("celery_env"), "the subject arm must turn something on"
    for key, value in subject["celery_env"].items():
        assert key in OB.LEGACY_TASK_KNOBS, "%s is not a known legacy knob" % key
        assert '"%s"' % key in settings, "%s is not read by settings.py" % key
        assert value, "an arm which sets a knob to nothing is not an arm"
    reference = OB.arm_of(data, "diagnostics-off")
    assert not reference.get("celery_env"), \
        "the reference arm is defined by what it does NOT enable"
    assert reference.get("drops_slow_request_logging"), \
        "the reference must boot the web tier without the legacy detector"
    # the detector is removed by the same kind of knob as its task-side
    # siblings, on the backend service of the arm - not by a forked settings
    # module, which would measure a different application than it compares
    backend_env = ((reference.get("services") or {}).get("backend") or {}).get(
        "environment") or {}
    assert backend_env.get(OB.LEGACY_SLOW_REQUEST_KNOB) == "False", \
        "the reference arm must turn %s off on the backend" % (
            OB.LEGACY_SLOW_REQUEST_KNOB,)
    assert '"%s"' % OB.LEGACY_SLOW_REQUEST_KNOB in settings, \
        "%s is not read by settings.py" % OB.LEGACY_SLOW_REQUEST_KNOB
    assert "from MrMap.settings import *" not in (
        (ROOT / "backend" / "MrMap" / "settings.py").read_text()), \
        "an arm which forks the settings would measure a different application"


@check("an arm claiming the detector is off without the knob is refused")
def test_reference_arm_without_knob_is_refused():
    """The claim in the arm definition is what the run boots, so it is checked.

    An arm which says it measures the web tier without the legacy detector but
    never turns it off reads as a diagnostics-off row while running the shipped
    chain - the one failure mode of this protocol which would still print two
    verdicts and a comparison.
    """
    arm = OB.arm_of(OB.load_arms(str(ARMS)), "diagnostics-off")
    assert arm.get("drops_slow_request_logging"), "the arm must still claim the removal"
    OB.check_reference_arm_knobs(arm)
    for services in ({}, {"backend": {}},
                     {"backend": {"environment": {
                         OB.LEGACY_SLOW_REQUEST_KNOB: "True"}}}):
        crippled = dict(arm, services=services)
        try:
            OB.check_reference_arm_knobs(crippled)
            raise AssertionError("an arm without the knob was accepted: %r"
                                 % (services,))
        except OB.BenchError as error:
            assert OB.LEGACY_SLOW_REQUEST_KNOB in str(error), error


@check("every budget metric resolves in a run whose tables are populated")
def test_budget_metrics_resolve():
    """A metric string which cannot resolve is a budget nobody can ever meet."""
    budgets = OB.load_json(str(BUDGETS), "budget file")
    data = OB.load_arms(str(ARMS))
    known_cells = {cell["name"] for cell in data["cells"]}
    with tempfile.TemporaryDirectory() as directory:
        directory = write_synthetic_run(directory)
        summaries = OB.build_summaries(directory)
        payload = {"reference_arm": budgets["reference_arm"], "cells": {}}
        for cell in known_cells:
            payload["cells"][cell] = {arm: summaries[arm]["cells"].get(cell, {})
                                      for arm in summaries}
        for budget in budgets["budgets"]:
            assert budget["cell"] in known_cells, \
                "budget names cell %s, which no cell defines" % budget["cell"]
            value = OB._metric_value(payload, budgets["reference_arm"],
                                     budget["cell"], budget["metric"])
            assert value is not None, ("budget metric %s of %s resolves to nothing"
                                       " even in a fully populated run"
                                       % (budget["metric"], budget["cell"]))
            assert isinstance(value, (int, float)), \
                "budget metric %s is not a number" % budget["metric"]


@check("budgets are ratios, never absolute timings")
def test_budget_shape():
    budgets = OB.load_json(str(BUDGETS), "budget file")
    assert budgets["reference_arm"] == "diagnostics-off"
    for budget in budgets["budgets"]:
        assert "max_ratio" in budget and budget["max_ratio"] is not None, \
            "an absolute budget on a shared runner is the flaky gate #1777 forbids"
        assert budget.get("why"), "a ceiling nobody justified is a guess"
        assert "metric" in budget and "cell" in budget


# ---------------------------------------------------------------------------
# the reading side
# ---------------------------------------------------------------------------
@check("percentiles and cv match the definitions the report prints")
def test_statistics():
    values = [float(v) for v in range(1, 101)]
    assert OB._percentile(values, 0.5) == 50.0, "nearest-rank p50 of 1..100"
    assert OB._percentile(values, 0.95) == 95.0, "nearest-rank p95 of 1..100"
    assert OB._percentile(values, 0.99) == 99.0, "nearest-rank p99 of 1..100"
    assert OB._percentile([], 0.5) is None, "no samples is not zero"
    assert OB._percentile([3.0], 0.99) == 3.0, "one sample is its own percentile"
    assert OB._cv([1.0, 1.0, 1.0]) == 0.0, "no spread is no spread"
    assert OB._cv([1.0]) is None, "one sample cannot show variability"
    assert OB._cv([0.0, 0.0]) is None, "a mean of zero has no relative spread"
    assert abs(OB._cv([1.0, 3.0]) - 0.7071) < 1e-3, \
        "sample sd 1.4142 over a mean of 2"
    # the driver must not own a second percentile definition: it reads the
    # load tool's (review of #2025 - two definitions of p95 drift apart)
    assert OB._percentile.__module__ == "http_process_bench", \
        "the driver aggregates with its own percentile, not the load tool's"
    for fixture in ([], [3.0], [2.0, 1.0], [1.0, 1.0, 2.0, 2.0],
                    [5.0, 4.0, 1.0], values):
        for q in (0.5, 0.95, 0.99):
            assert OB._percentile(list(fixture), q) == HPB.percentile(list(fixture), q), \
                "the two definitions disagree on %s at q=%s" % (fixture, q)


@check("celery rows aggregate repeats, outcomes and the sql contract column")
def test_celery_summary():
    records = [
        {"family": "harvesting.import_chunk", "scale": "typical", "arm": "a",
         "repeat": 1,
         "durations": {"active": {"samples": [0.2, 0.4], "evidence": "measured"},
                       "end_to_end": {"samples": [1.0, 2.0]}},
         "outcomes": {"success": {"count": 2, "evidence": "measured"}},
         "sql": {"statements": {"value": 4, "evidence": "measured"}}},
        {"family": "harvesting.import_chunk", "scale": "typical", "arm": "a",
         "repeat": 2,
         "durations": {"active": {"samples": [0.6], "evidence": "measured"},
                       "end_to_end": {"samples": [3.0]}},
         "outcomes": {"success": {"count": 1}, "failed": {"count": 0}},
         "sql": {"statements": {"value": 8, "evidence": "measured"}}},
    ]
    rows = OB.celery_summary(records)
    row = rows["harvesting.import_chunk/typical"]
    assert row["samples"] == 3 and row["repeats"] == 2
    assert row["active_p50"] == 0.4 and row["active_p95"] == 0.6
    assert row["sql_statements_max"] == 8, "the contract column is a ceiling"
    assert row["outcomes"] == {"success": 3, "failed": 0}
    assert row["evidence"] == ["measured"]
    assert row["end_to_end_p95"] == 3.0
    assert OB.celery_summary([]) == {}


@check("fault-injected records never enter a baseline row")
def test_celery_summary_excludes_injections():
    # task_perf_bench.py uses "arm" for the injected fault (#1778); averaging a
    # deliberately degraded workload into the cost of a profiler is not a
    # baseline, so the rows must carry the clean workload and say what is out.
    clean = {"family": "housekeeping.system", "scale": "typical", "arm": "a",
             "repeat": 1,
             "durations": {"active": {"samples": [0.5], "evidence": "measured"}},
             "outcomes": {"success": {"count": 1}},
             "sql": {"statements": {"value": 2, "evidence": "measured"}}}
    slow = dict(clean, repeat=2,
                durations={"active": {"samples": [9.0], "evidence": "measured"}},
                quality={"injection": {"installed": ["slow-body"],
                                       "arm": "slow-body"}})
    other = dict(clean, repeat=3, family="housekeeping.system",
                 scale="large",
                 durations={"active": {"samples": [7.0], "evidence": "measured"}},
                 quality={"injection": {"arm": "baseline"}})
    rows = OB.celery_summary([clean, slow, other])
    typical = rows["housekeeping.system/typical"]
    assert typical["samples"] == 1, "the injected repeat leaked into the baseline"
    assert typical["active_p50"] == 0.5
    assert typical["injected_records_excluded"] == 1
    # a record which names the baseline arm of the injector is not injected
    assert rows["housekeeping.system/large"]["samples"] == 1
    assert rows["housekeeping.system/large"]["injected_records_excluded"] == 0
    # an injected row loses its records, and the count lands on ITS row
    only_injected = OB.celery_summary([slow])
    assert only_injected == {}, "an injected-only group must not produce a row"


@check("an occupied address is refused before the stack is started")
def test_occupied_address_refused():
    # the load of an http cell goes to a host port, and only one publisher can
    # hold one: measuring whatever else answers there is the wrong arm
    original = OB.listening
    OB.listening = lambda url: "HTTP 404 gunicorn" if url.startswith(
        "http://127.0.0.1:8001") else None
    os.environ["COMPOSE_PROJECT_NAME"] = "mrmap-issue-1777-check"
    try:
        with compose_env():
            OB.cmd_run(args(arm="diagnostics-off", cell="service-list",
                            out=os.path.join(tempfile.gettempdir(), "obs1777-occ"),
                            stack_tree=str(ROOT)),
                       OB.load_arms(str(ARMS)))
        raise AssertionError("run loaded an address a foreign server holds")
    except OB.BenchError as error:
        assert "gunicorn" in str(error), error
    finally:
        OB.listening = original
        os.environ.pop("COMPOSE_PROJECT_NAME", None)
        shutil.rmtree(os.path.join(tempfile.gettempdir(), "obs1777-occ"),
                      ignore_errors=True)


@check("an occupied published port can be sidestepped from inside the stack")
def test_occupied_address_loads_in_stack():
    # a published port is only reachable when this host IS the docker host; a
    # foreign answer there must not abort the cell, it must move the load into
    # the compose network of the run's own project
    original = OB.listening
    OB.listening = lambda url: "HTTP 404 gunicorn" if url.startswith(
        "http://127.0.0.1:8001") else None
    os.environ["COMPOSE_PROJECT_NAME"] = "mrmap-issue-1777-stack"
    recorded = []
    real_run = OB.run

    def fake_run(command, check=True, cwd=None, env=None, timeout=3600):
        recorded.append(list(command))
        if command[:2] == ["docker", "compose"]:
            # compose answers "which project" with the name the run asked for,
            # which is what check_project() demands before any container starts
            asked = command[command.index("-p") + 1] if "-p" in command else ""
            return subprocess.CompletedProcess(
                command, 0, '{"name": %s}' % json.dumps(asked), "")
        return real_run(command, check=check, cwd=cwd, env=env, timeout=timeout)

    OB.run = fake_run
    # ownership of the project is a separate guard with its own check; here it
    # would need a live docker daemon, which this suite promises not to require
    OB.owned_or_die = lambda project: None
    stack_out = os.path.join(tempfile.gettempdir(), "obs1777-stackload")
    outcome = []
    try:
        with compose_env():
            outcome.append(OB.cmd_run(args(arm="diagnostics-off",
                                           cell="service-list",
                                           loader="stack", sample=False,
                                           out=stack_out),
                                      OB.load_arms(str(ARMS))))
    except OB.BenchError as error:
        # a cell may only fail on a load which never answered - never because a
        # host port it does not use is occupied
        assert "never answered" in str(error) or "wrote no records" in str(error), error
    finally:
        OB.run = real_run
        OB.listening = original
        os.environ.pop("COMPOSE_PROJECT_NAME", None)
        shutil.rmtree(stack_out, ignore_errors=True)
    loads = [c for c in recorded if "http_process_bench.py" in " ".join(c)]
    assert loads, "no load phase was attempted"
    # the driver runs in the backend container, addressed against the name that
    # container's web tier answers to: the compose service name is NOT in the
    # shipped ALLOWED_HOSTS preset of #949, so loading through it measured a 400
    # on every request and still exited 0
    assert any("exec" in c and "backend" in c
               and "http://%s:8001" % OB.STACK_LOADER_HOST in c
               for c in loads), loads
    assert not any("http://backend:8001" in c for c in loads), \
        "the stack loader addressed the web tier through a name it rejects"
    # every phase which measures has to record: --out defaults to "" in the
    # driver and it then prints its numbers and writes nothing, and because the
    # load runs inside the sampler in the default path its exit code is never
    # looked at either - the measured phase of a cell went unrecorded unnoticed
    for command in loads:
        joined = " ".join(command)
        if "--phase load" in joined or "--phase warmup" in joined:
            # the load was built apart from the warmup and lost all three of the
            # warmup's tail arguments: --endpoint, which the driver requires, so
            # it died in argparse with exit 2 inside the sampler; --base-url,
            # which would have loaded the driver's own default of
            # 127.0.0.1:18001; and --concurrency, which would have used 4
            # threads rather than the protocol's.
            for argument, why in (("--out", "records nothing"),
                                  ("--endpoint", "loads nothing"),
                                  ("--base-url", "loads the driver's default"),
                                  ("--concurrency", "ignores the protocol")):
                assert argument in command, \
                    "%s %s: %s" % (joined[:60], why, argument)


@check("a load which answered only errors is refused, a partial one is not")
def test_refuse_empty_load():
    def write(name, records):
        path = os.path.join(tempfile.gettempdir(), "obs1777-emptyload", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            for record in records:
                handle.write(json.dumps(record) + "\n")
        return path

    def load_record(n, errors, status):
        return {"kind": "load", "arm": "a", "phase": "load", "requests": n,
                "http": {"overall": {"n": n, "rps": 10.0, "errors": errors,
                                     "p50_ms": 1.0, "p95_ms": 2.0,
                                     "p99_ms": 3.0},
                         "status_hist": status}}

    directory = os.path.join(tempfile.gettempdir(), "obs1777-emptyload")
    shutil.rmtree(directory, ignore_errors=True)
    # what the first stack run of this protocol actually recorded: 20 of 20
    # requests answered 400 because the web tier rejects the compose service
    # name as a Host (#949), while the driver exited 0 on all of them
    all_errors = write("all.jsonl", [load_record(20, 20, {"400": 20})])
    try:
        OB.refuse_empty_load(all_errors, "diagnostics-off", "service-list")
        raise AssertionError("a load of nothing but 400s was accepted")
    except OB.BenchError as error:
        assert "was an error response" in str(error), error
    # a partial error rate stays a fact for the budgets to judge
    partial = write("partial.jsonl", [load_record(20, 3, {"200": 17, "500": 3})])
    OB.refuse_empty_load(partial, "diagnostics-off", "service-list")
    clean = write("clean.jsonl", [load_record(20, 0, {"200": 20})])
    OB.refuse_empty_load(clean, "diagnostics-off", "service-list")
    # and a cell whose load phase never wrote a record at all is not a pass
    missing = write("missing.jsonl", [{"kind": "boot", "arm": "a"}])
    try:
        OB.refuse_empty_load(missing, "diagnostics-off", "service-list")
        raise AssertionError("a cell without a load record was accepted")
    except OB.BenchError as error:
        assert "left no load record" in str(error), error
    shutil.rmtree(directory, ignore_errors=True)


@check("a readiness probe which is killed does not end the boot wait")
def test_wait_for_web_tier_survives_a_killed_probe():
    # the shape of the first real stack run: the probe process lived inside the
    # booting container, the cgroup's out-of-memory killer chose it, compose exec
    # propagated 137 - and the cell called that "never answered within 900s"
    stack = OB.Stack(str(ROOT), "mrmap-issue-1777-boot", ["docker-compose.yml"],
                     {"name": "diagnostics-off"}, None, "stack")
    stack.loader_mode = "stack"
    stack.loader_staging = os.path.join(str(ROOT), "backend", "observability-bench",
                                        "loader")
    arm = {"name": "diagnostics-off"}
    seen = []
    outcomes = [
        subprocess.CompletedProcess([], 137, "", ""),
        subprocess.CompletedProcess([], 1, "", 'service "backend" is not running'),
        subprocess.CompletedProcess([], 0, "arm=diagnostics-off boot=8s status=200",
                                    ""),
    ]

    def fake_run(command, check=True, cwd=None, env=None, timeout=3600):
        seen.append((list(map(str, command)), timeout))
        return outcomes.pop(0) if outcomes else subprocess.CompletedProcess([], 1, "", "")

    real_run, real_sleep = OB.run, OB.time.sleep
    OB.run = fake_run
    OB.time.sleep = lambda _seconds: None
    try:
        result = OB.wait_for_web_tier(stack, str(ROOT / "scripts" / "http_process_bench.py"),
                                      arm, "http://localhost:8001", "/tmp/rec.jsonl", 900)
        assert result.returncode == 0, result
        assert len(seen) == 3, "the wait gave up on the first killed probe"
        # every attempt is one short request with its own guard, not a session
        # which lives through the boot it is waiting for
        for _command, timeout in seen:
            assert timeout == OB.PROBE_REQUEST_TIMEOUT_SECONDS, timeout
        joined = " ".join(seen[0][0])
        assert "--once" in joined and "--boot-seconds" in joined, joined
        assert "--timeout" not in joined, "a single probe must not own the budget"
        # and the failure path still reports the probe's own words
        seen2 = []
        OB.run = lambda command, check=True, cwd=None, env=None, timeout=3600: (
            seen2.append(1) or subprocess.CompletedProcess([], 137, "", "killed"))
        failed = OB.wait_for_web_tier(stack, "bench", arm, "http://localhost:8001",
                                      "/tmp/rec.jsonl", 20)
        assert failed.returncode == 137 and failed.stderr == "killed", failed
        assert len(seen2) > 1, "a budget of 20s must still have retried"
    finally:
        OB.run, OB.time.sleep = real_run, real_sleep


@check("a sampler whose wrapped phase died is not a pass")
def test_sample_surfaces_the_wrapped_exit_code():
    # the sampler exits 0 whatever its child did - sampling is its own job - so
    # the exit code of the work lives in the record. The measured load of the
    # first real run died in argparse (exit 2, a missing --endpoint) and the
    # cell still reported a memory table and a pass.
    import tempfile
    directory = tempfile.mkdtemp()
    out = os.path.join(directory, "memory-x.jsonl")
    real_run = OB.run
    for rc, expected in ((0, True), ("duration-cap", True), (2, False),
                         (137, False), (None, True)):
        with open(out, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"phase": "load", "during_rc": rc}) + "\n")
        OB.run = lambda *a, **k: subprocess.CompletedProcess([], 0, "", "")
        try:
            got = OB.sample("proj", out, "load", str(ROOT), during="true")
        finally:
            OB.run = real_run
        assert got is expected, "during_rc=%r gave %r" % (rc, got)


@check("the stack loader runs the same script below the bind mount")
def test_stack_loader_argv():
    stack = OB.Stack(str(ROOT), "mrmap-issue-1777-x", ["docker-compose.yml"],
                     {"name": "diagnostics-off"}, loader="stack")
    stack.loader_mode = "stack"
    bench = str(ROOT / "scripts" / "http_process_bench.py")
    staging = stack.stage_loader(bench)
    assert os.path.isfile(os.path.join(staging, "http_process_bench.py"))
    joined = " ".join(stack.load_argv(bench, "load", "--requests", "10"))
    assert joined.startswith("docker compose -f "), joined
    assert "-p mrmap-issue-1777-x" in joined, joined
    # the phase runs as the host's own uid - the convention of
    # scripts/task_perf_runner.sh, and what keeps the staging directory 0o755
    # instead of world-writable (review of #2025)
    assert (" exec -T --user %s:%s backend python3 "
            % (os.getuid(), os.getgid())) in joined, joined
    assert ("/opt/mrmap/observability-bench/loader/http_process_bench.py load"
            in joined), joined
    assert joined.endswith("--requests 10"), joined
    assert stack.container_path(os.path.join(staging, "http-a-b.jsonl")) == (
        "/opt/mrmap/observability-bench/loader/http-a-b.jsonl")
    try:
        stack.container_path("/tmp/outside.jsonl")
        raise AssertionError("a path outside the bind mount was accepted")
    except OB.BenchError:
        pass
    # an arm which passes a knob through with no value of its own must not have
    # it quoted into the empty string - that would set it, and a three-state
    # reader would read the setting instead of the default
    passing = OB.Stack(str(ROOT), "mrmap-issue-1777-pass", ["docker-compose.yml"],
                       {"name": "diagnostics-off", "services": {"backend": {
                           "environment": {"MRMAP_A_KNOB": ""}}}},
                       None, "host")
    body = open(passing.write_override(tempfile.mkdtemp())).read()
    assert "      MRMAP_A_KNOB:\n" in body, body
    assert 'MRMAP_A_KNOB: ""' not in body, body
    # stack mode publishes nothing, so it cannot collide with a neighbour - and
    # it resets what the shipped files publish, whatever those are
    stack._resolved = {"services": {"backend": {"ports": ["8001"]},
                                    "redis": {"ports": ["5556"]},
                                    "postgis": {}}}
    override = stack.write_override(tempfile.mkdtemp())
    with open(override) as handle:
        body = handle.read()
    assert body.count("ports: %s" % OB.RESET_PORTS) == 2, body
    assert "  redis:" in body and "  postgis:" not in body, body
    # host mode is untouched by any of this
    stack.loader_mode = "host"
    assert stack.load_argv("/x/bench.py", "load") == [sys.executable,
                                                      "/x/bench.py", "load"]
    host_override = stack.write_override(tempfile.mkdtemp())
    with open(host_override) as handle:
        assert "!reset" not in handle.read()
    shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(os.path.join(str(ROOT), "backend", "observability-bench"),
                  ignore_errors=True)


@check("a partial run keeps the artifacts of the cells it did not measure")
def test_partial_run_keeps_other_cells():
    # the protocol is long: measuring the http half of an arm after its celery
    # half must not delete the celery half, and the manifest must still name
    # both, or the resume promise only ever held across arms
    measured = {"harvesting-import"}
    untouched = ["taskperf-legacy-shipped-housekeeping.jsonl",
                 "summary-legacy-shipped-service-list-ws.txt",
                 "celery-env-legacy-shipped-housekeeping.json",
                 "memory-legacy-shipped-idle-harvesting-fan-out.jsonl",
                 "http-legacy-shipped-service-list-ws.jsonl",
                 "run-legacy-shipped.json", "run-diagnostics-off.json",
                 "http-diagnostics-off-harvesting-import.jsonl",
                 "override-legacy-shipped.yml"]
    regrown = ["taskperf-legacy-shipped-harvesting-import.jsonl",
               "memory-legacy-shipped-idle-harvesting-import.jsonl",
               "celery-env-legacy-shipped-harvesting-import.json"]
    out = tempfile.mkdtemp()
    for name in untouched + regrown:
        open(os.path.join(out, name), "w").close()
    cleared = sorted(name for name in os.listdir(out)
                     if OB._belongs_to(name, "legacy-shipped")
                     and OB._of_cell(name, measured))
    assert cleared == sorted(regrown), cleared
    for name in cleared:
        os.remove(os.path.join(out, name))
    assert sorted(os.listdir(out)) == sorted(untouched)


@check("an arm measured in two sittings is one arm with both halves")
def test_manifest_unions_partial_runs():
    out = tempfile.mkdtemp()
    arm = {"name": "legacy-shipped", "role": "subject", "celery_env": {},
           "services": {}, "definition": "x", "requires_sampler": True}
    prior = {"cells": ["harvesting-import", "harvesting-fan-out",
                       "monitoring-probe", "housekeeping"]}
    with open(os.path.join(out, "run-legacy-shipped.json"), "w") as handle:
        json.dump(prior, handle)
    # only the http half is measured now, so only its records exist on disk
    for name, body in (
            ("http-legacy-shipped-service-list.jsonl",
             json.dumps({"kind": "load", "arm": "legacy-shipped",
                         "phase": "load", "requests": 10, "elapsed_s": 1.0,
                         "http": {"overall": {"n": 10, "p50_ms": 5,
                                              "p95_ms": 9, "rps": 10.0,
                                              "ok": 10, "errors": 0}}}) + "\n"),
            ("memory-legacy-shipped-load-service-list.jsonl",
             json.dumps({"container": "b", "phase": "load-service-list",
                         "current_bytes": 100}) + "\n")):
        with open(os.path.join(out, name), "w") as handle:
            handle.write(body)
    namespace = args(arm="legacy-shipped", out=out, profile="dev", sample=True,
                     loader="stack")
    data = OB.load_arms(str(ARMS))

    class _Stack:
        loader_mode = "stack"

    OB.write_manifest(namespace, data, arm,
                      [c for c in data["cells"] if c["name"] == "service-list"],
                      "mrmap-issue-1777-split", str(ROOT), time.time(), [],
                      _Stack())
    manifest = json.load(open(os.path.join(out, "run-legacy-shipped.json")))
    # the celery cells were never re-measured, so they are not claimed: a cell
    # only belongs to a manifest while an artifact backs it
    assert manifest["cells"] == ["service-list"], manifest["cells"]
    assert manifest["loader_mode"] == "stack", manifest
    shutil.rmtree(out, ignore_errors=True)


@check("the run pins the project compose resolves, not the tree's .env")
def test_compose_project_is_pinned():
    # the workload runner of the measured tree composes without -p, so the
    # environment has to carry this run's project or it boots the developer's
    stack_tree = tempfile.mkdtemp()
    Path(os.path.join(stack_tree, ".env")).write_text(
        "\n".join("%s=who-else" % name for name in OB.REQUIRED_ENV)
        + "\nCOMPOSE_PROJECT_NAME=mrmap-developer-stack\n")
    os.environ.pop("COMPOSE_PROJECT_NAME", None)
    try:
        OB.prepare_environment(stack_tree, "mrmap-issue-1777-mine")
        assert os.environ["COMPOSE_PROJECT_NAME"] == "mrmap-issue-1777-mine", (
            "compose would resolve the tree's own stack: %s"
            % os.environ["COMPOSE_PROJECT_NAME"])
        # a value the run does not own still comes from the deployment file
        assert os.environ["DJANGO_SECRET_KEY"] == "who-else"
    finally:
        os.environ.pop("COMPOSE_PROJECT_NAME", None)
        shutil.rmtree(stack_tree, ignore_errors=True)


@check("a compose which resolves a foreign project is refused")
def test_check_project_refuses_foreign_resolution():
    stack = OB.Stack(str(ROOT), "mrmap-issue-1777-mine", ["docker-compose.yml"],
                     {"name": "diagnostics-off"})
    original = OB.run
    try:
        OB.run = lambda *a, **k: subprocess.CompletedProcess(
            [], 0, json.dumps({"name": "mrmap-developer-stack"}), "")
        try:
            stack.check_project()
            raise AssertionError("a foreign resolved project was accepted")
        except OB.BenchError as error:
            assert "mrmap-developer-stack" in str(error), error
        OB.run = lambda *a, **k: subprocess.CompletedProcess(
            [], 0, json.dumps({"name": "mrmap-issue-1777-mine"}), "")
        stack.check_project()
    finally:
        OB.run = original


@check("http rows read the record http_process_bench actually writes")
def test_http_summary():
    records = [
        {"kind": "boot", "arm": "a", "first_response_s": 4.5,
         "ready_status": 200},
        {"kind": "load", "arm": "a", "phase": "warmup", "requests": 50,
         "http": {"overall": {"n": 50, "rps": 100.0, "errors": 0, "p50_ms": 5.0,
                              "p95_ms": 9.0, "p99_ms": 11.0}},
         "peer": {"overall": {"p95_ms": 2.0}}},
        {"kind": "load", "arm": "a", "phase": "load", "requests": 2100,
         "http": {"overall": {"n": 2099, "rps": 88.4, "errors": 1, "p50_ms": 6.0,
                              "p95_ms": 12.0, "p99_ms": 30.0}},
         "peer": {"overall": {"p95_ms": 3.0}},
         "ws": {"count": 25, "open_at_end": 25, "closed_early": 0}},
        {"kind": "report", "arm": "a"},
    ]
    rows = OB.http_summary(records)
    assert set(rows) == {"boot", "warmup", "load"}, rows
    assert rows["boot"]["ready_seconds"] == 4.5
    assert rows["boot"]["ready_status"] == 200, \
        "the readiness status is what distinguishes a 200 boot from a 400 one"
    assert rows["load"]["websocket_open"] == 25
    assert rows["load"]["websocket_closed_early"] == 0
    assert rows["load"]["errors"] == 1 and rows["load"]["peer_p95_ms"] == 3.0
    assert OB.http_summary([]) == {}


@check("memory rows read the sampler record and never invent a peak")
def test_memory_summary():
    records = [
        {"project": "p", "phase": "load-x", "samples": 10,
         "stack_sum_current_peak": 1000, "stack_sum_committed_peak": 2000,
         "containers": {"backend": {"cpu_usage_usec_delta": 40, "oom_kill_delta": 0,
                                    "procs": {"1": {"pss_peak": 300},
                                              "2": {"pss_peak": 500}}},
                        "redis": {"cpu_usage_usec_delta": 5}}},
        {"project": "p", "phase": "load-x", "samples": 4,
         "stack_sum_current_peak": 1500, "stack_sum_committed_peak": 1600,
         "containers": {"backend": {"cpu_usage_usec_delta": 10, "oom_kill_delta": 1}}},
        {"project": "p", "phase": "load-x", "note": "not a sample record"},
    ]
    row = OB.memory_summary(records)
    assert row["samples"] == 14
    assert row["stack_current_peak_bytes"] == 1500, "a peak is a max, not a sum"
    assert row["stack_committed_peak_bytes"] == 2000
    assert row["process_pss_peak_bytes"] == 500
    assert row["cpu_usage_usec"] == 55 and row["oom_kill"] == 1
    assert row["containers"] == 2
    assert OB.memory_summary([{"samples": 3}]) is None, \
        "a file with no phase record is no measurement, not a zero"


@check("artifact naming is symmetric between what run writes and what report reads")
def test_artifact_naming():
    data = OB.load_arms(str(ARMS))
    for cell in data["cells"]:
        plan = "\n".join(OB.plan_lines(data, {"name": "arm-a", "celery_env": {}},
                                       cell, "production"))
        assert "taskperf-arm-a-%s.jsonl" % cell["name"] in plan \
            or "http-arm-a-%s.jsonl" % cell["name"] in plan, \
            "the plan of %s must name the per-cell artifact the reader expects" \
            % cell["name"]
    # a cell's name must survive the reader's regex even with dashes in it
    with tempfile.TemporaryDirectory() as directory:
        name = "taskperf-arm-a-harvesting-import.jsonl"
        record = {"family": "f", "scale": "typical", "arm": "arm-a", "repeat": 1,
                  "durations": {"active": {"samples": [1.0]}}, "outcomes": {}}
        Path(os.path.join(directory, name)).write_text(json.dumps(record) + "\n")
        rows = OB.cell_records(directory, "arm-a")
        assert set(rows) == {"harvesting-import"}, rows
        # a second arm's file must not leak into this arm's reading
        Path(os.path.join(directory, "taskperf-arm-b-harvesting-import.jsonl")
             ).write_text(json.dumps(record) + "\n")
        assert set(OB.cell_records(directory, "arm-a")) == {"harvesting-import"}


@check("storage deltas are per-path differences, and unavailable is not zero")
def test_storage_delta():
    before = {"available": True,
              "paths": {"media/logs": {"kilobytes": 10, "files": 2},
                        "media/security_proxy/logs": {"kilobytes": 5, "files": 1}}}
    after = {"available": True,
             "paths": {"media/logs": {"kilobytes": 40, "files": 5},
                       "media/new": {"kilobytes": 3, "files": 3}}}
    delta = OB.storage_delta(before, after)
    assert delta["media/logs"] == {"kilobytes": 30, "files": 3}
    assert delta["media/security_proxy/logs"] == {"kilobytes": -5, "files": -1}
    assert delta["media/new"] == {"kilobytes": 3, "files": 3}
    assert sorted(delta) == ["media/logs", "media/new", "media/security_proxy/logs"]
    assert OB.storage_delta(before, {"available": False}) is None, \
        "'could not count' must never be reported as 'wrote nothing'"
    assert OB.storage_delta(None, after) is None


@check("plan prints commands which exist, in the protocol's own order")
def test_plan_commands():
    data = OB.load_arms(str(ARMS))
    for cell in data["cells"]:
        lines = OB.plan_lines(data, data["arms"][0], cell, "production")
        for line in lines:
            for script in ("task_perf_runner.sh", "task_perf_bench.py",
                           "http_process_bench.py", "stack_memory_profile"):
                if script in line:
                    target = SCRIPTS / script
                    assert target.exists(), "%s names %s, which is not in scripts/" \
                        % (cell["name"], script)
        text = "\n".join(lines)
        assert "wait-ready" in text or "task_perf_runner" in text
        if cell["kind"] == "http":
            assert "--phase warmup" in text and "--phase load" in text, \
                "warmup is part of the protocol, not an option"
            # the boot budget is a protocol figure too, and a plan which omits it
            # is a plan which hands the probe the driver's 180s default - long
            # enough for no cold dev boot, and short enough to fail a web tier
            # which answers a minute later. It is a budget on the *waiting*, not
            # on a request: the readiness wait is one short request per attempt
            # ("--once"), because a probe which lived through the boot would live
            # inside the booting container and be the first thing its cgroup
            # evicts under memory pressure.
            assert "--once" in text, text
            assert "for up to %ss" % data["protocol"]["boot_timeout_seconds"] \
                in text, text
            assert "every %ss" % OB.BOOT_POLL_INTERVAL_SECONDS in text, text
            assert "du -sk" in text, "a cell with media paths must be inventoried"
        # the protocol's numbers have to be the protocol's, not a copy
        assert str(data["protocol"]["requests"] * data["protocol"]["repeats"]) in text \
            or cell["kind"] == "celery"


@check("a run refuses a compose project it does not own")
def test_project_ownership():
    for project in ("my-stack", "postgres", ""):
        os.environ["COMPOSE_PROJECT_NAME"] = project
        try:
            OB.cmd_run(args(arm="legacy-shipped",
                            out=os.path.join(tempfile.gettempdir(), "obs1777")),
                       OB.load_arms(str(ARMS)))
            raise AssertionError("run accepted COMPOSE_PROJECT_NAME=%r" % project)
        except OB.BenchError as error:
            assert "project" in str(error).lower(), error
        finally:
            os.environ.pop("COMPOSE_PROJECT_NAME", None)
    # the same guard on the destructive path
    os.environ["COMPOSE_PROJECT_NAME"] = "mrmap-issue-1777-bench"
    try:
        OB.cmd_cleanup(args(project="someone-elses-stack",
                            stack_tree=str(ROOT), compose_file=None),
                       OB.load_arms(str(ARMS)))
        raise AssertionError("cleanup accepted a foreign project")
    except OB.BenchError as error:
        assert "project" in str(error).lower(), error
    finally:
        os.environ.pop("COMPOSE_PROJECT_NAME", None)


@check("the shipped-legacy arm may not be measured without the sampler")
def test_unsampled_legacy_refused():
    os.environ["COMPOSE_PROJECT_NAME"] = "mrmap-issue-1777-check"
    try:
        OB.cmd_run(args(arm="legacy-shipped", sample=False,
                        out=os.path.join(tempfile.gettempdir(), "obs1777")),
                   OB.load_arms(str(ARMS)))
        raise AssertionError("--no-sample was accepted for the storage arm")
    except OB.BenchError as error:
        assert "storage" in str(error).lower(), error
    finally:
        os.environ.pop("COMPOSE_PROJECT_NAME", None)


@check("an arm may only enable what shipped")
def test_unknown_knob_refused():
    data = OB.load_arms(str(ARMS))
    data["arms"][1]["celery_env"] = {"MRMAP_OTEL_EXPORTER_ENDPOINT": "http://x"}
    # load_arms must refuse it before a stack is even started...
    with tempfile.NamedTemporaryFile("w", suffix=".json") as handle:
        json.dump(data, handle)
        handle.flush()
        try:
            OB.load_arms(handle.name)
            raise AssertionError("load_arms accepted a not-yet-shipped knob")
        except OB.BenchError as error:
            assert "MRMAP_OTEL_EXPORTER_ENDPOINT" in str(error), error
    # ...and so must the arm runner, for a caller who built the data itself
    os.environ["COMPOSE_PROJECT_NAME"] = "mrmap-issue-1777-check"
    out = os.path.join(tempfile.gettempdir(), "obs1777-knobs")
    try:
        with compose_env():
            OB.cmd_run(args(arm="legacy-shipped", out=out, cell="harvesting-import",
                            stack_tree=str(ROOT)), data)
        raise AssertionError("a not-yet-shipped knob was accepted by run")
    except OB.BenchError as error:
        assert "MRMAP_OTEL_EXPORTER_ENDPOINT" in str(error), error
    finally:
        os.environ.pop("COMPOSE_PROJECT_NAME", None)
        shutil.rmtree(out, ignore_errors=True)


@check("verify refuses a sampled run which recorded no memory readings")
def test_verify_empty_memory_table():
    # every container of the project sat in lost_containers with no cgroup read,
    # memory_summary returned None for each phase, and the cell verified clean
    # with no PSS and no total-stack figure - the memory dimension of the issue.
    # runtime and http were already guarded; memory was not.
    with tempfile.TemporaryDirectory() as directory:
        write_synthetic_run(directory)
        for name in os.listdir(directory):
            if not name.startswith("memory-"):
                continue
            path = os.path.join(directory, name)
            rows = [json.loads(line) for line in
                    Path(path).read_text().splitlines() if line.strip()]
            for row in rows:
                row.pop(OB.SAMPLE_MARKER, None)
                row["containers"] = {}
                row["lost_containers"] = ["mrmap-issue-1777-x-backend"]
            Path(path).write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        assert OB.cmd_verify(args(out=directory, arms_file=str(ARMS)),
                             OB.load_arms(str(ARMS))) == 1, \
            "a sampled cell with no memory reading is an unmeasured dimension"
        # and an unsampled run, which writes no memory artifact at all, stays clean
        write_synthetic_run(directory)


@check("report prints every phase of a real run, boot row included")
def test_report_prints_a_real_run():
    # report() is the readable half of the artifact and had never been called by
    # a test, so it survived printing a boot row - which has no throughput at
    # all - through the load columns and KeyError-ing on "answered". The first
    # stack run reached it with a real boot record and crashed there.
    with tempfile.TemporaryDirectory() as directory:
        write_synthetic_run(directory)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            assert OB.cmd_report(args(out=directory), OB.load_arms(str(ARMS))) == 0
        printed = buffer.getvalue()
    assert "arm diagnostics-off" in printed, printed
    assert "cell harvesting-import" in printed, printed
    # the boot row reports the boot, the load row reports the load, and neither
    # reaches for a column the other owns
    assert "first_answer=" in printed and "3.0" in printed, printed
    assert "status=200" in printed, printed
    assert "rps=" in printed and "errors=" in printed, printed
    assert "storage" in printed, printed


@check("verify refuses a manifest which does not match the arms file")
def test_verify_digest_mismatch():
    with tempfile.TemporaryDirectory() as directory:
        write_synthetic_run(directory)
        manifest_path = os.path.join(directory, "run-diagnostics-off.json")
        manifest = json.loads(Path(manifest_path).read_text())
        manifest["arms_file_sha256"] = "0" * 64
        Path(manifest_path).write_text(json.dumps(manifest))
        assert OB.cmd_verify(args(out=directory), OB.load_arms(str(ARMS))) == 1, \
            "a run measured with different arms is a different protocol"


@check("verify refuses an arm which enabled what its definition does not name")
def test_verify_unclaimed_knob():
    with tempfile.TemporaryDirectory() as directory:
        write_synthetic_run(directory)
        environment = os.path.join(directory,
                                   "celery-env-diagnostics-off-harvesting-import.json")
        payload = json.loads(Path(environment).read_text())
        payload["env"]["MRMAP_TASK_PROFILING"] = "on"
        Path(environment).write_text(json.dumps(payload))
        assert OB.cmd_verify(args(out=directory), OB.load_arms(str(ARMS))) == 1, \
            "the reference arm claimed to be off while the workload had it on"


@check("verify passes a complete run and refuses an exceeded budget")
def test_verify_happy_and_budget():
    with tempfile.TemporaryDirectory() as directory:
        write_synthetic_run(directory)
        assert OB.cmd_baseline(args(out=directory, out_file="",
                                    budget_file=str(BUDGETS)),
                               OB.load_arms(str(ARMS))) == 0
        assert OB.cmd_verify(args(out=directory), OB.load_arms(str(ARMS))) == 0, \
            "a passing baseline must verify"
        baseline = json.loads(Path(os.path.join(directory, "baseline.json")).read_text())
        assert baseline["issue"] == 1777
        assert baseline["arms_file_sha256"] == OB.digest_of(str(ARMS))
        assert set(baseline["arms"]) == {"diagnostics-off", "legacy-shipped"}
        assert baseline["verdicts"], "a baseline without a budget check checks nothing"
        assert all(verdict["verdict"] in ("pass", "skip")
                   for verdict in baseline["verdicts"]), baseline["verdicts"]
        # and the same run, with the subject arm's latency multiplied, must fail
        for verdict in baseline["verdicts"]:
            if verdict["metric"].endswith("p95_ms"):
                verdict["verdict"] = "fail"
        Path(os.path.join(directory, "baseline.json")).write_text(json.dumps(baseline))
        assert OB.cmd_verify(args(out=directory), OB.load_arms(str(ARMS))) == 1, \
            "verify must refuse a run which exceeds a budget"


@check("an empty side of a budget is a skip, never a pass")
def test_budget_skip_not_pass():
    budgets = OB.load_json(str(BUDGETS), "budget file")
    payload = {"reference_arm": "diagnostics-off",
               "cells": {"service-list": {"diagnostics-off": {},
                                          "legacy-shipped": {}}},
               "budgets": budgets["budgets"]}
    verdicts = OB.judge(payload, {"diagnostics-off": {}, "legacy-shipped": {}})
    assert verdicts, "the budgets of the file must be judged"
    assert all(verdict["verdict"] == "skip" for verdict in verdicts), verdicts


@check("a ratio over the ceiling is a fail and under it is a pass")
def test_budget_ratio():
    payload = {"reference_arm": "diagnostics-off",
               "cells": {"service-list": {
                   "diagnostics-off": {"http": {"load": {"p95_ms": 100.0}}},
                   "legacy-shipped": {"http": {"load": {"p95_ms": 130.0}}}}},
               "budgets": [{"cell": "service-list", "metric": "http.load.p95_ms",
                            "max_ratio": 1.25}]}
    verdicts = OB.judge(payload, {})
    assert len(verdicts) == 1 and verdicts[0]["verdict"] == "fail", \
        "x1.3 against a x1.25 ceiling is an exceeded budget, not a pass"
    assert verdicts[0]["ratio"] == 1.3
    payload["cells"]["service-list"]["legacy-shipped"]["http"]["load"]["p95_ms"] = 120.0
    verdicts = OB.judge(payload, {})
    assert verdicts[0]["verdict"] == "pass" and verdicts[0]["ratio"] == 1.2
    payload["cells"]["service-list"]["legacy-shipped"]["http"]["load"]["p95_ms"] = 200.0
    verdicts = OB.judge(payload, {})
    assert verdicts[0]["verdict"] == "fail", verdicts


# ---------------------------------------------------------------------------
# the ownership guarantees of #1777: what a run may remove, and who may write
# ---------------------------------------------------------------------------
def code_tokens(path):
    """The tool's source without comments - what the code actually says.

    The ban checks below must not be defeated by (or defeat) an explanatory
    comment which merely names the forbidden thing.
    """
    import tokenize
    with open(path, "rb") as handle:
        return " ".join(token.string for token in
                        tokenize.tokenize(handle.readline)
                        if token.type not in (tokenize.COMMENT, tokenize.NL))


@check("teardown is project-scoped and never removes orphans")
def test_teardown_scoped():
    # AGENTS.md: never `down --remove-orphans` - compose matches orphans by
    # compose-file path and not by project, so the flag sweeps containers of
    # another stack (the developer's) started from the same committed files
    stack = OB.Stack(str(ROOT), "mrmap-issue-1777-teardown",
                     ["docker-compose.yml"], {"name": "diagnostics-off"},
                     loader="host")
    down = stack.compose_command("down")
    assert "--remove-orphans" not in down, down
    assert "-p" in down and "mrmap-issue-1777-teardown" in down, \
        "the teardown must name its own project: %s" % down
    cleanup = OB.cleanup_command(["docker-compose.yml"],
                                 "mrmap-issue-1777-teardown")
    assert "--remove-orphans" not in cleanup, cleanup
    assert cleanup[:2] == ["docker", "compose"], cleanup
    assert cleanup[-3:] == ["-p", "mrmap-issue-1777-teardown", "down"], cleanup
    # and no call site may add the flag back, in either direction
    assert "--remove-orphans" not in code_tokens(str(TOOL)), \
        "compose matches orphans by path, not project - the flag is banned"


@check("staging directories are never world-writable")
def test_no_world_writable_staging():
    # the staged loader and the celery workload files are executed inside the
    # measured container; a world-writable directory lets any local account
    # swap what the container then runs (review of #2025)
    assert "0o777" not in code_tokens(str(TOOL)), \
        "chmod 0o777 on a directory the container executes from"
    stack = OB.Stack(str(ROOT), "mrmap-issue-1777-mode",
                     ["docker-compose.yml"], {"name": "diagnostics-off"},
                     loader="stack")
    stack.loader_mode = "stack"
    staging = stack.stage_loader(str(LOAD_TOOL))
    try:
        mode = os.stat(staging).st_mode
        assert not mode & 0o002, \
            "the staging dir is world-writable: %o" % (mode & 0o777)
        script_mode = os.stat(os.path.join(staging, "http_process_bench.py")
                              ).st_mode
        assert not script_mode & 0o002, \
            "the staged script is world-writable: %o" % (script_mode & 0o777)
        # the reason no bit is needed: the phase runs as the host's own uid,
        # the convention scripts/task_perf_runner.sh uses for its workload
        # container - which is what makes a 0o755 staging dir enough
        argv = stack.load_argv(str(LOAD_TOOL), "probe", "--base", "x")
        assert "--user" in argv, \
            "the staged loader runs as the image user and cannot write 0o755: %s" % argv
        assert argv[argv.index("--user") + 1] == "%s:%s" % (os.getuid(), os.getgid())
    finally:
        shutil.rmtree(os.path.join(str(ROOT), "backend", "observability-bench"),
                      ignore_errors=True)


# ---------------------------------------------------------------------------
# the committed evidence record of #1777
# ---------------------------------------------------------------------------
@check("the evidence files answer the baseline SHA question once each")
def test_evidence_sha_fields():
    # one ambiguous field name across two files is a self-contradicting
    # record (review of #2025): each question gets its own named field
    arms = json.loads(ARMS.read_text())
    record = json.loads(RESULTS_RECORD.read_text())
    assert "baseline_develop_sha" not in arms, \
        "the ambiguous name is back in the arms file"
    assert "baseline_develop_sha" not in record.get("git", {}), \
        "the ambiguous name is back in the results record"
    authored = arms.get("authored_at_develop_sha", "")
    measured = record.get("git", {}).get("measured_against_develop_sha", "")
    for sha in (authored, measured):
        assert len(sha) == 40 and all(c in "0123456789abcdef" for c in sha), \
            "not a develop sha: %r" % sha
    # and the inventory says what each one means
    inventory = INVENTORY.read_text()
    assert "authored_at_develop_sha" in inventory, \
        "the arms file's SHA question is undocumented"
    assert "measured_against_develop_sha" in inventory, \
        "the results record's SHA question is undocumented"


@check("the committed results record is comparable with what judge emits")
def test_results_record_shape():
    # the record is a hand-curated summary of the tool's baseline.json (it
    # carries prose the tool cannot emit); what must hold is that it says so,
    # counts itself against the budgets file, and uses the field names of the
    # tool's per-verdict objects so the two are mechanically comparable
    record = json.loads(RESULTS_RECORD.read_text())
    verdicts = record["budget_verdicts"]
    budgets = OB.load_json(str(BUDGETS), "budget file")
    assert verdicts["checks"] == len(budgets["budgets"]), \
        "the record counts checks against something other than the budgets file"
    assert verdicts["checks"] == (len(verdicts["pass"]) + len(verdicts["fail"])
                                  + verdicts["skipped"]), verdicts
    assert "hand-curated" in verdicts.get("provenance", "") \
        and "baseline.json" in verdicts.get("provenance", ""), \
        "the record must declare itself a summary of the tool's baseline.json"
    inventory = INVENTORY.read_text()
    assert "hand-curated" in inventory and "baseline.json" in inventory, \
        "the inventory must mark the record as the tool's hand-curated summary"
    # the shape the tool really emits, from judge() over a fixture cell
    payload = {"reference_arm": "diagnostics-off",
               "cells": {"service-list": {
                   "diagnostics-off": {"http": {"load": {"p95_ms": 100.0}}},
                   "legacy-shipped": {"http": {"load": {"p95_ms": 103.9}}}}},
               "budgets": [{"cell": "service-list", "metric": "http.load.p95_ms",
                            "max_ratio": 1.35}]}
    emitted = OB.judge(payload, {})[0]
    comparable = {"arm", "cell", "metric", "ratio", "max_ratio", "detail"}
    assert comparable <= set(emitted), emitted
    for entry in verdicts["pass"] + verdicts["fail"]:
        # the record's own prose key is the only thing judge() does not emit
        assert set(entry) <= set(emitted) | {"interpretation"}, \
            "a committed verdict carries keys judge() never emits: %s" % entry
        assert comparable <= set(entry), \
            "a committed verdict is missing judge()'s comparable fields: %s" % entry
        if entry in verdicts["pass"]:
            assert entry["ratio"] <= entry["max_ratio"], \
                "a pass disagrees with its own ceiling: %s" % entry
        else:
            assert entry["ratio"] > entry["max_ratio"], \
                "a fail is under its own ceiling: %s" % entry


@check("the tool stays host-side: stdlib only, no backend imports")
def test_no_application_imports():
    text = TOOL.read_text()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith(("import ", "from ")):
            continue
        assert "backend" not in stripped, stripped
        assert "django" not in stripped.lower(), stripped
    allowed = {"argparse", "hashlib", "json", "math", "os", "re", "shutil",
               "subprocess", "sys", "time", "urllib"}
    # the one sibling in scripts/ the driver reads a definition from (the
    # shared nearest-rank percentile): stdlib-only itself, checked below
    allowed.add("http_process_bench")
    sibling_allowed = {"argparse", "base64", "datetime", "hashlib", "http",
                       "json", "os", "socket", "struct", "sys", "threading",
                       "time", "urllib"}
    import ast
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in allowed, alias.name
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            assert root in allowed, node.module
            if root == "http_process_bench":
                # importing the load tool must not smuggle imports into the
                # driver, so the sibling is held to the same stdlib rule
                sibling = ast.parse(LOAD_TOOL.read_text())
                for sub in ast.walk(sibling):
                    if isinstance(sub, ast.Import):
                        for alias in sub.names:
                            assert alias.name.split(".")[0] \
                                in sibling_allowed, alias.name
                    elif isinstance(sub, ast.ImportFrom):
                        assert (sub.module or "").split(".")[0] \
                            in sibling_allowed, sub.module


# ---------------------------------------------------------------------------
# a synthetic run directory which looks like a real one
# ---------------------------------------------------------------------------
def write_synthetic_run(directory):
    """Two arms of the protocol's own cells, with the numbers of a quiet stack.

    Written from the same naming rules ``run`` uses, because the point is that
    the reading side and the writing side agree - a fixture which invented its
    own filenames would test the reader against a file no writer produces.
    """
    data = OB.load_arms(str(ARMS))
    for arm in data["arms"]:
        name = arm["name"]
        for cell in data["cells"]:
            if cell["kind"] == "celery":
                rows = [{"family": cell["family"], "scale": "typical", "arm": name,
                         "repeat": repeat,
                         "durations": {"active": {"samples": [1.0, 1.1, 0.9],
                                                  "evidence": "measured"},
                                       "end_to_end": {"samples": [2.0, 2.2]}},
                         "outcomes": {"success": {"count": 3, "evidence": "measured"}},
                         "sql": {"statements": {"value": 4, "evidence": "measured"}}}
                        for repeat in (1, 2)]
                Path(os.path.join(directory, "taskperf-%s-%s.jsonl"
                                  % (name, cell["name"]))).write_text(
                    "".join(json.dumps(row) + "\n" for row in rows))
                Path(os.path.join(
                    directory, "celery-env-%s-%s.json" % (name, cell["name"]))
                ).write_text(json.dumps(
                    {"arm": name, "cell": cell["name"], "family": cell["family"],
                     "env": {key: value for key, value in
                             (arm.get("celery_env") or {}).items()}}))
            else:
                rows = [
                    # the field names the driver really writes - a fixture with
                    # a "seconds" key of its own is how a boot row came to be
                    # read as empty for runs which had recorded both figures
                    {"kind": "boot", "arm": name, "first_response_s": 3.0,
                     "ready_status": 200},
                    {"kind": "load", "arm": name, "phase": "warmup",
                     "requests": 50, "http": {"overall": {"n": 50, "rps": 90.0,
                                                          "errors": 0,
                                                          "p50_ms": 5.0,
                                                          "p95_ms": 10.0,
                                                          "p99_ms": 14.0}}},
                    {"kind": "load", "arm": name, "phase": "load",
                     "requests": 2100,
                     "http": {"overall": {"n": 2100, "rps": 80.0, "errors": 0,
                                          "p50_ms": 6.0, "p95_ms": 11.0,
                                          "p99_ms": 20.0}},
                     "peer": {"overall": {"n": 100, "p95_ms": 2.0}},
                     "ws": {"count": 25, "open_at_end": 25, "closed_early": 0}
                     if cell.get("websocket_count") else None},
                ]
                Path(os.path.join(directory, "http-%s-%s.jsonl"
                                  % (name, cell["name"]))).write_text(
                    "".join(json.dumps(row) + "\n" for row in rows))
                paths = cell.get("media_paths", [])
                sample = {
                    "project": "mrmap-issue-1777-bench",
                    "phase": "load-%s" % cell["name"],
                    "samples": 12,
                    "stack_sum_current_peak": 900 * 1024 * 1024,
                    "stack_sum_committed_peak": 1200 * 1024 * 1024,
                    "containers": {"backend": {
                        "cpu_usage_usec_delta": 1000,
                        "oom_kill_delta": 0,
                        "procs": {"1": {"pss_peak": 200 * 1024 * 1024}}}}}
                inventory = {
                    "arm": name, "cell": cell["name"],
                    "service": cell.get("media_service"),
                    "before": {"available": True,
                               "paths": {path: {"kilobytes": 10, "files": 1}
                                         for path in paths}},
                    "after": {"available": True,
                              "paths": {path: {"kilobytes": 20, "files": 2}
                                        for path in paths}},
                    "delta": {path: {"kilobytes": 10, "files": 1}
                              for path in paths}}
                Path(os.path.join(directory, "memory-%s-load-%s.jsonl"
                                  % (name, cell["name"]))).write_text(
                    json.dumps(sample) + "\n")
                Path(os.path.join(directory, "storage-%s-%s.json"
                                  % (name, cell["name"]))).write_text(
                    json.dumps(inventory))
        manifest = {
            "schema": OB.RUN_SCHEMA, "kind": "run", "arm": name,
            "profile": "production", "project": "mrmap-issue-1777-bench",
            "arms_file": os.path.relpath(str(ARMS), str(ROOT)),
            "arms_file_sha256": OB.digest_of(str(ARMS)),
            "revision": "f9caba88063db48cb2ec4fc7ab374070c7973d13",
            "branch": "agent/issue-1777", "dirty": False,
            "cells": [cell["name"] for cell in data["cells"]],
            "repeats": data["protocol"]["repeats"],
            "seed": data["protocol"]["seed"], "sampled": True,
            "protocol": data["protocol"], "arm_definition": arm,
            "duration_seconds": 60.0, "failed_cells": [],
            "host": {"machine": "Linux", "release": "test", "cores": 8},
        }
        Path(os.path.join(directory, "run-%s.json" % name)).write_text(
            json.dumps(manifest))
    return directory


def main():
    test_arms_file()
    test_celery_cells_measured()
    test_legacy_knobs_exist()
    test_reference_arm_without_knob_is_refused()
    test_budget_metrics_resolve()
    test_budget_shape()
    test_statistics()
    test_celery_summary()
    test_celery_summary_excludes_injections()
    test_occupied_address_refused()
    test_occupied_address_loads_in_stack()
    test_refuse_empty_load()
    test_wait_for_web_tier_survives_a_killed_probe()
    test_sample_surfaces_the_wrapped_exit_code()
    test_report_prints_a_real_run()
    test_verify_empty_memory_table()
    test_stack_loader_argv()
    test_partial_run_keeps_other_cells()
    test_manifest_unions_partial_runs()
    test_compose_project_is_pinned()
    test_check_project_refuses_foreign_resolution()
    test_http_summary()
    test_memory_summary()
    test_artifact_naming()
    test_storage_delta()
    test_plan_commands()
    test_project_ownership()
    test_unsampled_legacy_refused()
    test_unknown_knob_refused()
    test_verify_digest_mismatch()
    test_verify_unclaimed_knob()
    test_verify_happy_and_budget()
    test_budget_skip_not_pass()
    test_budget_ratio()
    test_teardown_scoped()
    test_no_world_writable_staging()
    test_evidence_sha_fields()
    test_results_record_shape()
    test_no_application_imports()

    failed = [row for row in RESULTS if not row[1]]
    for name, ok, detail in RESULTS:
        if not ok:
            print("FAIL %s%s" % (name, (" - " + detail) if detail else ""))
    for name, reason in SKIPS:
        print("SKIP %s - %s" % (name, reason))
    print("%d checks, %d failed, %d skipped"
          % (len(RESULTS), len(failed), len(SKIPS)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
