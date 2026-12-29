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
import tempfile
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
check("a key with its own category trusts exactly that category",
      clean.trusted_categories("D:stable-backend", []) == ["stable-backend"])
check("a C key derives its category from the alerts still open on its image",
      clean.trusted_categories("C:img:2:busybox",
                               [triage.parse_alert(alert(9, rule="CVE-2026-0042",
                                                         category="other", target="img:2"))])
      == ["other"])
check("a C key whose image reports nothing trusts no category",
      clean.trusted_categories("C:img:9:busybox",
                               [triage.parse_alert(alert(9, rule="CVE-2026-0042",
                                                         category="other", target="img:2"))])
      == [])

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
# The issue's own lane must prove absence in both window runs as well.
live_m = live + [alert(3, rule="CVE-2026-0004", category="develop-compose-postgis")]
planned_m = plan_of(*live_m)
numbers = {item["key"]: 90 for item in planned_m if item["key"].startswith("D:CVE-2026-0004")}
actions = clean.classify_stale(
    [owned(55, "D:CVE-2026-0004:pkg:stable-backend", ["CVE-2026-0004"])]
    + [owned(90, next(iter(numbers)), ["CVE-2026-0004"])],
    planned_m, parsed(live_m),
    [{"stable-backend": set()}, {"stable-backend": set()}], numbers)
check("a moved finding closes with a reference to the tracking issue",
      find(actions, 55)["action"] == "close" and find(actions, 55)["refs"] == {"CVE-2026-0004": 90},
      str(find(actions, 55)))

# Moved but untracked: closing would orphan the finding.
actions = clean.classify_stale([owned(56, "D:CVE-2026-0004:pkg:stable-backend", ["CVE-2026-0004"])],
                               planned_m, parsed(live_m), [{}, {}], {})
check("a finding that is open elsewhere without a tracking issue is blocked",
      find(actions, 56)["action"] == "blocked" and "no ledger issue tracks it" in find(actions, 56)["reason"])

# Moved is not an artifact-free escape hatch: with a single tracker on another
# lane, the issue's own lane must still prove absence in both window runs. If
# its artifact reports the rule, the close comment's evidence statement would
# be false and the finding is not proven fixed on this target - defer.
stale_own_lane = [{"stable-backend": {"CVE-2026-0004"},
                   "develop-compose-postgis": {"CVE-2026-0004"}}] * 2
actions = clean.classify_stale(
    [owned(75, "D:CVE-2026-0004:pkg:stable-backend", ["CVE-2026-0004"])]
    + [owned(90, next(iter(numbers)), ["CVE-2026-0004"])],
    planned_m, parsed(live_m), stale_own_lane, numbers)
check("a moved finding whose own lane still reports it defers instead of closing",
      find(actions, 75)["action"] == "defer"
      and "artifact evidence" in find(actions, 75)["reason"], str(find(actions, 75)))

# Moved but ambiguous: two open issues could be the tracker; a human decides.
live_x = live + [alert(6, rule="CVE-2026-0020", category="develop-compose-postgis"),
                 alert(7, rule="CVE-2026-0020", category="develop-compose-grafana")]
planned_x = plan_of(*live_x)
numbers_x, next_number = {}, 91
for item in planned_x:
    if "CVE-2026-0020" in item["key"] and item["key"] not in numbers_x:
        numbers_x[item["key"]] = next_number
        next_number += 1
actions = clean.classify_stale(
    [owned(65, "D:CVE-2026-0020:pkg:stable-backend", ["CVE-2026-0020"])]
    + [owned(n, key, ["CVE-2026-0020"]) for key, n in numbers_x.items()],
    planned_x, parsed(live_x), [{}, {}], numbers_x)
check("a moved finding with several candidate trackers defers as ambiguous",
      find(actions, 65)["action"] == "defer"
      and "ambiguous" in find(actions, 65)["reason"], str(find(actions, 65)))

# C keys name no category: it must be derived from what the open alerts still
# report on the image, and that lane's artifact must prove the rule gone.
live_c = live + [alert(5, rule="CVE-2026-0042", rule_name="OsPackageVulnerability",
                       severity="medium", package="ssl1.1",
                       category="other", target="img:2")]
actions = clean.classify_stale([owned(57, "C:img:2:busybox", ["CVE-2026-0005"])],
                               plan_of(*live_c), parsed(live_c),
                               [{"other": {"CVE-2026-0005"}}, {}], {})
check("a C key whose rule any run still reports anywhere is deferred",
      find(actions, 57)["action"] == "defer")
actions = clean.classify_stale([owned(58, "C:img:2:busybox", ["CVE-2026-0005"])],
                               plan_of(*live_c), parsed(live_c),
                               [{"other": set()}, {"other": set()}], {})
check("a C key whose derived category ran clean in both runs closes as fixed",
      find(actions, 58)["action"] == "close", str(find(actions, 58)))
actions = clean.classify_stale([owned(63, "C:img:2:busybox", ["CVE-2026-0005"])],
                               plan_of(*live_c), parsed(live_c),
                               [{"other": set()}, {}], {})
check("a C key without the category artifact in every run defers",
      find(actions, 63)["action"] == "defer")
actions = clean.classify_stale([owned(64, "C:img:9:busybox", ["CVE-2026-0005"])],
                               plan_of(*live_c), parsed(live_c),
                               [{"other": set()}, {"other": set()}], {})
check("a C key with no trusted category defers even when every artifact is clean",
      find(actions, 64)["action"] == "defer"
      and "ambiguous" in find(actions, 64)["reason"], str(find(actions, 64)))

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
cross_lane = clean.snapshot_drift(
    [triage.parse_alert(alert(1, rule="CVE-2026-0001", category="stable-backend")),
     triage.parse_alert(alert(3, rule="CVE-2026-0004", category="develop-compose-postgis"))],
    {"stable-backend": {"CVE-2026-0004"}, "develop-compose-postgis": {"CVE-2026-0004"}})
check("a rule the newest run reports on a known lane without an alert there is drift",
      len(cross_lane) == 1 and "CVE-2026-0004" in cross_lane[0]
      and "stable-backend" in cross_lane[0], str(cross_lane))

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
RUNS = [{"id": 1, "createdAt": "2026-12-25T00:00:00Z"},
        {"id": 2, "createdAt": "2026-12-24T00:00:00Z"}]
client = Fake(gone_alerts, gone_owned, RUNS, gone_reports)
actions, closed = clean.run(client)
check("a dry run closes nothing but plans the close",
      closed == 0 and find(actions, 70)["action"] == "close" and client.closes == [])

client = Fake(gone_alerts, gone_owned, RUNS, gone_reports, dry_run=False)
actions, closed = clean.run(client)
check("an apply closes with the run ids in the comment",
      closed == 1 and "run 1 and run 2" in client.closes[0][1], str(client.closes))

client = Fake(lambda reads: gone_alerts if reads == 1 else gone_alerts + [alert(9, rule="CVE-2026-0999")],
              gone_owned, RUNS, gone_reports)
try:
    clean.run(client)
    check("two alert reads that disagree abort the run", False)
except clean.GuardError:
    check("two alert reads that disagree abort the run", True)

client = Fake(gone_alerts, gone_owned, RUNS[:1], gone_reports)
try:
    clean.run(client)
    check("fewer successful runs than required abort the run", False)
except clean.GuardError:
    check("fewer successful runs than required abort the run", True)

client = Fake(gone_alerts, gone_owned, RUNS, {1: {}, 2: {}})
actions, closed = clean.run(client)
check("a run without the category artifact proceeds but defers its keys",
      closed == 0 and find(actions, 70)["action"] == "defer")

client = Fake(gone_alerts, gone_owned, RUNS,
              {1: {"stable-backend": {"CVE-2026-9999"}}, 2: {"stable-backend": set()}})
try:
    clean.run(client)
    check("a finding in the newest artifact without an open alert aborts the run", False)
except clean.GuardError:
    check("a finding in the newest artifact without an open alert aborts the run", True)

# The budget: closes past the cap defer to the next run instead of racing.
two_gone = gone_owned + [owned(71, "D:CVE-2026-0003:pkg:stable-backend", ["CVE-2026-0003"])]
client = Fake(gone_alerts, two_gone, RUNS, gone_reports, dry_run=False)
actions, closed = clean.run(client, max_mutations=1)
check("the mutation budget defers the excess instead of hammering the API",
      closed == 1 and find(actions, 71)["action"] == "defer"
      and "budget" in find(actions, 71)["reason"], str(actions))

# ---------------------------------------------------------------- umbrella mode

MERGED_AT = "2026-12-23T00:00:00Z"
MERGED = {"2345": {"pr": 2366, "merged_at": MERGED_AT,
                   "children": [{"number": 70, "rules": ["CVE-2026-0002"]}]}}

client = Fake(gone_alerts, gone_owned, RUNS, gone_reports, dry_run=False)
actions, closed = clean.run(client, umbrella=MERGED)
check("a proven fixed umbrella child closes with merge and scan evidence",
      closed == 1 and "pull/2366" in client.closes[0][1]
      and "umbrella issue #2345" in client.closes[0][1]
      and "run 1 and run 2" in client.closes[0][1], str(client.closes))

client = Fake(gone_alerts, gone_owned, RUNS, gone_reports)
actions, closed = clean.run(client, umbrella=MERGED)
check("the umbrella dry run mutates nothing but plans the verified close",
      closed == 0 and client.closes == [] and find(actions, 70)["action"] == "close")

stale_runs = [{"id": r, "createdAt": "2026-12-21T00:00:00Z"} for r in (1, 2)]
client = Fake(gone_alerts, gone_owned, stale_runs, gone_reports, dry_run=False)
try:
    clean.run(client, umbrella=MERGED)
    check("scans from before the merge abort instead of closing", False)
except clean.GuardError:
    check("scans from before the merge abort instead of closing", True)

mixed_runs = [RUNS[0], {"id": 2, "createdAt": "2026-12-22T00:00:00Z"}]
client = Fake(gone_alerts, gone_owned, mixed_runs, gone_reports, dry_run=False)
try:
    clean.run(client, umbrella=MERGED)
    check("one post-merge scan is not two consecutive observations", False)
except clean.GuardError:
    check("one post-merge scan is not two consecutive observations", True)

stray = gone_owned + [owned(72, "D:CVE-2026-0030:pkg:stable-backend", ["CVE-2026-0030"])]
client = Fake(gone_alerts, stray, RUNS, gone_reports, dry_run=False)
actions, closed = clean.run(client, umbrella=MERGED)
check("a ledger issue outside the umbrella scope is kept, never closed",
      closed == 1 and [n for n, _ in client.closes] == [70]
      and find(actions, 72)["action"] == "keep"
      and "umbrella scope" in find(actions, 72)["reason"], str(actions))

conflict = {"2345": {"pr": 2366, "merged_at": MERGED_AT,
                     "children": [{"number": 70,
                                   "rules": ["CVE-2026-0002", "CVE-2026-9999"]}]}}
client = Fake(gone_alerts, gone_owned, RUNS, gone_reports, dry_run=False)
actions, closed = clean.run(client, umbrella=conflict)
check("a child whose body rules conflict with the evidence defers",
      closed == 0 and find(actions, 70)["action"] == "defer"
      and "conflict" in find(actions, 70)["reason"], str(actions))

client = Fake(gone_alerts, gone_owned, RUNS, gone_reports, dry_run=False)
_, closed_first = clean.run(client, umbrella=MERGED)
remaining = [item for item in gone_owned if item[0] not in {n for n, _ in client.closes}]
repeat = Fake(gone_alerts, remaining, RUNS, gone_reports, dry_run=False)
actions, closed_again = clean.run(repeat, umbrella=MERGED)
check("a repeat run closes nothing and reports the closed child as kept",
      closed_first == 1 and closed_again == 0
      and find(actions, 70)["action"] == "keep"
      and "not open" in find(actions, 70)["reason"], str(actions))

# The moved path is artifact-gated end to end: an umbrella child whose rule is
# open only on another lane, with a single tracker, must not close while both
# evidence runs still report the finding on the child's own lane.
moved_key = "D:CVE-2026-0004:pkg:stable-backend"
tracker_key = next(iter(numbers))
moved_owned = [owned(75, moved_key, ["CVE-2026-0004"]),
               owned(90, tracker_key, ["CVE-2026-0004"])]
moved_umbrella = {"2345": {"pr": 2366, "merged_at": MERGED_AT,
                           "children": [{"number": 75, "rules": ["CVE-2026-0004"]}]}}
contradictory = {r: {"stable-backend": {"CVE-2026-0004"},
                     "develop-compose-postgis": {"CVE-2026-0004"}} for r in (1, 2)}
client = Fake(live_m, moved_owned, RUNS, contradictory, dry_run=False)
try:
    clean.run(client, umbrella=moved_umbrella, alerts=list(live_m))
    check("an umbrella child whose own lane still reports the moved finding never closes", False)
except clean.GuardError:
    check("an umbrella child whose own lane still reports the moved finding never closes",
          client.closes == [])
clean_lane = {r: {"stable-backend": set(),
                  "develop-compose-postgis": {"CVE-2026-0004"}} for r in (1, 2)}
client = Fake(live_m, moved_owned, RUNS, clean_lane, dry_run=False)
actions, closed = clean.run(client, umbrella=moved_umbrella, alerts=list(live_m))
check("a moved umbrella child closes only with a clean own lane in both runs",
      closed == 1 and [n for n, _ in client.closes] == [75]
      and "tracked there: CVE-2026-0004 in #90" in client.closes[0][1], str(client.closes))

UMBRELLA_DIR = Path(tempfile.mkdtemp())


def umbrella_file(payload):
    path = UMBRELLA_DIR / f"umbrella-{abs(hash(json.dumps(payload, sort_keys=True)))}.json"
    path.write_text(json.dumps(payload))
    return path


try:
    clean.load_umbrella(umbrella_file({
        "2345": {"pr": 2366, "merged_at": MERGED_AT, "children": [70]},
        "2347": {"pr": 2368, "merged_at": MERGED_AT, "children": [{"number": 70}]}}))
    check("a child claimed by two umbrellas is rejected", False)
except ValueError:
    check("a child claimed by two umbrellas is rejected", True)
try:
    clean.load_umbrella(umbrella_file(
        {"2345": {"pr": 2366, "merged_at": "yesterday", "children": [70]}}))
    check("an unparseable merged_at is rejected", False)
except ValueError:
    check("an unparseable merged_at is rejected", True)
try:
    clean.load_umbrella(umbrella_file(
        {"2345": {"pr": 2366, "merged_at": MERGED_AT, "children": []}}))
    check("an umbrella without children is rejected", False)
except ValueError:
    check("an umbrella without children is rejected", True)
loaded = clean.load_umbrella(umbrella_file({
    "2345": {"pr": 2366, "merged_at": MERGED_AT,
             "children": [70, {"number": 71, "rules": ["CVE-2026-0003"]}]}}))
check("bare child numbers and rules maps both load",
      loaded == {2345: {"pr": 2366, "merged_at": MERGED_AT,
                        "children": [{"number": 70, "rules": []},
                                     {"number": 71, "rules": ["CVE-2026-0003"]}]}})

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
                               stdout=json.dumps([{"databaseId": 7, "createdAt": "x",
                                                    "headBranch": "develop"},
                                                   {"databaseId": 8, "createdAt": "y",
                                                    "headBranch": "feature/old-lockfile"},
                                                   {"databaseId": 9, "createdAt": "z"}]))


lister = RunLister()
check("the successful develop runs with their timestamps are read for the monitoring workflow",
      lister.successful_runs(3) == [{"id": 7, "createdAt": "x"}]
      and "--workflow" in lister.commands[0]
      and "vulnerability-monitoring.yml" in lister.commands[0]
      and "--branch" in lister.commands[0]
      and "develop" in lister.commands[0], str(lister.commands))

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
check("an unparseable report is no artifact evidence",
      Downloader("{not json", missing=set()).category_reports("9", ["stable-backend"]) == {})
check("a report without an analyzed-target inventory is no artifact evidence",
      Downloader(json.dumps({"Results": []}), missing=set())
      .category_reports("9", ["stable-backend"]) == {})
check("a scanned target with zero findings is present clean evidence",
      Downloader(json.dumps({"Results": [{"Target": "alpine", "Vulnerabilities": []}]}),
                 missing=set()).category_reports("9", ["stable-backend"])
      == {"stable-backend": set()})

# --------------------------------------------------------------------- summary

failed = [name for name, ok, _ in RESULTS if not ok]
for name, ok, detail in RESULTS:
    if not ok:
        print(f"FAIL  {name}" + (f"  [{detail}]" if detail else ""))
print(f"vuln_ledger_cleanup suite: {len(RESULTS) - len(failed)} passed, {len(failed)} failed")
sys.exit(1 if failed else 0)
