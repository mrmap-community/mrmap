#!/usr/bin/env python3
"""test_release_promotion: the native promotion workflow does what it claims.

Issue #1798 (epic #1577). The custom promotion orchestrator of #1584 is gone;
.github/workflows/release-promotion.yml is now two jobs of shell - `verify`
proves one commit is the reviewed release, `publish` tags it and creates its
release behind the protected `release-stable` environment. The workflow IS the
implementation, so the checks below run the workflow's own step scripts. They
are read out of the YAML rather than copied: a suite holding its own copy of a
step proves nothing about the file CI runs.

What is exercised, and how far it goes
--------------------------------------
The steps are driven with bash against a throw-away repository whose "origin"
is a local bare repo, with the journaling `gh` shim the lifecycle dry run uses
for the same reason: no network, no credential, and every GitHub answer a step
needs comes from a table this file controls. Each refusal the criteria name is
seen BEFORE a ref was written:

  no merged release PR                    verify refuses, publish publishes nothing
  master's tip is not the merge commit    verify refuses (master moved on its own)
  VERSION there is another version        verify refuses (not the prepared version)
  gh answers no merge commit              verify refuses rather than guessing
  the tag already stands elsewhere        verify refuses (a published tag never moves)

and then the same world publishes: annotated tag on master's tip, one GitHub
release standing on that commit, whose body carries the version, the changelog
section of that commit, both image digests and the verified sha. Publication is
still disabled upstream, so the rehearsal is pinned separately: `publish=false`
writes no tag and no release yet prints both, which is what lets this workflow
land while #1799 and #1800 wire their gates. A run whose approval queued behind
something that moved master is checked as a refusal too, because the environment
approval is granted before the write, not at it.

The publication itself is driven too, which is where #1800 moved the stable
image tags: `Tag the tested digests with the version` runs against a fake
registry that answers what a digest and a version tag carry, so the happy path
shows a registry-side copy by DIGEST, and the refusals - a non-index image, a
version tag that already stands elsewhere, a malformed or missing digest, a
digest the registry does not serve, a repository that is not the image's own,
copied bytes whose child manifests differ - are each seen to write nothing.
#1800 also deleted the
`evidence` job rather than keeping it: the required-job verdict belongs to the
`needs` graph, so what is pinned here is the graph (the job names, the
`uses:`-only shape, one protected environment, one writer) plus the summary step
that names the same facts for the reviewer without being able to veto.

Shape checks come last and are cheap: the triggers people and #1609/#1800 need,
the single `needs` edge, the protected environment on the writing job and not on
the reading one, the permissions each job actually uses, the caller's explicit
`SONAR_TOKEN` mapping and the guard step in the called workflow that refuses a
release whose Sonar analysis would have skipped, and the two upstream facts that
make release-please's own `github-release` unusable here - measured in
docs/source/development/release-promotion.rst, pinned so that swapping those
commands back in without re-measuring goes red.

Run from the repository root:  python3 scripts/test_release_promotion.py
(also run by scripts/check_repo_tooling.sh). Standard library only: the steps
come from scripts/workflow_steps.py, because PyYAML is no stdlib dependency and
a runner without it must not be able to report this suite green without having
run it. git and bash are required; docker, node and the network are not.
"""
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
import workflow_steps
WORKFLOW = REPO / ".github" / "workflows" / "release-promotion.yml"
RUNBOOK = REPO / "docs" / "source" / "administration" / "release-operator-runbook.rst"
DESIGN = REPO / "docs" / "source" / "development" / "release-promotion.rst"

RESULTS = []


def code_only(text):
    """YAML and shell comments out.

    The workflows document the commands they FORBID ("never `--provenance=false`",
    "the candidate tag is never a version tag"), so a negative check that reads the
    file reads the documentation of the rule and fails on the file that states it
    best. Same distinction scripts/test_release_images.py draws.
    """
    return "\n".join(line for line in text.splitlines()
                      if not line.lstrip().startswith("#"))


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    return bool(ok)


def job_condition(text, job):
    """The job's own `if:` as written, with a folded scalar joined to one line.

    Read rather than assumed, because whether a job runs at all is as
    load-bearing as what its steps do: a SKIPPED job satisfies the `needs` of a
    downstream job exactly as a green one does.
    """
    block = workflow_steps.job_block(text, job).splitlines()
    found, collected, indent = False, [], None
    for line in block:
        stripped = line.strip()
        if not found:
            if line.startswith("    if:"):
                rest = stripped[3:].strip()
                if rest and not rest.startswith((">", "|")):
                    return rest
                found, indent = True, len(line) - len(line.lstrip())
            continue
        if not stripped:
            continue
        if len(line) - len(line.lstrip(" ")) <= indent:
            break
        collected.append(stripped)
    if not found:
        raise workflow_steps.WorkflowReadingError(f"job {job!r} has no if:")
    return " ".join(collected)


def job_runs(text, job, context):
    """Whether the runner starts `job` for `context`, plus the condition read.

    The expression language here is deliberately tiny - `&&`, `||`, parentheses,
    `!=` / `==` and quoted strings are everything a job `if:` of these workflows
    has ever used - and anything else, including a context name this test forgot
    to supply, comes back as `(None, why)` so the caller reports a failed check
    rather than dying or guessing.
    """
    try:
        condition = job_condition(text, job)
    except workflow_steps.WorkflowReadingError as exc:
        if "has no if:" in str(exc):
            return True, "always runs (no job `if:`)"
        return None, str(exc)
    expression = condition
    for name in sorted(context, key=len, reverse=True):
        expression = expression.replace(name, repr(context[name]))
    for prefix in ("inputs.", "vars.", "github."):
        if prefix in expression:
            return None, f"unresolved context in {condition!r}"
    expression = (expression.replace("&&", " and ").replace("||", " or ")
                  .replace("!=", "\0").replace("==", "\1")
                  .replace("\0", " != ").replace("\1", " == "))
    try:
        return bool(eval(expression, {"__builtins__": {}}, {})), condition
    except SyntaxError as exc:
        return None, f"{condition!r}: {exc}"


GIT_ENV = dict(os.environ,
               GIT_AUTHOR_NAME="release test", GIT_AUTHOR_EMAIL="ci@example.invalid",
               GIT_COMMITTER_NAME="release test", GIT_COMMITTER_EMAIL="ci@example.invalid",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
               GIT_TERMINAL_PROMPT="0")


def git(*argv, cwd):
    return subprocess.run(["git", *argv], cwd=str(cwd), env=GIT_ENV,
                          capture_output=True, text=True)


def git_ok(*argv, cwd):
    proc = git(*argv, cwd=cwd)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(argv)}: {proc.stderr.strip()}")
    return proc.stdout.strip()


# ------------------------------------------------------------------ gh shim
#
# The contract test_release_lifecycle_dry_run.py uses for the same reason: state
# in a JSON file, every call appended to a journal, and an unhandled call is an
# error rather than a silent success. `pr list` answers only the query the
# workflow actually makes, so a step that asked GitHub something else gets an
# empty answer and refuses - the honest direction for a promotion tool to fail.
GH_SHIM = """#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["GH_JOURNAL"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\\n")
state = json.load(open(os.environ["GH_STATE"], encoding="utf-8"))


def flag(name):
    return argv[argv.index(name) + 1] if name in argv else None


if argv[:2] == ["pr", "list"]:
    want = (flag("--base"), flag("--head"), flag("--state"))
    if want != ("master", "develop", "merged"):
        sys.stderr.write("gh shim: unexpected pr list query %r\\n" % (want,))
        sys.exit(1)
    rows = state["merged_release_prs"]
    if flag("--jq") is not None:
        # answers the workflow's own jq program by reading the table rather than
        # by reimplementing jq: a null mergeCommit is dropped, the newest
        # mergedAt wins.
        rows = [r for r in rows if (r.get("mergeCommit") or {}).get("oid")]
        if not rows:
            print("")
        else:
            latest = sorted(rows, key=lambda r: r["mergedAt"])[-1]
            print("%d %s" % (latest["number"], latest["mergeCommit"]["oid"]))
    else:
        print(json.dumps(rows))
elif argv[:2] == ["release", "view"]:
    tag = argv[2]
    found = next((r for r in state["releases"] if r["tagName"] == tag), None)
    if found:
        print(found["body"])
    else:
        sys.stderr.write("release not found\\n")
        sys.exit(1)
elif argv[:2] == ["release", "create"]:
    tag = argv[2]
    if any(r["tagName"] == tag for r in state["releases"]):
        sys.stderr.write("gh shim: release %s already exists\\n" % tag)
        sys.exit(1)
    state["releases"].append({"tagName": tag, "target": flag("--target"),
                              "body": open(flag("--notes-file"), encoding="utf-8").read(),
                              "title": flag("--title"),
                              "notes_file": flag("--notes-file")})
    json.dump(state, open(os.environ["GH_STATE"], "w", encoding="utf-8"))
    print("https://github.example.test/releases/" + tag)
else:
    sys.stderr.write("gh shim: unhandled call: " + " ".join(argv) + "\\n")
    sys.exit(1)
"""

# Stands in for `docker buildx imagetools` so the tagging step can be RUN rather
# than read. Registry answers come from a JSON table the scenario supplies; the
# `create` answer mutates that table, because the step reads the tag back after
# writing it and a fake that forgot its own writes would fail every honest
# publication. It is a registry, not a mock of the step: it knows references,
# manifests and child manifests, and nothing about what the step should decide.
FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, sys

with open(os.environ["FAKE_CALLS"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")

state_path = os.environ["FAKE_SERVED_FILE"]
try:
    with open(state_path, encoding="utf-8") as fh:
        served = json.load(fh)
except FileNotFoundError:
    served = {}


def save():
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(served, fh)


def fail(message, code=1):
    print(message, file=sys.stderr)
    sys.exit(code)


argv = sys.argv[1:]
if argv[:2] != ["buildx", "imagetools"]:
    fail(f"fake docker: unexpected call {' '.join(argv)}; only imagetools is served")


def reference(args):
    skip = {"--format", "--tag", "--builder", "--progress"}
    out, after = [], False
    for a in args:
        if after:
            after = False
            continue
        if a in skip:
            after = True
            continue
        if a.startswith("-"):
            continue
        out.append(a)
    return out[-1] if out else ""


fmt = ""
for i, a in enumerate(argv):
    if a == "--format" and i + 1 < len(argv):
        fmt = argv[i + 1]
    elif a.startswith("--format="):
        fmt = a.split("=", 1)[1]

if "inspect" in argv:
    ref = reference(argv)
    if ref not in served or ref == "_tamper":
        fail(f"ERROR: {ref}: not found")
    entry = served[ref]
    if "error" in entry:
        fail(entry["error"])
    if "MediaType" in fmt:
        print(entry["manifest"].get(
            "mediaType", "application/vnd.oci.image.index.v1+json"))
    elif "json" in fmt:
        print(json.dumps(entry["manifest"]))
    else:
        print(entry["manifest"].get("digest", ""))
    sys.exit(0)

if "create" in argv:
    src = reference(argv)
    if src not in served:
        fail(f"no such reference: {src}")
    tag = argv[argv.index("--tag") + 1] if "--tag" in argv else None
    if tag is None:
        fail("fake docker: create without --tag")
    tamper = served.get("_tamper") or {}
    served[tag] = json.loads(json.dumps(tamper[tag] if tag in tamper
                                        else served[src]))
    if "--prefer-index=false" not in argv:
        served[tag]["manifest"]["digest"] = "sha256:" + "f" * 64
    save()
    print(f"pushed {tag}")
    sys.exit(0)

fail(f"fake docker: unhandled imagetools verb in {' '.join(argv)}")
"""

VERSION = "0.2.0"
BACKEND_DIGEST = "sha256:" + "a" * 64
FRONTEND_DIGEST = "sha256:" + "b" * 64
BACKEND_REPOSITORY = "ghcr.io/mrmap-community/mrmap-backend"
FRONTEND_REPOSITORY = "ghcr.io/mrmap-community/mrmap-frontend"
REGISTRY_HOST = "ghcr.io"
# The required jobs of the promotion. Read from the workflow in shape_checks()
# and pinned here, because the graph checks below have to name every one of them:
# a job renamed in the workflow that stayed off this list would silently stop
# being tested, which is the direction a suite must never be able to take.
#
# There is no `evidence` entry and no evidence step any more (#1800 review): the
# conclusions of these jobs decide publication through `needs`, in GitHub, before
# any job of this workflow is scheduled. What this suite therefore pins about a
# non-green job is the wiring that makes it fatal, not a parser that re-reads it.
# No CodeQL job either - the scanner is disabled by maintainer decision and
# SonarCloud is the security gate, so a required CodeQL job here would be a
# release that can never happen.
REQUIRED_JOBS = ["qa", "gates", "images", "docs"]
PREPARE_STEP = "Check release refs and prepare the reviewed notes"
SUMMARY_STEP = "Summarise the evidence this publication stands on"
TAG_STEP = "Tag the tested digests with the version"
PUBLISH_STEP = "Publish the tag and the GitHub release"
QA_WORKFLOW = REPO / ".github" / "workflows" / "quality-assurance.yml"
GATES_WORKFLOW = REPO / ".github" / "workflows" / "release-gates.yml"
DOCS_WORKFLOW = REPO / ".github" / "workflows" / "docs.yml"
IMAGES_WORKFLOW = REPO / ".github" / "workflows" / "release-images.yml"
SONAR_GUARD_STEP = "Guard a release run against a skipped Sonar analysis"
# The jobs of the workflows the promotion calls, pinned by name for
# called_jobs_never_skip_a_release(). They are pinned rather than read because a
# job that is renamed out of a called workflow disappears from a check that reads
# the file, which is the one outcome such a check must not be able to reach.
QA_JOBS = ["pre-commit-checks", "acceptance-tests", "unit-tests", "frontend-tests",
           "backend-coverage", "orm-static-analysis", "sonarcloud"]
GATES_JOBS = ["api-contract", "release-gates"]
DOCS_JOBS = ["portal"]
# The jobs whose success the images workflow admits as "the candidate was
# checked": the builds themselves are not verdicts, their consumers are.
IMAGES_JOBS = ["smoke", "verify-provenance"]
# The release-only assertion of each called workflow: the step that binds
# the runner to the exact candidate its caller was asked to release.
RUN_REVISION_STEP = "Assert the run is of the reviewed revision"
BUILD_REVISION_STEP = "Assert the build is of the reviewed revision"

CHANGELOG = """# Changelog

## Unreleased

### Added
- Curated entry written by a human.

## [0.2.0](https://github.example.test/compare/v0.1.0...v0.2.0) (2026-11-26)

### Added

* the first planned feature

### Fixed

* a repair worth a note

## [0.1.0] - 2023-03-23

### Added
- The old released baseline.
"""


# ---------------------------------------------------------------- test world
class World:
    """One throw-away repository plus the GitHub answers the workflow reads.

    `origin` is a local bare repo, so no ref a run writes ever leaves the
    temporary directory. `merged_release_prs` is what `gh pr list` answers, so
    the state under test is exactly the state the step is being asked about.
    """

    def __init__(self, tmp):
        self.dir = Path(tmp)
        origin = self.dir / "origin.git"
        self.repo = self.dir / "clone"
        self.gh = self.dir / "gh"
        self.state_path = self.dir / "gh-state.json"
        self.journal_path = self.dir / "gh-journal.jsonl"
        # The registry the image-tagging step talks to, as a file: a tag this
        # fake "created" has to still be there for the identity comparison the
        # same step performs afterwards, exactly like the registry-side copy it
        # stands in for. `docker` is the only CLI the step under test calls.
        self.bin = self.dir / "bin"
        self.bin.mkdir(exist_ok=True)
        fake = self.bin / "docker"
        fake.write_text(FAKE_DOCKER, encoding="utf-8")
        fake.chmod(fake.stat().st_mode | 0o755)
        self.calls_path = self.dir / "docker-calls.jsonl"
        self.served_path = self.dir / "served.json"
        self.gh.write_text(GH_SHIM, encoding="utf-8")
        self.gh.chmod(0o755)
        self.state = {"merged_release_prs": [], "releases": []}
        self.save()
        self.journal_path.write_text("", encoding="utf-8")
        git_ok("init", "--bare", "--initial-branch=develop", str(origin), cwd=self.dir)
        git_ok("clone", "-q", str(origin), str(self.repo), cwd=self.dir)
        for key, value in (("user.email", "ci@example.invalid"),
                           ("user.name", "release test"),
                           ("commit.gpgsign", "false")):
            git_ok("config", key, value, cwd=self.repo)
        (self.repo / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        (self.repo / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
        (self.repo / "app.txt").write_text("baseline\n", encoding="utf-8")
        git_ok("add", "-A", cwd=self.repo)
        git_ok("commit", "-q", "-m", "chore: the shape of a deployment", cwd=self.repo)
        git_ok("push", "-q", "origin", "HEAD:refs/heads/develop", cwd=self.repo)
        git_ok("push", "-q", "origin", "HEAD:refs/heads/master", cwd=self.repo)
        self.release_pr_number = 1700
        self.merge_commit = None

    def save(self):
        self.state_path.write_text(json.dumps(self.state), encoding="utf-8")

    def gh_state(self):
        """Always re-read the file: the shim writes there, so the in-memory
        dict is only what this world asked GitHub, never what it answered."""
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    # -- the history the planner and the reviewed merge would have produced --
    def prepare_release_pr(self, version=VERSION):
        git_ok("checkout", "-q", "-B", "develop", "origin/develop", cwd=self.repo)
        (self.repo / "VERSION").write_text(version + "\n", encoding="utf-8")
        git_ok("add", "-A", cwd=self.repo)
        git_ok("commit", "-q", "-m", f"chore: release {version}", cwd=self.repo)
        git_ok("push", "-q", "origin", "HEAD:refs/heads/develop", cwd=self.repo)
        return git_ok("rev-parse", "HEAD", cwd=self.repo)

    def merge_to_master(self):
        """The reviewed develop -> master merge, landed the way GitHub lands it:
        a merge commit whose parents are master's tip and develop's tip, so
        master carries the candidate's tree without being the candidate."""
        git_ok("fetch", "-q", "origin", cwd=self.repo)
        git_ok("checkout", "-q", "-B", "master", "origin/master", cwd=self.repo)
        git_ok("merge", "--no-ff", "-q", "-m",
               f"Merge pull request #{self.release_pr_number} from mrmap-community/develop",
               "-m", "release: promote 0.2.0", "origin/develop", cwd=self.repo)
        git_ok("push", "-q", "origin", "HEAD:refs/heads/master", cwd=self.repo)
        self.merge_commit = git_ok("rev-parse", "HEAD", cwd=self.repo)
        self.state["merged_release_prs"] = [{
            "number": self.release_pr_number,
            "mergedAt": "2026-11-26T00:00:00Z",
            "mergeCommit": {"oid": self.merge_commit},
        }]
        self.save()
        return self.merge_commit

    # -- the steps under test ----------------------------------------------
    def run_step(self, text, job, step_name, env_extra):
        script = step_script(text, job, step_name)
        path = self.dir / f"{job}.sh"
        path.write_text(script, encoding="utf-8")
        env = dict(GIT_ENV,
                   GH_TOKEN="",
                   GITHUB_REPOSITORY="mrmap-community/mrmap",
                   GITHUB_OUTPUT=str(self.dir / "gh-output"),
                   GITHUB_STEP_SUMMARY=str(self.dir / "gh-step-summary"),
                   RUNNER_TEMP=str(self.dir),
                   PATH=f"{self.dir}" + os.pathsep + os.environ.get("PATH", ""))
        env.update(GH_STATE=str(self.state_path), GH_JOURNAL=str(self.journal_path))
        env.update(env_extra)
        # The fake registry only shadows the real `docker` for the steps that ask
        # for it, so a step that shells out to docker by accident elsewhere still
        # reaches the real binary rather than being silently satisfied.
        if env.pop("_FAKE_REGISTRY", None):
            self.calls_path.write_text("", encoding="utf-8")
            self.served_path.write_text(env.pop("_FAKE_SERVED", "{}"),
                                        encoding="utf-8")
            env["FAKE_CALLS"] = str(self.calls_path)
            env["FAKE_SERVED_FILE"] = str(self.served_path)
            env["PATH"] = f"{self.bin}" + os.pathsep + env["PATH"]
        (self.dir / "gh-output").write_text("", encoding="utf-8")
        (self.dir / "gh-step-summary").write_text("", encoding="utf-8")
        proc = subprocess.run(["bash", str(path)], cwd=str(self.repo), env=env,
                              capture_output=True, text=True, timeout=180)
        outputs = {}
        for line in (self.dir / "gh-output").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                outputs[key] = value
        return proc, outputs

    def docker_calls(self):
        """What the fake registry saw, as argv per invocation."""
        if not self.calls_path.exists():
            return []
        return [json.loads(line) for line in
                self.calls_path.read_text(encoding="utf-8").splitlines() if line]

    def verify(self, text, version=VERSION):
        return self.run_step(text, "verify",
                             "Verify the reviewed release pull request",
                             {"VERSION": version})

    def publish(self, text, outputs=None, version=VERSION, publish=True,
                digests=None, checks_complete=True):
        # The digests arrive as the build job's outputs, which is what #1800
        # made them: two named values from `needs`, not a text a caller types.
        digests = {"mrmap-backend": BACKEND_DIGEST,
                   "mrmap-frontend": FRONTEND_DIGEST} if digests is None \
            else dict(digests)
        outputs = outputs or {}
        env = {"VERSION": outputs.get("version", version),
               "MERGE_COMMIT": outputs.get("merge_commit", self.merge_commit or ""),
               "TAG": outputs.get("tag", f"v{version}"),
               "PUBLISH": "true" if publish else "false",
               "CHECKS_COMPLETE": str(checks_complete).lower(),
               "BACKEND_DIGEST": digests.get("mrmap-backend", ""),
               "FRONTEND_DIGEST": digests.get("mrmap-frontend", "")}
        proc, prepared = self.run_step(text, "publish", PREPARE_STEP, env)
        if proc.returncode:
            return proc, prepared
        proc, _ = self.tag_images(text, outputs, publish=publish, digests=digests)
        if proc.returncode:
            return proc, {}
        env.update(STANDING=prepared["standing"], RELEASE_EXISTS=prepared.get("release_exists", ""))
        return self.run_step(text, "publish", PUBLISH_STEP, env)

    def summary(self, text, outputs=None, results=None, digests=None):
        """Drive the publish job's summary step with what `needs` hands it.

        The step is a statement for the reviewer, not a gate (#1800), so the
        scenario below asks what it PRINTS rather than driving every conclusion
        through it - the graph shape checks are what pin a non-green job out of
        publication. Still: Actions answers for every required job, and a job
        that never scheduled yields an empty string, so `results` can express
        that state here too.
        """
        outputs = outputs or {}
        conclusions = {job: "success" for job in REQUIRED_JOBS}
        conclusions.update({} if results is None else results)
        digests = {"mrmap-backend": BACKEND_DIGEST,
                   "mrmap-frontend": FRONTEND_DIGEST} if digests is None \
            else dict(digests)
        env = {"VERSION": outputs.get("version", VERSION),
               "MERGE_COMMIT": outputs.get("merge_commit",
                                           self.merge_commit or "")}
        for job, conclusion in conclusions.items():
            env[f"{job.upper()}_RESULT"] = "" if conclusion is None else conclusion
        env["BACKEND_DIGEST"] = digests.get("mrmap-backend", "")
        env["FRONTEND_DIGEST"] = digests.get("mrmap-frontend", "")
        return self.run_step(text, "publish", SUMMARY_STEP, env)

    def tag_images(self, text, outputs=None, publish=True, digests=None,
                   repositories=None, served=None):
        """The stable image tagging step, against the fake registry.

        `served` is the registry's whole answer, so a conflict, an unresolvable
        digest or a mismatched copy is expressed as data rather than as a mock
        of the step's own logic. By default both digests resolve, nothing is
        tagged yet, and each names a manifest with two child manifests.
        """
        outputs = outputs or {}
        digests = {"mrmap-backend": BACKEND_DIGEST,
                   "mrmap-frontend": FRONTEND_DIGEST} if digests is None \
            else dict(digests)
        repositories = {"mrmap-backend": BACKEND_REPOSITORY,
                        "mrmap-frontend": FRONTEND_REPOSITORY} \
            if repositories is None else dict(repositories)
        if served is None:
            served = {}
            for repository, digest in zip(repositories.values(), digests.values()):
                served[f"{repository}@{digest}"] = {
                    "manifest": {"digest": digest,
                                 "manifests": [{"digest": "sha256:" + "11" * 32},
                                               {"digest": "sha256:" + "22" * 32}]}}
        env = {"VERSION": outputs.get("version", VERSION),
               "CANDIDATE_SHA": outputs.get("merge_commit",
                                            self.merge_commit or ""),
               "PUBLISH": "true" if publish else "false",
               "BACKEND_DIGEST": digests.get("mrmap-backend", ""),
               "FRONTEND_DIGEST": digests.get("mrmap-frontend", ""),
               "BACKEND_REPOSITORY": repositories.get("mrmap-backend", ""),
               "FRONTEND_REPOSITORY": repositories.get("mrmap-frontend", ""),
               # the host this run logged into, which every repository must be on
               "REGISTRY_HOST": REGISTRY_HOST,
               "_FAKE_REGISTRY": "1", "_FAKE_SERVED": json.dumps(served)}
        return self.run_step(text, "publish", TAG_STEP, env)

    # -- reading the world back --------------------------------------------
    def journal(self):
        return [json.loads(line) for line in
                self.journal_path.read_text(encoding="utf-8").splitlines() if line]

    def remote_ref(self, ref):
        for line in git("ls-remote", "origin", ref, cwd=self.repo).stdout.splitlines():
            sha, name = line.split("\t", 1)
            if name == ref:
                return sha
        return None

    def tag_commit(self, tag):
        return (self.remote_ref(f"refs/tags/{tag}^{{}}")
                or self.remote_ref(f"refs/tags/{tag}"))

    def master(self):
        return self.remote_ref("refs/heads/master")

    def tags(self):
        out = git("ls-remote", "--tags", "origin", cwd=self.repo)
        return sorted(line.split("\t")[-1].replace("refs/tags/", "")
                      for line in out.stdout.splitlines()
                      if "->" not in line and not line.endswith("^{}"))


# ---------------------------------------------------------- workflow reading
def load_workflow():
    """The workflow text the steps are read out of.

    Not a parse: scripts/workflow_steps.py reads the `run:` blocks, and it
    raises rather than guessing at a shape it does not read, which main()
    reports as a failure. A runner without PyYAML gets the same checks as one
    with it, because there is nothing here left to skip.
    """
    return WORKFLOW.read_text(encoding="utf-8")


def commands(job, step_name, text):
    """The step's script without its comment lines.

    A check that a command is absent has to mean absent from what bash runs: the
    header comments of these steps name the very commands they forbid, and a
    substring test over the whole script would fail on the explanation.
    """
    script = step_script(text, job, step_name)
    return "\n".join(line for line in script.splitlines()
                      if not line.lstrip().startswith("#"))


def step_script(text, job, step_name):
    return workflow_steps.step_script(text, job, step_name)


def needs_of(block):
    """The `needs:` of a job block, written as one job name or as a list.

    Actions accepts both shapes, and the wiring check has to read both: a `needs`
    nobody parses reads as "nothing is required".
    """
    lines = block.splitlines() if isinstance(block, str) else list(block)
    for index, line in enumerate(lines):
        if line.strip().startswith("needs:") \
                and (len(line) - len(line.lstrip(" "))) == 4:
            inline = line.split(":", 1)[1].strip().strip("'\"")
            if inline:
                return [inline]
            out = []
            for follow in lines[index + 1:]:
                if not follow.strip():
                    continue
                if (len(follow) - len(follow.lstrip(" "))) <= 4:
                    break
                out.append(follow.strip().lstrip("- ").strip())
            return out
    return []


# ------------------------------------------------------------------- checks
def shape_checks(text):
    """The wiring the criteria depend on, read out of the file CI runs.

    Through scripts/workflow_steps.py rather than a YAML library: PyYAML is no
    stdlib dependency and no runner carries it, so a suite that skipped its
    checks for want of it would report green having tested nothing - which is
    how this suite first behaved in CI.
    """
    def reads(block, key, indent):
        lines = block.splitlines() if isinstance(block, str) else block
        return (any(l.strip().startswith(key + ":") for l in lines)
                and workflow_steps.scalar(block, key, indent))

    on = workflow_steps.region(text, "on", 0)
    triggers = workflow_steps.keys(on, 2)
    check("the workflow is dispatched by people and callable, never scheduled or push-triggered",
          set(triggers) == {"workflow_dispatch", "workflow_call"}, str(sorted(triggers)))

    dispatch_inputs = workflow_steps.region(
        workflow_steps.region(on, "workflow_dispatch", 2), "inputs", 4)
    names = workflow_steps.keys(dispatch_inputs, 6)
    check("dispatch requires the reviewed version and defaults publish to off",
          {"version", "publish"} <= set(names)
          and reads(workflow_steps.region(dispatch_inputs, "version", 6),
                    "required", 8) == "true"
          and reads(workflow_steps.region(dispatch_inputs, "publish", 6),
                    "default", 8) == "false",
          str(names))
    callable_inputs = workflow_steps.region(
        workflow_steps.region(on, "workflow_call", 2), "inputs", 4)
    check("the callable inputs mirror the dispatch inputs, so #1609 and #1800 read one interface",
          workflow_steps.keys(callable_inputs, 6) == names,
          str(workflow_steps.keys(callable_inputs, 6)))

    concurrency = workflow_steps.region(text, "concurrency", 0)
    check("one promotion runs at a time and a re-dispatch never cancels a run that may have tagged",
          reads(concurrency, "group", 2) == "release-promotion"
          and reads(concurrency, "cancel-in-progress", 2) == "false",
          str(concurrency))

    jobs = workflow_steps.keys(workflow_steps.region(text, "jobs", 0), 2)
    blocks = {job: workflow_steps.job_block(text, job) for job in jobs}
    # #1800: the release runs the checks that exist. Each required job is a
    # `uses:` of the workflow an ordinary change already runs, called with the
    # commit `verify` proved, so a release cannot pass a check the change did not
    # have to pass and vice versa. Deriving the pairs here rather than naming the
    # workflows twice means a call renamed in the workflow goes red in the check
    # below instead of quietly narrowing what is tested.
    #
    # No CodeQL entry (#1800 review): CodeQL is disabled by maintainer decision
    # and SonarCloud is the security gate, so a required CodeQL job would be a
    # release that can never happen. The check below pins its ABSENCE too.
    required = {"qa": "quality-assurance.yml",
                "gates": "release-gates.yml",
                "images": "release-images.yml",
                "docs": "docs.yml"}
    check("every required job calls an existing workflow for the verified commit",
          all(f"uses: ./.github/workflows/{workflow}" in blocks[job]
              and "sha: ${{ needs.verify.outputs.merge_commit }}" in blocks[job]
              and "runs-on" not in blocks[job] and "steps:" not in blocks[job]
              for job, workflow in required.items()),
          {job: blocks.get(job, "")[:120] for job in required})
    check("the required jobs are the ones this suite pins, and only they",
          sorted(required) == sorted(REQUIRED_JOBS),
          f"workflow {sorted(required)} suite {sorted(REQUIRED_JOBS)}")
    # read out of the CODE, not the prose: the header explains why no scanner
    # beyond Sonar is required of a release, and that paragraph names the tool.
    check("no second scanner is required of a release",
          "codeql" not in [job.lower() for job in jobs]
          and "codeql" not in code_only(text).lower(),
          [job for job in jobs if "codeql" in job.lower()])
    # The interface between the two files. A called workflow inherits its
    # caller's revision unless it is told otherwise, so the `sha:` in the `with:`
    # above is only worth what the called workflow makes of it: it must DECLARE a
    # required sha input, check THAT revision out, and prove the thing it judges
    # really is that revision before it can report itself green. Asserted from the
    # called file rather than from memory of it, because a gate that stopped
    # honouring the input would otherwise keep the promotion green while judging
    # somebody else's commit - which is the failure #1800 exists to prevent.
    for job, workflow in required.items():
        called = (REPO / ".github" / "workflows" / workflow).read_text(
            encoding="utf-8")
        try:
            sha_input = workflow_steps.region(
                workflow_steps.region(
                    workflow_steps.region(called, "workflow_call", 2),
                    "inputs", 4), "sha", 6)
        except workflow_steps.WorkflowReadingError as exc:
            sha_input = [str(exc)]
        check(f"the {job} job's workflow declares the revision as a required input",
              any("required: true" in line for line in sha_input)
              and any("type: string" in line for line in sha_input),
              f"{workflow}: {sha_input[:3]}")
        # Two ways to prove the reviewed revision is what is being judged, and
        # both are accepted because they belong to different kinds of job: a test
        # or gate job compares the tree the runner holds, the image build compares
        # the revision label of the bytes it built (#1799), which is the stronger
        # statement where a checkout says nothing about the image.
        check(f"and the {job} workflow checks that revision out and proves it holds it",
              "ref: ${{ inputs.sha }}" in called
              and any("^[0-9a-f]{40}$" in line or "^sha256:" in line
                      or "[[ \"$SHA\" =~ ^[0-9a-f]{40}$" in line
                      for line in called.splitlines())
              and ("git rev-parse HEAD" in called
                   or "org.opencontainers.image.revision" in called),
              f"{workflow} could judge the promotion's dispatch commit")

    check("verify, every required job and publish, each needing what it needs",
          set(jobs) == {"verify", "publish"} | set(required)
          and all(reads(blocks[job], "needs", 4) == "verify" for job in required)
          and sorted(needs_of(blocks["publish"]))
              == sorted(["verify"] + list(required)),
          str({job: needs_of(block) for job, block in blocks.items()}))
    # #1800 review: publication is decided by GitHub's job graph, not by a job
    # of this workflow re-reading job conclusions. `publish` therefore needs each
    # required job DIRECTLY, and there is no `evidence` job between them: a
    # dependency that is failed, cancelled, skipped or never scheduled leaves the
    # writing job unscheduled, which is a property of `needs` and needs no code.
    # A second verdict job would be a second answer to that question, and the
    # checks below pin that it is gone rather than testing what it used to print.
    check("the writing job needs every required job itself, with no verdict job between",
          all(job in needs_of(blocks["publish"]) for job in required)
          and "evidence" not in jobs,
          str(needs_of(blocks["publish"])))
    check("the stable publisher pins the Buildx CLI used for digest-preserving copies",
          re.search(
              r"uses: docker/setup-buildx-action@[0-9a-f]{40} # v4\.4\.1\n"
              r"\s+with:\n\s+version: v0\.39\.1", blocks["publish"]),
          "set up buildx" in blocks["publish"])
    summary_script = commands("publish", SUMMARY_STEP, text)
    check("the summary names each required job, both digests and the commit for the reviewer",
          all(f"needs.{job}.result" in blocks["publish"] for job in required)
          and "needs.images.outputs.backend_digest" in blocks["publish"]
          and "needs.images.outputs.frontend_digest" in blocks["publish"]
          and "GITHUB_STEP_SUMMARY" in summary_script
          and "$MERGE_COMMIT" in summary_script,
          summary_script[:160])
    check("the summary states the evidence and decides nothing - no verdict of its own",
          "exit 1" not in summary_script and "problems" not in summary_script
          and "if [ \"$result\" != \"success\" ]" not in summary_script,
          summary_script[:200])

    # #1800: only one job writes, and it is downstream of everything. The images
    # workflow stages candidates and has no stable ref of its own, so a version
    # tag cannot exist before the gates have run; one approval covers one release.
    check("only the publishing job sits behind the protected environment",
          reads(blocks["publish"], "environment", 4) == "release-stable"
          and all("environment:" not in block
                  for job, block in blocks.items() if job != "publish"),
          str({job: ("release-stable" if "environment:" in block else None)
               for job, block in blocks.items()}))
    check("least privilege: read at the top, write only where the release is written",
          reads(workflow_steps.region(text, "permissions", 0), "contents", 2) == "read"
          and reads(workflow_steps.region(blocks["publish"], "permissions", 4),
                    "contents", 6) == "write"
          and not any("contents: write" in block
                      for job, block in blocks.items() if job != "publish"),
          str({job: ("write" if "contents: write" in block else "read")
               for job, block in blocks.items()}))
    # #1800 review, permissions: a job that calls a reusable workflow cannot
    # grant it more than it holds, so the build's needs must be named EXACTLY on
    # the caller. Too little and the release build cannot push or attest; too much
    # (a blanket `contents: write`, a workflow-wide grant) is a wider credential
    # than the act requires. Pinned as a set so neither drift is silent.
    images_perms = workflow_steps.keys(
        workflow_steps.region(blocks["images"], "permissions", 4), 6)
    check("the images call grants exactly the build's own permissions",
          sorted(images_perms) == ["attestations", "contents", "id-token", "packages"]
          and "packages: write" in blocks["images"]
          and "id-token: write" in blocks["images"]
          and "attestations: write" in blocks["images"]
          and "contents: read" in blocks["images"]
          and "security-events:" not in blocks["images"],
          str(images_perms))
    # ...and the workflow it calls still asks per job, so the grant above is a
    # ceiling and not the thing that actually scopes each step.
    images_workflow = IMAGES_WORKFLOW.read_text(encoding="utf-8")
    images_jobs = workflow_steps.keys(
        workflow_steps.region(images_workflow, "jobs", 0), 2)
    check("the build workflow still scopes each of its jobs on its own",
          all("permissions:" in workflow_steps.job_block(images_workflow, job)
              for job in images_jobs)
          and "packages: write" in workflow_steps.job_block(
              images_workflow, "build-backend")
          and "packages: read" in workflow_steps.job_block(images_workflow, "smoke")
          and "id-token" not in workflow_steps.job_block(
              images_workflow, "verify-provenance"),
          images_jobs)
    # #1800 review, secrets: a called workflow receives no secret it has not
    # declared, and QA reads exactly one. Pinning the mapping here is what makes
    # "the release's security scan was skipped for a missing credential" a red
    # test instead of a green release; `secrets: inherit` would be the wrong fix
    # and is refused by the same check.
    check("the qa call passes exactly the one secret the QA workflow reads",
          "SONAR_TOKEN: ${{ secrets.SONAR_TOKEN }}" in blocks["qa"]
          and "secrets: inherit" not in code_only(text)
          and blocks["qa"].count("secrets.") == 1,
          [line.strip() for line in blocks["qa"].splitlines()
           if "secrets" in line])
    qa_text = QA_WORKFLOW.read_text(encoding="utf-8")
    qa_callable = workflow_steps.region(qa_text, "workflow_call", 2)
    qa_secrets = workflow_steps.region(qa_callable, "secrets", 4)
    check("the QA workflow declares that secret to its callers, as required",
          any("required: true" in line
              for line in workflow_steps.region(qa_secrets, "SONAR_TOKEN", 6)),
          str(workflow_steps.region(qa_secrets, "SONAR_TOKEN", 6)[:4]))
    check("and it is the only secret a release call can reach",
          workflow_steps.keys(qa_secrets, 6) == ["SONAR_TOKEN"],
          str(workflow_steps.keys(qa_secrets, 6)))
    qa_outputs = workflow_steps.region(qa_callable, "outputs", 4)
    qa_checked_sha = "\n".join(
        workflow_steps.region(qa_outputs, "checked_sha", 6))
    check("QA reports the candidate only when every required child job succeeds",
          all(f"jobs.{job}.result == 'success'" in qa_checked_sha
              for job in QA_JOBS)
          and "inputs.sha" in qa_checked_sha,
          qa_checked_sha)
    # #1800 review: the same pin for the other three called workflows. publish
    # admits a release only when each of them echoes the candidate back, so the
    # conjunction that produces that echo - every required job of the called
    # workflow AND the pinned input - is part of the release contract, not an
    # implementation detail of the called file. Unpinned, dropping a job from
    # the conjunction silently widens what publish will accept.
    for label, called_path, required in (
            ("release-gates.yml", GATES_WORKFLOW, GATES_JOBS),
            ("docs.yml", DOCS_WORKFLOW, DOCS_JOBS),
            ("release-images.yml", IMAGES_WORKFLOW, IMAGES_JOBS)):
        called = called_path.read_text(encoding="utf-8")
        called_outputs = workflow_steps.region(
            workflow_steps.region(called, "workflow_call", 2), "outputs", 4)
        checked_sha = "\n".join(
            workflow_steps.region(called_outputs, "checked_sha", 6))
        check(f"{label} reports the candidate only when every required job succeeds",
              all(f"jobs.{job}.result == 'success'" in checked_sha
                  for job in required)
              and "inputs.sha" in checked_sha,
              checked_sha)
    # And the seam on this side: the four comparisons that decide CHECKS_COMPLETE.
    # A renamed output fails closed ('' != merge_commit), but a comparison that
    # is simply dropped fails OPEN for that workflow, so all four are named.
    for job in REQUIRED_JOBS:
        check(f"publish admits the candidate only if {job} echoed the verified "
              "merge commit back",
              f"needs.{job}.outputs.checked_sha == needs.verify.outputs.merge_commit"
              in blocks["publish"],
              [line.strip() for line in blocks["publish"].splitlines()
               if "checked_sha" in line])
    # The Sonar job's own `if` can only skip a release run on its two variables
    # (workflow_call is not a pull_request and its actor is not Dependabot), so a
    # step that replicates those two plus the token refuses every state in which
    # the analysis would have been silently skipped. Executed in
    # sonar_guard_refuses(), pinned here so a removed guard cannot pass.
    check("the QA workflow refuses a release run whose Sonar analysis would skip",
          SONAR_GUARD_STEP in qa_text
          and "if: inputs.sha != ''" in qa_text
          and "vars.SONAR_ORGANIZATION" in qa_text
          and "vars.SONAR_PROJECT_KEY" in qa_text
          and "secrets.SONAR_TOKEN" in qa_text,
          qa_text[qa_text.find(SONAR_GUARD_STEP) - 200:qa_text.find(SONAR_GUARD_STEP)]
          if SONAR_GUARD_STEP in qa_text else "guard step missing")
    # #1800 review (P0): the release-only steps of the CALLED workflows used to
    # recognise a release with `if: github.event_name == 'workflow_call'`. A
    # called workflow is granted the caller's whole `github` context, so a
    # promotion dispatched by hand - the path the protected environment exists
    # for - showed 'workflow_dispatch' there and every one of those assertions
    # silently skipped. They are gated by the caller-supplied input instead, and
    # release_only_assertions_are_the_gate() executes them.
    for name, path in (("quality-assurance.yml", QA_WORKFLOW),
                       ("release-gates.yml", GATES_WORKFLOW),
                       ("docs.yml", DOCS_WORKFLOW)):
        check(f"no release-only condition of {name} reads the inherited trigger",
              "github.event_name == 'workflow_call'"
              not in path.read_text(encoding="utf-8"),
              "a called workflow inherits the caller's event_name, so it cannot "
              "tell a release from a hand-dispatched promotion")
    check("no job reads a deployment secret; the release reads only the Sonar token",
          not any("secrets." in block
                  for job, block in blocks.items() if job != "qa"),
          [job for job, block in blocks.items()
           if job != "qa" and "secrets." in block])


    verify_script = commands("verify", "Verify the reviewed release pull request", text)
    publish_script = commands("publish", PUBLISH_STEP, text)
    tag_script = commands("publish", TAG_STEP, text)
    check("verify asks GitHub for the merged develop -> master PR, the only head the policy admits",
          all(part in verify_script for part in
              ("--base master", "--head develop", "--state merged")))
    check("verify reads master's tip and that commit's VERSION rather than trusting a ref name",
          "refs/heads/master" in verify_script
          and 'git show "$MERGE_COMMIT:VERSION"' in verify_script)
    check("verify answers the immutable-tag conflict before writing anything",
          "refs/tags/$TAG" in verify_script and "already stands on" in verify_script
          and "git push" not in verify_script and "release create" not in verify_script)
    check("verify needs no write permission to answer", "contents: write" not in verify_script)
    prepare_script = commands("publish", PREPARE_STEP, text)
    # #1800 review: the stable image tags moved here, downstream of every gate.
    # The step under test is the ONLY writer of a version tag anywhere, it copies
    # by digest rather than rebuilding, and it refuses a conflict instead of
    # moving a published tag. Executed in image_tagging(); pinned here so a
    # silent removal of the step (which would leave the build to tag again) or of
    # one of its refusals goes red.
    check("the promotion is the only writer of a stable image tag",
          "docker buildx imagetools create" in tag_script
          and "--tag \"${repository}:${VERSION}\"" in tag_script
          and "${repository}@${digest}" in tag_script
          and "candidate-" not in code_only(tag_script)
          and "release-stable" not in code_only(images_workflow)
          and "environment:" not in code_only(images_workflow)
          and not [j for j in workflow_steps.keys(
              workflow_steps.region(images_workflow, "jobs", 0), 2)
              if "publish" in j]
          and "inputs.publish" not in code_only(images_workflow),
          tag_script[:180])
    check("the tagging step reads every value from needs, never from an input",
          all(f"needs.images.outputs.{name}" in blocks["publish"]
              for name in ("backend_digest", "frontend_digest",
                           "backend_repository", "frontend_repository",
                           "registry_host"))
          and "needs.verify.outputs" in blocks["publish"],
          [line.strip() for line in blocks["publish"].splitlines()
           if "inputs." in line][:4])
    # #1800: the digests a release quotes are the build job's outputs of this run,
    # never text a dispatcher typed into an input - the channel an artifact could
    # once be swapped through.
    check("the digests come from the build's outputs, not from an input",
          "needs.images.outputs.backend_digest" in blocks["publish"]
          and "needs.images.outputs.frontend_digest" in blocks["publish"]
          and "inputs.artifacts" not in text,
          [line for line in text.splitlines() if "artifacts" in line.lower()][:3])
    check("publish pushes an annotated tag, never a forced one, and creates the release",
          "tag -a" in publish_script and "gh release create" in publish_script
          and "--force" not in publish_script)
    check("the rehearsal exits without writing when publish is off",
          'if [ "$PUBLISH" != "true" ]' in publish_script
          and 'if [ "$PUBLISH" != "true" ]' in tag_script)
    check("the image tags are written before the tag and the release that quote them",
          text.index(PREPARE_STEP) < text.index(TAG_STEP) < text.index(PUBLISH_STEP),
          "a release body would name digests no version tag points at")
    check("the release body quotes the verified commit and the image digests",
          'git show "$MERGE_COMMIT:CHANGELOG.md"' in prepare_script
          and "Published images" in prepare_script)
    both = verify_script + "\n" + publish_script
    check("the mechanism is Actions, gh and git - no repository tool is called",
          not any(f"{runner} scripts/" in both
                  for runner in ("python3", "python", "bash", "sh"))
          and "release_promotion" not in both,
          [l for l in both.splitlines() if "scripts/" in l][:3])


def no_merged_pr(text):
    w = World(tempfile.mkdtemp(prefix="mrmap-1798-no-pr-"))
    try:
        proc, _ = w.verify(text)
        check("verify refuses when no release pull request was merged",
              proc.returncode == 1 and "no merged develop -> master" in proc.stderr + proc.stdout,
              proc.stderr[:200])
        check("and names the human act that is missing",
              "only a person may merge" in proc.stderr + proc.stdout, proc.stderr[:200])
        proc, _ = w.publish(text)
        check("publish without a verified commit publishes nothing",
              proc.returncode == 1 and w.tags() == [] and w.gh_state()["releases"] == [],
              proc.stderr[:200])
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def master_moved(text):
    w = World(tempfile.mkdtemp(prefix="mrmap-1798-moved-"))
    try:
        w.prepare_release_pr()
        merge = w.merge_to_master()
        git_ok("checkout", "-q", "-B", "master", "origin/master", cwd=w.repo)
        (w.repo / "unreviewed.txt").write_text("landed on master alone\n", encoding="utf-8")
        git_ok("add", "-A", cwd=w.repo)
        git_ok("commit", "-q", "-m", "fix: merged straight to master", cwd=w.repo)
        git_ok("push", "-q", "origin", "HEAD:refs/heads/master", cwd=w.repo)
        proc, _ = w.verify(text)
        check("verify refuses a master that moved without a reviewed release merge",
              proc.returncode == 1 and "is not the merge commit" in proc.stderr + proc.stdout,
              proc.stderr[:220])
        check("and says plainly that it will not re-anchor onto it",
              "Nothing here moves master" in proc.stderr + proc.stdout, proc.stderr[:220])
        check("no tag was pushed for the unreviewed tip", w.tags() == [])
        git_ok("update-ref", "refs/remotes/origin/master", merge, cwd=w.repo)
        git_ok("push", "-q", "-f", "origin", f"{merge}:refs/heads/master", cwd=w.repo)
        proc, out = w.verify(text)
        check("the same world verifies once master's tip is the reviewed merge again",
              proc.returncode == 0 and out.get("merge_commit") == merge,
              f"{proc.stderr[-200:]} {out}")
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def version_mismatch(text):
    w = World(tempfile.mkdtemp(prefix="mrmap-1798-version-"))
    try:
        w.prepare_release_pr()
        w.merge_to_master()
        proc, _ = w.verify(text, version="9.9.9")
        check("verify refuses a dispatch whose version the merged PR does not carry",
              proc.returncode == 1 and "carries VERSION" in proc.stderr + proc.stdout,
              proc.stderr[:220])
        check("so a reviewed version cannot be published under another name",
              w.tags() == [] and w.gh_state()["releases"] == [])
        # #1800 review: the dispatch version is the only name the release ever
        # gets, so its SHAPE is refused by the verify step itself, before any
        # GitHub or git query. A blank, half or prerelease version must die at
        # the regex, not reach the tag logic with an empty or partial name.
        for bad in ("", "0.2", "0.2.0-rc.1"):
            proc, _ = w.verify(text, version=bad)
            check(f"verify refuses the dispatch version {bad!r} on its shape alone",
                  proc.returncode == 1
                  and "not a reviewed MAJOR.MINOR.PATCH version"
                  in proc.stderr + proc.stdout,
                  (proc.stderr + proc.stdout)[:220])
        check("the refused dispatches wrote nothing",
              w.tags() == [] and w.gh_state()["releases"] == [])
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def malformed_merge_commit(text):
    w = World(tempfile.mkdtemp(prefix="mrmap-1798-malformed-"))
    try:
        w.prepare_release_pr()
        w.merge_to_master()
        w.state["merged_release_prs"] = [{"number": 1700,
                                          "mergedAt": "2026-11-26T00:00:00Z",
                                          "mergeCommit": None}]
        w.save()
        proc, _ = w.verify(text)
        check("verify refuses rather than guessing when GitHub answers no merge commit",
              proc.returncode == 1 and "no merged develop -> master" in proc.stderr + proc.stdout,
              proc.stderr[:200])
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def immutable_tag(text):
    w = World(tempfile.mkdtemp(prefix="mrmap-1798-foreign-tag-"))
    try:
        w.prepare_release_pr()
        merge = w.merge_to_master()
        # A tag of this name already standing on another commit: the conflict the
        # criteria name, and it must be answered before anything is written.
        git_ok("checkout", "-q", "-B", "elsewhere", merge + "^1", cwd=w.repo)
        (w.repo / "other.txt").write_text("a different release\n", encoding="utf-8")
        git_ok("add", "-A", cwd=w.repo)
        git_ok("commit", "-q", "-m", "chore: an unrelated commit", cwd=w.repo)
        foreign = git_ok("rev-parse", "HEAD", cwd=w.repo)
        git_ok("tag", "-a", "-m", "v0.2.0", "v0.2.0", cwd=w.repo)
        git_ok("push", "-q", "origin", "refs/tags/v0.2.0", cwd=w.repo)
        proc, _ = w.verify(text)
        check("verify refuses to move a published tag that stands on another commit",
              proc.returncode == 1 and "already stands on" in proc.stderr + proc.stdout,
              proc.stderr[:220])
        check("and it did not move it", w.tag_commit("v0.2.0") == foreign)
        check("a re-run refuses too, so retrying cannot smuggle it through",
              w.verify(text)[0].returncode == 1)
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def tag_race(text):
    """The window between verify and prepare (#1800 review).

    verify's conflict check sees the tag as it is when the release is admitted;
    prepare re-reads it seconds later, because anything may push a tag in that
    window - a person, a rerun of an older dispatch, another repository job.
    immutable_tag() covers verify's half; nothing covered prepare's until now.
    """
    w = World(tempfile.mkdtemp(prefix="mrmap-1798-tag-race-"))
    try:
        w.prepare_release_pr()
        merge = w.merge_to_master()
        proc, out = w.verify(text)
        check("the release is admitted while no version tag exists",
              proc.returncode == 0 and out.get("merge_commit") == merge,
              proc.stderr[-200:])
        git_ok("checkout", "-q", "-B", "elsewhere", merge + "^1", cwd=w.repo)
        (w.repo / "other.txt").write_text("a competing release\n", encoding="utf-8")
        git_ok("add", "-A", cwd=w.repo)
        git_ok("commit", "-q", "-m", "chore: an unrelated commit", cwd=w.repo)
        foreign = git_ok("rev-parse", "HEAD", cwd=w.repo)
        git_ok("tag", "-a", "-m", "v0.2.0", "v0.2.0", cwd=w.repo)
        git_ok("push", "-q", "origin", "refs/tags/v0.2.0", cwd=w.repo)
        proc, _ = w.publish(text)
        check("prepare refuses the release when the tag appeared after verify",
              proc.returncode == 1 and "already stands on" in proc.stderr + proc.stdout,
              (proc.stderr + proc.stdout)[:220])
        check("and the foreign tag keeps its commit: a published tag is never moved",
              w.tag_commit("v0.2.0") == foreign, w.tag_commit("v0.2.0"))
        check("the refused publish wrote nothing - no image tag, no release",
              w.gh_state()["releases"] == [] and w.docker_calls() == [],
              str(w.docker_calls()))
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def green_publish(text):
    w = World(tempfile.mkdtemp(prefix="mrmap-1798-green-"))
    try:
        w.prepare_release_pr()
        merge = w.merge_to_master()
        proc, out = w.verify(text)
        check("verify passes on the reviewed state", proc.returncode == 0,
              f"{proc.stdout[-200:]} {proc.stderr[-200:]}")
        check("verify reports the merge commit, the version and the tag as job outputs",
              out.get("merge_commit") == merge and out.get("version") == VERSION
              and out.get("tag") == "v0.2.0", str(out))
        check("the facts a reviewer needs are on the run's own output, not in a file",
              merge[:12] in proc.stdout and "release PR #1700" in proc.stdout,
              proc.stdout[-200:])

        proc, _ = w.publish(text, out, checks_complete=False)
        check("a missing successful child result blocks all publication",
              proc.returncode != 0 and not w.docker_calls() and not w.tags()
              and not w.gh_state()["releases"], proc.stdout)
        proc, _ = w.publish(text, out, publish=False)
        check("the rehearsal writes no tag and no release",
              proc.returncode == 0 and w.tags() == [] and w.gh_state()["releases"] == [],
              f"{proc.stdout[-200:]} {proc.stderr[-200:]}")
        check("the rehearsal says that it withheld",
              "rehearsal" in proc.stdout and "nothing was written" in proc.stdout,
              proc.stdout[-200:])
        check("and prints the tag and the body it would have written",
              "v0.2.0" in proc.stdout and BACKEND_DIGEST in proc.stdout,
              proc.stdout[-300:])

        proc, _ = w.publish(text, out, publish=True)
        check("publish tags master's tip",
              proc.returncode == 0 and w.tag_commit("v0.2.0") == merge,
              f"{proc.stdout[-200:]} {proc.stderr[-200:]}")
        tag_object = w.remote_ref("refs/tags/v0.2.0")
        check("with an annotated tag, so the tag object carries the release",
              tag_object is not None and tag_object != merge, f"{tag_object} vs {merge}")
        releases = w.gh_state()["releases"]
        check("and creates exactly one GitHub release standing on that commit",
              [r["tagName"] for r in releases] == ["v0.2.0"]
              and releases[0]["target"] == merge, json.dumps(releases))
        notes = Path(releases[0]["notes_file"]).read_text(encoding="utf-8")
        check("the release body carries the version, that commit's changelog section, "
              "both digests and the verified sha",
              "[0.2.0]" in notes and "the first planned feature" in notes
              and "a repair worth a note" in notes
              and BACKEND_DIGEST in notes and FRONTEND_DIGEST in notes
              and merge in notes, notes[:300])
        check("and invents nothing from the unreleased window into it",
              "Curated entry written by a human" not in notes, notes[:200])
        check("every GitHub call the steps made is journaled, so the run is auditable",
              any(c[:2] == ["release", "create"] for c in w.journal()),
              str(w.journal())[:200])

        proc, _ = w.publish(text, out, publish=True)
        check("re-running publish is a skip and never a duplicate",
              proc.returncode == 0 and "nothing to do" in proc.stdout
              and [r["tagName"] for r in w.gh_state()["releases"]] == ["v0.2.0"],
              proc.stdout[-200:])
        check("and the tag still stands where it was written",
              w.tag_commit("v0.2.0") == merge)

        w.state = w.gh_state()
        w.state["releases"][0]["body"] = "a different release"
        w.save()
        w.calls_path.write_text("", encoding="utf-8")
        proc, _ = w.publish(text, out)
        check("a conflicting release is rejected before either image can be tagged",
              proc.returncode != 0 and "conflicting release" in proc.stdout
              and not w.docker_calls() and w.tag_commit("v0.2.0") == merge)
        # The approval queued behind something that moved master.
        git_ok("checkout", "-q", "-B", "master", "origin/master", cwd=w.repo)
        (w.repo / "late.txt").write_text("merged after the approval\n", encoding="utf-8")
        git_ok("add", "-A", cwd=w.repo)
        git_ok("commit", "-q", "-m", "fix: landed while this run was approved", cwd=w.repo)
        git_ok("push", "-q", "origin", "HEAD:refs/heads/master", cwd=w.repo)
        proc, _ = w.publish(text, out, publish=True)
        check("publish re-checks master after the approval and refuses a moved tip",
              proc.returncode == 1 and "moved away from the verified" in proc.stderr + proc.stdout,
              proc.stderr[:220])
        check("so nothing is published onto a commit that was never the reviewed merge",
              w.tag_commit("v0.2.0") == merge)
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def summary_names_evidence(text):
    """What the removed evidence job used to print, the publish job prints itself.

    #1800 review asked for "a concise native job summary" instead of a second
    verdict engine, so this drives the summary step with what `needs` hands it and
    asks only what a reviewer must be able to read off the run: the version, the
    commit, one line per required job, both digests. It is deliberately NOT a
    fail-closed scenario — the graph decides that, and a step that could veto
    here would be the second verdict the review asked to remove.
    """
    w = World(tempfile.mkdtemp(prefix="mrmap-1800-summary-"))
    try:
        w.prepare_release_pr()
        merge = w.merge_to_master()
        _, out = w.verify(text)
        proc, _ = w.summary(text, out)
        check("the summary accepts a run whose required jobs are green",
              proc.returncode == 0,
              f"{proc.stdout[-200:]} {proc.stderr[-200:]}")
        check("and names every required job, so a reviewer can read the verdict",
              all(job in proc.stdout for job in REQUIRED_JOBS), proc.stdout[:300])
        summary_file = Path(w.dir / "gh-step-summary")
        text_written = summary_file.read_text(encoding="utf-8")
        check("and binds both image digests to the verified commit",
              BACKEND_DIGEST in text_written and FRONTEND_DIGEST in text_written
              and merge in text_written, text_written[:400])
        check("into the run summary the reviewer approves against",
              all(job in text_written for job in REQUIRED_JOBS)
              and BACKEND_DIGEST in text_written and merge in text_written,
              text_written[:300])
        # A conclusion Actions leaves empty (a job that never scheduled) is still
        # printed, not swallowed: the summary is where "nobody ran that" becomes
        # visible to the person clicking Approve.
        proc, _ = w.summary(text, out, results={"docs": None})
        check("an absent job shows up as an absent conclusion rather than no line",
              proc.returncode == 0 and "| docs |  |" in
              summary_file.read_text(encoding="utf-8"),
              summary_file.read_text(encoding="utf-8")[:400])
        check("a summary never publishes",
              w.tags() == [] and w.gh_state()["releases"] == [],
              f"{w.tags()} {w.gh_state()['releases']}")
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def image_tagging(text):
    """The stable image tags, executed against a fake registry.

    This is where #1800 moved the version tags: out of the build, which is green
    while the tests and gates are still running, and into the one job that already
    stands behind every gate and the single approval. What has to survive the move
    is everything the old `publish-images` job guaranteed — a registry-side copy BY
    DIGEST, a conflict refused rather than moved, a re-run that stays a re-run, and
    no build running at publication — plus two the new position makes possible:
    the digest must resolve in the registry the build pushed to, and the repository
    it names must be that image's own.
    """
    w = World(tempfile.mkdtemp(prefix="mrmap-1800-tag-"))
    try:
        w.prepare_release_pr()
        w.merge_to_master()
        _, out = w.verify(text)

        proc, _ = w.tag_images(text, out, publish=False)
        check("the rehearsal tags nothing",
              proc.returncode == 0
              and not [c for c in w.docker_calls() if "create" in c],
              str(w.docker_calls()))
        check("and says what it would have tagged",
              f"{BACKEND_REPOSITORY}:{VERSION}" in proc.stdout
              and BACKEND_DIGEST in proc.stdout, proc.stdout[-300:])

        proc, _ = w.tag_images(text, out, publish=True)
        check("the happy path tags both images",
              proc.returncode == 0, f"{proc.stdout[-200:]} {proc.stderr[-200:]}")
        created = [c for c in w.docker_calls()
                   if c[:2] == ["buildx", "imagetools"] and "create" in c]
        check("publication of an image tag is a registry-side copy by digest, not a rebuild",
              len(created) == 2
              and created[0][-1] == f"{BACKEND_REPOSITORY}@{BACKEND_DIGEST}"
              and f"{BACKEND_REPOSITORY}:{VERSION}" in created[0]
              and created[1][-1] == f"{FRONTEND_REPOSITORY}@{FRONTEND_DIGEST}",
              str(created))
        check("the version tag comes from the DIGEST and never a candidate tag",
              bool(created) and not any("candidate-" in arg for c in created
                                        for arg in c), str(created))
        check("no build runs during publication",
              not [c for c in w.docker_calls() if c[:1] == ["build"]],
              str(w.docker_calls()))
        calls = w.docker_calls()

        def first_index(predicate):
            return next((i for i, c in enumerate(calls) if predicate(c)), -1)

        check("each digest is resolved against the registry before that image is tagged",
              all(0 <= first_index(lambda c, r=repository, d=digest:
                                   "inspect" in c and c[3] == f"{r}@{d}")
                  < first_index(lambda c, r=repository:
                                "create" in c and r in " ".join(c))
                  for repository, digest in ((BACKEND_REPOSITORY, BACKEND_DIGEST),
                                             (FRONTEND_REPOSITORY, FRONTEND_DIGEST))),
              str(calls))

        non_index = {
            f"{BACKEND_REPOSITORY}@{BACKEND_DIGEST}": {
                "manifest": {"digest": BACKEND_DIGEST}},
            f"{FRONTEND_REPOSITORY}@{FRONTEND_DIGEST}": {
                "manifest": {
                    "digest": FRONTEND_DIGEST,
                    "mediaType": "application/vnd.oci.image.manifest.v1+json"}},
        }
        proc, _ = w.tag_images(text, out, publish=True, served=non_index)
        check("a non-index image is rejected before either stable tag is written",
              proc.returncode == 1
              and "not an image index" in proc.stdout + proc.stderr
              and not [c for c in w.docker_calls() if "create" in c],
              (proc.stdout + proc.stderr)[-250:])

        # A version tag that already stands elsewhere is somebody else's release.
        conflict = {f"{BACKEND_REPOSITORY}@{BACKEND_DIGEST}": {
                        "manifest": {"digest": BACKEND_DIGEST,
                                     "manifests": [{"digest": "sha256:" + "11" * 32}]}},
                    f"{FRONTEND_REPOSITORY}@{FRONTEND_DIGEST}": {
                        "manifest": {"digest": FRONTEND_DIGEST,
                                     "manifests": [{"digest": "sha256:" + "22" * 32}]}},
                    f"{BACKEND_REPOSITORY}:{VERSION}": {
                        "manifest": {"digest": "sha256:" + "cd" * 32,
                                     "manifests": [{"digest": "sha256:" + "33" * 32}]}}}
        frontend_conflict = dict(conflict)
        foreign = frontend_conflict.pop(f"{BACKEND_REPOSITORY}:{VERSION}")
        frontend_conflict[f"{FRONTEND_REPOSITORY}:{VERSION}"] = foreign
        for reason in (foreign, {"error": "authorization failed"}, {"error": "registry timeout"}):
            frontend_conflict[f"{FRONTEND_REPOSITORY}:{VERSION}"] = reason
            proc, _ = w.tag_images(text, out, publish=True, served=frontend_conflict)
            check(f"frontend lookup {reason} prevents even the backend write",
                  proc.returncode != 0 and not any("create" in c for c in w.docker_calls()))
        proc, _ = w.tag_images(text, out, publish=True, served=conflict)
        check("a version tag that already stands elsewhere is refused, never moved",
              proc.returncode == 1
              and "already carries" in proc.stdout + proc.stderr
              and not [c for c in w.docker_calls() if "create" in c],
              (proc.stdout + proc.stderr)[-250:])

        # Re-running a finished publication is a retry, not a move.
        done = {f"{BACKEND_REPOSITORY}@{BACKEND_DIGEST}": {
                    "manifest": {"digest": BACKEND_DIGEST,
                                 "manifests": [{"digest": "sha256:" + "11" * 32}]}},
                f"{FRONTEND_REPOSITORY}@{FRONTEND_DIGEST}": {
                    "manifest": {"digest": FRONTEND_DIGEST,
                                 "manifests": [{"digest": "sha256:" + "22" * 32}]}},
                f"{BACKEND_REPOSITORY}:{VERSION}": {
                    "manifest": {"digest": BACKEND_DIGEST,
                                 "manifests": [{"digest": "sha256:" + "11" * 32}]}},
                f"{FRONTEND_REPOSITORY}:{VERSION}": {
                    "manifest": {"digest": FRONTEND_DIGEST,
                                 "manifests": [{"digest": "sha256:" + "22" * 32}]}}}
        proc, _ = w.tag_images(text, out, publish=True, served=done)
        check("re-running the same release writes nothing and stays a re-run",
              proc.returncode == 0
              and not [c for c in w.docker_calls() if "create" in c],
              (proc.stdout + proc.stderr)[-250:])

        for label, override in [
            ("a missing digest stops the release",
             {"digests": {"mrmap-backend": "",
                          "mrmap-frontend": FRONTEND_DIGEST}}),
            ("a malformed digest stops the release",
             {"digests": {"mrmap-backend": BACKEND_DIGEST,
                          "mrmap-frontend": "sha256:deadbeef"}}),
            # the registry serves only the digests this run built under the
            # repositories it pushed to, so a quoted digest or a foreign
            # repository is a reference it has never heard of
            ("a digest the build never pushed is refused by the registry",
             {"digests": {"mrmap-backend": "sha256:" + "e" * 64,
                          "mrmap-frontend": FRONTEND_DIGEST},
              "served": {f"{BACKEND_REPOSITORY}@{BACKEND_DIGEST}": {
                  "manifest": {"digest": BACKEND_DIGEST,
                               "manifests": [{"digest": "sha256:" + "11" * 32}]}},
                  f"{FRONTEND_REPOSITORY}@{FRONTEND_DIGEST}": {
                      "manifest": {"digest": FRONTEND_DIGEST,
                                   "manifests": [{"digest": "sha256:" + "22" * 32}]}}}}),
            ("a repository that is not the image's own is refused",
             {"repositories": {"mrmap-backend": "ghcr.io/other/mrmap-backend",
                               "mrmap-frontend": FRONTEND_REPOSITORY},
              "served": {f"{BACKEND_REPOSITORY}@{BACKEND_DIGEST}": {
                  "manifest": {"digest": BACKEND_DIGEST,
                               "manifests": [{"digest": "sha256:" + "11" * 32}]}},
                  f"{FRONTEND_REPOSITORY}@{FRONTEND_DIGEST}": {
                      "manifest": {"digest": FRONTEND_DIGEST,
                                   "manifests": [{"digest": "sha256:" + "22" * 32}]}}}}),
            ("an empty repository is refused",
             {"repositories": {"mrmap-backend": "",
                               "mrmap-frontend": FRONTEND_REPOSITORY}}),
        ]:
            if set(override) == {"digests"}:
                w.calls_path.write_text("", encoding="utf-8")
                proc, _ = w.publish(text, out, publish=True, **override)
            else:
                proc, _ = w.tag_images(text, out, publish=True, **override)
            check(label,
                  proc.returncode == 1
                  and not [c for c in w.docker_calls() if "create" in c],
                  (proc.stdout + proc.stderr)[-250:])

        tampered = {f"{BACKEND_REPOSITORY}@{BACKEND_DIGEST}": {
                        "manifest": {"digest": BACKEND_DIGEST,
                                     "manifests": [{"digest": "sha256:" + "55" * 32}]}},
                    f"{FRONTEND_REPOSITORY}@{FRONTEND_DIGEST}": {
                        "manifest": {"digest": FRONTEND_DIGEST,
                                     "manifests": [{"digest": "sha256:" + "22" * 32}]}},
                    "_tamper": {f"{BACKEND_REPOSITORY}:{VERSION}": {
                        "manifest": {"digest": "sha256:" + "99" * 32,
                                     "manifests": [{"digest": "sha256:" + "44" * 32}]}}}}
        proc, _ = w.tag_images(text, out, publish=True, served=tampered)
        check("a version tag that does not carry the tested child manifests fails the job",
              proc.returncode == 1 and "does not carry the tested bytes"
              in proc.stdout + proc.stderr, (proc.stdout + proc.stderr)[-250:])

        # Nothing this scenario wrote reached the git side of the release.
        check("none of the image-tagging paths pushed a git ref or made a release",
              w.tags() == [] and w.gh_state()["releases"] == [],
              f"{w.tags()} {w.gh_state()['releases']}")
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def release_only_assertions_are_the_gate(text):
    """The release-only assertions of the called workflows run, and refuse.

    #1800 review (P0). Each of these steps used to carry
    `if: github.event_name == 'workflow_call'`, and a called workflow is granted
    its caller's whole `github` context: a promotion dispatched by hand - the
    very path the protected environment exists for - reported
    `workflow_dispatch` there, so every one of them silently skipped. They are
    gated by the caller-supplied input now, which the promotion validates before
    any call starts. The steps are read out of the CALLED files and executed as
    bash, so this is the runner's evidence and not a reading of the YAML:

      a release call on the exact candidate passes, whatever trigger the caller
      had; the same call on the tree the dispatch commit checked out instead
      fails; a malformed input fails rather than falling back to the runner's
      own revision; and an ordinary run of the called workflow - whose input is
      empty, which is the only thing that still distinguishes it - is what the
      condition skips, never a release.
    """
    called = (("the gates workflow", GATES_WORKFLOW, "release-gates", RUN_REVISION_STEP),
              # The Sonar job is the one whose evidence the promotion binds a
              # release to, so it is the one exercised here.
              ("the QA workflow", QA_WORKFLOW, "sonarcloud", RUN_REVISION_STEP),
              ("the docs workflow", DOCS_WORKFLOW, "portal", BUILD_REVISION_STEP),
              # The build jobs of #1799 name the tree in an image label rather
              # than a checkout assertion, so their assertion is the one that
              # decides what the registry's answer means.
              ("the backend build workflow", IMAGES_WORKFLOW, "build-backend",
               BUILD_REVISION_STEP),
              ("the frontend build workflow", IMAGES_WORKFLOW, "build-frontend",
               BUILD_REVISION_STEP))
    w = World(tempfile.mkdtemp(prefix="mrmap-1800-exact-"))
    try:
        candidate = w.prepare_release_pr()
        # What a called workflow actually reports for a hand-dispatched
        # promotion: the caller's trigger. An assertion gated on it is the bug.
        dispatch = {"GITHUB_EVENT_NAME": "workflow_dispatch"}
        git_ok("checkout", "-q", "--detach", candidate, cwd=w.repo)
        for label, path, job, step in called:
            workflow = path.read_text(encoding="utf-8")
            proc, _ = w.run_step(workflow, job, step, dict(dispatch, INPUT_SHA=candidate))
            check(f"{label} asserts the exact candidate on a hand-dispatched release call",
                  proc.returncode == 0,
                  (proc.stdout + proc.stderr)[-250:])
            # The condition the runner evaluates, read from the job that owns it:
            # an ordinary run of the called workflow has an empty input, and that
            # - not the inherited trigger - is what skips the assertion.
            check(f"and {label} skips it only for a run with no candidate input",
                  "if: inputs.sha != ''" in workflow_steps.job_block(workflow, job)
                  and "GITHUB_SHA" not in step_script(workflow, job, step),
                  "the release must never fall back to the runner's own revision")
        # The dispatch commit is what a checkout with no ref lands on, and what
        # the docs build of #1870 documented: the tree of master's tip, not the
        # reviewed candidate. That is the state the assertion exists to refuse.
        w.merge_to_master()
        git_ok("checkout", "-q", "--detach", w.merge_commit, cwd=w.repo)
        for label, path, job, step in called:
            workflow = path.read_text(encoding="utf-8")
            proc, _ = w.run_step(workflow, job, step, dict(dispatch, INPUT_SHA=candidate))
            check(f"{label} refuses a release whose tree is not the reviewed candidate",
                  proc.returncode == 1 and "checked out" in proc.stdout + proc.stderr,
                  (proc.stdout + proc.stderr)[-250:])
            # A retry of the same release, on the right tree, still passes: the
            # assertion refuses a state, not a run.
            git_ok("checkout", "-q", "--detach", candidate, cwd=w.repo)
            proc, _ = w.run_step(workflow, job, step, dict(dispatch, INPUT_SHA=candidate))
            check(f"{label} passes again once the candidate is checked out",
                  proc.returncode == 0, (proc.stdout + proc.stderr)[-250:])
            git_ok("checkout", "-q", "--detach", w.merge_commit, cwd=w.repo)
            proc, _ = w.run_step(workflow, job, step, dict(dispatch, INPUT_SHA="0" * 39))
            check(f"{label} refuses a malformed candidate instead of guessing one",
                  proc.returncode == 1, (proc.stdout + proc.stderr)[-250:])
            # A blank input is what a dispatch of a `required: false` input
            # carries, and it must be refused by name rather than by the shape of
            # the pattern - `grep -Eq` of an empty string finds nothing anyway.
            proc, _ = w.run_step(workflow, job, step, dict(dispatch, INPUT_SHA=""))
            check(f"{label} refuses a blank candidate instead of describing the caller",
                  proc.returncode == 1 and "blank" in proc.stdout + proc.stderr,
                  (proc.stdout + proc.stderr)[-250:])
            # A multi-line value satisfies a line-based `^..$`, because each of its
            # lines is anchored on its own. The comparison must see one token.
            proc, _ = w.run_step(
                workflow, job, step,
                dict(dispatch, INPUT_SHA=f"{candidate}\nnot-a-sha"))
            check(f"{label} refuses a multi-line candidate rather than matching one line of it",
                  proc.returncode == 1, (proc.stdout + proc.stderr)[-250:])
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def called_jobs_never_skip_a_release(text):
    """Every job of every workflow a release calls RUNS on a release call.

    #1800 review: "verify negative failure/**skip**/missing/... paths". A SKIPPED
    job satisfies a downstream `needs` exactly as a green one does, so a job-level
    `if:` that evaluates false on a release call deletes a mandatory check from
    the run and still lets `publish` reach its protected approval. The Sonar job
    is where that happened: its `if` read only the two variables, so unsetting one
    skipped the job, its guard step and the scan together, and QA stayed green.

    Each job is therefore evaluated over the context a release call really carries
    (the caller's inherited `workflow_dispatch`, a non-empty `sha`, an actor that
    is not Dependabot) for every combination of the Sonar variables a deployment
    might have. The job names are pinned, not read, so a job renamed out of the
    workflow cannot drop out of this check unnoticed.
    """
    for name, path, jobs in (("the QA workflow", QA_WORKFLOW, QA_JOBS),
                             ("the gates workflow", GATES_WORKFLOW, GATES_JOBS),
                             ("the docs workflow", DOCS_WORKFLOW, DOCS_JOBS)):
        workflow = path.read_text(encoding="utf-8")
        found = workflow_steps.keys(
            workflow_steps.region(workflow, "jobs", 0), 2)
        check(f"{name} still has exactly the jobs this suite knows",
              found == jobs, str(found))
        for job in jobs:
            for org, key in [("", ""), ("o", ""), ("", "k"), ("o", "k")]:
                runs, condition = job_runs(workflow, job, {
                    "inputs.sha": "c" * 40,
                    "vars.SONAR_ORGANIZATION": org,
                    "vars.SONAR_PROJECT_KEY": key,
                    "github.actor": "release-manager",
                    "github.event_name": "workflow_dispatch",
                    "github.repository": "mrmap-community/mrmap",
                    "github.event.pull_request.head.repo.full_name":
                        "someone/mrmap",
                })
                check(f"{name} runs {job} on a release call, whatever the "
                      f"Sonar variables are (org={org!r}, key={key!r})",
                      runs is True, condition)


def called_jobs_may_still_skip_ordinary_runs(text):
    """The release must not have cost the ordinary PR its free skips.

    The other half of the rule above: the Sonar job's condition still refuses
    itself for a fork PR, a Dependabot PR and an unconfigured deployment, which
    is why it cannot simply have lost its `if`. Same evaluator, the contexts an
    ordinary run has, where `inputs.sha` is the empty string.
    """
    qa = QA_WORKFLOW.read_text(encoding="utf-8")
    for label, over in [
        ("a fork pull request from outside the repository",
         {"github.event_name": "pull_request",
          "github.event.pull_request.head.repo.full_name": "someone/mrmap"}),
        ("a pull request opened by Dependabot",
         {"github.event_name": "pull_request", "github.actor": "dependabot[bot]"}),
        ("an ordinary run with no Sonar configuration",
         {"github.event_name": "push"}),
        ("a pull request with no Sonar configuration",
         {"github.event_name": "pull_request"}),
    ]:
        context = {"inputs.sha": "",
                   "vars.SONAR_ORGANIZATION": "",
                   "vars.SONAR_PROJECT_KEY": "",
                   "github.actor": "jokiefer",
                   "github.event_name": "pull_request",
                   "github.repository": "mrmap-community/mrmap",
                   "github.event.pull_request.head.repo.full_name":
                       "mrmap-community/mrmap"}
        context.update(over)
        runs, condition = job_runs(qa, "sonarcloud", context)
        check(f"the Sonar job still skips for free on {label}",
              runs is False, condition)
    # ... and still runs where an ordinary run always has: the configured push.
    runs, condition = job_runs(qa, "sonarcloud", {
        "inputs.sha": "",
        "vars.SONAR_ORGANIZATION": "mrmap-community",
        "vars.SONAR_PROJECT_KEY": "mrmap-community_mrmap",
        "github.actor": "jokiefer",
        "github.event_name": "push",
        "github.repository": "mrmap-community/mrmap",
        "github.event.pull_request.head.repo.full_name": "mrmap-community/mrmap"})
    check("the Sonar job still runs on an ordinary configured push",
          runs is True, condition)


def sonar_guard_refuses(text):
    """The called QA workflow must not be able to go green over a skipped scan.

    A called workflow receives no secret it has not declared, so the promotion
    passes SONAR_TOKEN explicitly (#1800 review). That makes the missing credential
    a real failure mode of the release path rather than a theoretical one: without
    the guard step below, a release run without the token would have run every test,
    skipped the Sonar analysis on its own `if`, and reported QA green. This drives
    the guard step from the CALLED file with each precondition missing.
    """
    qa = QA_WORKFLOW.read_text(encoding="utf-8")
    good = {"ORGANIZATION": "mrmap-community", "PROJECT_KEY": "mrmap-community_mrmap",
            "TOKEN": "a-token-a-release-needs"}
    w = World(tempfile.mkdtemp(prefix="mrmap-1800-sonar-"))
    try:
        proc, _ = w.run_step(qa, "sonarcloud", SONAR_GUARD_STEP, dict(good))
        check("a release run with the token and both variables analyses as usual",
              proc.returncode == 0 and "will decide this gate" in proc.stdout,
              f"{proc.stdout[-200:]} {proc.stderr[-200:]}")
        for label, missing in [
            ("a release run without SONAR_TOKEN is refused", "TOKEN"),
            ("a release run without vars.SONAR_ORGANIZATION is refused",
             "ORGANIZATION"),
            ("a release run without vars.SONAR_PROJECT_KEY is refused",
             "PROJECT_KEY"),
        ]:
            env = dict(good)
            env[missing] = ""
            proc, _ = w.run_step(qa, "sonarcloud", SONAR_GUARD_STEP, env)
            check(label,
                  proc.returncode == 1 and "release run needs"
                  in proc.stdout + proc.stderr,
                  (proc.stdout + proc.stderr)[-250:])
        check("the guard is release-only, so ordinary PRs still skip on missing credentials",
              "if: inputs.sha != ''" in qa
              and "github.actor != 'dependabot[bot]'" in qa,
              "a guard that fired on every trigger would break fork PRs")
    finally:
        shutil.rmtree(w.dir, ignore_errors=True)


def measured_and_documented(text):
    """The two measurements that decide this design, pinned so a swap back to
    release-please's own github-release has to be re-measured, not asserted."""
    design = DESIGN.read_text(encoding="utf-8")
    check("the rehearsal and the two upstream facts are documented",
          "github-release" in design and "skip-github-release" in design
          and "base branch" in design, design[:120])
    check("the runbook still sends an operator to the release-stable environment",
          "release-stable" in RUNBOOK.read_text(encoding="utf-8"))
    # The registry must not name the retired tool. It does name its own test
    # suite, whose path ends in the same words, so match the tool's path.
    check("nothing still ships the superseded promotion tool or its registry entry",
          not (REPO / "scripts" / "release_promotion.py").exists()
          and "scripts/release_promotion.py" not in
              (REPO / "scripts" / "release_lifecycle.json").read_text(encoding="utf-8"))
    check("and the lifecycle still names the workflow as the promotion mechanism",
          "release-promotion.yml" in
          (REPO / "scripts" / "release_lifecycle.json").read_text(encoding="utf-8"))


def main():
    if not shutil.which("git") or not shutil.which("bash"):
        # Exit 2 is the "the harness cannot run" answer the lifecycle dry run
        # uses for the same case, and check_repo_tooling.sh reports it as a
        # failure. It is deliberately not an OK: a suite that executed nothing
        # must never report a pass, and "OK (0/0 checks passed)" is exactly how
        # this file once hid that it had run no check at all.
        print("harness cannot run: git and bash are both required to execute "
              "the workflow's steps")
        return 2
    try:
        text = load_workflow()
        shape_checks(text)
    except workflow_steps.WorkflowReadingError as exc:
        # The steps ARE the implementation, so a workflow whose steps cannot be
        # read is a failure to report, never a reason to skip the suite.
        check("the promotion workflow's steps can be read", False, str(exc))
        print(f"FAIL  the promotion workflow's steps can be read - {exc}")
        print(f"FAILED ({sum(1 for r in RESULTS if r[1])}/{len(RESULTS)} "
              "checks passed)")
        return 1

    for name, fn in (("no merged release PR", no_merged_pr),
                     ("master moved on its own", master_moved),
                     ("version mismatch", version_mismatch),
                     ("malformed merge commit", malformed_merge_commit),
                     ("immutable tag conflict", immutable_tag),
                     ("tag pushed between verify and prepare", tag_race),
                     ("green publish, rehearsal and rerun", green_publish),
                     ("a summary that names the evidence without gating", summary_names_evidence),
                     ("image tags downstream of every gate", image_tagging),
                     ("no called job may skip a release", called_jobs_never_skip_a_release),
                     ("the ordinary run keeps its free skips", called_jobs_may_still_skip_ordinary_runs),
                     ("a QA release run that may not skip its scan", sonar_guard_refuses),
                     ("release-only assertions of the called workflows",
                      release_only_assertions_are_the_gate)):
        try:
            fn(text)
        except Exception as exc:
            check(name, False, f"raised {type(exc).__name__}: {exc}")
    measured_and_documented(text)

    # No SKIP label: this suite has nothing a runner could lack and still let
    # the promotion be checked, so a missing prerequisite is the exit-2 answer
    # above rather than a check that reports itself skipped.
    failed = [r for r in RESULTS if r[1] is False]
    for name, ok, detail in RESULTS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  - {detail}"
                                                      if not ok and detail else ""))
    passed = [r for r in RESULTS if r[1] is True]
    print(f'{"FAILED" if failed or not RESULTS else "OK"} ({len(passed)}/'
          f"{len(RESULTS)} checks passed)")
    if not RESULTS:
        # Nothing reached check(), so nothing was tested. An empty run is never
        # a pass, whatever else went wrong on the way here.
        print("harness cannot run: no check was executed")
        return 2
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
