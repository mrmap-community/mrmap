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
* the one image the file builds instead of pulls is held to its build inputs,
  because no registry can check an artifact that exists only on the deployment
  host: the tag of its base is the tag the service names for the built image, the
  tag the fixture records for ``develop``, the comment of the service and the major
  of the volume it mounts, and its gosu comes from the builder digest, source
  commit and Go floor the fixture records - a bot that never sees the built tag and
  a comment that only says a bot exists cannot keep those together;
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
from fnmatch import fnmatch
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_low_memory_deployment import list_table_rows  # noqa: E402  (same directory, stdlib only)

ROOT = HERE.parent
COMPOSE = ROOT / "docker-compose.yml"
LEDGER = ROOT / "docs" / "source" / "development" / "code-quality.rst"
WORKFLOW = ROOT / ".github" / "workflows" / "vulnerability-monitoring.yml"
BASELINE = ROOT / "scripts" / "third_party_image_triage_baseline.json"
RENOVATE = ROOT / ".github" / "renovate.json"
# the derivative the postgis service builds instead of pulling, and the Go
# builder its gosu comes from
DOCKERFILE = ROOT / "docker" / "postgis" / "Dockerfile"
BUILDER = re.compile(r"(?m)^FROM\s+(?P<reference>[^\s@]+)@(?P<digest>sha256:"
                     r"[0-9a-f]{64})\s+AS\s+gosu-builder\s*$")
BASE = re.compile(r"(?m)^FROM\s+(?:[^\s/]*/)?postgis/postgis:"
                  r"(?P<tag>[A-Za-z0-9][A-Za-z0-9._+-]*)"
                  r"(?:@sha256:[0-9a-f]{64})?\s*$")
VOLUME = re.compile(r"source: db-data-(?P<major>\d+)\b")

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
# what the derivative builds FROM, and what its build fetches over the network:
# a name is only a pin if the fixture carries the identity behind the name
GOSU_COMMIT = re.compile(r"(?m)^ARG\s+GOSU_COMMIT=(?P<commit>[0-9a-f]{40})\s*$")
GOSU_VERSION = re.compile(r"(?m)^ARG\s+GOSU_VERSION=(?P<version>[0-9][0-9.]*)\s*$")
GO_FLOOR = re.compile(r"(?m)^ARG\s+GO_FIXED_IN=(?P<version>\d+\.\d+\.\d+)\s*$")
# an instruction of the build, not a sentence about it: the comment above the
# builder stage also names this setting
GOTOOLCHAIN = re.compile(r"(?m)^ENV\s+[^\n]*GOTOOLCHAIN=local\b")
ISSUE = re.compile(r"github\.com/mrmap-community/mrmap/issues/\d+")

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


def _no_duplicate_keys(pairs):
    """Reject a fixture that records a key twice: json keeps only the last value,
    so the record an author intended to write would be checked by nobody."""
    keys = [key for key, _ in pairs]
    again = sorted({key for key in keys if keys.count(key) > 1})
    if again:
        raise SystemExit(f"{BASELINE}: {again} is recorded twice, so only one of "
                         "those records is ever read")
    return dict(pairs)


def baseline(text):
    """The evidence fixture, or an exit: without it the ledger is unchecked."""
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys)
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
        wrapper = entry.get("wrapper_tag")
        if wrapper is not None:
            if not TAG.fullmatch(str(wrapper)):
                raise SystemExit(f"{BASELINE}: {entry['service']}: wrapper_tag "
                                 f"{wrapper!r} is not a tag; it is read verbatim "
                                 "against the Compose line, so nothing derives it")
            if wrapper.split("-")[0] != entry["develop_tag"].split("-")[0]:
                raise SystemExit(f"{BASELINE}: {entry['service']}: wrapper_tag "
                                 f"{wrapper!r} is a build of another upstream "
                                 f"version than {entry['develop_tag']}, which is "
                                 "the pin the row of this service speaks of")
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
    # the derivative build of the postgis Dockerfile is checked against these two
    # records, so each of them has to carry its identity in the form the file
    # writes and say where it was read
    for key, forms, prose in (
            ("source_build",
             (("gosu_version", re.compile(r"\d[\d.]*")),
              ("commit", re.compile(r"[0-9a-f]{40}")),
              ("module_version", re.compile(r"v\d[\w.+-]*")),
              ("module_hash", re.compile(r"h1:[A-Za-z0-9+/=]+")),
              ("go_floor", re.compile(r"\d+\.\d+\.\d+")),
              ("verified_on", ISO_DATE)),
             ("commit_source", "module_hash_source", "go_floor_source")),
            ("go_base_image",
             (("reference", re.compile(r"\S+:\S+")),
              ("digest", re.compile(r"sha256:[0-9a-f]{64}")),
              ("verified_on", ISO_DATE)),
             ("digest_source",))):
        record = go.get(key)
        broken = [field for field, form in forms
                  if not isinstance(record, dict)
                  or not form.fullmatch(str(record.get(field, "")))]
        broken += [field for field in prose if not str((record or {}).get(field)).strip()]
        if broken:
            raise SystemExit(f"{BASELINE}: go_toolchain.{key} has no valid {broken}; "
                             "the Dockerfile pins its gosu build to these values, so "
                             "a value without its record is a value nothing checks")
    return data, images


def rejected(text, broken):
    """Whether `baseline` refuses a fixture that no longer holds what it promises.

    The drill's anchor has to be there, or nothing was tested.
    """
    if broken == text:
        return False
    try:
        baseline(broken)
    except SystemExit:
        return True
    return False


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


def records_pending_decision(row):
    """Whether a row names the operator decision a new major version needs.

    A row that accepts a base of another major than the data volume of its
    service has to say the decision is pending and name the issue tracking it;
    a comment about upgrades is not that statement.
    """
    return bool(re.search(r"Decision pending", row)) and bool(ISSUE.search(row))


def fetches_pinned_source(dockerfile, commit):
    """Whether the build fetches the recorded commit, not a mutable name."""
    return bool(commit) and (f"@${{GOSU_COMMIT}}" in dockerfile
                            or f"@{commit}" in dockerfile)


def pin_state(compose, dockerfile):
    """The places the tag of the derivative's base and the major of its volume
    are named: the base line and builder of the Dockerfile, the tag, the comment
    and the volume of the Compose service."""
    return (BASE.search(dockerfile), BUILDER.search(dockerfile),
            re.search(r"(?m)^\s+image: mrmap-postgis:"
                      r"(?P<tag>[A-Za-z0-9](?:[A-Za-z0-9._+-]*[A-Za-z0-9])?)\s*$",
                      compose),
            re.search(r"Built FROM the upstream image: postgis/postgis:"
                      r"(?P<tag>[A-Za-z0-9](?:[A-Za-z0-9._+-]*[A-Za-z0-9])?)",
                      compose),
            VOLUME.search(compose))


def pin_and_record(entry, compose_tag):
    """The two sides of the pin comparison of one service.

    The Compose line of a wrapper build names the locally built image, whose tag is
    the upstream tag with a ``-w<N>`` suffix (``mrmap-pgadmin:9.20-w2`` is built
    FROM ``dpage/pgadmin4:9.20``), so the suffix is stripped and the upstream tag
    the fixture records is compared. A wrapper whose tag dropped part of the
    upstream tag (``mrmap-docker-api`` is built FROM ``haproxy:3.5-alpine`` and
    pins ``3.5-w1``) records its Compose tag verbatim in ``wrapper_tag``, since no
    rule derives it; the tag itself is what the wrapper suite holds in lockstep
    with the build's FROM line.
    """
    recorded = entry.get("wrapper_tag")
    if recorded:
        return compose_tag, recorded
    return re.sub(r"-w\d+$", "", compose_tag), entry["develop_tag"]


def bot_reaches(rule):
    """Whether a rule of the two container managers covers the files whose tags
    the postgis comment talks about. Computed as a glob, which is how a rule names
    files; a rule that names no file covers everything and so covers these too."""
    names = rule.get("matchFileNames")
    if not names:
        return True
    return any(fnmatch(name, pattern) for pattern in names
               for name in ("docker/postgis/Dockerfile", "docker-compose.yml"))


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
        # The Compose line pins the locally built wrapper image, whose tag is the
        # scanned upstream tag plus a wrapper suffix (mrmap-pgadmin:9.20-w2 is
        # built FROM dpage/pgadmin4:9.20).  The ledger and the fixture speak about
        # the upstream reference, so the wrapper suffix is stripped before the
        # comparison, except for a wrapper whose tag dropped part of the upstream
        # tag and records its tag verbatim.  Drift of the wrapper's own FROM line
        # is the wrapper suites' boundary, and a planted drift of the Compose pin
        # still goes red.
        pinned, recorded = pin_and_record(entry, images[service][1])
        check(f"{where} the pin of the branch the ledger calls develop is the "
              "fixture's record of it", pinned == recorded,
              f"Compose pins {images[service][1]}, the fixture records "
              f"{recorded}; a bump without a triage is what this checks for")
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

    # The postgis service is the one image of the file that is built rather than
    # pulled, so two facts about it are data-integrity and dependency facts, not
    # prose: the tag of its base is one value named in several places, and that
    # tag belongs to the major version of the volume the service mounts, because
    # PostgreSQL cannot upgrade a cluster in place across a major. Neither a bot
    # that cannot know a locally built tag nor a comment can be trusted to keep
    # these together, so the fixture decides them.
    dockerfile = read(DOCKERFILE)
    base, builder, image, stated, volume = pin_state(compose, dockerfile)
    derivative = evidence.get("postgis", {})
    pin = derivative.get("develop_tag", "")
    commit = GOSU_COMMIT.search(dockerfile)
    gosu_version = GOSU_VERSION.search(dockerfile)
    go_floor = GO_FLOOR.search(dockerfile)
    # what the build of the derivative is allowed to be, as the fixture records it
    built = fixture.get("go_toolchain", {}).get("source_build", {})
    builder_image = fixture.get("go_toolchain", {}).get("go_base_image", {})

    check("the Dockerfile builds FROM the tag the fixture records for develop",
          base is not None and base.group("tag") == pin,
          f"{DOCKERFILE.relative_to(ROOT)} builds FROM "
          f"{base.group('tag') if base else 'no postgis/postgis tag'} and not the "
          f"{pin or 'missing'} the fixture records for develop")
    check("the tag the Compose service names for the built image is that tag",
          image is not None and image.group("tag") == pin,
          f"docker-compose.yml names {image.group('tag') if image else 'no tag'} "
          f"and not the {pin or 'missing'} of the base image")
    check("the comment naming the base names the tag of the Dockerfile",
          stated is not None and base is not None
          and stated.group("tag") == base.group("tag"),
          "the comment of the service and the FROM of its Dockerfile name different "
          "tags, the one drift no registry lookup can catch for an image no registry "
          "knows")
    check("the derivative is built for the PostgreSQL major of its volume",
          base is not None and volume is not None
          and base.group("tag").split("-")[0] == volume.group("major"),
          f"the base {base.group('tag') if base else 'missing'} and the volume "
          f"db-data-{volume.group('major') if volume else 'missing'} are different "
          "PostgreSQL majors, which no in-place upgrade reconciles")
    check("the Go builder of the derivative is the image the fixture records",
          builder is not None
          and builder.group("reference") == builder_image.get("reference")
          and builder.group("digest") == builder_image.get("digest"),
          f"{DOCKERFILE.relative_to(ROOT)} compiles gosu with "
          f"{builder.group('reference') if builder else 'no pinned image'}"
          f"@{builder.group('digest') if builder else 'no digest'}, which is not the "
          "builder the fixture records")
    check("the source of gosu is the commit the fixture records",
          commit is not None and commit.group("commit") == built.get("commit"),
          "the gosu source is not the commit the fixture records, so a build of this "
          "file cannot be reproduced from the evidence")
    check("the build fetches that commit and not a version name",
          fetches_pinned_source(dockerfile, commit.group("commit") if commit else ""),
          "go install is told a name a mutable tag can answer to instead of the "
          "recorded commit")
    check("the gosu release is the one the fixture records",
          gosu_version is not None
          and gosu_version.group("version") == built.get("gosu_version"),
          "the gosu version of the build is not the release the gosu evidence of the "
          "fixture is about")
    check("the Go version the build refuses is the correction the fixture names",
          go_floor is not None and go_floor.group("version") == built.get("go_floor"),
          "the build accepts a Go toolchain older than the release the fixture records "
          "as the correction of the reported finding")
    check("the build does not download a Go toolchain of its own",
          GOTOOLCHAIN.search(dockerfile) is not None,
          "no instruction of the build sets GOTOOLCHAIN=local, so the go command may "
          "fetch a toolchain nothing pins or scans")

    for service, entry in sorted(evidence.items()):
        if entry.get("develop_pin_kind") != "major" or service not in rows:
            continue
        check(f"the {service} row records the decision a new major version needs",
              records_pending_decision(" ".join(rows[service])),
              "the pin under evaluation for this image is a new major version, so the "
              "row has to say the operator decision is pending and name the issue "
              "tracking it")

    # Falsifiability, in the spirit of the monitoring suite: an equality check has
    # teeth only if it fails on the drift it exists for. The state this section was
    # found in is that drift - a base and a built tag one PostgreSQL major above
    # the volume, with a comment claiming a bot kept the two in place.
    drifted = compose.replace("image: mrmap-postgis:", "image: mrmap-postgis:9-9.9-X")
    drifted = drifted.replace("Built FROM the upstream image: postgis/postgis:",
                              "Built FROM the upstream image: postgis/postgis:9-9.9-X")
    drift_base, _, drift_image, drift_stated, _ = pin_state(drifted, dockerfile)
    check("a tag that drifted from the pin is reported",
          drift_image is not None and drift_image.group("tag") != pin,
          "the tag check has no teeth: it accepts a tag the fixture does not record")
    check("a comment naming another tag than the base is reported",
          drift_stated is not None and drift_base is not None
          and drift_stated.group("tag") != drift_base.group("tag"),
          "the comment check has no teeth: it accepts prose about a tag the "
          "Dockerfile does not build FROM")
    other_major = str(int(volume.group("major")) + 1) if volume else "0"
    above = dockerfile.replace(
        f"postgis/postgis:{pin}", f"postgis/postgis:{other_major}-3.6-alpine")
    above_base, _, _, _, above_volume = pin_state(compose, above)
    check("a base of another major than the volume is reported",
          above_base is not None and above_volume is not None
          and above_base.group("tag").split("-")[0] != above_volume.group("major"),
          "the major check has no teeth: it accepts the state the review found")
    handed = compose.replace(
        "# It cannot reach the tag below: that one names the locally built artifact",
        "# Renovate updates both this tag and the base tag, so the locally built")
    handed_comment = comment_above(handed, "image: postgis/")
    unnamed_comment = comment_above(
        compose.replace("is scripts/test_third_party_image_triage.py.",
                        "is the review that settled it."),
        "image: postgis/")
    check("a comment that hands the built tag to the bot is reported",
          bool(handed_comment) and "cannot reach" not in handed_comment.lower(),
          "the attribution check has no teeth: it accepts a comment promising a bot "
          "a tag no registry knows")
    check("a comment that names no keeper of the equality is reported",
          bool(unnamed_comment)
          and "test_third_party_image_triage" not in unnamed_comment,
          "the attribution check has no teeth: it accepts a comment that leaves the "
          "equality of the two tags to nobody")
    unpinned = (dockerfile.replace(f"@{builder.group('digest')}", "")
                if builder else dockerfile)
    _, mutable, _, _, _ = pin_state(compose, unpinned)
    check("a builder line without a digest is not accepted",
          mutable is None,
          "the builder check has no teeth: it accepts a mutable Go builder image")
    low = GO_FLOOR.search(dockerfile.replace(
        f"GO_FIXED_IN={built.get('go_floor')}", "GO_FIXED_IN=1.24.6"))
    check("a build accepting a Go release below the correction is reported",
          low is not None and low.group("version") != built.get("go_floor"),
          "the Go floor check has no teeth: it accepts a toolchain that still carries "
          "the reported finding")
    # the comment above the builder stage explains this setting in prose too, so a
    # build that only explains it must not pass
    check("a build that only mentions the toolchain setting is reported",
          GOTOOLCHAIN.search(dockerfile.replace(
              "ENV GOTOOLCHAIN=local \\\n    GOSUMDB=sum.golang.org",
              "ENV GOSUMDB=sum.golang.org")) is None,
          "the toolchain check has no teeth: it accepts the sentence about the "
          "setting instead of the instruction that sets it")
    check("a build that fetches a version name is reported",
          not fetches_pinned_source(
              dockerfile.replace("${GOSU_COMMIT}", "${GOSU_VERSION}"),
              commit.group("commit") if commit else ""),
          "the gosu pin check has no teeth: it accepts a name a tag can answer to")
    check("a row that records no pending decision is reported",
          not records_pending_decision("Status: ``unfixed``. Nothing here names a "
                                       "decision or an issue for a reader to follow"))
    # and the two ways the evidence of the build itself can go wrong: a value
    # recorded twice, where only one of the records is ever read, and a value the
    # Dockerfile is checked against that is gone
    recorded_text = read(BASELINE)
    twice = recorded_text.replace(
        '"commit": "29b939aa5bd4dc588af765b8248f6e39150d2565",',
        '"commit": "29b939aa5bd4dc588af765b8248f6e39150d2565",\n'
        '      "commit": "0000000000000000000000000000000000000000",', 1)
    check("a value the fixture records twice is rejected",
          rejected(recorded_text, twice),
          "the fixture accepts one key twice, where only the last record is read and "
          "the first is checked by nobody")
    check("a build pin the fixture does not carry is rejected",
          rejected(recorded_text, recorded_text.replace(
              '"commit": "29b939aa5bd4dc588af765b8248f6e39150d2565",', "", 1)),
          "the fixture accepts a gosu build with no commit, which is the value the "
          "Dockerfile of the derivative is checked against")
    # a wrapper tag is read verbatim, so the two ways it can stop being evidence are
    # a Compose line that moved away from it and a record that is no tag at all
    wrapper_pin = external_images(compose)["docker-api"][1]
    drift_pin, drift_record = pin_and_record(
        evidence["docker-api"], re.sub(r"-w\d+$", "-w0", wrapper_pin))
    check("a wrapper pin the fixture does not record is reported",
          drift_pin != drift_record,
          "the pin check has no teeth: it accepts a build tag the fixture does not "
          "record")
    check("a wrapper tag that is not a tag is rejected",
          rejected(recorded_text, recorded_text.replace(
              '"wrapper_tag": "3.5-w1",', '"wrapper_tag": "3.5 w1",', 1)),
          "the fixture accepts a wrapper tag no Compose file could pin, and nothing "
          "derives that value from the upstream tag")
    check("a wrapper tag of another upstream version than the pin is rejected",
          rejected(recorded_text, recorded_text.replace(
              '"wrapper_tag": "3.5-w1",', '"wrapper_tag": "3.6-w1",', 1)),
          "the fixture accepts a wrapper build of a version the row of the service "
          "does not speak of")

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
    # The comment also names who keeps which tag current. Renovate reads the
    # Dockerfile, where a published upstream tag lives; the tag of the built
    # image belongs to no registry, so the bot has nothing to propose for it and
    # the equality of the two is this suite's job. That division was written the
    # other way around before #1981, so the configuration decides here too: a
    # sentence about a bot is only true while the bot's configuration says so.
    check("the postgis comment leaves the built tag to what can keep it",
          comment is not None and "cannot reach" in comment.lower()
          and "test_third_party_image_triage" in comment,
          "the comment does not say that the tag of the built image is beyond a "
          "bot's reach and that this suite is what keeps it equal to its base")
    cfg = json.loads(read(RENOVATE))
    bot_rules = [rule for rule in cfg.get("packageRules", [])
                 if {"dockerfile", "docker-compose"}
                 & set(rule.get("matchManagers", []))]
    check("what the comment credits the bot with is what its configuration does",
          {"dockerfile", "docker-compose"} <= set(cfg.get("enabledManagers", []))
          and cfg.get("automerge") is not True
          and not [rule for rule in bot_rules if rule.get("automerge") is True]
          and not [rule.get("description", "a rule") for rule in bot_rules
                   if rule.get("enabled") is False and bot_reaches(rule)],
          "the configuration no longer matches the sentence: the bot must read both "
          "managers, must merge nothing of these lines itself and must not have been "
          "switched off for the files the comment talks about")
    check("a rule that switches the bot off for one file is seen as one file",
          not bot_reaches({"matchManagers": ["dockerfile"],
                           "matchFileNames": ["docker/docs/**"]})
          and bot_reaches({"matchManagers": ["dockerfile"]})
          and bot_reaches({"matchManagers": ["docker-compose"],
                           "matchFileNames": ["docker-compose.yml"]}),
          "the configuration check cannot tell the docs exception from a rule that "
          "switches the bot off for the derivative")

    print(f"\n{len(FAILURES)} failed of the checks above" if FAILURES
          else "\nall checks passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
