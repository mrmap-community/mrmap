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
    trivy-<category> artifacts, not from memory) must all have an open alert
    carrying the same rule on the same category whenever the snapshot knows
    that category; a finding without one means the snapshot is stale - abort;
  * every closure is proven by the issue's own scan category: that category
    must have produced an artifact in both most recent successful develop runs
    (the job really ran and really uploaded) and the artifact must report none
    of the issue's rules. This gates `fixed` (no rule of the issue is still an
    open alert) and `moved` (every still-open rule is demonstrably tracked by
    exactly one other ledger issue, which is then referenced in the comment)
    alike: a rule open on another lane does not excuse the issue's own lane
    from proving absence. Several candidate trackers is ambiguity, and
    ambiguity defers;
  * a C key names no scan category, so the category that must prove the
    finding gone is derived from what the open alerts still report for the
    C image; unknown or several candidate categories defer - missing evidence
    is not evidence of remediation;
  * the LOW/UNKNOWN summary issue and every undecidable case are deferred to a
    human instead of being closed.

Consolidated umbrella issues close when their PR merges, but GitHub does not
read closing keywords across issues, so the ledger children stay open. The
--umbrella file carries the audited evidence for those children:

    {"2345": {"pr": 2366, "merged_at": "2026-12-20T10:00:00Z",
               "children": [{"number": 1201, "rules": ["CVE-2026-0001"]}]}}

Only children named in the file may ever close, their body rules must agree
with the file, and the two evidence runs must both postdate the umbrella's
merged_at - a scan that finished before the merge cannot show the merge
fixed anything (both runs reviewed during the #2378 diagnosis predated their
merges). Issues outside the file are reported and never touched.

Usage (plan is read-only; --apply closes):

    python3 scripts/vuln_ledger_cleanup.py [--repo OWNER/REPO] [--apply]
        [--max-mutations 60] [--runs 2] [--pace 1.5] [--alerts-file F]
        [--umbrella FILE]
"""

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime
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


def trusted_categories(key, live):
    """The scan categories the evidence trusts for this key.

    B and D keys name their category in the key. A C key names none, so its
    category can only be derived from what the open alerts still report on the
    C image: that is trusted evidence of which lane really scans the target.
    None or several candidates is ambiguity - missing evidence is not evidence
    of remediation - so classify_stale defers instead of guessing."""
    category = key_category(key)
    if category:
        return [category]
    target = key_target(key)
    if target is None:
        return []
    return sorted({f.category for f in live if f.category and f.target == target})


def rules_in(body):
    return set(RULE_RE.findall(body or ''))


def snapshot_drift(live, reports_newest):
    """Findings the newest successful run reported but that have no open alert.

    GitHub closes an alert the moment a run's SARIF omits it, so between runs
    the two views must agree. Anything missing here means the alert snapshot
    predates the run or lost data on the way in - the exact failure that made
    the December 2026 manual cleanup close 33 issues in error. Where the
    snapshot carries alerts of a category, the comparison is by (rule,
    category): a rule the run reports on a lane with no alert on that lane is
    drift, even if the same rule is open on another lane - GitHub identifies
    an alert by tool, rule and location, and a shared rule's presence on a
    foreign lane must not make a missing own-lane alert invisible. For a
    category the snapshot cannot attribute (no alert of it at all), only the
    rule's existence is dependable, so the fallback there stays rule-id-only."""
    live_rules = {f.rule for f in live}
    live_pairs = {(f.rule, f.category) for f in live if f.category}
    known_categories = {f.category for f in live if f.category}
    drift = []
    for category, rules in sorted(reports_newest.items()):
        for rule in sorted(rules):
            missing = ((rule, category) not in live_pairs if category in known_categories
                       else rule not in live_rules)
            if missing:
                drift.append(f'{rule} reported by the newest run for {category} '
                             f'has no open alert')
    return drift


def _find_refs(rule, planned, open_numbers, category):
    """Numbers of the open ledger issues that track this rule on a different
    category, an empty set when no planned issue tracks it. Several numbers
    mean the moved finding has no single authoritative tracker; the caller
    must not close against one of them on a guess."""
    refs = set()
    for item in planned:
        if item['key'] == vt.key_for('summary'):
            continue
        if item['key'] not in open_numbers:
            continue
        for finding in item['alerts']:
            if finding.rule == rule and finding.category != category:
                refs.add(open_numbers[item['key']])
    return refs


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
        refs = {}
        blocked = ambiguous = None
        for rule in still_elsewhere:
            candidates = _find_refs(rule, planned, open_numbers, category)
            if not candidates:
                blocked = f'{rule} is open elsewhere but no ledger issue tracks it'
                break
            if len(candidates) > 1:
                tracked = ', '.join(f'#{n}' for n in sorted(candidates))
                ambiguous = (f'{rule} could belong to more than one tracking '
                             f'issue ({tracked}); ambiguous')
                break
            refs[rule] = next(iter(candidates))
        if blocked:
            actions.append({'number': number, 'key': key, 'action': 'blocked',
                            'reason': blocked})
            continue
        if ambiguous:
            actions.append({'number': number, 'key': key, 'action': 'defer',
                            'reason': ambiguous})
            continue
        # Every closure - fixed and moved alike - is proven on the issue's own
        # scan lane: the category must have produced an artifact in every run
        # of the window and must report none of the issue's rules. A rule that
        # is still open on another lane does not excuse the own lane from
        # proving absence; otherwise a stale or lost own-lane snapshot closes
        # the issue while its own scans still report the finding.
        categories = trusted_categories(key, live)
        if len(categories) != 1:
            actions.append({'number': number, 'key': key, 'action': 'defer',
                            'reason': 'the scan category that must prove the '
                                      'finding gone is unknown or ambiguous'})
            continue
        own = categories[0]
        gone_ok = all(own in report and not rules & report[own]
                      for report in reports)
        if gone and not category:
            # A C key groups by image, and the same image can be scanned
            # under several categories: the gone rule must be absent from every
            # downloaded artifact, not just from the derived lane.
            gone_ok = gone_ok and not rules & seen_in_runs
        if not gone_ok:
            actions.append({'number': number, 'key': key, 'action': 'defer',
                            'reason': 'no artifact evidence from two consecutive runs'})
            continue
        action = 'close'
        reason = 'moved to another target' if still_elsewhere else 'fixed on this target'
        actions.append({'number': number, 'key': key, 'action': action,
                        'reason': reason, 'refs': refs})
    return actions


def close_comment(action, run_ids, repo=''):
    """The evidence statement the close leaves behind."""
    runs = ' and '.join(f'run {r}' for r in run_ids)
    lines = [f'Closing from evidence: the daily Vulnerability monitoring has not '
             f'reported any of these findings on this target across the two most '
             f'recent successful runs ({runs}), and no open alert names them here.']
    if action.get('refs'):
        tracked = ', '.join(f'{rule} in #{n}' for rule, n in sorted(action['refs'].items()))
        lines.append(f'Still open on another scanned target, tracked there: {tracked}.')
    if action.get('pr'):
        pr = (f'[PR #{action["pr"]}](https://github.com/{repo}/pull/{action["pr"]})'
              if repo else f'PR #{action["pr"]}')
        umbrella = (f' under umbrella issue #{action["umbrella"]}'
                    if action.get('umbrella') else '')
        lines.append(f'Consolidated remediation merged in {pr}{umbrella}; both runs '
                     f'above are successful develop scans that postdate that merge.')
    lines.append('If a finding returns to this target, Code Scanning and the triage '
                 'ledger will surface it again.')
    return '\n'.join(lines)


def parse_timestamp(value):
    """gh's ISO timestamps to aware datetimes; None when unparseable."""
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None


def post_merge_runs(entries, runs, merged_at):
    """The newest `runs` successful run entries that postdate the umbrella merge.

    A scan that finished before the merge cannot show that the merge fixed
    anything - both historical runs reviewed during the #2378 diagnosis
    predated their merges - so fewer than `runs` post-merge observations is a
    guard failure, not a reason to fall back on stale scans."""
    boundary = parse_timestamp(merged_at)
    if boundary is None:
        raise GuardError(f'umbrella merged_at {merged_at!r} is not an ISO timestamp')
    after = [entry for entry in entries
             if (seen := parse_timestamp(entry.get('createdAt'))) and seen > boundary]
    if len(after) < runs:
        raise GuardError(
            f'only {len(after)} successful monitoring run(s) postdate the merge '
            f'at {merged_at}; {runs} are required and pre-merge scans are not evidence')
    return after[:runs]


def load_umbrella(path):
    """Parse and validate the audited umbrella evidence file, keyed by
    umbrella number. Children may be bare numbers or {number, rules} maps;
    no child may be claimed by two umbrellas."""
    data = json.loads(Path(path).read_text())
    if not isinstance(data, dict) or not data:
        raise ValueError('the umbrella file must map umbrella numbers to evidence')
    spec, claimed = {}, set()
    for number, item in sorted(data.items(), key=lambda kv: int(kv[0])):
        umbrella = int(number)
        merged_at = item.get('merged_at')
        if parse_timestamp(merged_at) is None:
            raise ValueError(f'umbrella {umbrella}: merged_at {merged_at!r} '
                             f'is not an ISO timestamp')
        pr = int(item['pr'])
        children = []
        for child in item.get('children') or []:
            if isinstance(child, dict):
                child_number, rules = int(child['number']), sorted(child.get('rules') or [])
            else:
                child_number, rules = int(child), []
            if child_number in claimed:
                raise ValueError(f'child {child_number} is claimed by two umbrellas')
            claimed.add(child_number)
            children.append({'number': child_number, 'rules': rules})
        if not children:
            raise ValueError(f'umbrella {umbrella}: no children to reconcile')
        spec[umbrella] = {'pr': pr, 'merged_at': merged_at, 'children': children}
    return spec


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
                            '--branch', 'develop',
                            '--limit', str(limit),
                            '--json', 'databaseId,createdAt,headBranch'])
        # gh lists newest first; the merge gate below depends on that order.
        # --branch filters server-side; the headBranch re-check keeps a
        # workflow_dispatch run from another branch out of the evidence window,
        # and an entry the listing cannot attribute to develop is not evidence.
        return [{'id': run['databaseId'], 'createdAt': run.get('createdAt', '')}
                for run in json.loads(output) if run.get('headBranch') == 'develop']

    def category_reports(self, run_id, categories):
        """category -> rule ids for each run whose artifact exists. A category
        without an artifact is simply absent; classify_stale treats that
        absence of evidence per the fail-closed rule."""
        reports = {}
        with tempfile.TemporaryDirectory(prefix=f'vuln-ledger-{run_id}-') as tmp:
            out = Path(tmp)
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
                if not data.get('Results'):
                    # An empty inventory proves the job uploaded nothing analyzed for
                    # this category: absence of evidence, not a clean scan.
                    continue
                reports[category] = {v.get('VulnerabilityID')
                                     for res in data['Results']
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

def run(client, runs=2, max_mutations=None, alerts=None, umbrella=None):
    """Returns (actions, closed_count). Raises GuardError before any mutation
    when a guard does not trust the evidence.

    umbrella: the parsed evidence of load_umbrella. When given, only the
    verified children may close, each umbrella's evidence window must consist
    of `runs` successful develop scans that postdate its merge, and every
    other owned issue is reported as kept - the run closes no unrelated issue.
    Already-closed children report as kept, so a repeat run is a no-op."""
    if alerts is None:
        alerts = client.open_alerts()
        # Two immediate reads: a snapshot that moves under us is not evidence.
        second = {(a['number'], a.get('state')) for a in client.open_alerts()}
        if {(a['number'], a.get('state')) for a in alerts} != second:
            raise GuardError('the open alert list changed between two immediate reads')
    if not alerts and not isinstance(alerts, list):
        raise GuardError('the alert list could not be read')
    owned = client.owned_issues()
    if not owned and umbrella is None:
        return [], 0
    limit = runs + 2 if umbrella is None else min(100, runs * (len(umbrella) + 1) + 2)
    entries = client.successful_runs(limit)  # margin for runs that finish mid-flight
    if len(entries) < runs:
        raise GuardError(f'only {len(entries)} successful monitoring runs are available '
                         f'({runs} are required)')
    live = [vt.parse_alert(alert) for alert in alerts]
    categories = {f.category for f in live if f.category}
    # key_category is '' for C keys and the summary key: an empty category
    # would only ever provoke a failing download of the artifact name "trivy-".
    categories |= {c for _, key, _ in owned if (c := key_category(key))}
    for _, key, _ in owned:
        categories |= set(trusted_categories(key, live))
    reports_cache = {}

    def window_reports(window):
        """One category -> rule ids mapping per run entry, newest first.
        Downloads are cached per run, so a repeat umbrella pass is cheap."""
        reports = []
        for entry in window:
            if entry['id'] not in reports_cache:
                reports_cache[entry['id']] = client.category_reports(entry['id'], categories)
            reports.append(reports_cache[entry['id']])
        return reports

    drift = snapshot_drift(live, window_reports(entries[:1])[0])
    if drift:
        raise GuardError('the alert snapshot disagrees with the newest run:\n  '
                         + '\n  '.join(drift[:10]))
    planned, _ = vt.plan(alerts)
    open_numbers = {}
    for number, key, _ in owned:
        open_numbers.setdefault(key, number)
    owned_by_number = {number: (number, key, body) for number, key, body in owned}
    actions, closeable = [], []  # closeable: (action, run_ids) in close order

    def collect(group_owned, window, merge=None):
        for action in classify_stale(group_owned, planned, live,
                                     window_reports(window), open_numbers):
            actions.append(action)
            if action['action'] != 'close':
                continue
            if merge:
                action['pr'], action['umbrella'] = merge
            closeable.append((action, [entry['id'] for entry in window]))

    if umbrella is None:
        collect(owned, entries[:runs])
    else:
        claimed = {}
        for umbrella_no, spec in umbrella.items():
            for child in spec['children']:
                claimed[child['number']] = (umbrella_no, child)
        for number, key, _ in sorted(owned):
            if number not in claimed:
                actions.append({'number': number, 'key': key, 'action': 'keep',
                                'reason': 'outside the verified umbrella scope'})
        deferred = set()
        for number, (umbrella_no, child) in sorted(claimed.items()):
            if number not in owned_by_number:
                actions.append({'number': number, 'key': f'umbrella#{umbrella_no}',
                                'action': 'keep',
                                'reason': 'not open: already closed or never a ledger issue'})
                continue
            _, key, body = owned_by_number[number]
            if child['rules'] and sorted(rules_in(body)) != child['rules']:
                actions.append({'number': number, 'key': key, 'action': 'defer',
                                'reason': 'body rules conflict with the umbrella evidence'})
                deferred.add(number)
        for umbrella_no, spec in sorted(umbrella.items()):
            group = [owned_by_number[child['number']] for child in spec['children']
                     if child['number'] in owned_by_number
                     and child['number'] not in deferred]
            if not group:
                continue
            window = post_merge_runs(entries, runs, spec['merged_at'])
            collect(group, window, merge=(spec['pr'], umbrella_no))

    closed = 0
    for action, run_ids in closeable:
        if max_mutations is not None and client.mutations >= max_mutations:
            action['action'] = 'defer'
            action['reason'] = 'mutation budget exhausted'
            continue
        if client.close(action['number'], close_comment(action, run_ids, client.repo)):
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
    parser.add_argument('--umbrella', type=Path,
                        help='JSON file of audited umbrella merge evidence; only its '
                             'children may close and their runs must postdate the merge')
    args = parser.parse_args(argv)
    if args.runs < 2:
        parser.error('--runs must be at least 2: a single run is not two consecutive observations')
    repo = args.repo or os.environ.get('GITHUB_REPOSITORY', '')
    if not repo:
        parser.error('--repo or GITHUB_REPOSITORY is required')
    alerts = json.load(args.alerts_file) if args.alerts_file else None
    umbrella = None
    if args.umbrella:
        try:
            umbrella = load_umbrella(args.umbrella)
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.error(f'--umbrella: {error}')
    client = Cleaner(repo, dry_run=not args.apply, pace=args.pace)
    try:
        actions, closed = run(client, runs=args.runs,
                              max_mutations=args.max_mutations, alerts=alerts,
                              umbrella=umbrella)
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
        if action.get('pr'):
            suffix += f"; merged in PR #{action['pr']} (umbrella #{action['umbrella']})"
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
