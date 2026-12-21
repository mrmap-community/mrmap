#!/usr/bin/env python3
"""Evidence-gated cleanup of the issues the vulnerability triage ledger owns.

The triage tool never closes anything: closing is a human-controlled action
that requires hard evidence. This tool makes that action reproducible, because
closing ledger issues from a single glance at the alert list turned out to be
unsafe - a manual cleanup on 2026-12-18 closed 33 issues from a stale alert
snapshot while their alerts were in fact open the whole time, and the next
triage run then legitimately recreated them. Hence the guards:

  * the open-alert list is read twice and the two reads must agree, otherwise
    nothing is trusted and nothing is closed;
  * the findings of the newest successful monitoring run (from its uploaded
    trivy-<category> artifacts, not from memory) must all have an open alert;
    a finding without one means the snapshot is stale - abort;
  * an issue may close as `fixed` only when none of its rules appears in the
    artifacts of the two most recent successful runs AND the scan category of
    the issue produced an artifact in both runs (the job really ran and really
    uploaded), and as `moved` only when every still-open rule is demonstrably
    tracked by another ledger issue, which is then referenced in the comment;
  * the LOW/UNKNOWN summary issue and every undecidable case are deferred to a
    human instead of being closed.

Usage (plan is read-only; --apply closes):

    python3 scripts/vuln_ledger_cleanup.py [--repo OWNER/REPO] [--apply]
        [--max-mutations 60] [--runs 2] [--pace 1.5] [--alerts-file F]
"""

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

import vuln_triage as vt

RULE_RE = re.compile(r'CVE-\d{4}-\d{4,7}|GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4,7}')
MONITORING_WORKFLOW = 'vulnerability-monitoring.yml'
ARTIFACT_PREFIX = 'trivy-'


class GuardError(RuntimeError):
    """A guard refused to trust the evidence; the run closes nothing."""


# -- pure classification (the suite walks this completely) -------------------

def key_category(key):
    """The scan category a footer key carries, '' when it carries none.

    B and single-D keys end with the category, a D-bundle key is exactly the
    category; C keys group by image and package and name no category."""
    parts = key.split(':')
    kind = parts[0]
    if kind in ('B', 'D') and len(parts) >= 4:
        return parts[-1]
    if kind == 'D' and len(parts) == 2:
        return parts[1]
    return ''


def key_target(key):
    """The image a C key groups, None for every other kind."""
    parts = key.split(':')
    if parts[0] != 'C' or len(parts) < 3:
        return None
    return ':'.join(parts[1:-1])


def rules_in(body):
    return set(RULE_RE.findall(body or ''))


def snapshot_drift(live, reports_newest):
    """Findings the newest successful run reported but that have no open alert.

    GitHub closes an alert the moment a run's SARIF omits it, so between runs
    the two views must agree. Anything missing here means the alert snapshot
    predates the run or lost data on the way in - the exact failure that made
    the December 2026 manual cleanup close 33 issues in error. The comparison
    is by rule id across all lanes: GitHub identifies an alert by tool, rule
    and location rather than by category, so a shared rule's lane attribution
    is not dependable evidence - its existence is."""
    live_rules = {f.rule for f in live}
    return [f'{rule} reported by the newest run for {category} has no open alert'
            for category, rules in sorted(reports_newest.items())
            for rule in sorted(rules) if rule not in live_rules]


def _find_ref(rule, planned, open_numbers, category):
    """Number of the open ledger issue that tracks this rule on a different
    target, or None when no planned issue tracks it."""
    for item in planned:
        if item['key'] == vt.key_for('summary'):
            continue
        if item['key'] not in open_numbers:
            continue
        for finding in item['alerts']:
            if finding.rule == rule and finding.category != category:
                return open_numbers[item['key']]
    return None


def classify_stale(owned, planned, live, reports, open_numbers):
    """Decide every owned open issue. Pure: the caller supplies all reads.

    owned: [(number, key, body)] from the ledger search; planned: triage plan
    items for the same alert snapshot; live: parsed findings of the open
    alerts; reports: one category -> rule ids mapping per successful run,
    newest first; open_numbers: key -> issue number of the open ledger issues."""
    planned_keys = {item['key'] for item in planned}
    reports = [report or {} for report in reports]
    rules_by_cat = {}
    targets_by_rule = {}
    for finding in live:
        rules_by_cat.setdefault(finding.category, set()).add(finding.rule)
        targets_by_rule.setdefault(finding.rule, set()).add(finding.target)
    live_rules = set(targets_by_rule)
    seen_in_runs = set().union(*[rules for report in reports for rules in report.values()], set())
    actions = []
    for number, key, body in sorted(owned):
        if key in planned_keys:
            actions.append({'number': number, 'key': key, 'action': 'keep'})
            continue
        rules = rules_in(body)
        if key == vt.key_for('summary'):
            actions.append({'number': number, 'key': key, 'action': 'defer',
                            'reason': 'the summary issue is never cleaned'})
            continue
        if not rules:
            actions.append({'number': number, 'key': key, 'action': 'defer',
                            'reason': 'no rule ids in the body to check'})
            continue
        category = key_category(key)
        target = key_target(key)
        parts = key.split(':')
        # Anything still open right here keeps the issue open. Without a
        # category in the key the target of the C grouping is the reference.
        if category and rules & rules_by_cat.get(category, set()):
            actions.append({'number': number, 'key': key, 'action': 'blocked',
                            'reason': 'a finding is still open on this target'})
            continue
        if target and any(r in live_rules and target in targets_by_rule[r] for r in rules):
            actions.append({'number': number, 'key': key, 'action': 'blocked',
                            'reason': 'a finding is still open on this target'})
            continue
        still_elsewhere = sorted(rules & live_rules)
        gone = sorted(rules - live_rules)
        if parts[0] == 'D' and len(parts) == 2:
            # A D-bundle never moves: its findings belong to one category and
            # triage re-reports them as a bundle when they come back.
            if still_elsewhere:
                actions.append({'number': number, 'key': key, 'action': 'blocked',
                                'reason': 'a bundle finding is open elsewhere; let triage re-report it'})
                continue
        # Rules that vanished from every open alert must be absent from the
        # artifacts of every run in the evidence window, and the issue's own
        # scan category must have produced an artifact in all of them (a
        # missing artifact is absence of evidence, not evidence of absence).
        if gone:
            if category:
                gone_ok = all(category in report and not rules & report[category]
                              for report in reports)
            else:
                gone_ok = not rules & seen_in_runs
            if not gone_ok:
                actions.append({'number': number, 'key': key, 'action': 'defer',
                                'reason': 'no artifact evidence from two consecutive runs'})
                continue
        refs = {}
        for rule in still_elsewhere:
            ref = _find_ref(rule, planned, open_numbers, category)
            if ref is None:
                actions.append({'number': number, 'key': key, 'action': 'blocked',
                                'reason': f'{rule} is open elsewhere but no ledger issue tracks it'})
                break
            refs[rule] = ref
        else:
            action = 'close'
            reason = 'moved to another target' if still_elsewhere else 'fixed on this target'
            actions.append({'number': number, 'key': key, 'action': action,
                            'reason': reason, 'refs': refs})
            continue
    return actions


def close_comment(action, run_ids):
    """The evidence statement the close leaves behind."""
    runs = ' and '.join(f'run {r}' for r in run_ids)
    lines = [f'Closing from evidence: the daily Vulnerability monitoring has not '
             f'reported any of these findings on this target across the two most '
             f'recent successful runs ({runs}), and no open alert names them here.']
    if action.get('refs'):
        tracked = ', '.join(f'{rule} in #{n}' for rule, n in sorted(action['refs'].items()))
        lines.append(f'Still open on another scanned target, tracked there: {tracked}.')
    lines.append('If a finding returns to this target, Code Scanning and the triage '
                 'ledger will surface it again.')
    return '\n'.join(lines)


# -- GitHub adapter (the only networked part) --------------------------------

class Cleaner(vt.GitHub):
    """Reuses the triage client's pacing/backoff seams; adds run and artifact
    reads and the close mutation. The suite injects _execute and _sleep."""

    def __init__(self, repo, dry_run=True, pace=1.5, max_retries=4, backoff_base=15):
        super().__init__(repo, dry_run=dry_run, pace=pace,
                         max_retries=max_retries, backoff_base=backoff_base)
        self.mutations = 0

    def _cli(self, command, mutating=False):
        attempts = 0
        while True:
            result = self._execute(command)
            if result.returncode == 0:
                if mutating:
                    self.mutations += 1
                    self._sleep(self.pace)
                return result.stdout
            if (mutating and 'secondary rate limit' in result.stderr.lower()
                    and attempts < self.max_retries):
                delay = self.backoff_base * (2 ** attempts)
                attempts += 1
                print(f'note: secondary rate limit; retrying in {delay}s '
                      f'({attempts}/{self.max_retries})', file=sys.stderr)
                self._sleep(delay)
                continue
            raise RuntimeError(f"{' '.join(command[:3])} failed: {result.stderr.strip()}")

    def successful_runs(self, limit):
        output = self._cli(['gh', 'run', 'list', '--repo', self.repo,
                            '--workflow', MONITORING_WORKFLOW, '--status', 'success',
                            '--limit', str(limit), '--json', 'databaseId,createdAt'])
        return [run['databaseId'] for run in json.loads(output)]

    def category_reports(self, run_id, categories):
        """category -> rule ids for each run whose artifact exists. A category
        without an artifact is simply absent; classify_stale treats that
        absence of evidence per the fail-closed rule."""
        out = Path(tempfile.mkdtemp(prefix=f'vuln-ledger-{run_id}-'))
        reports = {}
        for category in sorted(categories):
            name = ARTIFACT_PREFIX + category
            try:
                self._cli(['gh', 'run', 'download', str(run_id), '--repo', self.repo,
                           '--name', name, '-D', str(out / name)])
            except RuntimeError:
                continue
            report = out / name / 'report.json'
            if not report.is_file():
                continue
            try:
                data = json.loads(report.read_text())
            except ValueError:
                continue
            reports[category] = {v.get('VulnerabilityID')
                                 for res in data.get('Results') or []
                                 for v in res.get('Vulnerabilities') or []
                                 if v.get('VulnerabilityID')}
        return reports

    def owned_issues(self):
        """Every open issue the ledger owns: [(number, key, body)]."""
        output = self._gh(['/search/issues', '-X', 'GET',
                           '-f', f'q=repo:{self.repo} is:issue is:open "{vt.FOOTER_VERSION}"',
                           '-f', 'per_page=100'], paginate=True)
        owned = []
        for item in vt._documents(output):
            match = re.search(rf'{re.escape(vt.FOOTER_VERSION)} key=(\S+)', item.get('body') or '')
            if match:
                owned.append((item['number'], match.group(1), item.get('body') or ''))
        return owned

    def close(self, number, comment):
        if self.dry_run:
            return False
        self._cli(['gh', 'issue', 'close', str(number), '--repo', self.repo,
                   '--reason', 'completed', '--comment', comment], mutating=True)
        return True


# -- orchestration ------------------------------------------------------------

def run(client, runs=2, max_mutations=None, alerts=None):
    """Returns (actions, closed_count). Raises GuardError before any mutation
    when a guard does not trust the evidence."""
    if alerts is None:
        alerts = client.open_alerts()
        # Two immediate reads: a snapshot that moves under us is not evidence.
        second = {(a['number'], a.get('state')) for a in client.open_alerts()}
        if {(a['number'], a.get('state')) for a in alerts} != second:
            raise GuardError('the open alert list changed between two immediate reads')
    if not alerts and not isinstance(alerts, list):
        raise GuardError('the alert list could not be read')
    owned = client.owned_issues()
    if not owned:
        return [], 0
    ids = client.successful_runs(runs + 2)  # margin for runs that finish mid-flight
    if len(ids) < runs:
        raise GuardError(f'only {len(ids)} successful monitoring runs are available '
                         f'({runs} are required)')
    run_ids = ids[:runs]
    live = [vt.parse_alert(alert) for alert in alerts]
    categories = {f.category for f in live if f.category}
    categories |= {key_category(key) for _, key, _ in owned}
    reports = [client.category_reports(run_id, categories) for run_id in run_ids]
    drift = snapshot_drift(live, reports[0])
    if drift:
        raise GuardError('the alert snapshot disagrees with the newest run:\n  '
                         + '\n  '.join(drift[:10]))
    planned, _ = vt.plan(alerts)
    open_numbers = {}
    for number, key, _ in owned:
        open_numbers.setdefault(key, number)
    actions = classify_stale(owned, planned, live, reports, open_numbers)
    closed = 0
    for action in actions:
        if action['action'] != 'close':
            continue
        if max_mutations is not None and client.mutations >= max_mutations:
            action['action'] = 'defer'
            action['reason'] = 'mutation budget exhausted'
            continue
        if client.close(action['number'], close_comment(action, run_ids)):
            closed += 1
        elif client.dry_run:
            action['planned'] = True
    return actions, closed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--repo', default='', help='OWNER/REPO (default: $GITHUB_REPOSITORY)')
    parser.add_argument('--apply', action='store_true',
                        help='close the issues the guards cleared; without it nothing is mutated')
    parser.add_argument('--alerts-file', type=argparse.FileType('r'),
                        help='read alerts from a JSON file instead of the API')
    parser.add_argument('--runs', type=int, default=2,
                        help='consecutive successful monitoring runs required as evidence')
    parser.add_argument('--max-mutations', type=int, default=60,
                        help='cap close calls this run; the rest defers to the next')
    parser.add_argument('--pace', type=float, default=1.5,
                        help='seconds of pacing between content writes')
    args = parser.parse_args(argv)
    if args.runs < 2:
        parser.error('--runs must be at least 2: a single run is not two consecutive observations')
    repo = args.repo or os.environ.get('GITHUB_REPOSITORY', '')
    if not repo:
        parser.error('--repo or GITHUB_REPOSITORY is required')
    alerts = json.load(args.alerts_file) if args.alerts_file else None
    client = Cleaner(repo, dry_run=not args.apply, pace=args.pace)
    try:
        actions, closed = run(client, runs=args.runs,
                              max_mutations=args.max_mutations, alerts=alerts)
    except GuardError as error:
        print(f'guard: {error}', file=sys.stderr)
        print('nothing was closed', file=sys.stderr)
        return 1
    for action in actions:
        verb = action['action']
        if verb == 'close' and not args.apply:
            verb = 'plan close'
        suffix = action.get('reason', '')
        if action.get('refs'):
            suffix += '; ' + ', '.join(f'{r} -> #{n}' for r, n in sorted(action['refs'].items()))
        print(f"{verb}: #{action['number']} {action['key']}"
              + (f" ({suffix})" if suffix else ''))
    counts = {}
    for action in actions:
        counts[action['action']] = counts.get(action['action'], 0) + 1
    print(f"ledger {len(actions)} issue(s): " +
          ', '.join(f'{count} {verb}' for verb, count in sorted(counts.items())) +
          f'; {closed} closed' + ('' if args.apply else ' (dry run: no mutation without --apply)'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
