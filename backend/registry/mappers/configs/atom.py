"""Declarative ATOM download feed mapping (#1887, ATOM-2 of epic #1885).

The download resolver of `registry.atom` answers which download resources a
dataset publishes; the ATOM feed serializes them. This config is the proof
that the serialization needs no ATOM specific engine: the generic mapper
writes and reads the feed with the same `_values` traversal, XPath
interpretation, namespace machinery and element order tables that map the
ISO records (#981, #985, #1242) - one authoritative XML architecture, no
second one beside it.

The shape mirrors the descriptors of `registry.atom.descriptors` as plain
dicts: one feed row carrying its entries, one entry per download source
carrying its links. The config only MAPS: which sources exist, which user
may see them and which rights statement they carry stays the resolver's
single answer (#1887), and a value the resolver leaves None is not written.

Unlike the harvested documents the other configs map, a feed is GENERATED:
it enters the mapper as the parsed empty ``atom:feed`` skeleton its writer
supplies (the mapper writes into a parsed base element and keeps everything
the config does not map byte for byte; building a root with its namespace
declarations from scratch is the writer's two lines, not a second
framework). The config is therefore consumed directly by the feed writer
and not through the factory, which resolves harvested service types and
record models.
"""
from registry.ows_lib.xml.consts import NAMESPACE_LOOKUP

# the child sequence of the two ATOM constructs the feed is made of, keyed
# by the localname of the parent and answering the localnames of its
# children in document order (the RFC 4287 content model, with the GeoRSS
# box and the INSPIRE summary after atom:updated); see the element order
# table of iso_access.py for what the write mapper does with such a table
ATOM_ELEMENT_ORDER = {
    "feed": [
        "title", "author", "contributor", "id", "generator", "link",
        "updated", "entry",
    ],
    "entry": [
        "title", "author", "contributor", "id", "generator", "link",
        "updated", "box", "summary", "category",
    ],
}

# one atom:link of an entry: the download endpoint and its representations,
# all of them attributes of the link element itself (RFC 4287 §3.4); the
# values are the resolver's DownloadSource answers verbatim - href the
# normalized url which IS the source identity, never a layer name
DOWNLOAD_LINKS = {
    "_values": True,
    "_reverse": True,
    "_base_xpath": "./atom:link",
    "fields": {
        "rel": "./@rel",
        "href": "./@href",
        "type": "./@type",
        "hreflang": "./@hreflang",
    },
}

# one atom:entry: one download source of one dataset; the identity fields
# keep the dataset apart from its service (the collapse of the legacy feed
# is not repeatable, #1887), the extent travels as the GeoRSS box the
# resolver's provenance rule answered
ENTRIES = {
    "_values": True,
    "_reverse": True,
    "_base_xpath": "./atom:entry",
    "fields": {
        "id": "./atom:id",
        "title": "./atom:title",
        "updated": "./atom:updated",
        "summary": "./atom:summary",
        "links": DOWNLOAD_LINKS,
        "box": "./georss:box",
    },
}

# the feed itself: a single-row value spec whose _base_xpath names the base
# element, so the generic write mapper adds what the skeleton does not
# carry and leaves what it does - the same skip-if-equal rule as every
# other mapped value
FEED = {
    "_values": True,
    "_reverse": True,
    "_base_xpath": ".",
    "fields": {
        "id": "./atom:id",
        "title": "./atom:title",
        "updated": "./atom:updated",
        "entries": ENTRIES,
    },
}

XPATH_MAP = {
    ("ATOM", "feed"): {
        "_namespaces": {
            "atom": NAMESPACE_LOOKUP["atom"],
            "georss": NAMESPACE_LOOKUP["georss"],
        },
        "_element_order": ATOM_ELEMENT_ORDER,
        "feed": FEED,
    },
}

#: the one mapping of the feed writer, the inner dict of the config entry
ATOM_FEED_MAPPING = XPATH_MAP[("ATOM", "feed")]
