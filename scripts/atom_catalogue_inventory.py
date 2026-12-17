#!/usr/bin/env python3
"""Enumerate published legacy download feeds through the production CSW (#1886).

The inventory in ``docs/atom-1-legacy-download-inventory.md`` must distinguish
*published* feed links — the ones the productive catalogue actually hands to
users — from *verified* feeds, i.e. published links that were fetched
successfully. Constructed probe URLs prove only that the legacy endpoint
answers; they do not prove catalogue use. This tool closes that gap with one
bounded, paginated, read-only metadata enumeration:

*   Interface: CSW 2.0.2 ``GetRecords`` (POST) against the GeoNetwork behind
    ``vocabulary.geoportal.rlp.de``, ``typeNames=gmd:MD_Metadata``,
    ``elementSetName=summary``, ``outputSchema`` ISO 19139. The summary
    element set of this installation already carries the
    ``distribute/transferOptions/DCPOnLine/ONLINE`` resource, which is where
    the legacy Mapbender publisher writes the ``mod_inspireDownloadFeed.php``
    URL of every download service it created.
*   Filter: ``ogc:PropertyIsLike`` on ``title`` matching the publication
    pattern ``*INSPIRE Download Service*`` used by that publisher (verified
    against the stored Hauskoordinaten ATOM service record
    ``532e1e10-8518-0002-eaee-6ac56ecb7439``).
*   Pagination: ``startPosition`` stepping by ``--page-size`` (default 100).
*   Stop condition: the first page that returns no record, or reports no
    ``nextRecord``; hard caps ``--max-pages`` and ``--byte-budget`` abort the
    walk and mark the run truncated instead of running away. No unbounded
    request exists in this tool, and it never asks for a feed body outside the
    explicit, capped ``--verify`` fetches below.

Deduplication key: the feed URL normalised to
``scheme://host/path?sorted(query-parameters)`` with parameter names and values
lower-cased, duplicate path slashes folded (the catalogue publishes the same
generator under ``/mapbender/php/`` and a ``/mapbender//php/`` typo variant),
``PHPSESSID`` dropped and any fragment removed. Two catalogue records that
publish the same feed therefore collapse to one inventory row, while
``layerid``/``wfsid`` differences stay distinct — they are different feeds.

Verification: ``--verify K`` fetches, per ``generateFrom`` value, up to K
distinct published links of ``type=SERVICE`` only, reading at most 64 KiB per
link (``Range: bytes=0-16383`` requested, response read capped). ``type=DATASET``
feeds are never (re)fetched here because the legacy host ignores ``Range`` on
them and streams the whole 147 MB tile grid (see provenance.json,
``additionalEvidence``); published-but-unfetched DATASET links are counted as
such and stay open until a maintainer approves a bounded strategy.

Usage:
    python3 scripts/atom_catalogue_inventory.py fetch \
        --out docs/fixtures/atom/catalogue-inventory.json [--verify 3]
    python3 scripts/atom_catalogue_inventory.py count \
        docs/fixtures/atom/catalogue-inventory.json   # offline, no network
    python3 scripts/atom_catalogue_inventory.py count \
        docs/fixtures/atom/csw-getrecords-download-service-sample.xml
        # the same table from one saved GetRecords response
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

CSW_ENDPOINT = "https://vocabulary.geoportal.rlp.de/geonetwork/srv/eng/csw"
GMD_NS = "http://www.isotc211.org/2005/gmd"
TITLE_FILTER_PATTERN = "*INSPIRE Download Service*"
FEED_SCRIPT = "mod_inspireDownloadFeed.php"
DROP_PARAMS = {"phpsessid"}
USER_AGENT = "mrmap-atom1-inventory/1.0 (issue #1886; read-only enumeration)"

# One ONLINE resource per service record is ~10.9 KiB in this element set; the
# defaults therefore bound a full catalogue walk to a little over the 11.7k
# known download-service records without ever being unbounded.
DEFAULT_PAGE_SIZE = 100
DEFAULT_BYTE_BUDGET = 200_000_000
DEFAULT_REQUEST_TIMEOUT = 30
VERIFY_READ_CAP = 65536
VERIFY_RANGE = "bytes=0-16383"

# The request shape the enumeration rests on, stated once so the evidence and the
# code that produced it can never disagree.
REQUEST_SHAPE = {
    "interface": "CSW 2.0.2 GetRecords (POST)",
    "endpoint": CSW_ENDPOINT,
    "typeName": "gmd:MD_Metadata",
    "elementSetName": "summary",
    "outputSchema": GMD_NS,
    "filter": {
        "type": "ogc:PropertyIsLike",
        "constraintVersion": "1.1.0",
        "propertyName": "title",
        "literal": TITLE_FILTER_PATTERN,
        "wildCard": "*",
        "singleChar": "?",
        "escapeChar": "!",
        "note": (
            "The GeoNetwork title index is tokenised, so PropertyIsLike counts are "
            "approximate; the enumeration enumerates the records the index returns "
            "for this publication pattern and no broader population. No other filter "
            "path is usable here: csw:FullText inside an ogc:Filter is rejected with "
            "an ows:ExceptionReport, the advertised CQL_TEXT constraint is accepted "
            "but ignored (it answers the unfiltered total), and GetDomain for title "
            "or keyword returns an empty csw:GetDomainResponse."
        ),
    },
}

# The one authoritative statement of what makes two published URLs the same
# feed. ``feed_key`` implements it; the evidence repeats it verbatim so a
# reviewer can tell a count from a count-of-publications.
DEDUPLICATION_KEY = (
    "feed URL normalised to scheme://host/path?sorted(query): parameter names and "
    "values lower-cased, duplicate path slashes folded (the catalogue publishes both "
    "/mapbender/php/ and /mapbender//php/), PHPSESSID and the fragment dropped"
)

FILE_ID_RE = re.compile(
    r"<gmd:fileIdentifier[^>]*>.*?<gco:CharacterString>([^<]*)</gco:CharacterString>",
    re.S,
)
FEED_LINK_RE = re.compile(
    r"https?://[^\"'<>?\s]*" + FEED_SCRIPT + r"\?[^\"'<>]*",
)


class InventoryError(RuntimeError):
    """The CSW responses do not support a sound enumeration."""


def getrecords_body(page_size: int, start_position: int, title_pattern: str) -> bytes:
    """Serialise the one GetRecords shape this tool ever sends."""
    like = (
        '<ogc:Filter><ogc:PropertyIsLike wildCard="*" singleChar="?" escapeChar="!">'
        f"<ogc:PropertyName>title</ogc:PropertyName><ogc:Literal>{title_pattern}</ogc:Literal>"
        "</ogc:PropertyIsLike></ogc:Filter>"
    )
    return (
        '<csw:GetRecords xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"'
        ' xmlns:ogc="http://www.opengis.net/ogc"'
        f' xmlns:gmd="{GMD_NS}"'
        ' service="CSW" version="2.0.2" resultType="results"'
        ' elementTypeNames="gmd:MD_Metadata" elementSetName="summary"'
        f' maxRecords="{page_size}" startPosition="{start_position}"'
        f' outputSchema="{GMD_NS}">'
        '<csw:Query typeNames="gmd:MD_Metadata">'
        "<csw:ElementSetName>summary</csw:ElementSetName>"
        f'<csw:Constraint version="1.1.0">{like}</csw:Constraint>'
        "</csw:Query></csw:GetRecords>"
    ).encode()


def request_bytes(url: str, body: bytes | None = None, timeout: int = DEFAULT_REQUEST_TIMEOUT) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    if body is not None:
        headers["Content-Type"] = "text/xml"
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def extract_records(xml: str) -> list[dict]:
    """Pull fileIdentifier + normalised published feed links out of one page.

    The page is scanned as text because the summary element set mixes the
    gmd/gco/gml/inspire_dls namespaces and only two patterns matter here. The
    un-normalised path of every published link is kept per deduplication key so
    the walk can show which spellings the catalogue actually publishes — the
    evidence that the key has to fold the ``/mapbender//php/`` variant.
    """
    records = []
    for chunk in re.split(r"(?=<gmd:MD_Metadata[\s>])", xml):
        if "<gmd:fileIdentifier" not in chunk:
            continue
        fid_match = FILE_ID_RE.search(chunk)
        file_identifier = fid_match.group(1).strip() if fid_match else ""
        links: dict = {}
        paths: dict = {}
        for raw in FEED_LINK_RE.findall(chunk):
            published = raw.replace("&amp;", "&")
            parsed = parse_feed_url(published)
            if parsed:
                key, display = parsed
                # One inventory row per deduplication key; the smallest display
                # form keeps the published evidence stable across re-runs.
                previous = links.get(key)
                if previous is None or display < previous:
                    links[key] = display
                paths.setdefault(key, set()).add(
                    urllib.parse.urlsplit(published).path)
        if links:
            records.append({
                "fileIdentifier": file_identifier,
                "links": sorted(links.values()),
                "publishedPaths": {key: sorted(p) for key, p in paths.items()},
            })
    return records


def parse_feed_url(url: str) -> tuple[str, str] | None:
    """Return ``(dedup key, display URL)`` for a legacy feed URL, else ``None``.

    The deduplication key is the feed URL normalised to
    ``scheme://host/path?sorted(query)`` with parameter names and values
    lower-cased and ``PHPSESSID`` plus fragment dropped, so two catalogue records
    publishing the same feed collapse to one inventory row while
    ``layerid``/``wfsid`` differences stay distinct. The display URL is that
    row's canonical form: duplicate path slashes folded, but parameter values in
    the published casing, so a verification fetch sends the shape the legacy
    endpoint documents (``type=SERVICE``). The spellings as published survive in
    ``extract_records``' ``publishedPaths`` and are what ``fold_probe`` asks the
    host.
    """
    parsed = urllib.parse.urlsplit(url)
    if FEED_SCRIPT not in parsed.path:
        return None
    params = sorted(
        (name.lower(), value)
        for name, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if name.lower() not in DROP_PARAMS
    )
    # The catalogue publishes the same generator under /mapbender/php/ and a
    # /mapbender//php/ typo variant; both hit one endpoint, so key and display
    # fold duplicated slashes while the published spelling stays in publishedPaths.
    base = f"{parsed.scheme}://{parsed.netloc.lower()}{re.sub(r'/{2,}', '/', parsed.path)}"
    key = base.lower() + "?" + urllib.parse.urlencode([(k, v.lower()) for k, v in params])
    display = base + "?" + urllib.parse.urlencode(params)
    return key, display


def normalize_feed_url(url: str) -> str:
    """Display form of a published feed (dedup happens on the key)."""
    parsed = parse_feed_url(url)
    return parsed[1] if parsed else ""


def feed_key(url: str) -> str:
    """Deduplication key of an already-normalised or raw feed URL."""
    parsed = parse_feed_url(url)
    return "" if parsed is None else parsed[0]


def feed_params(url: str) -> dict:
    """Query parameters of a normalised feed key, names lower-cased."""
    return {
        name.lower(): value
        for name, value in urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True)
    }


def variant_of(link: str) -> str:
    """The ``generateFrom`` value a published feed names, lower-cased.

    Variant identity is case-insensitive — the same generator is published as
    ``wmslayer`` and ``WMSLAYER`` — while the display URL keeps the casing that
    was published, so verification sends the production shape.
    """
    value = feed_params(link).get("generatefrom", "")
    return value.lower() or "(missing)"


def feed_level(link: str) -> str:
    """``dataset`` for ``type=DATASET``, else ``service`` — the only two shapes."""
    return "dataset" if feed_params(link).get("type", "").upper() == "DATASET" else "service"


def path_variant_tally(records: list[dict]) -> dict:
    """How many distinct feeds were published under each raw path spelling.

    The catalogue publishes the same generator under ``/mapbender/php/`` and a
    ``/mapbender//php/`` typo variant, so this is what makes the folding in
    ``feed_key`` a measured decision instead of a guess.
    """
    variants: dict = {}
    for record in records:
        for key, paths in record.get("publishedPaths", {}).items():
            for path in paths:
                variants.setdefault(path, set()).add(key)
    return {path: len(keys) for path, keys in sorted(variants.items())}


def tally(records: list[dict]) -> dict:
    """Per generateFrom: distinct published feeds, datasets, service documents."""
    variants: dict = {}
    for record in records:
        for link in record["links"]:
            params = feed_params(link)
            variant = variant_of(link)
            row = variants.setdefault(
                variant,
                {"links": set(), "datasets": set(), "serviceDocuments": set(),
                 "datasetKeys": set(), "serviceKeys": set()},
            )
            key = feed_key(link)
            row["links"].add(key)
            if params.get("id"):
                row["datasets"].add(params["id"].lower())
            if record["fileIdentifier"]:
                row["serviceDocuments"].add(record["fileIdentifier"])
            if feed_level(link) == "dataset":
                row["datasetKeys"].add(key)
            else:
                row["serviceKeys"].add(key)
    return {
        variant: {
            "publishedLinks": len(row["links"]),
            "distinctDatasets": len(row["datasets"]),
            "distinctServiceDocuments": len(row["serviceDocuments"]),
            "publishedAtDatasetLevel": len(row["datasetKeys"]),
            "publishedAtServiceLevel": len(row["serviceKeys"]),
        }
        for variant, row in sorted(variants.items())
    }


def fetch_inventory(page_size: int, max_pages: int, byte_budget: int, delay: float,
                    records_out: list[dict] | None = None) -> dict:
    """Paginated GetRecords walk with the documented stop conditions.

    ``records_out`` optionally receives the per-record extraction for callers that
    probe published spellings; it stays out of the evidence document.
    """
    start = 1
    pages = 0
    bytes_walked = 0
    returned_records = 0
    records: list[dict] = []
    matched = None
    truncated = False
    stop_condition = "nextRecord absent"
    errors: list[str] = []
    while True:
        if pages >= max_pages:
            truncated = True
            stop_condition = f"max-pages cap {max_pages} reached"
            break
        if bytes_walked >= byte_budget:
            truncated = True
            stop_condition = f"byte budget {byte_budget} reached"
            break
        try:
            xml = request_bytes(
                CSW_ENDPOINT,
                getrecords_body(page_size, start, TITLE_FILTER_PATTERN),
            ).decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as err:
            errors.append(f"startPosition={start}: {err}")
            truncated = True
            stop_condition = f"request failed at startPosition {start}"
            break
        pages += 1
        bytes_walked += len(xml.encode())
        match = re.search(r'numberOfRecordsMatched="(\d+)"', xml)
        if matched is None and match:
            matched = int(match.group(1))
        if "serviceException" in xml or "ExceptionReport" in xml:
            errors.append(f"startPosition={start}: CSW exception report")
            truncated = True
            stop_condition = f"exception at startPosition {start}"
            break
        page_records = extract_records(xml)
        records.extend(page_records)
        if records_out is not None:
            records_out.extend(page_records)
        # The stop decision uses the server's own count, never ``extract_records``:
        # that function only returns records carrying a feed link, so a page of
        # feed-less records would look like the end of the catalogue and silently
        # cost the tail of the population.
        returned = re.search(r'numberOfRecordsReturned="(\d+)"', xml)
        page_returned = (int(returned.group(1)) if returned
                         else xml.count("<gmd:MD_Metadata"))
        returned_records += page_returned
        next_record = re.search(r'nextRecord="(\d+)"', xml)
        if page_returned == 0:
            stop_condition = "page returned no records"
            break
        if matched is not None and start + page_returned - 1 >= matched:
            # This page carried the last record the server says matches. CSW
            # requires startPosition <= numberOfRecordsMatched, and this catalogue
            # answers an out-of-range position with an exception report, so the
            # population is exhausted here instead of asking for one page too many.
            stop_condition = "all matching records handed back"
            break
        if not next_record or int(next_record.group(1)) <= start:
            stop_condition = "nextRecord absent or not advancing"
            break
        start = int(next_record.group(1))
        if delay:
            time.sleep(delay)
    shortfall = None if matched is None else max(0, matched - returned_records)
    if shortfall and not truncated:
        # Ending on an empty page while the server still reports matching records is
        # not a census; the only honest reading is to call it partial coverage.
        truncated = True
        stop_condition = (f"server reported {matched} matching records but handed back "
                          f"{returned_records}")
    links = sorted({link for record in records for link in record["links"]})
    return {
        **REQUEST_SHAPE,
        "pageSize": page_size,
        "maxPages": max_pages,
        "byteBudget": byte_budget,
        "startedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pagesFetched": pages,
        "bytesWalked": bytes_walked,
        "numberOfRecordsMatched": matched,
        "recordsMatchedButNotReturned": shortfall,
        "recordsReturned": returned_records,
        "recordsScanned": len(records),
        "recordsWithoutFeedLinks": returned_records - len(records),
        "stopCondition": stop_condition,
        "truncated": truncated,
        "errors": errors,
        "deduplicationKey": DEDUPLICATION_KEY,
        "publishedLinks": links,
        "sha256PublishedLinks": hashlib.sha256("\n".join(links).encode()).hexdigest(),
        "publishedPathVariants": path_variant_tally(records),
        "countsByGenerateFrom": tally(records),
    }


def inventory_from_raw(xml: str, source: str) -> dict:
    """Count one saved CSW response, offline, exactly as the walk would count it.

    This is the reproducible part of the enumeration claim: a reviewer who has a
    GetRecords response on disk gets the same extraction, the same deduplication
    and the same table without contacting the catalogue.
    """
    records = extract_records(xml)
    links = sorted({link for record in records for link in record["links"]})
    returned = xml.count("<gmd:MD_Metadata")
    return {
        **REQUEST_SHAPE,
        "interface": "CSW 2.0.2 GetRecords (saved response, counted offline)",
        "source": source,
        "filter": {"type": "not applicable", "note": "counting a saved response"},
        "recordsReturned": returned,
        "recordsScanned": len(records),
        "recordsWithoutFeedLinks": returned - len(records),
        "stopCondition": "single saved response",
        "truncated": False,
        "errors": [],
        "deduplicationKey": DEDUPLICATION_KEY,
        "publishedLinks": links,
        "sha256PublishedLinks": hashlib.sha256("\n".join(links).encode()).hexdigest(),
        "publishedPathVariants": path_variant_tally(records),
        "countsByGenerateFrom": tally(records),
    }


def recount(saved: dict) -> dict:
    """Re-derive what is derivable from a saved walk document, without the network.

    The request shape and the deduplication key come from the shipped code, the
    per-variant published counts and the level split are recomputed from the
    saved link list. Columns that need the per-record ``fileIdentifier`` — the
    distinct dataset and service-document counts — are kept as measured, and a
    disagreement in the recomputable columns is an error, not a silent rewrite.
    """
    saved_counts = saved.get("countsByGenerateFrom") or {}
    links = sorted({normalize_feed_url(link) for link in saved.get("publishedLinks", [])})
    # Mirror ``tally``: one entry per deduplication key, and a key published at
    # both levels counts in both level columns.
    keys: dict = {}
    for link in links:
        entry = keys.setdefault(variant_of(link), {}).setdefault(
            feed_key(link), {"dataset": False, "service": False})
        entry[feed_level(link)] = True
    recomputed: dict = {}
    disagreements = []
    for variant, row in saved_counts.items():
        own = keys.get(variant, {})
        recomputed[variant] = {
            **row,
            "publishedLinks": len(own),
            "publishedAtServiceLevel": sum(1 for e in own.values() if e["service"]),
            "publishedAtDatasetLevel": sum(1 for e in own.values() if e["dataset"]),
        }
        for column in ("publishedLinks", "publishedAtServiceLevel", "publishedAtDatasetLevel"):
            if row.get(column) != recomputed[variant][column]:
                disagreements.append(
                    f"{variant}.{column}: saved {row.get(column)} "
                    f"!= recomputed {recomputed[variant][column]}"
                )
    if disagreements:
        raise ValueError("saved counts do not follow from the saved links: "
                         + "; ".join(disagreements))
    return {
        **saved,
        **REQUEST_SHAPE,
        "deduplicationKey": DEDUPLICATION_KEY,
        "publishedLinks": links,
        "sha256PublishedLinks": hashlib.sha256("\n".join(links).encode()).hexdigest(),
        "countsByGenerateFrom": recomputed,
    }


def capped_get(url: str) -> tuple[dict, bytes]:
    """One capped GET of a published feed URL.

    The single place a catalogue URL is asked for anything: verification and the
    path folding probe both go through here, so both are bounded by the same
    ``Range`` header and read cap and both record failures as coverage facts
    instead of raising.
    """
    entry = {"url": url}
    body = b""
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Range": VERIFY_RANGE})
        with urllib.request.urlopen(req, timeout=DEFAULT_REQUEST_TIMEOUT) as resp:
            body = resp.read(VERIFY_READ_CAP)
            entry["status"] = resp.status
            entry["contentType"] = resp.headers.get("Content-Type")
            entry["bytesRead"] = len(body)
            entry["sha256Body"] = hashlib.sha256(body).hexdigest()
    except Exception as err:  # noqa: BLE001 - any failure is a coverage fact
        entry["error"] = f"{type(err).__name__}: {err}"
    return entry, body


def verify_links(inventory: dict, per_variant: int) -> list[dict]:
    """Fetch up to per_variant published SERVICE links per generateFrom, capped."""
    by_variant: dict = {}
    for link in inventory["publishedLinks"]:
        if feed_level(link) != "service":
            continue
        by_variant.setdefault(variant_of(link), []).append(link)
    results = []
    for variant, links in sorted(by_variant.items()):
        for link in links[:per_variant]:
            entry, body = capped_get(link)
            entry["generateFrom"] = variant
            if "error" not in entry:
                entry["isFeedXml"] = b"<feed" in body
            results.append(entry)
    return results


def published_path_families(records: list[dict]) -> dict:
    """Published path spellings grouped by the path ``feed_key`` folds them onto.

    A family holding more than one spelling is the only place where the
    deduplication key merges two published URLs, so those families are where the
    folding has to justify itself.
    """
    families: dict = {}
    for record in records:
        for paths in record.get("publishedPaths", {}).values():
            for path in paths:
                folded = re.sub(r"/{2,}", "/", path)
                families.setdefault(folded, set()).add(path)
    return {folded: sorted(paths) for folded, paths in sorted(families.items())}


def fold_probe(inventory: dict, records: list[dict], per_variant: int) -> list[dict]:
    """Ask the host every published way of spelling a sampled feed's path.

    ``feed_key`` folds duplicate path slashes, which is only sound when those
    spellings are the same endpoint. For every path spelling the catalogue
    publishes (``publishedPathVariants``) up to ``per_variant`` ``type=SERVICE``
    feeds sampled from that spelling are requested once per spelling of their
    family and the capped bodies are compared. The answer then lives in the
    evidence file instead of in a sentence in the documentation. Only spellings
    the catalogue publishes are ever requested, and DATASET feeds are never
    touched.
    """
    families = published_path_families(records)
    displays: dict = {}
    for link in inventory["publishedLinks"]:
        if feed_level(link) == "service":
            displays.setdefault(feed_key(link), link)
    published: dict = {}
    for record in records:
        for key, paths in record.get("publishedPaths", {}).items():
            display = displays.get(key)
            if display is None:
                continue
            for path in paths:
                published.setdefault((variant_of(display), path), set()).add(key)

    probes: list[dict] = []
    for (variant, path), keys in sorted(published.items()):
        spellings = families.get(re.sub(r"/{2,}", "/", path), [path])
        if len(spellings) < 2:
            # A single published spelling merges nothing, so the host has nothing
            # to confirm for it.
            continue
        for key in sorted(keys)[:per_variant]:
            link = displays[key]
            responses = []
            for spelling in spellings:
                url = urllib.parse.urlunsplit(
                    urllib.parse.urlsplit(link)._replace(path=spelling))
                entry, _ = capped_get(url)
                entry["path"] = spelling
                responses.append(entry)
            digests = {r.get("sha256Body") for r in responses}
            probes.append({
                "generateFrom": variant,
                "publishedPath": path,
                "feedKey": key,
                "spellings": responses,
                "identicalBodies": len(digests) == 1 and None not in digests,
            })
    return probes


def render_table(inventory: dict) -> str:
    """The per-variant published table, recomputed offline from the evidence."""
    header = (
        "| `generateFrom` | published feeds | distinct datasets | distinct service "
        "documents | published SERVICE | published DATASET |\n"
        "| --- | --- | --- | --- | --- | --- |"
    )
    rows = [
        f"| `{variant}` | {row['publishedLinks']} | {row['distinctDatasets']} | "
        f"{row['distinctServiceDocuments']} | {row['publishedAtServiceLevel']} | "
        f"{row['publishedAtDatasetLevel']} |"
        for variant, row in sorted(inventory["countsByGenerateFrom"].items())
    ]
    return "\n".join([header, *rows])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser("fetch", help="run the bounded CSW enumeration")
    fetch.add_argument("--out", required=True, help="evidence JSON to write")
    fetch.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    fetch.add_argument("--max-pages", type=int, default=200)
    fetch.add_argument("--byte-budget", type=int, default=DEFAULT_BYTE_BUDGET)
    fetch.add_argument("--delay", type=float, default=0.2, help="seconds between pages")
    fetch.add_argument("--verify", type=int, default=0,
                       help="fetch up to N published SERVICE links per variant, capped")
    count = sub.add_parser("count", help="recompute the table, offline")
    count.add_argument("evidence",
                       help="a fetch evidence JSON, or one saved GetRecords response")
    count.add_argument("--out", help="write the recomputed evidence JSON here")
    args = parser.parse_args(argv)

    if args.command == "count":
        path = Path(args.evidence)
        text = path.read_text(encoding="utf-8", errors="replace")
        if text.lstrip().startswith("<"):
            inventory = inventory_from_raw(text, path.name)
        else:
            inventory = recount(json.loads(text))
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                json.dump(inventory, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
        print(render_table(inventory))
        print(f"\npublishedLinks: {len(inventory['publishedLinks'])} "
              f"(sha256 {inventory['sha256PublishedLinks']})")
        print(f"records: {inventory['recordsScanned']} of {inventory['recordsReturned']} "
              f"returned; stop condition: {inventory['stopCondition']}; "
              f"truncated: {inventory['truncated']}")
        print(f"deduplication key: {inventory['deduplicationKey']}")
        shortfall = inventory.get("recordsMatchedButNotReturned")
        if shortfall:
            print(f"coverage gap: {shortfall} records were reported as matching but never "
                  f"handed back, so the counts below are a floor")
        probes = inventory.get("pathFoldingProbes") or []
        if probes:
            identical = sum(1 for probe in probes if probe["identicalBodies"])
            print(f"path folding: {identical}/{len(probes)} sampled feeds answered identically "
                  f"under every path spelling the catalogue publishes")
        return 0

    records_out: list[dict] = []
    inventory = fetch_inventory(args.page_size, args.max_pages, args.byte_budget,
                                args.delay, records_out)
    if args.verify:
        inventory["verification"] = verify_links(inventory, args.verify)
        inventory["pathFoldingProbes"] = fold_probe(inventory, records_out, args.verify)
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(inventory, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    print(f"pages={inventory['pagesFetched']} bytes={inventory['bytesWalked']} "
          f"records={inventory['recordsScanned']} links={len(inventory['publishedLinks'])} "
          f"truncated={inventory['truncated']} stop={inventory['stopCondition']}")
    verification = inventory.get("verification") or []
    if verification:
        ok = sum(1 for entry in verification if entry.get("isFeedXml"))
        print(f"verified={ok}/{len(verification)} published SERVICE feeds answered as feeds")
    probes = inventory.get("pathFoldingProbes") or []
    if probes:
        identical = sum(1 for probe in probes if probe["identicalBodies"])
        print(f"pathFoldingIdentical={identical}/{len(probes)}")
    print(render_table(inventory))
    return 0


if __name__ == "__main__":
    sys.exit(main())
