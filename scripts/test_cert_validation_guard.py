#!/usr/bin/env python3
"""Offline guard against disabling TLS certificate validation (#2029).

Run from the repository root:  python3 scripts/test_cert_validation_guard.py
Standard library only, no docker, no git, no network. Exit 0 = every check
passed, 1 = a check failed.

Why this guard exists
---------------------
CodeQL reported ``py/request-without-cert-validation`` for the two
``mass_register.py`` utilities, which posted to the API with ``verify=False``
and silenced the ``InsecureRequestWarning`` that would otherwise shout about
it. Disabling verification turns every HTTPS call into plaintext-equivalent
transport, which is exactly what the outbound HTTP surface of this project
(OWASP SSRF guidance, ``docs/agent-reference`` security notes) refuses. The
backend HTTP layer keeps verification on; these standalone utilities are the
only places a maintainer can quietly switch it off again. This suite refuses
that shape repo-wide: a ``verify=False`` keyword in a module that imports
``requests``, and any suppression of insecure-request warnings.

What it checks
--------------
1. The scanner itself against synthetic fixtures in a temporary directory:
   the violating shapes are flagged, the hardened shape and a non-HTTP
   ``verify=False`` keyword in a module without ``requests`` pass.
2. The live repository: no violation anywhere, both mass-registration
   utilities still exist, still post, and still document the supported
   ``REQUESTS_CA_BUNDLE`` escape hatch for private CAs.
"""

import ast
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

RESULTS = []

#: utilities whose disabling of verification the two alerts named
MASS_REGISTER_SCRIPTS = (
    "backend/.bash_scripts/mass_register.py",
    "install/mass_register.py",
)

#: the environment variable requests reads natively for a private CA bundle
CA_BUNDLE_ENV = "REQUESTS_CA_BUNDLE"

#: skip vendored/dependency trees and this suite's own scratch areas
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".tox"}


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def _iter_py(root):
    for path in sorted(root.rglob("*.py")):
        if SKIP_DIRS.intersection(path.relative_to(root).parts):
            continue
        yield path


def _imports_requests(tree):
    """True if the module imports ``requests`` anywhere."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name == "requests" or a.name.startswith("requests.")
                   for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").startswith("requests"):
                return True
    return False


def _func_name(func):
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def scan_tree(root):
    """Every (relative_path, line, reason) violating certificate validation.

    A ``verify=False`` keyword counts only in a module that imports
    ``requests``: local harnesses use the same keyword for their own
    purposes. Warning suppression (``disable_warnings`` /
    ``InsecureRequestWarning``) counts anywhere, because its only purpose is
    to hide an unverified request.
    """
    violations = []
    for path in _iter_py(root):
        rel = str(path.relative_to(root))
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as error:
            violations.append((rel, getattr(error, "lineno", 0),
                               "unparsable module: %s" % error.msg))
            continue
        uses_requests = _imports_requests(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = _func_name(node.func)
                if name == "disable_warnings":
                    violations.append((rel, node.lineno,
                                       "silences insecure request warnings"))
                if uses_requests:
                    for keyword in node.keywords:
                        if (keyword.arg == "verify"
                                and isinstance(keyword.value, ast.Constant)
                                and keyword.value.value is False):
                            violations.append(
                                (rel, node.lineno,
                                 "disables TLS certificate validation"))
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names]
                if "InsecureRequestWarning" in names:
                    violations.append((rel, node.lineno,
                                       "imports the insecure request warning"))
    return violations


# fixtures built by concatenation so this suite never matches itself
BAD_VERIFY = "import requests\n\n\n" + 'def go(url):\n    return requests.post(url, veri' + 'fy=False)\n'
BAD_SUPPRESS = "import urllib3\n\n\nurllib3.disa" + 'ble_warnings()\n'
GOOD_HARDENED = "import requests\n\n\n" + 'def go(url):\n    return requests.post(url)\n'
GOOD_LOCAL_KEYWORD = "class Harness:\n    def scan(self, veri" + 'fy=True):\n        return verify\n\n\n' \
                     + "Harness().scan(veri" + "fy=False)\n"


def _fixture(root, relative, content):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_scanner_flags_a_disabled_verification_call():
    with tempfile.TemporaryDirectory(prefix="mrmap-certguard-") as tmp:
        root = Path(tmp)
        _fixture(root, "backend/utility.py", BAD_VERIFY)
        hits = scan_tree(root)
        check("verify=False in a requests module is a violation",
              any("disables TLS certificate validation" in h[2] and
                  h[0].endswith("utility.py") and h[1] == 5 for h in hits),
              repr(hits))


def test_scanner_flags_warning_suppression():
    with tempfile.TemporaryDirectory(prefix="mrmap-certguard-") as tmp:
        root = Path(tmp)
        _fixture(root, "scripts/helper.py", BAD_SUPPRESS)
        hits = scan_tree(root)
        check("silencing insecure request warnings is a violation",
              any("silences insecure request warnings" in h[2] for h in hits),
              repr(hits))


def test_scanner_accepts_the_hardened_call():
    with tempfile.TemporaryDirectory(prefix="mrmap-certguard-") as tmp:
        root = Path(tmp)
        _fixture(root, "backend/utility.py", GOOD_HARDENED)
        check("a verifying requests call passes", scan_tree(root) == [],
              repr(scan_tree(root)))


def test_scanner_ignores_a_foreign_verify_keyword():
    """A local harness keyword named ``verify`` without requests is no finding."""
    with tempfile.TemporaryDirectory(prefix="mrmap-certguard-") as tmp:
        root = Path(tmp)
        _fixture(root, "scripts/harness.py", GOOD_LOCAL_KEYWORD)
        check("a non-HTTP verify keyword passes", scan_tree(root) == [],
              repr(scan_tree(root)))


def test_scanner_names_an_unparsable_module():
    with tempfile.TemporaryDirectory(prefix="mrmap-certguard-") as tmp:
        root = Path(tmp)
        _fixture(root, "backend/broken.py", "def go(:\n")
        hits = scan_tree(root)
        check("an unparsable module names itself instead of vanishing",
              any("unparsable" in h[2] for h in hits), repr(hits))


def test_real_repository_is_clean():
    hits = scan_tree(ROOT)
    check("no module disables TLS certificate validation or hides it",
          not hits, "; ".join("%s:%d %s" % h for h in hits[:5]))


def test_mass_register_scripts_stay_working_and_document_the_ca_bundle():
    for relative in MASS_REGISTER_SCRIPTS:
        path = ROOT / relative
        exists = path.is_file()
        check("%s still exists" % relative, exists)
        if not exists:
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        posts = [n for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and _func_name(n.func) == "post"]
        check("%s still posts its registrations" % relative, bool(posts))
        check("%s documents the CA bundle escape hatch" % relative,
              CA_BUNDLE_ENV in source)


def main():
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            function()
    failed = [r for r in RESULTS if not r[1]]
    for name, ok, detail in RESULTS:
        print("%s %s%s" % ("PASS" if ok else "FAIL", name,
                           (" - " + detail) if detail and not ok else ""))
    print("cert_validation_guard suite: %d checks, %d failed"
          % (len(RESULTS), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
