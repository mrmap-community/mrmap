# k6 performance workload

Native `grafana/k6` load generation for MrMap web tiers (issue #1881).
This replaces the load-generator role of `scripts/http_process_bench.py`
with stock k6 scenarios, executors, checks, thresholds and summaries. The
legacy generator stays in the tree until the parity run below measures
equivalent numbers; everything else it does (memory-profile pairing,
`--check-websockets` for the boot tests) is untouched.

**Pinned k6 version: v2.4.0** (the version this workload was written and
validated against, `k6 v2.4.0 (commit/dd9395906d, go1.26.11)`).

- License assessment: k6 is **AGPL-3.0** and Grafana Labs distributes the
  binary freely (`.deb`/`.rpm`/brew/binary from the official GitHub
  releases, and the official `grafana/k6` container image). Nothing is
  compiled into MrMap and nothing is shipped to users: it is a
  developer/CI-time tool invoked against a test deployment, so the AGPL
  obligations never touch the MrMap artifact. Only the **official** k6 is
  used - no xk6 extension, no npm dependency, no remote JS import, no
  k6 browser, no Grafana Cloud.
- Upgrade policy: bump the pin deliberately, re-run the local validation
  (`python3 scripts/test_k6_workload.py`) and the parity measurement.

## Layout

| Path | Role |
| --- | --- |
| `k6/mrmap_readonly.js` | `smoke`, `fixed`, `load` scenarios over the read-only registry journeys |
| `k6/web_tier_parity.js` | the #1617 "api-load-ws" phase: weighted reads + cheap peer + held authenticated websockets |
| `k6/lib/target.js` | fail-closed target guard (only explicit test deployments) |
| `k6/lib/auth.js` | Knox login (`POST /api/auth/login`), WS tickets (`POST /api/notify/websocket-ticket`), paced logins |
| `k6/lib/journeys.js` | endpoint definitions, weighted plan, native checks, counters |
| `stubs/test_deployment.py` | minimal loopback stub used by the offline validation suite |

## Before any run: the target guard

Every run fails closed **before the first request** unless the target is an
explicitly marked test deployment:

- `MRMAP_TEST_DEPLOYMENT=true` - the operator affirms this is a test
  stack, never production;
- `MRMAP_BASE_URL=https://test.example` - only `http(s)`, no credentials,
  query or fragment in the URL;
- the host must be loopback, RFC1918/private or a Docker Compose service
  name; anything else additionally needs `MRMAP_ALLOW_REMOTE_TARGET=true`.

The workload only reads. It never triggers the harvester, the monitor or
any write route. Login and ticket requests are tagged `purpose:login` /
`purpose:ticket` and reported apart from the measured journey requests.

Tags are sanitized: the metric tag allowlist is
`proto,status,scenario,group,check,method` plus the low-cardinality custom
labels `route` and `journey`. URLs and error strings are never tags -
websocket URLs carry short-lived tickets, Knox tokens travel in headers
only.

## Identities

`fixed` (20 distinct seeded non-superuser roles) and `load` authenticate
via the machine-client login flow; `smoke` and the weighted reads of the
parity phase run anonymously (open reads, #1444) while the parity
websockets use one authenticated identity. Supply credentials either as

```bash
export MRMAP_IDENTITIES='bench1:pw1,bench2:pw2'
```

or as a JSON file (`MRMAP_IDENTITIES_FILE=/path/identities.json`) of
`{"username": "...", "password": "..."}` objects. Logins happen exactly
once per identity in `setup()`, paced ~2.1 s apart to stay under the
30/min login throttle of #1450, and each token is then reused for the whole
run: `REST_KNOX["TOKEN_LIMIT_PER_USER"]` is `5`, so a sixth login of one
user answers knox's own 403 instead of issuing a token - the cap refuses, it
never evicts. **Known fixture blocker:** the performance
stack's seed ships only `User1`/`User2`
(`backend/accounts/fixtures/test_users.json`); the 20 mixed read-role
identities are issue **#1694**. Until it lands, a `fixed`/`load`/parity run
against a seeded stack must be fed 20 identities by the operator
(`MRMAP_IDENTITIES_FILE`), and the k6 run fails closed naming that gap -
by design, no partial-identity run is reported as green.

## Commands

Run from the repository root. Both scripts take every knob as an
environment variable; the table below lists the defaults.

```bash
# 1) smoke - one VU, one iteration over every planned read (bounded):
MRMAP_TEST_DEPLOYMENT=true MRMAP_BASE_URL=http://127.0.0.1:8000 \
MRMAP_SCENARIO=smoke \
k6 run --quiet --summary-export=smoke.json \
  tests/performance/k6/mrmap_readonly.js

# 2) fixed - 20 VUs x 15 iterations, one authenticated read per VU
#    iteration (verifiable request count = VUs x iterations):
MRMAP_TEST_DEPLOYMENT=true MRMAP_BASE_URL=http://127.0.0.1:8000 \
MRMAP_SCENARIO=fixed \
MRMAP_IDENTITIES_FILE=$PWD/identities.json \
k6 run --quiet --summary-export=fixed.json \
  tests/performance/k6/mrmap_readonly.js

# 3) load - constant 20 VUs for 5 minutes:
MRMAP_TEST_DEPLOYMENT=true MRMAP_BASE_URL=http://127.0.0.1:8000 \
MRMAP_SCENARIO=load \
MRMAP_IDENTITIES_FILE=$PWD/identities.json \
k6 run --quiet --summary-export=load.json \
  tests/performance/k6/mrmap_readonly.js

# 4) web-tier parity - the #1617 "api-load-ws" shape: 1500 weighted reads
#    (keywords*3,wms*2,harvesting-jobs*1) from 16 VUs, the unrouted
#    /__cheap_peer__ probed every 0.25 s across the phase, 25 authenticated
#    /ws/default/ sockets held for 80 s with 5 s pings:
MRMAP_TEST_DEPLOYMENT=true MRMAP_BASE_URL=http://127.0.0.1:8000 \
MRMAP_IDENTITIES_FILE=$PWD/identities.json \
k6 run --quiet --summary-export=web_tier_parity.json \
  tests/performance/k6/web_tier_parity.js
```

The same works through the official container (pin the image tag to the
pinned k6 version; attach to the stack's Compose network to reach the
services by name):

```bash
docker run --rm --network mrmap_dev_default \
  -v "$PWD/tests/performance/k6:/scripts:ro" \
  -v "$PWD/identities.json:/identities.json:ro" \
  -e MRMAP_TEST_DEPLOYMENT=true \
  -e MRMAP_BASE_URL=http://nginx:8000 \
  -e MRMAP_IDENTITIES_FILE=/identities.json \
  grafana/k6:2.4.0 run --quiet --summary-export=/tmp/web_tier_parity.json \
  /scripts/web_tier_parity.js
```

### Knobs

| Variable | Default | Meaning |
| --- | --- | --- |
| `MRMAP_TEST_DEPLOYMENT` | unset (**required** `true`) | test-deployment affirmation of the target guard |
| `MRMAP_BASE_URL` | unset (**required**) | deployment base URL, e.g. `https://mrmap.test.example` |
| `MRMAP_WS_BASE_URL` | `MRMAP_BASE_URL` with `http->ws` | websocket URL, when WS is served elsewhere |
| `MRMAP_WS_ORIGIN` | `MRMAP_BASE_URL` | `Origin` header of the socket handshake, when the page was served from another host than the socket |
| `MRMAP_ALLOW_REMOTE_TARGET` | unset | second affirmation for non-loopback/private/compose hosts |
| `MRMAP_IDENTITIES` / `MRMAP_IDENTITIES_FILE` | unset | `user:pw` pairs / JSON file of identities |
| `MRMAP_LOGIN_SPACING` | `2.1` | seconds between logins (30/min throttle, #1450) |
| `MRMAP_SCENARIO` | `all` | `mrmap_readonly.js`: `smoke` / `fixed` / `load` |
| `MRMAP_JOURNEY_SPEC` | `keywords:1,wms:1,wfs:1,layers:1,harvesting-jobs:1` | weighted read plan `label:weight,...` |
| `MRMAP_FIXED_VUS` / `MRMAP_FIXED_ITERATIONS` | `20` / `15` | fixed-scenario shape |
| `MRMAP_LOAD_VUS` / `MRMAP_LOAD_DURATION` | `20` / `5m` | load-scenario shape |
| `MRMAP_PARITY_PLAN` | `keywords:3,wms:2,harvesting-jobs:1` | parity weighted plan (legacy `PATH*WEIGHT`) |
| `MRMAP_PARITY_VUS` / `MRMAP_PARITY_REQUESTS` | `16` / `1500` | legacy `--concurrency 16 --requests 1500` of `api-load-ws` |
| `MRMAP_PEER_ENDPOINT` | `peer` (`/__cheap_peer__`) | unrouted cheap-probe path label |
| `MRMAP_PEER_INTERVAL` / `MRMAP_PEER_DURATION` | `0.25` / `5m` | peer probe cadence and phase length |
| `MRMAP_WS_COUNT` / `MRMAP_WS_HOLD` / `MRMAP_WS_PING_EVERY` | `25` / `80s` / `5` | held authenticated sockets |
| `MRMAP_WS_AUTH` | `ticket` | `ticket` (default) or `token` (dev-only legacy handshake, refused in production) |

## Results

Results are k6-native only - no own HTML or statistics engine:

- the end-of-test **stdout summary** (`--summary-mode`, default `compact`,
  `full` available) is the human report;
- `--summary-export=FILE.json` writes the machine-readable summary for
  tooling (thresholds appear as `metrics.<name>.thresholds.<expr>` with
  `false` = passed, `true` = crossed);
- optionally, k6's built-in web dashboard: `K6_WEB_DASHBOARD=true`
  (plus `K6_WEB_DASHBOARD_PERIOD`, `K6_WEB_DASHBOARD_EXPORT=/tmp/k6.html`
  for a saved report). Nothing beyond these official env vars is needed
  or supported.

A run is red (exit code 99) when any check fails or any threshold is
crossed. The thresholds fail closed on deliberate bad assertions, missing
fixtures and **empty runs**: `http_reqs`, the scenario `iterations` and the
per-route `mrmap_journey_requests` counters are judged against zero
samples rather than vacuously passing. There are **no latency/percentile
gates** - `http_req_duration` is reported, never judged.

## Parity with the legacy generator (#1617 baseline)

`web_tier_parity.js` reproduces the `api-load-ws` phase documented in
`docs/source/development/http-process-profiles.rst`:

| Legacy (`http_process_bench.py`) | k6 |
| --- | --- |
| `--requests 1500 --concurrency 16` weighted GETs | `weighted` scenario, `per-vu-iterations` 16 VUs x 94 iters = 1504 reads (`ceil(1500/16)` whole rounds, judged by the `iterations` threshold) |
| `--endpoint /api/registry/keywords*3 --endpoint /api/registry/wms*2 --endpoint /api/registry/harvesting/harvesting-jobs*1` | `MRMAP_PARITY_PLAN=keywords:3,wms:2,harvesting-jobs:1` |
| `--peer-endpoint /__cheap_peer__ --peer-interval 0.25` | `peer` scenario, `constant-vus` 1 VU, 0.25 s think time |
| `--ws-base-url http://127.0.0.1:18002 --ws-count 25 --ws-hold 75` (+5 s pings, hold > interval on purpose) | `MRMAP_WS_BASE_URL` + `websockets` scenario, `k6/ws`, 25 sockets held `80s`, ping every 5 s |
| `--ws-origin <http origin>` (defaults to the ws base url) | `MRMAP_WS_ORIGIN`, defaults to `MRMAP_BASE_URL` - both send the `Origin` header the `AllowedHostsOriginValidator` of `MrMap/asgi.py` judges |
| `--token <one reused knox token>` in the socket query | one authenticated identity minting a single-use ticket per socket (#1472) |
| percentiles `p50/p95/p99` | k6 trend summary `avg,min,med,max,p(90),p(95)` (`--summary-trend-stats` for p(99)) |
| `scripts/stack_memory_profile` pairing | unchanged - keep running it beside k6 |

Parity procedure (to be executed by the maintainer against the
#1694-instrumented test stack; CI wiring is issue #1698's scope):

1. boot one isolated test stack and seed it (`loaddata
   registry_test_data` + the operator identity file);
2. run the documented legacy command against it and save the JSON report;
3. run command 4 above against the same stack and save
   `web_tier_parity.json`;
4. compare request counts (must be equal), the route mix (must match the
   plan), the peer probe count (± scheduling jitter) and the websocket
   hold duration; `http_req_duration` distributions are compared
   descriptively, no gate.

Only after that measurement may the load-generator consumers be migrated
off `scripts/http_process_bench.py` (its references:
`scripts/low_memory_deployment.json`,
`docs/source/administration/low-memory-operator-runbook.rst`,
`docs/source/development/http-process-profiles.rst`,
`scripts/test_http_process_bench.py`). Until then: keep both, change
neither.

## Offline validation

`python3 scripts/test_k6_workload.py` (also run by
`scripts/check_repo_tooling.sh`) validates the workload without a stack:
JS parse/forbidden-module checks, plan and identity parsing, the tag
allowlist, the fail-closed target guard, the websocket `Origin` handshake
(a foreign `Origin` is refused like the validator of `MrMap/asgi.py` refuses
it, and a missing one is refused too - a browser always sends it), and -
against the loopback stub - live k6 runs that must go green on the happy
path and red (non-zero exit) on a bad assertion, a missing fixture and an
empty run.

Two of its answers need a real environment, and say so instead of passing
vacuously:

* the parity guard for the legacy generator diffs the parity-protected
  files against `origin/develop`, falling back to `develop` and then to
  `HEAD~1`, because a fresh CI checkout has the whole branch committed and
  is therefore always clean for `git status`; with no revision to compare
  against it names the missing base as a skip, and a job that wants that
  guard to answer needs a checkout with history (`fetch-depth`),
* the live k6 cases need the binary of the pin. Locally they skip out loud;
  under `CI` a missing binary is a **failed check**, so the Script tests job
  that runs `scripts/check_repo_tooling.sh` has to put k6 of the pinned
  version (`v2.4.0`, the version of the `grafana/k6:2.4.0` image used by the
  container command above) on `PATH` next to the checkout.
