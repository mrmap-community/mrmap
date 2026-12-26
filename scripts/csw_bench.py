#!/usr/bin/env python3
"""csw_bench: the judgement side of the #1906 CSWFacade benchmark.

#1906 compares the pygeoapi CSWFacade against the direct CSW endpoint of
MrMap. ``scripts/csw_bench.js`` generates the load; this tool turns what the
load generator and the sampler left behind into comparable measurements and
the decision the issue asks for: does the facade stay inside the SLOs of
the approved policy (p50 <= 110 %, p95 <= 120 %, p99 <= 125 % of the direct
CSW baseline, throughput >= 90 %, CPU and peak RSS <= 120 %), and with what
evidence.

Conventions are the ones the sibling tools established
(``scripts/task_perf_bench.py``, ``scripts/http_process_bench.py``,
``scripts/memory_regression.py``): JSONL records with a schema tag, a
workload digest both arms must share before anything is averaged across
them, evidence labels (a number is ``measured`` or absent -- never an
invented zero), a policy file as the one authoritative answer to "what
counts as a pass", and a report that never reddens a pull request by itself
until a human reviews the policy (epic #1387's standing decision).

Commands::

    python3 scripts/csw_bench.py ingest --summary runs/baseline.jsonl \
        [--samples runs/baseline-samples.jsonl] \
        --arm baseline --dataset representative --run r1 --out runs/measures.jsonl
    python3 scripts/csw_bench.py report  --store runs/measures.jsonl
    python3 scripts/csw_bench.py compare --store runs/measures.jsonl \
        --baseline baseline --candidate facade
    python3 scripts/csw_bench.py gate    --store runs/measures.jsonl \
        --baseline baseline --candidate facade \
        [--policy scripts/csw_bench_policy.json] [--policy-mode warn|block]

``ingest`` reads k6 summary lines written by ``scripts/csw_bench.js``'s
handleSummary (one measurement per scenario per run) and optionally the
phase records of ``scripts/stack_memory_profile sample`` (one per scenario,
run as ``sample --phase <scenario> --during 'k6 run ...'``), merging CPU and
peak RSS into the measurement of the same (arm, dataset, run, scenario).
A missing k6 summary is disclosed as the ``k6-unavailable`` flag with null
metrics -- a runner without k6 gets an honest report, not a fabricated one.
The per-request database query count is not observable from the HTTP side, so
it is never estimated here: ``ingest --queries`` joins counts measured where
they are, by the query-count parity tests of
``backend/tests/django/test_csw_get_records_paging.py``. The ratio is reported;
the gate for that property stays in the Django test, where it is observable.
"""
import argparse
import hashlib
import json
import os
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "mrmap.csw-bench.v1"
#: the reviewed SLO bounds live in the policy file, not in this code; the
#: default is absolute so the tool works from any working directory
DEFAULT_POLICY = REPO_ROOT / "scripts" / "csw_bench_policy.json"
MEASUREMENT_KIND = "measurement"
RESOURCE_KIND = "resource"
# the workload identity two measurements of one group share: what the
# endpoint is asked and how hard, never which arm answered it (the arm is
# the variable under test); runs distinguish repeats within a group
GROUP_FIELDS = ("dataset", "cache", "vus", "duration", "scenario")
RATIO_METRICS = ("p50_ms", "p95_ms", "p99_ms", "throughput",
                 "cpu_seconds", "peak_rss_mib", "queries_mean")


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help="normalize k6 summaries and "
                            "sampler phases into measurement records")
    ingest.add_argument("--summary", action="append", default=[],
                        help="k6 summary JSONL from csw_bench.js "
                             "(repeatable; may be missing -> k6-unavailable)")
    ingest.add_argument("--samples", action="append", default=[],
                        help="stack_memory_profile phase report(s) of this run")
    ingest.add_argument("--containers", action="append", default=[],
                        help="container name fragments whose CPU/RSS count "
                             "for this arm (e.g. --containers worker)")
    ingest.add_argument("--scenario",
                        help="scenario the sampled phase belongs to; "
                             "defaults to the phase name in the report")
    ingest.add_argument("--queries",
                        help="JSON object of scenario -> mean DB queries per "
                             "request, from the query-count pinned tests")
    ingest.add_argument("--env",
                        help="JSON object naming the deployment under test "
                             "(git_commit, kernel, ...); two arms must state "
                             "the same one to be compared on resources")
    ingest.add_argument("--arm", required=True)
    ingest.add_argument("--dataset", required=True)
    ingest.add_argument("--run", required=True)
    ingest.add_argument("--out", required=True, help="measurement store JSONL")
    ingest.set_defaults(func=cmd_ingest)

    report = sub.add_parser("report", help="print one arm's groups")
    report.add_argument("--store", required=True)
    report.add_argument("--arm")
    report.set_defaults(func=cmd_report)

    compare = sub.add_parser("compare", help="candidate over baseline ratios")
    compare.add_argument("--store", required=True)
    compare.add_argument("--baseline", required=True)
    compare.add_argument("--candidate", required=True)
    compare.set_defaults(func=cmd_compare)

    gate = sub.add_parser("gate", help="judge the comparison against policy")
    gate.add_argument("--store", required=True)
    gate.add_argument("--baseline", required=True)
    gate.add_argument("--candidate", required=True)
    gate.add_argument("--policy", default=DEFAULT_POLICY)
    gate.add_argument("--policy-mode", choices=("warn", "block"),
                      default=None,
                      help="default: the policy's block field; warn never "
                           "exits nonzero (epic #1387: no red check until a "
                           "human reviewed the policy)")
    gate.add_argument("--json", dest="json_out",
                      help="also write the verdict JSON here")
    gate.add_argument("--require-workload", action="store_true",
                      help="fail when a scenario, VU level or dataset tier "
                           "the policy names was never measured on both arms "
                           "(the invocation behind the decision record)")
    gate.set_defaults(func=cmd_gate)
    return parser


def read_jsonl(path):
    records = []
    try:
        with open(path, encoding="utf-8") as handle:
            for number, line in enumerate(handle, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError as error:
                    raise SystemExit(f"{path}:{number}: not JSON: {error}")
    except FileNotFoundError:
        raise SystemExit(f"no such file: {path}")
    return records


def write_jsonl(path, records):
    with open(path, "a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, sort_keys=True) + "\n")


def duration_seconds(value):
    """'30s' / '1m' / number -> seconds; None when the unit is unknown."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    try:
        return float(text)
    except ValueError:
        pass
    try:
        if text.endswith("ms"):
            return float(text[:-2]) / 1000.0
        if text.endswith("s"):
            return float(text[:-1])
        if text.endswith("m"):
            return float(text[:-1]) * 60.0
    except ValueError:
        return None
    return None


def workload_digest(record):
    """Fingerprint of the workload semantics two arms must share.

    The arm is deliberately absent: it is the variable under test. Everything
    that changes what the endpoint is asked -- tier, cache state, concurrency,
    duration, scenario -- must match before one number of one arm is compared
    to a number of the other.
    """
    canonical = json.dumps({key: record.get(key) for key in GROUP_FIELDS},
                           sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def measurement_from_summary_line(line):
    """Normalize one k6 handleSummary line; unknown fields stay absent."""
    record = {
        "schema": SCHEMA,
        "kind": MEASUREMENT_KIND,
        "arm": line["arm"],
        "dataset": line["dataset"],
        "cache": line["cache"],
        "run": line["run"],
        "scenario": line["scenario"],
        "vus": line["vus"],
        "duration": line["duration"],
        "p50_ms": line.get("p50_ms"),
        "p95_ms": line.get("p95_ms"),
        "p99_ms": line.get("p99_ms"),
        "mean_ms": line.get("mean_ms"),
        "requests": line.get("requests"),
        "error_rate": line.get("error_rate"),
        "bytes_mean": line.get("bytes_mean"),
        "correctness_errors": line.get("correctness_errors", 0),
        "queries_mean": None,  # not observable from HTTP; see the module doc
        "cpu_seconds": None,
        "peak_rss_mib": None,
        "telemetry": line.get("telemetry", "unavailable"),
        "env": line.get("env") or {},
        "evidence": {"latency": "measured", "resources": "unavailable"},
    }
    seconds = duration_seconds(record["duration"])
    requests = record["requests"]
    record["throughput"] = (requests / seconds
                            if requests is not None and seconds else None)
    record["digest"] = workload_digest(record)
    return record


# the host fingerprint stack_memory_profile records with a phase; two arms
# compared over CPU and RSS must have been sampled on one host
ENV_FINGERPRINT = ("project", "git_commit", "docker", "kernel",
                   "host_memory_total_mib", "cgroup_limit_mib",
                   "agent_client", "mcp_service", "model_service")


def resource_from_sample(record, arm, dataset, run, containers, scenario=None):
    """CPU seconds and peak RSS of one sampled phase of one arm.

    Reads a ``stack_memory_profile`` phase report: per container the cgroup
    CPU delta and the process RSS peaks. ``vmrss_peak`` is the honest RSS;
    the cgroup ``current_peak`` also counts page cache, so it only answers
    when no process was sampled. Numbers that are not in the report stay
    null -- an unavailable number is disclosed, never replaced by a zero.
    """
    buckets = record.get("containers") or {}
    selected = {name: bucket for name, bucket in buckets.items()
                if any(wanted in name for wanted in containers)}
    if not selected:
        return None
    cpu_seconds = None
    rss_bytes = None
    for bucket in selected.values():
        delta = bucket.get("cpu_usage_usec_delta")
        if delta is not None:
            cpu_seconds = (cpu_seconds or 0.0) + delta / 1_000_000.0
        bucket_rss = None
        for proc in (bucket.get("procs") or {}).values():
            vmrss = proc.get("vmrss_peak")
            if vmrss is not None:
                bucket_rss = max(bucket_rss or 0, vmrss)
        if bucket_rss is None:
            bucket_rss = bucket.get("current_peak")
        if bucket_rss is not None:
            rss_bytes = max(rss_bytes or 0, bucket_rss)
    if cpu_seconds is None and rss_bytes is None:
        return None
    environment = record.get("environment") or {}
    phase = record.get("phase")
    # a phase named "q-cold" says which cache state it load-tested and which
    # scenario produced it; a phase without such a suffix stays unnamed on
    # the cache axis and joins either measurement of the scenario
    cache = None
    if scenario is None:
        scenario = phase
        if phase:
            for state in ("cold", "warm"):
                if phase.endswith("-" + state):
                    cache = state
                    scenario = phase[: -len(state) - 1]
                    break
    return {
        "schema": SCHEMA,
        "kind": RESOURCE_KIND,
        "arm": arm,
        "dataset": dataset,
        "run": run,
        "scenario": scenario,
        "cache": cache or "",
        "phase": phase,
        "cpu_seconds": cpu_seconds,
        "peak_rss_mib": (round(rss_bytes / (1024 * 1024), 1)
                         if rss_bytes is not None else None),
        "env": {key: environment[key] for key in ENV_FINGERPRINT
                if environment.get(key) is not None},
    }


def read_phase_reports(path):
    """The reports in one file: the sampler writes a single JSON object per
    phase file, a JSONL of such objects is accepted for concatenated runs."""
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    try:
        report = json.loads(text)
    except json.JSONDecodeError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    return [report]


def cmd_ingest(args):
    measurements = []
    # a summary that was never written is k6 not having run, not a corrupt
    # file; the run is still recorded, with the gap in its name
    missing = [path for path in args.summary if not os.path.exists(path)]
    for path in args.summary:
        if path in missing:
            continue
        for line in read_jsonl(path):
            if line.get("kind") != MEASUREMENT_KIND:
                continue
            record = measurement_from_summary_line(line)
            # the identity on the line is what k6 was told at run time; if it
            # is not the identity this batch is ingested under, either the
            # wrong file or the wrong flags are in play. Say so here -- rows
            # with a second identity would sit in the store beside the real
            # ones, never join their samples, and quietly halve every group
            for field, declared in (("arm", args.arm),
                                    ("dataset", args.dataset),
                                    ("run", args.run)):
                if record[field] != declared:
                    raise SystemExit(
                        f"{path}: the summary says {field}="
                        f"{record[field]!r} but this ingest declares "
                        f"{declared!r}; the k6 run and the ingest must name "
                        "the same experiment")
            measurements.append(record)
    queries = json.loads(args.queries) if args.queries else {}
    declared_env = json.loads(args.env) if args.env else {}
    resources = []
    for path in args.samples:
        for report in read_phase_reports(path):
            resource = resource_from_sample(
                report, args.arm, args.dataset, args.run,
                args.containers, args.scenario)
            if resource is not None:
                resources.append(resource)
    for record in measurements:
        if declared_env:
            record["env"] = {**record.get("env", {}), **declared_env}
        match = next((i for i, resource in enumerate(resources)
                      if resource["arm"] == record["arm"]
                      and resource["dataset"] == record["dataset"]
                      and resource["run"] == record["run"]
                      and resource["scenario"] == record["scenario"]
                      and resource["cache"] in ("", record["cache"])), None)
        if match is not None:
            resource = resources.pop(match)
            record["cpu_seconds"] = resource["cpu_seconds"]
            record["peak_rss_mib"] = resource["peak_rss_mib"]
            record["env"] = {**record.get("env", {}), **resource["env"]}
            record["evidence"]["resources"] = "measured"
        if record["scenario"] in queries:
            # the per-request query counts belong to the pinned Django tests,
            # not to HTTP observation; the runbook joins them in here
            record["queries_mean"] = queries[record["scenario"]]
            record["evidence"]["queries"] = "measured"
    extra = []
    for resource in resources:
        extra.append({
            "schema": SCHEMA, "kind": "flag", "arm": resource["arm"],
            "dataset": resource["dataset"], "run": resource["run"],
            "flag": "sample-unmatched:"
                    f"{resource['scenario']}/{resource['phase']}",
        })
    if not measurements:
        # an empty or missing summary is one disclosed measurement-less run,
        # so report and gate can name the gap instead of pretending silence
        # is a pass
        extra.append({
            "schema": SCHEMA, "kind": "flag", "arm": args.arm,
            "dataset": args.dataset, "run": args.run,
            "flag": "k6-unavailable",
        })
    write_jsonl(args.out, measurements + extra)
    print(json.dumps({"ingested": len(measurements),
                      "k6": "available" if measurements else "unavailable",
                      "arm": args.arm, "run": args.run}, sort_keys=True))
    return 0


def load_measurements(path):
    all_records = read_jsonl(path)
    records = [record for record in all_records
               if record.get("kind") == MEASUREMENT_KIND]
    flags = [record for record in all_records
             if record.get("kind") == "flag"]
    return records, flags


def group_key(record):
    """The arm plus the workload: measurements of one arm's one workload."""
    return (record.get("arm"),) + workload_key(record)


def median_and_cv(values):
    present = [value for value in values if value is not None]
    if not present:
        return None, None, 0
    median = statistics.median(present)
    if len(present) < 2 or median == 0:
        return median, None, len(present)
    mean = statistics.fmean(present)
    cv = statistics.pstdev(present) / mean if mean else None
    return median, cv, len(present)


def workload_key(record):
    return tuple(record.get(field) for field in GROUP_FIELDS)


def summarize_group(records):
    """One line of report per group: median across runs, variance, disclosure."""
    summary = {field: value for field, value in
               zip(GROUP_FIELDS, workload_key(records[0]))}
    summary["arm"] = records[0].get("arm")
    runs = sorted({record["run"] for record in records})
    summary["runs"] = len(runs)
    summary["digest"] = records[0].get("digest")
    for metric in ("p50_ms", "p95_ms", "p99_ms", "throughput",
                   "error_rate", "bytes_mean", "cpu_seconds", "peak_rss_mib",
                   "queries_mean"):
        values = [record.get(metric) for record in records]
        median, cv, count = median_and_cv(values)
        summary[metric] = median
        summary[metric + "_cv"] = cv
        summary[metric + "_samples"] = count
    summary["correctness_errors"] = sum(
        record.get("correctness_errors") or 0 for record in records)
    # the host fingerprint of the sampled phase, if any run carried one;
    # two arms whose numbers come from different commits are not comparable
    # on CPU and RSS, and build_comparison turns that into a flag
    summary["env"] = next((record.get("env") for record in records
                           if record.get("env")), {})
    summary["telemetry"] = ("otel" if any(
        record.get("telemetry") == "otel" for record in records)
        else "unavailable")
    summary["evidence"] = {
        "latency": ("measured" if summary["p50_ms"] is not None
                    else "unavailable"),
        "resources": ("measured" if summary["cpu_seconds"] is not None
                      else "unavailable"),
    }
    return summary


def group_measurements(records):
    groups = {}
    for record in records:
        groups.setdefault(group_key(record), []).append(record)
    return {key: summarize_group(items) for key, items in groups.items()}


def fmt(value, suffix=""):
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.2f}{suffix}"
    return f"{value}{suffix}"


def cmd_report(args):
    records, flags = load_measurements(args.store)
    groups = group_measurements(records)
    lines = []
    for key in sorted(groups, key=lambda k: [str(part) for part in k]):
        summary = groups[key]
        if args.arm and summary["arm"] != args.arm:
            continue
        lines.append(
            f"{summary['arm']:>8} {summary['dataset']:>22} "
            f"{summary['cache']:>4} vus={summary['vus']:>3} "
            f"{summary['scenario']:>12} runs={summary['runs']} "
            f"p50={fmt(summary['p50_ms'], 'ms')} "
            f"p95={fmt(summary['p95_ms'], 'ms')} "
            f"p99={fmt(summary['p99_ms'], 'ms')} "
            f"rps={fmt(summary['throughput'])} "
            f"err={fmt(summary['error_rate'])} "
            f"cpu={fmt(summary['cpu_seconds'], 's')} "
            f"rss={fmt(summary['peak_rss_mib'], 'MiB')} "
            f"q={fmt(summary['queries_mean'])} "
            f"correctness_errors={summary['correctness_errors']}")
    if not lines:
        print("no measurements in the store")
    print("\n".join(lines))
    for flag in flags:
        print(f"flag: {flag['arm']}/{flag['run']}: {flag['flag']}")
    return 0


def ratios(baseline, candidate):
    """Candidate-over-baseline ratio per metric; null when either side is null."""
    result = {}
    for metric in RATIO_METRICS:
        base = baseline.get(metric)
        cand = candidate.get(metric)
        if base in (None, 0) or cand is None:
            result[metric] = None
        else:
            result[metric] = cand / base
    return result


def comparable(baseline_groups, candidate_groups):
    """Yield (key, baseline_summary, candidate_summary) for every group.

    A comparison requires the same workload on both arms -- the digest of
    #1613's rule that a candidate and a baseline from different workloads
    are never averaged. A group that exists on one arm only is yielded with
    the missing side as None; build_comparison turns that into a flag naming
    the workload, so a report can say what was not run instead of hushing it.
    """
    keys = set(baseline_groups) | set(candidate_groups)
    for key in sorted(keys, key=lambda item: [str(part) for part in item]):
        yield key, baseline_groups.get(key), candidate_groups.get(key)


def workload_name(key):
    return "/".join(str(part) for part in key)


def environment_mismatch(baseline_env, candidate_env):
    """Fingerprint fields both sides state and state differently.

    A field only one arm recorded is a disclosure, not a disagreement; the
    report shows what is known and the runbook asks for the full fingerprint.
    """
    return sorted(
        field for field, value in (baseline_env or {}).items()
        if value is not None and (candidate_env or {}).get(field) is not None
        and (candidate_env or {})[field] != value)


def build_comparison(records, baseline_arm, candidate_arm):
    groups = group_measurements(records)
    # the arm is dropped from the key here: two groups are the same workload
    # when their workload keys agree, whatever arm answered them
    baseline_groups = {key[1:]: summary for key, summary in groups.items()
                       if summary["arm"] == baseline_arm}
    candidate_groups = {key[1:]: summary for key, summary in groups.items()
                        if summary["arm"] == candidate_arm}
    comparisons = []
    flags = []
    for key, baseline, candidate in comparable(baseline_groups,
                                               candidate_groups):
        scenario = key[GROUP_FIELDS.index("scenario")]
        if baseline is None:
            flags.append(f"missing-baseline:{workload_name(key)}")
            continue
        if candidate is None:
            flags.append(f"missing-candidate:{workload_name(key)}")
            continue
        for field in environment_mismatch(baseline.get("env"),
                                          candidate.get("env")):
            # arms measured on different hosts or commits: the latency of one
            # is not a yardstick for the resources of the other
            flags.append(f"environment-mismatch:{field}:"
                         f"{workload_name(key)}")
        if not baseline.get("env") and not candidate.get("env"):
            # neither arm named its host; the numbers stand but the verdict
            # does not, until the runbook's sampled run says otherwise
            flags.append(f"environment-unverified:{workload_name(key)}")
        comparisons.append({
            "scenario": scenario,
            "dataset": key[GROUP_FIELDS.index("dataset")],
            "cache": key[GROUP_FIELDS.index("cache")],
            "vus": key[GROUP_FIELDS.index("vus")],
            "duration": key[GROUP_FIELDS.index("duration")],
            "baseline": {metric: baseline.get(metric)
                         for metric in RATIO_METRICS},
            "candidate": {metric: candidate.get(metric)
                          for metric in RATIO_METRICS},
            "ratios": ratios(baseline, candidate),
            "candidate_correctness_errors":
                candidate.get("correctness_errors", 0),
            "runs": {"baseline": baseline.get("runs", 0),
                     "candidate": candidate.get("runs", 0)},
            "cv": {metric: candidate.get(metric + "_cv")
                   for metric in RATIO_METRICS},
        })
    return comparisons, flags


def cmd_compare(args):
    records, _flags = load_measurements(args.store)
    comparisons, flags = build_comparison(records, args.baseline,
                                          args.candidate)
    print(json.dumps({"comparisons": comparisons, "flags": flags},
                     sort_keys=True, indent=2))
    return 0


def workload_flags(comparisons, policy):
    """The shape of #1906 as a checklist, not an aspiration.

    The decision record is only complete when every scenario, VU level and
    dataset tier the policy names was measured on both arms; a partial run
    is a legitimate exploration but must not read as the benchmark.
    """
    required = policy.get("workload", {})
    flags = []
    # the runbook repeats the policy's floor to k6 as MIN_DURATION; a run
    # shorter than that is an exploration, not a measurement, and must not
    # fill the matrix of the decision record
    minimum = duration_seconds(required.get("min_duration"))
    if minimum is not None:
        for comparison in comparisons:
            seconds = duration_seconds(comparison.get("duration"))
            if seconds is not None and seconds < minimum:
                flags.append(f"workload-missing:duration="
                             f"{comparison['duration']}")
    # the comparison names its axes per the measurement record, the policy
    # lists them in the plural, and the flag names one missing value
    for axis, listed in (("scenario", "scenarios"), ("vu", "vus"),
                         ("dataset", "datasets")):
        key = "vus" if axis == "vu" else axis
        present = {comparison[key] for comparison in comparisons}
        for value in required.get(listed, []):
            if value not in present:
                flags.append(f"workload-missing:{axis}={value}")
    return flags


def judge(comparisons, policy, baseline_arm, candidate_arm, flags=()):
    """One verdict per scenario plus the overall status.

    A ratio gate passes when the ratio is inside its bound; a metric whose
    number is unavailable cannot pass silently -- it is listed as
    ``unavailable`` and the stability rule of the policy decides whether
    unavailable fails the run (``fail_on_unavailable``). Comparison flags
    (a missing arm, a digest mismatch) always accompany the verdict.
    """
    stability = policy.get("stability", {})
    min_repeats = stability.get("min_repeats", 1)
    max_cv = stability.get("max_coefficient_of_variation")
    fail_on_unavailable = stability.get("fail_on_unavailable", False)
    gates = policy.get("gates", {})
    verdicts = []
    overall = "pass"
    for comparison in comparisons:
        reasons = []
        states = {}
        if comparison["candidate_correctness_errors"]:
            reasons.append("candidate-incorrect")
        if comparison["runs"]["baseline"] < min_repeats:
            reasons.append("baseline-repeats-insufficient")
        if comparison["runs"]["candidate"] < min_repeats:
            reasons.append("candidate-repeats-insufficient")
        for metric, rule in gates.items():
            ratio = comparison["ratios"].get(metric)
            if ratio is None:
                states[metric] = "unavailable"
                if fail_on_unavailable:
                    reasons.append(f"unavailable:{metric}")
                continue
            bound = rule.get("max")
            floor = rule.get("min")
            if bound is not None and ratio > bound:
                states[metric] = "fail"
                reasons.append(f"{metric}={ratio:.3f}>{bound}")
            elif floor is not None and ratio < floor:
                states[metric] = "fail"
                reasons.append(f"{metric}={ratio:.3f}<{floor}")
            else:
                states[metric] = "pass"
        if max_cv is not None:
            unstable = [metric for metric, cv in comparison["cv"].items()
                        if cv is not None and cv > max_cv]
            if unstable:
                reasons.append("unstable:" + ",".join(sorted(unstable)))
        status = "fail" if reasons else "pass"
        if status == "fail":
            overall = "fail"
        verdicts.append({
            "scenario": comparison["scenario"],
            "dataset": comparison["dataset"],
            "cache": comparison["cache"],
            "vus": comparison["vus"],
            "status": status,
            "metrics": states,
            "reasons": reasons,
        })
    if comparisons and flags:
        # a scenario that could not be compared (missing arm, digest
        # mismatch) makes the benchmark incomplete, and an incomplete
        # benchmark is not a pass
        overall = "fail"
    return {
        "schema": SCHEMA,
        "kind": "verdict",
        "issue": policy.get("issue"),
        "baseline": baseline_arm,
        "candidate": candidate_arm,
        "status": overall if comparisons else "no-comparable-workload",
        "flags": sorted(set(flags)),
        "verdicts": verdicts,
        "policy_reviewed": policy.get("reviewed", False),
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def load_policy(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        raise SystemExit(f"policy not found: {path}")


def cmd_gate(args):
    records, store_flags = load_measurements(args.store)
    comparisons, comparison_flags = build_comparison(
        records, args.baseline, args.candidate)
    flags = list(comparison_flags)
    for store_flag in store_flags:
        if store_flag.get("arm") in (args.baseline, args.candidate):
            flags.append(f"{store_flag['flag']}:{store_flag['arm']}")
    policy = load_policy(args.policy)
    if args.require_workload:
        flags.extend(workload_flags(comparisons, policy))
    verdict = judge(comparisons, policy, args.baseline, args.candidate,
                    flags=flags)
    mode = args.policy_mode or ("block" if policy.get("block")
                                and policy.get("reviewed") else "warn")
    verdict["mode"] = mode
    text = json.dumps(verdict, sort_keys=True, indent=2)
    print(text)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    if mode == "block" and verdict["status"] != "pass":
        return 1
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
