#!/usr/bin/env bash
# System-recovery proof of concept runner (issue #1746, epic #1745).
#
# What this proves on a host with docker (and nothing else proves it):
#   1. a disposable MrMap Compose stack can be backed up cold three times with
#      restic driven by resticprofile (one full + two incremental runs); each
#      snapshot carries the run id as a tag, and `restic check --json` proves
#      the repository healthy after every one of the three backups;
#   2. the last snapshot restores into fresh volumes and the stack comes back
#      with the same data (row counts + file digests + 1000:1000 ownership);
#   3. every figure the record quotes (sizes, cold window, restore duration)
#      is measured here and written to a JSON evidence report; this script
#      never states a number itself.
#
# What it refuses to do:
#   * run without docker (exit 2 - offline hosts get SKIP from the suite);
#   * touch a stack or volume it does not own: the preflight fails closed if
#     the project already has containers or volumes, every volume this run
#     creates is labelled with its run id and registered, and removals go
#     through remove_owned_volume, which refuses anything this run did not
#     create (orphan sweeping is forbidden by the root AGENTS.md job-cleanup
#     rule, and `down -v` runs only when this run started the stack);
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
#   export MRMAP_SR_STAGING=<staging root>             # optional; default: a
#       per-run mktemp directory (mode 0700) outside the repository, removed
#       when the run ends - the staged .env copy never outlives the run
#   scripts/system_recovery/run_poc.sh [report.json]   # default: the published
#       evidence artifact (artifacts.evidence_report of scripts/system_recovery.json)
#
# Requires: docker + docker compose, restic 0.19.0, resticprofile 0.34.0 on
# PATH (or RESTIC_BIN / RESTICPROFILE_BIN), a configured .env as usual for
# docker-compose.yml. Database credentials are read from the *running* stack
# (printenv in postgis), never from this shell: Compose never exports .env
# into the caller's environment, so the script must not depend on $DB_USER.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REPORT="${1:-}"
PROJECT="${COMPOSE_PROJECT_NAME:?export COMPOSE_PROJECT_NAME for the disposable stack (AGENTS.md ownership rule)}"
RESTIC_BIN="${RESTIC_BIN:-restic}"
RESTICPROFILE_BIN="${RESTICPROFILE_BIN:-resticprofile}"
PROFILE="$ROOT/scripts/system_recovery/resticprofile.profile.yaml"
COMPOSE_FILES=("$ROOT/docker-compose.yml")

# one identity per run: every volume, label and temp file this run creates
# carries it, and removals only ever accept it back
SR_RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$-${RANDOM}"
SR_LABEL_KEY="ai.mrmap.sr.poc.job"
SR_STACK_UP=""
SR_TMP=""
SR_STAGING_OWNED=""
SR_CREATED_VOLUMES=()

for bin in docker "$RESTIC_BIN" "$RESTICPROFILE_BIN"; do
    if ! command -v "$bin" >/dev/null 2>&1; then
        echo "harness: $bin is not on PATH" >&2
        exit 2
    fi
done
docker info >/dev/null 2>&1 || { echo "harness: docker daemon unreachable" >&2; exit 2; }

export MRMAP_SR_PROJECT="$PROJECT"
export MRMAP_SR_RUN_ID="$SR_RUN_ID"
export MRMAP_SR_STACK_DIR="$ROOT"
: "${MRMAP_SR_REPO:?export MRMAP_SR_REPO (directory of the restic repository)}"
: "${MRMAP_SR_PASSWORD_FILE:?export MRMAP_SR_PASSWORD_FILE (0600, outside the project)}"
MRMAP_SR_RESTIC_IMAGE="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["tools"]["restic"]["pinned_image"])' \
    "$ROOT/scripts/system_recovery.json")"
export MRMAP_SR_RESTIC_IMAGE
if [ -z "${MRMAP_SR_STAGING:-}" ]; then
    # per-run staging outside the repository (mktemp creates it mode 0700):
    # the staged plaintext copy of the deployment's .env never outlives the run
    MRMAP_SR_STAGING="$(mktemp -d "${TMPDIR:-/tmp}/mrmap-sr-staging-XXXXXXXX")"
    SR_STAGING_OWNED=1
fi
export MRMAP_SR_STAGING
if [ -z "$REPORT" ]; then
    # default to the published evidence artifact, never a stray file at the
    # repository root: the validator and the record read exactly this path
    REPORT="$ROOT/$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["artifacts"]["evidence_report"])' \
        "$ROOT/scripts/system_recovery.json")"
fi
if [ -O "$MRMAP_SR_PASSWORD_FILE" ] && [ "$(stat -c '%a' "$MRMAP_SR_PASSWORD_FILE")" != "600" ]; then
    echo "harness: $MRMAP_SR_PASSWORD_FILE must be mode 0600" >&2
    exit 2
fi

# the writer set of the stack; scripts/system_recovery.json
# policy.writer_services is the single authoritative list and the offline
# validator holds this array against it
WRITERS=(backend celery-beat celery-worker postgis redis)
DB_USER=""
SR_DB=""
started="$(date -u +%FT%TZ)"
declare -A T B

step() { echo "== $*"; }
fail_closed() { echo "harness: $*" >&2; exit 2; }

register_volume() {  # register_volume <name>: fail closed on collision, then create labelled + registered
    local name="$1"
    # `docker volume inspect` is the exact-name existence test: the `name`
    # filter of `docker volume ls` matches parts of a name, so it could never
    # prove that this precise volume does not exist yet
    if docker volume inspect --format '{{.Name}}' "$name" >/dev/null 2>&1; then
        fail_closed "volume $name already exists: this run never reuses or removes a volume it did not create"
    fi
    docker volume create --label "$SR_LABEL_KEY=$SR_RUN_ID" "$name" >/dev/null
    SR_CREATED_VOLUMES+=("$name")
}

remove_owned_volume() {  # <name>: remove only a volume this run created (label) or its compose up created (project)
    local v="$1" labels
    labels="$(docker volume inspect --format '{{ json .Config.Labels }}' "$v" 2>/dev/null || true)"
    case "$labels" in
        *"\"$SR_LABEL_KEY\":\"$SR_RUN_ID\""*) ;;  # created by this run
        *"\"com.docker.compose.project\":\"$PROJECT\""*) ;;  # created by this run's compose up
        *) echo "harness: refusing to remove $v: not owned by project $PROJECT or run $SR_RUN_ID" >&2; return 1 ;;
    esac
    docker volume rm "$v" >/dev/null 2>&1 || true
}

cleanup() {
    step "cleanup (only resources this run registered)"
    if [ -n "$SR_STACK_UP" ]; then
        # the project was empty at preflight, so down addresses only this run's stack
        docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" down -v >/dev/null 2>&1 || true
    fi
    local v
    for v in ${SR_CREATED_VOLUMES[@]+"${SR_CREATED_VOLUMES[@]}"}; do
        remove_owned_volume "$v" || true
    done
    if [ -n "$SR_TMP" ]; then
        rm -rf "$SR_TMP"
    fi
    if [ -n "$SR_STAGING_OWNED" ]; then
        # the staging tree held a plaintext copy of the deployment's .env:
        # it never outlives the run
        rm -rf "$MRMAP_SR_STAGING"
    fi
}

step "preflight: job-ownership gate (fails closed before any mutation or trap)"
# no cleanup trap exists yet: a failure here cannot tear down anything
[ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT")" ] || fail_closed \
    "project $PROJECT already has containers: this run would tear down a stack it does not own"
[ -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT")" ] || fail_closed \
    "project $PROJECT already has volumes: a leftover project is not this run's to remove"

step "preflight: the deployment is at a committed state (bind-mounted config)"
git -C "$ROOT" status --porcelain -- docker/ | grep . && {
    echo "harness: docker/ carries uncommitted changes; a dirty deployment is not restorable" >&2
    exit 2
}

# from here on the run owns what it creates, so the cleanup trap may exist
trap cleanup EXIT

step "bring up the disposable stack"
# the project was proven empty at preflight, so from this line on every
# container of the project belongs to this run: claim the stack *before*
# starting it, so a partially started stack is still cleaned up
SR_STACK_UP=1
# --wait: Compose returns only once the started services' healthchecks are
# green (postgis gates on pg_isready, backend on its own healthcheck), so
# every later measurement starts against a genuinely ready stack
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" up -d --wait "${WRITERS[@]}"
# the stack owns the database identity through the .env it started with, and
# Compose never exports .env into this shell: read it from the running
# container instead of assuming values this script cannot know
DB_USER="$(docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" \
    exec -T postgis printenv POSTGRES_USER | tr -d '[:space:]')"
SR_DB="$(docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" \
    exec -T postgis printenv POSTGRES_DB | tr -d '[:space:]')"
{ [ -n "$DB_USER" ] && [ -n "$SR_DB" ]; } || fail_closed \
    "could not read POSTGRES_USER/POSTGRES_DB from the running postgis container"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    pg_isready -U "$DB_USER" -d "$SR_DB" >/dev/null

step "seed durable state (one file per included volume, rows via SQL)"
SR_TMP="$(mktemp -d)"
# the profile's cold-window hooks stamp their own boundaries into this
# directory (see MRMAP_SR_TMP); the runner only reads them back
export MRMAP_SR_TMP="$SR_TMP"
seed_file="sr-1746-seed-$SR_RUN_ID.bin"
head -c 4194304 /dev/urandom > "$SR_TMP/$seed_file"
seed_digest="$(sha256sum "$SR_TMP/$seed_file" | cut -d' ' -f1)"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T backend \
    mkdir -p /var/mrmap/backend/media /var/mrmap/import
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" cp "$SR_TMP/$seed_file" \
    "backend:/var/mrmap/backend/media/$seed_file"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" cp "$SR_TMP/$seed_file" \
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

run_backup() {  # run_backup <label> : one cold resticprofile run, cold window stamped by its hooks
    local label="$1" w0 w1 t0 t1
    rm -f "$SR_TMP/t0" "$SR_TMP/t1"
    w0="$(date +%s)"
    # the profile's hooks enforce the cold policy and stamp its boundaries
    # themselves: the fatal pre-backup stop hook writes $SR_TMP/t0 as it stops
    # the writers, and the fatal post-run hook writes $SR_TMP/t1 only after its
    # `up -d --wait` saw every writer healthcheck green. The cold window is
    # that hook-stamped interval - the writers' real downtime - while the wall
    # figure stays the whole resticprofile run (hooks, retention and all); the
    # repository check and statistics taken below run once the writers are
    # already back up, so they belong to neither figure
    "$RESTICPROFILE_BIN" --config "$PROFILE" run mrmap-cold
    w1="$(date +%s)"
    t0="$(cat "$SR_TMP/t0" 2>/dev/null || true)"
    t1="$(cat "$SR_TMP/t1" 2>/dev/null || true)"
    { [ -n "$t0" ] && [ -n "$t1" ] \
        && [ "$t0" = "${t0//[!0-9]/}" ] && [ "$t1" = "${t1//[!0-9]/}" ] \
        && [ "$t1" -ge "$t0" ]; } || fail_closed \
        "the profile hooks did not stamp this run's cold window (t0=$t0 t1=$t1)"
    # prove the cold window really ended, independent of the hook's own word
    docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
        pg_isready -U "$DB_USER" -d "$SR_DB" >/dev/null
    # repository health is proven after every backup (upstream guidance), not
    # only at the end: a red check aborts before anything builds on the repo
    "$RESTIC_BIN" --repo "$MRMAP_SR_REPO" --password-file "$MRMAP_SR_PASSWORD_FILE" \
        check --json > "$SR_TMP/check-${label}.json"
    python3 -c 'import json, sys
lines = [line for line in open(sys.argv[1]) if line.strip()]
if not lines:
    sys.exit("restic check --json produced no output")
for line in lines:
    report = json.loads(line)
    if report.get("error"):
        sys.exit("restic check reported: %s" % report["error"])
' "$SR_TMP/check-${label}.json"
    T["${label}.seconds"]=$((w1 - w0))
    T["${label}.cold"]=$((t1 - t0))
    B["${label}.check"]="$(tail -n 1 "$SR_TMP/check-${label}.json")"
    B["${label}.stats"]="$("$RESTIC_BIN" --repo "$MRMAP_SR_REPO" \
        --password-file "$MRMAP_SR_PASSWORD_FILE" stats --json)"
    step "$label: ${T[$label.seconds]}s run, ${T[$label.cold]}s hook-stamped cold window, writers healthy, repository check clean"
}

step "backup 1 (cold, full)"
run_backup backup-1

step "increment writes 1 (first incremental proof)"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    psql -U "$DB_USER" -d "$SR_DB" -v ON_ERROR_STOP=1 -q \
    -c "INSERT INTO sr_1746_probe (note) SELECT 'inc ' || g FROM generate_series(1, 100) g;"
head -c 1048576 /dev/urandom > "$SR_TMP/sr-1746-inc-1.bin"
inc_digest="$(sha256sum "$SR_TMP/sr-1746-inc-1.bin" | cut -d' ' -f1)"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" cp "$SR_TMP/sr-1746-inc-1.bin" \
    "backend:/var/mrmap/backend/media/sr-1746-inc-1.bin"

step "backup 2 (cold, first incremental)"
run_backup backup-2

step "increment writes 2 (second incremental proof)"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    psql -U "$DB_USER" -d "$SR_DB" -v ON_ERROR_STOP=1 -q \
    -c "INSERT INTO sr_1746_probe (note) SELECT 'inc2 ' || g FROM generate_series(1, 50) g;"
head -c 1048576 /dev/urandom > "$SR_TMP/sr-1746-inc-2.bin"
inc2_digest="$(sha256sum "$SR_TMP/sr-1746-inc-2.bin" | cut -d' ' -f1)"
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" cp "$SR_TMP/sr-1746-inc-2.bin" \
    "backend:/var/mrmap/backend/media/sr-1746-inc-2.bin"

step "backup 3 (cold, second incremental)"
run_backup backup-3
rows_at_snapshot="$(docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" exec -T postgis \
    psql -U "$DB_USER" -d "$SR_DB" -At -c "SELECT count(*) FROM sr_1746_probe;" | tr -d '[:space:]')"

step "staging manifest: every unconditional include was really staged"
# the same authoritative include set the stager reads (scripts/system_recovery.json);
# a silently missing volume would turn the backup green over an incomplete snapshot
[ -f "$MRMAP_SR_STAGING/.staging-manifest" ] || fail_closed \
    "the staging hook wrote no manifest: staging did not run as the profile declares"
for v in $(python3 -c 'import json,sys
inv = json.load(open(sys.argv[1]))
print(" ".join(r["id"] for r in inv["inventory"]
               if r["kind"] == "named-volume" and r["decision"] == "include"
               and not r.get("conditional")))' "$ROOT/scripts/system_recovery.json"); do
    grep -qx "$v" "$MRMAP_SR_STAGING/.staging-manifest" || fail_closed \
        "$v: included unconditionally by the inventory but never staged"
done

step "restore into fresh volumes (RTO measurement)"
# the restore source is selected by this run's snapshot tag, never by "newest
# in the repository": a concurrent or leftover run can neither steal nor fake
# the source, and all three snapshots this run wrote must be present
snap_id="$("$RESTIC_BIN" --repo "$MRMAP_SR_REPO" --password-file "$MRMAP_SR_PASSWORD_FILE" \
    snapshots --json --tag "run-$SR_RUN_ID" | python3 -c 'import json, sys
snaps = json.load(sys.stdin)
if len(snaps) != 3:
    sys.exit("expected the 3 snapshots tagged run-%s, found %d" % (sys.argv[1], len(snaps)))
print(sorted(snaps, key=lambda s: s["time"])[-1]["short_id"])' "$SR_RUN_ID")"
restic_image="$MRMAP_SR_RESTIC_IMAGE"
# unique per project AND run: concurrent PoC runs can never collide on a volume
RESTORE_PREFIX="$PROJECT-sr1746-$SR_RUN_ID"
RESTORE_VOLUMES=("$RESTORE_PREFIX-full")
for v in db-data-18 backend-media backend-import; do
    RESTORE_VOLUMES+=("$RESTORE_PREFIX-$v")
done
for v in "${RESTORE_VOLUMES[@]}"; do
    register_volume "$v"
done
t0="$(date +%s)"
docker run --rm \
    -v "$MRMAP_SR_REPO:/repo" \
    -v "$MRMAP_SR_PASSWORD_FILE:/secrets/password:ro" \
    -v "$RESTORE_PREFIX-full:/mnt/restore" \
    --entrypoint sh "$restic_image" -c \
    "restic --repo /repo --password-file /secrets/password restore '$snap_id' --target /mnt/restore"
T["restore.restore.seconds"]=$(( (t1=$(date +%s)) - t0 ))

# lift each restored volume tree from the staging layout to its volume root
for v in db-data-18 backend-media backend-import; do
    docker run --rm \
        -v "$RESTORE_PREFIX-full:/src:ro" \
        -v "$RESTORE_PREFIX-$v:/dst" \
        --entrypoint sh "$restic_image" -c \
        "tar cf - -C '/src/volumes/$v' . | tar xf - -C /dst"
done

step "verify the restored state"
verify_volume_digest() {  # <restored-volume> <path-inside-volume-root>
    docker run --rm -v "$1:/mnt/restore:ro" --entrypoint sh "$restic_image" -c \
        "sha256sum '/mnt/restore/$2' 2>/dev/null | cut -d' ' -f1" || true
}
media_digest="$(verify_volume_digest "$RESTORE_PREFIX-backend-media" "$seed_file")"
inc_check="$(verify_volume_digest "$RESTORE_PREFIX-backend-media" "sr-1746-inc-1.bin")"
inc2_check="$(verify_volume_digest "$RESTORE_PREFIX-backend-media" "sr-1746-inc-2.bin")"
owner_after="$(docker run --rm -v "$RESTORE_PREFIX-backend-media:/mnt/restore:ro" \
    --entrypoint sh "$restic_image" -c "stat -c '%u:%g' '/mnt/restore/$seed_file'")"

step "bring the stack up on the restored database volume (restore actually boots)"
t0="$(date +%s)"
# the live database volume of the project is never touched: postgis is booted
# on the restored copy through Compose's own external-volume override, so the
# original stays intact and the proof cannot be a fresh empty cluster
cat > "$SR_TMP/restore-override.yml" <<YAML
services:
  postgis:
    volumes:
      - type: volume
        source: db-data-18
        target: /var/lib/postgresql
volumes:
  db-data-18:
    external: true
    name: $RESTORE_PREFIX-db-data-18
YAML
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" stop postgis >/dev/null
# --wait again: the RTO figure only counts until the restored postgis passes
# its healthcheck, not until the start command was issued
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" -f "$SR_TMP/restore-override.yml" \
    up -d --wait postgis
docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" -f "$SR_TMP/restore-override.yml" exec -T postgis \
    pg_isready -U "$DB_USER" -d "$SR_DB" >/dev/null
rows_after="$(docker compose -p "$PROJECT" -f "${COMPOSE_FILES[0]}" -f "$SR_TMP/restore-override.yml" exec -T postgis \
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
STATS1="${B[backup-1.stats]}" STATS2="${B[backup-2.stats]}" STATS3="${B[backup-3.stats]}" \
CHECK1="${B[backup-1.check]}" CHECK2="${B[backup-2.check]}" CHECK3="${B[backup-3.check]}" \
python3 - "$REPORT" "$ROOT" "$started" "$seed_digest" "$inc_digest" "$inc2_digest" \
    "$media_digest" "$inc_check" "$inc2_check" "$owner_before" "$owner_after" \
    "$rows_before" "$rows_at_snapshot" "$rows_after" "$snap_id" "$compat" \
    "${T[backup-1.seconds]}" "${T[backup-2.seconds]}" "${T[backup-3.seconds]}" \
    "${T[restore.restore.seconds]}" "${T[restore.stack.seconds]}" \
    "${T[backup-1.cold]}" "${T[backup-2.cold]}" "${T[backup-3.cold]}" \
    "run-$SR_RUN_ID" "$MRMAP_SR_STAGING/.staging-manifest" <<'PY'
import json, os, sys
(report, root, started, seed_digest, inc_digest, inc2_digest,
 media_digest, inc_check, inc2_check,
 owner_before, owner_after, rows_before, rows_at, rows_after, snap, compat,
 b1, b2, b3, rr, rto, cold1, cold2, cold3, run_tag, manifest_path) = sys.argv[1:27]
inv = json.load(open(f"{root}/scripts/system_recovery.json"))

def staging_manifest(path):  # the stager's record of what entered the snapshot
    staged, skipped, current = [], [], None
    with open(path) as fh:
        for line in fh:
            token = line.strip()
            if token in ("staged", "skipped_conditional"):
                current = token
            elif token and current == "staged":
                staged.append(token)
            elif token and current == "skipped_conditional":
                skipped.append(token)
    return staged, skipped

staged, skipped = staging_manifest(manifest_path)

def backup_measurement(wall, cold, stats_env, check_env):
    # wall_seconds spans the whole resticprofile run; the cold window is the
    # interval between the stamps the two boundary hooks wrote: from the
    # writers stopping until the fatal post-run hook's `up -d --wait` saw
    # every writer healthcheck green - which is also the moment the writers
    # were ready again after the snapshot
    return {"status": "measured", "wall_seconds": int(wall),
            "cold_window_seconds": int(cold),
            "writer_ready_at_snapshot_seconds": int(cold),
            "stats_json": json.loads(os.environ[stats_env]),
            "repository_check": json.loads(os.environ[check_env])}

report_obj = {
    "_about": "evidence report written by scripts/system_recovery/run_poc.sh; names, digests and measured numbers only, never secret values",
    "issue": inv["issue"],
    "epic": inv["epic"],
    "status": "measured",
    "started_utc": started,
    "tools_compatibility": json.loads(compat),
    "measurements": {
        "initial-cold-backup": backup_measurement(b1, cold1, "STATS1", "CHECK1"),
        "incremental-cold-backup": backup_measurement(b2, cold2, "STATS2", "CHECK2"),
        "second-incremental-cold-backup": backup_measurement(b3, cold3, "STATS3", "CHECK3"),
        "fresh-volume-restore": {"status": "measured",
                                 "restore_seconds": int(rr),
                                 "stack_back_up_seconds": int(rto)},
    },
    "verification": {
        "seed_file_digest_expected": seed_digest,
        "seed_file_digest_restored": media_digest,
        "incremental_file_digest_expected": inc_digest,
        "incremental_file_digest_restored": inc_check,
        "second_incremental_file_digest_expected": inc2_digest,
        "second_incremental_file_digest_restored": inc2_check,
        "media_owner_before": owner_before,
        "media_owner_after_restore": owner_after,
        "probe_rows_before": int(rows_before),
        "probe_rows_at_snapshot": int(rows_at),
        "probe_rows_after_restore": int(rows_after),
        "snapshot": snap,
        "snapshot_tag": run_tag,
        "staged_volumes": sorted(staged),
        "skipped_conditional_volumes": sorted(skipped),
    },
    "policy_checks": {
        "cold_only": "the fatal pre-backup hooks stop the writers and assert no writer container runs before any staging; a stack that did not quiesce aborts the run before restic starts",
        "writers_healthy_before_next_step": "the fatal post-run hooks restart the writers with `up -d --wait`: the cold window ends only once every writer healthcheck is green",
        "repository_check": "restic check --json ran clean after each of the three cold backups (upstream guidance); a red check aborts the run before anything builds on the repository",
        "run_tagged_restore": "the restore source was the newest snapshot carrying this run's tag, not the newest snapshot of the repository",
        "digests_only": "this file is produced from digests, row counts, durations and image ids",
        "job_owned_cleanup": "the run fails closed on a pre-existing project, labels every volume it creates with its run id, registers them and removes only those after verifying ownership; it never sweeps resources it did not create",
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
[ "$inc2_check" = "$inc2_digest" ] || { echo "FAIL restored second incremental digest differs"; fail=1; }
[ "$owner_after" = "$owner_before" ] || { echo "FAIL restored owner differs ($owner_before -> $owner_after)"; fail=1; }
[ "$rows_after" = "$rows_at_snapshot" ] || { echo "FAIL restored row count $rows_after != snapshot $rows_at_snapshot"; fail=1; }
if [ "$fail" -eq 0 ]; then
    echo "PASS cold backup, two incremental runs, fresh-volume restore with boot and verification"
else
    exit 1
fi
