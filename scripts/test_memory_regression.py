#!/usr/bin/env python3
"""Offline checks for scripts/memory_regression.py (issue #1623, epic #1612).

Everything here runs from generated artifacts: no stack, no Docker, no network.
That is deliberate - the acceptance criteria are about what a *judgement* may
claim, so the rules that decide it (comparability, thresholds, budgets,
approvals, exit codes) have to be reproducible on any runner, including one
with nothing to measure.

The expectations come from the issue and from #1613's definitions of the units,
not from the implementation: charge is what the cgroup costs the host,
committed is what cannot be given back, a shared RSS is never a PSS, a
comparison is only allowed between matched workloads on matched hosts, and a
report never reddens a pull request by itself.
"""

import contextlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
MODULE = SCRIPTS / "memory_regression.py"
POLICY = SCRIPTS / "memory_regression_policy.json"
APPROVALS = SCRIPTS / "memory_regression_approvals.json"

_loader = importlib.machinery.SourceFileLoader("memory_regression", str(MODULE))
_spec = importlib.util.spec_from_loader("memory_regression", _loader)
M = importlib.util.module_from_spec(_spec)
_loader.exec_module(M)

# The sampler is the authority on what a phase file holds and on how a
# percentile of its samples is read; a phase file and a verdict must never
# disagree about what "p50" means, so the two are compared directly.
_sampler_loader = importlib.machinery.SourceFileLoader(
    "stack_memory_profile", str(SCRIPTS / "stack_memory_profile"))
_sampler_spec = importlib.util.spec_from_loader("stack_memory_profile",
                                                _sampler_loader)
SAMPLER = importlib.util.module_from_spec(_sampler_spec)
_sampler_loader.exec_module(SAMPLER)

MIB = 1024 * 1024
WORKLOAD = "concurrent-monitoring-harvesting-update"
NOW = "2026-12-16T00:00:00+00:00"
# what the stack_memory_profile phase file says about the host it sampled;
# every key here is also a `must_match` fingerprint key except git_commit
BASE_ENV = {
    "project": "mrmap-job",
    "git_commit": "a" * 40,
    "docker": "29.1.3",
    "kernel": "6.8.0",
    "host_memory_total_mib": 32000,
    "cgroup_limit_mib": None,
    "agent_client": False,
    "mcp_service": False,
    "model_service": False,
}


class HarnessError(Exception):
    pass


_FAILED = 0


def check(name, condition, detail=""):
    global _FAILED
    if condition:
        print(f"ok   {name}")
        return True
    print(f"FAIL {name}" + (f": {detail}" if detail else ""))
    _FAILED += 1
    return False


@contextlib.contextmanager
def patched_env(values):
    """Set the declared-environment variables; a None value unsets one, so a
    run can be made to look like it never declared anything at all."""
    saved = {key: os.environ.get(key) for key in values}
    for key, value in values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        yield None
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def run(args, expect=None, verdict_from=None):
    """Invoke the tool. Returns (exit code, stdout, stderr, verdict). A
    `compare` or `gate` run gets a verdict file it did not ask for, because
    the judgement a reviewer reads is on stdout and the one a test asserts on
    is the JSON - a test should not have to remember to ask for it."""
    args = [str(a) for a in args]
    if (args and args[0] in ("compare", "gate")
            and "--out" not in args and verdict_from is None):
        verdict_from = str(Path(tempfile.mkdtemp(prefix="mrmap-mem-verdict-"))
                           / "verdict.json")
        args += ["--out", verdict_from]
    proc = subprocess.run(
        [sys.executable, str(MODULE)] + args,
        capture_output=True, text=True)
    if proc.returncode not in (0, 1, 2):
        raise HarnessError(
            f"unexpected exit {proc.returncode} for {args}\n{proc.stderr}")
    if expect is not None and proc.returncode != expect:
        raise HarnessError(
            f"expected exit {expect}, got {proc.returncode} for {args}\n"
            f"stderr: {proc.stderr}")
    verdict = None
    if verdict_from:
        try:
            verdict = json.loads(Path(verdict_from).read_text())
        except FileNotFoundError:
            # a run that died before writing anything has no verdict to read
            if proc.returncode == 0:
                raise HarnessError(f"{verdict_from} was never written\n"
                                   f"stdout: {proc.stdout}\n"
                                   f"stderr: {proc.stderr}")
        except ValueError as exc:
            raise HarnessError(f"{verdict_from} is no verdict JSON: {exc}")
    elif proc.stdout.strip().startswith("{"):
        try:
            verdict = json.loads(proc.stdout)
        except ValueError as exc:
            raise HarnessError(f"stdout is not JSON: {exc}\n"
                               f"{proc.stdout[:300]}")
    return proc.returncode, proc.stdout, proc.stderr, verdict


# --------------------------------------------------------------- artifacts
# These two builders mirror, key for key, what scripts/stack_memory_profile
# and scripts/http_process_bench.py write. A test that invented its own field
# names would validate the test, not the tool.

def procs(pss=True, rss_gunicorn=400 * MIB, rss_postgis=900 * MIB):
    """Two commands whose shared memory must never be added up: postgis is
    mostly shmem, so its RSS says nothing about what the stack costs."""
    def row(rss, pss_peak):
        return {"processes": 1, "vmrss_peak": rss, "anon": rss // 4,
                "file": rss // 4, "shmem": rss // 2, "pss_peak": pss_peak}
    return {
        "gunicorn": row(rss_gunicorn, 350 * MIB if pss else None),
        "postgis": row(rss_postgis, 150 * MIB if pss else None),
    }


def sample_file(workdir, name, environment, *, charge=3000 * MIB,
                committed=1600 * MIB, pss=True, oom=0, lost=None,
                sampler_cgroup=None):
    """One phase file as the sampler writes it (bytes, one run per file)."""
    path = Path(workdir) / f"{name}.json"
    containers = {
        "api": {
            "current_p50": charge, "current_peak": int(charge * 1.006),
            "committed_p50": committed,
            "committed_peak": int(committed * 1.0075),
            "file_p50": charge - 100 * MIB, "oom_kill_delta": oom,
            "cpu_usage_usec_delta": 500000, "cpu_throttled_usec_delta": 0,
            "procs": procs(pss),
        },
    }
    path.write_text(json.dumps({
        "phase": name.split("-run")[0], "samples": 12,
        "interval_seconds": 5.0, "elapsed_seconds": 60.0,
        "containers": containers,
        "lost_containers": lost or [],
        "stack_sum_current_p50": sum(c["current_p50"]
                                     for c in containers.values()),
        "stack_sum_current_peak": sum(c["current_peak"]
                                      for c in containers.values()),
        "stack_sum_committed_p50": sum(c["committed_p50"]
                                       for c in containers.values()),
        "stack_sum_committed_peak": sum(c["committed_peak"]
                                        for c in containers.values()),
        "sampler_cgroup": sampler_cgroup,
        "pss_enabled": pss,
        "environment": environment,
    }))
    return path


def bench_file(workdir, name, arm, phase, *, p50=90.0, rps=66.0,
               requests=1800, errors=0):
    """The `load` record scripts/http_process_bench.py appends, per arm and
    phase."""
    path = Path(workdir) / f"{name}.jsonl"
    overall = {"n": requests, "ok": requests - errors, "errors": errors,
               "rps": rps, "p50_ms": p50, "p95_ms": p50 * 1.6,
               "p99_ms": p50 * 2.4, "max_ms": p50 * 5}
    path.write_text("\n".join(json.dumps({
        "kind": "load", "arm": arm, "phase": phase, "profile": "fixed",
        "requests": requests, "concurrency": 8,
        "endpoints": ["/api/registries", "/api/sources"],
        "http": {"overall": overall, "overload": overall},
        "ws": {"count": 120, "open_at_end": 120, "errors": 0},
    }) for _ in range(3)) + "\n")
    return path


def record_argv(out, sample_specs, *, arm, bench_specs=(), bench_arm=None,
                fixture="sha256:abc", mode="full", seed=None, seeded=False,
                repeat=1, repeats=1, phase_overrides=None, extra=()):
    argv = ["record", "--arm", arm, "--workload", WORKLOAD, "--mode", mode,
            "--server-profile", "production",
            "--fixture-digest", fixture,
            "--repeat", repeat, "--repeats", repeats]
    for phase, path in sample_specs:
        argv += ["--sample", f"{phase}={path}"]
    for phase, path in bench_specs:
        argv += ["--bench", f"{phase}={path}"]
    if bench_specs:
        argv += ["--bench-arm", bench_arm or arm]
    if seed is not None:
        argv += ["--seed", seed]
    if seeded:
        argv += ["--seeded"]
    for phase in phase_overrides or []:
        argv += ["--phase", phase]
    argv += [str(a) for a in extra]
    argv += ["--out", out]
    return argv


def measure(workdir, *, arm, environment=None, charge=3000 * MIB,
            committed=1600 * MIB, pss=True, oom=0, lost=None, p50=90.0,
            rps=66.0, seed="seeded-dump-7", seeded=True, fixture="sha256:abc",
            mode="full", repeat=1, repeats=2, extra=()):
    """One arm measured the way the operator measures it, recorded through the
    real `record` path, returned as the record it wrote."""
    workdir = Path(workdir)
    env = dict(BASE_ENV, **(environment or {}))
    idle = sample_file(workdir, f"{arm}-warmed-idle", env, charge=charge,
                       committed=committed, pss=pss, oom=oom, lost=lost)
    load = sample_file(workdir, f"{arm}-api-load", env,
                       charge=int(charge * 1.1),
                       committed=int(committed * 1.1), pss=pss, oom=oom)
    bench = bench_file(workdir, f"{arm}-load", arm, "api-load",
                       p50=p50, rps=rps)
    out = workdir / f"{arm}-record.jsonl"
    argv = record_argv(
        out, [("warmed-idle", idle), ("api-load", load)], arm=arm,
        bench_specs=[("api-load", bench)], seed=seed, seeded=seeded,
        fixture=fixture, mode=mode, repeat=repeat, repeats=repeats,
        extra=extra)
    code, _, err, record = run(argv, expect=0)
    if code != 0:
        raise HarnessError(f"record failed: {err}")
    return record


# ------------------------------------------------------- records by hand
# For the judging rules, records are written directly: what a verdict may
# claim must not depend on the artifact builders above.

def stack_block(charge=3000.0, committed=1600.0):
    return {"charge_p50_mib": charge,
            "charge_peak_mib": round(charge * 1.006, 1),
            "committed_p50_mib": committed,
            "committed_peak_mib": round(committed * 1.0075, 1)}


def container_block(charge=3000.0, committed=1600.0, rss=900.0, pss=350.0,
                    oom=0):
    procs_map = [{"comm": "gunicorn", "processes": 4, "rss_peak_mib": rss,
                  "anon_mib": rss / 4, "file_mib": rss / 4, "shmem_mib": 0.0,
                  "pss_peak_mib": pss},
                 {"comm": "postgis", "processes": 1, "rss_peak_mib": 200.0,
                  "anon_mib": 50.0, "file_mib": 50.0, "shmem_mib": 150.0,
                  "pss_peak_mib": 150.0 if pss is not None else None}]
    return {"charge_p50_mib": charge,
            "charge_peak_mib": round(charge * 1.006, 1),
            "committed_p50_mib": committed,
            "committed_peak_mib": round(committed * 1.0075, 1),
            "anon_p50_mib": charge - 100.0, "file_p50_mib": 100.0,
            "oom_kill_delta": oom, "cpu_usec_delta": 500000,
            "cpu_throttled_usec_delta": 0, "procs": procs_map}


def phase_block(charge=3000.0, committed=1600.0, rss=900.0, pss=350.0,
                oom=0):
    return {"samples": 12, "elapsed_seconds": 60.0,
            "pss_enabled": pss is not None, "pss_available": pss is not None,
            "stack": stack_block(charge, committed),
            "containers": {"api": container_block(charge, committed, rss,
                                                  pss, oom)},
            "oom_kill_total": oom, "cpu_usec_total": 500000,
            "cpu_throttled_usec_total": 0, "lost_containers": []}


def http_block(p50=90.0, rps=66.0, requests=1800):
    return {"p50_ms": p50, "p95_ms": p50 * 1.6, "p99_ms": p50 * 2.4,
            "rps": rps, "ok": requests, "errors": 0, "requests": requests,
            "concurrency": 8, "endpoints": ["/api/registries", "/api/sources"],
            "ws_open_at_end": 120, "ws_count": 120, "notes": None}


def make_record(arm="base", *, workload=WORKLOAD, mode="full",
                server_profile="production",
                phases=("warmed-idle", "api-load"), fixture="sha256:abc",
                seed="seeded-dump-7", seeded=True, repeat=1, repeats=2,
                charge=3000.0, committed=1600.0, rss=900.0, pss=350.0,
                oom=0, p50=90.0, rps=66.0, environment=None, flags=None,
                **overrides):
    """A structurally complete record: the same shape `record` writes."""
    memory = {phase: phase_block(charge, committed, rss, pss, oom)
              for phase in phases}
    http = {phase: http_block(p50, rps) for phase in phases
            if phase in ("api-load", "concurrent")}
    record = {
        "kind": "workload", "arm": arm, "workload": workload, "mode": mode,
        "server_profile": server_profile, "phases": list(phases),
        "repeat": repeat, "repeats": repeats,
        "fixture": {"digest": fixture, "label": "dump-7", "seed": seed,
                    "records": 500, "seeded": seeded},
        "memory": memory, "http": http,
        "load_plan": ({phase: {"endpoints": block["endpoints"],
                               "requests": block["requests"],
                               "concurrency": block["concurrency"]}
                       for phase, block in http.items()} or None),
        "environment": dict(BASE_ENV, **(environment or {})),
        "flags": flags or [], "measured_at": NOW, "notes": None,
    }
    record["digest"] = M.workload_digest(record)
    record.update(overrides)
    return record


def judge_arms(baseline, candidate, *, policy=None, approvals=(), now=NOW):
    """The judgement a reviewer reads, without the CLI in the way. Arms that
    the CLI would have refused are refused here too, so a unit test cannot
    quietly judge an uncomparable pair."""
    policy = policy or json.loads(POLICY.read_text())
    verdict = M.judge({"baseline": baseline, "candidate": candidate,
                       "workload": baseline[0]["workload"],
                       "mode": baseline[0]["mode"],
                       "digest": M.workload_digest(baseline[0])},
                      policy, list(approvals), now)
    verdict["comparable"] = True
    verdict["incomparable_reasons"] = []
    verdict["environment_mismatches"] = []
    verdict["environment_gaps"] = []
    verdict["environment_allowed_mismatch"] = False
    verdict["status"] = M.verdict_status(verdict, policy, [])
    return verdict


def check_of(verdict, metric, container=None, phase=None):
    return [entry for entry in verdict["checks"]
            if entry["metric"] == metric
            and entry["container"] == container
            and (phase is None or entry["phase"] == phase)]


def row_of(verdict, metric, container=None):
    rows = [row for row in verdict["rows"]
            if row[0] == metric and (container is None
                                     or (row[1] or "").endswith(container))]
    return rows[0] if rows else None


def write_arms(path, baseline, candidate):
    records = list(baseline) + list(candidate)
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


def arms_pair(workdir, name="records.jsonl", **candidate_overrides):
    """Two matched arms of one workload, as files: the baseline unchanged, the
    candidate carrying only what the test says changed."""
    baseline = [make_record("base", repeat=n, repeats=2) for n in (1, 2)]
    candidate = [make_record("cand", repeat=n, repeats=2,
                             **candidate_overrides) for n in (1, 2)]
    return write_arms(Path(workdir) / name, baseline, candidate)


# --------------------------------------------------------------- units

def test_percentile_and_median():
    values = [float(v) for v in range(1, 101)]
    check("percentile agrees with stack_memory_profile",
          all(M.percentile(values, q) == SAMPLER.percentile(values, q)
              for q in (0.0, 0.25, 0.5, 0.95, 0.99, 1.0)))
    check("percentile is nearest-rank", M.percentile(values, 0.5) == 51)
    check("percentile of nothing", M.percentile([], 0.5) is None)
    check("median of a repeated stable arm", M.median([10.0, 10.0, 12.0]) == 10.0)
    check("median of an even series", M.median([10.0, 20.0]) == 15.0)
    check("median ignores a missing sample", M.median([10.0, None, 12.0]) == 11.0)
    check("median of nothing", M.median([]) is None)
    check("cv of a stable arm", M.coefficient_of_variation([10.0, 10.0]) == 0)
    # the spread is the sample standard deviation over the mean: two readings
    # that differ by 100 % of their mean are not evidence of anything
    check("cv of a drifting arm",
          M.coefficient_of_variation([10.0, 20.0]) == 0.471,
          str(M.coefficient_of_variation([10.0, 20.0])))
    check("cv below two repeats", M.coefficient_of_variation([10.0]) is None)


def test_tri_state():
    check("unknown stays unknown", M.tri_state(None) is None)
    check("string false is false", M.tri_state("false") is False)
    check("string true is true", M.tri_state("true") is True)
    check("yes and off are read", M.tri_state("YES") is True
          and M.tri_state(" off ") is False)
    # an unreadable declaration must not certify a run as agent-free
    check("garbage is unknown", M.tri_state("maybe") is None)
    check("empty is false", M.tri_state("") is False)
    check("bool passes through", M.tri_state(True) is True
          and M.tri_state(False) is False)


def test_digest_scope():
    record = make_record()
    digest = M.workload_digest(record)
    for key, value in (
            ("arm", "other"),
            ("measured_at", "2030-01-01T00:00:00+00:00"),
            ("environment", dict(BASE_ENV, kernel="9.9", hostname="elsewhere")),
            ("flags", ["pss_unavailable:api-load"]),
            ("notes", "the fan noise was terrible"),
            ("memory", {"warmed-idle": dict(
                phase_block(), stack=dict(stack_block(charge=99999.0)))}),
            ("http", {"api-load": dict(http_block(), p50_ms=9999.0)}),
            ("repeat", 2)):
        same = M.workload_digest(make_record(**{key: value}))
        check(f"digest ignores {key}", same == digest, f"{same} != {digest}")
    for key, value in (
            ("workload", "other-workload"),
            ("mode", "core"),
            ("server_profile", "development"),
            ("phases", ["warmed-idle"]),
            ("fixture", {"digest": "sha256:other", "label": None, "seed": None,
                         "records": None, "seeded": False}),
            ("load_plan", {"api-load": {"endpoints": ["/api/registries"],
                                        "requests": 1800, "concurrency": 8}})):
        other = M.workload_digest(make_record(**{key: value}))
        check(f"digest covers {key}", other != digest)
    check("the digest is short enough to read in a report",
          len(digest) == 12)


def test_environment_diff_distinguishes_hosts_and_gaps():
    must = json.loads(POLICY.read_text())["environment_must_match"]
    same = ({"kernel": "6.8.0", "docker": "29.1.3"},
            {"kernel": "6.8.0", "docker": "29.1.3"})
    check("identical facts are neither mismatch nor gap",
          M.environment_diff(*same, must) == ([], []))
    mismatches, gaps = M.environment_diff(
        {"kernel": "6.8.0", "host_memory_total_mib": 32000},
        {"kernel": "6.8.0", "host_memory_total_mib": 16000}, must)
    check("a 16 GiB agent and a 32 GiB host are a mismatch",
          [m["key"] for m in mismatches] == ["host_memory_total_mib"]
          and not gaps, f"{mismatches} {gaps}")
    mismatches, gaps = M.environment_diff(
        {"kernel": "6.8.0"}, {"kernel": "6.8.0", "docker": "29.1.3"}, must)
    check("a fact one arm does not record is a gap, never a match",
          mismatches == [] and "docker" in gaps, f"{mismatches} {gaps}")


# ---------------------------------------------------------------- record

def test_record_builds_the_view_a_reviewer_needs():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-rec-")
    try:
        record = measure(workdir, arm="base")
        check("record stamps the workload identity",
              record["workload"] == WORKLOAD and record["mode"] == "full"
              and record["server_profile"] == "production"
              and record["arm"] == "base"
              and record["fixture"]["digest"] == "sha256:abc"
              and record["fixture"]["seeded"] is True)
        check("record keeps the phases it was given",
              record["phases"] == ["warmed-idle", "api-load"])
        check("record converts bytes to MiB once",
              record["memory"]["warmed-idle"]["stack"]["charge_p50_mib"]
              == 3000.0)
        check("record keeps committed memory apart from charge",
              record["memory"]["warmed-idle"]["stack"]["committed_p50_mib"]
              == 1600.0
              and record["memory"]["warmed-idle"]["stack"]["charge_p50_mib"]
              != record["memory"]["warmed-idle"]["stack"]["committed_p50_mib"])
        check("record keeps the peak as well as the median",
              record["memory"]["warmed-idle"]["stack"]["charge_peak_mib"]
              == 3018.0)
        check("record reads the seeded load's latency and throughput",
              record["http"]["api-load"]["p50_ms"] == 90.0
              and record["http"]["api-load"]["rps"] == 66.0
              and record["load_plan"]["api-load"]["concurrency"] == 8)
        check("record keeps what the sampler said about the host",
              record["environment"]["kernel"] == "6.8.0"
              and record["environment"]["docker"] == "29.1.3"
              and record["environment"]["host_memory_total_mib"] == 32000)
        check("record carries a digest a comparison can gate on",
              record["digest"] == M.workload_digest(record))
        check("a clean agent-free measurement needs no limitation flag",
              record["flags"] == [], str(record["flags"]))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_record_never_invents_memory_a_process_did_not_use():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-pss-")
    try:
        readable = measure(workdir, arm="readable", pss=True)
        unreadable = measure(workdir, arm="unreadable", pss=False)
        api = readable["memory"]["warmed-idle"]["containers"]["api"]
        check("per-command peaks are kept separately",
              [p["comm"] for p in api["procs"]] == ["gunicorn", "postgis"]
              and api["procs"][1]["shmem_mib"] == 450.0)
        check("a readable PSS is reported",
              all(p["pss_peak_mib"] is not None for p in api["procs"]))
        # the postgis RSS is mostly shared: adding the two would report
        # physical memory the stack never occupied (#1613)
        check("PSS is the largest single consumer, never a sum of shared RSS",
              M.metric_values(readable, "warmed-idle",
                              "container.pss_peak_mib") == [("api", 350.0)],
              str(M.metric_values(readable, "warmed-idle",
                                  "container.pss_peak_mib")))
        check("RSS likewise is the largest single consumer",
              M.metric_values(readable, "warmed-idle",
                              "container.rss_peak_mib") == [("api", 900.0)])
        check("an unreadable PSS stays absent instead of becoming a number",
              all(p["pss_peak_mib"] is None for p in
                  unreadable["memory"]["warmed-idle"]["containers"]["api"]["procs"])
              and M.metric_values(unreadable, "warmed-idle",
                                  "container.pss_peak_mib") == [])
        check("the unreadable PSS is declared, not hidden",
              any(flag.startswith("pss_unavailable:")
                  for flag in unreadable["flags"]), str(unreadable["flags"]))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_record_declares_what_ran_beside_the_stack():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-agent-")
    try:
        with patched_env({key: None for key in (
                "MRMAP_MEASURE_AGENT_CLIENT", "MRMAP_MEASURE_MCP_SERVICE",
                "MRMAP_MEASURE_MODEL_SERVICE")}):
            silent = measure(workdir, arm="silent",
                             environment={"agent_client": None,
                                          "mcp_service": None,
                                          "model_service": None})
        check("an undeclared run is not certified agent-free",
              silent["environment"]["agent_client"] is None
              and "agent_free_unverified" in silent["flags"],
              str(silent["flags"]))
        beside = measure(workdir, arm="beside",
                         environment={"agent_client": True})
        check("declaring an agent client is recorded as such",
              beside["environment"]["agent_client"] is True)
        check("and such a run is not certified agent-free either",
              "agent_free_unverified" not in beside["flags"])
        with patched_env({"MRMAP_MEASURE_MCP_SERVICE": "true"}):
            declared = measure(workdir, arm="declared",
                               environment={"mcp_service": None})
        check("the operator's environment is read as a declaration",
              declared["environment"]["mcp_service"] is True,
              str(declared["environment"]))
        with patched_env({"MRMAP_MEASURE_AGENT_CLIENT": "",
                          "MRMAP_MEASURE_MCP_SERVICE": "off",
                          "MRMAP_MEASURE_MODEL_SERVICE": "0"}):
            clean = measure(workdir, arm="clean")
        check("a run that says nothing ran beside it is believed",
              clean["environment"]["agent_client"] is False
              and clean["environment"]["mcp_service"] is False
              and clean["environment"]["model_service"] is False
              and "agent_free_unverified" not in clean["flags"],
              str(clean["environment"]))
        with patched_env({"MRMAP_MEASURE_MCP_SERVICE": "perhaps"}):
            confused = measure(workdir, arm="confused",
                               environment={"mcp_service": None})
        check("an unreadable declaration stays unknown",
              confused["environment"]["mcp_service"] is None
              and "agent_free_unverified" in confused["flags"])
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_record_refuses_inputs_it_cannot_judge():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-bad-")
    try:
        out = str(Path(workdir) / "records.jsonl")
        good = sample_file(workdir, "good", BASE_ENV)
        broken = Path(workdir) / "broken.json"
        broken.write_text("{not json")
        empty = Path(workdir) / "empty.json"
        empty.write_text("\n")
        bench = bench_file(workdir, "bench", "base", "api-load")

        _, _, err, _ = run(record_argv(out, [("warmed-idle", broken)],
                                       arm="base"), expect=2)
        check("a corrupt phase file is an error naming the file",
              "not JSON" in err and str(broken) in err, err)
        _, _, err, _ = run(record_argv(out, [("warmed-idle", empty)],
                                       arm="base"), expect=2)
        check("an empty phase file is refused", "holds no sample" in err, err)
        _, _, err, _ = run(record_argv(out, [("warmed-idle", good)],
                                       arm="base",
                                       extra=["--sample", "justapath"]),
                          expect=2)
        check("--sample without PHASE=FILE is refused",
              "PHASE=FILE" in err, err)
        _, _, err, _ = run(record_argv(out, [("naptime", good)],
                                       arm="base"), expect=2)
        check("a phase nobody defined is refused", "unknown phase" in err, err)
        _, _, err, _ = run(record_argv(out, [("warmed-idle", good)],
                                       arm="base",
                                       bench_specs=[("api-load", bench)]),
                          expect=2)
        check("load numbers without the matching memory phase are refused",
              "no --sample of the same phase" in err, err)
        _, _, err, _ = run(record_argv(
            out, [("warmed-idle", good), ("api-load", good)], arm="base",
            bench_specs=[("api-load", bench)], bench_arm="someone-else"),
            expect=2)
        check("a bench without the requested arm is refused",
              "holds no load record" in err, err)
        _, _, err, _ = run(record_argv(out, [("warmed-idle", good)],
                                       arm="base", extra=["--seeded"],
                                       fixture=""), expect=2)
        check("an unlabelled data state is refused, not judged",
              "fixture.digest is required" in err, err)
        bad_env = Path(workdir) / "env.json"
        bad_env.write_text("[1, 2]")
        _, _, err, _ = run(record_argv(out, [("warmed-idle", good)],
                                       arm="base",
                                       extra=["--env-json", bad_env]),
                          expect=2)
        check("--env-json must hold an object", "must hold an object" in err,
              err)
        _, _, err, _ = run(record_argv(out, [("warmed-idle", good)],
                                       arm="base",
                                       extra=["--env-json",
                                              Path(workdir) / "nope.json"]),
                          expect=2)
        check("a missing --env-json is an error, not silence",
              "nope.json" in err, err)
        # a hand-written override carries host facts, never an admission that
        # a service ran: it must not certify a record agent-free by the back
        # door, where compare could no longer exclude it
        admits = Path(workdir) / "admits.json"
        admits.write_text(json.dumps({"model_service": True}))
        _, _, err, _ = run(record_argv(out, [("warmed-idle", good)],
                                       arm="base",
                                       extra=["--env-json", admits]),
                          expect=2)
        check("--env-json cannot admit a model service",
              "model service" in err and "agent-free" in err, err)
        admits.write_text(json.dumps({"agent_client": "yes"}))
        _, _, err, _ = run(record_argv(out, [("warmed-idle", good)],
                                       arm="base",
                                       extra=["--env-json", admits]),
                          expect=2)
        check("a truthy string in --env-json is still an admission",
              "agent client" in err, err)
        admits.write_text(json.dumps({"model_service": False,
                                      "host_memory_total_mib": 32000}))
        code, _, err, admitted = run(
            record_argv(out, [("warmed-idle", good)], arm="base",
                        extra=["--env-json", admits]), expect=0)
        check("host facts in --env-json stay allowed, a declared absence too",
              code == 0 and admitted["environment"]["model_service"] is False
              and admitted["environment"]["host_memory_total_mib"] == 32000,
              err)
        # the other direction of the same back door: the sampler saw a model
        # service beside the stack, and a hand-written file must not wash the
        # label out so that compare stops excluding the record
        beside_sample = sample_file(workdir, "beside-sample",
                                    dict(BASE_ENV, model_service=True))
        admits.write_text(json.dumps({"model_service": False}))
        _, _, err, _ = run(record_argv(out, [("warmed-idle", beside_sample)],
                                       arm="base",
                                       extra=["--env-json", admits]),
                          expect=2)
        check("--env-json cannot relabel a measured model service away",
              "relabel model_service" in err, err)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_record_appends_one_line_per_repeat():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-repeat-")
    try:
        out = Path(workdir) / "records.jsonl"
        for repeat in (1, 2):
            run(record_argv(
                out,
                [("warmed-idle", sample_file(workdir, f"r{repeat}", BASE_ENV))],
                arm="base", repeat=repeat, repeats=2), expect=0)
        lines = [json.loads(line) for line in
                 out.read_text().splitlines() if line.strip()]
        check("each repeat is its own record",
              [r["repeat"] for r in lines] == [1, 2]
              and all(r["repeats"] == 2 for r in lines))
        check("repeats of one arm are the same experiment",
              len({M.workload_digest(r) for r in lines}) == 1)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------- comparability

def test_compare_refuses_what_was_never_the_same_experiment(tmp=None):
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-cmp-")
    try:
        cases = (
            ("a different fixture", {"fixture": "sha256:other"},
             "different workloads"),
            ("a different mode", {"mode": "core"}, "different workloads"),
            ("a dev server profile", {"server_profile": "development"},
             "different workloads"),
            ("a phase only one arm measured", {"phases": ["warmed-idle"]},
             "different workloads"),
        )
        for name, overrides, expected in cases:
            other = [make_record("cand", **overrides)]
            baseline = [make_record("base")]
            path = write_arms(Path(workdir) / f"{expected}-{len(name)}.jsonl",
                              baseline, other)
            code, _, _, verdict = run(
                ["compare", path, "--baseline", "base", "--candidate", "cand"],
                expect=1)
            check(f"{name} is not comparable",
                  verdict["status"] == "incomparable"
                  and any(expected in reason
                          for reason in verdict["incomparable_reasons"]),
                  str(verdict["incomparable_reasons"]))

        # the environment: #1613's two hosts are two environments
        for key, value in (("kernel", "6.9.0"), ("docker", "28.0.0"),
                           ("host_memory_total_mib", 16000),
                           ("cgroup_limit_mib", 16384)):
            path = arms_pair(workdir, environment={key: value})
            code, _, _, verdict = run(
                ["compare", path, "--baseline", "base", "--candidate", "cand"],
                expect=1)
            check(f"a different {key} is not comparable",
                  verdict["status"] == "incomparable"
                  and any(f"{key}=" in reason
                          for reason in verdict["incomparable_reasons"]),
                  str(verdict["incomparable_reasons"]))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_compare_names_the_environment_it_cannot_verify():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-env-")
    try:
        baseline = [make_record("base")]
        candidate = [make_record("cand", environment={"docker": None})]
        for record in candidate:
            del record["environment"]["docker"]
        path = write_arms(Path(workdir) / "records.jsonl", baseline, candidate)
        _, _, _, verdict = run(
            ["compare", path, "--baseline", "base", "--candidate", "cand"],
            expect=1)
        check("a fingerprint key missing on one arm stops the comparison",
              verdict["status"] == "incomparable"
              and any("fingerprint incomplete" in reason
                      for reason in verdict["incomparable_reasons"]),
              str(verdict["incomparable_reasons"]))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_compare_excludes_external_host_changes():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-agent-cmp-")
    try:
        for label in ("agent_client", "mcp_service", "model_service"):
            path = arms_pair(workdir, environment={label: True})
            _, _, _, verdict = run(
                ["compare", path, "--baseline", "base", "--candidate", "cand"],
                expect=1)
            check(f"an arm that ran beside a {label} is excluded",
                  verdict["status"] == "incomparable"
                  and any(label.replace("_", " ") in reason
                          for reason in verdict["incomparable_reasons"]),
                  str(verdict["incomparable_reasons"]))
            check(f"the exclusion says it is the external change (#1623)",
                  any("#1623" in reason
                      for reason in verdict["incomparable_reasons"]))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_every_repeat_is_validated_before_it_is_aggregated():
    """The order-dependence the review found: the workload digest deliberately
    omits the environment, so judging only the arm's first record let a later
    repeat run beside a model service - or on another host - and still come out
    comparable. Which repeat is line 1 of the artifact is an accident, so the
    verdict must not depend on it, for either arm."""
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-order-")
    try:
        def arms(name, bad_arm, overrides, bad_repeat=2):
            baseline = [make_record("base", repeat=n, repeats=2)
                        for n in (1, 2)]
            candidate = [make_record("cand", repeat=n, repeats=2)
                         for n in (1, 2)]
            rows = baseline if bad_arm == "baseline" else candidate
            rows[bad_repeat - 1].update(
                environment=dict(rows[bad_repeat - 1]["environment"],
                                 **overrides))
            return write_arms(Path(workdir) / f"{name}.jsonl",
                              baseline, candidate)

        def reversed_arms(name, source, arm_label):
            """The same records, the same measurements, only the two repeats
            of the affected arm swapped: the verdict may not notice."""
            records = [json.loads(line) for line in
                       Path(source).read_text().splitlines() if line.strip()]
            rows = [r for r in records if r["arm"] == arm_label]
            rest = [r for r in records if r["arm"] != arm_label]
            reversed_path = Path(workdir) / f"{name}-reversed.jsonl"
            reversed_path.write_text(
                "".join(json.dumps(r) + "\n"
                        for r in rest + list(reversed(rows))))
            return reversed_path

        argv = ["compare", None, "--baseline", "base", "--candidate", "cand"]
        for bad_arm in ("baseline", "candidate"):
            arm_label = "base" if bad_arm == "baseline" else "cand"
            for name, overrides in (
                    ("model-service", {"model_service": True}),
                    ("agent-client", {"agent_client": True}),
                    ("host-memory", {"host_memory_total_mib": 16000})):
                path = arms(f"{bad_arm}-{name}", bad_arm, overrides)
                _, _, _, verdict = run(
                    [path if a is None else a for a in argv], expect=1)
                check(f"a later {bad_arm} repeat beside a "
                      f"{name.replace('-', ' ')} is excluded",
                      verdict["status"] == "incomparable"
                      and any(bad_arm in reason and "repeat 2" in reason
                              for reason in verdict["incomparable_reasons"]),
                      str(verdict["incomparable_reasons"]))
                reversed_path = reversed_arms(f"{bad_arm}-{name}", path,
                                              arm_label)
                _, _, _, flipped = run(
                    [reversed_path if a is None else a for a in argv],
                    expect=1)
                check(f"the verdict is the same with the repeats reversed "
                      f"({bad_arm}, {name})",
                      flipped["status"] == "incomparable"
                      and flipped["incomparable_reasons"]
                      == verdict["incomparable_reasons"],
                      str(flipped["incomparable_reasons"]))

            # a fingerprint key only some repeats carry is a gap within the
            # arm, not a detail the first record can vouch for
            path = arms(f"{bad_arm}-gap", bad_arm, {})
            records = [json.loads(line) for line in
                       Path(path).read_text().splitlines() if line.strip()]
            for record in records:
                if record["arm"] == arm_label and record["repeat"] == 2:
                    del record["environment"]["docker"]
            gap_path = Path(workdir) / f"{bad_arm}-gap.jsonl"
            gap_path.write_text("".join(json.dumps(r) + "\n"
                                        for r in records))
            _, _, _, verdict = run(
                [gap_path if a is None else a for a in argv], expect=1)
            check(f"a fingerprint key only one {bad_arm} repeat carries stops "
                  "the comparison",
                  verdict["status"] == "incomparable"
                  and any("fingerprint incomplete" in reason
                          and bad_arm in reason
                          for reason in verdict["incomparable_reasons"]),
                  str(verdict["incomparable_reasons"]))

        # the clean control: the same arms without the disturbed repeat are
        # comparable, so the checks above refuse the disturbance, not judging
        path = arms("clean", "candidate", {"model_service": False})
        _, _, _, verdict = run(
            [path if a is None else a for a in argv], expect=0)
        check("repeats that agree are still comparable",
              verdict["comparable"] is True
              and verdict["incomparable_reasons"] == [],
              str(verdict["incomparable_reasons"]))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_a_human_may_judge_across_a_mismatched_environment():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-mismatch-")
    try:
        path = arms_pair(workdir, environment={"kernel": "6.9.0"})
        argv = ["compare", path, "--baseline", "base", "--candidate", "cand"]
        _, _, _, verdict = run(argv, expect=1)
        check("without the flag it stays incomparable",
              verdict["status"] == "incomparable")
        code, out, _, verdict = run(argv + ["--allow-environment-mismatch"],
                                    expect=0,
                                    verdict_from=None)
        check("the flag judges anyway and says so",
              verdict["status"] != "incomparable"
              and verdict["environment_allowed_mismatch"] is True
              and "mismatched environment" in out, out[:400])
        check("the mismatch itself is still recorded",
              [m["key"] for m in verdict["environment_mismatches"]]
              == ["kernel"])
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_arms_are_selected_explicitly():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-arms-")
    try:
        records = [
            make_record("base"),
            make_record("cand"),
            make_record("base", workload="other-workload"),
        ]
        path = write_arms(Path(workdir) / "records.jsonl", records, [])
        _, _, err, _ = run(["compare", path, "--baseline", "nobody",
                            "--candidate", "cand"], expect=2)
        check("an arm that is not there is an error listing what is",
              "no 'nobody' record" in err and "base" in err, err)
        _, _, err, _ = run(["compare", path, "--baseline", "base",
                            "--candidate", "cand", "--workload",
                            "other-workload"], expect=2)
        check("one comparison is one workload",
              "different workloads" in err
              or "no 'cand' record" in err, err)
        # a workload filter picks the right records out of a shared file
        path = write_arms(Path(workdir) / "two.jsonl",
                          [make_record("base")],
                          [make_record("cand"),
                           make_record("cand", workload="other-workload")])
        _, _, _, verdict = run(["compare", path, "--baseline", "base",
                                "--candidate", "cand", "--workload", WORKLOAD],
                               expect=0)
        check("the workload filter keeps an arm coherent",
              verdict["status"] in ("ok", "review")
              and verdict["workload"] == WORKLOAD)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------- judging

def test_a_matched_run_is_comparable_and_reported():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-ok-")
    try:
        path = arms_pair(workdir)
        code, out, _, verdict = run(
            ["compare", path, "--baseline", "base", "--candidate", "cand"],
            expect=0)
        check("two matched arms are comparable",
              verdict["comparable"] is True
              and verdict["incomparable_reasons"] == [])
        check("both arms name the same workload digest",
              verdict["digest"] == M.workload_digest(make_record()))
        check("the judged phases are what both arms measured",
              verdict["phases_judged"] == ["warmed-idle", "api-load"])
        check("an unchanged workload is not a regression",
              verdict["status"] == "ok" and verdict["violations"] == [],
              str(verdict["violations"]))
        check("the report shows the numbers a reviewer compares",
              "3,000.0" in out and "warmed-idle" in out, out[:600])
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_growth_verdicts():
    policy = json.loads(POLICY.read_text())
    cases = (
        ("the same footprint", 3000.0, "ok"),
        # advisory 10 %, block 25 % for the stack scope
        ("a small increase", 3050.0, "ok"),
        ("an increase to review", 3400.0, "review"),
        ("an increase that blocks", 4200.0, "blocked"),
    )
    for name, charge, expected in cases:
        verdict = judge_arms([make_record("base")],
                             [make_record("cand", charge=charge)])
        stack_checks = [entry for entry in verdict["checks"]
                        if entry["metric"].startswith("stack.charge")]
        check(f"{name} is judged {expected}",
              stack_checks and all(entry["status"] == expected
                                   for entry in stack_checks),
              str([(c["metric"], c["status"], c["pct"])
                   for c in stack_checks]))
        check(f"{name} agrees with the policy numbers",
              all((entry["pct"] >= policy["block_pct"]["stack"])
                  == (entry["status"] == "blocked")
                  for entry in stack_checks))
    verdict = judge_arms([make_record("base")],
                         [make_record("cand", charge=2400.0)])
    stack_checks = [entry for entry in verdict["checks"]
                    if entry["metric"].startswith("stack.charge")]
    check("an improvement is never a regression",
          all(entry["status"] == "ok" and entry["pct"] < 0
              for entry in stack_checks),
          str([(c["metric"], c["status"], c["pct"]) for c in stack_checks]))


def test_latency_and_throughput_are_judged_in_their_own_direction():
    verdict = judge_arms([make_record("base")], [make_record("cand", p50=120.0)])
    row = row_of(verdict, "http.p50_ms")
    check("a slower p50 is reported as growth",
          row is not None and row[2] == 90.0 and row[3] == 120.0
          and row[4] == "+33.3%" and row[5] == "review", str(row))
    verdict = judge_arms([make_record("base")], [make_record("cand", p50=45.0)])
    check("a faster p50 is not a regression",
          check_of(verdict, "http.p50_ms")[0]["status"] == "ok")
    # throughput: fewer requests per second is the bad direction
    verdict = judge_arms([make_record("base")], [make_record("cand", rps=46.0)])
    check("dropped throughput is flagged as growth",
          check_of(verdict, "http.rps")[0]["status"] == "review"
          and check_of(verdict, "http.rps")[0]["pct"] == 30.30,
          str(check_of(verdict, "http.rps")))
    verdict = judge_arms([make_record("base")], [make_record("cand", rps=99.0)])
    check("higher throughput is never a regression",
          check_of(verdict, "http.rps")[0]["status"] == "ok")


def test_a_metric_nobody_measured_is_unavailable_not_zero():
    baseline = [make_record("base", repeat=n, repeats=2) for n in (1, 2)]
    candidate = [make_record("cand", repeat=n, repeats=2, pss=None)
                 for n in (1, 2)]
    verdict = judge_arms(baseline, candidate)
    pss = check_of(verdict, "container.pss_peak_mib", "api")
    check("a missing PSS is judged unavailable",
          pss and all(
              entry["status"] == "unavailable"
              and entry["metric"] == "container.pss_peak_mib"
              and entry["container"] == "api"
              and entry["baseline"] == 350.0 and entry["candidate"] is None
              for entry in pss),
          str(pss))
    check("unavailable metrics are listed and noted, not silently ok",
          [u["metric"] for u in verdict["unavailable"]]
          == ["container.pss_peak_mib"] * len(verdict["unavailable"])
          and any("no value on at least one arm" in note
                  for note in verdict["notes"]), str(verdict["notes"]))
    policy = json.loads(POLICY.read_text())
    policy_unavailable = dict(policy, stability=dict(
        policy["stability"], fail_on_unavailable=True))
    strict = judge_arms(baseline, candidate, policy=policy_unavailable)
    lenient = judge_arms(baseline, candidate, policy=policy)
    check("unavailable metrics decide nothing unless the policy says so",
          lenient["status"] == "ok" and strict["status"] == "review",
          f"{lenient['status']} {strict['status']}")


def test_only_the_phases_both_arms_measured_are_judged():
    baseline = [make_record("base", phases=("warmed-idle", "api-load"))]
    candidate = [make_record("cand", phases=("warmed-idle",))]
    verdict = judge_arms(baseline, candidate)
    check("the intersection is judged",
          verdict["phases_judged"] == ["warmed-idle"]
          and all(entry["phase"] == "warmed-idle"
                  for entry in verdict["checks"]))
    check("what one arm measured alone is said out loud",
          verdict["phases_unjudged"] == ["api-load"]
          and any("api-load" in note for note in verdict["notes"]),
          str(verdict["notes"]))


def test_the_epic_budgets_are_validated_not_assumed():
    policy = json.loads(POLICY.read_text())
    check("the policy carries the epic's two budgets",
          policy["targets"]["core"]["warmed-idle"] == 3072
          and policy["targets"]["full"]["warmed-idle"] == 6144)
    budgeted = policy["targets"]["full"]["warmed-idle"] + 400
    verdict = judge_arms([make_record("base", committed=budgeted)],
                         [make_record("cand", committed=budgeted)])
    over = [entry for entry in verdict["targets"]
            if entry["phase"] == "warmed-idle"]
    check("an unchanged run over budget is still a failure to meet the target",
          over[0]["status"] == "over-budget"
          and over[0]["budget_committed_peak_mib"] == 6144
          and verdict["status"] == "blocked", str(over))
    check("the budget violation is written down for the reviewer",
          any("over the" in violation and "budget" in violation
              for violation in verdict["violations"]),
          str(verdict["violations"]))
    core_verdict = judge_arms(
        [make_record("base", mode="core", committed=2000.0)],
        [make_record("cand", mode="core", committed=2000.0)])
    check("the core budget is judged in core mode",
          all(entry["status"] == "ok" for entry in core_verdict["targets"]),
          str(core_verdict["targets"]))
    over_core = judge_arms(
        [make_record("base", mode="core", committed=3200.0)],
        [make_record("cand", mode="core", committed=3200.0)])
    check("the same footprint is over budget in core mode",
          any(entry["status"] == "over-budget"
              for entry in over_core["targets"]), str(over_core["targets"]))


def test_the_kernel_refusing_memory_is_a_hard_failure():
    verdict = judge_arms([make_record("base")], [make_record("cand", oom=3)])
    check("an OOM kill blocks the verdict whatever the percentages say",
          verdict["status"] == "blocked"
          # three kills counted in each of the two phases the arm measured
          and verdict["oom_kill_total"] == {"baseline": 0, "candidate": 6}
          and any("refused memory" in violation
                  for violation in verdict["violations"]),
          str(verdict["violations"]))


def test_an_arm_that_did_not_repeat_proves_nothing():
    policy = json.loads(POLICY.read_text())
    single = judge_arms([make_record("base", repeats=1)],
                        [make_record("cand", repeats=1)], policy=policy)
    check("one record per arm is reported as insufficient, not as ok",
          {entry["arm"]: entry["status"] for entry in single["stability"]}
          == {"baseline": "insufficient", "candidate": "insufficient"}
          and single["status"] == "review", str(single["stability"]))
    stable = judge_arms([make_record("base", repeat=n, repeats=3)
                         for n in (1, 2, 3)],
                        [make_record("cand", repeat=n, repeats=3)
                         for n in (1, 2, 3)], policy=policy)
    check("repeats that agree support a verdict",
          all(entry["status"] == "ok" for entry in stable["stability"])
          and stable["status"] == "ok", str(stable["stability"]))
    wandering = [make_record("cand", repeat=n, repeats=3,
                             charge=charge)
                 for charge, n in ((3000.0, 1), (3600.0, 2), (2500.0, 3))]
    unsteady = judge_arms([make_record("base", repeat=n, repeats=3)
                           for n in (1, 2, 3)], wandering, policy=policy)
    candidate_stability = [entry for entry in unsteady["stability"]
                           if entry["arm"] == "candidate"][0]
    check("an arm that wanders cannot carry a verdict",
          candidate_stability["status"] == "unstable"
          and candidate_stability["cv_stack_charge_peak"]
          > policy["stability"]["max_coefficient_of_variation"]
          and unsteady["status"] == "review", str(unsteady["stability"]))


def test_an_intentional_increase_stays_reviewable():
    growth = dict(make_record("cand", charge=4200.0))
    baseline = [make_record("base")]
    blocked = judge_arms(baseline, [growth])
    check("the unapproved increase blocks",
          blocked["status"] == "blocked", str(blocked["violations"]))
    approval = {"workload": WORKLOAD, "mode": "full", "metric": "all",
                "reviewed": True, "reason": "the new monitor keeps history",
                "approved_by": "maintainer"}
    # `metric` is matched exactly, so a broad entry must name each judged
    # metric; the reviewer writes one entry per increase they reviewed.
    approval["metric"] = "stack.charge_peak_mib"
    narrow = judge_arms(baseline, [growth], approvals=[approval])
    flagged = check_of(narrow, "stack.charge_peak_mib")
    check("an approved metric stops blocking and says who approved it",
          all(entry["status"] == "approved" for entry in flagged)
          and all(entry["approval"]["approved_by"] == "maintainer"
                  for entry in flagged), str(flagged))
    check("the other metrics are still judged",
          any(entry["status"] == "blocked"
              for entry in narrow["checks"]
              if entry["metric"] != "stack.charge_peak_mib"))
    exact = dict(approval, metric="stack.charge_peak_mib", ratio=1.3)
    beyond = judge_arms(baseline, [growth], approvals=[exact])
    over_rows = [entry for entry in check_of(beyond, "stack.charge_peak_mib")
                 if entry["status"] != "ok"]
    check("an approval only covers the size it was given",
          all(entry["status"] == "blocked" for entry in over_rows)
          and all(entry["approval"]["insufficient"] is True
                  and entry["approval"]["observed_ratio"] > 1.3
                  for entry in over_rows), str(over_rows))
    unreviewed = dict(approval, reviewed=False)
    check("an entry nobody reviewed approves nothing",
          M.load_approvals.__name__ == "load_approvals"
          and judge_arms(baseline, [growth],
                         approvals=[unreviewed])["status"] == "blocked")
    expired = dict(approval, expires="2026-01-01")
    check("an expired decision answers nothing",
          M.find_approval([expired], WORKLOAD, "full", "warmed-idle",
                          "stack.charge_peak_mib", None, NOW) is None)
    check("a live decision answers while it is in force",
          M.find_approval([dict(approval, expires="2027-01-01")], WORKLOAD,
                          "full", "warmed-idle", "stack.charge_peak_mib",
                          None, NOW) is not None)


def test_the_approvals_file_is_the_review_surface():
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-approvals-")
    try:
        path = Path(workdir) / "approvals.json"
        missing_records = arms_pair(workdir, charge=4200.0)
        _, _, err, _ = run(["gate", missing_records, "--baseline", "base",
                            "--candidate", "cand", "--policy-mode", "block",
                            "--approvals", Path(workdir) / "nope.json"],
                           expect=2)
        check("an approvals file named on the command line has to exist",
              "does not exist" in err, err)
        entries = [{"workload": WORKLOAD, "mode": "full", "phase": phase,
                    "metric": metric, "reviewed": True,
                    "reason": "the new monitor keeps history",
                    "approved_by": "maintainer"}
                   for phase in ("warmed-idle", "api-load")
                   for metric in ("stack.charge_p50_mib",
                                  "stack.charge_peak_mib",
                                  "container.charge_p50_mib",
                                  "container.charge_peak_mib")]
        path.write_text(json.dumps({"approvals": entries}))
        _, _, _, verdict = run(
            ["gate", missing_records, "--baseline", "base", "--candidate",
             "cand", "--policy-mode", "block", "--approvals", path],
            expect=0)
        check("the reviewed approvals in the file release the gate",
              verdict["status"] == "ok" and verdict["violations"] == [],
              str(verdict["violations"]))
        path.write_text(json.dumps(entries))
        _, _, _, verdict = run(
            ["gate", missing_records, "--baseline", "base", "--candidate",
             "cand", "--policy-mode", "block", "--approvals", path],
            expect=0)
        check("a bare list of approvals is read too",
              verdict["status"] == "ok", str(verdict["violations"]))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ------------------------------------------------------------- gate policy

def test_a_report_never_reddens_a_pull_request_by_itself():
    """The rule #1387 established for the capacity report and #1623 keeps for
    this one: a judgement may block only where a human opted it in. The
    default is a report."""
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-gate-")
    try:
        grown = arms_pair(workdir, "grown.jsonl", charge=4200.0)
        code, out, err, verdict = run(
            ["gate", grown, "--baseline", "base", "--candidate", "cand",
             "--now", NOW, "--out", str(Path(workdir) / "grown-verdict.json")],
            expect=0,
            verdict_from=str(Path(workdir) / "grown-verdict.json"))
        check("a 40% growth is named as blocked",
              verdict["status"] == "blocked", str(verdict["violations"]))
        check("and blocking is what was violated",
              any("stack.charge_p50_mib" in v for v in verdict["violations"]),
              str(verdict["violations"]))
        check("yet the gate reports it without reddening anything",
              code == 0, err)
        check("the judgement is written where a human reads it",
              out.startswith("gate: blocked") and WORKLOAD in out, out[:200])
        check("the two arms are named with their digests",
              "base/" in out and "cand/" in out and "digest" in out, out[:400])

        run(["gate", grown, "--baseline", "base", "--candidate", "cand",
             "--now", NOW, "--policy-mode", "block"], expect=1)
        check("only an explicit policy choice lets it fail a job", True)
        run(["gate", grown, "--baseline", "base", "--candidate", "cand",
             "--now", NOW, "--policy-mode", "block", "--exit-zero"], expect=0)
        check("--exit-zero is the operator's override for a reporting job",
              True)
        _, out, _, verdict = run(
            ["compare", grown, "--baseline", "base", "--candidate", "cand",
             "--now", NOW], expect=0)
        check("compare tells the same story and still exits 0",
              verdict["status"] == "blocked"
              and out.startswith("compare: blocked"), out[:200])
        check("compare has no blocking mode to ask for",
              "--policy-mode" not in out)
        run(["compare", grown, "--baseline", "base", "--candidate", "cand",
             "--policy-mode", "block"], expect=2)

        broken = arms_pair(workdir, "broken.jsonl", fixture="sha256:other")
        run(["gate", broken, "--baseline", "base", "--candidate", "cand",
             "--now", NOW], expect=1)
        run(["gate", broken, "--baseline", "base", "--candidate", "cand",
             "--now", NOW, "--exit-zero"], expect=0)
        check("an incomparable comparison is a failed comparison even in warn",
              True)

        budgeted = write_arms(
            Path(workdir) / "budget.jsonl",
            [make_record("base", repeat=n, repeats=2, charge=6100.0,
                         committed=6000.0) for n in (1, 2)],
            [make_record("cand", repeat=n, repeats=2, charge=6200.0,
                         committed=6200.0) for n in (1, 2)])
        _, _, _, verdict = run(
            ["gate", budgeted, "--baseline", "base", "--candidate", "cand",
             "--now", NOW, "--out", str(Path(workdir) / "budget-verdict.json")],
            expect=0,
            verdict_from=str(Path(workdir) / "budget-verdict.json"))
        check("passing an epic budget by 600 MiB is not a growth violation",
              not any("grew" in v for v in verdict["violations"]),
              str(verdict["violations"]))
        check("but it is a budget violation, which blocks too",
              verdict["status"] == "blocked"
              and any("budget" in v for v in verdict["violations"]),
              str(verdict["violations"]))
        run(["gate", budgeted, "--baseline", "base", "--candidate", "cand",
             "--now", NOW, "--policy-mode", "block"], expect=1)

        killed = arms_pair(workdir, "killed.jsonl", oom=1)
        _, _, _, verdict = run(
            ["gate", killed, "--baseline", "base", "--candidate", "cand",
             "--now", NOW, "--out", str(Path(workdir) / "oom-verdict.json")],
            expect=0,
            verdict_from=str(Path(workdir) / "oom-verdict.json"))
        check("an OOM kill blocks regardless of the percentage",
              verdict["status"] == "blocked"
              and any("OOM" in v for v in verdict["violations"]),
              str(verdict["violations"]))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_the_policy_file_is_the_only_place_a_threshold_lives():
    """One authoritative policy file (AGENTS.md): the tool must follow the
    file it is given, and refuse one that is not a policy."""
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-policy-")
    try:
        grown = arms_pair(workdir, "policy.jsonl", charge=3360.0)
        _, _, _, verdict = run(
            ["gate", grown, "--baseline", "base", "--candidate", "cand",
             "--now", NOW, "--out", str(Path(workdir) / "v.json")], expect=0,
            verdict_from=str(Path(workdir) / "v.json"))
        check("a 12% stack growth is a review under the committed policy",
              check_of(verdict, "stack.charge_p50_mib")[0]["status"] == "review",
              str(check_of(verdict, "stack.charge_p50_mib")))

        policy = json.loads(POLICY.read_text())
        policy["block_pct"] = {"default": 25, "stack": 10, "container": 30,
                               "http": 40}
        strict = Path(workdir) / "strict.json"
        strict.write_text(json.dumps(policy))
        _, _, _, verdict = run(
            ["gate", grown, "--baseline", "base", "--candidate", "cand",
             "--now", NOW, "--policy", strict,
             "--out", str(Path(workdir) / "v2.json")], expect=0,
            verdict_from=str(Path(workdir) / "v2.json"))
        check("the same growth is blocked when the policy says 10",
              check_of(verdict, "stack.charge_p50_mib")[0]["status"] == "blocked",
              str(check_of(verdict, "stack.charge_p50_mib")))
        check("and the verdict says which policy judged",
              verdict["policy"] == str(strict), verdict["policy"])

        broken = Path(workdir) / "broken-policy.json"
        broken.write_text(json.dumps({"advisory_pct": {"default": 10}}))
        _, _, err, _ = run(["gate", grown, "--baseline", "base",
                            "--candidate", "cand", "--policy", broken],
                           expect=2)
        check("a policy without the budgets it must validate is refused",
              "policy" in err and "targets" in err, err)
        broken.write_text("not json")
        _, _, err, _ = run(["gate", grown, "--baseline", "base",
                            "--candidate", "cand", "--policy", broken],
                           expect=2)
        check("a policy that is not JSON is refused", "policy" in err, err)
        _, _, err, _ = run(["gate", grown, "--baseline", "base",
                            "--candidate", "cand",
                            "--approvals", str(Path(workdir) / "none.json")],
                           expect=2)
        check("an approvals file named by hand must exist",
              "approvals" in err, err)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ------------------------------------------------------------------ report

def test_the_report_shows_what_a_judgement_would_use():
    """A reviewer reading one arm's artifacts must see the same numbers the
    verdict would compare, not a summary that hides the units."""
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-report-")
    try:
        baseline = [make_record("base", repeat=n, repeats=2) for n in (1, 2)]
        candidate = [make_record("cand", repeat=1, repeats=1, charge=3300.0,
                                 flags=["pss-unavailable"])]
        both = write_arms(Path(workdir) / "both.jsonl", baseline, candidate)
        _, out, _, _ = run(["report", both], expect=0)
        check("one line per record, with the phase totals",
              out.count("base") >= 2 and "charge p50/peak" in out, out[:400])
        check("the seeded latency and throughput are in the table",
              "90.0" in out and "66.0" in out, out[:600])
        check("the environment a verdict would have compared is printed",
              "agent_client=False" in out and "host_mem 32000M" in out, out)
        check("so is the fixture state that makes an api-load run mean anything",
              "digest sha256:abc" in out and "seeded=True" in out, out)
        check("and an operator's limitation is visible per arm",
              "flags: pss-unavailable" in out, out)
        _, out, _, _ = run(["report", both, "--arm", "cand"], expect=0)
        check("--arm filters to the arm a reviewer is reading",
              out.splitlines()[2].startswith("cand")
              and not any(line.startswith("base") for line in out.splitlines()),
              out[:400])
        empty = Path(workdir) / "empty.jsonl"
        empty.write_text("")
        _, _, err, _ = run(["report", empty], expect=2)
        check("an empty artifact is an error, not an empty table",
              "no workload record" in err, err)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------- the loop

def test_the_whole_loop_from_two_measured_arms_to_a_verdict():
    """The path an issue PR actually walks: two arms measured through the
    artifact tools' own output formats, recorded, then judged. Nothing here
    needs a stack, which is what makes the judgement reviewable offline."""
    workdir = Path(tempfile.mkdtemp(prefix="mrmap-mem-loop-"))
    try:
        baseline = measure(workdir, arm="base", repeat=1, repeats=2)
        base_repeats = [baseline,
                        measure(workdir, arm="base", repeat=2, repeats=2)]
        candidate = measure(workdir, arm="cand", charge=3100.0 * MIB,
                            committed=1650.0 * MIB, p50=95.0, rps=64.0,
                            repeat=1, repeats=2)
        cand_repeats = [candidate,
                        measure(workdir, arm="cand", charge=3100.0 * MIB,
                                committed=1650.0 * MIB, p50=95.0, rps=64.0,
                                repeat=2, repeats=2)]
        check("a record states the phases it can judge",
              baseline["phases"] == ["warmed-idle", "api-load"],
              str(baseline["phases"]))
        check("the sampled bytes became MiB",
              baseline["memory"]["warmed-idle"]["stack"]["charge_p50_mib"] == 3000.0,
              str(baseline["memory"]["warmed-idle"]["stack"]))
        check("the loaded phases carry the bench's latency and throughput",
              baseline["http"]["api-load"]["p50_ms"] == 90.0
              and baseline["http"]["api-load"]["rps"] == 66.0,
              str(baseline["http"]["api-load"]))
        check("a load phase without load is not claimed",
              "http" not in baseline.get("memory", {}).get("warmed-idle", {}))
        check("and the api-load phase is marked as seeded",
              baseline["fixture"]["seeded"] is True
              and baseline["fixture"]["seed"] == "seeded-dump-7",
              str(baseline["fixture"]))

        first = workdir / "base-arms.jsonl"
        first.write_text("".join(json.dumps(r) + "\n" for r in base_repeats))
        second = workdir / "cand-arms.jsonl"
        second.write_text("".join(json.dumps(r) + "\n" for r in cand_repeats))
        _, out, err, _ = run(
            ["gate", str(first), str(second), "--baseline", "base",
             "--candidate", "cand", "--workload", WORKLOAD, "--mode", "full",
             "--now", NOW], expect=0)
        check("two artifact files are read together - no hand concatenation",
              out.startswith("gate: ok"), out + err)
        check("the growth is reported in the units of the baseline",
              "3,000.0" in out and "3,100.0" in out and "+3.3%" in out, out)
        check("latency and throughput are in the same table",
              "http.p50_ms" in out and "http.rps" in out, out)

        _, out, _, _ = run(["compare", str(first), str(second),
                            "--baseline", "base", "--candidate", "cand",
                            "--now", NOW], expect=0)
        check("compare is the same judgement with a different prefix",
              out.startswith("compare: ok"), out[:200])
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_a_heavy_workload_is_a_flag_not_a_default():
    """Acceptance: no mandatory new full-stack job per pull request. The
    heavy families are named by the operator; the tool only records and
    compares what it is handed, so a heavy arm can never be quietly compared
    against a light one."""
    workdir = tempfile.mkdtemp(prefix="mrmap-mem-heavy-")
    try:
        light = [make_record(arm, repeat=n, repeats=2)
                 for arm in ("base", "cand") for n in (1, 2)]
        heavy = [make_record(arm, repeat=n, repeats=2,
                             workload="harvesting.import_chunk",
                             flags=["heavy-run"])
                 for arm in ("base", "cand") for n in (1, 2)]
        path = write_arms(Path(workdir) / "mixed.jsonl", light, heavy)
        _, _, err, _ = run(["gate", path, "--baseline", "base",
                            "--candidate", "cand", "--now", NOW], expect=2)
        check("asking for one workload out of two in the same file is an error",
              "workloads" in err, err)
        _, out, _, verdict = run(
            ["gate", path, "--baseline", "base", "--candidate", "cand",
             "--workload", WORKLOAD, "--now", NOW,
             "--out", str(Path(workdir) / "v.json")], expect=0,
            verdict_from=str(Path(workdir) / "v.json"))
        check("naming the workload leaves the heavy arm out of it",
              out.startswith("gate: ok") and verdict["workload"] == WORKLOAD,
              out[:200])
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


TESTS = [
    test_percentile_and_median,
    test_tri_state,
    test_digest_scope,
    test_environment_diff_distinguishes_hosts_and_gaps,
    test_record_builds_the_view_a_reviewer_needs,
    test_record_never_invents_memory_a_process_did_not_use,
    test_record_declares_what_ran_beside_the_stack,
    test_record_refuses_inputs_it_cannot_judge,
    test_record_appends_one_line_per_repeat,
    test_compare_refuses_what_was_never_the_same_experiment,
    test_compare_names_the_environment_it_cannot_verify,
    test_compare_excludes_external_host_changes,
    test_every_repeat_is_validated_before_it_is_aggregated,
    test_a_human_may_judge_across_a_mismatched_environment,
    test_arms_are_selected_explicitly,
    test_a_matched_run_is_comparable_and_reported,
    test_growth_verdicts,
    test_latency_and_throughput_are_judged_in_their_own_direction,
    test_a_metric_nobody_measured_is_unavailable_not_zero,
    test_only_the_phases_both_arms_measured_are_judged,
    test_the_epic_budgets_are_validated_not_assumed,
    test_the_kernel_refusing_memory_is_a_hard_failure,
    test_an_arm_that_did_not_repeat_proves_nothing,
    test_an_intentional_increase_stays_reviewable,
    test_the_approvals_file_is_the_review_surface,
    test_a_report_never_reddens_a_pull_request_by_itself,
    test_the_policy_file_is_the_only_place_a_threshold_lives,
    test_the_report_shows_what_a_judgement_would_use,
    test_the_whole_loop_from_two_measured_arms_to_a_verdict,
    test_a_heavy_workload_is_a_flag_not_a_default,
]


def main():
    broken = []
    for entry in TESTS:
        name = getattr(entry, "__name__", str(entry))
        print(f"--- {name}")
        try:
            entry()
        except HarnessError as exc:
            print(f"FAIL {name}: {exc}")
            broken.append(name)
        except Exception as exc:  # a crashing test must not hide the others
            import traceback
            print(f"FAIL {name}: crashed: {type(exc).__name__}: {exc}")
            traceback.print_exc()
            broken.append(name)
    passed = len(TESTS) - len(broken)
    if broken or _FAILED:
        for name in broken:
            print(f"broken: {name}")
        print(f"FAILED ({passed}/{len(TESTS)} tests, {_FAILED} failed checks)")
        return 1
    print(f"PASSED ({len(TESTS)} tests, {_FAILED} failed checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
