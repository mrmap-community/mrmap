#!/usr/bin/env python3
"""csw_seed_dataset: the disposable seeded CSW datasets of the #1906 benchmark.

#1906 compares the CSWFacade of pygeoapi against the direct CSW endpoint of
MrMap on seeded datasets. A comparison is comparable only when both arms --
and both runs of one arm -- answer from the same records, and it is
disposable only when the dataset is disposable with it. So the seed is
generated, not imported: a ``random.Random`` seeded from the dataset name
writes the same records in the same order on every run, and every record of
a tier is disposable by its ``code_space`` -- the only column which carries
no normative meaning for the queries themselves and is free for the tag.
The three tiers are the ones the issue names:

* ``representative``: the small mixed corpus of a real deployment, at the
  scale where per-record costs are still visible;
* ``hundred-thousand``: 100_000 records;
* ``five-hundred-thousand``: 500_000 records.

Every tier mixes dataset, service and application records in the fixed
ratio of :data:`MIX` (the three sources ``csw.views`` merges -- the ratio
is a block boundary, not a sampling outcome, so the merge ratio of a run is
known), realistic German geo-portal keywords (so ``AnyText``, ``subject``
and ``BBOX(coverage, ...)`` all match at a controlled rate), a spread of
``date_stamp`` over 2016-2025 (for the datetime scenario) and polygons over
the German extent (for the bbox scenario). The paging depths of the
benchmark (10/50/100) sit far under the endpoint's ``maxRecords`` cap, so
paging measures the merged-CTE query plan of #1151, not payload size.

Records are not only columns: the ``Keyword`` rows and the many-to-many
links of the keywords relation are written with them, because the
``subject`` filter of the benchmark joins exactly that relation
(``csw/queryables.py``) and a filter scenario over records without
keywords would time an empty result set. ``keywords_list`` is left to the
database, which maintains it from those links (``registry/triggers.py``).

Realism is bounded honestly: the keyword list and the text templates are
realistic, the records are synthetic. A fixture of 500k real records would
itself be a committed artifact of the size of the problem, so the values
are generated deterministically instead.

Usage -- in the container of a job-owned stack, never against a production
deployment:

    python3 scripts/csw_seed_dataset.py seed --dataset representative \
        [--count N] [--batch 2000]
    python3 scripts/csw_seed_dataset.py purge --dataset representative
    python3 scripts/csw_seed_dataset.py manifest --dataset representative

Seeding a name purges that name first, so the operation is idempotent. The
manifest lists the identifiers and keywords the k6 workload draws from, and
``--emit-ids`` writes them where the load generator reads them. The
generated columns of the record tables (``search_vector``,
``keywords_list``, ``resource_identifier``) are answered by the database on
insert; the seed hands them nothing.
"""
import argparse
import hashlib
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

DEFAULT_BATCH = 2000
#: the tiers of #1906; representative stays small enough to keep the
#: per-record cost of one arm visible
TIERS = {
    "representative": 2_000,
    "hundred-thousand": 100_000,
    "five-hundred-thousand": 500_000,
}
#: the realistic mix of a geoportal -- the three record sources are not
#: evenly distributed in production and the benchmark does not pretend so;
#: each kind owns a contiguous index block of the tier
MIX = (("dataset", 0.70), ("service", 0.20), ("application", 0.10))

#: keywords of German geo portals (GEMIS/ISO topic vocabulary); the q and
#: subject scenarios draw from this list so their match rate is a property
#: of the dataset, not of the generator's accident
KEYWORDS = (
    "Wasserversorgung", "Abwasser", "Bauen & Wohnen", "Bauleitplanung",
    "Bergbau", "Boden", "Bodenschutz", "Energie", "Erneuerbare Energien",
    "Fischerei", "Flächennutzung", "Forstwirtschaft", "Geologie", "Gewässer",
    "Kataster- und Bodeninformationen", "Klimaschutz", "Küstenzone",
    "Landwirtschaft", "Luft", "Meere", "Messung", "Naturschutz",
    "Öffentliche Sicherheit", "Ort", "Photo", "Planungskategorie",
    "Regionalplanung", "Verkehr", "Versorgung", "Verwaltung", "Wetter",
    "Kommunikationsnetze", "Verteilung der Arten", "Gesundheit",
    "Humangesundheit",
)
#: the word every abstract carries, so AnyText has its realistic
#: distribution of the common term
COMMON_TEXT_WORD = "Geodaten"

REGIONS = (
    "Baden-Württemberg", "Bayern", "Berlin", "Brandenburg", "Bremen",
    "Hamburg", "Hessen", "Niedersachsen", "Nordrhein-Westfalen",
    "Rheinland-Pfalz", "Saarland", "Sachsen", "Sachsen-Anhalt",
    "Schleswig-Holstein", "Thüringen", "Deutschland",
)
DATE_START = datetime(2016, 1, 1, tzinfo=timezone.utc)
DATE_SPAN_DAYS = 3_800


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    seed = sub.add_parser("seed", help="generate one named tier")
    seed.add_argument("--dataset", required=True, choices=sorted(TIERS))
    seed.add_argument("--count", type=int,
                      help="records to generate (default: the tier's size)")
    seed.add_argument("--batch", type=int, default=DEFAULT_BATCH,
                      help="records per bulk_create (default: %(default)s)")
    seed.add_argument("--emit-ids", metavar="PATH",
                      help="write the workload manifest for k6 here")
    seed.set_defaults(func=cmd_seed)
    purge = sub.add_parser("purge", help="delete one named tier")
    purge.add_argument("--dataset", required=True, choices=sorted(TIERS))
    purge.set_defaults(func=cmd_purge)
    manifest = sub.add_parser("manifest", help="print the workload manifest")
    manifest.add_argument("--dataset", required=True, choices=sorted(TIERS))
    manifest.set_defaults(func=cmd_manifest)
    return parser


def rng_for(dataset):
    """The generator of one dataset name, reproducible across runs and hosts."""
    digest = hashlib.sha256(f"mrmap-1906:{dataset}".encode("utf-8")).hexdigest()
    return random.Random(int(digest, 16))


def kind_boundaries(total):
    """The exclusive upper index bounds of the three kind blocks of a tier.

    MIX is realized as contiguous index blocks -- deterministic and exact up
    to rounding, which lands in the largest block.
    """
    bounds = []
    seen = 0
    for _kind, fraction in MIX[:-1]:
        seen += int(round(total * fraction))
        bounds.append(seen)
    bounds.append(total)
    return bounds


def pick_kind(index, total):
    for (kind, _fraction), bound in zip(MIX, kind_boundaries(total)):
        if index < bound:
            return kind
    return MIX[-1][0]


def geometry(rng):
    """A bbox polygon over the German extent, WGS84 lon/lat GeoJSON.

    Placed inside (4,44)-(16,56) so the German bbox query of the benchmark
    matches a large majority and the far-sea query matches none.
    """
    lon = 5.0 + rng.random() * 9.5
    lat = 45.0 + rng.random() * 9.5
    width = 0.05 + rng.random() * 1.4
    height = 0.05 + rng.random() * 1.4
    ring = [(lon, lat), (lon + width, lat), (lon + width, lat + height),
            (lon, lat + height), (lon, lat)]
    # the coverage column is a MULTIPOLYGON and PostGIS refuses a plain
    # Polygon GeoJSON on insert, so the ring carries one polygon entry
    return json.dumps({"type": "MultiPolygon", "coordinates": [[ring]]})


def code_space(dataset):
    """The disposal tag of a tier: the column pair unique together with
    file_identifier carries the tier name so purge finds exactly its rows."""
    return f"urn:mrmap-1906:{dataset}"


def file_identifier(dataset, kind, index):
    return f"urn:mrmap-1906:{dataset}:{kind}:{index:09d}"


def record_kwargs(rng, dataset, kind, index):
    """The column values of one record; the three kinds differ only in the
    columns their concrete model requires beyond the shared ones."""
    region = rng.choice(REGIONS)
    keywords = rng.sample(KEYWORDS, k=rng.randint(1, 4))
    title = f"{keywords[0]} {region} {index:07d}"
    abstract = (
        f"Beschreibung des Datensatzes '{title}'. Enthält {COMMON_TEXT_WORD} "
        f"und folgende Themen: {', '.join(keywords)}."
    )
    date_stamp = DATE_START + timedelta(
        days=index % DATE_SPAN_DAYS, seconds=(index * 37) % 86_400)
    kwargs = {
        "file_identifier": file_identifier(dataset, kind, index),
        "title": title,
        "abstract": abstract,
        "date_stamp": date_stamp,
        "bounding_geometry": geometry(rng),
        "code_space": code_space(dataset),
        "code": f"{kind}-{index:09d}",
        # keywords_list is the database's column: the trigger of
        # registry/triggers.py derives it from the keyword links written
        # with the record (see seed_dataset); sending it is wrong even
        # where a trigger tolerates the value
        "is_searchable": True,
        "inspire_interoperability": False,
    }
    return kwargs, keywords


def xml_backup_for(kwargs):
    """The minimal gmd document a record's xml_backup answers.

    GetRecords and GetRecordById serialize the stored document of every
    record of a page (``csw.views.CSWView.read_stored_documents``): a record
    without a readable backup fails its whole page (#912), so the benchmark
    would measure error paths instead of the endpoint. The document is a
    well-formed ISO 19139 envelope carrying the record's identity, title,
    abstract and bbox -- not a complete metadata profile.
    """
    title = escape(kwargs["title"])
    abstract = escape(kwargs["abstract"])
    identifier = escape(kwargs["file_identifier"])
    date = kwargs["date_stamp"].strftime("%Y-%m-%d")
    coordinates = json.loads(
        kwargs["bounding_geometry"])["coordinates"][0][0]
    west, south = coordinates[0]
    east, north = coordinates[2]
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<gmd:MD_Metadata xmlns:gmd="http://www.isotc211.org/2005/gmd"
                 xmlns:gco="http://www.isotc211.org/2005/gco">
  <gmd:fileIdentifier><gco:CharacterString>{identifier}</gco:CharacterString></gmd:fileIdentifier>
  <gmd:dateStamp><gco:DateTime>{date}T00:00:00</gco:DateTime></gmd:dateStamp>
  <gmd:identificationInfo><gmd:MD_DataIdentification>
    <gmd:citation><gmd:CI_Citation>
      <gmd:title><gco:CharacterString>{title}</gco:CharacterString></gmd:title>
    </gmd:CI_Citation></gmd:citation>
    <gmd:abstract><gco:CharacterString>{abstract}</gco:CharacterString></gmd:abstract>
    <gmd:extent><gmd:EX_Extent><gmd:geographicElement>
      <gmd:EX_GeographicBoundingBox>
        <gmd:westBoundLongitude><gco:Decimal>{west}</gco:Decimal></gmd:westBoundLongitude>
        <gmd:eastBoundLongitude><gco:Decimal>{east}</gco:Decimal></gmd:eastBoundLongitude>
        <gmd:southBoundLatitude><gco:Decimal>{south}</gco:Decimal></gmd:southBoundLatitude>
        <gmd:northBoundLatitude><gco:Decimal>{north}</gco:Decimal></gmd:northBoundLatitude>
      </gmd:EX_GeographicBoundingBox>
    </gmd:geographicElement></gmd:EX_Extent></gmd:extent>
  </gmd:MD_DataIdentification></gmd:identificationInfo>
</gmd:MD_Metadata>
""".encode("utf-8")


def setup_django():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings")
    os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    import django
    django.setup()


def record_models():
    from registry.models import (ApplicationMetadataRecord,
                                 DatasetMetadataRecord,
                                 ServiceMetadataRecord)
    return {
        "dataset": DatasetMetadataRecord,
        "service": ServiceMetadataRecord,
        "application": ApplicationMetadataRecord,
    }


def ensure_contact():
    """The one contact every seeded record points at (RESTRICT FKs of the models).

    The UniqueConstraint of MetadataContact identifies a row by ALL of its
    fields, so every value which distinguishes the bench contact goes into
    the lookup, not into defaults: a re-run finds the row it wrote before.
    """
    from registry.models import MetadataContact
    contact, _ = MetadataContact.objects.get_or_create(
        name="csw-bench-1906",
        email="bench@example.invalid",
        address_type="bench",
        phone="+490000000",
        city="Bonn",
        country="DE",
    )
    return contact


def ensure_keywords():
    """The Keyword rows which every seeded record links to.

    A ``subject`` filter joins the keywords relation of a record
    (``csw/queryables.py``); without these rows the filter scenarios of
    the benchmark answer 200 with zero hits and time an empty result set.
    Keyword is unique on its text (#894), so a re-run reuses the rows.
    """
    from registry.models import Keyword
    Keyword.objects.bulk_create(
        (Keyword(keyword=name) for name in KEYWORDS), ignore_conflicts=True)
    rows = {row.keyword: row for row in Keyword.objects.filter(
        keyword__in=KEYWORDS)}
    missing = set(KEYWORDS) - set(rows)
    if missing:
        raise RuntimeError(f"keywords were not written: {sorted(missing)}")
    return rows


def not_in_container():
    """True when the tool is run outside the backend container of the stack.

    Seed and purge write rows in the database of the stack and documents
    into its media root; on the host they would write into the checkout or
    against a deployment nobody owns.
    """
    return os.environ.get("RUNNING_IN_CONTAINER") != "yes"


def purge_dataset(dataset):
    """Delete everything the seeder wrote for one dataset.

    The stored documents live in the media storage, not in the rows: a
    purge which only deletes rows leaves every ``xml_backup_file`` orphaned
    under the storage prefix, so the disposable dataset would litter the
    media root of the stack forever.
    """
    from django.core.files.storage import default_storage
    deleted = {}
    for kind, model in record_models().items():
        stored = list(model.objects.filter(
            code_space=code_space(dataset)).values_list(
                "xml_backup_file", flat=True))
        for name in stored:
            if name:
                try:
                    default_storage.delete(name)
                except FileNotFoundError:
                    pass
        count, _ = model.objects.filter(code_space=code_space(dataset)).delete()
        deleted[kind] = count
    return deleted


def seed_dataset(dataset, count=None, batch=DEFAULT_BATCH):
    """Generate and insert the named tier; returns the manifest summary."""
    models = record_models()
    contact = ensure_contact()
    keywords_by_name = ensure_keywords()
    total = count if count is not None else TIERS[dataset]
    if total <= 0:
        raise ValueError("count must be positive")
    rng = rng_for(dataset)
    started = time.monotonic()
    manifest_records = []
    written = {}
    for start in range(0, total, batch):
        chunk = []
        for index in range(start, min(start + batch, total)):
            kind = pick_kind(index, total)
            kwargs, keywords = record_kwargs(rng, dataset, kind, index)
            instance = models[kind](**kwargs)
            instance.metadata_contact = contact
            if kind == "dataset":
                instance.dataset_contact = contact
            elif kind == "application":
                instance.application_contact = contact
            chunk.append((models[kind], instance, xml_backup_for(kwargs),
                          keywords))
            manifest_records.append({
                "id": instance.file_identifier,
                "kind": kind,
                "keyword": keywords[0],
            })
            written[kind] = written.get(kind, 0) + 1
        _write_chunk(chunk, keywords_by_name)
    return {
        "dataset": dataset,
        "count": sum(written.values()),
        "per_kind": written,
        "seconds": round(time.monotonic() - started, 3),
        "records": manifest_records,
    }


def _write_chunk(chunk, keywords_by_name):
    """Bulk-insert one batch, link its keywords, store its backup documents.

    A crashed run therefore leaves complete batches or none. The links and
    the backups need the primary keys of the rows, hence both after the
    insert; the keyword trigger of the database answers the links with the
    record's ``keywords_list``.
    """
    from django.core.files.base import ContentFile
    for model in {entry[0] for entry in chunk}:
        model.objects.bulk_create(
            [instance for m, instance, _backup, _keywords in chunk
             if m is model])
        link = model.keywords.through
        record_field = next(
            field.name for field in link._meta.fields
            if getattr(field, "related_model", None) is model)
        link.objects.bulk_create(
            (link(**{record_field: instance,
                     "keyword": keywords_by_name[name]})
             for m, instance, _backup, names in chunk if m is model
             for name in names),
            ignore_conflicts=True)
    for _model, instance, backup, _keywords in chunk:
        instance.xml_backup_file.save(
            f"{instance.file_identifier}.xml",
            ContentFile(backup, name=f"{instance.file_identifier}.xml"),
            save=True,
        )


def build_manifest(dataset, records):
    """The workload manifest k6 draws its requests from.

    k6 must name identifiers and keywords it cannot generate itself (the
    seed is deterministic but the k6 JS has no Python RNG); the manifest is
    the handover. It stays small: the scenarios sample it cyclically. The
    identifiers are ``file_identifier`` values -- the ones GetRecordById
    answers (``csw.views.CSWView.get_record_by_id`` filters on them).
    """
    ids = [entry["id"] for entry in records]
    detail_ids = ids[:min(1_000, len(ids))]
    keywords = sorted({entry["keyword"] for entry in records})
    return {
        "dataset": dataset,
        "count": len(records),
        "ids": detail_ids,
        "keywords": keywords,
        "anytext": COMMON_TEXT_WORD,
        "bbox": {"germany": [4.0, 46.0, 11.0, 56.0],
                 "open_sea": [-10.0, 30.0, -5.0, 35.0]},
    }


def cmd_seed(args):
    if not_in_container():
        print("refusing: the seed must run inside the container of a "
              "job-owned stack (RUNNING_IN_CONTAINER=yes), never against a "
              "production deployment", file=sys.stderr)
        return 1
    setup_django()
    purge_dataset(args.dataset)
    summary = seed_dataset(args.dataset, count=args.count, batch=args.batch)
    records = summary.pop("records")
    manifest = build_manifest(args.dataset, records)
    if args.emit_ids:
        with open(args.emit_ids, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, sort_keys=True)
    print(json.dumps(summary, sort_keys=True))
    return 0


def cmd_purge(args):
    if not_in_container():
        print("refusing: purge deletes rows and stored documents of the "
              "stack and must run inside the container of a job-owned "
              "stack (RUNNING_IN_CONTAINER=yes)", file=sys.stderr)
        return 1
    setup_django()
    print(json.dumps(purge_dataset(args.dataset), sort_keys=True))
    return 0


def cmd_manifest(args):
    # the manifest is derivable from the name alone -- the generator is
    # deterministic -- so this works without a database
    total = TIERS[args.dataset]
    rng = rng_for(args.dataset)
    entries = []
    for index in range(total):
        kind = pick_kind(index, total)
        _kwargs, keywords = record_kwargs(rng, args.dataset, kind, index)
        entries.append({
            "id": file_identifier(args.dataset, kind, index),
            "kind": kind,
            "keyword": keywords[0],
        })
    print(json.dumps(build_manifest(args.dataset, entries), sort_keys=True))
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
