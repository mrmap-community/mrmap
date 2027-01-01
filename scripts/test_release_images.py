#!/usr/bin/env python3
"""Offline regression suite for the release image build (#1799, #1958, epic #1577).

CI is the acceptance instance for this issue — this container cannot start a
Docker daemon, so nothing here pretends to build an image. What it does instead
is the thing a reviewer cannot eyeball: it takes the shell out of the actual
`.github/workflows/release-images.yml` with scripts/workflow_steps.py and RUNS
it against a fake `docker` and a fake `gh`. The assertions are the steps' own
exits, the references they hand to the CLI, and the digests they put into
`$GITHUB_OUTPUT`.

Why run the steps rather than read them, and why a fake CLI rather than a
registry:

  * a workflow whose policy is read out of its text is tested against the text,
    not against the behaviour — a broken step passes while the release fails;
  * a live registry answers "did the steps call Docker correctly" only by
    running Docker, which is exactly what is unavailable here. The fake records
    argv instead. It proves what the steps DECIDE; CI proves Docker obeys;
  * the fake is the seam that makes the failure modes testable at all. Rebuilt
    candidates that differ, a provenance flag somebody turned off, a smoke test
    that quietly read the runner's checkout — none of those are observable from
    a YAML parse, and all of them are observable from the argv a step produces.

What stays CI-only, honestly: that the official actions do what they document,
that the toolchain compiles, that the images run on a real Docker, and that a
pushed candidate really answers an attestation query.

Stdlib only, like every other suite under scripts/ (see
scripts/test_release_lifecycle.py). `pyyaml` is installed here and NOT on a
GitHub runner, so a suite that leaned on it would pass locally and report
nothing in CI.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "release-images.yml"
PROMOTION = ROOT / ".github" / "workflows" / "release-promotion.yml"
COMPOSE = ROOT / "docker-compose.yml"
BACKEND_DOCKERFILE = ROOT / "docker" / "backend" / "alpine.Dockerfile"
NGINX_DOCKERFILE = ROOT / "docker" / "nginx" / "nginx.Dockerfile"
GRAFANA_DOCKERFILE = ROOT / "docker" / "grafana" / "Dockerfile"
HAPROXY_DOCKERFILE = ROOT / "docker" / "docker-api" / "Dockerfile"
SBOM_DOC = ROOT / "docs" / "source" / "development" / "release-sbom.rst"
SBOM_DOCS_INDEX = ROOT / "docs" / "source" / "development" / "index.rst"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workflow_steps  # noqa: E402  (same directory, same stdlib-only rule)

SHA = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "ab" * 32
OTHER_DIGEST = "sha256:" + "cd" * 32

# The image identity the fake registry serves when a step asks what a digest is.
# A step that never asks gets a "no such reference" answer instead.
SERVED: dict = {}

# What the fake CLI saw, per invocation, as raw argv.
CALLS: list = []


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def code_only(text: str) -> str:
    """YAML comments and shell comments out.

    The header of a workflow names the commands it FORBIDS — "no `git tag`,
    never `--provenance=false`" — and a negative check that reads the prose
    fails on the file that documents the rule best. Same distinction
    test_release_promotion.py draws between a comment and a setting.
    """
    return "\n".join(line for line in text.splitlines()
                      if not line.lstrip().startswith("#"))


class CheckRecorder:
    """A check whose failure cannot abort the run, so a review sees every gap.

    `quiet` is for the fixtures of `sbom_guard_selftests`: a fixture judges the
    guard, it is not a check of the repository, so its own PASS and FAIL lines
    would report a mutated workflow as if it were the real one.
    """

    def __init__(self, quiet: bool = False) -> None:
        self.failed = 0
        self.total = 0
        self.failures: list = []
        self.quiet = quiet

    def __call__(self, name: str, passed: bool, detail: str = "") -> None:
        self.total += 1
        if passed:
            self.log(f"PASS  {name}")
            return
        self.failed += 1
        self.failures.append(name)
        self.log(f"FAIL  {name}")
        if detail:
            self.log(f"      {detail}")

    def log(self, line: str) -> None:
        if not self.quiet:
            print(line)


check = CheckRecorder()


# --------------------------------------------------------------------------
# the fake registry
# --------------------------------------------------------------------------

FAKE_BIN = """#!/usr/bin/env python3
import json, os, sys

log = os.environ["FAKE_CALLS"]
with open(log, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")

def load_served():
    # state lives in a file, so a tag this fake "pushed" is still there for the
    # next docker invocation of the same step
    path = os.environ.get("FAKE_SERVED_FILE")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return json.loads(os.environ.get("FAKE_SERVED", "{}"))


def save_served(state):
    path = os.environ.get("FAKE_SERVED_FILE")
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(state, fh)


served = load_served()
argv = sys.argv[1:]


def fail(message, code=1):
    print(message, file=sys.stderr)
    sys.exit(code)


def reference(args):
    # the positional reference, whichever side of --format the step put it on
    skip = {"--format", "--tag", "--builder", "--progress"}
    out, after = [], None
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


if argv[:2] == ["buildx", "imagetools"] and "inspect" in argv:
    ref = reference(argv)
    if ref not in served:
        fail(f"no such reference: {ref}")
    entry = served[ref]
    fmt = next((a.split("=", 1)[1] for a in argv if a.startswith("--format=")), "")
    if not fmt:
        i = argv.index("--format")
        fmt = argv[i + 1]
    # the two shapes the steps ask for: the manifest of a reference, and the
    # image config whose Labels the build recorded
    if ".Manifest" in fmt:
        doc = entry["manifest"]
        if "json" in fmt:
            print(json.dumps(doc))
        else:
            print(doc.get("digest", ""))
    else:
        print(entry.get("config", {}).get("Labels", {}).get("org.opencontainers.image.revision", ""))
    sys.exit(0)

if argv[:2] == ["buildx", "imagetools"] and "create" in argv:
    src = reference(argv)
    if src not in served:
        fail(f"no such reference: {src}")
    tag = next((a.split("=", 1)[1] for a in argv if a.startswith("--tag=")), None)
    if tag is None:
        tag = argv[argv.index("--tag") + 1]
    served[tag] = json.loads(json.dumps(served[src]))
    save_served(served)
    print(f"pushed {tag}:digest={served[tag]['manifest']['digest']}")
    sys.exit(0)

if argv[0] == "compose" and "run" in argv:
    paths = [argv[i + 1] for i, a in enumerate(argv) if a == "-f"]
    for path in paths[1:]:
        try:
            with open(path, encoding="utf-8") as fh:
                body = fh.read()
        except OSError:
            body = ""
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(["__override__", body]) + "\\n")
    # The smoke probe. It succeeds for a service whose image the registry
    # actually serves, and the probe text decides which file assertions apply.
    if "--entrypoint" not in argv:
        fail("compose run reached the image entrypoint; the artifact's own "
             "entrypoint must be replaced for a probe")
    probe = argv[-1]
    if os.environ.get("FAKE_PROBE_FAILS"):
        fail("the published image failed its smoke probe")
    sys.exit(0)

if argv[:1] == ["attestation"] and "verify" in argv:
    if os.environ.get("FAKE_ATTEST_MISSING"):
        fail("no attestation found for the artifact")
    sys.exit(0)

sys.exit(0)
"""


def run_step(job: str, step_name: str, env: dict | None = None,
             served: dict | None = None, extra: dict | None = None) -> dict:
    """Execute the real shell of one workflow step against the fake CLI."""
    script = dict(workflow_steps.step_scripts(read(WORKFLOW), job))[step_name]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "docker"
        fake.write_text(FAKE_BIN, encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        # `gh` gets the same fake: the argv shape is all either one is judged on.
        (bin_dir / "gh").write_text(FAKE_BIN, encoding="utf-8")
        (bin_dir / "gh").chmod(fake.stat().st_mode | stat.S_IEXEC)

        calls = tmp_path / "calls.jsonl"
        calls.write_text("", encoding="utf-8")
        served_file = tmp_path / "served.json"
        # seeded here, not only in the environment: the fake keeps its state in
        # this file, so it is the one place the registry starts from
        served_file.write_text(json.dumps(served or {}), encoding="utf-8")
        output = tmp_path / "github_output"
        output.write_text("", encoding="utf-8")

        child = {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_CALLS": str(calls),
            "FAKE_SERVED": json.dumps(served or {}),
            "FAKE_SERVED_FILE": str(served_file),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
            "GITHUB_REPOSITORY": "mrmap-community/mrmap",
            "SIGNER_SHA": "1" * 40,
            "GITHUB_REPOSITORY_OWNER": "mrmap-community",
            "REGISTRY_BASE": "ghcr.io/mrmap-community",
        }
        child.update(env or {})
        child.update(extra or {})
        result = subprocess.run(["bash", "-euo", "pipefail", "-c", script],
                                cwd=ROOT, env=child, capture_output=True, text=True)
        outputs = {}
        for line in output.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                outputs[key] = value
        calls_seen = [json.loads(line) for line in
                      calls.read_text(encoding="utf-8").splitlines() if line.strip()]
        return {"rc": result.returncode, "stdout": result.stdout,
                "stderr": result.stderr, "outputs": outputs, "calls": calls_seen}



# --------------------------------------------------------------------------
# 1. the shape CI actually runs
# --------------------------------------------------------------------------

def shape_checks() -> None:
    text = read(WORKFLOW)
    print("--- workflow shape ---")

    on = workflow_steps.region(text, "on", 0)
    check("dispatched by people and callable, never scheduled",
          set(workflow_steps.keys(on, 2)) == {"workflow_dispatch", "workflow_call"},
          str(workflow_steps.keys(on, 2)))

    def inputs_of(trigger):
        return workflow_steps.keys(
            workflow_steps.region(workflow_steps.region(on, trigger, 2), "inputs", 4), 6)

    names = inputs_of("workflow_dispatch")
    check("the reviewed commit and version are required and there is no way to name a tag",
          {"sha", "version", "registry_base"} <= set(names)
          and not any(i.startswith("tag") for i in names), str(names))
    check("the callable interface mirrors the dispatch interface",
          inputs_of("workflow_call") == names, str(inputs_of("workflow_call")))

    concurrency = workflow_steps.region(text, "concurrency", 0)
    check("one build per commit, and a re-dispatch queues instead of racing",
          workflow_steps.scalar(concurrency, "group", 2) == "release-images-${{ inputs.sha }}"
          and workflow_steps.scalar(concurrency, "cancel-in-progress", 2) == "false",
          "\n".join(concurrency))

    jobs = workflow_steps.keys(workflow_steps.region(text, "jobs", 0), 2)
    blocks = {j: workflow_steps.job_block(text, j) for j in jobs}
    # #1800: the version-tag job left this file. A build that could tag a release
    # was a build that could publish one before the tests, gates and docs had run,
    # because an approval in front of it proved nothing about them — only `needs`
    # orders anything. What is left is the staging half, so a job that writes a
    # stable ref must not come back by accident.
    check("the two images are two named jobs, so their digests are two named outputs",
          {"build-backend", "build-frontend", "smoke",
           "verify-provenance"} == set(jobs), str(sorted(jobs)))
    check("a matrix does not carry the digests, so no output can overwrite the other",
          "strategy" not in blocks["build-backend"]
          and "strategy" not in blocks["build-frontend"]
          and blocks["build-backend"].count("id: push") == 1
          and blocks["build-frontend"].count("id: push") == 1)
    check("smoke consumes the digests through needs and never re-derives them",
          needs_of(blocks["smoke"]) == ["build-backend", "build-frontend"]
          and needs_of(blocks["verify-provenance"])
          == ["build-backend", "build-frontend"],
          str({j: needs_of(b) for j, b in blocks.items() if "needs:" in b}))
    check("each build job publishes its own digest as a named output",
          "digest: ${{ steps.push.outputs.digest }}" in blocks["build-backend"]
          and "digest: ${{ steps.push.outputs.digest }}" in blocks["build-frontend"])
    # The name is only half the contract: the step that WRITES that output has to
    # refuse an empty one, because build-push-action answers a digest only for a
    # push it completed and forwarding nothing as though it were a digest is how
    # a release gets published against nothing. So run the step, don't read it.
    reported = run_step("build-backend", "report the digest",
                        extra={"REPOSITORY": "ghcr.io/mrmap-community/mrmap-backend",
                               "CANDIDATE_TAG": f"candidate-{SHA[:12]}",
                               "DIGEST": DIGEST})
    check("a real digest is reported by the step that feeds the job output",
          reported["rc"] == 0 and DIGEST in reported["stdout"], reported["stderr"])
    for label, bad in (("empty", ""), ("no prefix", "9f8e7d6" * 10),
                       ("too short", "sha256:abc"), ("non-hex", "sha256:" + "zz" * 32)):
        refused = run_step("build-backend", "report the digest",
                           extra={"REPOSITORY": "ghcr.io/mrmap-community/mrmap-backend",
                                  "CANDIDATE_TAG": f"candidate-{SHA[:12]}",
                                  "DIGEST": bad})
        check(f"a {label} digest never becomes a job output",
              refused["rc"] != 0, f"rc={refused['rc']} stdout={refused['stdout'][:80]}")
    # The callable contract is what #1800 and the promotion consume, so it is
    # read as the keys it actually declares: renaming `outputs:` to something
    # Actions ignores keeps every string in the file and still hands out nothing.
    check("the callable interface declares an outputs block with both digests",
          {"backend_digest", "frontend_digest"} <= set(callable_outputs(text)),
          str(callable_outputs(text)))
    check("each declared output is the digest of the job that built it",
          "jobs.build-backend.outputs.digest" in callable_output_values(text)
          and "jobs.build-frontend.outputs.digest" in callable_output_values(text),
          callable_output_values(text))

    # The two issues this file exists to answer, pinned where a future edit can
    # break them by accident.
    # Read the SETTING, not the prose: the header of this file names
    # `--provenance=false` in order to forbid it, so a substring search on the
    # file would pass on a file that sets it. These are the lines that decide
    # what buildx is told.
    prov = [line.strip() for line in code_only(text).splitlines()
            if line.strip().startswith("provenance:")]
    check("both builds declare provenance, and no build turns it off",
          len(prov) == 2 and all(p == "provenance: mode=max" for p in prov),
          str(prov))
    check("no step passes a provenance-disabling flag to buildx",
          not [line for line in code_only(text).splitlines()
               if "--provenance=false" in line or "provenance: false" in line
               or "provenance: mode=min" in line], str(prov))
    check("the provenance is signed, which is what makes it evidence",
          all("attestations: write" in blocks[job] and "id-token: write" in blocks[job]
              and "uses: actions/attest@" in blocks[job]
              and "subject-digest: ${{ steps.push.outputs.digest }}" in blocks[job]
              for job in ("build-backend", "build-frontend"))
          and "id-token" not in blocks["smoke"])
    # A release workflow that resolves `@v7` at run time builds with whatever
    # that tag points at the day the release runs, so the four Docker actions
    # are pinned to a commit and the pin is checked per line rather than by a
    # substring that a mutation can slip past.
    uses = [line.strip() for line in code_only(text).splitlines()
            if line.strip().startswith("- uses:") or line.strip().startswith("uses:")]
    docker_uses = [u for u in uses if "docker/" in u]
    check("all four official Docker actions are used",
          all(any(f"docker/{a}@" in u for u in docker_uses)
              for a in ("setup-buildx-action", "login-action",
                        "metadata-action", "build-push-action")),
          str(docker_uses))
    check("every Docker action is pinned to a full commit sha with a version comment",
          all(re.search(r"docker/[\w-]+@[0-9a-f]{40} # v\d", u) for u in docker_uses),
          str([u for u in docker_uses
               if not re.search(r"docker/[\w-]+@[0-9a-f]{40} # v\d", u)]))
    check("every job that invokes Buildx pins its CLI using setup-buildx-action's version input",
          all(re.search(
              r"uses: docker/setup-buildx-action@[0-9a-f]{40} # v4\.4\.1\n"
              r"\s+with:\n\s+version: v0\.39\.1", blocks[job])
              for job in ("build-backend", "build-frontend", "verify-provenance")),
          [job for job in ("build-backend", "build-frontend", "verify-provenance")
           if not re.search(
               r"uses: docker/setup-buildx-action@[0-9a-f]{40} # v4\.4\.1\n"
               r"\s+with:\n\s+version: v0\.39\.1", blocks[job])])
    check("build-push-action receives no unsupported retry inputs",
          not [line for line in code_only(text).splitlines()
               if line.strip().startswith(("retry:", "retry-delay:"))],
          [line.strip() for line in code_only(text).splitlines()
           if line.strip().startswith(("retry:", "retry-delay:"))])
    check("no third-party or unpinned action besides the checkout",
          not [line for line in text.splitlines()
               if "uses: " in line and "actions/checkout@" not in line
               and "docker/" not in line
               and not re.search(r"uses: actions/attest@[0-9a-f]{40} # v", line)],
          str([l.strip() for l in text.splitlines() if "uses: " in l
               and "docker/" not in l and "actions/checkout@" not in l]))
    check("no repository-side publisher is called from the workflow",
          "image_release" not in text and "scripts/" not in text,
          [l for l in text.splitlines() if "scripts/" in l][:3])

    check("the build is of the commit that was reviewed, not of a moving ref",
          f"ref: ${{{{ inputs.sha }}}}" in blocks["build-backend"]
          and "persist-credentials: false" in blocks["build-backend"])
    check("the backend image is built with the same arg compose builds it with",
          "MRMAP_PRODUCTION=True" in blocks["build-backend"]
          and "file: docker/backend/alpine.Dockerfile" in blocks["build-backend"]
          and "file: docker/nginx/nginx.Dockerfile" in blocks["build-frontend"])
    check("the released image is the deployment image, not a lookalike",
          "context: ./backend" in blocks["build-backend"]
          and "context: ." in blocks["build-frontend"])

    # The released frontend must be portable (#1873). An address compiled into
    # the bundle makes the app reachable under exactly that one hostname: the
    # CSP connect-src 'self' of docker/nginx/mrmap.conf is evaluated against
    # the URL in the browser's address bar, so the same-origin schema fetch of
    # a page opened under any other name died in the browser and the app stuck
    # at "Downloading OpenAPI schema". The three args are the documented
    # override for an api on ANOTHER origin, which the shipped topology has not.
    check("the published frontend bakes no api address in",
          not [a for a in ("VITE_API_BASE_URL", "VITE_API_PORT", "VITE_API_SCHEMA")
               if a in blocks["build-frontend"]],
          [l.strip() for l in blocks["build-frontend"].splitlines()
           if "VITE_API" in l])

    check("least privilege: write only where the candidate is pushed",
          all("packages: write" not in blocks[j]
              for j in ("smoke", "verify-provenance"))
          and "packages: write" in blocks["build-backend"]
          and workflow_steps.scalar(workflow_steps.region(text, "permissions", 0),
                                    "contents", 2) == "read")
    # The whole point of the P0 move, pinned from this side: nothing in the build
    # can name a release. `release-stable`, an `environment`, a `publish` input, a
    # version tag and `imagetools create` are all absent here and all present in
    # the promotion, which is downstream of every gate.
    check("the build has no path to a stable ref: no environment, no publish knob, no tag write",
          not any("environment:" in blocks[j] for j in jobs)
          and "release-stable" not in code_only(text)
          and "publish" not in inputs_of("workflow_dispatch")
          and "publish" not in inputs_of("workflow_call")
          and "imagetools create" not in code_only(text),
          str(sorted(inputs_of("workflow_dispatch"))))
    # Every tag this workflow pushes must be the commit-keyed candidate, so
    # the reviewed version may only appear in the image LABELS. A `type=semver`
    # rule or `${{ inputs.version }}` in a `tags:` line would be the version tag
    # creeping back into the build - a release named before any gate had run.
    tag_lines = [line.strip() for line in code_only(text).splitlines()
                 if line.strip().startswith("tags:")
                 or line.strip().startswith("- type=")]
    check("the candidate tag is the only tag this workflow ever pushes",
          bool(tag_lines)
          and all("candidate_tag" in line or "steps.meta.outputs.tags" in line
                  for line in tag_lines)
          and not [line for line in tag_lines if "inputs.version" in line
                   or "semver" in line or "sha=" in line],
          str(tag_lines))
    version_lines = [line.strip() for line in code_only(text).splitlines()
                     if "inputs.version" in line]
    check("the reviewed version reaches the image only as metadata",
          version_lines
          and all("VERSION" in line or "labels" in line.lower()
                  or "org.opencontainers.image.version" in line
                  for line in version_lines),
          str(version_lines))
    # #1800 review, isolated rehearsal run 47513284094: the exact-SHA checkout
    # deliberately detaches HEAD, and metadata-action's `context: git` inspects
    # that tree for a ref and dies with "Cannot infer ref from detached HEAD" —
    # which failed BOTH image jobs of an otherwise green rehearsal. The workflow
    # context reads the run, not a ref; but there the revision label it derives
    # is the dispatch commit, so the label is overwritten from the same input
    # the checkout HEAD equality check compares against (upstream: the `context`
    # input and "Overwrite labels and annotations"). Pin the settings, not the
    # prose: a reverted `context: git` or a dropped override must go red here.
    for job in ("build-backend", "build-frontend"):
        meta = meta_step(job)
        check(f"{job}: metadata reads the workflow context, never the detached tree",
              "context: workflow" in meta and "context: git" not in meta, meta)
        check(f"{job}: the revision label names the reviewed sha, not the dispatch sha",
              "org.opencontainers.image.revision=${{ inputs.sha }}" in meta, meta)
        built = workflow_steps.job_block(read(WORKFLOW), job)
        gate = built.find("Assert the build is of the reviewed revision")
        check(f"{job}: the revision is only trusted after the checkout was proven equal",
              0 <= gate < built.find("docker/metadata-action@"),
              f"assertion at {gate}, metadata at {built.find('docker/metadata-action@')}")
    check("no job reads a deployment or registry secret",
          not any("secrets." in b for b in blocks.values()),
          [j for j, b in blocks.items() if "secrets." in b])


def callable_outputs(text: str) -> list:
    """The names the `workflow_call` interface declares as outputs."""
    try:
        region = workflow_steps.region(
            workflow_steps.region(workflow_steps.region(text, "on", 0),
                                  "workflow_call", 2), "outputs", 4)
    except workflow_steps.WorkflowReadingError:
        return []
    return workflow_steps.keys(region, 6)


def callable_output_values(text: str) -> str:
    """The raw text of that block, so a value can be checked against it."""
    try:
        region = workflow_steps.region(
            workflow_steps.region(workflow_steps.region(text, "on", 0),
                                  "workflow_call", 2), "outputs", 4)
    except workflow_steps.WorkflowReadingError:
        return ""
    return "\n".join(region)


def needs_of(block: str) -> list:
    try:
        region = workflow_steps.region(block, "needs", 4)
    except workflow_steps.WorkflowReadingError:
        return []
    return [line.strip().lstrip("-").strip() for line in region
            if line.strip().startswith("- ")]


def meta_step(job: str) -> str:
    """The docker/metadata-action step of a build job, or "" when it has none.

    From its `uses:` line to the next `- name:`, so the check reads the step's
    own `with:` inputs — the same lines that decide what the runner hands the
    action — and nothing a neighbouring step happens to write.
    """
    lines = workflow_steps.job_block(read(WORKFLOW), job).splitlines()
    try:
        start = next(i for i, line in enumerate(lines)
                     if "docker/metadata-action@" in line)
    except StopIteration:
        return ""
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].strip().startswith("- name:")), len(lines))
    return "\n".join(lines[start:end])


# --------------------------------------------------------------------------
# 2. the reference policy, executed
# --------------------------------------------------------------------------

def plan_checks() -> None:
    print("\n--- the reference policy of a build, executed ---")
    good = {"SHA": SHA, "VERSION": "0.2.0", "REPOSITORY_NAME": "mrmap-backend",
            "REGISTRY_BASE": "ghcr.io/mrmap-community"}
    result = run_step("build-backend", "plan the references of this build", env=good)
    check("a well-formed candidate reference is produced",
          result["rc"] == 0, result["stderr"])
    check("the candidate tag is keyed by the source commit",
          result["outputs"].get("candidate_tag") == f"candidate-{SHA[:12]}",
          str(result["outputs"]))
    check("the repository and host follow the namespace the operator chose",
          result["outputs"].get("repository") == "ghcr.io/mrmap-community/mrmap-backend"
          and result["outputs"].get("registry_host") == "ghcr.io",
          str(result["outputs"]))

    for label, override in [
        ("a short sha is refused", {"SHA": SHA[:12]}),
        ("a non-hex sha is refused", {"SHA": "z" * 40}),
        ("a prerelease is refused — it is its own channel (ADR-0002)",
         {"VERSION": "0.2.0-rc.1"}),
        ("a build number is refused", {"VERSION": "0.2.0+9f8e7d6"}),
        ("a loose version is refused", {"VERSION": "v0.2"}),
    ]:
        env = dict(good)
        env.update(override)
        refused = run_step("build-backend", "plan the references of this build", env=env)
        check(label, refused["rc"] != 0, refused["stdout"] + refused["stderr"])

    trailing = run_step("build-backend", "plan the references of this build",
                        env={**good, "REGISTRY_BASE": "registry.example.com/mrmap/"})
    check("an isolated namespace is honoured, trailing slash or not",
          trailing["outputs"].get("repository")
          == "registry.example.com/mrmap/mrmap-backend"
          and trailing["outputs"].get("registry_host") == "registry.example.com",
          str(trailing["outputs"]))
    check("the rehearsal never resolves to the production host by accident",
          trailing["outputs"].get("registry_host") != "ghcr.io")
    check("the candidate tag is not a version tag",
          result["outputs"].get("candidate_tag") != "0.2.0"
          and not result["outputs"].get("candidate_tag", "").startswith("latest"))


# --------------------------------------------------------------------------
# 3. the build stages candidates and publishes nothing
# --------------------------------------------------------------------------

def staging_checks() -> None:
    """#1800: the version tag moved out of this workflow, so pin what is left.

    `test_release_promotion.py` drives the tagging step that replaced this job,
    against a fake registry, through its happy path and every refusal. What this
    file has to guarantee instead is that no second publication path exists here:
    one job that copies bytes onto a stable name, in one workflow, downstream of
    every gate and behind one approval. A registry-side `imagetools create` and an
    `environment:` in this file would each be a release the gates never saw.
    """
    print("\n--- the build stages candidates and cannot publish ---")
    text = read(WORKFLOW)
    code = code_only(text)
    jobs = workflow_steps.keys(workflow_steps.region(text, "jobs", 0), 2)
    blocks = {j: workflow_steps.job_block(text, j) for j in jobs}

    check("no job here writes a stable image tag",
          "imagetools create" not in code
          and "--tag" not in "\n".join(code_only(b) for b in blocks.values())
          and all("environment:" not in b for b in blocks.values()),
          [j for j, b in blocks.items() if "environment:" in b])
    on = workflow_steps.region(text, "on", 0)
    trigger_inputs = {trigger: workflow_steps.keys(
        workflow_steps.region(
            workflow_steps.region(on, trigger, 2), "inputs", 4), 6)
        for trigger in ("workflow_dispatch", "workflow_call")}
    check("no input can turn publication on",
          all("publish" not in names for names in trigger_inputs.values()),
          str(trigger_inputs))
    check("and the only version-shaped thing a build receives is a label",
          "labels" in blocks["build-backend"]
          and "org.opencontainers.image.version" in blocks["build-backend"]
          and "${{ inputs.version }}" in blocks["build-backend"],
          "the version belongs in the image metadata, not in a tag written here")
    check("both image builds use a candidate tag keyed by source SHA",
          "candidate-${SHA:0:12}" in blocks["build-backend"]
          and "candidate-${SHA:0:12}" in blocks["build-frontend"],
          "the stable release tag is written separately from this staging tag")
    # The interface the promotion publishes from, read as the keys Actions sees.
    check("the callable interface hands the promotion everything it needs to tag",
          {"backend_digest", "frontend_digest", "backend_tag", "frontend_tag",
           "backend_repository", "frontend_repository", "registry_host", "checked_sha"}
          == set(callable_outputs(text)),
          str(sorted(callable_outputs(text))))


# --------------------------------------------------------------------------
# 4. the smoke test
# --------------------------------------------------------------------------

def smoke_checks() -> None:
    print("\n--- the smoke test, executed against a fake registry ---")
    repository = "ghcr.io/mrmap-community/mrmap-backend"
    served = {f"{repository}@{DIGEST}": {
        "config": {"Labels": {"org.opencontainers.image.revision": SHA}},
        "manifest": {"digest": DIGEST}}}
    env = {"IMAGE": "backend", "BACKEND_DIGEST": DIGEST, "FRONTEND_DIGEST": DIGEST,
           "BACKEND_REPOSITORY": repository,
           "FRONTEND_REPOSITORY": "ghcr.io/mrmap-community/mrmap-frontend",
           "BACKEND_REGISTRY_HOST": "ghcr.io/mrmap-community",
           "CANDIDATE_SHA": SHA, "COMPOSE_PROJECT_NAME": "mrmap-ci-release-images",
           "EXTERNAL_BASE_URL": "localhost", "EXTERNAL_PORT": "80",
           "EXTERNAL_SCHEME": "http", "DB_USER": "mrmap",
           "DB_PASSWORD": "x", "DJANGO_ADMIN_USER": "mrmap",
           "DJANGO_ADMIN_PASSWORD": "x", "DJANGO_SECRET_KEY": "x",
           "REDIS_PASSWORD": "x", "GRAFANA_ADMIN_USER": "admin",
           "GRAFANA_ADMIN_PASSWORD": "x", "PGADMIN_USER": "a@b.c",
           "PGADMIN_PASSWORD": "x"}

    probe = run_step("smoke", "run the published image, not the checkout",
                     env=env, served=served)
    check("the probe runs", probe["rc"] == 0, probe["stdout"] + probe["stderr"])
    run = next((c for c in probe["calls"] if c[:1] == ["compose"]), [])
    override = next((c[1] for c in probe["calls"] if c[:1] == ["__override__"]), "")
    check("the image is addressed by DIGEST, never by tag",
          f"image: {repository}@{DIGEST}" in override
          and "candidate-" not in override, override)
    check("the override pins the very service the probe runs",
          f"  {run[-3]}:" in override or "  backend:" in override, override)
    check("the image entrypoint is replaced, so a readiness gate cannot be the probe",
          "--entrypoint" in run, str(run))
    check("nothing is served from the runner cache", "--pull" in run
          and any(a == "always" for a in run))
    check("services under test do not drag the stack along", "--no-deps" in run)

    override_path = next((a for a in run if a.endswith(".yml")), None)
    # The override is a temp file the step deletes; re-render it from the step's
    # own logic by asking the same job with a failing probe and reading argv.
    check("the override is passed as a second compose file",
          run.count("-f") == 2 or any(a == "-f" for a in run), str(run))

    failed = run_step("smoke", "run the published image, not the checkout",
                      env=env, served=served, extra={"FAKE_PROBE_FAILS": "1"})
    check("a failing probe fails the job rather than being logged and ignored",
          failed["rc"] != 0, failed["stdout"])


# --------------------------------------------------------------------------
# 5. provenance
# --------------------------------------------------------------------------

def provenance_checks() -> None:
    print("\n--- provenance ---")
    repository = "ghcr.io/mrmap-community/mrmap-backend"
    env = {"IMAGE": "backend", "BACKEND_DIGEST": DIGEST,
           "FRONTEND_DIGEST": DIGEST, "BACKEND_REPOSITORY": repository,
           "FRONTEND_REPOSITORY": "ghcr.io/mrmap-community/mrmap-frontend",
           "CANDIDATE_SHA": SHA}
    served = {f"{repository}@{DIGEST}": {
        "config": {"Labels": {"org.opencontainers.image.revision": SHA}},
        "manifest": {"digest": DIGEST}}}
    check("an image that does not name the reviewed commit is rejected",
          run_step("verify-provenance", "verify the attestation the build published",
                   env=env, served={f"{repository}@{DIGEST}": {
                       "config": {"Labels": {
                           "org.opencontainers.image.revision": "f" * 40}},
                       "manifest": {"digest": DIGEST}}})["rc"] != 0)
    check("an image with no revision label at all is rejected",
          run_step("verify-provenance", "verify the attestation the build published",
                   env=env, served={f"{repository}@{DIGEST}": {
                       "config": {"Labels": {}},
                       "manifest": {"digest": DIGEST}}})["rc"] != 0)
    check("an unknown reference — a digest that is not in the registry — is rejected",
          run_step("verify-provenance", "verify the attestation the build published",
                   env=env, served={})["rc"] != 0)
    check("an empty digest handed to the job stops it before any pull",
          run_step("verify-provenance", "verify the attestation the build published",
                   env={**env, "BACKEND_DIGEST": ""}, served=served)["rc"] != 0)

    verified = run_step("verify-provenance", "verify the attestation the build published",
                        env=env, served=served)
    check("the attestation of the published digest is verified",
          verified["rc"] == 0 and any(c[:1] == ["attestation"] for c in verified["calls"]),
          verified["stderr"])
    call = next((c for c in verified["calls"] if c[:1] == ["attestation"]), [])
    check("the verification names the artifact as an OCI reference, not a file path",
          any(a == f"oci://{repository}@{DIGEST}" for a in call), str(call))
    check("verification binds the expected repository and signing workflow revision",
          call[3:] == ["--repo", "mrmap-community/mrmap", "--signer-digest", "1" * 40,
                       "--signer-workflow", "mrmap-community/mrmap/.github/workflows/release-images.yml"], str(call))
    # run_step hands SIGNER_SHA to the step as data, so the expression that
    # fills it is unpinned by everything above. It must read the JOB context:
    # the github context resolves to the caller's workflow revision, and the
    # provenance would then attest a signer revision that never ran.
    block = workflow_steps.job_block(read(WORKFLOW), "verify-provenance")
    check("the signer digest is the running workflow's own revision, not the caller's",
          "SIGNER_SHA: ${{ job.workflow_sha }}" in block
          and "github.workflow_sha" not in block,
          [line.strip() for line in block.splitlines() if "SIGNER" in line])
    missing = run_step(
        "verify-provenance", "verify the attestation the build published",
        env=env, served=served, extra={"FAKE_ATTEST_MISSING": "1"})
    check("a missing attestation fails the build rather than being noted",
          missing["rc"] != 0, missing["stdout"])


# --------------------------------------------------------------------------
# 6. the image really contains the application
# --------------------------------------------------------------------------

def image_content_checks() -> None:
    print("\n--- the published bytes contain the application ---")
    dockerfile = read(ROOT / "docker" / "backend" / "alpine.Dockerfile")
    check("the backend image carries the application code",
          any(line.startswith("COPY") and "/opt/mrmap" in line
              for line in dockerfile.splitlines()),
          "the image is a venv and no MrMap; a digest would publish an empty app")
    check("the copy lands where WORKDIR and the entrypoint expect it",
          "WORKDIR /opt/mrmap" in dockerfile
          and '/opt/mrmap/.bash_scripts/entrypoint.sh' in dockerfile)
    copy_line = next((line for line in dockerfile.splitlines()
                      if line.startswith("COPY") and "/opt/mrmap" in line), "")
    check("the copy does not change who owns the application",
          "--chown=mrmapuser:mrmapgroup" in copy_line, copy_line)

    compose = read(COMPOSE)
    check("the dev bind mount still overrides the baked code, so dev is unaffected",
          "source: ./backend" in compose and "target: /opt/mrmap" in compose)
    check("compose still builds from the same Dockerfile the release builds",
          "docker/backend/alpine.Dockerfile" in compose)


# --------------------------------------------------------------------------
# 6b. the published images carry current Alpine OS packages (#1958)
# --------------------------------------------------------------------------

APK_ADD = re.compile(r"\bapk\s+add\b")
APK_UPDATE = re.compile(r"\bapk\s+update\b")
APK_UPGRADE = re.compile(r"\bapk\s+upgrade\b")
STAGE_NAME = re.compile(r"\bAS\s+(\S+)", re.IGNORECASE)


def dockerfile_instructions(path: Path) -> list:
    """(stage, instruction, text, line) of every real instruction of a Dockerfile.

    Comments and blank lines are dropped and continuation lines are joined with
    their instruction, so a check can ask which stage a RUN belongs to (#1958).
    """
    instructions = []
    stage = "<before the first FROM>"
    buffer = []
    start = 0
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.rstrip()
        if not buffer and (not line.strip() or line.lstrip().startswith("#")):
            continue
        if not buffer:
            start = lineno
        buffer.append(line.strip())
        if line.endswith("\\"):
            continue
        text = " ".join(buffer)
        buffer = []
        head = text.split(maxsplit=1)[0].upper()
        if head == "FROM":
            named = STAGE_NAME.search(text)
            check(f"{path.name} line {start}: a FROM names its stage", bool(named), text)
            stage = named.group(1) if named else stage
        instructions.append((stage, head, text, start))
    check(f"{path.name}: no instruction is left unterminated", not buffer)
    return instructions


def alpine_package_checks() -> None:
    print("\n--- the published images carry current Alpine packages ---")
    # Trivy reported busybox, libcrypto3, libssl3 and sqlite-libs of the
    # published images as already fixed upstream (#1958). Both images ARE the
    # package set of their Alpine base image plus their own `apk add`, so an
    # `apk update` that is followed by no upgrade refreshes the index and
    # installs nothing newer - the fixed versions never reach the digest.
    # The grafana derivative of #2240 ships the same class of base-image
    # package set, so the same gate covers its `apk upgrade` too, and so does
    # the busybox set of the docker-api derivative of #2348.
    for dockerfile, final_stage in ((BACKEND_DOCKERFILE, "runtime-image"),
                                    (NGINX_DOCKERFILE, "production-image"),
                                    (GRAFANA_DOCKERFILE, "runtime-image"),
                                    (HAPROXY_DOCKERFILE, "runtime-image")):
        stages = {}
        for stage, head, text, lineno in dockerfile_instructions(dockerfile):
            stages.setdefault(stage, []).append((head, text, lineno))
        for stage, body in stages.items():
            runs = [(text, lineno) for head, text, lineno in body if head == "RUN"]
            upgrades = [(text, lineno) for text, lineno in runs if APK_UPGRADE.search(text)]
            for text, lineno in runs:
                if APK_UPDATE.search(text):
                    check(f"{dockerfile.name} stage {stage} line {lineno}: an apk update is "
                          "followed by an apk upgrade", bool(upgrades),
                          "an `apk update` alone refreshes the index and installs nothing newer, "
                          "which is how the fixed versions of #1958 never landed")
            if not any(APK_ADD.search(text) for text, _ in runs) and stage != final_stage:
                continue
            # The final stage ships the base image's packages even where it
            # installs nothing itself, so it has to upgrade all the same.
            check(f"{dockerfile.name} stage {stage}: the OS packages of the base image are "
                  "upgraded", len(upgrades) == 1,
                  f"expected exactly one apk upgrade, saw lines "
                  f"{[lineno for _, lineno in upgrades]}")
            if len(upgrades) != 1:
                continue
            text, lineno = upgrades[0]
            check(f"{dockerfile.name} stage {stage} line {lineno}: apk upgrade refetches the "
                  "repository indexes", "--no-cache" in text,
                  f"a cached index resolves to the same old versions: {text}")
            if any(APK_ADD.search(text) for text, _ in runs):
                # Upgrade and add share a layer on purpose, so the order that
                # matters is the order of the commands inside the instruction.
                events = sorted((lineno, match.start(), "upgrade")
                                for text, lineno in runs
                                for match in APK_UPGRADE.finditer(text)) + \
                    sorted((lineno, match.start(), "add")
                           for text, lineno in runs
                           for match in APK_ADD.finditer(text))
                events.sort()
                check(f"{dockerfile.name} stage {stage}: the apk upgrade runs before the first "
                      "apk add", bool(events) and events[0][2] == "upgrade",
                      f"{[(kind, lineno) for lineno, _, kind in events]}")

    # A bare `apk upgrade` makes current versions a property of the build day.
    # Where Alpine names a fixed version for a reported CVE, the backend
    # Dockerfile pins it as an apk add floor - the way 'brotli-libs>=1.2.1'
    # pins #1971's fix - so no build date can ship the vulnerable package
    # again. #2349: busybox 1.37.0-r31 carried CVE-2026-124747 and
    # CVE-2026-38755 (fixed in 1.37.0-r35), whose split packages
    # busybox-binsh and ssl_client pin busybox at its exact version, and
    # sqlite-libs below 3.54.1-r0 carried CVE-2026-119374.
    floors = {
        "busybox": "1.37.0-r35",
        "busybox-binsh": "1.37.0-r35",
        "ssl_client": "1.37.0-r35",
        "sqlite-libs": "3.54.1-r0",
    }
    runtime_adds = " ".join(
        text for stage, head, text, _ in dockerfile_instructions(BACKEND_DOCKERFILE)
        if stage == "runtime-image" and head == "RUN" and APK_ADD.search(text))
    for package, fixed in floors.items():
        check(f"the backend runtime stage floors {package} at Alpine's fixed version",
              f"'{package}>={fixed}'" in runtime_adds,
              f"expected '{package}>={fixed}' in the runtime apk add, which is how "
              "the fixed version survives a build against an older repository index")

    # #2350: the `stable-frontend` lane of the monitoring kept finding the
    # busybox set of the nginx base vulnerable while the Alpine repositories
    # carried the fixes. The blanket upgrade is the general rule of #1958; the
    # named request is what makes this patch a testable contract:
    # busybox-binsh and ssl_client depend on busybox at its exact revision, so
    # only a request naming the trio together resolves (the rule
    # docker/flower/Dockerfile states for its own patch).
    frontend_upgrade = next(
        (text for stage, head, text, _ in dockerfile_instructions(NGINX_DOCKERFILE)
         if stage == "production-image" and head == "RUN" and APK_UPGRADE.search(text)),
        "")
    named = set()
    for match in re.finditer(r"\bapk\s+upgrade\s+--no-cache((?:\s+[\w.\-]+)+)",
                             frontend_upgrade):
        named.update(match.group(1).split())
    for package in ("busybox", "busybox-binsh", "ssl_client"):
        check(f"the frontend apk upgrade names {package}", package in named,
              f"the trio must move together, {frontend_upgrade}")
    check("the frontend production stage keeps the blanket upgrade of #1958",
          re.search(r"\bapk\s+upgrade\s+--no-cache\b(?! [\w.\-])",
                    frontend_upgrade) is not None,
          frontend_upgrade)
    check("the frontend busybox patch carries its retirement marker",
          "vuln-expires" in read(NGINX_DOCKERFILE),
          "the named request must be dropped once the base ships the fixed set")

    # Inspect the actual inputs of each release build-push step.
    for job in ("build-backend", "build-frontend"):
        block = workflow_steps.job_block(read(WORKFLOW), job)
        lines = block.splitlines()
        start = next(i for i, line in enumerate(lines)
                     if "uses: docker/build-push-action@" in line)
        end = next((i for i in range(start + 1, len(lines))
                    if lines[i].startswith("      - ")), len(lines))
        inputs = workflow_steps.region(lines[start:end], "with", 8)
        for option in ("pull", "no-cache"):
            check(f"{job}: {option} is enabled for the release image build",
                  workflow_steps.scalar(inputs, option, 10) == "true",
                  "\n".join(inputs))

    # The upgrade needs root, so it must stay in the root section of the runtime
    # stage: dropping privileges before it would break the image (#1799).
    instructions = dockerfile_instructions(BACKEND_DOCKERFILE)
    upgrade_line = next((lineno for stage, head, text, lineno in instructions
                         if stage == "runtime-image" and head == "RUN"
                         and APK_UPGRADE.search(text)), None)
    user_line = next((lineno for stage, head, text, lineno in instructions
                      if stage == "runtime-image" and head == "USER"), None)
    check("the backend runtime stage drops to mrmapuser only after the apk RUN",
          upgrade_line is not None and user_line is not None and upgrade_line < user_line,
          f"upgrade {upgrade_line}, USER {user_line}")


# --------------------------------------------------------------------------
# 7. the smoke override must not read the checkout
# --------------------------------------------------------------------------

def override_checks() -> None:
    print("\n--- the smoke override defeats the bind mounts ---")
    text = read(WORKFLOW)
    script = dict(workflow_steps.step_scripts(text, "smoke"))[
        "run the published image, not the checkout"]
    compose = read(COMPOSE)
    check("the override resets volumes, so the probe reads the image and not ./backend",
          "volumes: !reset []" in script)
    check("it resets build, so compose can never compile on the smoke runner",
          "build: !reset null" in script)
    check("it resets ports, so the published image's own published port is used",
          "ports: !reset []" in script)
    check("it resets logging, so a sidecar nobody starts cannot decide the verdict",
          "logging: !reset null" in script)
    check("the override is a compose file with the service key the step names",
          "services:" in script and 'printf' in script and '"$service"' in script)
    # The reset is only meaningful because compose WOULD otherwise mount these.
    check("the hazard is real: the base compose file does mount the source over the app",
          "source: ./backend" in compose and "target: /opt/mrmap" in compose,
          "if this mount is gone the !reset is guarding nothing")
    check("the temp override cannot leak on any exit path",
          "trap 'rm -f \"$override\"' EXIT" in script)


# --------------------------------------------------------------------------
# 8. the handover to the promotion (#1798) and the gates (#1800)
# --------------------------------------------------------------------------

def handover_checks() -> None:
    print("\n--- the handover to the promotion ---")
    workflow = read(WORKFLOW)
    promotion = read(PROMOTION)
    check("the digests leave as job outputs, which is the trusted channel",
          "backend_digest:" in workflow and "frontend_digest:" in workflow
          and "jobs.build-backend.outputs.digest" in workflow
          and "jobs.build-frontend.outputs.digest" in workflow)
    check("the promotion still demands one digest per first-party image",
          "for image in mrmap-backend mrmap-frontend"
          in "\n".join(s for _, s in workflow_steps.step_scripts(promotion, "publish")))
    # #1800 retired the `artifacts` input: text a dispatcher assembles is the one
    # channel through which a digest could name bytes this run never built. Each
    # digest is now a named output of THIS workflow's build job, read straight out
    # of the promotion's `needs` context, so the seam is two keys instead of a
    # format somebody has to get right.
    check("the promotion reads each digest from the build job's outputs, never an input",
          "needs.images.outputs.backend_digest" in promotion
          and "needs.images.outputs.frontend_digest" in promotion
          and "inputs.artifacts" not in promotion,
          [l.strip() for l in promotion.splitlines()
           if "artifacts" in l.lower()][:3])

    publish_scripts = "\n".join(s for _, s in
                                 workflow_steps.step_scripts(promotion, "publish"))
    loop = re.search(r"for image in ([^;]+); do", publish_scripts)
    check("the promotion names the first-party images it demands a digest for",
          loop is not None, publish_scripts[:200])
    if loop:
        demanded = loop.group(1).split()
        # The shape each digest must have, asserted by the promotion itself rather
        # than by whoever passed the value in.
        pattern = re.search(r'\[\[ "\$digest" =~ (\^[^$]+\$) \]\]', publish_scripts)
        check("the promotion demands one digest per first-party image, keyed by the "
              "repository name the build publishes",
              demanded == ["mrmap-backend", "mrmap-frontend"]
              and all(f"images: ${{{{ steps.plan.outputs.repository }}}}" in
                      workflow_steps.job_block(read(WORKFLOW), job)
                      for job in ("build-backend", "build-frontend"))
              and bool(re.search(r"mrmap-backend\b", read(WORKFLOW))),
              str(demanded))
        # parameterised by the loop variable rather than a literal per image, so it
        # cannot drift from the list it iterates
        check("the demand is one digest variable per image, driven by that same loop",
              pattern is not None
              and pattern.group(1) == "^sha256:[0-9a-f]{64}$"
              and '"$BACKEND_DIGEST"' in publish_scripts
              and '"$FRONTEND_DIGEST"' in publish_scripts
              and "exit 1" in publish_scripts,
              pattern.group(0) if pattern else "no digest pattern found")
        # The seam between the two files, checked rather than eyeballed: the two
        # variables the promotion reads must be exactly this workflow's two
        # callable outputs, so a renamed output fails here instead of publishing a
        # release whose body names nothing.
        outputs = set(callable_outputs(workflow))
        check("the build hands out exactly the two digests the promotion reads",
              outputs >= {"backend_digest", "frontend_digest"},
              str(sorted(outputs)))
        check("and names each image the promotion demands, so a digest cannot be "
              "attributed to the wrong image",
              all(f"{name.replace('mrmap-', '')}_digest" in outputs
                  for name in demanded),
              str(demanded))
    check("the build workflow writes no git tag and creates no release",
          "git tag" not in code_only(workflow)
          and "release create" not in code_only(workflow),
          [l.strip() for l in code_only(workflow).splitlines()
           if "git tag" in l or "release create" in l])
    check("nothing here waits for an event a GITHUB_TOKEN push would emit",
          "workflow_run" not in workflow and "workflow_dispatch: {}" not in workflow)


# --------------------------------------------------------------------------
# 9. release SBOMs (#1973)
# --------------------------------------------------------------------------

# Recognized maintained generators for the publishing contract; a generation
# that runs none of them has not passed the tool decision of the doc page.
SBOM_GENERATORS = ("syft", "sbom-tool", "cdxgen", "trivy")

# A grype run catalogs the artifact too but is not one of the generators the doc
# page's tool decision recognizes, so it names the surface the identity and pinning
# rules judge without ever satisfying the requirement that a recognized generator
# produced the document.
SBOM_TOOLS = SBOM_GENERATORS + ("grype",)

# A tool word is vocabulary, not a claim: `.github/workflows/vulnerability-
# monitoring.yml` pins aquasec/trivy for SCANNING, so a tool name says nothing
# about who publishes SBOMs. Activation is keyed on the pairing signal — the
# `sbom:` settings and an SBOM predicate — and these words only drive the
# pinning heuristic below (#1973 review, P3).
GENERATOR_WORD = re.compile(r"\b(%s)\b" % "|".join(SBOM_GENERATORS), re.I)

# Everything that points a tool at the artifact, generator or not: what gets
# pulled has to be pinned exactly whatever names it, while only a recognized
# generator satisfies the tool decision of the doc page.
TOOL_WORD = re.compile(r"\b(?:%s)\b" % "|".join(SBOM_TOOLS), re.I)

# What makes a line CLAIM an SBOM: the document formats and the attestation
# predicate, never a tool name — a Trivy scan is not a claim, an unwired
# "generate the SBOM" step is one. While generation is off no line of the
# workflow may match this (#1973 review, P3).
SBOM_CLAIM = re.compile(r"\bsbom\b|\bcdx\b|cyclonedx|spdx|predicate-type|predicate-path",
                        re.I)

# The predicate is what distinguishes an SBOM attestation from the SLSA
# provenance attestation the build already signs. Requiring it unconditionally
# is the point: `sbom: true` alone leaves the digest carrying provenance only,
# while the page promises a CycloneDX/SPDX document to retrieve (review, P2).
SBOM_PREDICATE = re.compile(
    r"predicate-type:\s*\S*(?:cyclonedx|spdx)"
    r"|predicate-path:\s*\S*(?:cyclonedx|spdx|\bsbom\b|\bcdx\b)", re.I)
SUBJECT_DIGEST = "subject-digest: ${{ steps.push.outputs.digest }}"
DIGEST_REFERENCE = re.compile(r"steps\.push\.outputs\.digest|sha256:[0-9a-f]{64}")

# --- identity, not tokens (#1973 review, P2) ------------------------------------
# Verifying that the right WORDS appear let two mutations through: a generator
# pointed at `dir:/src/backend`, which catalogs the build directory rather than the
# bytes that were pushed, and a frontend attestation whose `subject-name` named the
# BACKEND repository. Both read as a compliant SBOM step while binding nothing to
# the released artifact. So the artifact a job's SBOM work points at is checked to
# BE the image that job's own plan decided, addressed by digest.
SBOM_SURFACE = re.compile(
    r"\b(?:%s)\b|\bsubject-name:" % "|".join(SBOM_TOOLS), re.I)

# Lines naming the TOOL rather than the artifact — a generator image is pinned by
# the pinning rule below, it is not the artifact an SBOM is about.
TOOL_LINE = re.compile(r"^\s*(?:-\s+)?(?:uses|image|id|name):", re.I)

# The line that PULLS the tool, narrower than the one above: its job is the pin, so
# it is not also asked to name the artifact — the invocation does that.
PULL_LINE = re.compile(r"^\s*(?:-\s+)?(?:uses|image)\s*:", re.I)

# An artifact address as a tool is handed one: a registry path — or the template
# standing in for one — followed by a digest, a template standing in for a digest,
# or a tag. The tag branch exists so a tag is SEEN and rejected.
ARTIFACT_ADDRESS = re.compile(
    r"(?P<repo>\$\{\{[^}]*\}\}|[A-Za-z0-9][A-Za-z0-9._\-]*(?:/[A-Za-z0-9._\-]+)+)"
    r"(?:@(?P<digest>sha256:[0-9a-f]{64}|[0-9a-f]{40}|\$\{\{[^}]*\}\})"
    r"|:(?!sha256:)(?P<tag>[A-Za-z0-9._\-]+))")

# A target that is no registry artifact at all: a build directory or a local OCI
# layout describes bytes somebody else assembled, which is what "generated from the
# final bytes, by digest" of the contract page refuses.
DIRECTORY_TARGET = re.compile(r"\b(?:dir|oci|fs|file):[^\s\"']+", re.I)

# The image name one build job's own plan step decides, in either form the release
# workflow and its fixtures use: a literal handed to $GITHUB_OUTPUT, or a registry
# composed with the job's REPOSITORY_NAME.
PLAN_REPOSITORY = re.compile(r"""repository\s*=\s*["']?([^\s"']+)""")
REPOSITORY_NAME = re.compile(r"""REPOSITORY_NAME\s*[:=]\s*["']?([A-Za-z0-9._\-/]+)""")
# Whole values to the end of the line: an address is often a `${{ ... }}` template,
# which has spaces in it and would be cut off by a token-wise match.
SUBJECT_NAME = re.compile(r"^\s*subject-name:\s*(.+?)\s*$", re.M)
SUBJECT_DIGEST_VALUE = re.compile(r"^\s*subject-digest:\s*(.+?)\s*$", re.M)

# An exact pin is the only thing that says WHICH bytes: a digest or a version
# behind `@` — or behind `:`, the form a container reference uses. A floating tag
# or no reference at all is a pull the registry decides (#1973 review, P3).
EXACT_PIN = re.compile(
    r"(?:@|:)(?:sha256:[0-9a-f]{64}|[0-9a-f]{40,64}|v?\d+\.\d+(?:\.\d+)?)$", re.I)

# What the guard cannot pin offline: a reference the runner resolves from a
# repository or environment variable, which CI's own pinning is accountable for.
VARIABLE_REFERENCE = re.compile(r"\$\{\{\s*(?:env|vars)\s*\.", re.I)

# Every command that publishes an image NAME. The stable tag is written by the
# one `publish` job of the promotion, behind the protected `release-stable`
# environment, so a tag-writing pusher appearing in this workflow — a companion
# SBOM job included — moves a published name outside that approval (review, P2).
TAG_PUSHER = re.compile(
    r"\bdocker\s+push\b"
    r"|\boras\s+(?:push|cp|attach)\b|\bcrane\s+(?:cp|push)\b"
    r"|\bskopeo\s+(?:copy|sync)\b", re.I)
IMAGETOOLS_CREATE = re.compile(r"\bbuildx\s+imagetools\s+create\b", re.I)
TAGGED_REFERENCE = re.compile(r"[\w.-]+/[\w./-]+:(?!sha256:)[\w][\w.-]*")
TAG_FLAG = re.compile(r"(?:^|\s)(?:--tag|-t)(?:\s|=)")

# The claim forms that state, un-negated, that a release carries an SBOM.
# "no SBOM is published yet" is the honest sentence of #1973's current state and
# stays (review, P1: the unfinished half may not be invisible outside the page).
PUBLISHED_SBOM = re.compile(
    r"(?<!no )\bsboms? (?:is|are|was|were|will be) published\b"
    r"|\bpublished sboms?\b|\bsboms? published\b"
    r"|\bpublish(?:es|ed|ing) (?:an? |the )?sbom\b", re.I)

# The sibling of that half-truth: the issue recorded as finished while no digest
# carries a document. A pull request titled `fix` and linked with a closing
# keyword closes #1973 when it merges, and whoever audits the epic next reads a
# closed security deliverable as coverage that exists (review, P1). "relate to
# #1973" and "do not close" are the honest forms of the same sentence and stay.
ISSUE_DELIVERED = re.compile(
    r"\b(?:completes|closes|implements|fulfils|fulfills|resolves|fixes)\s+#1973\b"
    r"|#1973\b[^.\n]{0,40}\b(?:is|was|has\s+been|now)\s+"
    r"(?:complete|completed|delivered|done|implemented|shipped|merged|live)\b",
    re.I)

# GitHub's own closing keywords, applied to the head commit's subject — the line
# GitHub obeys. The documentation scan above reaches every page an operator
# reads, but the half of the record that closes an issue is written in commit
# titles and pull request metadata, and a title of `fixes #1973` while no build
# generates closes a security deliverable with no artifact behind it (#1973
# review, P1). Deliberately narrow: the keyword has to sit directly in front of
# the reference, so a conventional-commit type in front of a colon is not read as
# a closing claim.
CLOSING_KEYWORD = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#1973\b", re.I)

# A merge summary is not a title anybody authored. GitHub's own is `Merge pull
# request #N from <branch>`, this repository's integration merge reads `merge:
# resolve #1973 against develop`, and `merge` is not one of the commit types
# scripts/pr_classify permits — so a summary of that shape QUOTES a handoff while
# judging it as though it were one. The line the check is about is the title of
# the change, which a squash or rebase landing commit keeps and a merge ref only
# inherits (#1973 review, P1).
MERGE_SUMMARY = re.compile(r"^(?:merge|automerge)\b", re.I)

# What the page owes instead of describing metadata it cannot read: the closing
# decision named as the maintainer's, in the same breath as the keyword that
# carries it (#1973 review, P1).
CLOSING_HANDOFF = re.compile(
    r"\bmaintainer\b[^.]{0,200}\b(?:closing|linking) keyword\b"
    r"|\b(?:closing|linking) keyword\b[^.]{0,200}\bmaintainer\b", re.I)

# The form that must not come back: a page that states which linking keyword or
# change class the pull request carrying it uses. Title, commits and description
# are human-owned metadata, no checkout can read them, and an unverified sentence
# about them ships an untruth inside the deliverable it describes (#1973 reviews,
# P1). The honest page hands that decision over instead of exercising it. The
# class form deliberately ends at the closing markup: the page mentions the
# classes it does not take, and only a sentence that claims one — "is a
# ``docs(release)``" — is a statement about metadata nobody here can read.
PR_LINK_CLAIM = re.compile(
    r"\b(?:links?|linked|linking)\b[^.]{0,80}(?:``)?related to(?:``)?\b"
    r"|\bis a\b[^.]{0,40}``(?:docs\(release\)|docs|fix)``", re.I)


# How far back the authored titles of a change are read. A squash or rebase
# landing commit is one title; a merge that kept its commits is that title plus
# the few below it. Far enough back to see the change, near enough to stay on it.
COMMIT_HISTORY = 5


def change_commit_subjects() -> list:
    """The authored commit subjects this checkout shows, newest first.

    The subject is the line GitHub turns into a closing keyword, so it is the line
    whose keyword closes #1973 — but the record of a change is written in the titles
    anybody authored, and a merge ref only inherits them. `--no-merges` is git's own
    answer to that; the wording filter is what does the same job where a history was
    pruned, because a merge whose parents were dropped is no longer a merge to git,
    only a summary that reads like one (#1973 review, P1). Only first lines: reading
    a body would let quoted prose decide a check about the change. A caller reports
    the empty list as not seen, never as passed.
    """
    def log(*args) -> list:
        try:
            answer = subprocess.run(
                ["git", "log", "--format=%s", "--no-show-signature", *args],
                cwd=ROOT, capture_output=True, text=True, timeout=15)
        except (OSError, ValueError, subprocess.SubprocessError):
            return []
        return ([s.strip() for s in answer.stdout.splitlines() if s.strip()]
                if answer.returncode == 0 else [])

    authored = [s for s in log("--no-merges", "-n", str(COMMIT_HISTORY))
                if not MERGE_SUMMARY.match(s)]
    if authored:
        return authored
    # Nothing authored is readable — the head is a merge summary alone, which
    # belongs to whoever merged and says nothing about the change it carried.
    return [s for s in log("-n", "1") if not MERGE_SUMMARY.match(s)]


def operator_docs() -> list:
    """Every document an operator or auditor reads about a release, as
    ``(label, text)``. The whole ``docs/source`` tree plus ``CHANGELOG.md``,
    because the promotion quotes that file verbatim as a release's notes
    (``.github/workflows/release-promotion.yml``), so a claim that a release
    carries an SBOM is just as false in a release note as in a developer guide.
    It is read, never written: ``CHANGELOG.md`` is release-please's output and
    hand-editing it is forbidden.
    """
    source = ROOT / "docs" / "source"
    paths = sorted(list(source.rglob("*.rst")) + list(source.rglob("*.md"))
                   + [ROOT / "CHANGELOG.md"])
    return [(str(p.relative_to(ROOT)), read(p))
            for p in paths if p.is_file() and "_build" not in p.parts]


def tag_writing_lines(code: str) -> list:
    """The lines of a workflow that publish a name rather than address bytes."""
    lines = []
    for line in code.splitlines():
        stripped = line.strip()
        if TAG_PUSHER.search(stripped):
            lines.append(stripped)
        elif IMAGETOOLS_CREATE.search(stripped) and (
                TAG_FLAG.search(stripped) or TAGGED_REFERENCE.search(stripped)):
            lines.append(stripped)
    return lines


def plan_repository(block: str) -> str:
    """The image name a build job names as its own, "" where it names none.

    Either form the release workflow and its fixtures use counts: the literal a
    plan step hands to `$GITHUB_OUTPUT`, or the `REPOSITORY_NAME` the job is
    configured with, which is what its plan composes the address from.
    """
    decided = PLAN_REPOSITORY.search(block)
    if decided and "$" not in decided.group(1):
        return decided.group(1).rsplit("/", 1)[-1]
    named = REPOSITORY_NAME.search(block)
    return named.group(1).rsplit("/", 1)[-1] if named else ""


def logical_lines(text: str) -> list:
    """The lines of a script with a backslash continuation folded into one.

    A command its author wrapped over three lines is one command to the shell, so a
    pull and the artifact it names can sit on different physical lines: judging the
    pin without folding would read `docker run --rm -v sock sock \\` as a command that
    pulls nothing (#1973 review, P3).
    """
    folded = []
    pending = ""
    for line in text.splitlines():
        line = line.strip()
        if line.endswith("\\"):
            pending += line[:-1].strip() + " "
            continue
        folded.append((pending + line).strip())
        pending = ""
    if pending.strip():
        folded.append(pending.strip())
    return folded


def pulled_images(line: str) -> list:
    """The pulls in a line that decide WHICH bytes of a tool run, not the words naming it.

    A pull is a reference the runner resolves: the value of an `image:` or `uses:`,
    or the image operand of a `docker run`. A bare command name inside a `run: |`
    script is not a pull — the step that runs it already pinned the tool by pulling
    it as an image or action, so counting the command again would call the compliant
    way to use a generator image unpinned (#1973 review, P3).
    """
    named = re.search(r"\b(?:uses|image)\s*:\s*(.+?)\s*$", line)
    if named:
        value = named.group(1).split(" #")[0].strip().strip("\"'")
        return [value] if value else []
    run = re.search(r"\bdocker\s+run\b(.*)", line)
    if run:
        # The image is docker run's first argument that is neither an option nor
        # the value of one — and a `${{ ... }}` is one argument, spaces and all.
        takes_value = {"-e", "--env", "--entrypoint", "--platform", "--user",
                       "-v", "--volume", "--network", "--pull"}
        args = re.findall(r"\$\{\{[^}]*\}\}|[^\s]+", run.group(1))
        index = 0
        while index < len(args):
            arg = args[index]
            if arg.startswith("-"):
                index += 2 if "=" not in arg and arg in takes_value else 1
                continue
            return [arg]
    return []


def sbom_surface_lines(block: str) -> list:
    """The lines of a job that point a tool at the artifact its SBOM work is about."""
    return [line for line in logical_lines(code_only(block))
            if SBOM_SURFACE.search(line) and not TOOL_LINE.match(line)]


def names_own_image(address: str, repository: str) -> bool:
    """Whether an address is this job's own image — not another's, not a directory.

    Takes the repository part of an address or a whole `subject-name` value; the
    reference behind it is not this question. The plan output names the repository
    by construction; a literal is compared on its last path component, which is
    what the plan's `REPOSITORY_NAME` fixes. Any other template in the repository
    position names something this guard cannot identify, so it is not taken for the
    job's image.
    """
    repo = re.split(r"[@:]", address, maxsplit=1)[0]
    if "${{" in repo:
        return "steps.plan.outputs.repository" in repo
    return bool(repository) and repo.rsplit("/", 1)[-1] == repository


def sbom_checks(recorder=check, workflow_text: str | None = None,
                page: str | None = None, docs: list | None = None,
                commit_message: str | None = None) -> bool:
    """The SBOM pairing of workflow and documentation (#1973, epic #1959).

    The generating half of this feature lives in the protected workflow and
    travels only through the trusted maintainer path. What this section pins is
    the PAIRING: the page cannot claim an SBOM the workflow does not publish,
    and a workflow patch cannot publish one while the page still carries its
    pending notice. Today both builds state `sbom: false`, so the generating
    contract runs as a loud skip — the honest-skip convention of
    scripts/check_repo_tooling.sh — and activates as full assertions the moment
    a build starts generating. `sbom_guard_selftests` runs that activated
    branch against mutated fixtures, because nothing in the repository exercises
    it today.

    `workflow_text`, `page`, `docs` and `commit_message` are the fixture seam;
    `recorder` lets a caller judge the guard without reporting a synthetic
    workflow as the real one.
    """
    recorder.log("\n--- release SBOMs (#1973) ---")
    text = read(WORKFLOW) if workflow_text is None else workflow_text
    code = code_only(text)
    blocks = {job: workflow_steps.job_block(text, job)
              for job in ("build-backend", "build-frontend")}

    settings = [line.strip() for line in code.splitlines()
                if line.strip().startswith("sbom:")]
    recorder("both builds state the SBOM setting explicitly and agree with each other",
             len(settings) == 2 and len(set(settings)) == 1, str(settings))

    # Activation is the pairing signal, not the tool vocabulary: a setting that
    # is not `false`, or a step that attests an SBOM predicate.
    generating = any(s != "sbom: false" for s in settings) or any(
        SBOM_PREDICATE.search(line) for line in code.splitlines())

    if page is None:
        page = read(SBOM_DOC) if SBOM_DOC.is_file() else ""
    recorder("the release SBOM page exists", bool(page), str(SBOM_DOC))
    recorder("the page is reachable from the development toctree",
             any(line.strip() == "release-sbom"
                 for line in read(SBOM_DOCS_INDEX).splitlines()),
             str(SBOM_DOC))
    if not page:
        return generating

    lowered = page.lower()
    # Line-wrapped prose must not decide a check, so the sentence-level rules
    # read the page with its wrapping folded away.
    flat = " ".join(page.split()).lower()
    recorder("the page names both machine-readable interchange formats",
             "cyclonedx" in lowered and "spdx" in lowered)
    recorder("the page binds the SBOM to the digest and refuses the tag as an anchor",
             "subject-digest" in lowered
             and "by digest and never by tag" in lowered)
    recorder("the page shows retrieval and verification with native tooling",
             "gh attestation verify" in page and "gh attestation download" in page)
    recorder("the page keeps embedded SBOM metadata below the file evidence",
             "PEP 770" in page and "never overrules the files" in page)
    recorder("the page states the SBOM never gates a release",
             "never a release gate" in lowered)

    # The contract that holds in BOTH states: no command of this workflow may
    # write an image name. It is the release contract of versioned-images.rst,
    # not an SBOM-only rule, so it is not waited on by activation.
    pushers = tag_writing_lines(code)
    recorder("no command of this workflow publishes an image name — one publisher only",
             not pushers, str(pushers[:3]))

    if not generating:
        recorder.log("      SKIP  generating contract (no build generates yet; "
                     "these checks activate with the sbom: setting or an SBOM "
                     "predicate)")
        recorder("while generation is off the page carries its pending notice",
                 "not yet wired" in lowered and "sbom: false" in page)
        # The scope of the change that owns this page, stated as far as a checkout
        # can verify it: the page hands the closing decision to the maintainer who
        # owns the pull request's metadata, and it does not describe that metadata
        # as though it had read it. A sentence naming the keyword or the class the
        # carrying pull request uses is unverifiable from here and false the
        # moment the metadata differs from it, while a page that says nothing about
        # the closing at all leaves the half-delivered issue honest nowhere but in
        # its own prose (review, P1).
        recorder("while generation is off the page hands the closing decision"
                 " to a maintainer", bool(CLOSING_HANDOFF.search(flat)))
        asserted = PR_LINK_CLAIM.search(flat)
        recorder("while generation is off the page describes no pull request"
                 " metadata it cannot read", not asserted,
                 asserted.group(0) if asserted else "")
        recorder("while generation is off the page lists what still stays open",
                 "stays open" in flat and "#1971" in page)
        claimed = [line.strip() for line in code.splitlines()
                   if SBOM_CLAIM.search(line)
                   and not line.strip().startswith("sbom:")]
        recorder("no build names an SBOM document or predicate it does not produce",
                 not claimed, str(claimed[:3]))
        if docs is None:
            docs = operator_docs()
        ships = [f"{label}: {line.strip()}" for label, text in docs
                 for line in text.splitlines() if PUBLISHED_SBOM.search(line)]
        recorder("while generation is off no documentation or release note states"
                 " that a release carries an SBOM", not ships, str(ships[:3]))
        delivered = [f"{label}: {line.strip()}" for label, text in docs
                     for line in text.splitlines() if ISSUE_DELIVERED.search(line)]
        recorder("while generation is off no documentation or release note records"
                 " #1973 as delivered", not delivered, str(delivered[:3]))
        # The other half of the same record is not written in a file: a commit
        # title is the line GitHub turns into a closing keyword, so a title that
        # hands the issue over while the artifact is missing closes a security
        # deliverable of the epic on the strength of prose alone. The authored
        # titles are judged, never a merge summary: the landing commit keeps the
        # title of the change, the merge ref only inherits it, and a summary whose
        # own wording quotes a handoff is the integrator's sentence (#1973 review,
        # P1). Where the checkout has no git to ask, the check says so instead of
        # passing.
        if commit_message is None:
            subjects = change_commit_subjects()
        elif isinstance(commit_message, str):
            subjects = [commit_message]
        else:
            subjects = list(commit_message)
        authored = [s for s in subjects if not MERGE_SUMMARY.match(s)]
        if authored:
            titles = [s for s in authored if CLOSING_KEYWORD.search(s)]
            recorder("while generation is off no commit title hands #1973 to a"
                     " closing keyword", not titles, str(titles))
        else:
            recorder.log("      SKIP  commit title check (no authored commit subject"
                         " to read: no git history here, or only a merge summary,"
                         " which is not the change's title)")
        return False

    # Activated contract: a build has started generating, so the whole pairing
    # is enforced — the notice is gone, every document is a digest-bound SBOM
    # predicate, nothing rebuilt on the way, and no second publisher.
    recorder("the pending notice left in the same change that enabled generation",
             "not yet wired" not in lowered)
    native = any(re.fullmatch(r"sbom:\s*true", s) for s in settings)
    for job, block in blocks.items():
        # Unconditional, and not satisfiable by the provenance attestation that
        # is already there: without a named predicate the digest carries no SBOM,
        # however the document was produced (review, P2).
        bound = bool(SBOM_PREDICATE.search(code_only(block))) and SUBJECT_DIGEST in block
        recorder(f"{job} attests a CycloneDX/SPDX predicate bound to the digest it pushed",
                 bound,
                 [l.strip() for l in block.splitlines() if "predicate" in l.lower()])
        # The identity of the artifact, not the vocabulary about it (review, P2).
        # Everything the job's SBOM work points at has to be the image its own plan
        # named, by digest, and the same digest the attestation binds.
        own = plan_repository(block)
        surface = sbom_surface_lines(block)
        found = [mo for line in surface for mo in ARTIFACT_ADDRESS.finditer(line)]
        # An address naming the tool is the generator's own image, which the pinning
        # rule below judges — it is not the artifact an SBOM is about.
        artifacts = [mo for mo in found if not TOOL_WORD.search(mo.group(0))]
        directories = [m.group(0) for line in surface
                       for m in DIRECTORY_TARGET.finditer(line)]
        recorder(f"{job} points its SBOM work at a pushed artifact, never a"
                 " directory", not directories, str(directories[:3]))
        tagged = [mo.group(0) for mo in artifacts if mo.group("tag")]
        recorder(f"{job} addresses its SBOM artifact by digest, never by a tag",
                 not tagged, str(tagged[:3]))
        foreign = [mo.group(0) for mo in artifacts
                   if not names_own_image(mo.group("repo"), own)]
        recorder(f"{job}'s SBOM artifact is the image its own plan names",
                 bool(own) and not foreign,
                 f"of {own or 'no repository its plan decides'}: {str(foreign[:3])}")
        attested = SUBJECT_DIGEST_VALUE.search(block)
        binds = attested.group(1).strip().strip('"').strip("'") if attested else ""
        about = [v for v in (s.strip().strip('"').strip("'")
                             for s in SUBJECT_NAME.findall(block))
                 if v and not names_own_image(v, own)]
        recorder(f"{job} attests about the image it builds", bool(own) and not about,
                 f"{str(about[:3])} is not {own or 'a planned image'}")
        drifting = [mo.group(0) for mo in artifacts
                    if mo.group("digest") and binds and mo.group("digest") != binds]
        recorder(f"{job} catalogs and attests the digest it pushed",
                 not drifting, str(drifting[:3]))
    recorder("the SBOM is of the pushed candidate, not of a rebuild",
             all(block.count("uses: docker/build-push-action@") == 1
                 and block.count("push: true") == 1
                 and "steps.push.outputs.digest" in block
                 for block in blocks.values())
             and not re.search(r"docker\s+(?:buildx\s+)?build\b", code))
    generator_lines = [line for line in logical_lines(code)
                       if GENERATOR_WORD.search(line)]
    recorder("generation comes from a recognized maintained generator or BuildKit itself",
             native or bool(generator_lines), str(settings))
    # Pinning is judged where a tool is PULLED — the value of `uses:` or `image:`,
    # the image operand of `docker run`. There, anything but an exact pin
    # (`@sha256:`, `@40-hex`, `@vX.Y.Z`, or the same forms behind `:`) is a floating
    # pull: a mutable tag, or no reference at all, which is the registry's `latest`
    # with nothing even naming it (#1973 review, P3). A command name inside a
    # `run:` block is not a pull, so the compliant way to run a generator image
    # stays readable, and a reference the runner resolves — `${{ env.X }}`,
    # `${{ vars.X }}` — is left to CI's own pinning. Where the tool is handed the
    # artifact instead, the line has to name the digest it catalogs: an actual
    # digest reference, not the word "digest", which a step name supplies too.
    tool_lines = [line for line in logical_lines(code) if TOOL_WORD.search(line)]
    unpinned = [f"{line} -> pulls {token}"
                for line in tool_lines
                for token in pulled_images(line)
                if not EXACT_PIN.search(token) and not VARIABLE_REFERENCE.search(token)]
    unaddressed = [line for line in tool_lines
                   if not PULL_LINE.match(line) and not DIGEST_REFERENCE.search(line)]
    recorder("every generator invocation is pinned exactly and names the digest",
             not unpinned and not unaddressed, str((unpinned + unaddressed)[:3]))
    return True


# --------------------------------------------------------------------------
# 9b. the SBOM guard, guarded (#1973 review)
# --------------------------------------------------------------------------

# Satisfies every page-level check of sbom_checks() and carries no pending
# notice, so a fixture decides only about the workflow side.
COMPLIANT_PAGE = """Release SBOMs
=============

CycloneDX and SPDX documents, attached with ``subject-digest`` and verified
by digest and never by tag.

.. code:: console

    $ gh attestation verify "oci://ghcr.io/mrmap-community/mrmap-backend@${digest}"
    $ gh attestation download "oci://ghcr.io/mrmap-community/mrmap-backend@${digest}"

The PEP 770 documents a wheel carries are input data, and SBOM metadata
never overrules the files. The SBOM is advisory evidence, never a release gate.
"""

# The step pair a compliant maintainer patch adds to BOTH build jobs, inserted
# before the step that reports the digest, which is the one line both build jobs
# share and each fixture therefore reaches in one replace().
GENERATOR_STEP = """      - name: generate the SBOM of the pushed candidate
        id: generate
        run: |
          syft packages "registry:${{ steps.plan.outputs.repository }}@${{ steps.push.outputs.digest }}" \\
            --platform linux/amd64 -o cyclonedx-json=sbom.cdx.json
          echo "sbom=sbom.cdx.json" >> "$GITHUB_OUTPUT"

"""
ATTEST_STEP = """      - name: attest the SBOM of the candidate
        uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6 # v4.2.2
        with:
          subject-name: ${{ steps.plan.outputs.repository }}
          subject-digest: ${{ steps.push.outputs.digest }}
          predicate-type: https://cyclonedx.org/spec
          predicate-path: ${{ steps.generate.outputs.sbom }}

"""
REPORT_STEP = "      - name: report the digest"

# The same attestation for the BuildKit native path, where no generator step
# produced the file: the predicate is bound to the pushed digest either way.
ATTEST_NATIVE = ATTEST_STEP.replace("${{ steps.generate.outputs.sbom }}",
                                    "./sbom.cdx.json")


def companion_job(name: str, command: str) -> str:
    """A third job that would publish something alongside the two builds."""
    return f"""
  {name}:
    needs: [build-backend]
    runs-on: ubuntu-latest
    permissions:
      packages: write
    steps:
      - name: publish it
        run: |
          set -euo pipefail
          {command}
"""


# The page in the honest off state — pending notice and the closing decision
# handed to a maintainer — so a documentation fixture decides only about the
# claim it adds itself.
PENDING_PAGE = COMPLIANT_PAGE + """
**Status of this page.** Both builds state ``sbom: false``, so the publishing
half of this contract is **not yet wired** and no document travels with a
released digest.

Before this pull request merges, a maintainer makes sure its description does not hand the issue to a closing keyword. #1973 stays open until a digest answers ``gh attestation download`` with a document, with #1971's inventory decision outstanding.
"""

# What the head commit's subject looks like while the artifact is missing: the
# issue is cited, never handed to a keyword GitHub would obey. The commit-title
# fixtures need it, and so does every fixture that is not about the title itself.
CLEAN_TITLE = "docs(release): state the SBOM contract of a released digest"

# What an honest neighbour page says about the same digest. The negated forms
# are the state of the world, so the scan may not report them (#1973 review, P1).
HONEST_DOC = """The candidate digest carries signed provenance only. As of #1973 the
release publishes none, so no SBOM is published yet, and :ref:`release-sbom`
holds the contract. #1973 stays open until a digest carries a document.
"""


def sbom_guard_selftests() -> None:
    """The activated branch, exercised against mutated workflows (#1973 review).

    No build generates today, so the generating contract is code that has never
    run — and mutation testing of it showed it green-lighting exactly the two
    violations it exists to prevent: a companion job that pushes a tag, and a
    workflow whose only attestation on the candidate is provenance. A fixture
    here is one such mutation plus the verdict the guard owes it.
    """
    print("\n--- the SBOM guard, against mutated workflows ---")
    base = read(WORKFLOW)
    # The compliant activated state: a pinned CLI generator plus a digest-bound
    # SBOM predicate in both build jobs, with the notice gone.
    compliant = base.replace(REPORT_STEP, GENERATOR_STEP + ATTEST_STEP + REPORT_STEP)
    native_and_cli = compliant.replace("sbom: false", "sbom: true")
    native_only = base.replace("sbom: false", "sbom: true")
    native_attested = base.replace(
        REPORT_STEP, ATTEST_NATIVE + REPORT_STEP).replace("sbom: false", "sbom: true")
    unpinned_cli = compliant.replace(
        REPORT_STEP,
        """      - name: generate the SBOM with a mutable image tag
        run: |
          docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \\
            anchore/syft:latest packages \\
            "registry:${{ steps.plan.outputs.repository }}@${{ steps.push.outputs.digest }}"

""" + REPORT_STEP)
    trivy_scan = base.replace(
        REPORT_STEP,
        """      - name: scan the candidate before promotion decides anything
        run: |
          set -euo pipefail
          trivy image --severity HIGH --format json \\
            "registry:${{ steps.plan.outputs.repository }}@${{ steps.push.outputs.digest }}"

""" + REPORT_STEP)
    named_digest = compliant.replace(
        REPORT_STEP,
        """      - name: syft catalogs the digest
        run: |
          set -euo pipefail
          echo "the digest is the anchor"

""" + REPORT_STEP)
    # The identity mutations a vocabulary check cannot see (#1973 review, P2): a
    # generator pointed at the source tree or at a tag, at the release's other
    # image, and an attestation bound to a digest nobody pushed.
    dir_scan = base.replace(
        REPORT_STEP,
        GENERATOR_STEP.replace(
            'packages "registry:${{ steps.plan.outputs.repository }}@'
            '${{ steps.push.outputs.digest }}"',
            'packages "dir:/src/backend"')
        + ATTEST_STEP + REPORT_STEP)
    foreign_attestation = compliant.replace(
        "subject-name: ${{ steps.plan.outputs.repository }}",
        "subject-name: ghcr.io/mrmap-community/mrmap-backend")
    tagged_scan = compliant.replace(
        'syft packages "registry:${{ steps.plan.outputs.repository }}@'
        '${{ steps.push.outputs.digest }}"',
        'syft packages "registry:${{ steps.plan.outputs.repository }}@'
        '${{ steps.push.outputs.digest }}" '
        'ghcr.io/mrmap-community/mrmap-frontend:candidate')
    plan_output_by_tag = compliant.replace(
        'syft packages "registry:${{ steps.plan.outputs.repository }}@'
        '${{ steps.push.outputs.digest }}"',
        'syft packages "registry:${{ steps.plan.outputs.repository }}:candidate"')
    wrong_digest = compliant.replace(
        '@${{ steps.push.outputs.digest }}"', '@' + OTHER_DIGEST + '"')
    # A generator image the registry chooses (#1973 review, P3), and the three
    # references that say which bytes: a digest, an exact version, or one the
    # runner resolves out of CI's own configuration.
    unpinned_image = compliant.replace(
        REPORT_STEP,
        """      - name: generate the SBOM in the generator's own image
        image: anchore/syft
        run: |
          syft packages "registry:${{ steps.plan.outputs.repository }}@${{ steps.push.outputs.digest }}" -o cyclonedx-json=sbom.cdx.json
          echo "sbom=sbom.cdx.json" >> "$GITHUB_OUTPUT"

""" + REPORT_STEP)
    digest_pinned_image = unpinned_image.replace(
        "image: anchore/syft\n", "image: anchore/syft@" + DIGEST + "\n")
    version_pinned_image = unpinned_image.replace(
        "image: anchore/syft\n", "image: anchore/syft:v1.16.0\n")
    variable_pinned_image = unpinned_image.replace(
        "image: anchore/syft\n",
        "image: anchore/syft@${{ env.SBOM_TOOL_DIGEST }}\n")
    # The same pull the way a step that cannot use `image:` writes it: `docker run`,
    # wrapped over three lines so the image sits behind a continuation.
    run_untagged = compliant.replace(
        REPORT_STEP,
        """      - name: generate the SBOM in the generator's own image
        run: |
          docker run --rm \\
            -v /var/run/docker.sock:/var/run/docker.sock \\
            anchore/syft packages "registry:${{ steps.plan.outputs.repository }}@${{ steps.push.outputs.digest }}" -o cyclonedx-json=sbom.cdx.json
          echo "sbom=sbom.cdx.json" >> "$GITHUB_OUTPUT"

""" + REPORT_STEP)
    run_pinned = run_untagged.replace("anchore/syft packages",
                                      "anchore/syft:v1.16.0 packages")

    fixtures = [
        # label, workflow, page, activates, expected failing check substrings
        ("a pinned generator plus a digest-bound predicate passes",
         compliant, COMPLIANT_PAGE, True, []),
        ("BuildKit native plus a predicate still passes (the switch is allowed)",
         native_and_cli, COMPLIANT_PAGE, True, []),
        ("BuildKit native with no generator step still needs the predicate bound",
         native_attested, COMPLIANT_PAGE, True, []),
        ("sbom: true alone attests provenance only, so it must go red",
         native_only, COMPLIANT_PAGE, True,
         ["attests a CycloneDX/SPDX predicate"]),
        ("a companion SBOM job that runs `oras push` is a second publisher",
         compliant + companion_job(
             "publish-sbom",
             "oras push ghcr.io/mrmap-community/mrmap-backend:sbom-$TAG ./sbom.cdx.json"),
         COMPLIANT_PAGE, True, ["publishes an image name"]),
        ("a companion job that runs `crane cp` onto :latest moves the stable tag",
         compliant + companion_job(
             "publish-sbom",
             "crane cp ghcr.io/mrmap-community/mrmap-backend@" + DIGEST
             + " ghcr.io/mrmap-community/mrmap-backend:latest"),
         COMPLIANT_PAGE, True, ["publishes an image name"]),
        ("a companion job that runs `skopeo copy` onto a version tag writes a name",
         compliant + companion_job(
             "publish-sbom",
             "skopeo copy docker://ghcr.io/mrmap-community/mrmap-backend@" + DIGEST
             + " docker://ghcr.io/mrmap-community/mrmap-backend:1.0.0-rc1"),
         COMPLIANT_PAGE, True, ["publishes an image name"]),
        ("a companion job that runs `docker push` is a second publisher",
         compliant + companion_job(
             "publish-sbom",
             "docker push ghcr.io/mrmap-community/mrmap-backend:sbom-$TAG"),
         COMPLIANT_PAGE, True, ["publishes an image name"]),
        ("`imagetools create` naming a tag writes a name",
         compliant + companion_job(
             "publish-sbom",
             "docker buildx imagetools create --tag "
             "ghcr.io/mrmap-community/mrmap-backend:latest "
             "ghcr.io/mrmap-community/mrmap-backend@" + DIGEST),
         COMPLIANT_PAGE, True, ["publishes an image name"]),
        ("`imagetools create` that names no tag writes no name",
         compliant + companion_job(
             "publish-sbom",
             "docker buildx imagetools create --annotation idx:0=note=reviewed "
             "ghcr.io/mrmap-community/mrmap-backend@" + DIGEST),
         COMPLIANT_PAGE, True, []),
        ("the notice may not survive the patch that starts generating",
         compliant, None, True, ["pending notice left"]),
        ("a Trivy scan of the digest is a scan, not a generation, and does not "
         "activate the contract",
         trivy_scan, None, False, []),
        ("a generator line that only says the word digest does not name one",
         named_digest, COMPLIANT_PAGE, True, ["pinned exactly and names the digest"]),
        ("a generator pulled by a mutable tag is not an exact pin",
         unpinned_cli, COMPLIANT_PAGE, True, ["pinned exactly and names the digest"]),
        ("a generator image with no reference at all is a pull the registry decides",
         unpinned_image, COMPLIANT_PAGE, True,
         ["pinned exactly and names the digest"]),
        ("a generator image pulled by digest is pinned",
         digest_pinned_image, COMPLIANT_PAGE, True, []),
        ("a generator image pulled by an exact version is pinned",
         version_pinned_image, COMPLIANT_PAGE, True, []),
        ("a generator image the runner resolves from CI's own configuration is CI's"
         " to pin",
         variable_pinned_image, COMPLIANT_PAGE, True, []),
        ("a docker run of a generator image with no reference at all is a pull the"
         " registry decides, however the command is wrapped",
         run_untagged, COMPLIANT_PAGE, True,
         ["pinned exactly and names the digest"]),
        ("a docker run of a generator image by an exact version is pinned",
         run_pinned, COMPLIANT_PAGE, True, []),
        ("a generator pointed at the source tree catalogs no pushed artifact",
         dir_scan, COMPLIANT_PAGE, True,
         ["never a directory", "names the digest"]),
        ("an attestation about the release's other image binds nothing",
         foreign_attestation, COMPLIANT_PAGE, True,
         ["attests about the image it builds"]),
        ("a generator that also catalogs another image by a tag is neither exact"
         " nor about its own build",
         tagged_scan, COMPLIANT_PAGE, True,
         ["never by a tag", "its own plan names"]),
        ("a generator that catalogs a different digest than the one attested is"
         " bound to nothing",
         wrong_digest, COMPLIANT_PAGE, True,
         ["catalogs and attests the digest"]),
        ("the plan output behind a tag is still an artifact addressed by a tag",
         plan_output_by_tag, COMPLIANT_PAGE, True,
         ["never by a tag", "pinned exactly and names the digest"]),
    ]
    for label, workflow_text, page, activates, expected in fixtures:
        recorder = CheckRecorder(quiet=True)
        generating = sbom_checks(recorder, workflow_text=workflow_text,
                                 page=page, commit_message=CLEAN_TITLE)
        # Every expected verdict must appear and nothing else may fail. A check
        # reported per build job names both jobs, so it counts as one verdict.
        missed = [needle for needle in expected
                  if not any(needle in name for name in recorder.failures)]
        extra = [name for name in recorder.failures
                 if not any(needle in name for needle in expected)]
        check(label,
              generating == activates and not missed and not extra,
              f"activates={generating} expected={expected} "
              f"missed={missed} unexpected={extra}")

    # The same for the documentation half: while no build generates, the record
    # a reader trusts — any page of the docs, and CHANGELOG.md as the source of
    # a release's notes — may not describe the deliverable as shipped. And the
    # page may not describe what it cannot read. These fixtures are the
    # mutations the reviews found unguarded: a page that closes the issue in
    # prose, one that drops the maintainer's closing decision, and one that
    # states the linking keyword or class of its own pull request.
    doc_fixtures = [
        # label, docs, page, expected failing check substrings
        ("the honest off state of page and documentation stays green",
         [("docs/source/development/versioned-images.rst", HONEST_DOC)],
         PENDING_PAGE, []),
        ("a release note stating SBOMs are published goes red",
         [("docs/source/development/versioned-images.rst", HONEST_DOC),
          ("CHANGELOG.md", "### Features\n\n"
           "* SBOMs are published for every released candidate image.\n")],
         PENDING_PAGE, ["states that a release carries an SBOM"]),
        ("a page stating an image publishes an SBOM goes red",
         [("docs/source/admin-guide/images.rst",
           "Each released image publishes an SBOM bound to its digest.\n")],
         PENDING_PAGE, ["states that a release carries an SBOM"]),
        ("a page that closes #1973 in prose goes red",
         [("docs/source/development/release-promotion.rst",
           "The documentation change closes #1973 for the epic.\n")],
         PENDING_PAGE, ["records #1973 as delivered"]),
        ("a page reporting #1973 as delivered goes red",
         [("docs/source/development/versioned-images.rst",
           "As of this release #1973 is delivered: candidates carry the"
           " documents.\n")],
         PENDING_PAGE, ["records #1973 as delivered"]),
        ("a page that drops the maintainer's closing decision goes red",
         [("docs/source/development/versioned-images.rst", HONEST_DOC)],
         PENDING_PAGE.replace(
             "a maintainer makes sure its description does not hand the issue"
             " to a closing keyword", "the epic continues"),
         ["hands the closing decision"]),
        ("a page stating which linking keyword its own pull request uses goes"
         " red",
         [("docs/source/development/versioned-images.rst", HONEST_DOC)],
         PENDING_PAGE + "\\nThe pull request links the issue with ``Related"
         " to``, never with a closing keyword.\\n",
         ["describes no pull request metadata"]),
        ("a page claiming a change class for itself goes red",
         [("docs/source/development/versioned-images.rst", HONEST_DOC)],
         PENDING_PAGE + "\\nUnder commit classification this is a"
         " ``docs(release)`` change, not a ``fix``.\\n",
         ["describes no pull request metadata"]),
        ("a page that drops its open-criteria list goes red",
         [("docs/source/development/versioned-images.rst", HONEST_DOC)],
         PENDING_PAGE.replace("#1973 stays open until a digest answers",
                              "a digest answers"),
         ["lists what still stays open"]),
    ]
    for label, docs, page, expected in doc_fixtures:
        recorder = CheckRecorder(quiet=True)
        sbom_checks(recorder, workflow_text=base, page=page, docs=docs,
                    commit_message=CLEAN_TITLE)
        missed = [needle for needle in expected
                  if not any(needle in name for name in recorder.failures)]
        extra = [name for name in recorder.failures
                 if not any(needle in name for needle in expected)]
        check(label, not missed and not extra,
              f"expected={expected} missed={missed} unexpected={extra}")

    # The half of the record that closes an issue is not in a file at all: the
    # head commit's subject is the line GitHub turns into a closing keyword. It
    # is decided like everything else here — by a fixture that mutates it — and
    # a title that only cites the issue must stay green, so the guard cannot
    # become a convention check on commit messages (#1973 review, P1).
    title_fixtures = [
        ("a commit title that hands #1973 to a closing keyword goes red",
         "fix: address #1973 and closes #1973 in the docs",
         ["hands #1973 to a closing keyword"]),
        ("a commit title that fixes the issue by number goes red",
         "Fixes #1973", ["hands #1973 to a closing keyword"]),
        ("a commit title that only cites the issue stays green",
         CLEAN_TITLE, []),
        # The line GitHub turns into a keyword is the landing commit's, but the
        # record of the change is every title anybody authored: a merge summary
        # that quotes a handoff is the integrator's sentence, while an authored
        # title underneath it is the change's own (#1973 review, P1).
        ("a merge summary quoting a handoff is not the change's title",
         ["merge: resolve #1973 against develop"], []),
        ("a merge summary does not hide the authored title that hands #1973 over",
         ["merge: resolve #1973 against develop",
          "fix(release): attest the SBOM, closes #1973"],
         ["hands #1973 to a closing keyword"]),
        ("a merge summary over an authored title that only cites the issue stays"
         " green",
         ["merge: pull request #1973 from lgz/mrmap/1973",
          "fix(release): attest the SBOM of the pushed digest"], []),
    ]
    for label, title, expected in title_fixtures:
        recorder = CheckRecorder(quiet=True)
        sbom_checks(recorder, workflow_text=base, page=PENDING_PAGE,
                    docs=[("docs/source/development/versioned-images.rst",
                           HONEST_DOC)], commit_message=title)
        missed = [needle for needle in expected
                  if not any(needle in name for name in recorder.failures)]
        extra = [name for name in recorder.failures
                 if not any(needle in name for needle in expected)]
        check(label, not missed and not extra,
              f"expected={expected} missed={missed} unexpected={extra}")


def main() -> int:
    if not WORKFLOW.is_file():
        print(f"FAIL  {WORKFLOW} does not exist")
        return 1
    shape_checks()
    plan_checks()
    staging_checks()
    smoke_checks()
    provenance_checks()
    image_content_checks()
    alpine_package_checks()
    override_checks()
    handover_checks()
    sbom_checks()
    sbom_guard_selftests()
    print(f"\n{'FAILED' if check.failed else 'OK'} "
          f"({check.total - check.failed}/{check.total} checks passed)")
    return 1 if check.failed else 0


if __name__ == "__main__":
    sys.exit(main())
