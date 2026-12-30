#!/usr/bin/env python3
"""Offline checks for the documentation portal (#1597, epic #1589).

Part of the portal is generated, and a generated page is only trustworthy while
it still matches what generated it. This suite holds that equality plus the
structural facts a build depends on - reachability, include targets,
cross-references, the pin the build installs from - without running Sphinx, so it
costs milliseconds and needs neither the docs environment nor network access.
Building is the docs job's business; this is the part that fails a pull request
instead of a documentation deployment. The developer reference of #1599 is held to
the same standard: its ``autosummary`` targets and its entity relationship
diagram are claims about the code, and the code is read here to confirm them.

Three of these checks earned their place while #1597 was implemented: an
``{include}`` one directory level off, which MyST reports as *file not found*
while still writing an empty page; an RST ``.. toctree::`` inside a ``.md`` file,
which MyST renders as a paragraph and so publishes a section with no navigation;
and a toctree entry carrying the indent the RST form requires inside a fenced
MyST directive, where that indent becomes part of the document name. All three
"built successfully".

The last group of checks asks the one question a build cannot ask about itself:
whether the exit status of the pinned strict build really decides. It builds a
clean tree and a deliberately broken one against the same Sphinx and the same
flags the docs job uses, and pins the contrast - the broken tree exits non-zero
with ``-W`` and exits 0 without it, having written its HTML either way. Those
checks skip out loud when Sphinx is not installed and fail when
``MRMAP_DOCS_PYTHON`` names an interpreter that cannot import it.

Two checks came from the #1537 docs job failing while this suite stayed green:
a relative Markdown link inside an included note, which MyST resolves against
the *wrapper document's* directory rather than the note's own, and a code fence
naming a language Pygments has no lexer for, which ``-W`` turns into a build
failure. Both ask the portal what the build will make of it, so the first is
about where a link lands and the second runs the pinned toolchain's own
Pygments over the fences when ``MRMAP_DOCS_PYTHON`` names its interpreter.

Run from the repository root: ``python3 scripts/test_docs_build.py``.
Exit 0 when every check passes, 1 with the failed ones listed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "docs" / "source"
CONF = SOURCE / "conf.py"
EXTENSION = SOURCE / "_ext" / "mrmap_docs.py"
REQUIREMENTS = ROOT / "backend" / ".requirements" / "docs.txt"
DOCKERFILE = ROOT / "docker" / "docs" / "Dockerfile"
READTHEDOCS = ROOT / ".readthedocs.yaml"
WORKFLOW = ROOT / ".github" / "workflows" / "docs.yml"
GENERATOR = ROOT / "scripts" / "gen_docs_design.py"
TUTORIALS_SCRIPT = ROOT / "scripts" / "docs_tutorials.py"
GENERATED = ("design", "release_notes")
SKIP_DIRS = {"_ext", "_static", "_templates", "locale", "build", "_build"}

#: The flags the strict build of ``.github/workflows/docs.yml`` runs with, and
#: the ones the exit-status contract below is demonstrated with. Asserted
#: against the workflow rather than assumed, because a gate whose flags drifted
#: from the ones being tested is a gate that stopped meaning something.
STRICT_FLAGS = ["-b", "html", "-E", "-W", "--keep-going"]

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}: {detail}")
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}"
          + (f"  - {detail}" if detail and not ok else ""))


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def documents(base: Path = SOURCE) -> list[Path]:
    """Every portal document, the way Sphinx collects them."""
    return sorted(
        path for path in base.rglob("*")
        if path.is_file() and path.suffix in {".rst", ".md"}
        and not (set(path.relative_to(base).parts) & SKIP_DIRS))


def blocks(text: str, directive: str) -> list[str]:
    """The bodies of every ``directive`` block, in either dialect.

    RST spells a directive ``.. name::`` with an indented body; MyST spells the
    same one as a fenced block whose option lines are flush left. Both are
    matched here because a document may legitimately use either - which of them
    it *should* use for its file type is checked separately.
    """
    fenced = re.compile(
        r"^```\s*\{\s*" + directive + r"\s*\}\s*(.*)\n(.*?)^```\s*$",
        re.MULTILINE | re.DOTALL)
    simple = re.compile(
        r"^\.\.\s+" + directive + r"::\s*\n((?:[ \t]*\n|[ \t]+\S.*(?:\n|$))*)",
        re.MULTILINE)
    return ([head + body for head, body in fenced.findall(text)]
            + simple.findall(text))


def entries_in(block: str) -> list[str]:
    """Toctree entries of one body; option lines and comments are not entries."""
    entries = []
    for line in block.splitlines():
        stripped = line.strip()
        # An option line starts with a colon and a comment with ``..`` plus a
        # space - not with ``../``, which is how a relative entry starts.
        if not stripped or stripped.startswith(":") \
                or re.match(r"\.\.(\s|$)", stripped):
            continue
        entry = stripped.split(" #")[0].split("<<")[0].strip()
        # Sphinx and MyST accept the ``Title <document>`` spelling, where the
        # title is decoration and the bracketed target names the page; an
        # entry read through its title hides the page it links and reports
        # that page as an orphan.
        titled = re.fullmatch(r".*\s<([^<>]+)>", entry)
        entries.append(titled.group(1) if titled else entry)
    return entries


def resolve(from_page: Path, entry: str) -> Path | None:
    """The document a toctree entry or ``:doc:`` target names, from ``from_page``."""
    base = (from_page.parent / entry).resolve()
    if base.suffix in {".rst", ".md"}:
        return base if base.is_file() else None
    for candidate in (Path(str(base) + ".md"), Path(str(base) + ".rst"),
                      base / "index.md", base / "index.rst", base):
        if candidate.is_file():
            return candidate
    return None


FENCE_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<fence>`{3,}|~{3,})[ \t]*"
                      r"(?P<info>[^\n:]*)$", re.MULTILINE)


def fenced(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` offsets of every fenced code block, fences included.

    A fence opens with the shortest run of backticks or tildes that closes it
    again at the same indent, so a four-backtick ```` {include} ```` wrapper and
    the three-backtick blocks nested in it both end where the parser ends them.
    """
    spans: list[tuple[int, int]] = []
    pos = 0
    while True:
        open_ = FENCE_RE.search(text, pos)
        if not open_:
            return spans
        indent, marks, info = open_.groups()
        close = re.compile(
            "^" + "[ ]{%d}" % len(indent) + marks[0] + "{" + str(len(marks)) + "}[ \t]*$",
            re.MULTILINE)
        close_ = close.search(text, open_.end())
        end = close_.end() if close_ else len(text)
        if info.strip():  # a closing fence carries no language
            spans.append((open_.start(), end))
        pos = end if close_ else len(text)


def prose(text: str) -> str:
    """The text with every fenced block's content blanked to newlines."""
    spans = fenced(text)
    if not spans:
        return text
    out, pos = [], 0
    for start, end in spans:
        out.append(text[pos:start])
        out.append("\n" * text.count("\n", start, end))
        pos = end
    out.append(text[pos:])
    return "".join(out)


def myst_directive_headings(text: str) -> list[tuple[int, str, str]]:
    """``(line_number, name, options)`` of every top-level MyST directive.

    Only a heading at column zero counts: the directive parser gives no indent
    to the state that checks ``name`` after ``{``, so an indented one is literal
    text - which is what makes a nested ```` ```{eval-rst} ```` inside an
    include's four-backtick body invisible here, as it is to MyST itself.
    """
    headings = []
    for match in re.finditer(r"^```\s*\{\s*([a-zA-Z][a-zA-Z0-9_-]*)\s*\}"
                             r"([^\n]*)$", text, re.MULTILINE):
        if FENCE_RE.match(text, match.start()) is None:
            continue  # a longer fence - it opens a block this directive lives in
        headings.append((text.count("\n", 0, match.start()) + 1,
                         match.group(1), match.group(2)))
    return headings


# ---------------------------------------------------------------- generator ---
def test_generated_pages_match_the_generator() -> None:
    """The committed generated pages are what the generator writes today.

    Run against a throw-away tree, so the working copy is never touched.
    """
    committed = {page.relative_to(SOURCE): read(page)
                 for name in GENERATED
                 for page in (SOURCE / name).rglob("*") if page.is_file()}
    spec = importlib.util.spec_from_file_location("gen_docs_design", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory() as tmp:
        module.SOURCE = Path(tmp)
        module.main()
        produced = {page.relative_to(Path(tmp)): read(page)
                    for page in Path(tmp).rglob("*") if page.is_file()}
    difference = sorted(
        {str(key) for key in produced.keys() ^ committed.keys()}
        | {str(key) for key in produced if produced[key] != committed.get(key)})
    check("the generated pages are what scripts/gen_docs_design.py writes",
          produced == committed, ", ".join(difference))


# ---------------------------------------------------------------- tutorials ---
def test_tutorials_still_agree_with_the_harness() -> None:
    """The generated tutorial page matches the scenarios, steps and pictures (#1602).

    The walkthroughs quote the acceptance harness verbatim, so the harness is
    their source of truth: a reworded step, a route that left ``support/paths.ts``,
    a picture without its manifest entry or a manifest that left the page all
    build successfully and publish a page that quietly stopped describing the
    product. The checks are the harness's own files read offline — no node, no
    stack, milliseconds.
    """
    spec = importlib.util.spec_from_file_location("docs_tutorials", TUTORIALS_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    problems = module.check()
    check("the tutorial page agrees with the features, the step library and the pictures",
          not problems, "; ".join(problems))


# ----------------------------------------------------------------- coverage ---
def included_targets() -> dict[str, list[Path]]:
    """Every ``{include}`` target of the portal, resolved to a repository path."""
    includes: dict[str, list[Path]] = {}
    for page in documents():
        for body in blocks(read(page), "include"):
            target = body.splitlines()[0].split()[0]
            includes.setdefault(str((page.parent / target).resolve()), []).append(page)
    return includes


def test_every_authored_note_is_rendered_exactly_once() -> None:
    """Each note the repository quotes as authority reaches the portal once.

    The notes under ``docs/`` are the one part of the portal not authored in the
    portal tree: ``AGENTS.md``, the README and the project skills quote those
    paths. Both a note nobody includes and a note included twice are faults - the
    first hides content, the second gives a reader two URLs for one document.
    """
    authored = (sorted((ROOT / "docs").glob("*.md"))
                + sorted((ROOT / "docs" / "architecture" / "decisions").glob("*.md"))
                + sorted((ROOT / "docs" / "images").glob("*/README.md")))
    includes = included_targets()
    for note in authored:
        found = includes.get(str(note.resolve()), [])
        check(f"rendered exactly once: {note.relative_to(ROOT)}",
              len(found) == 1, f"{len(found)} including page(s)")
    for key, pages in sorted(includes.items()):
        check(f"the included file exists: {Path(key).relative_to(ROOT)}",
              Path(key).is_file(),
              "included by "
              + ", ".join(str(p.relative_to(ROOT)) for p in pages))


def test_every_document_is_reachable_from_the_root() -> None:
    """No page is orphaned.

    ``orphan_warnings`` is off, so an unreachable page is silent: it builds, it
    gets published, and no navigation leads to it. That is how the eight design
    notes stayed invisible for the whole life of the corpus while the README
    quoted them.
    """
    entries = {page: [entry for block in blocks(read(page), "toctree")
                      for entry in entries_in(block)]
               for page in documents()}
    root = SOURCE / "index.rst"
    reachable, queue = {root}, [root]
    while queue:
        page = queue.pop()
        for entry in entries.get(page, []):
            target = resolve(page, entry)
            if target and target not in reachable:
                reachable.add(target)
                queue.append(target)
    orphans = [page for page in documents()
               if page not in reachable
               and page.stem not in {"genindex", "search"}
               and "_generated" not in read(page)]
    check("every portal document is reachable from index.rst", not orphans,
          ", ".join(str(p.relative_to(ROOT)) for p in orphans))


def test_no_directive_is_written_in_the_wrong_dialect() -> None:
    """A directive inside a ``.md`` file is MyST syntax and nothing else.

    ``.. toctree::`` in Markdown is a paragraph, and MyST spells the same
    directive as a fenced block. The two read alike in a diff and only one of
    them produces navigation or a table.
    """
    bad = [page for page in documents()
           if page.suffix == ".md"
           and re.search(r"^\.\.\s+(toctree|list-table|include|note|warning"
                         r"|figure|code-block|mermaid|graphviz|image)\s*::",
                         read(page), re.MULTILINE)]
    check("no RST directive syntax inside a Markdown page", not bad,
          ", ".join(str(p.relative_to(ROOT)) for p in bad))


def test_markdown_toctree_entries_are_flush_left() -> None:
    """An entry inside a fenced MyST toctree carries no indent of its own.

    The indentation the RST form needs becomes part of the document name inside a
    fenced block, so the entry resolves to nothing and the section publishes with
    an empty navigation.
    """
    indented = []
    for page in documents():
        if page.suffix != ".md":
            continue
        for block in blocks(read(page), "toctree"):
            indented += [f"{page.relative_to(ROOT)}: {line!r}"
                         for line in block.splitlines()
                         if line.startswith(" ") and line.strip()
                         and not line.strip().startswith(":")]
    check("toctree entries of a Markdown page are flush left", not indented,
          "; ".join(indented))


def test_toctree_entries_survive_the_title_url_spelling() -> None:
    """A ``Title <document>`` entry names the page behind its title.

    Sphinx and MyST accept that spelling, so the extraction the reachability
    walk is built on has to read the bracketed target through the title and
    survive the indent the entry may carry with it - an entry read whole
    resolves to nothing and its page is reported as an orphan.
    """
    text = ("```{toctree}\n"
            ":hidden:\n"
            "\n"
            "plain-page\n"
            "The Titled Page <titled-page>\n"
            "    An Indented Title <nested/indented-page>\n"
            "```\n")
    got = entries_in(blocks(text, "toctree")[0])
    check("toctree entries read the target through a 'Title <URL>' title",
          got == ["plain-page", "titled-page", "nested/indented-page"],
          repr(got))


def test_title_adornments_are_long_enough() -> None:
    """A title is adorned by a rule at least as long as the title itself.

    docutils reports the shorter form as a title that "is not underlined" and
    renders the heading as body text, so the section vanishes from the table of
    contents while still being readable on the page. This was the most frequent
    single fault found while #1597 repaired the corpus.
    """
    short = []
    for page in documents():
        lines = read(page).splitlines()
        # A fenced block is not a heading, and its delimiter is a rule as far as
        # a character test is concerned: only look outside the fences.
        inside = False
        for index in range(len(lines) - 1):
            rule, title = lines[index], lines[index - 1] if index else ""
            if rule.startswith("```"):
                inside = not inside
                continue
            if inside or not rule or set(rule) - set("=-~^\"'`#+*"):
                continue
            if not title.strip() or set(title) & set("=-~^\"'`#+*"):
                continue
            if len(rule) < len(title):
                short.append(f"{page.relative_to(ROOT)}: {title!r}")
    check("every title adornment is at least as long as its title", not short,
          "; ".join(short))


def test_theme_assets_exist() -> None:
    """Every static asset the config names is a file git carries.

    Two faults hide here, and CI found the first one after a local tree that
    already had both had passed. A ``html_css_files`` entry naming a sheet that
    was never written is not checked by Sphinx at all, so the portal publishes
    without its styling and nothing is reported. And a ``html_static_path``
    entry that names an empty directory is a warning - which -W turns into a
    failure - while git itself never commits an empty directory, so the checkout
    has no such path at all.
    """
    conf = read(CONF)
    source = SOURCE
    for name in re.findall(r'"([^"]+\.css)"', conf):
        check(f"the stylesheet {name} the config names exists",
              (source / "_static" / name).is_file())
    paths = re.search(r"html_static_path\s*=\s*\[([^\]]*)\]", conf)
    for entry in re.findall(r'"([^"]+)"', paths.group(1)) if paths else []:
        directory = source / entry
        check(f"the static path {entry} exists and is committed",
              directory.is_dir() and any(p.is_file() for p in directory.rglob("*")))


# ------------------------------------------------------------ cross-references ---
def test_doc_references_resolve() -> None:
    """Every ``:doc:`` and ``{doc}`` target names a document that exists."""
    broken = []
    for page in documents():
        text = read(page)
        targets = (re.findall(r":doc:`[^`<]*<([^>]+)>`", text)
                   + re.findall(r":doc:`([^`<>]+)`", text)
                   + re.findall(r"\{doc\}`[^`<]*<([^>]+)>`", text)
                   + re.findall(r"\{doc\}`([^`<>]+)`", text))
        for target in targets:
            if resolve(page, target.strip()) is None:
                broken.append(f"{page.relative_to(ROOT)} -> {target}")
    check("every :doc: target resolves", not broken,
          "; ".join(sorted(set(broken))))


def test_ref_targets_have_a_label() -> None:
    """Every ``:ref:`` and ``{ref}`` names a label some document defines.

    Labels are written explicitly rather than generated from section titles, so a
    renamed heading cannot break a cross-reference - and a reference to a label
    that was never written is caught here rather than by a reader. The MyST
    spelling of the role arrived with the notes, whose fenced examples quote it
    as syntax, so fenced blocks are blanked before the scan.
    """
    labels: set[str] = set()
    for page in documents():
        text = read(page)
        labels |= set(re.findall(r"^\.\.\s+_([^:\s]+):", text, re.MULTILINE))
        labels |= set(re.findall(r"^\(([^)\s]+)\)=$", text, re.MULTILINE))
    broken = []
    roles = re.compile(r"(?::ref|\{ref\})`([^`<]*)(?:<([^>]*)>)?`")
    for page in documents():
        for explicit, shorthand in roles.findall(prose(read(page))):
            target = (shorthand or explicit).strip()
            if target and target not in labels:
                broken.append(f"{page.relative_to(ROOT)} -> {target}")
    check("every :ref: names a label that is defined", not broken,
          "; ".join(sorted(set(broken))))


def test_rst_explicit_links_resolve() -> None:
    """RST inline links name a real target, document, or absolute URL."""
    labels: set[str] = set()
    pages = [page for page in documents() if page.suffix == ".rst"]
    for page in pages:
        labels |= set(re.findall(r"^\.\.\s+_([^:\s]+):", read(page), re.MULTILINE))
        labels |= set(re.findall(r"^\(([^)\s]+)\)=$", read(page), re.MULTILINE))

    broken = []
    pattern = re.compile(r"(?<!`)`[^`<>]+<([^<>]+)>`_(?!`)")
    for page in pages:
        for target in pattern.findall(read(page)):
            target = target.strip()
            if urlsplit(target).scheme or target.startswith("//"):
                continue
            if target.endswith("_") and target[:-1] in labels:
                continue
            local_target = target[:-1] if target.endswith("_") else target
            local_target = local_target.split("#", 1)[0]
            if local_target and resolve(page, local_target) is None:
                broken.append(f"{page.relative_to(ROOT)} -> {target}")
    check("every RST inline target resolves", not broken,
          "; ".join(sorted(set(broken))))


def test_local_links_of_the_authored_corpus_resolve() -> None:
    """Every relative Markdown link under ``docs/`` points at a real file.

    A note written for the repository tree and rendered into the portal tree is
    where this breaks: the target exists on GitHub and not in the build, or the
    other way round. A directory is not a page either - the portal publishes
    documents, so a link at a directory is a 404 in the built site.
    """
    broken = []
    for note in sorted((ROOT / "docs").rglob("*.md")):
        for target in re.findall(r"\]\((?!https?://|mailto:|#)([^)\s]+)",
                                 read(note)):
            if not (note.parent / target.split("#")[0]).resolve().is_file():
                broken.append(f"{note.relative_to(ROOT)} -> {target}")
    check("every relative link of the authored corpus is a file", not broken,
          "; ".join(broken))


LINK_TARGET_RE = re.compile(r"(?<!!)\[[^][\n]*\]\((?!https?://|mailto:|#)([^)\s]+)")


def included_relative_links() -> list[tuple[Path, int, str, Path]]:
    """``(wrapper, line, target, candidate)`` for every relative link in a note.

    A relative Markdown link inside an included note resolves, in the portal,
    against the *wrapper document's* directory: MyST hands the link through with
    the body and Sphinx's std domain resolves it relative to the document being
    read - which is why ``docs/architecture.md`` may link ``metadata-identity.md``
    flatly through ``design/architecture.md`` while the same relative form aimed
    at the agent reference warned in the #1537 build. ``:relative-docs:`` steers
    only ``{doc}``-style targets, not these links.
    """
    found = []
    for wrapper in documents(SOURCE):
        for line, name, options in myst_directive_headings(read(wrapper)):
            if name != "include" or "parser=md" in options:
                continue  # included RST resolves relative to itself
            target = options.strip().split("#", 1)[0]
            if not target:
                continue
            note = (wrapper.parent / target).resolve()
            if not note.is_file() or SOURCE in note.parents:
                continue  # generated portal content already resolves in place
            masked = prose(read(note))  # keeps line numbers: spans blank to newlines
            for number, link_line in enumerate(masked.splitlines(), start=1):
                for link in LINK_TARGET_RE.findall(link_line):
                    relative, _, _ = link.partition("#")
                    relative = relative.strip()
                    if relative:
                        found.append((wrapper, number, link,
                                      Path(posixpath.normpath(
                                          str(PurePosixPath(
                                              wrapper.relative_to(SOURCE).parent,
                                              relative))))))
    return found


def test_relative_links_of_included_notes_resolve_in_the_portal() -> None:
    """A relative link in an included note lands on a portal document, not a 404.

    The authored-corpus check asks whether a link points at a file; this asks
    the build's own question, because the two disagree exactly where #1537 broke:
    the target exists next to the note on GitHub, so the corpus check passes,
    while the wrapper-relative resolution the build performs lands outside the
    source tree. A candidate is sound when it stays inside ``docs/source`` and
    names a document; anything else is a link Sphinx publishes unresolved.
    """
    broken = []
    for wrapper, number, link, candidate in included_relative_links():
        if candidate.parts and candidate.parts[0] == "..":
            broken.append(f"{wrapper.relative_to(ROOT)}:{number} -> {link}"
                          f" (leaves the source tree)")
        elif candidate.suffix not in {".md", ".rst"} \
                or not (SOURCE / candidate).is_file():
            broken.append(f"{wrapper.relative_to(ROOT)}:{number} -> {link}"
                          f" (resolves to {candidate})")
    check("relative links of included notes resolve in the portal", not broken,
          "; ".join(broken))


# ------------------------------------------------------------------- config ---
def test_configuration_holds_the_contracts_the_pages_depend_on() -> None:
    conf = read(CONF)
    check("the MyST parser is loaded", '"myst_parser"' in conf)
    check("the project extension is loaded", '"mrmap_docs"' in conf)
    check("Markdown is a recognised source suffix", '".md"' in conf)
    check("include fences are directives",
          "myst_fence_as_directive" in conf and '"include"' in conf)
    check("headings get anchors so notes can link into each other",
          "myst_heading_anchors" in conf)
    check("the theme is declared", "sphinx_rtd_theme" in conf)
    check("the documented language is declared, for the root element and search",
          'language = "en"' in conf)
    check("private hosts are never link-checked",
          "linkcheck_ignore" in conf and "127.0.0.1" in conf)
    check("a generated artifact inside the tree can never be a source",
          '"build"' in conf and '"_build"' in conf)
    check("the release string comes from the canonical VERSION file",
          "VERSION" in conf and "release" in conf)
    check("autodoc failure is a decision and not a surprise",
          "MRMAP_DOCS_AUTODOC" in conf)
    # The stub pages an autosummary block generates are the reference itself in the
    # generated mode, so their exclusion cannot be a constant of the configuration:
    # conf.py excluding them made the documented opt-in fail its own strict build,
    # which the placeholder-only builds of CI could not see (#1599 review).
    check("the stub directory is not excluded from the sources unconditionally",
          '"**/_autosummary"' not in conf)
    extension = read(EXTENSION)
    check("only the placeholder branches exclude the stub directory",
          extension.count("_exclude_stale_stubs(app)\n") == 2
          and 'AUTOSUMMARY_DIR_PATTERN = "**/_autosummary"' in extension
          and "app.config.exclude_patterns" in extension)
    check("real autodoc directives are registered before being reported effective",
          'app.setup_extension("sphinx.ext.autodoc")' in extension)
    check("autosummary follows the autodoc decision instead of deciding again",
          'app.setup_extension("sphinx.ext.autosummary")' in extension
          and 'placeholders["autosummary"] = _ReferencePlaceholder' in extension)
    check("the placeholder accepts the autosummary options the pages use",
          all(f'"{option}"' in extension
              for option in ("toctree", "recursive", "template", "caption")))
    check("diagram blocks degrade to their source rather than to nothing",
          "MermaidSourceDiagram" in extension
          and "GraphvizSourceDiagram" in extension)
    check("rendered Mermaid uses and includes the vendored local renderer",
          "mermaid_use_local = MERMAID_RENDERER_FILENAME" in extension
          and "_copy_vendored_mermaid" in extension)
    check("no diagram renderer is ever fetched over the network",
          "requests.get" not in extension and "urlopen" not in extension)
    check("every build writes its provenance beside its output",
          "provenance.json" in extension
          and all(key in extension for key in
                  ('"builder"', '"documented_commit"', '"autodoc"', '"diagrams"')))


# ------------------------------------------------------- developer reference ---
#: The backend package a dotted autosummary target or an ERD node id resolves in.
BACKEND = ROOT / "backend"


def _class_defined(module_file: Path, name: str) -> bool:
    """Whether ``module_file`` defines ``name`` as a class or a top-level function."""
    if not module_file.is_file():
        return False
    return bool(re.search(r"^(?:class|def)\s+" + re.escape(name) + r"\b",
                          read(module_file), re.MULTILINE))


#: Every module the backend declares models in, plus the shared mixins of
#: ``extras/models.py``. A column the ERD attributes to a model is often declared
#: on one of its abstract bases, and those live here.
MODEL_MODULES = sorted(set(BACKEND.glob("*/models/*.py"))
                       | set(BACKEND.glob("*/models.py")))

#: One row of a ``graph_models`` table: the name in the ported cell and the field
#: type next to it. ``_attr`` rows are a model's columns; the rows of an edge label
#: are the relation the edge is drawn for.
_ATTR_ROW = re.compile(r'port="_attr">([^<]+)</td>\s*<td[^>]*>([^<]+)</td>')
_RELATION_ROW = re.compile(
    r"<tr><td align=\"left\">([a-z_][a-z0-9_]*)</td>"
    r"\s*<td[^>]*>([A-Za-z][A-Za-z0-9_]*)</td></tr>")
_NODE_TABLE = re.compile(
    r"\b([a-z][a-z0-9_]*)_models_([a-z][a-z0-9_]*)_([A-Z]\w*)\s*\[label=<\s*"
    r"(.*?)>\s*[,\]]",
    re.DOTALL)
_EDGE_TABLE = re.compile(
    r"\b([a-z][a-z0-9_]*)_models_([a-z][a-z0-9_]*)_([A-Z]\w*)\s*->\s*"
    r"([a-z][a-z0-9_]*)_models_([a-z][a-z0-9_]*)_([A-Z]\w*)"
    r"\s*\[label=<\s*(.*?)>\s*[,\]]",
    re.DOTALL)

_texts: dict[Path, str] = {}


def _module_text(module: Path) -> str:
    if module not in _texts:
        _texts[module] = read(module) if module.is_file() else ""
    return _texts[module]


def _class_block(text: str, name: str) -> str:
    """The body of the top-level class ``name``, up to the next top-level statement."""
    header = re.search(r"^class " + re.escape(name) + r"\([^\n]*\):\s*\n",
                       text, re.MULTILINE)
    if not header:
        return ""
    body = []
    for line in text[header.end():].splitlines():
        if line.strip() and not line[:1].isspace():
            break
        body.append(line)
    return "\n".join(body)


def _class_bases(text: str, name: str) -> list[str]:
    """The names in the base list of the top-level class ``name``.

    Qualified bases (``models.Model``) and keyword arguments are left out: they name
    something outside the model modules, so there is nothing to follow here.
    """
    header = re.search(r"^class " + re.escape(name) + r"\(([^)]*)\)",
                       text, re.MULTILINE)
    if not header:
        return []
    return [part.strip() for part in header.group(1).split(",")
            if part.strip() and "=" not in part and "." not in part]


def _class_chain(module: Path, name: str,
                 seen: set[tuple[str, str]] | None = None) -> tuple[list[str], list[str]]:
    """The class bodies a model's columns come from, and the bases it could not follow.

    The ERD claims a column belongs to a model; ``graph_models`` gets it from the
    whole inheritance, abstract bases and mixins included. Following it here is what
    makes the claim verifiable instead of merely plausible: the metadata columns are
    declared once, in ``registry/models/metadata.py``, and a check that looked only
    in ``registry/models/service.py`` would reject them.
    """
    seen = seen if seen is not None else set()
    if (str(module), name) in seen:
        return [], []
    seen.add((str(module), name))
    text = _module_text(module)
    block = _class_block(text, name)
    if not block:
        return [], [name]
    blocks, unresolved = [block], []
    for base in _class_bases(text, name):
        bases = [m for m in MODEL_MODULES
                 if re.search(r"^class " + re.escape(base) + r"\b",
                              _module_text(m), re.MULTILINE)]
        if not bases:
            unresolved.append(base)
            continue
        base_blocks, base_unresolved = _class_chain(bases[0], base, seen)
        blocks.extend(base_blocks)
        unresolved.extend(base_unresolved)
    return blocks, unresolved


def _model_has_column(package: str, module: str, name: str,
                      column: str, field_type: str) -> bool:
    """Whether the model declares ``column`` as ``models.<field_type>`` on itself.

    A column the backend does not declare anywhere in the model modules is not on
    the model either, so the third-party bases this cannot follow (treebeard's
    ``Node``, Django's ``Group``) are not a reason to let an invented column
    through: a diagram that depicts one has to pick a column it can show.
    """
    blocks, _unresolved = _class_chain(
        BACKEND / package / "models" / f"{module}.py", name)
    declared = re.compile(
        r"^\s+" + re.escape(column) + r"\s*(?::[^=\n]+)?=\s*models\."
        + re.escape(field_type) + r"\b", re.MULTILINE)
    return any(declared.search(block) for block in blocks)


def test_developer_reference_pages_tie_to_the_code() -> None:
    """The generated-reference surfaces (#1599) name things that exist.

    An ``autosummary`` entry, an ERD node and an ERD column are all claims about the
    code, and all are cheap to verify offline: the entry's module has to be a file
    and its attribute has to be defined there, and a depicted column has to be a
    field of that model. Without this the reference rots silently in the direction
    that matters most - a summary whose stub was never generated, or a diagram of a
    renamed model or column - because a placeholder build reports none of them as an
    error, and the page sends the reader to the model reference as the authority for
    every column it draws.
    """
    targets = 0
    for page in documents():
        for block in blocks(read(page), "autosummary"):
            body = block.splitlines()
            check(f"autosummary of {page.relative_to(SOURCE)} writes its stubs "
                  "beside itself, which the placeholder mode then excludes",
                  any(line.strip().startswith(":toctree:")
                      and "_autosummary" in line for line in body),
                  " ".join(line for line in body if line.strip())[:80])
            for entry in entries_in(block):
                module, _, attribute = entry.rpartition(".")
                targets += 1
                check(f"autosummary target {entry} of "
                      f"{page.relative_to(SOURCE)} is defined",
                      _class_defined(BACKEND / (module.replace(".", "/") + ".py"),
                                     attribute))
    check("the standard reference surfaces are actually used", targets >= 8,
          f"{targets} autosummary entries across the tree")

    erd = SOURCE / "models" / "erd.rst"
    check("the entity relationship diagram is part of the model reference",
          erd.is_file())
    if erd.is_file():
        text = read(erd)
        check("the ERD is an explicit target the model index can link to",
              ".. _erd:" in text)
        check("the ERD is a Graphviz block, so it renders where dot exists "
              "and shows its source where it does not",
              any("digraph" in block for block in blocks(text, "graphviz")))
        check("the ERD names the upstream generator rather than a bespoke one",
              "graph_models" in text and "django_extensions" in text)
        check("the ERD says how to regenerate it",
              "manage.py graph_models" in text)
        # A node table is the one with the model's own rows in it; the table of an
        # edge label has relation rows only, and its node id is the edge's target.
        nodes = [(package, module, name)
                 for package, module, name, table in _NODE_TABLE.findall(text)
                 if "port=\"_attr\"" in table or "port=\"_base\"" in table]
        check("the ERD depicts models, so there is something to hold it to",
              len(set(nodes)) >= 5, str(sorted(set(nodes))))
        for package, module, name in sorted(set(nodes)):
            check(f"the ERD node {name} is a model of {package}.{module}",
                  _class_defined(BACKEND / package / "models" / f"{module}.py", name))

        # The rows are the part a rename moves: a column that is no longer a field
        # of the model is a picture of software that does not exist, and the page
        # itself points at the model reference as the authority for every one of
        # them. Inherited columns count as the model's - that is what graph_models
        # draws - so the inheritance is followed into the abstract bases.
        columns = 0
        for package, module, name, table in _NODE_TABLE.findall(text):
            for column, field_type in _ATTR_ROW.findall(table):
                columns += 1
                check(f"the ERD column {name}.{column} ({field_type}) is a field "
                      f"of {package}.{module}.{name}",
                      _model_has_column(package, module, name, column, field_type))
        check("the ERD draws columns, so there are columns to hold to",
              columns >= 15, str(columns))

        relations = 0
        for edge in _EDGE_TABLE.findall(text):
            package, module, name = edge[:3]
            for field, kind in _RELATION_ROW.findall(edge[6]):
                relations += 1
                check(f"the ERD relation {name}.{field} ({kind}) is a field of "
                      f"{package}.{module}.{name}",
                      _model_has_column(package, module, name, field, kind))
        check("the ERD draws relations, so there are relations to hold to",
              relations >= 5, str(relations))


# ------------------------------------------- the optional generated openapi reference ---
OPENAPI_ARTIFACT = SOURCE / "api" / "openapi.yaml"
OPENAPI_PAGE = SOURCE / "api" / "openapi-reference.rst"
OPENAPI_GENERATOR = ROOT / "scripts" / "gen_openapi_reference.py"


def test_the_generated_openapi_reference_is_optional_and_honest() -> None:
    """The #1600 wiring, offline: a page that presents, never derives.

    Three properties are worth a check each because each has a failure mode
    that reads as success: a page that *looks* populated while its artifact is
    stale or foreign, a renderer smuggled into an offline portal, and a
    committed machine-readable file that Sphinx quietly starts treating as a
    document of its own.
    """
    extension = read(EXTENSION)
    conf = read(CONF)
    check("the OpenAPI mode is a declared knob, not an assumption",
          "MRMAP_DOCS_OPENAPI" in conf and "mrmap_openapi" in conf)
    check("the portal presents the artifact through its own directive",
          'app.add_directive("openapi-reference", OpenApiReference)' in extension)
    check("an artifact without the generator's marker is refused, not rendered",
          "OPENAPI_GENERATOR_MARKER" in extension
          and "mrmap-reference-unavailable" in extension)
    check("the reference is recorded in the build's identity",
          '"openapi"' in extension)
    check("the offline portal bundles no renderer and fetches none",
          "<script" not in extension
          and "jsdelivr" not in extension.lower()
          and "unpkg" not in extension.lower())

    check("the page exists and states both of its states",
          OPENAPI_PAGE.is_file()
          and ".. openapi-reference::" in read(OPENAPI_PAGE))
    check("the page points interactive rendering at the instance",
          OPENAPI_PAGE.is_file()
          and "/api/schema/swagger-ui" in read(OPENAPI_PAGE))
    # A file the corpus publishes must not become a phantom document: the
    # strict ``-W`` build turns "not in any toctree" into a failure, so a
    # committed .yaml that Sphinx considered a source would break every host.
    check("the artifact slot can never become a document",
          OPENAPI_ARTIFACT not in documents())

    if not OPENAPI_ARTIFACT.is_file():
        # Optional by design (#1600): the placeholder is the correct outcome
        # of a portal build, so its absence is reported, not failed.
        print("  ok    no artifact committed; the page degrades to its "
              "placeholder (generate with scripts/gen_openapi_reference.py)")
        return
    try:
        import yaml  # noqa: F401  (the gate needs it; the backend pins it too)
    except ImportError:
        print("SKIP  the committed artifact is not gated here "
              "(PyYAML is not installed for this interpreter)")
        return
    spec = importlib.util.spec_from_file_location("gen_openapi_reference",
                                                  OPENAPI_GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _, problems = module.read_artifact(OPENAPI_ARTIFACT)
    check("the committed artifact passes the generator's gate", not problems,
          "; ".join(problems))


def test_hosting_is_managed_and_the_force_push_publisher_stays_gone() -> None:
    """Hosting is Read the Docs configuration, not a publisher of our own (#1608).

    The retired 2021 script force-pushed a build onto ``gh-pages``, so it could
    not say which version or commit a published page came from, and a failed run
    replaced good documentation with nothing. The revised epic #1589 does not
    want a repository-owned replacement at all: the managed service provides the
    versions, the retention and the build queue. These checks hold that decision,
    because a deleted file and a page of prose are both easy to undo quietly.
    """
    check("the force-push publisher is gone",
          not (ROOT / "docs" / "publish_docs.sh").exists())

    workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    force_pushers = [w.name for w in workflows
                     if "gh-pages" in read(w)
                     and re.search(r"git push[^\n]*(--force|-f)\b", read(w))]
    check("no workflow force-pushes a Pages branch", not force_pushers,
          ", ".join(force_pushers))
    # A Pages deployment job beside the service would be the dual publisher the
    # revised epic refuses, so name one rather than trust the prose about it.
    deployers = [f"{w.name}:{job}" for w in workflows
                 for job in workflow_jobs(read(w))
                 if re.search(r"pages|deploy", job, re.IGNORECASE)]
    check("no Pages deployment job exists beside the managed service",
          not deployers, ", ".join(deployers))

    config = read(READTHEDOCS)
    check("Read the Docs builds from the single docs pin file",
          re.search(r"requirements:\s*\n?\s*-?\s*backend/\.requirements/docs\.txt",
                    config) is not None)
    check("the hosted build treats a warning as a failure, as CI does",
          "fail_on_warning: true" in config)
    # Comments only, this time the other way round: the header of the file
    # explains why it declares no apt packages, and prose about a setting is not
    # the setting. Same distinction the docs-image check above makes.
    declared = "\n".join(line for line in config.splitlines()
                         if not line.lstrip().startswith("#"))
    check("no second package source is declared for the hosted build",
          "apt_packages" not in declared and "pip install" not in declared)
    check("the hosted interpreter is the one the docs pins were frozen with",
          'python: "3.13"' in config and "ubuntu-24.04" in config)
    # The hosted build publishes HTML; it does not repeat the network-dependent
    # link validation the repository already runs. An external host that is down,
    # or a generated release note quoting the tag the promotion has not created
    # yet, must not refuse a reviewed publication (#1800). Comments aside, this
    # is what keeps the deleted ``pre_build`` job deleted.
    check("the hosted build publishes HTML and gates nothing on the network",
          "builder: html" in declared
          and "linkcheck" not in declared and "pre_build" not in declared,
          "linkcheck belongs to docs.yml and docker/docs/entrypoint.sh, not here")
    # Reported rather than dropped: the check moved out of the publication path,
    # it did not leave the repository. CI reports it, the docs image refuses to
    # build its own artifact on a red result.
    entrypoint = ROOT / "docker" / "docs" / "entrypoint.sh"
    check("the corpus is still link-checked as a condition of the docs image",
          entrypoint.is_file() and "-b linkcheck" in read(entrypoint),
          "the hosted job was redundant, not the check")

    hosting = SOURCE / "development" / "documentation-hosting.rst"
    text = read(hosting) if hosting.is_file() else ""
    # Named after the actions the service actually offers, so that a rewrite of
    # this page into a plausible-sounding but wrong rule set fails here.
    check("the hosting rules an administrator has to set are written down",
          all(phrase in text for phrase in
              ("Automation Rules", "Activate version", "Trigger build for version",
               "Changed files", "Hide version")),
          "; ".join(phrase for phrase in
                    ("Automation Rules", "Activate version", "Trigger build for version",
                     "Changed files", "Hide version") if phrase not in text))
    published = hosted_site_url()
    check("the hosted site is the URL the image metadata publishes",
          bool(published) and published in text,
          f"the release workflow publishes {published!r}")


def hosted_site_url() -> str:
    """The documentation URL the image metadata publishes, read from its owner.

    The image labels are written by docker/metadata-action in
    .github/workflows/release-images.yml — the repository's own publisher tool
    was retired with #1799, so the workflow text is the single place that
    decides what a released image says about where its documentation lives.
    """
    match = re.search(r"^\s+org\.opencontainers\.image\.documentation=(\S+)\s*$",
                      read(ROOT / ".github" / "workflows" / "release-images.yml"),
                      re.MULTILINE)
    return match.group(1) if match else ""


def workflow_jobs(text: str) -> list[str]:
    """Job ids of a workflow file, from the two-space indent under ``jobs:``."""
    body = text.split("\njobs:", 1)
    if len(body) < 2:
        return []
    return re.findall(r"^  ([A-Za-z0-9_-]+):\s*$", body[1], re.MULTILINE)


def test_the_decision_record_of_the_benchmark_says_the_same_as_the_policy():
    """The benchmark docs are claims, the machine files are the truth.

    ``docs/cswfacade-benchmark-decision.md`` advertises a gate whose verdict
    is enforced and a tooling which is merged; both are derived from the
    policy and from the CI of the repository. If either moves, the prose has
    to move with it — a decision record which promises an unenforced gate is
    how a benchmark becomes theatre (#1906).
    """
    decision = read(ROOT / "docs" / "cswfacade-benchmark-decision.md")
    policy = json.loads(read(ROOT / "scripts" / "csw_bench_policy.json"))
    enforced = bool(policy.get("reviewed")) and bool(policy.get("block"))
    check("the decision record's status matches the enforcement of the "
          "policy it names",
          ("ready for maintainer decision" in decision) is not enforced,
          {"reviewed": policy.get("reviewed"),
           "block": policy.get("block")})
    ci_sources = "\n".join(read(w)
                            for w in sorted((ROOT / ".github" / "workflows")
                                            .glob("*.yml")))
    tooling_merged = "csw_bench" in ci_sources
    check("the decision record claims the tooling is merged only once CI "
          "runs it",
          ("is merged" in decision) is tooling_merged,
          {"tooling_merged": tooling_merged})


def test_requirements_are_pinned_and_isolated() -> None:
    requirements = read(REQUIREMENTS)
    lines = [line.strip() for line in requirements.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    unpinned = [line for line in lines if "==" not in line]
    check("every docs requirement is pinned to an exact version", not unpinned,
          ", ".join(unpinned))
    pins = {re.split("==", line)[0].strip().lower().replace("_", "-")
            for line in lines if "==" in line}
    for name in ("sphinx", "myst-parser", "sphinx-multiversion",
                 "sphinx-rtd-theme"):
        check(f"{name} is pinned", name in pins, str(sorted(pins)))
    sphinx = next((line for line in lines
                   if line.lower().startswith("sphinx==")), "sphinx=missing")
    check("Sphinx is on a major version the configuration supports",
          int(sphinx.split("==")[1].split(".")[0]) >= 7, sphinx)
    application = [name for name in ("django", "djangorestframework", "gdal",
                                     "psycopg", "celery")
                   if re.search("^" + name + r"\b", requirements.lower(),
                                re.MULTILINE)]
    check("the docs build needs nothing of the application", not application,
          ", ".join(application))
    if DOCKERFILE.is_file():
        # Only the instructions count: the header comment of this image explains
        # the unpinned image it replaced, and prose about that is not an install.
        instructions = "\n".join(line for line in read(DOCKERFILE).splitlines()
                                 if not line.lstrip().startswith("#"))
        check("the docs image installs the pinned docs requirements",
              "backend/.requirements/docs.txt" in instructions
              and "-r /tmp/docs.txt" in instructions)
        check("the docs image installs no second source of Sphinx",
              "python3-sphinx" not in instructions
              and "requirements.txt" not in instructions)
    if READTHEDOCS.is_file():
        declared = re.findall(r"requirements:\s*\n\s*-\s*(\S+)", read(READTHEDOCS))
        check(".readthedocs.yaml names requirements files that exist",
              all((ROOT / name).is_file() for name in declared), str(declared))


# ------------------------------------------------------- the strict build is the gate ---
def _sphinx_interpreter() -> tuple[str | None, str, bool]:
    """The interpreter that can run Sphinx, or why this check cannot run.

    Returns ``(interpreter, reason, is_defect)``. The distinction is the point:

    - ``(path, "", False)`` - Sphinx is there, run the checks.
    - ``(None, reason, False)`` - this host never had Sphinx, so the affected
      checks skip out loud rather than reporting a broken portal.
    - ``(None, reason, True)`` - ``MRMAP_DOCS_PYTHON`` named an interpreter and
      it cannot import Sphinx. That is a defect, not an absent optional tool:
      the docs job names the venv it installed from the one pin file, and a gate
      that skipped whenever that venv broke would stop being checked exactly when
      it started mattering.
    """
    named = os.environ.get("MRMAP_DOCS_PYTHON", "").strip()
    if named:
        if not Path(named).exists():
            return None, f"MRMAP_DOCS_PYTHON={named} does not exist", True
        probe = subprocess.run([named, "-c", "import sphinx"],
                               capture_output=True, text=True)
        if probe.returncode != 0:
            tail = probe.stderr.strip().splitlines()
            return None, (f"MRMAP_DOCS_PYTHON={named} cannot import sphinx: "
                          f"{tail[-1] if tail else 'no output'}"), True
        return named, "", False

    probe = subprocess.run([sys.executable, "-c", "import sphinx"],
                           capture_output=True, text=True)
    if probe.returncode == 0:
        return sys.executable, "", False
    return None, ("no Sphinx on this interpreter (install "
                  "backend/.requirements/docs.txt, or name one with "
                  "MRMAP_DOCS_PYTHON)"), False


def _write_fixtures(base: Path) -> tuple[Path, Path]:
    """A clean tree and a tree with two independent faults, both minimal.

    The faults are the two the portal actually produces: a toctree entry that
    names no document, and a ``:doc:`` target that resolves to nothing. Two of
    them, on two pages, so a build that stopped at the first warning would be
    visible as doing so.
    """
    conf = 'project = "gate"\nextensions = []\nexclude_patterns = ["_build"]\n'
    good = base / "good"
    bad = base / "bad"
    for tree in (good, bad):
        tree.mkdir(parents=True)
        (tree / "conf.py").write_text(conf, encoding="utf-8")
        (tree / "page.rst").write_text(
            "Page\n====\n\nText that references :doc:`page` correctly.\n",
            encoding="utf-8")
    (good / "index.rst").write_text(
        "Gate\n====\n\n.. toctree::\n   :maxdepth: 2\n\n   page\n",
        encoding="utf-8")
    (bad / "index.rst").write_text(
        "Gate\n====\n\n.. toctree::\n   :maxdepth: 2\n\n   page\n   missing\n",
        encoding="utf-8")
    (bad / "page.rst").write_text(
        "Page\n====\n\nSee :doc:`nowhere`.\n", encoding="utf-8")
    return good, bad


def _build(interpreter: str, source: Path, out: Path,
           flags: list[str]) -> tuple[int, str]:
    process = subprocess.run([interpreter, "-m", "sphinx", *flags, "-q",
                              str(source), str(out)],
                             capture_output=True, text=True, cwd=str(ROOT))
    return process.returncode, (process.stdout or "") + (process.stderr or "")


def test_the_strict_build_is_the_gate() -> None:
    """The exit status of the pinned strict build decides, and nothing else does.

    Three facts, each one the failure mode the issue's "native exit status is the
    gate" sentence exists to close, all three demonstrated against the same
    interpreter and the same flags ``docs.yml`` runs with:

    1. A clean tree exits 0 - the gate is satisfiable, so a red is a real red.
    2. A broken tree exits non-zero *and* lists both faults, which is ``-W`` and
       ``--keep-going`` respectively doing their jobs.
    3. The same broken tree **without** ``-W`` exits 0 and still writes its HTML.
       That contrast is the whole reason the flag is in the workflow: without it
       a documentation build publishes quietly broken pages and reports success.
    """
    interpreter, why_unavailable, is_defect = _sphinx_interpreter()
    if interpreter is None:
        # A named interpreter that cannot import Sphinx is a broken environment,
        # reported as a failure; an absent optional tool is a reported skip.
        check("the strict build can run where it was asked to run", not is_defect,
              why_unavailable)
        if not is_defect:
            print(f"SKIP  the strict build exits as the gate ({why_unavailable})")
        return

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        good, bad = _write_fixtures(base)
        clean_code, clean_out = _build(interpreter, good, base / "out-good",
                                       STRICT_FLAGS)
        broken_code, broken_out = _build(interpreter, bad, base / "out-bad",
                                         STRICT_FLAGS)
        lenient_code, _lenient_out = _build(
            interpreter, bad, base / "out-lenient",
            [flag for flag in STRICT_FLAGS if flag != "-W"])
        lenient_pages = list((base / "out-lenient").glob("*.html"))

    check("a clean tree builds with exit status 0", clean_code == 0,
          f"exit {clean_code}: {clean_out[-200:]}")
    check("a broken tree is refused by the native exit status",
          broken_code != 0, f"exit {broken_code}: {broken_out[-200:]}")
    check("the failing build names both faults, not just the first",
          "missing" in broken_out and "nowhere" in broken_out
          and broken_out.count("WARNING") >= 2,
          broken_out[-300:])
    check("-W is load-bearing: the same broken tree passes without it",
          lenient_code == 0 and len(lenient_pages) > 0,
          f"exit {lenient_code}, {len(lenient_pages)} page(s) written")


def code_fence_languages() -> dict[str, Path]:
    """Every fence language in the portal, each paired with its largest sample.

    Directive fences are not languages and are skipped; the option after a
    ``{code-block}`` is. The largest sample per language is the one most likely
    to hold whatever input makes that lexer raise.
    """
    samples: dict[str, tuple[int, Path]] = {}
    for page in documents():
        for match in FENCE_RE.finditer(read(page)):
            info = match.group("info").strip()
            if not info or info.startswith("{"):
                continue
            language = info.split(maxsplit=1)[0]
            if page.stat().st_size >= samples.get(language, (-1, page))[0]:
                samples[language] = (page.stat().st_size, page)
    return {language: page for language, (_size, page) in samples.items()}


_LEXER_PROBE = """
import sys
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

for pair in sys.argv[1:]:
    name, path = pair.split("=", 1)
    try:
        lexer = get_lexer_by_name(name)
        list(lexer.get_tokens(open(path, encoding="utf-8").read()))
    except ClassNotFound:
        print(f"no lexer is registered for '{name}'")
    except Exception as error:
        print(f"lexer '{name}' fails on {path}: "
              f"{type(error).__name__}: {error}")
"""


def test_code_fence_languages_have_a_lexer() -> None:
    """Every language a fence names tokenises under the pinned toolchain.

    A fence whose language Pygments does not know, or whose content makes the
    lexer raise, emits a highlighting-failure warning that the docs job's ``-W``
    turns red. That is how the #1537 fences failed: ``http`` request lines with
    no protocol version, which Pygments' HTTP lexer refuses mid-token. Asking the
    interpreter that builds the portal - not this process's - is what makes the
    answer the build's own.
    """
    samples = code_fence_languages()
    interpreter, why_unavailable, is_defect = _sphinx_interpreter()
    if interpreter is None:
        check("the lexer probe can run where it was asked to run", not is_defect,
              why_unavailable)
        if not is_defect:
            print(f"SKIP  every fence language tokenises ({why_unavailable})")
        return

    arguments = [f"{language}={page}" for language, page in sorted(samples.items())]
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe.py"
        probe.write_text(_LEXER_PROBE, encoding="utf-8")
        answer = subprocess.run([interpreter, str(probe), *arguments],
                                capture_output=True, text=True, cwd=str(ROOT))
    if answer.returncode != 0:
        tail = answer.stderr.strip().splitlines()
        check("every fence language tokenises", False,
              f"the probe exited {answer.returncode}: "
              f"{tail[-1] if tail else 'no output'}")
        return
    problems = [line for line in answer.stdout.splitlines() if line.strip()]
    check("every fence language tokenises", not problems, "; ".join(problems))


def test_the_stub_directory_follows_the_autodoc_decision() -> None:
    """The generated mode builds its stubs; the placeholder mode excludes them.

    The #1599 review found that ``conf.py`` excluded ``**/_autosummary`` from the
    sources unconditionally, and no CI build could see it: every gated build is a
    placeholder one, where nothing generates stubs to exclude. In the documented
    generated mode Sphinx reads the stubs back through the toctree the autosummary
    directive itself emits, and an excluded reference is a warning - fatal under
    the ``-W`` of the very gate the opt-in is advertised to survive. The exclusion
    is therefore decided with the directives, in ``mrmap_docs``, and only where a
    build cannot consume the stubs.

    Three builds of one small tree with the portal's own extension, each one the
    failure mode its check rules out:

    1. ``on`` builds the stub page and the strict build is clean - the opt-in
       satisfies the same gate a placeholder build is gated by;
    2. the same tree with the old unconditional exclusion is refused, which is the
       bug and its mechanism demonstrated rather than asserted;
    3. ``off`` with a stub left beside the page by an earlier generated build is
       clean and publishes nothing from it - the leftover of the *other* mode is
       excluded by the decision that had to be made anyway.
    """
    interpreter, why_unavailable, is_defect = _sphinx_interpreter()
    if interpreter is None:
        check("the autodoc decision runs where it was asked to run", not is_defect,
              why_unavailable)
        if not is_defect:
            print("SKIP  the stub directory follows the autodoc decision "
                  f"({why_unavailable})")
        return

    def write_tree(name: str, mode: str, *, old_exclusion: bool = False,
                   leftover: bool = False) -> Path:
        tree = base / name
        tree.mkdir(parents=True)
        # The review finding reproduced: conf.py excluded the stubs
        # *unconditionally*. Sphinx matches exclude patterns against source-relative
        # document names, so an exclusion that really excludes them names the pages
        # *under* the directory - the patterns _stub_exclude_patterns derives.
        excluded = ("['_build', '_autosummary/**', '**/_autosummary/**']"
                    if old_exclusion else "['_build']")
        (tree / "conf.py").write_text(
            "import os, sys\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            f"sys.path.insert(0, {str(SOURCE / '_ext')!r})\n"
            "extensions = ['mrmap_docs']\n"
            f"exclude_patterns = {excluded}\n"
            f"mrmap_autodoc = {mode!r}\n",
            encoding="utf-8")
        (tree / "samplemod.py").write_text(
            "def sample():\n    \"\"\"A documented function to summarize.\"\"\"\n",
            encoding="utf-8")
        (tree / "index.rst").write_text(
            "Stub\n====\n\n.. toctree::\n   :maxdepth: 2\n\n   page\n",
            encoding="utf-8")
        (tree / "page.rst").write_text(
            "Page\n====\n\n.. autosummary::\n   :toctree: _autosummary\n\n"
            "   samplemod.sample\n",
            encoding="utf-8")
        if leftover:
            stubs = tree / "_autosummary"
            stubs.mkdir()
            (stubs / "samplemod.sample.rst").write_text(
                "samplemod.sample\n==================\n\n"
                "The leftover stub of an earlier generated build.\n",
                encoding="utf-8")
        return tree

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        generated = write_tree("generated", "on")
        old_conf = write_tree("old-conf", "on", old_exclusion=True)
        placeholder = write_tree("placeholder", "off", leftover=True)

        clean_code, clean_out = _build(interpreter, generated,
                                       base / "out-generated", STRICT_FLAGS)
        stubs_built = list((base / "out-generated").glob(
            "_autosummary/samplemod.sample*.html"))
        old_code, old_out = _build(interpreter, old_conf,
                                   base / "out-old-conf", STRICT_FLAGS)
        placeholder_code, placeholder_out = _build(
            interpreter, placeholder, base / "out-placeholder", STRICT_FLAGS)
        leftover_published = list((base / "out-placeholder").rglob("leftover*.html")) \
            + list((base / "out-placeholder").glob("_autosummary/**"))

    check("the generated mode builds its stubs under the strict flags",
          clean_code == 0 and bool(stubs_built),
          f"exit {clean_code}, {len(stubs_built)} stub page(s): "
          f"{clean_out[-200:]}")
    check("excluding the stubs from the sources fails the generated build it is "
          "advertised to survive - the #1599 review finding, kept fixed",
          old_code != 0 and "excluded document 'samplemod.sample'" in old_out,
          f"exit {old_code}: {old_out[-200:]}")
    check("the placeholder mode excludes a leftover stub instead of publishing it",
          placeholder_code == 0 and not leftover_published,
          f"exit {placeholder_code}, "
          f"{len(leftover_published)} leftover artifact(s): "
          f"{placeholder_out[-200:]}")


def test_ordinary_checks_stay_targeted_and_publish_nothing() -> None:
    """An ordinary pull request checks the documentation; it does not ship it.

    #1589 is explicit that publication is not here and that no heavy docs job
    belongs in ordinary development: the portal is built and uploaded as a
    reviewable artifact, linkcheck is reported rather than gated (an upstream 500
    must not refuse a pull request that never touched the page quoting it), and
    nothing deploys. Those boundaries are one deleted line each, so they are held
    rather than trusted.
    """
    workflow = read(WORKFLOW)
    strict_step = [line for line in workflow.splitlines() if "-m sphinx" in line]
    check("the workflow builds the portal strictly, with -W --keep-going",
          any("-W" in line and "--keep-going" in line for line in strict_step),
          "; ".join(strict_step) or "no sphinx invocation found")
    check("linkcheck cannot refuse a pull request (informational only)",
          "continue-on-error: true" in workflow
          and "-b linkcheck" in workflow,
          "linkcheck must stay reported, not gated")
    publishable = [needle for needle in
                   ("actions/deploy-pages", "upload-pages-artifact",
                    "sphinx-multiversion", "docker build", "rsync",
                    "gh-pages")
                   if needle in workflow]
    check("no ordinary pull request publishes a site", not publishable,
          ", ".join(publishable))
    check("the docs job needs no credentials, database or container",
          "secrets." not in workflow and "docker compose" not in workflow
          and "POSTGRES" not in workflow,
          "the docs environment is the one pin file")
    # The demonstration of the exit-status contract needs the pinned interpreter,
    # and the suite runs under the runner's plain python. Without this line in the
    # workflow those checks skip in CI while every local run says green, which is
    # how a gate goes unsurveyed without anyone deciding to remove it.
    check("the docs job hands the suite the pinned interpreter",
          re.search(r"^\s*MRMAP_DOCS_PYTHON:\s*\S", workflow, re.MULTILINE)
          is not None,
          "the exit-status demonstration would skip in CI")


def test_the_release_build_names_the_revision_it_builds() -> None:
    """The same workflow builds a release candidate's portal (#1609).

    A called workflow inherits the caller's revision, and actions/checkout
    defaults an empty ``ref`` to it, so a release build whose SHA went missing
    would silently document the promotion's dispatch commit. The input is
    required, the checkout takes no fallback, and the job compares the tree it
    actually holds against the revision it was handed - which is why the
    promotion can gate on the native exit status of this one job.
    """
    workflow = read(WORKFLOW)
    check("the workflow is callable with one required revision",
          "workflow_call:" in workflow
          and re.search(r"^\s{6}sha:$", workflow, re.MULTILINE) is not None
          and re.search(r"^\s{8}required: true$", workflow, re.MULTILINE) is not None,
          "a release build has to be told which revision to document")
    check("the checkout takes no fallback revision",
          "ref: ${{ inputs.sha }}" in workflow
          and not re.search(r"^\s*ref:.*\|\|", workflow, re.MULTILINE),
          "an empty input must not silently become the caller's revision")
    check("a release build asserts the tree it holds before building",
          "if: inputs.sha != ''" in workflow
          and "git rev-parse HEAD" in workflow
          and re.search(r"grep -Eq '\^\[0-9a-f\]\{40\}\$'", workflow) is not None,
          "the gate has to know it built the reviewed candidate")
    # The assertion is recognised by the SHA its caller handed it. Gating it on
    # the trigger was the bug #1800 review caught: a called workflow inherits the
    # caller's ``github`` context, so a promotion dispatched by hand reported
    # ``workflow_dispatch`` and this step - the only thing binding the documented
    # tree to the reviewed candidate - skipped.
    check("and it does not ask the inherited context which run it is",
          "github.event_name == 'workflow_call'" not in workflow,
          "a called workflow cannot tell a release from a hand-dispatched caller")
    check("the build is told the revision to record in its provenance",
          re.search(r"^\s*MRMAP_DOCS_REVISION: \$\{\{ inputs\.sha \}\}$",
                    workflow, re.MULTILINE) is not None
          and "reviewed" in workflow,
          "otherwise the runner's own revision names the wrong tree")
    check("no release build overrides a runner default variable",
          "GITHUB_SHA:" not in workflow,
          "the runner's own revision is not ours to rewrite")
    _test_provenance_names_the_requested_revision()


#: Two distinguishable 40-hex revisions for the identity probe below.
REQUESTED_REVISION = "a" * 40
CALLER_REVISION = "b" * 40

_PROBE = """
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("mrmap_docs", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print(module.documented_commit(Path(sys.argv[2])))
"""


def _test_provenance_names_the_requested_revision() -> None:
    """``provenance.json`` names the revision that was asked for, not the caller's.

    A release build arrives through ``workflow_call``, so the runner's own
    ``GITHUB_SHA`` is the promotion's dispatch commit while the tree is the
    reviewed candidate the job was handed and asserted. The workflow proves the
    checkout; this proves the artifact describes it, by running the extension's
    own selection under both environments.
    """
    interpreter, why_unavailable, is_defect = _sphinx_interpreter()
    if interpreter is None:
        check("the identity probe can run where it was asked to run", not is_defect,
              why_unavailable)
        if not is_defect:
            print(f"SKIP  provenance names the requested revision ({why_unavailable})")
        return

    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe.py"
        probe.write_text(_PROBE, encoding="utf-8")

        def ask(env: dict[str, str]) -> str:
            child = {key: value for key, value in os.environ.items()
                     if key not in ("GITHUB_SHA", "MRMAP_DOCS_REVISION")}
            child.update(env)
            answer = subprocess.run([interpreter, str(probe), str(EXTENSION), str(tmp)],
                                    capture_output=True, text=True, env=child)
            return answer.stdout.strip() or answer.stderr.strip()[-200:]

        explicit = ask({"MRMAP_DOCS_REVISION": REQUESTED_REVISION,
                        "GITHUB_SHA": CALLER_REVISION})
        ci_default = ask({"GITHUB_SHA": CALLER_REVISION})

    check("an explicitly named revision wins over the runner's",
          explicit == REQUESTED_REVISION, explicit)
    check("without an explicit revision CI still names GITHUB_SHA",
          ci_default == CALLER_REVISION, ci_default)


def main() -> int:
    test_generated_pages_match_the_generator()
    test_tutorials_still_agree_with_the_harness()
    test_every_authored_note_is_rendered_exactly_once()
    test_every_document_is_reachable_from_the_root()
    test_no_directive_is_written_in_the_wrong_dialect()
    test_markdown_toctree_entries_are_flush_left()
    test_toctree_entries_survive_the_title_url_spelling()
    test_title_adornments_are_long_enough()
    test_theme_assets_exist()
    test_doc_references_resolve()
    test_ref_targets_have_a_label()
    test_rst_explicit_links_resolve()
    test_local_links_of_the_authored_corpus_resolve()
    test_relative_links_of_included_notes_resolve_in_the_portal()
    test_configuration_holds_the_contracts_the_pages_depend_on()
    test_developer_reference_pages_tie_to_the_code()
    test_the_generated_openapi_reference_is_optional_and_honest()
    test_hosting_is_managed_and_the_force_push_publisher_stays_gone()
    test_the_decision_record_of_the_benchmark_says_the_same_as_the_policy()
    test_requirements_are_pinned_and_isolated()
    test_the_strict_build_is_the_gate()
    test_code_fence_languages_have_a_lexer()
    test_the_stub_directory_follows_the_autodoc_decision()
    test_ordinary_checks_stay_targeted_and_publish_nothing()
    test_the_release_build_names_the_revision_it_builds()
    print(f"\n{len(failures)} failed of the checks above" if failures
          else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
