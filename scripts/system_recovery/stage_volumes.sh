#!/usr/bin/env bash
# Stage the included volumes of one MrMap Compose stack into the restic
# staging tree (issue #1746). Called as the third fatal pre-backup hook of
# scripts/system_recovery/resticprofile.profile.yaml, after the stack's cold
# window has been opened: the writers are stopped and the quiesce assertion
# passed.
#
# The include set is read from scripts/system_recovery.json - the single
# authoritative classification (scripts/system_recovery_poc.py refuses an
# unclassified volume, so this script never invents one). Each volume is read
# through `docker run -v <vol>:/src:ro`, so the backup actor needs only
# docker-group membership, never a root mount of /var/lib/docker/volumes.
#
# Each staging subtree is recreated from scratch every run: a tar extract
# merges, so a file deleted from the source since the previous backup would
# otherwise leak into this snapshot. The extract container runs as root and
# tar preserves the source's numeric ownership and modes; `chmod -R a+rX`
# then makes the tree readable by the backup actor, the non-root user the
# restic process runs as. The staging root itself stays mode 0700, so the
# widened bits are only reachable through the actor's own directory.
#
# Environment (exported by scripts/system_recovery/run_poc.sh or the scheduler):
#   MRMAP_SR_PROJECT, MRMAP_SR_STACK_DIR, MRMAP_SR_STAGING, MRMAP_SR_RESTIC_IMAGE
set -euo pipefail

: "${MRMAP_SR_PROJECT:?}" "${MRMAP_SR_STACK_DIR:?}" "${MRMAP_SR_STAGING:?}" "${MRMAP_SR_RESTIC_IMAGE:?}"
inventory="$MRMAP_SR_STACK_DIR/scripts/system_recovery.json"

# one line per included named volume: "<id> required|conditional"
mapfile -t volume_rows < <(python3 - "$inventory" <<'PY'
import json, sys
inv = json.load(open(sys.argv[1]))
for row in inv["inventory"]:
    if row["kind"] == "named-volume" and row["decision"] == "include":
        print(row["id"], "conditional" if row.get("conditional") else "required")
PY
)

STAGED=()
SKIPPED=()
for row in "${volume_rows[@]}"; do
    vol="${row% *}"
    mode="${row##* }"
    # the docker volume of one Compose volume is resolved from the labels
    # Compose itself sets - never guessed from the naming convention, because
    # `docker run -v` would silently create an EMPTY volume for a wrong name
    # and the backup would prove nothing
    name="$(docker volume ls -q \
        --filter "label=com.docker.compose.project=$MRMAP_SR_PROJECT" \
        --filter "label=com.docker.compose.volume=$vol")"
    count="$(printf '%s\n' "$name" | grep -c . || true)"
    if [ "$count" -eq 0 ] && [ "$mode" = "conditional" ]; then
        # an optional tier that is not deployed in this project: its absence
        # is a valid deployment, recorded so the evidence names what a restore
        # of this snapshot will not bring back
        echo "stager: skipping conditional volume $vol (its optional tier is not deployed in project $MRMAP_SR_PROJECT)"
        SKIPPED+=("$vol")
        continue
    fi
    if [ "$count" -ne 1 ]; then
        echo "stager: project $MRMAP_SR_PROJECT: expected exactly one docker volume for $vol, found '${name:-none}'" >&2
        exit 1
    fi
    echo "staging $vol ($name)"
    docker run --rm \
        -v "${name}:/src:ro" \
        -v "${MRMAP_SR_STAGING}:/dst" \
        --entrypoint sh "$MRMAP_SR_RESTIC_IMAGE" -c \
        "rm -rf '/dst/volumes/${vol}' && mkdir -p '/dst/volumes/${vol}' && \
         tar cf - -C /src . | tar xf - -C '/dst/volumes/${vol}' && \
         chmod -R a+rX '/dst/volumes/${vol}'"
    STAGED+=("$vol")
done

# machine-readable staging manifest for the runner's evidence report; it sits
# at the staging root, which the profile's paths (volumes, config) never back up
{
    printf 'staged\n'
    printf '%s\n' ${STAGED[@]+"${STAGED[@]}"}
    printf 'skipped_conditional\n'
    printf '%s\n' ${SKIPPED[@]+"${SKIPPED[@]}"}
} > "$MRMAP_SR_STAGING/.staging-manifest"

# the deployment's credential custody item (host files, copied by the backup
# actor who owns them; see secret_custody of the inventory)
if [ -f "$MRMAP_SR_STACK_DIR/.env" ]; then
    mkdir -p "$MRMAP_SR_STAGING/config"
    cp -p "$MRMAP_SR_STACK_DIR/.env" "$MRMAP_SR_STAGING/config/.env"
    chmod 600 "$MRMAP_SR_STAGING/config/.env"
fi
