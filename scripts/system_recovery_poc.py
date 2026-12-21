#!/usr/bin/env python3
"""system_recovery_poc: hold the system-recovery PoC (#1746, epic #1745) honest offline.

Run as ``python3 scripts/system_recovery_poc.py`` from the repository root.
Standard library only; starts nothing and needs no docker (the live figures
belong to scripts/system_recovery/run_poc.sh on a docker host). It binds
scripts/system_recovery.json - the machine-readable inventory, policy,
version matrix and privilege boundary - to the committed reality it names:

  * every named volume of the production Compose file is classified exactly
    once (include / exclude-with-reason / legacy-unmounted) - an unclassified
    or invented volume is red, so a future service adding a volume cannot
    silently drop out of the backup scope;
  * the cold policy is real in the resticprofile profile: fatal pre-backup
    hooks stop the writers and assert quiescence before anything stages, and
    the stack comes back on both run outcomes (no unsupported live PGDATA
    copy, no stack left down by a failed backup);
  * every credential the Compose file demands via ${VAR:?} has a named
    custody item, file-backed Fernet keys ride with backend-media, and no
    inline secret appears in the profile;
  * the evidence report never states a measurement while the live run is
    pending, and carries no secret-shaped content (names, digests, numbers
    only);
  * the PoC runner is host-safe (review 6397440916 of #1746): it fails closed
    on a pre-existing project before installing any cleanup trap, never uses
    --remove-orphans, creates only per-run uniquely named, job-labelled
    volumes, registers them, and removes volumes only through a helper that
    verifies the ownership label first.

Exit 0 when every check holds, 1 when any contradicts the committed reality,
2 when the harness could not read its inputs.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INVENTORY = ROOT / "scripts" / "system_recovery.json"
COMPOSE = ROOT / "docker-compose.yml"

SECRET_KEY_SHAPE = re.compile(r"pass(word)?|secret|token|credential", re.I)
PEM_SHAPE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
REQUIRED_ENV = re.compile(r"\$\{([A-Z][A-Z0-9_]*):\?[^}]*\}")


def compose_volumes(text):
    """Named volumes declared in the top-level volumes: block."""
    in_block = False
    names = []
    for line in text.splitlines():
        if line.startswith("volumes:"):
            in_block = True
            continue
        if in_block:
            if line and not line.startswith((" ", "#")):
                break
            m = re.match(r"^  ([A-Za-z0-9_.-]+):", line)
            if m:
                names.append(m.group(1))
    return names


def compose_mount_sources(text):
    """Named volumes mounted by services (long ``source:`` and short ``vol:/path`` syntax)."""
    sources = set()
    for line in text.splitlines():
        m = re.match(r"^\s*(?:-\s+)?source:\s*([A-Za-z0-9_.-]+)\s*$", line)
        if m:
            sources.add(m.group(1))
            continue
        m = re.match(r"^\s*-\s+([A-Za-z0-9_.-]+):(/[^\s:]+)(?::[a-z]+)?\s*$", line)
        if m:
            sources.add(m.group(1))
    return sources


def _flatten_strings(node, path=""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _flatten_strings(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _flatten_strings(value, f"{path}[{index}]")
    elif isinstance(node, str):
        yield path, node


# ---------------------------------------------------------------------------
# checks: each returns a list of problems (empty == OK)
# ---------------------------------------------------------------------------

def check_inventory_covers_volumes(inv, compose_text):
    declared = set(compose_volumes(compose_text))
    rows = [r for r in inv["inventory"] if r["kind"] == "named-volume"]
    ids = [r["id"] for r in rows]
    problems = []
    if len(ids) != len(set(ids)):
        problems.append("an inventory row appears twice (one authoritative classification each)")
    classified = set(ids)
    for volume in sorted(declared - classified):
        problems.append(f"{volume}: declared in docker-compose.yml but not classified")
    for volume in sorted(classified - declared):
        problems.append(f"{volume}: classified but not declared in docker-compose.yml")
    decisions = {"include", "exclude", "legacy-unmounted"}
    for row in rows:
        if row["decision"] not in decisions:
            problems.append(f"{row['id']}: decision {row['decision']!r} is not one of {sorted(decisions)}")
        if row["decision"] == "exclude" and not row.get("reason", "").strip():
            problems.append(f"{row['id']}: excluded without a reason")
    return problems


def check_mounted_matches_decisions(inv, compose_text):
    mounted = compose_mount_sources(compose_text)
    problems = []
    for row in inv["inventory"]:
        if row["kind"] != "named-volume":
            continue
        volume, decision = row["id"], row["decision"]
        if decision in ("include",) and row.get("conditional"):
            continue  # optional tier: mounted only when its profile is active
        if decision == "include" and volume not in mounted:
            problems.append(f"{volume}: included but no service mounts it")
        if decision == "legacy-unmounted" and volume in mounted:
            problems.append(f"{volume}: declared legacy-unmounted but a service mounts it")
    return problems


def _profile_text(inv):
    return (ROOT / inv["artifacts"]["profile"]).read_text()


def check_cold_policy(inv):
    profile = _profile_text(inv)
    problems = []
    hooks = re.findall(
        r"- stage: ([a-z-]+)\n\s+description: \"[^\"]*\"\n\s+run: >-\n((?:\s+.*\n)+?)(?=\s+(?:fatal|-\s+stage|exclude|retention|schedule|hooks):)",
        profile,
    )
    stages = {stage: body for stage, body in hooks}
    pre = [body for stage, body in hooks if stage == "pre-backup"]
    if not any("stop " in body for body in pre):
        problems.append("no pre-backup hook stops the writer services")
    if not any("ps -q" in body for body in pre):
        problems.append("no pre-backup quiesce assertion (a stop hook alone can silently race)")
    fatal_count = len(re.findall(r"fatal: true", profile))
    if fatal_count < len(hooks):
        problems.append("a hook is not fatal: a non-fatal cold hook lets restic run against a live stack")
    if "post-run-success" not in stages:
        problems.append("no post-run-success hook bringing the stack back up")
    if "post-run-error" not in stages:
        problems.append("no post-run-error hook: a failed backup must not leave the stack down")
    # the cold window is only an honest downtime figure if the start hooks
    # gate on healthchecks: `up -d --wait` returns when Compose saw them green
    for name in ("post-run-success", "post-run-error"):
        body = stages.get(name, "")
        if "up -d --wait" not in body:
            problems.append(
                f"the fatal {name} hook starts the stack without --wait: the cold "
                "window would end when the start command was issued, not when the "
                "writers are actually ready again"
            )
    # the downtime figure is only honest if its boundaries are stamped by the
    # hooks that open and close the window themselves - the runner records the
    # interval between these two stamps, never the profile process lifetime
    stop_hook = next((b for b in pre if "stop " in b), "")
    if 'date +%s > "${MRMAP_SR_TMP}/t0"' not in stop_hook:
        problems.append(
            "the stop hook does not stamp the cold window opening (t0): the "
            "recorded cold window would be an assumption, not a measurement"
        )
    if 'date +%s > "${MRMAP_SR_TMP}/t1"' not in stages.get("post-run-success", ""):
        problems.append(
            "the post-run-success hook does not stamp the cold window close (t1) "
            "after its `up -d --wait` returned: the writers-ready moment would "
            "not be measured"
        )
    # one authoritative writer set (policy.writer_services). resticprofile runs
    # hooks in a plain shell that cannot see the runner's bash array, so the
    # hooks name the services literally and every list is held against the
    # inventory here
    writers = (inv.get("policy") or {}).get("writer_services")
    if not writers:
        problems.append("the inventory has no policy.writer_services list")
    else:
        for stage, body in hooks:
            if "docker compose" not in body or not re.search(r"\b(stop|up)\b", body):
                continue
            for writer in writers:
                if not re.search(rf"(?<![\w-]){re.escape(writer)}(?![\w-])", body):
                    problems.append(
                        f"the fatal {stage} hook does not name the writer "
                        f"{writer!r} of policy.writer_services"
                    )
    # every snapshot must carry the run id, so the restore selects its source
    # by tag instead of trusting repository recency
    if "run-${MRMAP_SR_RUN_ID}" not in profile:
        problems.append(
            "the profile's snapshot tag lacks the per-run run-${MRMAP_SR_RUN_ID} "
            "tag the runner selects the restore source by"
        )
    for row in inv["inventory"]:
        if row["kind"] == "named-volume" and row["decision"] == "include" and row.get("cold_backup"):
            owner = row["owner"]
            if not any(word in owner for word in ("postgis", "redis")):
                problems.append(f"{row['id']}: marked cold_backup but owned by neither postgis nor redis")
    # the cold rows must cover the database and the broker volume
    cold = {r["id"] for r in inv["inventory"] if r.get("cold_backup")}
    for must_be_cold in ("db-data-19", "mem-db-data"):
        if must_be_cold not in cold:
            problems.append(f"{must_be_cold}: not marked cold_backup - a live copy is unsupported")
    if re.search(r"recreate", profile):
        problems.append("a hook recreates containers (config reload during backup)")
    return problems


def check_no_inline_secrets(inv):
    profile = _profile_text(inv)
    problems = []
    if re.search(r"^\s*password\s*:", profile, re.M):
        problems.append("the profile carries an inline password (password-file only)")
    if "password-file" not in profile:
        problems.append("the profile does not reference a password-file")
    for _, value in _flatten_strings(inv, "inventory"):
        if PEM_SHAPE.search(value):
            problems.append("a private key shape appears in the inventory")
    stager = (ROOT / inv["artifacts"]["stager"]).read_text()
    if re.search(r"echo\s+['\"]?\$\{?(DB_PASSWORD|GRAFANA_ADMIN_PASSWORD|REDIS_PASSWORD)", stager):
        problems.append("the stager echoes a credential value")
    return problems


def check_secret_custody(inv, compose_text):
    required = {m.group(1) for m in REQUIRED_ENV.finditer(compose_text)}
    custody = {item["name"] for item in inv["secret_custody"]["items"]}
    problems = []
    for name in sorted(required - custody):
        problems.append(f"{name}: Compose demands it via ${{VAR:?}} but it has no custody item")
    for name in sorted(custody - required - {"restic-repository-key", "ext_auth_keys (Fernet)"}):
        problems.append(f"{name}: custody item for a variable the Compose file never requires")
    return problems


def check_file_backed_credentials(inv):
    problems = []
    rows = {r["id"]: r for r in inv["inventory"]}
    media = rows.get("backend-media")
    if not media or media["decision"] != "include":
        problems.append("backend-media must be included: it carries the Fernet key files")
    elif not media.get("file_backed_credentials"):
        problems.append("backend-media is not flagged as carrying file-backed credentials")
    elif "ext_auth_keys" not in media.get("note", ""):
        problems.append("backend-media does not name ext_auth_keys as the file-backed credential")
    # the claim is only true while the model stores keys as files under MEDIA_ROOT
    security_model = (ROOT / "backend" / "registry" / "models" / "security.py").read_text()
    if "key_file" not in security_model or "ext_auth_keys" not in security_model:
        problems.append("registry/models/security.py no longer stores Fernet keys under ext_auth_keys")
    return problems


def check_privilege_boundary(inv):
    problems = []
    dockerfile = (ROOT / "docker" / "backend" / "alpine.Dockerfile").read_text()
    if "adduser -D -u 1000" not in dockerfile or "USER mrmapuser" not in dockerfile:
        problems.append("the backend image no longer runs as uid 1000 (mrmapuser): the inventory's ownership claim is stale")
    compose_text = COMPOSE.read_text()
    user_lines = re.findall(r"^\s+user:\s*\"?([^\"\n]+)\"?\s*$", compose_text, re.M)
    if sorted(user_lines) != ["0:0"]:
        problems.append(f"docker-compose.yml runs user overrides {sorted(user_lines)}, the inventory claims the only exception is the docker-api 0:0 sidecar")
    if "1000" not in json.dumps(inv["privilege_boundary"]):
        problems.append("the privilege boundary does not pin the 1000:1000 restore semantics")
    if "docker group" not in json.dumps(inv["privilege_boundary"]).lower():
        problems.append("the backup actor's docker-group-only boundary is not stated")
    return problems


def check_deployment_matrix(inv):
    problems = []
    listed = set()
    for variant in inv["deployment_matrix"]["production_variants"]:
        for name in variant["compose_files"]:
            listed.add(name)
            if not (ROOT / name).is_file():
                problems.append(f"{name}: listed variant file is missing")
    excluded = set(inv["deployment_matrix"]["non_production_variants_excluded"]["files"])
    on_disk = {p.name for p in ROOT.glob("docker-compose*.yml")}
    for name in sorted(on_disk - listed - excluded):
        problems.append(f"{name}: on disk but in neither the production matrix nor the excluded set")
    restic = inv["tools"]["restic"]
    profile = _profile_text(inv)
    if f'version: "{inv["tools"]["resticprofile"]["pinned_version"]}"' not in profile:
        problems.append("the profile does not pin resticprofile's declared version")
    if not re.fullmatch(r"\d+\.\d+\.\d+", restic["pinned_version"]):
        problems.append("restic is not pinned to an exact version")
    if restic["pinned_version"] not in restic["pinned_image"]:
        problems.append("the restic image tag does not carry the pinned version")
    if re.search(r":(latest|main)\b", json.dumps(inv["tools"])):
        problems.append("a tool is pinned to a floating tag")
    commands = " ".join(restic.get("json_status_commands", []))
    for command in ("snapshots --json", "stats --json", "check --json"):
        if command not in commands:
            problems.append(f"the restic {command} capability is not substantiated in json_status_commands")
    return problems


def check_evidence(inv):
    evidence_path = ROOT / inv["artifacts"]["evidence_report"]
    problems = []
    if not evidence_path.is_file():
        return [f"{evidence_path.relative_to(ROOT)} is missing"]
    evidence = json.loads(evidence_path.read_text())
    measured = evidence.get("status") == "measured"
    for measurement in inv["measurements"]:
        entry = evidence.get("measurements", {}).get(measurement["id"])
        if entry is None:
            problems.append(f"{measurement['id']}: absent from the evidence report")
            continue
        if entry.get("status") != measurement["status"]:
            problems.append(
                f"{measurement['id']}: evidence says {entry.get('status')!r}, the inventory says {measurement['status']!r}")
        if measurement["status"] == "pending_live_run" and measured:
            problems.append(f"{measurement['id']}: a pending figure is reported as measured")
        if measurement["status"] != "pending_live_run":
            # the inventory only leaves pending once the live run happened:
            # then every declared figure must really be in the report, and a
            # number must be a positive number - a hollow "measured" is red
            for field in measurement.get("fields", []):
                value = entry.get(field)
                if value is None:
                    problems.append(f"{measurement['id']}.{field}: declared but missing from the evidence")
                elif field.endswith("_json") or field == "repository_check":
                    if not isinstance(value, dict):
                        problems.append(f"{measurement['id']}.{field}: not the JSON object the run records")
                elif not (isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0):
                    problems.append(f"{measurement['id']}.{field}: not a positive measured number")
    if measured:
        verification = evidence.get("verification", {})
        for expected, actual in (
            ("seed_file_digest_expected", "seed_file_digest_restored"),
            ("incremental_file_digest_expected", "incremental_file_digest_restored"),
            ("second_incremental_file_digest_expected", "second_incremental_file_digest_restored"),
        ):
            if expected in verification and verification.get(expected) != verification.get(actual):
                problems.append(f"{actual}: restored digest differs from the expected one")
        if verification.get("media_owner_before") != verification.get("media_owner_after_restore"):
            problems.append("restored media ownership differs from the pre-backup ownership")
        # a measured report proves the verification with digests and counts,
        # not with prose: shapes are enforced, not existence hoped for
        for key, value in verification.items():
            if key.endswith("digest_expected") or key.endswith("digest_restored"):
                if not re.fullmatch(r"[0-9a-f]{64}", str(value)):
                    problems.append(f"verification.{key}: not a sha256 hex digest")
        for key in ("probe_rows_before", "probe_rows_at_snapshot", "probe_rows_after_restore"):
            if not isinstance(verification.get(key), int):
                problems.append(f"verification.{key}: the measured row counts are missing")
        if not re.fullmatch(r"[0-9a-f]+", str(verification.get("snapshot", ""))):
            problems.append("verification.snapshot: the restore source snapshot is not recorded")
        if not re.fullmatch(r"run-\S+", str(verification.get("snapshot_tag", ""))):
            problems.append("verification.snapshot_tag: the restore was not proven against this run's snapshot tag")
        unconditional = {r["id"] for r in inv["inventory"]
                         if r["kind"] == "named-volume" and r["decision"] == "include"
                         and not r.get("conditional")}
        conditional = {r["id"] for r in inv["inventory"]
                       if r["kind"] == "named-volume" and r["decision"] == "include"
                       and r.get("conditional")}
        staged = set(verification.get("staged_volumes", []))
        for volume in sorted(unconditional - staged):
            problems.append(f"verification.staged_volumes: {volume} is included unconditionally but never staged")
        for volume in sorted(staged - unconditional - conditional):
            problems.append(f"verification.staged_volumes: {volume} is not part of the include set")
        skipped = set(verification.get("skipped_conditional_volumes", []))
        for volume in sorted(skipped - conditional):
            problems.append(f"verification.skipped_conditional_volumes: {volume} is not a conditional include")
    for path, value in _flatten_strings(evidence, "evidence"):
        if PEM_SHAPE.search(value):
            problems.append(f"{path}: private key material in the evidence")
        key = path.rsplit(".", 1)[-1].split("[")[0]
        if SECRET_KEY_SHAPE.search(key) and not value.startswith("{"):
            problems.append(f"{path}: secret-shaped key {key!r} carries a value in the evidence")
    return problems


def check_record_wired(inv):
    problems = []
    record = ROOT / inv["artifacts"]["record"]
    if not record.is_file():
        return [f"{record.relative_to(ROOT)} is missing"]
    text = record.read_text()
    for artifact in ("system_recovery.json", "run_poc.sh", "resticprofile.profile.yaml"):
        if artifact not in text:
            problems.append(f"the record does not name {artifact}")
    index = (ROOT / "docs" / "source" / "development" / "index.rst").read_text()
    if "system-recovery-poc" not in index:
        problems.append("the record is not registered in docs/source/development/index.rst")
    if "not validated here" not in text:
        problems.append("the record does not separate what was measured from what is pending the live run")
    return problems


def check_runner_safety(inv):
    """The host-safety gate of review 6397440916: the runner may only ever
    touch resources it owns, may only tear them down after proving ownership,
    and may not install its cleanup trap before the fail-closed preflight.
    Comments are excluded: only executable lines are held against the rules."""
    runner = (ROOT / inv["artifacts"]["runner"]).read_text()
    lines = runner.splitlines()
    code = [(i, line) for i, line in enumerate(lines) if not line.lstrip().startswith("#")]
    problems = []
    if "--remove-orphans" in runner:
        problems.append("the runner cleans up with --remove-orphans (root AGENTS.md forbids it in job cleanup)")

    def line_of(needle, pool=None):
        return next((i for i, line in (pool or code) if needle in line), None)

    trap = line_of("trap cleanup EXIT")
    if trap is None:
        problems.append("no cleanup trap: created resources would outlive the run")
        return problems
    head = [(i, line) for i, line in code if i < trap]
    if not any("label=com.docker.compose.project=$PROJECT" in line for _, line in head):
        problems.append("the project-ownership gate does not run before the trap: a preflight failure could tear down a foreign stack")
    if not any("fail_closed" in line for _, line in head):
        problems.append("the preflight does not fail closed")
    for marker, what in (("up -d", "brings the stack up"),
                         ("volume create", "creates volumes"),
                         ("docker run ", "runs containers")):
        # column-0 code lines only: a helper *defined* before the trap has not run
        if any(marker in line for _, line in head if not line.startswith((" ", "\t"))):
            problems.append(f"the runner {what} before the cleanup trap is installed")
    for i, line in code:
        if "docker volume create" in line and "--label" not in line:
            problems.append(f"line {i + 1}: docker volume create without the job-ownership label")
    if 'RESTORE_PREFIX="$PROJECT-sr1746-$SR_RUN_ID"' not in runner:
        problems.append("restore volumes are not named uniquely per project and run: concurrent runs could collide")
    if "SR_CREATED_VOLUMES+=(" not in runner:
        problems.append("created volumes are not registered for cleanup")
    rms = [i for i, line in code if "docker volume rm" in line]
    inspects = [i for i, line in code if "docker volume inspect" in line]
    if len(rms) != 1:
        problems.append("docker volume rm must appear exactly once, behind the ownership check of the remove helper")
    elif not inspects or inspects[0] > rms[0] or "refusing to remove" not in runner:
        problems.append("the volume removal does not verify the ownership label before deleting")
    down = line_of("down -v")
    cleanup_start = line_of("cleanup() {")
    if down is not None and (cleanup_start is None or cleanup_start > down
                             or not any("SR_STACK_UP" in lines[i] for i in range(cleanup_start, down))):
        problems.append("compose down -v is not guarded by this run having started the stack")
    for i, line in code:
        # a "$PROJECT-..." style name addresses the live data of the stack: the
        # harness may only create and remove the volumes it restored itself.
        # Inline comments are dropped so a helper's own usage example cannot
        # satisfy (or fake) the rule
        call = re.search(r'(?:^|[\s;])(register_volume|remove_owned_volume) +(\S+)',
                         line.split(" #", 1)[0])
        if call:
            arg = call.group(2).strip('"')
            if not (arg.startswith("$RESTORE_PREFIX") or arg == "$v"):
                problems.append(
                    f"line {i + 1}: {call.group(1)} {call.group(2)} names a volume this run "
                    "did not restore: the live data of the stack is never mutated")

    # the cold-window and measurement contract, enforced where it is decided:
    # in the executable lines of the runner itself (comments cannot satisfy it)
    code_text = "\n".join(line for _, line in code)
    writers = (inv.get("policy") or {}).get("writer_services") or []
    declared_writers = re.search(r"^WRITERS=\(([^)]*)\)", code_text, re.M)
    if not writers:
        problems.append("the inventory declares no policy.writer_services to hold the runner against")
    elif not declared_writers:
        problems.append("the runner has no WRITERS array to hold against policy.writer_services")
    elif sorted(declared_writers.group(1).split()) != sorted(writers):
        problems.append(
            f"the runner's WRITERS array {sorted(declared_writers.group(1).split())} "
            f"is not the inventory's policy.writer_services {sorted(writers)}")
    for needle, what in (
        ('printenv POSTGRES_USER', "does not read the database user from the running stack"),
        ('printenv POSTGRES_DB', "does not read the database name from the running stack"),
        ("up -d --wait", "never gates a stack start on Compose's healthchecks"),
        ("check --json", "does not run restic check after the cold backups"),
        ("snapshots --json --tag", "selects the restore source without the per-run snapshot tag"),
        (".staging-manifest", "does not gate on the stager's manifest of what really entered the snapshot"),
        ('SR_TMP="$(mktemp', "does not write its seed files to a per-run temporary directory"),
        ('MRMAP_SR_STAGING="$(mktemp', "does not create the staging root as a per-run private directory"),
        ('export MRMAP_SR_TMP="$SR_TMP"', "does not hand the hook-stamped cold window directory to the profile"),
        ('cat "$SR_TMP/t0"', "does not read back the cold window stamp of the stop hook"),
        ('cat "$SR_TMP/t1"', "does not read back the cold window stamp of the post-run hook"),
    ):
        if needle not in code_text:
            problems.append(f"the runner {what}")
    if not re.search(r'pg_isready\s+-U\s+"\$DB_USER"\s+-d\s+"\$SR_DB"', code_text):
        problems.append("the runner probes postgres with pg_isready unscoped: "
                        "without -d it can pass against any database the user may open")

    stager = (ROOT / inv["artifacts"]["runner"]).with_name("stage_volumes.sh")
    if not stager.is_file():
        problems.append(f"the staging hook next to the runner is missing: {stager}")
    else:
        staged = stager.read_text()
        staged_code = "\n".join(l for l in staged.splitlines() if not l.lstrip().startswith("#"))
        if "com.docker.compose.volume" not in staged:
            problems.append("the stager does not resolve the live volumes through Compose's "
                            "ownership labels: a wrong name is silently backed up empty")
        if re.search(r'\$\{?MRMAP_SR_PROJECT\}?-\$\{?vol', staged):
            problems.append("the stager guesses docker volume names from the project name "
                            "instead of resolving them from the labels")
        if "chmod -R a+rX" not in staged_code:
            problems.append("the stager does not open the staged tree for the backup actor "
                            "(restic runs as a non-root user and cannot read e.g. 0700 PGDATA)")
        if "rm -rf" not in staged_code:
            problems.append("the stager does not reset each staging subtree: a merged tar would "
                            "leak files deleted since the previous backup into this snapshot")
        if "conditional" not in staged_code:
            problems.append("the stager does not distinguish conditional includes: a not-deployed "
                            "optional tier would abort every run of the PoC")
        if ".staging-manifest" not in staged_code:
            problems.append("the stager writes no staging manifest: the runner cannot prove which "
                            "volumes entered the snapshot")
    return problems


CHECKS = [
    ("inventory-classifies-every-volume", check_inventory_covers_volumes, "compose"),
    ("mounted-volumes-match-decisions", check_mounted_matches_decisions, "compose"),
    ("cold-policy-in-hooks", check_cold_policy, "inventory"),
    ("no-inline-secrets", check_no_inline_secrets, "inventory"),
    ("secret-custody-complete", check_secret_custody, "compose"),
    ("file-backed-credentials-covered", check_file_backed_credentials, "inventory"),
    ("privilege-boundary", check_privilege_boundary, "inventory"),
    ("deployment-matrix-and-pins", check_deployment_matrix, "inventory"),
    ("runner-cleanup-is-job-owned", check_runner_safety, "inventory"),
    ("evidence-honest", check_evidence, "inventory"),
    ("record-wired", check_record_wired, "inventory"),
]


def main():
    try:
        inv = json.loads(INVENTORY.read_text())
        compose_text = COMPOSE.read_text()
    except (OSError, json.JSONDecodeError) as error:
        print(f"harness: {error}", file=sys.stderr)
        return 2
    failures = 0
    for name, check, needs in CHECKS:
        try:
            problems = check(inv, compose_text) if needs == "compose" else check(inv)
        except (OSError, KeyError, json.JSONDecodeError) as error:
            print(f"ERROR {name}: {error}")
            failures += 1
            continue
        for problem in problems:
            failures += 1
            print(f"FAIL  {name}\n      {problem}")
        if not problems:
            print(f"OK    {name}")
    if failures:
        print(f"{failures} system-recovery PoC violation(s)")
        return 1
    print("the system-recovery PoC of #1746 agrees with the committed reality it names")
    return 0


if __name__ == "__main__":
    sys.exit(main())
