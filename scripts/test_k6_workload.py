#!/usr/bin/env python3
"""Offline checks for the k6 performance workload (issue #1881).

Validates `tests/performance/k6/` without a MrMap stack and without
network beyond loopback: the module import allowlist (stock k6 only), the
sanitized tag surface, the fail-closed target guard, the deterministic
weighted plan, the ticket-first websocket handshake and the summary
shape are exercised statically; against `tests/performance/stubs/
test_deployment.py` live k6 runs must go green on the happy paths and
red (non-zero exit) on a bad assertion, a missing fixture, an empty run,
a missing identity seed and a refused websocket handshake.

The k6 live cases skip (loudly) when the `k6` binary is absent; the
static cases always run. Run from the repository root:
`python3 scripts/test_k6_workload.py`. Exit 0 when every executed check
passes, 1 with the failed ones listed.
"""

import base64
import http.client
import json
import os
import re
import shutil
import socket
import subprocess  # nosec B404 - the checks call the k6 CLI, stub and git
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
PERF = ROOT / "tests" / "performance"
K6_DIR = PERF / "k6"
STUB = PERF / "stubs" / "test_deployment.py"
README = PERF / "README.md"

WORKLOAD_FILES = [
    K6_DIR / "mrmap_readonly.js",
    K6_DIR / "web_tier_parity.js",
    K6_DIR / "lib" / "target.js",
    K6_DIR / "lib" / "auth.js",
    K6_DIR / "lib" / "journeys.js",
]

K6 = shutil.which("k6")
PINNED_K6_VERSION = "2.4.0"

# what stock k6 offers the workload: core modules plus the official ws,
# metrics and encoding packages - nothing else may be imported
ALLOWED_IMPORTS = {
    "k6",
    "k6/http",
    "k6/ws",
    "k6/metrics",
    "k6/encoding",
}
ALLOWED_LOCAL = re.compile(r"^\.\.?/[\w/.\-]+\.js$")
FORBIDDEN_PATTERNS = {
    "remote js import": re.compile(r"from ['\"]https?://"),
    "npm module import": re.compile(r"from ['\"](?!k6|\.)[^'\"]+['\"]"),
    "commonjs require": re.compile(r"\brequire\\?\s*\("),
    "xk6 extension": re.compile(r"xk6", re.IGNORECASE),
    "k6 browser": re.compile(r"k6/(experimental/)?browser"),
    "k6 cloud": re.compile(r"k6/cloud|k6-cloud", re.IGNORECASE),
    "removed k6 reporting module": re.compile(r"k6/reporting"),
    "own html report": re.compile(r"\.html['\"]|writeTextFile", re.IGNORECASE),
}

RESULTS = []
SKIPS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def skip(name, reason):
    SKIPS.append((name, reason))


def read(path):
    return path.read_text(encoding="utf-8")


# ------------------------------------------------------------------ static


def test_files_exist():
    for path in [README, STUB] + WORKLOAD_FILES:
        check("k6 file exists: %s" % path.relative_to(ROOT), path.is_file())


def test_stock_k6_imports_only():
    for path in WORKLOAD_FILES:
        if not path.is_file():
            continue
        source = read(path)
        problems = []
        for target in re.findall(r"(?:import|export)[^;]*?from\s+['\"]([^'\"]+)['\"]", source):
            if target in ALLOWED_IMPORTS or ALLOWED_LOCAL.match(target):
                continue
            problems.append(target)
        check("k6 stock imports only: %s" % path.name, not problems, str(problems))
        for label, pattern in FORBIDDEN_PATTERNS.items():
            match = pattern.search(source)
            check(
                "k6 no %s: %s" % (label, path.name),
                match is None,
                match.group(0) if match else "",
            )


def test_sanitized_tags():
    for name in ("mrmap_readonly.js", "web_tier_parity.js"):
        source = read(K6_DIR / name)
        match = re.search(r"systemTags:\s*\[([^\]]*)\]", source)
        check("k6 systemTags set: %s" % name, match is not None)
        if not match:
            continue
        tags = set(re.findall(r"['\"](\w[\w\-.]*)['\"]", match.group(1)))
        check(
            "k6 systemTags allowlist: %s" % name,
            tags == {"proto", "status", "scenario", "group", "check", "method"},
            str(sorted(tags)),
        )
        leaked = tags & {"url", "name", "error", "error_code", "tls_version"}
        check("k6 no url/error/name tags: %s" % name, not leaked, str(sorted(leaked)))


def test_thresholds_are_behavioral_not_latency():
    for name in ("mrmap_readonly.js", "web_tier_parity.js"):
        source = read(K6_DIR / name)
        check(
            "k6 checks threshold: %s" % name,
            re.search(r"[\"']?checks[\"']?\s*:\s*\[\s*['\"]rate==1\.0['\"]", source)
            is not None,
        )
        check(
            "k6 http_req_failed threshold: %s" % name,
            "'http_req_failed': ['rate==0']" in source,
        )
        check("k6 count guards present: %s" % name, "count>=" in source)
        check(
            "k6 no latency gate: %s" % name,
            "http_req_duration" not in source,
            "latency metrics must be reported, never judged",
        )


def test_ticket_first_ws_flow():
    auth = read(K6_DIR / "lib" / "auth.js")
    parity = read(K6_DIR / "web_tier_parity.js")
    check("k6 ticket url is default", "ws/default/?ticket=${ticket}" in auth)
    check(
        "k6 token url only as named dev fallback",
        re.search(r"wsLegacySocketUrl[\s\S]{0,200}\?token=\$\{token\}", auth)
        is not None,
    )
    check("k6 parity mints tickets", "mintWsTicket(" in parity)
    check("k6 parity uses k6/ws", "from 'k6/ws'" in parity)
    check(
        "k6 parity checks the 101 handshake",
        "websocket answered 101" in parity,
    )
    check(
        "k6 token never in a ws url of the default flow",
        not any(
            "?token=" in line
            for line in parity.splitlines()
            if not line.strip().startswith(("*", "//"))
        ),
    )


def _raw_handshake(port, path, headers):
    """Bare HTTP/1.1 upgrade request with exactly these headers, bypassing
    any ws client so a handshake missing its Origin can be tested at all."""
    key = base64.b64encode(os.urandom(16)).decode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest("GET", path)
        conn.putheader("Upgrade", "websocket")
        conn.putheader("Connection", "Upgrade")
        conn.putheader("Sec-WebSocket-Key", key)
        conn.putheader("Sec-WebSocket-Version", "13")
        for name, value in headers.items():
            conn.putheader(name, value)
        conn.endheaders()
        response = conn.getresponse()
        status = response.status
        if status != 101:  # a 101 keeps the socket, there is no body to drain
            response.read()
        return status
    except OSError as exc:
        return "error: %s" % exc
    finally:
        conn.close()


def _stub_login(port, user, password):
    """One knox style token of the stub, the same call the workload makes."""
    basic = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "POST", "/api/auth/login", headers={"Authorization": "Basic " + basic}
        )
        response = conn.getresponse()
        return json.loads(response.read().decode() or "{}").get("token", "")
    except OSError:
        return ""
    finally:
        conn.close()


def test_stub_refuses_foreign_ws_origin():
    """The harness decision of #1881: the stub judges the handshake like the
    AllowedHostsOriginValidator of MrMap/asgi.py does, so a workload that
    stopped sending Origin cannot go green against it. The credential is a
    valid token here - only the Origin may decide the outcome."""
    stub = Stub("bench1:pw1", ws_mode="token")
    try:
        token = _stub_login(stub.port, "bench1", "pw1")
        check("stub mints a token for the handshake probe", bool(token))
        if not token:  # without a credential no handshake verdict means anything
            return
        path = "/ws/default/?token=%s" % token
        same_host = {"Origin": "http://127.0.0.1:%d" % stub.port}
        check(
            "stub accepts the matching ws Origin",
            _raw_handshake(stub.port, path, same_host) == 101,
        )
        check(
            "stub refuses a ws handshake without Origin",
            _raw_handshake(stub.port, path, {}) == 403,
        )
        check(
            "stub refuses a foreign ws Origin",
            _raw_handshake(stub.port, path, {"Origin": "http://evil.example"}) == 403,
        )
    finally:
        stub.close()


def test_k6_sends_the_ws_origin_header():
    """The AllowedHostsOriginValidator of MrMap/asgi.py judges the Origin
    header of the handshake - the legacy generator sends it, k6 must too."""
    parity = read(K6_DIR / "web_tier_parity.js")
    check(
        "k6 parity sends Origin on the ws handshake",
        re.search(r"ws\.connect\([\s\S]{0,600}Origin:\s*WS_ORIGIN", parity)
        is not None,
    )
    target = read(K6_DIR / "lib" / "target.js")
    check(
        "k6 ws origin comes from one validated source",
        "export const WS_ORIGIN" in target and "MRMAP_WS_ORIGIN" in target,
    )
    stub = Stub("bench1:pw1")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            export = Path(tmp) / "foreign-origin.json"
            rc, _, err = run_k6(
                K6_DIR / "web_tier_parity.js",
                base_env(
                    stub.base_url,
                    MRMAP_IDENTITIES="bench1:pw1",
                    **MINI_PARITY_ENV,
                    MRMAP_WS_ORIGIN="http://evil.example",
                ),
                export=export,
            )
            # the same run is green with the default origin, so the refusal
            # can only come from the header - and it has to show up where the
            # sockets are judged, not just in some unrelated red
            check(
                "k6 parity is red when the origin is foreign",
                rc not in (0, None),
                "rc=%s" % rc,
            )
            thresholds, summary = thresholds_of(export)
            check(
                "k6 parity fails the handshake check of every socket on a "
                "foreign origin",
                thresholds.get("checks", {}).get("rate==1.0") is True
                and summary["metrics"]["checks"].get("fails", 0)
                >= int(MINI_PARITY_ENV["MRMAP_WS_COUNT"]),
                json.dumps(summary["metrics"].get("checks", {})),
            )
    finally:
        stub.close()
    stub = Stub("bench1:pw1")
    try:
        rc, _, err = run_k6(
            K6_DIR / "web_tier_parity.js",
            base_env(
                stub.base_url,
                MRMAP_IDENTITIES="bench1:pw1",
                **MINI_PARITY_ENV,
                MRMAP_WS_ORIGIN="evil.example",
            ),
        )
        check(
            "k6 refuses a malformed MRMAP_WS_ORIGIN",
            rc not in (0, None) and "MRMAP_WS_ORIGIN" in err,
            "rc=%s" % rc,
        )
    finally:
        stub.close()


def test_readme_pins_and_documents():
    text = read(README)
    check("k6 readme pins exact version", "v%s" % PINNED_K6_VERSION in text)
    check("k6 readme pins image tag", "grafana/k6:%s" % PINNED_K6_VERSION in text)
    check("k6 readme states the license", "AGPL" in text)
    check("k6 readme documents the native dashboard", "K6_WEB_DASHBOARD" in text)
    check("k6 readme names the summary export", "--summary-export" in text)
    check("k6 readme names the #1694 fixture blocker", "#1694" in text)
    check("k6 readme defers CI wiring to #1698", "#1698" in text)
    check("k6 readme keeps the legacy generator", "http_process_bench" in text)
    for command_env in (
        "MRMAP_TEST_DEPLOYMENT",
        "MRMAP_BASE_URL",
        "MRMAP_IDENTITIES_FILE",
        "MRMAP_SCENARIO",
    ):
        check("k6 readme documents %s" % command_env, command_env in text)


LEGACY_GENERATOR = "scripts/http_process_bench.py"
# everything whose removal would break the #1617 baseline before the parity
# measurement of #1881 is documented as done
PARITY_PROTECTED = (
    LEGACY_GENERATOR,
    "scripts/test_http_process_bench.py",
    "scripts/task_perf_bench.py",
    "scripts/stack_memory_profile",
    "docs/source/development/http-process-profiles.rst",
    "docs/source/administration/low-memory-operator-runbook.rst",
    "backend/notify/",
    ".github/",
)


def _git(repo, *argv):
    return subprocess.run(  # nosec B603 - fixed argv, repo history only
        ["git"] + list(argv),
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def legacy_generator_changed_since_base(repo=ROOT):
    """Paths of parity protected files changed against the merge base, plus a
    description of the base that was used.

    The answer is only meaningful with a base: `git status` alone cannot give
    it, because a fresh CI checkout has the whole branch committed and is
    therefore always clean (issue #1881 review). Without any revision to
    compare against the report says so instead of claiming "unchanged".
    """
    for base in ("origin/develop", "develop"):
        try:
            _git(repo, "rev-parse", "--verify", "--quiet", base + "^{commit}")
            # a shallow checkout can resolve the ref but have no merge base,
            # which fails the diff itself - that is the same "no base" case
            listing = _git(repo, "diff", "--name-only", "%s...HEAD" % base)
        except subprocess.CalledProcessError:
            continue
        return _protected(listing), base
    try:
        listing = _git(repo, "diff", "--name-only", "HEAD~1", "HEAD")
    except subprocess.CalledProcessError:
        return [], "unknown (neither develop nor a parent commit is available)"
    return _protected(listing), "HEAD~1"


def _protected(listing):
    return [
        path for path in listing.splitlines() if path.startswith(PARITY_PROTECTED)
    ]


def test_legacy_generator_untouched_until_parity():
    # removal is only allowed after the documented parity measurement, so
    # every legacy artifact and consumer must still be in place
    for relative in (
        "scripts/http_process_bench.py",
        "scripts/test_http_process_bench.py",
        "scripts/task_perf_bench.py",
    ):
        check("k6 keeps legacy: %s" % relative, (ROOT / relative).exists())
    low_memory = read(ROOT / "scripts" / "low_memory_deployment.json")
    check(
        "k6 keeps the low-memory web_bench consumer",
        "http_process_bench" in low_memory,
    )
    changed, base_desc = legacy_generator_changed_since_base()
    check(
        "k6 touched no protected file since %s" % base_desc,
        not changed,
        str(changed),
    )
    if base_desc.startswith("unknown"):
        skip(
            "k6 protected files against a base revision",
            "%s - only the working tree check could run" % base_desc,
        )
    modified = subprocess.run(  # nosec B603 - fixed argv, repo status only
        ["git", "status", "--porcelain"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    touched = [
        line[3:]
        for line in modified.splitlines()
        if line[:2].strip() and not line.startswith("??")
    ]
    broken = [path for path in touched if path.startswith(PARITY_PROTECTED)]
    check("k6 touched no protected file in the working tree", not broken, str(broken))


# ------------------------------------------------------------------ live k6


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Stub:
    """One loopback stub deployment as a subprocess."""

    def __init__(self, users, missing=(), ws_mode="ticket"):
        self.port = free_port()
        argv = [
            sys.executable,
            str(STUB),
            "--port",
            str(self.port),
            "--users",
            users,
            "--ws-mode",
            ws_mode,
        ]
        for fragment in missing:
            argv += ["--missing", fragment]
        self.process = subprocess.Popen(  # nosec B603 - fixed argv, our stub
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), 0.2):
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("stub did not come up on port %d" % self.port)

    @property
    def base_url(self):
        return "http://127.0.0.1:%d" % self.port

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()


def run_k6(script, env_extra, export=None, cwd=None, timeout=120):
    """Invoke the pinned k6 with a minimal sanitized environment."""
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "/tmp")}
    env.update(env_extra)
    argv = [K6, "run", "--quiet"]
    if export:
        argv += ["--summary-export", str(export)]
    argv += [str(script)]
    try:
        proc = subprocess.run(  # nosec B603 - fixed argv, the k6 CLI
            argv,
            env=env,
            cwd=str(cwd or ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None, "", "k6 run timed out"
    return proc.returncode, proc.stdout, proc.stderr


def base_env(base_url, **extra):
    env = {
        "MRMAP_TEST_DEPLOYMENT": "true",
        "MRMAP_BASE_URL": base_url,
        "MRMAP_LOGIN_SPACING": "0.01",
    }
    env.update(extra)
    return env


def thresholds_of(export_path):
    """{metric: {expr: crossed}} from a --summary-export document."""
    summary = json.loads(Path(export_path).read_text(encoding="utf-8"))
    return {
        name: entry["thresholds"]
        for name, entry in summary.get("metrics", {}).items()
        if "thresholds" in entry
    }, summary


def metric_value(summary, name):
    """The value bag of a metric, in either summary-export format."""
    entry = summary["metrics"][name]
    return entry["values"] if "values" in entry else entry


def k6_available():
    if not K6:
        return False
    probe = subprocess.run(  # nosec B603 - version probe of the k6 CLI
        [K6, "version"], capture_output=True, text=True, timeout=30, check=False
    )
    return probe.returncode == 0


def write_probe(name, source):
    """A probe script inside the workload dir so relative imports work."""
    path = K6_DIR / (".tmp_probe_%s.js" % name)
    path.write_text(source, encoding="utf-8")
    return path


def test_target_guard():
    probe = write_probe(
        "guard",
        """
import { httpUrl } from './lib/target.js';
export const options = {
  scenarios: { p: { executor: 'per-vu-iterations', vus: 1, iterations: 1, exec: 'go' } },
  thresholds: { 'iterations': ['count>=1'] },
};
export function go() { console.log('GUARD:' + httpUrl('/x')); }
""",
    )
    try:
        rc, _, err = run_k6(probe, {"MRMAP_BASE_URL": "http://127.0.0.1:1"})
        check(
            "k6 guard refuses an unmarked deployment",
            rc not in (0, None) and "test deployment" in err,
            "rc=%s" % rc,
        )
        rc, _, err = run_k6(
            probe,
            {"MRMAP_TEST_DEPLOYMENT": "true", "MRMAP_BASE_URL": "http://a:b@127.0.0.1:1"},
        )
        check(
            "k6 guard refuses credentials in the url",
            rc not in (0, None) and "credentials" in err,
            "rc=%s" % rc,
        )
        rc, _, err = run_k6(
            probe, {"MRMAP_TEST_DEPLOYMENT": "true", "MRMAP_BASE_URL": "http://8.8.8.8"}
        )
        check(
            "k6 guard refuses a public host without the second affirmation",
            rc not in (0, None) and "private" in err,
            "rc=%s" % rc,
        )
        rc, _, err = run_k6(
            probe,
            {
                "MRMAP_TEST_DEPLOYMENT": "true",
                "MRMAP_ALLOW_REMOTE_TARGET": "true",
                "MRMAP_BASE_URL": "https://test.example",
            },
        )
        check(
            "k6 guard accepts an affirmed remote https target",
            rc == 0 and "GUARD:https://test.example/x" in err,
            "rc=%s %s" % (rc, err[-300:]),
        )
    finally:
        probe.unlink(missing_ok=True)


def test_plan_and_identities():
    probe = write_probe(
        "plan",
        """
import { b64encode } from 'k6/encoding';
import { buildPlan } from './lib/journeys.js';
import { configuredIdentities } from './lib/auth.js';
export const options = {
  scenarios: { p: { executor: 'per-vu-iterations', vus: 1, iterations: 1, exec: 'go' } },
  thresholds: { 'iterations': ['count>=1'] },
};
export function setup() {
  // the probes validate in setup(): a fail() there always kills the run
  const plan = buildPlan('keywords:3,wms:2,harvesting-jobs:1', undefined);
  console.log('PLAN:' + b64encode(JSON.stringify(plan.map((e) => e.label))));
  console.log('IDS:' + b64encode(JSON.stringify(configuredIdentities().map((i) => i.username))));
  return {};
}
export function go() {}
""",
    )
    try:
        identities = ROOT / ".tmp_k6_identities.json"
        identities.write_text(
            json.dumps(
                [{"username": "seed%d" % n, "password": "pw%d" % n} for n in (1, 2)]
            ),
            encoding="utf-8",
        )
        try:
            rc, _, err = run_k6(
                probe,
                {
                    "MRMAP_TEST_DEPLOYMENT": "true",
                    "MRMAP_BASE_URL": "http://127.0.0.1:1",
                    "MRMAP_IDENTITIES": "inline1:pw,inline2:pw",
                    "MRMAP_IDENTITIES_FILE": str(identities),
                },
                cwd=ROOT,
            )
        finally:
            identities.unlink(missing_ok=True)
        expected = ["keywords", "keywords", "keywords", "wms", "wms", "harvesting-jobs"]
        match = re.search(r"PLAN:([A-Za-z0-9+/=]+)", err)
        plan = (
            json.loads(base64.b64decode(match.group(1)))
            if match
            else None
        )
        check(
            "k6 weighted plan expands like the legacy PATH*WEIGHT",
            plan == expected,
            match.group(1) if match else err[-300:],
        )
        match = re.search(r"IDS:([A-Za-z0-9+/=]+)", err)
        ids = json.loads(base64.b64decode(match.group(1))) if match else None
        check(
            "k6 identities merge inline and file seeds",
            ids == ["inline1", "inline2", "seed1", "seed2"],
            str(ids) if ids else err[-300:],
        )
    finally:
        probe.unlink(missing_ok=True)
    probe = write_probe(
        "badplan",
        """
import { buildPlan } from './lib/journeys.js';
export const options = {
  scenarios: { p: { executor: 'per-vu-iterations', vus: 1, iterations: 1, exec: 'go' } },
  thresholds: { 'iterations': ['count>=1'] },
};
export function setup() { buildPlan('bogus:1', undefined); return {}; }
export function go() {}
""",
    )
    try:
        rc, _, err = run_k6(
            probe,
            {"MRMAP_TEST_DEPLOYMENT": "true", "MRMAP_BASE_URL": "http://127.0.0.1:1"},
        )
        check(
            "k6 plan fails closed on an unknown label",
            rc not in (0, None) and "unknown journey label" in err,
            "rc=%s" % rc,
        )
    finally:
        probe.unlink(missing_ok=True)


def test_smoke_green_and_counters():
    stub = Stub("bench1:pw1")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            export = Path(tmp) / "smoke.json"
            rc, _, err = run_k6(
                K6_DIR / "mrmap_readonly.js",
                base_env(stub.base_url, MRMAP_SCENARIO="smoke"),
                export=export,
            )
            check("k6 smoke run is green", rc == 0, "rc=%s %s" % (rc, err[-400:]))
            if rc == 0:
                thresholds, summary = thresholds_of(export)
                check(
                    "k6 smoke passed every threshold",
                    all(not crossed for by_metric in thresholds.values() for crossed in by_metric.values()),
                    json.dumps(thresholds),
                )
                requests = metric_value(summary, "mrmap_journey_requests")
                check(
                    "k6 smoke measured the full plan (preflight uncounted)",
                    requests["count"] == 5,
                    str(requests),
                )
    finally:
        stub.close()


def test_fixed_green_verifiable_count():
    stub = Stub(",".join("bench%02d:pw%02d" % (n, n) for n in range(1, 5)))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            export = Path(tmp) / "fixed.json"
            rc, _, err = run_k6(
                K6_DIR / "mrmap_readonly.js",
                base_env(
                    stub.base_url,
                    MRMAP_SCENARIO="fixed",
                    MRMAP_IDENTITIES=",".join(
                        "bench%02d:pw%02d" % (n, n) for n in range(1, 5)
                    ),
                    MRMAP_FIXED_VUS="4",
                    MRMAP_FIXED_ITERATIONS="3",
                ),
                export=export,
            )
            check("k6 fixed run is green", rc == 0, "rc=%s %s" % (rc, err[-400:]))
            if rc == 0:
                _, summary = thresholds_of(export)
                iterations = metric_value(summary, "iterations{scenario:fixed}")
                check(
                    "k6 fixed answered exactly VUs x iterations",
                    iterations["count"] == 12,
                    str(iterations),
                )
                requests = metric_value(summary, "mrmap_journey_requests")
                check(
                    "k6 fixed journey count matches",
                    requests["count"] == 12,
                    str(requests),
                )
    finally:
        stub.close()


def test_fixed_demands_the_seeded_identity_seed():
    stub = Stub("user1:pw,user2:pw")
    try:
        rc, _, err = run_k6(
            K6_DIR / "mrmap_readonly.js",
            base_env(
                stub.base_url,
                MRMAP_SCENARIO="fixed",
                MRMAP_IDENTITIES="user1:pw,user2:pw",
            ),
        )
        check(
            "k6 fixed fails closed below 20 identities",
            rc not in (0, None) and "20" in err and "#1694" in err,
            "rc=%s %s" % (rc, err[-400:]),
        )
    finally:
        stub.close()


def test_missing_fixture_fails_closed():
    stub = Stub("bench1:pw1", missing=["wms"])
    try:
        rc, _, err = run_k6(
            K6_DIR / "mrmap_readonly.js",
            base_env(stub.base_url, MRMAP_SCENARIO="smoke"),
        )
        check(
            "k6 refuses to load a stack with a missing fixture",
            rc not in (0, None) and "preflight" in err,
            "rc=%s %s" % (rc, err[-300:]),
        )
    finally:
        stub.close()


def test_bad_assertion_turns_the_run_red():
    stub = Stub("bench1:pw1")
    probe = write_probe(
        "badassert",
        """
import { check } from 'k6';
import { requestJourney, ENDPOINTS } from './lib/journeys.js';
export const options = {
  scenarios: { p: { executor: 'per-vu-iterations', vus: 1, iterations: 1, exec: 'go' } },
  thresholds: { 'checks': ['rate==1.0'], 'http_reqs': ['count>=1'] },
};
export function go() {
  const res = requestJourney(ENDPOINTS.keywords, { journey: 'probe' });
  check(res, { 'keywords must answer 418': (r) => r.status === 418 });
}
""",
    )
    try:
        with tempfile.TemporaryDirectory() as tmp:
            export = Path(tmp) / "bad.json"
            rc, _, _ = run_k6(
                probe, base_env(stub.base_url), export=export
            )
            check(
                "k6 a bad assertion turns the run red",
                rc == 99,
                "rc=%s" % rc,
            )
            if rc == 99:
                _, summary = thresholds_of(export)
                fails = summary["metrics"]["checks"]["fails"]
                check("k6 the failed check is counted", fails >= 1, str(fails))
    finally:
        probe.unlink(missing_ok=True)
        stub.close()


def test_empty_run_is_never_green():
    stub = Stub("bench1:pw1")
    probe = write_probe(
        "empty",
        """
export const options = {
  scenarios: { idle: { executor: 'per-vu-iterations', vus: 1, iterations: 1, exec: 'go' } },
  thresholds: {
    'checks': ['rate==1.0'],
    'http_reqs': ['count>=1'],
    'iterations{scenario:idle}': ['count>=5'],
  },
};
export function go() { /* produces nothing on purpose */ }
""",
    )
    try:
        with tempfile.TemporaryDirectory() as tmp:
            export = Path(tmp) / "empty.json"
            rc, _, _ = run_k6(probe, base_env(stub.base_url), export=export)
            check("k6 an empty run is red", rc == 99, "rc=%s" % rc)
            if rc == 99:
                thresholds, _ = thresholds_of(export)
                check(
                    "k6 empty-run guards crossed (not vacuous)",
                    thresholds.get("http_reqs", {}).get("count>=1") is True
                    and thresholds.get("iterations{scenario:idle}", {}).get("count>=5") is True,
                    json.dumps(thresholds),
                )
    finally:
        probe.unlink(missing_ok=True)
        stub.close()


MINI_PARITY_ENV = {
    # the weighted phase guards that every plan route was hit; the plan is the
    # documented default and MRMAP_PARITY_REQUESTS is the total iterations,
    # so with 2 VUs the staggered walk (vu - 1 + iter) % 6 needs 12 requests
    # to reach every entry of the six-entry plan
    "MRMAP_PARITY_PLAN": "keywords:3,wms:2,harvesting-jobs:1",
    "MRMAP_PARITY_VUS": "2",
    "MRMAP_PARITY_REQUESTS": "12",
    "MRMAP_PEER_INTERVAL": "0.1",
    "MRMAP_PEER_DURATION": "2s",
    "MRMAP_WS_COUNT": "3",
    "MRMAP_WS_HOLD": "2s",
    "MRMAP_WS_PING_EVERY": "1",
}


def test_parity_phase_green_with_ticket_flow():
    stub = Stub("bench1:pw1")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            export = Path(tmp) / "parity.json"
            rc, _, err = run_k6(
                K6_DIR / "web_tier_parity.js",
                base_env(stub.base_url, MRMAP_IDENTITIES="bench1:pw1", **MINI_PARITY_ENV),
                export=export,
            )
            check("k6 parity phase is green", rc == 0, "rc=%s %s" % (rc, err[-500:]))
            if rc == 0:
                thresholds, summary = thresholds_of(export)
                check(
                    "k6 parity passed every threshold",
                    all(
                        not crossed
                        for by_metric in thresholds.values()
                        for crossed in by_metric.values()
                    ),
                    json.dumps(thresholds),
                )
                sessions = metric_value(summary, "ws_sessions")
                check(
                    "k6 parity held every promised socket",
                    sessions["count"] == 3,
                    str(sessions),
                )
                weighted = metric_value(summary, "iterations{scenario:weighted}")
                check(
                    "k6 parity answered the verifiable plan count",
                    weighted["count"] == int(MINI_PARITY_ENV["MRMAP_PARITY_REQUESTS"]),
                    str(weighted),
                )
                peer = metric_value(summary, "mrmap_journey_requests{route:peer}")
                check(
                    "k6 parity probed the cheap peer through the phase",
                    peer["count"] >= 1,
                    str(peer),
                )
    finally:
        stub.close()


def test_parity_phase_red_on_refused_websocket():
    stub = Stub("bench1:pw1", ws_mode="refuse")
    try:
        rc, out, err = run_k6(
            K6_DIR / "web_tier_parity.js",
            base_env(stub.base_url, MRMAP_IDENTITIES="bench1:pw1", **MINI_PARITY_ENV),
        )
        check(
            "k6 parity is red when the handshake is refused",
            rc == 99 and "websocket answered 101" in out + err,
            "rc=%s %s" % (rc, (out + err)[-400:]),
        )
    finally:
        stub.close()


def test_parity_phase_red_on_token_url_in_production_mode():
    # the stub mirrors a production stack (notify/auth.py): `?token=` is
    # refused, so MRMAP_WS_AUTH=token must not produce a green run
    stub = Stub("bench1:pw1", ws_mode="ticket")
    try:
        rc, _, err = run_k6(
            K6_DIR / "web_tier_parity.js",
            base_env(
                stub.base_url,
                MRMAP_IDENTITIES="bench1:pw1",
                MRMAP_WS_AUTH="token",
                **MINI_PARITY_ENV,
            ),
        )
        check(
            "k6 parity is red on the dev token handshake against production",
            rc == 99,
            "rc=%s %s" % (rc, err[-400:]),
        )
    finally:
        stub.close()


def _legacy_flag_claims(text):
    """Every `--flag` the README presents as the legacy shape: the first
    column of the parity mapping table plus any table cell that says legacy."""
    claims = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            continue
        for index, cell in enumerate(
            [c.strip() for c in stripped.strip("|").split("|")]
        ):
            if (index == 0 and cell.startswith("`--")) or "legacy" in cell.lower():
                claims.update(re.findall(r"(?<![\w-])--\w[\w-]*", cell))
    return claims


def test_readme_legacy_column_names_real_flags():
    """The legacy column is the migration contract: a flag that the generator
    does not have (`--plan`, `--peer-path`, `--websockets`) makes the
    documented comparison impossible to run."""
    proc = subprocess.run(  # nosec B603 - fixed argv, our own script
        [sys.executable, str(SCRIPTS / "http_process_bench.py"), "load", "--help"],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    answered = proc.returncode == 0
    check("legacy generator answers load --help", answered, proc.stderr[-300:])
    if not answered:
        return
    real = set(re.findall(r"(?<!\w)--[\w-]+", proc.stdout))
    claims = _legacy_flag_claims(read(README))
    check("README names a legacy parity shape", bool(claims), str(sorted(claims)))
    unknown = sorted(claims - real)
    check(
        "README legacy flags all exist",
        not unknown,
        "%s are not flags of `load --help`" % ", ".join(unknown),
    )


def test_readme_token_cap_matches_settings():
    """Doc truth (#1881 review): the README's login pacing rationale must name
    the limits the deployment actually configures, not invented ones."""
    settings = read(ROOT / "backend" / "MrMap" / "settings.py")
    readme = read(README)
    cap = re.search(r'"TOKEN_LIMIT_PER_USER":\s*(\d+)', settings)
    check(
        "settings configure a knox token cap",
        cap is not None,
        "REST_KNOX has no TOKEN_LIMIT_PER_USER",
    )
    if cap:
        check(
            "README names the knox cap by setting and value",
            'REST_KNOX["TOKEN_LIMIT_PER_USER"]' in readme
            and "`%s`" % cap.group(1) in readme,
            "cap=%s" % (cap and cap.group(1)),
        )
    rate = re.search(r'"login":\s*"(\d+)/min"', settings)
    check(
        "README names the real login throttle rate",
        rate is not None and "%s/min" % rate.group(1) in readme,
        "rates=%s" % (rate and rate.group(1)),
    )


def test_load_phase_sized_for_its_identities():
    """The load phase replays the seeded seed with one VU per identity, so it
    needs as many identities as VUs - not just the fixed phase's 20."""
    stub = Stub("bench1:pw1")
    try:
        rc, _, err = run_k6(
            K6_DIR / "mrmap_readonly.js",
            base_env(
                stub.base_url,
                MRMAP_SCENARIO="load",
                MRMAP_IDENTITIES="bench1:pw1",
                MRMAP_LOAD_VUS="4",
                MRMAP_LOAD_DURATION="1s",
                MRMAP_LOAD_ITERATIONS="2",
            ),
        )
        check(
            "k6 load fails closed below one identity per VU",
            rc == 107 and "needs 4 distinct seeded" in err and "load" in err,
            "rc=%s %s" % (rc, err[-400:]),
        )
    finally:
        stub.close()
    stub = Stub("bench1:pw1,bench2:pw2,bench3:pw3,bench4:pw4")
    try:
        rc, _, err = run_k6(
            K6_DIR / "mrmap_readonly.js",
            base_env(
                stub.base_url,
                MRMAP_SCENARIO="load",
                MRMAP_IDENTITIES="bench1:pw1,bench2:pw2,bench3:pw3,bench4:pw4",
                MRMAP_LOAD_VUS="4",
                MRMAP_LOAD_DURATION="1s",
                MRMAP_LOAD_ITERATIONS="2",
            ),
        )
        check(
            "k6 load runs with one identity per VU",
            rc == 0,
            "rc=%s %s" % (rc, err[-500:]),
        )
    finally:
        stub.close()


def test_parity_volume_matches_documented_phase():
    """#1617's one documented phase is `api-load-ws`: `--requests 1500
    --concurrency 16`. The default shape and the README must both name that
    volume; the 3000 of the earlier draft was the size of #1450's five-phase
    run. Whole weighted rounds only, so ceil(1500/16) per VU = 1504 reads."""
    parity = read(K6_DIR / "web_tier_parity.js")
    requests = re.search(r"__ENV\.MRMAP_PARITY_REQUESTS\s*\|\|\s*(\d+)", parity)
    vus = re.search(r"__ENV\.MRMAP_PARITY_VUS\s*\|\|\s*(\d+)", parity)
    check(
        "k6 parity defaults to the documented request volume",
        requests and requests.group(1) == "1500",
        "MRMAP_PARITY_REQUESTS=%s" % (requests and requests.group(1)),
    )
    check(
        "k6 parity defaults to the documented concurrency",
        vus and vus.group(1) == "16",
        "MRMAP_PARITY_VUS=%s" % (vus and vus.group(1)),
    )
    readme = read(README)
    check(
        "README pins the documented phase volume",
        "--requests 1500 --concurrency 16" in readme and "`16` / `1500`" in readme,
    )
    check("README is free of the wrong 3000 volume", "3000" not in readme)
    if not (K6 and requests and vus and requests.group(1) == "1500"):
        skip(
            "k6 parity volume shape",
            "k6 binary or the documented default is missing",
        )
        return
    stub = Stub("bench1:pw1")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            export = Path(tmp) / "shape.json"
            env = {
                key: value
                for key, value in MINI_PARITY_ENV.items()
                if not key.startswith("MRMAP_PARITY_")
            }
            rc, _, err = run_k6(
                K6_DIR / "web_tier_parity.js",
                base_env(
                    stub.base_url, MRMAP_IDENTITIES="bench1:pw1", **env
                ),
                export=export,
            )
            check(
                "k6 default parity shape is green",
                rc == 0,
                "rc=%s %s" % (rc, err[-500:]),
            )
            if rc == 0:
                _, summary = thresholds_of(export)
                iterations = metric_value(summary, "iterations{scenario:weighted}")
                expected = int(vus.group(1)) * -(-int(requests.group(1)) // int(vus.group(1)))
                check(
                    "k6 default parity answers the documented volume",
                    iterations["count"] == expected,
                    "%s != %s VUs x ceil(requests/VUs)"
                    % (iterations["count"], vus.group(1)),
                )
    finally:
        stub.close()


def test_legacy_generator_guard_uses_a_real_base():
    """The parity guard compares against a base revision: a fresh checkout
    with an untouched tree must not make it vacuously pass, and a modified
    generator must be named."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)

        def git(*argv):
            proc = subprocess.run(  # nosec B603 - fixed argv, throwaway repo
                ["git"] + list(argv),
                cwd=str(repo),
                capture_output=True,
                text=True,
                env={
                    "PATH": os.environ.get("PATH", ""),
                    "HOME": tmp,
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": str(repo / "no-gitconfig"),
                },
            )
            check(
                "throwaway repo: git %s" % argv[0],
                proc.returncode == 0,
                proc.stderr[-200:],
            )
            return proc

        repo.mkdir(parents=True, exist_ok=True)
        git("init", "-q", "-b", "develop", ".")
        legacy = repo / LEGACY_GENERATOR
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text("# legacy\n", encoding="utf-8")
        git("add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
            "commit", "-q", "-m", "base")
        git("checkout", "-q", "-b", "feature")
        (repo / "unrelated.js").write_text("// new\n", encoding="utf-8")
        git("add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
            "commit", "-q", "-m", "work")

        changed, base_desc = legacy_generator_changed_since_base(repo)
        check(
            "guard sees a real base in a fresh checkout",
            changed == [] and "develop" in base_desc and "unknown" not in base_desc,
            "%s / %s" % (changed, base_desc),
        )
        legacy.write_text("# legacy\n# touched\n", encoding="utf-8")
        git("add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
            "commit", "-q", "-m", "oops")
        changed, _ = legacy_generator_changed_since_base(repo)
        check(
            "guard names a modified legacy generator",
            changed == [LEGACY_GENERATOR],
            str(changed),
        )


def main():
    test_files_exist()
    test_stock_k6_imports_only()
    test_sanitized_tags()
    test_thresholds_are_behavioral_not_latency()
    test_ticket_first_ws_flow()
    test_readme_pins_and_documents()
    test_readme_legacy_column_names_real_flags()
    test_readme_token_cap_matches_settings()
    test_legacy_generator_untouched_until_parity()
    test_legacy_generator_guard_uses_a_real_base()
    if K6 and k6_available():
        probe = subprocess.run(  # nosec B603 - version probe of the k6 CLI
            [K6, "version"], capture_output=True, text=True, timeout=30, check=False
        )
        version_line = probe.stdout.splitlines()[0] if probe.stdout else "?"
        if PINNED_K6_VERSION not in version_line:
            print("note: k6 binary differs from the pin: %s" % version_line)
        else:
            print("k6 binary matches the pin: %s" % version_line)
        for test in (
            test_target_guard,
            test_plan_and_identities,
            test_smoke_green_and_counters,
            test_fixed_green_verifiable_count,
            test_fixed_demands_the_seeded_identity_seed,
            test_load_phase_sized_for_its_identities,
            test_missing_fixture_fails_closed,
            test_bad_assertion_turns_the_run_red,
            test_empty_run_is_never_green,
            test_stub_refuses_foreign_ws_origin,
            test_k6_sends_the_ws_origin_header,
            test_parity_phase_green_with_ticket_flow,
            test_parity_phase_red_on_refused_websocket,
            test_parity_phase_red_on_token_url_in_production_mode,
            test_parity_volume_matches_documented_phase,
        ):
            print("running %s ..." % test.__name__, flush=True)
            test()
    elif os.environ.get("CI"):
        # in CI the live runs are the point of this script: a missing k6
        # binary makes them red, never a silent skip that still exits 0
        check(
            "k6 live suite ran in CI",
            False,
            "the k6 binary of the pin grafana/k6:%s is absent - install it in "
            "the job (see tests/performance/README.md) so the harness really runs"
            % PINNED_K6_VERSION,
        )
    else:
        skip(
            "k6 live suite",
            "the k6 binary is absent - install grafana/k6 %s" % PINNED_K6_VERSION,
        )

    failed = [entry for entry in RESULTS if not entry[1]]
    for name, ok, detail in RESULTS:
        print("%s %s%s" % ("PASS" if ok else "FAIL", name, (" - " + detail) if detail and not ok else ""))
    for name, reason in SKIPS:
        print("SKIP %s - %s" % (name, reason))
    print("%d checks, %d failed, %d skipped" % (len(RESULTS), len(failed), len(SKIPS)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
