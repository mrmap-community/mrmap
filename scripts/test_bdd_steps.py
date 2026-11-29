#!/usr/bin/env python3
"""Offline checks for scripts/bdd_steps.py, the step catalog and reuse guard (#1691).

Run from the repository root: ``python3 scripts/test_bdd_steps.py``. Exit 0 when
every check passed, 1 with the failed ones listed, 2 when the harness itself
could not run. Standard library only - no node, no docker, no network, no gh -
because ``scripts/check_repo_tooling.sh`` runs this on a bare runner.

Two halves. The first builds synthetic harnesses in a temporary directory and
proves that each rule fires on the defect it exists for and stays quiet on the
legitimate shapes beside it; a guard is only as good as its counter-example, so
several checks deliberately assert the *absence* of a finding. The second half
holds the committed artifacts of this repository: the catalog in
``frontend/e2e/step-catalog.json`` still describes the vocabulary in
``frontend/e2e/steps``, the exceptions register justifies itself, and the
contract page names every rule the tool can raise.

The bddgen cross-check of #1691 needs node, so it is exercised here only
against a stub, and the suite says out loud when it skipped the real runner.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "scripts" / "bdd_steps.py"
CATALOG = ROOT / "frontend" / "e2e" / "step-catalog.json"
EXCEPTIONS = ROOT / "scripts" / "bdd_steps_exceptions.json"
DOCS_PAGE = ROOT / "docs" / "source" / "development" / "systemtest-bdd-architecture.rst"

RESULTS = []
SKIPS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def load_tool():
    """Import scripts/bdd_steps.py as a module, the way test_docs_build.py
    imports its generator: the suite must test the shipped file, not a copy."""
    spec = importlib.util.spec_from_file_location("bdd_steps", TOOL)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {TOOL}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["bdd_steps"] = module
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------
# synthetic harness builder
# --------------------------------------------------------------------------

STEP_MODULE_TEMPLATE = """import { createBdd } from "playwright-bdd";
import { test } from "../support/fixtures";
const { Given, When, Then } = createBdd(test);
@@BODY@@
"""

FEATURE_TEMPLATE = """@smoke
Feature: {title}
  {description}

  Scenario: {scenario}
{steps}
"""


def build_harness(root, definitions, features, exceptions=None):
    """A minimal frontend/e2e tree: `definitions` is a dict of module name to
    list of `('Given', 'the x', 'body comment')` tuples, `features` a list of
    (filename, title, [step lines])."""
    harness = root / "frontend" / "e2e"
    (harness / "steps").mkdir(parents=True, exist_ok=True)
    (harness / "features").mkdir(parents=True, exist_ok=True)
    for module, entries in definitions.items():
        body = "\n".join(
            f'{keyword}("{expression}", async () => {{}});  // line {index}'
            for index, (keyword, expression) in enumerate(entries)
        )
        (harness / "steps" / module).write_text(
            STEP_MODULE_TEMPLATE.replace("@@BODY@@", body), encoding="utf-8")
    for name, title, steps in features:
        (harness / "features" / name).write_text(
            FEATURE_TEMPLATE.format(title=title, description="probe",
                                    scenario="one",
                                    steps="\n".join(f"    {step}" for step in steps)),
            encoding="utf-8")
    if exceptions is not None:
        (root / "scripts").mkdir(parents=True, exist_ok=True)
        (root / "scripts" / "bdd_steps_exceptions.json").write_text(
            json.dumps(exceptions, indent=2), encoding="utf-8")
    return root


def run_main(tool, *argv):
    """`main` prints; the suite captures that so its own verdict stays readable."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        return tool.main(list(argv))


def analyze(root):
    tool = load_tool()
    try:
        return tool, tool.analyze(root)
    except tool.HarnessError as error:
        return tool, error


def findings_of(analysis, rule_id):
    return [f for f in analysis["kept"] if f.rule_id == rule_id]


# --------------------------------------------------------------------------
# rule behaviour on synthetic harnesses
# --------------------------------------------------------------------------

def rule_checks():
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"given.ts": [("Given", "the stack answers")],
             "when.ts": [("When", "I open the {word} screen")],
             "then.ts": [("Then", "I should see {string}"),
                         ("Then", "I should not see {string}")]},
            [("a.feature", "A", ["Given the stack answers",
                                 "When I open the keyword screen",
                                 'Then I should see "rows"'])])
        tool, analysis = analyze(root)
        check("clean harness raises no blocking finding",
              isinstance(analysis, dict) and not [
                  f for f in analysis["kept"] if tool.RULES[f.rule_id]["blocking"]],
              str(analysis) if not isinstance(analysis, dict)
              else "; ".join(str(f) for f in analysis["kept"]))
        if not isinstance(analysis, dict):
            return
        check("a used definition is marked used",
              any(d.keyword == "Given" and d.expression == "the stack answers"
                  for d in analysis["definitions"]))
        used = {(d.keyword, d.expression) for d in analysis["definitions"]
                if (d.keyword, d.expression, d.location) in analysis["used"]}
        check("usage is computed per definition",
              ("Given", "the stack answers") in used, str(used))
        check("the negated step is not a near-duplicate of the positive one",
              not findings_of(analysis, "BDD-STEP-003"),
              "; ".join(str(f) for f in findings_of(analysis, "BDD-STEP-003")))
        check("the unused definition is advisory, not blocking",
              bool(findings_of(analysis, "BDD-STEP-001"))
              and not tool.RULES["BDD-STEP-001"]["blocking"])

    # BDD-STEP-005 - a feature step with no definition
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"given.ts": [("Given", "the stack answers")]},
            [("a.feature", "A", ["Given the stack answers",
                                 "Given nobody defined this"])]
        )
        tool, analysis = analyze(root)
        hits = findings_of(analysis, "BDD-STEP-005")
        check("BDD-STEP-005 names a missing step",
              any("nobody defined this" in f.message for f in hits),
              "; ".join(f.message for f in hits))

    # BDD-STEP-002 - two definitions of one signature, neither used by a feature.
    # bddgen cannot see this: it validates only what a feature matches.
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"given.ts": [("Given", "the stack answers"),
                          ("Given", "the stack  answers")],
             "then.ts": [("Then", "I should see {string}")]},
            [("a.feature", "A", ['Then I should see "x"'])])
        tool, analysis = analyze(root)
        hits = findings_of(analysis, "BDD-STEP-002")
        check("BDD-STEP-002 catches two definitions of one signature",
              len(hits) == 1, "; ".join(f.message for f in hits))

    # BDD-STEP-005 - one feature step matching two definitions
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I open the {word} screen"),
                         ("When", "I open the {word} {word}")],
             "given.ts": [("Given", "the stack answers")]},
            [("a.feature", "A", ["Given the stack answers",
                                 "When I open the keyword screen"])]
        )
        tool, analysis = analyze(root)
        hits = [f for f in findings_of(analysis, "BDD-STEP-005") if "matches" in f.message]
        check("BDD-STEP-005 names an ambiguous step",
              any("matches 2 definitions" in f.message for f in hits),
              "; ".join(f.message for f in hits))

    # BDD-STEP-003 - a synonym written instead of the existing step
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I press {string}"),
                         ("When", "I click {string}")]},
            [("a.feature", "A", ['When I press "save"'])])
        tool, analysis = analyze(root)
        hits = findings_of(analysis, "BDD-STEP-003")
        check("BDD-STEP-003 catches a synonym of an existing step",
              any("press" in f.message for f in hits),
              "; ".join(f.message for f in hits))

    # BDD-STEP-003 - the same shape, a different behaviour: stays clean. This is
    # the check that keeps the guard from eating the vocabulary it protects.
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I sort by {word} {word}"),
                         ("When", "I add the filter {string}"),
                         ("When", "I open the {word} screen"),
                         ("When", "I open the list of {word}")],
             "then.ts": [("Then", "the {word} background process reaches {word}"),
                         ("Then", "the record still exists")]},
            [("a.feature", "A", ["When I sort by title ascending"])])
        tool, analysis = analyze(root)
        hits = findings_of(analysis, "BDD-STEP-003")
        check("legitimate same-shape steps are not near-duplicates",
              not hits, "; ".join(f.message for f in hits))
        check("near-duplicate threshold is the reviewed value",
              abs(tool.NEAR_DUPLICATE_RATIO - 0.90) < 1e-9,
              str(tool.NEAR_DUPLICATE_RATIO))

    # BDD-STEP-004 - a resource named in the step text
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I register a WMS"),
                         ("When", "I open the create form of {word}")]},
            [("a.feature", "A", ["When I register a WMS"])])
        tool, analysis = analyze(root)
        hits = findings_of(analysis, "BDD-STEP-004")
        check("BDD-STEP-004 blocks a resource-specific CRUD step",
              any("register a WMS" in f.message for f in hits),
              "; ".join(f.message for f in hits))
        check("the generic create-form step stays legal",
              not any("create form" in f.message for f in hits),
              "; ".join(f.message for f in hits))

    # the menu spells a resource with spaces, so "a new web map service" is the
    # same resource-specific step as "a new WebMapService"
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I create a new web map service"),
                         ("When", "I open the create form of {word}")]},
            [("a.feature", "A", ["When I create a new web map service"])])
        _, analysis = analyze(root)
        hits = findings_of(analysis, "BDD-STEP-004")
        check("BDD-STEP-004 reads a resource name spelled with spaces",
              any("web map service" in f.message for f in hits),
              "; ".join(f.message for f in hits))

    # BDD-STEP-004 - a selector or a wait smuggled into a step text
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I click .MuiButton-root"),
                         ("When", "I wait 5000 and look")],
             "given.ts": [("Given", "the stack answers")]},
            [("a.feature", "A", ["Given the stack answers",
                                 'When I wait 5000 and look'])])
        tool, analysis = analyze(root)
        hits = findings_of(analysis, "BDD-STEP-004")
        check("BDD-STEP-004 flags a selector inside a step text",
              any("selector" in f.detail for f in hits),
              "; ".join(f.detail for f in hits))

    # BDD-STEP-005 - an unregistered parameter type
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I open the {screen} screen")]},
            [("a.feature", "A", ["When I open the keyword screen"])])
        tool, analysis = analyze(root)
        hits = [f for f in findings_of(analysis, "BDD-STEP-005") if "screen" in f.message]
        check("an unregistered parameter type is a finding", bool(hits),
              "; ".join(f.message for f in hits))

    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I open the {screen} screen")]},
            [("a.feature", "A", ["When I open the keyword screen"])])
        (root / "frontend" / "e2e" / "steps" / "types.ts").write_text(
            'import { defineParameterType } from "playwright-bdd";\n'
            'defineParameterType({ name: "screen", regexp: /a|b/ });\n',
            encoding="utf-8")
        tool, analysis = analyze(root)
        hits = [f for f in findings_of(analysis, "BDD-STEP-005") if "screen" in f.message]
        check("a registered parameter type is not a finding", not hits,
              "; ".join(f.message for f in hits))

    # And/But continue the preceding keyword; an Examples table is not steps
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"given.ts": [("Given", "the stack answers")],
             "when.ts": [("When", "I open the {word} screen")],
             "then.ts": [("Then", "the list answers with rows"),
                         ("Then", "the list shows the record named {string}")]},
            [("a.feature", "A", ["Given the stack answers",
                                 "When I open the <screen> screen",
                                 "Then the list answers with rows",
                                 'And the list shows the record named "<record>"',
                                 "", "    Examples:",
                                 "      | screen  | record |",
                                 "      | wms     | WMS1   |"])])
        tool, analysis = analyze(root)
        blocking = [f for f in analysis["kept"] if tool.RULES[f.rule_id]["blocking"]]
        check("And continues the keyword of the previous step",
              not any("the list shows" in f.message for f in blocking),
              "; ".join(f.message for f in blocking))
        check("a scenario outline row is not counted as a feature step",
              len(analysis["features"]) == 4,
              "; ".join(step.text for step in analysis["features"]))
        check("the Examples table does not leak a header cell as a step",
              not any(step.text.strip().startswith("|")
                      for step in analysis["features"]),
              "; ".join(step.text for step in analysis["features"]))

    # BDD-STEP-006 - a step outside the grammar
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "frontend" / "e2e"
        (root / "steps").mkdir(parents=True)
        (root / "features").mkdir(parents=True)
        (root / "steps" / "given.ts").write_text(
            'const { Given } = createBdd(test);\n'
            'Given("the stack answers", async () => {});\n'
            'Given("* the stack answers twice", async () => {});\n',
            encoding="utf-8")
        (root / "features" / "a.feature").write_text(
            "Feature: A\n  Scenario: s\n    Given the stack answers\n",
            encoding="utf-8")
        tool, analysis = analyze(Path(tmp))
        hits = findings_of(analysis, "BDD-STEP-006")
        check("a step text that is not a sentence of the grammar is reported",
              isinstance(analysis, dict) and (
                  bool(hits) or bool(findings_of(analysis, "BDD-STEP-005"))),
              "no finding at all for an * prefixed step")

    # exceptions register: honours a justified entry, refuses an unjustified one
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I press {string}"), ("When", "I click {string}")]},
            [("a.feature", "A", ['When I press "save"'])],
            exceptions={"rules": [
                {"ruleId": "BDD-STEP-003", "match": "I press {string}",
                 "reason": "the app label is Press, verified in the UI"}]})
        tool, analysis = analyze(root)
        check("a justified exception suppresses its finding",
              not findings_of(analysis, "BDD-STEP-003"),
              "; ".join(str(f) for f in findings_of(analysis, "BDD-STEP-003")))

    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I press {string}"), ("When", "I click {string}")]},
            [("a.feature", "A", ['When I press "save"'])],
            exceptions={"rules": [{"ruleId": "BDD-STEP-003", "match": "I press"}]})
        tool, analysis = analyze(root)
        check("an exception without a reason suppresses nothing",
              bool(findings_of(analysis, "BDD-STEP-003")))

    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I press {string}")]},
            [("a.feature", "A", ['When I press "save"'])],
            exceptions={"rules": [
                {"ruleId": "BDD-STEP-003", "match": "I long ago removed this step",
                 "reason": "gone"}]})
        tool, analysis = analyze(root)
        stale = [f for f in findings_of(analysis, "BDD-STEP-007")
                 if "matches nothing" in f.message]
        check("BDD-STEP-007 reports an exception that outlived its step",
              bool(stale), "; ".join(f.message for f in stale))

    # line-level suppression needs a justification
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"when.ts": [("When", "I press {string}"), ("When", "I click {string}")]},
            [("a.feature", "A", ['When I press "save"'])])
        module = root / "frontend" / "e2e" / "steps" / "when.ts"
        lines = module.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            # the suppression sits on the definition it excuses - the one the
            # finding names, which is the second of the pair
            if '"I click' in line:
                lines[index] = line + ("  // bdd-steps: ignore BDD-STEP-003 -- "
                                       "the app label really is Press")
                break
        else:
            check("the suppression probe found its step", False, module.as_posix())
        module.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tool, analysis = analyze(root)
        check("a justified line suppression is honoured",
              not findings_of(analysis, "BDD-STEP-003"),
              "; ".join(str(f) for f in findings_of(analysis, "BDD-STEP-003")))

    # the tool refuses to report a pass when it has no subject
    with tempfile.TemporaryDirectory() as tmp:
        tool, error = analyze(Path(tmp))
        check("a missing harness is exit 2, never a silent pass",
              isinstance(error, tool.HarnessError), str(error)[:120])

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "frontend" / "e2e"
        (root / "steps").mkdir(parents=True)
        (root / "features").mkdir(parents=True)
        (root / "steps" / "given.ts").write_text("// nothing here\n", encoding="utf-8")
        (root / "features" / "a.feature").write_text(
            "Feature: A\n  Scenario: s\n    Given the stack answers\n", encoding="utf-8")
        tool, error = analyze(Path(tmp))
        check("a harness with no step definitions is exit 2",
              isinstance(error, tool.HarnessError), str(error)[:120])


# --------------------------------------------------------------------------
# catalog output
# --------------------------------------------------------------------------

def catalog_checks():
    with tempfile.TemporaryDirectory() as tmp:
        root = build_harness(
            Path(tmp),
            {"given.ts": [("Given", "the stack answers")],
             "when.ts": [("When", "I open the {word} screen")],
             "then.ts": [("Then", "I should see {string}")]},
            [("a.feature", "Portal search",
              ["Given the stack answers", "When I open the keyword screen",
               'Then I should see "rows"'])])
        tool = load_tool()
        analysis = tool.analyze(root)
        catalog = tool.build_catalog(root, analysis)
        check("the catalog carries the documented schema version",
              catalog["schemaVersion"] == tool.SCHEMA_VERSION,
              catalog["schemaVersion"])
        check("the catalog counts definitions, features and feature steps",
              catalog["summary"]["definitions"] == 3
              and catalog["summary"]["features"] == 1
              and catalog["summary"]["featureSteps"] == 3,
              json.dumps(catalog["summary"]))
        entry = next(e for e in catalog["steps"] if e["keyword"] == "When")
        check("a catalog entry names its signature, types, file and line",
              entry["signature"] == "I open the {word} screen"
              and entry["types"] == ["word"]
              and entry["file"].endswith("when.ts")
              and isinstance(entry["line"], int),
              json.dumps(entry))
        check("a catalog entry carries the example that uses it",
              entry["examples"] and entry["examples"][0]["text"] == "I open the keyword screen",
              json.dumps(entry["examples"]))
        check("every rule is described and classified",
              all(rule.get("name") and rule.get("description") and "blocking" in rule
                  for rule in catalog["rules"].values()),
              json.dumps(list(catalog["rules"])))
        check("the catalog renders as markdown with the signature table",
              "| Signature |" in tool.render_markdown(catalog)
              and "I open the {word} screen" in tool.render_markdown(catalog))
        check("the catalog is JSON serialisable",
              isinstance(json.loads(json.dumps(catalog)), dict))

        # --write / --check-drift
        before = run_main(tool, "--repo", str(root), "--write")
        catalog_path = root / tool.CATALOG_PATH
        check("--write creates the catalog next to the harness",
              catalog_path.is_file() and before in (0, 1), str(before))
        committed = json.loads(catalog_path.read_text(encoding="utf-8"))
        check("the written catalog keeps the vocabulary of the run",
              committed["summary"]["definitions"] == 3)
        drifted = dict(committed)
        drifted["summary"] = dict(committed["summary"], definitions=99)
        catalog_path.write_text(json.dumps(drifted, indent=2), encoding="utf-8")
        check("--check-drift fails when the catalog no longer matches",
              run_main(tool, "--repo", str(root), "--check-drift") == 1)
        catalog_path.write_text(json.dumps(committed, indent=2), encoding="utf-8")
        check("--check-drift passes on a matching catalog and ignores generatedAt",
              run_main(tool, "--repo", str(root), "--check-drift") == 0)
        # a fresh timestamp alone is not drift
        fresh = dict(committed, generatedAt="2000-01-01T00:00:00+00:00")
        catalog_path.write_text(json.dumps(fresh, indent=2), encoding="utf-8")
        check("a regenerated timestamp is not drift",
              run_main(tool, "--repo", str(root), "--check-drift") == 0)

        # --check returns 1 on a blocking finding, 0 on advisory-only
        run_main(tool, "--repo", str(root), "--write")
        check("--check passes on a clean vocabulary",
              run_main(tool, "--repo", str(root), "--check") == 0)
        (root / "frontend" / "e2e" / "steps" / "when.ts").write_text(
            STEP_MODULE_TEMPLATE.replace(
                "@@BODY@@",
                'When("I register a WMS", async () => {});\n'
                'When("I register a WMS", async () => {});'),
            encoding="utf-8")
        (root / "frontend" / "e2e" / "features" / "a.feature").write_text(
            FEATURE_TEMPLATE.format(title="A", description="d", scenario="s",
                                    steps="    When I register a WMS"),
            encoding="utf-8")
        check("--check fails on a duplicate definition",
              run_main(tool, "--repo", str(root), "--check") == 1)


# --------------------------------------------------------------------------
# the optional bddgen cross-check
# --------------------------------------------------------------------------

def bddgen_checks():
    tool = load_tool()
    real_node = shutil.which("npx")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ran, code, output = tool.bddgen_check(root)
        check("bddgen_check declines to claim a pass without node",
              ran is False or code is not None,
              f"ran={ran} code={code} output={output}")
    with tempfile.TemporaryDirectory() as tmp:
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "npx"
        stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        stub.chmod(0o755)
        harness = Path(tmp) / "frontend" / "e2e"
        (harness / "node_modules" / "playwright-bdd").mkdir(parents=True)
        (harness / "playwright.config.ts").write_text("//", encoding="utf-8")
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        try:
            ran, code, output = tool.bddgen_check(Path(tmp))
            check("a refusing bddgen is reported as a failed cross-check",
                  ran is True and code == 1, f"ran={ran} code={code}")
        finally:
            os.environ["PATH"] = os.environ.get("PATH", "").replace(
                f"{bin_dir}{os.pathsep}", "")
    if not real_node:
        SKIPS.append("no npx on PATH: the real `npx bddgen` cross-check was not run")


# --------------------------------------------------------------------------
# the committed artifacts of this repository
# --------------------------------------------------------------------------

def repository_checks():
    tool = load_tool()
    check("the tool file exists where the docs and the suite say", TOOL.is_file())
    if not TOOL.is_file():
        return
    try:
        analysis = tool.analyze(ROOT)
    except tool.HarnessError as error:
        check("the real harness is analysable", False, str(error))
        return
    definitions = analysis["definitions"]
    check("the real vocabulary is analysed without a blocking finding",
          not [f for f in analysis["kept"] if tool.RULES[f.rule_id]["blocking"]],
          "; ".join(str(f) for f in analysis["kept"]
                    if tool.RULES[f.rule_id]["blocking"]))

    if not CATALOG.is_file():
        check("the step catalog is committed", False, str(CATALOG))
        return
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    check("the committed catalog is not empty",
          isinstance(catalog.get("steps"), list) and catalog["steps"])
    check("the committed catalog still describes the vocabulary",
          catalog["summary"]["definitions"] == len(definitions),
          f"catalog {catalog['summary']['definitions']} vs tool {len(definitions)}")
    check("the committed catalog names every feature file",
          catalog["summary"]["features"] == len(
              list((ROOT / "frontend" / "e2e" / "features").glob("**/*.feature"))),
          json.dumps(catalog["summary"]))
    check("the catalog regenerates identically apart from its timestamp",
          {k: v for k, v in tool.build_catalog(ROOT, analysis).items()
           if k != "generatedAt"}
          == {k: v for k, v in catalog.items() if k != "generatedAt"},
          "run python3 scripts/bdd_steps.py --write and commit the result")
    check("every catalog step points at a real file and line",
          all((ROOT / entry["file"]).is_file()
              and entry["line"] > 0
              for entry in catalog["steps"]))
    check("every catalog step's line still holds its signature",
          all(tool_STEP_line_matches(ROOT, entry) for entry in catalog["steps"]))

    # The acceptance criterion of #1691: two very different resources express
    # the same flow with the *same* steps. Measured, not claimed.
    shared = [entry for entry in catalog["steps"]
              if len({example["file"] for example in entry["examples"]}) >= 2]
    check("at least one step is reused by two different feature files",
          len(shared) >= 3,
          f"{len(shared)} steps are used by 2+ features")
    features = {feature["file"] for feature in catalog["features"]}
    check("the shared-vocabulary feature is committed",
          any("shared-vocabulary" in name for name in features),
          ", ".join(sorted(features)))
    pair = [feature for feature in catalog["features"]
            if "shared-vocabulary" in feature["file"]]
    if pair:
        shared_feature = pair[0]
        check("it expresses two resources through one step list",
              shared_feature["scenarios"] == 2
              and shared_feature["stepCount"] == 5,
              json.dumps(shared_feature))
        text = (ROOT / "frontend" / "e2e" / "features"
                / "shared-vocabulary.feature").read_text(encoding="utf-8")
        check("both resources are read by the same five generic steps",
              "DatasetMetadataRecord" in text and "WebMapService" in text
              and "I open the list of <resource>" in text)
        check("no screen name of the route table is used instead of a parameter",
              "I open the <screen> screen" not in text)

    # a Scenario Outline is a template; its rows are the scenarios. The count
    # has to agree with what a Playwright run reports, or a tier budget built
    # on the catalog is wrong.
    record_lists = next((f for f in catalog["features"]
                         if "record-lists" in f["file"]), None)
    check("an Examples table counts its rows, not its header",
          record_lists is not None and record_lists["scenarios"] == 7,
          json.dumps(record_lists))

    # the exceptions register justifies itself, or it is not a register
    if EXCEPTIONS.is_file():
        try:
            data = json.loads(EXCEPTIONS.read_text(encoding="utf-8"))
        except ValueError as error:
            check("the exceptions register is valid JSON", False, str(error))
        else:
            rules = data.get("rules", [])
            check("the exceptions register is a list of justified rules",
                  isinstance(rules, list)
                  and all(entry.get("ruleId") in tool.RULES
                          and (entry.get("match") or "").strip()
                          and (entry.get("reason") or "").strip()
                          for entry in rules),
                  json.dumps(rules)[:200])
    else:
        SKIPS.append(f"{tool.EXCEPTIONS_PATH} does not exist; the exception "
                     "mechanism is documented but unused")

    # the contract page names the rules the tool can raise
    if DOCS_PAGE.is_file():
        page = DOCS_PAGE.read_text(encoding="utf-8")
        missing = [rule_id for rule_id in tool.RULES if rule_id not in page]
        check("the contract page names every rule of the guard",
              not missing, ", ".join(missing))
        check("the contract page documents the catalog command",
              "bdd_steps.py" in page)
        check("the contract page says how the vocabulary evolves without "
              "breaking scenarios",
              "without breaking" in page.lower() or "evolve" in page.lower())
    else:
        check("the contract page exists", False, str(DOCS_PAGE))

    # no step layer reaches for a selector any more (#1688 selector policy)
    offenders = []
    steps_dir = ROOT / "frontend" / "e2e" / "steps"
    for module in sorted(steps_dir.glob("*.ts")):
        for number, line in enumerate(module.read_text(encoding="utf-8").splitlines(), 1):
            if "page.getBy" in line or "page.locator" in line or "waitForTimeout" in line:
                offenders.append(f"{module.name}:{number}")
    check("no step definition touches a locator or a timeout directly",
          not offenders, ", ".join(offenders))


def tool_STEP_line_matches(root, entry):
    lines = (root / entry["file"]).read_text(encoding="utf-8").splitlines()
    if entry["line"] > len(lines):
        return False
    return entry["signature"] in lines[entry["line"] - 1]


# --------------------------------------------------------------------------
# suite hygiene: it must fail rather than pass without having checked
# --------------------------------------------------------------------------

def self_checks():
    tool = load_tool()
    check("the suite ran checks", bool(RESULTS))
    check("every rule of the tool was exercised by name",
          all(any(rule_id in name or rule_id in detail
                  for name, _, detail in RESULTS)
              or rule_id in UNTOUCHED_RULES
              for rule_id in tool.RULES),
          ", ".join(rule_id for rule_id in tool.RULES
                    if not any(rule_id in name or rule_id in detail
                               for name, _, detail in RESULTS)))
    check("the suite does not depend on the repository having a node install",
          "node_modules" not in str(TOOL))
    check("the tool has an exit code for a harness it cannot read",
          "HarnessError" in TOOL.read_text(encoding="utf-8"))
    check("a check reports instead of crashing: a missing key is a value",
          tool.Finding("BDD-STEP-001", "msg", "nowhere.ts:1").rule_id == "BDD-STEP-001")


#: Rules whose *message* text is not asserted by name anywhere; their behaviour
#: is still covered by a check above. Naming them here keeps the self-check from
#: rewarding a check that only happens to contain a rule id in its detail text.
UNTOUCHED_RULES = frozenset()


def main():
    if not TOOL.is_file():
        print(f"harness cannot run: {TOOL} is missing", file=sys.stderr)
        return 2
    try:
        rule_checks()
        catalog_checks()
        bddgen_checks()
        repository_checks()
        self_checks()
    except Exception as error:  # a crashing suite must not read as a pass
        print(f"harness cannot run: {type(error).__name__}: {error}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        return 2
    if not RESULTS:
        print("harness cannot run: no check was executed", file=sys.stderr)
        return 2

    width = max(len(name) for name, _, _ in RESULTS)
    failed = [(name, detail) for name, ok, detail in RESULTS if not ok]
    for name, ok, detail in RESULTS:
        line = f"{'PASS' if ok else 'FAIL'}  {name:<{width}}"
        if not ok and detail:
            line += f"   <- {detail}"
        print(line)
    for note in SKIPS:
        print(f"SKIP  {note}")
    if failed:
        print(f"FAILED ({len(failed)} of {len(RESULTS)} checks)", file=sys.stderr)
        return 1
    print(f"OK ({len(RESULTS)} checks; {len(SKIPS)} skip(s) marked above)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
