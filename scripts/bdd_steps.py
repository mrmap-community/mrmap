#!/usr/bin/env python3
"""bdd_steps: the machine-readable step catalog and reuse guard of the BDD layer (#1691).

Run it as `python3 scripts/bdd_steps.py` from the repository root. Standard
library only: no node, no network, no docker, no gh. It reads the Gherkin layer
of the browser harness - `frontend/e2e/features/*.feature` and
`frontend/e2e/steps/*.ts` - and answers the two questions #1691 asks:

  what does the vocabulary offer?      --format markdown (default) | json, --write
  may this step be added at all?       --check (the gate)

WHY THIS IS CUSTOM CODE, AND WHAT IT DELIBERATELY DOES NOT REIMPLEMENT
----------------------------------------------------------------------
`bddgen export` of the pinned `playwright-bdd` 9.2.1 already prints the step
grammar as documentation, and `bddgen` itself exits 1 for a feature step that
matches no definition or matches more than one. Neither is reused here as a
*gate*, and neither is the source of the catalog, for two reasons:

  - it needs node and an `npm ci` of the harness. The `repo-tooling` job of
    `.github/workflows/script-tests.yml` runs `scripts/check_repo_tooling.sh`
    on a bare runner with no node, and a check that quietly skipped its whole
    subject there would be a green that means nothing (root AGENTS.md, "A
    suite must never report a pass without having run a check").
  - its catalog is text on a terminal: no usage counts, no categories, no
    parameter types, no provenance - not something a review, #1695's parity
    check or #1701's catalog mapping can consume.

What `bddgen` cannot see at all, and what this gate therefore owns:

  BDD-STEP-001  a step definition nothing ever calls. bddgen validates only
                the steps a feature *uses*, so an unused definition is
                invisible to it. Advisory by design: #1689 landed the grammar
                before its consumers (#1692, #1693, #1695), so a blocking
                count would only teach authors to ignore the gate. The catalog
                publishes `used: false` per step, which is where a reviewer
                sees the debt; the blocking teeth against a parallel
                implementation are BDD-STEP-002 and BDD-STEP-003, which do not
                care whether either copy is used. (advisory)
  BDD-STEP-002  two definitions of one expression. bddgen reports a collision
                only when one feature step matches both, so the duplicate a
                scenario happens not to use survives. (blocking)
  BDD-STEP-003  a near-duplicate: same category, same shape, different wording.
                The synonym the author wrote instead of the existing step - the
                gate #1688 "Duplication guard" asks for, the analogue of the
                component reuse gate of `frontend/src/components/AGENTS.md`.
                (blocking)
  BDD-STEP-004  a resource-specific CRUD/navigation step. The bounded
                vocabulary of #1687 invariant 1: resource nouns belong in a
                parameter of a generic step, not in the step text. (blocking)
  BDD-STEP-005  a feature step which matches no definition, or matches several.
                The same questions bddgen asks; this check is cross-checked
                against a node-capable harness and skips out loud where node is
                absent, so it never claims a pass it did not measure. (blocking)
  BDD-STEP-006  a step text that is not a sentence of the grammar: it starts
                with punctuation, repeats a keyword inside itself, or is too
                short to verify against a screenshot. (blocking)
  BDD-STEP-007  an exemption in the exceptions register which matches nothing
                any more. An exception that outlived its step is how a policy
                quietly stops applying. (blocking)

Exit codes: 0 clean (or advisory-only), 1 blocking findings, 2 the tool itself
could not run (missing harness).
"""

import argparse
import difflib
import hashlib
import json
import re
import shutil
import subprocess  # nosec B404 - the optional node cross-check calls npx
import sys
from datetime import datetime, timezone
from pathlib import Path

ENGINE_ID = "mrmap-bdd-steps"
SCHEMA_VERSION = "mrmap.bdd-steps.v1"

HARNESS_DIR = "frontend/e2e"
FEATURES_DIR = "features"
STEPS_DIR = "steps"
CATALOG_PATH = "frontend/e2e/step-catalog.json"
EXCEPTIONS_PATH = "scripts/bdd_steps_exceptions.json"

#: The keywords of the grammar. `And`/`But` are conjunctions of the preceding
#: keyword and are resolved to it while a scenario is read.
KEYWORDS = ("Given", "When", "Then")

#: Which step module owns which category. Enforced so that "where does a step
#: live" has one answer, which is what makes the catalog browsable and a new
#: step findable before it is written.
CATEGORY_FILES = {"Given": "given.ts", "When": "when.ts", "Then": "then.ts"}

#: A step text that starts by repeating a keyword of the grammar.
KEYWORD_PREFIX_RE = re.compile(r"^(?:%s)\b" % "|".join(KEYWORDS), re.IGNORECASE)

#: A step may not carry a wait, a selector or a URL - the contract of #1688
#: "Selector policy" and "waits", read as a lint instead of a review note.
FORBIDDEN_STEP_PATTERNS = (
    (re.compile(r"waitForTimeout|\bsetTimeout\b|\bsleep\(", re.IGNORECASE),
     "a time-based wait"),
    (re.compile(r"\.(?:Mui|Ra)[A-Za-z]|querySelector|xpath=|//\*|\[class\*="),
     "a CSS/XPath selector"),
    (re.compile(r"^\S+/\S+$"), "a URL path"),
)

#: Tokens which make a step text resource-specific. A step whose text carries
#: one of these names a resource instead of taking it as a parameter, which is
#: the CRUD/navigation explosion #1687 invariant 1 forbids. Matched on word
#: boundaries and case-insensitively.
RESOURCE_TOKENS = (
    "wms", "wfs", "csw", "wmts",
    "webmapservice", "webfeatureservice", "catalogueservice",
    "datasetmetadata", "servicemetadata", "applicationmetadata",
    "harvesting", "keyword", "language", "periodic",
    "backgroundprocess", "monitoring", "redline",
)
def resource_token_in(text):
    """The resource name a step text names, or None.

    Matched against the alphanumerics of the text, so "web map service" is the
    resource `WebMapService` and not three innocent words: an author writes the
    resource the way the menu spells it, which is with spaces.
    """
    compressed = re.sub(r"[^a-z0-9]", "", text.lower())
    return next((token for token in RESOURCE_TOKENS if token in compressed), None)

#: CRUD/navigation verbs which, together with a resource token, name a per
#: resource screen instead of a generic action.
CRUD_TOKENS = (
    "create", "edit", "delete", "detail", "details", "show", "list",
    "register", "registration", "remove", "form", "screen", "page", "menu",
)
CRUD_TOKEN_RE = re.compile(r"\b(?:%s)\b" % "|".join(CRUD_TOKENS), re.IGNORECASE)

#: Words which carry no meaning for the shape of a sentence and are dropped
#: before two signatures are compared for near-duplication. Negation and
#: quantifiers are deliberately NOT here: "I should see X" and "I should not
#: see X" are two different steps, and collapsing them would turn the guard's
#: own first report into a false positive.
STOP_WORDS = frozenset({
    "i", "a", "an", "the", "am", "is", "are", "of", "to", "for", "in", "on",
    "my", "me", "it", "its", "that", "this", "and", "with", "as", "at", "be",
    "one", "their", "there", "from", "into",
})

#: Synonyms which must compare equal, otherwise "I press X" and "I click X"
#: score as two different shapes and slip past the near-duplicate rule.
SYNONYMS = {
    "press": "click", "push": "click", "tap": "click", "hit": "click",
    "select": "choose", "pick": "choose",
    "type": "fill", "enter": "fill", "write": "fill",
    "sees": "see", "looks": "look", "views": "view", "displays": "display",
    "disappear": "gone", "vanish": "gone", "removed": "gone",
    "appears": "shown", "shows": "shown", "visible": "shown",
    "number": "count", "total": "count", "quantity": "count",
    "role": "user", "account": "user", "profile": "user",
    "submit": "save",
}

#: Two normalized signatures at or above this similarity are the same sentence
#: written twice. Tuned on the real vocabulary: the closest legitimate pair in
#: the harness ("I open the <screen> screen" vs "I open the list of <x>") sits
#: clearly below it, and the synonym rewrites above land clearly above.
NEAR_DUPLICATE_RATIO = 0.90

RULES = {
    "BDD-STEP-001": {
        "name": "step definition no feature ever calls",
        "type": "CODE_SMELL",
        "sonarSeverity": "MINOR",
        "cleanCodeAttribute": "UNUSED",
        "impactSeverity": "LOW",
        "blocking": False,
        "description": (
            "A step definition no scenario uses is a second way to say "
            "something the vocabulary may already say. Delete it, or name the "
            "feature that needs it."
        ),
    },
    "BDD-STEP-002": {
        "name": "two definitions of the same step signature",
        "type": "BUG",
        "sonarSeverity": "CRITICAL",
        "cleanCodeAttribute": "IMPACTFUL",
        "impactSeverity": "HIGH",
        "blocking": True,
        "description": (
            "The same signature defined twice means one of the two is dead "
            "code the moment a scenario uses it. Keep exactly one."
        ),
    },
    "BDD-STEP-003": {
        "name": "near-duplicate step wording",
        "blocking": True,
        "description": (
            "A step whose wording differs from an existing one only by a "
            "synonym or a filler word is the duplication the reuse gate "
            "exists for (#1688 'Duplication guard'). Reuse the existing "
            "step, or justify the new one in scripts/"
            "bdd_steps_exceptions.json."
        ),
    },
    "BDD-STEP-004": {
        "name": "resource-specific CRUD/navigation step",
        "type": "CODE_SMELL",
        "sonarSeverity": "MAJOR",
        "cleanCodeAttribute": "CONVENTIONAL",
        "impactSeverity": "MEDIUM",
        "blocking": True,
        "description": (
            "The step text names a resource. Resource nouns travel as a "
            "parameter of a generic step; the resource name belongs in the "
            "screens table of support/paths.ts or a #1690 adapter, never in "
            "the grammar (#1687 invariant 1)."
        ),
    },
    "BDD-STEP-005": {
        "name": "feature step is missing or ambiguous",
        "type": "BUG",
        "sonarSeverity": "BLOCKER",
        "cleanCodeAttribute": "CORRECT",
        "impactSeverity": "HIGH",
        "blocking": True,
        "description": (
            "A feature step that matches no definition, or several, does not "
            "compile. This is the question bddgen answers too; run `npm run "
            "bdd:gen` in frontend/e2e to see the upstream verdict."
        ),
    },
    "BDD-STEP-007": {
        "name": "exceptions register entry which matches nothing",
        "blocking": True,
        "description": (
            "An exemption whose step is gone is a policy that stopped "
            "applying. Delete the entry, or fix its match."
        ),
    },
    "BDD-STEP-006": {
        "name": "step outside the grammar",
        "type": "CODE_SMELL",
        "sonarSeverity": "MINOR",
        "cleanCodeAttribute": "CONVENTIONAL",
        "impactSeverity": "LOW",
        "blocking": True,
        "description": (
            "Every step text starts with Given, When or Then, so its category "
            "is readable before its content is (#1688 'Generic step grammar')."
        ),
    },
}


#: How many findings of one advisory rule a run prints before pointing at the
#: catalog instead. The catalog is the complete record; the terminal is a
#: summary, and 26 lines of the same rule is not a summary.
ADVISORY_PRINT_LIMIT = 5


class HarnessError(Exception):
    """The tool could not read its subject at all - not a finding about it."""


# --------------------------------------------------------------------------
# cucumber expressions
# --------------------------------------------------------------------------

#: The parameter types cucumber-expressions ships (9.2.1 pins 12.x). Anything
#: else a step uses has to be registered by the harness with
#: `defineParameterType` - BDD-STEP-005 checks that, which is why `{screen}`
#: (steps/when.ts) must not be listed here: a builtin-looking table would
#: excuse an unregistered type forever.
KNOWN_PARAMETER_TYPES = {
    "word": r"[^\s]+",
    "int": r"[+-]?\d+",
    "float": r"[-+]?\d*\.?\d+",
    "string": r'(?:"(?:[^"\\]|\\.)*"|[^\s]+)',
}
#: A type the harness registers itself: matched permissively, because its real
#: pattern lives in TypeScript and the question asked here is only "does this
#: feature step use this definition".
PERMISSIVE_PATTERN = r".+?"

PARAMETER_RE = re.compile(r"\{([A-Za-z][A-Za-z0-9_]*)(?::([^\}]*))?\}")


def split_literal_and_parameters(expression):
    """Break a cucumber expression into its literal runs and parameter slots.

    `{{` and `}}` are the escapes of a literal brace and never a parameter.
    Returns a list of ("literal", text) / ("parameter", type, raw) tuples.
    """
    parts = []
    buffer = []
    index = 0
    length = len(expression)
    while index < length:
        char = expression[index]
        if expression.startswith("{{", index):
            buffer.append("{")
            index += 2
            continue
        if expression.startswith("}}", index):
            buffer.append("}")
            index += 2
            continue
        if char == "{":
            match = PARAMETER_RE.match(expression, index)
            if match:
                if buffer:
                    parts.append(("literal", "".join(buffer)))
                    buffer = []
                parts.append(("parameter", match.group(1), match.group(0)))
                index = match.end()
                continue
        buffer.append(char)
        index += 1
    if buffer:
        parts.append(("literal", "".join(buffer)))
    return parts


def parameter_types(expression):
    """The parameter types an expression uses, in order of appearance."""
    return [part[1] for part in split_literal_and_parameters(expression)
            if part[0] == "parameter"]


def literals_of(expression):
    return " ".join(part[1] for part in split_literal_and_parameters(expression)
                    if part[0] == "literal").strip()


def expression_to_regex(expression):
    """The regex cucumber-expressions builds for an expression.

    Enough of the real thing to answer "does this feature step match this
    definition": `{word}`/`{int}`/`{float}` become their patterns, `{string}`
    becomes a quoted group and an optional `(text)` group becomes optional.
    An unknown parameter type is treated as a single token, which is what
    cucumber-expressions refuses to load - BDD-STEP-005 reports it.
    """
    out = ["^"]
    for part in split_literal_and_parameters(expression):
        if part[0] == "literal":
            out.append(literal_to_regex(part[1]))
            continue
        name = part[1]
        if name == "string":
            out.append(r'(?:"(?:[^"\\]|\\.)*"|[^\s]+)')
        elif name in ("word", "int", "float"):
            out.append(KNOWN_PARAMETER_TYPES[name])
        elif name == "screen":
            # steps/when.ts builds it from the screens table with [\s_] between
            # the words; any token sequence is a safe stand-in for matching.
            out.append(r"[^\s]+(?:[ _][^\s]+)*")
        else:
            out.append(r".+?")
    out.append("$")
    return "".join(out)


OPTIONAL_GROUP_RE = re.compile(r"\(([^()]*)\)")


def literal_to_regex(literal):
    """Escape a literal run, making a cucumber `(optional)` group optional."""
    out = []
    index = 0
    for match in OPTIONAL_GROUP_RE.finditer(literal):
        out.append(re.escape(literal[index:match.start()]))
        out.append("(?:%s)?" % re.escape(match.group(1)))
        index = match.end()
    out.append(re.escape(literal[index:]))
    return "".join(out)


def normalize_signature(text):
    """The comparable shape of a step: literals only, parameters as `#`,
    filler words dropped, synonyms folded, punctuation gone."""
    text = literals_of(text)
    text = re.sub(r"\s*\([^)]*\)\s*", " ", text)      # optional groups
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s#]", " ", text)
    words = []
    for word in text.split():
        if word == "#":
            words.append("#")
            continue
        words.append(SYNONYMS.get(word, word))
    words = [word for word in words if word == "#" or word not in STOP_WORDS]
    return " ".join(words)


# --------------------------------------------------------------------------
# reading the harness
# --------------------------------------------------------------------------

def harness_root(repo_root):
    root = Path(repo_root) / HARNESS_DIR
    if not root.is_dir():
        raise HarnessError(f"no {HARNESS_DIR}/ directory in {repo_root}")
    return root


def relative_to(path, root):
    """Repo-relative posix path, falling back to the harness-relative one when
    the file sits outside the root (a synthetic harness in a test)."""
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return Path(path).name


def read_text(path):
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise HarnessError(f"cannot read {path}: {error}")


STEP_CALL_RE = re.compile(
    r"""^(Given|When|Then)\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|`((?:[^`\\]|\\.)*)`)""",
    re.MULTILINE,
)
PARAMETER_TYPE_RE = re.compile(
    r"""defineParameterType\(\s*\{\s*name:\s*["']([A-Za-z][A-Za-z0-9_]*)["']""",
)


class StepDefinition:
    def __init__(self, keyword, expression, path, line, absolute=None):
        self.keyword = keyword
        self.expression = expression
        self.path = path
        self.absolute = Path(absolute) if absolute else Path(path)
        self.line = line

    @property
    def canonical(self):
        """The expression with its whitespace collapsed - the identity of a
        definition, so two copies of one sentence are findable even when one
        was reformatted."""
        return re.sub(r"\s+", " ", self.expression).strip()

    @property
    def signature(self):
        return normalize_signature(self.expression)

    @property
    def types(self):
        return parameter_types(self.expression)

    @property
    def unknown_types(self):
        return [name for name in self.types if name not in KNOWN_PARAMETER_TYPES]

    @property
    def text(self):
        return f"{self.keyword} {self.expression}"

    @property
    def location(self):
        return f"{self.path}:{self.line}"

    def matches(self, step_text):
        return re.match(expression_to_regex(self.expression), step_text) is not None


def step_definitions(harness, repo_root):
    """Every `Given|When|Then("<expression>", ...)` of steps/*.ts.

    Reads the module text rather than running node: the definitions are string
    literals at the top level of a call, and the catalog must be producible on
    a runner that has neither node nor an installed harness.
    """
    steps_dir = harness / STEPS_DIR
    if not steps_dir.is_dir():
        raise HarnessError(f"no {STEPS_DIR}/ directory in {harness}")
    found = []
    for module in sorted(steps_dir.glob("*.ts")):
        text = read_text(module)
        for match in STEP_CALL_RE.finditer(text):
            keyword = match.group(1)
            expression = next(group for group in match.groups()[1:] if group is not None)
            expression = expression.replace('\\"', '"').replace("\\'", "'")
            line = text.count("\n", 0, match.start()) + 1
            found.append(StepDefinition(keyword, expression,
                                        relative_to(module, repo_root), line,
                                        absolute=module))
    if not found:
        raise HarnessError(f"no step definitions found in {steps_dir}")
    return found


def registered_parameter_types(harness):
    """Names the harness registers with `defineParameterType`."""
    names = set()
    for module in sorted((harness / STEPS_DIR).glob("*.ts")):
        names.update(PARAMETER_TYPE_RE.findall(read_text(module)))
    return names


STEP_LINE_RE = re.compile(
    r"^\s*(Given|When|Then|And|But)\s+(?P<text>\S.*?)\s*$"
)
SCENARIO_RE = re.compile(r"^\s*(Scenario|Scenario Outline|Example)\s*:\s*(?P<title>.*?)\s*$")
PLAIN_SCENARIO_RE = re.compile(r"^\s*(Scenario|Example)\s*:", re.MULTILINE)
OUTLINE_SCENARIO_RE = re.compile(r"^\s*Scenario Outline\s*:", re.MULTILINE)
FEATURE_RE = re.compile(r"^\s*Feature\s*:\s*(?P<title>.*?)\s*$")
TAG_RE = re.compile(r"^\s*(@[^\s]+(?:\s+@[^\s]+)*)\s*$")
EXAMPLES_RE = re.compile(r"^\s*(Examples|Scenarios)\s*:")
TABLE_TAG_RE = re.compile(r"^\s*@[^\s].*\s*:\s*$")
TABLE_ROW_RE = re.compile(r"^\s*\|(?P<cells>.+)\|\s*$")
#: A suppression comment in either comment style - the step layer is
#: TypeScript, so `//` is what an author actually writes.
COMMENT_RE = re.compile(
    r"(?:#|//)\s*bdd-steps:\s*ignore\s+([A-Z0-9-]+)\s*(?:--\s*(?P<reason>.+))?",
    re.IGNORECASE)


class FeatureStep:
    def __init__(self, keyword, text, path, line, absolute=None):
        self.keyword = keyword
        self.text = text
        self.path = path
        self.absolute = Path(absolute) if absolute else Path(path)
        self.line = line

    @property
    def location(self):
        return f"{self.path}:{self.line}"


def feature_steps(harness, repo_root):
    """Every step line of features/*.feature, with And/But resolved to the
    keyword they continue. Table cells and the Examples block are skipped, so
    a `<placeholder>` row never reads as a step."""
    features_dir = harness / FEATURES_DIR
    if not features_dir.is_dir():
        raise HarnessError(f"no {FEATURES_DIR}/ directory in {harness}")
    steps = []
    for feature in sorted(features_dir.glob("**/*.feature")):
        relative = relative_to(feature, repo_root)
        keyword = None
        for number, line in enumerate(read_text(feature).splitlines(), start=1):
            if EXAMPLES_RE.match(line):
                keyword = None
                continue
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if TABLE_ROW_RE.match(line) or TABLE_TAG_RE.match(line):
                continue
            match = SCENARIO_RE.match(line) or FEATURE_RE.match(line)
            if match:
                keyword = None
                continue
            if TAG_RE.match(line):
                continue
            step = STEP_LINE_RE.match(line)
            if not step:
                continue
            found = step.group(1)
            if found in ("And", "But"):
                if keyword is None:
                    # An And without a preceding Given/When/Then is a malformed
                    # feature; treat it as its own keyword so the catalog still
                    # lists it and BDD-STEP-006 can name it.
                    found = "Given"
                keyword = keyword or found
            else:
                keyword = found
            steps.append(FeatureStep(keyword, step.group("text"), relative,
                                     number, absolute=feature))
    if not steps:
        raise HarnessError(f"no feature steps found in {features_dir}")
    return steps


# --------------------------------------------------------------------------
# exceptions register
# --------------------------------------------------------------------------

class Exceptions:
    """scripts/bdd_steps_exceptions.json - the reviewed exemptions.

    The file is reviewed content: the pull request that edits it is the review,
    the way scripts/orm_lint_baseline.json and the release-gate baselines are.
    An entry which no longer matches anything is reported, because an
    exception that outlived its step is how a policy quietly stops applying.
    """

    def __init__(self, data, path):
        self.path = path
        self.exists = data is not None
        data = data or {}
        self.rules = [entry for entry in data.get("rules", []) if isinstance(entry, dict)]
        self.notes = data.get("_comment", [])
        self.used = set()

    def allows(self, rule_id, haystack):
        """Is this finding exempted? An exemption without a reason is not one.

        `match` is tested against "<location> <message>", so an entry can name
        a step by its signature text, its file or its line - and a typo in it
        surfaces as the stale-entry finding rather than as a silent exemption.
        """
        for index, entry in enumerate(self.rules):
            if entry.get("ruleId") != rule_id:
                continue
            target = (entry.get("match") or "").strip()
            if not target or not exception_matches(target, haystack):
                continue
            if not (entry.get("reason") or "").strip():
                continue
            self.used.add(index)
            return True
        return False

    def unused_entries(self):
        return [entry for index, entry in enumerate(self.rules) if index not in self.used]


def exception_matches(target, haystack):
    """An exemption names a substring, or a `*` glob, of the finding."""
    if "*" in target:
        return re.match("^%s$" % re.escape(target).replace(r"\*", ".*"), haystack) is not None
    return target.lower() in haystack.lower()


def load_exceptions(repo_root):
    path = Path(repo_root) / EXCEPTIONS_PATH
    if not path.is_file():
        return Exceptions(None, EXCEPTIONS_PATH)
    try:
        return Exceptions(json.loads(path.read_text(encoding="utf-8")), EXCEPTIONS_PATH)
    except (OSError, ValueError) as error:
        raise HarnessError(f"{EXCEPTIONS_PATH} is not readable JSON: {error}")


# --------------------------------------------------------------------------
# findings
# --------------------------------------------------------------------------

class Finding:
    def __init__(self, rule_id, message, location, detail=""):
        self.rule_id = rule_id
        self.message = message
        self.location = location
        self.detail = detail

    def __str__(self):
        line = f"{self.rule_id}  {self.location}  {self.message}"
        return f"{line}  <- {self.detail}" if self.detail else line


def similarity(left, right):
    return difflib.SequenceMatcher(None, left, right).ratio()


def analyze(repo_root, harness=None):
    """Every finding of the vocabulary analysis, plus the catalog data."""
    harness = harness or harness_root(repo_root)
    definitions = step_definitions(harness, repo_root)
    features = feature_steps(harness, repo_root)
    exceptions = load_exceptions(repo_root)
    registered = registered_parameter_types(harness)
    findings = []

    unknown_types = {}
    for definition in definitions:
        for name in definition.unknown_types:
            if name in registered:
                continue
            unknown_types.setdefault(name, definition)
    for name, definition in unknown_types.items():
        findings.append(Finding(
            "BDD-STEP-005",
            f"parameter type {{{name}}} is not registered",
            definition.location,
            "register it with defineParameterType, or use one of "
            + ", ".join(sorted(KNOWN_PARAMETER_TYPES)),
        ))

    # BDD-STEP-006 - grammar. `Given("Given the ...")` and `When("* do the
    # thing")` both load, and both read badly on a feature line, where the
    # keyword is prefixed to the text by the reader. A capital first token is
    # legitimate: the grammar speaks in the first person ("I open ...").
    for definition in definitions:
        expression = definition.canonical
        if not re.match(r"^[A-Za-z0-9{]", expression):
            findings.append(Finding(
                "BDD-STEP-006",
                f'{definition.keyword}("{expression}") does not read as a '
                "sentence: it must start with a word",
                definition.location,
                "a feature line is `<keyword> <text>` - the text continues the "
                "sentence (#1688 'Generic step grammar')"))
        elif KEYWORD_PREFIX_RE.match(expression):
            findings.append(Finding(
                "BDD-STEP-006",
                f'{definition.keyword}("{expression}") repeats a keyword inside '
                "its own text",
                definition.location))
        elif len(expression.split()) < 2:
            findings.append(Finding(
                "BDD-STEP-006",
                f'{definition.keyword}("{expression}") is not a sentence a '
                "reviewer can verify against a screenshot",
                definition.location,
                "name the subject and the action"))
        for pattern, what in FORBIDDEN_STEP_PATTERNS:
            if pattern.search(definition.expression):
                findings.append(Finding(
                    "BDD-STEP-004",
                    f'"{definition.text}" carries {what}',
                    definition.location,
                    "selectors, waits and URLs belong in support/adapters and "
                    "support/waiters, never in the step grammar (#1688)"))

    # BDD-STEP-002 - the same expression twice
    by_expression = {}
    for definition in definitions:
        by_expression.setdefault((definition.keyword, definition.canonical),
                                 []).append(definition)
    for (keyword, canonical), group in sorted(by_expression.items()):
        if len(group) < 2:
            continue
        findings.append(Finding(
            "BDD-STEP-002",
            f'{keyword} "{canonical}" is defined {len(group)} times',
            group[0].location,
            "also at " + ", ".join(item.location for item in group[1:]),
        ))

    # BDD-STEP-004 - resource-specific steps
    for definition in definitions:
        # A resource name that appears only inside a parameter is the sanctioned
        # shape, so the match is restricted to the literal runs of the expression.
        literal_text = "".join(part[1] for part in
                              split_literal_and_parameters(definition.expression)
                              if part[0] == "literal")
        resource = resource_token_in(literal_text)
        crud = CRUD_TOKEN_RE.search(definition.expression)
        literal_hit = resource is not None
        if literal_hit and crud:
            findings.append(Finding(
                "BDD-STEP-004",
                f'"{definition.text}" names a resource and a CRUD/navigation verb '
                f"({resource} + {crud.group(0)})",
                definition.location,
                "say it generically and pass the resource as a parameter"))
        elif literal_hit and not definition.types:
            findings.append(Finding(
                "BDD-STEP-004",
                f'"{definition.text}" names a resource in its literal text',
                definition.location,
                "the resource belongs in the screens table of support/paths.ts "
                "or a #1690 adapter"))

    # BDD-STEP-003 - near-duplicates
    seen = list(definitions)
    for index, left in enumerate(seen):
        for right in seen[index + 1:]:
            if left.keyword != right.keyword:
                continue
            if left.canonical == right.canonical:
                continue            # BDD-STEP-002 owns the exact case
            if sorted(left.types) != sorted(right.types):
                continue            # different parameter shapes are different steps
            if left.signature == right.signature:
                ratio = 1.0         # same shape, different wording: a synonym
            else:
                ratio = similarity(left.signature, right.signature)
            if ratio < NEAR_DUPLICATE_RATIO:
                continue
            findings.append(Finding(
                "BDD-STEP-003",
                f'{left.keyword} "{right.expression}" is {int(ratio * 100)}% the same '
                f'step as "{left.expression}"',
                right.location,
                f"reuse {left.location} instead, or justify the difference in "
                f"{EXCEPTIONS_PATH}"))

    # BDD-STEP-001 / BDD-STEP-005 - usage
    used = set()
    for step in features:
        candidates = [d for d in definitions
                      if d.keyword == step.keyword and d.matches(step.text)]
        if not candidates:
            findings.append(Finding(
                "BDD-STEP-005",
                f'no definition matches "{step.keyword} {step.text}"',
                step.location,
                "add it to " + CATEGORY_FILES.get(step.keyword, "steps/*.ts")
                + ", after searching the catalog for a step that already says this"))
            continue
        for candidate in candidates:
            used.add((candidate.keyword, candidate.expression, candidate.location))
        if len(candidates) > 1:
            findings.append(Finding(
                "BDD-STEP-005",
                f'"{step.keyword} {step.text}" matches {len(candidates)} definitions',
                step.location,
                "candidates: " + ", ".join(item.location for item in candidates)))

    for definition in definitions:
        if (definition.keyword, definition.expression, definition.location) in used:
            continue
        findings.append(Finding(
            "BDD-STEP-001",
            f'"{definition.text}" is used by no feature',
            definition.location,
            "delete it, or add the scenario that needs it"))

    # line-level `# bdd-steps: ignore RULE -- reason` suppressions
    suppressed = suppression_lines(harness, repo_root)

    kept = []
    for finding in findings:
        haystack = f"{finding.location} {finding.message}"
        if exceptions.allows(finding.rule_id, haystack):
            continue
        if finding.location in suppressed:
            continue
        kept.append(finding)

    stale = exceptions.unused_entries()
    for entry in stale:
        kept.append(Finding(
            "BDD-STEP-007",
            f"exception for {entry.get('ruleId')} matches nothing any more",
            EXCEPTIONS_PATH,
            f"stale exemption for {entry.get('match')!r} - remove it"))

    return {
        "definitions": definitions,
        "features": features,
        "kept": kept,
        "used": used,
        "registered": registered,
    }


def suppression_lines(harness, repo_root):
    """Locations carrying a `# bdd-steps: ignore ... -- reason` comment.

    A suppression without a justification is not a suppression - the same
    hygiene rule `scripts/orm_lint.py` applies to `orm-lint: ignore`.
    """
    suppressed = set()
    for module in sorted((harness / STEPS_DIR).glob("*.ts")):
        relative = relative_to(module, repo_root)
        for number, line in enumerate(read_text(module).splitlines(), start=1):
            match = COMMENT_RE.search(line)
            if not match:
                continue
            if (match.group("reason") or "").strip():
                suppressed.add(f"{relative}:{number}")
    return suppressed


# --------------------------------------------------------------------------
# catalog
# --------------------------------------------------------------------------

def count_scenarios(text):
    """How many scenarios a feature declares - the number a run reports.

    A `Scenario Outline` is a template, not a scenario: its Examples rows are,
    which is how #1691 asks two resources to share one step list. The first row
    below an `Examples:` header names the columns and is not a scenario, so it
    is subtracted once per table rather than once per file.
    """
    plain = len(PLAIN_SCENARIO_RE.findall(text))
    outlines = len(OUTLINE_SCENARIO_RE.findall(text))
    rows = 0
    tables = 0
    in_table = False
    for line in text.splitlines():
        if EXAMPLES_RE.match(line):
            tables += 1
            in_table = True
            continue
        if not line.strip():
            in_table = False
            continue
        if in_table and TABLE_ROW_RE.match(line):
            rows += 1
        elif not line.strip().startswith("|"):
            in_table = False
    return plain + rows - tables if outlines else plain


def build_catalog(repo_root, analysis):
    definitions = analysis["definitions"]
    features = analysis["features"]

    def usage(definition):
        hits = []
        for step in features:
            if step.keyword != definition.keyword:
                continue
            if not definition.matches(step.text):
                continue
            hits.append({
                "keyword": step.keyword,
                "text": step.text,
                "file": step.path,
                "line": step.line,
            })
        return hits

    entries = []
    for definition in definitions:
        hits = usage(definition)
        entry = {
            "id": hashlib.sha256(
                f"{definition.keyword}|{definition.expression}".encode("utf-8")
            ).hexdigest()[:12],
            "keyword": definition.keyword,
            "signature": definition.expression,
            "category": definition.keyword,
            "types": definition.types,
            "file": definition.path,
            "line": definition.line,
            "used": bool(hits),
            "examples": hits[:3],
            "exampleCount": len(hits),
        }
        entries.append(entry)

    features_meta = []
    step_absolute = {step.path: step.absolute for step in features}
    for path in sorted({step.path for step in features}):
        text = read_text(step_absolute[path])
        title = next((FEATURE_RE.match(line).group("title")
                      for line in text.splitlines()
                      if FEATURE_RE.match(line)), path)
        tags = sorted({tag for line in text.splitlines() if TAG_RE.match(line)
                       for tag in TAG_RE.match(line).group(1).split()})
        steps = [step for step in features if step.path == path]
        scenarios = count_scenarios(text)
        features_meta.append({
            "file": path,
            "title": title,
            "tags": tags,
            "stepCount": len(steps),
            "scenarios": scenarios,
        })

    categories = {keyword: 0 for keyword in KEYWORDS}
    for entry in entries:
        categories[entry["category"]] = categories.get(entry["category"], 0) + 1

    blocking = [f for f in analysis["kept"] if RULES[f.rule_id]["blocking"]]
    catalog = {
        "schemaVersion": SCHEMA_VERSION,
        "generator": f"scripts/{Path(__file__).name}",
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "engine": ENGINE_ID,
        "harness": HARNESS_DIR,
        "grammar": {
            "keywords": list(KEYWORDS),
            "parameterTypes": sorted(set(KNOWN_PARAMETER_TYPES) | set(analysis["registered"])),
            "categories": categories,
        },
        "summary": {
            "definitions": len(entries),
            "used": sum(1 for entry in entries if entry["used"]),
            "unused": sum(1 for entry in entries if not entry["used"]),
            "features": len(features_meta),
            "featureSteps": len(features),
            "blockingFindings": len(blocking),
        },
        "steps": entries,
        "features": features_meta,
        "rules": {
            rule_id: {
                "name": rule["name"],
                "blocking": rule["blocking"],
                "description": rule["description"],
            } for rule_id, rule in RULES.items()
        },
        "findings": [
            {
                "ruleId": finding.rule_id,
                "location": finding.location,
                "message": finding.message,
                "detail": finding.detail,
            } for finding in analysis["kept"]
        ],
    }
    return catalog


def write_catalog(repo_root, catalog):
    path = Path(repo_root) / CATALOG_PATH
    committed = None
    if path.is_file():
        committed = json.loads(path.read_text(encoding="utf-8"))
    # generatedAt names the moment of the run, so a regenerated file is never
    # byte-identical. Everything else must be, or the catalog drifted from the
    # vocabulary it describes.
    stable = {key: value for key, value in catalog.items() if key != "generatedAt"}
    committed_stable = ({key: value for key, value in committed.items() if key != "generatedAt"}
                        if committed else None)
    path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    return {
        "written": path.as_posix(),
        "drift": committed is not None and committed_stable != stable,
        "created": committed is None,
    }


# --------------------------------------------------------------------------
# bddgen cross-check (optional: needs node)
# --------------------------------------------------------------------------

def bddgen_check(repo_root):
    """Ask the pinned runner itself whether the features compile.

    Returns (ran, returncode, output). Absent node, `ran` is False and the
    caller says so out loud instead of implying the question was answered.
    """
    node = shutil.which("npx")
    if not node:
        return False, None, "no npx on PATH"
    harness = Path(repo_root) / HARNESS_DIR
    if not (harness / "node_modules" / "playwright-bdd").is_dir():
        return False, None, f"{HARNESS_DIR}/node_modules is not installed"
    try:
        process = subprocess.run(  # nosec B603 - fixed argv, fixed cwd
            [node, "bddgen"], capture_output=True, text=True, cwd=harness,
            timeout=300)
    except (OSError, subprocess.SubprocessError) as error:
        return True, None, f"bddgen could not run: {error}"
    return True, process.returncode, (process.stdout + process.stderr).strip()


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------

def render_markdown(catalog):
    lines = [
        "# Step catalog of the browser BDD layer",
        "",
        f"Generated by `{catalog['generator']}` from `{catalog['harness']}` "
        f"at `{catalog['generatedAt']}`. Do not edit: run",
        "",
        "```bash",
        "python3 scripts/bdd_steps.py --write",
        "```",
        "",
        f"{catalog['summary']['definitions']} definitions over "
        f"{catalog['summary']['features']} feature files and "
        f"{catalog['summary']['featureSteps']} feature steps; "
        f"{catalog['summary']['unused']} of the definitions are unused.",
        "",
    ]
    for keyword in KEYWORDS:
        entries = [e for e in catalog["steps"] if e["category"] == keyword]
        lines.append(f"## {keyword} ({len(entries)})")
        lines.append("")
        lines.append("| Signature | Parameter types | Defined at | Used | Example |")
        lines.append("| --- | --- | --- | --- | --- |")
        for entry in entries:
            types = ", ".join(f"`{{{name}}}`" for name in entry["types"]) or "-"
            example = ""
            if entry["examples"]:
                first = entry["examples"][0]
                example = f"`{first['keyword']} {first['text']}` " \
                          f"({first['file']}:{first['line']})"
            used = f"{entry['exampleCount']}" if entry["used"] else "**unused**"
            lines.append(f"| `{entry['signature']}` | {types} | "
                         f"`{entry['file']}:{entry['line']}` | {used} | {example} |")
        lines.append("")
    lines.append("## Features")
    lines.append("")
    lines.append("| File | Feature | Tags | Steps |")
    lines.append("| --- | --- | --- | --- |")
    for feature in catalog["features"]:
        lines.append(f"| `{feature['file']}` | {feature['title']} | "
                     f"{' '.join(feature['tags']) or '-'} | {feature['stepCount']} |")
    lines.append("")
    lines.append("## Rules the reuse guard applies")
    lines.append("")
    for rule_id, rule in catalog["rules"].items():
        gate = "blocking" if rule["blocking"] else "advisory"
        lines.append(f"- **{rule_id}** ({gate}) — {rule['name']}")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="bdd_steps",
        description="Step catalog and reuse guard of frontend/e2e (#1691).")
    parser.add_argument("--repo", default=None, help="repository root (default: git top-level)")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--check", action="store_true",
                        help="run the reuse gate and exit 1 on a blocking finding")
    parser.add_argument("--write", action="store_true",
                        help=f"write {CATALOG_PATH}")
    parser.add_argument("--check-drift", action="store_true",
                        help="fail when the committed catalog no longer matches "
                             "the vocabulary (ignores generatedAt)")
    parser.add_argument("--bddgen", action="store_true",
                        help="cross-check the result against `npx bddgen` where node exists")
    parser.add_argument("--json", dest="json_out", default=None,
                        help="also write the catalog to this path")
    parser.add_argument("--fail-on", choices=("blocking", "all"), default="blocking")
    args = parser.parse_args(argv)

    # stdout carries the document in json mode, so every informational line
    # goes to stderr there and `bdd_steps.py --format json | jq` stays parseable
    say = (lambda line: print(line, file=sys.stderr)) if args.format == "json" else print
    repo = args.repo
    if repo is None:
        repo = Path(__file__).resolve().parents[1]
    repo = Path(repo)

    try:
        analysis = analyze(repo)
        catalog = build_catalog(repo, analysis)
    except HarnessError as error:
        print(f"bdd_steps: {error}", file=sys.stderr)
        return 2

    if args.write:
        result = write_catalog(repo, catalog)
        say(f"bdd_steps: wrote {result['written']}")
        if result["created"]:
            say("bdd_steps: the catalog did not exist before; commit it")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(catalog, indent=2) + "\n",
                                       encoding="utf-8")
        say(f"bdd_steps: wrote {args.json_out}")
    if args.check_drift:
        path = Path(repo) / CATALOG_PATH
        if not path.is_file():
            print(f"bdd_steps: {CATALOG_PATH} is missing - run --write", file=sys.stderr)
            return 1
        try:
            committed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            print(f"bdd_steps: {CATALOG_PATH} is not readable JSON: {error}",
                  file=sys.stderr)
            return 2
        stable = {key: value for key, value in catalog.items() if key != "generatedAt"}
        committed_stable = {key: value for key, value in committed.items()
                            if key != "generatedAt"}
        if committed_stable != stable:
            print(f"bdd_steps: {CATALOG_PATH} drifted from the vocabulary - "
                  "run python3 scripts/bdd_steps.py --write and commit it",
                  file=sys.stderr)
            return 1

    if args.format == "json":
        # stdout is the document; the human summary goes to stderr so that
        # `bdd_steps.py --format json | jq` parses.
        print(json.dumps(catalog, indent=2))
    else:
        print(render_markdown(catalog))

    findings = analysis["kept"] if args.fail_on == "all" else [
        f for f in analysis["kept"] if RULES[f.rule_id]["blocking"]]
    advisory = [f for f in analysis["kept"] if not RULES[f.rule_id]["blocking"]]

    if args.bddgen:
        ran, code, output = bddgen_check(repo)
        if not ran:
            say(f"SKIP  bddgen cross-check ({output})")
        elif code not in (0, None):
            findings.append(Finding(
                "BDD-STEP-005", "npx bddgen refused the features",
                HARNESS_DIR, output.splitlines()[-1] if output else ""))
            say(f"FAIL  bddgen exited {code}: {output.splitlines()[0] if output else ''}")

    by_rule = {}
    for finding in advisory:
        by_rule.setdefault(finding.rule_id, []).append(finding)
    for rule_id in sorted(by_rule):
        group = by_rule[rule_id]
        say(f"advisory  {rule_id}: {len(group)} x {RULES[rule_id]['name']}")
        for finding in group[:ADVISORY_PRINT_LIMIT]:
            say(f"          {finding.location}  {finding.message}")
        if len(group) > ADVISORY_PRINT_LIMIT:
            say(f"          ... and {len(group) - ADVISORY_PRINT_LIMIT} more "
                f"(the catalog lists all of them)")
    if findings:
        print()
        for finding in findings:
            print(f"finding   {finding}")
        print(f"\nbdd_steps: {len(findings)} blocking finding(s)", file=sys.stderr)
        return 1

    summary = catalog["summary"]
    say(f"\nOK ({summary['definitions']} steps, "
        f"{summary['features']} features, "
        f"{summary['featureSteps']} feature steps; "
        f"{len(advisory)} advisory)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
