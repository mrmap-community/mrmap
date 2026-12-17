#!/usr/bin/env python3
"""Offline tests for scripts/gen_atom_stress_fixture.py (#1886).

Run from the repository root:  python3 scripts/test_gen_atom_stress_fixture.py

The generator's job is to reproduce the 246,068 section links of the captured
legacy feed exactly, from the checked-in manifest and the captured head and tail.
These checks therefore compare the generated document with the captured evidence
itself (the sample links), with the digest pinned in the manifest, and with the
real ``--check`` command, and they verify the invariants the inventory document
claims about the grid. ``provenance.json`` is checked too: it is the record a
maintainer relies on to tell a captured production response from a sanitized or
derived file, so its digests must not drift and no fixture may keep a production
contact address. Nothing here needs the network, Django, a database or docker;
the 127 MB document is streamed, never materialised.

Exit code 0 = all ran checks passed.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import xml.parsers.expat
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

_spec = importlib.util.spec_from_file_location(
    "gen_atom_stress_fixture", SCRIPTS / "gen_atom_stress_fixture.py"
)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

RESULTS: list[tuple[str, bool, str]] = []

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
SAMPLE_FILE = "feed-dataset-wmslayer-61681.sections.sample.xml"
PROVENANCE_FILE = "provenance.json"
BBOX_ATTR_RE = re.compile(r' bbox="[^"]*"')


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))


def manifest() -> dict:
    return gen.load_manifest()


def sample_lines() -> list[tuple[int, str]]:
    """(index, element) for every real link line kept in the sample fixture."""
    text = (gen.FIXTURE_DIR / SAMPLE_FILE).read_text(encoding="utf-8")
    out = []
    for line in text.splitlines():
        if not line.lstrip().startswith('<link rel="section"'):
            continue
        index = int(re.search(r"Teil (\d+) von", line).group(1))
        out.append((index, BBOX_ATTR_RE.sub("", line.rstrip())))
    return out


def test_manifest_describes_the_reference_grid():
    m = manifest()
    grid, feed = m["grid"], m["feed"]
    problems = []
    if feed["sectionCount"] != 246068:
        problems.append(f'sectionCount {feed["sectionCount"]} != 246068')
    if (grid["columns"], grid["rows"]) != (454, 542):
        problems.append(f'grid {grid["columns"]}x{grid["rows"]} != 454x542')
    if grid["extent"] != {
        "xmin": grid["columnEdges"][0],
        "ymin": grid["rowEdges"][0],
        "xmax": grid["columnEdges"][-1],
        "ymax": grid["rowEdges"][-1],
    }:
        problems.append("extent does not match the pinned edges")
    # The legacy renderer prints 14 significant digits with PHP precision=14,
    # which is eight decimals in X and seven in Y at this step width.
    x_decimals = {len(v.split(".")[1]) for v in grid["columnEdges"]}
    y_decimals = {len(v.split(".")[1]) for v in grid["rowEdges"]}
    if x_decimals != {8} or y_decimals != {7}:
        problems.append(f"coordinate precision {x_decimals} / {y_decimals} != 8 / 7")
    step = 1270 / 3
    for edges in (grid["columnEdges"], grid["rowEdges"]):
        for a, b in zip(edges, edges[1:]):
            if abs((float(b) - float(a)) - step) > 1e-4:
                problems.append(f"step {b} - {a} deviates from 1270/3")
                break
    check("manifest describes the 454x542 reference grid", not problems, "; ".join(problems[:3]))


def test_generated_document_matches_the_pinned_digest():
    m = manifest()
    links, size, sha = gen.measure(m)
    expected = m.get("expected", {})
    problems = []
    if links != expected.get("sectionLinks"):
        problems.append(f"{links} links != {expected.get('sectionLinks')}")
    if size != expected.get("bytes"):
        problems.append(f"{size} bytes != {expected.get('bytes')}")
    if sha != expected.get("sha256"):
        problems.append(f"{sha} != {expected.get('sha256')}")
    check("generated document matches manifest['expected']", not problems, "; ".join(problems))


def test_generated_links_match_the_captured_links():
    m = manifest()
    samples = sample_lines()
    bboxes = list(gen.iter_bboxes(m))
    problems = []
    if len(samples) < 6:
        problems.append("the sample fixture holds too few real links")
    for index, captured in samples:
        rendered = gen.render_link(m, bboxes[index - 1], index)
        if rendered.rstrip() != captured:
            problems.append(f"link {index} differs from the captured line")
    # the captured first and last BBOX are the strongest anchors available
    if bboxes[0] != "280147.02912804,5420678.5222933,280570.36246137,5421101.8556266":
        problems.append(f"first BBOX {bboxes[0]}")
    if bboxes[-1] != "471917.02912804,5649701.8556266,472340.36246137,5650125.1889599":
        problems.append(f"last BBOX {bboxes[-1]}")
    check("generated links equal the captured production links", not problems, "; ".join(problems[:3]))


def test_document_is_wellformed_xml():
    m = manifest()
    parser = xml.parsers.expat.ParserCreate()
    counts = {"link": 0, "section": 0, "entry": 0}

    def start(name, attrs):
        if name == "link":
            counts["link"] += 1
            if attrs.get("rel") == "section":
                counts["section"] += 1
        elif name == "entry":
            counts["entry"] += 1

    parser.StartElementHandler = start
    problems = []
    try:
        for chunk in gen.iter_document(m):
            data = chunk.encode("utf-8")
            for offset in range(0, len(data), 1 << 16):
                parser.Parse(data[offset : offset + (1 << 16)], False)
        parser.Parse(b"", True)
    except xml.parsers.expat.ExpatError as exc:
        problems.append(str(exc))
    # the captured feed is one <entry> holding every tile link, plus the feed's
    # own self reference in the head
    if counts["section"] != m["feed"]["sectionCount"]:
        problems.append(f"parsed {counts['section']} section links")
    if counts["link"] != m["feed"]["sectionCount"] + 1:
        problems.append(f"parsed {counts['link']} <link> elements in total")
    if counts["entry"] != 1:
        problems.append(f"parsed {counts['entry']} <entry> elements")
    check("assembled document is well-formed XML", not problems, "; ".join(problems[:2]))


def test_no_production_contact_survives_sanitization():
    m = manifest()
    leaked = set()
    for chunk in gen.iter_document(m):
        leaked.update(EMAIL_RE.findall(chunk))
    check(
        "generated document holds no production e-mail address",
        leaked <= {"contact@example.invalid"},
        f"found {sorted(leaked)}",
    )


def test_limit_and_head_tail_are_respected():
    m = manifest()
    head = (gen.FIXTURE_DIR / gen.HEAD_FILE).read_text(encoding="utf-8")
    tail = (gen.FIXTURE_DIR / gen.TAIL_FILE).read_text(encoding="utf-8")
    prefix = "".join(gen.iter_document(m, limit=3))
    problems = []
    if prefix.count('<link rel="section"') != 3:
        problems.append("--limit did not cut the section links")
    if not prefix.startswith(head.rstrip("\n")):
        problems.append("head is not reproduced verbatim")
    if not prefix.rstrip().endswith(tail.rstrip("\n")):
        problems.append("tail is not reproduced verbatim")
    if "<updated>2026-12-17T01:06:52+01:00</updated>" in prefix:
        problems.append("the second production timestamp survived normalisation")
    if m["normalisations"]["pinnedUpdated"] not in prefix:
        problems.append("the pinned timestamp is missing")
    check("limit, head, tail and timestamp pinning behave", not problems, "; ".join(problems))


def test_check_command_is_the_green_path():
    run = subprocess.run(
        [sys.executable, str(SCRIPTS / "gen_atom_stress_fixture.py"), "--check"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    check(
        "--check reports the pinned fixture",
        run.returncode == 0 and run.stdout.startswith("ok: 246068"),
        f"exit {run.returncode}: {run.stdout.strip() or run.stderr.strip()}",
    )


def test_check_detects_a_drifted_manifest():
    import tempfile

    m = manifest()
    m["grid"]["columnEdges"] = m["grid"]["columnEdges"][:-1] + ["472340.36246138"]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "manifest.json"
        path.write_text(json.dumps(m), encoding="utf-8")
        run = subprocess.run(
            [sys.executable, str(SCRIPTS / "gen_atom_stress_fixture.py"),
             "--manifest", str(path), "--check"],
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
    check(
        "--check fails loudly when the grid changes",
        run.returncode == 1 and "sha256" in run.stderr,
        f"exit {run.returncode}: {run.stderr.strip()[:200]}",
    )


def test_provenance_digests_are_intact():
    """provenance.json is the review record, so it must not drift silently."""
    provenance = json.loads(
        (gen.FIXTURE_DIR / PROVENANCE_FILE).read_text(encoding="utf-8")
    )
    problems = []
    described = set()
    for entry in provenance["fixtures"]:
        path = gen.FIXTURE_DIR / entry["file"]
        if not path.is_file():
            problems.append(f"{entry['file']} is described but missing")
            continue
        described.add(entry["file"])
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256Fixture"]:
            problems.append(f"{entry['file']} differs from its recorded digest")
        if not entry["sourceUrl"].startswith("https://"):
            problems.append(f"{entry['file']} has no https sourceUrl")
        if entry["httpStatus"] is None:
            problems.append(f"{entry['file']} has no recorded status")
    for path in sorted(gen.FIXTURE_DIR.iterdir()):
        if path.is_file() and path.name != PROVENANCE_FILE and path.name not in described:
            problems.append(f"{path.name} has no provenance record")
    check("provenance.json matches the checked-in fixtures", not problems, "; ".join(problems[:4]))


def test_fixtures_hold_no_production_contact():
    """Sanitization is a claim about every fixture, not only about the feed."""
    provenance = json.loads(
        (gen.FIXTURE_DIR / PROVENANCE_FILE).read_text(encoding="utf-8")
    )
    leaked = set()
    for entry in provenance["fixtures"]:
        path = gen.FIXTURE_DIR / entry["file"]
        if not path.is_file():
            continue
        found = set(EMAIL_RE.findall(path.read_text(encoding="utf-8", errors="replace")))
        leaked.update(found)
    check(
        "no fixture holds a production e-mail address",
        leaked <= {"contact@example.invalid"},
        f"found {sorted(leaked)}",
    )


def main() -> int:
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            function()
    failed = [r for r in RESULTS if not r[1]]
    for name, ok, detail in RESULTS:
        print("%s %s%s" % ("PASS" if ok else "FAIL", name, (" - " + detail) if detail and not ok else ""))
    print("gen_atom_stress_fixture suite: %d checks, %d failed" % (len(RESULTS), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
