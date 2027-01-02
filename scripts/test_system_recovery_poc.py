#!/usr/bin/env python3
"""Offline suite for the system-recovery PoC (issue #1746, epic #1745).

The companion of scripts/system_recovery_poc.py, following the convention of
scripts/test_low_memory_deployment.py: the validator holds
scripts/system_recovery.json against the committed reality, and this suite
holds the *holds* honest - the parser, the evidence gate and the cold-policy
gate must go red on planted violations, and stay green on a consistent
measured report, so the guarantees are tested rather than stated.

Runs without docker, without network and without a configured deployment:
every check reads repository files (a docker host is where run_poc.sh proves
the live figures; this suite never starts one). Bash assets are syntax-checked
with `bash -n` only.

Run from the repository root: `python3 scripts/test_system_recovery_poc.py`.
Exit 0 when every check passes, 1 with the failed ones listed.
"""

import copy
import importlib.util
import json
import re
import subprocess  # nosec B404 - `bash -n` syntax checks are the check
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VALIDATOR = ROOT / "scripts" / "system_recovery_poc.py"
INVENTORY = ROOT / "scripts" / "system_recovery.json"
EVIDENCE = ROOT / "docs" / "source" / "development" / "evidence" / "system-recovery-1746-report.json"
POC_DIR = ROOT / "scripts" / "system_recovery"

failures = []


def check(name, ok, detail=""):
    if ok:
        print(f"ok    {name}")
    else:
        failures.append(name)
        print(f"FAIL  {name}" + (f"\n      {detail}" if detail else ""))


spec = importlib.util.spec_from_file_location("system_recovery_poc", VALIDATOR)
poc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poc)

INVENTORY_DATA = json.loads(INVENTORY.read_text())
COMPOSE_TEXT = poc.COMPOSE.read_text()


def problems_of(fn, inv, needs_compose=False):
    return fn(inv, COMPOSE_TEXT) if needs_compose else fn(inv)


# --- parser: the discovery mechanism itself ---------------------------------

volumes = poc.compose_volumes(COMPOSE_TEXT)
declared = {
    "backend-media", "backend-log", "backend-import", "celery-state",
    "db-data", "db-data-17", "db-data-18", "db-data-19", "mem-db-data",
    "vlogs-data", "vm-data", "vt-data", "grafana-data",
}
check("parser finds every declared volume", set(volumes) >= declared,
      f"missing {sorted(declared - set(volumes))}")
check("parser finds the long-syntax mount of backend-media",
      "backend-media" in poc.compose_mount_sources(COMPOSE_TEXT))
check("parser finds the short-syntax mount of grafana-data",
      "grafana-data" in poc.compose_mount_sources(COMPOSE_TEXT))
bind_sources = poc.compose_mount_sources(COMPOSE_TEXT)
check("bind mounts never enter the named-volume set",
      not any(s.startswith((".", "/")) or "conf" in s for s in bind_sources),
      str(sorted(bind_sources)))

# --- the validator is green on the committed state --------------------------

for name, fn, needs in poc.CHECKS:
    try:
        problems = problems_of(fn, INVENTORY_DATA, needs == "compose")
    except Exception as error:  # noqa: BLE001 - the suite reports harness errors as failures
        problems = [f"raised {error!r}"]
    check(f"green on committed reality: {name}", not problems, "; ".join(problems))

# --- planted violations turn the matching gate red ---------------------------

def planted(name, mutate, fn, needs_compose=False, expect=None):
    inv = copy.deepcopy(INVENTORY_DATA)
    mutate(inv)
    try:
        problems = problems_of(fn, inv, needs_compose)
    except Exception as error:  # noqa: BLE001 - an unreadable input must not pass silently
        problems = [f"raised {error!r}"]
    hit = any(expect in p for p in problems) if expect else bool(problems)
    check(name, hit, f"planted violation produced: {problems}")


planted("a missing volume classification goes red",
        lambda inv: inv.__setitem__("inventory",
                                    [r for r in inv["inventory"] if r.get("id") != "celery-state"]),
        poc.check_inventory_covers_volumes, True, "celery-state")
planted("an invented volume classification goes red",
        lambda inv: inv["inventory"].append(
            {"id": "not-a-volume", "kind": "named-volume", "owner": "nobody",
             "decision": "include", "cold_backup": False}),
        poc.check_inventory_covers_volumes, True, "not-a-volume")
planted("an exclusion without a reason goes red",
        lambda inv: next(r for r in inv["inventory"] if r.get("id") == "backend-log")
        .__setitem__("reason", ""),
        poc.check_inventory_covers_volumes, True, "without a reason")
planted("a legacy volume re-mounted as legacy-unmounted goes red",
        lambda inv: next(r for r in inv["inventory"] if r.get("id") == "db-data")
        .__setitem__("decision", "include"),
        poc.check_mounted_matches_decisions, True, "db-data")
planted("the unmounted PostgreSQL 19 upgrade target cannot be treated as mounted",
        lambda inv: next(r for r in inv["inventory"] if r.get("id") == "db-data-19")
        .__setitem__("decision", "include"),
        poc.check_mounted_matches_decisions, True, "db-data-19")
planted("un-marking the database volume cold goes red",
        lambda inv: next(r for r in inv["inventory"] if r.get("id") == "db-data-18")
        .__setitem__("cold_backup", False),
        poc.check_cold_policy, False, "db-data-18")
def _tampered_profile(drop_hook_containing):
    """The committed profile with one hook block removed (tmp copy, repo untouched)."""
    profile = (POC_DIR / "resticprofile.profile.yaml").read_text()
    blocks = profile.split("      - stage:")
    kept = [b for b in blocks if drop_hook_containing not in b]
    assert len(kept) < len(blocks), "the hook to drop was not found"
    tmp = Path(tempfile.mkdtemp(prefix="sr1746-profile-")) / "profile.yaml"
    tmp.write_text("      - stage:".join(kept))
    return str(tmp)


planted("dropping the stop hook goes red against the profile",
        lambda inv: inv.__setitem__("artifacts", {
            **inv["artifacts"],
            "profile": _tampered_profile("stop backend celery-beat")}),
        poc.check_cold_policy, False, "stops the writer")
planted("dropping the quiesce assertion goes red against the profile",
        lambda inv: inv.__setitem__("artifacts", {
            **inv["artifacts"],
            "profile": _tampered_profile("quiesce assertion")}),
        poc.check_cold_policy, False, "quiesce assertion")
planted("dropping the post-run-error hook goes red (stack must come back after failure)",
        lambda inv: inv.__setitem__("artifacts", {
            **inv["artifacts"],
            "profile": _tampered_profile("comes back even when the backup failed")}),
        poc.check_cold_policy, False, "post-run-error")


def _edited_profile(transform):
    profile = (POC_DIR / "resticprofile.profile.yaml").read_text()
    tampered = transform(profile)
    assert tampered != profile, "the profile tampering changed nothing"
    tmp = Path(tempfile.mkdtemp(prefix="sr1746-profile-")) / "profile.yaml"
    tmp.write_text(tampered)
    return str(tmp)


planted("a post-run start without --wait goes red (the cold window would lie)",
        lambda inv: inv.__setitem__("artifacts", {
            **inv["artifacts"],
            "profile": _edited_profile(lambda t: t.replace("up -d --wait", "up -d"))}),
        poc.check_cold_policy, False, "without --wait")
planted("a stop hook that drops a writer of policy.writer_services goes red",
        lambda inv: inv.__setitem__("artifacts", {
            **inv["artifacts"],
            "profile": _edited_profile(lambda t: t.replace(
                "stop backend celery-beat celery-worker postgis redis",
                "stop backend celery-beat celery-worker postgis"))}),
        poc.check_cold_policy, False, "does not name the writer")
planted("a snapshot tag without the per-run id goes red (restore could fake its source)",
        lambda inv: inv.__setitem__("artifacts", {
            **inv["artifacts"],
            "profile": _edited_profile(
                lambda t: t.replace('"run-${MRMAP_SR_RUN_ID}"', '"hourly-system-poc"'))}),
        poc.check_cold_policy, False, "run-${MRMAP_SR_RUN_ID}")
planted("a stop hook that does not stamp the cold window opening goes red (downtime would be an assumption)",
        lambda inv: inv.__setitem__("artifacts", {
            **inv["artifacts"],
            "profile": _edited_profile(lambda t: t.replace(
                'sh -c \'date +%s > "${MRMAP_SR_TMP}/t0" &&\n', "sh -c '"))}),
        poc.check_cold_policy, False, "stamp the cold window opening")
planted("a post-run hook that does not stamp the writers-ready moment goes red",
        lambda inv: inv.__setitem__("artifacts", {
            **inv["artifacts"],
            "profile": _edited_profile(lambda t: t.replace(
                'redis &&\n          date +%s > "${MRMAP_SR_TMP}/t1"\'', "redis'"))}),
        poc.check_cold_policy, False, "stamp the cold window close")
planted("a custody item for an unrequired variable goes red",
        lambda inv: inv["secret_custody"]["items"].append(
            {"name": "NOT_REQUIRED", "custody": "nowhere"}),
        poc.check_secret_custody, True, "NOT_REQUIRED")
planted("a lost Fernet flag goes red",
        lambda inv: next(r for r in inv["inventory"] if r.get("id") == "backend-media")
        .__setitem__("file_backed_credentials", False),
        poc.check_file_backed_credentials, False, "file-backed")
planted("a floating tool tag goes red",
        lambda inv: inv["tools"]["restic"].__setitem__("pinned_image", "restic/restic:latest"),
        poc.check_deployment_matrix, False, "floating")
planted("a missing variant file goes red",
        lambda inv: inv["deployment_matrix"]["production_variants"][0]
        .__setitem__("compose_files", ["docker-compose.does-not-exist.yml"]),
        poc.check_deployment_matrix, False, "does-not-exist")

# --- the evidence gate -------------------------------------------------------

def evidence_with(mutate, mutate_inv=None):
    evidence = json.loads(EVIDENCE.read_text())
    mutate(evidence)
    tmp = Path(tempfile.mkdtemp(prefix="sr1746-")) / "report.json"
    tmp.write_text(json.dumps(evidence))
    inv = copy.deepcopy(INVENTORY_DATA)
    if mutate_inv:
        mutate_inv(inv)
    inv["artifacts"] = {**inv["artifacts"], "evidence_report": str(tmp)}
    return poc.check_evidence(inv)


check("committed evidence is pending everywhere",
      json.loads(EVIDENCE.read_text())["status"] == "pending_live_run")
planted_problems = evidence_with(lambda e: e.__setitem__("status", "measured"))
check("a pending inventory cannot carry a measured report",
      any("pending figure is reported as measured" in p for p in planted_problems),
      str(planted_problems))
planted_problems = evidence_with(lambda e: e["measurements"].pop("initial-cold-backup"))
check("a measurement missing from the evidence goes red",
      any("initial-cold-backup" in p for p in planted_problems), str(planted_problems))
planted_problems = evidence_with(
    lambda e: e.__setitem__("db_password", "hunter2-hunter2-hunter2"))
check("a secret-shaped key in the evidence goes red",
      any("secret-shaped" in p for p in planted_problems), str(planted_problems))
planted_problems = evidence_with(
    lambda e: e.__setitem__("note", "-----BEGIN OPENSSH PRIVATE KEY-----"))
check("private key material in the evidence goes red",
      any("private key material" in p for p in planted_problems), str(planted_problems))


UNCONDITIONAL_INCLUDES = sorted(
    r["id"] for r in INVENTORY_DATA["inventory"]
    if r["kind"] == "named-volume" and r["decision"] == "include" and not r.get("conditional"))
CONDITIONAL_INCLUDES = sorted(
    r["id"] for r in INVENTORY_DATA["inventory"]
    if r["kind"] == "named-volume" and r["decision"] == "include" and r.get("conditional"))


def _backup_measurement(seconds):
    """The shape run_poc.sh writes per cold backup: wall time, the cold window
    (stop hook until post-run `up -d --wait` saw every healthcheck green,
    which is also the writers-ready latency), restic's JSON stats and the last
    line of the post-backup `restic check --json`."""
    return {"status": "measured", "wall_seconds": seconds,
            "cold_window_seconds": seconds - 1,
            "writer_ready_at_snapshot_seconds": seconds - 1,
            "stats_json": {"total_bytes_added": 4096},
            "repository_check": {"stats": {"total_count": 12}}}


def make_measured(e):
    e["status"] = "measured"
    e["measurements"] = {
        "initial-cold-backup": _backup_measurement(42),
        "incremental-cold-backup": _backup_measurement(7),
        "second-incremental-cold-backup": _backup_measurement(6),
        "fresh-volume-restore": {"status": "measured", "restore_seconds": 30,
                                 "stack_back_up_seconds": 12},
    }
    e["verification"] = {
        "seed_file_digest_expected": "a" * 64,
        "seed_file_digest_restored": "a" * 64,
        "incremental_file_digest_expected": "b" * 64,
        "incremental_file_digest_restored": "b" * 64,
        "second_incremental_file_digest_expected": "c" * 64,
        "second_incremental_file_digest_restored": "c" * 64,
        "media_owner_before": "1000:1000",
        "media_owner_after_restore": "1000:1000",
        "probe_rows_before": 12,
        "probe_rows_at_snapshot": 14,
        "probe_rows_after_restore": 14,
        "snapshot": "ab12cd34",
        "snapshot_tag": "run-20261218-093000-1a2b3c4d",
        "staged_volumes": UNCONDITIONAL_INCLUDES,
        "skipped_conditional_volumes": CONDITIONAL_INCLUDES,
    }


def promote_inventory(inv):
    """The promotion protocol: a measured report and the inventory flip together."""
    for measurement in inv["measurements"]:
        measurement["status"] = "measured"


check("a consistent measured report is accepted (the gate can be satisfied)",
      not evidence_with(make_measured, promote_inventory),
      str(evidence_with(make_measured, promote_inventory)))


def break_owner(e):
    make_measured(e)
    e["verification"]["media_owner_after_restore"] = "0:0"


check("a lost ownership after restore goes red",
      any("ownership" in p for p in evidence_with(break_owner, promote_inventory)))


def break_second_incremental(e):
    make_measured(e)
    e["verification"]["second_incremental_file_digest_restored"] = "d" * 64


check("a differing second-incremental digest goes red",
      any("second_incremental_file_digest_restored" in p
          for p in evidence_with(break_second_incremental, promote_inventory)))
check("the second incremental is a required measurement",
      any("second-incremental-cold-backup" in p for p in evidence_with(
          lambda e: e["measurements"].pop("second-incremental-cold-backup")))
      if "second-incremental-cold-backup" in json.loads(EVIDENCE.read_text())["measurements"]
      else False,
      "the committed evidence does not carry the second incremental")


def hollow(field, backup="initial-cold-backup"):
    def break_it(e):
        make_measured(e)
        del e["measurements"][backup][field]
    return break_it


for hollow_field in ("wall_seconds", "cold_window_seconds",
                     "writer_ready_at_snapshot_seconds", "repository_check"):
    planted_problems = evidence_with(hollow(hollow_field), promote_inventory)
    check(f"a measured report without {hollow_field} goes red",
          any(hollow_field in p and "missing" in p for p in planted_problems),
          str(planted_problems))


def zero_measurement(e):
    make_measured(e)
    e["measurements"]["initial-cold-backup"]["cold_window_seconds"] = 0


check("a zero cold window reported as measured goes red",
      any("cold_window_seconds" in p and "positive" in p
          for p in evidence_with(zero_measurement, promote_inventory)),
      str(evidence_with(zero_measurement, promote_inventory)))


def prose_check(e):
    make_measured(e)
    e["measurements"]["initial-cold-backup"]["repository_check"] = "clean"


check("a repository check reported as prose instead of JSON goes red",
      any("repository_check" in p and "JSON object" in p
          for p in evidence_with(prose_check, promote_inventory)),
      str(evidence_with(prose_check, promote_inventory)))


def short_digest(e):
    make_measured(e)
    e["verification"]["seed_file_digest_expected"] = "abc123"


check("a truncated digest in a measured report goes red",
      any("seed_file_digest_expected" in p and "sha256" in p
          for p in evidence_with(short_digest, promote_inventory)),
      str(evidence_with(short_digest, promote_inventory)))


def untagged(e):
    make_measured(e)
    del e["verification"]["snapshot_tag"]


check("a restore without the run-tag proof goes red",
      any("snapshot_tag" in p for p in evidence_with(untagged, promote_inventory)),
      str(evidence_with(untagged, promote_inventory)))


def unstaged(e):
    make_measured(e)
    e["verification"]["staged_volumes"] = [
        v for v in UNCONDITIONAL_INCLUDES if v != "backend-media"]


check("an unstaged unconditional include in a measured report goes red",
      any("backend-media" in p and "never staged" in p
          for p in evidence_with(unstaged, promote_inventory)),
      str(evidence_with(unstaged, promote_inventory)))


def invented_staged(e):
    make_measured(e)
    e["verification"]["staged_volumes"] = UNCONDITIONAL_INCLUDES + ["not-an-include"]


check("a staged volume outside the include set goes red",
      any("not-an-include" in p and "not part of the include set" in p
          for p in evidence_with(invented_staged, promote_inventory)),
      str(evidence_with(invented_staged, promote_inventory)))


def no_probe_rows(e):
    make_measured(e)
    del e["verification"]["probe_rows_at_snapshot"]


check("missing probe row counts in a measured report go red",
      any("probe_rows_at_snapshot" in p for p in evidence_with(no_probe_rows, promote_inventory)),
      str(evidence_with(no_probe_rows, promote_inventory)))

# --- the runner is host-safe (review 6397440916) ------------------------------

RUNNER = (POC_DIR / "run_poc.sh").read_text()


STAGER = (POC_DIR / "stage_volumes.sh").read_text()


def tampered_runner(name, transform, expect, stager=None):
    """One safety property of the runner (and of the staging hook it calls),
    proven by planting its violation. The real staging hook travels with the
    tampered runner, so a case reports exactly the violation it plants."""
    tampered = transform(RUNNER) if transform else RUNNER
    assert transform is None or tampered != RUNNER, f"the tampering for {name} changed nothing"
    run_dir = Path(tempfile.mkdtemp(prefix="sr1746-runner-"))
    tmp = run_dir / "run_poc.sh"
    tmp.write_text(tampered)
    tampered_stager = stager(STAGER) if stager else STAGER
    assert stager is None or tampered_stager != STAGER, f"the stager tampering for {name} changed nothing"
    if tampered_stager is not None:
        (run_dir / "stage_volumes.sh").write_text(tampered_stager)
    inv = copy.deepcopy(INVENTORY_DATA)
    inv["artifacts"] = {**inv["artifacts"], "runner": str(tmp)}
    problems = poc.check_runner_safety(inv)
    check(name, any(expect in p for p in problems), f"planted violation produced: {problems}")


tampered_runner("an orphan sweep in cleanup goes red",
                lambda text: text.replace('down -v >/dev/null',
                                          'down -v --remove-orphans >/dev/null'),
                "remove-orphans")
tampered_runner("a missing project-ownership gate goes red",
                lambda text: text.replace('label=com.docker.compose.project=$PROJECT',
                                          'label=not-the-ownership-gate'),
                "does not run before the trap")
tampered_runner("creating volumes without the job label goes red",
                lambda text: text.replace(
                    'docker volume create --label "$SR_LABEL_KEY=$SR_RUN_ID" "$name"',
                    'docker volume create "$name"'),
                "without the job-ownership label")
tampered_runner("removing a volume without verifying ownership goes red",
                lambda text: text.replace('docker volume inspect', 'docker volume show'),
                "does not verify the ownership label")
tampered_runner("fixed restore volume names go red (concurrent runs could collide)",
                lambda text: text.replace(
                    'RESTORE_PREFIX="$PROJECT-sr1746-$SR_RUN_ID"',
                    'RESTORE_PREFIX="sr1746-restore"'),
                "not named uniquely")
tampered_runner("an unguarded compose down -v goes red",
                lambda text: text.replace('if [ -n "$SR_STACK_UP" ]; then', 'if true; then'),
                "not guarded")
tampered_runner("forgetting to register a created volume goes red",
                lambda text: text.replace('    SR_CREATED_VOLUMES+=("$name")\n', ''),
                "not registered")
tampered_runner("seed files outside a per-run temporary directory go red",
                lambda text: text.replace('SR_TMP="$(mktemp -d)"', 'SR_TMP="/tmp/sr1746-seed"'),
                "per-run temporary directory")
tampered_runner("a runner without any cleanup trap goes red",
                lambda text: text.replace('trap cleanup EXIT\n', ''),
                "no cleanup trap")
tampered_runner("installing the cleanup trap before the fail-closed preflight goes red",
                lambda text: text.replace('trap cleanup EXIT\n', '').replace(
                    'set -euo pipefail\n', 'set -euo pipefail\ntrap cleanup EXIT\n', 1),
                "does not run before the trap")
tampered_runner("restoring onto a volume of the live stack goes red",
                lambda text: text.replace(
                    '    register_volume "$v"\n',
                    '    register_volume "$PROJECT-$v"\n'),
                "the live data of the stack is never mutated")
tampered_runner("deleting a volume of the live stack goes red",
                lambda text: text.replace(
                    '        remove_owned_volume "$v" || true',
                    '        remove_owned_volume "$PROJECT-db-data-19" || true'),
                "the live data of the stack is never mutated")
tampered_runner("staging a guessed volume name goes red (an empty backup would prove nothing)",
                None,
                "instead of resolving them from the labels",
                stager=lambda text: text.replace(
                    '-v "${name}:/src:ro"', '-v "${MRMAP_SR_PROJECT}-${vol}:/src:ro"'))
tampered_runner("staging without the Compose ownership labels goes red",
                None,
                "does not resolve the live volumes",
                stager=lambda text: text.replace("com.docker.compose.volume",
                                                 "not-the-compose-volume-label"))
tampered_runner("a staged tree that stays unreadable for the backup actor goes red",
                None,
                "open the staged tree",
                stager=lambda text: text.replace("chmod -R a+rX", "# chmod removed"))
tampered_runner("staging that merges into the previous subtree goes red (deleted files would leak)",
                None,
                "reset each staging subtree",
                stager=lambda text: text.replace(
                    "rm -rf '/dst/volumes/${vol}' && mkdir -p", "mkdir -p"))
tampered_runner("aborting on a not-deployed conditional volume goes red",
                None,
                "conditional includes",
                stager=lambda text: text.replace("conditional", "optional"))
tampered_runner("a stager without the manifest the runner gates on goes red",
                None,
                "staging manifest",
                stager=lambda text: text.replace(".staging-manifest", ".no-manifest"))
tampered_runner("a runner whose WRITERS array drifts from policy.writer_services goes red",
                lambda text: text.replace(
                    'WRITERS=(backend celery-beat celery-worker postgis redis)',
                    'WRITERS=(backend celery-beat celery-worker postgis)'),
                "policy.writer_services")
tampered_runner("a pg_isready probe without the database goes red (it can pass against any db)",
                lambda text: text.replace('pg_isready -U "$DB_USER" -d "$SR_DB"',
                                          'pg_isready -U "$DB_USER"'),
                "pg_isready")
tampered_runner("a runner that reads no database identity from the stack goes red",
                lambda text: text.replace('printenv POSTGRES_USER', 'printenv NOT_THE_USER'),
                "database user")
tampered_runner("a runner that never gates a start on healthchecks goes red",
                lambda text: text.replace("up -d --wait", "up -d"),
                "healthchecks")
tampered_runner("a runner without the post-backup repository check goes red",
                lambda text: text.replace("check --json", "check"),
                "restic check")
tampered_runner("selecting the restore source by repository recency goes red",
                lambda text: text.replace("snapshots --json --tag", "snapshots --json"),
                "snapshot tag")
tampered_runner("a runner that ignores the staging manifest goes red",
                lambda text: text.replace(".staging-manifest", ".no-manifest"),
                "stager's manifest")
tampered_runner("a runner that does not read back the stop hook's cold window stamp goes red",
                lambda text: text.replace('cat "$SR_TMP/t0"', 'cat "$SR_TMP/never"'),
                "cold window stamp of the stop hook")
tampered_runner("a runner that does not read back the post-run hook's cold window stamp goes red",
                lambda text: text.replace('cat "$SR_TMP/t1"', 'cat "$SR_TMP/never"'),
                "cold window stamp of the post-run hook")
_no_stager_dir = Path(tempfile.mkdtemp(prefix="sr1746-nostager-"))
(_no_stager_dir / "run_poc.sh").write_text(RUNNER)
check("a runner whose staging hook is missing goes red",
      any("staging hook" in p for p in poc.check_runner_safety(
          {**copy.deepcopy(INVENTORY_DATA),
           "artifacts": {**INVENTORY_DATA["artifacts"],
                         "runner": str(_no_stager_dir / "run_poc.sh")}})),
      "the validator accepts a runner without its staging hook")

check("the runner performs three cold backup runs (full plus two increments)",
      RUNNER.count('run_backup backup-') == 3,
      f"found {RUNNER.count('run_backup backup-')} run_backup calls")

# --- the live assets are syntactically sound and secret-free -----------------

for script in (POC_DIR / "run_poc.sh", POC_DIR / "stage_volumes.sh"):
    result = subprocess.run(  # nosec B603 - fixed arguments, repository file
        ["bash", "-n", str(script)], capture_output=True, text=True)
    check(f"bash -n {script.name}", result.returncode == 0, result.stderr.strip())

profile_text = (POC_DIR / "resticprofile.profile.yaml").read_text()
check("the profile carries no literal credential",
      "password-file" in profile_text and "password:" not in profile_text)
runner_text = (POC_DIR / "run_poc.sh").read_text()
check("the runner never prints an env credential",
      not any(f"echo \"{var}" in runner_text or f'echo "{var}"' in runner_text
              for var in ("$DB_PASSWORD", "$REDIS_PASSWORD", "$GRAFANA_ADMIN_PASSWORD")))
check("the runner refuses to start without docker (offline hosts cannot fake a report)",
      'command -v "$bin"' in runner_text and "docker info" in runner_text)

if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print(f"{len(failures)} failures - the system-recovery PoC gates hold")
