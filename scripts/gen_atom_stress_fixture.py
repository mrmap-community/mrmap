#!/usr/bin/env python3
"""Rebuild the ATOM-1 stress fixture for the legacy download feed (#1886).

The legacy GeoPortal.rlp endpoint ``mod_inspireDownloadFeed.php`` renders a
WMS derived dataset as one ATOM ``<entry>`` that carries a ``<link
rel="section">`` per tile. For the reference dataset Hauskoordinaten that is a
454 x 542 grid, so 246,068 links and about 127 MB of XML in a single response.
Checked in here are only the pieces that cannot be recomputed: the manifest of
grid edges plus the head and tail of the captured feed. This tool rebuilds the
document from them, which keeps the payload out of the repository while still
allowing a reviewable, byte-exact stress fixture for the download inventory in
``docs/atom-1-legacy-download-inventory.md``.

Determinism, and therefore the pinned digest, rests on three decisions recorded
in the manifest:

*   The coordinate strings are the captured production strings. The legacy
    renderer formats them with PHP ``precision=14`` (``%.14G``), which yields
    eight decimals in X and seven in Y for the step 1270/3 m; the strings are
    pinned instead of recomputed so no float formatting is re-implemented here.
*   Both ``<updated>`` elements are normalised to one timestamp. The captured
    feed stamps head and tail minutes apart, because the tail is written after
    the links have been rendered.
*   The ``bbox`` attribute of the captured links, which holds the WGS 84
    corner pair, is dropped. It needs the legacy projection stack; the real
    lines are kept in ``feed-dataset-wmslayer-61681.sections.sample.xml``.

Usage:
    python3 scripts/gen_atom_stress_fixture.py --check
    python3 scripts/gen_atom_stress_fixture.py --out /tmp/hauskoordinaten.atom.xml
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "docs" / "fixtures" / "atom"
MANIFEST_FILE = "hauskoordinaten.sections.json"
HEAD_FILE = "feed-dataset-wmslayer-61681.head.xml"
TAIL_FILE = "feed-dataset-wmslayer-61681.tail.xml"
UPDATED_RE = re.compile(r"<updated>[^<]*</updated>")
LINE_SEP = "\n"


class FixtureError(RuntimeError):
    """The manifest or the fixture files do not describe a reproducible feed."""


def load_manifest(path: Path | None = None) -> dict:
    """Read the manifest and check the invariants the generator relies on."""
    manifest = json.loads((path or FIXTURE_DIR / MANIFEST_FILE).read_text(encoding="utf-8"))
    try:
        grid = manifest["grid"]
        feed = manifest["feed"]
        columns, rows = grid["columns"], grid["rows"]
        x_edges, y_edges = grid["columnEdges"], grid["rowEdges"]
    except (KeyError, TypeError) as exc:
        raise FixtureError(f"manifest is incomplete: {exc}") from exc
    if len(x_edges) != columns + 1 or len(y_edges) != rows + 1:
        raise FixtureError("grid edges do not match the declared column and row count")
    if any(b <= a for a, b in zip(x_edges, x_edges[1:])) or any(
        b <= a for a, b in zip(y_edges, y_edges[1:])
    ):
        raise FixtureError("grid edges are not strictly increasing")
    if feed["sectionCount"] != columns * rows:
        raise FixtureError("sectionCount does not match columns * rows")
    for key in ("linkTemplate", "titleTemplate"):
        if key not in manifest:
            raise FixtureError(f"manifest is missing {key}")
    return manifest


def iter_bboxes(manifest: dict) -> Iterator[str]:
    """Yield the BBOX strings in feed order: row major from the south-west corner."""
    grid = manifest["grid"]
    x_edges, y_edges = grid["columnEdges"], grid["rowEdges"]
    for row in range(grid["rows"]):
        y0, y1 = y_edges[row], y_edges[row + 1]
        for column in range(grid["columns"]):
            yield f"{x_edges[column]},{y0},{x_edges[column + 1]},{y1}"


def render_link(manifest: dict, bbox: str, index: int) -> str:
    """One ``<link rel="section">`` element exactly as the legacy feed renders it."""
    feed = manifest["feed"]
    title = manifest["titleTemplate"].format(index=index, count=feed["sectionCount"])
    return manifest["linkTemplate"].format(bbox=bbox, title=title)


def iter_document(manifest: dict, limit: int | None = None):
    """Yield the fixture in chunks, so a 127 MB document is never held in memory."""
    head = (FIXTURE_DIR / HEAD_FILE).read_text(encoding="utf-8")
    tail = (FIXTURE_DIR / TAIL_FILE).read_text(encoding="utf-8")
    pinned = manifest.get("normalisations", {}).get("pinnedUpdated")
    if pinned:
        stamp = f"<updated>{pinned}</updated>"
        head = UPDATED_RE.sub(stamp, head)
        tail = UPDATED_RE.sub(stamp, tail)
    yield head.rstrip(LINE_SEP) + LINE_SEP
    total = manifest["feed"]["sectionCount"]
    count = limit if limit is not None else total
    for index, bbox in enumerate(iter_bboxes(manifest), start=1):
        if index > count:
            break
        yield render_link(manifest, bbox, index) + LINE_SEP
    yield tail.lstrip(LINE_SEP)


def measure(manifest: dict, limit: int | None = None) -> tuple[int, int, str]:
    """Return the link count, byte count and sha256 of the generated document."""
    digest = hashlib.sha256()
    size = 0
    links = 0
    for chunk in iter_document(manifest, limit=limit):
        data = chunk.encode("utf-8")
        digest.update(data)
        size += len(data)
        links += chunk.count('<link rel="section"')
    return links, size, digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", type=Path, help=f"defaults to docs/fixtures/atom/{MANIFEST_FILE}")
    parser.add_argument("--out", type=Path, help="write here instead of stdout")
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare the generated document with manifest['expected'] and print no document",
    )
    parser.add_argument(
        "--limit", type=int, help="only this many section links, for smoke tests (implies no digest check)"
    )
    args = parser.parse_args(argv)

    try:
        manifest = load_manifest(args.manifest)
    except (FixtureError, OSError, ValueError) as exc:
        print(f"gen_atom_stress_fixture: {exc}", file=sys.stderr)
        return 1

    links, size, sha256 = measure(manifest, limit=args.limit)

    if args.check:
        if args.limit is not None:
            print("gen_atom_stress_fixture: --check needs the full document", file=sys.stderr)
            return 1
        expected = manifest.get("expected", {})
        problems = []
        if expected.get("sectionLinks") != links:
            problems.append(f'section links {links} != {expected.get("sectionLinks")}')
        if expected.get("bytes") != size:
            problems.append(f'bytes {size} != {expected.get("bytes")}')
        if expected.get("sha256") != sha256:
            problems.append(f"sha256 {sha256} != {expected.get('sha256')}")
        if problems:
            print("gen_atom_stress_fixture: fixture drifted:", file=sys.stderr)
            for problem in problems:
                print(f"  {problem}", file=sys.stderr)
            return 1
        print(f"ok: {links} section links, {size} bytes, sha256 {sha256}")
        return 0

    if args.out:
        with args.out.open("w", encoding="utf-8") as handle:
            for chunk in iter_document(manifest, limit=args.limit):
                handle.write(chunk)
        print(f"wrote {size} bytes with {links} section links to {args.out}", file=sys.stderr)
        return 0

    for chunk in iter_document(manifest, limit=args.limit):
        sys.stdout.write(chunk)
    return 0


if __name__ == "__main__":
    sys.exit(main())
