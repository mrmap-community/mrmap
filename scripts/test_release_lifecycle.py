#!/usr/bin/env python3
"""Offline checks for scripts/release_lifecycle.json (issue #1585, epic #1577).

The JSON file is the machine-readable description of the release lifecycle:
the documentation automation (#1604) generates the operator prose from it and
the interface tests (#1586) consume it. A generated page is only as honest as
its source, so this suite binds every fact in the file to the committed
reality it names - the workflows, the scripts, the Sphinx configuration, the
runbook page - and fails the moment description and tooling drift apart.

Runs without docker, without network and without a GitHub token: every check
reads repository files, one parses the tag-selection regex out of
docs/source/conf.py and exercises it against sample refs, and the branch model
is bound to .github/workflows/branch-policy.yml - the committed enforcer that
holds it - rather than to remote-tracking refs a checkout need not carry.

Run from the repository root: `python3 scripts/test_release_lifecycle.py`.
Exit 0 when every check passes, 1 with the failed ones listed.
"""

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIFECYCLE_PATH = ROOT / "scripts" / "release_lifecycle.json"
CONF = ROOT / "docs" / "source" / "conf.py"
PROMOTION_WORKFLOW = ROOT / ".github" / "workflows" / "release-promotion.yml"

failures = []


def check(name, ok, detail=""):
    if not ok:
        failures.append(f"{name}: {detail}")
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}" + (f"  - {detail}" if detail and not ok else ""))


def code(path):
    """A workflow's text with whole-line comments out.

    These workflows document the commands they forbid ("never `imagetools create`
    here"), so a check that something is ABSENT must read the code and not the
    prose, or the file that explains the rule best fails it.
    """
    return "\n".join(l for l in read(path).splitlines()
                      if not l.lstrip().startswith("#"))


def read(path):
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        return f"<unreadable: {exc}>"


def doc_labels():
    labels = set()
    for rst in (ROOT / "docs" / "source").rglob("*.rst"):
        labels.update(re.findall(r"^\.\. _([\w-]+):\s*$", read(rst), re.MULTILINE))
    return labels


def main():
    print("release_lifecycle.json holds against the committed tooling")
    raw = read(LIFECYCLE_PATH)
    try:
        life = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"FAIL  the lifecycle file parses - {exc}")
        return 1
    check("the lifecycle file parses", True)

    # --- the canonical version -------------------------------------------------
    version_file = ROOT / life["version_file"]
    version = read(version_file).strip()
    check("VERSION exists and matches version_pattern",
          version_file.is_file() and re.match(life["version_pattern"], version),
          f"VERSION={version!r} pattern={life['version_pattern']}")

    # --- every named file and tool exists --------------------------------------
    named = set()
    for phase in life["phases"]:
        for token in re.findall(r"[\w./-]+\.(?:yml|py|md|json|rst)", phase["evidence"]):
            named.add(token)
        # a phase that names the files its mechanism lives in must not name a
        # file that has since been removed
        for token in re.findall(r"[\w./-]+\.(?:py|json)", phase.get("mechanism", "")):
            named.add(token)
    named.add(life["operator_runbook"]["page"])
    # Every channel names the workflow that publishes it, so the file the
    # lifecycle points an operator at has to exist. The stable channel used to
    # name a publisher TOOL here; #1799 replaced that tool with a workflow, and
    # naming `published_by` for both channels is what keeps the pointer honest
    # if one of the two files is ever renamed away.
    for channel in life["channels"].values():
        named.add(channel["images"]["published_by"])
    for rel in sorted(named):
        check(f"named file exists: {rel}", (ROOT / rel).is_file())

    # --- the suites run on a plain checkout, so they may import nothing else ----
    #
    # check_repo_tooling.sh runs scripts/test_*.py on a runner with no virtualenv
    # of its own. That is stated in the script's header but enforced nowhere, so
    # a suite that reaches for a third-party import goes red there while passing
    # locally: the promotion suites once read their workflow with `import yaml`,
    # which is no stdlib dependency and absent from the runner - one failed shut,
    # the other skipped every check and still reported "OK (0/0 checks passed)".
    # PyYAML was the specific trap; the rule is written for the next one.
    stdlib = set(sys.stdlib_module_names) | {p.stem for p in (ROOT / "scripts").glob("*.py")}
    offenders = []
    for suite in sorted((ROOT / "scripts").glob("test_*.py")):
        # Top level only. An import inside a function can guard itself - the xml
        # canary probes lxml behind try/except ImportError and says so out loud -
        # and that is the right convention. A top-level one cannot, and is what
        # raises before a single check runs.
        tree = ast.parse(suite.read_text(encoding="utf-8"), filename=str(suite))
        for node in tree.body:
            if isinstance(node, ast.Import):
                roots = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                roots = [node.module.split(".")[0]]
            else:
                continue
            offenders += [f"{suite.name}: {r}" for r in roots if r not in stdlib]
    check("every scripts/ suite imports stdlib and scripts/ only",
          not offenders, str(offenders))

    # --- the promotion workflow is what the phases claim -----------------------
    wf = read(PROMOTION_WORKFLOW)
    promote = next(p for p in life["phases"] if p["id"] == "promote")
    check("the dispatch runs behind the declared environment",
          re.search(rf"environment: {re.escape(promote['environment'])}\b", wf),
          promote["environment"])
    # The lifecycle names the mechanism rather than a mode list: there is no tool
    # to dispatch any more, so the workflow's own job graph is what has to hold.
    check("the promotion is one dispatch of jobs wired through needs, not a mode per step",
          "workflow_dispatch:" in wf and "needs: verify" in wf
          and "release_promotion.py" not in wf,
          "no needs edge, or the workflow calls a promotion tool again")
    # The publish input keeps publication off until #1799/#1800 wire their jobs in
    # front of it, so its default - not a description that claims it - is what the
    # lifecycle's "publishing" note depends on.
    publish_input = re.search(r"^      publish:\n(?:^        .*\n)+", wf, re.MULTILINE)
    check("the promotion writes with gh and git, and nothing is published by default",
          "gh release create" in wf and "git tag" in wf
          and bool(publish_input) and "default: false" in publish_input.group(0),
          (publish_input.group(0)[-80:] if publish_input else "no publish input"))
    check("the phase's declared mechanism names the files that actually decide it",
          all(token in wf or (ROOT / token).exists()
              for token in re.findall(r"[\w./-]+\.(?:py|json)", promote["mechanism"])),
          promote["mechanism"])

    # --- the image build is by digest, in the workflow, with no tool in between -
    #
    # #1799 replaced the repository's own registry client with the official
    # Docker actions. What has to hold is therefore the wiring inside the
    # workflow text, and scripts/test_release_images.py is the suite that runs
    # those steps; this check only pins that the lifecycle's claim about WHO
    # publishes is still the file CI runs, and that no publisher tool crept back.
    build = next(p for p in life["phases"] if p["id"] == "build-and-gate")
    build_wf = read(ROOT / ".github" / "workflows" / "release-images.yml")
    stable_images = life["channels"]["stable"]["images"]
    check("the build phase points at the workflow that actually builds",
          build["evidence"] == stable_images["published_by"]
          and (ROOT / stable_images["published_by"]).is_file(),
          build["evidence"])
    # #1800 review: the lifecycle must say WHO names a release, and only one file
    # may be able to. If the build ever regained a version-tag job the two keys
    # would still each name a real file, so the check reads the writing side of
    # both workflows rather than trusting the pointer: the promotion is the only
    # place a stable ref is written.
    version_writer = stable_images["version_tags_published_by"]
    check("the lifecycle names the promotion as the writer of the version tags",
          version_writer == ".github/workflows/release-promotion.yml"
          and (ROOT / version_writer).is_file()
          and "docker buildx imagetools create"
          in read(ROOT / version_writer)
          and "docker buildx imagetools create"
          not in code(ROOT / stable_images["published_by"]),
          version_writer)
    check("and the build workflow holds no protected environment of its own",
          "environment:" not in code(ROOT / stable_images["published_by"]),
          "a build behind an approval could name a release before the gates ran")
    check("the images are published by the official Docker actions and nothing else",
          all(action in build_wf for action in
              ("docker/setup-buildx-action@", "docker/metadata-action@",
               "docker/build-push-action@", "docker/login-action@")),
          "a build step no longer uses an official Docker action")
    check("no repository-side registry client exists again",
          not (ROOT / "scripts" / "image_release.py").exists()
          and "image_release" not in build_wf,
          "scripts/image_release.py is back, or the workflow calls it")

    # --- the documentation version selection lives in conf.py ------------------
    docs_sel = life["channels"]["stable"]["documentation_versions"]
    conf = read(CONF)
    conf_tags = re.search(r"^smv_tag_whitelist = r'([^']*)'", conf, re.MULTILINE)
    conf_branches = re.search(r"^smv_branch_whitelist = r'([^']*)'", conf, re.MULTILINE)
    check("conf.py smv_tag_whitelist equals the described one",
          conf_tags and conf_tags.group(1) == docs_sel["tag_whitelist"],
          f"conf={conf_tags and conf_tags.group(1)!r}")
    check("conf.py smv_branch_whitelist equals the described one",
          conf_branches and conf_branches.group(1) == docs_sel["branch_whitelist"],
          conf_branches and conf_branches.group(1))

    tag_re = re.compile(docs_sel["tag_whitelist"])
    for ref, documented in [
        ("v0.2", True),        # historical two-component names stay documented
        ("v0.2.0", True),     # what promotion tags today
        ("v10.20.30", True),
        ("v0.2.0-rc.1", False),  # prereleases have no published documentation
        ("latest", False),
        ("develop", False),
        ("v0.2.0.1", False),
    ]:
        check(f"documentation selection on {ref} is {'included' if documented else 'excluded'}",
              bool(tag_re.match(ref)) == documented)

    rel_re = re.compile(life["tag_pattern"])
    check("every release tag pattern match is also documented",
          all(tag_re.match(t) for t in ("v0.2.0", "v1.2.3", "v10.0.1")))
    check("the historical two-component name is the deliberate wider exception",
          tag_re.match("v0.2") and not rel_re.match("v0.2"))

    # --- phases -----------------------------------------------------------------
    allowed_actors = {"contributor", "human", "ci"}
    labels = doc_labels()
    check("phases cover the six documented lifecycle stages",
          [p["id"] for p in life["phases"]] ==
          ["pre-release", "cut", "build-and-gate", "promote",
           "verify-on-master", "post-release"],
          str([p["id"] for p in life["phases"]]))
    for phase in life["phases"]:
        check(f"phase {phase['id']} has a permitted actor",
              phase["actor"] in allowed_actors, phase["actor"])
        if "docs" in phase:
            check(f"phase {phase['id']} links a label that exists",
                  phase["docs"] in labels, phase["docs"])
    humans = {p["id"] for p in life["phases"] if p["actor"] == "human"}
    check("humans hold the cut, the promotion dispatch and the post-release",
          {"cut", "promote", "post-release"} == humans, str(sorted(humans)))

    # --- the runbook page is the documented one ----------------------------------
    book = life["operator_runbook"]
    book_text = read(ROOT / book["page"])
    check("the runbook carries its declared label",
          f".. _{book['label']}:" in book_text, book["label"])
    for section in book["sections"]:
        check(f"runbook section exists: {section}",
              re.search(rf"^{re.escape(section)}\n=+\n", book_text, re.MULTILINE))

    # --- constraints hold against the platform state ------------------------------
    check("release-please owns the changelog (config and manifest committed)",
          (ROOT / "release-please-config.json").is_file()
          and (ROOT / ".release-please-manifest.json").is_file())
    # The branch model is not held by whoever happens to have fetched which ref -
    # a PR merge-checkout on CI sees only the merge commit, no origin/develop. It is
    # held by branch-policy.yml, which refuses every PR but develop's onto master.
    # Binding the described channels to that committed enforcer is what survives any
    # checkout; binding them to a local ref would only pass on a full clone.
    policy = read(ROOT / ".github" / "workflows" / "branch-policy.yml")
    policy_enforces = ('HEAD_BRANCH" != "develop"' in policy
                       and re.search(r"pull_request:\s*\n\s*branches:\s*\n\s*-\s*master", policy)
                       and "Only develop may target master" in policy)
    check("branch-policy.yml enforces develop->master as the model",
          policy_enforces)
    check("the described channel branches are the ones the policy enforces",
          life["channels"]["development"]["branch"] == "develop"
          and life["channels"]["stable"]["branch"] == "master",
          f"json={life['channels']['development']['branch']}/"
          f"{life['channels']['stable']['branch']}")

    print(f"\n{len(failures)} failed of the checks above" if failures
          else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
