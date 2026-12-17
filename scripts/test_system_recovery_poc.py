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
    "db-data", "db-data-17", "db-data-18", "mem-db-data",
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


def make_measured(e):
    e["status"] = "measured"
    e["measurements"] = {
        "initial-cold-backup": {"status": "measured", "wall_seconds": 42},
        "incremental-cold-backup": {"status": "measured", "wall_seconds": 7},
        "fresh-volume-restore": {"status": "measured", "restore_seconds": 30,
                                 "stack_back_up_seconds": 12},
    }
    e["verification"] = {
        "seed_file_digest_expected": "a" * 64,
        "seed_file_digest_restored": "a" * 64,
        "incremental_file_digest_expected": "b" * 64,
        "incremental_file_digest_restored": "b" * 64,
        "media_owner_before": "1000:1000",
        "media_owner_after_restore": "1000:1000",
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
