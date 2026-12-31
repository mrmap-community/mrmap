"""The one rdflib model-to-graph serialisation of dataset records (#1898).

``registry.dcat.graph.DcatGraphBuilder`` turns exportable dataset metadata
records into the DCAT-AP.de graph which is the single semantic answer of
the platform -- derived from the acceptance criteria and the authoritative
contracts (the profile decisions D1/D2 of
``docs/source/development/dcat-consumer-standards-decision.rst``, the
GeoDCAT-AP 3.1.0 encodings, the selection policy of #1897):

* the same records in any order build one and the same graph, judged by
  rdflib graph isomorphism, and duplicated records collapse;
* literals carry the datatypes of the profile, titles and abstracts stay
  untagged (the model keeps no language for them) and the persisted
  languages answer the EU language authority URIs;
* the extent is longitude/latitude WKT in CRS84 whatever srid it was
  persisted in, and an unknown extent is omitted with a diagnostic --
  never a world bbox;
* every mandated term the registry cannot answer is reported as a
  diagnostic instead of being invented (publisher, license, contact,
  language, theme, extent);
* all serialisation formats are faithful views of the one graph;
* the four representative catalogue cases (LVermGeo, Prüm, Mainz,
  Landesforsten) build the graph their persisted metadata dictates.
"""
from datetime import datetime, timezone
import re
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.gis.geos import GEOSGeometry, MultiPolygon, Polygon
from django.test import TestCase
from rdflib import Graph, Literal, URIRef
from rdflib.namespace import DCAT, DCTERMS, FOAF, RDF, RDFS, SKOS, XSD
from accounts.models.groups import Organization
from registry.dcat import (DcatGraphBuilder, DcatMappingError,
                           DcatTermDiagnostic, build_catalog_graph,
                           build_record_graph)
from registry.dcat import graph as dcat_graph
from registry.models.metadata import (IsoCategory, Keyword, Language,
                                      MetadataContact, TimeExtent)
from tests.django.registry.tests_dcat_selection import DcatFixtures

BASE = "https://geo.example.de"
STAMP = datetime(2024, 5, 3, 10, 0, tzinfo=timezone.utc)
GEOMETRY_TERM = "http://www.opengis.net/ont/geosparql#wktLiteral"
CRS84 = URIRef("http://www.opengis.net/def/crs/OGC/1.3/CRS84")
FREQ = "http://publications.europa.eu/resource/authority/frequency/"
LANG = "http://publications.europa.eu/resource/authority/language/"
DATA_THEME = "http://publications.europa.eu/resource/authority/data-theme/"
INSPIRE = "http://inspire.ec.europa.eu/theme/"
VCARD_FN = URIRef("http://www.w3.org/2006/vcard/ns#fn")
VCARD_KIND = URIRef("http://www.w3.org/2006/vcard/ns#Kind")
VCARD_HAS_EMAIL = URIRef("http://www.w3.org/2006/vcard/ns#hasEmail")
VCARD_HAS_TELEPHONE = URIRef("http://www.w3.org/2006/vcard/ns#hasTelephone")
VCARD_HAS_ADDRESS = URIRef("http://www.w3.org/2006/vcard/ns#hasAddress")


class GraphFixtures(DcatFixtures):
    """The fixture parts a DCAT graph is asserted over, on top of #1897."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # ``value`` is the numeric primary key of the choice models; the
        # codes are UpdateFrequencyChoices/LanguageChoices/CategoryChoices
        # values, never the label text. The rows are seeded by the
        # post_migrate sync of ``create_choice_model_entries``, so they are
        # asked for - creating them again would collide with the key.
        cls.german = Language.objects.get(value=110)  # ger
        cls.english = Language.objects.get(value=127)  # eng
        cls.environment = IsoCategory.objects.get(value=7)  # environment
        cls.boundaries = IsoCategory.objects.get(value=3)  # boundaries

    def dcat_record(self, **kwargs):
        kwargs.setdefault("date_stamp", STAMP)
        record = self.record(**kwargs)
        # the graph reads the persisted identity: resource_identifier is
        # a database generated field, so the exporter only ever sees it
        # filled -- reload it the way the selection queryset delivers it
        record.refresh_from_db()
        return record

    def rich_record(self, **kwargs):
        """A record which can answer every mandatory term of the profile."""
        # the caller's abstract wins: a hard coded kwarg here would collide
        # with a caller passing one (TypeError: multiple values for 'abstract')
        kwargs.setdefault("abstract", "Ein Datensatz.")
        record = self.dcat_record(**kwargs)
        record.languages.add(self.german)
        record.keywords.add(self.keyword("Bergbau"))
        record.categories.add(self.environment)
        record.licence = self.open_licence
        record.save(mark_customized=False)
        return record

    def keyword(self, text):
        keyword, _ = Keyword.objects.get_or_create(keyword=text)
        return keyword

    def with_extent(self, record, west=6.8, south=50.1, east=7.3,
                    north=50.9):
        """Persist an extent the way the mapper does: normalised to 3857."""
        polygon = Polygon(((west, south), (west, north), (east, north),
                           (east, south), (west, south)))
        multipolygon = MultiPolygon(polygon, srid=4326)
        multipolygon.transform(3857)
        record.bounding_geometry = multipolygon
        record.save(mark_customized=False)
        return record

    def builder(self):
        return DcatGraphBuilder(base_url=BASE)

    def objects_of(self, graph, subject, predicate):
        return set(graph.objects(subject, predicate))


class CatalogueStructureTests(GraphFixtures, TestCase):
    """Catalogue, dataset and catalogue record are one deterministic shape."""

    def setUp(self):
        self.record_a = self.rich_record(code="alpha")
        self.published(self.record_a)
        self.record_b = self.rich_record(code="beta")
        self.published(self.record_b)

    def test_the_same_records_in_any_order_build_one_and_the_same_graph(self):
        records = [self.record_a, self.record_b]
        graph_one, diagnostics_one = build_catalog_graph(
            records, base_url=BASE)
        graph_two, diagnostics_two = build_catalog_graph(
            list(reversed(records)), base_url=BASE)

        self.assertTrue(graph_one.isomorphic(graph_two))
        self.assertEqual(diagnostics_one, diagnostics_two)

    def test_duplicated_records_collapse_to_the_same_graph(self):
        graph_once, _ = build_catalog_graph(
            [self.record_a, self.record_b], base_url=BASE)
        graph_doubled, _ = build_catalog_graph(
            [self.record_a, self.record_b, self.record_a, self.record_a],
            base_url=BASE)

        self.assertTrue(graph_once.isomorphic(graph_doubled))

    def test_records_of_one_dataset_identity_share_the_dataset_node(self):
        """The Prüm situation: two services deliver one dataset."""
        # one dataset identity (code_space + code) answered by two
        # persisted records -- the database keeps file_identifier unique
        delivered = self.rich_record(
            code=self.record_a.code,
            file_identifier="de.mrmap.alpha-via-wfs")
        self.published(delivered, curated=False)

        graph, _ = build_catalog_graph(
            [self.record_a, delivered, self.record_b], base_url=BASE)
        dataset = self.builder().dataset_uri(self.record_a)

        dataset_nodes = [
            subject for subject in graph.subjects(RDF.type, DCAT.Dataset)]
        self.assertEqual(len(dataset_nodes), 2)  # a(+delivered) and b
        self.assertIn(dataset, dataset_nodes)
        self.assertEqual(
            graph.value(dataset, DCTERMS.title), Literal("DCAT dataset"))

    def test_catalogue_record_pages_are_the_api_route_of_the_record(self):
        graph, _ = build_catalog_graph([self.record_a], base_url=BASE)
        catalog = self.builder().catalog_uri()
        catalog_record = self.builder().catalog_record_uri(self.record_a)

        self.assertIn(catalog_record, self.objects_of(
            graph, catalog, DCAT.record))
        self.assertEqual(
            self.objects_of(graph, catalog_record, FOAF.primaryTopic),
            {self.builder().dataset_uri(self.record_a)})
        self.assertEqual(
            self.objects_of(graph, catalog_record, FOAF.page),
            {catalog_record})
        self.assertEqual(
            self.objects_of(graph, catalog_record, DCTERMS.isVersionOf),
            {self.builder().dataset_uri(self.record_a)})
        self.assertEqual(
            graph.value(catalog, DCTERMS.identifier),
            Literal("geo.example.de"))

    def test_the_single_record_view_is_the_catalogues_view_of_that_record(self):
        catalog_graph, _ = build_catalog_graph([self.record_a], base_url=BASE)
        record_graph, _ = build_record_graph(self.record_a, base_url=BASE)

        self.assertTrue(catalog_graph.isomorphic(record_graph))

    def test_missing_base_url_is_an_error_not_an_invented_iri(self):
        with self.assertRaises(DcatMappingError):
            DcatGraphBuilder(base_url="")
        with self.assertRaises(DcatMappingError):
            DcatGraphBuilder(base_url="   ")

    def test_a_host_only_base_is_completed_with_the_external_scheme(self):
        with patch.object(dcat_graph, "MRMAP_DCAT_DEFAULT_SCHEME", "https"):
            builder = DcatGraphBuilder(base_url="geo.example.de")
        self.assertEqual(builder.base_url, "https://geo.example.de")
        self.assertTrue(str(self.builder().dataset_uri(self.record_a))
                        .startswith("https://geo.example.de/backend/dataset/"))

    def test_the_deployment_named_catalog_publisher_publishes_the_catalogue(self):
        self.with_extent(self.record_a)  # no extent defect either
        with patch.object(dcat_graph, "MRMAP_DCAT_PUBLISHER_ORGANIZATION",
                          "DCAT org"):
            graph, diagnostics = build_catalog_graph(
                [self.record_a], base_url=BASE)
        catalog = self.builder().catalog_uri()
        publishers = self.objects_of(graph, catalog, DCTERMS.publisher)
        self.assertEqual(len(publishers), 1)
        publisher = next(iter(publishers))
        self.assertIn(str(self.organization.pk), str(publisher))
        self.assertEqual(self.objects_of(graph, publisher, FOAF.name),
                         {Literal("DCAT org")})
        self.assertEqual(diagnostics, ())

    def test_a_named_catalog_publisher_the_registry_does_not_hold_raises(self):
        with patch.object(dcat_graph, "MRMAP_DCAT_PUBLISHER_ORGANIZATION",
                          "Nirgends Org"):
            with self.assertRaises(DcatMappingError):
                build_catalog_graph([self.record_a], base_url=BASE)


class LiteralTermTests(GraphFixtures, TestCase):
    """Literals, datatypes and URIs follow the profile, never a guess."""

    def setUp(self):
        self.dataset_record = self.rich_record(
            code="lvermgeo", title="ALB NRW",
            abstract="Amtliches Liegenschaftsband.")
        self.dataset_record.languages.set([self.german, self.english])
        self.dataset_record.categories.add(self.boundaries)
        self.dataset_record.keywords.add(
            self.keyword("Liegenschaftskataster"))
        self.dataset_record.update_frequency_code = 6  # MONTHLY
        self.dataset_record.save(mark_customized=False)
        self.published(self.dataset_record)
        self.graph, self.diagnostics = build_catalog_graph(
            [self.dataset_record], base_url=BASE)
        self.dataset = self.builder().dataset_uri(self.dataset_record)

    def test_title_and_description_are_plain_unlanguage_tagged_literals(self):
        title = self.graph.value(self.dataset, DCTERMS.title)
        self.assertEqual(title, Literal("ALB NRW"))
        self.assertIsNone(title.language)
        self.assertIsNone(title.datatype)
        self.assertEqual(
            self.graph.value(self.dataset, DCTERMS.description),
            Literal("Amtliches Liegenschaftsband."))

    def test_the_resource_identifier_is_the_dataset_identifier(self):
        identifier = self.graph.value(self.dataset, DCTERMS.identifier)
        self.assertEqual(identifier,
                         Literal(str(self.dataset_record.resource_identifier)))
        self.assertIn("lvermgeo", str(identifier))

    def test_languages_are_the_eu_authority_uris_not_invented_tags(self):
        # the MDR authority is named by the uppercase ISO 639-2/B code --
        # never by the numeric primary key of the choice model
        self.assertEqual(self.objects_of(self.graph, self.dataset,
                                         DCTERMS.language),
                         {URIRef(f"{LANG}GER"), URIRef(f"{LANG}ENG")})
        self.assertEqual(
            self.objects_of(self.graph, URIRef(f"{LANG}GER"), RDFS.label),
            {Literal(self.german.get_label())})

    def test_dates_are_xsd_datetime_literals_on_dataset_and_record(self):
        issued = self.graph.value(self.dataset, DCTERMS.issued)
        self.assertEqual(issued.datatype, XSD.dateTime)
        self.assertEqual(str(issued), STAMP.isoformat())
        self.assertEqual(self.graph.value(self.dataset, DCTERMS.modified),
                         issued)
        catalog_record = self.builder().catalog_record_uri(
            self.dataset_record)
        self.assertEqual(
            self.graph.value(catalog_record, DCTERMS.modified), issued)

    def test_frequency_crosswalks_to_the_eu_frequency_authority(self):
        self.assertEqual(self.objects_of(self.graph, self.dataset,
                                         DCTERMS.accrualPeriodicity),
                         {URIRef(f"{FREQ}MONTHLY")})

    def test_an_unknown_frequency_code_emits_no_accrual_periodicity(self):
        self.dataset_record.update_frequency_code = None
        self.dataset_record.save(mark_customized=False)
        graph, _ = build_catalog_graph([self.dataset_record], base_url=BASE)

        self.assertEqual(self.objects_of(graph, self.dataset,
                                         DCTERMS.accrualPeriodicity), set())

    def test_keywords_are_literals_and_themes_the_nal_concepts(self):
        self.assertEqual(self.objects_of(self.graph, self.dataset,
                                         DCAT.keyword),
                         {Literal("Bergbau"),
                          Literal("Liegenschaftskataster")})
        # GeoDCAT-AP 3.1.0 demands the data-theme NAL; the INSPIRE theme of
        # the same pinned alignment comes along additionally
        self.assertEqual(
            self.objects_of(self.graph, self.dataset, DCAT.theme),
            {URIRef(f"{DATA_THEME}ENVI"), URIRef(f"{INSPIRE}ps"),
             URIRef(f"{DATA_THEME}GOVE"), URIRef(f"{DATA_THEME}SOCI"),
             URIRef(f"{INSPIRE}au"), URIRef(f"{INSPIRE}su")})
        self.assertEqual(
            self.objects_of(self.graph, URIRef(f"{DATA_THEME}ENVI"),
                            SKOS.prefLabel),
            {Literal("ENVI")})

    def test_a_category_without_alignment_is_reported_not_invented(self):
        record = self.rich_record(code="unthemed")
        record.categories.clear()
        record.categories.add(IsoCategory.objects.get(value=6))  # elevation
        record.save(mark_customized=False)
        self.published(record)

        graph, diagnostics = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)

        # elevation has no counterpart in the pinned alignments: no theme
        # at all, rather than an invented one
        self.assertEqual(
            self.objects_of(graph, dataset, DCAT.theme), set())
        unmapped = [
            diagnostic for diagnostic in diagnostics
            if diagnostic.defect == DcatTermDiagnostic.THEME_UNMAPPED]
        self.assertEqual(len(unmapped), 1)
        self.assertEqual(unmapped[0].subject_iri, str(dataset))

    def test_the_open_data_licence_is_a_stable_license_document(self):
        licence_node = self.objects_of(self.graph, self.dataset,
                                       DCTERMS.license)
        self.assertEqual(len(licence_node), 1)
        node = next(iter(licence_node))
        self.assertIn(str(self.open_licence.pk), str(node))
        self.assertIn((node, RDF.type, DCTERMS.LicenseDocument), self.graph)
        self.assertEqual(self.objects_of(self.graph, node, RDFS.label),
                         {Literal("Open")})

    def test_the_publisher_is_the_evidence_owner_of_the_selection_policy(self):
        publisher = self.objects_of(self.graph, self.dataset,
                                    DCTERMS.publisher)
        self.assertEqual(len(publisher), 1)
        node = next(iter(publisher))
        self.assertIn(str(self.organization.pk), str(node))
        self.assertEqual(self.objects_of(self.graph, node, RDF.type),
                         {FOAF.Organization})
        self.assertEqual(self.objects_of(self.graph, node, FOAF.name),
                         {Literal("DCAT org")})
        self.assertEqual(self.objects_of(self.graph, self.dataset,
                                         DCTERMS.creator), {node})

    def test_contacts_answer_the_persisted_metadata_contacts_once(self):
        contacts = self.objects_of(self.graph, self.dataset,
                                   DCAT.contactPoint)
        self.assertEqual(len(contacts), 1)  # one contact for both roles
        contact = next(iter(contacts))
        self.assertEqual(self.objects_of(self.graph, contact, VCARD_FN),
                         {Literal("DCAT contact")})

    def test_a_language_without_a_label_is_omitted_not_guessed(self):
        labels = {self.german.value: "ger", self.english.value: ""}
        with patch.object(Language, "get_label",
                          lambda self: labels[self.value]):
            graph, diagnostics = build_catalog_graph(
                [self.dataset_record], base_url=BASE)
        # the empty label is skipped, never completed by a guess; the other
        # language still answers and the term is not reported as missing
        self.assertEqual(
            self.objects_of(graph, self.dataset, DCTERMS.language),
            {URIRef(f"{LANG}GER")})
        self.assertNotIn(DcatTermDiagnostic.MISSING_LANGUAGE,
                         {diagnostic.defect for diagnostic in diagnostics})

    def test_a_record_without_any_mandatory_answer_reports_never_invents(self):
        bare = self.record(code="bare", title="   ", abstract="")
        # the column is NOT NULL, so the missing date stamp is answered on
        # the in-memory instance the builder reads, never on the persisted row
        bare.date_stamp = None
        self.published(bare)
        graph, diagnostics = build_catalog_graph([bare], base_url=BASE)
        dataset = self.builder().dataset_uri(bare)
        catalog_record = self.builder().catalog_record_uri(bare)

        defects = {diagnostic.defect for diagnostic in diagnostics}
        self.assertEqual(defects, {
            DcatTermDiagnostic.MISSING_TITLE,
            DcatTermDiagnostic.MISSING_DESCRIPTION,
            DcatTermDiagnostic.MISSING_DATE_STAMP,
            DcatTermDiagnostic.MISSING_LANGUAGE,
            DcatTermDiagnostic.MISSING_KEYWORDS,
            DcatTermDiagnostic.THEME_MISSING,
            DcatTermDiagnostic.UNKNOWN_EXTENT,
            DcatTermDiagnostic.MISSING_LICENSE,
            DcatTermDiagnostic.CATALOG_MISSING_PUBLISHER,
        })
        for diagnostic in diagnostics:
            if diagnostic.defect == (
                    DcatTermDiagnostic.CATALOG_MISSING_PUBLISHER):
                continue
            self.assertEqual(diagnostic.record_id, str(bare.pk))
            self.assertIn(diagnostic.subject_iri,
                          {str(dataset), str(catalog_record)})
        self.assertIsNone(graph.value(dataset, DCTERMS.title))
        self.assertIsNone(graph.value(dataset, DCTERMS.license))
        self.assertEqual(self.objects_of(graph, dataset, DCAT.theme), set())
        # the record's date stamp is absent on the catalogue record too
        self.assertIsNone(graph.value(catalog_record, DCTERMS.modified))

    def test_the_catalogue_reports_an_unconfigured_publisher(self):
        _, diagnostics = build_catalog_graph(
            [self.dataset_record], base_url=BASE)
        catalogue_defects = [
            diagnostic for diagnostic in diagnostics
            if diagnostic.defect
            == DcatTermDiagnostic.CATALOG_MISSING_PUBLISHER]
        self.assertEqual(len(catalogue_defects), 1)
        self.assertEqual(
            catalogue_defects[0].subject_iri,
            str(self.builder().catalog_uri()))


class VCardTermTests(GraphFixtures, TestCase):
    """vCard contact points and organization nodes answer what is stored."""

    def test_a_contact_answers_with_person_name_email_and_phone(self):
        contact = MetadataContact.objects.create(
            person_name="Katharina Meier", email="katrin@example.de",
            phone="+49 211 9111 3000")
        record = self.rich_record(code="vcard-contact")
        record.dataset_contact = contact
        record.metadata_contact = contact
        record.save(mark_customized=False)
        self.published(record)

        graph, _ = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        nodes = self.objects_of(graph, dataset, DCAT.contactPoint)
        self.assertEqual(len(nodes), 1)
        node = next(iter(nodes))
        self.assertEqual(self.objects_of(graph, node, RDF.type),
                         {VCARD_KIND})
        # the name is empty, so the person name answers vcard:fn
        self.assertEqual(self.objects_of(graph, node, VCARD_FN),
                         {Literal("Katharina Meier")})
        self.assertEqual(self.objects_of(graph, node, VCARD_HAS_EMAIL),
                         {URIRef("mailto:katrin@example.de")})
        self.assertEqual(self.objects_of(graph, node, VCARD_HAS_TELEPHONE),
                         {URIRef("tel:+49 211 9111 3000")})

    def test_a_contact_without_any_answer_is_the_bare_vcard_kind(self):
        # the fully blank contact is the one row every migration TransactionTestCase
        # commits into the shared parallel database, so the manager's default-filled
        # get_or_create reuses it instead of colliding with its unique constraint
        contact = MetadataContact.objects.get_or_create()[0]
        record = self.rich_record(code="bare-contact")
        record.dataset_contact = contact
        record.metadata_contact = contact
        record.save(mark_customized=False)
        self.published(record)

        graph, _ = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        nodes = self.objects_of(graph, dataset, DCAT.contactPoint)
        self.assertEqual(len(nodes), 1)
        node = next(iter(nodes))
        # nothing to say about the contact: only its type is ever emitted
        self.assertEqual(self.objects_of(graph, node, RDF.type),
                         {VCARD_KIND})
        for predicate in (VCARD_FN, VCARD_HAS_EMAIL, VCARD_HAS_TELEPHONE,
                          VCARD_HAS_ADDRESS):
            self.assertEqual(self.objects_of(graph, node, predicate), set())

    def test_a_record_without_any_contact_reports_the_missing_contact(self):
        # the dataset contact column is NOT NULL, so the missing contact is
        # answered on the in-memory instance the builder reads, never on the
        # persisted row
        record = self.rich_record(code="no-contact")
        record.dataset_contact = None
        record.metadata_contact = None

        graph, diagnostics = build_record_graph(record, base_url=BASE)
        dataset = self.builder().dataset_uri(record)

        contacts = [diagnostic for diagnostic in diagnostics
                    if diagnostic.defect == DcatTermDiagnostic.MISSING_CONTACT]
        # one report for the dataset, never one per contact role
        self.assertEqual(len(contacts), 1)
        self.assertEqual(contacts[0].record_id, str(record.pk))
        self.assertEqual(contacts[0].subject_iri, str(dataset))
        self.assertEqual(contacts[0].term, "dcat:contactPoint")
        # nothing is invented in place of the missing contact
        self.assertEqual(
            self.objects_of(graph, dataset, DCAT.contactPoint), set())

    def test_the_publisher_organisation_answers_its_contact_block(self):
        organization = Organization.objects.create(
            name="Bezirksregierung Düsseldorf",
            person_name="Amtsleitung", email="post@brd.nrw.de",
            phone="+49 211 6110", address="Brüsseler Platz 1",
            postal_code="40221", city="Düsseldorf",
            state_or_province="NRW", country="DE")
        record = self.rich_record(code="org-contact")
        self.published(record, organization=organization)

        graph, _ = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        publisher = self.builder().organization_uri(organization)
        self.assertEqual(
            self.objects_of(graph, dataset, DCTERMS.publisher),
            {URIRef(publisher)})
        self.assertEqual(self.objects_of(graph, publisher, VCARD_FN),
                         {Literal("Amtsleitung")})
        self.assertEqual(self.objects_of(graph, publisher, VCARD_HAS_EMAIL),
                         {URIRef("mailto:post@brd.nrw.de")})
        self.assertEqual(self.objects_of(graph, publisher,
                                         VCARD_HAS_TELEPHONE),
                         {URIRef("tel:+49 211 6110")})
        # the structured address is the non-empty parts, one per line
        self.assertEqual(
            self.objects_of(graph, publisher, VCARD_HAS_ADDRESS),
            {Literal("Brüsseler Platz 1\n40221\nDüsseldorf\nNRW\nDE")})


class GeometryTests(GraphFixtures, TestCase):
    """The extent is real geometry in CRS84 or it is omitted."""

    def test_the_extent_is_transformed_to_lon_lat_wkt_in_crs84(self):
        record = self.rich_record(code="lvermgeo-extent")
        self.with_extent(record)  # persisted in web mercator
        self.published(record)

        graph, diagnostics = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        extents = self.objects_of(graph, dataset, DCTERMS.spatial)
        self.assertEqual(len(extents), 1)
        extent = next(iter(extents))

        geometry = next(iter(self.objects_of(
            graph, extent, URIRef("http://www.w3.org/ns/locn#geometry"))))
        self.assertEqual(geometry.datatype, URIRef(GEOMETRY_TERM))
        text = str(geometry)
        # GeoSPARQL demands the CRS inside the literal, which fixes the
        # longitude/latitude order of CRS84
        self.assertTrue(
            re.match(rf"^<{CRS84}> (MULTI)?POLYGON", text), text)
        lon, lat = (float(value) for value in re.findall(
            r"-?\d+(?:\.\d+)?", text[text.index("POLYGON"):])[:2])
        self.assertAlmostEqual(lon, 6.8, places=4)
        self.assertAlmostEqual(lat, 50.1, places=4)
        bbox = next(iter(self.objects_of(graph, extent, DCAT.bbox)))
        self.assertEqual(bbox.datatype, URIRef(GEOMETRY_TERM))
        self.assertTrue(str(bbox).startswith(f"<{CRS84}> POLYGON"))
        self.assertNotIn(DcatTermDiagnostic.UNKNOWN_EXTENT,
                         {d.defect for d in diagnostics})

    def test_an_unknown_extent_is_omitted_never_a_world_bbox(self):
        record = self.rich_record(code="landesforsten")
        self.published(record)

        graph, diagnostics = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)

        self.assertEqual(self.objects_of(graph, dataset, DCTERMS.spatial),
                         set())
        literals = [text for _s, _p, text in graph.triples((None, None, None))
                    if isinstance(text, Literal)]
        self.assertFalse([
            literal for literal in literals
            if "POLYGON((-180" in str(literal) or "90 -90" in str(literal)])
        self.assertIn(DcatTermDiagnostic.UNKNOWN_EXTENT,
                      {diagnostic.defect for diagnostic in diagnostics})

    def test_geometry_without_srid_is_unknown_not_guessed(self):
        # the persisted extent is Web Mercator by contract; a geometry
        # without an srid cannot be transformed and must stay unknown.
        # srid 0 is the "no CRS at all" of a geometry: GDAL would assume
        # lon/lat on the transform, the guess the profile forbids as much
        # as a world bbox.
        #
        # The guard is asked about at the seam which owns the decision. It
        # cannot be asked of a model instance: bounding_geometry is a
        # MultiPolygonField which declares no srid, so Django's field
        # default of 4326 arrives on every geometry handed to the instance
        # (witness below). Only an in-memory geometry can be without a CRS
        # at all, which is also the only shape the exporter meets besides a
        # persisted one.
        geometry = GEOSGeometry(
            "MULTIPOLYGON (((6 50, 7 50, 7 51, 6 51, 6 50)))")
        geometry.srid = 0
        self.assertFalse(geometry.srid)
        self.assertIsNone(self.builder()._geometry_wkt(
            SimpleNamespace(bounding_geometry=geometry)))
        # the very same coordinates do answer with an extent once the CRS
        # is known: the missing srid is the only reason for the unknown
        self.assertIsNotNone(self.builder()._geometry_wkt(
            SimpleNamespace(bounding_geometry=GEOSGeometry(
                geometry.wkt, srid=4326))))

        # the witness for why the model cannot be asked: the srid the field
        # declares wins over the one the geometry carries, so an instance
        # always reports a CRS and never answers "unknown"
        record = self.dcat_record()
        record.bounding_geometry = GEOSGeometry(geometry.wkt, srid=0)
        self.assertEqual(record.bounding_geometry.srid, 4326)

        # the same answer for the record the catalogue is built from, taken
        # from the term's own builder: no spatial node, one diagnostic which
        # names this record and the dataset node it belongs to
        builder = self.builder()
        dataset = builder.dataset_uri(record)
        graph = Graph()
        diagnostics = []
        builder._spatial(
            graph,
            SimpleNamespace(pk=str(record.pk), bounding_geometry=geometry),
            dataset, diagnostics)
        self.assertEqual(
            self.objects_of(graph, dataset, DCTERMS.spatial), set())
        defects = [diagnostic for diagnostic in diagnostics
                   if diagnostic.defect == DcatTermDiagnostic.UNKNOWN_EXTENT]
        # exactly one report, naming this record and its dataset node
        self.assertEqual(len(defects), 1)
        self.assertEqual(defects[0].record_id, str(record.pk))
        self.assertEqual(defects[0].subject_iri, str(dataset))
        self.assertEqual(defects[0].term, "dcat:spatial/resolvedAtLeastTo")

    def test_initially_empty_geometry_is_omitted_as_unknown(self):
        record = self.dcat_record()
        record.bounding_geometry = GEOSGeometry(
            "MULTIPOLYGON EMPTY", srid=4326)
        graph, diagnostics = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        self.assertEqual(
            self.objects_of(graph, dataset, DCTERMS.spatial), set())
        defects = [diagnostic.defect for diagnostic in diagnostics
                   if diagnostic.defect == DcatTermDiagnostic.UNKNOWN_EXTENT]
        self.assertEqual(len(defects), 1)

    def test_geometry_empty_after_transform_is_unknown(self):
        # a geometry which only collapses during the CRS transform must
        # not serialise either -- the empty check runs again afterwards.
        # The stand-in reports emptiness by the srid the transform leaves
        # behind, so the pre-transform check stays truthful.
        record = self.dcat_record()
        record.bounding_geometry = GEOSGeometry(
            "MULTIPOLYGON (((667737 6446275, 778000 6446275, "
            "778000 6557000, 667737 6557000, 667737 6446275)))", srid=3857)

        def collapsed(self):
            return self.srid == 4326

        with patch.object(GEOSGeometry, "empty", property(collapsed)):
            graph, diagnostics = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        self.assertEqual(
            self.objects_of(graph, dataset, DCTERMS.spatial), set())
        defects = [diagnostic.defect for diagnostic in diagnostics
                   if diagnostic.defect == DcatTermDiagnostic.UNKNOWN_EXTENT]
        self.assertEqual(len(defects), 1)

    def test_temporal_extents_become_dcterms_temporal(self):
        record = self.rich_record(code="pruem-time")
        self.published(record)
        first = TimeExtent.objects.create(
            begin=datetime(2020, 1, 1, tzinfo=timezone.utc),
            end=datetime(2020, 12, 31, tzinfo=timezone.utc))
        single = TimeExtent.objects.create(
            begin=datetime(2021, 6, 1, tzinfo=timezone.utc),
            end=datetime(2021, 6, 1, tzinfo=timezone.utc))
        record.time_extents.set([first, single])

        graph, _ = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        extents = self.objects_of(graph, dataset, DCTERMS.temporal)
        self.assertEqual(len(extents), 2)

        starts = set()
        ends = set()
        for extent in extents:
            start = graph.value(extent, DCAT.startDate)
            end = graph.value(extent, DCAT.endDate)
            self.assertEqual(start.datatype, XSD.date)
            self.assertEqual(end.datatype, XSD.date)
            starts.add(str(start))
            ends.add(str(end))
        self.assertEqual(starts, {"2020-01-01", "2021-06-01"})
        self.assertEqual(ends, {"2020-12-31", "2021-06-01"})


class SingleGraphTests(GraphFixtures, TestCase):
    """Every format is a view of the one graph, never a second mapping."""

    def test_every_serialisation_format_round_trips_the_one_graph(self):
        record = self.rich_record(code="format-roundtrip")
        self.with_extent(record)
        record.keywords.add(self.keyword("Gewässer"))
        self.published(record)
        graph, _ = build_catalog_graph([record], base_url=BASE)

        for serialisation_format in ("turtle", "xml", "json-ld"):
            with self.subTest(format=serialisation_format):
                text = DcatGraphBuilder(base_url=BASE).serialise(
                    graph, format=serialisation_format)
                reparsed = Graph()
                reparsed.parse(data=text, format=serialisation_format)
                self.assertTrue(graph.isomorphic(reparsed))

    def test_the_builder_walks_the_record_set_exactly_once(self):
        """One build is one pass: no per-term re-iteration of the records."""
        records = []
        for index in range(4):
            record = self.rich_record(code=f"bounded-{index}")
            self.with_extent(record)
            self.published(record)
            records.append(record)

        passes = []

        class CountedList(list):
            def __iter__(self):
                passes.append(1)
                return super().__iter__()

        graph, _ = self.builder().build(CountedList(records))

        self.assertEqual(passes, [1])
        self.assertGreater(len(graph), 0)


class MappingAuthorityTests(GraphFixtures, TestCase):
    """The mapper inventory is the sole mapping authority."""

    def test_the_inventory_guard_passes_against_the_shipped_mapper(self):
        dcat_graph.assert_mapper_inventory()  # must not raise

    def test_a_renamed_mapping_source_raises_instead_of_dropping_a_term(self):
        drifted = frozenset(
            dcat_graph.MAPPED_SOURCE_NAMES | {"bounding_geometrie"})
        with patch.object(dcat_graph, "MAPPED_SOURCE_NAMES", drifted):
            with self.assertRaises(DcatMappingError):
                build_catalog_graph([], base_url=BASE)


class RepresentativeCasesTests(GraphFixtures, TestCase):
    """The four catalogue cases build the graph their data dictates.

    Deterministic stand-ins of the production captures (DCAT-1): LVermGeo
    answers everything, Prüm delivers a second record of one dataset
    identity, Mainz is missing publisher and license, Landesforsten has no
    extent. They are built from the ORM the tests own, not from downloaded
    documents.
    """

    def build_case(self, record):
        self.published(record)
        return build_catalog_graph([record], base_url=BASE)

    def test_lvermgeo_case_answers_the_full_mandatory_shape(self):
        record = self.rich_record(
            code="lvermgeo-alkis", title="ALKIS",
            abstract="Amtliches Liegenschaftsinformationssystem.")
        record.update_frequency_code = 9  # ANNUALLY
        record.save(mark_customized=False)
        self.with_extent(record, west=6.0, south=50.7, east=7.7, north=51.5)

        graph, diagnostics = self.build_case(record)
        dataset = self.builder().dataset_uri(record)

        self.assertEqual(
            {diagnostic.defect for diagnostic in diagnostics},
            {DcatTermDiagnostic.CATALOG_MISSING_PUBLISHER})
        for term in (DCTERMS.title, DCTERMS.description, DCTERMS.identifier,
                     DCTERMS.language, DCTERMS.issued, DCTERMS.license,
                     DCTERMS.publisher, DCTERMS.spatial):
            self.assertIsNotNone(graph.value(dataset, term), term)
        self.assertEqual(self.objects_of(graph, dataset,
                                         DCTERMS.accrualPeriodicity),
                         {URIRef(f"{FREQ}ANNUAL")})

    def test_pruem_case_keeps_one_dataset_node_for_both_deliveries(self):
        # one dataset delivered by two services: one identity
        # (code_space + code), two records with their own file identifiers
        first = self.rich_record(
            code="pruem", file_identifier="de.mrmap.pruem-wms")
        second = self.rich_record(
            code="pruem", file_identifier="de.mrmap.pruem-wfs")
        self.published(first)

        graph, _ = build_catalog_graph([first, second], base_url=BASE)

        dataset_nodes = list(graph.subjects(RDF.type, DCAT.Dataset))
        self.assertEqual(len(dataset_nodes), 1)
        catalog_records = list(graph.objects(None, DCAT.record))
        self.assertEqual(len(catalog_records), 2)
        for catalog_record in catalog_records:
            self.assertEqual(
                self.objects_of(graph, catalog_record, FOAF.primaryTopic),
                set(dataset_nodes))

    def test_mainz_case_reports_the_missing_publisher_and_license(self):
        record = self.rich_record(code="mainz")
        record.licence = None
        record.save(mark_customized=False)
        # delivered by a service without an owner: no evidence names a
        # publisher
        service = self.wms(organization=None)
        element = self.layer(service)
        self.couple(record, element, curated=False)

        graph, diagnostics = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)

        defects = {diagnostic.defect for diagnostic in diagnostics}
        self.assertIn(DcatTermDiagnostic.MISSING_PUBLISHER, defects)
        self.assertIn(DcatTermDiagnostic.MISSING_LICENSE, defects)
        self.assertEqual(self.objects_of(graph, dataset, DCTERMS.publisher),
                         set())
        self.assertEqual(self.objects_of(graph, dataset, DCTERMS.license),
                         set())

    def test_landesforsten_case_omits_the_unknown_extent(self):
        record = self.rich_record(code="landesforsten-wald",
                                  title="Waldzustand")
        record.update_frequency_code = 10  # AS NEEDED
        record.save(mark_customized=False)

        graph, diagnostics = self.build_case(record)
        dataset = self.builder().dataset_uri(record)

        self.assertEqual(self.objects_of(graph, dataset, DCTERMS.spatial),
                         set())
        self.assertIn(DcatTermDiagnostic.UNKNOWN_EXTENT,
                      {diagnostic.defect for diagnostic in diagnostics})
        self.assertEqual(self.objects_of(graph, dataset,
                                         DCTERMS.accrualPeriodicity),
                         {URIRef(f"{FREQ}AS_NEEDED")})
