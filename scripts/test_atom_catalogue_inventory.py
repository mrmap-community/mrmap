#!/usr/bin/env python3
"""Offline tests for scripts/atom_catalogue_inventory.py (#1886).

Run from the repository root:  python3 scripts/test_atom_catalogue_inventory.py

The inventory tool turns CSW pages into the published-vs-verified counts of
``docs/atom-1-legacy-download-inventory.md``, so these checks exercise exactly
the claims that table rests on, all without the network:

*   the deduplication key — the same feed published with shuffled or cased
    parameters collapses, a different ``layerid``/``wfsid`` stays distinct,
    the ``/mapbender//php/`` typo variant of the path does not split a feed,
    and non-feed URLs are never inventoried;
*   the enumeration walk — it stops on an empty page or a missing
    ``nextRecord``, and the caps (``--max-pages``, byte budget) plus request
    failures mark the run truncated with the stop condition recorded, so
    partial coverage can never read as a complete census;
*   the bounded verification — only ``type=SERVICE`` links are fetched and at
    most K per variant, because the legacy host ignores ``Range`` on
    ``type=DATASET`` and streams a 147 MB tile grid;
*   the checked-in evidence — ``docs/fixtures/atom/catalogue-inventory.json``
    recomputes the documented table from its own link list.

Exit code 0 = every check that ran passed.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import urllib.error
import urllib.parse
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "atom_catalogue_inventory", REPO / "scripts" / "atom_catalogue_inventory.py"
)
inv = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(inv)

EVIDENCE = REPO / "docs" / "fixtures" / "atom" / "catalogue-inventory.json"
BASE = "https://www.geoportal.rlp.de/mapbender/php/mod_inspireDownloadFeed.php"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))


def record(file_identifier: str, *links: str) -> str:
    """One gmd:MD_Metadata as the CSW summary element set delivers it."""
    resources = "".join(
        f"<gmd:onlineResource><gmd:linkage><gmd:URL>{link}</gmd:URL></gmd:linkage>"
        "</gmd:onlineResource>"
        for link in links
    )
    return (
        '<gmd:MD_Metadata xmlns:gmd="http://www.isotc211.org/2005/gmd"'
        ' xmlns:gco="http://www.isotc211.org/2005/gco">'
        f"<gmd:fileIdentifier><gco:CharacterString>{file_identifier}"
        "</gco:CharacterString></gmd:fileIdentifier>"
        "<gmd:distribution><gmd:transferOptions><gmd:DCPOnLine>"
        f"{resources}</gmd:DCPOnLine></gmd:transferOptions></gmd:distribution>"
        "</gmd:MD_Metadata>"
    )


def page(records_xml: str, matched: int, returned: int, next_record: int | None = None) -> str:
    nxt = f' nextRecord="{next_record}"' if next_record else ""
    return (
        '<?xml version="1.0"?><csw:GetRecordsResponse>'
        f'<csw:SearchResults numberOfRecordsMatched="{matched}"'
        f' numberOfRecordsReturned="{returned}"{nxt}>'
        f"{records_xml}</csw:SearchResults></csw:GetRecordsResponse>"
    )


def test_deduplication_key_collapses_and_separates():
    a = inv.feed_key(f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=AA&layerid=1")
    b = inv.feed_key(f"{BASE}?layerid=1&ID=AA&generatefrom=wmslayer&TYPE=service")
    c = inv.feed_key(f"{BASE}?generateFrom=wmslayer&id=AA&layerid=2#x")
    d = inv.feed_key(f"{BASE}?generateFrom=wfs&wfsid=344&id=AA&PHPSESSID=deadbeef")
    d_clean = inv.feed_key(f"{BASE}?generateFrom=wfs&wfsid=344&id=AA")
    typo = inv.feed_key(
        "https://www.geoportal.rlp.de/mapbender//php/mod_inspireDownloadFeed.php"
        "?type=SERVICE&generateFrom=wmslayer&id=AA&layerid=1"
    )
    check("same feed with shuffled or cased parameters yields one key", a == b, f"{a} != {b}")
    check("a different layerid stays a distinct feed", a != c)
    check("PHPSESSID and a fragment do not split a feed", d == d_clean)
    check("the double-slash path variant is the same endpoint", a == typo, f"{a} != {typo}")
    check("non-feed URLs are never inventoried",
          inv.feed_key("https://example.org/other.php?a=1") == "")
    check("the display URL keeps the published value casing",
          inv.normalize_feed_url(f"{BASE}?type=SERVICE&id=AA")
          == f"{BASE}?id=AA&type=SERVICE")


def test_extract_records_pulls_only_published_feeds():
    page_xml = (
        "<csw:GetRecordsResponse>"
        + record("fid-1", f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=x1&layerid=7")
        + record("fid-2", "https://www.geoportal.rlp.de/mapbender/other.php")
        + record(
            "fid-3",
            f"{BASE}?type=SERVICE&generateFrom=wfs&id=x2&wfsid=9",
            f"{BASE}?type=SERVICE&generateFrom=wfs&id=x2&amp;wfsid=9",
        )
        + "</csw:GetRecordsResponse>"
    )
    by_fid = {r["fileIdentifier"]: r["links"] for r in inv.extract_records(page_xml)}
    check("a record without a feed link is skipped", "fid-2" not in by_fid, str(by_fid))
    check("a published service feed is inventoried with its fileIdentifier",
          by_fid.get("fid-1") == [inv.normalize_feed_url(
              f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=x1&layerid=7")])
    check("an HTML-escaped duplicate inside one record collapses",
          len(by_fid.get("fid-3", [])) == 1, str(by_fid.get("fid-3")))


def test_tally_counts_distinct_feeds_datasets_documents():
    def rec(fid, *links):
        return {"fileIdentifier": fid, "links": list(links)}

    records = [
        rec("doc-a", f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=D1&layerid=1"),
        rec("doc-b",
            f"{BASE}?type=DATASET&generateFrom=wmslayer&id=D2&layerid=2",
            f"{BASE}?type=SERVICE&generateFrom=wfs&id=D3&wfsid=3"),
        # The same publications again, in another parameter order and case.
        rec("doc-a", f"{BASE}?layerid=1&id=d1&type=service&GENERATEFROM=WMSLAYER"),
    ]
    counts = inv.tally(records)
    check("the variant name is case-insensitive, one row per generator",
          set(counts) == {"wmslayer", "wfs"}, str(sorted(counts)))
    check("wmslayer: 2 distinct feeds over 2 service documents",
          (counts["wmslayer"]["publishedLinks"],
           counts["wmslayer"]["distinctServiceDocuments"]) == (2, 2),
          str(counts["wmslayer"]))
    check("re-publishing a feed does not inflate the counts",
          counts["wmslayer"]["distinctDatasets"] == 2, str(counts["wmslayer"]))
    check("the level split counts distinct feeds, not publications",
          (counts["wmslayer"]["publishedAtServiceLevel"],
           counts["wmslayer"]["publishedAtDatasetLevel"]) == (1, 1),
          str(counts["wmslayer"]))
    check("the wfs branch is counted separately", counts["wfs"]["publishedLinks"] == 1)
    check("an absent generateFrom is inventoried instead of dropped",
          inv.tally([rec("doc-c", f"{BASE}?type=SERVICE&id=D4")])
          ["(missing)"]["publishedLinks"] == 1)


class FakeCSW:
    """Answers GetRecords bodies offline so the walk's stop conditions are testable.

    Every page is built on demand, so pagination keeps advancing until
    ``total`` records were handed out, exactly like the production server.
    """

    def __init__(self, total: int, page_size: int = 1, link: str | None = None,
                 distinct: bool = True):
        self.total = total
        self.page_size = page_size
        self.distinct = distinct
        self.link = link or f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=d1&layerid=1"
        self.bodies: list[bytes] = []

    def __call__(self, url: str, body: bytes | None = None, timeout: int = 30) -> bytes:
        self.bodies.append(body or b"")
        position = int(body.decode().split('startPosition="')[1].split('"')[0])
        if position > self.total:
            return page("", self.total, 0).encode()
        end = min(position + self.page_size - 1, self.total)
        records = "".join(
            record(
                f"doc-{n}",
                self.link if not self.distinct
                else self.link.replace("layerid=1", f"layerid={n}"),
            )
            for n in range(position, end + 1)
        )
        nxt = end + 1 if end < self.total else None
        return page(records, self.total, end - position + 1, nxt).encode()


def walk(fake, **kwargs):
    """Run fetch_inventory against a fake transport, restoring the real one."""
    options = {"page_size": 1, "max_pages": 5, "byte_budget": 10**9, "delay": 0}
    options.update(kwargs)
    original = inv.request_bytes
    inv.request_bytes = fake
    try:
        return inv.fetch_inventory(**options)
    finally:
        inv.request_bytes = original


def test_walk_paginates_and_stops_at_the_last_page():
    link = f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=d1&layerid=1"
    fake = FakeCSW(total=4, page_size=2, link=link, distinct=False)
    inventory = walk(fake, page_size=2, max_pages=9)
    check("the walk follows nextRecord until the last page",
          inventory["pagesFetched"] == 2 and not inventory["truncated"],
          f'{inventory["pagesFetched"]} pages, {inventory["stopCondition"]}')
    check("coverage is recorded as returned vs holding a feed",
          inventory["recordsReturned"] == 4
          and inventory["recordsScanned"] == 4
          and inventory["recordsWithoutFeedLinks"] == 0, str(inventory))
    check("the same feed in four records yields one inventory row",
          inventory["publishedLinks"] == [inv.normalize_feed_url(link)])
    check("the evidence names the interface, filter and dedup key it rests on",
          all(inventory[key] for key in ("interface", "endpoint", "filter",
                                         "deduplicationKey", "pageSize")))


def test_walk_marks_partial_coverage_instead_of_a_census():
    endless = FakeCSW(total=10**6, page_size=1)
    capped = walk(endless, page_size=1, max_pages=3)
    check("the max-pages cap truncates with its stop condition recorded",
          capped["truncated"] and capped["pagesFetched"] == 3
          and "max-pages" in capped["stopCondition"], capped["stopCondition"])

    budgeted = walk(FakeCSW(total=10**6, page_size=1), page_size=1,
                    max_pages=9, byte_budget=10)
    check("the byte budget truncates with its stop condition recorded",
          budgeted["truncated"] and "byte budget" in budgeted["stopCondition"],
          budgeted["stopCondition"])

    def failing(url, body=None, timeout=30):
        raise inv.urllib.error.URLError("connection reset")

    broken = walk(failing, page_size=1, max_pages=9)
    check("a failed page marks partial coverage and records the error",
          broken["truncated"] and "request failed" in broken["stopCondition"]
          and broken["errors"], str(broken))

    def exception_report(url, body=None, timeout=30):
        return b"<csw:ServiceExceptionReport><csw:ExceptionText>boom" \
               b"</csw:ExceptionText></csw:ServiceExceptionReport>"

    reported = walk(exception_report, page_size=1, max_pages=9)
    check("a CSW exception report is partial coverage, not zero feeds",
          reported["truncated"] and "exception" in reported["stopCondition"]
          and reported["errors"], str(reported))


def test_walk_does_not_stop_on_a_page_without_feed_links():
    """The stop decision is the server's count, never the feed extraction.

    This is the defect that cost the first walk the tail of the population: the
    catalogue serves records that carry no download feed at all, and such a page
    is empty to ``extract_records`` while the server still reports records left.
    """

    def server(url, body=None, timeout=30):
        position = int(body.decode().split('startPosition="')[1].split('"')[0])
        if position == 1:
            records = "".join(
                record(f"doc-{n}",
                       f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=d&layerid={n}")
                for n in (1, 2))
        else:  # the rest of the population carries no download feed at all
            records = "".join(record(f"doc-{n}")
                              for n in (position, position + 1))
        return page(records, 6, 2, position + 2).encode()

    inventory = walk(server, page_size=2, max_pages=9)
    check("feed-less pages in the middle of the population do not end the walk",
          inventory["pagesFetched"] == 3
          and inventory["stopCondition"] == "all matching records handed back",
          f'{inventory["pagesFetched"]} pages, {inventory["stopCondition"]}')
    check("feed-less records are counted as scanned but feed-less coverage",
          inventory["recordsReturned"] == 6 and inventory["recordsScanned"] == 2
          and inventory["recordsWithoutFeedLinks"] == 4, str(inventory))
    check("a walk that handed back every matching record is a census, not a floor",
          not inventory["truncated"] and inventory["recordsMatchedButNotReturned"] == 0,
          str(inventory))


def test_walk_never_asks_for_a_page_beyond_the_matching_population():
    """Measured catalogue behaviour: an out-of-range position is an exception.

    ``nextRecord`` of the last full page points one past ``numberOfRecordsMatched``
    and this CSW answers that position with a ``ServiceExceptionReport``. Treating
    it as the end of the walk is what keeps a complete census from reading as a
    failed one.
    """

    def strict(url, body=None, timeout=30):
        position = int(body.decode().split('startPosition="')[1].split('"')[0])
        if position > 4:
            return b"<csw:ServiceExceptionReport><csw:ExceptionText>startPosition" \
                   b"</csw:ExceptionText></csw:ServiceExceptionReport>"
        records = "".join(
            record(f"doc-{n}",
                   f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=d&layerid={n}")
            for n in range(position, position + 2))
        return page(records, 4, 2, position + 2).encode()

    inventory = walk(strict, page_size=2, max_pages=9)
    check("the walk stops on the last matching record instead of one page too far",
          inventory["pagesFetched"] == 2
          and inventory["stopCondition"] == "all matching records handed back"
          and not inventory["truncated"] and inventory["errors"] == [],
          f'{inventory["pagesFetched"]} pages, {inventory["stopCondition"]}, '
          f'{inventory["errors"]}')


def test_walk_stops_on_an_empty_page_when_the_server_gives_no_total():
    """Without a reported total, the empty page is the only honest end."""

    def untotalled(url, body=None, timeout=30):
        position = int(body.decode().split('startPosition="')[1].split('"')[0])
        if position > 2:
            return page("", 0, 0).encode().replace(b' numberOfRecordsMatched="0"', b"")
        records = record(f"doc-{position}",
                         f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=d&layerid={position}")
        return page(records, 0, 1, position + 1).encode().replace(
            b' numberOfRecordsMatched="0"', b"")

    inventory = walk(untotalled, page_size=1, max_pages=9)
    check("an empty page ends the walk normally when no total is reported",
          inventory["stopCondition"] == "page returned no records"
          and not inventory["truncated"]
          and inventory["numberOfRecordsMatched"] is None, str(inventory))


def test_walk_calls_a_short_handed_population_partial_coverage():
    """An empty page while the server still reports matches is a coverage gap."""

    def short_handed(url, body=None, timeout=30):
        position = int(body.decode().split('startPosition="')[1].split('"')[0])
        if position > 2:
            return page("", 10, 0).encode()  # hands back 2 of 10, then nothing
        records = record(f"doc-{position}",
                         f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=d&layerid={position}")
        return page(records, 10, 1, position + 1).encode()

    inventory = walk(short_handed, page_size=1, max_pages=9)
    check("ending before the reported population is flagged as truncated",
          inventory["truncated"] and "handed back" in inventory["stopCondition"],
          inventory["stopCondition"])
    check("the size of the coverage gap is stated, not hidden",
          inventory["recordsMatchedButNotReturned"] == 8
          and inventory["numberOfRecordsMatched"] == 10, str(inventory))


def test_verification_only_fetches_service_feeds_within_the_cap():
    fetched: list[str] = []

    class FakeResponse(io.BytesIO):
        status = 206

        def __init__(self, url):
            super().__init__(b"<feed><entry/></feed>")
            self.headers = {"Content-Type": "application/xhtml+xml"}

    class FakeUrlopen(contextlib.AbstractContextManager):
        def __enter__(self):
            return self._response

        def __exit__(self, *exc):
            return False

        def __init__(self, url, headers=None, timeout=30):
            fetched.append(url)
            self._response = FakeResponse(url)

    original = inv.urllib.request.urlopen
    inv.urllib.request.urlopen = lambda req, timeout=30: FakeUrlopen(
        req.full_url, req.headers, timeout)
    try:
        inventory = {
            "publishedLinks": [
                inv.normalize_feed_url(f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=a&layerid={n}")
                for n in range(1, 6)
            ] + [
                inv.normalize_feed_url(f"{BASE}?type=DATASET&generateFrom=wmslayer&id=b&layerid={n}")
                for n in range(1, 6)
            ] + [
                inv.normalize_feed_url(f"{BASE}?type=SERVICE&generateFrom=wfs&id=c&wfsid={n}")
                for n in range(1, 3)
            ]
        }
        results = inv.verify_links(inventory, per_variant=2)
    finally:
        inv.urllib.request.urlopen = original

    variants = sorted({r["generateFrom"] for r in results})
    check("verification fetches at most K links per variant",
          variants == ["wfs", "wmslayer"]
          and sum(1 for r in results if r["generateFrom"] == "wmslayer") == 2
          and sum(1 for r in results if r["generateFrom"] == "wfs") == 2,
          json.dumps(results))
    check("DATASET feeds are never fetched by the enumeration",
          all("type=DATASET" not in url and "type=dataset" not in url for url in fetched),
          str(fetched))
    check("a verified link is recorded with its status and feed shape",
          all(r.get("status") == 206 and r.get("isFeedXml") for r in results),
          json.dumps(results))


def test_checked_in_evidence_reproduces_the_documented_table():
    if not EVIDENCE.is_file():
        check("the checked-in catalogue evidence exists", False, f"{EVIDENCE} missing")
        return
    evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    links = evidence["publishedLinks"]
    check("the published link list reproduces its recorded digest",
          evidence["sha256PublishedLinks"]
          == hashlib.sha256("\n".join(links).encode()).hexdigest())
    recomputed: dict[str, int] = {}
    for link in links:
        variant = inv.variant_of(link)
        recomputed[variant] = recomputed.get(variant, 0) + 1
    documented = {variant: row["publishedLinks"]
                  for variant, row in evidence["countsByGenerateFrom"].items()}
    check("the per-variant table recomputes from the saved links",
          recomputed == documented, f"{recomputed} != {documented}")
    check("every published link is a legacy download feed without a session id",
          all(inv.FEED_SCRIPT in link and "PHPSESSID" not in link for link in links))
    check("the walk recorded its coverage and stop condition",
          bool(evidence["stopCondition"]) and evidence["numberOfRecordsMatched"] is not None
          and evidence["recordsReturned"] >= evidence["recordsScanned"], str(evidence)[:200])
    table = inv.render_table(evidence)
    for variant, published in documented.items():
        check(f"the offline table names {variant} with its count",
              f"| `{variant}` | {published} |" in table)
    verification = evidence.get("verification", [])
    check("verified feeds are documented per variant and only as SERVICE",
          verification and all("type=SERVICE" in entry["url"] for entry in verification),
          str(verification)[:200])
    spellings = evidence.get("publishedPathVariants", {})
    check("the walk records the path spellings the catalogue publishes",
          len(spellings) >= 2 and all(inv.FEED_SCRIPT in path for path in spellings)
          and sum(spellings.values()) >= len(links), str(spellings))
    probes = evidence.get("pathFoldingProbes", [])
    check("the deduplication key's slash folding is answered by the host, not asserted",
          probes and all(probe["identicalBodies"] for probe in probes)
          and {probe["publishedPath"] for probe in probes} == set(spellings),
          str([(p["generateFrom"], p["publishedPath"], p["identicalBodies"])
               for p in probes])[:240])
    check("every spelling of a probe was requested capped and answered",
          all(str(entry.get("status", "")).startswith("2")
              and 0 < entry.get("bytesRead", 0) <= inv.VERIFY_READ_CAP
              for probe in probes for entry in probe["spellings"]),
          str(probes)[:240])


def test_path_variants_are_measured_not_assumed():
    """The double-slash folding must rest on observed spellings."""
    records = inv.extract_records(
        "<csw:GetRecordsResponse>"
        + record("fid-a", f"{BASE}?type=SERVICE&generateFrom=wmslayer&id=a1&layerid=1")
        + record(
            "fid-b",
            "https://www.geoportal.rlp.de/mapbender//php/mod_inspireDownloadFeed.php"
            "?type=SERVICE&generateFrom=wmslayer&id=a1&layerid=1",
        )
        + record(
            "fid-c",
            "https://www.geoportal.rlp.de/mapbender//php/mod_inspireDownloadFeed.php"
            "?type=SERVICE&generateFrom=wmslayer&id=a1&layerid=2",
        )
        + "</csw:GetRecordsResponse>"
    )
    spellings = inv.path_variant_tally(records)
    check("both published spellings of the feed path are recorded separately",
          set(spellings) == {"/mapbender/php/mod_inspireDownloadFeed.php",
                             "/mapbender//php/mod_inspireDownloadFeed.php"},
          str(spellings))
    check("the count is per distinct feed, so the typo variant does not split one",
          spellings["/mapbender/php/mod_inspireDownloadFeed.php"] == 1
          and spellings["/mapbender//php/mod_inspireDownloadFeed.php"] == 2,
          str(spellings))
    check("folding the spellings yields the two feeds they publish",
          len({inv.feed_key(link) for record in records for link in record["links"]}) == 2,
          str(records))


class _FoldResponse(contextlib.AbstractContextManager):
    """Capped-feed response stand-in for the path folding probe."""

    def __init__(self, body: bytes):
        self.status = 206
        self.headers = {"Content-Type": "application/xhtml+xml"}
        self._body = body

    def read(self, cap: int = -1) -> bytes:
        return self._body[:cap]

    def __exit__(self, *exc):
        return False


SINGLE = "/mapbender/php/mod_inspireDownloadFeed.php"
DOUBLED = "/mapbender//php/mod_inspireDownloadFeed.php"
LONE = "/mapbender/legacy/mod_inspireDownloadFeed.php"
SERVICE_QUERY = "?type=SERVICE&generateFrom=wmslayer&id=a1&layerid=%d"


def _published_records(*publications: tuple[str, str]) -> list[dict]:
    """Catalogue records, each publishing one feed under one published spelling."""
    xml = "<csw:GetRecordsResponse>"
    for index, (path, query) in enumerate(publications):
        xml += record(f"fid-{index}", f"https://www.geoportal.rlp.de{path}{query}")
    return inv.extract_records(xml + "</csw:GetRecordsResponse>")


def _probe_spelling_folding(records, per_variant: int, divergent: bool = False):
    """Run fold_probe against a fake host that answers every spelling."""
    fetched: list[str] = []
    differing = b"<feed><entry>other</entry></feed>"
    same = b"<feed><entry/></feed>"

    def urlopen(req, timeout=30):
        fetched.append(req.full_url)
        if divergent and "//php" in req.full_url:
            return _FoldResponse(differing)
        return _FoldResponse(same)

    inventory = {"publishedLinks": sorted(
        {link for row in records for link in row["links"]})}
    original = inv.urllib.request.urlopen
    inv.urllib.request.urlopen = urlopen
    try:
        probes = inv.fold_probe(inventory, records, per_variant)
    finally:
        inv.urllib.request.urlopen = original
    return probes, fetched


def test_path_folding_is_measured_against_the_host():
    """Folding the double slash is only sound if the host treats both alike.

    Each catalogue record publishes its feed under one spelling, and the other
    spelling of the same script appears under other records, so the probe asks a
    sampled feed every way the catalogue spells that script anywhere.
    """
    records = _published_records(
        (SINGLE, SERVICE_QUERY % 1), (SINGLE, SERVICE_QUERY % 2),
        (DOUBLED, SERVICE_QUERY % 3), (DOUBLED, SERVICE_QUERY % 4),
        (LONE, SERVICE_QUERY % 5),
    )
    probes, fetched = _probe_spelling_folding(records, 1)
    check("a sampled feed is asked under every spelling the catalogue publishes",
          len(probes) == 2 and len(fetched) == 4
          and all(len(probe["spellings"]) == 2 for probe in probes), str(probes))
    check("only spellings the catalogue publishes are ever requested",
          {url.split("?")[0].removeprefix("https://www.geoportal.rlp.de")
           for url in fetched} == {SINGLE, DOUBLED}, str(fetched))
    check("agreeing answers are what the deduplication key's folding rests on",
          probes and all(probe["identicalBodies"]
                         and probe["generateFrom"] == "wmslayer" for probe in probes),
          str(probes))
    check("feeds from both published populations are asked, not one of them",
          {probe["publishedPath"] for probe in probes} == {SINGLE, DOUBLED},
          str([probe["publishedPath"] for probe in probes]))
    check("every spelling is requested capped, like the verification",
          all(entry["status"] == 206 and 0 < entry["bytesRead"] <= inv.VERIFY_READ_CAP
              for probe in probes for entry in probe["spellings"]), str(probes))

    divergent, _ = _probe_spelling_folding(records, 1, divergent=True)
    check("a host that answers the two spellings differently is reported as such",
          divergent and not any(probe["identicalBodies"] for probe in divergent),
          str(divergent))

    dataset_query = "?type=DATASET&generateFrom=wmslayer&id=a1&layerid=%d"
    dataset = _published_records((DOUBLED, dataset_query % 1), (SINGLE, dataset_query % 2))
    dataset_probes, dataset_fetched = _probe_spelling_folding(dataset, 2)
    check("DATASET feeds are never requested, so no bulk feed is ever fetched",
          dataset_probes == [] and dataset_fetched == [], str(dataset_probes))

    capped, _ = _probe_spelling_folding(records, 2)
    check("the probe count per published spelling is capped like the verification",
          len([probe for probe in capped if probe["publishedPath"] == SINGLE]) == 2,
          str([probe["feedKey"] for probe in capped]))


SAMPLE = REPO / "docs" / "fixtures" / "atom" / "csw-getrecords-download-service-sample.xml"
MEASURED_FIELDS = ("pagesFetched", "bytesWalked", "numberOfRecordsMatched",
                   "recordsScanned", "recordsWithoutFeedLinks",
                   "recordsMatchedButNotReturned", "stopCondition",
                   "truncated", "errors", "publishedPathVariants",
                   "verification", "pathFoldingProbes")


def test_counting_a_saved_response_offline():
    """The counting path the inventory hands to a reviewer, run without network."""
    if not SAMPLE.is_file():
        check("the saved GetRecords response exists", False, f"{SAMPLE} missing")
        return
    text = SAMPLE.read_text(encoding="utf-8")
    counted = inv.inventory_from_raw(text, SAMPLE.name)
    check("the saved response is counted as the records it holds",
          counted["recordsReturned"] == text.count("<gmd:MD_Metadata")
          and counted["recordsScanned"] == counted["recordsReturned"]
          and counted["truncated"] is False, json.dumps(counted)[:200])
    check("only legacy feed URLs of the response are inventoried, each once",
          counted["publishedLinks"]
          and all(inv.FEED_SCRIPT in link for link in counted["publishedLinks"])
          and len(counted["publishedLinks"]) == len(set(counted["publishedLinks"])),
          str(counted["publishedLinks"]))
    check("counting the same response twice gives the same digest",
          inv.inventory_from_raw(text, SAMPLE.name)["sha256PublishedLinks"]
          == counted["sha256PublishedLinks"])
    check("the offline count names the same request shape as the walk",
          counted["endpoint"] == inv.CSW_ENDPOINT
          and counted["typeName"] == "gmd:MD_Metadata"
          and counted["elementSetName"] == "summary"
          and counted["deduplicationKey"] == inv.DEDUPLICATION_KEY)
    check("the offline count renders the documented table",
          inv.render_table(counted).splitlines()[0].startswith("| `generateFrom`"),
          inv.render_table(counted)[:80])


def test_recount_refreshes_and_checks_the_evidence():
    if not EVIDENCE.is_file():
        check("the checked-in catalogue evidence exists", False, f"{EVIDENCE} missing")
        return
    saved = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    fresh = inv.recount(saved)
    check("the evidence states every measurement the documentation leans on",
          all(key in saved for key in MEASURED_FIELDS),
          str([key for key in MEASURED_FIELDS if key not in saved]))
    check("recounting keeps every measurement of the run",
          all(fresh[key] == saved[key] for key in MEASURED_FIELDS)
          and fresh["publishedLinks"] == saved["publishedLinks"]
          and fresh["countsByGenerateFrom"] == saved["countsByGenerateFrom"],
          str({k: (fresh[k], saved[k]) for k in MEASURED_FIELDS if fresh[k] != saved[k]})[:300])
    check("recounting refreshes the derived statements from the shipped code",
          fresh["deduplicationKey"] == inv.DEDUPLICATION_KEY
          and fresh["interface"] == inv.REQUEST_SHAPE["interface"]
          and fresh["filter"] == inv.REQUEST_SHAPE["filter"])
    tampered = json.loads(json.dumps(saved))
    variant = sorted(tampered["countsByGenerateFrom"])[0]
    tampered["countsByGenerateFrom"][variant]["publishedLinks"] += 1
    try:
        inv.recount(tampered)
        check("a count that does not follow from the saved links is rejected",
              False, "recount accepted it")
    except ValueError as err:
        check("a count that does not follow from the saved links is rejected",
              "publishedLinks" in str(err), str(err)[:160])


def test_the_count_command_runs_offline_on_both_inputs():
    """``count`` is the hand-over for reviewers: no network, either input form."""
    import tempfile

    if not (SAMPLE.is_file() and EVIDENCE.is_file()):
        check("the files the count command reads are checked in", False,
              f"{SAMPLE} / {EVIDENCE}")
        return
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "recount.json"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc_evidence = inv.main(["count", str(EVIDENCE), "--out", str(out)])
        printed = stdout.getvalue()
        check("counting the evidence exits cleanly and prints the documented table",
              rc_evidence == 0 and "| `generateFrom` | published feeds |" in printed,
              printed[:120])
        check("counting rewrites the evidence only with derived statements",
              out.is_file()
              and json.loads(out.read_text(encoding="utf-8"))["publishedLinks"]
              == json.loads(EVIDENCE.read_text(encoding="utf-8"))["publishedLinks"])
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc_raw = inv.main(["count", str(SAMPLE)])
        raw_printed = stdout.getvalue()
        check("counting a saved GetRecords response works the same way",
              rc_raw == 0 and "single saved response" in raw_printed, raw_printed[:160])


def main() -> int:
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            function()
    failed = [row for row in RESULTS if not row[1]]
    for name, ok, detail in RESULTS:
        print("%s %s%s" % ("PASS" if ok else "FAIL", name,
                           (" - " + detail) if detail and not ok else ""))
    print("atom_catalogue_inventory suite: %d checks, %d failed" % (len(RESULTS), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
