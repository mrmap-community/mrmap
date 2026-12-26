#!/usr/bin/env python3
"""Generate and check the tutorial pages of the documentation portal (#1602).

The portal may show basic tutorials "where practical", and the practical source
is the acceptance harness of #1687/#1689: its Gherkin files already hold the
business-readable description of every screen, written for a human reviewer.
So each tutorial section here is a scenario of ``frontend/e2e/features/``
rendered into documentation:

* the scenario's Gherkin lines are quoted **verbatim** as the term of each
  definition-list entry — a single authoritative implementation per screen, so
  a reworded step shows up in the docs on the next regeneration instead of
  drifting silently;
* what the step means for a reader is the prose below, and every route,
  resource and seeded value in it is read from the harness's own registry
  (``support/paths.ts``, ``support/namedValues.ts``, ``helpers/fixtures.ts``),
  never copied into this script;
* a step whose prose exists nowhere in ``WORDING`` fails the run — the
  vocabulary of a tutorial has to be written deliberately, not invented at
  build time;
* a picture is embedded when the capture manifest
  (``docs/source/images/tutorials/captured.json``, written by
  ``specs/docs-screenshots.spec.ts``) publishes one for the step, so a
  tutorial is complete before its pictures exist and gains them without a
  rewrite.

Run from the repository root::

    python3 scripts/docs_tutorials.py render   # rewrite docs/source/usage/tutorials.rst
    python3 scripts/docs_tutorials.py check    # the committed page still matches

``check`` runs offline in milliseconds and needs neither node nor a stack;
``scripts/test_docs_build.py`` calls it. It exists because #1597 learned that a
generated page which silently stops matching its source still builds: a dead
image reference, a step no feature file contains any more, a picture without a
manifest entry and a page nobody can reach all "build successfully".
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
E2E_DIR = REPO_ROOT / "frontend" / "e2e"
FEATURES_DIR = E2E_DIR / "features"
STEPS_DIR = E2E_DIR / "steps"
IMG_DIR = REPO_ROOT / "docs" / "source" / "images" / "tutorials"
MANIFEST_PATH = IMG_DIR / "captured.json"
TUTORIALS_RST = REPO_ROOT / "docs" / "source" / "usage" / "tutorials.rst"
ROOT_INDEX = REPO_ROOT / "docs" / "source" / "index.rst"

# ---------------------------------------------------------------------------
# the editorial decision: which scenario teaches which task
#
# ``scenarios`` selects scenarios of the feature file by name; an outline row
# is selected by ``{"outline": <name>, "row": {column: value}}``. ``pictures``
# maps a substring of a step text to a capture id, and is the only place a
# picture is placed. ``intro`` is what the reader is told before the steps.
# ---------------------------------------------------------------------------

TUTORIALS = [
    {
        "section": "Find a record through the portal search",
        "feature": "portal-search.feature",
        "intro": (
            "The landing page carries the free-text search of the catalogue. The "
            "walkthrough below is the smoke scenario of the acceptance harness, so "
            "every line you read is a line the nightly run holds authoritative."
        ),
        "scenarios": [
            {
                "feature": "portal-search.feature",
                "name": "The seeded dataset is found by its title",
                "pictures": {
                    "I expand the results of": "01-search-results",
                },
            }
        ],
    },
    {
        "section": "Open the record lists",
        "feature": "record-lists.feature",
        "intro": (
            "Every registry resource is reached through the account menu and "
            "renders its records as a list. The two examples below are rows of one "
            "scenario outline of the harness: the same steps answer the service "
            "datagrid and the metadata explorer, which is why the walkthroughs read "
            "the same."
        ),
        "scenarios": [
            {
                "feature": "record-lists.feature",
                "outline": "The <screen> screen lists the seeded records",
                "row": {"screen": "wms list", "record": "{seed.wms.title}"},
                "pictures": {
                    "I open the": "02-wms-list",
                },
            },
            {
                "feature": "record-lists.feature",
                "outline": "The <screen> screen lists the seeded records",
                "row": {"screen": "dataset list", "record": "{seed.dataset.title}"},
                "pictures": {
                    "I open the": "06-dataset-list",
                },
            },
        ],
    },
    {
        "section": "Open a record: show screen, edit dialog, map selection",
        "feature": "resource-screens.feature",
        "intro": (
            "What opening a record means depends on the resource: a service has a "
            "show screen, a term is edited in a dialog, and a dataset record is "
            "selected for the coverage map. The three scenarios below are the "
            "harness's own proof of those three behaviours."
        ),
        "scenarios": [
            {
                "feature": "resource-screens.feature",
                "name": "A service record opens its show screen",
                "pictures": {
                    "I open the record": "03-wms-show",
                },
            },
            {
                "feature": "resource-screens.feature",
                "name": "A term record opens its edit dialog, identified by its own title",
                "pictures": {
                    "I open the list of keyword": "04-keyword-list",
                    "I open the record": "05-keyword-edit",
                },
            },
            {
                "feature": "resource-screens.feature",
                "name": "Selecting an explorer result marks that row as the selected one",
                "pictures": {
                    "I open the record": "07-dataset-selected",
                },
            },
        ],
    },
    {
        "section": "Switch the language of the screen",
        "feature": "resource-screens.feature",
        "intro": (
            "The catalogue is bilingual. Language is changed through the language "
            "menu of the app bar — the only path that re-renders the labels — and "
            "the scenario below asserts the label which changed."
        ),
        "scenarios": [
            {
                "feature": "resource-screens.feature",
                "name": "The language control of the app bar changes what the screen renders",
            }
        ],
    },
]

# ---------------------------------------------------------------------------
# step vocabulary -> prose for the reader
#
# Keys are the cucumber patterns exactly as ``steps/*.ts`` defines them, and
# ``check`` refuses a scenario step whose pattern is not defined there or has no
# prose here. ``{0}``, ``{1}``, … are the step's arguments with the quotes of a
# ``{string}`` removed and any ``{seed.*}`` name replaced by its seeded value;
# ``{route}`` is the route of the screen the step lands on.
# ---------------------------------------------------------------------------

WORDING = {
    # preconditions the reader already satisfied by being logged in
    "the acceptance stack answers": None,
    "I am an anonymous user": "You are signed out.",
    "I am authenticated as {word} through the API": None,
    "the {word} role has a token": None,
    "the seed data is visible to me": None,
    "the title of the seeded {word} is known to me": None,
    "I open the {screen} screen": "Open the {0} screen at ``{route}``.",
    "I open the list of {word}": "Open the list of {0} at ``{route}``.",
    "I search for {string}": "Type {0} into the search field.",
    "I expand the results of {word}": "Expand the result group {0}.",
    "I open the record {string} of {word}":
        "Open {0} through the row action the {1} list offers for it.",
    "I switch the language to {word}":
        "Open the language menu of the app bar and choose {0}.",
    "the list answers with rows": "The list of that screen answers with rows.",
    "the list shows the record named {string}":
        "The row {0} is among them — the record the acceptance stack is seeded with.",
    "the record {string} of {word} offers the {string} action":
        "The row of {0} offers the {2} action.",
    "the list of {word} offers the {string} action":
        "The toolbar of the {0} list offers the {1} action.",
    "the record {string} of {word} is selected":
        "The row of {0} is marked as the selected one — it is the record the "
        "coverage map draws.",
    "the {string} dialog of the record {string} of {word} is open":
        "The {0} dialog of {1} opens. Its heading names that action together with "
        "this record alone — a dialog of another record would not answer here.",
    "the {string} dialog of {word} is open":
        "The {0} dialog of {1} opens with the input fields of the resource schema.",
    "the screen shows the field values:": "The screen shows these values:",
    "I should see {string}": "The screen shows {0}.",
    "I should not see {string}": "The screen no longer shows {0}.",
    "the language control of the app bar reads {word}":
        "The language control of the app bar reads {0}.",
    "the login form is shown": "The login form is rendered.",
    "no error alert appears": "No error alert appears.",
    "every API call of the scenario is answered below 400":
        "No request of the flow was refused: every API call of it answered below 400.",
    "the current page has no automatically detectable WCAG A or AA violations":
        "An automated accessibility audit of the page answers without violations.",
}

GEN_BANNER = (
    ".. GENERATED FILE -- do not edit by hand.\n"
    ".. The scenarios live in frontend/e2e/features/, the step vocabulary in\n"
    ".. frontend/e2e/steps/, the screen registry in frontend/e2e/support/paths.ts and\n"
    ".. the capture plan in frontend/e2e/specs/docs-screenshots.spec.ts. After a change\n"
    ".. to any of them run:\n"
    "..     python3 scripts/docs_tutorials.py render\n"
)

# ---------------------------------------------------------------------------
# the harness registry — read, never copied
# ---------------------------------------------------------------------------

def _const(path: Path, name: str) -> str:
    match = re.search(rf"export const {re.escape(name)}\s*=\s*['\"]([^'\"]*)['\"]", path.read_text(encoding="utf-8"))
    if not match:
        raise SystemExit(f"docs_tutorials: {name} not found in {path}")
    return match.group(1)


def load_screens() -> dict[str, str]:
    """``SCREENS`` of support/paths.ts: screen key -> route."""
    text = (E2E_DIR / "support" / "paths.ts").read_text(encoding="utf-8")
    block = re.search(r"export const SCREENS = \{(.*?)\n\} as const;", text, re.S)
    if not block:
        raise SystemExit("docs_tutorials: SCREENS not found in support/paths.ts")
    return dict(re.findall(r'^\s*(\w+):\s*"([^"]*)",\s*$', block.group(1), re.M))


def load_resources() -> dict[str, str]:
    """``RESOURCE_SCREEN``: resource name -> the screen key of its list."""
    text = (E2E_DIR / "support" / "paths.ts").read_text(encoding="utf-8")
    block = re.search(r"export const RESOURCE_SCREEN: Record<string, ResourceScreen> = \{(.*?)\n\};", text, re.S)
    if not block:
        raise SystemExit("docs_tutorials: RESOURCE_SCREEN not found in support/paths.ts")
    return dict(re.findall(r'^\s*(\w+):\s*\{\s*screen:\s*"([^"]+)"', block.group(1), re.M))


def load_named_values() -> dict[str, str]:
    """``NAMED_VALUES``: ``{seed.*}`` name -> the seeded text it stands for."""
    text = (E2E_DIR / "support" / "namedValues.ts").read_text(encoding="utf-8")
    block = re.search(r"export const NAMED_VALUES: Record<string, string> = \{(.*?)\n\};", text, re.S)
    if not block:
        raise SystemExit("docs_tutorials: NAMED_VALUES not found in support/namedValues.ts")
    return {
        placeholder: _const(E2E_DIR / "helpers" / "fixtures.ts", const)
        for placeholder, const in re.findall(r'"(\{seed\.[a-z.]+\})":\s*(\w+),', block.group(1))
    }


def load_grammar() -> list[tuple[str, re.Pattern[str]]]:
    """The cucumber patterns the step library defines, with their matchers."""
    patterns: list[tuple[str, re.Pattern[str]]] = []
    for path in sorted(STEPS_DIR.glob("*.ts")):
        for pattern in re.findall(r'(?:Given|When|Then)\("((?:[^"\\]|\\.)+)"', path.read_text(encoding="utf-8")):
            regex = re.escape(pattern)
            for placeholder, replacement in (
                (r"\{string\}", r'"((?:[^"\\]|\\.)+)"'),
                (r"\{word\}", r"([\w-]+)"),
                (r"\{screen\}", r"([\w\s]+?)"),
            ):
                regex = regex.replace(placeholder, replacement)
            patterns.append((pattern, re.compile(rf"^{regex}$")))
    if not patterns:
        raise SystemExit(f"docs_tutorials: no step definitions found under {STEPS_DIR}")
    return patterns


# ---------------------------------------------------------------------------
# the Gherkin side
# ---------------------------------------------------------------------------

class Step:
    """One Gherkin line: its verbatim text and its arguments."""

    def __init__(
        self,
        verbatim: str,
        pattern: str | None,
        args: tuple[str, ...],
        table: list[str] | None = None,
    ):
        self.verbatim = verbatim
        self.pattern = pattern
        self.args = args
        self.table = table or []


def parse_scenarios(path: Path) -> dict[str, dict]:
    """Scenario name -> ordered steps, plus the outline rows of that scenario."""
    scenarios: dict[str, dict] = {}
    current: dict | None = None
    in_examples = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        match = re.match(r"^(Scenario Outline|Scenario):\s*(.*)$", line)
        if match:
            name = match.group(2).strip()
            current = {"steps": [], "rows": []}
            scenarios[name] = current
            in_examples = False
            continue
        if re.match(r"^(Feature|Background|Rule):", line) or line.startswith("@"):
            current = None if not line.startswith("@") else current
            continue
        if current is None or not line:
            continue
        if line.startswith("Examples"):
            in_examples = True
            continue
        if line.startswith("|"):
            if in_examples:
                current["rows"].append([cell.strip() for cell in line.strip("|").split("|")])
            elif current["steps"]:
                current["steps"][-1]["table"].append(line)
            continue
        if re.match(r"^(Given|When|Then|And|But)\s", line):
            in_examples = False
            current["steps"].append({"text": re.sub(r"^(Given|When|Then|And|But)\s+", "", line), "verbatim": line, "table": []})
    return scenarios


def match_step(text: str, grammar: list[tuple[str, re.Pattern[str]]]) -> tuple[str, tuple[str, ...]]:
    for pattern, regex in grammar:
        match = regex.match(text)
        if match:
            return pattern, match.groups()
    raise SystemExit(
        f"docs_tutorials: the step {text!r} is not defined by the harness grammar in "
        f"{STEPS_DIR} — the tutorial cannot render a step the tests do not implement"
    )


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------

def resolve(text: str, named: dict[str, str]) -> str:
    for placeholder, value in named.items():
        text = text.replace(placeholder, value)
    return text


def route_for(pattern: str, args: tuple[str, ...], screens: dict[str, str], resources: dict[str, str]) -> str | None:
    if pattern == "I open the {screen} screen":
        return screens.get(args[0].strip().lower().replace(" ", "_"))
    if pattern == "I open the list of {word}":
        screen = resources.get(args[0].strip().lower())
        return screens.get(screen) if screen else None
    return None


def render_prose(step: Step, named: dict[str, str], screens: dict[str, str], resources: dict[str, str]) -> list[str]:
    wording = WORDING[step.pattern]
    if wording is None:
        return []
    args = tuple(resolve(arg.strip('"'), named) for arg in step.args)
    route = route_for(step.pattern, args, screens, resources)
    line = wording.format(*args, route=route or "")
    if "{route}" in wording and not route:
        raise SystemExit(f"docs_tutorials: no route for step {step.verbatim!r}")
    lines = [line]
    if step.pattern == "the screen shows the field values:":
        lines.append("")
        lines.append("    .. list-table::")
        lines.append("       :header-rows: 1")
        lines.append("")
        lines.append("       * - Field")
        lines.append("         - Value")
        for row in step.table:
            cells = [resolve(cell.strip(), named) for cell in row.strip("|").split("|")]
            lines.append(f"       * - {cells[0]}")
            lines.append(f"         - {cells[1]}")
    return lines


def render_picture(entry: dict) -> list[str]:
    return [
        "",
        f".. image:: ../images/tutorials/{entry['id']}.png",
        f"   :alt: {entry['title']}",
        "   :width: 100%",
        "",
    ]


def published_pictures() -> dict[str, dict]:
    if not MANIFEST_PATH.exists():
        return {}
    return {entry["id"]: entry for entry in json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))}


def render() -> str:
    screens, resources, named = load_screens(), load_resources(), load_named_values()
    grammar = load_grammar()
    published = published_pictures()

    parts = [
        GEN_BANNER,
        "",
        ".. _tutorials:",
        "",
        "=========",
        "Tutorials",
        "=========",
        "",
        "These walkthroughs follow the acceptance scenarios of the browser harness",
        "(``frontend/e2e/features/``) one for one: every indented line below is the",
        "Gherkin text of a scenario with its named seed values filled in, and the",
        "sentence under it is what a user does and sees for it. The routes and the",
        "named records are the harness's own registry",
        "(``frontend/e2e/support/paths.ts``), and the pictures are captured",
        "from the same seeded stack by ``frontend/e2e/specs/docs-screenshots.spec.ts``",
        "— see `Capturing the pictures`_ at the end of this page.",
        "",
        "The named records, keywords and search terms are the deterministic content",
        "of the acceptance seed (``frontend/e2e/acceptance_seed.py``). On an instance",
        "of your own, read them as *a* record of that kind: substitute a title your",
        "catalogue actually holds.",
        "",
        "Before you start, open the application and sign in with an account that sees",
        "the registry; the account menu of the app bar offers the record lists.",
        "",
    ]

    for tutorial in TUTORIALS:
        section = tutorial["section"]
        parts += ["", section, "=" * len(section), "", tutorial["intro"], ""]
        for selection in tutorial["scenarios"]:
            feature = FEATURES_DIR / selection["feature"]
            if not feature.exists():
                raise SystemExit(f"docs_tutorials: {feature} does not exist")
            scenarios = parse_scenarios(feature)
            if "outline" in selection:
                source = scenarios.get(selection["outline"])
                if not source:
                    raise SystemExit(f"docs_tutorials: outline {selection['outline']!r} not in {selection['feature']}")
                rows = [row for row in source["rows"] if _row_matches(row, selection["row"])]
                if not rows:
                    raise SystemExit(f"docs_tutorials: no row {selection['row']} of outline {selection['outline']!r}")
                step_texts = source["steps"]
                title = _substitute(selection["outline"], selection["row"])
            else:
                source = scenarios.get(selection["name"])
                if not source:
                    raise SystemExit(f"docs_tutorials: scenario {selection['name']!r} not in {selection['feature']}")
                rows = None
                step_texts = source["steps"]
                title = selection["name"]

            parts += [f"**{title}**", "", f"``{selection['feature']}``", ""]
            for text in step_texts:
                verbatim = resolve(
                    _substitute(text["verbatim"], selection.get("row") or {}), named
                )
                pattern, args = match_step(_substitute(text["text"], selection.get("row") or {}), grammar)
                step = Step(verbatim, pattern, args, text["table"])
                if WORDING[pattern] is None:
                    continue
                prose = render_prose(step, named, screens, resources)
                parts.append(verbatim)
                parts.append("    " + prose[0])
                parts += prose[1:]
                picture_id = _picture_for(verbatim, selection.get("pictures", {}))
                # a planned picture which was never captured simply does not
                # appear — the walkthrough is complete prose before its pictures
                # exist, and a reader of the portal is not told about a step of
                # the build. ``check`` refuses a manifest and a page which
                # disagree, so a picture can only go missing silently in this
                # direction: planned, never taken.
                if picture_id and picture_id in published:
                    parts += render_picture(published[picture_id])
                parts.append("")
    parts += CAPTURE_SECTION
    return "\n".join(parts) + "\n"


def _row_matches(row: list[str], wanted: dict[str, str]) -> bool:
    return all(value in row for value in wanted.values())


def _substitute(text: str, row: dict[str, str]) -> str:
    for key, value in row.items():
        text = text.replace(f"<{key}>", value)
    return text


def _picture_for(verbatim: str, pictures: dict[str, str]) -> str | None:
    for needle, picture_id in pictures.items():
        if needle in verbatim:
            return picture_id
    return None


CAPTURE_SECTION = [
    "",
    "Capturing the pictures",
    "======================",
    "",
    "A picture of this page is a committed file under",
    "``docs/source/images/tutorials/``, recorded in ``captured.json`` beside it with",
    "the scenario it depicts, the seed value it shows, its digest and its size.",
    "They are produced from the acceptance stack of the harness: bring that stack",
    "up and seed it as ``frontend/e2e/README.md`` describes, then run the camera",
    "by hand before a docs release:",
    "",
    ".. code-block:: console",
    "",
    "    $ cd frontend/e2e",
    "    $ npm run docs:screenshots",
    "    $ npm run docs:check",
    "",
    "A picture is only taken when its screen shows the seeded content the scenario",
    "names and renders no error alert. A capture which differs from the published",
    "picture is reported as ``CHANGED — review`` in the run's annotations and is",
    "committed only after someone looked at it — whether a picture is fit for the",
    "documentation is a judgment, not an assertion. Regenerate this page afterwards",
    "(``python3 scripts/docs_tutorials.py render``): a published picture appears in",
    "the walkthroughs, and ``scripts/test_docs_build.py`` refuses a page, a manifest",
    "and a set of pictures which disagree.",
]

# ---------------------------------------------------------------------------
# checks
# ---------------------------------------------------------------------------

def planned_pictures() -> set[str]:
    """Every capture id the walkthroughs ask for, whether published or not."""
    return {
        picture_id
        for tutorial in TUTORIALS
        for selection in tutorial["scenarios"]
        for picture_id in selection.get("pictures", {}).values()
    }


def check() -> list[str]:
    problems: list[str] = []
    screens, resources, named = load_screens(), load_resources(), load_named_values()
    grammar_patterns = {pattern for pattern, _ in load_grammar()}

    if not TUTORIALS_RST.exists():
        return [f"{TUTORIALS_RST} is missing — run scripts/docs_tutorials.py render"]
    expected = render()
    body = TUTORIALS_RST.read_text(encoding="utf-8")
    if body != expected:
        problems.append(
            f"{TUTORIALS_RST} is not what scripts/docs_tutorials.py renders — run "
            "'python3 scripts/docs_tutorials.py render'"
        )

    if "usage/tutorials" not in ROOT_INDEX.read_text(encoding="utf-8"):
        problems.append("docs/source/index.rst does not list usage/tutorials in its toctree")

    # the vocabulary of the page is the vocabulary of the harness
    missing_wording = sorted(set(WORDING) - grammar_patterns)
    if missing_wording:
        problems.append(f"WORDING names steps the harness does not define: {missing_wording}")
    for tutorial in TUTORIALS:
        feature = FEATURES_DIR / tutorial["feature"]
        if not feature.exists():
            problems.append(f"{feature} does not exist")

    # pictures: the page, the manifest and the files
    referenced = set(re.findall(r"\.\./images/tutorials/([\w.-]+)\.png", body))
    unplanned = sorted(referenced - planned_pictures())
    if unplanned:
        problems.append(f"the page shows pictures no capture plans: {unplanned}")
    if not MANIFEST_PATH.exists():
        if referenced:
            problems.append(f"{MANIFEST_PATH} is missing although the page shows {sorted(referenced)}")
    else:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        ids = [entry["id"] for entry in manifest]
        if len(ids) != len(set(ids)):
            problems.append("the manifest holds duplicate ids")
        if referenced != set(ids):
            problems.append(
                "the page and the manifest disagree: "
                f"only on the page {sorted(referenced - set(ids))}, "
                f"only in the manifest {sorted(set(ids) - referenced)}"
            )
        for entry in manifest:
            png = IMG_DIR / f"{entry['id']}.png"
            if not png.exists():
                problems.append(f"{png} is missing although the manifest lists it")
                continue
            data = png.read_bytes()
            if data[1:8] != b"PNG\r\n\x1a\n":
                problems.append(f"{png} is not a PNG")
                continue
            if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
                problems.append(f"{png} does not match its manifest digest")
            if (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")) != (
                entry.get("width"),
                entry.get("height"),
            ):
                problems.append(f"{png} does not match the size its manifest records")
            if entry.get("screen") not in screens:
                problems.append(f"{entry['id']}: screen {entry.get('screen')} is no SCREENS key")
            if entry.get("resource") is not None and entry["resource"] not in resources:
                problems.append(f"{entry['id']}: resource {entry['resource']} is no RESOURCE_SCREEN key")
            if entry.get("record") is not None and entry["record"] not in named:
                problems.append(f"{entry['id']}: record {entry['record']} is no named seed value")
            cited = entry.get("feature")
            if not cited or not (E2E_DIR / cited).exists():
                problems.append(f"{entry['id']}: cited feature {cited} does not exist")
            elif entry.get("scenario", "") not in (E2E_DIR / cited).read_text(encoding="utf-8"):
                problems.append(f"{entry['id']}: scenario {entry.get('scenario')!r} is not in {cited}")

    # a published page carries no fixture credential, whatever the seed says
    for secret in ("Acceptance-e2e", "Restricted-e2e", "sessionid", "csrftoken"):
        if secret in body:
            problems.append(f"the page contains the credential-looking value {secret!r}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["render", "check"], nargs="?", default="check")
    args = parser.parse_args()
    if args.mode == "render":
        TUTORIALS_RST.parent.mkdir(parents=True, exist_ok=True)
        TUTORIALS_RST.write_text(render(), encoding="utf-8")
        print(f"wrote {TUTORIALS_RST}")
        return 0
    problems = check()
    if problems:
        print("FAIL")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    missing = sorted(planned_pictures() - set(published_pictures()))
    print("ok: tutorials.rst agrees with the features, the step library and the capture manifest")
    if missing:
        print(f"note: {missing} of the planned pictures are not published yet — npm run docs:screenshots")
    return 0


if __name__ == "__main__":
    sys.exit(main())
