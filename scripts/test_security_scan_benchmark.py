#!/usr/bin/env python3
"""Offline guard for the #1971 scanner benchmark (docs/source/development).

This suite checks the *record*, not the scanners. It never runs a scanner, never
starts a container and never touches the network - there is no ``subprocess``
import here, and a future edit that adds one should be treated as the suite
stopping being a guard and becoming a second orchestrator, which #1971 rules
out. What it holds to account is the case matrix under
``docs/source/development/evidence/`` and the page that renders it:

*   the matrix stays parseable and every case keeps a complete answer key, so a
    later run has something to be graded against;
*   no case claims a measurement while the fixture says no scanner was executed,
    which is the honesty condition the page states as ``not_run``;
*   the specimen digests and counts stay what was measured, because the whole
    answer key is only valid for that one artifact;
*   the specimen's own SBOM keeps omitting Brotli, which is the premise of the
    recommendation - if upstream ever ships an honest SBOM, this page's premise
    has to be re-derived rather than quietly kept;
*   the Trivy pin cannot drift from the monitoring workflow's pin, so a verdict
    here still describes the scanner that actually runs in CI;
*   no vulnerable artifact is committed as "evidence";
*   the page and the matrix cannot drift apart: every case ID and every ``not_run``
    row of the fixture appears in the page, and the page stays in the toctree.

The classification of an observation is decided in exactly one place,
``classify`` below; the fixture records facts and the answer key, and the key is
checked against that function rather than trusted. A report only becomes an
observation at all when it is a valid JSON object of a supported format AND
names, inside one analyzed record, every coverage probe the case registered:
a malformed, empty, unsupported or unscanned result is ungradeable, never a
passing control, because a scan that provably did not look is exactly the
failure this benchmark exists to catch. The ``--score`` handoff is itself
guarded offline against synthetic reports, so the commands and the scorer
cannot disagree about filenames, formats or coverage without a red check.

Run from the repository root:
    python3 scripts/test_security_scan_benchmark.py                  # the checks
    python3 scripts/test_security_scan_benchmark.py --plan           # the commands
    python3 scripts/test_security_scan_benchmark.py --plan --work DIR
    python3 scripts/test_security_scan_benchmark.py --score DIR      # grade reports
    python3 scripts/test_security_scan_benchmark.py --regression DIR # repeatable run
The ``--regression`` run is the #1975 layer: it grades a directory of reports the
way ``--score`` does but also reports expected against observed, the true/false
positive/negative and unsupported tally, the run's provenance (tool versions and
the vulnerability-database timestamp) and the fixture identity; it refuses to
call a run clean unless a deliberately broken detection inside it is caught and
every graded report is the file the answer key names, and it warns when the
provenance dates the directory to an earlier run.
Exit 0 when every check passes, 1 with the failed ones listed.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "docs" / "source" / "development" / "evidence"
FIXTURE = EVIDENCE / "security-scan-benchmark-1971.json"
PAGE = ROOT / "docs" / "source" / "development" / "security-scanner-benchmark.rst"
INDEX = ROOT / "docs" / "source" / "development" / "index.rst"
WORKFLOW = ROOT / ".github" / "workflows" / "vulnerability-monitoring.yml"
DOCKERFILE = ROOT / "docker" / "backend" / "alpine.Dockerfile"
REQUIREMENTS = ROOT / "backend" / ".requirements" / "base.txt"

SCHEMA = "mrmap.security-scan-benchmark/case-matrix/1"
CVE = "CVE-2026-111497"

#: The specimen as measured on 2026-12-15. A digest here is the reason the answer
#: key is valid at all: the bundled-library inventory below is what an SBOM-only
#: scan of this exact artifact fails to name.
SPECIMEN = {
    "filename": "pillow-13.0.0-cp313-cp313-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl",
    "sha256": "5f56499c1a74d2b862beb0c33b8016f99d095858455df9d21583bbbc1c15b582",
    "bytes": 7142544,
    "entry_count": 144,
    "requires_python": ">=3.11",
    "bundled_bytes": 14686786,
    "extension_modules": 8,
}
#: the shared libraries the wheel ships: the inventory an honest SBOM would have
#: to name, against which the two components of the embedded SBOM are counted
BUNDLED_FILES = 18
BROTLI_FILES = {
    "libbrotlicommon-53534446.so.1.2.0":
        "72c1ab487e4bd44c906336747bf1926cbf5f164f9d05e0b4fd18b7d8d113b7fe",
    "libbrotlidec-7e5462ba.so.1.2.0":
        "1b497acc3d8d8e1fc286088f0c288be7c0c54bf5a8fa94b12b23e54de205d48c",
}
TAXONOMY = {"true_positive", "false_positive", "false_negative", "unknown",
            "not_scanned_is_not_clean"}
COUNT_KEYS = {"true_positive", "false_positive", "false_negative", "unknown"}
CASE_IDS = [f"C{index}" for index in range(1, 13)]

#: The one rule that turns what a tool did into a label. It lives here and nowhere
#: else: the fixture stores the ground truth of each target and the answer key
#: derived from it, and the key is validated against this table.
CLASSIFICATION = {
    "present_and_vulnerable": {"finding": "true_positive", "no_finding": "false_negative"},
    "present_and_fixed": {"finding": "false_positive", "no_finding": "true_positive"},
    "not_installed": {"finding": "false_positive", "no_finding": "true_positive"},
}

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}: {detail}")
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}"
          + (f"  - {detail}" if detail and not ok else ""))


def classify(case: dict, observation: str, evidence: dict | None = None) -> str:
    """The label for what a tool reported about a target of known ground truth.

    An observation is ``finding`` or ``no_finding``; ``manual``, a target with
    no ground truth and every ungradeable report are ``unknown`` because
    nothing was compared. Required evidence that is absent, unparseable or
    older than the case allows is also ``unknown``: a clean result nobody can
    date is not a clean result.
    """
    evidence = evidence or {}
    if observation in UNGRADEABLE:
        return "unknown"
    if observation == "manual" or case["ground_truth"] is None:
        return "unknown"
    for name in case["evidence_required"] or []:
        value = evidence.get(name)
        if not value:
            return "unknown"
        limit = (case["evidence_max_age_days"] or {}).get(name)
        if limit:
            try:
                recorded = datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
            except ValueError:
                return "unknown"
            if (date.today() - recorded).days > int(limit):
                return "unknown"
    return CLASSIFICATION[case["ground_truth"]][observation]


def load_fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def workflow_pin() -> str:
    match = re.search(r"TRIVY_IMAGE:\s*(\S+)", WORKFLOW.read_text(encoding="utf-8"))
    return match.group(1) if match else ""


# ------------------------------------------------------------------ fixture ---
def test_matrix_is_a_complete_answer_key() -> None:
    matrix = load_fixture()
    check("the matrix carries its schema and issue",
          matrix.get("schema") == SCHEMA and matrix.get("issue") == 1971,
          str(matrix.get("schema")))
    check("the matrix states what was and was not measured",
          {"what_was_measured", "what_was_not_measured", "scanner_runs_executed",
           "go_no_go"} <= set(matrix.get("measurement_status", {})))
    check("the taxonomy defines every label the cases may use",
          {entry["label"] for entry in matrix.get("taxonomy", [])} == TAXONOMY,
          str({entry.get("label") for entry in matrix.get("taxonomy", [])}))

    cases = matrix["cases"]
    check("the matrix holds exactly the twelve documented cases",
          [case["id"] for case in cases] == CASE_IDS,
          str([case.get("id") for case in cases]))
    required = {"id", "class", "tool", "tool_pin", "target", "command",
                "expected_finding", "ground_truth", "expected_observation",
                "expected_classification", "failure_mode", "expected_reason",
                "signal", "report_file", "evidence_required", "verdict",
                "counts", "analyzed_components", "duration_seconds"}
    missing = sorted({f"{case.get('id')}: {field}" for case in cases
                      for field in required - set(case)})
    check("every case carries its complete answer key", not missing, "; ".join(missing))
    check("every case names its target and the tool that reads it",
          all(case["target"] and case["tool"] for case in cases))
    check("a case with a report has a command and a report file",
          all(case["command"] and case["report_file"] for case in cases
              if case["report_file"])
          and all(case["manual_check"] and not case["command"] for case in cases
                  if not case["report_file"]))
    observations = {"finding", "no_finding", "manual"}
    check("the classification vocabulary of the cases is the taxonomy",
          {case["expected_classification"] for case in cases}
          | {case["expected_observation"] for case in cases} <= TAXONOMY | observations,
          str({case["expected_classification"] for case in cases}))
    check("every case records its counts against the four measured labels",
          all(set(case["counts"]) == COUNT_KEYS for case in cases))

    drift = [f"{case['id']}: {classify(case, case['expected_observation'])}"
             f" != {case['expected_classification']}"
             for case in cases
             if classify(case, case["expected_observation"])
             != case["expected_classification"]]
    check("the answer key follows the one classification rule", not drift, "; ".join(drift))
    check("the graded-with-evidence key follows the same rule",
          all(case["expected_classification_with_evidence"]
              == classify(case, case["expected_observation"],
                          {name: "2026-12-15" for name in case["evidence_required"] or []})
              for case in cases if case.get("expected_classification_with_evidence")))
    check("a case whose verdict depends on database freshness says so",
          [case["id"] for case in cases if case["expected_classification"] == "unknown"]
          == ["C8", "C12"],
          str([case["id"] for case in cases if case["expected_classification"] == "unknown"]))
    check("the false positive probes name the noise they probe for",
          {case["id"] for case in cases if case["failure_mode"] == "false_positive"}
          >= {"C10", "C11"})
    check("the signals to look for are recorded per case",
          all(set(case["signal"]) == {"must_report", "must_not_report"}
              and (case["signal"]["must_report"] or case["signal"]["must_not_report"])
              for case in cases if case["report_file"])
          and all(not case["signal"]["must_report"] and not case["signal"]["must_not_report"]
                  for case in cases if not case["report_file"]))


def test_the_record_does_not_claim_measurements() -> None:
    matrix = load_fixture()
    status = matrix["measurement_status"]
    cases = matrix["cases"]
    if status["scanner_runs_executed"]:
        check("an executed matrix has no unrun row",
              all(case["verdict"] != "not_run" for case in cases),
              ", ".join(case["id"] for case in cases if case["verdict"] == "not_run"))
        check("an executed matrix has counts and durations everywhere",
              all(all(isinstance(value, int) and value >= 0
                      for value in case["counts"].values())
                  and isinstance(case["duration_seconds"], (int, float))
                  for case in cases))
        check("an executed matrix has settled the go/no-go",
              not status["go_no_go"].startswith("outstanding"))
        return
    check("no case claims a result while no scanner ran",
          all(case["verdict"] == "not_run" for case in cases),
          ", ".join(case["id"] for case in cases if case["verdict"] != "not_run"))
    check("an unrun case has no counts, duration or component figure",
          all(all(value is None for value in case["counts"].values())
              and case["duration_seconds"] is None
              for case in cases))
    check("every unrun case says why it was not run",
          all(case.get("not_run_reason") for case in cases if case["verdict"] == "not_run"))
    check("the missing measurements are named, not hidden",
          len(status["what_was_not_measured"]) >= 3
          and any("duration" in line.lower() for line in status["what_was_not_measured"]))
    check("the go/no-go is recorded as outstanding until the rows are filled",
          status["go_no_go"].startswith("outstanding"))
    check("the reason for the missing runs is stated",
          len(status["scanner_runs_reason"]) > 40)


def test_the_measured_specimen_is_still_the_one_being_described() -> None:
    matrix = load_fixture()
    specimen = matrix["specimen"]
    check("the specimen is the measured wheel",
          all(specimen[key] == value for key, value in SPECIMEN.items()),
          ", ".join(key for key, value in SPECIMEN.items() if specimen[key] != value))
    check("the specimen digest is a full sha256",
          re.fullmatch(r"[0-9a-f]{64}", specimen["sha256"]) is not None)
    bundled = specimen["bundled_shared_libraries"]
    check("the bundled inventory matches the archive",
          len(bundled) == BUNDLED_FILES
          and sum(entry["bytes"] for entry in bundled) == SPECIMEN["bundled_bytes"],
          f"{len(bundled)} files, {sum(entry['bytes'] for entry in bundled)} bytes")
    check("the bundled digests are the measured ones",
          all(entry["sha256"] == BROTLI_FILES[entry["file"]]
              for entry in bundled if entry["file"] in BROTLI_FILES)
          and all(re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) for entry in bundled))
    brotli = [entry["file"] for entry in bundled if entry["file"].startswith("libbrotli")]
    check("both vulnerable decoders are inventoried at 1.2.0",
          sorted(brotli) == sorted(BROTLI_FILES)
          and all(entry["soname_version"] == "1.2.0" for entry in bundled
                  if entry["file"].startswith("libbrotli")),
          str(brotli))
    check("the decoder is reached only through another bundled library",
          any(entry["file"].startswith("libfreetype")
              and entry.get("pulls_in") == "libbrotlidec.so.1" for entry in bundled))
    sbom = specimen["embedded_sbom"]
    check("the embedded SBOM is the measured auditwheel document",
          sbom["spec_version"] == "1.4"
          and sbom["generator"] == "auditwheel 6.8.2"
          and sbom["path"].endswith("sboms/auditwheel.cdx.json"))
    check("the embedded SBOM still omits the vulnerable decoder",
          not any("brotli" in component.lower() for component in sbom["components"])
          and any("brotli" in omitted.lower() for omitted in sbom["omits"]),
          str(sbom["components"]))
    check("the SBOM blind spot is still a count of components against files",
          sbom["component_count"] == len(sbom["components"])
          and sbom["bundled_files_present"] == BUNDLED_FILES
          and sbom["bundled_files_named"] < BUNDLED_FILES
          and sbom["bundled_files_named"] == 1)
    check("the blind spot is stated as the consequence it is",
          "sbom" in sbom["consequence"].lower())

    control = matrix["control"]
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    base = re.search(r"^FROM\s+(\S+)", dockerfile, re.MULTILINE).group(1)
    check("the patched control is the image the Dockerfile builds",
          control["base_image"] == base
          and control["dockerfile"] == "docker/backend/alpine.Dockerfile",
          f"{control['base_image']} vs {base}")
    check("the control really links the fixed Brotli from the distribution",
          "brotli-libs>=1.2.1" in dockerfile and "--no-binary=Pillow" in dockerfile)
    pinned = re.findall(r"^Pillow==(\S+)$", REQUIREMENTS.read_text(encoding="utf-8"),
                        re.MULTILINE)
    check("the pinned Pillow is the one the control builds from source",
          pinned == ["13.0.0"]
          and control["pinned_dependency"].startswith("Pillow==13.0.0"),
          str(pinned))
    check("the Alpine fixed version is the recorded one",
          control["alpine_brotli"]["secfixes"].get("1.2.1-r0") == [CVE])
    check("the control is identified by what it is built from, not a stale digest",
          control["image_digest"] is None and bool(control["image_digest_note"]))

    probe = matrix["false_positive_case"]
    check("the false positive probe is the vendored-copy mechanism",
          "vendor.txt" in probe["mechanism"] and "setuptools==70.3.0" in probe["mechanism"]
          and "issue-supplied" in probe["note"])

    tool = matrix["vulnerability_under_test"]
    check("the CVE under test is corroborated, not asserted",
          tool["cve"] == CVE and len(tool["confirmation"]) >= 3)


def test_the_pins_and_tools_match_the_repository_and_their_projects() -> None:
    matrix = load_fixture()
    pin = workflow_pin()
    check("the monitoring workflow still pins a Trivy image by digest",
          pin.startswith("aquasec/trivy@sha256:") and len(pin) > 40, pin)
    check("the matrix quotes the same Trivy image the workflow runs",
          matrix["identity_pins"]["trivy_image"] == pin,
          f"{matrix['identity_pins']['trivy_image']} vs {pin}")
    drifted = [case["id"] for case in matrix["cases"]
               if case["tool"].startswith("trivy") and case["tool_pin"] != pin]
    check("every Trivy case is pinned to the workflow's image", not drifted,
          ", ".join(drifted))
    published = matrix["identity_pins"]["published_release"]
    check("the published release the workflow scans is named with its digests",
          all(re.fullmatch(r"sha256:[0-9a-f]{64}", published[name]) is not None
              for name in ("mrmap_backend", "mrmap_frontend")),
          str(published))

    tools = {tool["id"]: tool for tool in matrix["tools"]}
    check("every candidate the issue names is evaluated",
          {"trivy", "syft+grype", "cve-bin-tool", "osv-scanner", "earlylight", "auditwheel"}
          == set(tools), str(sorted(tools)))
    scanners = {key: tool for key, tool in tools.items() if key != "auditwheel"}
    check("each scanner candidate records its release and its own coverage claim",
          all(tool.get("latest_release") and tool.get("documented_coverage")
              for tool in scanners.values()),
          ", ".join(key for key, tool in scanners.items()
                    if not (tool.get("latest_release") and tool.get("documented_coverage"))))
    check("the candidates that cannot see the class say so",
          all("blind_spot" in tools[key] for key
              in ("trivy", "syft+grype", "cve-bin-tool", "osv-scanner")))
    check("exactly one backbone and one recommended complement",
          [key for key, tool in tools.items() if tool["verdict"] == "backbone"] == ["trivy"]
          and len([key for key, tool in tools.items()
                   if tool["verdict"].startswith("recommended")]) == 1)
    check("the excluded and deferred candidates carry a reason",
          tools["cve-bin-tool"]["verdict"] == "excluded"
          and len(tools["cve-bin-tool"]["excluded_because"]) >= 3
          and tools["syft+grype"]["verdict"] == "deferred"
          and tools["syft+grype"]["deferred_because"])
    check("the complement's risk is recorded next to its strength",
          tools["earlylight"].get("risk") and tools["earlylight"].get("strength"))
    check("auditwheel is not presented as a scanner",
          tools["auditwheel"]["verdict"] == "not a scanner"
          and tools["auditwheel"].get("why_not_a_scanner"))
    check("no scanner is claimed to fingerprint Brotli without evidence",
          not any("brotli" in str(tools[key].get("documented_coverage", "")).lower()
                  for key in scanners if key != "earlylight"))


def test_nothing_vulnerable_is_committed_as_evidence() -> None:
    forbidden = {".whl", ".so", ".pyd", ".dll", ".dylib", ".zip", ".tar", ".tgz",
                 ".gz", ".exe", ".bin", ".o", ".a"}
    skip = {".git", "node_modules", "build", "_build", "locale", "__pycache__"}
    committed = sorted(path for path in EVIDENCE.rglob("*") if path.is_file())
    binaries = [path.name for path in committed if path.suffix in forbidden]
    check("no wheel, shared object or archive is committed as evidence", not binaries,
          ", ".join(binaries))
    unreadable = []
    for path in committed:
        data = path.read_bytes()
        if b"\0" in data:
            unreadable.append(path.name)
            continue
        if path.suffix == ".json":
            try:
                json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                unreadable.append(f"{path.name}: {error}")
    check("every evidence file is text and every JSON file parses", not unreadable,
          "; ".join(unreadable))
    tree = [path for path in ROOT.rglob("*")
            if path.is_file() and not (set(path.relative_to(ROOT).parts) & skip)]
    shipped = [path.relative_to(ROOT).as_posix() for path in tree
               if path.suffix in forbidden and "node_modules" not in path.parts]
    check("the repository carries no binary artifact anywhere", not shipped,
          ", ".join(shipped[:5]))
    check("the specimen wheel itself is not in the tree",
          not any(path.name == SPECIMEN["filename"] for path in tree))


def test_the_page_and_the_matrix_describe_each_other() -> None:
    matrix = load_fixture()
    check("the benchmark page exists", PAGE.is_file())
    page = PAGE.read_text(encoding="utf-8")
    check("the page carries its own label and the issue number",
          page.startswith(".. _security-scanner-benchmark:") and "#1971" in page)
    check("the page is reachable from the development toctree",
          re.search(r"^\s+security-scanner-benchmark$",
                    INDEX.read_text(encoding="utf-8"), re.MULTILINE) is not None)
    check("the page links the machine readable matrix",
          f":download:`{FIXTURE.name} <evidence/{FIXTURE.name}>`" in page
          and (EVIDENCE / FIXTURE.name).is_file())
    missing = [case["id"] for case in matrix["cases"]
               if not re.search(rf"^\s+\* - {case['id']}$", page, re.MULTILINE)]
    check("the page's ledger names every case of the matrix", not missing,
          ", ".join(missing))
    unrun = sum(1 for case in matrix["cases"] if case["verdict"] == "not_run")
    rows = re.findall(r"^\s+- not_run$", page, re.MULTILINE)
    check("the page's ledger shows the same number of unrun rows",
          len(rows) == unrun, f"{len(rows)} rows vs {unrun} cases")
    check("the page does not present itself as measured",
          "**not executed**" in page and "outstanding" in page.lower())
    check("the page states the not-scanned-is-not-clean rule",
          "analyzed component count" in page and "unknown" in page)
    check("the page names the classification it applies",
          all(label in page for label in TAXONOMY - {"not_scanned_is_not_clean"}))
    check("the page keeps the complementary detector gated on its own cases",
          "C4" in page and "C6" in page and "only if" in page)
    check("the page records the out-of-scope boundaries",
          all(phrase in page for phrase in
              ("no custom scanner", "no blanket ignore", "maintainer decision")))
    check("the page points at the section it complements, not a copy of it",
          ":ref:`development-code-quality`" in page)


def test_the_suite_cannot_become_an_orchestrator() -> None:
    """The guard has to stay a guard: no process, no container, no network."""
    body = Path(__file__).read_text(encoding="utf-8").split('"""', 2)[2]
    imports = [name for name in
               re.findall(r"^\s*(?:import|from)\s+([\w.]+)", body, re.MULTILINE)]
    #: what would make this guard an orchestrator; written as data, not imported
    forbidden = {"subprocess", "urllib", "httpx", "requests", "socket",
                 "asyncio", "shutil", "tempfile"}
    used = [name for name in imports
            if any(name == module or name.startswith(module + ".")
                   for module in forbidden)]
    check("this suite imports neither a process nor a network module", not used,
          ", ".join(used))
    check("the guard is built from the standard library it needs and nothing else",
          {"json", "re", "sys", "argparse"} <= {name.split(".")[0] for name in imports},
          str(sorted(imports)))


# --------------------------------------------------------------- plan/score ---
#: how the scratch directory is laid out, so the emitted commands and the
#: fetching commands on the page describe the same directories
LAYOUT = {"SPECIMEN_DIR": "specimen", "PIP_DIR": "pip",
          "IMAGE_DIR": "image", "REPORTS_DIR": "reports"}


def plan(work: Path | None) -> int:
    """Print the commands that produce the ledger rows, without running them.

    With a work directory the guard runs first: a plan is only emitted for a
    fixture whose answer key still checks out, because running the rows against a
    drifted artifact measures nothing.
    """
    if work is not None and run_checks() != 0:
        print("REFUSED  the fixture does not pass its own guard; fix the record "
              "before running the rows")
        return 1
    matrix = load_fixture()
    variables = sorted({name for case in matrix["cases"] if case["command"]
                        for name in re.findall(r"\$(\w+)", case["command"])})
    print("# Set before running the rows; the fixture is the authority on what "
          "each row must show.")
    for name in variables:
        if work is not None and name in LAYOUT:
            print(f"# export {name}={work / LAYOUT[name]}")
        else:
            print(f"# export {name}=...")
    if work is not None:
        print("\n# mkdir -p " + " ".join(f'"{work / sub}"'
                                         for sub in LAYOUT.values()))
    for case in matrix["cases"]:
        print(f"\n# {case['id']}  {case['tool']}  ({case['class']})")
        print(f"#   tool:  {case['tool_pin']}")
        print(f"#   target: {case['target']}")
        print(f"#   expect: {case['expected_finding']}")
        truth = (case["ground_truth"] or "hand-checked")
        print(f"#   grade:  {case['expected_observation']} on a "
              f"{truth} target is "
              f"{case['expected_classification']}; the failure mode is "
              f"{case['failure_mode']}")
        if case["command"]:
            print(f"#   report: {case['report_file']}")
            command = case["command"]
            if work is not None:
                for name, sub in LAYOUT.items():
                    command = command.replace(f"${name}", str(work / sub))
                target = work / LAYOUT["REPORTS_DIR"] / case["report_file"]
                if re.search(r"--(?:file|output)\s+\S+\s*$", command):
                    print(f"#   keep the JSON it writes as: {target}")
                else:
                    command = (re.sub(r"\s*>\s*\S+\s*$", "", command)
                               + f' > "{target}"')
            print(command)
        else:
            print(f"#   manual: {case['manual_check']}")
    if work is not None:
        for line in provenance_plan(work / LAYOUT["REPORTS_DIR"]):
            print(line)
    return 0


def provenance_plan(reports: Path) -> list[str]:
    """The lines that close the plan's loop: record provenance, then grade it.

    A run whose reports cannot be dated or attributed is not clean, so the plan
    has to show how the provenance gets recorded and end in the mode that grades
    it - otherwise the printed commands and the regression run describe two
    different workflows and following one strands the other.
    """
    graded = sorted({case["tool"] for case in load_fixture()["cases"]
                     if case["report_file"]})
    versions = ", ".join(f'"{tool}": {{"version": "..."}}' for tool in graded)
    return [
        "\n# Provenance: the regression run refuses to call a scan clean that",
        "# it cannot date or attribute, so record the versions that scanned and",
        "# the scan's vulnerability-database timestamp beside the reports:",
        f"# cat > \"{reports}/run-meta.json\" <<'EOF'",
        f'# {{"tool": "trivy", "tools": {{{versions}}},',
        '#  "database_timestamp": "YYYY-MM-DDTHH:MM:SS+00:00"}}',
        "# EOF",
        "\n# Grade the run: expected against observed, the tally, the fixture",
        "# digest and the broken-detection canary. Writes regression-report.json",
        "# and regression-summary.md next to the reports; exits 1 on any gap.",
        f'python3 scripts/test_security_scan_benchmark.py --regression "{reports}"',
    ]


#: what a report must contain before its silence can be read as "the tool
#: looked and found nothing". ``covers`` is positive evidence that the target
#: was analyzed - the scanned artifact is named, the analyzed set is stated -
#: and ``records`` returns the individual finding records the signals are
#: matched inside. A report that fails ``covers`` says nothing either way and
#: is ungradeable, because a scan that provably did not look is exactly the
#: failure this benchmark exists to catch.
REPORT_SHAPES = {
    "trivy": {
        "covers": lambda report: (
            isinstance(report.get("ArtifactName"), str)
            and bool(report["ArtifactName"])
            and isinstance(report.get("Results", []), list)),
        "records": lambda report: [
            vuln for result in report.get("Results") or [] if isinstance(result, dict)
            for vuln in result.get("Vulnerabilities") or [] if isinstance(vuln, dict)],
    },
    "syft+grype": {
        "covers": lambda report: (
            isinstance(report.get("matches"), list)
            and isinstance(report.get("source"), dict)
            and bool(report["source"].get("target"))),
        "records": lambda report: [
            match for match in report.get("matches") or [] if isinstance(match, dict)],
    },
    "cve-bin-tool": {
        "covers": lambda report: any(isinstance(section, dict) and section
                                     for section in report.values()),
        "records": lambda report: [
            entry for section in report.values() if isinstance(section, dict)
            for entry in section.values() if isinstance(entry, dict)],
    },
    "earlylight": {
        "covers": lambda report: any(isinstance(detections, list)
                                     for detections in report.values()),
        "records": lambda report: [
            item for detections in report.values() if isinstance(detections, list)
            for item in detections if isinstance(item, dict)],
    },
    "osv-scanner": {
        "covers": lambda report: (
            isinstance(report.get("results"), list) and bool(report["results"])
            and all(isinstance(result, dict) and result.get("source")
                    for result in report["results"])),
        "records": lambda report: [
            vuln for result in report.get("results") or [] if isinstance(result, dict)
            for vuln in result.get("vulnerabilities") or [] if isinstance(vuln, dict)],
    },
}

#: a tool the matrix may gain later: it still has to state a detection set,
#: which is the least an honest scan report can do
GENERIC_SHAPE = {
    "covers": REPORT_SHAPES["earlylight"]["covers"],
    "records": REPORT_SHAPES["earlylight"]["records"],
}

#: observations that make a report ungradeable rather than clean
UNGRADEABLE = ("malformed", "unsupported", "unscanned")


def observed(case: dict, report: dict) -> str:
    """What a validated report shows, judged inside single finding records.

    A finding is a must-not-report signal inside one reported record, or one
    single record carrying every must-report signal together. Signals spread
    over unrelated records or fields prove nothing: the CVE and the fixed
    version of C7 count only where they co-occur in the one finding that
    couples them. The report must already have passed its tool's coverage
    probe; a case without a report file is graded by hand.
    """
    if not case["report_file"]:
        return "manual"
    shape = REPORT_SHAPES.get(case["tool"], GENERIC_SHAPE)
    texts = [json.dumps(record, ensure_ascii=False)
             for record in shape["records"](report)]
    if any(any(signal in text for signal in case["signal"]["must_not_report"])
           for text in texts):
        return "finding"
    must_report = case["signal"]["must_report"]
    if must_report and any(all(signal in text for signal in must_report)
                           for text in texts):
        return "finding"
    return "no_finding"


def inspect_report(case: dict, raw: str) -> tuple[str, dict]:
    """Turn one report file's content into an observation and its evidence.

    ``malformed`` is not JSON at all, ``unsupported`` is JSON but not a report
    of the shape this tool emits, and ``unscanned`` has the shape without any
    positive proof that the target was analyzed. None of the three is a clean
    result: ``classify`` grades all of them ``unknown``, so a missing or
    garbage scan can never read as a passing control.
    """
    if not case["report_file"]:
        return "manual", {}
    try:
        report = json.loads(raw)
    except json.JSONDecodeError:
        return "malformed", {}
    if not isinstance(report, dict) or not report:
        return "unsupported", {}
    shape = REPORT_SHAPES.get(case["tool"], GENERIC_SHAPE)
    if not shape["covers"](report):
        return "unscanned", {}
    evidence = report.get("evidence")
    return observed(case, report), evidence if isinstance(evidence, dict) else {}


def grade_case(case: dict, reports: Path) -> dict:
    """Grade one case against the reports directory and return the verdict.

    This is the single place a report file becomes an expected/observed pair, so
    ``--score`` and the ``--regression`` run can never disagree about what a case
    showed. The returned ``problems`` list holds every reason this case cannot be
    accepted as it stands - a missing report, evidence that is not the file the
    matrix names, more than one file claiming the case id, the required evidence
    missing, or the observed label disagreeing with the answer key - and
    ``matched`` says whether the observation landed on the expected label.
    """
    base = {"id": case["id"], "tool": case["tool"], "class": case["class"]}
    if case["report_file"]:
        declared = reports / case["report_file"]
        matches = [declared] if declared.is_file() else sorted(
            reports.glob(f"{case['id']}-*"))
        if not matches:
            return {**base, "observation": "-", "derived": "unscored",
                    "wanted": case["expected_classification"], "report": "missing",
                    "matched": False, "problems": [f"{case['id']}: no report file"]}
        problems = []
        if len(matches) > 1:
            problems.append(f"{case['id']}: {len(matches)} files match the case id, "
                            f"the matrix names {case['report_file']}")
        elif not declared.is_file():
            # the prefix fallback reads a mislabeled report for the report's
            # sake; it never vouches for it, so the row stays a problem
            problems.append(f"{case['id']}: the matrix names {case['report_file']}, "
                            f"graded {matches[0].name}")
        source = matches[0]
        label = source.name
        observation, evidence = inspect_report(
            case, source.read_text(encoding="utf-8"))
    else:
        problems, label, observation, evidence = [], "manual", "manual", {}
    derived = classify(case, observation, evidence)
    wanted = (case.get("expected_classification_with_evidence")
              if case["report_file"] and evidence and case["evidence_required"]
              else case["expected_classification"])
    if case["evidence_required"] and derived == "unknown" \
            and case.get("expected_classification_with_evidence"):
        problems.append(f"{case['id']}: not gradeable yet - the required evidence "
                        f"{', '.join(case['evidence_required'])} is absent or "
                        f"older than the case allows")
    elif derived != wanted:
        problems.append(f"{case['id']}: observed {observation} graded {derived}, "
                        f"the answer key says {wanted}")
    return {**base, "observation": observation, "derived": derived,
            "wanted": wanted, "report": label, "matched": derived == wanted,
            "problems": problems}


def score(reports: Path) -> int:
    """Grade the JSON reports in ``reports`` against the matrix. Offline only.

    A report that is malformed, empty, of an unsupported shape or silent about
    what it analyzed counts as a problem to reconcile, never as a pass.
    """
    matrix = load_fixture()
    if not reports.is_dir():
        print(f"FAIL  the reports directory {reports} does not exist")
        return 1
    print("case  tool            observation  classification  expected            report")
    problems = []
    for case in matrix["cases"]:
        graded = grade_case(case, reports)
        problems.extend(graded["problems"])
        if graded["report"] == "missing":
            print(f"{case['id']:<5}  {case['tool']:<14}  {'-':<12}  "
                  f"{'unscored':<15}  {case['expected_classification']:<19}  missing")
        else:
            print(f"{case['id']:<5}  {case['tool']:<14}  {graded['observation']:<12}  "
                  f"{graded['derived']:<15}  {graded['wanted']:<19}  {graded['report']}")
    for problem in problems:
        print(f"FAIL  {problem}")
    print("security_scan_benchmark scorer: "
          + ("graded without disagreement" if not problems else f"{len(problems)} to reconcile"))
    return 1 if problems else 0


# --------------------------------------------------------- scorer self-tests ---
#: one minimal report per scored case that satisfies its tool's coverage
#: probe and the answer key, used to exercise the whole file-to-verdict
#: handoff offline: the same ``score`` a human runs over real reports
SYNTHETIC_REPORTS = {
    "C1": {"ArtifactName": "/scan", "SchemaVersion": 2, "Results": []},
    "C2": {"matches": [], "source": {"type": "directory", "target": "/scan"}},
    "C3": {"Vendor/Project": {"Pillow 13.0.0": {"version": "13.0.0"}}},
    "C4": {"target": "/scan", "findings": [
        {"detector": "brotli", "cve": CVE, "version": "1.2.0"}]},
    "C5": {"ArtifactName": "/input/control.tar", "SchemaVersion": 2, "Results": []},
    "C6": {"target": "mrmap-control:1971", "findings": []},
    "C7": {"ArtifactName": "/input/prefix.tar", "Results": [
        {"Target": "os (alpine 3.15.3)", "Type": "os", "Vulnerabilities": [
            {"VulnerabilityID": CVE, "PkgName": "brotli-libs",
             "InstalledVersion": "1.2.0-r0",
             "FixedVersion": "1.2.1-r0"}]}]},
    "C8": {"matches": [], "source": {"type": "image", "target": "mrmap-control:1971"},
           "evidence": {"grype_db_build_date": date.today().isoformat()}},
    "C9": {"ArtifactName": "/scan/pillow-13.0.0.dist-info/sboms/auditwheel.cdx.json",
           "ArtifactType": "sbom", "Results": []},
    "C10": {"ArtifactName": "/scan", "SchemaVersion": 2, "Results": []},
    "C11": {"results": [
        {"source": {"source": {"path": "pip-26.3.1-py3-none-any.whl"}}}]},
}


def test_the_scorer_refuses_reports_that_never_looked() -> None:
    """The invalid-report boundary every graded row is guarded by.

    A malformed, empty, unsupported or coverage-silent report must never read
    as a passing control, and the C7 signal must be matched inside one
    finding, not as loose substrings of the whole document.
    """
    cases = {case["id"]: case for case in load_fixture()["cases"]}

    def grade(case_id: str, raw: str) -> tuple[str, str]:
        observation, evidence = inspect_report(cases[case_id], raw)
        return observation, classify(cases[case_id], observation, evidence)

    for case_id, raw, observation, label, why in (
            ("C5", "{}", "unsupported", "unknown",
             "an empty object is graded unknown, never as a passing control"),
            ("C5", "{ not json", "malformed", "unknown",
             "a scanner that died mid-write is graded unknown"),
            ("C5", '{"SchemaVersion": 2, "Results": []}', "unscanned", "unknown",
             "an envelope that never names the scanned artifact proves nothing"),
            ("C6", "[]", "unsupported", "unknown",
             "a JSON list is not an earlylight report"),
            ("C10", json.dumps(SYNTHETIC_REPORTS["C10"]), "no_finding",
             "true_positive",
             "an honest empty scan is still the graded true negative"),
            ("C5", json.dumps(SYNTHETIC_REPORTS["C5"]), "no_finding",
             "true_positive",
             "a clean scan that names its artifact stays a graded true negative"),
    ):
        got = grade(case_id, raw)
        check(f"{case_id}: {why}", got == (observation, label),
              f"observed {got[0]} graded {got[1]}")

    spread = {"ArtifactName": "/input/prefix.tar", "Results": [
        {"Target": "os (alpine 3.15.3)", "Vulnerabilities": [
            {"VulnerabilityID": CVE, "PkgName": "brotli-libs",
             "InstalledVersion": "1.2.0-r0"},
            {"VulnerabilityID": "CVE-2020-0000", "PkgName": "unrelated",
             "FixedVersion": "1.2.1-r0"}]}]}
    got = grade("C7", json.dumps(spread))
    check("C7 needs the CVE and the fixed version inside the same finding",
          got == ("no_finding", "false_negative"),
          f"observed {got[0]} graded {got[1]}")
    got = grade("C7", json.dumps(SYNTHETIC_REPORTS["C7"]))
    check("C7 grades the co-located CVE and fixed version as the true positive",
          got == ("finding", "true_positive"),
          f"observed {got[0]} graded {got[1]}")

    vendored = {"ArtifactName": "/scan", "Results": [
        {"Target": "pip-26.3.1-py3-none-any.whl", "Vulnerabilities": [
            {"VulnerabilityID": "CVE-2025-47280", "PkgName": "setuptools"}]}]}
    got = grade("C10", json.dumps(vendored))
    check("a report naming the vendored setuptools is still the graded false positive",
          got == ("finding", "false_positive"),
          f"observed {got[0]} graded {got[1]}")


def test_the_score_handoff_grades_synthetic_reports() -> None:
    """The runner's directory-to-verdict handoff, exercised offline.

    Writes the synthetic reports under the exact names ``--plan`` redirects
    to, grades them through the real ``score``, and checks that corrupting
    one report is caught instead of scored.
    """
    matrix = load_fixture()
    reports = ROOT / ".score-selftest-1971"
    try:
        reports.mkdir()
        for case in matrix["cases"]:
            if case["report_file"]:
                (reports / case["report_file"]).write_text(
                    json.dumps(SYNTHETIC_REPORTS[case["id"]]), encoding="utf-8")
        first, second, third = io.StringIO(), io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(first):
            graded = score(reports)
        check("the synthetic reports grade exactly as the answer key says",
              graded == 0, first.getvalue().strip().splitlines()[-1])
        (reports / "C5-trivy-image.json").write_text("{}", encoding="utf-8")
        with contextlib.redirect_stdout(second):
            corrupted = score(reports)
        check("an empty report is a problem to reconcile, not a passing control",
              corrupted == 1 and "C5" in second.getvalue(),
              second.getvalue().strip().splitlines()[-1])
        (reports / "C10-trivy-pip.json").unlink()
        with contextlib.redirect_stdout(third):
            missing = score(reports)
        check("a missing report is a problem to reconcile, not a passing control",
              missing == 1 and "C10" in third.getvalue(),
              third.getvalue().strip().splitlines()[-1])
    finally:
        if reports.is_dir():
            for written in reports.iterdir():
                written.unlink()
            reports.rmdir()


# --------------------------------------------------------------- regression ---
#: The #1975 regression run reports where a scan came from, so a clean row can be
#: dated and attributed. A real scan-run drops a ``run-meta.json`` beside its
#: reports; the offline self-tests below use this synthetic one to prove the
#: runner surfaces the fields, so these version strings are scaffolding for the
#: check, not claims about what CI runs. The timestamp is the moment the
#: self-tests run: a fixed date would age past ``STALE_DB_DAYS`` and make the
#: staleness guard below fire on every honest synthetic run.
RUN_META = {
    "tool": "trivy",
    "tools": {
        "trivy": {"version": "0.0.0-selftest"},
        "syft+grype": {"version": "0.0.0-selftest"},
        "cve-bin-tool": {"version": "0.0.0-selftest"},
        "earlylight": {"version": "0.0.0-selftest"},
        "osv-scanner": {"version": "0.0.0-selftest"},
    },
    "database_timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
}

#: the vulnerability databases the scanners query are refreshed daily, so a
#: recorded timestamp that far behind the run means the directory is a copy of
#: an older scan being re-graded, not today's scan
STALE_DB_DAYS = 7
#: reports are written by the scan and the sidecar beside them in the same
#: pass, so graded evidence older than its own provenance by more than this is
#: a directory whose reports were left behind by an earlier run
STALE_REPORTS_DAYS = 1

#: the four labels a graded row may land on, plus the "never scored" bucket the
#: issue asks to see reported next to the true/false positives and negatives
GRADE_LABELS = ("true_positive", "false_positive", "false_negative", "unknown",
                "unscored")


def tally(rows: list[dict]) -> tuple[dict, dict]:
    """Count expected and observed labels over graded rows."""
    expected = dict.fromkeys(GRADE_LABELS, 0)
    observed = dict.fromkeys(GRADE_LABELS, 0)
    for row in rows:
        expected[row["wanted"]] = expected.get(row["wanted"], 0) + 1
        observed[row["derived"]] = observed.get(row["derived"], 0) + 1
    return expected, observed


def _parse_timestamp(stamp: str) -> datetime | None:
    """A recorded timestamp as an aware UTC datetime, or None if unreadable."""
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def read_provenance(reports: Path, rows: list[dict]) -> dict:
    """Attribute a run to the tools and database that produced it.

    The version and database timestamp are read from a ``run-meta.json`` the
    scan-run writes; nothing here is invented. A case that was actually scored
    from a report must carry a version for its tool, and the run must name a
    database/signature timestamp, or the run is reported incomplete - a clean
    result that cannot be dated or attributed is not a clean result. Dates
    alone are not enough to trust the dating: a timestamp far behind the run,
    or graded reports older than their own sidecar, is a directory reused from
    an earlier scan and is said so in ``warnings`` rather than re-labeled as
    fresh.
    """
    meta_path = reports / "run-meta.json"
    meta = {}
    if meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            meta = loaded if isinstance(loaded, dict) else {}
        except json.JSONDecodeError:
            meta = {}
    tools = meta.get("tools") if isinstance(meta.get("tools"), dict) else {}

    def version_for(tool: str) -> str:
        entry = tools.get(tool)
        if isinstance(entry, dict):
            return str(entry.get("version") or "")
        if isinstance(entry, str):
            return entry
        if tool == meta.get("tool"):
            return str(meta.get("tool_version") or "")
        return ""

    stamp = str(meta.get("database_timestamp") or meta.get("signature_timestamp")
                or "")
    scored_tools = sorted({row["tool"] for row in rows
                           if row["report"] not in ("missing", "manual")
                           and row["derived"] != "unscored"})
    missing = [tool for tool in scored_tools
               if tool != "all" and not version_for(tool)]

    # a directory copied from an earlier run must not re-grade as today's
    # scan: date the claims against the run and against the reports themselves
    warnings: list[str] = []
    now = datetime.now(timezone.utc)
    recorded = _parse_timestamp(stamp) if stamp else None
    if stamp and recorded is None:
        warnings.append(f"the database timestamp {stamp} is not a readable date")
    report_mtimes = [(reports / row["report"]).stat().st_mtime for row in rows
                     if row["report"] not in ("missing", "manual")
                     and (reports / row["report"]).is_file()]
    newest = (datetime.fromtimestamp(max(report_mtimes), timezone.utc)
              if report_mtimes else None)
    if recorded and (now - recorded).days > STALE_DB_DAYS:
        warnings.append(
            f"the database timestamp {stamp} is {(now - recorded).days} days old - "
            "this looks like a directory reused from an earlier run, not a scan "
            "of today")
    elif recorded and newest and (newest - recorded).days > STALE_DB_DAYS:
        warnings.append(
            f"the graded reports were last written {newest.date()} but the "
            f"database timestamp says {stamp} - the provenance does not "
            "describe these reports")
    if newest and meta_path.is_file():
        sidecar = datetime.fromtimestamp(meta_path.stat().st_mtime, timezone.utc)
        if (sidecar - newest).days > STALE_REPORTS_DAYS:
            warnings.append(
                f"the graded reports predate run-meta.json by over "
                f"{STALE_REPORTS_DAYS} day - they may come from an earlier run")
    return {
        "source": "run-meta.json" if meta else "absent",
        "database_timestamp": stamp or "unknown",
        "signature_timestamp": str(meta.get("signature_timestamp") or stamp or "unknown"),
        "tool_versions": {tool: (version_for(tool) or "unknown") for tool in scored_tools},
        "missing_tool_versions": missing,
        "warnings": warnings,
        "complete": bool(stamp) and bool(scored_tools) and not missing,
    }


def run_canary() -> dict:
    """Prove the harness still catches a detector that stopped firing.

    Two deliberate breaks are graded in memory: a vulnerable target whose finding
    was stripped, and a patched control whose report was blanked. Both must be
    pulled out of the expected label by ``classify``; if either slipped through as
    the clean answer, the harness has gone blind and every run of it must fail.
    """
    cases = {case["id"]: case for case in load_fixture()["cases"]}
    injections = (
        ("C7", {"ArtifactName": "/input/prefix.tar", "SchemaVersion": 2,
                "Results": []}, "the finding on the vulnerable OS package was stripped"),
        ("C5", {}, "the patched control's report was blanked to an empty object"),
    )
    checks = []
    for case_id, broken, note in injections:
        case = cases[case_id]
        observation, evidence = inspect_report(case, json.dumps(broken))
        classified = classify(case, observation, evidence)
        checks.append({"case": case_id, "injection": note, "observation": observation,
                       "classified": classified, "expected": case["expected_classification"],
                       "caught": classified != case["expected_classification"]})
    return {"checks": checks, "passed": all(entry["caught"] for entry in checks)}


def _clear_scratch(directory: Path) -> None:
    if directory.is_dir():
        for written in directory.iterdir():
            written.unlink()
        directory.rmdir()


def regression(reports: Path) -> int:
    """The repeatable regression run: grade, attribute and self-check in one pass.

    Runs the same grading ``--score`` uses, then reports expected against
    observed per case and as a true/false positive/negative and unsupported
    tally, the run's provenance and the fixture's digest, and it refuses to call
    the run clean unless provenance is present and the canary caught a broken
    detection. It writes a machine readable report and a Markdown summary into
    ``reports`` for CI to keep as an artifact and post to the step summary. It
    never runs a scanner: it reads the JSON the scan-run already wrote.
    """
    matrix = load_fixture()
    if not reports.is_dir():
        print(f"FAIL  the reports directory {reports} does not exist")
        return 1
    start = time.monotonic()
    rows = [grade_case(case, reports) for case in matrix["cases"]]
    problems = [problem for row in rows for problem in row["problems"]]
    expected, observed = tally(rows)
    provenance = read_provenance(reports, rows)
    canary = run_canary()
    mismatches = [{"id": row["id"], "tool": row["tool"], "expected": row["wanted"],
                   "observed": row["derived"]} for row in rows if not row["matched"]]
    duration = round(time.monotonic() - start, 3)
    clean = not problems and provenance["complete"] and canary["passed"]

    print("case  tool            observed      expected      report")
    for row in rows:
        print(f"{row['id']:<5}  {row['tool']:<14}  {row['derived']:<12}  "
              f"{row['wanted']:<12}  {row['report']}")
    print("\nlabel             expected  observed")
    for label in GRADE_LABELS:
        print(f"{label:<17}  {expected.get(label, 0):>8}  {observed.get(label, 0):>8}")
    tools = ", ".join(f"{tool}={version}"
                      for tool, version in provenance["tool_versions"].items())
    print(f"\nfixture   {FIXTURE.name} sha256 "
          f"{hashlib.sha256(FIXTURE.read_bytes()).hexdigest()[:16]}")
    print(f"provenance {provenance['source']}  db {provenance['database_timestamp']}  "
          f"{tools or 'no tools'}")
    if provenance["missing_tool_versions"]:
        print(f"         versions missing for "
              f"{', '.join(provenance['missing_tool_versions'])}")
    for warning in provenance["warnings"]:
        print(f"WARN  {warning}")
    print("canary    " + ("caught a broken detection" if canary["passed"]
                          else "FAILED to catch a broken detection"))
    for problem in problems:
        print(f"FAIL  {problem}")

    report = {
        "schema": "mrmap.security-scan-benchmark/regression-run/1",
        "issue": 1975,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fixture": {"path": FIXTURE.relative_to(ROOT).as_posix(),
                    "sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
                    "schema": matrix["schema"], "case_count": len(matrix["cases"])},
        "runtime_seconds": duration,
        "provenance": provenance,
        "canary": canary,
        "summary": {"expected": expected, "observed": observed,
                    "matched": sum(1 for row in rows if row["matched"]),
                    "mismatched": mismatches},
        "cases": [{"id": row["id"], "tool": row["tool"], "class": row["class"],
                   "expected": row["wanted"], "observed": row["derived"],
                   "report": row["report"]} for row in rows],
        "status": "pass" if clean else "fail",
        "problems": problems,
    }
    (reports / "regression-report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (reports / "regression-summary.md").write_text(
        _regression_summary(report), encoding="utf-8")

    verdict = ("clean" if clean else "not clean - " + "; ".join(
        ([] if not problems else [f"{len(problems)} case(s) to reconcile"])
        + ([] if provenance["complete"] else ["provenance incomplete"])
        + ([] if canary["passed"] else ["canary failed"])))
    print("security_scan_benchmark regression: " + verdict)
    return 0 if clean else 1


def _regression_summary(report: dict) -> str:
    """The Markdown body a CI step posts to ``$GITHUB_STEP_SUMMARY``."""
    expected, observed = report["summary"]["expected"], report["summary"]["observed"]
    provenance, canary = report["provenance"], report["canary"]
    tools = ", ".join(f"{tool} {version}" for tool, version
                      in provenance["tool_versions"].items()) or "unknown"
    lines = [
        f"## Security scan benchmark regression (#{report['issue']})",
        "",
        f"**Status: {report['status']}** - {report['summary']['matched']} of "
        f"{report['fixture']['case_count']} cases matched the answer key.",
        "",
        f"- Fixture `{report['fixture']['path']}` sha256 `{report['fixture']['sha256'][:16]}`",
        f"- Scanner versions: {tools}",
        f"- Vulnerability-database / signature timestamp: "
        f"`{provenance['database_timestamp']}`",
        f"- Broken-detection canary: "
        f"{'caught' if canary['passed'] else '**FAILED to catch**'}",
        f"- Runtime: {report['runtime_seconds']} s",
        "",
        "| label | expected | observed |",
        "| --- | ---: | ---: |",
    ]
    for label in GRADE_LABELS:
        lines.append(f"| {label} | {expected.get(label, 0)} | {observed.get(label, 0)} |")
    mismatches = report["summary"]["mismatched"]
    if mismatches:
        lines += ["", "### Cases that did not match the answer key", "",
                  "| case | tool | expected | observed |",
                  "| --- | --- | --- | --- |"]
        lines += [f"| {m['id']} | {m['tool']} | {m['expected']} | {m['observed']} |"
                  for m in mismatches]
    if provenance["missing_tool_versions"]:
        lines += ["", f"Missing tool versions: "
                      f"{', '.join(provenance['missing_tool_versions'])}."]
    for warning in provenance.get("warnings", []):
        lines += ["", f"> [!WARNING]", f"> {warning}."]
    return "\n".join(lines) + "\n"


def _synthetic_run(reports: Path, *, override: tuple[str, dict] | None = None,
                   meta: bool = True) -> None:
    """Lay out one synthetic benchmark run: every report plus its provenance.

    ``override`` replaces one report - that is how a run with a silenced
    detection is produced - and ``meta`` decides whether the run is attributable
    at all, which is the other way a run must be refused.
    """
    for case in load_fixture()["cases"]:
        if case["report_file"]:
            (reports / case["report_file"]).write_text(
                json.dumps(SYNTHETIC_REPORTS[case["id"]]), encoding="utf-8")
    if override:
        (reports / override[0]).write_text(json.dumps(override[1]), encoding="utf-8")
    if meta:
        (reports / "run-meta.json").write_text(json.dumps(RUN_META), encoding="utf-8")


def _drive_regression(name: str, *, override: tuple[str, dict] | None = None,
                      meta: bool = True) -> tuple[int, dict, str, str]:
    """Run ``regression`` over a synthetic run.

    Returns the exit status, the machine readable report, what the run printed
    and the CI step summary it wrote - the four ways one run is judged.
    """
    reports = ROOT / name
    try:
        reports.mkdir()
        _synthetic_run(reports, override=override, meta=meta)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = regression(reports)
        written = json.loads(
            (reports / "regression-report.json").read_text(encoding="utf-8"))
        summary_path = reports / "regression-summary.md"
        summary = (summary_path.read_text(encoding="utf-8")
                   if summary_path.is_file() else "")
        return status, written, out.getvalue(), summary
    finally:
        _clear_scratch(reports)


def test_the_regression_run_reports_the_answer_key() -> None:
    """The repeatable run grades honest reports clean and reports its provenance.

    Drives the real ``regression`` over the synthetic reports and a run-meta
    file, then checks the written report carries the fixture digest, the tool
    versions and database timestamp, the expected==observed tally and a fired
    canary: the pieces the issue asks a regression run to report.
    """
    status, written, out, summary = _drive_regression(".regression-selftest-1971")
    check("a regression run over honest reports is clean", status == 0,
          out.strip().splitlines()[-1])
    check("the regression report names the fixture by its digest",
          written["fixture"]["sha256"]
          == hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
    check("the regression report states the runtime and provenance",
          isinstance(written["runtime_seconds"], (int, float))
          and written["provenance"]["complete"]
          and written["provenance"]["database_timestamp"] != "unknown",
          json.dumps(written["provenance"]))
    check("the regression report tallies expected and observed together",
          written["summary"]["expected"] == written["summary"]["observed"]
          and written["summary"]["mismatched"] == [],
          json.dumps(written["summary"]["mismatched"]))
    check("every run carries the broken-detection-is-caught canary",
          written["canary"]["passed"] and bool(written["canary"]["checks"]),
          json.dumps(written["canary"]))
    check("the run writes a step summary a workflow can post",
          summary.startswith("## Security scan benchmark regression")
          and "| true_positive |" in summary and "sha256" in summary,
          summary.splitlines()[0] if summary else "no summary written")
    check("a fresh run earns no staleness warning",
          written["provenance"]["warnings"] == [],
          json.dumps(written["provenance"]["warnings"]))


def test_a_broken_detection_is_caught_by_the_regression_run() -> None:
    """The demo the issue asks for: break a detection and watch the run fail.

    Strips the finding from the vulnerable OS-package report so a true positive
    silently becomes a false negative. The run must fail, name the case in its
    mismatches and grade it the false negative it really is - while its own
    canary still fires, proving the pass is not vacuous.
    """
    silenced = {"ArtifactName": "/input/prefix.tar", "SchemaVersion": 2,
                "Results": []}
    status, written, out, _summary = _drive_regression(
        ".regression-selftest-broken-1971",
        override=("C7-trivy-os.json", silenced))
    check("the run fails when a detection stops firing", status == 1,
          out.strip().splitlines()[-1])
    check("the broken detection is named as a mismatch",
          "C7" in {mismatch["id"] for mismatch in written["summary"]["mismatched"]},
          json.dumps(written["summary"]["mismatched"]))
    graded = {row["id"]: row for row in written["cases"]}
    check("the stripped detection grades as the false negative it is",
          graded["C7"]["observed"] == "false_negative"
          and graded["C7"]["expected"] == "true_positive",
          f"{graded['C7']['observed']} vs {graded['C7']['expected']}")
    check("the run's own canary still fired", written["canary"]["passed"],
          json.dumps(written["canary"]))


def test_the_regression_run_refuses_a_clean_label_without_provenance() -> None:
    """Honest reports still do not pass if nobody can date and attribute them.

    The same honest reports, with the ``run-meta.json`` left out: the run is not
    clean and says so, because a clean result that cannot be attributed to tool
    versions and a database timestamp is exactly the silence the benchmark
    exists to refuse.
    """
    status, written, out, _summary = _drive_regression(
        ".regression-selftest-nometa-1971", meta=False)
    check("a regression run without provenance is not a pass", status == 1,
          out.strip().splitlines()[-1])
    check("the missing provenance is reported, not hidden",
          written["provenance"]["complete"] is False
          and written["provenance"]["database_timestamp"] == "unknown",
          json.dumps(written["provenance"]))


def test_a_misnamed_report_is_graded_but_never_passes_silently() -> None:
    """The file the matrix names is part of the answer key, not a suggestion.

    An operator who renames a stale report to the case-id prefix, or copies a
    different run's report there, must meet a problem to reconcile naming both
    the declared file and the one that was graded: the prefix fallback exists
    to read a mislabeled report, never to vouch for it as the real evidence.
    """
    case = next(c for c in load_fixture()["cases"] if c["id"] == "C5")
    reports = ROOT / ".regression-selftest-misnamed-1971"
    try:
        reports.mkdir()
        (reports / "C5-old-name.json").write_text(
            json.dumps(SYNTHETIC_REPORTS["C5"]), encoding="utf-8")
        (reports / "run-meta.json").write_text(json.dumps(RUN_META), encoding="utf-8")
        graded = grade_case(case, reports)
        check("a prefix-matched report is graded yet listed as a problem",
              any("the matrix names" in problem
                  and case["report_file"] in problem
                  and "C5-old-name.json" in problem
                  for problem in graded["problems"]),
              json.dumps(graded["problems"]))
        # the false green the guard exists to refuse: every other case honest,
        # only C5's evidence renamed to a prefix match - before the declared
        # filename was enforced this whole run graded clean
        for other in load_fixture()["cases"]:
            if other["report_file"] and other["id"] != "C5":
                (reports / other["report_file"]).write_text(
                    json.dumps(SYNTHETIC_REPORTS[other["id"]]), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = regression(reports)
        written = json.loads(
            (reports / "regression-report.json").read_text(encoding="utf-8"))
        check("a run whose C5 evidence is not the file the matrix names exits 1",
              status == 1, out.getvalue().strip().splitlines()[-1])
        check("the written run carries the misnaming problem",
              any("the matrix names" in problem
                  and case["report_file"] in problem
                  and "C5-old-name.json" in problem
                  for problem in written["problems"]),
              json.dumps(written["problems"]))
        check("the mismatch-free row still fails the run, not just the printout",
              written["summary"]["mismatched"] == [] and written["status"] == "fail",
              json.dumps(written["status"]))
    finally:
        _clear_scratch(reports)


def test_a_reused_run_directory_is_flagged_as_stale() -> None:
    """Yesterday's directory re-graded today must say so, not read as fresh.

    The honest synthetic reports with a provenance whose database timestamp is
    years old - the fingerprint of a reports directory copied from an earlier
    run: the run prints and records a staleness warning naming that timestamp
    in the artifact and in the step summary, so a maintainer can tell today's
    scan from a re-graded one without opening the sidecar by hand.
    """
    reports = ROOT / ".regression-selftest-stale-1971"
    try:
        reports.mkdir()
        _synthetic_run(reports)
        stale = dict(RUN_META, database_timestamp="2020-01-01T00:00:00+00:00")
        (reports / "run-meta.json").write_text(json.dumps(stale), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            regression(reports)
        written = json.loads(
            (reports / "regression-report.json").read_text(encoding="utf-8"))
        check("a years-old database timestamp is recorded as a warning",
              any("2020-01-01" in warning
                  for warning in written["provenance"]["warnings"]),
              json.dumps(written["provenance"]["warnings"]))
        check("the staleness is printed, not hidden in the artifact",
              "WARN" in out.getvalue() and "2020-01-01" in out.getvalue(),
              out.getvalue().strip().splitlines()[-1])
        summary = (reports / "regression-summary.md").read_text(encoding="utf-8")
        check("the step summary carries the staleness warning",
              "2020-01-01" in summary and "WARNING" in summary,
              summary.splitlines()[0] if summary else "no summary written")
    finally:
        _clear_scratch(reports)


def test_the_plan_ends_in_the_run_that_grades_it() -> None:
    """Following the plan must produce a run the regression mode can accept.

    The provenance block the plan prints has to name every tool the matrix
    grades, in the shape ``read_provenance`` reads, and end in the
    ``--regression`` command for the very directory the reports are written to.
    Without it the printed commands and the runner describe two different
    workflows, and an operator who follows the plan still cannot get a clean run.
    """
    graded = sorted({case["tool"] for case in load_fixture()["cases"]
                     if case["report_file"]})
    lines = provenance_plan(Path("/tmp/bench-1975/reports"))
    text = "\n".join(lines)
    check("the plan records a version for every tool the matrix grades",
          all(f'"{tool}"' in text for tool in graded),
          ", ".join(graded))
    check("the plan's provenance is the shape the runner reads",
          "run-meta.json" in text and "database_timestamp" in text
          and set(RUN_META["tools"]) == set(graded),
          f"{sorted(RUN_META['tools'])} vs {graded}")
    check("the plan ends by grading the reports it produced",
          lines[-1] == 'python3 scripts/test_security_scan_benchmark.py '
                       '--regression "/tmp/bench-1975/reports"', lines[-1])


def run_checks() -> int:
    """Run every guard against the committed record and return the exit code."""
    for test in (test_matrix_is_a_complete_answer_key,
                 test_the_record_does_not_claim_measurements,
                 test_the_measured_specimen_is_still_the_one_being_described,
                 test_the_pins_and_tools_match_the_repository_and_their_projects,
                 test_nothing_vulnerable_is_committed_as_evidence,
                 test_the_page_and_the_matrix_describe_each_other,
                 test_the_scorer_refuses_reports_that_never_looked,
                 test_the_score_handoff_grades_synthetic_reports,
                 test_the_regression_run_reports_the_answer_key,
                 test_a_broken_detection_is_caught_by_the_regression_run,
                 test_the_regression_run_refuses_a_clean_label_without_provenance,
                 test_a_misnamed_report_is_graded_but_never_passes_silently,
                 test_a_reused_run_directory_is_flagged_as_stale,
                 test_the_plan_ends_in_the_run_that_grades_it,
                 test_the_suite_cannot_become_an_orchestrator):
        try:
            test()
        except Exception as error:  # a broken fixture must not look like a pass
            check(f"{test.__name__} raised", False, repr(error))
    print("security_scan_benchmark suite: "
          + ("all checks passed" if not failures else f"{len(failures)} failed"))
    for failure in failures:
        print(f"  - {failure}")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--plan", action="store_true",
                        help="print the commands for the unrun rows and exit")
    parser.add_argument("--score", type=Path, metavar="DIR",
                        help="grade the scanner reports in DIR against the matrix")
    parser.add_argument("--regression", type=Path, metavar="DIR",
                        help="run the repeatable regression: grade DIR, report "
                             "expected vs observed with provenance, and self-check")
    parser.add_argument("--work", type=Path, metavar="DIR",
                        help="scratch directory the printed commands write into")
    arguments = parser.parse_args()
    if not FIXTURE.is_file():
        print(f"FAIL  the case matrix is missing: {FIXTURE.relative_to(ROOT)}")
        return 1
    if arguments.plan:
        return plan(arguments.work)
    if arguments.score:
        return score(arguments.score)
    if arguments.regression:
        return regression(arguments.regression)
    return run_checks()


if __name__ == "__main__":
    sys.exit(main())
