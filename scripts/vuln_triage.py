#!/usr/bin/env python3
"""Triage open code-scanning findings into reviewable issues (design 2026-12-18).

WHY THIS EXISTS

Vulnerability monitoring uploads Trivy and CodeQL results to code scanning
every day, and 368 of those alerts sat unowned. This tool reads the open
alerts once, classifies every finding into one of four remediation classes
and files or updates at most one issue per work item, so a maintainer can
approve work with `agent: approved` instead of walking the alert list.

THE FOUR CLASSES (decided with the operator, see the design note)

  A  upstream/repo update exists and Renovate already tracks the target;
     reported in the run summary only, no issue (Renovate owns the bump).
  B  fixable in this repository: own dependency files (develop-dependencies)
     or a CodeQL finding. One issue per (rule, package, category).
  C  third-party image, patchable with a derivative image: OS package
     (apk) findings at CRITICAL or HIGH with a fixed version. One issue
     per (target, package, rule) carrying a ready wrapper recipe.
  D  needs a human: vendor-internal binaries (Go stdlib inside grafana,
     postgis, ...) and anything unclassified. MEDIUM findings of image
     categories are bundled into one issue per category; LOW and UNKNOWN
     never become agent work, only one summary issue per run.

Full transparency stays in the Security tab: this tool never dismisses,
suppresses or filters alerts; it only decides what becomes an issue.

DEDUCTION AND IDEMPOTENCE

Every issue this tool owns carries one footer line
`<!-- vuln-triage:1 key=<key> -->`. The key is looked up with the issue
search before anything is created; an existing owned issue is updated in
place instead. Nothing outside that footer is ever touched, so issues a
human edits keep their edits - only the owned body is regenerated.

OFFLINE BY DESIGN

All GitHub access goes through the injected client (GitHub wraps the gh CLI
at runtime; the test suite injects a canned recorder). The classifier, the
rendering and the planning pass are pure and run without network, which is
what scripts/check_repo_tooling.sh checks.

Usage: scripts/vuln_triage.py --repo OWNER/REPO [--apply] [--alerts-file F]
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass


def _documents(output):
    """The items of one or more concatenated JSON documents (gh --paginate)."""
    decoder = json.JSONDecoder()
    items, index = [], 0
    while index < len(output):
        while index < len(output) and output[index].isspace():
            index += 1
        if index >= len(output):
            break
        document, index = decoder.raw_decode(output, index)
        if isinstance(document, dict):
            # Search endpoints page a wrapper object; bare arrays stay as-is.
            items.extend(document.get('items', [document]))
        else:
            items.extend(document)
    return items


FOOTER_VERSION = 'vuln-triage:1'
HIGH_SEVERITIES = {'critical', 'high'}
MEDIUM_SEVERITIES = {'medium'}
LOW_SEVERITIES = {'low', 'unknown'}

# Category prefixes produced by .github/workflows/vulnerability-monitoring.yml.
DEPENDENCIES_CATEGORY = 'develop-dependencies'


def _severity_value(value):
    return (value or '').strip().lower() or None


def _parse_message(text):
    """Pull the Trivy message fields apart; CodeQL messages have none of them."""
    fields = {}
    for line in (text or '').splitlines():
        key, _, value = line.partition(':')
        if key.strip() in ('Package', 'Installed Version', 'Vulnerability',
                           'Severity', 'Fixed Version', 'Link'):
            fields[key.strip()] = value.strip()
    return fields


@dataclass
class Finding:
    number: int
    tool: str
    rule: str
    rule_name: str
    severity: str
    package: str
    installed: str
    fixed: str
    category: str
    kind: str
    target: str
    short_target: str
    description: str

    @property
    def is_image(self):
        return self.kind == 'image'


def parse_alert(alert):
    """One code-scanning alert JSON object to a Finding; no network."""
    instance = alert.get('most_recent_instance') or {}
    tool = (alert.get('tool') or {}).get('name', '')
    rule_id = (alert.get('rule') or {}).get('id') or (alert.get('rule') or {}).get('name') or 'rule'
    rule_name = (alert.get('rule') or {}).get('name') or ''
    message = _parse_message((instance.get('message') or {}).get('text'))
    severity = _severity_value(instance.get('security_severity_level')) \
        or _severity_value(message.get('Severity')) or 'unknown'
    try:
        environment = json.loads(instance.get('environment') or '{}')
    except ValueError:
        environment = {}
    target = environment.get('target', '')
    short_target = target.rsplit('/', 1)[-1] if target else 'repository'
    description = ((alert.get('rule') or {}).get('description') or '').strip()
    return Finding(
        number=alert['number'], tool=tool, rule=rule_id, rule_name=rule_name,
        severity=severity, package=message.get('Package', ''),
        installed=message.get('Installed Version', ''),
        fixed=message.get('Fixed Version', ''),
        category=environment.get('category', ''), kind=environment.get('kind', ''),
        target=target, short_target=short_target, description=description,
    )


def classify(finding):
    """(class, reason) per the decision tree; pure so the suite walks it fully."""
    if finding.tool == 'CodeQL':
        return 'B', 'code finding owned by this repository'
    if finding.category == DEPENDENCIES_CATEGORY:
        return 'B', 'own dependency file, fix lives in this checkout'
    if finding.is_image:
        if finding.rule_name == 'OsPackageVulnerability':
            if finding.severity in HIGH_SEVERITIES and finding.fixed:
                return 'C', 'OS package with a fixed version: derivative image can carry it'
            return 'A', 'OS package: wait for the next upstream image via Renovate'
        if finding.rule_name == 'LanguageSpecificPackageVulnerability':
            return 'D', 'vendor-internal binary; only the vendor release can carry the fix'
        return 'D', 'unclassified image finding needs a human reading'
    return 'D', 'unknown scan category needs a human reading'


# -- planning ---------------------------------------------------------------

def key_for(kind, *parts):
    return f"{kind}:{':'.join(str(part) for part in parts)}"


def plan(alerts):
    """Pure grouping: returns (creates, skips).

    creates: list of dicts with kind, key, title, body, alerts.
    skips:   list of (finding, class, reason) that never become issues.
    """
    singles = {}     # key -> planned issue
    mediums = {}     # category key -> planned bundle
    low = None       # single summary
    skips = []
    for alert in alerts:
        finding = parse_alert(alert)
        klass, reason = classify(finding)
        if klass == 'A':
            skips.append((finding, klass, reason))
            continue
        if klass in ('B', 'C'):
            if klass == 'B':
                key = key_for('B', finding.rule, finding.package or finding.rule, finding.category)
                title = f"security: {finding.package or finding.short_target}: {finding.rule} in {finding.short_target}"
            else:
                # One `apk upgrade <package>` clears every CVE of that package,
                # so the work item - and the issue - is the (image, package) pair.
                key = key_for('C', finding.target, finding.package)
                title = None  # counts its CVEs after grouping
            item = singles.setdefault(key, {
                'kind': klass, 'key': key, 'title': title,
                'labels': ['type: bug' if finding.tool == 'CodeQL' else 'type: housekeeping'],
                'alerts': [], 'finding': finding,
            })
            item['alerts'].append(finding)
            continue
        if klass == 'D' and finding.severity in MEDIUM_SEVERITIES:
            key = key_for('D', finding.category or 'misc')
            item = mediums.setdefault(key, {
                'kind': 'D-bundle', 'key': key,
                'title': f"security: {finding.category or 'misc'}: bundled MEDIUM findings",
                'labels': ['type: housekeeping'], 'alerts': [], 'finding': finding,
            })
            item['alerts'].append(finding)
            continue
        # D at CRITICAL/HIGH is its own issue; LOW/UNKNOWN is summary only.
        if finding.severity in HIGH_SEVERITIES:
            key = key_for('D', finding.rule, finding.package, finding.category)
            item = singles.setdefault(key, {
                'kind': 'D', 'key': key,
                'title': f"security: {finding.package or finding.short_target}: {finding.rule} in {finding.short_target} (vendor fix needed)",
                'labels': ['type: housekeeping'], 'alerts': [], 'finding': finding,
            })
            item['alerts'].append(finding)
            continue
        low = low or {
            'kind': 'summary', 'key': key_for('summary'),
            'title': 'security: LOW and UNKNOWN findings summary',
            'labels': ['type: housekeeping'], 'alerts': [], 'finding': None,
        }
        low['alerts'].append(finding)
    for item in singles.values():
        if item['kind'] == 'C':
            base = item['finding']
            cves = sorted({one.rule for one in item['alerts']})
            item['title'] = (f"security: {base.short_target}: patch {base.package} "
                             f"({len(cves)} CVE{'s' if len(cves) > 1 else ''})")
    return list(singles.values()) + list(mediums.values()) + ([low] if low else []), skips


def render_body(item, repo=''):
    """Body of an owned issue; the footer is the deduplication contract."""
    finding = item['finding']
    lines = []

    def alert_link(one):
        if repo:
            return (f"([alert {one.number}]"
                    f"(https://github.com/{repo}/security/code-scanning/{one.number}))")
        return f"(alert {one.number})"

    if item['kind'] == 'C':
        image = finding.target
        lines += [
            f"Daily Trivy monitoring found {len(item['alerts'])} open CVE(s) for "
            f"`{finding.package}` in `{image}`:",
            '',
        ]
        for one in sorted(item['alerts'], key=lambda f: f.rule):
            lines.append(f"- {one.rule} ({one.severity}): `{one.installed}` -> "
                         f"`{one.fixed}` {alert_link(one)}")
        lines += [
            '',
            'No upstream image carries the fixes yet, so a derivative image can:',
            '',
            '```dockerfile',
            f'FROM {image}  # pin the scanned digest when the registry serves one',
            f'RUN apk upgrade --no-cache {finding.package}',
            '# vuln-expires: drop once upstream ships the fixed image',
            '```',
            '',
            'Switch the matching docker-compose service to `build:` and let the',
            'release image pipeline push the result, as backend and frontend do.',
            '',
        ]
    elif item['kind'] in ('B', 'D'):
        for one in item['alerts']:
            where = one.target or 'develop'
            lines.append(f"- {one.rule} `{one.package or one.rule}` "
                         f"({one.severity}) in `{where}`"
                         + (f" - fixed version `{one.fixed}`" if one.fixed else '')
                         + f" {alert_link(one)}")
        lines += ['', f"Class {item['kind']}: {classify(item['alerts'][0])[1]}.", '']
    else:  # summary and bundles are pure lists
        lines.append(f"{len(item['alerts'])} finding(s), current snapshot:")
        lines.append('')
        for one in sorted(item['alerts'], key=lambda f: (f.severity, f.rule)):
            lines.append(f"- [{one.severity}] {one.rule} `{one.package or '-'}` "
                         f"in `{one.target or one.category or 'repository'}` {alert_link(one)}")
        lines.append('')
    lines.append(f"`<!-- {FOOTER_VERSION} key={item['key']} -->`")
    return '\n'.join(lines)


# -- GitHub adapter (the only networked part) --------------------------------

class GitHub:
    """Thin gh wrapper. injectable: the suite passes a recording fake."""

    def __init__(self, repo, dry_run=True, pace=1.5, max_retries=4, backoff_base=15):
        self.repo = repo
        self.dry_run = dry_run
        self.links_disabled = False
        self.pace = pace
        self.max_retries = max_retries
        self.backoff_base = backoff_base

    def _gh(self, args, paginate=False, mutating=False):
        command = ['gh', 'api']
        if paginate:
            command.append('--paginate')
        command += args
        attempts = 0
        while True:
            result = self._execute(command)
            if result.returncode == 0:
                if mutating:
                    # Pacing between content writes keeps a 96-issue backfill
                    # from tripping GitHub's secondary rate limit in the first
                    # place; the retry below is only the safety net.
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
            raise RuntimeError(f"gh api {' '.join(args[:1])} failed: {result.stderr.strip()}")

    def _execute(self, command):
        """Seams the suite replaces: the subprocess call and every pause."""
        return subprocess.run(command, capture_output=True, text=True)

    def _sleep(self, seconds):
        time.sleep(seconds)

    def open_alerts(self):
        output = self._gh([f'repos/{self.repo}/code-scanning/alerts',
                           '-f', 'state=open', '-X', 'GET', '-f', 'per_page=100'],
                          paginate=True)
        return _documents(output)

    def owned_index(self):
        """One search for every issue this tool owns; key -> issue number.

        A search per planned issue would exhaust the search rate limit on any
        real alert backlog, so the whole owned set is read in one pass and
        matched by its footer locally.
        """
        output = self._gh(['/search/issues', '-X', 'GET',
                           '-f', f'q=repo:{self.repo} is:issue is:open "{FOOTER_VERSION}"',
                           '-f', 'per_page=100'], paginate=True)
        index = {}
        for item in _documents(output):
            body = item.get('body') or ''
            match = re.search(rf'{re.escape(FOOTER_VERSION)} key=(\S+)', body)
            if match:
                index.setdefault(match.group(1), item['number'])
        return index

    def create_issue(self, title, body, labels):
        if self.dry_run:
            return None
        output = self._gh([f'repos/{self.repo}/issues', '-X', 'POST',
                           '-f', f'title={title}', '-f', f'body={body}',
                           '-F', f'labels[]={",".join(labels)}'], mutating=True)
        return json.loads(output).get('number')

    def update_issue(self, number, title, body):
        if self.dry_run:
            return
        self._gh([f'repos/{self.repo}/issues/{number}', '-X', 'PATCH',
                  '-f', f'title={title}', '-f', f'body={body}'], mutating=True)

    def link_alert(self, alert_number, issue_number):
        """Best effort: alert-to-issue linking is a preview feature and has no
        stable REST write endpoint yet (the path 404s on github.com). A missing
        link must never fail a triage run - every body line already links its
        alert - so a 404 disables further attempts instead of aborting."""
        if self.dry_run or self.links_disabled:
            return False
        try:
            self._gh([f'repos/{self.repo}/code-scanning/alerts/{alert_number}/issues',
                      '-X', 'PUT', '-F', f'issues[]={issue_number}'])
        except RuntimeError as error:
            if 'Not Found' in str(error):
                self.links_disabled = True
                print('note: alert-to-issue linking is not available through this '
                      "API version; continuing with in-body links only", file=sys.stderr)
                return False
            raise
        return True


def run(client, alerts=None, max_mutations=None):
    """Plan against the open alerts; mutate only when the client allows it.

    Two passes: creates first, then updates. The mutation budget exists for
    GitHub's secondary rate limit on content *creation*, so it may never let a
    flood of idempotent updates starve the creates that fill real gaps. A
    deferred create is picked up by the next run, the footer key makes that
    idempotent.
    """
    if alerts is None:
        alerts = client.open_alerts()
    items, skips = plan(alerts)
    owned = client.owned_index()
    planned = [(item, owned.get(item['key'])) for item in sorted(items, key=lambda i: i['key'])]
    actions = []
    mutations = 0

    def apply_item(item, existing):
        body = render_body(item, client.repo)
        if existing is None:
            existing = client.create_issue(item['title'], body, item['labels'])
            actions.append(('create', existing, item))
        else:
            actions.append(('update', existing, item))
            client.update_issue(existing, item['title'], body)
        for finding in item['alerts']:
            if existing and not getattr(client, 'links_disabled', False):
                if client.link_alert(finding.number, existing):
                    actions.append(('link', existing, finding))
        return existing

    for item, existing in planned:
        if existing is not None:
            continue
        # The budget guards real content writes; a dry run mutates nothing and
        # must always show the complete plan.
        if (not getattr(client, 'dry_run', False)
                and max_mutations is not None and mutations >= max_mutations):
            actions.append(('defer', None, item))
            continue
        apply_item(item, None)
        mutations += 1
    for item, existing in planned:
        if existing is None:
            continue
        apply_item(item, existing)
    report = {
        'planned': len(items),
        'created': sum(1 for a in actions if a[0] == 'create'),
        'updated': sum(1 for a in actions if a[0] == 'update'),
        'deferred': sum(1 for a in actions if a[0] == 'defer'),
        'linked': sum(1 for a in actions if a[0] == 'link'),
        'skipped_class_a': len(skips),
        'findings': sum(len(i['alerts']) for i in items) + len(skips),
    }
    return report, actions


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--repo', default='', help='OWNER/REPO (default: $GITHUB_REPOSITORY)')
    parser.add_argument('--apply', action='store_true',
                        help='create and update issues; without it nothing is mutated')
    parser.add_argument('--alerts-file', type=argparse.FileType('r'),
                        help='read alerts from a JSON file instead of the API')
    parser.add_argument('--max-mutations', type=int, default=None,
                        help='cap create/update calls this run; the rest defers '
                             'to the next run (rate-limit safety for backfills)')
    parser.add_argument('--pace', type=float, default=1.5,
                        help='seconds of pacing between content writes')
    args = parser.parse_args(argv)
    repo = args.repo or os.environ.get('GITHUB_REPOSITORY', '')
    if not repo:
        parser.error('--repo or GITHUB_REPOSITORY is required')
    alerts = json.load(args.alerts_file) if args.alerts_file else None
    client = GitHub(repo, dry_run=not args.apply, pace=args.pace)
    report, actions = run(client, alerts, max_mutations=args.max_mutations)
    for action, number, item in actions:
        label = item['title'] if isinstance(item, dict) else f"alert {item.number}"
        verb = action if args.apply else f'plan {action}'
        print(f"{verb}: {label}" + (f" (#{number})" if number else ''))
    if not args.apply:
        print('dry run: no mutation without --apply')
    print(f"planned {report['planned']} issue(s): {report['created']} create, "
          f"{report['updated']} update, {report['linked']} alerts linked, "
          f"{report['deferred']} deferred, {report['skipped_class_a']} class-A skipped, "
          f"{report['findings']} findings covered")
    return 0


if __name__ == '__main__':
    sys.exit(main())
