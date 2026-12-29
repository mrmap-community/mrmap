#!/usr/bin/env python3
"""Offline checks for the CSW benchmark tools of issue #1906 (epic #1904).

Everything here runs from generated artifacts: no stack, no Docker, no
network, no k6. That is deliberate -- the acceptance criteria are about what
a *decision* may claim, so the rules that decide it (comparable workload
semantics, the SLO bounds, correctness before speed, repeats, honest nulls,
exit codes) have to be reproducible on a runner that has nothing to measure.

The expectations come from the issue and from the spike evidence of #1905,
not from the implementation: two arms are only comparable when the endpoint
was asked exactly the same thing, a wrong answer is never a pass, one run of
a shared runner proves nothing, a number nobody measured stays a null, and
the query-count parity of #1151 is pinned by the Django tests because HTTP
cannot observe it.
"""

import contextlib
import importlib.machinery
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ANALYZER = SCRIPTS / "csw_bench.py"
SEEDER = SCRIPTS / "csw_seed_dataset.py"
K6_SCRIPT = SCRIPTS / "csw_bench.js"
SEED_PATH = SCRIPTS / "csw_seed_dataset.py"
POLICY = SCRIPTS / "csw_bench_policy.json"
SAMPLER = SCRIPTS / "stack_memory_profile"
QUERY_COUNT_TEST = (SCRIPTS.parent / "backend" / "tests" / "django"
                    / "test_csw_get_records_paging.py")

# the SLOs #1906's approved acceptance criteria name, as numbers; a policy
# that says something else has changed the criteria, and this test says so
APPROVED_SLO = {
    "p50_ms": {"max": 1.10},
    "p95_ms": {"max": 1.20},
    "p99_ms": {"max": 1.25},
    "throughput": {"min": 0.90},
    "cpu_seconds": {"max": 1.20},
    "peak_rss_mib": {"max": 1.20},
}
BASE_TIMINGS = {"p50_ms": 10.0, "p95_ms": 20.0, "p99_ms": 30.0, "mean_ms": 12.0}
BASE_RPS = 100.0
COMMIT_A = "a" * 40
COMMIT_B = "b" * 40


def load(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


B = load(ANALYZER, "csw_bench")
SEED = load(SEEDER, "csw_seed_dataset")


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


def run(script, args, expect=None):
    """Invoke one tool. Returns (exit code, stdout, stderr)."""
    args = [str(arg) for arg in args]
    proc = subprocess.run([sys.executable, str(script)] + args,
                          capture_output=True, text=True)
    if proc.returncode not in (0, 1, 2):
        raise HarnessError(
            f"{args[:1]} exited {proc.returncode}: {proc.stderr}")
    if expect is not None and proc.returncode != expect:
        raise HarnessError(
            f"{' '.join(args)}: exit {proc.returncode}, expected {expect}\n"
            f"stdout: {proc.stdout}\nstderr: {proc.stderr}")
    return proc.returncode, proc.stdout, proc.stderr


@contextlib.contextmanager
def workdir():
    path = tempfile.mkdtemp(prefix="mrmap-cswbench-")
    try:
        yield Path(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)


# ---------------------------------------------------------------- the inputs


def summary_line(arm, scenario="q", *, dataset="representative", cache="warm",
                 run_id="r1", vus=20, duration="30s", factor=1.0, rps=None,
                 errors=0.0, correctness_errors=0, env=None, telemetry="otel",
                 metrics=None):
    """One line as ``csw_bench.js handleSummary`` writes it."""
    seconds = B.duration_seconds(duration) or 30.0
    line = {
        "schema": B.SCHEMA, "kind": B.MEASUREMENT_KIND, "arm": arm,
        "dataset": dataset, "cache": cache, "run": run_id,
        "scenario": scenario, "vus": vus, "duration": duration,
        "error_rate": errors, "bytes_mean": 4000.0,
        "correctness_errors": correctness_errors, "telemetry": telemetry,
        "requests": int((rps if rps is not None else BASE_RPS) * seconds),
    }
    line.update({key: value * factor for key, value in BASE_TIMINGS.items()})
    if metrics:
        # one metric on its own, for the case where exactly one SLO is
        # crossed and the reason has to name exactly that metric
        line.update(metrics)
    if env:
        line["env"] = dict(env)
    return line


def arm_lines(arm, *, scenarios=("q",), runs=("r1", "r2"), vus=(20,),
              datasets=("representative",), caches=("cold", "warm"),
              duration="30s", env=COMMIT_A, **overrides):
    """Every workload of one arm, the way a complete k6 sweep emits it."""
    return [
        summary_line(arm, scenario, dataset=dataset, cache=cache,
                     run_id=run_id, vus=vus_, duration=duration,
                     env={"git_commit": env} if env else None, **overrides)
        for dataset in datasets for cache in caches for run_id in runs
        for vus_ in vus for scenario in scenarios
    ]


def write_summary(directory, name, lines):
    path = Path(directory) / f"{name}.jsonl"
    with open(path, "w", encoding="utf-8") as handle:
        for line in lines:
            handle.write(json.dumps(line, sort_keys=True) + "\n")
    return path


def phase_report(phase, *, cpu_usec=9_000_000, rss_mib=300, env=None,
                 container="mrmap-job-worker-1"):
    """A phase report the way scripts/stack_memory_profile writes one."""
    environment = {"git_commit": COMMIT_A, "kernel": "6.8.0",
                   "project": "mrmap-job"}
    environment.update(env or {})
    return {
        "phase": phase,
        "containers": {
            container: {
                "cpu_usage_usec_delta": cpu_usec,
                "current_peak": 500 * 1024 * 1024,
                "procs": {"gunicorn": {"vmrss_peak": rss_mib * 1024 * 1024}},
            },
            "mrmap-job-postgres-1": {
                "cpu_usage_usec_delta": 1_000_000,
                "procs": {"postgres": {"vmrss_peak": 80 * 1024 * 1024}},
            },
        },
        "environment": environment,
    }


def write_report(directory, name, report):
    path = Path(directory) / f"{name}.json"
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, sort_keys=True)
    return path


def both_caches(value):
    """One sampler number pair that holds for both cache states."""
    return {"cold": value, "warm": value}


def sampled_phases(directory, arm, scenarios, caches, values, env=COMMIT_A):
    """One sampler report per (scenario, cache) phase of one arm.

    ``values`` maps a cache state to the ``(cpu_usec, rss_mib)`` the cgroup
    sampler saw in that phase. Cold and warm differ in the tests on purpose:
    a join that blended the two phases would still look right when both were
    fed the same number.
    """
    return [write_report(directory, f"{arm}-{scenario}-{cache}",
                         phase_report(f"{scenario}-{cache}",
                                      cpu_usec=values[cache][0],
                                      rss_mib=values[cache][1],
                                      env={"git_commit": env} if env else None))
            for scenario in scenarios for cache in caches]


# ------------------------------------------------------------- the tool calls


def ingest(store, arm, lines, *, directory=None, samples=(),
           containers=("worker",), queries=None, env=None,
           dataset="representative", run_id="r1", expect=0):
    args = ["ingest", "--arm", arm, "--dataset", dataset, "--run", run_id,
            "--out", store]
    if lines:
        args += ["--summary", str(write_summary(directory or ".", arm, lines))]
    for sample in samples:
        args += ["--samples", str(sample)]
    for fragment in containers:
        args += ["--containers", fragment]
    if queries is not None:
        args += ["--queries", json.dumps(queries)]
    if env is not None:
        args += ["--env", json.dumps(env)]
    return run(ANALYZER, args, expect=expect)


def arm_ingest(store, arm, lines, *, directory, **kwargs):
    """Ingest a whole sweep the way it was actually run: one k6 run loads one
    tier, so lines of different tiers or runs go in as separate batches, each
    named like the run that emitted it."""
    batches = {}
    for line in lines:
        batches.setdefault((line["dataset"], line["run"]), []).append(line)
    for (dataset, run_id), batch in batches.items():
        ingest(store, arm, batch, directory=directory, dataset=dataset,
               run_id=run_id, **kwargs)


def measure_both(directory, store, *, scenarios=("q", "bbox"),
                 runs=("r1", "r2"), vus=(20,), datasets=("representative",),
                 caches=("cold", "warm"), duration="30s", env=COMMIT_A,
                 sampled=None, baseline=None, candidate=None,
                 baseline_queries=None, candidate_queries=None):
    """Measure both arms through the real CLI, one ingest call per k6 run.

    ``sampled`` maps an arm to the per-phase sampler numbers; a report is fed
    to the run it belongs to, because that is what a phase of a run is.
    ``baseline`` and ``candidate`` override what one arm alone was asked and
    how it answered -- moving a group dimension there is how "the arms were
    not the same experiment" gets on record.
    """
    for arm, overrides, queries in (
            ("baseline", baseline, baseline_queries),
            ("facade", candidate, candidate_queries)):
        arm_commit = env.get(arm) if isinstance(env, dict) else env
        options = dict(overrides or {})
        arm_vus = options.pop("vus", vus)
        arm_duration = options.pop("duration", duration)
        arm_datasets = options.pop("datasets", datasets)
        arm_caches = options.pop("caches", caches)
        arm_scenarios = options.pop("scenarios", scenarios)
        metrics = options.pop("metrics", None)
        files = []
        if sampled and arm in sampled:
            files = sampled_phases(directory, arm, arm_scenarios, arm_caches,
                                   sampled[arm], env=arm_commit)
        lines = [
            summary_line(arm, scenario, dataset=dataset, cache=cache,
                         run_id=run_id, vus=vus_, duration=arm_duration,
                         metrics=metrics,
                         env={"git_commit": arm_commit} if arm_commit
                         else None, **options)
            for run_id in runs
            for dataset in arm_datasets for cache in arm_caches
            for vus_ in arm_vus for scenario in arm_scenarios
        ]
        arm_ingest(store, arm, lines, directory=directory, samples=files,
                   queries=queries,
                   env={"git_commit": arm_commit} if arm_commit else None)
    return store


def gate(store, *, baseline="baseline", candidate="facade", mode=None,
         require_workload=False, policy=None):
    args = ["gate", "--store", store, "--baseline", baseline,
            "--candidate", candidate]
    if mode:
        args += ["--policy-mode", mode]
    if require_workload:
        args += ["--require-workload"]
    if policy:
        args += ["--policy", str(policy)]
    with workdir() as directory:
        verdict_path = directory / "verdict.json"
        code, out, err = run(ANALYZER, args + ["--json", str(verdict_path)])
        if not verdict_path.exists():
            # warn never exits nonzero and block only exits 1 on a verdict, so
            # a missing file is a crash; show it instead of an ENOENT later
            raise HarnessError(f"gate wrote no verdict (exit {code}): {err}")
        with open(verdict_path, encoding="utf-8") as handle:
            return code, json.load(handle), out


def compare(store, *, baseline="baseline", candidate="facade"):
    _code, out, _err = run(ANALYZER, [
        "compare", "--store", store, "--baseline", baseline,
        "--candidate", candidate], expect=0)
    return json.loads(out)


def report(store, arm=None):
    args = ["report", "--store", store]
    if arm:
        args += ["--arm", arm]
    _code, out, _err = run(ANALYZER, args, expect=0)
    return out


def reasons_of(verdict):
    return [reason for verdict_item in verdict["verdicts"]
            for reason in verdict_item["reasons"]]


# ---------------------------------------------------------------------------
# the workload a comparison may make


def test_arms_of_one_workload_share_a_digest_and_are_compared():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store)
        result = compare(store)
        check("every workload of both arms is comparable",
              len(result["comparisons"]) == 4 and not result["flags"],
              result["flags"])
        check("the same timings give the ratio 1, not a fudge factor",
              all(ratio == 1.0 for comparison in result["comparisons"]
                  for name, ratio in comparison["ratios"].items()
                  if name in ("p50_ms", "p95_ms", "p99_ms", "throughput")),
              [comparison["ratios"] for comparison in result["comparisons"]])
        check("a number nobody sampled stays a null, not a one",
              all(ratio is None for comparison in result["comparisons"]
                  for name, ratio in comparison["ratios"].items()
                  if name in ("cpu_seconds", "peak_rss_mib", "queries_mean")),
              [comparison["ratios"] for comparison in result["comparisons"]])
        records, _flags = B.load_measurements(store)
        by_workload = {}
        for record in records:
            workload = tuple(record[field] for field in B.GROUP_FIELDS)
            by_workload.setdefault(workload, set()).add(record["digest"])
        check("the arm is not part of the workload identity",
              all(len(digests) == 1 for digests in by_workload.values()),
              by_workload)


def test_a_different_workload_is_never_averaged():
    # the candidate answered 100 VUs while the baseline ran 20: asking the
    # endpoint something else is a different experiment (#1613)
    for change in ({"vus": (100,)}, {"duration": "60s"},
                   {"datasets": ("hundred-thousand",)},
                   {"caches": ("cold",)}, {"scenarios": ("detail",)}):
        with workdir() as directory:
            store = str(directory / "store.jsonl")
            # only the candidate was asked something else -- the same
            # question, asked differently, is a different experiment
            measure_both(directory, store, scenarios=("q",), caches=("warm",),
                         candidate=change)
            _code, verdict, _out = gate(store)
            check(f"{sorted(change)} is not compared",
                  verdict["status"] == "no-comparable-workload"
                  and not verdict["verdicts"], verdict["status"])
            check(f"{sorted(change)} says which arm is missing",
                  any(flag.startswith("missing-baseline:")
                      for flag in verdict["flags"])
                  and any(flag.startswith("missing-candidate:")
                          for flag in verdict["flags"]), verdict["flags"])


def test_repeats_of_one_group_collapse_to_one_line():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, runs=("r1", "r2", "r3"))
        result = compare(store)
        check("three runs are one comparison per workload",
              len(result["comparisons"]) == 4, result["comparisons"])
        check("the comparison knows it merged three repeats",
              all(comparison["runs"] == {"baseline": 3, "candidate": 3}
                  for comparison in result["comparisons"]),
              [comparison["runs"] for comparison in result["comparisons"]])
        lines = [line for line in report(store).splitlines() if " q " in line]
        check("the report shows one line per group and arm", len(lines) == 4,
              lines)
        check("the report counts the repeats it merged",
              all("runs=3" in line for line in lines), lines)


# ---------------------------------------------------------------------------
# the SLOs


def test_the_policy_states_the_approved_slo_and_nothing_else():
    with open(POLICY, encoding="utf-8") as handle:
        policy = json.load(handle)
    check("the gates are exactly the approved SLOs",
          policy["gates"] == APPROVED_SLO, policy["gates"])
    check("the policy is the analyzer's default",
          str(B.DEFAULT_POLICY) == str(POLICY), B.DEFAULT_POLICY)
    check("a fresh policy ships unreviewed and warning, not blocking (#1387)",
          policy.get("reviewed") is False and policy.get("block") is False,
          policy)
    check("repeats are required and an honest null is allowed",
          policy["stability"]["min_repeats"] == 2
          and policy["stability"]["fail_on_unavailable"] is False
          and policy["stability"]["max_coefficient_of_variation"] == 0.15,
          policy["stability"])
    check("the workload of #1906 is written down once",
          set(policy["workload"]["scenarios"]) == {
              "q", "subject", "bbox", "combined", "datetime", "detail",
              "paging_10", "paging_50", "paging_100"}
          and policy["workload"]["vus"] == [20, 100]
          and set(policy["workload"]["datasets"]) == set(SEED.TIERS),
          policy["workload"])
    # the bounds are read from this file, so tightening them here must change
    # the verdict of the very same measurements
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        # eight percent slower than the baseline: inside the approved p50
        # bound of 1.10 and outside a hypothetical 1.05 -- only the file
        # decides which of the two the run means
        measure_both(directory, store, scenarios=("q",),
                     candidate={"factor": 1.08})
        _code, loose, _out = gate(store)
        check("the shipped bound lets a small regression pass",
              loose["status"] == "pass", loose["verdicts"])
        tight = json.loads(json.dumps(policy))
        tight["gates"]["p50_ms"] = {"max": 1.05}
        tight_path = directory / "tight.json"
        with open(tight_path, "w", encoding="utf-8") as handle:
            json.dump(tight, handle)
        _code, verdict, _out = gate(store, policy=tight_path)
        check("a bound lives in the policy file only",
              verdict["status"] == "fail"
              and any(reason.startswith("p50_ms=")
                      for reason in reasons_of(verdict)), reasons_of(verdict))


def test_a_latency_regression_beyond_the_bound_fails_exactly_that_metric():
    for metric, factor, expected in (("p50_ms", 1.10, "pass"),
                                     ("p50_ms", 1.11, "fail"),
                                     ("p95_ms", 1.20, "pass"),
                                     ("p95_ms", 1.25, "fail"),
                                     ("p99_ms", 1.25, "pass"),
                                     ("p99_ms", 1.30, "fail")):
        with workdir() as directory:
            store = str(directory / "store.jsonl")
            measure_both(directory, store, scenarios=("q",), candidate={
                "metrics": {metric: BASE_TIMINGS[metric] * factor}})
            _code, verdict, _out = gate(store)
            check(f"{metric} at {factor}x is {expected}",
                  verdict["status"] == expected, verdict["status"])
            if expected == "fail":
                check(f"{metric} at {factor}x names itself as the reason",
                      any(reason.startswith(f"{metric}=")
                          for reason in reasons_of(verdict)),
                      reasons_of(verdict))


def test_throughput_is_a_floor_and_latency_a_ceiling():
    # a facade that answers faster than the direct endpoint is reported as
    # such, not punished; one below 90 % of the rate fails
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",),
                     candidate={"rps": 250.0})
        _code, verdict, _out = gate(store)
        check("twice the rate passes", verdict["status"] == "pass", verdict)
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",),
                     candidate={"rps": 49.0})
        _code, verdict, _out = gate(store)
        check("half the rate fails the throughput floor",
              verdict["status"] == "fail"
              and any(reason.startswith("throughput=")
                      for reason in reasons_of(verdict)), reasons_of(verdict))


def test_a_wrong_answer_fails_whatever_the_timings_say():
    # correctness precedes speed: a wrong page count, an ExceptionReport or a
    # document-less GetRecordById is never a pass, however fast it was
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",),
                     candidate={"correctness_errors": 3})
        _code, verdict, _out = gate(store)
        check("wrong answers fail",
              verdict["status"] == "fail"
              and "candidate-incorrect" in reasons_of(verdict),
              reasons_of(verdict))
        check("the failing verdict still says the timings were fine",
              all(state == "pass" for verdict_item in verdict["verdicts"]
                  for metric, state in verdict_item["metrics"].items()
                  if metric in ("p50_ms", "p95_ms", "p99_ms", "throughput")),
              verdict["verdicts"])


def test_the_gate_warns_by_default_and_blocks_only_when_told():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",), candidate={"factor": 2.0})
        code, verdict, _out = gate(store)
        check("a failing verdict does not redden a pull request by itself",
              verdict["status"] == "fail" and code == 0, (verdict["status"], code))
        check("the verdict says which mode judged it",
              verdict["mode"] == "warn", verdict["mode"])
        code, verdict, _out = gate(store, mode="block")
        check("--policy-mode block makes the exit code mean something",
              verdict["status"] == "fail" and code == 1, (verdict["status"], code))
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",))
        code, verdict, _out = gate(store, mode="block")
        check("a passing verdict exits 0 even in block mode",
              verdict["status"] == "pass" and code == 0, (verdict["status"], code))


# ---------------------------------------------------------------------------
# repeats and variance


def test_an_arm_that_did_not_repeat_proves_nothing():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",), runs=("r1",))
        _code, verdict, _out = gate(store)
        check("one run cannot satisfy cold/warm/repeated with variance",
              verdict["status"] == "fail"
              and "baseline-repeats-insufficient" in reasons_of(verdict)
              and "candidate-repeats-insufficient" in reasons_of(verdict),
              reasons_of(verdict))


def test_repeats_that_disagree_are_not_trusted():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        arm_ingest(store, "baseline",
                   arm_lines("baseline", scenarios=("q",)), directory=directory)
        # the candidate emitted one honest run and one wild one
        lines = []
        for cache in ("cold", "warm"):
            lines.append(summary_line("facade", "q", cache=cache, run_id="r1"))
            lines.append(summary_line("facade", "q", cache=cache, run_id="r2",
                                      factor=1.8))
        arm_ingest(store, "facade", lines, directory=directory,
                   env={"git_commit": COMMIT_A})
        _code, verdict, _out = gate(store)
        check("a wild repeat is disclosed as instability",
              any(reason.startswith("unstable:") for reason in reasons_of(verdict)),
              reasons_of(verdict))


# ---------------------------------------------------------------------------
# honest nulls, resources, environment


def test_an_unmeasured_number_is_disclosed_not_invented():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",))  # no sampler at all
        _code, verdict, _out = gate(store)
        check("a null never fails a warn run (fail_on_unavailable false)",
              verdict["status"] == "pass", verdict)
        check("an unavailable number is labelled, never counted as passing",
              all(state == "unavailable"
                  for verdict_item in verdict["verdicts"]
                  for metric, state in verdict_item["metrics"].items()
                  if metric in ("cpu_seconds", "peak_rss_mib")),
              verdict["verdicts"])
        lines = [line for line in report(store).splitlines() if " q " in line]
        check("the report prints n/a instead of a fabricated zero",
              all("cpu=n/a" in line and "rss=n/a" in line for line in lines),
              lines)
        with open(POLICY, encoding="utf-8") as handle:
            policy = json.load(handle)
        policy["stability"]["fail_on_unavailable"] = True
        strict = directory / "strict-policy.json"
        with open(strict, "w", encoding="utf-8") as handle:
            json.dump(policy, handle)
        _code, verdict, _out = gate(store, policy=strict)
        check("the full-evidence invocation demands every number",
              verdict["status"] == "fail"
              and any(reason.startswith("unavailable:cpu_seconds")
                      for reason in reasons_of(verdict)), reasons_of(verdict))


def test_resources_come_from_the_sampler_report_of_that_phase():
    sampler_source = SAMPLER.read_text(encoding="utf-8")
    for key in ("cpu_usage_usec_delta", "vmrss_peak", "current_peak"):
        check(f"the sampler really writes {key}", key in sampler_source)
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",),
                     sampled={"baseline": {"cold": (9_000_000, 300),
                                           "warm": (6_000_000, 290)},
                              "facade": both_caches((9_500_000, 302))})
        records, _flags = B.load_measurements(store)
        baseline = [record for record in records if record["arm"] == "baseline"]
        cold = next(record for record in baseline if record["cache"] == "cold")
        warm = next(record for record in baseline if record["cache"] == "warm")
        check("the phase named q-cold joined the cold measurement",
              cold["cpu_seconds"] == 9.0 and cold["peak_rss_mib"] == 300.0,
              cold)
        check("the phase named q-warm joined the warm measurement",
              warm["cpu_seconds"] == 6.0 and warm["peak_rss_mib"] == 290.0,
              warm)
        check("only the named containers count for the arm, not postgres",
              cold["cpu_seconds"] == 9.0, cold["cpu_seconds"])
        check("the join records that the numbers were measured and where",
              cold["evidence"]["resources"] == "measured"
              and cold["env"]["git_commit"] == COMMIT_A, cold)
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        # a report of a phase nobody load-tested must not leak into a group
        stray = write_report(directory, "stray", phase_report("detail-cold"))
        arm_ingest(store, "baseline",
                   arm_lines("baseline", scenarios=("q",), caches=("warm",)),
                   directory=directory, samples=[stray])
        _records, flags = B.load_measurements(store)
        check("an unmatched phase is disclosed, not silently dropped",
              any(flag["flag"] == "sample-unmatched:detail/detail-cold"
                  for flag in flags), [flag["flag"] for flag in flags])


def test_a_resource_regression_fails_the_gate():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        # twice the CPU of one arm's workload, same timings, same host
        measure_both(directory, store, scenarios=("q",),
                     sampled={"baseline": both_caches((9_000_000, 300)),
                              "facade": both_caches((18_000_000, 310))})
        _code, verdict, _out = gate(store)
        check("twice the CPU of the same workload fails",
              verdict["status"] == "fail"
              and any(reason.startswith("cpu_seconds=")
                      for reason in reasons_of(verdict)), reasons_of(verdict))
        check("the RSS passes on its own, so the reason stays specific",
              all(verdict_item["metrics"]["peak_rss_mib"] == "pass"
                  for verdict_item in verdict["verdicts"]),
              verdict["verdicts"])


def test_arms_from_different_deployments_are_not_compared_on_resources():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",), sampled={
            "baseline": both_caches((9_000_000, 300)),
            "facade": both_caches((9_500_000, 300))},
            env={"baseline": COMMIT_A, "facade": COMMIT_B})
        _code, verdict, _out = gate(store)
        check("two commits are not one experiment",
              verdict["status"] == "fail"
              and any(flag.startswith("environment-mismatch:git_commit")
                      for flag in verdict["flags"]), verdict["flags"])
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",), env=None)
        _code, verdict, _out = gate(store)
        check("an unlabelled run says so instead of claiming a host",
              verdict["status"] == "fail"
              and any(flag.startswith("environment-unverified:")
                      for flag in verdict["flags"]), verdict["flags"])


# ---------------------------------------------------------------------------
# query counts and a missing k6


def test_query_counts_are_joined_from_the_pinned_tests_not_guessed():
    # the per-request query cost is not observable from HTTP, so the numbers
    # come from the Django tests that capture real queries; the analyzer
    # reports the ratio and leaves the verdict to #1151's pinned assertion
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q", "bbox"),
                     baseline_queries={"q": 7.0, "bbox": 8.0},
                     candidate_queries={"q": 21.0})
        result = compare(store)
        ratios = [comparison["ratios"]["queries_mean"]
                  for comparison in result["comparisons"]
                  if comparison["scenario"] == "q"]
        check("the tripled query cost is visible in the comparison",
              ratios and all(ratio == 3.0 for ratio in ratios), ratios)
        _code, verdict, _out = gate(store)
        check("the analyzer does not invent a second query-count authority",
              "queries_mean" not in APPROVED_SLO
              and not any(reason.startswith("queries_mean=")
                          for reason in reasons_of(verdict)),
              reasons_of(verdict))
        pinned = QUERY_COUNT_TEST.read_text(encoding="utf-8")
        check("the pinned test really captures queries without mocking them",
              "CaptureQueriesContext" in pinned
              and "mock" not in pinned.lower(),
              "the authority for the query count moved")
        lines = [line for line in report(store).splitlines() if " q " in line]
        check("the report shows the joined query count of both arms",
              any("q=7.00" in line for line in lines)
              and any("q=21.00" in line for line in lines), lines)


def test_a_missing_k6_is_one_disclosed_gap():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        missing = directory / "never-written.jsonl"
        _code, out, _err = run(ANALYZER, [
            "ingest", "--arm", "facade", "--dataset", "representative",
            "--run", "r1", "--out", store, "--summary", str(missing)])
        check("the ingest says k6 was not there",
              json.loads(out)["k6"] == "unavailable", out)
        arm_ingest(store, "baseline",
                   arm_lines("baseline", scenarios=("q",)), directory=directory)
        _records, flags = B.load_measurements(store)
        check("the gap is recorded, not papered over",
              any(flag["flag"] == "k6-unavailable" and flag["arm"] == "facade"
                  for flag in flags), [flag["flag"] for flag in flags])
        _code, verdict, _out = gate(store)
        check("an arm nobody measured cannot be a pass",
              verdict["status"] == "no-comparable-workload"
              and any(flag == "k6-unavailable:facade"
                      or flag.startswith("missing-candidate:")
                      for flag in verdict["flags"]), verdict["flags"])
        check("the report says what is missing instead of staying silent",
              any("k6-unavailable" in line for line in report(store).splitlines()),
              report(store))


def test_the_analyzer_never_needs_k6_to_be_installed():
    # neither the CI runner nor an agent host has k6; the tools must degrade
    # to disclosed nulls instead of dying or inventing numbers
    with workdir() as directory:
        store = str(directory / "empty.jsonl")
        Path(store).touch()
        code, out, _err = run(ANALYZER, ["report", "--store", store], expect=0)
        check("report on an empty store says so, without inventing rows",
              code == 0 and out.strip() == "no measurements in the store", out)
        _code, verdict, _out = gate(store)
        check("gate on an empty store says there is nothing to compare",
              verdict["status"] == "no-comparable-workload", verdict["status"])


# ---------------------------------------------------------------------------
# the shape of the benchmark behind a decision


def test_the_decision_record_requires_the_whole_workload():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q",))
        _code, verdict, _out = gate(store)
        check("a partial run is a legitimate exploration",
              verdict["status"] == "pass", verdict)
        _code, verdict, _out = gate(store, require_workload=True)
        missing = [flag for flag in verdict["flags"]
                   if flag.startswith("workload-missing:")]
        check("the decision-record invocation demands every scenario",
              verdict["status"] == "fail"
              and {flag.split("=", 1)[1] for flag in missing
                   if ":scenario=" in flag}
              == {"subject", "bbox", "combined", "datetime", "detail",
                  "paging_10", "paging_50", "paging_100"}, verdict["flags"])
        check("and every VU level and dataset tier of #1906",
              "workload-missing:vu=100" in missing
              and "workload-missing:dataset=hundred-thousand" in missing
              and "workload-missing:dataset=five-hundred-thousand" in missing,
              missing)


def test_the_k6_script_answers_the_same_workload_the_policy_names():
    source = K6_SCRIPT.read_text(encoding="utf-8")
    with open(POLICY, encoding="utf-8") as handle:
        scenarios = json.load(handle)["workload"]["scenarios"]
    pages = re.search(r"PAGES \|\| '([\d,]+)'", source)
    page_sizes = ({int(value) for value in pages.group(1).split(",")}
                  if pages else set())
    for scenario in scenarios:
        if scenario.startswith("paging_"):
            # the paging scenarios are named after their page size, so the
            # knob of the issue has to be the script's own page list
            check(f"csw_bench.js pages with {scenario}",
                  int(scenario.split("_")[1]) in page_sizes, scenario)
        else:
            check(f"csw_bench.js implements {scenario}",
                  f"{scenario}:" in source, scenario)
    check("k6 is told to trace with OpenTelemetry, not a bespoke tracer",
          "native-tracing" in source and "K6_TRACES_OUTPUT" in source)
    # the enforcement, not the copy: a script which only names the floor
    # would let k6's own 1 VU / 1s default pass the gate (finding 4)
    check("k6 flags a run below the policy's duration floor",
          "if (MIN_SECONDS !== null" in source
          and "workload-missing:duration" in source
          and "durationSeconds(__ENV.DURATION)" in source)
    at = source.find("extra && extra.filter")
    check("a filter which matches nothing is an error, not a silent pass",
          at != -1 and "correctnessErrors.add(1" in source[at:at + 400])
    check("tracing is configured outside the script, not as an option",
          "tracesOutput:" not in source)
    check("every measurement names the deployment that answered it",
          "MRMAP_GIT_COMMIT" in source)
    check("the script measures what the analyzer expects",
          all(token in source for token in
              ("mrmap.csw-bench.v1", "handleSummary", "http_req_duration",
               "http_req_failed", "csw_correctness_errors", "resp_bytes")),
          "the summary line would not carry the analyzer's fields")
    check("paging asks for the three page sizes of the issue",
          page_sizes == {10, 50, 100}, pages and pages.group(1))
    check("the load levels of the issue are the script's defaults",
          "VUS || '20'" in source and "100" in source)
    # k6 groups the summary by the tags a request is GIVEN, and its own
    # scenario tag is not among them: a script that relies on it gets one
    # untagged group and a summary that attributes nothing to any scenario
    check("the scenario is carried as a request tag",
          "function tagged(" in source and "scenario: scenario" in source
          and "tags: tags," in source)
    check("the custom metrics carry the scenario tag too",
          "respBytes.add(body.length, tags)" in source
          and "correctnessErrors.add(1, tags)" in source)
    check("the summary reads the values map k6 actually writes",
          "metrics[name].values" in source)
    # k6 drops a tag-defined metric group from the summary unless a threshold
    # asks for it; without these the run reports nothing at all
    check("every scenario's groups are materialized through thresholds",
          "thresholds" in source
          and "http_req_duration{scenario:${name}}" in source
          and "csw_correctness_errors{scenario:${name}}" in source)
    check("the trend stats the analyzer reads are the ones k6 is told to keep",
          "summaryTrendStats" in source and "p(99)" in source)
    # k6 v2.4.0 cannot resolve an import of that module and exits 0 without
    # running anything; the init-context global is the form that loads
    check("the manifest is opened through k6's init-context global",
          "open(__ENV.MANIFEST)" in source and "k6/io'" not in source)
    # the checks and the correctness parser must look at the same spelling;
    # a near-miss attribute name reads as a 200 that passes while nothing was
    # verified
    check("the CSW names the script reacts to are the ones CSW defines",
          all(name in source for name in
              ("numberOfRecordsMatched", "numberOfRecordsReturned",
               "MD_Metadata", "ExceptionReport")))


# ---------------------------------------------------------------------------
# the seed datasets


def test_the_seeder_targets_the_records_csw_filters_on():
    """The seeded rows are the rows the /csw filters of the run answer.

    A seeder which writes an unsupported geometry or skips the keywords
    relation breaks the benchmark silently: every request answers 200 with
    zero matches. The INSERT and the filters themselves are guarded by the
    Django test of the runbook (tests/django/test_csw_seed_dataset.py);
    here the contract between generator, manifest and the filters of k6 is
    checked.
    """
    geometry = json.loads(SEED.geometry(SEED.rng_for("representative")))
    check("the coverage geometry is a MultiPolygon, which the column is",
          geometry.get("type") == "MultiPolygon", geometry.get("type"))
    ring = geometry["coordinates"][0][0]
    west, south = ring[0]
    east, north = ring[2]
    check("a geometry of the benchmark lies inside the German extent",
          4 <= west and south >= 44 and east <= 16 and north <= 56, ring)
    kwargs, keywords = SEED.record_kwargs(
        SEED.rng_for("representative"), "representative", "dataset", 0)
    check("the seeder leaves the database-owned keywords_list alone",
          "keywords_list" not in kwargs, sorted(kwargs))
    check("the keywords of a record are names the seeder can link",
          keywords and all(word in SEED.KEYWORDS for word in keywords),
          keywords)
    seeder_source = SEED_PATH.read_text(encoding="utf-8")
    check("the seeder writes the keyword rows the subject filter joins",
          "ensure_keywords" in seeder_source
          and "keywords.through" in seeder_source)
    entries = []
    rng = SEED.rng_for("manifest-check")
    for index in range(100):
        kind = SEED.pick_kind(index, 100)
        _kwargs, record_keywords = SEED.record_kwargs(
            rng, "manifest-check", kind, index)
        entries.append({
            "id": SEED.file_identifier("manifest-check", kind, index),
            "kind": kind,
            "keyword": record_keywords[0],
        })
    manifest = SEED.build_manifest("manifest-check", entries)
    check("the manifest hands k6 only keywords the seeder links",
          manifest["keywords"]
          and set(manifest["keywords"]) <= set(SEED.KEYWORDS),
          manifest["keywords"][:3])
    k6_source = K6_SCRIPT.read_text(encoding="utf-8")
    check("k6 repeats the policy's duration floor instead of k6's default",
          "MIN_DURATION" in k6_source
          and "workload-missing:duration" in k6_source)


def test_the_purge_removes_the_stored_documents_from_the_media_storage():
    """The xml_backup files are media storage content, not only rows.

    Deleting only the rows leaves every ``xml_backup_file`` orphaned under
    ``xml_backup/``, so a "disposable" dataset littered the media root
    forever.
    """
    import inspect
    source = inspect.getsource(SEED.purge_dataset)
    check("purge deletes the stored documents from the storage",
          "default_storage" in source and "delete" in source)
    check("a missing file does not abort the purge",
          "FileNotFoundError" in source)


def test_the_seed_is_reproducible_and_disposable():
    other = load(SEEDER, "csw_seed_dataset_other")
    kwargs_a, keywords_a = SEED.record_kwargs(SEED.rng_for("representative"),
                                              "representative", "dataset", 7)
    kwargs_b, keywords_b = other.record_kwargs(other.rng_for("representative"),
                                               "representative", "dataset", 7)
    check("the same tier and index generate the same record on any host",
          kwargs_a == kwargs_b and keywords_a == keywords_b,
          {key: kwargs_a[key] for key in ("title", "date_stamp")})
    kwargs_c, _keywords = SEED.record_kwargs(SEED.rng_for("hundred-thousand"),
                                             "hundred-thousand", "dataset", 7)
    check("another tier is another dataset, not a copy",
          kwargs_c["file_identifier"] != kwargs_a["file_identifier"]
          and kwargs_c["code_space"] != kwargs_a["code_space"],
          (kwargs_c["code_space"], kwargs_a["code_space"]))
    check("every record carries its tier's disposal tag",
          kwargs_a["code_space"] == "urn:mrmap-1906:representative"
          and kwargs_a["file_identifier"].startswith(
              "urn:mrmap-1906:representative:"), kwargs_a["file_identifier"])
    check("a record is searchable and has keywords, a bbox and a date",
          kwargs_a["is_searchable"] is True and 1 <= len(keywords_a) <= 4
          and json.loads(
              kwargs_a["bounding_geometry"])["type"] == "MultiPolygon"
          and kwargs_a["date_stamp"].year >= 2016,
          sorted(kwargs_a))


def test_the_seed_mix_and_geometry_are_the_ones_the_benchmark_assumes():
    total = 1_000
    bounds = SEED.kind_boundaries(total)
    kinds = [SEED.pick_kind(index, total) for index in range(total)]
    counts = {kind: kinds.count(kind) for kind in sorted(set(kinds))}
    check("the realistic geoportal mix is contiguous and sums to the tier",
          bounds == [700, 900, 1000] and counts == {"dataset": 700,
                                                     "service": 200,
                                                     "application": 100},
          (bounds, counts))
    check("the kinds come in the block order the boundaries describe",
          kinds[0] == "dataset" and kinds[899] == "service"
          and kinds[999] == "application", kinds[::500])
    rng = SEED.rng_for("representative")
    geometries = [json.loads(SEED.geometry(rng)) for _ in range(200)]

    def inside_germany(polygon):
        ring = polygon["coordinates"][0][0]
        west, south = ring[0]
        east, north = ring[2]
        return west >= 4 and south >= 44 and east <= 16 and north <= 56

    check("every generated bbox lies in the German extent",
          all(inside_germany(item) for item in geometries),
          "the bbox scenario's hit rate would be an accident of the generator")
    check("the generated bboxes are areas, not points",
          all(item["coordinates"][0][0][2][0]
              > item["coordinates"][0][0][0][0] for item in geometries))
    check("every geometry is the MultiPolygon the coverage column is",
          all(item["type"] == "MultiPolygon" for item in geometries))


def test_the_stored_document_of_every_record_is_readable():
    # read_stored_documents serializes the backup of each record of a page, so
    # a malformed one fails the whole page (#912) and the benchmark would
    # measure error paths instead of the endpoint
    namespaces = {"gmd": "http://www.isotc211.org/2005/gmd",
                  "gco": "http://www.isotc211.org/2005/gco"}
    rng = SEED.rng_for("representative")
    for index in (0, 1, 999):
        kwargs, _keywords = SEED.record_kwargs(rng, "representative", "dataset",
                                               index)
        document = SEED.xml_backup_for(kwargs)
        try:
            root = ElementTree.fromstring(document)
        except ElementTree.ParseError as error:
            check(f"xml_backup of record {index} parses", False, str(error))
            continue
        def text_of(path):
            node = root.find(path, namespaces)
            return node.text if node is not None else None

        check(f"xml_backup of record {index} carries its identity",
              text_of("./gmd:fileIdentifier/gco:CharacterString")
              == kwargs["file_identifier"]
              and text_of("./gmd:identificationInfo/gmd:MD_DataIdentification"
                          "/gmd:citation/gmd:CI_Citation/gmd:title"
                          "/gco:CharacterString") == kwargs["title"]
              and text_of("./gmd:identificationInfo/gmd:MD_DataIdentification"
                          "/gmd:abstract/gco:CharacterString")
              == kwargs["abstract"]
              and "EX_GeographicBoundingBox" in ElementTree.tostring(
                  root, encoding="unicode"),
              (kwargs["title"], text_of("./gmd:fileIdentifier"
                                        "/gco:CharacterString")))
    # the geoportal vocabulary does contain ampersands, and that is exactly
    # where a hand-written document breaks
    ampersand = SEED.record_kwargs(SEED.rng_for("representative"),
                                   "representative", "dataset", 0)[0]
    ampersand = dict(ampersand, title="Wasser & Boden",
                     abstract="Fische & Schiffe <test>")
    ElementTree.fromstring(SEED.xml_backup_for(ampersand))
    check("a title with markup characters still yields a parseable document",
          True)


def test_the_manifest_hands_k6_what_python_generated():
    _code, out, _err = run(SEEDER, ["manifest", "--dataset", "representative"],
                           expect=0)
    manifest = json.loads(out)
    check("the manifest names the tier and its size",
          manifest["dataset"] == "representative"
          and manifest["count"] == SEED.TIERS["representative"],
          manifest["count"])
    check("k6 gets identifiers for the detail scenario",
          manifest["ids"] and all(identifier.startswith(
              "urn:mrmap-1906:representative:")
              for identifier in manifest["ids"]))
    check("k6 gets keywords for q and subject and both bboxes",
          manifest["keywords"] and manifest["anytext"] == SEED.COMMON_TEXT_WORD
          and set(manifest["bbox"]) == {"germany", "open_sea"},
          sorted(manifest["bbox"]))
    _code, _out, err = run(SEEDER, ["seed", "--dataset", "representative"],
                           expect=1)
    check("the seeder refuses to run outside a job-owned stack",
          "RUNNING_IN_CONTAINER" in err, err)


# ---------------------------------------------------------------------------
# the whole loop


def test_the_summary_and_the_ingest_must_name_the_same_experiment():
    # the identity is written twice -- once by k6, once by the ingest flags;
    # only a loud refusal keeps a cold run or a foreign arm from being filed
    # under a label it was never run under
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        _code, _out, err = ingest(store, "baseline", [summary_line("baseline")],
                                  directory=directory, run_id="r2", expect=1)
        check("a summary of another run is refused, naming both sides",
              "run=" in err and "r2" in err and "r1" in err, err)
        _code, _out, err = ingest(store, "baseline", [summary_line("facade")],
                                  directory=directory, expect=1)
        check("a foreign arm's summary cannot be ingested under this arm",
              "arm=" in err and "facade" in err, err)
        check("the refused batch wrote no rows beside the real ones",
              not Path(store).exists(), store)
    # the script must be told its identity too, so the two writers of it
    # cannot drift apart by omission
    source = K6_SCRIPT.read_text(encoding="utf-8")
    check("the k6 script refuses to default the run identity",
          "function required(" in source
          and all(f"required('{name}')" in source
                  for name in ("ARM", "DATASET", "CACHE", "RUN"))
          and "__ENV.CACHE ||" not in source)


def test_a_run_below_the_min_duration_is_flagged_not_trusted():
    """The duration axis is as binding as the scenario axes.

    Without the floor the runbook could name a 1 VU / 1s smoke run of #1906
    a benchmark; the gate must refuse the shorter run while accepting the
    policy's 30s floor.
    """
    from datetime import datetime, timezone
    with open(POLICY, encoding="utf-8") as handle:
        policy = json.load(handle)
    minimum = B.duration_seconds(policy["workload"]["min_duration"])
    check("the policy's floor is a duration the analyzer understands",
          minimum is not None, policy["workload"]["min_duration"])
    now = datetime.now(timezone.utc).isoformat()
    comparisons = [{
        "scenario": "q", "dataset": "1k", "cache": "warm", "vus": 20,
        "duration": "5s", "baseline": {"p95": 1.0},
        "candidate": {"p95": 1.0}, "samples": {"baseline": 2, "candidate": 2},
        "environment": {}, "observed_at": now, "provenance": {},
    }]
    short = B.workload_flags(comparisons, policy)
    check("a run below the floor is refused",
          any(flag.startswith("workload-missing:duration=5s")
              for flag in short), short)
    comparisons[0]["duration"] = "30s"
    ok = B.workload_flags(comparisons, policy)
    check("the floor itself passes and the other axes are untouched",
          not any(flag.startswith("workload-missing:duration")
                  for flag in ok)
          and any(flag.startswith("workload-missing:vu=100")
                  for flag in ok), ok)


def test_the_whole_loop_from_two_measured_arms_to_a_decision():
    with workdir() as directory:
        store = str(directory / "store.jsonl")
        measure_both(directory, store, scenarios=("q", "bbox"),
                     sampled={"baseline": both_caches((9_000_000, 300)),
                              "facade": both_caches((10_000_000, 310))})
        code, verdict, _out = gate(store, mode="block")
        check("a facade inside every SLO passes and exits 0",
              verdict["status"] == "pass" and code == 0, verdict)
        check("the verdict is the JSON a reviewer and a machine both read",
              verdict["schema"] == B.SCHEMA and verdict["kind"] == "verdict"
              and verdict["issue"] == 1906
              and verdict["baseline"] == "baseline"
              and verdict["candidate"] == "facade", verdict)
        check("every workload of the run got its own verdict",
              len(verdict["verdicts"]) == 4, verdict["verdicts"])
        text = report(store)
        check("the report shows both arms side by side",
              "baseline" in text and "facade" in text, text)
        check("the report shows the measured cost, not a blank",
              "cpu=9.00s" in text and "rss=300.00MiB" in text, text)
        check("cold and warm are separate verdicts, as the criterion asks",
              {verdict_item["cache"] for verdict_item in verdict["verdicts"]}
              == {"cold", "warm"}, verdict["verdicts"])


TESTS = [
    test_arms_of_one_workload_share_a_digest_and_are_compared,
    test_a_different_workload_is_never_averaged,
    test_repeats_of_one_group_collapse_to_one_line,
    test_the_policy_states_the_approved_slo_and_nothing_else,
    test_a_latency_regression_beyond_the_bound_fails_exactly_that_metric,
    test_throughput_is_a_floor_and_latency_a_ceiling,
    test_a_wrong_answer_fails_whatever_the_timings_say,
    test_the_gate_warns_by_default_and_blocks_only_when_told,
    test_an_arm_that_did_not_repeat_proves_nothing,
    test_repeats_that_disagree_are_not_trusted,
    test_an_unmeasured_number_is_disclosed_not_invented,
    test_resources_come_from_the_sampler_report_of_that_phase,
    test_a_resource_regression_fails_the_gate,
    test_arms_from_different_deployments_are_not_compared_on_resources,
    test_query_counts_are_joined_from_the_pinned_tests_not_guessed,
    test_a_missing_k6_is_one_disclosed_gap,
    test_the_analyzer_never_needs_k6_to_be_installed,
    test_the_decision_record_requires_the_whole_workload,
    test_the_k6_script_answers_the_same_workload_the_policy_names,
    test_the_seeder_targets_the_records_csw_filters_on,
    test_the_purge_removes_the_stored_documents_from_the_media_storage,
    test_the_seed_is_reproducible_and_disposable,
    test_the_seed_mix_and_geometry_are_the_ones_the_benchmark_assumes,
    test_the_stored_document_of_every_record_is_readable,
    test_the_manifest_hands_k6_what_python_generated,
    test_the_summary_and_the_ingest_must_name_the_same_experiment,
    test_a_run_below_the_min_duration_is_flagged_not_trusted,
    test_the_whole_loop_from_two_measured_arms_to_a_decision,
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
