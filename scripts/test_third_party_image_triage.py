#!/usr/bin/env python3
"""Offline checks for the third-party Compose image triage ledger (issue #1981).

``docs/source/development/code-quality.rst`` keeps the triage of every external
image of ``docker-compose.yml``: what monitoring run 48522677645 reported for
which assessed digest, and the decision drawn from it. The ledger is what an
operator or a reviewer reads instead of the scanner, so it is held here against
the Compose file it triages, against the evidence fixture of the run it quotes,
and against the enumeration of dispositions it may use:

* every image the production Compose file pulls has exactly one row keyed by its
  service, and no row exists for an image the file no longer pulls, so bumping a
  tag without triaging the bump, and keeping a row past the image it described,
  both fail;
* the ``Repository``, ``Assessed reference`` and ``Reported by`` cells of a row
  equal the record ``scripts/third_party_image_triage_baseline.json`` holds of
  that run - the repository, the tag, the digest the job's ``digests.json``
  reported for the pull, the job and the artifact - and no digest anywhere in the
  table is one the fixture does not carry, which is what stops a plausible-looking
  SHA from reaching a reader as the assessed artifact of a scan;
* the fixture is evidence only: a disposition in it would make the file that is
  supposed to check the ledger into a file the ledger quotes;
* a reference the run did not scan - the pending ``develop`` pin, a newer upstream
  release - is labelled with what it is: it names the date and the place it was
  observed, it is called unscanned and its status is ``unknown``, so a pin one
  PostgreSQL major line up cannot be read as a patch of the assessed image and a
  newer release cannot be read as a fix;
* every row decides with a disposition of the enumeration, and the cardinal a row
  counts to is the cardinal the summary paragraph counts to.

What no check may do is let the ledger overstate itself: a row is evidence about a
reported finding and a release, never a statement that an image is clean, and the
counts are scanner findings, which GitHub may group, so they are never counted as
CVEs.

Run from the repository root: `python3 scripts/test_third_party_image_triage.py`.
Exit 0 when every check passes, 1 with the failed ones listed.
"""

import json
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
BASELINE = ROOT / "scripts" / "third_party_image_triage_baseline.json"

RUN = "48522677645"
SECTION = "Third-party Compose image triage"
KEY_COLUMN = "Service"
COLUMNS = ["Repository",
           "Assessed reference (the scanned artifact)",
           "Reported by",
           "Pending release (``develop``)",
           "Decision and basis"]
REPOSITORY, ASSESSED, REPORTED, PENDING, DECISION = COLUMNS
DISPOSITIONS = {"fixed", "not-affected", "unfixed", "unknown"}
PIN_KINDS = {"major", "minor", "patch", "variant", "same"}
# "same" is what develop pins the assessed tag unchanged: the pending column of
# such a row is empty, so only the kinds of a real change are named otherwise
EVIDENCE_KEYS = ("repository", "assessed_tag", "assessed_digest", "job_id",
                 "artifact_id", "reported_findings", "develop_tag")
CARDINALS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six",
             7: "seven", 8: "eight", 9: "nine", 10: "ten", 11: "eleven",
             12: "twelve"}

CLEAN_CLAIMS = ("clean", "no vulnerabilities", "no known vulnerabilit",
                "fully patched", "all cves", "free of vulnerabilit")
DATE = r"20\d\d-\d\d-\d\d"
SOURCES = ("docker hub", "registry", "upstream", "searched", "github")
UNSCANNED = ("unscanned", "not been scanned", "unknown")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

# a release or a link the ledger names is evidence, so it is declared in the fixture
VERSION = re.compile(r"(?<![\w.+-])(?:[a-z]+)?v?\d[\w.+-]*")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
URL = re.compile(r"https?://[^\s>`]+")
OBSERVATIONS = ("tag_list_observation", "dependency_observations")
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
NOT_PUBLISHED = re.compile(r"not published|named no|named nothing|neither"
                           r"|no further|is absent|are absent|goes no further")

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


def plain(text):
    """Cells as prose: markup out, whitespace collapsed."""
    return re.sub(r"\s+", " ", text.replace("`", "")).strip()


def external_images(text):
    """`{service: (repository, tag or digest)}` for the services pulling an image.

    Read line by line on the committed shape of the file - two-space service keys,
    four-space properties - and raising rather than guessing, so a restructuring of
    the file stops this suite instead of silently shrinking what it compares.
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
                    images[service] = tuple(ref.rsplit(":", 1))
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


def baseline(text):
    """The evidence fixture, or an exit: without it the ledger is unchecked."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise SystemExit(f"{BASELINE}: {error}; the ledger cannot be checked "
                         "against evidence it cannot read")
    if data.get("evidence", {}).get("monitoring_run_id") != RUN:
        raise SystemExit(f"{BASELINE}: does not record run {RUN}")
    run_date = data.get("evidence", {}).get("run_date", "")
    if not ISO_DATE.fullmatch(run_date):
        raise SystemExit(f"{BASELINE}: evidence.run_date {run_date!r} is not a date; "
                         "the pull the assessed digests come from has to be dated")
    images = {}
    for entry in data.get("images", []):
        missing = [key for key in EVIDENCE_KEYS if not entry.get(key)]
        if missing:
            raise SystemExit(f"{BASELINE}: entry {entry.get('service')!r} has no "
                             f"{missing}; every record needs the run's evidence")
        if not DIGEST.fullmatch(entry["assessed_digest"]):
            raise SystemExit(f"{BASELINE}: {entry['service']}: assessed_digest "
                             f"{entry['assessed_digest']!r} is not a sha256 digest")
        if entry.get("develop_pin_kind") not in PIN_KINDS | {None}:
            raise SystemExit(f"{BASELINE}: {entry['service']}: unknown "
                             f"develop_pin_kind {entry['develop_pin_kind']!r}")
        source = entry.get("digest_source", "")
        if entry["job_id"] not in source:
            raise SystemExit(f"{BASELINE}: {entry['service']}: digest_source "
                             f"{source!r} does not name job {entry['job_id']}, so "
                             "nothing ties the assessed digest to a scan")
        if "digests.json" in source and entry["artifact_id"] not in source:
            raise SystemExit(f"{BASELINE}: {entry['service']}: digest_source "
                             f"claims digests.json but names no artifact of the job")
        if "digests.json" not in source and (entry["assessed_tag"] not in source
                                             or run_date not in source):
            raise SystemExit(f"{BASELINE}: {entry['service']}: a digest read off "
                             "the registry has to name the tag it read and the "
                             "day of the pull it stands for")
        images[entry["service"]] = entry
    go = data.get("go_toolchain", {})
    records = {key: record for key, record in go.items() if key.startswith("gosu_")}
    for key, record in records.items():
        broken = [field for field, pattern in (("sha256", re.compile(r"[0-9a-f]{64}")),
                                               ("go_version", VERSION),
                                               ("verified_on", ISO_DATE))
                  if not pattern.fullmatch(str(record.get(field, "")))]
        if broken:
            raise SystemExit(f"{BASELINE}: go_toolchain.{key} has no valid {broken}; "
                             "a toolchain the rows reason from needs its own proof")
    return data, images


def comment_above(text, needle):
    """The comment block directly above the line containing `needle`."""
    lines = text.splitlines()
    try:
        at = next(i for i, line in enumerate(lines) if needle in line)
    except StopIteration:
        return None
    block = []
    while at and lines[at - 1].lstrip().startswith("#"):
        at -= 1
        block.append(lines[at].lstrip().lstrip("#").strip())
    return "\n".join(reversed(block))


def mentioned(text, token):
    """Whether a tag or version appears as a whole token, not inside another."""
    return re.search(rf"(?<![\w.+-]){re.escape(token)}(?![\w.+-])", text) is not None


def releases(cell):
    """The version-like literals a cell quotes, a toolchain prefix included."""
    found = set()
    for token in re.findall(r"``([^`]+)``", cell):
        token = token.strip()
        if (VERSION.fullmatch(token) and not token.isdigit()
                and not ISO_DATE.fullmatch(token)):
            found.add(token)
    return found


def status_of(cell):
    match = re.match(r"Status: ``([a-z-]+)``", cell.strip())
    return match.group(1) if match else None


def main():
    print("third-party Compose image triage holds against the run's evidence")
    compose = read(COMPOSE)
    ledger = read(LEDGER)
    workflow = read(WORKFLOW)
    fixture, evidence = baseline(read(BASELINE))
    images = external_images(compose)

    check("the ledger quotes the monitoring run it was triaged from",
          RUN in ledger, f"run {RUN} is not named")
    check("the rows cite the artifact naming the scanner publishes",
          'category: ("stable-compose-" + .key)' in workflow
          and "name: trivy-${{ matrix.category }}" in workflow,
          "the workflow no longer publishes trivy-stable-compose-<service>")
    check("the digest the rows quote is the one the scanner records",
          "docker image inspect --format '{{json .RepoDigests}}' "
          '"$TARGET" > "$scan/digests.json"' in workflow
          and 'name: trivy-${{ matrix.category }}' in workflow,
          "the job no longer retains digests.json of the pull it scanned")
    check("the ledger is a subsection of the quality page",
          f"{SECTION}\n~" in ledger.replace("\r\n", "\n"),
          "the section title or its underline is missing")
    check("the ledger names the fixture it is checked against",
          BASELINE.name in ledger,
          "a reader has no way to tell checked prose from unchecked prose")
    check("the ledger records no re-read of a mutable tag",
          re.search(r"resolved " + DATE, ledger) is None,
          "a tag head resolved today is not the artifact a scan reported on")
    check("the ledger does not vouch for the compatibility of an unscanned pin",
          "newest compatible" not in ledger.lower(),
          "no tag list shows what is compatible with a PostgreSQL deployment")

    header, rows = ledger_rows(ledger)
    check("the ledger keys its rows by the Compose service",
          header[0] == KEY_COLUMN and header[1:] == COLUMNS, str(header))
    check("the Compose file pulls at least one external image", bool(images),
          "the reader found no pinned image; the suite would pass on nothing")
    check("every pulled image of the production file is triaged",
          set(images) - set(rows) == set(),
          f"missing rows for {sorted(set(images) - set(rows))}")
    check("every triaged row is an image the production file pulls",
          set(rows) - set(images) == set(),
          f"rows without an image: {sorted(set(rows) - set(images))} "
          "(first-party services belong to the release suites)")
    check("the ledger states the count of external services it triages",
          f"{CARDINALS.get(len(images))} external" in plain(ledger),
          f"{len(images)} images are pinned; the prose names another count")

    check("the fixture records exactly the images the Compose file pulls",
          set(evidence) == set(images),
          f"fixture only {sorted(set(evidence) - set(images))}, "
          f"Compose only {sorted(set(images) - set(evidence))}")
    check("the fixture decides nothing",
          not [key for entry in evidence.values() for key in entry
               if re.search(r"disposition|decision|verdict", key)],
          "the evidence file carries a decision, so it is no longer what the "
          "ledger is checked against")

    statuses = {}
    for service, entry in sorted(evidence.items()):
        row = rows.get(service)
        if row is None:
            continue
        where = f"[{service}]"
        repository = entry["repository"]
        assessed_tag = entry["assessed_tag"]
        pending_tag = entry["develop_tag"]
        cells = dict(zip(COLUMNS, row[1:]))
        assessed_cell = plain(cells[ASSESSED])
        reported_cell = plain(cells[REPORTED])
        pending_cell = plain(cells[PENDING])
        decision_cell = plain(cells[DECISION])
        row_text = plain(" ".join(row))
        statuses[service] = status_of(cells[DECISION]) or "?"

        check(f"{where} the row names the repository of the image",
              plain(cells[REPOSITORY]) == repository,
              f"{plain(cells[REPOSITORY])!r} != {repository!r}")
        check(f"{where} the assessed reference is the run's tag and digest",
              assessed_cell == f"{repository}:{assessed_tag}"
                               f"@{entry['assessed_digest']}",
              f"{assessed_cell} != the fixture's record of the pull")
        check(f"{where} the findings name the artifact and job of the run",
              all(token in reported_cell for token in
                  (entry["artifact_id"], entry["job_id"], RUN))
              and entry["reported_findings"] in reported_cell, reported_cell)
        check(f"{where} counts are findings and never CVEs",
              "finding" in reported_cell.lower()
              and "cve" not in reported_cell.lower(), reported_cell)
        check(f"{where} the row decides with a disposition of the enumeration",
              statuses[service] in DISPOSITIONS, cells[DECISION][:60])
        check(f"{where} the pin of the branch the ledger calls develop is the "
              "fixture's record of it", images[service][1] == pending_tag,
              f"Compose pins {images[service][1]}, the fixture records "
              f"{pending_tag}; a bump without a triage is what this checks for")
        if pending_tag != assessed_tag:
            check(f"{where} the pending pin is named and called unscanned",
                  pending_tag in pending_cell and "unscanned" in pending_cell,
                  pending_cell)
            check(f"{where} an unscanned pin has a status of unknown",
                  "unknown" in pending_cell, pending_cell)
            check(f"{where} the change of the pin is classified",
                  entry.get("develop_pin_kind") in PIN_KINDS - {"same"},
                  f"develop_pin_kind {entry.get('develop_pin_kind')!r} does not "
                  "say what kind of change the pending pin is")
            check(f"{where} a major version line is not readable as a patch of "
                  "the assessed deployment",
                  entry.get("develop_pin_kind") != "major"
                  or (re.search(r"(?:supports no|does not support) an? in-place "
                                r"major upgrade", row_text) is not None
                      and "operator" in decision_cell.lower()),
                  "a different major version line has to say that it upgrades "
                  "nothing in place and that accepting it is an operator decision")
        else:
            check(f"{where} an unchanged pin is not presented as pending",
                  pending_cell in {"—", "-"}, pending_cell)
        if statuses[service] in {"unfixed", "unknown"}:
            check(f"{where} an open disposition names the evidence that ends it",
                  "next scheduled" in decision_cell.lower(),
                  "an open disposition without a next action is a silent waiver")
            check(f"{where} an open disposition says what was looked for upstream",
                  any(word in decision_cell.lower() for word in
                      ("upstream", "vendor", "gosu", "no published")),
                  decision_cell[:80])
        check(f"{where} what was reported for this image is not claimed of another",
              statuses[service] != "not-affected"
              or "no high or critical" in reported_cell.lower(), reported_cell)
        for claim in CLEAN_CLAIMS:
            check(f"{where} the row does not claim an image is {claim}",
                  claim not in row_text.lower(), f"found {claim!r}")
        check(f"{where} a candidate of the same release line is called unscanned",
              all("unscanned" in row_text.lower() and re.search(DATE, row_text)
                  for _ in re.findall(r"[Cc]andidate", row_text))
              or (re.search(DATE, row_text) is not None
                  and any(word in row_text.lower() for word in UNSCANNED)),
              "a newer release is quotable only as an unscanned observation")

        named = {assessed_tag, pending_tag}
        for name in OBSERVATIONS:
            observation = entry.get(name)
            if not observation:
                continue
            facts = [value for value in observation.values()
                     if isinstance(value, list)]
            check(f"{where} the {name} says what was read, where and when",
                  bool(ISO_DATE.fullmatch(observation.get("observed_on", "")))
                  and bool(observation.get("source") or observation.get("note"))
                  and (name == "dependency_observations" or any(facts)),
                  str(observation))
            tokens = {token for fact in facts for token in fact} | set(
                VERSION.findall(observation.get("note", "")))
            check(f"{where} the {name} records tags and versions only",
                  all(VERSION.fullmatch(token) or TAG.fullmatch(token)
                      for token in tokens), sorted(tokens))
            quoted = {token for token in tokens if mentioned(row_text, token)}
            check(f"{where} the {name} is evidence the row uses",
                  bool(quoted),
                  f"{BASELINE.name} observed {sorted(tokens)} for {repository} and "
                  "the row quotes none of it; unused evidence is not evidence")
            if not quoted:
                continue
            check(f"{where} the row dates the {name} it quotes",
                  observation["observed_on"] in row_text,
                  f"the row quotes {sorted(quoted)} without the date "
                  f"{observation['observed_on']} {BASELINE.name} records for them")
            absent = {token for key, value in observation.items()
                      if isinstance(value, list) and "not_published" in key
                      for token in value}
            sentences = re.split(r"(?<=[.!?]) ", row_text)
            for token in sorted(quoted & absent):
                about = [sentence for sentence in sentences
                         if mentioned(sentence, token)]
                check(f"{where} the unpublished tag {token} is quoted as absent",
                      bool(about) and all(NOT_PUBLISHED.search(sentence)
                                          for sentence in about),
                      f"{token} is recorded as unpublished; every sentence that "
                      "names it has to say that the registry does not")
            named |= tokens

        quoted_releases = releases(cells[PENDING]) | releases(cells[DECISION])
        check(f"{where} every release of the row is a pin or a recorded observation",
              quoted_releases <= named,
              f"the row quotes {sorted(quoted_releases - named)} of {repository}, "
              f"which {BASELINE.name} records no observation for; a release no "
              "scan and no tag list backs cannot reach the ledger")
        quoted_links = sorted(set(URL.findall(" ".join(row))))
        check(f"{where} every link of the row is declared evidence of it",
              quoted_links == sorted(entry.get("evidence_links", [])),
              f"the row quotes {quoted_links}, the fixture declares "
              f"{sorted(entry.get('evidence_links', []))}")
        republished = entry.get("mutable_tag_republished_on")
        if republished:
            check(f"{where} the mutable tag is dated as the fixture dates it",
                  republished in row_text and "re-published" in row_text,
                  f"a mutable tag is quotable only with the date {BASELINE.name} "
                  f"records for it ({republished})")

        for quoted_repo, quoted_tag in re.findall(
                r"(?<![\w./-])((?:[a-z0-9][\w.-]*/)+[\w][\w.-]*):"
                r"([A-Za-z0-9][A-Za-z0-9._+-]*)", row_text):
            sourced = quoted_repo == repository and quoted_tag in (
                assessed_tag, pending_tag)
            check(f"{where} the reference {quoted_repo}:{quoted_tag} is sourced",
                  sourced or (re.search(DATE, row_text) is not None
                              and any(word in row_text.lower() for word in SOURCES)
                              and any(word in row_text.lower() for word in UNSCANNED)),
                  "an image the run did not scan is only quotable as a dated, "
                  "sited observation of an unscanned reference")

    table = " ".join(" ".join(cells) for cells in rows.values())
    quoted = set(DIGEST.findall(table))
    recorded = {entry["assessed_digest"] for entry in evidence.values()}
    check("every digest of the table is a digest the run recorded",
          quoted <= recorded, f"the table quotes {sorted(quoted - recorded)}")
    check("every digest the run recorded is in the table",
          recorded <= quoted, f"the table omits {sorted(recorded - quoted)}")

    # the gosu rows reason about a Go toolchain, and the only proof of which one
    # it is are the buildinfo records of the published binaries
    proven = {str(record["go_version"]).removeprefix("go")
              for key, record in fixture.get("go_toolchain", {}).items()
              if key.startswith("gosu_")}
    quoted_go = {match for row in rows.values()
                 for match in re.findall(r"(?<![\w.+-])go(\d[\w.+-]*)",
                                         plain(" ".join(row)))}
    check("the Go toolchain of the rows is the one the binaries carry",
          quoted_go <= proven,
          f"the rows quote go{sorted(quoted_go - proven)}, which no gosu binary "
          "record of the fixture carries")
    check("every Go toolchain the binaries carry is quoted by a row",
          proven <= quoted_go,
          f"go{sorted(proven - quoted_go)} is evidence the ledger no longer uses")

    for disposition in ("not-affected", "unfixed", "unknown"):
        count = sum(1 for status in statuses.values() if status == disposition)
        word = CARDINALS.get(count)
        if disposition == "not-affected":
            pattern = f"{word} of the {CARDINALS.get(len(images))} services " \
                      "were reported without"
            check(f"the summary counts {count} {disposition} rows",
                  pattern in plain(ledger).lower(),
                  f"{pattern!r} is not what the ledger says")
        else:
            check(f"the summary counts {count} {disposition} rows",
                  f"{word} {disposition}" in plain(ledger).lower()
                  and f"{count} {disposition}" not in plain(ledger).lower(),
                  f"the prose does not count {disposition} rows as {word}")
    check("no row of the summary is marked fixed",
          "fixed" not in statuses.values(),
          "a row of a run that reported findings and moved no version is not fixed")

    comment = comment_above(compose, "image: postgis/")
    check("the Compose file points at the ledger",
          LEDGER.name in compose and SECTION in compose,
          "a triage nobody can find from the pin is not a decision")
    check("the postgis comment does not vouch for a pin no scan saw",
          comment is not None and "major" in comment.lower()
          and "unknown" in comment.lower()
          and ("unscanned" in comment.lower() or "no scan" in comment.lower()),
          (comment or "")[:120])
    check("the postgis comment does not call its pin a fix",
          comment is not None and "newest compatible" not in comment.lower()
          and "fixed" not in comment.lower(), (comment or "")[:120])

    print(f"\n{len(FAILURES)} failed of the checks above" if FAILURES
          else "\nall checks passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
