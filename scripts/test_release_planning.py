#!/usr/bin/env python3
"""test_release_planning: the release planner's config is one story, told once.

Run from the repository root:  python3 scripts/test_release_planning.py
(also run by scripts/check_repo_tooling.sh). Standard library only; git is
read-only. No docker, no network, no node.

Why this suite exists
---------------------
#1581 wires the release planner of epic #1577: release-please-config.json,
.release-please-manifest.json and .github/workflows/release-planning.yml
together decide the next version of `develop` and its changelog entry. The
three files, the canonical version mechanism of #1579, the classification
vocabulary of #1580 and the changelog of the baseline of #1578 must agree on
every point, and nothing else fails when they drift: a section mapping that
stops matching scripts/pr_classify silently moves notes under the wrong
heading, a manifest that stops matching VERSION silently releases the wrong
number, and a workflow that loses its `skip-github-release` line silently
starts putting tags on `develop` - the one thing the issue forbids. CI reads
none of these files otherwise, so the coherence is pinned here. Since #1935 it
also runs the workflow's own guard: the step that defers a new plan until the
version `develop` carries is a published stable release whose tag `develop`
carries is executed against throwaway repositories, so the preflight is covered
by running it rather than by reading it.

What this suite does NOT do
---------------------------
* It does not run the planner. That is
  scripts/test_release_planning_synthetic.py, which replays synthetic
  histories through the real tool where node is available and skips out loud
  where it is not.
* It decides no policy of its own: every value it pins is the value
  docs/source/development/release-planning.rst explains, and a change there
  changes the expectation here in the same pull request.
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

sys.path.insert(0, str(HERE))
import canonical_version as cv  # noqa: E402
from workflow_steps import (WorkflowReadingError, job_block, region, scalar,  # noqa: E402
                            step_script)

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append((name, None if ok is None else bool(ok), detail))
    return bool(ok)


def load_module(name, path):
    # `scripts/pr_classify` has no .py suffix, so the spec has to be built
    # from an explicit source loader instead of from the file location.
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def git(*args):
    return subprocess.run(['git', '-C', str(REPO), *args],
                          capture_output=True, text=True)


def load_files():
    config = json.loads((REPO / 'release-please-config.json').read_text(encoding='utf-8'))
    manifest = json.loads((REPO / '.release-please-manifest.json').read_text(encoding='utf-8'))
    workflow = (REPO / '.github' / 'workflows' / 'release-planning.yml').read_text(encoding='utf-8')
    changelog = (REPO / 'CHANGELOG.md').read_text(encoding='utf-8')
    return config, manifest, workflow, changelog


def config_checks(config, pr_classify):
    check('release-type is simple', config.get('release-type') == 'simple',
          'the whole repository is one version; a language release type would '
          'start writing files this project does not have')
    check('packages is the single root component',
          config.get('packages') == {'.': {}},
          'one version for one application, the manifest keys itself "."')
    check('the planner never tags develop', config.get('skip-github-release') is True,
          'tags and GitHub releases belong to the promotion (#1584) and to people')
    check('the bump knob is the recorded reversible choice',
          config.get('bump-minor-pre-major') is True and
          'bump-patch-for-minor-pre-major' not in config,
          'Q2 of #1578 is Accepted: A (ADR-0002) - below 1.0.0 a breaking '
          'change is the MINOR this project promised; the alternative stays '
          'one key away (docs: release-planning)')

    check('the canonical VERSION is the planner version file',
          config.get('version-file') == cv.VERSION_FILE,
          'the planner rewrites the file the generator of #1579 owns')
    extra = config.get('extra-files') or []
    check('the backend projection rides along in the release PR',
          str(cv.PROJECTION) in extra,
          'a release PR that moves VERSION without backend/MrMap/version.py '
          'would break scripts/test_canonical_version.py on its own branch')

    # The section table is the release-facing echo of the classification
    # table of #1580. Compare both directions, and compare against the
    # vocabulary module rather than a copy of it.
    sections = config.get('changelog-sections') or []
    by_type = {s.get('type'): s for s in sections}
    types = pr_classify.TYPES
    check('every class of the classification vocabulary has a section',
          set(by_type) == set(types),
          f'config has {sorted(by_type)}, pr_classify knows {sorted(types)}')
    visible = {t for t, s in by_type.items() if not s.get('hidden')}
    consuming = {t for t, meta in types.items() if meta['consumes_version']}
    check('exactly the version-consuming classes are visible',
          visible == consuming,
          'docs/chore/ci/style/test/build-only windows must produce no '
          'release PR (the Q4A reading); a consuming class must never be hidden')
    expect = {'feat': 'Added', 'fix': 'Fixed', 'perf': 'Changed',
              'refactor': 'Changed', 'revert': 'Changed'}
    actual = {t: by_type[t]['section'] for t in expect if t in by_type}
    check('the visible sections are the Keep a Changelog headings',
          actual == expect, f'{actual} != {expect}')

    check('the window is anchored on the approved baseline',
          bool(re.fullmatch(r'[0-9a-f]{40}', config.get('last-release-sha') or '')),
          'last-release-sha is the machine reading of the baseline "0.1.0 '
          '(2023-03-23)" of #1578: everything merged after it is unreleased')
    depth = config.get('commit-search-depth')
    check('the search depth is a number', isinstance(depth, int), f'{depth!r}')


def window_checks(config):
    """The depth must still reach the anchor, or the window truncates silently.

    Both checks below need the anchor commit in the local object store; the
    CI runner for scripts/ checks out shallow, and a suite must report a
    missing input as a skip out loud, never as a failure it cannot know.
    """
    anchor = config.get('last-release-sha')
    if not anchor or not re.fullmatch(r'[0-9a-f]{40}', anchor):
        return
    if git('cat-file', '-e', f'{anchor}^{{commit}}').returncode != 0:
        RESULTS.append(('the commit search depth still spans the window', None,
                        'SKIP: the anchor commit is not in this checkout '
                        '(shallow clone); the check runs on full clones'))
        return
    counted = git('rev-list', '--count', f'{anchor}..HEAD')
    if counted.returncode != 0:
        return
    distance = int(counted.stdout.strip())
    depth = config.get('commit-search-depth') or 0
    check('the commit search depth still spans the window', depth > distance,
          f'depth {depth} vs {distance} commits between the anchor and HEAD; '
          'raise the depth or land the promotion of #1584, which anchors the '
          'window on a tag and retires this key')


def manifest_checks(manifest):
    version = cv.read_version(REPO)
    check('the manifest tracks the canonical version',
          manifest == {'.': version},
          f'manifest {manifest} vs VERSION {version}')


def workflow_checks(workflow):
    check('the planner is pinned to a release of the action',
          re.search(r'^\s*uses:\s+googleapis/release-please-action@v5\.0\.[0-9]+\s*$',
                    workflow, re.MULTILINE) is not None,
          'use a fixed v5.0.x release; review minor and major upgrades separately')
    check('it only plans against develop', 'target-branch: develop' in workflow)
    check('the workflow repeats the config gate, not the config',
          'skip-github-release: true' in workflow,
          'the line that keeps tags and releases off develop - its loss would '
          'otherwise be a quiet one-line diff')
    for forbidden in ('environment:', 'secrets.', 'deploy:'):
        check(f'no {forbidden!r} in the planner workflow',
              forbidden not in workflow,
              'the planner has no deployment path of any kind')
    check('dispatch carries the reviewed override',
          'release_as' in workflow and 'release-as: ${{ inputs.release_as }}' in workflow)


def changelog_checks(changelog, config, manifest):
    check('the approved baseline entry survives',
          '## [0.1.0] - 2023-03-23' in changelog)
    check('the curated Unreleased section survives',
          '## Unreleased\n' in changelog)
    # release-please inserts its release before the FIRST heading matching
    # its DEFAULT_VERSION_HEADER_REGEX ('\n###? v?[0-9[]', mirrored here).
    # The invariant that must survive the planner's own releases: that
    # heading carries the canonical version - today the baseline 0.1.0,
    # after a release PR whatever VERSION that PR moved to - so no edit of
    # this suite is ever needed inside the release flow.
    version = cv.read_version(REPO)
    first = re.search(r'\n#{2,3} v?[0-9[]', changelog)
    lands_on_canonical = (first is not None and
                          changelog.startswith(f'## [{version}]', first.start() + 1))
    check('the first version-shaped heading carries the canonical version',
          lands_on_canonical,
          f'expected "## [{version}]" where the planner inserts, found '
          f'{changelog[first.start():first.start() + 24].strip() if first else None!r}; '
          'the curated section must not look like a version (it is spelled '
          '"## Unreleased" for this reason)')


def projection_checks():
    projection = (REPO / cv.PROJECTION).read_text(encoding='utf-8')
    check('the projection carries the planner marker',
          'x-release-please-version' in projection and
          f"VERSION = '{cv.read_version(REPO)}'  # x-release-please-version" in projection,
          'the marker is what lets the release PR rewrite the projection and '
          'the generator template, not a hand, keeps it coherent')
    generator = (HERE / 'canonical_version.py').read_text(encoding='utf-8')
    check('the generator template carries the marker too',
          'x-release-please-version' in generator,
          'otherwise the next --write erases it and the planner loses the file')


# ---------------------------------------------------------------------------
# The preflight of #1935: no plan before the current version is published
# ---------------------------------------------------------------------------
# The planner used to run unconditionally, and the upstream "merged-but-untagged"
# guard of the pinned action does not prevent what happened: after the 0.2.0 plan
# of #1681 had merged, a push opened a second plan for 0.3.0 (#1934) while the
# promotion of 0.2.0 (#1933) was still queued and no v0.2.0 tag existed, and both
# changelogs described the same commits. The workflow therefore asks one question
# before it lets the action run: is the version develop carries in VERSION a
# published stable GitHub release whose tag commit develop actually carries? The
# step is extracted from the workflow and executed for real - against a throwaway
# clone of a local bare origin and a scripted `gh` - so what is asserted here is
# the shell the runner runs, not a copy of it.

PREFLIGHT_JOB = 'release_planning'
PREFLIGHT_STEP = 'Verify the last release is published and synchronized'
PREFLIGHT_ACTION = 'plan the next release of develop'
PREFLIGHT_REPOSITORY = 'mrmap-community/mrmap'
PUBLISHED = {'isDraft': False, 'isPrerelease': False,
             'publishedAt': '2026-01-01T00:00:00Z'}
GIT_IDENTITY = {
    'GIT_AUTHOR_NAME': 'MrMap Test',
    'GIT_AUTHOR_EMAIL': 'test@example.com',
    'GIT_COMMITTER_NAME': 'MrMap Test',
    'GIT_COMMITTER_EMAIL': 'test@example.com',
}


def run_git(cwd, *args):
    """git in one directory, with the job's hook path and identity neutralised."""
    proc = subprocess.run(
        ['git', '-C', str(cwd), '-c', 'core.hooksPath=/dev/null',
         '-c', 'commit.gpgsign=false', *args],
        capture_output=True, text=True, env={**os.environ, **GIT_IDENTITY})
    if proc.returncode:
        raise AssertionError(f'git {" ".join(args)} failed: {proc.stderr.strip()}')
    return proc.stdout.strip()


class PreflightWorld:
    """A clone of a local bare origin sitting on develop, plus a scripted `gh`.

    Everything the preflight reads is here: VERSION, scripts/canonical_version.py
    (the real one, so the version grammar is the shipped one), the tags and
    origin/develop. The `gh` stub answers the one call the step is allowed to
    make, for the one tag it is allowed to ask about, and refuses anything else -
    a guard that started writing would be caught by it.
    """

    def __init__(self, version):
        self.tmp = tempfile.TemporaryDirectory(prefix='mrmap-planning-preflight-')
        root = Path(self.tmp.name)
        self.origin = root / 'origin.git'
        self.work = root / 'work'
        self.bin = root / 'bin'
        self.runner_temp = root / 'runner_temp'
        self.output = root / 'github_output'
        self.bin.mkdir()
        self.runner_temp.mkdir()
        self.output.write_text('', encoding='utf-8')
        self.work.mkdir()
        run_git(root, 'init', '-q', '--bare', '--initial-branch=develop',
                str(self.origin))
        run_git(self.work, 'init', '-q', '--initial-branch=develop')
        (self.work / 'VERSION').write_text(f'{version}\n', encoding='utf-8')
        (self.work / 'scripts').mkdir()
        shutil.copy2(HERE / 'canonical_version.py', self.work / 'scripts')
        (self.work / 'README.md').write_text('mrmap\n', encoding='utf-8')
        run_git(self.work, 'remote', 'add', 'origin', str(self.origin))
        run_git(self.work, 'add', '-A')
        run_git(self.work, 'commit', '-q', '-m', 'chore: seed develop')
        run_git(self.work, 'push', '-q', '-u', 'origin', 'develop')
        self._commits = 0

    def side_commit(self):
        """A commit develop does not carry, as master's tip is before #1939."""
        run_git(self.work, 'checkout', '-q', '--detach')
        self._commits += 1
        (self.work / f'off-develop-{self._commits}.txt').write_text(
            'released on another branch\n', encoding='utf-8')
        run_git(self.work, 'add', '-A')
        run_git(self.work, 'commit', '-q', '-m', 'chore: release commit off develop')
        sha = run_git(self.work, 'rev-parse', 'HEAD')
        run_git(self.work, 'checkout', '-q', 'develop')
        return sha

    def drop_remote_develop(self):
        """Forget the remote-tracking ref: what the clone happens to carry is not
        an answer about the branch, and the step must not treat it as one."""
        run_git(self.work, 'update-ref', '-d', 'refs/remotes/origin/develop')

    def break_git(self, *subcommands, exit_code=128):
        """Make one git subcommand unable to answer, as a corrupt object store or
        a lost ref does: the guard then knows neither yes nor no."""
        (self.bin / 'git').write_text(
            '#!/usr/bin/env bash\n'
            f'for sub in {" ".join(subcommands)}; do\n'
            '  if [ "$1" = "$sub" ]; then\n'
            '    echo "git: injected failure: $sub" >&2\n'
            f'    exit {exit_code}\n'
            '  fi\n'
            'done\n'
            f'exec {shutil.which("git")} "$@"\n',
            encoding='utf-8')
        (self.bin / 'git').chmod(0o755)

    def tag(self, name, rev='HEAD', annotated=True):
        if annotated:
            run_git(self.work, 'tag', '-a', '-m', name, name, rev)
        else:
            run_git(self.work, 'tag', name, rev)
        run_git(self.work, 'push', '-q', 'origin', name)

    def gh(self, *, absent=False, release=None, error=None):
        if error is not None:
            body = f'printf %s {json.dumps(error)} >&2\nexit 1\n'
        elif absent:
            body = "printf 'release not found\\n' >&2\nexit 1\n"
        else:
            body = f'printf %s {json.dumps(json.dumps(release))}\n'
        (self.bin / 'gh').write_text(
            '#!/usr/bin/env bash\n'
            'set -uo pipefail\n'
            'if [ "${1:-}" != "release" ] || [ "${2:-}" != "view" ]; then\n'
            '  echo "gh stub: the preflight must not call gh this way: $*" >&2\n'
            '  exit 9\n'
            'fi\n'
            'if [ "${3:-}" != "$EXPECT_TAG" ]; then\n'
            '  echo "gh stub: asked for ${3:-<nothing>}, expected $EXPECT_TAG" >&2\n'
            '  exit 8\n'
            'fi\n'
            'shift 3\n'
            'while [ "$#" -gt 0 ]; do\n'
            '  case "$1" in\n'
            '    --repo|--json) shift;;\n'
            f'    {PREFLIGHT_REPOSITORY}) ;;\n'
            '    *) echo "gh stub: unexpected argument: $1" >&2; exit 7;;\n'
            '  esac\n'
            '  shift\n'
            'done\n'
            + body,
            encoding='utf-8')
        (self.bin / 'gh').chmod(0o755)

    def run(self, script, expect_tag):
        """Execute the shipped step body the way the runner hands it to bash."""
        self.output.write_text('', encoding='utf-8')
        proc = subprocess.run(
            ['bash', '-c', script], cwd=str(self.work), capture_output=True,
            text=True,
            env={**os.environ, **GIT_IDENTITY,
                 'PATH': f'{self.bin}{os.pathsep}{os.environ["PATH"]}',
                 'GITHUB_OUTPUT': str(self.output),
                 'GITHUB_REPOSITORY': PREFLIGHT_REPOSITORY,
                 'RUNNER_TEMP': str(self.runner_temp),
                 'GH_TOKEN': 'the-workflow-token',
                 'EXPECT_TAG': expect_tag})
        outputs = {}
        for line in self.output.read_text(encoding='utf-8').splitlines():
            if '=' in line:
                key, _, value = line.partition('=')
                outputs[key] = value
        return proc.returncode, outputs, proc.stdout + proc.stderr


def preflight(workflow, version, build, answer):
    """`build(world)` sets the repository state, `answer(gh)` the API's reply."""
    world = PreflightWorld(version)
    try:
        build(world)
        answer(world.gh)
        return world.run(step_script(workflow, PREFLIGHT_JOB, PREFLIGHT_STEP),
                         f'v{version}')
    finally:
        world.tmp.cleanup()


def published_release(gh):
    gh(release=PUBLISHED)


def checkout_inputs(workflow):
    """The `with:` inputs of the job's `actions/checkout` step, read as YAML.

    Read as a mapping, never as text: a comment that happens to mention
    `fetch-depth: 0` must not be able to satisfy a claim about the clone the
    guard is handed.
    """
    steps = region(job_block(workflow, PREFLIGHT_JOB).splitlines(), 'steps', 4)
    for index, line in enumerate(steps):
        if not line.strip().startswith('- name:'):
            continue
        block = []
        for following in steps[index + 1:]:
            if following.strip() and len(following) - len(following.lstrip()) <= 6:
                break
            block.append(following)
        if any(item.strip().startswith('uses: actions/checkout@') for item in block):
            inputs = region(block, 'with', 8)
            return {key: scalar(inputs, key, 10)
                    for key in ('ref', 'fetch-depth')}
    raise WorkflowReadingError('the job has no actions/checkout step to judge develop with')


def preflight_checks(workflow):
    try:
        step_script(workflow, PREFLIGHT_JOB, PREFLIGHT_STEP)
    except WorkflowReadingError as error:
        check('the preflight step of #1935 is in the workflow', False, str(error))
        return

    # Wiring first: a step that runs but gates nothing prevents nothing.
    body = job_block(workflow, PREFLIGHT_JOB)
    action_at = body.index(PREFLIGHT_ACTION)
    check('the preflight runs before the planner',
          body.index(PREFLIGHT_STEP) < action_at,
          'a guard that runs after the action is not a guard')
    check('the planner only runs when the preflight says plan',
          re.search(r'^\s*if:\s*steps\.last_release\.outputs\.plan\s*==\s*.true.',
                    body[action_at:], re.M) is not None,
          "the action step needs `if: steps.last_release.outputs.plan == 'true'`; "
          'without it the preflight observes instead of deferring')
    try:
        inputs = checkout_inputs(workflow)
    except WorkflowReadingError as error:
        ref = depth = None
        handed = f'the guard is handed no develop checkout to judge: {error}'
    else:
        ref, depth = inputs.get('ref'), inputs.get('fetch-depth')
        handed = (f'the guard is handed `ref: {ref}` at `fetch-depth: {depth}`')
    check('the preflight judges a checkout of develop, not the triggering ref',
          ref == 'develop' and depth == '0',
          f'{handed}; a queued dispatch still carries the SHA it was created at, '
          'and a shallow, tagless clone can answer neither the tag nor the '
          'reachability')
    script = step_script(workflow, PREFLIGHT_JOB, PREFLIGHT_STEP)
    check('the preflight writes nothing',
          not any(word in script for word in
                  ('git push', 'gh release create', 'gh pr', 'gh api -X')),
          'the guard reads; the tag and the release belong to release-promotion.yml')

    # The state of the defect: the 0.2.0 plan merged, VERSION is 0.2.0, the last
    # tag is v0.1.0 and no v0.2.0 release exists. This must not plan.
    code, outputs, log = preflight(
        workflow, '0.2.0', lambda world: world.tag('v0.1.0'),
        lambda gh: gh(absent=True))
    check('a merged plan whose version is not published defers',
          code == 0 and outputs.get('plan') == 'false' and 'does not exist' in log,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    # The historical bootstrap of #1578: nothing was ever tagged, so there is no
    # previous release to wait for.
    code, outputs, log = preflight(workflow, '0.1.0', lambda world: None,
                                   lambda gh: gh(absent=True))
    check('the initial release is planned without a published release',
          code == 0 and outputs.get('plan') == 'true' and 'initial release' in log,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    # No tags alone does not authorize another bootstrap at a later version.
    code, outputs, log = preflight(workflow, '0.2.0', lambda world: None,
                                   lambda gh: gh(absent=True))
    check('an untagged non-bootstrap version defers planning',
          code == 0 and outputs.get('plan') == 'false' and 'does not exist' in log,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    # A promotion that has not finished: a draft, or a prerelease, is not a
    # published stable release.
    for label, release in (
            ('draft', {'isDraft': True, 'isPrerelease': False, 'publishedAt': None}),
            ('prerelease', {'isDraft': False, 'isPrerelease': True,
                            'publishedAt': '2026-01-01T00:00:00Z'})):
        code, outputs, log = preflight(
            workflow, '0.2.0',
            lambda world: [world.tag('v0.1.0'), world.tag('v0.2.0')],
            lambda gh: gh(absent=False, release=release))
        check(f'a {label} release defers the planner',
              code == 0 and outputs.get('plan') == 'false' and label in log,
              f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    # Published, and the tag is the missing half: the desynchronization a
    # promotion that died between the release and the tag would leave behind.
    code, outputs, log = preflight(
        workflow, '0.2.0', lambda world: world.tag('v0.1.0'), published_release)
    check('a published release without its tag fails closed',
          code == 1 and 'not in the repository' in log
          and outputs.get('plan') is None,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    # Published and tagged, but the tag stands off develop - master's tip before
    # the back-merge that brought #1939 back. Nothing coherent can be planned.
    def tagged_off_develop(world):
        world.tag('v0.1.0')
        world.tag('v0.2.0', world.side_commit())

    code, outputs, log = preflight(workflow, '0.2.0', tagged_off_develop,
                                   published_release)
    check('a tag develop does not carry defers the planner',
          code == 0 and outputs.get('plan') == 'false'
          and 'develop does not carry' in log,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    # The healthy steady state, in both tag shapes: the promotion of #1584 cuts
    # an annotated tag, a hand may cut a lightweight one, both anchor a release.
    for label, annotated in (('annotated', True), ('lightweight', False)):
        code, outputs, log = preflight(
            workflow, '0.2.0',
            lambda world, on=annotated: [world.tag('v0.1.0'),
                                         world.tag('v0.2.0', annotated=on)],
            published_release)
        check(f'a published {label} tag on develop plans the next version',
              code == 0 and outputs.get('plan') == 'true' and 'may be planned' in log,
              f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    # The answer is about the branch, never about what the clone happened to
    # fetch: the step names the ref it fetches, the way the promotion's verify
    # step of #1798 does. Without that fetch the reachability question has no
    # subject and the guard has to say it does not know.
    def published_off_fetched_develop(world):
        world.tag('v0.1.0')
        world.tag('v0.2.0')
        world.drop_remote_develop()

    code, outputs, log = preflight(workflow, '0.2.0', published_off_fetched_develop,
                                   published_release)
    check('the preflight asks develop itself, not the checkout',
          code == 0 and outputs.get('plan') == 'true' and 'may be planned' in log,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    # Neither half of the git side may answer for itself. A fetch that cannot
    # reach origin and a reachability question git cannot answer are both states
    # of not knowing, and not knowing never plans.
    def fetch_broken(world):
        world.tag('v0.1.0')
        world.tag('v0.2.0')
        world.break_git('fetch')

    code, outputs, log = preflight(workflow, '0.2.0', fetch_broken, published_release)
    check('a develop that cannot be fetched fails closed',
          code == 1 and 'Could not fetch develop' in log
          and outputs.get('plan') is None,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    def reachability_broken(world):
        world.tag('v0.1.0')
        world.tag('v0.2.0')
        world.break_git('merge-base')

    code, outputs, log = preflight(workflow, '0.2.0', reachability_broken,
                                   published_release)
    check('a reachability question git cannot answer fails closed',
          code == 1 and 'Could not tell whether' in log
          and outputs.get('plan') is None,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    # Anything the preflight cannot answer is an error, never a quiet skip: a
    # guard that skips on an outage is how an unpublished version gets planned.
    code, outputs, log = preflight(
        workflow, '0.2.0', lambda world: world.tag('v0.1.0'),
        lambda gh: gh(error='gh: authentication required'))
    check('an unreadable GitHub API answer fails closed',
          code == 1 and 'Could not read' in log and outputs.get('plan') is None,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    code, outputs, log = preflight(workflow, 'v0.2', lambda world: world.tag('v0.1.0'),
                                   lambda gh: gh(absent=True))
    check('a VERSION that is not canonical SemVer fails closed',
          code == 1 and 'SemVer' in log and outputs.get('plan') is None,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')

    def tagged_tree(world):
        world.tag('v0.1.0')
        run_git(world.work, 'tag', 'v0.2.0',
                run_git(world.work, 'rev-parse', 'v0.1.0^{tree}'))

    code, outputs, log = preflight(workflow, '0.2.0', tagged_tree, published_release)
    check('a tag that does not resolve to a commit fails closed',
          code == 1 and 'does not resolve to a commit' in log
          and outputs.get('plan') is None,
          f'exit {code}, outputs {outputs}, log {log.strip()!r}')


def main():
    pr_classify = load_module('pr_classify', HERE / 'pr_classify')
    config, manifest, workflow, changelog = load_files()
    config_checks(config, pr_classify)
    window_checks(config)
    manifest_checks(manifest)
    workflow_checks(workflow)
    changelog_checks(changelog, config, manifest)
    projection_checks()
    preflight_checks(workflow)

    skipped = [r for r in RESULTS if r[1] is None]
    failed = [r for r in RESULTS if r[1] is False]
    for name, ok, detail in RESULTS:
        label = 'SKIP' if ok is None else ('PASS' if ok else 'FAIL')
        print(f'{label}  {name}' + (f'  - {detail}' if ok is not True and detail else ''))
    print(f'{"FAILED" if failed else "OK"} ({len(RESULTS) - len(skipped)} ran, '
          f'{len(skipped)} skipped)')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
