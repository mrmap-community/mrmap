"""The ATOM feed of #1887 is mapper configuration, not a mapper engine.

The download resolver of ``registry.atom`` answers which download sources a
dataset publishes; the ATOM feed serializes them. This module is the
executable proof that the serialization needs no ATOM specific engine: the
generic ``XmlMapper`` writes and reads the feed driven by the declarative
config of ``registry/mappers/configs/atom.py`` alone. Namespaces, repeated
entries and links, attributes, text nodes, the element order table and the
skip-if-equal rule are the generic mapper's (#981, #985, #1242); the ATOM
part is data.

The rows are the resolver's frozen descriptors of
``registry.atom.descriptors`` projected to plain dicts - the contract the
feed, the metadata detail and the viewer consume. The guarantees the
resolver gives travel with them: a value the resolver leaves None is not
written, a source without representations answers no link, and the config
carries no parser which could fetch or invent anything.

Writing needs a parsed base element (the generic writer creates elements
BELOW the current element, it does not conjure a document root), so the
driver owns the two lxml lines of the empty ``atom:feed`` skeleton - like
the CSW endpoint owns its ``csw:Record`` skeleton.
"""
from django.contrib.gis.geos import GEOSGeometry
from django.test import SimpleTestCase
from lxml import etree
from registry.atom.descriptors import (
    DatasetDownloadDescriptor,
    DownloadRepresentation,
    DownloadSource,
    Enumeration,
    ExtentProvenance,
    LicenceDescriptor,
    RightsDescriptor,
)
from registry.mappers.cache import LocalXmlCache
from registry.mappers.configs.atom import (
    DOWNLOAD_LINKS,
    ENTRIES,
    FEED,
    ATOM_FEED_MAPPING,
)
from registry.mappers.xml_mapper import XmlMapper
from registry.ows_lib.xml.consts import NAMESPACE_LOOKUP

ATOM = NAMESPACE_LOOKUP["atom"]
GEORSS = NAMESPACE_LOOKUP["georss"]
NS = {"atom": ATOM, "georss": GEORSS}


def c14n(xml: bytes) -> bytes:
    """Canonical form: equality of what the document says, not its bytes."""
    return etree.tostring(etree.fromstring(xml), method="c14n")


def feed_skeleton() -> bytes:
    """The writer's own two lines: the parsed empty feed root."""
    root = etree.Element(f"{{{ATOM}}}feed",
                         nsmap={"atom": ATOM, "georss": GEORSS})
    return etree.tostring(root)


def source(url, name, fmt=None, language=None, description=None):
    """One download source as the resolver would answer it."""
    return DownloadSource(
        source_id=f"src-{url.rsplit('/', 1)[-1]}",
        url=url,
        origin="ONLINE_LINK",
        enumeration=Enumeration.DIRECT,
        representations=(DownloadRepresentation(
            url=url, name=name, format=fmt, language=language,
            description=description),))


def descriptor(uuid, title, sources, extent=None):
    """One dataset descriptor with a declared licence (the resolver only
    answers records which declare rights)."""
    return DatasetDownloadDescriptor(
        dataset_uuid=uuid,
        code=f"code-{uuid}",
        code_space="mrl",
        file_identifier=f"de.mrmap.{uuid}",
        title=title,
        extent=extent,
        extent_provenance=(ExtentProvenance.ISO_BBOX if extent
                           else ExtentProvenance.NONE),
        rights=RightsDescriptor(
            licence=LicenceDescriptor(
                name="CC0-1.0", symbol_url="https://example.org/cc0")),
        sources=tuple(sources))


def box_of(extent):
    """The GeoRSS box (south west north east) of the resolver's extent."""
    if extent is None:
        return None
    xmin, ymin, xmax, ymax = GEOSGeometry(extent["wkt"]).extent
    return f"{ymin} {xmin} {ymax} {xmax}"


def feed_rows(descriptors, feed_id, title, updated):
    """The descriptors projected to the plain rows the config maps.

    One entry per download source - the feed's unit of download - carrying
    its representations as links. Nothing is invented: a descriptor field
    which is None answers None, and the write mapper does not write None.
    """
    entries = []
    for dataset in descriptors:
        for download in dataset.sources:
            entries.append({
                "id": download.source_id,
                "title": dataset.title,
                "updated": updated,
                "summary": download.representations[0].description
                if download.representations else None,
                "links": [
                    {"rel": "enclosure", "href": representation.url,
                     "type": representation.format,
                     "hreflang": representation.language}
                    for representation in download.representations
                ],
                "box": box_of(dataset.extent),
            })
    return [{"id": feed_id, "title": title, "updated": updated,
             "entries": entries}]


def representative_rows():
    """Two datasets, two sources, an extent - the representative shape."""
    extent = {"srid": 4326,
              "wkt": "POLYGON ((8 48, 9 48, 9 49, 8 49, 8 48))"}
    return feed_rows(
        [descriptor("uuid-1", "Bodenübersicht", [
            source("https://example.org/boden.zip", "download",
                   fmt="application/zip", language="de",
                   description="Shapefile als ZIP"),
            source("https://other.example.org/boden.gpkg", "download",
                   fmt="application/geopackage+sqlite3", language="de"),
        ], extent=extent),
         descriptor("uuid-2", "Gewässer", [
            source("https://example.org/gewaesser.zip", "download",
                   fmt="application/zip", language="de"),
        ])],
        feed_id="urn:uuid:feed-1",
        title="Download-Feed",
        updated="2027-01-01T00:00:00Z")


def write_feed(rows, xml=None):
    """One stateless mapping run of the feed writer."""
    mapper = XmlMapper(xml if xml is not None else feed_skeleton(),
                       ATOM_FEED_MAPPING, cache=LocalXmlCache())
    mapper.write_mapped_values({"feed": rows})
    return mapper


class AtomFeedGenerationTests(SimpleTestCase):
    """The generic mapper generates the feed from the descriptor rows."""

    def setUp(self):
        self.rows = representative_rows()
        self.mapper = write_feed(self.rows)
        self.assertEqual(self.mapper.warnings, [])
        self.xml = self.mapper.serialize_document()
        self.root = etree.fromstring(self.xml)

    def test_the_document_is_an_atom_feed_with_its_namespaces(self):
        self.assertEqual(self.root.tag, f"{{{ATOM}}}feed")
        self.assertIn(b"xmlns:atom", self.xml)
        self.assertIn(b"xmlns:georss", self.xml)

    def test_feed_level_values_are_written_in_the_declared_order(self):
        children = [etree.QName(el).localname for el in self.root]
        self.assertEqual(
            children, ["title", "id", "updated", "entry", "entry", "entry"])
        self.assertEqual(self.root.findtext("./atom:title", namespaces=NS),
                         "Download-Feed")
        self.assertEqual(self.root.findtext("./atom:id", namespaces=NS),
                         "urn:uuid:feed-1")
        self.assertEqual(self.root.findtext("./atom:updated", namespaces=NS),
                         "2027-01-01T00:00:00Z")

    def test_each_source_is_one_entry_with_its_link_attributes(self):
        entries = self.root.findall("./atom:entry", NS)
        self.assertEqual(len(entries), 3)
        first, second, third = entries
        self.assertEqual(first.findtext("./atom:id", namespaces=NS),
                         "src-boden.zip")
        self.assertEqual(first.findtext("./atom:title", namespaces=NS),
                         "Bodenübersicht")
        self.assertEqual(first.findtext("./atom:summary", namespaces=NS),
                         "Shapefile als ZIP")
        self.assertEqual(first.findtext("./georss:box", namespaces=NS),
                         "48.0 8.0 49.0 9.0")
        self.assertEqual(third.findtext("./atom:id", namespaces=NS),
                         "src-gewaesser.zip")
        # the two sources of one dataset stay two entries: the collapse of
        # the legacy feed (one entry per dataset) is not repeatable
        self.assertEqual(
            [second.findtext("./atom:id", namespaces=NS),
             third.findtext("./atom:id", namespaces=NS)],
            ["src-boden.gpkg", "src-gewaesser.zip"])
        links = first.findall("./atom:link", NS)
        self.assertEqual(len(links), 1)
        link = links[0]
        self.assertEqual(link.get("rel"), "enclosure")
        self.assertEqual(link.get("href"), "https://example.org/boden.zip")
        self.assertEqual(link.get("type"), "application/zip")
        self.assertEqual(link.get("hreflang"), "de")

    def test_entry_children_follow_the_element_order_table(self):
        entry = self.root.find("./atom:entry", NS)
        self.assertEqual(
            [etree.QName(el).localname for el in entry],
            ["title", "id", "link", "updated", "box", "summary"])

    def test_a_none_value_is_not_written(self):
        # Gewässer declares no extent and no summary: no box, no summary
        entry = self.root.findall("./atom:entry", NS)[2]
        self.assertIsNone(entry.find("./georss:box", NS))
        self.assertIsNone(entry.find("./atom:summary", NS))

    def test_a_source_without_representations_answers_no_link(self):
        # the mapper invents no link: no representations, no atom:link
        empty = feed_rows(
            [descriptor("uuid-3", "Ohne Link", [DownloadSource(
                source_id="src-leer", url="https://example.org/leer",
                origin="ONLINE_LINK", enumeration=Enumeration.DIRECT,
                representations=())])],
            feed_id="urn:uuid:feed-2", title="Leer",
            updated="2027-01-01T00:00:00Z")
        xml = write_feed(empty).serialize_document()
        root = etree.fromstring(xml)
        self.assertEqual(len(root.findall("./atom:entry/atom:link", NS)), 0)


class AtomFeedRoundTripTests(SimpleTestCase):
    """The same config reads the generated feed back, unchanged."""

    def setUp(self):
        self.rows = representative_rows()
        self.xml = write_feed(self.rows).serialize_document()

    def read_back(self, xml=None):
        mapper = XmlMapper(xml if xml is not None else self.xml,
                           ATOM_FEED_MAPPING, cache=LocalXmlCache())
        return mapper.mapped_values()

    def test_generated_feed_reads_back_as_the_rows_it_was_written_from(self):
        self.assertEqual(self.read_back(), {"feed": self.rows})

    def test_writing_the_same_rows_again_is_byte_stable(self):
        again = write_feed(self.rows, xml=self.xml).serialize_document()
        self.assertEqual(again, self.xml)

    def test_writing_back_what_was_read_is_semantically_neutral(self):
        rows = self.read_back()["feed"]
        out = write_feed(rows, xml=self.xml).serialize_document()
        self.assertEqual(c14n(out), c14n(self.xml))

    def test_content_the_config_does_not_map_keeps_its_bytes(self):
        # a feed-level element no field names (the writer's own generator)
        # survives the write untouched
        root = etree.fromstring(feed_skeleton())
        generator = etree.SubElement(root, f"{{{ATOM}}}generator")
        generator.set("uri", "https://example.org/writer")
        generator.text = "mrmap writer"
        xml = etree.tostring(root)
        out = write_feed(self.rows, xml=xml).serialize_document()
        written = etree.fromstring(out)
        self.assertEqual(
            c14n(etree.tostring(written.find("./atom:generator", NS))),
            c14n(etree.tostring(etree.fromstring(xml).find(
                "./atom:generator", NS))))
        # and it keeps its schema position: before the mapped entries
        children = [etree.QName(el).localname for el in written]
        self.assertLess(children.index("generator"), children.index("entry"))


class AtomFeedConfigIsDataTests(SimpleTestCase):
    """The config holds no code: nothing in it could fetch or invent."""

    def test_every_field_is_a_plain_path_or_a_nested_value_spec(self):
        for spec in (FEED, ENTRIES, DOWNLOAD_LINKS):
            self.assertIs(spec["_values"], True)
            for field_spec in spec["fields"].values():
                if isinstance(field_spec, dict):
                    self.assertIs(field_spec["_values"], True)
                else:
                    self.assertIsInstance(field_spec, str)

    def test_the_config_names_no_parser(self):
        # a parser is the mapper's only executable hook; without one the
        # feed write is pure data placement - no HTTP, no model, no guess
        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    self.assertNotIn("parser", key)
                    walk(value)
            elif isinstance(node, (list, tuple)):
                for value in node:
                    walk(value)
        walk(ATOM_FEED_MAPPING)
