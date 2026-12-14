#!/usr/bin/env python3
"""Offline checks for the third-party Compose image triage ledger (issue #1981).

``docs/source/development/code-quality.rst`` keeps the triage of every external
image of ``docker-compose.yml``: what monitoring run 48522677645 reported for
which assessed digest, and the decision drawn from it. The ledger is the place
an operator or a reviewer reads instead of the scanner, so it is held here
against the two things it must never drift from - the Compose file it triages
and the enumeration of dispositions it may use:

* every image the production Compose file pulls has exactly one row, that row
  names the image repository as its assessed reference and names the pin the
  Compose file runs today, so bumping a tag without triaging the bump fails;
* every row carries the digest it was assessed at, the artifact its findings
  were read from, a disposition of the enumeration, and - for ``unfixed`` and
  ``unknown`` - the upstream tracking and the next action which decides it.

Both directions of the first rule matter: a new external image without a row is
an untriaged image, and a row for an image the file no longer pulls is evidence
kept past the thing it described. First-party services belong to the release
suites, not here, so a row for a service which builds instead of pulls is a
finding in this suite too.

What no check may do is let the ledger overstate itself. A row is evidence
about a reported finding and a release, never a statement that an image is
clean; counts are scanner findings, which GitHub may group, and are therefore
never counted as CVEs.

Run from the repository root: `python3 scripts/test_third_party_image_triage.py`.
Exit 0 when every check passes, 1 with the failed ones listed.
"""

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_low_memory_deployment import list_table_rows  # noqa: E402  (same directory, stdlib only)

ROOT = HERE.parent
COMPOSE = ROOT / "docker-compose.yml"
LEDGER = ROOT / "docs" / "source" / "development" / "code-quality.rst"
WORKFLOW = ROOT / ".github" / "workflows" / "vulnerability-monitoring.yml"

RUN = "48522677645"
SECTION = "Third-party Compose image triage"
KEY_COLUMN = "Service"
COLUMNS = ["Assessed reference", "Reported by the triaged run", "Disposition",
           "Evidence and next action"]
DISPOSITIONS = {"fixed", "not-affected", "unfixed", "unknown"}
CARDINALS = {4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine",
             10: "ten", 11: "eleven", 12: "twelve"}

CLEAN_CLAIMS = ("clean", "no vulnerabilities", "no known vulnerabilit",
                "fully patched", "all cves", "free of vulnerabilit")

FAILURES = []


def check(name, condition, detail=""):
    if not condition:
        print(f"FAIL  {name}" + (f"  - {detail}" if detail else ""))
        FAILURES.append(name)
        return False
    print(f"  ok  {name}")
    return True


def read(path):
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise SystemExit(f"{path} is empty; refusing to pass on nothing")
    return text


def external_images(text):
    """`{service: (repository, tag)}` for the services which pull an image.

    Read line by line on the committed shape of the file - two-space service
    keys, four-space properties - and raising rather than guessing, so a
    restructuring of the file stops this suite instead of silently shrinking
    what it compares.
    """
    images, section, service = {}, None, None
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            section, service = line.rstrip(":"), None
            continue
        if section != "services":
            continue
        if indent == 2 and line.endswith(":"):
            service = line.strip()[:-1]
            continue
        if indent == 4 and service:
            stripped = line.strip()
            if stripped.startswith("image:"):
                ref = stripped[len("image:"):].strip().strip("\"'")
                if "@sha256:" in ref:
                    repository, digest = ref.split("@", 1)
                    images[service] = (repository, digest)
                elif ":" in ref.split("/")[-1]:
                    repository, tag = ref.rsplit(":", 1)
                    images[service] = (repository, tag)
                else:
                    raise SystemExit(
                        f"{COMPOSE}:{lineno}: image {ref!r} of service {service!r} "
                        "carries no tag or digest to triage")
            elif stripped.startswith("build:"):
                images.pop(service, None)
    return images


def ledger_rows(text):
    rows, err = list_table_rows(text, KEY_COLUMN, COLUMNS)
    if rows is None:
        raise SystemExit(f"{LEDGER}: {err}; the ledger must exist to be checked")
    header, body = rows[0], rows[1:]
    for cells in body:
        if len(cells) != len(COLUMNS) + 1:
            raise SystemExit(f"{LEDGER}: row {cells[0]!r} has {len(cells)} cells, "
                             f"expected {len(COLUMNS) + 1}")
    return header, {cells[0].strip().strip("`"): cells for cells in body}


def cell(row, column):
    return row[COLUMNS.index(column) + 1].strip()


def main():
    print("third-party Compose image triage holds against the Compose file")
    compose = read(COMPOSE)
    ledger = read(LEDGER)
    workflow = read(WORKFLOW)
    images = external_images(compose)

    check("the ledger quotes the monitoring run it was triaged from",
          RUN in ledger, f"run {RUN} is not named")
    check("the artifact naming the rows cite is the one the scanner publishes",
          'category: ("stable-compose-" + .key)' in workflow
          and "name: trivy-${{ matrix.category }}" in workflow,
          "the workflow no longer publishes trivy-stable-compose-<service>")
    check("the ledger is a subsection of the quality page",
          f"{SECTION}\n~" in ledger.replace("\r\n", "\n"),
          "the section title or its underline is missing")

    header, rows = ledger_rows(ledger)
    check("the ledger keys its rows by the Compose service",
          header[0] == KEY_COLUMN and header[1:] == COLUMNS, str(header))
    check("the Compose file pulls at least one external image", bool(images),
          "the reader found no pinned image; the suite would pass on nothing")
    check("every pulled image of the production file is triaged",
          set(images) - set(rows) == set(), f"missing rows for {sorted(set(images) - set(rows))}")
    check("every triaged row is an image the production file pulls",
          set(rows) - set(images) == set(),
          f"rows without an image: {sorted(set(rows) - set(images))} "
          "(first-party services belong to the release suites)")
    check("the ledger states the count of external services it triages",
          f"{CARDINALS.get(len(images))} external" in ledger.replace("\r\n", "\n"),
          f"{len(images)} images are pinned; the prose names another count")

    for service, (repository, tag) in sorted(images.items()):
        row = rows.get(service)
        if row is None:
            continue
        where = f"[{service}]"
        assessed, reported, disposition, evidence = (cell(row, c) for c in COLUMNS)
        plain = re.sub(r"\s+", " ", " ".join(row).replace("`", ""))

        check(f"{where} the assessed reference is the triaged image",
              re.search(rf"{re.escape(repository)}:[0-9A-Za-z][A-Za-z0-9._+-]*", assessed) is not None,
              f"no {repository}:<tag> in {assessed[:80]!r}")
        check(f"{where} the pin the Compose file runs today is in the row",
              f"{repository}:{tag}" in plain,
              f"{repository}:{tag} appears nowhere in the row; a bump without a "
              "triage is exactly what this check exists for")
        check(f"{where} the assessed digest of that run is recorded",
              re.search(r"assessed digest sha256:[0-9a-f]{64}", plain) is not None,
              "the scanner assessed a tag; only the digest says what was scanned")
        check(f"{where} the digest records when it was resolved",
              re.search(r"resolved \d{4}-\d{2}-\d{2}", assessed) is not None,
              "registry tags are mutable, so an undated digest cannot be re-read")
        check(f"{where} the findings name the artifact they were read from",
              f"trivy-stable-compose-{service}" in reported
              and re.search(r"\(\d{6,}\)", reported) is not None,
              reported[:80])
        check(f"{where} counts are findings and never CVEs",
              "finding" in reported.lower() and "cve" not in reported.lower(),
              reported[:80])
        check(f"{where} the disposition is one of the enumeration",
              disposition.strip("`") in DISPOSITIONS, disposition)
        reported_severity = re.search(r"\d+\s+(?:HIGH|CRITICAL)", reported)
        if disposition.strip("`") == "not-affected":
            check(f"{where} not-affected rests on an empty report",
                  reported_severity is None and "no HIGH or CRITICAL" in reported,
                  reported[:80])
        else:
            check(f"{where} a remediated or open finding is quoted",
                  reported_severity is not None, reported[:80])
        if disposition.strip("`") in {"unfixed", "unknown"}:
            lowered = evidence.lower()
            check(f"{where} the open disposition tracks the vendor",
                  "upstream" in lowered, "what upstream release was looked for")
            check(f"{where} the open disposition names the next action",
                  any(word in lowered for word in
                      ("re-scan", "scheduled scan", "renovate", "decision")),
                  "an open disposition without a next action is a silent waiver")
        for claim in CLEAN_CLAIMS:
            check(f"{where} the row does not claim an image is {claim}",
                  claim not in plain.lower(), f"found {claim!r}")

    check("the Compose file points at the ledger",
          LEDGER.name in compose and SECTION in compose,
          "a triage nobody can find from the pin is not a decision")

    print(f"\n{len(FAILURES)} failed of the checks above" if FAILURES
          else "\nall checks passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
