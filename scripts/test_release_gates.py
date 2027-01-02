#!/usr/bin/env python3
"""Offline checks for scripts/release_gates (issue #1583, epic #1577).

Runs without docker, without network and without `gh`: the api gate is driven
on synthetic OpenAPI documents, the promote gate on synthetic evidence, and
the version/upgrade gates end to end against throw-away git repositories in
temporary directories that hold exactly the situation each rule is about - the
fake migration, the unapproved RemoveField, the missing migration note, the
wrong bump, the gone protected node.

The fourth subcommand this suite used to drive is gone (#1800, epic #1577): it
judged a hand-written evidence JSON, and the promotion now reads the conclusions
of its own required jobs out of the Actions run instead. Those conclusions are
pinned by scripts/test_release_promotion.py, which executes the promotion
workflow's own steps; a suite for a deleted parser would only be a suite for a
deleted idea.

The suite's duty mirrors the issue's acceptance line "test intentional
failures as well as the successful path": every gate is woken up RED at least
once with the finding it names, and the SAME scenario is then run GREEN with
the reviewed exception, marker or digest added. A gate that was never seen
red here is a decoration nobody would notice die.

Run from the repository root: `python3 scripts/test_release_gates.py`.
Exit 0 when every check passes, 1 with the failed ones listed.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
GATES = HERE / "release_gates.py"
# The sibling tools a fixture checkout needs to run the gates. The reviewed
# baseline manifest and the exceptions ledger are deliberately NOT copied: a
# fixture that inherited them would judge its own synthetic range against the
# production release, and every scenario here would move when a release is
# published. `make_repo` writes the fixture's own instead, and
# test_committed_baseline_and_ledger_are_valid is the check of the real ones.
TOOLS = ["release_gates.py", "pr_classify", "migration_graph_smoke.py",
         "canonical_version.py", "release_upgrade_baseline.json",
         "release_lifecycle.json"]

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def run_gates(args, root="."):
    proc = subprocess.run(
        [sys.executable, str(GATES), "--root", str(root)] + args,
        capture_output=True, text=True, cwd=str(root))
    return proc.returncode, proc.stdout, proc.stderr


def gates_module():
    """The tool as a module, for checks of its pure functions (the version
    comparison is decided by `semver_cmp` and is worth pinning without
    building a repository around it)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("release_gates", GATES)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- api fixtures


def doc(paths, version="0.1.0"):
    return {"openapi": "3.0.3", "info": {"version": version, "title": "t"},
            "paths": paths, "components": {"schemas": {}}}


def resp(schema, status="200"):
    content = {"application/json": {"schema": schema}}
    return {status: {"description": "ok", "content": content}}


OBJ = {"type": "object", "properties": {"a": {"type": "string"},
                                        "b": {"type": "integer"}},
       "required": ["a"]}
OBJ_GONE_B = {"type": "object", "properties": {"a": {"type": "string"}},
              "required": ["a"]}
_OBJ_B_REQUIRED = {"type": "object",
                   "properties": {"a": {"type": "string"},
                                  "b": {"type": "integer"}},
                   "required": ["a", "b"]}
OBJ_B_STRING = {"type": "object",
                "properties": {"a": {"type": "string"},
                               "b": {"type": "string"}}}
OBJ_ENUM = {"type": "object", "properties": {"a": {"type": "string"},
                                             "b": {"type": "integer"},
                                             "c": {"type": "string",
                                                   "enum": ["x", "y", "z"]}}}
OBJ_ENUM_NARROW = {"type": "object",
                   "properties": {"a": {"type": "string"},
                                  "b": {"type": "integer"},
                                  "c": {"type": "string", "enum": ["x", "y"]}}}


def scenario(tmp, baseline_manifest, baseline_doc, candidate_doc,
             exceptions=None):
    """One api-gate fixture: manifest, baseline snapshot, candidate, ledger."""
    root = Path(tmp)
    (root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
    (root / "manifest.json").write_text(json.dumps(baseline_manifest),
                                        encoding="utf-8")
    if baseline_doc is not None:
        (root / "baseline.openapi.json").write_text(json.dumps(baseline_doc),
                                                    encoding="utf-8")
    (root / "candidate.openapi.json").write_text(json.dumps(candidate_doc),
                                                 encoding="utf-8")
    (root / "ledger.json").write_text(json.dumps(
        {"exceptions": exceptions or []}), encoding="utf-8")
    return ["api", "--baseline", "manifest.json", "--exceptions", "ledger.json",
            "--candidate", str(root / "candidate.openapi.json")]


def released_manifest(**extra):
    m = {"mode": "released", "version": "0.1.0", "source": "v0.1.0",
         "document": "baseline.openapi.json", "policy": {}}
    m.update(extra)
    return m


def pre_baseline_manifest():
    return {"mode": "pre-baseline", "version": None, "source": None,
            "document": None,
            "policy": {"reviewed_0_x": True, "breaking_below_1_0": "minor",
                       "declared_on": ["#1583"]}}


def test_api_identical_is_green():
    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        ops = {"/api/x": {"get": {
            "operationId": "getX",
            "parameters": [{"name": "p", "in": "query", "required": False}],
            "responses": resp(OBJ)}}}
        args = scenario(tmp, released_manifest(), doc(ops), doc(ops))
        code, out, err = run_gates(args, tmp)
        check("api: an identical candidate is green",
              code == 0, err)


def test_api_removed_operation_needs_review():
    base = {"/api/x": {"get": {"operationId": "getX",
                               "responses": resp(OBJ)}},
            "/api/notify/task-results": {"delete": {
                "operationId": "delTR", "responses": resp(OBJ)}}}
    cand = {"/api/x": {"get": {"operationId": "getX",
                               "responses": resp(OBJ)}}}
    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        args = scenario(tmp, released_manifest(), doc(base), doc(cand))
        code, out, err = run_gates(args, tmp)
        check("api: a removed endpoint without review fails",
              code == 1 and "removed-operation" in err
              and "DELETE /api/notify/task-results" in err, err)

        reviewed = [{"id": "E1", "kind": "removed-operation",
                     "target": "DELETE /api/notify/task-results",
                     "refs": ["#1180"], "note": "announced cutover"}]
        args = scenario(tmp, released_manifest(), doc(base), doc(cand),
                        exceptions=reviewed)
        code, out, err = run_gates(args, tmp)
        check("api: the same removal passes once a human reviewed it in the ledger",
              code == 0, err)
        report = Path(tmp) / "report.json"
        code, out, err = run_gates(args + ["--report", str(report)], tmp)
        data = json.loads(report.read_text(encoding="utf-8"))
        check("api: the covered finding records which exception covers it",
              data["ok"] and data["breaking"] == []
              and data["mode"] == "released", out + err)


def test_api_stale_exception_fails():
    base = {"/api/x": {"get": {"operationId": "getX", "responses": resp(OBJ)}}}
    cand = {"/api/y": {"get": {"operationId": "getY", "responses": resp(OBJ)}}}
    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        reviewed = [{"id": "E1", "kind": "removed-operation",
                     "target": "GET /api/long-gone", "refs": ["#1"]}]
        args = scenario(tmp, released_manifest(), doc(base), doc(cand),
                        exceptions=reviewed)
        code, out, err = run_gates(args, tmp)
        check("api: an exception matching no finding is stale and fails",
              code == 1 and "stale" in err, err)


def test_api_surface_findings():
    cases = [
        ("removed response property", OBJ, OBJ_GONE_B,
         "removed-property"),
        ("newly required response property", OBJ, _OBJ_B_REQUIRED,
         "new-required-property"),
        ("property type change", OBJ, OBJ_B_STRING,
         "property-type-change"),
        ("narrowed enum", OBJ_ENUM, OBJ_ENUM_NARROW, "enum-narrowed"),
    ]
    for label, base_schema, cand_schema, kind in cases:
        with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
            base = {"/api/x": {"get": {"operationId": "g",
                                       "responses": resp(base_schema)}}}
            cand = {"/api/x": {"get": {"operationId": "g",
                                       "responses": resp(cand_schema)}}}
            args = scenario(tmp, released_manifest(), doc(base), doc(cand))
            code, out, err = run_gates(args, tmp)
            check(f"api: {kind} ({label}) fails",
                  code == 1 and kind in err, f"exit {code}: {err}")

    # and the same surface, changed the other way, is green
    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        base = {"/api/x": {"get": {"operationId": "g",
                                   "responses": resp(OBJ_GONE_B)}}}
        cand = {"/api/x": {"get": {"operationId": "g",
                                   "responses": resp(OBJ)}}}
        args = scenario(tmp, released_manifest(), doc(base), doc(cand))
        code, out, err = run_gates(args, tmp)
        check("api: adding a property (widening) passes", code == 0, err)


def test_api_params_and_status():
    base = {"/api/x": {"get": {
        "operationId": "g",
        "parameters": [{"name": "p", "in": "query", "required": False},
                       {"name": "q", "in": "query", "required": True}],
        "responses": {**resp(OBJ), "202": {"description": "x"}}}}}
    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        cand = {"/api/x": {"get": {
            "operationId": "g",
            "parameters": [{"name": "p", "in": "query", "required": True}],
            "responses": resp(OBJ)}}}
        args = scenario(tmp, released_manifest(), doc(base), doc(cand))
        code, out, err = run_gates(args, tmp)
        check("api: removed parameter, newly required parameter and removed "
              "status code are all findings",
              code == 1 and "removed-parameter" in err
              and "new-required-parameter" in err
              and "removed-response-status" in err, err)
        reviewed = [{"id": "E1", "kind": "removed-parameter",
                     "target": "GET /api/x: query parameter 'q'",
                     "refs": ["#2"]},
                    {"id": "E2", "kind": "new-required-parameter",
                     "target": "GET /api/x: query parameter 'p'",
                     "refs": ["#2"]},
                    {"id": "E3", "kind": "removed-response-status",
                     "target": "GET /api/x: status 202", "refs": ["#2"]}]
        args = scenario(tmp, released_manifest(), doc(base), doc(cand),
                        exceptions=reviewed)
        code, out, err = run_gates(args, tmp)
        check("api: the reviewed trio passes", code == 0, err)


def test_api_additive_counts():
    base = {"/api/x": {"get": {"operationId": "g", "responses": resp(OBJ)}}}
    cand = {"/api/x": {"get": {"operationId": "g", "responses": resp(OBJ)}},
            "/api/new": {"post": {"operationId": "new",
                                  "responses": resp(OBJ)}}}
    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        report = Path(tmp) / "report.json"
        args = scenario(tmp, released_manifest(), doc(base), doc(cand))
        code, out, err = run_gates(args + ["--report", str(report)], tmp)
        data = json.loads(report.read_text(encoding="utf-8"))
        check("api: a new operation is additive, counted, never failed",
              code == 0 and data["additive_operations"] == 1
              and len(data["behavioral_blindspots"]) == 6, out + err)


def test_api_modes():
    cand = doc({"/api/only": {"get": {
        "operationId": "o", "responses": resp(OBJ)}}})
    base = doc({"/api/old": {"get": {
        "operationId": "o", "responses": resp(OBJ)}}})
    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        args = scenario(tmp, pre_baseline_manifest(), None, cand)
        code, out, err = run_gates(args, tmp)
        check("api: pre-baseline answers with the reviewed 0.x note, not a diff",
              code == 0 and "pre-baseline" in out, out + err)

        m = pre_baseline_manifest()
        del m["policy"]["reviewed_0_x"]
        args = scenario(tmp, m, None, cand)
        code, out, err = run_gates(args, tmp)
        check("api: pre-baseline WITHOUT the reviewed 0.x declaration cannot run",
              code == 2 and "reviewed_0_x" in err, err)

        m = released_manifest()
        m["document"] = None
        args = scenario(tmp, m, base, cand)
        code, out, err = run_gates(args, tmp)
        check("api: released mode without a committed document cannot run",
              code == 2, err)


def test_api_stale_candidate_refused():
    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        args = scenario(tmp, pre_baseline_manifest(), None,
                        doc({}, version="9.9.9"))
        code, out, err = run_gates(args, tmp)
        check("api: a candidate naming another version than the checkout is refused",
              code == 1 and "stale" in err, err)
        code, out, err = run_gates(args + ["--skip-version-check"], tmp)
        check("api: the version check can only be skipped for the gate's own tests",
              code == 0, err)


def test_api_ledger_validation():
    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        args = scenario(tmp, pre_baseline_manifest(), None, doc({}),
                        exceptions=[{"id": "E1", "kind": "removed-operation",
                                     "target": "GET /x", "refs": []}])
        code, out, err = run_gates(args, tmp)
        check("api: an exception without refs is not approval and cannot run",
              code == 2 and "refs" in err, err)

    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        # one reviewed entry must not become a blanket approval for its kind
        base = {"/api/x": {"get": {"operationId": "g", "responses": resp(OBJ)}}}
        args = scenario(tmp, released_manifest(), doc(base), doc({}),
                        exceptions=[{"id": "E1", "kind": "removed-operation",
                                     "target": "*", "refs": ["#1583"]}])
        code, out, err = run_gates(args, tmp)
        check("api: a ledger target of '*' is a wildcard over the whole kind "
              "and cannot run (exit 2), not a covering exception",
              code == 2 and "wildcard" in err, err)

        # the matcher itself cannot over-cover either, validated or not
        rg = gates_module()
        blanket = [{"id": "E1", "kind": "removed-operation",
                    "target": "*", "refs": ["#1583"]}]
        check("api: match_exception never lets a bare '*' cover a finding",
              rg.match_exception("removed-operation", "GET /anything",
                                 blanket) is None, "")

    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        # a BOUNDED prefix stays legal: it names the family a human reviewed
        base = {"/api/x": {"get": {
            "operationId": "g",
            "parameters": [{"name": "p", "in": "query", "required": False},
                           {"name": "q", "in": "query", "required": False}],
            "responses": resp(OBJ)}}}
        cand = {"/api/x": {"get": {
            "operationId": "g",
            "parameters": [{"name": "p", "in": "query", "required": False}],
            "responses": resp(OBJ)}}}
        args = scenario(tmp, released_manifest(), doc(base), doc(cand),
                        exceptions=[{"id": "E1", "kind": "removed-parameter",
                                     "target": "GET /api/x*",
                                     "refs": ["#1583"]}])
        code, out, err = run_gates(args, tmp)
        check("api: a bounded prefix target ('GET /api/x*') still covers the "
              "family it names", code == 0, err)


def test_api_ref_resolution():
    base_schema = {"$ref": "#/components/schemas/Pet"}
    cand_schema = {"$ref": "#/components/schemas/PetBroken"}
    base_doc = doc({"/api/pets": {"get": {"operationId": "p",
                                          "responses": resp(base_schema)}}})
    base_doc["components"]["schemas"]["Pet"] = OBJ
    cand_doc = doc({"/api/pets": {"get": {"operationId": "p",
                                          "responses": resp(cand_schema)}}})
    cand_doc["components"]["schemas"]["PetBroken"] = OBJ_GONE_B
    with tempfile.TemporaryDirectory(prefix="rg-api-") as tmp:
        args = scenario(tmp, released_manifest(), base_doc, cand_doc)
        code, out, err = run_gates(args, tmp)
        check("api: $ref surfaces are resolved and diffed, not skipped",
              code == 1 and "removed-property" in err, err)


# ------------------------------------------------------------- git fixtures


def git(repo, *args):
    subprocess.run(("git", "-C", str(repo)) + args, check=True,
                   capture_output=True)


MIG_HEAD = ("from django.db import migrations\n\n\n"
            "class Migration(migrations.Migration):\n"
            "    dependencies = [\n%s    ]\n\n"
            "    operations = [\n%s    ]\n")


def migration(app, name, deps, ops):
    dep_src = "".join(f"        ('{a}', '{n}'),\n" for a, n in deps)
    return MIG_HEAD % (dep_src, ops)


ADD_FIELD = ("        migrations.AddField(model_name='x', name='y', "
             "field=None),\n")
EMPTY_OPS = ""


def make_repo(tmp, changelog_notes=True, compose_extra="", settings_extra="",
              version="0.1.0"):
    """A throw-away checkout shaped like mrmap: the sibling tools, a VERSION,
    a CHANGELOG with an UNRELEASED section, Compose and settings, and a notify
    app with its #1180-protected nodes 0001 and 0006 (the constraints file the
    tests pass names only these two)."""
    repo = Path(tmp) / "repo"
    repo.mkdir()
    (repo / "scripts").mkdir()
    for tool in TOOLS:
        shutil.copy2(HERE / tool, repo / "scripts" / tool)
    # The fixture's OWN reviewed baseline and ledger, never the committed ones
    # (see TOOLS): these scenarios decide the rules, not the state of a release.
    (repo / "scripts" / "release_contract_baseline.json").write_text(
        json.dumps(pre_baseline_manifest()), encoding="utf-8")
    (repo / "scripts" / "release_contract_exceptions.json").write_text(
        json.dumps({"exceptions": []}), encoding="utf-8")
    (repo / "VERSION").write_text(version + "\n", encoding="utf-8")
    notes = ("### Migration notes\n"
             "- notify.0007_a_new_column records what it changes (#1583)\n"
             "- NEW_SECRET_VAR must be set by the operator before start (#1583)\n"
             if changelog_notes else "")
    (repo / "CHANGELOG.md").write_text(
        "# Changelog\n\n## Unreleased\n\n### Added\n- a thing (#1)\n"
        f"\n{notes}\n## [0.1.0] - 2023-03-23\n\n- old\n", encoding="utf-8")
    (repo / "docker-compose.yml").write_text(
        "services:\n  backend:\n    environment:\n"
        "      EXTERNAL_BASE_URL: \"${EXTERNAL_BASE_URL:?set me}\"\n"
        + compose_extra, encoding="utf-8")
    (repo / "backend").mkdir()
    (repo / "backend" / "MrMap").mkdir()
    (repo / "backend" / "MrMap" / "settings.py").write_text(
        "INSTALLED_APPS = ['registry', 'notify']\n" + settings_extra,
        encoding="utf-8")
    mig = repo / "backend" / "notify" / "migrations"
    mig.mkdir(parents=True)
    (mig / "0001_initial.py").write_text(
        migration("notify", "0001_initial", [], ADD_FIELD), encoding="utf-8")
    (mig / "0006_remove_backgroundprocess_threads.py").write_text(
        migration("notify", "0006_remove_backgroundprocess_threads",
                  [("notify", "0001_initial")], ADD_FIELD), encoding="utf-8")
    (repo / "constraints.json").write_text(json.dumps({
        "oldest_supported_baseline": "x", "marker_migration":
        "notify/0006_remove_backgroundprocess_threads",
        "protected_nodes": ["notify/0001_initial",
                            "notify/0006_remove_backgroundprocess_threads"],
        "retired_apps": ["django_celery_results"]}), encoding="utf-8")
    git(repo, "init", "-b", "develop")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore: baseline of the fixture")
    return repo


def branch_from_develop(repo, name="feature/thing"):
    git(repo, "checkout", "-b", name)
    return repo


def commit_all(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)


def add_migration(repo, name, ops=ADD_FIELD, deps=(("notify",
                  "0006_remove_backgroundprocess_threads"),)):
    path = repo / "backend" / "notify" / "migrations" / f"{name}.py"
    path.write_text(migration("notify", name, deps, ops), encoding="utf-8")
    return path


# --------------------------------------------------------------- version gate


def test_version_empty_range():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp)
        code, out, err = run_gates(
            ["version", "--base", "develop", "--exceptions",
             "scripts/release_contract_exceptions.json"], repo)
        check("version: develop itself (empty range) is green", code == 0, err)


def test_version_missing_unreleased_heading():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp)
        changelog = repo / "CHANGELOG.md"
        changelog.write_text(
            changelog.read_text(encoding="utf-8").replace(
                "## Unreleased\n", ""), encoding="utf-8")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: a missing Unreleased heading fails closed",
              code == 2 and "has no '## Unreleased' heading" in err, err)


def test_changelog_heading_boundaries():
    module = gates_module()
    with tempfile.TemporaryDirectory(prefix="rg-changelog-") as tmp:
        root = Path(tmp)
        (root / "CHANGELOG.md").write_text(
            "# Changelog\n\n"
            "## Unreleased\n\n"
            "The phrase `### Migration notes` is prose, not a heading.\n\n"
            "### Added\n- an entry\n\n"
            "### Migration notes\n- notify.0007_real_note\n\n"
            "### Changed\n- another entry\n\n"
            "## [0.1.0] - 2023-03-23\n\n- old\n",
            encoding="utf-8")
        section = module.unreleased_section(root)
        notes = module.migration_notes_section(section)
        check("changelog: inline Migration notes text is not a heading",
              notes is not None
              and "notify.0007_real_note" in notes
              and "an entry" not in notes
              and "another entry" not in notes,
              repr(notes))

        (root / "CHANGELOG.md").write_text(
            "# Changelog\n\n## Unreleased\n\n### Migration notes\n"
            "- notify.0007_real_note\n\n## Another section\n"
            "- must not leak into migration notes\n",
            encoding="utf-8")
        section = module.unreleased_section(root)
        notes = module.migration_notes_section(section)
        check("changelog: unreleased section stops at every level-two heading",
              notes is not None and "must not leak" not in section,
              repr(section))


def test_current_changelog_shape_is_accepted():
    """The reviewed CHANGELOG.md of a checkout whose range was published.

    #1940 published the migration notes of the release range with v0.2.0, so
    they belong to the released section and the Unreleased section must not
    carry them a second time. The notes gate only demands notes for what a
    range *adds*, so the "no published note is repeated" rule is pinned here
    against the committed file.
    """
    module = gates_module()
    root = HERE.parent
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    check("changelog: the Unreleased section is present for the next change",
          re.search(r"^## Unreleased[ \t]*$", text, re.M) is not None,
          text[:200])
    published = re.search(r"^## \[0\.2\.0\][^\n]*\n(.*?)(?=^## |\Z)",
                          text, re.M | re.S)
    check("changelog: the v0.2.0 baseline section is published",
          published is not None, text[:200])
    notes = module.migration_notes_section(published.group(1)) if published else None
    check("changelog: the published v0.2.0 section keeps the migration notes "
          "of the release range",
          (notes or "").startswith("### Migration notes")
          and "registry.0064_remove_metadatarelation" in (notes or ""),
          repr(notes[:300] if notes else notes))
    # The Unreleased section MAY carry migration notes - cmd_version() demands
    # every migration the range ADDS be named there - so the rule #1940 left
    # is non-duplication: no migration the published baseline already names
    # may reappear under Unreleased.
    unreleased_notes = module.migration_notes_section(
        module.unreleased_section(root)) or ""
    repeated = [token for token in
                re.findall(r"[a-z_]+\.\d{4}_[A-Za-z0-9_]+", notes or "")
                if token in unreleased_notes]
    check("changelog: the Unreleased section does not repeat a note the "
          "v0.2.0 baseline already published",
          not repeated, repr(repeated))


def test_committed_baseline_and_ledger_are_valid():
    """The two reviewed files of the release gates, as committed.

    The fixtures of this suite carry their own baseline (see TOOLS), so without
    this check nothing here would notice the committed manifest turning
    unreadable - and the committed manifest is what every real run of the
    gates reads. It pins the shape #1940 established: a released baseline that
    names its version, its tag and the snapshot of that tag, the reviewed 0.x
    reading that is still in force below 1.0.0, the provenance of the actual
    publication instead of the 0-tag measurement of #1578, and no leftover
    bootstrap boundary of the first promotion.
    """
    module = gates_module()
    root = HERE.parent
    manifest_path = "scripts/release_contract_baseline.json"
    ledger_path = "scripts/release_contract_exceptions.json"
    try:
        manifest = module.read_baseline(root, manifest_path,
                                        document_required=False)
        exceptions = module.read_exceptions(root, ledger_path)
    except module.GateCannotRun as exc:
        check("baseline: the committed manifest and ledger are readable",
              False, str(exc))
        return
    check("baseline: the committed manifest is a released baseline of the "
          "published v0.4.0 release",
          manifest["mode"] == "released"
          and manifest["version"] == "0.4.0"
          and manifest["source"] == "v0.4.0",
          json.dumps({k: manifest.get(k) for k in
                      ("mode", "version", "source")}))
    check("baseline: the reviewed 0.x reading is kept while the baseline is "
          "below 1.0.0 (Q2 of #1578, ADR-0002)",
          manifest["policy"].get("reviewed_0_x") is True
          and manifest["policy"].get("breaking_below_1_0") == "minor"
          and manifest["policy"].get("declared_on"),
          json.dumps(manifest["policy"].get("declared_on", []))[:200])
    check("baseline: the bootstrap range_boundary of the first promotion is "
          "gone - a published baseline names a tag, not a hand-picked commit",
          "range_boundary" not in manifest
          and "measured" not in manifest,
          str(sorted(manifest)))
    provenance = manifest.get("provenance") or {}
    check("baseline: the publication is recorded by its real provenance "
          "(tag commit, promotion run, artifact digest) instead of a "
          "measurement of 0 tags",
          module.SHA_RE.fullmatch(provenance.get("tag_commit", ""))
          and re.fullmatch(r"[0-9a-f]{64}",
                           provenance.get("artifact_archive_sha256", ""))
          and provenance.get("promotion_run") and provenance.get("artifact"),
          json.dumps(provenance)[:200])
    document = manifest.get("document") or ""
    check("baseline: the released manifest names the snapshot it diffs "
          "against, versioned beside the manifest",
          document.startswith("scripts/release-baselines/")
          and manifest["version"] in document,
          document)
    # The pairing rule, asked of a released baseline in full. A released
    # baseline whose snapshot was never committed is not a half-checked state
    # but the state the gate refuses to run in at all (release_gates.py api ->
    # "cannot run"), so the repository must not carry a manifest naming a
    # document nobody committed: the snapshot is the published release's own
    # document, taken from the release promotion's artifact (see the manifest's
    # provenance), never a regeneration of some branch.
    if manifest["mode"] == "released":
        snapshot_path = root / document if document else None
        committed = bool(snapshot_path and snapshot_path.is_file())
        check("baseline: a released baseline names a snapshot that is "
              "committed - the published release's OpenAPI document, taken "
              "from its release promotion artifact",
              committed, document or "no document named")
        snapshot = None
        if committed:
            try:
                snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                check("baseline: the committed snapshot is JSON", False, str(exc))
        if snapshot is not None:
            check("baseline: the committed snapshot is the document the manifest "
                  "names, of the released version",
                  (snapshot.get("info") or {}).get("version")
                  == manifest["version"],
                  str((snapshot.get("info") or {}).get("version")))
    else:
        check("baseline: a pre-baseline manifest names no snapshot to compare "
              "against", not document, document)
    check("baseline: the committed exceptions ledger is readable and every "
          "entry names the review that approved it",
          isinstance(exceptions, list)
          and all(e.get("refs") for e in exceptions),
          f"{len(exceptions)} entries")


def test_version_migration_needs_a_note():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp, changelog_notes=False)
        branch_from_develop(repo)
        add_migration(repo, "0007_a_new_column")
        commit_all(repo, "feat: a new column")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: a new migration without a migration note fails",
              code == 1 and "0007_a_new_column" in err, err)

        (repo / "CHANGELOG.md").write_text(
            (repo / "CHANGELOG.md").read_text(encoding="utf-8").replace(
                "### Added",
                "### Migration notes\n- notify.0007_a_new_column (#1583)\n\n"
                "### Added"), encoding="utf-8")
        commit_all(repo, "docs: note the migration")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: the same migration passes once the note names it",
              code == 0, err)


def test_version_required_config_needs_a_note():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp, changelog_notes=False)
        branch_from_develop(repo)
        (repo / "docker-compose.yml").write_text(
            (repo / "docker-compose.yml").read_text(encoding="utf-8")
            + "      NEW_SECRET_VAR: \"${NEW_SECRET_VAR:?set me}\"\n",
            encoding="utf-8")
        commit_all(repo, "feat: a setting the deployment must carry")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: a new required setting without a note fails",
              code == 1 and "NEW_SECRET_VAR" in err, err)


def test_version_breaking_needs_a_breaking_line():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp, changelog_notes=False)
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat!: drop a public field")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: a breaking range without '**Breaking:**' fails",
              code == 1 and "Breaking" in err, err)
        (repo / "CHANGELOG.md").write_text(
            (repo / "CHANGELOG.md").read_text(encoding="utf-8").replace(
                "### Added", "### Changed\n- **Breaking:** the field is gone\n\n"
                "### Added"), encoding="utf-8")
        commit_all(repo, "docs: breaking note")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: pre-baseline reports the bump as advisory but notes "
              "the breaking change", code == 0, err)


def _released_repo(tmp, policy=None, version="0.2.0", baseline="0.1.0"):
    """A fixture whose baseline manifest names a released `baseline` that the
    checkout also carries as the published tag `v<baseline>`, with the candidate
    version committed on top of it. The changelog already carries the
    '**Breaking:**' line so these tests decide the BUMP question and not the
    note question.

    The tag is not decoration: a `--promotion` run resolves the baseline through
    `refs/tags/v<baseline>` and reads the baseline version off that commit, which
    is what makes the fixture answer the same question the published release does.
    """
    repo = make_repo(tmp, changelog_notes=True, version=baseline)
    (repo / "CHANGELOG.md").write_text(
        (repo / "CHANGELOG.md").read_text(encoding="utf-8").replace(
            "### Added", "### Changed\n- **Breaking:** the fixture change\n\n"
            "### Added"), encoding="utf-8")
    _set_manifest(repo, policy, version=baseline)
    commit_all(repo, "chore(release): the reviewed manifest of the published "
                     f"{baseline}")
    git(repo, "tag", f"v{baseline}", "HEAD")
    if version != baseline:
        (repo / "VERSION").write_text(version + "\n", encoding="utf-8")
        commit_all(repo, "chore(release): the version of the candidate")
    return repo


def _set_manifest(repo, policy=None, version="0.1.0"):
    policy_default = {"breaking_below_1_0": "major"}
    # The source is the tag of the version named, never a fixed one: a promotion
    # refuses a manifest whose source is not `v<version>`, and the fixture has to
    # be able to name a published release other than the first one.
    manifest = {"mode": "released", "version": version, "source": f"v{version}",
                "document": None,
                "policy": policy if policy is not None else policy_default}
    (repo / "scripts" / "release_contract_baseline.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    (repo / "scripts" / "release_contract_exceptions.json").write_text(
        json.dumps({"exceptions": []}), encoding="utf-8")


def test_version_bump_policy():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = _released_repo(tmp)
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat!: breaking thing")
        # 0.1.0 -> 0.2.0 while the knob reads major: not enough for breaking
        code, out, err = run_gates(["version", "--base", "develop",
                                    "--promotion"], repo)
        check("version: with a released baseline, breaking without a major "
              "bump fails", code == 1 and "major" in err, err)
        # The same range on an ordinary pull request is not refused: moving
        # VERSION on develop is the release pull request of the planner
        # (#1581), so a feature branch that was told what it owes cannot pay it
        # without taking that act over. It is told, and the promotion that
        # publishes the version is where the answer is demanded.
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: an ordinary pull request is told about the missing "
              "bump instead of being refused for it",
              code == 0 and "major" in out and "note" in out, f"{out}{err}")

        # the reviewed 0.x reading (minor while major is 0) accepts it
        _set_manifest(repo, policy={"breaking_below_1_0": "minor"})
        code, out, err = run_gates(["version", "--base", "develop",
                                    "--promotion"], repo)
        check("version: the reviewed 0.x minor reading accepts 0.1.0 -> 0.2.0 "
              "for a breaking change", code == 0, err)


def test_version_breaking_0_x_minor_reading_still_owes_the_minor_bump():
    """The reviewed 0.x reading says WHICH bump a breaking change owes while the
    major is 0 - it is not a waiver of the bump.

    The review of #1940 caught the gate reading it as one: any 0.x-to-0.x move
    satisfied the breaking requirement, so a promotion published 0.2.1 from
    0.2.0 with a breaking change inside it. A patch number is the reading SemVer
    reserves for changes that break nothing, so the minor move the knob names has
    to be the move that is actually made.
    """
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = _released_repo(tmp, policy={"breaking_below_1_0": "minor"},
                              baseline="0.2.0", version="0.2.1")
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat!: drop a public field")
        code, out, err = run_gates(["version", "--base", "develop",
                                    "--promotion"], repo)
        check("version: a breaking change promoted at a patch move (0.2.0 -> "
              "0.2.1) is refused under the reviewed 0.x minor reading",
              code == 1 and "a breaking change requires a minor bump" in err
              and "Traceback" not in err, err)
        # The same range on an ordinary pull request stays green: VERSION moves
        # in the planner's release pull request (#1581), not in the feature
        # branch that owes the bump, so the pull request is told what the next
        # release has to become instead of being refused for a move it may not
        # make. Without this half the rule becomes a demand to bump VERSION on
        # every feature pull request - circular against #1581.
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: an ordinary pull request that owes that minor bump is "
              "told, not refused",
              code == 0 and "note" in out
              and "a breaking change requires a minor bump" in out,
              f"{out}{err}")

    # The reading pays for itself where the move it demands is made: the minor
    # move it names, and the major move of leaving 0.x, are both promotable.
    for version, why in (("0.3.0", "the minor move the 0.x reading demands"),
                         ("1.0.0", "the major move out of 0.x")):
        with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
            repo = _released_repo(tmp, policy={"breaking_below_1_0": "minor"},
                                  baseline="0.2.0", version=version)
            branch_from_develop(repo)
            (repo / "backend" / "notify" / "x.py").write_text(
                "X = 1\n", encoding="utf-8")
            commit_all(repo, "feat!: drop a public field")
            code, out, err = run_gates(["version", "--base", "develop",
                                        "--promotion"], repo)
            check(f"version: a breaking change is promoted at 0.2.0 -> "
                  f"{version} ({why})", code == 0, f"{out}{err}")

    # The other half of the same rule, so that fixing the 0.x reading cannot
    # quietly drop the requirement: outside it, a breaking change owes the major
    # move and a patch move is refused too.
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = _released_repo(tmp, baseline="1.0.0", version="1.0.1")
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat!: drop a public field")
        code, out, err = run_gates(["version", "--base", "develop",
                                    "--promotion"], repo)
        check("version: a breaking change promoted at a patch move (1.0.0 -> "
              "1.0.1) is refused under the major rule",
              code == 1 and "a breaking change requires a major bump" in err
              and "Traceback" not in err, err)


def test_version_equal_and_backwards():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = _released_repo(tmp, version="0.1.0")
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat: a feature")
        code, out, err = run_gates(["version", "--base", "develop",
                                    "--promotion"], repo)
        check("version: a promotion cannot publish the baseline version again",
              code == 2 and "Baseline must precede the candidate" in err
              and "Traceback" not in err, err)
        # The state of develop right after a release was published: the
        # baseline manifest is the release, VERSION is still that release
        # because only the planner's release pull request moves it (#1581), and
        # the feature that is being merged now is the reason the NEXT release
        # will move. Refusing it here is a circular demand - the pull request
        # that may not touch VERSION would have to have touched it.
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: the first feature after a release is green on an "
              "ordinary pull request and names the bump the release owes",
              code == 0 and "same precedence" in out and "minor" in out,
              f"{out}{err}")

    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = _released_repo(tmp, version="0.2.0")
        # baseline in manifest is 0.1.0; make it 0.3.0 to test backwards
        manifest = json.loads((repo / "scripts" /
                               "release_contract_baseline.json"
                               ).read_text(encoding="utf-8"))
        manifest["version"] = "0.3.0"
        (repo / "scripts" / "release_contract_baseline.json").write_text(
            json.dumps(manifest), encoding="utf-8")
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat: a feature")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: a candidate behind its baseline fails",
              code == 1 and "BEHIND" in err, err)


def test_a_released_baseline_naming_the_wrong_tag_is_refused():
    """A released manifest whose source is not `v<version>` names a baseline that
    does not exist, so a promotion must not resolve its range through it.

    Naming the candidate's own tag is the realistic mistake, and it is the one
    that would measure the candidate against itself; it has to be refused as the
    mismatch it is instead of being read as a boundary.
    """
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = _released_repo(tmp)
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat: a feature")
        code, out, err = run_gates(["version", "--base", "develop",
                                    "--promotion"], repo)
        check("version: a promotion is measured from the tag its baseline names",
              code == 0, f"{out}{err}")
        manifest = json.loads((repo / "scripts" /
                               "release_contract_baseline.json"
                               ).read_text(encoding="utf-8"))
        manifest["source"] = "v0.2.0"
        (repo / "scripts" / "release_contract_baseline.json").write_text(
            json.dumps(manifest), encoding="utf-8")
        code, out, err = run_gates(["version", "--base", "develop",
                                    "--promotion"], repo)
        check("version: a baseline whose source is not v<version> cannot run, "
              "instead of taking the candidate's own tag as its boundary",
              code == 2 and "source tag does not match version" in err, err)


def test_semver_precedence_not_dot_splitting():
    """canonical_version.py allows `0.2.0-rc.1` and `0.2.0+9f8e7d6` on purpose
    (#1579) and the release image build tags rc candidates, so the gate reads versions
    by SemVer precedence. Splitting on '.' yields int("0-rc") and a traceback,
    which exits 1 - the code this tool reserves for a decision AGAINST a
    candidate (#1677 review)."""
    rg = gates_module()
    chain = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta",
             "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0"]
    ordered = all(rg.semver_cmp(a, b) < 0 for a, b in zip(chain, chain[1:]))
    check("version: the SemVer 11 precedence chain orders correctly "
          "(numeric identifiers below alphanumeric, beta.2 < beta.11, "
          "rc.1 < release)", ordered, str(chain))
    check("version: build metadata is ignored for precedence (SemVer 10)",
          rg.semver_cmp("1.2.3+9f8e7d6", "1.2.3") == 0
          and rg.semver_cmp("0.2.0-rc.1", "0.2.0+b") < 0, "")
    try:
        rg.semver_parse("1.2", "the fixture version")
        check("version: a version the gate cannot read is a cannot-run, "
              "not a crash", False, "no GateCannotRun raised")
    except rg.GateCannotRun as exc:
        check("version: a version the gate cannot read is a cannot-run, "
              "not a crash", "not strict SemVer" in str(exc), str(exc))


def test_version_prerelease_candidate():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        # the rc of the version the range MOVES TO is a real minor bump
        repo = _released_repo(tmp, version="0.2.0-rc.1")
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat: a feature")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: an rc candidate of the next version is a valid "
              "minor bump (baseline 0.1.0 -> 0.2.0-rc.1)",
              code == 0 and "Traceback" not in err, err)

    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        # the rc of the BASELINE's own version is below it, not equal to it
        repo = _released_repo(tmp, version="0.2.0-rc.1")
        _set_manifest(repo, version="0.2.0")
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat: a feature")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: a prerelease of the baseline version is BEHIND it, "
              "not equal to it (0.2.0-rc.1 < 0.2.0)",
              code == 1 and "BEHIND" in err and "Traceback" not in err, err)

    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        # a new build of the baseline version is not a bump
        repo = _released_repo(tmp, version="0.1.0+9f8e7d6")
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat: a feature")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: build metadata does not move a version ahead, and an "
              "ordinary pull request is only told so",
              code == 0 and "same precedence" in out
              and "Traceback" not in err, f"{out}{err}")
        code, out, err = run_gates(["version", "--base", "develop",
                                    "--promotion"], repo)
        check("version: build metadata does not move a version ahead, and a "
              "promotion cannot publish it",
              code == 2 and "Baseline must precede the candidate" in err
              and "Traceback" not in err, err)


def test_version_baseline_must_be_stable():
    """The contract baseline is the previous SUPPORTED stable release; an rc
    announces a release instead of being one (the release image build refuses the
    stable aliases for a prerelease). Before, a prerelease here reached the
    version arithmetic and died with a ValueError."""
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = _released_repo(tmp, version="0.2.0")
        _set_manifest(repo, version="0.2.0-rc.1")
        branch_from_develop(repo)
        (repo / "backend" / "notify" / "x.py").write_text("X = 1\n",
                                                          encoding="utf-8")
        commit_all(repo, "feat: a feature")
        code, out, err = run_gates(["version", "--base", "develop"], repo)
        check("version: a prerelease baseline cannot run (exit 2), naming the "
              "stable-release rule",
              code == 2 and "stable release" in err
              and "Traceback" not in err, err)


# ------------------------------------------------- the release range of a promotion


def rev(repo, *args):
    """The answer of a read-only git question, stripped."""
    return subprocess.run(("git", "-C", str(repo)) + args, check=True,
                          capture_output=True, text=True).stdout.strip()


def _set_notes(repo, *tokens):
    """UNRELEASED's migration notes, naming exactly `tokens`."""
    (repo / "CHANGELOG.md").write_text(
        "# Changelog\n\n## Unreleased\n\n### Migration notes\n"
        + "".join(f"- {t} is named for the operator\n" for t in tokens)
        + "\n### Added\n- a thing (#1)\n\n## [0.1.0] - 2023-03-23\n\n- old\n",
        encoding="utf-8")


def _set_pin(repo, commit=None):
    """The reviewed range boundary of the baseline manifest: named, or removed
    to ask what the gate does when nobody named one."""
    path = repo / "scripts" / "release_contract_baseline.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if commit is None:
        manifest.pop("range_boundary", None)
    else:
        manifest["range_boundary"] = {"commit": commit,
                                      "declared_on": ["#1936 (the fixture)"],
                                      "version": "0.2.0"}
    path.write_text(json.dumps(manifest), encoding="utf-8")


def resolve_range(repo, base="HEAD^1", promotion=True):
    """The range start the gates would judge, asked of the tool directly."""
    gates = gates_module()
    return gates.resolve_base(
        repo, base, promotion=promotion,
        baseline=gates.read_baseline(repo, "scripts/release_contract_baseline.json",
                                     document_required=False),
        baseline_path="scripts/release_contract_baseline.json")


def promotion_repo(tmp, notes=True):
    """master where a release was published, a promotion failed and a
    corrective merge re-ran it - the shape of #1936.

    HEAD is the corrective merge, so `HEAD^1`, the ref the promotion workflow
    asks for, IS the failed candidate: a gate that trusted that ref judged the
    correction alone and never saw the candidate's migrations again.
    """
    repo = make_repo(tmp)  # VERSION 0.1.0, published here as v0.1.0
    _set_pin(repo, rev(repo, "rev-parse", "HEAD"))
    git(repo, "branch", "master")
    git(repo, "tag", "v0.1.0", "master")
    branch_from_develop(repo, "feature/candidate")
    (repo / "VERSION").write_text("0.2.0\n", encoding="utf-8")
    add_migration(repo, "0002_the_candidate_adds")
    commit_all(repo, "feat: the candidate of the release")
    git(repo, "checkout", "master")
    git(repo, "merge", "--no-ff", "-m", "Merge pull request #1933 from a/b",
        "feature/candidate")
    git(repo, "checkout", "develop")
    add_migration(repo, "0003_the_correction_adds",
                  deps=(("notify", "0002_the_candidate_adds"),))
    _set_notes(repo, *(("notify.0002_the_candidate_adds",
                        "notify.0003_the_correction_adds") if notes else
                       ("notify.0003_the_correction_adds",)))
    commit_all(repo, "docs: the migration notes of the range")
    git(repo, "checkout", "master")
    git(repo, "merge", "--no-ff", "-m", "Merge pull request #1936 from a/b",
        "develop")
    return repo


def test_promotion_retry_judges_the_whole_release_range():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        candidate = rev(repo, "rev-parse", "HEAD^1")
        check("promotion: HEAD^1 of the retry is the failed candidate itself",
              rev(repo, "merge-base", "HEAD^1", "HEAD") == candidate,
              f"{candidate} {rev(repo, 'merge-base', 'HEAD^1', 'HEAD')}")
        code, out, err = run_gates(["version", "--base", "HEAD^1", "--promotion",
                                    "--report", "report.json"], repo)
        check("promotion: the retry of a failed promotion is green",
              code == 0, err)
        report = json.loads((repo / "report.json").read_text(encoding="utf-8"))
        check("promotion: the range starts at the published release, not at HEAD^1",
              report["range_base"] == rev(repo, "rev-parse", "v0.1.0^{commit}")
              and "reviewed range boundary" in report["range_base_source"], json.dumps(report))
        check("promotion: the candidate's migration is judged again on the retry",
              report["new_migrations"] == ["notify.0002_the_candidate_adds",
                                           "notify.0003_the_correction_adds"],
              json.dumps(report["new_migrations"]))


def test_promotion_retry_still_demands_the_candidate_notes():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp, notes=False)
        code, out, err = run_gates(["version", "--base", "HEAD^1", "--promotion"],
                                   repo)
        check("promotion: a retry whose notes name only the correction fails",
              code == 1 and "notify.0002_the_candidate_adds" in err,
              f"{code} {err}")


def test_the_promotion_mode_is_said_by_the_caller():
    """The spelling of --base is not the question the workflow answers: a
    branch run may pass HEAD^1 too, and a promotion may pass a SHA. Only the
    caller at the trusted boundary knows which of the two it is.
    """
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        code, out, err = run_gates(["version", "--base", "HEAD^1", "--report",
                                    "report.json"], repo)
        report = json.loads((repo / "report.json").read_text(encoding="utf-8"))
        check("promotion: without the flag a HEAD^1 ask keeps its merge-base",
              code == 0
              and report["range_base"] == rev(repo, "rev-parse", "HEAD^1")
              and report["range_base_source"] is None, f"{code} {err} {report}")
        git(repo, "update-ref", "refs/remotes/origin/develop", "develop")
        code, out, err = run_gates(["version", "--base", "origin/develop",
                                    "--promotion", "--report", "report.json"], repo)
        report = json.loads((repo / "report.json").read_text(encoding="utf-8"))
        check("promotion: the flag widens whatever base the caller passed",
              code == 0
              and report["range_base"] == rev(repo, "rev-parse", "v0.1.0^{commit}")
              and "reviewed range boundary" in report["range_base_source"], f"{code} {err} {report}")


def test_the_candidate_own_tag_is_not_the_range_boundary():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        # the candidate's own version, tagged at the failed candidate: a
        # boundary has to be BELOW the release it judges
        git(repo, "tag", "v0.2.0", "HEAD^1")
        base, source = resolve_range(repo)
        check("promotion: the tag of the candidate's own version is skipped",
              base == rev(repo, "rev-parse", "v0.1.0^{commit}")
              and source == "reviewed range boundary",
              f"{base} {source}")


def test_a_tag_of_a_newer_release_is_not_the_range_boundary():
    """A tag at or above the version being judged is not a boundary of its
    range, whoever pushed it and wherever it points.
    """
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        git(repo, "tag", "v0.3.0", "HEAD^1")
        base, source = resolve_range(repo)
        check("promotion: a tag of a later release is skipped",
              base == rev(repo, "rev-parse", "v0.1.0^{commit}")
              and source == "reviewed range boundary",
              f"{base} {source}")


def test_a_tag_that_is_not_in_the_history_is_not_the_range_boundary():
    """A published tag on an unmerged branch did not end any release that this
    range contains.
    """
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        git(repo, "checkout", "-b", "side/unmerged", "v0.1.0")
        (repo / "side.txt").write_text("side\n", encoding="utf-8")
        commit_all(repo, "chore: a release nobody merged")
        git(repo, "tag", "v0.1.5")
        git(repo, "checkout", "master")
        base, source = resolve_range(repo)
        check("promotion: a tag off the merged history is skipped",
              base == rev(repo, "rev-parse", "v0.1.0^{commit}")
              and source == "reviewed range boundary",
              f"{base} {source}")


def test_the_reviewed_pin_starts_the_range_while_no_tag_exists():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        published = rev(repo, "rev-parse", "v0.1.0^{commit}")
        git(repo, "tag", "-d", "v0.1.0")
        _set_pin(repo, published)
        base, source = resolve_range(repo)
        check("promotion: with no published tag the reviewed pin names the start",
              base == published and "reviewed range boundary" in source,
              f"{base} {source}")


def test_a_promotion_without_a_boundary_cannot_run():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        git(repo, "tag", "-d", "v0.1.0")
        _set_pin(repo, None)
        code, out, err = run_gates(["version", "--base", "HEAD^1", "--promotion"],
                                   repo)
        check("promotion: no tag and no reviewed pin is a cannot-run, not a guess",
              code == 2 and "range_boundary" in err, f"{code} {err}")


def test_a_boundary_pin_of_another_checkout_cannot_run():
    """A pin that is not a commit of this checkout makes rev-list answer
    'unknown revision', which is not a decision about the candidate.
    """
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        git(repo, "tag", "-d", "v0.1.0")  # the pin is the only boundary left
        elsewhere = Path(tmp) / "elsewhere"
        elsewhere.mkdir()
        git(repo, "init", "-b", "main", str(elsewhere))
        git(elsewhere, "config", "user.email", "t@example.invalid")
        git(elsewhere, "config", "user.name", "t")
        (elsewhere / "VERSION").write_text("0.0.9\n", encoding="utf-8")
        commit_all(elsewhere, "chore: an unrelated history")
        for pin in (rev(elsewhere, "rev-parse", "HEAD"),
                    "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"):
            _set_pin(repo, pin)
            code, out, err = run_gates(
                ["version", "--base", "HEAD^1", "--promotion"], repo)
            check(f"promotion: a pin that is not a commit of this checkout "
                  f"cannot run ({pin[:8]})", code == 2
                  and "not a commit of this checkout" in err, f"{code} {err}")


def test_a_boundary_pin_off_the_judged_history_cannot_run():
    """A pin that is not an ancestor of the PR base cannot delimit the range
    the gate is being asked to judge.
    """
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        git(repo, "tag", "-d", "v0.1.0")  # the pin is the only boundary left
        _set_pin(repo, rev(repo, "rev-parse", "HEAD^2"))
        code, out, err = run_gates(["version", "--base", "HEAD^1", "--promotion"],
                                   repo)
        check("promotion: a pin that is not an ancestor of the base cannot run",
              code == 2 and "not an ancestor of the candidate's base" in err,
              f"{code} {err}")


def test_a_promotion_needs_a_stable_version_to_judge():
    """Without a version there is no 'below the candidate' question, and a
    prerelease is not a promotion candidate.
    """
    for version, expected in (("", "VERSION"),
                              ("0.2.0-rc.1", "prerelease")):
        with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
            repo = promotion_repo(tmp)
            (repo / "VERSION").write_text(version + "\n", encoding="utf-8")
            commit_all(repo, "chore: the version of the candidate")
            code, out, err = run_gates(["version", "--base", "HEAD^1",
                                        "--promotion"], repo)
            check(f"promotion: a candidate version of {version!r} cannot run",
                  code == 2 and expected in err, f"{code} {err}")


def test_explicit_released_baseline():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        manifest = repo / "scripts/release_contract_baseline.json"
        manifest.write_text(json.dumps(released_manifest()),
                            encoding="utf-8")

        base, source = resolve_range(repo)
        check("promotion: reviewed released baseline is selected",
              base == rev(repo, "rev-parse", "v0.1.0^{commit}"),
              source)

        git(repo, "tag", "-f", "v0.1.0", "HEAD^1")
        code, out, err = run_gates(
            ["version", "--base", "HEAD^1", "--promotion"], repo)
        check("promotion: mismatched baseline VERSION fails closed",
              code == 2 and "VERSION mismatch" in err, err)

        git(repo, "tag", "-d", "v0.1.0")
        code, out, err = run_gates(
            ["version", "--base", "HEAD^1", "--promotion"], repo)
        check("promotion: missing released baseline fails closed",
              code == 2, err)


def test_upgrade_judges_the_whole_release_range():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = promotion_repo(tmp)
        code, out, err = run_gates(["upgrade", "--base", "HEAD^1", "--promotion",
                                    "--constraints", "constraints.json",
                                    "--report", "report.json"], repo)
        check("upgrade: the retry of a failed promotion is green", code == 0, err)
        report = json.loads((repo / "report.json").read_text(encoding="utf-8"))
        check("upgrade: its range is the release range too",
              report["range_base"] == rev(repo, "rev-parse", "v0.1.0^{commit}")
              and report["new_migrations"] == ["notify.0002_the_candidate_adds",
                                               "notify.0003_the_correction_adds"],
              json.dumps(report))


def destructive_promotion_repo(tmp):
    """promotion_repo() where the migration the RELEASE added drops a column
    and its ledger entry was approved with the release. The corrective merge
    adds no migration, which is the shape that made a reviewed exception look
    stale to a gate that only saw the correction.
    """
    repo = make_repo(tmp)
    _set_pin(repo, rev(repo, "rev-parse", "HEAD"))
    git(repo, "branch", "master")
    git(repo, "tag", "v0.1.0", "master")
    branch_from_develop(repo, "feature/candidate")
    (repo / "VERSION").write_text("0.2.0\n", encoding="utf-8")
    add_migration(repo, "0002_the_candidate_drops",
                  ops="        migrations.RemoveField("
                      "model_name='x', name='y'),\n")
    (repo / "scripts" / "release_contract_exceptions.json").write_text(
        json.dumps({"exceptions": [{
            "id": "D1", "kind": "destructive-migration",
            "target": "notify.0002_the_candidate_drops: RemoveField x/y",
            "refs": ["#1933"], "note": "approved with the release"}]}),
        encoding="utf-8")
    commit_all(repo, "feat!: the candidate drops a column")
    git(repo, "checkout", "master")
    git(repo, "merge", "--no-ff", "-m", "Merge pull request #1933 from a/b",
        "feature/candidate")
    git(repo, "checkout", "develop")
    _set_notes(repo, "notify.0002_the_candidate_drops")
    commit_all(repo, "docs: the migration notes of the range")
    git(repo, "checkout", "master")
    git(repo, "merge", "--no-ff", "-m", "Merge pull request #1936 from a/b",
        "develop")
    return repo


def test_a_release_exception_is_not_stale_on_a_promotion():
    """The review's second blocking case: the corrective promotion adds no
    migration, so a gate that judged only the correction called the release's
    approved destructive migration stale and failed a change that had already
    been reviewed.
    """
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = destructive_promotion_repo(tmp)
        code, out, err = run_gates(["upgrade", "--base", "HEAD^1",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a corrective PR retains a valid historical approval",
              code == 0, f"{code} {err}")
        code, out, err = run_gates(["upgrade", "--base", "HEAD^1", "--promotion",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: judging the whole release range sees the approved drop",
              code == 0, err)
        # an exception for a migration the release never added is still stale
        (repo / "scripts" / "release_contract_exceptions.json").write_text(
            json.dumps({"exceptions": [{
                "id": "D2", "kind": "destructive-migration",
                "target": "notify.0099_ghost: RemoveField x/y",
                "refs": ["#1933"], "note": "gone"}]}), encoding="utf-8")
        commit_all(repo, "docs: an exception of a migration nobody added")
        code, out, err = run_gates(["upgrade", "--base", "HEAD^1", "--promotion",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: widening the range does not make an out-of-range "
              "exception pass", code == 1 and "stale" in err, f"{code} {err}")


# ---------------------------------------------------------------- upgrade gate


def test_upgrade_clean_migration_passes():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp)
        branch_from_develop(repo)
        add_migration(repo, "0007_a_new_column")
        commit_all(repo, "feat: a new column")
        code, out, err = run_gates(
            ["upgrade", "--base", "develop", "--constraints",
             "constraints.json"], repo)
        check("upgrade: a new migration with real operations passes",
              code == 0, err)


def test_upgrade_fake_migration_fails_then_marked_passes():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp)
        branch_from_develop(repo)
        add_migration(repo, "0007_a_hollow_node", ops=EMPTY_OPS)
        commit_all(repo, "chore: a node that changes nothing")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a new empty migration is a fake and fails",
              code == 1 and "fake migration" in err, err)

        path = repo / "backend" / "notify" / "migrations" / "0007_a_hollow_node.py"
        path.write_text(path.read_text(encoding="utf-8").replace(
            "from django.db",
            "# release-gates: empty-operations -- refs #1583\nfrom django.db",
        ), encoding="utf-8")
        commit_all(repo, "chore: approve the placeholder in the file")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: the reviewed marker makes the placeholder legitimate",
              code == 0, err)


def test_upgrade_noop_runpython_is_fake():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp)
        branch_from_develop(repo)
        add_migration(repo, "0007_silent",
                      ops="        migrations.RunPython("
                          "migrations.RunPython.noop, "
                          "migrations.RunPython.noop),\n")
        commit_all(repo, "chore: a noop pretending to migrate")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a noop-only RunPython is a fake migration",
              code == 1 and "fake migration" in err, err)


def test_upgrade_destructive_needs_approval():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp, changelog_notes=False)
        branch_from_develop(repo)
        add_migration(repo, "0007_drop_a_column",
                      ops="        migrations.RemoveField("
                          "model_name='x', name='y'),\n")
        commit_all(repo, "feat!: drop a column")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a destructive operation without review fails",
              code == 1 and "destructive change without approval" in err
              and "RemoveField" in err, err)

        target = "notify.0007_drop_a_column: RemoveField x/y"
        (repo / "scripts" / "release_contract_exceptions.json").write_text(
            json.dumps({"exceptions": [{
                "id": "D1", "kind": "destructive-migration",
                "target": target, "refs": ["#1583"], "note": "approved"}]}),
            encoding="utf-8")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: the ledger entry with refs approves it",
              code == 0, err)

        # a blanket waiver of the whole kind is not a reviewable entry
        (repo / "scripts" / "release_contract_exceptions.json").write_text(
            json.dumps({"exceptions": [{
                "id": "D3", "kind": "destructive-migration",
                "target": "*", "refs": ["#1583"]}]}), encoding="utf-8")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a '*' destructive target cannot run - one approved "
              "drop is not approval for every future one",
              code == 2 and "wildcard" in err, err)

        # the bounded prefix stays legal here too
        (repo / "scripts" / "release_contract_exceptions.json").write_text(
            json.dumps({"exceptions": [{
                "id": "D4", "kind": "destructive-migration",
                "target": "notify.0007_*", "refs": ["#1583"]}]}),
            encoding="utf-8")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a bounded prefix target approves the migration it "
              "names", code == 0, err)

        # an exception for a migration nobody added is stale
        (repo / "scripts" / "release_contract_exceptions.json").write_text(
            json.dumps({"exceptions": [{
                "id": "D2", "kind": "destructive-migration",
                "target": "notify.0099_ghost: RemoveField x/y",
                "refs": ["#1"], "note": "gone"}]}), encoding="utf-8")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a stale destructive exception fails",
              code == 1 and "stale" in err, err)


def test_upgrade_protected_node_gone_fails():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp)
        branch_from_develop(repo)
        gone = repo / "backend" / "notify" / "migrations" / "0006_remove_backgroundprocess_threads.py"
        git(repo, "rm", "-q", str(gone.relative_to(repo)))
        # keep the graph legal: 0007 would parent on it - retime 0001 as leaf
        commit_all(repo, "chore: delete a protected node")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a deleted #1180 protected node fails",
              code == 1 and "protected node" in err, err)


def test_upgrade_retired_app_named_again():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp)
        branch_from_develop(repo)
        (repo / "backend" / "MrMap" / "settings.py").write_text(
            (repo / "backend" / "MrMap" / "settings.py").read_text(
                encoding="utf-8").rstrip()
            + "\nINSTALLED_APPS.append(\"django_celery_results\")\n",
            encoding="utf-8")
        commit_all(repo, "chore: bring the package back")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a retired app named as a Django app again fails",
              code == 1 and "django_celery_results" in err, err)
        # and documentation ABOUT the retired app is not a hit
        settings = repo / "backend" / "MrMap" / "settings.py"
        settings.write_text(
            (repo / "backend" / "MrMap" / "settings.py").read_text(
                encoding="utf-8").replace(
                "INSTALLED_APPS.append(\"django_celery_results\")",
                "# django_celery_results was retired by #1180"),
            encoding="utf-8")
        commit_all(repo, "docs: prose is not a dependency")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: prose about the retired app stays green", code == 0, err)


def test_upgrade_graph_conflict_caught():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = make_repo(tmp)
        branch_from_develop(repo)
        add_migration(repo, "0007_a", deps=[("notify", "0001_initial")])
        add_migration(repo, "0007_b", deps=[("notify", "0001_initial")])
        commit_all(repo, "feat: two leaves of one app")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: two leaves of one app fail the reused graph gate",
              code == 1 and "leaves" in err, err)


def reset_repo(tmp, version="0.1.0", baseline_manifest=None):
    """make_repo() where the notify history was REBUILT the way #1849 did it:
    both old nodes are deleted and one new node with a NEW name replaces them
    (a rebuilt chain whose nodes kept their old names shows git no deletion -
    that shape is the protected nodes' and the graph gate's, not this one).
    The fixture's constraints protect only the surviving node, so what is left
    to judge is the reset itself."""
    repo = make_repo(tmp, version=version)
    if baseline_manifest is not None:
        (repo / "scripts" / "release_contract_baseline.json").write_text(
            json.dumps(baseline_manifest), encoding="utf-8")
    branch_from_develop(repo)
    mig = repo / "backend" / "notify" / "migrations"
    git(repo, "rm", "-q", str(
        (mig / "0001_initial.py").relative_to(repo)))
    git(repo, "rm", "-q", str(
        (mig / "0006_remove_backgroundprocess_threads.py").relative_to(repo)))
    mig.mkdir(parents=True, exist_ok=True)  # git rm removes the empty dir
    (mig / "0001_rebuilt.py").write_text(
        migration("notify", "0001_rebuilt", [], ADD_FIELD), encoding="utf-8")
    (repo / "constraints.json").write_text(json.dumps({
        "oldest_supported_baseline": "x",
        "marker_migration": "notify/0001_rebuilt",
        "protected_nodes": ["notify/0001_rebuilt"],
        "retired_apps": ["django_celery_results"]}), encoding="utf-8")
    commit_all(repo, "feat!: rebuild the notify history")
    return repo


def reset_ledger(target="notify.*"):
    return {"exceptions": [{
        "id": "R1", "kind": "migration-reset", "target": target,
        "refs": ["#1849"], "note": "rebuilt on review"}]}


def test_upgrade_history_reset_pre_1_x():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = reset_repo(tmp)
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: deleted migration nodes without a ledger entry fail",
              code == 1 and "migration history reset without approval" in err
              and "notify.0001_initial" in err
              and "notify.0006_remove_backgroundprocess_threads" in err, err)

        (repo / "scripts" / "release_contract_exceptions.json").write_text(
            json.dumps(reset_ledger("registry.*")), encoding="utf-8")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a reset entry for another app does not cover it",
              code == 1 and "migration history reset without approval" in err,
              err)

        (repo / "scripts" / "release_contract_exceptions.json").write_text(
            json.dumps(reset_ledger("notify.*")), encoding="utf-8")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: the reviewed migration-reset entry approves the reset",
              code == 0, err)
        # the entry is exempt from the staleness scan although no on-disk
        # finding can reproduce it - the pass above already proves it did not
        # fail as stale; the report names the deleted nodes
        code, out, err = run_gates(
            ["upgrade", "--base", "develop", "--constraints",
             "constraints.json", "--report", "report.json"], repo)
        report = json.loads((repo / "report.json").read_text(encoding="utf-8"))
        check("upgrade: the report names the deleted nodes of the reset",
              code == 0 and report["deleted_migrations"] == [
                  "notify.0001_initial",
                  "notify.0006_remove_backgroundprocess_threads"],
              json.dumps(report))


def test_upgrade_history_reset_same_major_fails():
    """At or above 1.0.0 a reset is only legal AT a major transition - a
    MINOR inside a major must preserve the history its deployments recorded."""
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = reset_repo(tmp, version="2.1.0",
                          baseline_manifest=released_manifest(
                              version="2.0.0", source="v2.0.0"))
        (repo / "scripts" / "release_contract_exceptions.json").write_text(
            json.dumps(reset_ledger("notify.*")), encoding="utf-8")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a reset inside one major fails even when reviewed",
              code == 1 and "not authorised" in err and "share major 2" in err,
              err)


def test_upgrade_history_reset_major_transition_passes():
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = reset_repo(tmp, version="2.0.0",
                          baseline_manifest=released_manifest(
                              version="1.9.0", source="v1.9.0"))
        (repo / "scripts" / "release_contract_exceptions.json").write_text(
            json.dumps(reset_ledger("notify.*")), encoding="utf-8")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a reset at a major transition is permitted",
              code == 0, err)


def test_upgrade_history_reset_without_baseline_fails_closed():
    """Pre-baseline mode has no released version to decide the transition
    against; above 1.0.0 that is a cannot-decide, and the gate decides
    AGAINST the candidate."""
    with tempfile.TemporaryDirectory(prefix="rg-repo-") as tmp:
        repo = reset_repo(tmp, version="2.1.0")
        (repo / "scripts" / "release_contract_exceptions.json").write_text(
            json.dumps(reset_ledger("notify.*")), encoding="utf-8")
        code, out, err = run_gates(["upgrade", "--base", "develop",
                                    "--constraints", "constraints.json"], repo)
        check("upgrade: a reset above 1.0.0 with no released baseline "
              "fails closed",
              code == 1 and "not authorised" in err
              and "no released baseline" in err, err)


def main():
    for fn in (
            test_api_identical_is_green,
            test_api_removed_operation_needs_review,
            test_api_stale_exception_fails,
            test_api_surface_findings,
            test_api_params_and_status,
            test_api_additive_counts,
            test_api_modes,
            test_api_stale_candidate_refused,
            test_api_ledger_validation,
            test_api_ref_resolution,
            test_version_empty_range,
            test_version_missing_unreleased_heading,
            test_changelog_heading_boundaries,
            test_current_changelog_shape_is_accepted,
            test_committed_baseline_and_ledger_are_valid,
            test_version_migration_needs_a_note,
            test_version_required_config_needs_a_note,
            test_version_breaking_needs_a_breaking_line,
            test_version_bump_policy,
            test_version_breaking_0_x_minor_reading_still_owes_the_minor_bump,
            test_version_equal_and_backwards,
            test_a_released_baseline_naming_the_wrong_tag_is_refused,
            test_semver_precedence_not_dot_splitting,
            test_version_prerelease_candidate,
            test_version_baseline_must_be_stable,
            test_promotion_retry_judges_the_whole_release_range,
            test_promotion_retry_still_demands_the_candidate_notes,
            test_the_promotion_mode_is_said_by_the_caller,
            test_the_candidate_own_tag_is_not_the_range_boundary,
            test_a_tag_of_a_newer_release_is_not_the_range_boundary,
            test_a_tag_that_is_not_in_the_history_is_not_the_range_boundary,
            test_the_reviewed_pin_starts_the_range_while_no_tag_exists,
            test_a_promotion_without_a_boundary_cannot_run,
            test_a_boundary_pin_of_another_checkout_cannot_run,
            test_a_boundary_pin_off_the_judged_history_cannot_run,
            test_a_promotion_needs_a_stable_version_to_judge,
            test_explicit_released_baseline,
            test_upgrade_judges_the_whole_release_range,
            test_a_release_exception_is_not_stale_on_a_promotion,
            test_upgrade_clean_migration_passes,
            test_upgrade_fake_migration_fails_then_marked_passes,
            test_upgrade_noop_runpython_is_fake,
            test_upgrade_destructive_needs_approval,
            test_upgrade_protected_node_gone_fails,
            test_upgrade_retired_app_named_again,
            test_upgrade_graph_conflict_caught,
            test_upgrade_history_reset_pre_1_x,
            test_upgrade_history_reset_same_major_fails,
            test_upgrade_history_reset_major_transition_passes,
            test_upgrade_history_reset_without_baseline_fails_closed,
    ):
        fn()

    failed = 0
    for name, ok, detail in RESULTS:
        if not ok:
            failed += 1
        print(f"{'PASS' if ok else 'FAIL'}  {name}"
              + (f"  [{detail[:400]}]" if detail and not ok else ""))
    print(f"{len(RESULTS) - failed}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
