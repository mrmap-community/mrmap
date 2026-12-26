#!/usr/bin/env python3
"""Offline checks for the native-library lane of the daily vulnerability scan.

Everything here runs without Docker, without network and without ever
executing the scanner: the container call is asserted as an argv list, the
scan policy is checked by feeding :func:`vuln_native_scan.scan` a fake
runner, and the classification/SARIF/summary layer is pure.

The fixtures mirror the scanner's own JSON contract
(internal/report/report.go, internal/engine/run.go and internal/source at
the pinned v0.7.1), not a paraphrase of it: `tool`, `detectors[].kinds[]`
with the numeric `severity`, targets with `skipped` entries carrying
`excluded`/`detector_failed`, and findings whose own `severity` is a word.
"""

import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import vuln_native_scan as lane  # noqa: E402
import vuln_triage as triage  # noqa: E402
import workflow_steps  # noqa: E402  (same directory, same stdlib-only rule)

REPO = Path(__file__).resolve().parent.parent
WORKFLOW = REPO / '.github' / 'workflows' / 'vulnerability-monitoring.yml'
EVIDENCE = REPO / 'docs' / 'source' / 'development' / 'evidence' / \
    'security-scan-benchmark-1971.json'
BACKEND_TARGET = 'ghcr.io/mrmap/mrmap-backend:latest'

# The score the brotli detector publishes for the benchmark kind; anything
# GitHub shows as a critical alert must come from a score of at least 9.
NUMERIC = tuple(str(value / 10) for value in range(0, 101))


def completed(returncode, stdout='', stderr=''):
    return subprocess.CompletedProcess(['cmd'], returncode, stdout, stderr)


def fake_run(responses):
    """A subprocess.run stand-in: canned results matched on the command prefix.

    A response may be a CompletedProcess, an exception to raise, or a function
    called with the command (for a scanner that writes its report).
    """
    calls = []

    def run(cmd, **kwargs):
        calls.append([str(part) for part in cmd])
        for prefix, response in responses:
            if [str(part) for part in cmd][:len(prefix)] == list(prefix):
                if isinstance(response, Exception):
                    raise response
                return response(cmd, **kwargs) if callable(response) else response
        raise AssertionError(f'unexpected command: {" ".join(str(p) for p in cmd)}')

    run.calls = calls
    return run


def kind_info(id='brotli', level='warning', severity='9.2'):
    return {'id': id, 'title': 'Brotli', 'level': level, 'severity': severity}


def detector_info(id='brotli', kinds=None, data='earlylight-knowledge 2026-12-20'):
    return {'id': id, 'title': 'Brotli decoder', 'data': data,
            'kinds': kinds if kinds is not None else [kind_info()]}


def vulnerable(detector='brotli', kind='brotli', severity='', **over):
    """One proven finding shaped the way internal/engine Finding is written."""
    finding = {
        'detector': detector, 'kind': kind,
        'path': 'usr/lib/x86_64-linux-gnu/libbrotlidec.so.1.2.1',
        'verdict': 'vulnerable',
        'message': 'Brotli 1.2.1 decoder, in the range of CVE-2026-111497',
        'cves': [{'id': 'CVE-2026-111497', 'verdict': 'vulnerable'}],
        'fix': 'rebuild against brotli 1.2.1 with the backported fix',
    }
    if severity:
        finding['severity'] = severity
    finding.update(over)
    return finding


def target_info(findings=(), skipped=(), problems=(), **over):
    target = {
        'target': 'docker-archive:/scan/image.tar', 'type': 'image',
        'digest': 'sha256:' + 'a' * 64, 'platform': 'linux/amd64',
        'files_scanned': 1312, 'files_read': 1300,
        'findings': list(findings), 'skipped': list(skipped),
    }
    if problems:
        target['problems'] = list(problems)
    target.update(over)
    return target


def report_body(targets=None, detectors=None, tool=lane.SCANNER_BINARY,
                version='0.7.1', **target_over):
    return {
        'tool': tool, 'version': version,
        'detectors': list(detectors) if detectors is not None else [detector_info()],
        'targets': list(targets) if targets is not None
                   else [target_info(**target_over)],
    }


CLEAN = report_body()
FINDINGS = report_body(findings=[vulnerable()])


class Harness:
    """One lane run with every external call replaced.

    Image preparation and attestation answer from `lane_run` defaults; tests
    override the scanner container itself or hand a whole runner to `scan`.
    """

    def __init__(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.archive = self.base / 'image.tar'
        self.archive.write_bytes(b'not really an archive')
        self.out = self.base / 'native'
        self.output = self.base / 'github_output'
        os.environ['GITHUB_OUTPUT'] = str(self.output)

    def close(self):
        os.environ.pop('GITHUB_OUTPUT', None)
        self.temp.cleanup()

    def lane_run(self, body=CLEAN, exit_code=0):
        """Answers for pull/attestation, and a scanner that writes `body`."""
        def write_report(cmd, **kwargs):
            if body is not None:
                self.out.mkdir(parents=True, exist_ok=True)
                (self.out / lane.REPORT_JSON).write_text(json.dumps(body),
                                                         encoding='utf-8')
            return completed(exit_code)

        return fake_run([(['docker', 'image', 'inspect'], completed(0)),
                         (['gh', 'attestation', 'verify'], completed(0)),
                         (['docker', 'run'], write_report)])

    def scan(self, *, run=None, category='backend', archive=None, out=None,
             target=BACKEND_TARGET, kind='image', platform='linux/amd64',
             verify=True):
        run = self.lane_run() if run is None else run
        state = lane.scan(category, str(self.archive if archive is None else archive),
                          str(self.out if out is None else out), target,
                          kind=kind, platform=platform, release='v2026-12-25-1',
                          revision='a' * 40, run=run, verify=verify)
        self.calls = run.calls
        return state

    def outputs(self):
        if not self.output.is_file():
            return {}
        return dict(line.split('=', 1)
                    for line in self.output.read_text(encoding='utf-8').splitlines()
                    if '=' in line)


class PinnedScannerTests(unittest.TestCase):
    """V2 chose one complement; the lane may only ever run that one."""

    def test_the_image_is_pinned_by_digest_and_named_by_the_measured_tag(self):
        self.assertEqual(lane.EARLYLIGHT_IMAGE,
                         f'{lane.EARLYLIGHT_REPOSITORY}@{lane.EARLYLIGHT_DIGEST}')
        self.assertRegex(lane.EARLYLIGHT_REPOSITORY, r'^ghcr\.io/[a-z0-9][a-z0-9./-]*$')
        self.assertRegex(lane.EARLYLIGHT_DIGEST, r'^sha256:[0-9a-f]{64}$')
        self.assertEqual(lane.EARLYLIGHT_TAG, 'v0.7.1')

    def test_the_pin_matches_the_benchmark_evidence(self):
        # The record of the decision and the code that acts on it may never
        # drift apart: same tool, same detector, same tag, same digests.
        evidence = json.loads(EVIDENCE.read_text(encoding='utf-8'))
        selected = [tool for tool in evidence['tools'] if tool.get('selected_as_complement')]
        self.assertEqual([tool['id'] for tool in selected], ['earlylight'],
                         'exactly one complement, the one V2 selected')
        self.assertEqual(selected[0]['detector_of_interest'], lane.DETECTORS[0])
        self.assertEqual(selected[0]['latest_release'], lane.EARLYLIGHT_TAG)

        complement = evidence['complement']
        self.assertEqual(complement['tool'], 'earlylight')
        self.assertEqual(complement['detector'], lane.DETECTORS[0])
        self.assertEqual(complement['image'],
                         f'{lane.EARLYLIGHT_REPOSITORY}:{lane.EARLYLIGHT_TAG}')
        self.assertEqual(complement['index_digest'], lane.EARLYLIGHT_DIGEST)
        self.assertEqual(complement['runner'], 'scripts/vuln_native_scan.py')
        self.assertIn(lane.EARLYLIGHT_SIGNER_WORKFLOW, complement['signer'])
        # The record measures nothing itself; the daily workflow is what runs
        # the lane, and the page says so instead of claiming a measurement.
        self.assertFalse(evidence['measurement_status']['scanner_runs_executed'])
        self.assertIn('daily vulnerability monitoring workflow', complement['runs_where'])
        # The gap the lane cannot cover is recorded where the decision is.
        self.assertIn('static', complement['unsupported'].lower())

    def test_it_carries_the_one_detector_v2_measured_and_no_other(self):
        self.assertEqual(lane.DETECTORS, ('brotli',))

    def test_its_tool_name_is_its_own_never_trivys(self):
        # GitHub closes alerts per tool and upload category, so a shared tool
        # name would let this lane close Trivy's alerts.
        self.assertNotEqual(lane.TOOL_NAME, 'Trivy')
        self.assertNotEqual(lane.TOOL_NAME.lower(), 'trivy')
        self.assertEqual(lane.CATEGORY_PREFIX, 'earlylight')
        self.assertNotEqual(lane.CATEGORY_PREFIX, 'trivy')

    def test_the_holdback_window_matches_the_open_benchmark_rows(self):
        # "Not wired" may only read green through the committed window; it
        # must exist, be valid today, and name exactly the early light rows
        # the benchmark evidence still leaves not_run. If a maintainer
        # applies the patch and deletes the window, this retires with the
        # wiring tests below taking over through check().
        if lane.NATIVE_ARTIFACT in WORKFLOW.read_text(encoding='utf-8'):
            self.skipTest('the lane is wired into .github; the window is gone by design')
        self.assertTrue(lane.HOLDBACK.is_file(),
                        'an unwired lane needs the committed holdback window')
        state, detail = lane.holdback_status()
        self.assertEqual(state, 'active', f'the committed window is unusable: {detail}')
        record = json.loads(lane.HOLDBACK.read_text(encoding='utf-8'))
        self.assertEqual(record['issue'], '#1971')
        self.assertIn('workflow-patch', record['removal_condition'])
        evidence = json.loads(EVIDENCE.read_text(encoding='utf-8'))
        open_rows = {row['id'] for row in evidence['cases']
                     if row['tool'] == 'earlylight' and row['verdict'] == 'not_run'}
        named = set()
        for gate in record['blocked_on']:
            named.update(re.findall(r'\bC\d+\b', gate))
        self.assertEqual(named, open_rows,
                         'the window must name exactly the open early light rows')


class ContainerCallTests(unittest.TestCase):
    """The scanner may only read bytes: no socket, no execution, pinned image."""

    def setUp(self):
        self.cmd = lane.scanner_command('/tmp/job/image.tar', '/tmp/job/out')
        self.text = ' '.join(self.cmd)

    def test_the_archive_is_mounted_read_only_and_the_output_writable(self):
        self.assertIn('type=bind,src=/tmp/job,dst=/scan,readonly', self.cmd)
        self.assertIn('type=bind,src=/tmp/job/out,dst=/out', self.cmd)
        # The writable mount is the report directory, never the scanned archive.
        self.assertTrue(all('readonly' in part for part in self.cmd
                            if part.startswith('type=bind') and 'dst=/scan' in part))

    def test_the_container_runs_as_the_invoking_job_user(self):
        # The report directory is private (0o700) and the container writes it
        # as the same uid, never as root.
        self.assertEqual(self.cmd[self.cmd.index('--user') + 1],
                         f'{os.getuid()}:{os.getgid()}')
        cmd = lane.scanner_command('/tmp/job/image.tar', '/tmp/job/out', user='1001:1001')
        self.assertEqual(cmd[cmd.index('--user') + 1], '1001:1001')

    def test_no_docker_socket_no_privilege_no_host_filesystem(self):
        for forbidden in ('/var/run/docker.sock', '--privileged', '--pid',
                          'type=bind,src=/,dst='):
            self.assertNotIn(forbidden, self.text)

    def test_the_container_gets_no_network(self):
        # The scanner reads one archive and writes one report; its knowledge
        # is embedded, so a denied network turns a silent exfiltration path
        # into a loud scan error.
        self.assertIn('none', self.cmd[self.cmd.index('--network') + 1:][:1])

    def test_the_scanned_image_is_never_started(self):
        # The only argv the scanner image ever runs is `scan image`; there is
        # no second container from the scanned image at all.
        image_at = self.cmd.index(lane.EARLYLIGHT_IMAGE)
        self.assertEqual(self.cmd[image_at + 1:image_at + 3], ['scan', 'image'])
        self.assertEqual(self.text.count(lane.EARLYLIGHT_IMAGE), 1)

    def test_it_asks_for_the_pinned_digest_not_the_moving_tag(self):
        self.assertIn(lane.EARLYLIGHT_DIGEST, self.text)
        self.assertNotIn(f'{lane.EARLYLIGHT_REPOSITORY}:{lane.EARLYLIGHT_TAG}', self.text)

    def test_the_input_is_the_documented_archive_interface(self):
        self.assertTrue(self.cmd[-1].startswith('docker-archive:/scan/'))
        self.assertTrue(self.cmd[-1].endswith('image.tar'))

    def test_only_the_measured_detector_is_requested(self):
        detectors = [self.cmd[i + 1] for i, part in enumerate(self.cmd)
                     if part == '--detector']
        self.assertEqual(detectors, list(lane.DETECTORS))

    def test_a_vulnerability_cannot_abort_the_scan(self):
        # --exit-zero keeps a finding from turning into a non-zero exit; the
        # JSON report is the verdict, and classify still treats exit 2 as the
        # scanner's own error.
        self.assertIn('--exit-zero', self.cmd)
        self.assertIn('--format', self.cmd)
        self.assertEqual(self.cmd[self.cmd.index('--format') + 1], 'json')

    def test_the_platform_of_the_matrix_travels_to_the_container(self):
        cmd = lane.scanner_command('/tmp/job/image.tar', '/tmp/job/out',
                                   platform='linux/arm64')
        self.assertEqual(cmd[cmd.index('--platform') + 1], 'linux/arm64')
        self.assertNotIn('--platform', self.cmd[:self.cmd.index('scan')][:0])

    def test_the_run_is_labelled_so_the_job_owns_its_containers(self):
        self.assertIn('run.owner=mrmap-vulnerability-monitoring', self.text)


class ImagePreparationTests(unittest.TestCase):
    """A digest pin is never resolved to a tag, and no step may be skipped."""

    def test_a_local_image_is_used_without_a_second_pull(self):
        run = fake_run([(['docker', 'image', 'inspect'], completed(0))])
        ready, detail = lane.ensure_image(run=run)
        self.assertTrue(ready)
        self.assertIn('reusing', detail)
        self.assertEqual(len(run.calls), 1)

    def test_a_missing_image_is_pulled_for_the_requested_platform(self):
        run = fake_run([(['docker', 'image', 'inspect'], completed(1)),
                        (['docker', 'pull'], completed(0))])
        ready, _ = lane.ensure_image(run=run, platform='linux/arm64')
        self.assertTrue(ready)
        pull = [call for call in run.calls if call[0] == 'docker' and call[1] == 'pull'][0]
        self.assertEqual(pull[pull.index('--platform') + 1], 'linux/arm64')
        self.assertIn(lane.EARLYLIGHT_IMAGE, pull)

    def test_a_failing_pull_is_reported_not_raised(self):
        run = fake_run([(['docker', 'image', 'inspect'], completed(1)),
                        (['docker', 'pull'], completed(1, '',
                         'toomanyrequests: rate limit\nno space left on device'))])
        ready, detail = lane.ensure_image(run=run)
        self.assertFalse(ready)
        self.assertEqual(detail, 'no space left on device')

    def test_a_container_runtime_that_is_not_there_fails_closed(self):
        run = fake_run([(['docker', 'image', 'inspect'],
                         FileNotFoundError(2, 'No such file or directory'))])
        ready, detail = lane.ensure_image(run=run)
        self.assertFalse(ready)
        self.assertIn('could not be prepared', detail)


class AttestationTests(unittest.TestCase):
    """Only a container the project's own release signed may deliver a verdict."""

    def test_the_command_is_the_one_upstream_documents(self):
        # README "Verify the binary": repo, signer workflow and the tag the
        # release was cut from, against the OCI artifact.
        run = fake_run([(['gh', 'attestation', 'verify'], completed(0))])
        ok, _ = lane.verify_attestation(run=run)
        self.assertTrue(ok)
        cmd = run.calls[0]
        self.assertEqual(cmd[:3], ['gh', 'attestation', 'verify'])
        self.assertIn(f'oci://{lane.EARLYLIGHT_IMAGE}', cmd)
        self.assertIn('DefectDojo/earlylight', cmd)
        self.assertIn(lane.EARLYLIGHT_SIGNER_WORKFLOW, cmd)
        self.assertIn(f'refs/tags/{lane.EARLYLIGHT_TAG}', cmd)

    def test_a_signature_that_does_not_verify_refuses_the_verdict(self):
        run = fake_run([(['gh', 'attestation', 'verify'],
                         completed(1, '', 'policy mismatch\nsigner does not match'))])
        ok, detail = lane.verify_attestation(run=run)
        self.assertFalse(ok)
        self.assertEqual(detail, 'signer does not match')

    def test_a_missing_verifier_refuses_the_verdict_too(self):
        run = fake_run([(['gh', 'attestation', 'verify'],
                         FileNotFoundError(2, 'gh: not found'))])
        ok, detail = lane.verify_attestation(run=run)
        self.assertFalse(ok)
        self.assertIn('could not be checked', detail)


class ClassificationTests(unittest.TestCase):
    """The four states, from the report alone. Nothing here may run a scan."""

    def classify(self, body, exit_code=0, **over):
        over.setdefault('expected_platform', 'linux/amd64')
        return lane.classify(body, exit_code, **over)

    def test_a_settled_clean_target_is_clean_and_uploaded(self):
        state = self.classify(CLEAN)
        self.assertEqual(state['status'], lane.CLEAN)
        self.assertTrue(state['upload'])
        self.assertEqual(state['target']['files_scanned'], 1312)
        self.assertEqual(state['scanner']['detectors'], ['brotli'])

    def test_a_proven_finding_is_published(self):
        state = self.classify(FINDINGS)
        self.assertEqual(state['status'], lane.FINDINGS)
        self.assertTrue(state['upload'])
        self.assertEqual(state['counts']['vulnerable'], 1)
        self.assertEqual(state['findings'][0]['cves'], 'CVE-2026-111497')

    def test_the_scanners_own_error_is_a_failure_even_with_a_report(self):
        # Upstream documents exit 2 as its own error, surviving --exit-zero.
        # A vulnerable report next to it is evidence, never a verdict.
        state = self.classify(FINDINGS, exit_code=2)
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertFalse(state['upload'])
        self.assertIn('exit 2', '; '.join(state['reasons']))

    def test_a_finding_settles_the_verdict_whatever_the_exit_says(self):
        for code in (0, 1):
            with self.subTest(exit_code=code):
                self.assertEqual(self.classify(FINDINGS, code)['status'], lane.FINDINGS)

    def test_a_nonzero_exit_without_a_proven_finding_is_not_a_clean(self):
        state = self.classify(CLEAN, exit_code=3)
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertFalse(state['upload'])
        self.assertIn('exited 3', '; '.join(state['reasons']))

    def test_a_missing_report_is_a_failure(self):
        state = self.classify(None)
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertIn('no readable JSON report', '; '.join(state['reasons']))

    def test_a_report_from_another_tool_is_never_read(self):
        # The tool name is the only thing tying a report to the pinned image;
        # anything else could forge a clean for this lane.
        state = self.classify(report_body(tool='trivy'))
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertIn('not from earlylight', '; '.join(state['reasons']))

    def test_a_different_detector_set_says_nothing_about_the_measured_class(self):
        for detectors in ([], [detector_info('glibc')],
                          [detector_info('brotli'), detector_info('glibc')]):
            state = self.classify(report_body(detectors=detectors))
            self.assertEqual(state['status'], lane.FAILURE)
            self.assertIn('did not run exactly', '; '.join(state['reasons']))

    def test_no_target_means_nothing_was_examined(self):
        state = self.classify(report_body(targets=[]))
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertIn('no target', '; '.join(state['reasons']))

    def test_a_target_of_another_architecture_is_not_the_matrix_target(self):
        state = self.classify(
            report_body(targets=[target_info(platform='linux/arm64')]))
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertIn('linux/arm64', '; '.join(state['reasons']))

    def test_a_broken_target_is_never_clean(self):
        for over in ({'error': 'archive is corrupt'}, {'incomplete': 'extractor crashed'}):
            state = self.classify(report_body(targets=[target_info(**over)]))
            self.assertEqual(state['status'], lane.FAILURE)
            self.assertFalse(state['upload'])

    def test_a_broken_target_cannot_hide_a_confirmed_finding(self):
        # The target-level `error` says the scan was not settled; it must not
        # outweigh a proven vulnerable finding the partial read did confirm.
        # This pins the verdict the removed `broken` variable used to leave
        # implicit: findings win, and the error still reaches the reasons.
        state = self.classify(report_body(targets=[target_info(
            findings=[vulnerable()], error='archive is corrupt', incomplete=True)]))
        self.assertEqual(state['status'], lane.FINDINGS)
        self.assertTrue(state['upload'])
        self.assertEqual(state['counts']['vulnerable'], 1)
        self.assertIn('archive is corrupt', '; '.join(state['reasons']))

    def test_a_problem_line_keeps_the_verdict_at_unknown(self):
        state = self.classify(report_body(problems=['layer 3: no such file']))
        self.assertEqual(state['status'], lane.UNKNOWN)
        self.assertFalse(state['upload'])
        self.assertIn('no such file', '; '.join(state['reasons']))

    def test_an_unsettled_finding_is_never_an_alert_and_never_a_clean(self):
        state = self.classify(report_body(
            findings=[vulnerable(verdict='unknown', reason='version string ambiguous')]))
        self.assertEqual(state['status'], lane.UNKNOWN)
        self.assertFalse(state['upload'])
        self.assertEqual(len(state['unknowns']), 1)

    def test_a_finding_another_layer_decides_neither_alerts_nor_blocks(self):
        state = self.classify(report_body(
            findings=[vulnerable(verdict='managed', reason='OS trust store decides')]))
        self.assertEqual(state['status'], lane.CLEAN)
        self.assertTrue(state['upload'])
        self.assertEqual(state['counts']['managed'], 1)

    def test_cleared_findings_are_settled(self):
        state = self.classify(report_body(
            findings=[vulnerable(verdict='fixed'), vulnerable(verdict='inactive')]))
        self.assertEqual(state['status'], lane.CLEAN)
        self.assertTrue(state['upload'])

    def test_a_coverage_gap_is_unknown_not_clean(self):
        state = self.classify(report_body(
            skipped=[{'path': 'usr/lib/x86_64-linux-gnu/libssl.so.3',
                      'reason': 'not an ELF file we can parse'}]))
        self.assertEqual(state['status'], lane.UNKNOWN)
        self.assertFalse(state['upload'])
        self.assertEqual(state['counts']['gaps'], 1)

    def test_a_crashed_detector_always_counts_as_a_gap_even_when_excluded(self):
        state = self.classify(report_body(
            skipped=[{'path': 'usr/lib/libcrash.so', 'reason': 'excluded: allow-list',
                      'detector_failed': True}]))
        self.assertEqual(state['status'], lane.UNKNOWN)
        self.assertEqual(state['counts']['gaps'], 1)

    def test_deliberate_exclusions_are_coverage_not_a_gap(self):
        # Pseudo filesystems and container storage are excluded on purpose;
        # calling them a gap would make every scan unknown and the lane
        # would stop publishing anything at all.
        state = self.classify(report_body(
            skipped=[{'path': 'proc/kcore', 'reason': 'pseudo-filesystem',
                      'excluded': True},
                     {'path': 'sys/firmware', 'reason': 'excluded: allow-list'}]))
        self.assertEqual(state['status'], lane.CLEAN)
        self.assertTrue(state['upload'])
        self.assertEqual(state['counts']['skipped'], 2)
        self.assertEqual(state['counts']['gaps'], 0)

    def test_the_same_unread_path_is_one_gap_not_two(self):
        state = self.classify(report_body(
            skipped=[{'path': 'usr/lib/libodd.so', 'reason': 'truncated'},
                     {'path': 'usr/lib/libodd.so', 'reason': 'truncated'}]))
        self.assertEqual(state['counts']['gaps'], 1)

    def test_a_scan_that_could_not_run_is_a_failure(self):
        state = self.classify(CLEAN, scan_error='the image archive image.tar is missing')
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertFalse(state['upload'])
        self.assertIn('image.tar is missing', '; '.join(state['reasons']))

    def test_scanner_shape_is_never_trusted(self):
        # A hostile or buggy scanner may put anything in the report; the lane
        # degrades to a state, it does not crash into a red job.
        for body in ([], None, {'tool': 'earlylight'},
                     report_body(detectors=[{'id': 'brotli', 'kinds': 'nonsense'}],
                                 targets=[target_info(
                                     findings=['a string'], skipped=[42],
                                     problems={'not': 'a list'})])):
            state = self.classify(body)
            self.assertIn(state['status'],
                          (lane.CLEAN, lane.FINDINGS, lane.UNKNOWN, lane.FAILURE))


class SeverityTests(unittest.TestCase):
    """What GitHub shows as the alert's severity, from the two fields upstream has."""

    def finding_entry(self, **over):
        state = lane.classify(report_body(findings=[vulnerable(**over)]), 0,
                              expected_platform='linux/amd64')
        return state['findings'][0]

    def test_the_numeric_score_of_the_kind_becomes_the_level(self):
        entry = self.finding_entry()
        self.assertEqual(lane._severity_level(entry), 'critical')  # 9.2
        for score, level in (('7.5', 'high'), ('5.0', 'medium'), ('0.1', 'low')):
            entry['security_severity'] = score
            self.assertEqual(lane._severity_level(entry), level)

    def test_the_findings_own_word_overrides_the_kind(self):
        # internal/engine: `severity` on a finding is a word that overrides
        # the kind's SARIF level; critical and high are errors.
        for word, sarif_level in (('critical', 'error'), ('high', 'error'),
                                  ('medium', 'warning'), ('low', 'warning')):
            entry = self.finding_entry(severity=word)
            self.assertEqual(entry['severity'], word)
            self.assertEqual(lane._severity_level(entry), word)
            run = lane.sarif(lane.classify(
                report_body(findings=[vulnerable(severity=word)]), 0,
                expected_platform='linux/amd64'), 'earlylight-backend')
            self.assertEqual(run['runs'][0]['results'][0]['level'], sarif_level)

    def test_a_word_never_reaches_the_numeric_security_severity(self):
        run = lane.sarif(lane.classify(
            report_body(findings=[vulnerable(severity='critical')]), 0,
            expected_platform='linux/amd64'), 'earlylight-backend')
        rule = run['runs'][0]['tool']['driver']['rules'][0]
        self.assertEqual(rule['properties']['security-severity'], '9.2')
        self.assertNotIn('critical', NUMERIC)

    def test_no_score_and_no_kind_level_is_unknown_never_a_silent_low(self):
        # An alert whose severity nobody declared must not read as settled.
        state = lane.classify(
            report_body(detectors=[detector_info(kinds=[kind_info(severity='', level='')])],
                        findings=[vulnerable()]), 0, expected_platform='linux/amd64')
        entry = state['findings'][0]
        self.assertEqual(lane._severity_level(entry), 'unknown')
        run = lane.sarif(state, 'earlylight-backend')
        result = run['runs'][0]['results'][0]
        self.assertEqual(result['level'], 'warning')  # never an unearned error
        self.assertIn('Severity: unknown', result['message']['text'])

    def test_the_message_carries_what_triage_reads(self):
        # scripts/vuln_triage.py falls back to a `Severity:` line when GitHub
        # carries no level, and a human reads the rest without opening the
        # retained report.
        text = lane.result_message(self.finding_entry())
        self.assertIn('Severity: critical', text)
        self.assertIn('CVEs: CVE-2026-111497', text)
        self.assertIn('Location in image: usr/lib', text)
        self.assertIn('Fixed in:', text)


class SarifTests(unittest.TestCase):
    """What GitHub Security receives: its own tool, its own category, stable ids."""

    def sarif_for(self, findings, category='earlylight-backend', **over):
        state = lane.classify(report_body(findings=findings, **over), 0,
                              expected_platform='linux/amd64')
        return lane.sarif(state, category, kind='image', target=BACKEND_TARGET)

    def test_the_driver_is_early_light_never_trivy(self):
        run = self.sarif_for([vulnerable()])['runs'][0]
        self.assertEqual(run['tool']['driver']['name'], lane.TOOL_NAME)
        self.assertEqual(run['tool']['driver']['version'], '0.7.1')

    def test_the_environment_carries_what_triage_decides_on(self):
        # vuln_triage reads {category, kind, target} out of this JSON.
        run = self.sarif_for([vulnerable()])['runs'][0]
        details = run['automationDetails']
        self.assertEqual(details['category'], '/earlylight-backend')
        self.assertEqual(json.loads(details['environment']),
                         {'category': 'earlylight-backend', 'kind': 'image',
                          'target': BACKEND_TARGET})

    def test_only_proven_findings_become_results(self):
        run = self.sarif_for([vulnerable(), vulnerable(verdict='unknown', path='/x'),
                              vulnerable(verdict='managed', path='/y')])
        results = run['runs'][0]['results']
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['ruleId'], 'brotli/brotli')

    def test_a_clean_upload_is_valid_and_empty(self):
        # The lane uploads a clean scan so GitHub can close what it closes per
        # category; that only works on a well-formed empty run.
        state = lane.classify(CLEAN, 0, expected_platform='linux/amd64')
        run = lane.sarif(state, 'earlylight-backend')['runs'][0]
        self.assertEqual(run['results'], [])
        self.assertIn('earlylight-backend', run['automationDetails']['id'])

    def test_the_location_is_prefixed_with_the_upload_category(self):
        result = self.sarif_for([vulnerable()])['runs'][0]['results'][0]
        uri = result['locations'][0]['physicalLocation']['artifactLocation']['uri']
        self.assertEqual(uri, '/earlylight-backend/usr/lib/x86_64-linux-gnu/'
                              'libbrotlidec.so.1.2.1')

    def test_two_lanes_never_share_a_fingerprint_or_a_category(self):
        findings = [vulnerable()]
        backend = self.sarif_for(findings, 'earlylight-backend')
        frontend = self.sarif_for(findings, 'earlylight-frontend')
        first = backend['runs'][0]['results'][0]
        second = frontend['runs'][0]['results'][0]
        self.assertNotEqual(first['partialFingerprints'], second['partialFingerprints'])
        self.assertNotEqual(backend['runs'][0]['automationDetails']['category'],
                            frontend['runs'][0]['automationDetails']['category'])

    def test_the_fingerprint_survives_the_next_night(self):
        # A stable fingerprint keeps one finding from becoming a fresh alert
        # on every daily run.
        once = self.sarif_for([vulnerable()])['runs'][0]['results'][0]
        twice = self.sarif_for([vulnerable()])['runs'][0]['results'][0]
        self.assertEqual(once['partialFingerprints'], twice['partialFingerprints'])

    def test_one_rule_per_detector_kind_shared_by_its_results(self):
        findings = [vulnerable(path='/usr/lib/a.so'), vulnerable(path='/usr/lib/b.so')]
        run = self.sarif_for(findings)['runs'][0]
        self.assertEqual(len(run['tool']['driver']['rules']), 1)
        self.assertEqual([result['ruleIndex'] for result in run['results']], [0, 0])


class SummaryTests(unittest.TestCase):
    """The job summary is the operational record: who scanned what, and what not."""

    def render(self, state, **over):
        over.setdefault('category', 'earlylight-backend')
        over.setdefault('target', BACKEND_TARGET)
        over.setdefault('kind', 'image')
        return lane.render_summary(state, release='v2026-12-25-1',
                                   revision='a' * 40,
                                   attestation='the release attestation of v0.7.1 '
                                               'verified', **over)

    def test_it_names_the_evidence_a_reviewer_would_ask_for(self):
        text = self.render(lane.classify(FINDINGS, 0, expected_platform='linux/amd64'))
        for needle in ('sha256:' + 'a' * 64,            # image digest
                       lane.EARLYLIGHT_DIGEST,           # scanner image
                       lane.EARLYLIGHT_TAG,              # scanner version pin
                       '0.7.1',                          # scanner self-report
                       'earlylight-knowledge 2026-12-20',  # knowledge snapshot
                       'attestation of v0.7.1 verified',
                       'linux/amd64', BACKEND_TARGET,
                       'Files scanned / read | 1312 / 1300',
                       'CVE-2026-111497', 'v2026-12-25-1'):
            self.assertIn(needle, text)

    def test_it_says_what_was_not_examined(self):
        # The issue asks for the unsupported coverage to be documented where
        # the verdict is read, not only in a far-away page.
        text = self.render(lane.classify(CLEAN, 0, expected_platform='linux/amd64'))
        self.assertIn('Static or fully stripped binaries', text)
        self.assertIn('security-scanner-benchmark', text)
        self.assertIn('clean', text)

    def test_a_failure_says_why_in_the_summary(self):
        text = self.render(lane.classify(None, 0, scan_error='the pull failed'))
        self.assertIn('failed', text)
        self.assertIn('the pull failed', text)

    def test_unknown_says_what_stayed_unsettled(self):
        state = lane.classify(report_body(
            findings=[vulnerable(verdict='unknown')]), 0, expected_platform='linux/amd64')
        text = self.render(state)
        self.assertIn('unknown', text)
        self.assertIn('could not settle', text)


class LaneRunTests(unittest.TestCase):
    """The whole lane, with the container call faked. Advisory from end to end."""

    def setUp(self):
        self.harness = Harness()
        self.addCleanup(self.harness.close)

    def test_a_clean_scan_publishes_an_empty_run_under_its_own_category(self):
        state = self.harness.scan()
        self.assertEqual(state['status'], lane.CLEAN)
        self.assertTrue(state['upload'])
        sarif = json.loads((self.harness.out / lane.REPORT_SARIF).read_text())
        self.assertEqual(sarif['runs'][0]['results'], [])
        self.assertEqual(sarif['runs'][0]['tool']['driver']['name'], lane.TOOL_NAME)
        self.assertEqual(self.harness.outputs(),
                         {'upload': 'true', 'status': 'clean', 'findings': '0'})

    def test_a_finding_reaches_the_sarif_the_workflow_uploads(self):
        harness = Harness()
        self.addCleanup(harness.close)
        state = harness.scan(run=harness.lane_run(body=FINDINGS))
        self.assertEqual(state['status'], lane.FINDINGS)
        sarif = json.loads((harness.out / lane.REPORT_SARIF).read_text())
        self.assertEqual(len(sarif['runs'][0]['results']), 1)
        self.assertEqual(harness.outputs()['upload'], 'true')

    def test_an_unknown_scan_writes_no_sarif_so_no_alert_is_closed(self):
        body = report_body(findings=[vulnerable(verdict='unknown')])
        state = self.harness.scan(run=self.harness.lane_run(body=body))
        self.assertEqual(state['status'], lane.UNKNOWN)
        self.assertFalse(state['upload'])
        self.assertFalse((self.harness.out / lane.REPORT_SARIF).exists())
        self.assertEqual(self.harness.outputs()['upload'], 'false')

    def test_a_failed_scan_keeps_yesterdays_alerts_open(self):
        state = self.harness.scan(run=self.harness.lane_run(body=FINDINGS, exit_code=2))
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertFalse((self.harness.out / lane.REPORT_SARIF).exists())

    def test_a_stale_sarif_from_an_earlier_attempt_is_never_reused(self):
        self.harness.out.mkdir(parents=True)
        (self.harness.out / lane.REPORT_SARIF).write_text('{"stale": true}')
        (self.harness.out / lane.SUMMARY_MD).write_text('stale')
        self.harness.scan(run=self.harness.lane_run(
            body=report_body(findings=[vulnerable(verdict='unknown')])))
        self.assertFalse((self.harness.out / lane.REPORT_SARIF).exists())
        self.assertNotIn('stale', (self.harness.out / lane.SUMMARY_MD).read_text())

    def test_the_lane_retains_all_four_pieces_of_evidence(self):
        self.harness.scan()
        for name in (lane.REPORT_JSON, lane.REPORT_SARIF, lane.SCAN_JSON,
                     lane.SUMMARY_MD):
            self.assertTrue((self.harness.out / name).is_file(), name)
        retained = json.loads((self.harness.out / lane.SCAN_JSON).read_text())
        self.assertEqual(retained['category'], 'earlylight-backend')
        self.assertEqual(retained['verdict']['status'], lane.CLEAN)
        self.assertEqual(retained['image'], BACKEND_TARGET)
        self.assertEqual(retained['platform'], 'linux/amd64')
        self.assertEqual(retained['release'], 'v2026-12-25-1')
        self.assertIn('attestation of v0.7.1 verified', retained['attestation'])

    def test_the_container_call_carries_no_docker_socket(self):
        state = self.harness.scan()
        docker_run = [call for call in self.harness.calls if call[0] == 'docker'
                      and call[1] == 'run'][0]
        self.assertNotIn('/var/run/docker.sock', ' '.join(docker_run))
        self.assertIn(f'docker-archive:/scan/{self.harness.archive.name}', docker_run)

    def test_the_attestation_is_verified_before_the_container_starts(self):
        state = self.harness.scan()
        commands = [' '.join(call) for call in self.harness.calls]
        verified = next(i for i, call in enumerate(commands)
                        if call.startswith('gh attestation verify'))
        started = next(i for i, call in enumerate(commands)
                       if call.startswith('docker run'))
        self.assertLess(verified, started)

    def test_an_unverifiable_attestation_stops_the_scan(self):
        run = fake_run([(['docker', 'image', 'inspect'], completed(0)),
                        (['gh', 'attestation', 'verify'],
                         completed(1, '', 'signer does not match'))])
        state = self.harness.scan(run=run)
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertIn('signer does not match', state['reasons'])
        self.assertFalse(any(call[0] == 'docker' and call[1] == 'run'
                             for call in run.calls))

    def test_the_verifier_can_be_named_but_not_the_default(self):
        state = self.harness.scan(verify=False)
        self.assertEqual(state['status'], lane.CLEAN)
        self.assertFalse(any(call[:2] == ['gh', 'attestation'] for call in self.harness.calls))
        self.assertIn('not verified', '; '.join(state['reasons']))

    def test_a_missing_archive_fails_before_any_container_starts(self):
        state = self.harness.scan(archive=self.harness.base / 'gone.tar')
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertIn('missing', '; '.join(state['reasons']))
        self.assertFalse(any(call[0] == 'docker' and call[1] == 'run'
                             for call in self.harness.calls))

    def test_a_failing_pull_is_a_failure(self):
        run = fake_run([(['docker', 'image', 'inspect'], completed(1)),
                        (['docker', 'pull'], completed(1, '', 'no space left')),
                        (['gh', 'attestation', 'verify'], completed(0))])
        state = self.harness.scan(run=run)
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertIn('no space left', state['reasons'])

    def test_a_missing_report_is_a_failure(self):
        state = self.harness.scan(run=self.harness.lane_run(body=None))
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertIn('no readable JSON report', '; '.join(state['reasons']))

    def test_a_hung_container_is_a_failure_not_a_clean(self):
        def hang(cmd, **kwargs):
            if cmd[:2] == ['docker', 'run']:
                raise subprocess.TimeoutExpired(cmd, lane.SCAN_TIMEOUT_MINUTES * 60)
            return completed(0)
        state = self.harness.scan(run=fake_run(
            [(['docker', 'image', 'inspect'], completed(0)),
             (['gh', 'attestation', 'verify'], completed(0)),
             (['docker', 'run'], hang)]))
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertIn('exceeded', '; '.join(state['reasons']))

    def test_a_container_that_cannot_start_is_a_failure(self):
        def refuse(cmd, **kwargs):
            if cmd[:2] == ['docker', 'run']:
                raise OSError(2, 'docker: command not found')
            return completed(0)
        state = self.harness.scan(run=fake_run(
            [(['docker', 'image', 'inspect'], completed(0)),
             (['gh', 'attestation', 'verify'], completed(0)),
             (['docker', 'run'], refuse)]))
        self.assertEqual(state['status'], lane.FAILURE)
        self.assertIn('could not start', '; '.join(state['reasons']))

    def test_the_report_directory_stays_private_to_the_job(self):
        # The scanner container runs as the invoking job uid (--user in
        # scanner_command), so the directory feeding the SARIF never needs to
        # be open to group or other; 0o777 was a reviewed finding.
        self.harness.scan()
        self.assertEqual(os.stat(self.harness.out).st_mode & 0o777, 0o700)

    def test_the_lane_never_fails_the_daily_job_whatever_it_decides(self):
        for body, exit_code in ((CLEAN, 0), (FINDINGS, 0),
                                (report_body(findings=[vulnerable(verdict='unknown')]), 0),
                                (FINDINGS, 2), (None, 0)):
            harness = Harness()
            self.addCleanup(harness.close)
            argv = ['scan', '--category', 'backend', '--archive', str(harness.archive),
                    '--out', str(harness.base / 'native'), '--target', BACKEND_TARGET]
            code = lane.main(argv, run=harness.lane_run(body=body, exit_code=exit_code))
            self.assertEqual(code, 0, f'{body and body["tool"]}/{exit_code} must stay green')

    def test_without_github_output_the_lane_still_settles(self):
        os.environ.pop('GITHUB_OUTPUT', None)
        state = self.harness.scan()
        self.assertEqual(state['status'], lane.CLEAN)


def step_fields(text, job):
    """The name, `if:`, `uses:` and timeout of every step of a job, in order.

    :mod:`workflow_steps` reads job blocks and ``run:`` scripts; the step-level
    ``if:``, ``uses:`` and ``timeout-minutes:`` are what the native lane's
    gates and the pinned actions live on, so they are read here under the rule
    that module exists for: PyYAML is no stdlib dependency and GitHub CI runs
    this suite on a bare ubuntu-latest, where importing it would report a
    failure of the workflow rather than the absence of a parser.

    Only the step's own key column (8, the item dash at 6) is read, so the
    `name:` a `with:` block passes to an action is never mistaken for the
    step's name, and lines inside a `run:` block are never keys at all.
    """
    steps = []
    step = None
    open_field = None
    for line in workflow_steps.job_block(text, job).splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(' '))
        if indent == 6 and stripped.startswith('- '):
            if step is not None:
                steps.append(step)
            step = {'name': None, 'if': None, 'uses': None, 'timeout': None}
            open_field = None
            stripped, indent = stripped[2:], 8
        if step is None:
            continue
        if indent == 8:
            key, sep, value = stripped.partition(': ')
            field = {'name': 'name', 'if': 'if', 'uses': 'uses',
                     'timeout-minutes': 'timeout'}.get(key)
            if sep and field is not None:
                step[field] = value
                # A plain scalar may continue on the next, deeper-indented
                # lines; a block scalar (`run: |`) or an empty opener never
                # does, and anything they contain is not a key of the step.
                open_field = field if value and value[0] not in '|>' else None
            else:
                open_field = None
        elif indent > 8 and open_field is not None:
            step[open_field] += ' ' + stripped
    if step is not None:
        steps.append(step)
    return steps


class WiringTests(unittest.TestCase):
    """The lane lives in this script; .github only ever carries its output."""

    def setUp(self):
        self.original = WORKFLOW.read_text(encoding='utf-8')
        self.patched = lane.patched(self.original)

    def test_the_protected_workflow_carries_trivy_and_early_light_once_applied(self):
        # .github is maintainer-owned. The checked-in workflow always carries
        # the Trivy backbone; it carries the native lane only after a
        # maintainer applies the printed patch, and check() then pins the
        # wiring to this script's exact template.
        self.assertIn('category: trivy-${{ matrix.category }}', self.original)
        if lane.NATIVE_ARTIFACT in self.original:
            self.assertEqual(lane.check(self.original), [])
        else:
            self.assertEqual(lane.check(self.original),
                             [lane.NOT_WIRED + ' (apply: scripts/vuln_native_scan.py '
                              'workflow-patch)'])

    def test_the_patch_keeps_the_trivy_lane_and_adds_the_native_one(self):
        self.assertIn('category: trivy-${{ matrix.category }}', self.patched)
        self.assertIn(lane.NATIVE_STEPS, self.patched)
        self.assertIn('name: earlylight-${{ matrix.category }}', self.patched)
        self.assertIn('category: earlylight-${{ matrix.category }}', self.patched)

    def test_the_archive_survives_the_trivy_step_for_the_native_scan(self):
        # Both `rm "$scan/image.tar"` lines of the Trivy step become a
        # comment; the native step removes the archive when it is done.
        self.assertNotIn(lane.TRIVY_RM, self.patched)
        self.assertEqual(self.patched.count(lane.ARCHIVE_KEPT), 2)
        self.assertIn('rm -f "${{ runner.temp }}/trivy-scan/image.tar"',
                      self.patched[self.patched.index(lane.NATIVE_STEPS):])

    def test_the_native_scan_reads_the_bytes_the_trivy_lane_saved(self):
        native = self.patched[self.patched.index('Scan bundled native libraries'):]
        self.assertIn('--archive "${{ runner.temp }}/trivy-scan/image.tar"', native)
        self.assertIn("steps.scan.outcome == 'success'", native)
        self.assertIn('--platform linux/amd64', native)

    def test_the_upload_is_gated_on_a_settled_scan(self):
        native = self.patched[self.patched.index('Scan bundled native libraries'):]
        self.assertIn("steps.native.outputs.upload == 'true'", native)
        self.assertIn('upload-sarif@', native)
        self.assertIn('wait-for-processing: true', native)

    def test_the_summary_reaches_the_run_page(self):
        self.assertIn('cat "$native/summary.md" >> "$GITHUB_STEP_SUMMARY"', self.patched)

    def test_the_job_gets_headroom_without_losing_the_triage_trigger(self):
        self.assertIn('    timeout-minutes: 35\n', self.patched)
        self.assertNotIn(lane.JOB_TIMEOUT[0], self.patched)
        # A hung scan must hit the step bound long before the job bound.
        self.assertLess(lane.STEP_TIMEOUT_MINUTES,
                        int(lane.JOB_TIMEOUT[1].split(':')[1].strip()))

    def test_patching_twice_changes_nothing(self):
        self.assertEqual(lane.patched(self.patched), self.patched)

    def test_a_workflow_that_no_longer_matches_the_patch_shape_is_refused(self):
        broken = self.original.replace(lane.TRIVY_RM, '', 1)
        with self.assertRaises(ValueError):
            lane.patched(broken)

    def test_a_fully_wired_workflow_passes_the_check(self):
        self.assertEqual(lane.check(self.patched), [])

    def test_a_lanes_applied_but_wrong_is_a_failing_check(self):
        broken = self.patched.replace("steps.native.outputs.upload == 'true'",
                                      "steps.native.outcome == 'success'")
        problems = lane.check(broken)
        self.assertIn('the SARIF upload is not gated on a scan that settled its '
                      'targets', '\n'.join(problems))
        # The CI entry point reads the real file, so the tampered text is fed
        # to it as the file.
        with tempfile.TemporaryDirectory() as temp:
            tampered = Path(temp) / 'workflow.yml'
            tampered.write_text(broken, encoding='utf-8')
            original, lane.WORKFLOW = lane.WORKFLOW, tampered
            try:
                self.assertEqual(lane.main(['workflow-patch', '--check']), 1)
            finally:
                lane.WORKFLOW = original

    def test_a_leaked_socket_or_a_deleted_archive_fails_the_check(self):
        for tamper, needle in (
                (lambda text: text.replace(
                    'name: Retain scan evidence',
                    'name: docker.sock\n        run: docker -H unix:///var/run/'
                    'docker.sock version\n      - name: Retain scan evidence'),
                 'Docker socket'),
                (lambda text: text.replace(lane.ARCHIVE_KEPT, lane.TRIVY_RM, 1),
                 'deleted before')):
            problems = lane.check(tamper(self.patched))
            self.assertIn(needle, '\n'.join(problems))

    def test_the_scan_step_carries_a_token_for_the_attestation_gate(self):
        # `gh attestation verify --repo DefectDojo/earlylight` calls the
        # GitHub API and refuses to work without a token, so the gate would
        # only ever report failure. The Trivy signature step is the analogue
        # and sets exactly this one.
        self.assertIn('GH_TOKEN: ${{ github.token }}', self.original)
        block = self.patched.split(
            '      - name: Scan bundled native libraries\n', 1)[1]
        block = block.split('      - name: ', 1)[0]
        self.assertIn('GH_TOKEN: ' + lane.GITHUB_TOKEN, block)
        # A step-level env block, not a line buried in the run script.
        self.assertLess(block.index('        env:'), block.index('        run: |'))

    def test_the_retain_step_excludes_both_outcomes_the_trivy_analogue_excludes(self):
        # Trivy's retain step runs for every outcome except '' (never ran) and
        # 'skipped'; the native retain must not diverge, or a scan that never
        # ran would still open an evidence step.
        retain = self.patched.split(
            '      - name: Retain native scan evidence\n', 1)[1]
        native_if = retain.splitlines()[0].split(': ', 1)[1]
        trivy_if = re.search(r'- name: Retain scan evidence\n        if: (.+)',
                             self.original).group(1)
        self.assertIn("steps.native.outcome != ''", native_if)
        self.assertIn("steps.native.outcome != 'skipped'", native_if)

        def conditions(text):
            return sorted(set(re.findall(
                r"steps\.\w+\.outcome != '[^']*'|always\(\)", text)))
        self.assertEqual(conditions(native_if.replace('steps.native.', 'steps.scan.')),
                         conditions(trivy_if))

    def test_the_committed_repository_passes_its_own_wiring_check(self):
        # The CI gate itself: this repository may only read green as either a
        # wired lane that check() accepts or an unwired one the committed
        # holdback window still approves. Nothing else.
        self.assertEqual(lane.main(['workflow-patch', '--check'],
                                   run=lambda *a, **k: completed(0)), 0)

    def test_the_patch_is_applicable_and_the_result_is_still_a_valid_workflow(self):
        text = lane.patch(self.original)
        self.assertTrue(text.startswith('---'))
        # Four hunks: the job timeout, the two archive removals, the lane.
        self.assertEqual(text.count('@@'), 8)
        # Apply by hand (the patch is a plain unified diff) and re-read.
        self.assertEqual(lane.patched(self.original), self.patched)
        steps = step_fields(self.patched, 'scan')
        self.assertEqual(
            workflow_steps.scalar(workflow_steps.job_block(self.patched, 'scan'),
                                  'timeout-minutes', 4),
            '35', 'both lanes share one job bound')
        names = [step['name'] or step['uses'] for step in steps]
        self.assertIn('Scan bundled native libraries', names)
        self.assertIn('Retain native scan evidence', names)
        self.assertIn('Publish native-library findings to GitHub Security', names)
        self.assertLess(names.index('Scan bundled native libraries'),
                        names.index('Retain scan evidence'))
        for step in steps:
            uses = step['uses'] or ''
            if uses.startswith(('actions/', 'github/')):
                self.assertRegex(uses, r'@[0-9a-f]{40}( |$)')

    def test_the_native_steps_only_run_where_an_archive_exists(self):
        native = [step for step in step_fields(self.patched, 'scan')
                  if step['name'] == 'Scan bundled native libraries']
        self.assertEqual(len(native), 1, 'the lane must be spliced in exactly once')
        self.assertIn("env.KIND == 'image'", native[0]['if'])
        self.assertIn("env.KIND == 'wrapper'", native[0]['if'])
        self.assertEqual(native[0]['timeout'], str(lane.STEP_TIMEOUT_MINUTES))


class HoldbackWindowTests(unittest.TestCase):
    """`--check` is fail-closed: only a valid unexpired window excuses an
    unwired lane, and a wired lane makes the window stale."""

    ACTIVE = json.dumps({
        'issue': '#1971',
        'blocked_on': ['C4 is not_run', 'C6 is not_run'],
        'removal_condition': 'delete when the lane is applied',
        'expires': '2099-01-01'})

    def setUp(self):
        self.original = WORKFLOW.read_text(encoding='utf-8')
        self.patched = lane.patched(self.original)
        self._workflow, self._holdback = lane.WORKFLOW, lane.HOLDBACK
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(setattr, lane, 'WORKFLOW', self._workflow)
        self.addCleanup(setattr, lane, 'HOLDBACK', self._holdback)

    def fake_files(self, workflow_text=None, marker=None):
        if workflow_text is not None:
            workflow = Path(self.temp.name) / 'workflow.yml'
            workflow.write_text(workflow_text, encoding='utf-8')
            lane.WORKFLOW = workflow
        holdback = Path(self.temp.name) / f'holdback-{len(os.listdir(self.temp.name))}.json'
        if marker is not None:
            holdback.write_text(marker, encoding='utf-8')
        lane.HOLDBACK = holdback
        return holdback

    def test_an_unwired_lane_without_a_window_is_a_failing_check(self):
        # The reviewed bug: unwired must never read green by silence.
        self.fake_files(self.original, None)
        self.assertEqual(lane.main(['workflow-patch', '--check'],
                                   run=lambda *a, **k: completed(0)), 1)

    def test_an_unwired_lane_holds_inside_a_valid_window(self):
        self.fake_files(self.original, self.ACTIVE)
        self.assertEqual(lane.main(['workflow-patch', '--check'],
                                   run=lambda *a, **k: completed(0)), 0)

    def test_a_wired_lane_makes_the_window_stale(self):
        self.fake_files(self.patched, self.ACTIVE)
        self.assertEqual(lane.main(['workflow-patch', '--check'],
                                   run=lambda *a, **k: completed(0)), 1)
        self.fake_files(self.patched, None)
        self.assertEqual(lane.main(['workflow-patch', '--check'],
                                   run=lambda *a, **k: completed(0)), 0)

    def test_only_a_complete_future_window_for_the_right_issue_is_permission(self):
        self.assertEqual(self.status(None), ('absent', ''))
        self.assertEqual(self.status(self.ACTIVE)[0], 'active')
        for malformed in ('{not json',
                          self.ACTIVE.replace('#1971', '#1999'),
                          self.ACTIVE.replace('"C4 is not_run", "C6 is not_run"', ''),
                          self.ACTIVE.replace('removal_condition', 'gone'),
                          self.ACTIVE.replace('"2099-01-01"', '"someday"'),
                          self.ACTIVE.replace('"2099-01-01"', 'null')):
            self.assertEqual(self.status(malformed)[0], 'invalid', malformed[:40])

    def test_the_window_stops_being_permission_the_day_it_expires(self):
        day = datetime.date
        self.assertEqual(self.status(self.ACTIVE, today=day(2099, 1, 1))[0], 'active')
        state, detail = self.status(self.ACTIVE, today=day(2099, 1, 2))
        self.assertEqual(state, 'invalid')
        self.assertIn('expired on 2099-01-01', detail)

    def status(self, marker, today=None):
        self.fake_files(None, marker)
        return lane.holdback_status(today)


class TriageInteractionTests(unittest.TestCase):
    """A native alert must reach triage as itself: never Trivy's, never ignored."""

    def alert(self, *, tool_name, rule, text, environment, severity_level=None):
        return {
            'number': 1,
            'tool': {'name': tool_name},
            'rule': rule,
            'most_recent_instance': {
                'message': {'text': text},
                'environment': environment,
                'security_severity_level': severity_level,
            },
        }

    def native_alert(self):
        state = lane.classify(FINDINGS, 0, expected_platform='linux/amd64')
        category = f'{lane.CATEGORY_PREFIX}-backend'
        run = lane.sarif(state, category, kind='image', target=BACKEND_TARGET)['runs'][0]
        result = run['results'][0]
        rule_id = result['ruleId']
        rule = next(rule for rule in run['tool']['driver']['rules']
                    if rule['id'] == rule_id)
        return self.alert(
            tool_name=lane.TOOL_NAME,
            rule={'id': rule_id, 'name': rule['name']},
            text=result['message']['text'],
            environment=run['automationDetails']['environment'])

    def test_a_native_finding_is_its_own_unclassified_image_case(self):
        finding = triage.parse_alert(self.native_alert())
        self.assertEqual(finding.tool, lane.TOOL_NAME)
        self.assertEqual(finding.category, 'earlylight-backend')
        self.assertTrue(finding.is_image)
        self.assertEqual(finding.target, BACKEND_TARGET)
        klass, _reason = triage.classify(finding)
        self.assertEqual(klass, 'D',
                         'a native finding needs a human, never a silent bucket')

    def test_its_severity_survives_without_a_github_level(self):
        # The triage fallback reads the `Severity:` line the lane writes.
        finding = triage.parse_alert(self.native_alert())
        self.assertEqual(finding.severity, 'critical')

    def test_trivys_classes_are_untouched_by_the_second_tool(self):
        def trivy_alert(rule_name, fixed='', severity='high'):
            text = f'Package: libssl3\nSeverity: {severity}'
            if fixed:
                text += f'\nFixed Version: {fixed}'
            return self.alert(
                tool_name='Trivy', rule={'id': rule_name, 'name': rule_name},
                text=text,
                environment=json.dumps({'category': 'backend', 'kind': 'image',
                                        'target': BACKEND_TARGET}))

        self.assertEqual(triage.classify(
            triage.parse_alert(trivy_alert('OsPackageVulnerability')))[0], 'A')
        self.assertEqual(triage.classify(
            triage.parse_alert(trivy_alert('OsPackageVulnerability',
                                           fixed='1.2.1-r1')))[0], 'C')
        # The native lane never uploads under a trivy- category, so no
        # Trivy alert can be re-uploaded (and closed) by this lane.
        self.assertTrue(lane.CATEGORY_PREFIX.startswith('earlylight'))


class CommandTests(unittest.TestCase):
    """The CLI the workflow step calls, without a workflow."""

    def test_the_command_subcommand_prints_the_pinned_invocation(self):
        import io
        from contextlib import redirect_stdout
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = lane.main(['command', '--archive', '/j/image.tar', '--out', '/j/out'])
        self.assertEqual(code, 0)
        printed = buffer.getvalue()
        self.assertIn(lane.EARLYLIGHT_IMAGE, printed)
        self.assertIn('docker-archive:/scan/image.tar', printed)


if __name__ == '__main__':
    unittest.main(verbosity=2)
