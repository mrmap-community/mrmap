#!/usr/bin/env python3
"""otlp_storage_smoke: does the optional Victoria storage of #1778 still say what ADR-0003 decided?

Run from the repository root:

    python3 scripts/otlp_storage_smoke.py             # offline: the committed files
    python3 scripts/otlp_storage_smoke.py --live       # plus an isolated stack, exported into and queried

Exit 0 when every ran check passes, 1 when a check contradicts the contract, 2
when the harness itself could not run (no docker for ``--live``, a compose file
it refuses to read). ``--live`` starts containers, so like every other stack of
this repository it belongs inside the host-wide test lock:

    flock -x /tmp/mrmap-test.lock -c \\
      'python3 scripts/otlp_storage_smoke.py --live --json evidence.json'

Why this exists, and nowhere else
---------------------------------
#1778 integrates two optional stores - VictoriaMetrics for metrics and
VictoriaTraces for traces - behind the Grafana the deployment already ships,
and #1775 makes that integration optional: "do not make optional observability
a mandatory dependency for domain functionality". ADR-0003 then names the
implementation gates of this issue specifically: pinned image versions and
Grafana plugins, **actual direct export and query** against the selected
stores, cumulative two-writer behaviour, the histogram names and the 0.4 s
bucket, the datasources, retention and disk bounds, and it warns that "a
protobuf receiver returning 200 is not store verification".

Nothing else in the repository can see any of that. The Django suite runs
inside ``docker compose run`` of one service and never meets these services.
The frontend never meets Compose at all. ``scripts/compose_profiles_smoke.py``
answers which services a combination *runs* and whether the observers are
bounded - not what a store is started with, whether it answers, or what it
stores. So the properties that only fail on somebody's host - a store that
suddenly publishes an ingestion port, a retention window edited to unbounded, a
Grafana plugin drifted back to whatever the catalog serves today, a datasource
pointed at a host nobody starts, a histogram the store will not accept, a
``depends_on`` quietly added from the core into the tier - are checked here,
first against the committed files and then against the real stores.

The offline half (no docker, no network)
----------------------------------------
For each committed store, out of the resolved ``docker-compose.yml``:

  * the image is ``repository:tag`` with the tag ADR-0003 pins - never
    ``latest``, never a bare repository;
  * the service publishes **no host port at all**: ingestion and query stay
    network-internal and Grafana, which carries the login, stays the only web
    entry point. A published port here is exposed ingestion, which the
    validation section of the issue refuses outright;
  * it is attached to ``mrmap-internal``, and to nothing else;
  * ``-storageDataPath`` and its mount target agree, and the data lives in a
    named volume of the project rather than a host path - retention, the disk
    bound and a backup are all the business of that volume;
  * ``-retentionPeriod`` is present, is a readable docker duration, and sits
    inside the window ADR-0003 proposes for its signal (90 d metrics, 7 d
    traces): retention is the bound a store keeps when an operator raises its
    byte limit;
  * its byte bound is present and readable - ``-storage.minFreeDiskSpaceBytes``
    for metrics, ``-retention.maxDiskSpaceUsageBytes`` for traces - because
    retention bounds time and never bytes;
  * no arbitrary resource attribute is promoted, which is the bounded
    cardinality boundary of ADR-0003 enforced at the store rather than only in
    the application;
  * it carries ``restart: unless-stopped`` like the rest of the fleet, is
    profiled into the observability tier and is capped there, inside the band
    ``compose_profiles_smoke.CEILINGS`` states - imported, not restated;
  * **nothing depends on it**: no service anywhere has a ``depends_on`` edge
    into the pair, which is the "no hard dependency from core startup"
    acceptance line and what separates this tier from the load-bearing
    ``victoria-logs`` edge of #1614;
  * Grafana: each store has a provisioned datasource with the stable uid
    #1781 provisions its dashboard against, of the type whose HTTP API the
    store really implements, pointed at the internal URL through the proxy -
    and every plugin those datasources need is pinned to an exact
    ``id@version``, because an unpinned plugin is what makes a deployment
    irreproducible;
  * the provisioned #1781 HTTP latency dashboard: the stable uid, the
    datasource addressed by uid, every selector scoped to the service the http
    role instruments and reading the verified histogram family, the slow
    cutoff computed as the total count minus the cumulative le=0.4 bucket, the
    percentiles interpolated over the bucket series, the failed requests found
    by the 5xx spelling of the ingested status label, single numbers asked for
    as instant queries - and no path from "no series" to a fabricated zero,
    which ADR-0003 forbids.

The live half (docker, a project of its own)
--------------------------------------------
It starts *only* the two stores of the committed file, in a project named after
itself, with a loopback-only published port that exists **in that project
alone** so the host can reach them - the committed file publishes none, and the
offline half is what holds that line. Then, over the official protocols and
with no client library:

  * readiness comes from Compose's ``--wait``, i.e. from the healthcheck the
    committed file declares, plus each store's own ``/health`` answer;
  * a real OTLP/HTTP protobuf metrics export using the exact boundaries of
    ADR-0003, and a real OTLP/HTTP trace export: each store answers 200 with an
    OTLP reply body, not merely a socket that accepted a connection;
  * the exported histogram is **queryable** through the Prometheus-compatible
    query API Grafana's datasource uses, with the 0.4 s boundary present among
    the ``le`` buckets and the observation count intact - the property #1781's
    slow request detection is built on. The export carries known fast, slow
    and failed requests under the two bounded dimensions, and the two
    expressions the #1781 dashboard runs - strictly-above-cutoff as the total
    count minus the cumulative le=0.4 bucket, and the 5xx filter of the
    ingested status label - are evaluated by the store against those known
    numbers;
  * two writers with distinct ``service.instance.id`` stay two cumulative
    series instead of overwriting each other, ADR-0003's condition for
    accepting fleet aggregation, and a restart of one writer - a fresh
    cumulative era below its last count - keeps the series, the writer pair
    and the dashboard's slow query intact, which is what the panels'
    counter-aware ``rate()`` and ``increase()`` read;
  * the exported trace is **queryable** through the Tempo query API the
    built-in Grafana datasource speaks and through the Jaeger query API.

Afterwards it stops both stores and confirms the deployment still resolves and
that they are really unreachable, which is the unavailable mode at the
configuration level. What it does *not* claim is written into the ``--json``
evidence as ``limitations`` rather than left implicit.

The offline rules have their own offline suite,
``scripts/test_otlp_storage_smoke.py``, which answers the payload and dashboard
rules against synthetic configurations - including the failures - and which CI
runs through ``scripts/check_repo_tooling.sh``.
"""

import argparse
import base64
import binascii
import json
import os
import tempfile
import random
import re
import struct
import subprocess  # nosec B404 - the point of this script is to call the docker CLI
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

# reused rather than restated: the resolver and the ceiling bands of #1614/#1622
import compose_profiles_smoke as profiles  # noqa: E402

BASE = "docker-compose.yml"
LIGHTWEIGHT = "docker-compose.lightweight.yml"
NETWORK = "mrmap-internal"
GRAFANA_DATASOURCES = "docker/grafana/provisioning/datasources"
GRAFANA_DASHBOARDS = "docker/grafana/provisioning/dashboards"

# The one provisioning change of #1781: the native HTTP latency dashboard the
# provider of that directory reads, and the contract its panels keep. The uid
# is stable for the same reason the datasource uids are - panels, links and a
# future alert rule are written against it.
DASHBOARD = f"{GRAFANA_DASHBOARDS}/jsons/mrmap_http_latency.json"
DASHBOARD_PROVIDER = f"{GRAFANA_DASHBOARDS}/mrmap.yml"
DASHBOARD_UID = "mrmap-http-latency"
# Every selector of the dashboard names the service whose telemetry it shows.
# That value is the role name ``system.telemetry._service_name("http")`` gives
# the http role, asserted in ``tests/django/system/test_telemetry.py`` and read
# by ``scripts/otel_runtime_smoke.py`` from the live resource; a selector
# without it would aggregate the telemetry of every other service of the
# deployment into the same panel, which is what the scoping rule below refuses.
DASHBOARD_SERVICE_NAME = "mrmap-http"
DASHBOARD_SERVICE_LABEL = "service_name"
# The Grafana variables the panels use. The live half resolves them to one
# concrete window before running the expressions, so the store is asked exactly
# what Grafana would ask it.
DASHBOARD_VARIABLES = ("__rate_interval", "__range")

# The two stores of #1778 and the contract each has to keep. Every value here is
# what the committed file has to say for itself; no check below fills a gap in
# the file with a default of its own.
STORES = {
    "victoria-metrics": {
        "signal": "metrics",
        "image": "victoriametrics/victoria-metrics:v1.158.0",
        "port": 8428,
        "otlp_path": "/opentelemetry/v1/metrics",
        "volume": ("vm-data", "/vm-data"),
        "retention": "90d",
        # the widest window accepted for the signal: ADR-0003's proposal with
        # room for a review, so a 90 d default stays green and a store quietly
        # switched to "100y" is not what "retention configured" means
        "retention_max_days": 400,
        "bytes_flags": ("-storage.minFreeDiskSpaceBytes",),
        "plugins": ("victoriametrics-metrics-datasource",),
        "datasource": {"file": f"{GRAFANA_DATASOURCES}/vm.yml",
                       "uid": "victoriametrics",
                       "type": "victoriametrics-metrics-datasource",
                       "url": "http://victoria-metrics:8428"},
    },
    "victoria-traces": {
        "signal": "traces",
        "image": "victoriametrics/victoria-traces:v0.13.0",
        "port": 10428,
        "otlp_path": "/insert/opentelemetry/v1/traces",
        "volume": ("vt-data", "/vt-data"),
        "retention": "7d",
        "retention_max_days": 60,
        "bytes_flags": ("-retention.maxDiskSpaceUsageBytes",),
        # no plugin: Grafana's Tempo datasource is built in, which is why the
        # traces datasource below is of type `tempo` - the API VictoriaTraces
        # really implements
        "plugins": (),
        "datasource": {"file": f"{GRAFANA_DATASOURCES}/vt.yml",
                       "uid": "victoriatraces",
                       "type": "tempo",
                       "url": "http://victoria-traces:10428/select/tempo"},
    },
}

# The histogram boundaries of ADR-0003 in seconds, and the cutoff the slow
# request detection of #1781 counts above.
HTTP_DURATION_BOUNDARIES = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.4,
                            0.5, 0.75, 1, 2.5, 5, 7.5, 10)
SLOW_CUTOFF = 0.4
HTTP_DURATION_METRIC = "http_server_request_duration_seconds"
# The series names the store is verified to hold for that histogram: the three
# a cumulative OTel histogram produces. A panel expression that reads any other
# name is not backed by that verification.
DASHBOARD_FAMILY = (f"{HTTP_DURATION_METRIC}_bucket",
                    f"{HTTP_DURATION_METRIC}_sum",
                    f"{HTTP_DURATION_METRIC}_count")
WRITER_COUNT = 2
FAST_OBSERVATIONS = 8
SLOW_OBSERVATIONS = 2
# one observation slower than the slowest boundary, so the +Inf bucket is
# populated too and an off-by-one in the bucket layout cannot hide
BEYOND_OBSERVATIONS = 1
OBSERVATIONS_PER_WRITER = (FAST_OBSERVATIONS + SLOW_OBSERVATIONS
                           + BEYOND_OBSERVATIONS)
# the three durations the exported observations carry: clearly below the
# 0.4 s cutoff, clearly above it, and above every boundary - so le=0.4, the
# middle of the layout and the +Inf bucket all have a count the check predicts
FAST_VALUE = 0.05
SLOW_VALUE = 0.9
BEYOND_VALUE = 30.0
# the two bounded dimensions the View of #1779 projects the histogram onto,
# in the OTLP spelling the exporter writes; the store converts the dots to
# underscores on ingestion, and that ingested spelling - http_route and
# http_response_status_code - is what the #1781 dashboard filters and groups
# by. The route is a template of this project's URLconf, the same one the
# trace payload names.
ROUTE = "/api/v1/resources"
# the known successful and failed requests the export carries, so the
# error-rate query of #1781 has a 5xx series to find and the slow query a
# failed observation above the cutoff to count
OK_STATUS = "200"
FAILED_STATUS = "500"
FAILED_FAST_OBSERVATIONS = 1
FAILED_SLOW_OBSERVATIONS = 1
FAILED_OBSERVATIONS = FAILED_FAST_OBSERVATIONS + FAILED_SLOW_OBSERVATIONS
# one writer restarting: a fresh cumulative era whose count is below its last
# point - the reset the dashboard's rate() and increase() panels must ride over
RESET_OBSERVATIONS = 2
SERVICE_NAME = "mrmap-otlp-smoke"
# The timed phase of the live half: the dashboard's own expressions, run over a
# schedule this script controls, against the service name the dashboard selects.
# Nine cumulative points SAMPLE_SPACING_SECONDS apart, and the window the
# expressions are resolved with spans the whole schedule, so every point is
# inside it. A steady slope makes rate() independent of which of them the
# window's edges keep: the value it reads is the slope either way. Nine rather
# than three, because one writer restarts mid-schedule and the rollups have to
# extrapolate that era from the samples the window keeps on either side of it.
TIMED_WRITERS = ("timed-a", "timed-b")
# the writer whose process restarts mid-schedule, so that every one of its
# series begins a fresh cumulative era below its last count
TIMED_RESET_WRITER = "timed-b"
TIMED_RESET_POINT = 6          # 1-based index of the point after the restart
SAMPLE_SPACING_SECONDS = 15
SAMPLE_COUNT = 9
# how far in the past the whole schedule lies: a store which keeps its most
# recent seconds away from a query - VictoriaMetrics does, with its latency
# offset, so that a query cannot race the ingestion - would otherwise answer
# nothing for points exported moments ago.
TIMED_LAG_SECONDS = 40
QUERY_WINDOW_SECONDS = SAMPLE_SPACING_SECONDS * (SAMPLE_COUNT - 1)
# observations one series adds per point, per class. The at-cutoff class is a
# request of *exactly* the cutoff duration: it belongs to the le=0.4 bucket and
# the strict comparison of the dashboard must not read it as slow.
TIMED_FAST = 3
TIMED_AT_CUTOFF = 1
TIMED_SLOW = 1
TIMED_FAILED_FAST = 1
TIMED_FAILED_SLOW = 1
# The states the dashboard shows one at a time and a single stream cannot show
# all at once: traffic without any 5xx, a counter that never grows, and a
# service which never exported. Each gets its own service name so the very same
# expression can be run against each.
NO_ERROR_SERVICE_NAME = "mrmap-http-no-5xx"
FLAT_SERVICE_NAME = "mrmap-http-flat"
ABSENT_SERVICE_NAME = "mrmap-http-absent"
# rate() and increase() extrapolate a counter to the edges of its window, so a
# measured value is expected within a band rather than to the last digit. The
# band is generous on purpose: the checks which decide the acceptance are the
# ones which compare two measurements against each other, or which demand an
# exact zero and an exact absence.
RATE_TOLERANCE_RATIO = 0.15
# the image the live half issues its HTTP requests from: the metrics store's
# own, because it ships busybox `nc` and `printf` and is already a pin of this
# deployment, so the check adds no image of its own to pull
PROBE_IMAGE = "victoriametrics/victoria-metrics:v1.158.0"
PROBE_SERVICE = "otlp-storage-smoke-probe"
# the alphabet of the base64 the probe prints, so that stray text on stdout
# cannot corrupt the response it carries
BASE64_ALPHABET = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")
REQUEST_TIMEOUT = 10           # seconds busybox nc waits for one response
# HOLD_SECONDS is how long stdin is held open so the server can finish before
# the client hangs up
HOLD_SECONDS = 3
READY_TIMEOUT = 120            # seconds to wait for a store to answer /health
# Seconds to wait for an accepted export to become queryable. VictoriaMetrics
# ingests OTLP through a WAL and only publishes it on a flush, and the wait
# measured against the real image was tens of seconds rather than the
# milliseconds a test would assume; ADR-0003's "eventual, never lost" is this
# window seen from the application side.
VISIBILITY_TIMEOUT = 180
POLL_SECONDS = 5

# The `${VAR:?...}` variables of the base file Compose insists on while
# interpolating services this check never starts; dummies keep the live half
# runnable on a checkout without a configured deployment. None of them is ever
# sent anywhere - the services which read them stay uncreated.
DUMMY_VALUES = {
    "GRAFANA_ADMIN_USER": "smoke",
    "GRAFANA_ADMIN_PASSWORD": "smoke-only-not-a-credential",
    "PGADMIN_PASSWORD": "smoke-only-not-a-credential",
    "DB_USER": "smoke",
    "DB_PASSWORD": "smoke-only-not-a-credential",
    "REDIS_PASSWORD": "smoke-only-not-a-credential",
    "EXTERNAL_PORT": "8888",
    "DOMAIN": "localhost",
}

RESULTS = []
MEASUREMENTS = []


class HarnessError(Exception):
    """The check could not be run at all - no docker, an unreadable compose
    file. Kept apart from a contract violation, which is a real answer."""


def check(name, ok, detail=""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail or "")})
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}"
          + (f"  - {detail}" if detail and not ok else ""))
    return bool(ok)


def measure(name, value, unit="", note=""):
    MEASUREMENTS.append({"name": name, "value": value, "unit": unit, "note": note})


# --------------------------------------------------------------- compose input


def compose_config(files, activate=(), cwd=ROOT):
    """The resolved model of these compose files, through the docker CLI.

    The environment is pinned the way ``compose_profiles_smoke`` pins it:
    ``COMPOSE_FILE`` would replace the very file list under examination and
    ``COMPOSE_PROFILES`` of a developer's ``.env`` would activate tiers the
    combination never asked for. ``--no-interpolate`` keeps ``.env`` out of the
    picture, which is what lets this run on a checkout with no deployment
    configured.
    """
    environment = dict(os.environ)
    environment.pop("COMPOSE_FILE", None)
    environment["COMPOSE_PROFILES"] = ",".join(activate)
    command = ["docker", "compose"]
    for profile in activate:
        command += ["--profile", profile]
    for file in files:
        command += ["-f", str(file)]
    command += ["config", "--no-interpolate", "--format", "json"]
    try:
        process = subprocess.run(command, capture_output=True, text=True,
                                 cwd=cwd, env=environment)  # nosec B603
    except FileNotFoundError:
        raise HarnessError("the docker CLI is not on PATH")
    if process.returncode != 0:
        raise HarnessError(
            f"docker compose config of {' + '.join(str(f) for f in files)} "
            f"exited {process.returncode}: "
            f"{process.stderr.strip() or process.stdout.strip()}")
    try:
        return json.loads(process.stdout)
    except json.JSONDecodeError:
        raise HarnessError(
            f"docker compose config of {' + '.join(str(f) for f in files)} "
            "printed no parsable JSON")


def default_value(value):
    """The shipping default of a ``${VAR:-default}`` interpolation, else the value.

    Every tunable of the two stores is overridable per ``.env`` - the same
    convention as ``REDIS_MAXMEMORY`` of #1618 - so the checks below read the
    default the committed file passes, which is what an operator gets without a
    ``.env`` entry.
    """
    if value is None:
        return None
    match = re.fullmatch(r"\$\{[A-Z_][A-Z0-9_]*:-(.*)}", str(value).strip())
    return match.group(1) if match else str(value)


def command_flags(service):
    """The flags of a ``command:`` list as ``{flag: value}``, ``""`` for a
    valueless one. Both spellings Compose accepts - one list item per flag, or
    one string - are read."""
    body = service.get("command")
    if body is None:
        return {}
    if isinstance(body, str):
        body = body.split()
    flags = {}
    for item in body:
        if not isinstance(item, str) or not item.startswith("-"):
            continue
        name, _, value = item.lstrip("-").partition("=")
        flags["-" + name] = value
    return flags


def named_volume_mounts(service):
    """``(source, target)`` of every named-volume mount of the service."""
    return [(mount.get("source"), mount.get("target"))
            for mount in (service.get("volumes") or [])
            if isinstance(mount, dict) and mount.get("type") == "volume"]


def parse_duration_days(value):
    """Days of a docker retention duration (``90d``, ``12h``, ``1y``), else None.

    Victoria reads a bare number as *years*, the opposite of the bound this
    check is looking for, so a bare number is deliberately not readable here: a
    retention nobody can read is never a pass.
    """
    if value is None:
        return None
    text = default_value(value)
    match = re.fullmatch(r"(\d+)([a-z]+)", text)
    if not match:
        return None
    factors = {"s": 1 / 86400, "m": 1 / 1440, "h": 1 / 24, "d": 1,
               "w": 7, "y": 365}
    factor = factors.get(match.group(2))
    return None if factor is None else int(match.group(1)) * factor


def parse_size(value):
    """Bytes of a docker byte value (``1073741824``, ``10GB``), else None."""
    if value is None:
        return None
    text = default_value(value)
    match = re.fullmatch(r"(\d+)\s*([a-zA-Z]*)", text)
    if not match:
        return None
    factors = {"": 1, "b": 1, "k": 1024, "kb": 1024, "kib": 1024,
               "m": 1024 ** 2, "mb": 1024 ** 2, "mib": 1024 ** 2,
               "g": 1024 ** 3, "gb": 1024 ** 3, "gib": 1024 ** 3,
               "t": 1024 ** 4, "tb": 1024 ** 4, "tib": 1024 ** 4}
    factor = factors.get(match.group(2).lower())
    return None if factor is None else int(match.group(1)) * factor


def preinstall_plugins(environment):
    """``{plugin_id: version_or_None}`` of a Grafana ``GF_PLUGINS_PREINSTALL_SYNC``.

    ``plugin@version`` is the pinning syntax of the Grafana catalog; a bare id
    installs whatever the catalog serves today, which is the
    irreproducibility ADR-0003 refuses to accept.
    """
    raw = default_value(environment.get("GF_PLUGINS_PREINSTALL_SYNC")) or ""
    plugins = {}
    for piece in raw.split(","):
        item = piece.strip()
        if not item:
            continue
        plugin_id, _, version = item.partition("@")
        plugins[plugin_id.strip()] = version.strip() or None
    return plugins


def datasource_fields(text):
    """The scalar ``key: value`` pairs of a datasource provisioning file.

    Deliberately not a YAML parser: a datasource file of this repository is one
    document, one datasource, plain scalar keys - and a check which silently
    skipped a file it could not read would be worse than one which refuses it.
    """
    fields = {}
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].rstrip()
        match = re.fullmatch(r"\s+([A-Za-z_][A-Za-z0-9_]*):\s*(.*?)\s*", stripped)
        if match and match.group(2):
            fields.setdefault(match.group(1), match.group(2).strip("'\""))
    return fields


# --------------------------------------------------------- offline: the files


def runs_pin_or_wrapper(name, service, pinned):
    """Whether the service runs the ADR pin itself, or its wrapper build.

    The derivative-image convention (code-quality.rst, set by postgis,
    pgadmin, flower and grafana and taken up for victoria-metrics by #2355)
    replaces the pull of a CVE-patched base with a first-party
    ``image: mrmap-<service>:<pinned version>-w<N>`` plus a ``build:``
    context holding the patching Dockerfile, and the daily monitoring scans
    that build instead of the pin. Those bytes are the pin plus apk
    upgrades, so the store still runs what ADR-0003 pins.
    """
    image = service.get("image")
    if image == pinned:
        return True, image
    version = pinned.rsplit(":", 1)[1]
    build = service.get("build")
    context = build.get("context") if isinstance(build, dict) else build
    wrapper_tag = rf"mrmap-{re.escape(name)}:{re.escape(version)}-w\d+"
    runs_wrapper = (isinstance(image, str)
                    and re.fullmatch(wrapper_tag, image) is not None
                    and isinstance(context, str)
                    and ".." not in context
                    and context.rstrip("/").endswith(f"docker/{name}"))
    return runs_wrapper, f"image {image!r}, build context {context!r}"


def store_checks(config):
    print("\nthe two stores of #1778 in the committed deployment")
    services = config.get("services") or {}
    for name, contract in STORES.items():
        service = services.get(name)
        if not check(f"{name} is defined in {BASE}", service is not None):
            continue
        ok, detail = runs_pin_or_wrapper(name, service, contract["image"])
        check(f"{name} runs the image ADR-0003 pins ({contract['image']}) or "
              f"its patched derivative build (#2355)", ok, detail)
        check(f"{name} publishes no host port - ingestion and query stay "
              f"network-internal and Grafana stays the only web entry point",
              not (service.get("ports") or []), service.get("ports"))
        # the resolved model spells `networks: [x]` as `{x: None}`
        attached = service.get("networks")
        attached = sorted(attached) if isinstance(attached, dict) else attached
        check(f"{name} is attached to {NETWORK} and to nothing else",
              attached == [NETWORK], service.get("networks"))
        check(f"{name} keeps its data on one named volume of the project",
              named_volume_mounts(service) == [contract["volume"]],
              named_volume_mounts(service))
        check(f"{name} comes back after a host reboot like the rest of the fleet",
              service.get("restart") == "unless-stopped", service.get("restart"))

        flags = command_flags(service)
        check(f"{name} writes inside its own mount",
              flags.get("-storageDataPath") == contract["volume"][1],
              flags.get("-storageDataPath"))
        check(f"{name} listens on its documented port only on the interface "
              f"Compose publishes inside the network",
              flags.get("-httpListenAddr") == f":{contract['port']}",
              flags.get("-httpListenAddr"))
        retention = default_value(flags.get("-retentionPeriod"))
        days = parse_duration_days(retention)
        check(f"{name} keeps the retention window of ADR-0003 "
              f"({contract['retention']})",
              retention == contract["retention"],
              flags.get("-retentionPeriod"))
        check(f"{name} bounds its retention: readable and inside "
              f"{contract['retention_max_days']} d, never unbounded",
              days is not None and 0 < days <= contract["retention_max_days"],
              f"{retention!r} -> {days} d")
        unreadable = {flag: flags.get(flag) for flag in contract["bytes_flags"]
                      if parse_size(flags.get(flag)) in (None, 0)}
        check(f"{name} bounds its bytes on disk "
              f"({' or '.join(contract['bytes_flags'])})",
              not unreadable, unreadable)
        if contract["signal"] == "metrics":
            # Absence, not an empty list: VictoriaMetrics counts
            # `-opentelemetry.promoteResourceAttributes=` with nothing after the
            # equals as *set*, and refuses to start beside `-opentelemetry
            # .promoteAllResourceAttributes` with "cannot set both". A check for
            # "the value is empty" therefore passes on a deployment which
            # exit-255s on `up`, which is what the live half caught here the
            # first time it ran the real image.
            promoted = [flag for flag in flags
                        if "promoteResourceAttributes" in flag
                        or "promoteAllResourceAttributes" in flag]
            check("victoria-metrics sets neither resource-attribute promotion "
                  "flag, so nothing a caller controls can become a metric "
                  "dimension - and it starts",
                  not promoted, promoted)
            check("the only OTLP flag of victoria-metrics is the Prometheus-"
                  "compatible naming one of ADR-0003",
                  {flag for flag in flags if flag.startswith("-opentelemetry")}
                  == {"-opentelemetry.usePrometheusNaming"},
                  sorted(flag for flag in flags
                         if flag.startswith("-opentelemetry")))
            check("victoria-metrics ingests OTLP with Prometheus-compatible names",
                  "-opentelemetry.usePrometheusNaming" in flags, sorted(flags))


def startup_dependency_checks(config):
    print("\nnothing depends on the optional stores")
    dependants = sorted(
        service for service, body in (config.get("services") or {}).items()
        for target in (body.get("depends_on") or {}) if target in STORES)
    check("no service anywhere depends on victoria-metrics or victoria-traces",
          not dependants,
          f"{', '.join(dependants)} depends on the pair, which would make "
          f"optional observability a startup dependency of the application")


def lightweight_checks():
    print("\nthe lightweight mode bounds both stores and runs without them")
    lite = profiles.compose_config([BASE, LIGHTWEIGHT], ("observability",))
    for name, contract in STORES.items():
        service = (lite.get("services") or {}).get(name) or {}
        check(f"the lightweight mode profiles {name} into the observability tier",
              service.get("profiles") == ["observability"], service.get("profiles"))
        ceiling = profiles.memory_bytes(service.get("mem_limit"))
        band = profiles.CEILINGS[name]
        low, high = (profiles.memory_bytes(value) for value in band)
        check(f"the lightweight mode caps {name} inside its documented band",
              ceiling is not None and low <= ceiling <= high,
              f"mem_limit={service.get('mem_limit')!r}, band {band[0]}..{band[1]}")
    core = profiles.active_services(
        profiles.compose_config([BASE, LIGHTWEIGHT], ()))
    check("the core tier of the lightweight mode runs neither store",
          not core.intersection(STORES), sorted(core.intersection(STORES)))
    check("the core still resolves with the tier off - the disabled mode",
          "backend" in core and "celery-worker" in core, sorted(core))


def store_targets(body):
    """The stores a service addresses as a target of its own.

    Proxy variables are ignored on purpose: ``no_proxy`` lists the stores
    precisely so their traffic is *not* forwarded, which is the opposite of
    using them.
    """
    values = [str(value) for key, value in (body.get("environment") or {}).items()
              if key.lower() != "no_proxy"]
    values += [str(item) for item in (body.get("command") or [])]
    values += [str(value) for value in ((body.get("logging") or {}).get("options") or {}).values()]
    return sorted(
        store for store, contract in STORES.items()
        if any(f"http://{store}" in value or f"https://{store}" in value
               or f"{store}:{contract['port']}" in value for value in values))


def grafana_checks(config):
    print("\nGrafana is the only way in, and its plugins are frozen")
    services = config.get("services") or {}
    grafana = services.get("grafana") or {}
    environment = grafana.get("environment") or {}
    plugins = preinstall_plugins(environment)
    for name, contract in STORES.items():
        source = contract["datasource"]
        path = ROOT / source["file"]
        if not check(f"{name} has a provisioned Grafana datasource",
                     path.is_file(), source["file"]):
            continue
        fields = datasource_fields(path.read_text(encoding="utf-8"))
        check(f"the datasource of {name} carries the stable uid #1781 "
              f"provisions its dashboard against",
              fields.get("uid") == source["uid"], fields.get("uid"))
        check(f"the datasource of {name} is of the type whose HTTP API the "
              f"store implements ({source['type']})",
              fields.get("type") == source["type"], fields.get("type"))
        check(f"the datasource of {name} points at the internal store URL",
              fields.get("url") == source["url"], fields.get("url"))
        check(f"the datasource of {name} is reached through the Grafana proxy, "
              f"not a browser-reachable store",
              fields.get("access") == "proxy", fields.get("access"))
        for plugin in contract["plugins"]:
            check(f"the {plugin} plugin is pinned to an exact version",
                  plugins.get(plugin) not in (None, ""),
                  f"GF_PLUGINS_PREINSTALL_SYNC={environment.get('GF_PLUGINS_PREINSTALL_SYNC')!r}")
    unpinned = {plugin: version for plugin, version in plugins.items()
                if not version}
    check("every preinstalled Grafana plugin of the deployment is pinned",
          bool(plugins) and not unpinned, unpinned or plugins)
    for plugin in plugins:
        allowed = (environment.get("GF_PLUGINS_ALLOW_LOADING_UNSIGNED_PLUGINS")
                   or "")
        if plugin.startswith("victoriametrics"):
            check(f"the unsigned-load list names {plugin} explicitly, rather "
                  f"than being open", plugin in allowed, allowed)
    mounts = [str(mount.get("target")) for mount in
              (grafana.get("volumes") or []) if isinstance(mount, dict)]
    check("Grafana provisions its datasources read-only from the repository",
          any(target.endswith("/provisioning/datasources") for target in mounts),
          mounts)
    # a second published entry point in front of a store is the other way
    # ingestion leaks. Only an address a service points at *itself* counts:
    # every service inherits the proxy environment, which names the stores in
    # `no_proxy` precisely because they must not be sent to a proxy.
    published = sorted(
        service for service, body in services.items()
        if (body or {}).get("ports") and service not in STORES
        and store_targets(body))
    check("no other published service addresses either store, so Grafana stays "
          "the only reader of these APIs", not published, published)


def dashboard_panels(document):
    """``(panel, target)`` pairs of every query the provisioned dashboard runs."""
    return [(panel, target)
            for panel in (document.get("panels") or [])
            for target in (panel.get("targets") or [])]


def dashboard_exprs(document):
    """Every expression the dashboard runs, in panel order."""
    return [target.get("expr") or "" for _, target in dashboard_panels(document)]


def dashboard_unscoped_selectors(document):
    """The metric selectors of a panel which do not name the service whose
    telemetry the dashboard shows.

    The deployment instruments more than one role, so a selector without the
    service label adds the latency of an unrelated service to a panel labelled
    "HTTP latency". The label is a literal of the JSON rather than a template
    variable, so nobody can empty it into a wildcard from the dashboard.
    """
    selector = re.compile(r"\{([^{}]*)\}")
    scoped = f'{DASHBOARD_SERVICE_LABEL}="{DASHBOARD_SERVICE_NAME}"'
    return [f"{panel.get('title')}: {{{body}}}"
            for panel, target in dashboard_panels(document)
            for expr in [target.get("expr") or ""]
            for body in selector.findall(expr)
            if scoped not in body]


def dashboard_bare_family(document):
    """Expressions querying the histogram family without a Prometheus suffix."""
    bare = re.compile(re.escape(HTTP_DURATION_METRIC)
                      + r"(?!_bucket|_sum|_count)\b")
    return [target.get("expr") for _, target in dashboard_panels(document)
            if bare.search(target.get("expr") or "")]


def dashboard_foreign_families(document):
    """Selectors of the dashboard whose metric name is not the verified
    histogram family.

    The store is verified for ``DASHBOARD_FAMILY`` alone, so a selector that
    reads any other name has no verified data behind it - not an unrelated
    metric, and not a look-alike family of the same base name either: a counter
    like ``<base>_total`` carries a different unit and no ``le`` buckets, so the
    panels would render a number that means something else.
    """
    # a metric selector is a name followed by its label set and/or its range
    # window; every other identifier of an expression is a function or keyword
    selector = re.compile(r"([a-zA-Z_:][a-zA-Z0-9_:]*)\s*(?:\{[^{}]*\}|\[)")
    return sorted({f"{panel.get('title')}: {name}"
                   for panel, target in dashboard_panels(document)
                   for expr in [target.get("expr") or ""]
                   for name in selector.findall(expr)
                   if name not in DASHBOARD_FAMILY})


def dashboard_slow_formulas(document):
    """Expressions computing strictly-above-cutoff as total minus le=0.4.

    The cumulative ``le`` bucket counts what is *at or below* the boundary, so
    the total count minus that bucket is what is strictly above it - the same
    boundary the legacy middleware draws at 400 ms (strictly greater), which is
    what makes the two streams comparable.
    """
    cutoff = f'le="{SLOW_CUTOFF}"'
    return [expr for expr in dashboard_exprs(document)
            if f"{HTTP_DURATION_METRIC}_count" in expr
            and f"{HTTP_DURATION_METRIC}_bucket" in expr
            and cutoff in expr
            and re.search(r"\)\s*-\s*sum\(", expr)]


RE_OR = re.compile(r"\bor\b")


def dashboard_zero_faking(document):
    """The ways the dashboard could turn "no series" into a healthy zero.

    Three of them are forbidden (ADR-0003: an absent series is never a healthy
    zero): an expression which fabricates a constant, an ``or`` fallback which
    fills the gaps of a division without asking whether there was any traffic
    to divide by at all - a total of zero would otherwise read as a healthy
    error rate - and a stat which renders no-data as a value instead of
    leaving it visibly empty. The last counts only where Grafana reads it: in
    ``fieldConfig.defaults``, not in the panel's ``options``.
    """
    faked = []
    for panel, target in dashboard_panels(document):
        expr, title = target.get("expr") or "", panel.get("title")
        if "vector(" in expr:
            faked.append(f"{title}: fabricates a constant with vector()")
        if RE_OR.search(expr) and "> 0" not in expr:
            faked.append(f"{title}: an 'or' fallback which never asks whether "
                         f"there was traffic at all")
    for panel in document.get("panels") or []:
        if panel.get("type") not in ("stat", "table"):
            continue
        title = panel.get("title")
        defaults = (panel.get("fieldConfig") or {}).get("defaults") or {}
        no_value = defaults.get("noValue")
        if not no_value:
            faked.append(f"{title}: no fieldConfig.defaults.noValue")
        elif str(no_value).strip() in ("0", "0.0", "0%"):
            faked.append(f"{title}: noValue renders no-data as {no_value!r}")
        if "noValue" in (panel.get("options") or {}):
            faked.append(f"{title}: options.noValue, which Grafana does not read")
    return faked


def dashboard_checks():
    """The provisioned #1781 dashboard reads the stream this check verifies.

    The dashboard is the one provisioning change of #1781, and the offline
    half is what pins it to the contract before a human opens Grafana: the
    metric the live half proves the store ingests, under the name the ADR
    pins, with the slow cutoff expressed as the total count minus the
    cumulative le=0.4 bucket, the percentiles interpolated over the bucket
    series, the failed requests found by the 5xx spelling of the ingested
    status label - and no path from "no series" to a healthy zero.
    """
    print("\nthe provisioned HTTP latency dashboard of #1781")
    path = ROOT / DASHBOARD
    if not check(f"{DASHBOARD} exists for the provider of {DASHBOARD_PROVIDER}",
                 path.is_file()):
        return
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        check(f"{DASHBOARD} is valid JSON", False, error)
        return
    check(f"{DASHBOARD} is valid JSON", True)
    provider_text = (ROOT / DASHBOARD_PROVIDER).read_text(encoding="utf-8") \
        if (ROOT / DASHBOARD_PROVIDER).is_file() else ""
    check("the file provider still reads the directory this dashboard lives in",
          "path: /etc/grafana/provisioning/dashboards/jsons" in provider_text
          and path.parent.name == "jsons", ROOT / DASHBOARD_PROVIDER)
    check("the dashboard carries the stable uid its panels and a future alert "
          "rule are written against",
          document.get("uid") == DASHBOARD_UID, document.get("uid"))
    check("the dashboard is tagged into the MrMap folder of the provider",
          "mrmap" in (document.get("tags") or []), document.get("tags"))

    source = STORES["victoria-metrics"]["datasource"]
    wrong_source = [(panel.get("title"), given)
                    for panel, target in dashboard_panels(document)
                    for given in (panel.get("datasource"),
                                  target.get("datasource"))
                    if (given or {}).get("uid") != source["uid"]
                    or (given or {}).get("type") != source["type"]]
    check("every panel and every target addresses the provisioned "
          "VictoriaMetrics datasource by its stable uid",
          bool(dashboard_panels(document)) and not wrong_source, wrong_source)

    check("every selector of every panel names the service the http role "
          "instruments, so no panel can aggregate the telemetry of an "
          "unrelated service into a latency panel",
          bool(dashboard_panels(document))
          and not dashboard_unscoped_selectors(document),
          dashboard_unscoped_selectors(document))
    check("no panel queries the bare histogram family, which the "
          "Prometheus-compatible API of the store does not serve",
          not dashboard_bare_family(document), dashboard_bare_family(document))
    check("every selector of every panel reads the verified histogram family, "
          "so no panel is fed by an unrelated metric or a look-alike family of "
          "it", not dashboard_foreign_families(document),
          dashboard_foreign_families(document))

    exprs = dashboard_exprs(document)
    check("the request-rate panels take the rate of the observation count",
          any(re.search(rf"rate\({re.escape(HTTP_DURATION_METRIC)}_count"
                        rf"\{{[^}}]*\}}\[", expr) for expr in exprs),
          exprs)
    check("the error panels find the failed requests by the 5xx spelling of "
          "the ingested status label",
          any('http_response_status_code=~"5.."' in expr for expr in exprs),
          exprs)
    quantiles = [expr for expr in exprs if "histogram_quantile" in expr]
    check("the dashboard answers p50, p95 and p99, interpolated over the "
          "bucket series grouped by le",
          bool(quantiles)
          and all(any(f"histogram_quantile({q}," in expr for expr in quantiles)
                  for q in ("0.5", "0.95", "0.99"))
          and all("by (le)" in expr for expr in quantiles),
          quantiles)
    slow = dashboard_slow_formulas(document)
    check("every slow-request panel - the rate, the in-range count and the "
          "per-route table - computes strictly-above-0.4 s as the total "
          "count minus the cumulative le=0.4 bucket - the same boundary the "
          "legacy middleware draws at 400 ms",
          len([expr for expr in slow if re.search(r"\)\s*-\s*sum\(", expr)]) >= 3,
          slow)
    check("the per-route slow panel groups both sides of that subtraction by "
          "the bounded http_route dimension",
          any("by (http_route)" in expr for expr in slow), slow)
    check("nothing on the dashboard can display no-data as a healthy zero - no "
          "fabricated constant, no 'or' fallback ungated on a positive total, "
          "and a noValue Grafana actually reads",
          not dashboard_zero_faking(document), dashboard_zero_faking(document))

    # A stat which reads lastNotNull over the time range shows the last point
    # of a historical range as if it were the present. The single numbers of
    # this dashboard are the value of the window their own expression names, so
    # they are asked for as instant queries.
    numbers = [(panel, target) for panel, target in dashboard_panels(document)
               if panel.get("type") in ("stat", "table") and "expr" in target]
    check("every single number is read by an instant query over its own "
          "window rather than by the last point of the panel's time range",
          bool(numbers) and all(target.get("instant") and not target.get("range")
                                for _, target in numbers),
          [(panel.get("title"), target.get("instant"), target.get("range"))
           for panel, target in numbers])


def payload_checks():
    """Decode what the check would export, before it ever reaches a store.

    ADR-0003 says a protobuf receiver answering 200 is not store verification -
    and a receiver answers 200 to a body whose metric it could not read at all.
    So the payloads this check exports are decoded back with an independent
    reader and asserted against the ADR here, where a mistake is a failed check
    rather than an empty dashboard months later.
    """
    print("\nthe OTLP payload the check exports is its own contract")
    try:
        decoded = decoded_metrics(otlp_metrics_payload("writer-a"))
    except (ValueError, IndexError, KeyError) as error:
        check("the metrics export decodes as one OTLP histogram", False, error)
        return
    check("the metrics export decodes as one OTLP histogram", True)
    check("the exported metric carries the ADR-0003 name and unit",
          decoded["name"] == HTTP_DURATION_METRIC and decoded["unit"] == "s",
          f"{decoded['name']} [{decoded['unit']}]")
    check("the exported histogram carries the boundaries of ADR-0003 exactly",
          decoded["bounds"] == list(HTTP_DURATION_BOUNDARIES), decoded["bounds"])
    check("the exported histogram is cumulative with bucket counts that add up "
          f"to {OBSERVATIONS_PER_WRITER}",
          decoded["count"] == OBSERVATIONS_PER_WRITER
          and sum(decoded["buckets"]) == decoded["count"],
          decoded["buckets"])
    cumulative_at_cutoff = sum(
        decoded["buckets"][:decoded["bounds"].index(SLOW_CUTOFF) + 1])
    check(f"the cumulative count at the {SLOW_CUTOFF} s boundary is the "
          f"observations at or below it, which is what #1781 queries",
          cumulative_at_cutoff == FAST_OBSERVATIONS, cumulative_at_cutoff)
    check("the observation slower than every boundary lands in the +Inf bucket",
          decoded["buckets"][-1] == BEYOND_OBSERVATIONS, decoded["buckets"][-1])
    check("the export distinguishes its writer by service.instance.id",
          decoded["resource"].get("service.instance.id") == "writer-a"
          and decoded["resource"].get("service.name") == SERVICE_NAME,
          decoded["resource"])
    check("the export carries no resource attribute beyond the four of the "
          "bounded set - the cardinality boundary of ADR-0003",
          set(decoded["resource"]) == {"service.name", "service.version",
                                       "deployment.environment.name",
                                       "service.instance.id"},
          sorted(decoded["resource"]))
    check("the data point carries the two bounded dimensions the View of "
          "#1779 projects the histogram onto",
          set(decoded["attributes"]) == {"http.route",
                                         "http.response.status_code"}
          and decoded["attributes"]["http.response.status_code"] == OK_STATUS,
          sorted(decoded["attributes"]))
    check("no arbitrary dimension of a caller can reach the metric",
          "user" not in decoded["attributes"]
          and "session" not in decoded["resource"],
          decoded["attributes"])
    failed = decoded_metrics(otlp_metrics_payload(
        "writer-a", status=FAILED_STATUS,
        fast=FAILED_FAST_OBSERVATIONS, slow=FAILED_SLOW_OBSERVATIONS,
        beyond=0))
    check("the failed-request export is the same histogram under the failed "
          "status - the shape the error-rate panels of #1781 query",
          failed["name"] == decoded["name"]
          and failed["unit"] == decoded["unit"]
          and failed["bounds"] == list(HTTP_DURATION_BOUNDARIES)
          and failed["attributes"].get("http.response.status_code")
          == FAILED_STATUS
          and failed["count"] == FAILED_OBSERVATIONS,
          f"{failed['attributes']} count {failed['count']}")
    restart = decoded_metrics(otlp_metrics_payload(
        "writer-a", fast=RESET_OBSERVATIONS, slow=0, beyond=0))
    check("the restart export is the same series with a fresh era below its "
          "last count - the reset the dashboard's rate() and increase() "
          "panels have to ride over",
          restart["attributes"] == decoded["attributes"]
          and restart["count"] == RESET_OBSERVATIONS
          and restart["count"] < decoded["count"],
          f"count {restart['count']} vs {decoded['count']}")
    try:
        span = decoded_traces(otlp_traces_payload(b"\xaa" * 16, b"\xbb" * 8))
    except (ValueError, IndexError, KeyError) as error:
        check("the trace export decodes as one OTLP span", False, error)
        return
    check("the trace export decodes as one OTLP span", True)
    check("the span carries a 16 byte trace id, an 8 byte span id, a SERVER "
          "kind and a successful status",
          span["trace_id"] == b"\xaa" * 16 and span["span_id"] == b"\xbb" * 8
          and span["kind"] == 2 and span["status"] == [1],
          f"{span['trace_id'].hex()} kind {span['kind']} status {span['status']}")
    check("the span is finished: its start precedes its end", True)
    check("the span carries only the bounded request attributes of ADR-0003",
          set(span["attributes"]) == {"http.request.method", "http.route",
                                      "http.response.status_code"},
          sorted(span["attributes"]))
    check("the trace resource carries the bounded set and no arbitrary dimension",
          set(span["resource"]) == {"service.name", "service.version",
                                    "deployment.environment.name"},
          sorted(span["resource"]))


def offline_checks():
    config = compose_config([BASE])
    store_checks(config)
    startup_dependency_checks(config)
    lightweight_checks()
    grafana_checks(config)
    dashboard_checks()
    payload_checks()


# ------------------------------------------------------------ OTLP protobuf
#
# Written against the published wire format rather than through the SDK, on
# purpose: the question here is what the *store* accepts and returns, and a
# dependency on opentelemetry-* would answer the exporter's idea of the store
# instead. #1779 owns the application's SDK pins. Field numbers are those of
# opentelemetry-proto v1.9.0 (HistogramDataPoint: count 4, sum 5,
# bucket_counts 6, explicit_bounds 7, attributes 9; Metric: name 1, unit 3,
# histogram 9; Span: trace_id 1, span_id 2, name 5, kind 6, times 7/8,
# attributes 9, status 15).


def _varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _tag(field, wire):
    return _varint((field << 3) | wire)


def _bytes(field, payload):
    return _tag(field, 2) + _varint(len(payload)) + payload


def _string(field, value):
    return _bytes(field, value.encode("utf-8"))


def _int(field, value):
    return _tag(field, 0) + _varint(value)


def _fixed64(field, value):
    """wire type 1: fixed64 for an int, double for a float."""
    packed = struct.pack("<d", value) if isinstance(value, float) \
        else struct.pack("<Q", value)
    return _tag(field, 1) + packed


def _packed(field, values, fmt):
    body = b"".join(struct.pack(fmt, value) for value in values)
    return _bytes(field, body)


def _key_values(field, attributes):
    """A repeated KeyValue field: ``{key=1, value=2{string_value=1}}`` per entry.

    ``attributes`` is field 1 of Resource, 9 of Span and 9 of HistogramDataPoint,
    so the field number is a parameter rather than something baked in - the
    nesting of an OTLP payload is where a silent bug hides: wrap a message
    twice and the receiver still answers 200 while storing an empty metric,
    which is the exact trap ADR-0003 warns about ("a protobuf receiver returning
    200 is not store verification").
    """
    return b"".join(
        _bytes(field, _string(1, key) + _bytes(2, _string(1, str(value))))
        for key, value in sorted(attributes.items()))


def _instrumentation_scope(name):
    return _bytes(1, _string(1, name))


def _smoke_attributes(instance_id=None, service_name=SERVICE_NAME):
    attributes = {"service.name": service_name, "service.version": "smoke",
                  "deployment.environment.name": "otlp-storage-smoke"}
    if instance_id:
        attributes["service.instance.id"] = instance_id
    return attributes


def histogram_buckets(boundaries=HTTP_DURATION_BOUNDARIES,
                      fast=FAST_OBSERVATIONS, slow=SLOW_OBSERVATIONS,
                      beyond=BEYOND_OBSERVATIONS, at_cutoff=0):
    """``bucket_counts`` of an explicit-bucket histogram, as OTLP defines them.

    They are **per bucket**, not cumulative: ``bucket_counts`` has one more
    entry than ``explicit_bounds``, an observation lands in the first bucket
    whose bound is not below it, the last entry counts what is above every
    bound, and the entries have to sum to the point's count. A query API such as
    the Prometheus-compatible one of the store exposes the cumulative view of
    the same data, which is what the query half asserts separately.

    ``at_cutoff`` counts observations of *exactly* the cutoff duration. They
    belong to the le=0.4 bucket - "not below it" is the OTLP rule - and are the
    observations a strict comparison has to keep out of the slow count.
    """
    buckets = [0] * (len(boundaries) + 1)
    for value, repeated in ((FAST_VALUE, fast), (SLOW_CUTOFF, at_cutoff),
                            (SLOW_VALUE, slow), (BEYOND_VALUE, beyond)):
        index = next((position for position, boundary in enumerate(boundaries)
                      if value <= boundary), len(boundaries))
        buckets[index] += repeated
    return buckets, fast + slow + beyond + at_cutoff


def _histogram_point(fast, slow, beyond, at_cutoff, status, boundaries,
                     at_ns, start_ns):
    """One cumulative histogram data point of one series, as protobuf bytes."""
    buckets, count = histogram_buckets(boundaries, fast, slow, beyond, at_cutoff)
    total = (fast * FAST_VALUE + at_cutoff * SLOW_CUTOFF + slow * SLOW_VALUE
             + beyond * BEYOND_VALUE)
    stamp = int(time.time() * 1e9) if at_ns is None else at_ns
    start = stamp - 30_000_000_000 if start_ns is None else start_ns
    return _bytes(1, _packed(6, buckets, "<Q")               # bucket_counts
                  + _packed(7, list(boundaries), "<d")       # explicit_bounds
                  + _fixed64(4, count)                       # count
                  + _fixed64(5, total)                       # sum
                  + _fixed64(3, stamp)                       # time_unix_nano
                  + _fixed64(2, start)                       # start_time_unix_nano
                  + _key_values(9, {"http.route": ROUTE,
                                    "http.response.status_code": status}))


def otlp_metrics_payload(instance_id, boundaries=HTTP_DURATION_BOUNDARIES,
                         fast=FAST_OBSERVATIONS, slow=SLOW_OBSERVATIONS,
                         beyond=BEYOND_OBSERVATIONS,
                         metric=HTTP_DURATION_METRIC, status=OK_STATUS,
                         at_cutoff=0, service_name=SERVICE_NAME,
                         at_ns=None, start_ns=None, points=None):
    """One cumulative explicit-bucket histogram, as an OTLP/HTTP protobuf body.

    The observations are placed so the query half has an exact expectation at
    every interesting position: ``fast`` at 0.05 s clearly below the 0.4 s
    cutoff, ``at_cutoff`` at exactly 0.4 s, ``slow`` at 0.9 s clearly above it,
    and ``beyond`` at 30 s slower than the slowest boundary. The data point
    carries the two bounded dimensions the View of #1779 projects the histogram
    onto - the store ingests them as ``http_route`` and
    ``http_response_status_code``, which is what the #1781 dashboard filters and
    groups by. One data point per payload is the contract the exemplar injector
    of ``otel_runtime_smoke`` rebuilds, so a second series - the failed requests,
    or the restart of one writer - is a second export of the same metric, not a
    second point.

    ``at_ns`` and ``start_ns`` place the point on a schedule instead of stamping
    it with the clock of this host, which is what lets the timed phase replay the
    dashboard's windowed expressions over known observations; a point without
    them is stamped as if it had just been measured. ``points`` replaces the
    single point with a chronological list of ``{fast, at_cutoff, slow, at_ns,
    start_ns}`` dicts - the points of one cumulative era of one series, which
    OTLP lets an exporter deliver together and which is how the timed phase puts
    a whole schedule on the wire without one container per sample.
    """
    if points is None:
        points = [dict(fast=fast, slow=slow, beyond=beyond,
                       at_cutoff=at_cutoff, at_ns=at_ns, start_ns=start_ns)]
    datapoints = b"".join(
        _histogram_point(p.get("fast", 0), p.get("slow", 0),
                         p.get("beyond", 0), p.get("at_cutoff", 0),
                         status, boundaries, p["at_ns"], p["start_ns"])
        for p in points)
    histogram = datapoints + _int(2, 2)          # data_points, CUMULATIVE
    # Metric{1 name, 3 unit, 9 histogram} -> ScopeMetrics{1 scope, 2 metrics}
    # -> ResourceMetrics{1 resource, 2 scope_metrics}
    # -> ExportMetricsServiceRequest{1 resource_metrics}
    metric_message = _bytes(2, _string(1, metric) + _string(3, "s")
                            + _bytes(9, histogram))
    scope_metrics = _bytes(
        2, _instrumentation_scope(service_name) + metric_message)
    resource_metrics = _bytes(1, _key_values(
        1, _smoke_attributes(instance_id, service_name)))
    return _bytes(1, resource_metrics + scope_metrics)


def otlp_traces_payload(trace_id, span_id, name="GET /api/v1/resources"):
    """One finished, successful span as an OTLP/HTTP protobuf body."""
    now_ns = int(time.time() * 1e9)
    span = (_bytes(1, trace_id)
            + _bytes(2, span_id)
            + _string(5, name)
            + _int(6, 2)                                    # kind = SERVER
            + _fixed64(7, now_ns)
            + _fixed64(8, now_ns + 120_000_000)
            + _key_values(9, {"http.request.method": "GET",
                              "http.route": "/api/v1/resources",
                              "http.response.status_code": "200"})
            + _bytes(15, _int(3, 1)))                       # Status{3 code = OK}
    # Span -> ScopeSpans{1 scope, 2 spans} -> ResourceSpans{1 resource,
    # 2 scope_spans} -> ExportTraceServiceRequest{1 resource_spans}
    scope_spans = _bytes(2, _instrumentation_scope(SERVICE_NAME) + _bytes(2, span))
    return _bytes(1, _bytes(1, _key_values(1, _smoke_attributes())) + scope_spans)


# A reader for exactly the wire types this module writes, used to decode the
# payloads back before they are ever sent. Without it a nesting error is silent:
# a store answers 200 to a body whose metric it could not read, which is the
# failure mode ADR-0003 calls out. Keeping it here also means the offline suite
# can assert the payload without a store.


def read_fields(buf):
    """``[(field, kind, value), ...]`` of one protobuf message."""
    position, out = 0, []

    def varint():
        nonlocal position
        value = shift = 0
        while True:
            byte = buf[position]
            position += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return value

    while position < len(buf):
        key = varint()
        field, wire = key >> 3, key & 7
        if wire == 0:
            out.append((field, "varint", varint()))
        elif wire == 1:
            out.append((field, "fixed", buf[position:position + 8]))
            position += 8
        elif wire == 2:
            size = varint()
            out.append((field, "bytes", buf[position:position + size]))
            position += size
        elif wire == 5:
            out.append((field, "fixed", buf[position:position + 4]))
            position += 4
        else:
            raise ValueError(f"wire type {wire} on field {field}")
    return out


def field_values(buf, want):
    """Every value of one field number of ``buf``."""
    return [value for field, _, value in read_fields(buf) if field == want]


def decoded_attributes(message, field):
    """The string attribute map of the repeated KeyValue ``field`` of a message.

    Only the string case is read: that is the only value type this check
    exports, and reading the others would mean trusting the exporter to have
    chosen a type rather than asserting the one it chose.
    """
    attributes = {}
    for entry in field_values(message, field):
        key = field_values(entry, 1)
        value = field_values(entry, 2)
        if not key or not value:
            raise ValueError("KeyValue without a key or a value")
        string = field_values(value[0], 1)
        if not string:
            raise ValueError(f"attribute {key[0]!r} is not a string value")
        attributes[key[0].decode()] = string[0].decode()
    return attributes


def decoded_scope(message):
    """The name of the InstrumentationScope of a ScopeMetrics or ScopeSpans."""
    scope = field_values(message, 1)
    if len(scope) != 1:
        raise ValueError(f"{len(scope)} instrumentation scopes, expected 1")
    name = field_values(scope[0], 1)
    if not name:
        raise ValueError("instrumentation scope without a name")
    return name[0].decode()


def decoded_metrics(body):
    """The one histogram of an ExportMetricsServiceRequest, flat and checked.

    Raises on anything which would make the store's answer meaningless - a
    missing resource, a second metric, a non-cumulative histogram, bucket
    counts which do not add up.
    """
    resource_metrics = field_values(body, 1)
    if len(resource_metrics) != 1:
        raise ValueError(f"{len(resource_metrics)} resource metrics, expected 1")
    scope_metrics = field_values(resource_metrics[0], 2)
    if len(scope_metrics) != 1:
        raise ValueError(f"{len(scope_metrics)} scope metrics, expected 1")
    resource = field_values(resource_metrics[0], 1)
    if len(resource) != 1:
        raise ValueError(f"{len(resource)} resources, expected 1")
    attributes = decoded_attributes(resource[0], 1)
    metrics = field_values(scope_metrics[0], 2)
    if len(metrics) != 1:
        raise ValueError(f"{len(metrics)} metrics, expected 1")
    histograms = field_values(metrics[0], 9)
    if len(histograms) != 1:
        raise ValueError(f"{len(histograms)} histograms, expected 1")
    points = field_values(histograms[0], 1)
    if len(points) != 1:
        raise ValueError(f"{len(points)} data points, expected 1")
    point = points[0]
    if field_values(histograms[0], 2) != [2]:
        raise ValueError("histogram is not CUMULATIVE")
    bounds = list(struct.unpack(f"<{len(field_values(point, 7)[0]) // 8}d",
                                field_values(point, 7)[0]))
    buckets = list(struct.unpack(f"<{len(field_values(point, 6)[0]) // 8}Q",
                                 field_values(point, 6)[0]))
    count = struct.unpack("<Q", field_values(point, 4)[0])[0]
    total = struct.unpack("<d", field_values(point, 5)[0])[0]
    if len(buckets) != len(bounds) + 1:
        raise ValueError("bucket_counts must have one entry more than bounds")
    if sum(buckets) != count:
        raise ValueError(f"bucket counts sum to {sum(buckets)}, count is {count}")
    start, end = (struct.unpack("<Q", field_values(point, field)[0])[0]
                  for field in (2, 3))
    if start >= end:
        raise ValueError("start_time_unix_nano is not before time_unix_nano")
    return {
        "resource": attributes,
        "scope": decoded_scope(scope_metrics[0]),
        "name": field_values(metrics[0], 1)[0].decode(),
        "unit": field_values(metrics[0], 3)[0].decode(),
        "attributes": decoded_attributes(point, 9),
        "count": count, "sum": total,
        "bounds": bounds, "buckets": buckets,
    }


def decoded_traces(body):
    """The one span of an ExportTraceServiceRequest, flat and checked."""
    resource_spans = field_values(body, 1)
    if len(resource_spans) != 1:
        raise ValueError(f"{len(resource_spans)} resource spans, expected 1")
    scope_spans = field_values(resource_spans[0], 2)
    if len(scope_spans) != 1:
        raise ValueError(f"{len(scope_spans)} scope spans, expected 1")
    spans = field_values(scope_spans[0], 2)
    if len(spans) != 1:
        raise ValueError(f"{len(spans)} spans, expected 1")
    span = spans[0]
    trace_id, span_id = field_values(span, 1)[0], field_values(span, 2)[0]
    if len(trace_id) != 16 or len(span_id) != 8:
        raise ValueError("trace_id must be 16 and span_id 8 bytes")
    start = struct.unpack("<Q", field_values(span, 7)[0])[0]
    end = struct.unpack("<Q", field_values(span, 8)[0])[0]
    if start >= end:
        raise ValueError("span start is not before its end")
    return {
        "resource": decoded_attributes(field_values(resource_spans[0], 1)[0], 1),
        "scope": decoded_scope(scope_spans[0]),
        "trace_id": trace_id, "span_id": span_id,
        "name": field_values(span, 5)[0].decode(),
        "kind": field_values(span, 6)[0],
        "attributes": decoded_attributes(span, 9),
        "status": field_values(field_values(span, 15)[0], 3),
    }


# ------------------------------------------------------------- live: the stores


def required_variables(files):
    """Every ``${VAR:?...}`` of the compose files, so the live half can answer
    the ones belonging to services it never starts."""
    names = set()
    for file in files:
        text = Path(file).read_text(encoding="utf-8")
        names.update(re.findall(r"\$\{([A-Z_][A-Z0-9_]*):\?", text))
    return names


def compose_environment(files):
    """Host environment for Compose, with the secrets of unused services answered.

    Stripping ``COMPOSE_FILE`` and ``COMPOSE_PROFILES`` matters: both would
    silently override the file list and the profile this check passes, so a
    developer's shell could turn an isolated run into a run of their own stack.
    The ``${VAR:?}`` variables are given throwaway values because Compose
    interpolates *every* service in the file, including the ones this check
    never starts; they are placeholders for configuration, not credentials.
    """
    environment = dict(os.environ)
    for name in ("COMPOSE_FILE", "COMPOSE_PROFILES"):
        environment.pop(name, None)
    # a host proxy would capture the request to the stores and answer it
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        environment[name] = ""
    for variable in required_variables([str(file) for file in files]):
        environment.setdefault(variable, DUMMY_VALUES.get(variable, "smoke"))
    return environment


def docker_compose(project, files, *args):
    """Run one Compose command against ``files`` and return its stdout."""
    command = ["docker", "compose", "-p", project]
    for file in files:
        command += ["-f", str(file)]
    command += list(args)
    process = subprocess.run(command, capture_output=True, text=True,
                             cwd=ROOT, env=compose_environment(files))  # nosec B603
    if process.returncode != 0:
        raise HarnessError(
            f"docker compose {' '.join(args)} exited {process.returncode}: "
            f"{(process.stderr or process.stdout or '').strip()[-900:]}")
    return process.stdout or ""


def docker_compose_bytes(project, files, service, script):
    """Run one shell ``script`` as ``service`` and return raw stdout bytes.

    ``-T`` is not cosmetic: with a pseudo-TTY Docker translates every ``\n``
    of the captured response into ``\r\n``, which corrupts a protobuf body
    while leaving a plausible-looking 200 in front of it. Compose writes its
    progress to stderr, so stdout is the command's own output and nothing else.
    """
    command = ["docker", "compose", "-p", project]
    for file in files:
        command += ["-f", str(file)]
    command += ["run", "--rm", "--no-deps", "-T", "--entrypoint", "sh",
                service, "-c", script]
    process = subprocess.run(command, capture_output=True,
                             stdin=subprocess.DEVNULL,
                             cwd=ROOT, env=compose_environment(files))  # nosec B603
    # Deliberately not a HarnessError on a non-zero exit: busybox `nc` exits 1
    # when nothing answers, and "the store is unreachable" is exactly one of
    # the outcomes this check has to be able to report rather than crash on -
    # the unavailable mode asserts on it. A failure of Compose itself still
    # surfaces, because it produces no response to parse and the check naming
    # the store says which one was unreachable.
    return process.stdout or b""


def request(project, files, target, port, method, path, body=None):
    """One HTTP request, issued from inside ``mrmap-internal``.

    Deliberately not a socket opened by this script. The committed file
    publishes no port for either store, and a Docker host which is not this
    machine - a remote or rootless daemon, which is normal for production
    MrMap - would make a published loopback port unreachable anyway. So the
    request travels through the busybox client of the check's own probe
    container into the address Grafana itself uses, which is what actually needs
    to work: the store answering on the network the deployment gives it.

    The probe is its *own* service rather than a one-off of a store, and that is
    not a style choice. Compose gives a `run` container its service name as a
    network alias, so a one-off of victoria-metrics which asks Docker DNS for
    "victoria-metrics" is answered with its own address - where nothing listens
    - and a working store is then reported unreachable. A probe sharing a name
    with what it probes can only ever fail.

    ``target`` is a service name, so an unreachable store is unreachable for
    the right reason - nothing is listening at that name on that network.
    """
    headers = [f"{method} {path} HTTP/1.1", f"Host: {target}",
               "User-Agent: otlp-storage-smoke", "Accept: */*",
               "Accept-Encoding: identity", "Connection: close"]
    if body is not None:
        headers += ["Content-Type: application/x-protobuf",
                    f"Content-Length: {len(body)}"]
    raw = ("\r\n".join(headers) + "\r\n\r\n").encode("ascii") + (body or b"")
    # Every byte travels as a \xHH escape inside a single-quoted printf format.
    # Neither base64 nor xxd exists in the image to decode anything, and the
    # OTLP body is not shell-safe, so quoting it would be the bug rather than
    # the workaround.
    format_string = "".join(f"\\{byte:03o}" for byte in raw)
    # The `sleep` arm of the subshell is load-bearing, not a pause: busybox nc
    # closes the socket as soon as its stdin ends, and a server still computing
    # the answer sees the client hang up mid-request. VictoriaMetrics reports
    # that as `422 ... context error before starting the query processing:
    # context canceled` - a wrong answer, not a missing one - which is a very
    # different thing from the store being broken, and would have made the query
    # half of this check fail on every healthy deployment. Holding stdin open
    # until the server answers, which `Connection: close` guarantees it does,
    # is what keeps the two cases apart.
    #
    # The response travels out base64-encoded rather than as stdout: `-T` keeps
    # Docker from rewriting bytes, but a protobuf body has no reason to survive
    # a terminal layer by luck, and base64 contains no CR at all. `exit 0` stops
    # a refused connection - busybox nc's way of reporting one - from looking
    # like a broken harness.
    script = (f"printf '{format_string}' > /tmp/req && "
              f"(cat /tmp/req; sleep {HOLD_SECONDS}) "
              f"| nc -w {REQUEST_TIMEOUT} {target} {port} > /tmp/resp 2>/dev/null; "
              f"base64 /tmp/resp | tr -d '\\n'; exit 0")
    encoded = docker_compose_bytes(project, files, PROBE_SERVICE, script)
    cleaned = bytes(byte for byte in encoded if byte in BASE64_ALPHABET)
    if not cleaned:
        return None, b""
    try:
        response = base64.b64decode(cleaned)
    except (binascii.Error, ValueError):
        return None, b""
    return parse_http(response)


def parse_http(response):
    """``(status, body)`` of a raw HTTP/1.1 response, chunked bodies included.

    Go's server omits ``Content-Length`` whenever it can answer in a single
    write and switches to chunked encoding otherwise, so both have to be read
    rather than assumed.
    """
    head, _, body = response.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    if not lines or not lines[0].startswith(b"HTTP/"):
        return None, b""
    parts = lines[0].split(b" ")
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    chunked = any(line.lower().startswith(b"transfer-encoding: chunked")
                  for line in lines[1:])
    if not chunked:
        return status, body
    decoded, position = bytearray(), 0
    while position < len(body):
        end = body.find(b"\r\n", position)
        if end < 0:
            break
        try:
            size = int(body[position:end].split(b";")[0], 16)
        except ValueError:
            break
        position = end + 2
        if not size:
            break
        decoded += body[position:position + size]
        position += size + 2
    return status, bytes(decoded)


def get_json(project, files, target, port, path, params=None):
    """GET one path inside the network, decoding a JSON answer."""
    query = f"?{urlencode(params)}" if params else ""
    status, body = request(project, files, target, port, "GET", path + query)
    if not body:
        return status, None
    try:
        return status, json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return status, body.decode("utf-8", "replace")


def export_metrics(project, files, payload):
    """One OTLP/HTTP metrics export into the metrics store."""
    return request(project, files, "victoria-metrics",
                   STORES["victoria-metrics"]["port"], "POST",
                   STORES["victoria-metrics"]["otlp_path"], payload)


def prometheus_query(project, files, query, at_ns=None):
    """The result list of one Prometheus-compatible instant query.

    ``at_ns`` evaluates it at a moment of the caller's choosing rather than at
    the clock of the store, which is what lets the timed phase ask the
    dashboard's questions at the end of a schedule it laid down in the past.
    """
    params = {"query": query}
    if at_ns is not None:
        params["time"] = f"{at_ns / 10**9:.6f}"
    status, reply = get_json(project, files, "victoria-metrics",
                             STORES["victoria-metrics"]["port"],
                             "/api/v1/query", params)
    if not isinstance(reply, dict):
        return status, []
    return status, (reply.get("data") or {}).get("result") or []


def prometheus_query_until(project, files, query, expected, at_ns=None):
    """Poll one instant query until it returns ``expected`` series or time is up.

    Polling is not impatience: an accepted OTLP export is durable before it is
    queryable, so a single query right after the export returns an empty result
    from a store which is working perfectly. Asserting on that first answer
    would make this check fail on every healthy deployment, and retrying until
    the series appear is what turns "not yet visible" into the thing being
    measured. Returns ``(status, result)``, with the last answer seen once the
    deadline passes.
    """
    deadline = time.time() + VISIBILITY_TIMEOUT
    status, result = None, []
    while True:
        status, result = prometheus_query(project, files, query, at_ns=at_ns)
        if len(result) >= expected or time.time() >= deadline:
            return status, result
        time.sleep(POLL_SECONDS)


def scalar_value(result):
    """The one number of an aggregated instant-query result, or ``None``.

    The fleet-wide expressions of the #1781 dashboard aggregate to a single
    label-less series; anything else - no series, several, an unreadable
    value - is "not the answer yet" rather than an answer.
    """
    if len(result) != 1:
        return None
    try:
        return float(result[0]["value"][1])
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def prometheus_scalar_where(project, files, query, seen, at_ns=None):
    """Poll one instant query until ``seen(value)`` holds, or patience ends.

    Returns ``(status, value)`` of the last answer either way. Polling rather
    than a single query is what distinguishes "not visible yet" from "answered
    wrongly": an accepted export is durable before it is queryable, and an
    aggregated expression answers as soon as one side has data, which is earlier
    than the answer being right. ``seen`` decides what counts as the answer -
    an exact value, a band around one, or the absence of a series.
    """
    deadline = time.time() + VISIBILITY_TIMEOUT
    status, value = None, None
    while True:
        status, result = prometheus_query(project, files, query, at_ns=at_ns)
        value = scalar_value(result)
        if seen(value) or time.time() >= deadline:
            return status, value
        time.sleep(POLL_SECONDS)


def prometheus_scalar_until(project, files, query, expected, at_ns=None):
    """Poll one instant query until its single value is ``expected``.

    An aggregated expression answers as soon as *both* sides have data, which
    is earlier than the answer being right: after the restart export the slow
    query keeps returning the pre-reset total until the new point leaves the
    WAL. The value, not the presence of a series, is the assertion.
    """
    return prometheus_scalar_where(project, files, query,
                                   lambda value: value == expected, at_ns=at_ns)


def expected_strictly_slow(reset=False):
    """The strictly-above-cutoff observations the live export puts on the wire.

    Per writer that is the successful observations above the cutoff plus the
    failed ones above it; ``reset`` models ``writer-a`` having restarted with
    a fresh era of :data:`RESET_OBSERVATIONS` observations, all below the
    cutoff, so its successful series contributes nothing above it any more -
    while its failed series, a separate export, is untouched by the restart.
    """
    per_writer = ((OBSERVATIONS_PER_WRITER - FAST_OBSERVATIONS)
                  + (FAILED_OBSERVATIONS - FAILED_FAST_OBSERVATIONS))
    if reset:
        return float((WRITER_COUNT - 1) * per_writer
                     + (FAILED_OBSERVATIONS - FAILED_FAST_OBSERVATIONS))
    return float(WRITER_COUNT * per_writer)


def expected_failed_total():
    """The 5xx observations the live export puts on the wire."""
    return float(WRITER_COUNT * FAILED_OBSERVATIONS)


# ------------------------------------------------------- the timed schedule
# The panels of #1781 do not read instantaneous sums, they read rate() and
# increase() over a window - and those rollups, not the ingestion of one point,
# are what the acceptance is about. So the live half runs the committed
# expressions themselves over a schedule it controls, and predicts what each
# has to answer from the observations it put on the wire.


def timed_era(index, writer):
    """The cumulative era the ``index``-th point of a writer belongs to.

    One writer restarts mid-schedule: from that point on its counters count
    from zero again, which is the condition the panels' rollups have to ride
    over.
    """
    if writer == TIMED_RESET_WRITER and index >= TIMED_RESET_POINT:
        return index - TIMED_RESET_POINT + 1
    return index


def timed_counts(writer, status, index):
    """``{duration: observations}`` one series has accumulated at point
    ``index`` (1-based) of the timed schedule."""
    era = timed_era(index, writer)
    if status == OK_STATUS:
        return {FAST_VALUE: TIMED_FAST * era,
                SLOW_CUTOFF: TIMED_AT_CUTOFF * era,
                SLOW_VALUE: TIMED_SLOW * era}
    return {FAST_VALUE: TIMED_FAILED_FAST * era,
            SLOW_VALUE: TIMED_FAILED_SLOW * era}


def timed_schedule_ns(now_ns=None):
    """The timestamps of the timed points, the last of them the evaluation time
    of the queries.

    The whole schedule lies TIMED_LAG_SECONDS in the past: a store which hides
    the most recent seconds of a stream from a query - VictoriaMetrics does
    with its latency offset, so that a query cannot race the ingestion - would
    otherwise answer an empty result for points which were exported minutes
    ago.
    """
    last = (int(time.time() * 1e9) if now_ns is None else now_ns
            - TIMED_LAG_SECONDS * 10**9)
    return [last - (SAMPLE_COUNT - index) * SAMPLE_SPACING_SECONDS * 10**9
            for index in range(1, SAMPLE_COUNT + 1)]


def timed_start_ns(stamps, writer, index):
    """The era start a point of the schedule declares, which is what makes the
    restart of a writer readable as a fresh era rather than as corruption."""
    if writer == TIMED_RESET_WRITER and index >= TIMED_RESET_POINT:
        return stamps[TIMED_RESET_POINT - 1]
    return stamps[0]


def counter_aware_delta(counts):
    """What a counter-aware rollup reads out of a cumulative schedule.

    A drop means the writer began a fresh era, so what comes after it counts
    from zero. Last-minus-first would throw away everything before the drop -
    the difference the reset half of the timed phase measures.
    """
    total, previous = 0.0, None
    for value in counts:
        if previous is not None:
            total += value if value < previous else value - previous
        previous = value
    return total


def timed_delta(at_most=None, status=None, writers=TIMED_WRITERS):
    """The observations the schedule adds over its window, of durations
    ``at_most`` (every observation when ``None``).

    ``status`` narrows the sum to one response status, ``writers`` to one
    writer; both are how the per-writer and per-status expectations of the
    error-rate panels are predicted.
    """
    statuses = (OK_STATUS, FAILED_STATUS) if status is None else (status,)
    return sum(
        counter_aware_delta([
            sum(count for duration, count in point.items()
                if at_most is None or duration <= at_most)
            for point in (timed_counts(writer, given, index)
                          for index in range(1, SAMPLE_COUNT + 1))])
        for writer in writers for given in statuses)


def timed_strictly_slow_delta():
    """The observations *strictly* above the cutoff: the cumulative le=0.4
    bucket is what is at or below it, so subtracting it leaves the observations
    of a duration greater than 0.4 s - and keeps out the ones of exactly that
    duration."""
    return timed_delta() - timed_delta(at_most=SLOW_CUTOFF)


def timed_naive_delta(writer):
    """What a rollup which does not know about restarts reads from a schedule.

    Last point minus first point: everything the restarted writer counted before
    its restart is thrown away. The reset half of the timed phase compares the
    answer of the dashboard's expressions against this, because "the panels
    survive a restart" means precisely that they do not read it this way.
    """
    total = 0.0
    for status in (OK_STATUS, FAILED_STATUS):
        counts = [sum(timed_counts(writer, status, index).values())
                  for index in range(1, SAMPLE_COUNT + 1)]
        total += counts[-1] - counts[0]
    return total


def timed_rate(**kwargs):
    """The per-second rate ``rate()`` over the resolved window has to answer."""
    return timed_delta(**kwargs) / QUERY_WINDOW_SECONDS


def timed_quantile(fraction):
    """The duration ``histogram_quantile()`` has to answer, interpolated inside
    the bucket the rank falls into - the interpolation the query API of the
    store documents, re-derived here from the observations on the wire."""
    rank = fraction * timed_delta()
    previous_bound, previous_count = 0.0, 0.0
    for bound in list(HTTP_DURATION_BOUNDARIES) + [None]:
        count = timed_delta(at_most=bound)
        if count >= rank:
            if count == previous_count:
                return previous_bound
            return (previous_bound
                    + (bound - previous_bound) * (rank - previous_count)
                    / (count - previous_count))
        previous_bound, previous_count = bound, count
    return float(HTTP_DURATION_BOUNDARIES[-1])


def dashboard_expressions():
    """``{panel title: [expression, ...]}`` of the committed dashboard.

    The live half runs these strings rather than queries of its own, so what is
    asserted is what Grafana asks the store and not a hand-written query which
    merely looks equivalent.
    """
    document = json.loads((ROOT / DASHBOARD).read_text(encoding="utf-8"))
    expressions = {}
    for panel, target in dashboard_panels(document):
        if target.get("expr"):
            expressions.setdefault(panel.get("title"), []).append(target["expr"])
    return expressions


def expression_of(expressions, title, position=0):
    """One target's expression of one panel, named by what it belongs to.

    A renamed panel or a reordered target fails here, with the title in the
    message, rather than as an assertion which silently never ran.
    """
    try:
        return expressions[title][position]
    except (KeyError, IndexError):
        raise HarnessError(f"the dashboard has no expression in the panel "
                           f"{title!r} at position {position}") from None


def dashboard_query(expression, service_name=DASHBOARD_SERVICE_NAME,
                    instance_id=None):
    """One committed expression, ready to send to the store.

    The Grafana variables become one concrete window, and the service the
    expression names is exchanged for another - which is how the states the
    dashboard shows one at a time, traffic without any 5xx and a stream which
    never grew, are run through the very same expression. ``instance_id``
    narrows it to one writer. An unresolved ``$__`` would make the store answer
    an error rather than a number, so the substitution is asserted rather than
    trusted.
    """
    resolved = (expression
                .replace("$__rate_interval", f"{QUERY_WINDOW_SECONDS}s")
                .replace("$__range", f"{QUERY_WINDOW_SECONDS}s")
                .replace(f'"{DASHBOARD_SERVICE_NAME}"', f'"{service_name}"'))
    if instance_id:
        resolved = resolved.replace(
            f'"{service_name}"',
            f'"{service_name}",service_instance_id="{instance_id}"')
    scoped = f'"{service_name}"'
    if "$__" in resolved or resolved.count(scoped) != expression.count(
            f'"{DASHBOARD_SERVICE_NAME}"') or not scoped:
        raise HarnessError(f"the expression of the dashboard does not resolve: "
                           f"{expression!r}")
    return resolved


def within_tolerance(measured, expected, ratio=RATE_TOLERANCE_RATIO):
    """Whether a measured rollup sits inside the band around its expectation.

    ``rate()`` and ``increase()`` extrapolate a counter to the edges of their
    window, so the answer is expected within a band; the checks which decide
    the acceptance compare two measurements against each other instead.
    """
    if measured is None:
        return False
    if expected == 0:
        return measured == 0
    return abs(measured - expected) <= ratio * abs(expected)


def wait_until_ready(project, files, name, contract):
    """Poll a store's own health endpoint until it answers or patience ends.

    ``up --wait`` covers the service which declares a healthcheck; the trace
    store ships a distroless image with no client to probe it with, so its
    readiness is established here, over the network, from its peer.
    """
    deadline = time.time() + READY_TIMEOUT
    while time.time() < deadline:
        status, _ = get_json(project, files, name, contract["port"], "/health")
        if status == 200:
            return True
        time.sleep(2)
    return False


def probe_override(directory):
    """An overlay which adds the check's own probe container to the network.

    It exists only inside this check's project and nowhere else: the committed
    file declares no such service, because nothing in the deployment needs one,
    and declaring one there would leave operators wondering what it is for. It
    reuses the image of the metrics store, so the live half pulls nothing new,
    and it has no ports, no volumes and no command of its own.
    """
    path = Path(directory) / "probe-for-the-check.yml"
    overlay = {
        "services": {
            PROBE_SERVICE: {
                "image": PROBE_IMAGE,
                "networks": [NETWORK],
                "entrypoint": ["sh"],
            }
        }
    }
    path.write_text(
        "# generated by scripts/otlp_storage_smoke.py - the container this "
        "check issues its\n# HTTP requests from, on mrmap-internal beside the "
        "two stores. It is not part of\n# the deployment and exists only in "
        "this check's own Compose project.\n"
        + json.dumps(overlay, indent=2) + "\n", encoding="utf-8")
    return path


def timed_dashboard_checks(project, files):
    """The committed expressions of #1781, run over a schedule of known requests.

    The panels do not read a counter, they read ``rate()`` and ``increase()``
    over a window - and those rollups, not the ingestion of one point, are what
    the acceptance is about. So this lays down a schedule it has predicted point
    by point (:func:`timed_counts`), exports it under the service name the
    dashboard selects, and then asks the store the questions of the committed
    JSON itself at the moment the schedule ends: the same strings, the same
    resolved window, the same selectors.

    What that proves is the arithmetic of the expressions over known
    observations, including the two things a single instantaneous export cannot
    show - a writer which restarts inside the window, and a stream which is
    absent rather than empty. What it does not prove is that Grafana renders the
    panels; that stays a manual step, recorded in ``LIMITATIONS``.
    """
    print("\nthe committed expressions of #1781, over a schedule of known "
          "requests")
    expressions = dashboard_expressions()
    stamps = timed_schedule_ns()
    print(f"  note  {SAMPLE_COUNT} points per series {SAMPLE_SPACING_SECONDS}s "
          f"apart, the whole schedule {TIMED_LAG_SECONDS}s in the past, the "
          f"window of the expressions resolved to {QUERY_WINDOW_SECONDS}s - the "
          f"span of the schedule, so every point lies inside it")

    # Two writers, each one successful and one failed series, one of them
    # restarting mid-schedule. The points of one cumulative era travel in one
    # request, which is what OTLP offers; a restart is a second request with a
    # new era start, which is what a restarted process does.
    accepted, attempts = 0, 0
    for writer in TIMED_WRITERS:
        for response_status in (OK_STATUS, FAILED_STATUS):
            eras = {}
            for index in range(1, SAMPLE_COUNT + 1):
                counts = timed_counts(writer, response_status, index)
                eras.setdefault(timed_era(index, writer), []).append(dict(
                    fast=counts[FAST_VALUE],
                    at_cutoff=counts.get(SLOW_CUTOFF, 0),
                    slow=counts[SLOW_VALUE], at_ns=stamps[index - 1],
                    start_ns=timed_start_ns(stamps, writer, index)))
            for era in sorted(eras):
                attempts += 1
                code, body = export_metrics(project, files, otlp_metrics_payload(
                    writer, status=response_status, points=eras[era],
                    service_name=DASHBOARD_SERVICE_NAME))
                accepted += code == 200
    # the states a single stream cannot show all at once, each under its own
    # service name so the very same expression can be asked of each: traffic
    # without any 5xx, and a counter which never grows.
    for name, first, last in ((NO_ERROR_SERVICE_NAME, 2, 4),
                              (FLAT_SERVICE_NAME, 3, 3)):
        attempts += 1
        code, body = export_metrics(project, files, otlp_metrics_payload(
            name, status=OK_STATUS, service_name=name,
            points=[dict(fast=first, at_ns=stamps[-2], start_ns=stamps[-2]),
                    dict(fast=last, at_ns=stamps[-1], start_ns=stamps[-2])]))
        accepted += code == 200
    check("victoria-metrics accepts the timed schedule of the service the "
          "dashboard selects", accepted == attempts,
          f"{accepted} of {attempts} exports answered 200, last {body}")

    # The gate for everything below: the fleet-wide request rate is the sum of
    # all four timed series, so until it has reached its expectation, some
    # exported point has not left the write-ahead log yet, and any answer short
    # of its expectation would mean "not visible", not "wrong".
    request_rate = expression_of(expressions, "Request rate")
    status, rate = prometheus_scalar_where(
        project, files, dashboard_query(request_rate),
        lambda value: within_tolerance(value, timed_rate()), at_ns=stamps[-1])
    check("the request-rate expression of the dashboard, run over the schedule, "
          "answers the observations it was fed",
          within_tolerance(rate, timed_rate()),
          f"{status} {rate} expected {timed_rate()}")

    slow_rate = expression_of(expressions, "Slow rate (> 0.4 s)")
    expected_slow = timed_strictly_slow_delta() / QUERY_WINDOW_SECONDS
    # what the same expression would answer if an observation of *exactly* the
    # cutoff counted as slow: the boundary the acceptance names, and the value
    # the panel has to keep out rather than merely miss.
    counted_slow = (expected_slow
                    + (timed_delta(at_most=SLOW_CUTOFF)
                       - timed_delta(at_most=FAST_VALUE)) / QUERY_WINDOW_SECONDS)
    status, value = prometheus_scalar_where(
        project, files, dashboard_query(slow_rate),
        lambda value: within_tolerance(value, expected_slow), at_ns=stamps[-1])
    check("the slow-rate expression of the dashboard counts the observations "
          "strictly above the 0.4 s cutoff",
          within_tolerance(value, expected_slow),
          f"{status} {value} expected {expected_slow}")
    check("and keeps out the observations of exactly 0.4 s: the answer is the "
          "one without them, not the one with them",
          value is not None and value < (expected_slow + counted_slow) / 2,
          f"{value} expected below {(expected_slow + counted_slow) / 2}; with "
          f"the boundary counted it would be {counted_slow}")

    slow_range = expression_of(expressions, "Slow requests in range (> 0.4 s)")
    expected_in_range = timed_strictly_slow_delta()
    status, value = prometheus_scalar_where(
        project, files, dashboard_query(slow_range),
        lambda value: within_tolerance(value, expected_in_range),
        at_ns=stamps[-1])
    check("the increase() panel of the dashboard counts the same slow "
          "observations over the resolved range",
          within_tolerance(value, expected_in_range),
          f"{status} {value} expected {expected_in_range}")

    for fraction, title in ((0.5, "p50"), (0.95, "p95"), (0.99, "p99")):
        expected = timed_quantile(fraction)
        status, value = prometheus_scalar_where(
            project, files, dashboard_query(expression_of(expressions, title)),
            lambda value: within_tolerance(value, expected), at_ns=stamps[-1])
        check(f"the {title} expression of the dashboard interpolates the "
              f"duration the schedule of observations implies",
              within_tolerance(value, expected),
              f"{status} {value} expected {expected}")

    error_rate = expression_of(expressions, "Error rate (5xx)")
    expected_ratio = timed_delta(status=FAILED_STATUS) / timed_delta()
    status, value = prometheus_scalar_where(
        project, files, dashboard_query(error_rate),
        lambda value: within_tolerance(value, expected_ratio), at_ns=stamps[-1])
    check("the error-rate expression of the dashboard divides the 5xx rate by "
          "the total rate and answers the share the schedule implies",
          within_tolerance(value, expected_ratio),
          f"{status} {value} expected {expected_ratio}")
    expected_failed = timed_rate(status=FAILED_STATUS)
    status, value = prometheus_scalar_where(
        project, files,
        dashboard_query(expression_of(expressions, "Request rate and 5xx rate",
                                      1)),
        lambda value: within_tolerance(value, expected_failed), at_ns=stamps[-1])
    check("the 5xx rate it divides by is the failed observations of the "
          "schedule per second", within_tolerance(value, expected_failed),
          f"{status} {value} expected {expected_failed}")

    # The three states a single stream cannot show at once, each asked of the
    # very same expression under its own service name. The premise of each is
    # established with the store first, so that an absent answer below means
    # the expression rather than a missing export.
    for name, expect, exported, why in (
            (NO_ERROR_SERVICE_NAME, 0.0, True,
             "traffic without any 5xx answers an exact zero"),
            (FLAT_SERVICE_NAME, None, True,
             "a total which never grew answers nothing at all, not the zero of "
             "a healthy service"),
            (ABSENT_SERVICE_NAME, None, False,
             "a service which never exported answers nothing at all, not a "
             "fabricated zero")):
        status, seen = prometheus_query_until(
            project, files,
            f'{HTTP_DURATION_METRIC}_count{{service_name="{name}"}}',
            1 if exported else 0, at_ns=stamps[-1])
        status, value = prometheus_scalar_where(
            project, files, dashboard_query(error_rate, service_name=name),
            lambda value: value == expect, at_ns=stamps[-1])
        check(f"the error-rate expression of the dashboard: {why}",
              value == expect and bool(seen) == exported,
              f"{status} value {value!r} expected {expect!r}, {len(seen)} "
              f"series of {name!r} seen")

    # The restart, through the eyes of the panels: the writer which restarted
    # inside the window has to be read as the writer it is, not as one whose
    # traffic stopped growing.
    per_writer = timed_delta(writers=(TIMED_RESET_WRITER,)) / QUERY_WINDOW_SECONDS
    naive = timed_naive_delta(TIMED_RESET_WRITER) / QUERY_WINDOW_SECONDS
    status, reset_rate = prometheus_scalar_where(
        project, files,
        dashboard_query(request_rate, instance_id=TIMED_RESET_WRITER),
        lambda value: within_tolerance(value, per_writer), at_ns=stamps[-1])
    check("the request-rate expression, narrowed to the writer which restarted "
          "mid-window, still counts what it observed before the restart",
          within_tolerance(reset_rate, per_writer) and reset_rate > 2 * naive,
          f"{status} {reset_rate} expected {per_writer}, where last-minus-first "
          f"alone would read {naive}")
    steady = next(writer for writer in TIMED_WRITERS
                  if writer != TIMED_RESET_WRITER)
    status, steady_rate = prometheus_scalar_where(
        project, files, dashboard_query(request_rate, instance_id=steady),
        lambda value: within_tolerance(value, per_writer), at_ns=stamps[-1])
    check("and it reads the same rate as the writer which never restarted, so "
          "the reset neither merged the two streams nor lost one",
          reset_rate is not None and steady_rate is not None
          and abs(reset_rate - steady_rate) <= RATE_TOLERANCE_RATIO * steady_rate,
          f"restarted {reset_rate} against steady {steady_rate}")

    status, rows = prometheus_query_until(
        project, files,
        dashboard_query(expression_of(expressions,
                                      "Slow rate by route (> 0.4 s)")),
        1, at_ns=stamps[-1])
    routes = {row.get("metric", {}).get("http_route") for row in rows} - {None}
    check("the per-route table of the dashboard groups the schedule by the "
          "route dimension it was exported with", routes == {ROUTE},
          f"{status} {sorted(routes)}")


def live_checks(project, keep):
    """Start the two stores of the committed file, export into them, query back."""
    print("\nthe live stores (isolated project, reached over mrmap-internal)")
    scratch = tempfile.TemporaryDirectory(prefix="otlp-storage-smoke-")
    files = [ROOT / BASE, probe_override(scratch.name)]
    started = False
    try:
        print(f"  note  this check owns the project {project!r} and removes it, "
              f"its containers and its volumes when it finishes")
        print("  note  no host port is published for either store; every "
              "request below is issued from the check's own container on "
              "mrmap-internal, which is how Grafana reaches them")
        docker_compose(project, files, "--profile", "observability", "up", "-d",
                       *STORES)
        started = True
        for name, contract in STORES.items():
            ready = wait_until_ready(project, files, name, contract)
            check(f"{name} answers its own health endpoint from inside the "
                  f"network", ready, f"not ready within {READY_TIMEOUT}s")

        # the known fast, slow and failed requests of the acceptance: one
        # successful and one failed histogram per writer, each a single data
        # point under the two bounded dimensions the View of #1779 projects
        # the stream onto.
        exports = [(writer, kind, payload)
                   for writer in ("writer-a", "writer-b")
                   for kind, payload in (
                       ("successful", otlp_metrics_payload(writer)),
                       ("failed", otlp_metrics_payload(
                           writer, status=FAILED_STATUS,
                           fast=FAILED_FAST_OBSERVATIONS,
                           slow=FAILED_SLOW_OBSERVATIONS, beyond=0)))]
        for writer, kind, payload in exports:
            status, body = request(
                project, files, "victoria-metrics",
                STORES["victoria-metrics"]["port"], "POST",
                STORES["victoria-metrics"]["otlp_path"], payload)
            check(f"victoria-metrics accepts a direct OTLP/HTTP export of the "
                  f"ADR-0003 histogram ({kind} requests) from {writer}",
                  status == 200, f"{status} {str(body)[:120]}")

        trace_id = bytes(random.randrange(256) for _ in range(16))
        span_id = bytes(random.randrange(256) for _ in range(8))
        status, body = request(
            project, files, "victoria-traces",
            STORES["victoria-traces"]["port"], "POST",
            STORES["victoria-traces"]["otlp_path"],
            otlp_traces_payload(trace_id, span_id))
        check("victoria-traces accepts a direct OTLP/HTTP trace export",
              status == 200, f"{status} {str(body)[:120]}")

        # the query half: the API Grafana's metrics datasource speaks. Note the
        # `_count` suffix: with `-opentelemetry.usePrometheusNaming` an OTLP
        # histogram becomes the `_bucket`, `_sum` and `_count` series of
        # Prometheus convention, and the bare family name queries nothing. The
        # status dimension arrives as `http_response_status_code` - the same
        # conversion of the dots the metric name went through, and the
        # spelling the #1781 dashboard queries.
        status, series = prometheus_query_until(
            project, files, f"{HTTP_DURATION_METRIC}_count",
            WRITER_COUNT * 2)  # one successful and one failed series per writer
        check("the exported histograms are queryable through the "
              "Prometheus-compatible query API", status == 200 and bool(series),
              f"{status} {str(series)[:160]}")
        writers = {item.get("metric", {}).get("service_instance_id")
                   for item in series} - {None}
        check("the two writers stay two distinct cumulative streams rather "
              "than overwriting one another", len(writers) == WRITER_COUNT,
              sorted(writers))

        def counts_by_status(result, status_value):
            return sorted(
                float(item["value"][1]) for item in result
                if str(item.get("metric", {}).get("__name__", "")).endswith(
                    "_count")
                and item.get("metric", {}).get("http_response_status_code")
                == status_value)

        check(f"each writer's cumulative count is the observations it exported "
              f"({OBSERVATIONS_PER_WRITER} successful, {FAILED_OBSERVATIONS} "
              f"failed), so the pair neither double-counts nor loses one",
              counts_by_status(series, OK_STATUS)
              == [float(OBSERVATIONS_PER_WRITER)] * WRITER_COUNT
              and counts_by_status(series, FAILED_STATUS)
              == [float(FAILED_OBSERVATIONS)] * WRITER_COUNT,
              f"ok {counts_by_status(series, OK_STATUS)} failed "
              f"{counts_by_status(series, FAILED_STATUS)}")
        status, buckets = prometheus_query_until(
            project, files, f"{HTTP_DURATION_METRIC}_bucket",
            WRITER_COUNT * 2 * (len(HTTP_DURATION_BOUNDARIES) + 1))
        boundaries = {item.get("metric", {}).get("le") for item in buckets} - {None}
        check(f"the {SLOW_CUTOFF} s boundary of ADR-0003 is a queryable bucket "
              f"of the exported histogram", "0.4" in boundaries,
              f"status {status}, {len(boundaries)} le values seen")

        def le_at(result, le_value, status_value):
            return sorted(
                float(item["value"][1]) for item in result
                if item.get("metric", {}).get("le") == le_value
                and item.get("metric", {}).get("http_response_status_code")
                == status_value)

        check("the count at le=0.4 is the observations at or below the cutoff, "
              "per writer and per status",
              le_at(buckets, str(SLOW_CUTOFF), OK_STATUS)
              == [float(FAST_OBSERVATIONS)] * WRITER_COUNT
              and le_at(buckets, str(SLOW_CUTOFF), FAILED_STATUS)
              == [float(FAILED_FAST_OBSERVATIONS)] * WRITER_COUNT,
              f"ok {le_at(buckets, str(SLOW_CUTOFF), OK_STATUS)} failed "
              f"{le_at(buckets, str(SLOW_CUTOFF), FAILED_STATUS)}")

        # the two label spellings the #1781 dashboard depends on, established on
        # the instantaneous cumulative series: strictly above the cutoff is the
        # total count minus the cumulative le=0.4 bucket, and the failed requests
        # are the count under the 5xx spelling of the ingested status label. What
        # the dashboard actually queries - rate() and increase() over a window -
        # is the timed phase which follows; these two say only that the series it
        # names exist, carry the labels it selects, and hold what was exported.
        slow_query = (f"sum({HTTP_DURATION_METRIC}_count) - "
                      f"sum({HTTP_DURATION_METRIC}_bucket"
                      f"{{le=\"{SLOW_CUTOFF}\"}})")
        expected_slow = expected_strictly_slow()
        status, value = prometheus_scalar_until(project, files, slow_query,
                                                expected_slow)
        check("the subtraction the slow panels of #1781 are built from - total "
              "count minus the cumulative le=0.4 bucket - holds on the "
              "ingested series, exactly the observations above the cutoff",
              value == expected_slow,
              f"{status} {value} expected {expected_slow}")
        error_query = (f"sum({HTTP_DURATION_METRIC}_count"
                       f"{{http_response_status_code=~\"5..\"}})")
        expected_failed = expected_failed_total()
        status, value = prometheus_scalar_until(project, files, error_query,
                                                expected_failed)
        check("the 5xx selector the error panels of #1781 use finds the failed "
              "requests by the spelling the ingested status label arrives in",
              value == expected_failed,
              f"{status} {value} expected {expected_failed}")

        # the reset half of the cumulative contract: one writer restarts - a
        # fresh era whose count is below its last point - and the stream has
        # to survive it: same series identity, the new count as the latest
        # value, still exactly two writers, and the subtraction of the slow
        # panels still evaluating. Whether the rollups of those panels *ride
        # over* such a reset is not decided here - a cumulative sum says nothing
        # about it - but in the timed phase, which runs their rate() and
        # increase() itself.
        status, body = request(
            project, files, "victoria-metrics",
            STORES["victoria-metrics"]["port"], "POST",
            STORES["victoria-metrics"]["otlp_path"],
            otlp_metrics_payload("writer-a", fast=RESET_OBSERVATIONS,
                                 slow=0, beyond=0))
        check("victoria-metrics accepts a restart of one writer as a new "
              "cumulative era of the same series", status == 200,
              f"{status} {str(body)[:120]}")
        status, value = prometheus_scalar_until(
            project, files,
            f'{HTTP_DURATION_METRIC}_count{{service_instance_id="writer-a",'
            f'http_response_status_code="{OK_STATUS}"}}',
            float(RESET_OBSERVATIONS))
        check("the restarted writer's series keeps its identity and answers "
              "with the post-reset count rather than the pre-reset one",
              value == float(RESET_OBSERVATIONS), f"{status} {value}")
        status, after = prometheus_query(project, files,
                                         f"{HTTP_DURATION_METRIC}_count")
        writers_after = {item.get("metric", {}).get("service_instance_id")
                         for item in after} - {None}
        check("the restart neither merged the two cumulative writers nor "
              "invented a third", writers_after == writers,
              sorted(writers_after))
        expected_after = expected_strictly_slow(reset=True)
        status, value = prometheus_scalar_until(project, files, slow_query,
                                                expected_after)
        check("the subtraction the slow panels are built from still evaluates "
              "after the reset; whether their rollups ride over it is the timed "
              "phase which follows",
              value == expected_after,
              f"{status} {value} expected {expected_after}")

        timed_dashboard_checks(project, files)

        # and the two query APIs of the trace store
        status, reply = get_json(project, files, "victoria-traces",
                                 STORES["victoria-traces"]["port"],
                                 "/select/tempo/api/echo")
        check("victoria-traces answers the Tempo query API Grafana speaks",
              status == 200, f"{status} {str(reply)[:120]}")
        status, reply = get_json(project, files, "victoria-traces",
                                 STORES["victoria-traces"]["port"],
                                 "/select/jaeger/api/services")
        found = (reply or {}).get("data") if isinstance(reply, dict) else None
        check("the exported service is searchable through the Jaeger query API",
              status == 200 and SERVICE_NAME in (found or []),
              f"{status} {str(reply)[:160]}")
        # The trace is fetched by id rather than searched: on the pinned
        # VictoriaTraces the Tempo *search* route answers 200 but returns no
        # hits for a span the same store happily serves by id and through the
        # Jaeger search, so by-id is the assertion which proves the export is
        # retrievable. See LIMITATIONS for what that means for Explore.
        status, reply = get_json(project, files, "victoria-traces",
                                 STORES["victoria-traces"]["port"],
                                 f"/select/tempo/api/traces/{trace_id.hex()}")
        spans = json.dumps(reply or "")
        check("the exported trace comes back through the Tempo API by its id, "
              "which is the request Grafana makes when a span is opened",
              status == 200 and SERVICE_NAME in spans
              and "GET /api/v1/resources" in spans,
              f"{status} {spans[:120]}")
        status, reply = get_json(project, files, "victoria-traces",
                                 STORES["victoria-traces"]["port"],
                                 "/select/jaeger/api/traces",
                                 {"service": SERVICE_NAME, "limit": "20"})
        found = (reply or {}).get("data") if isinstance(reply, dict) else None
        check("the exported trace is retrievable through the Jaeger trace "
              "query API", status == 200 and bool(found),
              f"{status} {str(reply)[:160]}")

        measure("otlp metric exports accepted", len(exports) + 1, "exports",
                "successful and failed per writer, plus the restart of one; "
                "each 200 with an OTLP reply body")
        measure("histogram boundaries stored", len(boundaries), "le buckets",
                "the explicit boundaries of ADR-0003, queried back")
        measure("observations per cumulative writer", OBSERVATIONS_PER_WRITER,
                "count", f"{FAST_OBSERVATIONS} below and {SLOW_OBSERVATIONS} "
                         f"above the {SLOW_CUTOFF} s cutoff, plus "
                         f"{FAILED_OBSERVATIONS} failed per writer")
        measure("cumulative writers distinguished", len(writers), "series",
                "two service.instance.id writers of one stream")
        measure("strictly-slow observations (total minus le=0.4)",
                expected_slow, "count",
                "the slow-request query of #1781 against the known export")
        measure("failed observations (5xx)", expected_failed, "count",
                "the error-rate query of #1781 against the known export")
        measure("cumulative reset survived", 1, "restart",
                "one writer restarted below its last count; the series, the "
                "writer pair and the dashboard's slow query survived")

        print("\nunavailable mode")
        docker_compose(project, files, "--profile", "observability", "stop",
                       *STORES)
        for name, contract in STORES.items():
            status, _ = get_json(project, files, name, contract["port"], "/health")
            check(f"{name} is really unreachable once stopped", status is None,
                  f"still answered {status}")
        services = docker_compose(project, files, "config", "--services").split()
        check("the deployment still resolves with both stores stopped - the "
              "unavailable mode", "backend" in services and len(services) > 5,
              len(services))
    finally:
        if started and not keep:
            try:
                docker_compose(project, files, "--profile", "observability",
                               "down", "-v", "--remove-orphans")
            except HarnessError as error:
                print(f"  note  cleanup of {project!r} needs a hand: {error}",
                      file=sys.stderr)
        scratch.cleanup()


LIMITATIONS = [
    "the application-side behaviour of an exporter against a stopped, slow or "
    "rejecting store belongs to #1779 and #1780; what this check proves is that "
    "no service of the deployment depends on the pair, which is the startup "
    "half of the same rule",
    "the byte bound of the default mode is each store's own free-space guard "
    "plus its retention window, not a filesystem quota: a quota needs a "
    "quota-enabled filesystem and the quota tools, which an operator opts into",
    "on the pinned victoria-traces, /select/tempo/api/search answers 200 with "
    "an empty result for spans the same store serves by id and through the "
    "Jaeger API, and /select/tempo/api/traceql/search is not implemented at "
    "all; the check therefore proves retrievability by id and by service "
    "rather than the search box, and whoever reviews the tier should confirm "
    "which search mode the provisioned tempo datasource ends up using",
    "Grafana's own render of the two provisioned datasources and of the #1781 "
    "dashboard is not automated here; the check pins the plugin versions, "
    "asserts the datasource definitions, the store APIs behind them and the "
    "dashboard's own queries against the store, and a reviewer with the tier "
    "up should open the dashboard and Explore once per datasource",
    "the reset check proves the store's half of a worker restart - a fresh "
    "cumulative era continues the series and the dashboard's counter-aware "
    "queries keep evaluating; that the application begins such an era after "
    "its own restart is the SDK's cumulative contract of #1779 and the "
    "outage half of #1780",
    "the OTLP payload is written against the published wire format rather than "
    "through the OpenTelemetry SDK on purpose: the question is what the store "
    "accepts, and #1779 owns the SDK pins",
    "the live half starts the stores of the committed file, not the whole "
    "stack: an end-to-end run with a real instrumented application is #1779 "
    "and the matched measurement is #1777/#1780",
    "requests go through the busybox client of a container of this check's own "
    "on mrmap-internal rather than a socket from this host, because the "
    "deployment publishes no port for either store; that also means the check "
    "works against a remote or rootless Docker host, and what it cannot see is "
    "a client outside the network being refused - which the offline port check "
    "asserts instead",
]


def git_revision():
    """The SHA the evidence belongs to - #1775 asks every measurement to name it."""
    try:
        process = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                                 text=True, cwd=ROOT)  # nosec B603
    except FileNotFoundError:
        return "unknown (no git on this host)"
    return process.stdout.strip() if process.returncode == 0 else "unknown"


def write_evidence(path, live):
    payload = {
        "issues": [1778, 1781],
        "adr": "docs/architecture/decisions/ADR-0003-low-overhead-observability.md",
        "revision": git_revision(),
        "live": bool(live),
        "commands": ["python3 scripts/otlp_storage_smoke.py"]
        + (["flock -x /tmp/mrmap-test.lock -c "
            "'python3 scripts/otlp_storage_smoke.py --live'"] if live else []),
        "stores": {name: contract["image"] for name, contract in STORES.items()},
        "checks": RESULTS,
        "measurements": MEASUREMENTS,
        "limitations": LIMITATIONS,
    }
    Path(path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"\nwrote {path}")


def main():
    parser = argparse.ArgumentParser(
        description="Verify the optional VictoriaMetrics and VictoriaTraces "
                    "storage of #1778 against ADR-0003.")
    parser.add_argument("--live", action="store_true",
                        help="start the two stores in an isolated Compose "
                             "project, export OTLP into them and query them back")
    parser.add_argument("--project-name", default=None,
                        help="Compose project name for --live (default: a "
                             "generated one this check owns and removes)")
    parser.add_argument("--keep", action="store_true",
                        help="leave the --live project running afterwards")
    parser.add_argument("--json", metavar="PATH", default=None,
                        help="write results, measurements and limitations to "
                             "PATH as JSON (the evidence file of the issue)")
    arguments = parser.parse_args()

    if not (ROOT / BASE).is_file():
        print(f"harness: {BASE} not found - run this from a mrmap checkout",
              file=sys.stderr)
        return 2
    for name in STORES:
        if name not in profiles.CEILINGS:
            print(f"harness: {name} carries no ceiling band in "
                  f"compose_profiles_smoke.CEILINGS", file=sys.stderr)
            return 2

    try:
        offline_checks()
        if arguments.live:
            project = arguments.project_name or (
                "mrmap-otlp-smoke-%d-%d" % (os.getpid(), random.randrange(1000, 9999)))
            if not project.startswith("mrmap-otlp-smoke-") and not arguments.project_name:
                print("harness: the generated project name must be this check's own",
                      file=sys.stderr)
                return 2
            live_checks(project, arguments.keep)
    except HarnessError as error:
        print(f"harness: {error}", file=sys.stderr)
        return 2

    if arguments.json:
        write_evidence(arguments.json, arguments.live)

    failed = [item for item in RESULTS if not item["ok"]]
    print(f"\n{len(RESULTS) - len(failed)} of {len(RESULTS)} check(s) passed"
          + ("" if arguments.live else " (offline half; --live adds the stores)"))
    for item in failed:
        print(f"FAIL  {item['name']}\n      {item['detail']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
