#!/usr/bin/env bash
# Cold/warm boot, seeding and teardown of the disposable browser acceptance
# stack (#1694). One script so the commands of frontend/e2e/README.md are the
# executed ones, not transcribed ones — and so the destructive half (flush
# seeding, volume teardown) can never run against a stack this job did not
# create: every mutating subcommand refuses a project name without the
# `mrmap-agent-` ownership prefix (AGENTS.md "Docker ownership and cleanup").
#
# Usage (from the repository root):
#
#   MRMAP_AGENT_PROJECT=mrmap-agent-<issue>-<run-id> frontend/e2e/stack.sh capacity
#   MRMAP_AGENT_PROJECT=mrmap-agent-<issue>-<run-id> frontend/e2e/stack.sh up      # cold or warm
#   MRMAP_AGENT_PROJECT=mrmap-agent-<issue>-<run-id> frontend/e2e/stack.sh seed
#   MRMAP_AGENT_PROJECT=mrmap-agent-<issue>-<run-id> frontend/e2e/stack.sh readiness
#   MRMAP_AGENT_PROJECT=mrmap-agent-<issue>-<run-id> frontend/e2e/stack.sh down
#
# Cold boot is `down` (or a fresh host) followed by `up` and `seed`; a warm
# boot is `up` on the existing volumes followed by `readiness` — the seed is
# idempotent, so `seed` may also run again to return the data to the same
# deterministic rows.
#
# The environment of the run:
#   MRMAP_AGENT_PROJECT   unique per job, REQUIRED; prefixes the network, the
#                         containers and every named volume, so two jobs share
#                         no state.
#   EXTERNAL_PORT         the published nginx edge; defaults to a port derived
#                         from the project name so concurrent jobs do not
#                         collide on one fixed port (`capacity` checks it).
#   MRMAP_BUILD_REVISION  revision the SPA bundle is built from (#1579);
#                         defaults to the checkout's HEAD.
#   E2E_TEST_REVISION     revision the seed stamps; defaults to
#                         MRMAP_BUILD_REVISION and reaches the run report via
#                         support/environment.ts (#1694 AC 1).
# Root `.env` provides the stack credentials (DB_USER, DB_PASSWORD,
# REDIS_PASSWORD, DJANGO_SECRET_KEY, DJANGO_ADMIN_USER, DJANGO_ADMIN_PASSWORD)
# — disposable per-job values, never personal credentials (#1694 AC 4).

set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

: "${MRMAP_AGENT_PROJECT:?export MRMAP_AGENT_PROJECT=mrmap-agent-<issue>-<run-id> (unique per job)}"

E2E_SERVICES=(postgis redis mapserver backend celery-worker celery-beat frontend)
# The layers are passed as explicit --file arguments in compose(), never as an
# environment variable: compose only reads COMPOSE_FILE, and the exported
# COMPOSE_FILES of the first revision silently layered nothing — the caps
# overlay was never applied (#1694 review, finding 1).
E2E_COMPOSE_FILES=(docker-compose.yml docker-compose.dev.yml)
[[ -f docker-compose.prebuilt.yml && -n "${MRMAP_BACKEND_DEV_FP:-}" ]] &&
  E2E_COMPOSE_FILES+=(docker-compose.prebuilt.yml)
# #1694 caps last: it only tightens the stack the layers before it describe.
E2E_COMPOSE_FILES+=(docker-compose.e2e.yml)
E2E_COMPOSE_ARGS=()
for layer in "${E2E_COMPOSE_FILES[@]}"; do
  E2E_COMPOSE_ARGS+=(--file "$layer")
done

export COMPOSE_PROJECT_NAME="$MRMAP_AGENT_PROJECT"
export MRMAP_BUILD_REVISION="${MRMAP_BUILD_REVISION:-$(git rev-parse HEAD)}"
export E2E_TEST_REVISION="${E2E_TEST_REVISION:-$MRMAP_BUILD_REVISION}"
export EXTERNAL_BASE_URL="${EXTERNAL_BASE_URL:-localhost}"
export EXTERNAL_SCHEME="${EXTERNAL_SCHEME:-http}"
# A port per project keeps two acceptance stacks addressable at once; the
# modulo keeps it out of the privileged and the dev-overlay ranges.
if [[ -z "${EXTERNAL_PORT:-}" ]]; then
  EXTERNAL_PORT=$((18000 + $(cksum <<<"$MRMAP_AGENT_PROJECT" | cut -d' ' -f1) % 1000))
  export EXTERNAL_PORT
fi

compose() { docker compose -p "$MRMAP_AGENT_PROJECT" "${E2E_COMPOSE_ARGS[@]}" "$@"; }

require_disposable_job_project() {
  # The destructive gate: flush seeding and volume teardown belong to a
  # job-owned disposable stack, never to an existing deployment (#1881).
  if [[ "$MRMAP_AGENT_PROJECT" != mrmap-agent-* ]]; then
    echo "REFUSING: '$MRMAP_AGENT_PROJECT' does not own this stack." >&2
    echo "Mutating commands require the job prefix 'mrmap-agent-<issue>-<run-id>'." >&2
    exit 1
  fi
}

require_stack_credentials() {
  local missing=()
  for var in DB_USER DB_PASSWORD REDIS_PASSWORD DJANGO_SECRET_KEY \
             DJANGO_ADMIN_USER DJANGO_ADMIN_PASSWORD; do
    if [[ -z "${!var:-}" && ! -f .env ]]; then
      missing+=("$var")
    fi
  done
  if ((${#missing[@]} > 0)); then
    echo "REFUSING: no .env and these stack credentials are unset: ${missing[*]}" >&2
    echo "Create the disposable root .env first (docs/agent-reference/root.md," >&2
    echo "'Workspace bootstrap'); values belong to this job only." >&2
    exit 1
  fi
}

probe_url() { # <url> — the browser-facing edge only
  curl --fail --silent --show-error --location \
    --retry 30 --retry-connrefused --retry-delay 1 --retry-max-time 120 \
    "$1" -o /dev/null
}

cmd_capacity() {
  local fail=0
  docker info >/dev/null 2>&1 || { echo "FAIL: docker daemon unreachable" >&2; exit 1; }
  local mem_bytes mem_gib
  mem_bytes=$(docker info --format '{{.MemTotal}}')
  mem_gib=$((mem_bytes / 1024 / 1024 / 1024))
  local min_mem="${E2E_MIN_MEM_GB:-6}"
  if ((mem_gib < min_mem)); then
    echo "FAIL: docker daemon has ${mem_gib} GiB, the acceptance stack asks for >= ${min_mem} GiB (E2E_MIN_MEM_GB)" >&2
    fail=1
  else
    echo "OK: docker daemon memory ${mem_gib} GiB (>= ${min_mem} GiB)"
  fi
  local cpus
  cpus=$(nproc)
  if ((cpus < 2)); then
    echo "FAIL: ${cpus} CPUs, the stack (api + worker + beat + postgis) asks for >= 2" >&2
    fail=1
  else
    echo "OK: ${cpus} CPUs"
  fi
  local disk_gib
  disk_gib=$(df -BG --output=avail "$(docker info --format '{{.DockerRootDir}}')" | tail -1 | tr -dc '0-9')
  local min_disk="${E2E_MIN_DISK_GB:-10}"
  if ((disk_gib < min_disk)); then
    echo "FAIL: ${disk_gib} GiB free under ${docker_root:-$(docker info --format '{{.DockerRootDir}}')}, asks for >= ${min_disk} GiB (E2E_MIN_DISK_GB)" >&2
    fail=1
  else
    echo "OK: ${disk_gib} GiB free for docker storage (>= ${min_disk} GiB)"
  fi
  if (exec 3<>"/dev/tcp/127.0.0.1/${EXTERNAL_PORT}") 2>/dev/null; then
    exec 3>&- 3<&- || true
    echo "FAIL: host port ${EXTERNAL_PORT} is already taken; export another EXTERNAL_PORT" >&2
    fail=1
  else
    echo "OK: host port ${EXTERNAL_PORT} is free"
  fi
  # A concurrent job on the same host may own the port even when it is free
  # right now; the derived default keeps that unlikely, capacity only proves
  # the moment of the check.
  exit "$fail"
}

cmd_up() {
  require_stack_credentials
  compose up -d "${E2E_SERVICES[@]}"
  cmd_readiness
}

cmd_readiness() {
  # The three readiness faces of #1694: the API, the real worker, the local
  # OGC services. nginx's healthcheck alone proves none of them.
  probe_url "${EXTERNAL_SCHEME}://${EXTERNAL_BASE_URL}:${EXTERNAL_PORT}/api/auth/session"
  echo "OK: API answers on the nginx edge (port ${EXTERNAL_PORT})"

  local attempt
  for attempt in $(seq 1 30); do
    if compose exec -T celery-worker celery -A MrMap inspect ping --timeout 5 2>/dev/null |
       grep -q '"ok": "PONG"'; then
      echo "OK: celery worker answers inspect ping (attempt ${attempt})"
      break
    fi
    [[ $attempt -eq 30 ]] && { echo "FAIL: no PONG from the celery worker" >&2; exit 1; }
    sleep 2
  done

  # The OGC fixture endpoints live on the project network only (the caps
  # overlay frees their host ports), so they are probed from inside the stack.
  compose exec -T backend python - <<'PY'
import sys
import urllib.request

CHECKS = [
    ("local WMS (mapserver)",
     "http://mrmap-mapserver/cgi-bin/mapserv?map=/etc/mapserver/mapfiles/wfs_test_data.map"
     "&SERVICE=WMS&REQUEST=GetCapabilities"),
    ("local CSW (own /csw endpoint)",
     "http://backend:8001/csw?SERVICE=CSW&VERSION=2.0.2&REQUEST=GetCapabilities"),
]
for name, url in CHECKS:
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            body = response.read(2048).decode("utf-8", "replace")
    except Exception as error:  # noqa: BLE001 — the whole point is to report it
        sys.exit(f"FAIL: {name} unreachable: {error}")
    if "ServiceException" in body:
        sys.exit(f"FAIL: {name} answers with a ServiceException: {url}")
    print(f"OK: {name} answers")
PY
  echo "READY: ${MRMAP_AGENT_PROJECT} (edge ${EXTERNAL_SCHEME}://${EXTERNAL_BASE_URL}:${EXTERNAL_PORT})"
}

cmd_seed() {
  require_disposable_job_project
  compose exec -T \
    -e E2E_DISPOSABLE_STACK=yes \
    -e E2E_TEST_REVISION="$E2E_TEST_REVISION" \
    backend python manage.py shell -c "$(cat frontend/e2e/acceptance_seed.py)"
}

cmd_down() {
  require_disposable_job_project
  # Job-owned project only; no --remove-orphans (AGENTS.md), the project
  # prefix already scopes containers, network and named volumes.
  compose down -v
  echo "OK: ${MRMAP_AGENT_PROJECT} removed with its volumes"
}

case "${1:-}" in
  capacity) cmd_capacity ;;
  up) cmd_up ;;
  readiness) cmd_readiness ;;
  seed) cmd_seed ;;
  down) cmd_down ;;
  *)
    echo "usage: $0 {capacity|up|readiness|seed|down}" >&2
    exit 2
    ;;
esac
