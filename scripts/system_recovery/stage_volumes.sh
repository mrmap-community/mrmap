#!/usr/bin/env bash
# Stage the included volumes of one MrMap Compose stack into the restic
# staging tree (issue #1746). Called as the third fatal pre-backup hook of
# scripts/system_recovery/resticprofile.profile.yaml, after the stack has
# been stopped and the quiesce assertion passed.
#
# The include set is read from scripts/system_recovery.json - the single
# authoritative classification (scripts/system_recovery_poc.py refuses an
# unclassified volume, so this script never invents one). Each volume is read
# through `docker run -v <vol>:/src:ro`, so the backup actor needs only
# docker-group membership, never a root mount of /var/lib/docker/volumes.
#
# Environment (exported by scripts/system_recovery/run_poc.sh or the scheduler):
#   MRMAP_SR_PROJECT, MRMAP_SR_STACK_DIR, MRMAP_SR_STAGING, MRMAP_SR_RESTIC_IMAGE
set -euo pipefail

: "${MRMAP_SR_PROJECT:?}" "${MRMAP_SR_STACK_DIR:?}" "${MRMAP_SR_STAGING:?}" "${MRMAP_SR_RESTIC_IMAGE:?}"
inventory="$MRMAP_SR_STACK_DIR/scripts/system_recovery.json"

mapfile -t volumes < <(python3 - "$inventory" <<'PY'
import json, sys
inv = json.load(open(sys.argv[1]))
for row in inv["inventory"]:
    if row["kind"] == "named-volume" and row["decision"] == "include":
        print(row["id"])
PY
)

for vol in "${volumes[@]}"; do
    echo "staging $vol"
    mkdir -p "$MRMAP_SR_STAGING/volumes/$vol"
    docker run --rm \
        -v "${MRMAP_SR_PROJECT}-${vol}:/src:ro" \
        -v "${MRMAP_SR_STAGING}:/dst" \
        --entrypoint sh "$MRMAP_SR_RESTIC_IMAGE" -c \
        "tar cf - -C /src . | tar xf - -C '/dst/volumes/${vol}'"
done

# the deployment's credential custody item (host files, copied by the backup
# actor who owns them; see secret_custody of the inventory)
if [ -f "$MRMAP_SR_STACK_DIR/.env" ]; then
    mkdir -p "$MRMAP_SR_STAGING/config"
    cp -p "$MRMAP_SR_STACK_DIR/.env" "$MRMAP_SR_STAGING/config/.env"
    chmod 600 "$MRMAP_SR_STAGING/config/.env"
fi
