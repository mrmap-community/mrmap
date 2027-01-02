#!/usr/bin/env python3
"""Offline checks for scripts/gen_openapi_reference.py (issue #1600, epic #1589).

The generator is the only thing standing between a portal page and a wrong
API reference, so the two properties it promises are the two this suite
holds: it cannot be reached by a deployment's credentials, and it cannot
accept a document that is not this checkout's API. Both are answered without
the application - the scrubbing by calling the pure function with a hostile
environment, the gate by calling the validator with synthetic documents -
so the suite runs in the same docs job that cannot import Django.

Writing and comparing are tested the same way, with the upstream command
replaced by a writer: what is under test is that a matching tree passes
``--check``, a drifted one fails it, and a rejected document is never
written. The last check asks the question only the backend environment can
answer - whether drf-spectacular's command really produces a document this
gate accepts, twice identically - and skips out loud where the backend is not
installed, the way ``scripts/test_docs_build.py`` does for Sphinx.

Run from the repository root: ``python3 scripts/test_gen_openapi_reference.py``.
Exit 0 when every check passes, 1 with the failed ones listed.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GENERATOR = ROOT / "scripts" / "gen_openapi_reference.py"
SETTINGS = ROOT / "backend" / "MrMap" / "settings.py"

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}: {detail}")
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}"
          + (f"  - {detail}" if detail and not ok else ""))


def load_generator():
    spec = importlib.util.spec_from_file_location("gen_openapi_reference", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def document(version: str = "0.1.0", **overrides) -> dict:
    """One accepted document, with the parts a check cares about replaced."""
    base = {
        "openapi": "3.1.0",
        "info": {"title": "MrMap json:api", "version": version},
        "paths": {"/api/registry/services/": {"get": {}, "post": {}}},
        "components": {"schemas": {"Service": {"type": "object"}}},
    }
    base.update(overrides)
    return base


def quiet(call, *args):
    """Run a CLI entry point without its reporting joining the suite's output."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = call(*args)
    return status, out.getvalue() + err.getvalue()


# ------------------------------------------------------------ the safe environment ---
def test_the_environment_is_scrubbed(module) -> None:
    hostile = {
        "PATH": "/usr/bin",
        "HOME": "/home/runner",
        "DJANGO_SECRET_KEY": "the-real-production-key",
        "DJANGO_SETTINGS_MODULE": "MrMap.settings_production",
        "MRMAP_PRODUCTION": "True",
        "MRMAP_SECRET_SALT": "pepper",
        "DB_HOST": "db.production.example",
        "DB_PASSWORD": "hunter2",
        "POSTGRES_PASSWORD": "hunter2",
        "PGPASSWORD": "hunter2",
        "LDAP_ADMIN_PASSWORD": "hunter2",
        "AWS_SECRET_ACCESS_KEY": "hunter2",
        "SMTP_PASSWORD": "hunter2",
        "MRMAP_TOKEN": "knox-token",
        "HTTP_PROXY": "http://corp-proxy:3128",
        "HTTPS_PROXY": "http://corp-proxy:3128",
        "SOME_UNRELATED_BUILD_FLAG": "keep-me",
    }
    env = module.scrubbed_environment(hostile)

    check("the caller's secret key never reaches the command",
          env.get("DJANGO_SECRET_KEY") != hostile["DJANGO_SECRET_KEY"]
          and env["DJANGO_SECRET_KEY"] == module.SAFE_ENV["DJANGO_SECRET_KEY"],
          repr(env.get("DJANGO_SECRET_KEY")))
    check("the settings module is the one this script chose",
          env.get("DJANGO_SETTINGS_MODULE") == "MrMap.settings",
          repr(env.get("DJANGO_SETTINGS_MODULE")))
    check("the child is told it is not production",
          env.get("MRMAP_PRODUCTION") == "False")
    leaked = sorted(key for key, value in hostile.items()
                    if key in env and key not in module.SAFE_ENV
                    and (key.upper().startswith(module.SCRUB_PREFIXES)
                         or value in ("hunter2", "the-real-production-key",
                                      "knox-token", "pepper")))
    check("no credential or deployment variable survives the scrub",
          not leaked, ", ".join(leaked))
    check("scrubbing is case-insensitive, so a mixed-case variable is no loophole",
          module.scrubbed_environment(
              {"PATH": "/bin", "Mrmap_Secret": "x"}).get("Mrmap_Secret") is None)
    check("the interpreter can still start",
          env.get("PATH") == "/usr/bin" and env.get("HOME") == "/home/runner")
    check("a variable with no credential in its name is left alone",
          env.get("SOME_UNRELATED_BUILD_FLAG") == "keep-me")
    check("the keep list names what an interpreter actually needs",
          {"PATH", "HOME"}.issubset(module.KEEP))


# --------------------------------------------------------------- the offline gate ---
def test_the_gate_refuses_what_must_not_ship(module) -> None:
    version = module.checkout_version()
    accepted = document(version)
    check("a well-formed document of this checkout passes",
          module.validate_document(accepted, version) == [],
          "; ".join(module.validate_document(accepted, version)))

    cases = [
        ("a non-mapping is not a document",
         ["not", "a", "mapping"], "not an OpenAPI mapping"),
        ("Swagger 2.0 is not what this API is",
         {**accepted, "openapi": "2.0"}, "3.x"),
        ("a document without info describes nothing",
         {key: value for key, value in accepted.items() if key != "info"},
         "info is missing"),
        ("an untitled document is not a reference",
         {**accepted, "info": {"title": "  ", "version": version}},
         "info.title is empty"),
        ("a stale artifact is refused by version",
         document("0.0.9"), "regenerate"),
        ("an empty API is not an API",
         {**accepted, "paths": {}}, "paths is missing or empty"),
        ("a relative path is not a route",
         {**accepted, "paths": {"api/registry/": {"get": {}}}}, "not absolute"),
        ("a committed artifact names no host",
         {**accepted, "servers": [{"url": "https://mrmap.example.com"}]},
         "servers"),
        ("a document with no schema objects is not a reference",
         {key: value for key, value in accepted.items() if key != "components"},
         "components"),
    ]
    for name, subject, expected in cases:
        problems = module.validate_document(subject, version)
        check(f"{name} by the gate",
              any(expected in problem for problem in problems),
              "; ".join(problems) or "accepted")


def test_the_artifact_file_is_gated(module, yaml) -> None:
    version = module.checkout_version()
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)

        _, problems = module.read_artifact(base / "absent.yaml")
        check("a missing artifact is named as missing",
              any("does not exist" in problem for problem in problems),
              "; ".join(problems))

        unmarked = base / "unmarked.yaml"
        unmarked.write_text(yaml.safe_dump(document(version)), encoding="utf-8")
        _, problems = module.read_artifact(unmarked)
        check("a hand-written document is refused for having no generator marker",
              any("generator marker" in problem for problem in problems),
              "; ".join(problems))

        broken = base / "broken.yaml"
        broken.write_text(module.GENERATOR_MARKER + "\nopenapi: [unclosed\n",
                          encoding="utf-8")
        _, problems = module.read_artifact(broken)
        check("unreadable YAML is reported instead of raising",
              any("not valid YAML" in problem for problem in problems),
              "; ".join(problems))

        # The marker is provenance, not a string: a document that merely
        # mentions it - in its description, say - is still not generated.
        buried = base / "buried.yaml"
        buried.write_text("# a document somebody wrote by hand\n"
                          + yaml.safe_dump(document(version))
                          + f"\n{module.GENERATOR_MARKER}\n", encoding="utf-8")
        _, problems = module.read_artifact(buried)
        check("a marker that is not the first line does not legitimise a document",
              any("generator marker" in problem for problem in problems),
              "; ".join(problems))

        binary = base / "binary.yaml"
        binary.write_bytes(module.GENERATOR_MARKER.encode() + b"\n\xfe\xff\x00\n")
        _, problems = module.read_artifact(binary)
        check("a non-UTF-8 artifact is reported, not raised",
              any("UTF-8" in problem for problem in problems),
              "; ".join(problems))

        good = base / "good.yaml"
        good.write_text(module.provenance_header()
                        + yaml.safe_dump(document(version)), encoding="utf-8")
        parsed, problems = module.read_artifact(good)
        check("the committed shape - marker plus a valid mapping - passes",
              problems == [] and isinstance(parsed, dict), "; ".join(problems))

        hostile = base / "hostile.yaml"
        hostile.write_text(
            module.provenance_header()
            + yaml.safe_dump(document(version,
                                      servers=[{"url": "http://internal-host"}])),
            encoding="utf-8")
        for name, path, expected in (
                ("--validate accepts the good artifact", good, 0),
                ("--validate refuses an unmarked artifact", unmarked, 1),
                ("--validate refuses an artifact that embeds a host", hostile, 1)):
            status, _ = quiet(module.main, ["--validate", str(path)])
            check(name, status == expected, f"exit {status}")


def test_writing_and_comparing(module, yaml) -> None:
    """The drift story, with the upstream command replaced by a writer."""
    version = module.checkout_version()
    body = yaml.safe_dump(document(version))

    def command_writes(**changes):
        def write(target: Path) -> None:
            target.write_text(yaml.safe_dump(changes or document(version)),
                              encoding="utf-8")
        return write

    original = module.run_spectacular
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "api" / "openapi.yaml"

            module.run_spectacular = command_writes()
            status, _ = quiet(module.generate, out, False)
            text = out.read_text(encoding="utf-8")
            check("a generation writes the artifact and its provenance header",
                  status == 0 and text.startswith(module.GENERATOR_MARKER)
                  and body.strip() in text)
            status, _ = quiet(module.generate, out, True)
            check("--check passes on the tree the generator just wrote",
                  status == 0, f"exit {status}")

            drifted = out.read_text(encoding="utf-8").replace(
                "openapi: 3.1.0", "openapi: 3.0.3")
            out.write_text(drifted, encoding="utf-8")
            status, _ = quiet(module.generate, out, True)
            check("--check fails once the committed artifact no longer matches",
                  status == 1, f"exit {status}")

            missing = Path(tmp) / "never" / "openapi.yaml"
            status, _ = quiet(module.generate, missing, True)
            check("--check fails when nothing was ever committed",
                  status == 1, f"exit {status}")

            not_text = Path(tmp) / "binary" / "openapi.yaml"
            not_text.parent.mkdir(parents=True)
            not_text.write_bytes(b"\xff\xfe\x00\x01 not text at all")
            status, _ = quiet(module.generate, not_text, True)
            check("--check fails on a committed artifact that is not text",
                  status == 1, f"exit {status}")

            # A document the gate refuses must never reach the tree, not even
            # as the file a reader would then trust.
            rejected = Path(tmp) / "rejected" / "openapi.yaml"
            module.run_spectacular = command_writes(
                **{**document(version), "servers": [{"url": "http://leak"}]})
            status, _ = quiet(module.generate, rejected, False)
            check("a document the gate refuses is not written at all",
                  status == 1 and not rejected.exists(), f"exit {status}")
    finally:
        module.run_spectacular = original


def test_the_artifact_is_deterministic(module) -> None:
    header = module.provenance_header()
    check("the header is stable, so --check is an equality test",
          header == module.provenance_header())
    check("the header is comments only, so the YAML stays valid",
          all(line.startswith("#") for line in header.splitlines()))
    check("the header names the generator a reader can go and read",
          "gen_openapi_reference" in header)
    check("the header carries no timestamp or host that would make --check drift",
          not any(token in header.lower() for token in
                  ("generated at", " utc", "build host", "example.com")))
    settings = SETTINGS.read_text(encoding="utf-8")
    check("what the gate expects of info is what the settings declare",
          "SPECTACULAR_SETTINGS" in settings and "TITLE" in settings)


# ------------------------------------------------- the command, where it can run ---
def test_the_command_writes_what_the_gate_accepts(module) -> None:
    """Real generation, in the environment that has the application.

    Two runs must agree byte for byte and the result must pass the gate; that
    is the whole of "one representative generated result", pinned where it is
    producible instead of asserted where it is not.
    """
    probe = subprocess.run(
        [sys.executable, "-c", "import django, drf_spectacular"],
        cwd=ROOT / "backend", capture_output=True, text=True)
    if probe.returncode != 0:
        reason = (probe.stderr or probe.stdout or "backend not installed").strip()
        print(f"  SKIP  the spectacular command: {reason.splitlines()[-1][:100]}\n"
              "        run this suite inside the backend container to gate real "
              "generation")
        return
    with tempfile.TemporaryDirectory() as tmp:
        first = Path(tmp) / "first.yaml"
        second = Path(tmp) / "second.yaml"
        module.run_spectacular(first)
        module.run_spectacular(second)
        check("one revision yields one document",
              first.read_text(encoding="utf-8") == second.read_text(encoding="utf-8"))
        if module.GENERATOR_MARKER not in first.read_text(encoding="utf-8"):
            first.write_text(module.provenance_header()
                             + first.read_text(encoding="utf-8"), encoding="utf-8")
        parsed, problems = module.read_artifact(first)
        check("the command's output passes the gate",
              problems == [] and isinstance(parsed, dict), "; ".join(problems))


def main() -> int:
    try:
        import yaml
    except ImportError:
        print("SKIP  scripts/gen_openapi_reference.py "
              "(PyYAML is not installed for this interpreter)")
        print("      the scrub and the gate are the checks that need it; install "
              "backend/.requirements/docs.txt to run them")
        return 0
    module = load_generator()
    test_the_environment_is_scrubbed(module)
    test_the_gate_refuses_what_must_not_ship(module)
    test_the_artifact_file_is_gated(module, yaml)
    test_writing_and_comparing(module, yaml)
    test_the_artifact_is_deterministic(module)
    test_the_command_writes_what_the_gate_accepts(module)
    print(f"\n{len(failures)} failed of the checks above" if failures
          else "\nall checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
