#!/usr/bin/env python3
"""Scan the daily image archives for native libraries no package database knows.

WHY THIS EXISTS

Vulnerability monitoring scans each production image with Trivy, which reads
what a package database declares. V2 (#1971,
docs/source/development/security-scanner-benchmark.rst) recorded that a
bundled decoder such as the Brotli in `Pillow-13.0.0` (GHSA-9v8h-qqgm-4m35: an
upstream fix a vendor backport label cannot express) is no OS or Python package
any list names, and that Trivy documents no shared-library version
fingerprinting for it. Of the candidates it examined, Early Light was the one
whose documented mechanism - a fingerprinting detector per library family -
reaches that class, and it was selected as the complement; its decisive case
rows (C4, C6) are still open for the maintainers. This lane runs that detector
over the bytes of the images the monitoring matrix already pulled, so the class
is observed daily instead of never, and it is advisory until those rows are
filled in.

WHAT IS SCANNED, AND HOW

The lane reuses the `docker save` archive of the Trivy lane and hands it to the
scanner's documented archive input (`scan image docker-archive:FILE`). Nothing
in the scanned image is executed, no Docker socket reaches the scanner, and the
scanner runs from a digest-pinned image whose release attestation is verified
before the container starts. The architecture and the image reference come from
the matrix, so a native finding describes the same bytes Trivy described.

WHAT THIS DOES NOT DO

- It never gates a release: like the benchmark, the lane is advisory, and a
  broken lane is a warning annotation, never a red job. A red job would skip
  the triage workflow, and the alert lifecycle matters more than this lane.
- It never publishes a SARIF for a scan that did not finish. GitHub closes the
  alerts of an upload category that re-uploads, so an empty report from a
  failed scan would silently close real findings. Only a scan that settled
  every target - clean or with findings - is uploaded; an unknown or failed
  scan says so in the job summary and leaves the previous alerts alone.
- It does not decide anything Trivy already decides. Its SARIF carries its own
  tool name and its own `earlylight-` upload category, so it cannot clear,
  merge with or outrank a Trivy alert.

OFFLINE BY DESIGN

`classify`, `sarif` and `render_summary` are pure, and `scan` reaches the
container through an injected runner, so scripts/test_vuln_native_scan.py
checks the whole policy without Docker, without network and without ever
running the scanner. The workflow wiring lives here too: `.github` is
maintainer-owned, so `workflow-patch` prints the exact patch. `--check` is
the fail-closed CI contract: a lane that is applied and wrong exits 1, and a
lane that is not applied exits 1 as well unless the committed holdback window
scripts/native_lane_holdback.json is present, complete and not expired. The
window - not silence - is what holds the lane back while the benchmark rows
C4 and C6 of #1971 are open, and a maintainer deletes it in the same change
that applies the patch.

Usage:
  scripts/vuln_native_scan.py command --archive PATH [--out DIR] [--platform OS/ARCH]
  scripts/vuln_native_scan.py scan --category CAT --archive PATH --out DIR --target REF
      [--kind image|wrapper] [--platform OS/ARCH] [--release TAG] [--revision SHA]
  scripts/vuln_native_scan.py workflow-patch [--check]
"""

import argparse
import datetime
import difflib
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / '.github' / 'workflows' / 'vulnerability-monitoring.yml'

# The committed permission to keep the lane unwired while the benchmark gates
# of #1971 are open. An unwired lane without this window is a failing check,
# so "not applied" can never read green by accident; a wired lane with the
# window still committed is stale and fails too.
HOLDBACK = REPO_ROOT / 'scripts' / 'native_lane_holdback.json'
NOT_WIRED = 'the native lane is not wired into the workflow yet'

# The one authoritative pin for the native scanner. The workflow reaches the
# image only through this file, so the digest cannot drift between the lane and
# what the tests check, and the tag stays the tag V2 recorded as measured.
EARLYLIGHT_REPOSITORY = 'ghcr.io/defectdojo/earlylight'
EARLYLIGHT_TAG = 'v0.7.1'
EARLYLIGHT_DIGEST = 'sha256:d9fd7a55b873e320ca85bf2d38c68ab12aa13e648f1e38b1e0345e6038d29f3d'
EARLYLIGHT_IMAGE = f'{EARLYLIGHT_REPOSITORY}@{EARLYLIGHT_DIGEST}'
EARLYLIGHT_SOURCE_REPO = 'DefectDojo/earlylight'
EARLYLIGHT_SIGNER_WORKFLOW = 'DefectDojo/earlylight/.github/workflows/release.yml'
# One detector per newly disclosed vulnerability, which is how upstream ships
# them. V2 measured `brotli`; a further detector joins only after it clears the
# same accuracy bar as its own benchmark case.
DETECTORS = ('brotli',)

# What the report and GitHub Security call this lane. Never `Trivy`: the tool
# name is what makes an alert belong to this lane rather than Trivy's.
TOOL_NAME = 'Early Light'
# What the engine reports as its own tool name (cmd/earlylight/main.go).
SCANNER_BINARY = 'earlylight'
TOOL_INFORMATION_URI = 'https://docs.defectdojo.com/supported_tools/parsers/file/earlylight'
CATEGORY_PREFIX = 'earlylight'
# Bounded, like the Trivy lane: a hung scan is a failed scan, never a clean.
# The workflow step allows a few minutes of headroom above this.
SCAN_TIMEOUT_MINUTES = 10

CLEAN, FINDINGS, UNKNOWN, FAILURE = 'clean', 'findings', 'unknown', 'failure'
# Only a proven vulnerable finding becomes an alert. `unknown` is the scanner
# saying "the evidence does not settle it", `managed` says another layer
# decides (the OS trust store, a browser blocklist), and a coverage gap is a
# path it did not read; all three belong in the summary as coverage, not in the
# alert list.
ALERT_VERDICT = 'vulnerable'
SETTLED_VERDICTS = ('fixed', 'inactive')
# Files the lane writes into --out. The workflow retains them and gates the
# SARIF upload on the scan state, so these names are part of the contract.
REPORT_JSON = 'report.json'
REPORT_SARIF = 'report.sarif'
SCAN_JSON = 'native-scan.json'
SUMMARY_MD = 'summary.md'


# -- the container call -----------------------------------------------------

def scanner_command(archive, out_dir, detectors=DETECTORS, platform=None, image=None,
                    user=None):
    """The argv that runs one scan: read-only inputs, no socket, no execution.

    The archive directory is mounted read-only at /scan and the report
    directory writable at /out. The scanned image is never started, and the
    only container that runs is the pinned scanner itself. The container runs
    as the invoking uid, so the report directory stays private to the job
    (0o700) instead of being opened to every co-tenant of the runner.
    """
    archive, out_dir = Path(archive), Path(out_dir)
    cmd = ['docker', 'run', '--rm', '--network', 'none', '--label',
           'run.owner=mrmap-vulnerability-monitoring',
           '--user', user or f'{os.getuid()}:{os.getgid()}']
    if platform:
        cmd += ['--platform', platform]
    cmd += [
        '--mount', f'type=bind,src={archive.parent},dst=/scan,readonly',
        '--mount', f'type=bind,src={out_dir},dst=/out',
        image or EARLYLIGHT_IMAGE,
        'scan', 'image',
    ]
    for detector in detectors:
        cmd += ['--detector', detector]
    # --exit-zero: the report is the verdict, not the exit status, so a
    # vulnerability cannot abort the lane; a scanner error still exits 2 and
    # classify refuses to read a verdict out of it.
    cmd += ['--format', 'json', '--output', f'/out/{REPORT_JSON}', '--exit-zero',
            f'docker-archive:/scan/{archive.name}']
    return cmd


def ensure_image(run=subprocess.run, image=None, platform='linux/amd64'):
    """Have the pinned image locally; a digest pin is never resolved to a tag."""
    image = image or EARLYLIGHT_IMAGE
    try:
        probe = run(['docker', 'image', 'inspect', image], capture_output=True, text=True)
        if probe.returncode == 0:
            return True, f'reusing {image}'
        pull = run(['docker', 'pull', '--platform', platform, image],
                   capture_output=True, text=True)
    except OSError as error:
        return False, f'the scanner image could not be prepared ({error})'
    if pull.returncode != 0:
        return False, _tail(pull.stderr or pull.stdout, f'pulling {image} failed')
    return True, f'pulled {image}'


def verify_attestation(run=subprocess.run, image=None, tag=None):
    """Check the Sigstore attestation of the pinned digest before running it.

    Upstream signs each release from its release workflow (README "Verify the
    binary"). A pinned digest whose signature does not verify is a container of
    unknown origin, so the lane refuses to read a verdict out of it.
    """
    cmd = ['gh', 'attestation', 'verify', f'oci://{image or EARLYLIGHT_IMAGE}',
           '--repo', EARLYLIGHT_SOURCE_REPO,
           '--signer-workflow', EARLYLIGHT_SIGNER_WORKFLOW,
           '--source-ref', f'refs/tags/{tag or EARLYLIGHT_TAG}']
    try:
        result = run(cmd, capture_output=True, text=True)
    except OSError as error:
        return False, f'the release attestation could not be checked ({error})'
    if result.returncode != 0:
        return False, _tail(result.stderr or result.stdout,
                            'the release attestation of the pinned digest did not verify')
    return True, f'the release attestation of {tag or EARLYLIGHT_TAG} verified'


# -- the verdict ------------------------------------------------------------

def _tail(text, fallback):
    lines = (text or '').strip().splitlines()
    return lines[-1][:300] if lines else fallback


def _listed(value):
    return value if isinstance(value, list) else []


def _mapped(value):
    return value if isinstance(value, dict) else {}


def _text(finding, key):
    """A report field as display text; a scanner field is never trusted shape."""
    value = finding.get(key)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return ', '.join(_text(item, 'id') if isinstance(item, dict) else str(item)
                         for item in value)
    return '' if value is None else str(value)


def _gaps(target):
    """Paths the scanner did not read, and how many of them are real gaps.

    Mirrors what the scanner counts as a coverage gap: a deliberate exclusion
    (pseudo-filesystem, container storage, an allow-list) is not one, a detector
    that crashed on a file always is, and a path recorded twice is one.
    """
    paths, gaps = set(), set()
    for skip in _listed(target.get('skipped')):
        skip = _mapped(skip)
        path = str(skip.get('path', ''))
        reason = str(skip.get('reason', ''))
        paths.add(path)
        deliberate = bool(skip.get('excluded')) or reason.startswith('excluded:')
        if path and (not deliberate or skip.get('detector_failed')):
            gaps.add(path)
    return len(paths), len(gaps)


def classify(report, exit_code, scan_error=None, expected_platform=None):
    """(status, upload) plus everything a reader needs, from one scan.

    Pure: `report` is the scanner's JSON already parsed and `scan_error` says
    what went wrong when the container could not deliver one. The rules:

      findings  at least one proven vulnerable finding    -> upload
      clean     every target settled, nothing vulnerable  -> upload
      unknown   nothing proven, but something was not settled
      failure   the scan did not finish, or its input cannot be trusted

    Only the first two upload, because GitHub closes the alerts of a category
    that re-uploads and a scan that never ran may not look like a clean. A
    broken target (its own `error` or `incomplete`) may never settle a
    verdict: it can neither produce a clean nor hide a proven vulnerable
    finding a partial read did confirm, which is why a confirmed detection on
    it still alerts while a broken target without one is a failure.
    """
    state = {
        'status': FAILURE,
        'upload': False,
        'exit_code': exit_code,
        'scanner': {'name': TOOL_NAME, 'binary': SCANNER_BINARY, 'version': '',
                    'image': EARLYLIGHT_IMAGE, 'tag': EARLYLIGHT_TAG,
                    'digest': EARLYLIGHT_DIGEST, 'detectors': [], 'knowledge': []},
        'target': {'digest': '', 'platform': '', 'files_scanned': 0, 'files_read': 0},
        'counts': {'vulnerable': 0, 'unknown': 0, 'managed': 0,
                   'skipped': 0, 'gaps': 0, 'problems': 0},
        'findings': [], 'unknowns': [], 'managed': [], 'reasons': [],
    }
    reasons = state['reasons']

    if scan_error:
        reasons.append(scan_error)
        return state
    if not isinstance(report, dict):
        reasons.append('the scanner wrote no readable JSON report')
        return state
    if report.get('tool') != SCANNER_BINARY:
        reasons.append(f"the report is not from {SCANNER_BINARY} "
                       f"(tool={report.get('tool')!r})")
        return state

    scanner = state['scanner']
    scanner['version'] = str(report.get('version') or '')
    detectors = [_mapped(detector) for detector in _listed(report.get('detectors'))]
    scanner['detectors'] = [str(detector.get('id', '')) for detector in detectors]
    for detector in detectors:
        knowledge = str(detector.get('data') or '')
        if knowledge and knowledge not in scanner['knowledge']:
            scanner['knowledge'].append(knowledge)
    if tuple(scanner['detectors']) != DETECTORS:
        # A lane that silently scanned with another detector set would claim
        # coverage it was never measured for.
        reasons.append(f'the report did not run exactly the {", ".join(DETECTORS)} detector')
        return state

    targets = [_mapped(target) for target in _listed(report.get('targets'))]
    if not targets:
        reasons.append('the scanner reported no target, so nothing was examined')
        return state

    # The severity a finding carries is the detector's own table (internal/report
    # looks the kind up there); fall back to the finding's field, then a note.
    kinds = {(detector.get('id'), _mapped(kind).get('id')): _mapped(kind)
             for detector in detectors for kind in _listed(detector.get('kinds'))}
    vulnerable = unknown = managed = skipped = gaps = problems = 0
    settled = []
    for target in targets:
        name = str(target.get('target') or 'the scanned archive')
        if target.get('error'):
            reasons.append(f'{name}: {target["error"]}')
        if target.get('incomplete'):
            reasons.append(f'{name}: incomplete scan ({target["incomplete"]})')
        problems += len(_listed(target.get('problems')))
        for problem in _listed(target.get('problems')):
            reasons.append(f'{name}: {problem}')

        platform = str(target.get('platform') or '')
        if expected_platform and platform and platform != expected_platform:
            # The matrix asked for one architecture; a verdict about another
            # one says nothing about what deployment runs.
            reasons.append(f'{name}: scanned {platform}, not the {expected_platform} '
                           'the matrix selected')
            continue
        settled.append(target)
        state['target'] = {
            'digest': str(target.get('digest') or ''),
            'platform': platform,
            'files_scanned': int(target.get('files_scanned') or 0),
            'files_read': int(target.get('files_read') or 0),
        }

        skipped_here, gaps_here = _gaps(target)
        skipped += skipped_here
        gaps += gaps_here
        for candidate in _listed(target.get('findings')):
            candidate = _mapped(candidate)
            verdict = str(candidate.get('verdict') or '')
            kind = kinds.get((candidate.get('detector'), candidate.get('kind')), {})
            # Two different fields upstream: the finding's own `severity` is a
            # word (critical/high/medium/low) that overrides the kind's SARIF
            # level (internal/report SARIF); the kind's `severity` is the
            # numeric security-severity for the rule. Merging them would put a
            # word where GitHub expects a score.
            severity = _text(candidate, 'severity').lower()
            entry = {
                'detector': str(candidate.get('detector') or ''),
                'kind': str(candidate.get('kind') or ''),
                'path': str(candidate.get('path') or ''),
                'message': _text(candidate, 'message'),
                'reason': _text(candidate, 'reason'),
                'cves': _text(candidate, 'cves'),
                'fix': _text(candidate, 'fix'),
                'severity': severity if severity in SEVERITY_WORDS else '',
                'security_severity': _text(kind, 'severity'),
                'level': str(kind.get('level') or ''),
            }
            if verdict == ALERT_VERDICT:
                vulnerable += 1
                state['findings'].append(entry)
            elif verdict == 'managed':
                managed += 1
                state['managed'].append(entry)
            elif verdict not in SETTLED_VERDICTS:
                # Includes `unknown` and an empty verdict: both are "not
                # settled", which is what the summary has to say.
                unknown += 1
                state['unknowns'].append(entry)

    state['counts'].update({'vulnerable': vulnerable, 'unknown': unknown,
                            'managed': managed, 'skipped': skipped, 'gaps': gaps,
                            'problems': problems})
    if exit_code == 2:
        # The scanner itself says exit 2 is its own error, even with --exit-zero,
        # so a report alongside it is not a verdict.
        reasons.append('the scanner reported an error (exit 2)')
    elif vulnerable:
        state['status'] = FINDINGS
        state['upload'] = True
        return state
    elif exit_code != 0:
        reasons.append(f'the scanner exited {exit_code}, so its report is not a verdict')
    elif any(_mapped(target).get('error') or _mapped(target).get('incomplete')
             for target in targets):
        reasons.append('a target was not scanned to the end')
    elif unknown or gaps or problems:
        state['status'] = UNKNOWN
    elif settled:
        state['status'] = CLEAN
        state['upload'] = True
    else:
        reasons.append('no target described the platform the matrix selected')
    return state


# -- what GitHub sees -------------------------------------------------------

# GitHub reads a rule's CVSS score from `security-severity` and maps it to the
# level it shows; the buckets are its own (security-severity >= 9 is critical).
SEVERITY_LEVELS = ((9.0, 'critical'), (7.0, 'high'), (4.0, 'medium'), (0.0, 'low'))
# The words a finding's own `severity` may carry (internal/engine Finding);
# upstream maps critical/high to error and medium/low to warning.
SEVERITY_WORDS = ('critical', 'high', 'medium', 'low')
LEVEL_BY_SCORE = {'error': 'critical', 'warning': 'high', 'note': 'low'}


def _severity_level(finding):
    """The level to report: the finding's word, else the numeric score, else the kind."""
    if finding['severity'] in SEVERITY_WORDS:
        return finding['severity']
    try:
        score = float(finding['security_severity'])
    except (TypeError, ValueError):
        return LEVEL_BY_SCORE.get(finding['level'], 'unknown')
    for floor, level in SEVERITY_LEVELS:
        if score >= floor:
            return level
    return 'low'


def _result_level(finding):
    """The SARIF result level, the way the scanner itself derives it
    (internal/report SARIF): the finding's word wins, then the kind's level."""
    if finding['severity'] in ('critical', 'high'):
        return 'error'
    if finding['severity'] in ('medium', 'low'):
        return 'warning'
    # Code scanning accepts only these three levels; anything else degrades to
    # a warning, never to an error the detector did not claim.
    return finding['level'] if finding['level'] in ('error', 'warning', 'note') else 'warning'


def result_message(finding):
    """The alert text a human reads.

    `vuln_triage.py` reads a `Severity:` line when GitHub reports no level, so
    the finding must carry its own; the other lines are what makes a native
    finding actionable without opening the retained report.
    """
    lines = [finding['message'] or f"{finding['detector']}: {finding['kind']}"]
    for label, value in (('CVEs', finding['cves']), ('Location in image', finding['path']),
                         ('Fixed in', finding['fix']), ('Severity', _severity_level(finding))):
        if value:
            lines.append(f'{label}: {value}')
    return '\n'.join(lines)


def sarif(state, category, *, kind='image', target=''):
    """SARIF 2.1 for one lane: only the proven vulnerable findings.

    GitHub identifies an alert by tool, rule and location, so the driver name is
    the lane's own - never Trivy's, which would let this lane close a Trivy
    alert - and every location carries the upload category, exactly like the
    Trivy lane scopes its targets. `automationDetails` carries the scan's
    category, kind and target as the alert's `environment`, which is how
    `vuln_triage.py` decides what a finding is; without it a native finding
    would reach triage with no idea what it described. A stable fingerprint
    keeps one finding from becoming a new alert on each daily run.
    """
    rules, results, seen = [], [], {}
    for finding in state['findings']:
        rule_id = f"{finding['detector']}/{finding['kind']}"
        if rule_id not in seen:
            seen[rule_id] = len(rules)
            rules.append({
                'id': rule_id,
                'name': rule_id,
                'shortDescription': {'text': finding['kind'] or rule_id},
                'fullDescription': {'text': finding['message'] or finding['kind'] or rule_id},
                'helpUri': TOOL_INFORMATION_URI,
                'properties': {'tags': [finding['detector'], CATEGORY_PREFIX],
                               'precision': 'high'},
            })
            if finding['security_severity']:
                # GitHub's documented rule property: a numeric CVSS-ish score
                # as a string, which is what turns into the severity it shows.
                rules[-1]['properties']['security-severity'] = finding['security_severity']
        path = '/'.join(part for part in (category, finding['path'].lstrip('/')) if part)
        fingerprint = hashlib.sha256(
            '\0'.join([category, rule_id, finding['path'], finding['cves']]).encode()
        ).hexdigest()
        results.append({
            'ruleId': rule_id,
            'ruleIndex': seen[rule_id],
            # Code scanning accepts only these three levels; anything the
            # detector reports beyond them degrades to a warning, never to an
            # error it did not earn.
            'level': _result_level(finding),
            'message': {'text': result_message(finding)},
            'locations': [{'physicalLocation': {
                'artifactLocation': {'uri': f'/{path}'}}}],
            'partialFingerprints': {'primaryLocationLineHash': fingerprint},
            'properties': {
                'detector': finding['detector'],
                'kind': finding['kind'],
                'cves': finding['cves'],
                'fix': finding['fix'],
            },
        })
    driver = {'name': TOOL_NAME, 'informationUri': TOOL_INFORMATION_URI}
    if state['scanner']['version']:
        driver['version'] = state['scanner']['version']
    if rules:
        driver['rules'] = rules
    return {
        '$schema': 'https://raw.githubusercontent.com/oasis-tcs/sarif-spec/main/'
                   'sarif-2.1/schema/sarif-schema-2.1.0.json',
        'version': '2.1.0',
        'runs': [{
            'tool': {'driver': driver},
            'automationDetails': {
                'id': f'{category}/earlylight',
                'category': f'/{category}',
                'environment': json.dumps({'category': category, 'kind': kind,
                                           'target': target}, sort_keys=True),
            },
            'results': results,
        }],
    }


# -- what a human reads -----------------------------------------------------

STATE_LABEL = {
    CLEAN: 'clean - nothing is exposed in what was examined',
    FINDINGS: 'vulnerable finding(s) present',
    UNKNOWN: 'unknown - the scanner could not settle every check',
    FAILURE: 'failed - the scan did not produce a verdict',
}
COVERAGE_NOTE = ('Static or fully stripped binaries, .NET single-file bundles and Node.js '
                 'single-executable applications are covered only where a detector '
                 'documents it; the retained `native-scan.json` and `report.json` name '
                 'what was not read. See '
                 '[the scanner benchmark](../security-scanner-benchmark.rst).')


def render_summary(state, *, category, target, kind, release='', revision='',
                   attestation=''):
    """The job-summary block: the verdict, the evidence, and what was not examined."""
    scanner, counts = state['scanner'], state['counts']
    lines = [
        f'### Native libraries: {category}',
        '',
        f'Target: `{target}` ({kind}); published release: {release or "-"}; '
        f'workflow revision: {revision or "-"}',
        '',
        f'Scanner: {TOOL_NAME} {scanner["version"] or "?"} (`{scanner["image"]}`, '
        f'detectors {", ".join(scanner["detectors"]) or "-"}); '
        f'signature: {attestation or "not verified"}',
        f'Knowledge snapshot: {"; ".join(scanner["knowledge"]) or "not reported"}',
        '',
        f'Scan state: **{STATE_LABEL[state["status"]]}** '
        f'({counts["vulnerable"]} vulnerable, {counts["unknown"]} unknown, '
        f'{counts["managed"]} managed, exit {state["exit_code"]})',
    ]
    lines += [f'- {reason}' for reason in state['reasons']]
    if state['unknowns']:
        lines.append(f'- {len(state["unknowns"])} finding(s) the scanner could not settle: '
                     'kept out of the alert list, listed in the retained report')
    if counts['managed']:
        lines.append(f'- {counts["managed"]} finding(s) another layer decides (OS trust '
                     'store, browser blocklist): listed in the retained report')
    lines += [
        '',
        '| Evidence | |',
        '| --- | --- |',
        f'| Image digest | `{state["target"]["digest"] or "not reported"}` |',
        f'| Platform | {state["target"]["platform"] or "not reported"} |',
        f'| Files scanned / read | {state["target"]["files_scanned"]} / '
        f'{state["target"]["files_read"]} |',
        f'| Not scanned | {counts["skipped"]} path(s), {counts["gaps"]} of them a real '
        'coverage gap |',
        f'| Upload category | `{category}` |',
    ]
    if state['findings']:
        lines += ['', '| Detector / kind | Path | Identifier | Severity |',
                  '| --- | --- | --- | --- |']
        for finding in state['findings']:
            level = (finding['severity'] or finding['security_severity']
                     or finding['level'])
            lines.append(f'| {finding["detector"]}/{finding["kind"]} | `{finding["path"]}` | '
                         f'{finding["cves"] or "-"} | {level} |')
    lines += ['', COVERAGE_NOTE]
    return '\n'.join(lines) + '\n'


# -- the workflow wiring ----------------------------------------------------
#
# .github is maintainer-owned, so this file does not write the workflow. It
# carries the wiring, prints it as a patch a maintainer applies, and checks
# whether the real file has it; scripts/test_vuln_native_scan.py asserts the
# invariants of the patched text.

# The matrix category as the workflow writes it. A plain string on purpose:
# splicing `${{ ... }}` through f-strings needs four braces to survive and the
# off-by-two mistake silently produces a lane GitHub cannot match.
MATRIX_CATEGORY = '${{ matrix.category }}'
# The removals the Trivy lane does with the archive after scanning it, one per
# branch. The native lane needs those same bytes, so both become comments and
# the native step removes the archive when it is done. Indentation is exact:
# these lines live inside the `run:` block of the Trivy step.
TRIVY_RM = '            rm "$scan/image.tar"\n'
ARCHIVE_KEPT = ('            # Keep the archive: the native lane below scans the very\n'
                '            # same bytes, so the image is saved once per matrix entry.\n')
RETAIN_ANCHOR = '      - name: Retain scan evidence\n'
# The lane adds a bounded pull plus scan per image entry; without headroom the
# job would risk its 25-minute ceiling and lose the triage trigger with it.
JOB_TIMEOUT = ('    timeout-minutes: 25\n', '    timeout-minutes: 35\n')
STEP_TIMEOUT_MINUTES = 12

TEMP = '${{ runner.temp }}'
# The attestation gate calls the GitHub API through `gh`, which refuses to work
# in a workflow run without a token; the Trivy signature step sets the same one.
GITHUB_TOKEN = '${{ github.token }}'
NATIVE_ARTIFACT = f'{CATEGORY_PREFIX}-{MATRIX_CATEGORY}'
NATIVE_STEPS = f'''      - name: Scan bundled native libraries
        id: native
        if: always() && steps.scan.outcome == 'success'
          && (env.KIND == 'image' || env.KIND == 'wrapper')
        timeout-minutes: {STEP_TIMEOUT_MINUTES}
        env:
          GH_TOKEN: {GITHUB_TOKEN}
        run: |
          set -euo pipefail
          native="{TEMP}/trivy-scan/native"
          python3 scripts/vuln_native_scan.py scan \\
            --category "$CATEGORY" --target "$TARGET" --kind "$KIND" \\
            --archive "{TEMP}/trivy-scan/image.tar" \\
            --out "$native" --platform linux/amd64 \\
            --release "$RELEASE" --revision "$GITHUB_SHA"
          cat "$native/{SUMMARY_MD}" >> "$GITHUB_STEP_SUMMARY"
          rm -f "{TEMP}/trivy-scan/image.tar"

      - name: Retain native scan evidence
        if: always() && steps.native.outcome != '' && steps.native.outcome != 'skipped'
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7
        with:
          name: {NATIVE_ARTIFACT}
          path: |
            {TEMP}/trivy-scan/native/{REPORT_JSON}
            {TEMP}/trivy-scan/native/{REPORT_SARIF}
            {TEMP}/trivy-scan/native/{SCAN_JSON}
            {TEMP}/trivy-scan/native/{SUMMARY_MD}
          if-no-files-found: warn
          retention-days: 30

      - name: Publish native-library findings to GitHub Security
        if: always() && steps.native.outputs.upload == 'true'
        uses: github/codeql-action/upload-sarif@536ab0cf61cdc964bbc218ac93b5274e7c297b2c # v4
        with:
          sarif_file: {TEMP}/trivy-scan/native/{REPORT_SARIF}
          category: {NATIVE_ARTIFACT}
          wait-for-processing: true

'''


def patched(text):
    """The workflow text with the native lane wired in. Idempotent."""
    if NATIVE_ARTIFACT in text:
        return text
    if text.count(TRIVY_RM) != 2 or text.count(RETAIN_ANCHOR) != 1 \
            or text.count(JOB_TIMEOUT[0]) != 1:
        raise ValueError('the monitoring workflow no longer has the shape the native '
                         'lane patches (two archive cleanups, one retain step)')
    return (text.replace(TRIVY_RM, ARCHIVE_KEPT)
                .replace(RETAIN_ANCHOR, NATIVE_STEPS + RETAIN_ANCHOR, 1)
                .replace(*JOB_TIMEOUT))


def patch(original=None):
    """A unified diff a maintainer applies with `git apply`."""
    original = WORKFLOW.read_text(encoding='utf-8') if original is None else original
    return ''.join(difflib.unified_diff(
        original.splitlines(keepends=True), patched(original).splitlines(keepends=True),
        fromfile='a/.github/workflows/vulnerability-monitoring.yml',
        tofile='b/.github/workflows/vulnerability-monitoring.yml'))


def check(text):
    """What the wiring must guarantee. Every failure is a sentence to print.

    Pure over the workflow text; `--check` adds the holdback-window contract
    around it (see main), because that is state outside the workflow.
    """
    problems = []
    if NATIVE_ARTIFACT not in text:
        return [NOT_WIRED + ' (apply: scripts/vuln_native_scan.py workflow-patch)']
    for needle, why in [
            (f'name: {NATIVE_ARTIFACT}',
             'the native evidence is not retained under its own artifact name'),
            (f'category: {NATIVE_ARTIFACT}',
             'the native SARIF has no upload category of its own'),
            ("steps.native.outputs.upload == 'true'",
             'the SARIF upload is not gated on a scan that settled its targets'),
            ("steps.scan.outcome == 'success'",
             'the native scan does not wait for the archive the Trivy step saves'),
            (f'--archive "{TEMP}/trivy-scan/image.tar"',
             'the native scan does not read the bytes the Trivy lane saved'),
            (f'rm -f "{TEMP}/trivy-scan/image.tar"',
             'the image archive is left behind after the native scan'),
            (f'cat "$native/{SUMMARY_MD}" >> "$GITHUB_STEP_SUMMARY"',
             'the job summary does not carry the native verdict'),
            (f'category: trivy-{MATRIX_CATEGORY}',
             'the Trivy upload category was lost'),
    ]:
        if needle not in text:
            problems.append(why)
    if '/var/run/docker.sock' in text or '--privileged' in text:
        problems.append('the workflow exposes the Docker socket or a privileged container')
    if TRIVY_RM.strip() in text:
        problems.append('the image archive is deleted before the native lane can scan it')
    if NATIVE_STEPS not in text:
        problems.append('the native lane steps differ from the ones this script owns')
    return problems


def holdback_status(today=None):
    """(state, detail) of the committed window that may keep the lane unwired.

    'absent' (no file), 'active' (detail is the expiry date) or 'invalid'
    (detail is the sentence to print). Everything unreadable, incomplete,
    misattributed or expired is invalid: only a complete window for #1971 with
    a future expiry reads as permission, so the window must be maintained,
    not merely tolerated.
    """
    if not HOLDBACK.is_file():
        return 'absent', ''
    try:
        record = json.loads(HOLDBACK.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 'invalid', f'{HOLDBACK.name} is not readable JSON'
    if not isinstance(record, dict):
        return 'invalid', f'{HOLDBACK.name} is not a JSON object'
    if record.get('issue') != '#1971':
        return 'invalid', (f'{HOLDBACK.name} must name the issue it holds the '
                           'lane back for (#1971)')
    blocked = record.get('blocked_on')
    if (not isinstance(blocked, list) or not blocked
            or not all(isinstance(b, str) and b.strip() for b in blocked)):
        return 'invalid', f'{HOLDBACK.name} must list the open gates it waits for'
    if not str(record.get('removal_condition') or '').strip():
        return 'invalid', f'{HOLDBACK.name} must say in which change it is deleted'
    try:
        expires = datetime.date.fromisoformat(str(record.get('expires')))
    except (TypeError, ValueError):
        return 'invalid', f'{HOLDBACK.name} carries no ISO expiry date'
    if expires < (today or datetime.date.today()):
        return 'invalid', (f'the holdback window in {HOLDBACK.name} expired on {expires}; '
                           'apply the native lane now (workflow-patch | git apply) '
                           'or record why the gates are still open')
    return 'active', expires


# -- the entry point --------------------------------------------------------

def _write(path, text):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding='utf-8')


def scan(category, archive, out_dir, target, kind='image', platform='linux/amd64',
         release='', revision='', run=subprocess.run, verify=True):
    """Run one lane and write what the workflow retains. Returns the state."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    # The scanner container runs as this job's uid (--user in scanner_command),
    # so only that uid needs to write here. The report directory feeds the
    # SARIF uploaded to code scanning, so it is never opened to group or other.
    os.chmod(out, 0o700)
    for name in (REPORT_SARIF, REPORT_JSON, SCAN_JSON, SUMMARY_MD):
        (out / name).unlink(missing_ok=True)

    archive = Path(archive)
    scan_error = None
    exit_code = 0
    report = None
    attestation = 'not verified'
    if not archive.is_file():
        scan_error = f'the image archive {archive.name} is missing'
    else:
        ready, detail = ensure_image(run=run, platform=platform)
        if not ready:
            scan_error = detail
        elif verify:
            verified, attestation = verify_attestation(run=run)
            if not verified:
                scan_error = attestation
        if scan_error is None:
            try:
                exit_code = run(scanner_command(archive, out, platform=platform),
                                capture_output=True, text=True,
                                timeout=SCAN_TIMEOUT_MINUTES * 60).returncode
            except subprocess.TimeoutExpired:
                scan_error = (f'the scan exceeded {SCAN_TIMEOUT_MINUTES} minutes, '
                              'which is a failed scan, not a clean one')
            except OSError as error:
                scan_error = f'the scanner container could not start ({error})'
        if scan_error is None:
            try:
                report = json.loads((out / REPORT_JSON).read_text(encoding='utf-8'))
            except (OSError, ValueError) as error:
                scan_error = f'the scanner left no readable JSON report ({error})'

    state = classify(report, exit_code, scan_error=scan_error, expected_platform=platform)
    if not verify:
        # Not a scan gap, but a reader of the retained evidence must know the
        # container was never tied to a release signature.
        state['reasons'] = state['reasons'] + [
            'the release attestation was not verified (--skip-attestation-verify)']
    # A failed scan writes no SARIF at all, so the upload gate has nothing to
    # publish and the alerts of a previous day stay open.
    if state['upload']:
        _write(out / REPORT_SARIF, json.dumps(sarif(
            state, f'{CATEGORY_PREFIX}-{category}', kind=kind, target=target)))
    # `verdict` is nested: the scanner's own target record is `state['target']`,
    # and the two must not collide in the retained evidence.
    _write(out / SCAN_JSON, json.dumps({
        'category': f'{CATEGORY_PREFIX}-{category}', 'image': target, 'kind': kind,
        'platform': platform, 'release': release, 'revision': revision,
        'attestation': attestation, 'verdict': state,
    }, indent=2, sort_keys=True))
    _write(out / SUMMARY_MD, render_summary(
        state, category=f'{CATEGORY_PREFIX}-{category}', target=target, kind=kind,
        release=release, revision=revision, attestation=attestation))

    output_file = os.environ.get('GITHUB_OUTPUT')
    if output_file:
        with open(output_file, 'a', encoding='utf-8') as handle:
            handle.write(f"upload={'true' if state['upload'] else 'false'}\n")
            handle.write(f"status={state['status']}\n")
            handle.write(f"findings={state['counts']['vulnerable']}\n")
    if state['status'] in (UNKNOWN, FAILURE):
        # Advisory: the daily job keeps its Trivy verdicts and its triage
        # trigger whatever this lane decides, so it says so where a human reads.
        print(f"::warning::native library scan {state['status']} for {category}: "
              f"{'; '.join(state['reasons']) or 'no reason given'}")
    print(f"native scan {category}: {state['status']}, "
          f"{state['counts']['vulnerable']} finding(s), "
          f"upload={'yes' if state['upload'] else 'no'}")
    return state


def main(argv=None, run=subprocess.run):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest='command', required=True)

    emit = commands.add_parser('command', help='print the scanner argv for one archive')
    emit.add_argument('--archive', required=True)
    emit.add_argument('--out', default='.')
    emit.add_argument('--platform', default='linux/amd64')

    lane = commands.add_parser('scan', help='scan one image archive and write the lane outputs')
    lane.add_argument('--category', required=True)
    lane.add_argument('--archive', required=True)
    lane.add_argument('--out', required=True)
    lane.add_argument('--target', required=True, help='the image reference the matrix scanned')
    lane.add_argument('--kind', default='image', choices=('image', 'wrapper'))
    lane.add_argument('--platform', default='linux/amd64')
    lane.add_argument('--release', default='')
    lane.add_argument('--revision', default='')
    lane.add_argument('--skip-attestation-verify', action='store_true',
                      help='run without verifying the release attestation; only for '
                           'reproducing a scan when the signature service is down')

    wiring = commands.add_parser('workflow-patch',
                                 help='print, or check, the .github wiring for this lane')
    wiring.add_argument('--check', action='store_true',
                        help='exit 1 unless the wiring is applied and exact, or the '
                             'committed holdback window still approves it being unwired')

    args = parser.parse_args(argv)
    if args.command == 'command':
        print(' '.join(scanner_command(args.archive, args.out, platform=args.platform)))
        return 0
    if args.command == 'scan':
        scan(args.category, args.archive, args.out, args.target, kind=args.kind,
             platform=args.platform, release=args.release, revision=args.revision,
             run=run, verify=not args.skip_attestation_verify)
        # Always 0: see the advisory note in scan().
        return 0
    text = WORKFLOW.read_text(encoding='utf-8')
    if args.check:
        problems = check(text)
        if problems and problems[0].startswith(NOT_WIRED):
            state, detail = holdback_status()
            if state == 'active':
                print(f'check: the native lane is held back until {detail} (#1971); '
                      f'apply `workflow-patch | git apply` and delete {HOLDBACK.name} '
                      'in the same change')
                return 0
            problems = [detail if state == 'invalid' else
                        f'{NOT_WIRED} and {HOLDBACK.name} does not approve it '
                        '(apply the lane or commit the holdback window)']
        elif HOLDBACK.is_file():
            problems = problems + [f'{HOLDBACK.name} is stale: the lane is wired, '
                                   'delete the holdback window in this change']
        for problem in problems:
            print(f'check: {problem}')
        return 1 if problems else 0
    sys.stdout.write(patch(text))
    return 0


if __name__ == '__main__':
    sys.exit(main())
