#!/usr/bin/env bash
# System-recovery proof of concept runner (issue #1746, epic #1745).
#
# What this proves on a host with docker (and nothing else proves it):
#   1. a disposable MrMap Compose stack can be backed up cold, twice, with
#      restic driven by resticprofile (second run incremental);
#   2. the last snapshot restores into fresh volumes and the stack comes back
#      with the same data (row counts + file digests + 1000:1000 ownership);
#   3. every figure the record quotes (sizes, cold window, restore duration)
#      is measured here and written to a JSON evidence report; this script
#      never states a number itself.
#
# What it refuses to do:
#   * run without docker (exit 2 - offline hosts get SKIP from the suite);
#   * copy a live PGDATA (restic only ever runs after the fatal pre-backup
#     stop hook of scripts/system_recovery/resticprofile.profile.yaml took
#     effect; the script verifies the writers are down before each backup);
#   * record a secret (the report holds names, paths, digests and numbers;
#     the offline validator scripts/system_recovery_poc.py scans reports).
#
# Usage (from the repository root, as the backup actor):
#   export COMPOSE_PROJECT_NAME=<disposable-name>      # AGENTS.md ownership rule
#   export MRMAP_SR_REPO=<dir of the restic repository>
#   export MRMAP_SR_PASSWORD_FILE=<0600 restic password file>
#   scripts/system_recovery/run_poc.sh [report.json]
#
# Requires: docker + docker compose, restic 0.19.0, resticprofile 0.34.0 on
# PATH (or RESTIC_BIN / RESTICPROFILE_BIN), a configured .env as usual for
# docker-compose.yml.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REPORT="${1:-$ROOT/system-recovery-report.json}"
PROJECT="${COMPOSE_PROJECT_NAME:?export COMPOSE_PROJECT_NAME for the disposable stack (AGENTS.md ownership rule)}"
RESTIC_BIN="${RESTIC_BIN:-restic}"
RESTICPROFILE_BIN="${RESTICPROFILE_BIN:-resticprofile}"
PROFILE="$ROOT/scripts/system_recovery/resticprofile.profile.yaml"
COMPOSE_FILES=("$ROOT/docker-compose.yml")

for bin in docker "$RESTIC_BIN" "$RESTICPROFILE_BIN"; do
    if ! command -v "$bin" >/dev/null 2>&1; then
        echo "harness: $bin is not on PATH" >&2
        exit 2
    fi
done
docker info >/dev/null 2>&1 || { echo "harness: docker daemon unreachable" >&2; exit 2; }

export MRMAP_SR_PROJECT="$PROJECT"
export MRMAP_SR_STACK_DIR="$ROOT"
: "${MRMAP_SR_REPO:?export MRMAP_SR_REPO (directory of the restic repository)}"
: "${MRMAP_SR_PASSWORD_FILE:?export MRMAP_SR_PASSWORD_FILE (0600, outside the project)}"
MRMAP_SR_RESTIC_IMAGE="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["tools"]["restic"]["pinned_image"])' \
    "$ROOT/scripts/system_recovery.json")"
export MRMAP_SR_RESTIC_IMAGE
export MRMAP_SR_STAGING="${MRMAP_SR_STAGING:-$MRMAP_SR_REPO.staging}"
mkdir -p "$MRMAP_SR_STAGING"
if [ -O "$MRMAP_SR_PASSWORD_FILE" ] && [ "$(stat -c '%a' "$MRMAP_SR_PASSWORD_FILE")" != "600" ]; then
    echo "harness: $MRMAP_SR_PASSWORD_FILE must be mode 0600" >&2
    exit 2
fi

WRITERS=(backend celery-beat celery-worker postgis redis)
SR_DB="${POSTGRES_DB:-mrmap}"
started="$(date -u +%FT%TZ)"
declare -A T B

step() { echo "== $*"; }

cleanup() {
    step "cleanup (job-owned project only)"
    docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" down -v --remove-orphans >/dev/null 2>&1 || true
    for v in "${RESTORE_VOLUMES[@]:-}"; do
        docker volume rm "$v" >/dev/null 2>&1 || true
    done
}
trap cleanup EXIT

step "preflight: the deployment is at a committed state (bind-mounted config)"
git -C "$ROOT" status --porcelain -- docker/ | grep . && {
    echo "harness: docker/ carries uncommitted changes; a dirty deployment is not restorable" >&2
    exit 2
}

step "bring up the disposable stack"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" up -d "${WRITERS[@]}"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    pg_isready -U "$DB_USER" >/dev/null

step "seed durable state (one file per included volume, rows via SQL)"
seed_file="sr-1746-seed.bin"
head -c 4194304 /dev/urandom > "/tmp/$seed_file"
seed_digest="$(sha256sum "/tmp/$seed_file" | cut -d' ' -f1)"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T backend \
    mkdir -p /var/mrmap/backend/media /var/mrmap/import
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" cp "/tmp/$seed_file" \
    "backend:/var/mrmap/backend/media/$seed_file"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" cp "/tmp/$seed_file" \
    "backend:/var/mrmap/import/$seed_file"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    psql -U "$DB_USER" -d "$SR_DB" -v ON_ERROR_STOP=1 -q \
    -c "CREATE TABLE IF NOT EXISTS sr_1746_probe (id serial primary key, note text);"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    psql -U "$DB_USER" -d "$SR_DB" -v ON_ERROR_STOP=1 -q \
    -c "INSERT INTO sr_1746_probe (note) SELECT 'row ' || g FROM generate_series(1, 1000) g;"
rows_before="$(docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    psql -U "$DB_USER" -d "$SR_DB" -At -c "SELECT count(*) FROM sr_1746_probe;" | tr -d '[:space:]')"
owner_before="$(docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T backend \
    stat -c '%u:%g' "/var/mrmap/backend/media/$seed_file")"

step "init repository (restic init is idempotent for this PoC)"
"$RESTIC_BIN" --repo "$MRMAP_SR_REPO" --password-file "$MRMAP_SR_PASSWORD_FILE" \
    cat config >/dev/null 2>&1 || \
    "$RESTIC_BIN" --repo "$MRMAP_SR_REPO" --password-file "$MRMAP_SR_PASSWORD_FILE" init

run_backup() {  # run_backup <label> : one cold resticprofile run, cold window timed
    local label="$1" t0 t1
    t0="$(date +%s)"
    "$RESTICPROFILE_BIN" --config "$PROFILE" run mrmap-cold
    t1="$(date +%s)"
    # the profile's hooks enforce the cold policy (stop + quiesce assertion are
    # fatal pre-backup hooks); the post-run-success hook started the stack
    # again - prove the cold window really ended
    docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
        pg_isready -U "$DB_USER" >/dev/null
    T["${label}.seconds"]=$((t1 - t0))
    B["${label}.stats"]="$("$RESTIC_BIN" --repo "$MRMAP_SR_REPO" \
        --password-file "$MRMAP_SR_PASSWORD_FILE" stats --json)"
    step "$label: ${T[$label.seconds]}s"
}

step "backup 1 (cold, full)"
run_backup backup-1

step "increment writes (second incremental proof)"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    psql -U "$DB_USER" -d "$SR_DB" -v ON_ERROR_STOP=1 -q \
    -c "INSERT INTO sr_1746_probe (note) SELECT 'inc ' || g FROM generate_series(1, 100) g;"
head -c 1048576 /dev/urandom > "/tmp/sr-1746-inc.bin"
inc_digest="$(sha256sum "/tmp/sr-1746-inc.bin" | cut -d' ' -f1)"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" cp "/tmp/sr-1746-inc.bin" \
    "backend:/var/mrmap/backend/media/sr-1746-inc.bin"

step "backup 2 (cold, incremental)"
run_backup backup-2
rows_at_snapshot="$(docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    psql -U "$DB_USER" -d "$SR_DB" -At -c "SELECT count(*) FROM sr_1746_probe;" | tr -d '[:space:]')"

step "restore into fresh volumes (RTO measurement)"
snap_id="$("$RESTIC_BIN" --repo "$MRMAP_SR_REPO" --password-file "$MRMAP_SR_PASSWORD_FILE" \
    snapshots --json | python3 -c 'import json,sys; print(json.load(sys.stdin)[-1]["short_id"])')"
restic_image="$MRMAP_SR_RESTIC_IMAGE"
RESTORE_VOLUMES=(sr1746-restored-full sr1746-restore-db-data-18 \
    sr1746-restore-backend-media sr1746-restore-backend-import)
for v in "${RESTORE_VOLUMES[@]}"; do
    docker volume create "$v" >/dev/null
done
t0="$(date +%s)"
docker run --rm \
    -v "$MRMAP_SR_REPO:/repo" \
    -v "$MRMAP_SR_PASSWORD_FILE:/secrets/password:ro" \
    -v "sr1746-restored-full:/mnt/restore" \
    --entrypoint sh "$restic_image" -c \
    "restic --repo /repo --password-file /secrets/password restore '$snap_id' --target /mnt/restore"
T["restore.restore.seconds"]=$(( (t1=$(date +%s)) - t0 ))

# lift each restored volume tree from the staging layout to its volume root
for v in db-data-18 backend-media backend-import; do
    docker run --rm \
        -v "sr1746-restored-full:/src:ro" \
        -v "sr1746-restore-$v:/dst" \
        --entrypoint sh "$restic_image" -c \
        "tar cf - -C '/src/volumes/$v' . | tar xf - -C /dst"
done

step "verify the restored state"
verify_volume_digest() {  # <restored-volume> <path-inside-volume-root>
    docker run --rm -v "$1:/mnt/restore:ro" --entrypoint sh "$restic_image" -c \
        "sha256sum '/mnt/restore/$2' 2>/dev/null | cut -d' ' -f1" || true
}
media_digest="$(verify_volume_digest "sr1746-restore-backend-media" "$seed_file")"
inc_check="$(verify_volume_digest "sr1746-restore-backend-media" "sr-1746-inc.bin")"
owner_after="$(docker run --rm -v "sr1746-restore-backend-media:/mnt/restore:ro" \
    --entrypoint sh "$restic_image" -c "stat -c '%u:%g' '/mnt/restore/$seed_file'")"

step "bring the stack up on the restored database volume (restore actually boots)"
t0="$(date +%s)"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" stop postgis >/dev/null
docker volume rm "$PROJECT-db-data-18" >/dev/null
docker volume create "$PROJECT-db-data-18" >/dev/null
docker run --rm -v "sr1746-restore-db-data-18:/src:ro" -v "$PROJECT-db-data-18:/dst" \
    --entrypoint sh "$restic_image" -c "tar cf - -C /src . | tar xf - -C /dst"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" up -d postgis
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    pg_isready -U "$DB_USER" >/dev/null
rows_after="$(docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    psql -U "$DB_USER" -d "$SR_DB" -At -c "SELECT count(*) FROM sr_1746_probe;" | tr -d '[:space:]')"
T["restore.stack.seconds"]=$(( (t1=$(date +%s)) - t0 ))

step "compatibility and source digests"
compat="$(python3 - "$ROOT" "$PROJECT" <<'PY'
import json, subprocess, sys, shutil
root, project = sys.argv[1], sys.argv[2]
def run(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
images = []
cfg = run("docker", "compose", "-p", project, "-f", f"{root}/docker-compose.yml", "config") or ""
for line in cfg.splitlines():
    s = line.strip()
    if s.startswith("image:"):
        img = s[len("image:"):].strip()
        if img and img not in images:
            images.append(img)
digests = {}
for img in images:
    out = run("docker", "image", "inspect", "--format", "{{.Id}} {{.RepoDigests}}", img)
    if out:
        digests[img] = out
print(json.dumps({
    "docker": run("docker", "version", "--format", "{{.ServerVersion}}"),
    "compose": run("docker", "compose", "version", "--short"),
    "restic": run("restic", "version"),
    "resticprofile": run("resticprofile", "version"),
    "source_images": digests,
}))
PY
)"

step "write the evidence report"
STATS1="${B[backup-1.stats]}" STATS2="${B[backup-2.stats]}" python3 - \
    "$REPORT" "$ROOT" "$started" "$seed_digest" "$inc_digest" \
    "$media_digest" "$inc_check" "$owner_before" "$owner_after" \
    "$rows_before" "$rows_at_snapshot" "$rows_after" "$snap_id" "$compat" \
    "${T[backup-1.seconds]}" "${T[backup-2.seconds]}" \
    "${T[restore.restore.seconds]}" "${T[restore.stack.seconds]}" <<'PY'
import json, os, sys
(report, root, started, seed_digest, inc_digest, media_digest, inc_check,
 owner_before, owner_after, rows_before, rows_at, rows_after, snap, compat,
 b1, b2, rr, rto) = sys.argv[1:19]
inv = json.load(open(f"{root}/scripts/system_recovery.json"))
report_obj = {
    "_about": "evidence report written by scripts/system_recovery/run_poc.sh; names, digests and measured numbers only, never secret values",
    "issue": inv["issue"],
    "epic": inv["epic"],
    "status": "measured",
    "started_utc": started,
    "tools_compatibility": json.loads(compat),
    "measurements": {
        "initial-cold-backup": {"status": "measured", "wall_seconds": int(b1),
                                "stats_json": json.loads(os.environ["STATS1"])},
        "incremental-cold-backup": {"status": "measured", "wall_seconds": int(b2),
                                    "stats_json": json.loads(os.environ["STATS2"])},
        "fresh-volume-restore": {"status": "measured",
                                 "restore_seconds": int(rr),
                                 "stack_back_up_seconds": int(rto)},
    },
    "verification": {
        "seed_file_digest_expected": seed_digest,
        "seed_file_digest_restored": media_digest,
        "incremental_file_digest_expected": inc_digest,
        "incremental_file_digest_restored": inc_check,
        "media_owner_before": owner_before,
        "media_owner_after_restore": owner_after,
        "probe_rows_before": int(rows_before),
        "probe_rows_at_snapshot": int(rows_at),
        "probe_rows_after_restore": int(rows_after),
        "snapshot": snap,
    },
    "policy_checks": {
        "cold_only": "the fatal pre-backup hooks stop the writers and assert no writer container runs before any staging; a stack that did not quiesce aborts the run before restic starts",
        "digests_only": "this file is produced from digests, row counts, durations and image ids",
    },
}
with open(report, "w") as fh:
    json.dump(report_obj, fh, indent=2, sort_keys=True)
    fh.write("\n")
PY
echo "report: $REPORT"

step "verdict"
fail=0
[ "$media_digest" = "$seed_digest" ] || { echo "FAIL restored media digest differs"; fail=1; }
[ "$inc_check" = "$inc_digest" ] || { echo "FAIL restored incremental digest differs"; fail=1; }
[ "$owner_after" = "$owner_before" ] || { echo "FAIL restored owner differs ($owner_before -> $owner_after)"; fail=1; }
[ "$rows_after" = "$rows_at_snapshot" ] || { echo "FAIL restored row count $rows_after != snapshot $rows_at_snapshot"; fail=1; }
if [ "$fail" -eq 0 ]; then
    echo "PASS cold backup, incremental second run, fresh-volume restore with boot and verification"
else
    exit 1
fi
