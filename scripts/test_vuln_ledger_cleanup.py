#!/usr/bin/env python3
"""Offline checks for scripts/vuln_ledger_cleanup.py.

Run from the repository root: `python3 scripts/test_vuln_ledger_cleanup.py`.
Needs no network and no gh: alerts, artifacts of the two evidence runs and the
ledger search are all canned, so every guard - the double read, the artifact
cross-check, the moved/fixed/deferred decisions, the budget and the dry-run
guarantee - can be walked through completely. The suite exists because a
manual cleanup in December 2026 closed 33 ledger issues from a stale snapshot;
each guard below reproduces the failure it prevents.

Exit 0 when every check passed, 1 otherwise.
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location("vuln_triage", SCRIPTS / "vuln_triage.py")
triage = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(triage)
_spec2 = importlib.util.spec_from_file_location("vuln_ledger_cleanup", SCRIPTS / "vuln_ledger_cleanup.py")
clean = importlib.util.module_from_spec(_spec2)
_spec2.loader.exec_module(clean)

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


# ------------------------------------------------------------------- fixtures

def alert(number, tool="Trivy", rule="CVE-2026-0001",
          rule_name="LanguageSpecificPackageVulnerability", severity="high",
          package="pkg", installed="1.0", fixed="", category="stable-backend",
          kind="image", target="img:1"):
    """Shape a code-scanning alert exactly as the API returns it."""
    message = [f"Package: {package}", f"Installed Version: {installed}",
               f"Vulnerability {rule}", f"Severity: {severity.upper()}"]
    if fixed:
        message.append(f"Fixed Version: {fixed}")
    return {
        "number": number,
        "state": "open",
        "tool": {"name": tool},
        "rule": {"id": rule, "name": rule_name, "description": ""},
        "most_recent_instance": {
            "security_severity_level": severity,
            "message": {"text": "\n".join(message)},
            "environment": json.dumps({"category": category, "kind": kind, "target": target}),
        },
    }


def owned(number, key, rules):
    body = "".join(f"- {rule} `pkg` (high) in `img:1`\n" for rule in rules)
    body += f"`<!-- {triage.FOOTER_VERSION} key={key} -->`"
    return (number, key, body)


def plan_of(*alerts):
    return triage.plan(list(alerts))[0]


def parsed(alerts):
    return [triage.parse_alert(a) for a in alerts]


def find(actions, number):
    return next(a for a in actions if a["number"] == number)


# --------------------------------------------------------------- key helpers

check("single-B and single-D keys carry their category",
      clean.key_category("B:CVE-2026-1:pkg:stable-backend") == "stable-backend"
      and clean.key_category("D:CVE-2026-1:stdlib:develop-compose-postgis") == "develop-compose-postgis")
check("a D-bundle key is exactly its category",
      clean.key_category("D:stable-backend") == "stable-backend")
check("a C key carries no category but its image target",
      clean.key_category("C:postgis/postgis:18-3.6-alpine:busybox") == ""
      and clean.key_target("C:postgis/postgis:18-3.6-alpine:busybox") == "postgis/postgis:18-3.6-alpine")
check("the summary key is neither category nor target",
      clean.key_category(triage.key_for("summary")) == ""
      and clean.key_target(triage.key_for("summary")) is None)
check("rules are pulled out of an issue body",
      clean.rules_in("x CVE-2026-0001 y GHSA-abcd-efgh-ijkl z") ==
      {"CVE-2026-0001", "GHSA-abcd-efgh-ijkl"})

# ------------------------------------------------------------ classify_stale

# A key whose alerts are still planned is simply kept.
live = [alert(1, rule="CVE-2026-0001", category="stable-backend")]
actions = clean.classify_stale([owned(50, "D:CVE-2026-0001:pkg:stable-backend", ["CVE-2026-0001"])],
                               plan_of(*live), parsed(live), [{}, {}], {})
check("a planned key is kept, never closed", find(actions, 50)["action"] == "keep")

# Gone from every alert and from both runs' artifacts: close as fixed.
actions = clean.classify_stale([owned(51, "D:CVE-2026-0002:pkg:stable-backend", ["CVE-2026-0002"])],
                               plan_of(*live), parsed(live),
                               [{"stable-backend": set()}, {"stable-backend": set()}], {})
check("a finding gone from the alerts and both runs closes as fixed",
      find(actions, 51)["action"] == "close" and find(actions, 51)["reason"] == "fixed on this target",
      str(find(actions, 51)))

# Gone from the alerts but still in an artifact: the scan sees it, keep it.
actions = clean.classify_stale([owned(52, "D:CVE-2026-0002:pkg:stable-backend", ["CVE-2026-0002"])],
                               plan_of(*live), parsed(live),
                               [{"stable-backend": {"CVE-2026-0002"}}, {"stable-backend": set()}], {})
check("a finding still reported by the newest run is deferred, not closed",
      find(actions, 52)["action"] == "defer" and "artifact evidence" in find(actions, 52)["reason"])

# The category produced no artifact in every run: absence of evidence.
actions = clean.classify_stale([owned(53, "D:CVE-2026-0002:pkg:stable-backend", ["CVE-2026-0002"])],
                               plan_of(*live), parsed(live),
                               [{}, {"stable-backend": set()}], {})
check("a missing artifact defers instead of closing", find(actions, 53)["action"] == "defer")

# Still open on its own target (medium OS package: class A, so never planned).
live_a = live + [alert(2, rule="CVE-2026-0003", rule_name="OsPackageVulnerability",
                       severity="medium", package="busybox", fixed="1.37.0-r35",
                       category="stable-backend", target="img:1")]
actions = clean.classify_stale([owned(54, "C:img:1:busybox", ["CVE-2026-0003"])],
                               plan_of(*live_a), parsed(live_a), [{}, {}], {})
check("an unpinned C key whose image still reports the rule is blocked",
      find(actions, 54)["action"] == "blocked", str(find(actions, 54)))

# Moved: the rule is open on another target and a ledger issue tracks it there.
live_m = live + [alert(3, rule="CVE-2026-0004", category="develop-compose-postgis")]
planned_m = plan_of(*live_m)
numbers = {item["key"]: 90 for item in planned_m if item["key"].startswith("D:CVE-2026-0004")}
actions = clean.classify_stale(
    [owned(55, "D:CVE-2026-0004:pkg:stable-backend", ["CVE-2026-0004"])]
    + [owned(90, next(iter(numbers)), ["CVE-2026-0004"])],
    planned_m, parsed(live_m), [{}, {}], numbers)
check("a moved finding closes with a reference to the tracking issue",
      find(actions, 55)["action"] == "close" and find(actions, 55)["refs"] == {"CVE-2026-0004": 90},
      str(find(actions, 55)))

# Moved but untracked: closing would orphan the finding.
actions = clean.classify_stale([owned(56, "D:CVE-2026-0004:pkg:stable-backend", ["CVE-2026-0004"])],
                               planned_m, parsed(live_m), [{}, {}], {})
check("a finding that is open elsewhere without a tracking issue is blocked",
      find(actions, 56)["action"] == "blocked" and "no ledger issue tracks it" in find(actions, 56)["reason"])

# C keys have no category, so they must be absent from every run entirely.
actions = clean.classify_stale([owned(57, "C:img:2:busybox", ["CVE-2026-0005"])],
                               plan_of(*live), parsed(live),
                               [{"other": {"CVE-2026-0005"}}, {}], {})
check("a C key whose rule any run still reports anywhere is deferred",
      find(actions, 57)["action"] == "defer")
actions = clean.classify_stale([owned(58, "C:img:2:busybox", ["CVE-2026-0005"])],
                               plan_of(*live), parsed(live),
                               [{"other": set()}, {"other": set()}], {})
check("a C key absent from every run closes as fixed", find(actions, 58)["action"] == "close")

# Bundles never move and are never cleaned on partial evidence.
live_b = live + [alert(4, rule="CVE-2026-0006", category="develop-compose-grafana")]
actions = clean.classify_stale([owned(59, "D:stable-backend", ["CVE-2026-0006"])],
                               plan_of(*live_b), parsed(live_b),
                               [{"stable-backend": set()}] * 2, {})
check("a bundle whose finding is open elsewhere is blocked", find(actions, 59)["action"] == "blocked")
actions = clean.classify_stale([owned(60, "D:stable-backend", ["CVE-2026-0007"])],
                               plan_of(*live_b), parsed(live_b),
                               [{"stable-backend": set()}] * 2, {})
check("a fully gone bundle closes with artifact evidence", find(actions, 60)["action"] == "close")

check("the summary issue is never cleaned",
      find(clean.classify_stale([owned(61, triage.key_for("summary"), ["CVE-2026-0008"])],
                                [], [], [{}, {}], {}), 61)["action"] == "defer")
check("an issue body without rule ids is deferred",
      find(clean.classify_stale([(62, "D:CVE-2026-0009:pkg:stable-backend", "no ids here")],
                                [], [], [{}, {}], {}), 62)["action"] == "defer")

# -------------------------------------------------------------- snapshot guard

consistent = [alert(1, rule="CVE-2026-0001", category="stable-backend")]
check("a report consistent with the alerts shows no drift",
      clean.snapshot_drift(
          [triage.parse_alert(a) for a in consistent],
          {"stable-backend": {"CVE-2026-0001"}}) == [])
stale = clean.snapshot_drift([triage.parse_alert(a) for a in consistent],
                             {"stable-backend": {"CVE-2026-0001", "CVE-2026-0002"}})
check("a newest run reporting what the snapshot lacks is drift",
      len(stale) == 1 and "CVE-2026-0002" in stale[0], str(stale))
flipped = clean.snapshot_drift(
    [triage.parse_alert(alert(1, rule="CVE-2026-0001", category="stable-backend"))],
    {"develop-compose-pgadmin": {"CVE-2026-0001"}})
check("a shared rule open under another lane is not drift", flipped == [], str(flipped))

# ----------------------------------------------------------------- run guards

class Fake(clean.Cleaner):
    """Every read canned; closes recorded instead of executed."""

    def __init__(self, alerts, owned_list, run_ids, reports, dry_run=True):
        super().__init__("o/r", dry_run=dry_run)
        self._alerts = alerts
        self._owned = owned_list
        self._run_ids = run_ids
        self._reports = reports
        self.closes = []
        self.reads = 0

    def open_alerts(self):
        self.reads += 1
        return [dict(a) for a in self._alerts] if not callable(self._alerts) else self._alerts(self.reads)

    def successful_runs(self, limit):
        return self._run_ids

    def category_reports(self, run_id, categories):
        return self._reports.get(run_id, {})

    def owned_issues(self):
        return list(self._owned)

    def close(self, number, comment):
        if self.dry_run:
            return False
        self.mutations += 1
        self.closes.append((number, comment))
        return True


gone_alerts = [alert(1, rule="CVE-2026-0001", category="stable-backend")]
gone_owned = [owned(70, "D:CVE-2026-0002:pkg:stable-backend", ["CVE-2026-0002"])]
gone_reports = {1: {"stable-backend": set()}, 2: {"stable-backend": set()}}
client = Fake(gone_alerts, gone_owned, [1, 2], gone_reports)
actions, closed = clean.run(client)
check("a dry run closes nothing but plans the close",
      closed == 0 and find(actions, 70)["action"] == "close" and client.closes == [])

client = Fake(gone_alerts, gone_owned, [1, 2], gone_reports, dry_run=False)
actions, closed = clean.run(client)
check("an apply closes with the run ids in the comment",
      closed == 1 and "run 1 and run 2" in client.closes[0][1], str(client.closes))

client = Fake(lambda reads: gone_alerts if reads == 1 else gone_alerts + [alert(9, rule="CVE-2026-0999")],
              gone_owned, [1, 2], gone_reports)
try:
    clean.run(client)
    check("two alert reads that disagree abort the run", False)
except clean.GuardError:
    check("two alert reads that disagree abort the run", True)

client = Fake(gone_alerts, gone_owned, [1], gone_reports)
try:
    clean.run(client)
    check("fewer successful runs than required abort the run", False)
except clean.GuardError:
    check("fewer successful runs than required abort the run", True)

client = Fake(gone_alerts, gone_owned, [1, 2], {1: {}, 2: {}})
actions, closed = clean.run(client)
check("a run without the category artifact proceeds but defers its keys",
      closed == 0 and find(actions, 70)["action"] == "defer")

client = Fake(gone_alerts, gone_owned, [1, 2],
              {1: {"stable-backend": {"CVE-2026-9999"}}, 2: {"stable-backend": set()}})
try:
    clean.run(client)
    check("a finding in the newest artifact without an open alert aborts the run", False)
except clean.GuardError:
    check("a finding in the newest artifact without an open alert aborts the run", True)

# The budget: closes past the cap defer to the next run instead of racing.
two_gone = gone_owned + [owned(71, "D:CVE-2026-0003:pkg:stable-backend", ["CVE-2026-0003"])]
client = Fake(gone_alerts, two_gone, [1, 2], gone_reports, dry_run=False)
actions, closed = clean.run(client, max_mutations=1)
check("the mutation budget defers the excess instead of hammering the API",
      closed == 1 and find(actions, 71)["action"] == "defer"
      and "budget" in find(actions, 71)["reason"], str(actions))

# ------------------------------------------------------------ adapter plumbing

class Recorder(clean.Cleaner):
    def __init__(self):
        super().__init__("o/r", dry_run=False)
        self.commands = []
        self.sleeps = []
        self.fail_next = True

    def _execute(self, command):
        self.commands.append(list(command))
        if self.fail_next and command[:3] == ["gh", "issue", "close"]:
            self.fail_next = False
            return SimpleNamespace(returncode=1, stdout="",
                                   stderr="HTTP 403: You have exceeded a secondary rate limit")
        return SimpleNamespace(returncode=0, stdout="[]", stderr="")

    def _sleep(self, seconds):
        self.sleeps.append(seconds)


rec = Recorder()
check("a close survives a secondary rate limit with backoff",
      rec.close(5, "evidence") is True and len(rec.commands) == 2
      and rec.sleeps == [15, 1.5] and rec.mutations == 1, str(rec.sleeps))


class Broken(Recorder):
    def _execute(self, command):
        self.commands.append(list(command))
        return SimpleNamespace(returncode=1, stdout="", stderr="HTTP 404: Not Found")


broken = Broken()
broken.commands = []
try:
    broken._cli(["gh", "api", "repos/o/r/nope"])
    check("a hard failure raises instead of passing silently", False)
except RuntimeError:
    check("a hard failure raises instead of passing silently", True)


class RunLister(Recorder):
    def _execute(self, command):
        self.commands.append(list(command))
        return SimpleNamespace(returncode=0, stderr="",
                               stdout=json.dumps([{"databaseId": 7, "createdAt": "x"},
                                                  {"databaseId": 8, "createdAt": "y"}]))


lister = RunLister()
check("the successful run ids are read for the monitoring workflow",
      lister.successful_runs(3) == [7, 8]
      and "--workflow" in lister.commands[0]
      and "vulnerability-monitoring.yml" in lister.commands[0])

# --------------------------------------------------------------- report reading

class Downloader(Recorder):
    def __init__(self, payload, missing):
        super().__init__()
        self.payload = payload
        self.missing = missing

    def _execute(self, command):
        self.commands.append(list(command))
        run_id, name, dest = command[3], command[-3], Path(command[-1])
        if (run_id, name) in self.missing:
            return SimpleNamespace(returncode=1, stdout="", stderr="could not download artifact")
        (dest / "report.json").parent.mkdir(parents=True, exist_ok=True)
        (dest / "report.json").write_text(self.payload)
        return SimpleNamespace(returncode=0, stdout="", stderr="")


payload = json.dumps({"Results": [{"Target": "alpine", "Vulnerabilities": [
    {"VulnerabilityID": "CVE-2026-0001", "PkgName": "busybox", "Severity": "HIGH"}]}]})
downloader = Downloader(payload, missing={("9", "trivy-stable-frontend")})
reports = downloader.category_reports("9", ["stable-backend", "stable-frontend"])
check("artifact reports are read as category to rule sets",
      reports == {"stable-backend": {"CVE-2026-0001"}}, str(reports))

# --------------------------------------------------------------------- summary

failed = [name for name, ok, _ in RESULTS if not ok]
for name, ok, detail in RESULTS:
    if not ok:
        print(f"FAIL  {name}" + (f"  [{detail}]" if detail else ""))
print(f"vuln_ledger_cleanup suite: {len(RESULTS) - len(failed)} passed, {len(failed)} failed")
sys.exit(1 if failed else 0)
