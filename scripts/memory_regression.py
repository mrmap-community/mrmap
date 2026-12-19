#!/usr/bin/env python3
"""memory_regression: is this tree's memory cost the one we agreed on? (#1623)

Host-side analysis of the runtime-memory epic (#1612); run it as
``python3 scripts/memory_regression.py <command> ...`` from the repository
root. Standard library only - the measurements themselves are taken by
``scripts/stack_memory_profile`` (the cgroup and /proc reads) and
``scripts/http_process_bench.py`` (the seeded HTTP and WebSocket load), this
only reads what those two wrote and judges it.

Why a third tool when the two above already report
---------------------------------------------------
A phase report answers "how much did this run use". An issue answers a
different question: "does this branch cost more memory than the one it
competes with, and did the workloads slow down while paying for it". That
question has three parts the phase report cannot answer on its own:

  * **comparability** - the two runs must describe the *same workload* over
    the *same data* on the *same kind of host*, or the diff is a story
    (#1054's lesson: summing numbers that were never comparable is how a
    measurement becomes an argument). So a record carries a workload digest
    and an environment fingerprint, and `compare` refuses on mismatch.
  * **judgement** - a number is not a verdict. The thresholds live in one
    policy file, `scripts/memory_regression_policy.json`, so a reviewer reads
    one file to know what "regression" means here, and an intentional
    increase is approved *there* rather than argued per pull request.
  * **what must not be compared** - a host that ran the AI agent client, an
    MCP server or a model service beside the stack measured a different
    machine. Those runs are labelled and flagged incomparable, never quietly
    averaged in (issue #1623: external host/agent changes are excluded or
    flagged).

What a record is
----------------
One line of JSON per measured workload run, appended to a JSONL file: the
phases of that run (cold-start, warmed-idle, seeded api-load, concurrent
monitoring/harvesting/update, test workloads), the per-container and stack
memory of each phase, the latency and throughput of the load phases, and the
environment that produced them. `record` builds it from the phase files and
bench reports the operator already has; nothing here reads a live stack, so
the judgement is reproducible offline and reviewable as an artifact.

Read the units the way #1613 defined them: *charge* is what the cgroup costs
the host (memory.current, reclaimable cache included), *committed* is what
cannot be given back (memory.peak-informed swap+anon), shared memory is
reclaimable-or-shared and never physical on its own, and PSS is only ever
reported when it was actually readable - a summed shared RSS is not a PSS and
this tool never makes one.
"""

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY = REPO_ROOT / "scripts" / "memory_regression_policy.json"

# The phases an issue's workload run is expected to carry. A record may hold
# fewer (a core-mode run has no harvesting tier to stress) but `compare`
# judges the intersection and says what was missing.
PHASES = ("cold-start", "warmed-idle", "api-load", "concurrent", "tests")

# Which direction of a metric change is the bad one. Only these metrics are
# judged; anything else a record carries is context, not verdict.
METRICS = {
    "stack.charge_peak_mib": "up",
    "stack.charge_p50_mib": "up",
    "stack.committed_peak_mib": "up",
    "stack.committed_p50_mib": "up",
    "container.charge_peak_mib": "up",
    "container.committed_peak_mib": "up",
    "container.rss_peak_mib": "up",
    "container.pss_peak_mib": "up",
    "http.p50_ms": "up",
    "http.p95_ms": "up",
    "http.rps": "down",
}

MIB = 1024 * 1024


def die(message, code=2):
    print(f"memory_regression: {message}", file=sys.stderr)
    raise SystemExit(code)


def now_iso():
    return (datetime.datetime.now(datetime.timezone.utc)
            .isoformat(timespec="seconds"))


def parse_now(value):
    """`--now` exists so a review decision is provable against a date, and so
    the checks of this repository answer without depending on the clock."""
    if not value:
        return now_iso()
    try:
        datetime.datetime.fromisoformat(value)
    except ValueError:
        die(f"--now {value!r} is not an ISO-8601 timestamp")
    return value


def to_mib(value_bytes, digits=1):
    return None if value_bytes is None else round(value_bytes / MIB, digits)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def percentile(values, q):
    """Nearest-rank percentile - the same reading `stack_memory_profile`
    gives, so a phase file and a record never disagree about "p50"."""
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(round(q * (len(ordered) - 1)))))
    return ordered[index]


def median(values):
    values = [v for v in values if v is not None]
    return round(statistics.median(values), 2) if values else None


def coefficient_of_variation(values):
    """The spread of a metric across the repeats of one arm. Two samples of a
    2 % spread prove less than three samples of the same spread, and a metric
    that wanders by 40 % cannot support a verdict at all (#1387's rule that
    the sample size decides whether a number is evidence)."""
    values = [v for v in values if v is not None]
    if len(values) < 2:
        return None
    mean = statistics.fmean(values)
    if not mean:
        return None
    return round(statistics.stdev(values) / mean, 3)


# ------------------------------------------------------------------ records

def load_records(paths, arm=None):
    """The workload records of one or more JSONL files; a malformed line is an
    error naming the line, not a stack trace, because these files are
    hand-assembled. One file per arm is the usual shape - an issue PR uploads
    one artifact per measured arm - so the arms do not have to be concatenated
    by hand first, which is a step an operator can get wrong."""
    if isinstance(paths, (str, Path)):
        paths = [paths]
    records = []
    for path in paths:
        try:
            handle = open(path, encoding="utf-8")
        except OSError as exc:
            die(f"cannot read {path}: {exc.strerror}")
        with handle:
            for number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError as exc:
                    die(f"{path}:{number} is not JSON ({exc})")
                if not isinstance(record, dict) or record.get("kind") != "workload":
                    die(f"{path}:{number} is not a workload record "
                        "(kind must be 'workload'; only `record` writes these)")
                validate_record(record, f"{path}:{number}")
                if arm is None or record.get("arm") == arm:
                    records.append(record)
    if not records:
        joined = " ".join(str(path) for path in paths)
        die(f"{joined} holds no record for arm {arm!r}"
            if arm else f"{joined} holds no workload record")
    return records


def validate_record(record, source):
    """A record that cannot be judged must not be judged; it must explain
    itself. The required keys are the ones the verdict reads."""
    problems = []
    for key in ("arm", "workload", "mode", "server_profile", "phases",
                "fixture", "memory", "environment"):
        if key not in record:
            problems.append(f"missing {key}")
    if record.get("mode") not in ("core", "full"):
        problems.append("mode must be 'core' or 'full'")
    if record.get("server_profile") not in ("production", "development"):
        problems.append("server_profile must be 'production' or 'development'")
    if not isinstance(record.get("phases"), list) or not record["phases"]:
        problems.append("phases must be a non-empty list")
    else:
        unknown = [p for p in record["phases"] if p not in PHASES]
        if unknown:
            problems.append(f"unknown phases {unknown} (known: {list(PHASES)})")
    if not isinstance(record.get("memory"), dict) or not record["memory"]:
        problems.append("memory must hold at least one phase")
    else:
        for phase, block in record["memory"].items():
            if phase not in PHASES:
                problems.append(f"memory holds unknown phase {phase!r}")
            if not isinstance(block, dict) or "stack" not in block:
                problems.append(f"memory[{phase!r}] has no stack totals")
    fixture = record.get("fixture")
    if not isinstance(fixture, dict) or not fixture.get("digest"):
        problems.append("fixture.digest is required: an unlabelled data state "
                        "is how an empty database became an api-load baseline")
    if not isinstance(record.get("environment"), dict):
        problems.append("environment must record host, kernel, docker and "
                        "the agent/service labels")
    if problems:
        die(f"{source}: record of arm {record.get('arm')!r} is not judgeable: "
            + "; ".join(problems))
    return record


def workload_identity(record):
    """The five things that make two runs the same experiment. The environment
    is deliberately *not* part of it: the candidate runs on a different commit
    by definition, and its host is judged separately by `environment_diff`."""
    return {
        "workload": record.get("workload"),
        "mode": record.get("mode"),
        "server_profile": record.get("server_profile"),
        "phases": sorted(record.get("phases") or []),
        "fixture": record.get("fixture"),
        "load_plan": record.get("load_plan"),
    }


def workload_digest(record):
    return hashlib.sha256(canonical(workload_identity(record)).encode()
                          ).hexdigest()[:12]


def host_memory_total_mib(proc_root="/proc"):
    """MemTotal of the host the sampler ran on. #1613's 16 GiB agent cgroup and
    the 32 GiB development host are different environments and must never be
    averaged; the number makes that visible in the fingerprint."""
    try:
        with open(Path(proc_root) / "meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemTotal:"):
                    fields = line.split()
                    if len(fields) >= 2 and fields[1].isdigit():
                        return round(int(fields[1]) / 1024)
    except OSError:
        pass
    return None


def tri_state(value):
    """How the operator declares what ran beside the stack. `None` (unknown)
    is honest and stays a limitation flag; a true value makes the run
    incomparable for memory, because the agent's own footprint is exactly the
    external change #1623 says to exclude. A declaration that cannot be read
    is unknown, never a silent "no": an unreadable label must not be what
    certifies a measurement as agent-free."""
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return None


def probe_environment(project, proc_root="/proc"):
    """The fingerprint `record` stamps. git_commit comes from the tree, the
    agent labels come from the operator's environment: an unlabelled run is
    reported as unverified, never as clean."""
    env = {
        "project": project,
        "git_commit": None,
        "docker": None,
        "kernel": os.uname().release,
        "hostname": os.uname().nodename,
        "host_memory_total_mib": host_memory_total_mib(proc_root),
        "agent_client": tri_state(os.environ.get("MRMAP_MEASURE_AGENT_CLIENT")),
        "mcp_service": tri_state(os.environ.get("MRMAP_MEASURE_MCP_SERVICE")),
        "model_service": tri_state(os.environ.get("MRMAP_MEASURE_MODEL_SERVICE")),
        "cgroup_limit_mib": None,
    }
    limit_path = Path(proc_root) / "self" / "cgroup"
    try:
        with open(limit_path, encoding="utf-8") as handle:
            cgroup_rel = handle.read().strip().splitlines()[0].split(":", 1)[-1]
        for candidate in (Path("/sys/fs/cgroup") / cgroup_rel / "memory.max",
                          Path("/sys/fs/cgroup") / "memory.max"):
            try:
                with open(candidate, encoding="utf-8") as handle:
                    text = handle.read().strip()
            except OSError:
                continue
            if text.isdigit():
                env["cgroup_limit_mib"] = round(int(text) / MIB)
                break
    except (OSError, IndexError):
        pass
    return env


def environment_diff(baseline, candidate, must_match):
    """The keys both arms must agree on, with the values that disagree.

    A key one arm records and the other does not is a *gap*, not a match:
    comparing a run that knows its host memory against one that does not is
    exactly the silent apples-to-oranges the fingerprint exists to prevent. A
    key neither arm records is not a gap - two arms can only be compared on
    what at least one of them measured, and a key both omitted cannot have
    differed."""
    mismatches, gaps = [], []
    for key in must_match:
        left, right = baseline.get(key), candidate.get(key)
        if (key in baseline) != (key in candidate):
            gaps.append(key)
        elif key in baseline and left != right:
            mismatches.append({"key": key, "baseline": left, "candidate": right})
    return mismatches, gaps


def arm_env_violations(records, must_match):
    """Whether every repeat of one arm describes the same environment.

    Aggregation only means anything when the records aggregated are the same
    kind of measurement, so the fingerprint is validated against every repeat,
    not the first row of the file: which repeat happens to be line 1 is an
    accident of how the artifact was assembled. Only the keys the policy
    requires to match are judged - what may differ is the policy's decision,
    not this function's. Returns (mismatches, gaps) using the arm's first
    repeat as the reference; empty when the arm is internally consistent."""
    reference = records[0].get("environment") or {}
    mismatches, gaps = [], []
    for record in records[1:]:
        env = record.get("environment") or {}
        for key in must_match:
            if (key in reference) != (key in env):
                if key not in gaps:
                    gaps.append(key)
            elif key in reference and reference[key] != env.get(key):
                entry = {"key": key, "reference": reference[key],
                         "repeat": env.get(key),
                         "repeat_no": record.get("repeat")}
                if entry not in mismatches:
                    mismatches.append(entry)
    return mismatches, gaps


# ------------------------------------------------------------------ sampling

def read_json_lines(path):
    records = []
    try:
        with open(path, encoding="utf-8") as handle:
            for number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    records.append(json.loads(line))
                except ValueError as exc:
                    die(f"{path}:{number} is not JSON ({exc})")
    except OSError as exc:
        die(f"cannot read {path}: {exc.strerror}")
    return records


def phase_from_sample(phase, path):
    """Translate one `stack_memory_profile` phase file into the record's
    memory block. Bytes become MiB here, once, so a verdict never repeats a
    unit conversion (and never gets it wrong twice)."""
    runs = read_json_lines(path)
    if not runs:
        die(f"{path} holds no sample of phase {phase!r}")
    run = runs[-1]
    containers = {}
    oom_kills = 0
    cpu_usec = 0
    throttled_usec = 0
    for name, block in (run.get("containers") or {}).items():
        procs = []
        for comm, row in sorted((block.get("procs") or {}).items()):
            rss = row.get("vmrss_peak")
            procs.append({
                "comm": comm,
                "processes": row.get("processes"),
                "rss_peak_mib": to_mib(rss),
                "anon_mib": to_mib(row.get("anon")),
                "file_mib": to_mib(row.get("file")),
                "shmem_mib": to_mib(row.get("shmem")),
                # None when smaps_rollup was not readable (an unprivileged
                # container reads EPERM there) - never replaced by a sum
                "pss_peak_mib": to_mib(row.get("pss_peak")),
            })
        oom_kills += block.get("oom_kill_delta") or 0
        cpu_usec += block.get("cpu_usage_usec_delta") or 0
        throttled_usec += block.get("cpu_throttled_usec_delta") or 0
        containers[name] = {
            "charge_p50_mib": to_mib(block.get("current_p50")),
            "charge_peak_mib": to_mib(block.get("current_peak")),
            "committed_p50_mib": to_mib(block.get("committed_p50")),
            "committed_peak_mib": to_mib(block.get("committed_peak")),
            "anon_p50_mib": to_mib(block.get("anon_p50")),
            "file_p50_mib": to_mib(block.get("file_p50")),
            "oom_kill_delta": block.get("oom_kill_delta") or 0,
            "cpu_usec_delta": block.get("cpu_usage_usec_delta") or 0,
            "cpu_throttled_usec_delta": block.get("cpu_throttled_usec_delta") or 0,
            "procs": procs,
        }
    sampler = run.get("sampler_cgroup") or {}
    oom_kills += sampler.get("oom_kill_delta") or 0
    return {
        "samples": run.get("samples"),
        "elapsed_seconds": run.get("elapsed_seconds"),
        "pss_enabled": bool(run.get("pss_enabled")),
        "pss_available": any(p["pss_peak_mib"] is not None
                             for c in containers.values() for p in c["procs"]),
        "containers": containers,
        "stack": {
            "charge_p50_mib": to_mib(run.get("stack_sum_current_p50")),
            "charge_peak_mib": to_mib(run.get("stack_sum_current_peak")),
            "committed_p50_mib": to_mib(run.get("stack_sum_committed_p50")),
            "committed_peak_mib": to_mib(run.get("stack_sum_committed_peak")),
        },
        "oom_kill_total": oom_kills,
        "cpu_usec_total": cpu_usec,
        "cpu_throttled_usec_total": throttled_usec,
        "lost_containers": run.get("lost_containers") or [],
    }


def http_from_bench(path, arm, phase):
    """The latency and throughput of one seeded load phase, from the JSONL
    `scripts/http_process_bench.py load` appended to. The last record wins:
    the operator re-runs a phase that was disturbed, and the re-run is the
    measurement."""
    matches = [r for r in read_json_lines(path)
               if r.get("kind") == "load" and r.get("arm") == arm
               and (phase is None or r.get("phase") == phase)]
    if not matches:
        die(f"{path} holds no load record for arm {arm!r} phase {phase!r}")
    record = matches[-1]
    overall = (record.get("http") or {}).get("overall") or {}
    ws = record.get("ws")
    return {
        "p50_ms": overall.get("p50_ms"),
        "p95_ms": overall.get("p95_ms"),
        "p99_ms": overall.get("p99_ms"),
        "rps": overall.get("rps"),
        "ok": overall.get("ok"),
        "errors": overall.get("errors"),
        "requests": record.get("requests"),
        "concurrency": record.get("concurrency"),
        "endpoints": record.get("endpoints"),
        "ws_open_at_end": None if ws is None else ws.get("open_at_end"),
        "ws_count": None if ws is None else ws.get("count"),
        "notes": record.get("notes"),
    }


def cmd_record(args):
    """Assemble one workload record from the artifacts the operator measured.

    Everything is read from files: `record` never touches a live stack, so a
    record can be re-derived from its artifacts and the derivation is auditable.
    """
    phases, memory, http, load_plan = [], {}, {}, {}
    for spec in args.sample or []:
        phase, sep, path = spec.partition("=")
        if not sep:
            die(f"--sample wants PHASE=FILE, got {spec!r}")
        if phase not in PHASES:
            die(f"unknown phase {phase!r} (known: {list(PHASES)})")
        phases.append(phase)
        memory[phase] = phase_from_sample(phase, path)
    for spec in args.bench or []:
        phase, sep, path = spec.partition("=")
        if not sep:
            die(f"--bench wants PHASE=FILE, got {spec!r}")
        if phase not in phases:
            die(f"--bench {phase} has no --sample of the same phase: a load "
                "number without a memory phase would be judged alone")
        block = http_from_bench(path, args.bench_arm, phase)
        http[phase] = block
        load_plan[phase] = {"endpoints": block.get("endpoints"),
                            "requests": block.get("requests"),
                            "concurrency": block.get("concurrency")}
    if not phases:
        die("nothing to record: pass --sample PHASE=FILE at least once")

    environment = probe_environment(args.project, proc_root=args.proc_root)
    # the sampler measured the host the stack ran on; its own fingerprint wins
    # over what this analysis machine can read about itself
    for spec in args.sample or []:
        path = spec.partition("=")[2]
        runs = read_json_lines(path)
        measured = (runs[-1].get("environment") or {}) if runs else {}
        environment.update({k: v for k, v in measured.items() if v is not None})
    if args.env_json:
        try:
            with open(args.env_json, encoding="utf-8") as handle:
                given = json.load(handle)
        except (OSError, ValueError) as exc:
            die(f"--env-json {args.env_json}: {exc}")
        if not isinstance(given, dict):
            die(f"--env-json {args.env_json} must hold an object")
        for label in ("agent_client", "mcp_service", "model_service"):
            # an override carries host facts a machine cannot read about
            # itself, never an admission of what ran beside the stack: a
            # hand-written file must not certify a record agent-free through
            # the back door, where compare could no longer exclude it
            if label not in given:
                continue
            declared = tri_state(given[label])
            if declared is True:
                die(f"--env-json cannot set {label}: declaring that a "
                    f"{label.replace('_', ' ')} ran beside the stack makes "
                    "the measurement not agent-free, which is a measurement "
                    "of a different machine, not host facts; measure without "
                    "the service or run it as a labelled supplemental arm, "
                    "never as a comparable baseline")
            probed = tri_state(environment.get(label))
            if probed is not None and declared is not probed:
                die(f"--env-json cannot relabel {label}: the measurement "
                    f"already says {probed!r}; relabelling it would hide "
                    "what ran beside the stack from compare")
        environment.update(given)
    for label in ("agent_client", "mcp_service", "model_service"):
        if environment.get(label) is not None:
            environment[label] = tri_state(environment[label])

    flags = list(args.flag or [])
    for phase, block in memory.items():
        if not block["pss_available"]:
            flags.append(f"pss_unavailable:{phase}")
        if block["lost_containers"]:
            flags.append(f"lost_containers:{phase}:{','.join(block['lost_containers'])}")
        if block["oom_kill_total"]:
            flags.append(f"oom_kill:{phase}:{block['oom_kill_total']}")
    if any(environment.get(label) is None
           for label in ("agent_client", "mcp_service", "model_service")):
        flags.append("agent_free_unverified")

    record = {
        "kind": "workload",
        "arm": args.arm,
        "workload": args.workload,
        "mode": args.mode,
        "server_profile": args.server_profile,
        "phases": phases,
        "repeat": args.repeat,
        "repeats": args.repeats,
        "fixture": {
            "digest": args.fixture_digest,
            "label": args.fixture_label,
            "seed": args.seed,
            "records": args.records,
            "seeded": args.seeded,
        },
        "memory": memory,
        "http": http,
        "load_plan": load_plan or None,
        "environment": environment,
        "flags": sorted(set(flags)),
        "measured_at": args.measured_at or now_iso(),
        "notes": args.notes,
    }
    validate_record(record, "record")
    record["digest"] = workload_digest(record)
    text = json.dumps(record, sort_keys=True)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        with open(args.out, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    print(text)
    return 0


# ------------------------------------------------------------------ policy

def load_policy(path):
    try:
        with open(path, encoding="utf-8") as handle:
            policy = json.load(handle)
    except OSError as exc:
        die(f"cannot read the policy {path}: {exc.strerror}")
    except ValueError as exc:
        die(f"{path} is not JSON ({exc}) - it is hand-edited and reviewed, "
            "so it has to stay readable")
    missing = [key for key in ("advisory_pct", "block_pct",
                               "environment_must_match", "stability",
                               "targets") if key not in policy]
    if missing:
        die(f"{path} is missing {', '.join(repr(key) for key in missing)} - "
            "a policy that cannot answer one of these questions must not "
            "judge anything")
    return policy


def load_approvals(path, required=False):
    """The file an approving human writes (or appends to) when a memory
    increase is intended. Mirroring `scripts/task_perf_baseline.json`, an
    approval is data with a name attached, not a comment in a pull request.

    A file nobody has created yet holds no approvals - that is the state a
    repository starts in. A file named on the command line has to exist, or
    an approval the operator believes they granted would be silently lost."""
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except FileNotFoundError:
        if required:
            die(f"the approvals file {path} does not exist")
        return []
    except (OSError, ValueError) as exc:
        die(f"cannot read the approvals file {path}: {exc}")
    if isinstance(document, list):
        entries = document
    else:
        entries = document.get("approvals", [])
    return [entry for entry in entries if entry.get("reviewed")]


def find_approval(approvals, workload, mode, phase, metric, container=None,
                  now=None):
    """The operator's answer to one flagged metric. An approval may be dated
    (`expires`): a decision about a growth meant for one release must not
    become a permanent licence, so an expired entry answers nothing."""
    for entry in approvals:
        expires = entry.get("expires")
        if expires and now and now > expires:
            continue
        if (entry.get("workload") == workload
                and entry.get("mode") in (None, mode)
                and entry.get("phase") in (None, phase)
                and entry.get("metric") == metric
                and entry.get("container") in (None, container)):
            return entry
    return None


# ------------------------------------------------------------------ judging

def metric_values(record, phase, metric):
    """Read one metric out of a record for one phase; [] when the record does
    not carry it (a missing metric is judged "unavailable", never 0)."""
    block = (record.get("memory") or {}).get(phase) or {}
    name, _, field = metric.partition(".")
    if name == "stack":
        value = (block.get("stack") or {}).get(field)
        return [(None, value)] if value is not None else []
    if name == "container":
        rows = []
        for container, cblock in sorted((block.get("containers") or {}).items()):
            value = cblock.get(field)
            if value is None and field in ("rss_peak_mib", "pss_peak_mib"):
                procs = [p.get(field) for p in cblock.get("procs") or []
                         if p.get(field) is not None]
                # the biggest single consumer's peak - a sum of per-command
                # peaks would add up moments that never happened together, and
                # a summed shared RSS is not a PSS (#1613)
                value = max(procs) if procs else None
            if value is not None:
                rows.append((container, value))
        return rows
    if name == "http":
        value = ((record.get("http") or {}).get(phase) or {}).get(field)
        return [(None, value)] if value is not None else []
    return []


def pct_change(base, candidate, direction):
    if base in (None, 0) or candidate is None:
        return None
    change = (candidate - base) / abs(base) * 100.0
    return round(change if direction == "up" else -change, 2)


def judge(arm_records, policy, approvals, now):
    """The verdict for one (workload, mode) pair of arms.

    Aggregation across repeats is the median, and the spread across repeats is
    reported with it: a 4 % median move that wanders by 30 % between repeats is
    noise being read as a trend, and says so."""
    phases = [p for p in PHASES if p in arm_records["baseline"][0]["phases"]
              and p in arm_records["candidate"][0]["phases"]]
    missing = sorted(set(arm_records["baseline"][0]["phases"])
                     ^ set(arm_records["candidate"][0]["phases"]))
    checks, unavailable = [], []
    for phase in phases:
        for metric, direction in METRICS.items():
            scope = metric.split(".")[0]
            base_rows, cand_rows = {}, {}
            for record in arm_records["baseline"]:
                for container, value in metric_values(record, phase, metric):
                    base_rows.setdefault(container, []).append(value)
            for record in arm_records["candidate"]:
                for container, value in metric_values(record, phase, metric):
                    cand_rows.setdefault(container, []).append(value)
            for container in sorted(set(base_rows) | set(cand_rows)):
                base = median((base_rows.get(container) or []))
                candidate = median((cand_rows.get(container) or []))
                entry = {
                    "phase": phase, "scope": scope, "metric": metric,
                    "container": container, "baseline": base,
                    "candidate": candidate,
                    "cv_baseline": coefficient_of_variation(
                        base_rows.get(container) or []),
                    "cv_candidate": coefficient_of_variation(
                        cand_rows.get(container) or []),
                }
                change = pct_change(base, candidate, direction)
                entry["pct"] = change
                if change is None:
                    entry["status"] = "unavailable"
                    unavailable.append(entry)
                    checks.append(entry)
                    continue
                threshold = policy["block_pct"].get(
                    scope, policy["block_pct"].get("default"))
                advisory = policy["advisory_pct"].get(
                    scope, policy["advisory_pct"].get("default"))
                status = "ok"
                if threshold is not None and change >= threshold:
                    status = "blocked"
                elif advisory is not None and change >= advisory:
                    status = "review"
                if status in ("review", "blocked"):
                    approval = find_approval(approvals, arm_records["workload"],
                                             arm_records["mode"], phase, metric,
                                             container, now)
                    if approval:
                        required = approval.get("ratio")
                        if (required is None
                                or (base and candidate / base <= float(required))):
                            status = "approved"
                            entry["approval"] = {
                                "approved_by": approval.get("approved_by"),
                                "reason": approval.get("reason"),
                            }
                        else:
                            entry["approval"] = {
                                "approved_by": approval.get("approved_by"),
                                "reason": approval.get("reason"),
                                "insufficient": True,
                                "approved_ratio": required,
                                "observed_ratio": round(candidate / base, 3),
                            }
                entry["status"] = status
                checks.append(entry)

    targets = []
    target_policy = policy["targets"].get(arm_records["mode"], {})
    for phase, budget in sorted(target_policy.items()):
        values = [v for record in arm_records["candidate"]
                  for _c, v in metric_values(record, phase, "stack.committed_peak_mib")]
        value = median(values)
        entry = {"phase": phase, "budget_committed_peak_mib": budget,
                 "candidate_committed_peak_mib": value}
        entry["status"] = ("unavailable" if value is None else
                           "ok" if value <= budget else "over-budget")
        targets.append(entry)

    stability = []
    minimum = policy["stability"]["min_repeats"]
    maximum_cv = policy["stability"]["max_coefficient_of_variation"]
    for arm in ("baseline", "candidate"):
        records = arm_records[arm]
        declared = {r.get("repeats") for r in records}
        cv = coefficient_of_variation(
            [v for r in records for _c, v in
             metric_values(r, phases[0] if phases else PHASES[0],
                           "stack.charge_peak_mib")] if phases else [])
        entry = {"arm": arm, "records": len(records),
                 "declared_repeats": sorted(d for d in declared if d),
                 "cv_stack_charge_peak": cv}
        entry["status"] = ("insufficient" if len(records) < minimum else
                           "unstable" if cv is not None and cv > maximum_cv
                           else "ok")
        stability.append(entry)

    # each phase's oom_kill_total is the delta the sampler measured inside
    # that phase, so an arm's count is the sum of its phases
    oom = {arm: sum((sum(((block or {}).get("oom_kill_total") or 0)
                         for block in (r.get("memory") or {}).values())
                     for r in arm_records[arm]), 0)
           for arm in ("baseline", "candidate")}

    header = ("metric", "where", "baseline", "candidate", "change", "verdict")
    rows = [header]
    for entry in checks:
        rows.append((
            entry["metric"],
            entry["phase"] + (f" {entry['container']}" if entry["container"] else ""),
            entry["baseline"], entry["candidate"],
            "-" if entry["pct"] is None else f"{entry['pct']:+.1f}%",
            entry["status"]))
    for entry in targets:
        rows.append((
            f"budget {entry['phase']}", "stack committed peak",
            entry["budget_committed_peak_mib"],
            entry["candidate_committed_peak_mib"], "-", entry["status"]))

    violations = [
        f"{entry['phase']} {entry['metric']}"
        + (f" {entry['container']}" if entry["container"] else "")
        + f" grew {entry['pct']:+.1f}% past the block threshold"
        for entry in checks if entry["status"] == "blocked"]
    violations += [
        f"{entry['phase']} committed peak "
        f"{_fmt(entry['candidate_committed_peak_mib'])} MiB is over the "
        f"{_fmt(entry['budget_committed_peak_mib'])} MiB budget"
        for entry in targets if entry["status"] == "over-budget"]
    if any(oom.values()):
        violations.append(
            f"the kernel refused memory: OOM kills baseline {oom['baseline']} "
            f"candidate {oom['candidate']}")

    notes = []
    if missing:
        notes.append("measured by one arm only, therefore not judged: "
                     + ", ".join(missing))
    for entry in unavailable:
        notes.append(f"{entry['metric']} of {entry['container']} in "
                     f"{entry['phase']} has no value on at least one arm")
    for entry in stability:
        if entry["status"] != "ok":
            notes.append(f"{entry['arm']} is {entry['status']}: "
                         f"{entry['records']} record(s), coefficient of variation "
                         f"{entry['cv_stack_charge_peak']}")

    return {
        "workload": arm_records["workload"],
        "mode": arm_records["mode"],
        "digest": arm_records["digest"],
        "phases_judged": phases,
        "phases_unjudged": missing,
        "checks": checks,
        "rows": rows,
        "violations": violations,
        "notes": notes,
        "targets": targets,
        "stability": stability,
        "oom_kill_total": oom,
        "unavailable": [
            {"phase": e["phase"], "metric": e["metric"],
             "container": e["container"]} for e in unavailable],
    }


def verdict_status(verdict, policy, incomparable_reasons):
    """The one word a reader acts on, and only after the blockers above it:
    a run that is not comparable has no verdict to reason about."""
    if incomparable_reasons:
        return "incomparable"
    blocked = [c for c in verdict["checks"] if c["status"] == "blocked"]
    over = [t for t in verdict["targets"] if t["status"] == "over-budget"]
    unstable = [s for s in verdict["stability"] if s["status"] != "ok"]
    oom = any(value for value in verdict["oom_kill_total"].values())
    review = [c for c in verdict["checks"] if c["status"] == "review"]
    insufficient = [c for c in verdict["checks"] if c["status"] == "unavailable"]
    if blocked or over or oom:
        return "blocked"
    if unstable or review:
        return "review"
    if insufficient and policy["stability"].get("fail_on_unavailable"):
        return "review"
    return "ok"


def select_arm(records, arm, workload, mode):
    selected = [r for r in records
                if r.get("arm") == arm
                and (workload is None or r.get("workload") == workload)
                and (mode is None or r.get("mode") == mode)]
    if not selected:
        names = sorted({(r.get("workload"), r.get("mode"), r.get("arm"))
                        for r in records})
        die(f"no {arm!r} record"
            + (f" for workload {workload!r} mode {mode!r}" if workload else "")
            + f". Present: {names}")
    digests = {workload_digest(r) for r in selected}
    if len(digests) > 1:
        die(f"the {arm!r} arm mixes workloads ({sorted(digests)}); compare one "
            "fixture, mode and load plan at a time")
    # the arm's repeats have one canonical order: which record happens to be
    # line 1 of the artifact must not decide what the arm's reference values
    # are (#1623 review)
    return sorted(selected,
                  key=lambda r: (r.get("repeat") is None,
                                 r.get("repeat") or 0))


def _arm_label(record):
    return (f"{record['arm']}/{record['workload']}/{record['mode']}"
            f"/{record['server_profile']} digest {workload_digest(record)}")


def _fmt(value):
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:,.1f}"
    return str(value)


def _judge_lines(verdict, baseline, candidate, label):
    """The same verdict a machine reads, as lines a human reviews."""
    prefix = "gate: " if label == "verdict" else "compare: "
    lines = [f"{prefix}{verdict['status']} "
             f"[{verdict['workload']} / {verdict['mode']} "
             f"/ {', '.join(verdict['phases_judged']) or 'any phase'}]"]
    lines.append(f"  baseline   : {_arm_label(baseline[0])}")
    lines.append(f"  candidate  : {_arm_label(candidate[0])}")
    if verdict["incomparable_reasons"]:
        for reason in verdict["incomparable_reasons"]:
            lines.append(f"  not comparable: {reason}")
    elif verdict["environment_allowed_mismatch"]:
        lines.append(
            "  compared across a mismatched environment: "
            + ", ".join(f"{m['key']}={m['baseline']!r} vs {m['candidate']!r}"
                        for m in verdict["environment_mismatches"]))
    rows = verdict["rows"]
    if len(rows) > 1:
        widths = [max(len(_fmt(row[i])) for row in rows) for i in range(6)]
        for row in rows:
            lines.append("    " + "  ".join(
                _fmt(value).rjust(widths[i]) if i in (2, 3, 4)
                else _fmt(value).ljust(widths[i])
                for i, value in enumerate(row)))
    else:
        lines.append("  no metric to compare: the two arms share no phase")
    for note in verdict["notes"]:
        lines.append(f"  note: {note}")
    for violation in verdict["violations"]:
        lines.append(f"  violates policy: {violation}")
    return lines


def _gate_core(args, *, label):
    policy = load_policy(Path(args.policy) if args.policy else DEFAULT_POLICY)
    approvals = load_approvals(args.approvals or policy.get("approvals_file"),
                               required=bool(args.approvals))
    records = load_records(args.infile)
    baseline = select_arm(records, args.baseline, args.workload, args.mode)
    candidate = select_arm(records, args.candidate, args.workload, args.mode)

    # every repeat is validated before anything is aggregated over it: which
    # repeat lands on line 1 of an artifact is an accident, so no check below
    # may read only the first record of an arm (#1623 review)
    workloads = {record.get("workload")
                 for record in baseline + candidate}
    if len(workloads) > 1:
        die("the arms name different workloads: " + ", ".join(
            sorted(str(name) for name in workloads)))
    workload = baseline[0].get("workload")
    mode = baseline[0].get("mode")
    all_digests = {workload_digest(record)
                   for record in baseline + candidate}
    reasons = []
    if len(all_digests) != 1:
        reasons.append(
            "different workloads (digest %s): the fixture, the load plan, "
            "the mode or the phase set differs on at least one record, so the "
            "runs are not the same experiment"
            % ", ".join(sorted(all_digests)))

    # the environment is validated within each arm and across the arms, on
    # every repeat: a fingerprint only the first row carries proves nothing
    must_match = policy["environment_must_match"]
    for arm_name, records_of_arm in (("baseline", baseline),
                                     ("candidate", candidate)):
        arm_mismatches, arm_gaps = arm_env_violations(records_of_arm,
                                                      must_match)
        if not args.allow_environment_mismatch:
            for entry in arm_mismatches:
                reasons.append(
                    f"{arm_name} repeats disagree on their environment "
                    f"fingerprint: {entry['key']}={entry['reference']!r} in "
                    f"the arm's first repeat vs {entry['repeat']!r} in "
                    f"repeat {entry['repeat_no']}")
            for key in arm_gaps:
                reasons.append(
                    f"{arm_name} environment fingerprint incomplete: {key} "
                    "is recorded by some repeats of the arm but not all")
    mismatches, gaps = environment_diff(
        baseline[0]["environment"], candidate[0]["environment"], must_match)
    if mismatches and not args.allow_environment_mismatch:
        reasons.append("different environment: "
                       + ", ".join(f"{m['key']}={m['baseline']!r} vs "
                                   f"{m['candidate']!r}" for m in mismatches))
    if gaps and not args.allow_environment_mismatch:
        reasons.append("environment fingerprint incomplete on one arm: "
                       + ", ".join(gaps))
    # the exclusion of external services applies to every record, not to
    # whichever repeat happens to be read first
    for arm_name, records_of_arm in (("baseline", baseline),
                                     ("candidate", candidate)):
        for record in records_of_arm:
            for label_key in ("agent_client", "mcp_service", "model_service"):
                if (record.get("environment") or {}).get(label_key) is True:
                    reasons.append(
                        f"{arm_name} repeat {record.get('repeat')} ran beside "
                        f"a {label_key.replace('_', ' ')}: an external host "
                        "change is excluded from a memory comparison (#1623)")
    reasons = sorted(set(reasons))

    arm_records = {
        "baseline": baseline, "candidate": candidate,
        "workload": workload, "mode": mode,
        "digest": sorted(all_digests)[0],
    }
    verdict = judge(arm_records, policy, approvals, parse_now(args.now))
    verdict["comparable"] = not reasons
    verdict["incomparable_reasons"] = reasons
    verdict["environment_mismatches"] = mismatches
    verdict["environment_gaps"] = gaps
    verdict["environment_allowed_mismatch"] = bool(
        mismatches and args.allow_environment_mismatch)
    verdict["status"] = verdict_status(verdict, policy, reasons)
    verdict["judged_at"] = parse_now(args.now)
    verdict["policy"] = str(args.policy or DEFAULT_POLICY)
    for arm, records_of_arm in (("baseline", baseline), ("candidate", candidate)):
        for flag in sorted({value for record in records_of_arm
                            for value in (record.get("flags") or [])}):
            verdict["notes"].append(f"{arm} flagged {flag}")

    print("\n".join(_judge_lines(verdict, baseline, candidate, label)))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(
            json.dumps(verdict, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.exit_zero:
        return 0
    if verdict["status"] == "incomparable":
        return 1
    if verdict["violations"] and args.policy_mode == "block":
        return 1
    return 0


def cmd_compare(args):
    """The review view of a judgement. It reports and explains, but it never
    reddens a pull request (#1387's rule): incomparability is the only thing
    that fails here, because a comparison that cannot be made was asked for."""
    args.policy_mode = "warn"
    return _gate_core(args, label="compare")


def cmd_gate(args):
    """The CI-facing sibling of `compare`: same judgement, and it can refuse.
    It defaults to `warn`, so the first report of a workload cannot block a
    pull request; a human opts the report into blocking (#1623)."""
    return _gate_core(args, label="verdict")


def cmd_report(args):
    records = load_records(args.infile, args.arm)
    header = ("arm", "workload", "mode", "srv", "digest", "phases",
              "charge p50/peak M", "committed p50/peak M", "p50 ms", "rps", "oom")
    rows = []
    for record in records:
        phases = record["phases"]
        charge_p50 = median([v for p in phases for _c, v in
                             metric_values(record, p, "stack.charge_p50_mib")])
        charge_peak = median([v for p in phases for _c, v in
                              metric_values(record, p, "stack.charge_peak_mib")])
        committed_p50 = median([v for p in phases for _c, v in
                                metric_values(record, p, "stack.committed_p50_mib")])
        committed_peak = median([v for p in phases for _c, v in
                                 metric_values(record, p, "stack.committed_peak_mib")])
        latency = median([v for p in phases for _c, v in
                          metric_values(record, p, "http.p50_ms")])
        rps = median([v for p in phases for _c, v in
                      metric_values(record, p, "http.rps")])
        oom = sum((block or {}).get("oom_kill_total") or 0
                  for block in (record.get("memory") or {}).values())
        rows.append((record.get("arm"), record.get("workload"),
                     record.get("mode"), record.get("server_profile"),
                     workload_digest(record), ",".join(phases),
                     f"{charge_p50}/{charge_peak}",
                     f"{committed_p50}/{committed_peak}",
                     latency, rps, oom))
    widths = [max(len(str(row[i])) for row in (rows + [header]))
              for i in range(len(header))]
    line = "  ".join(str(v).ljust(widths[i]) for i, v in enumerate(header))
    print(line)
    print("  ".join("-" * w for w in widths))
    for row in rows:
        print("  ".join(str(v).ljust(widths[i]) for i, v in enumerate(row)))
    for record in records:
        flags = record.get("flags") or []
        env = record.get("environment") or {}
        print(f"\n{record.get('arm')} / {record.get('workload')} "
              f"({record.get('mode')}, {record.get('server_profile')}): "
              f"host {env.get('hostname')} kernel {env.get('kernel')} "
              f"commit {env.get('git_commit')} "
              f"host_mem {env.get('host_memory_total_mib')}M "
              f"limit {env.get('cgroup_limit_mib')}M "
              f"agent_client={env.get('agent_client')} "
              f"mcp={env.get('mcp_service')} model={env.get('model_service')}")
        print(f"  fixture: {record['fixture'].get('label')} "
              f"digest {record['fixture'].get('digest')} "
              f"seed {record['fixture'].get('seed')} "
              f"seeded={record['fixture'].get('seeded')} "
              f"repeat {record.get('repeat')}/{record.get('repeats')}")
        if flags:
            print("  flags: " + ", ".join(flags))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="memory_regression",
        description="Compare baseline and candidate memory workloads (#1623).")
    sub = parser.add_subparsers(dest="command", required=True)

    record = sub.add_parser("record", help="assemble one workload record")
    record.add_argument("--arm", required=True,
                        help="baseline or candidate (a free label; compare names them)")
    record.add_argument("--workload", required=True,
                        help="the representative workload name, e.g. "
                             "concurrent-monitoring-harvesting-update")
    record.add_argument("--mode", required=True, choices=("core", "full"),
                        help="the Compose tier the stack ran in (#1614)")
    record.add_argument("--server-profile", required=True,
                        choices=("production", "development"),
                        help="prod-like gunicorn/uvicorn lanes versus dev watchers")
    record.add_argument("--project", default=None, help="the Compose project name")
    record.add_argument("--sample", action="append", metavar="PHASE=FILE",
                        help="a stack_memory_profile phase file, repeatable")
    record.add_argument("--bench", action="append", metavar="PHASE=FILE",
                        help="a http_process_bench JSONL holding that phase")
    record.add_argument("--bench-arm", default=None,
                        help="the --arm label the bench records carry")
    record.add_argument("--fixture-digest", required=True,
                        help="what the database held; two arms must share it")
    record.add_argument("--fixture-label", default=None)
    record.add_argument("--seed", default=None,
                        help="the label the seeding used, e.g. a dump name")
    record.add_argument("--records", type=int, default=None,
                        help="how many rows the fixture holds")
    record.add_argument("--seeded", action="store_true",
                        help="the load ran against seeded data, not an empty database")
    record.add_argument("--repeat", type=int, default=1)
    record.add_argument("--repeats", type=int, default=1)
    record.add_argument("--flag", action="append",
                        help="an operator-declared limitation, e.g. k6-unavailable")
    record.add_argument("--env-json", default=None,
                        help="host facts this machine cannot read about itself "
                             "(the 32 GiB development host, a second machine)")
    record.add_argument("--proc-root", default="/proc")
    record.add_argument("--measured-at", default=None)
    record.add_argument("--notes", default=None)
    record.add_argument("--out", default=None, help="JSONL to append to")
    record.set_defaults(func=cmd_record)

    for name, handler in (("compare", cmd_compare), ("gate", cmd_gate)):
        command = sub.add_parser(name, help="judge two arms of one workload")
        command.add_argument("infile", nargs="+",
                             help="the JSONL `record` appended to; one file per "
                                  "arm is fine - they are read together")
        command.add_argument("--baseline", required=True)
        command.add_argument("--candidate", required=True)
        command.add_argument("--workload", default=None)
        command.add_argument("--mode", default=None, choices=("core", "full"))
        command.add_argument("--policy", default=None)
        command.add_argument("--approvals", default=None,
                             help="defaults to the policy's approvals_file")
        command.add_argument("--allow-environment-mismatch", action="store_true",
                             help="judge anyway and say so (a human decision, "
                                  "never a default)")
        command.add_argument("--now", default=None)
        command.add_argument("--out", default=None, help="write the verdict JSON")
        command.add_argument("--exit-zero", action="store_true",
                             help="always exit 0: a job that reports and never blocks")
        command.set_defaults(func=handler)
        if name == "gate":
            command.add_argument("--policy-mode", default="warn",
                                 choices=("warn", "block"),
                                 help="warn never reddens a pull request; a "
                                      "human opts the report into blocking")

    report = sub.add_parser("report", help="the records of one file as a table")
    report.add_argument("infile", nargs="+")
    report.add_argument("--arm", default=None)
    report.set_defaults(func=cmd_report)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
