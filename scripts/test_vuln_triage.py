#!/usr/bin/env python3
"""Offline checks for scripts/vuln_triage.py.

Run from the repository root: `python3 scripts/vuln_triage.py --repo o/r` is
the tool, `python3 scripts/test_vuln_triage.py` checks it. Needs no network
and no gh: every alert is canned and the GitHub client is a recorder, so the
classification, the grouping, the issue bodies and the mutation plan can be
walked through completely - including the dry-run guarantee that a plan call
never reaches an HTTP method.

Exit 0 when every check passed, 1 otherwise.
"""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

_spec = importlib.util.spec_from_file_location("vuln_triage", SCRIPTS / "vuln_triage.py")
triage = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(triage)

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


# ------------------------------------------------------------------- fixtures

def alert(number, tool="Trivy", rule="CVE-2026-0001", rule_name="OsPackageVulnerability",
          severity="high", package="busybox", installed="1.37.0-r32", fixed="1.37.0-r35",
          category="stable-backend", kind="image",
          target="ghcr.io/mrmap-community/mrmap-backend@sha256:aaa"):
    """Shape a code-scanning alert exactly as the API returns it."""
    message = []
    if package:
        message += [f"Package: {package}", f"Installed Version: {installed}"]
    message.append(f"Vulnerability {rule}")
    if severity:
        message.append(f"Severity: {severity.upper()}")
    if fixed:
        message.append(f"Fixed Version: {fixed}")
    return {
        "number": number,
        "state": "open",
        "tool": {"name": tool},
        "rule": {"id": rule, "name": rule_name, "description": f"{rule} short description"},
        "most_recent_instance": {
            "security_severity_level": severity,
            "message": {"text": "\n".join(message)},
            "environment": json.dumps({"category": category, "kind": kind, "target": target}),
        },
    }


class Recorder:
    """Stand in for the GitHub adapter: records calls, answers from fixtures."""

    repo = "o/r"
    dry_run = False

    def __init__(self, owned=None, new_number=101):
        self.calls = []
        self.owned = owned or {}
        self.new_number = new_number

    def open_alerts(self):
        self.calls.append(("open_alerts",))
        return []

    def owned_index(self):
        self.calls.append(("owned_index",))
        return dict(self.owned)

    def create_issue(self, title, body, labels):
        self.calls.append(("create_issue", title, body, tuple(labels)))
        return self.new_number

    def update_issue(self, number, title, body):
        self.calls.append(("update_issue", number, title, body))

    def link_alert(self, alert_number, issue_number):
        self.calls.append(("link_alert", alert_number, issue_number))
        return True


def names(recorder):
    return [call[0] for call in recorder.calls]


# ---------------------------------------------------------------------- tests

def test_parse_alert_reads_every_field():
    finding = triage.parse_alert(alert(7))
    check("parse: alert number", finding.number == 7)
    check("parse: severity", finding.severity == "high", finding.severity)
    check("parse: package", finding.package == "busybox", finding.package)
    check("parse: fixed version", finding.fixed == "1.37.0-r35", finding.fixed)
    check("parse: category from environment", finding.category == "stable-backend")
    check("parse: target", finding.target.endswith("sha256:aaa"))
    check("parse: short target", finding.short_target == "mrmap-backend@sha256:aaa",
          finding.short_target)


def test_parse_alert_tolerates_missing_pieces():
    broken = alert(8)
    broken["most_recent_instance"]["environment"] = "not json"
    broken["most_recent_instance"]["message"]["text"] = "free text without fields"
    finding = triage.parse_alert(broken)
    check("parse: broken environment still parses", finding.category == "")
    check("parse: message without fields yields empty package", finding.package == "")
    check("parse: unknown severity", finding.severity == "high")  # from security_severity_level
    no_instance = {"number": 9, "tool": {"name": "Trivy"}, "rule": {"id": "R"}}
    finding = triage.parse_alert(no_instance)
    check("parse: alert without instance", finding.category == "" and finding.severity == "unknown")


def test_classification_walks_the_tree():
    cases = [
        (triage.parse_alert(alert(1, tool="CodeQL", rule="py/xss",
                                 rule_name="Security-and-Quality", severity="high")),
         "B", "CodeQL finding goes to the agent"),
        (triage.parse_alert(alert(2, category="develop-dependencies", kind="fs",
                                  target=".", severity="medium")),
         "B", "own dependency finding goes to the agent"),
        (triage.parse_alert(alert(3, severity="high", fixed="1.37.0-r35")),
         "C", "HIGH OS package with a fix becomes a wrapper task"),
        (triage.parse_alert(alert(4, severity="critical", fixed="1.37.0-r35")),
         "C", "CRITICAL OS package with a fix becomes a wrapper task"),
        (triage.parse_alert(alert(5, severity="medium", fixed="1.37.0-r35")),
         "A", "MEDIUM OS package waits for upstream"),
        (triage.parse_alert(alert(6, severity="high", fixed="")),
         "A", "OS package without a fix version waits too"),
        (triage.parse_alert(alert(7, rule_name="LanguageSpecificPackageVulnerability",
                                  package="stdlib", severity="critical")),
         "D", "vendor-internal binary is a human decision"),
        (triage.parse_alert(alert(8, rule_name="SomethingElse")),
         "D", "unclassified image rule goes to a human"),
        (triage.parse_alert(alert(9, kind="fs", category="future-category")),
         "D", "unknown category goes to a human"),
    ]
    for finding, want, why in cases:
        got, reason = triage.classify(finding)
        check(f"classify: {why}", got == want, f"got {got} ({reason})")


def test_plan_groups_singles_bundles_and_summary():
    alerts = [
        alert(10, severity="high", fixed="f"),                                  # C
        alert(11, severity="high", fixed="f"),                                  # C duplicate key
        alert(12, category="develop-dependencies", kind="fs", target=".",
              package="Django", rule="CVE-2026-2222", severity="high"),         # B
        alert(13, rule_name="LanguageSpecificPackageVulnerability",
              package="stdlib", rule="CVE-2026-3333", severity="critical"),     # D single
        alert(14, severity="medium", package="libcrypto3", rule="CVE-2026-4444",
              rule_name="LanguageSpecificPackageVulnerability"),                # D bundle
        alert(15, severity="medium", package="libssl3", rule="CVE-2026-5555",
              rule_name="LanguageSpecificPackageVulnerability"),                # D bundle same cat
        alert(16, severity="medium", package="x", rule="CVE-2026-6666",
              category="stable-frontend", rule_name="LanguageSpecificPackageVulnerability"),  # other cat
        alert(17, severity="low", package="z", rule="CVE-2026-7777",
              rule_name="LanguageSpecificPackageVulnerability"),         # summary
        alert(18, severity="medium", package="busybox", rule="CVE-2026-8888"),  # A skipped
    ]
    items, skips = triage.plan(alerts)
    by_kind = {}
    for item in items:
        by_kind.setdefault(item["kind"], []).append(item)
    check("plan: class A never becomes an issue", len(skips) == 1 and skips[0][1] == "A")
    check("plan: duplicate C collapses to one issue", len(by_kind.get("C", [])) == 1,
          str([i["key"] for i in by_kind.get("C", [])]))
    check("plan: duplicate C keeps both alerts", len(by_kind["C"][0]["alerts"]) == 2)
    check("plan: one B issue per finding", len(by_kind.get("B", [])) == 1)
    check("plan: HIGH vendor D is its own issue", len(by_kind.get("D", [])) == 1)
    check("plan: MEDIUM vendor findings bundle per category",
          len(by_kind.get("D-bundle", [])) == 2,
          str([i["title"] for i in by_kind.get("D-bundle", [])]))
    check("plan: one summary for LOW", len(by_kind.get("summary", [])) == 1)
    check("plan: summary holds the LOW finding only",
          [f.number for f in by_kind["summary"][0]["alerts"]] == [17])
    for item in items:
        check(f"plan: every item carries the footer key {item['key']}",
              f"key={item['key']}" in triage.render_body(item))


def test_b_label_follows_the_finding_kind():
    codeql = triage.plan([alert(20, tool="CodeQL", rule="py/xss",
                                rule_name="Security-and-Quality", severity="high")])[0][0]
    deps = triage.plan([alert(21, category="develop-dependencies", kind="fs",
                              target=".", package="Django", severity="high")])[0][0]
    check("labels: CodeQL issue is a bug", codeql["labels"] == ["type: bug"], str(codeql["labels"]))
    check("labels: dependency issue is housekeeping",
          deps["labels"] == ["type: housekeeping"], str(deps["labels"]))


def test_wrapper_recipe_is_ready_to_use():
    item = triage.plan([alert(30, severity="high", fixed="1.37.0-r35")])[0][0]
    body = triage.render_body(item, "o/r")
    check("wrapper: apk upgrade names the package",
          "RUN apk upgrade --no-cache busybox" in body)
    check("wrapper: expiry marker present", "vuln-expires:" in body)
    check("wrapper: base image is the scanned target", "ghcr.io/mrmap-community/mrmap-backend" in body)
    check("wrapper: every CVE line links its alert", "security/code-scanning/30" in body)


def test_class_b_and_d_bodies_link_their_alerts():
    item = triage.plan([alert(91, tool="CodeQL", rule="py/xss",
                              rule_name="Security-and-Quality", severity="high")])[0][0]
    check("B body links its alert", "security/code-scanning/91" in triage.render_body(item, "o/r"))
    item = triage.plan([alert(92, rule_name="LanguageSpecificPackageVulnerability",
                              severity="critical")])[0][0]
    check("D body links its alert", "security/code-scanning/92" in triage.render_body(item, "o/r"))


def test_run_creates_links_and_updates():
    alerts = [alert(40, severity="high", fixed="f"), alert(41, severity="high", fixed="f")]
    recorder = Recorder()
    report, actions = triage.run(recorder, alerts)
    check("run: duplicate C creates exactly one issue",
          names(recorder).count("create_issue") == 1, str(names(recorder)))
    check("run: created issues get their alerts linked",
          names(recorder).count("link_alert") == 2, str(names(recorder)))
    check("run: report counts the created issue", report["created"] == 1, str(report))
    check("run: report counts the links", report["linked"] == 2, str(report))

    recorder = Recorder(owned={"C:ghcr.io/mrmap-community/mrmap-backend@sha256:aaa:busybox": 55})
    report, actions = triage.run(recorder, alerts)
    check("run: owned key updates instead of creating",
          names(recorder).count("update_issue") == 1 and "create_issue" not in names(recorder))
    check("run: update carries the existing number",
          any(call[0] == "update_issue" and call[1] == 55 for call in recorder.calls))


def test_dry_run_never_reaches_an_http_method():
    alerts = [alert(50, severity="high", fixed="f"),
              alert(51, category="develop-dependencies", kind="fs", target=".", severity="medium")]
    real_gh = triage.GitHub

    class Forbidden(triage.GitHub):
        def _gh(self, args, paginate=False):
            if '-X' in args and args[args.index('-X') + 1] in ('POST', 'PATCH', 'PUT', 'DELETE'):
                raise AssertionError(f"mutation attempted in dry run: {args[:4]}")
            return '{"items": []}'  # read: search says nothing is owned yet

    try:
        triage.GitHub = Forbidden
        buffer = io.StringIO()
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(alerts, handle)
            path = handle.name
        with contextlib.redirect_stdout(buffer):
            code = triage.main(["--repo", "o/r", "--alerts-file", path])
        check("dry run: exit 0", code == 0)
        out = buffer.getvalue()
        check("dry run: prints plans without applying", "plan create:" in out and "--apply" in out)
        check("dry run: summary names findings", "findings covered" in out)
    finally:
        triage.GitHub = real_gh


def test_parse_paginated_output_shape():
    client = triage.GitHub("o/r", dry_run=True)
    captured = {}

    def fake_gh(args, paginate=False):
        captured["paginate"] = paginate
        return '[{"number": 1}]\n[{"number": 2}]'

    client._gh = fake_gh
    alerts = client.open_alerts()
    check("adapter: paginated documents are concatenated",
          [a["number"] for a in alerts] == [1, 2], str(alerts))
    check("adapter: pagination flag is set", captured.get("paginate") is True)


def test_owned_index_maps_footers():
    client = triage.GitHub("o/r", dry_run=True)
    payload = json.dumps({"items": [
        {"number": 12, "body": f"intro\n`<!-- {triage.FOOTER_VERSION} key=B:CVE-1:pkg:cat -->`"},
        {"number": 13, "body": "a foreign issue without the footer"},
    ]})
    client._gh = lambda args, paginate=False: payload
    index = client.owned_index()
    check("owned_index: footer maps key to number", index == {"B:CVE-1:pkg:cat": 12}, str(index))


def test_same_package_cves_share_one_wrapper_issue():
    alerts = [alert(60, rule="CVE-A", severity="high", fixed="1.0"),
              alert(61, rule="CVE-B", severity="critical", fixed="1.1"),
              alert(62, rule="CVE-C", severity="high", fixed="1.0",
                    target="ghcr.io/mrmap-community/mrmap-backend@sha256:bbb")]
    items = triage.plan(alerts)[0]
    wrappers = [i for i in items if i["kind"] == "C"]
    check("plan: one issue per (image, package)", len(wrappers) == 2,
          str([i["key"] for i in wrappers]))
    same = next(i for i in wrappers if i["finding"].target.endswith("sha256:aaa"))
    check("plan: both CVEs share the one issue", len(same["alerts"]) == 2)
    check("plan: the title counts the CVEs", "2 CVEs" in same["title"], same["title"])
    body = triage.render_body(same, "o/r")
    check("plan: the body lists every CVE", "CVE-A" in body and "CVE-B" in body)


def test_bundles_link_alerts_in_their_own_repo():
    alerts = [alert(70, severity="medium", rule_name="LanguageSpecificPackageVulnerability")]
    bundle = triage.plan(alerts)[0][0]
    body = triage.render_body(bundle, "mrmap-community/mrmap")
    check("summary: alert links carry the repo",
          "https://github.com/mrmap-community/mrmap/security/code-scanning/70" in body)


WORKFLOW = ROOT / ".github" / "workflows" / "vulnerability-triage.yml"


def test_workflow_wiring():
    text = WORKFLOW.read_text()
    check("workflow: follows the monitoring scan",
          'workflows: ["Vulnerability monitoring"]' in text)
    check("workflow: never runs on a failed scan",
          "github.event.workflow_run.conclusion == 'success'" in text)
    check("workflow: mutates issues only, never code",
          "issues: write" in text and "contents: write" not in text)
    check("workflow: dispatch defaults to dry run",
          "apply:" in text and "default: false" in text)
    check("workflow: runs the triage script",
          "python3 scripts/vuln_triage.py" in text)
    check("workflow: refuses other repositories",
          "github.repository == 'mrmap-community/mrmap'" in text)


def test_a_missing_link_endpoint_never_fails_the_run():
    alerts = [alert(80, severity="high", fixed="f")]
    recorder = Recorder()
    recorder.link_alert = lambda a, i: False  # endpoint unavailable, as on github.com
    report, actions = triage.run(recorder, alerts)
    check("links: the run survives a disabled link endpoint",
          report["created"] == 1 and report["linked"] == 0, str(report))


def test_link_alert_degrades_only_on_a_missing_endpoint():
    client = triage.GitHub("o/r", dry_run=False)

    def not_found(args, paginate=False):
        raise RuntimeError("gh api ... failed: gh: Not Found (HTTP 404)")

    client._gh = not_found
    check("links: a 404 returns False and disables further attempts",
          client.link_alert(1, 2) is False and client.links_disabled is True)

    fresh = triage.GitHub("o/r", dry_run=False)

    def server_error(args, paginate=False):
        raise RuntimeError("gh api ... failed: gh: Server Error (HTTP 500)")

    fresh._gh = server_error
    raised = False
    try:
        fresh.link_alert(1, 2)
    except RuntimeError:
        raised = True
    check("links: real API errors still surface", raised)


def test_secondary_rate_limit_retries_with_backoff():
    client = triage.GitHub("o/r", dry_run=False, pace=0, backoff_base=15, max_retries=4)
    calls, sleeps = [], []

    def execute(command):
        calls.append(command)
        if len(calls) < 3:
            return SimpleNamespace(returncode=1, stdout="",
                                   stderr="gh: You have exceeded a secondary rate limit")
        return SimpleNamespace(returncode=0, stdout='{"number": 5}', stderr="")

    client._execute = execute
    client._sleep = sleeps.append
    number = client.create_issue("t", "b", ["type: bug"])
    check("rate limit: retries and then succeeds", number == 5 and len(calls) == 3,
          f"{number}, {len(calls)} calls")
    check("rate limit: exponential backoff is used", sleeps[:2] == [15, 30], str(sleeps))
    check("rate limit: success resumes pacing after the retries",
          len(sleeps) == 3 and sleeps[2] == 0, str(sleeps))


def test_rate_limit_gives_up_loudly_when_retries_are_exhausted():
    client = triage.GitHub("o/r", dry_run=False, pace=0, max_retries=2)
    client._execute = lambda command: SimpleNamespace(
        returncode=1, stdout="", stderr="gh: secondary rate limit")
    client._sleep = lambda seconds: None
    raised = False
    try:
        client.update_issue(1, "t", "b")
    except RuntimeError:
        raised = True
    check("rate limit: gives up loudly after max_retries", raised)


def test_mutations_are_capped_and_deferred():
    alerts = [alert(100, rule="CVE-A", severity="high", fixed="f"),
              alert(101, rule="CVE-B", severity="high", fixed="f",
                    target="ghcr.io/mrmap-community/mrmap-backend@sha256:bbb")]
    recorder = Recorder()
    report, actions = triage.run(recorder, alerts, max_mutations=1)
    check("cap: first item creates, the next defers",
          report["created"] == 1 and report["deferred"] == 1, str(report))
    check("cap: the deferred item stays visible",
          any(a[0] == "defer" for a in actions))
    check("cap: the run still reports everything planned", report["planned"] == 2)
    dry_recorder = Recorder()
    dry_recorder.dry_run = True
    report, actions = triage.run(dry_recorder, alerts, max_mutations=1)
    check("cap: a dry run always shows the whole plan",
          report["created"] == 2 and report["deferred"] == 0, str(report))


def test_updates_cannot_starve_creates():
    # The live backfill had 81 updates sorting before 15 creates; a budget that
    # counts updates lets them consume the budget and defer every create.
    alerts = [alert(110, rule="CVE-A", severity="high", fixed="f"),
              alert(111, rule="CVE-B", severity="high", fixed="f",
                    target="ghcr.io/mrmap-community/mrmap-backend@sha256:bbb")]
    items, _ = triage.plan(alerts)
    items.sort(key=lambda i: i['key'])
    owned = {items[0]['key']: 77}  # the earlier key is the existing issue
    recorder = Recorder(owned=owned)
    report, actions = triage.run(recorder, alerts, max_mutations=1)
    check("budget: a create is never starved by earlier updates",
          report["created"] == 1 and report["updated"] == 1 and report["deferred"] == 0,
          str(report))


def main():
    test_parse_alert_reads_every_field()
    test_parse_alert_tolerates_missing_pieces()
    test_classification_walks_the_tree()
    test_plan_groups_singles_bundles_and_summary()
    test_b_label_follows_the_finding_kind()
    test_wrapper_recipe_is_ready_to_use()
    test_class_b_and_d_bodies_link_their_alerts()
    test_same_package_cves_share_one_wrapper_issue()
    test_bundles_link_alerts_in_their_own_repo()
    test_run_creates_links_and_updates()
    test_dry_run_never_reaches_an_http_method()
    test_parse_paginated_output_shape()
    test_owned_index_maps_footers()
    test_workflow_wiring()

    test_link_alert_degrades_only_on_a_missing_endpoint()
    test_a_missing_link_endpoint_never_fails_the_run()
    test_secondary_rate_limit_retries_with_backoff()
    test_rate_limit_gives_up_loudly_when_retries_are_exhausted()
    test_mutations_are_capped_and_deferred()
    test_updates_cannot_starve_creates()

    failed = sum(1 for _, ok, _ in RESULTS if not ok)
    for name, ok, detail in RESULTS:
        line = f"{'PASS' if ok else 'FAIL'}  {name}"
        if not ok and detail:
            line += f"  [{detail}]"
        print(line)
    print(f"{len(RESULTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
