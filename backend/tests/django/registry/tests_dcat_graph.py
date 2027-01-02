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
* ``dcterms:license`` is a DCAT-AP.de licence URI of the pinned licence
  vocabulary, the authority's own "other closed" term, or the local node
  of an open licence the vocabulary does not name -- never an invented
  CC0 or "other open";
* the High Value Datasets terms rest on keyword evidence of an Annex I
  category and on nothing else, and a build never asks a vocabulary host
  -- every crosswalk is a pinned constant of ``registry.dcat.graph``;
* all serialisation formats are faithful views of the one graph;
* the four representative catalogue cases (LVermGeo, Prüm, Mainz,
  Landesforsten) build the graph their persisted metadata dictates.
"""
from datetime import datetime, timezone
import re
import socket
from unittest.mock import patch

from accounts.models.groups import Organization
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.test import TestCase
from django.urls import reverse
from rdflib import Graph, Literal, URIRef
from rdflib.namespace import DCAT, DCTERMS, FOAF, RDF, RDFS, SKOS, XSD
from registry.dcat import (DcatGraphBuilder, DcatMappingError,
                           DcatTermDiagnostic, build_catalog_graph,
                           build_record_graph)
from registry.dcat import graph as dcat_graph
from registry.enums.iso import LanguageChoices
from registry.models.metadata import (DatasetMetadataRecord, IsoCategory,
                                      Keyword, Language, Licence, TimeExtent)
from tests.django.registry.tests_dcat_selection import DcatFixtures
from tests.django.sql_guard import SqlGuardMixin

BASE = "https://geo.example.de"
STAMP = datetime(2024, 5, 3, 10, 0, tzinfo=timezone.utc)
GEOMETRY_TERM = "http://www.opengis.net/ont/geosparql#wktLiteral"
CRS84 = URIRef("http://www.opengis.net/def/crs/OGC/1.3/CRS84")
FREQ = "http://publications.europa.eu/resource/authority/frequency/"
LANG = "http://publications.europa.eu/resource/authority/language/"
DATA_THEME = "http://publications.europa.eu/resource/authority/data-theme/"
INSPIRE = "http://inspire.ec.europa.eu/theme/"
VCARD_FN = URIRef("http://www.w3.org/2006/vcard/ns#fn")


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
        # the licence of a record which answers the profile completely: a
        # name the pinned DCAT-AP.de vocabulary really knows (#1899)
        cls.authority_licence = cls.licence(
            "cc-by/4.0",
            name="Creative Commons Namensnennung 4.0 International",
            description_url="https://creativecommons.org/licenses/by/4.0/",
            is_open_data=True)

    @classmethod
    def licence(cls, identifier, **kwargs):
        """One persisted licence row, identified by its authority id."""
        kwargs.setdefault("name", identifier)
        kwargs.setdefault("description", "")
        return Licence.objects.create(identifier=identifier, **kwargs)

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
        record.licence = self.authority_licence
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

    def test_the_catalogue_record_iri_is_the_urlconf_route_of_the_record(self):
        """The URLconf is the sole authority of the route-derived IRIs."""
        builder = self.builder()
        self.assertEqual(
            str(builder.catalog_record_uri(self.record_a)),
            BASE + reverse("registry:datasetmetadata-detail",
                           args=(str(self.record_a.pk),)))
        self.assertEqual(
            str(builder.organization_uri(self.organization)),
            BASE + reverse("accounts:organization-detail",
                           args=(str(self.organization.pk),)))
        # a route-derived IRI is the API URL, never a hand written path
        self.assertNotIn("/backend/", str(builder.catalog_record_uri(
            self.record_a)))
        self.assertNotIn("/backend/", str(builder.organization_uri(
            self.organization)))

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
        # the MDR authority is named by the uppercase ISO 639-2 code --
        # never by the numeric primary key of the choice model. The fixture
        # row stores the harvested ISO 639-2/T alias "ger"; the authority's
        # concept is its B code, so the answer is DEU, never GER
        self.assertEqual(self.objects_of(self.graph, self.dataset,
                                         DCTERMS.language),
                         {URIRef(f"{LANG}DEU"), URIRef(f"{LANG}ENG")})
        # the concept URI is self-describing: the graph states no
        # rdfs:label of its own on an authority concept
        self.assertEqual(
            self.objects_of(self.graph, URIRef(f"{LANG}DEU"), RDFS.label),
            set())

    def test_the_two_codes_of_one_language_collapse_to_one_concept(self):
        # the registry can hold both forms of one language -- the T alias
        # of a harvested document beside the B code of another: the graph
        # names the authority's one concept, not two
        record = self.rich_record(code="twofold")
        record.languages.set([self.german,                       # ger
                              Language.objects.get(value=109),   # deu
                              self.english])
        record.save(mark_customized=False)
        self.published(record)

        graph, _ = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        self.assertEqual(self.objects_of(graph, dataset, DCTERMS.language),
                         {URIRef(f"{LANG}DEU"), URIRef(f"{LANG}ENG")})

    #: the ISO 639-2/T codes which are aliases of a B code -- the 20
    #: entries of the ISO 639-2 change note, held by this test as its own
    #: reference so it judges the module's table instead of trusting it
    ISO_639_2_T_ALIASES = {
        "ALB", "ARM", "BAQ", "BUR", "CHI", "CZE", "DUT", "FRE", "GEO",
        "GER", "GRE", "ICE", "MAC", "MAO", "MAY", "PER", "RUM", "SLO",
        "TIB", "WEL"}

    def test_no_iso_639_2_alias_survives_the_normalization(self):
        # every language the choice enum can hold reaches a B code: no
        # persisted row, whatever its harvested codeListValue was, can
        # make the graph name a T alias concept
        for choice in LanguageChoices:
            code = str(choice.label).strip().lower()
            normalized = dcat_graph.ISO_639_2_T_TO_B.get(code, code).upper()
            self.assertNotIn(
                normalized, self.ISO_639_2_T_ALIASES,
                msg=f"the code {code} of the choice enum normalizes to the "
                    f"T alias {normalized}, which the MDR authority does "
                    "not name")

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
        # as for the languages: the concept URIs are self-describing, the
        # graph states no skos:prefLabel on an authority concept
        self.assertEqual(
            self.objects_of(self.graph, URIRef(f"{DATA_THEME}ENVI"),
                            SKOS.prefLabel),
            set())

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

    def test_an_open_licence_the_vocabulary_does_not_name_is_reported(self):
        """Openness stays the model's statement, never a guessed URI."""
        record = self.rich_record(code="own-terms")
        record.licence = self.open_licence  # "dcat-open" / "Open"
        record.save(mark_customized=False)
        self.published(record)

        graph, diagnostics = build_catalog_graph([record], base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        licence_node = self.objects_of(graph, dataset, DCTERMS.license)
        self.assertEqual(len(licence_node), 1)
        node = next(iter(licence_node))
        # the local node of the row stands: no licence URI of the authority
        # is ever guessed towards openness (no CC0, no "other open")
        self.assertFalse(str(node).startswith(dcat_graph.DCAT_AP_LICENSES))
        self.assertIn(str(self.open_licence.pk), str(node))
        self.assertIn((node, RDF.type, DCTERMS.LicenseDocument), graph)
        self.assertEqual(self.objects_of(graph, node, RDFS.label),
                         {Literal("Open")})
        self.assertEqual(
            [diagnostic.defect for diagnostic in diagnostics
             if diagnostic.subject_iri == str(dataset)
             and diagnostic.term == "dcterms:license"],
            [DcatTermDiagnostic.LICENSE_UNMAPPED])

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

    def test_the_organization_uri_is_the_persisted_identity_of_the_row(self):
        """The primary key is the whole identity policy -- no UUID exists."""
        publisher = next(iter(self.objects_of(self.graph, self.dataset,
                                              DCTERMS.publisher)))
        # the IRI is the API detail route the platform actually answers on,
        # reverse-derived from the URLconf -- never a hand written path
        self.assertEqual(
            publisher,
            URIRef(f"{BASE}{reverse('accounts:organization-detail',
                                    args=(str(self.organization.pk),))}"))
        self.assertEqual(self.objects_of(self.graph, publisher, RDFS.label),
                         self.objects_of(self.graph, publisher, FOAF.name))
        # a record of another owner mints another URI, and the same
        # organization mints the same one in every build
        other = self.rich_record(code="other-owner")
        self.published(other, organization=self.other_organization)
        graph, _ = build_catalog_graph([other], base_url=BASE)
        self.assertEqual(
            next(iter(self.objects_of(graph, self.builder().dataset_uri(other),
                                      DCTERMS.publisher))),
            URIRef(f"{BASE}{reverse('accounts:organization-detail',
                                    args=(str(self.other_organization.pk),))}"))

    def test_an_unsaved_organization_has_no_identity_to_mint_an_iri_from(self):
        with self.assertRaises(DcatMappingError):
            self.builder().organization_uri(Organization(name="Ohne pk"))

    def test_contacts_answer_the_persisted_metadata_contacts_once(self):
        contacts = self.objects_of(self.graph, self.dataset,
                                   DCAT.contactPoint)
        self.assertEqual(len(contacts), 1)  # one contact for both roles
        contact = next(iter(contacts))
        self.assertEqual(self.objects_of(self.graph, contact, VCARD_FN),
                         {Literal("DCAT contact")})
        # the contact point is the vCard of a person, the publisher the
        # agent of the dataset: two roles, two nodes, two types (#1899)
        self.assertEqual(self.objects_of(self.graph, contact, RDF.type),
                         {dcat_graph.VCARD.Kind})
        self.assertNotIn(contact, self.objects_of(
            self.graph, self.dataset, DCTERMS.publisher))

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

    def test_the_serialisation_declares_only_bound_used_prefixes(self):
        """No prefix is advertised for a vocabulary no term references."""
        record = self.rich_record(code="prefix-hygiene")
        # one Annex I keyword so the r5r profile terms are genuinely used
        record.keywords.add(self.keyword("Georaum"))
        self.published(record)
        graph, _ = build_catalog_graph([record], base_url=BASE)

        text = DcatGraphBuilder(base_url=BASE).serialise(graph,
                                                         format="turtle")
        # the module once bound "dcatap" to a non-canonical namespace no
        # term used; the DCAT-AP profile terms travel under "r5r" (#1899)
        self.assertNotIn("@prefix dcatap:", text)
        self.assertNotIn("http://data.europa.eu/aod/namespace", text)
        self.assertIn("@prefix r5r:", text)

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


class LicenceVocabularyTests(GraphFixtures, TestCase):
    """``dcterms:license`` answers the pinned DCAT-AP.de licence vocabulary.

    The four answers of #1899: a licence the vocabulary names is its
    authority URI, an unknown closed licence is the authority's own "other
    closed" term and reported, an unknown open licence keeps the local node
    of the row and is reported, an absent licence is the missing-license
    diagnostic. Openness is ``Licence.is_open_data`` and never a URI, and
    nothing is ever branded CC0 or "other open" without a statement of it.
    """

    def build_with(self, licence):
        """The graph of one record delivered under exactly this licence."""
        record = self.rich_record()
        record.licence = licence
        record.save(mark_customized=False)
        self.published(record)
        graph, diagnostics = build_catalog_graph([record], base_url=BASE)
        return graph, diagnostics, self.builder().dataset_uri(record)

    def licence_defects(self, diagnostics, dataset):
        return [diagnostic.defect for diagnostic in diagnostics
                if diagnostic.subject_iri == str(dataset)
                and diagnostic.term == "dcterms:license"]

    def authority(self, suffix):
        return URIRef(f"{dcat_graph.DCAT_AP_LICENSES}{suffix}")

    def test_a_licence_of_the_vocabulary_is_its_authority_uri(self):
        graph, diagnostics, dataset = self.build_with(self.authority_licence)

        self.assertEqual(self.objects_of(graph, dataset, DCTERMS.license),
                         {self.authority("cc-by/4.0")})
        self.assertEqual(
            self.objects_of(graph, self.authority("cc-by/4.0"), RDF.type),
            {DCTERMS.LicenseDocument})
        self.assertEqual(self.licence_defects(diagnostics, dataset), [])

    def test_no_spelling_case_or_scheme_of_an_identity_decides_a_match(self):
        # the three persisted identity inputs of the row, each written the
        # way its publisher writes it: the suffix, the German long title,
        # the authority's own URL on the http host
        variants = [
            self.licence("DL-By-DE", is_open_data=True),
            self.licence(
                "nrw-datenlizenz",
                name="Datenlizenz Deutschland \u2013 Namensnennung \u2013 "
                     "Version 2.0",
                is_open_data=True),
            self.licence(
                "govdata-datenlizenz", name="DL DE 2.0",
                description_url="http://www.govdata.de/dl-de/by-2-0",
                is_open_data=True),
        ]
        for licence in variants:
            with self.subTest(licence=licence.identifier):
                graph, diagnostics, dataset = self.build_with(licence)
                self.assertEqual(self.objects_of(graph, dataset,
                                                 DCTERMS.license),
                                 {self.authority("dl-by-de/2.0")})
                self.assertEqual(self.licence_defects(diagnostics, dataset),
                                 [])

    def test_an_unknown_closed_licence_is_the_authoritys_other_closed(self):
        closed = self.licence("haus-und-grund", name="Lizenz unbekannt",
                              is_open_data=False)

        graph, diagnostics, dataset = self.build_with(closed)

        # "closed and unnamed" is exactly what the authority's own term
        # states: the vocabulary answers, but the report still names the
        # row no curator has identified in the pinned licence list
        self.assertEqual(self.objects_of(graph, dataset, DCTERMS.license),
                         {self.authority("other-closed")})
        self.assertEqual(self.licence_defects(diagnostics, dataset),
                         [DcatTermDiagnostic.LICENSE_UNKNOWN_CLOSED])

    def test_the_same_unknown_licence_open_is_reported_not_branded_open(self):
        """Only ``is_open_data`` decides -- never a URI of the vocabulary."""
        unknown = self.licence("eigene-satzung", name="Satzung der Kommune",
                               is_open_data=False)
        closed_graph, closed_diagnostics, closed_dataset = (
            self.build_with(unknown))
        self.assertEqual(
            self.objects_of(closed_graph, closed_dataset, DCTERMS.license),
            {self.authority("other-closed")})

        unknown.is_open_data = True
        unknown.save()
        open_graph, open_diagnostics, open_dataset = self.build_with(unknown)
        nodes = self.objects_of(open_graph, open_dataset, DCTERMS.license)
        self.assertEqual(len(nodes), 1)
        node = next(iter(nodes))
        self.assertFalse(str(node).startswith(dcat_graph.DCAT_AP_LICENSES))
        self.assertIn(str(unknown.pk), str(node))
        # a curator has to name the licence: neither CC0 nor "other open"
        # is ever written in its place
        self.assertEqual(self.licence_defects(open_diagnostics, open_dataset),
                         [DcatTermDiagnostic.LICENSE_UNMAPPED])
        self.assertEqual(self.licence_defects(closed_diagnostics,
                                              closed_dataset),
                         [DcatTermDiagnostic.LICENSE_UNKNOWN_CLOSED])

    def test_recognition_never_follows_the_openness_of_the_row(self):
        # a licence of the vocabulary stays the vocabulary's term even when
        # the platform's own openness statement says otherwise: the graph
        # states the licence, the model states the openness
        restrictive = self.licence("cc-by-sa/4.0",
                                   name="CC-BY-SA 4.0", is_open_data=False)

        graph, diagnostics, dataset = self.build_with(restrictive)

        self.assertEqual(self.objects_of(graph, dataset, DCTERMS.license),
                         {self.authority("cc-by-sa/4.0")})
        self.assertEqual(self.licence_defects(diagnostics, dataset), [])

    def test_the_row_literals_never_stand_on_an_authority_uri(self):
        """``rdfs:label`` and friends are statements about the own row."""
        graph, _, dataset = self.build_with(self.authority_licence)

        node = self.authority("cc-by/4.0")
        # the URI answers for the vocabulary alone: the graph asserts the
        # row's attribution onto its local node, never onto the authority
        for predicate in (RDFS.label, DCTERMS.identifier, FOAF.page):
            with self.subTest(predicate=str(predicate)):
                self.assertEqual(
                    set(graph.objects(node, predicate)), set())
        # the same holds for every concept the graph borrows from an
        # external vocabulary -- the language concept of the harvested
        # "ger" row and the theme concepts of the ISO category row are
        # self-describing URIs of their authority, no row labels them
        self.assertEqual(self.objects_of(graph, URIRef(f"{LANG}DEU"),
                                         RDFS.label), set())
        for theme in self.objects_of(graph, dataset, DCAT.theme):
            with self.subTest(theme=str(theme)):
                self.assertEqual(
                    set(graph.objects(theme, SKOS.prefLabel)), set())
        # the rows' own text stays exactly where it belongs: the keyword
        # answers as a plain literal on the dataset node itself
        self.assertIn(Literal("Bergbau"),
                      self.objects_of(graph, dataset, DCAT.keyword))
        # and the same predicates do stand on the local node of an
        # unmapped open row -- the statements moved, they did not vanish
        row = self.licence("siedlungs-entwaesserung",
                           name="Satzung der Stadt",
                           description_url="https://example.de/satzung",
                           is_open_data=True)
        local_graph, _, local_dataset = self.build_with(row)
        local = next(iter(self.objects_of(local_graph, local_dataset,
                                          DCTERMS.license)))
        self.assertEqual(self.objects_of(local_graph, local, RDFS.label),
                         {Literal("Satzung der Stadt")})
        self.assertEqual(self.objects_of(local_graph, local,
                                         DCTERMS.identifier),
                         {Literal("siedlungs-entwaesserung")})
        self.assertEqual(self.objects_of(local_graph, local, FOAF.page),
                         {URIRef("https://example.de/satzung")})


class HighValueDatasetTests(GraphFixtures, TestCase):
    """The HVD terms rest on keyword evidence and on nothing else."""

    #: the top concepts of the EU Vocabularies high-value-dataset-category
    #: NAL as literals -- asserted verbatim so a drifted module constant
    #: can never certify itself (#1899 review)
    AUTHORITY_CONCEPT_URIS = {
        "geospatial": "http://data.europa.eu/bna/c_ac64a52d",
        "earth_observation_environment":
            "http://data.europa.eu/bna/c_dd313021",
        "meteorological": "http://data.europa.eu/bna/c_164e0bf5",
        "statistics": "http://data.europa.eu/bna/c_e1da4e07",
        "companies_company_ownership": "http://data.europa.eu/bna/c_a9135398",
        "mobility": "http://data.europa.eu/bna/c_b79e35eb",
    }

    def build_with_keywords(self, *keywords):
        record = self.rich_record()
        record.keywords.clear()
        for keyword in keywords:
            record.keywords.add(self.keyword(keyword))
        # the service behind the record is a WMS of geodata: the kind of
        # lineage which must never answer the high value question itself
        self.published(record)
        graph, diagnostics = build_catalog_graph([record], base_url=BASE)
        return graph, diagnostics, self.builder().dataset_uri(record)

    def assert_no_hvd_terms(self, graph, dataset):
        self.assertEqual(
            self.objects_of(graph, dataset,
                            dcat_graph.R5R.applicableLegislation), set())
        self.assertEqual(
            self.objects_of(graph, dataset, dcat_graph.R5R.hvdCategory),
            set())

    def test_keyword_evidence_answers_both_mandatory_terms_together(self):
        graph, _, dataset = self.build_with_keywords("Georaum", "Statistik")

        geospatial = URIRef("http://data.europa.eu/bna/c_ac64a52d")
        statistics = URIRef("http://data.europa.eu/bna/c_e1da4e07")
        self.assertEqual(
            self.objects_of(graph, dataset,
                            dcat_graph.R5R.applicableLegislation),
            {dcat_graph.HVD_APPLICABLE_LEGISLATION})
        self.assertEqual(
            self.objects_of(graph, dataset, dcat_graph.R5R.hvdCategory),
            {geospatial, statistics})
        # the literal authority IRI, not the module constant, so a drifted
        # constant cannot certify itself (#1899 review)
        self.assertIn((dataset, dcat_graph.R5R.hvdCategory, geospatial),
                      graph)
        self.assertEqual(
            self.objects_of(graph, geospatial, RDF.type),
            {SKOS.Concept})
        self.assertEqual(
            self.objects_of(graph, geospatial, SKOS.inScheme),
            {dcat_graph.HVD_CATEGORY_SCHEME})
        self.assertEqual(
            self.objects_of(graph, geospatial, SKOS.prefLabel),
            {Literal("Geospatial", lang="en"), Literal("Georaum", lang="de")})

    def test_all_six_categories_carry_their_authority_concept_iri(self):
        """Every NAL concept is a single-bna authority IRI, not the constant."""
        keywords = ["Georaum", "Erdbeobachtung und Umwelt", "Meteorologie",
                    "Statistik",
                    "Unternehmen und Eigentümerschaft von Unternehmen",
                    "Mobilität"]
        graph, _, dataset = self.build_with_keywords(*keywords)

        for category, iri in self.AUTHORITY_CONCEPT_URIS.items():
            with self.subTest(category=category):
                concept = URIRef(iri)
                self.assertIn((dataset, dcat_graph.R5R.hvdCategory, concept),
                              graph)
                self.assertNotIn(
                    (dataset, dcat_graph.R5R.hvdCategory,
                     URIRef(iri.replace("/bna/", "/bna/bna/"))), graph)

    def test_a_keyword_which_merely_names_geodata_is_no_evidence(self):
        graph, _, dataset = self.build_with_keywords(
            "Geodaten", "Geoinformation", "WMS", "inspire",
            "geospatial data")

        self.assert_no_hvd_terms(graph, dataset)

    def test_a_record_without_keywords_stays_unknown_not_denied(self):
        graph, diagnostics, dataset = self.build_with_keywords()

        self.assert_no_hvd_terms(graph, dataset)
        # silence is the unknown answer: the profile terms are absent and
        # no diagnostic claims a high value violation either
        self.assertNotIn("applicableLegislation",
                         [diagnostic.term for diagnostic in diagnostics])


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

    def test_every_crosswalk_is_a_pinned_versioned_vocabulary(self):
        """The release of each vocabulary is a named constant of the module."""
        self.assertEqual(
            set(dcat_graph.DCAT_VOCABULARIES),
            {"dcat-ap-de-licenses", "hvd-categories", "dcat-ap-hvd"})
        for name, release in dcat_graph.DCAT_VOCABULARIES.items():
            with self.subTest(vocabulary=name):
                self.assertTrue(release and release.strip())
        self.assertIn("cc-by/4.0", dcat_graph.DCAT_AP_DE_LICENSES)
        self.assertIn("other-closed", dcat_graph.DCAT_AP_DE_LICENSES)
        self.assertEqual(set(dcat_graph.HVD_CONCEPT_URIS),
                         set(dcat_graph.HVD_CONCEPTS))
        # the NAL's concepts live under the one 'bna' segment of the
        # scheme base -- a doubled segment resolves to no concept (#1899)
        for category, concept in dcat_graph.HVD_CONCEPT_URIS.items():
            with self.subTest(category=category):
                self.assertRegex(
                    str(concept),
                    r"\Ahttp://data\.europa\.eu/bna/c_[0-9a-f]{8}\Z")

    def test_the_licence_crosswalk_is_the_pinned_release_and_nothing_else(self):
        """Every concept of the table is a concept of the pinned document."""
        # the crosswalk is derived from the manifest and never carries an
        # entry of its own
        self.assertEqual(
            dcat_graph.DCAT_AP_DE_LICENSES,
            dict(dcat_graph.DCAT_AP_DE_LICENSES_MANIFEST))
        codes = {code for code, _ in dcat_graph.DCAT_AP_DE_LICENSES_MANIFEST}
        # concepts this module once invented: the release names neither of
        # them -- the authority spells the official-work term "officialWork"
        self.assertNotIn("cc-by-nc-sa/4.0", codes)
        self.assertNotIn("cc-by-nc-nd/4.0", codes)
        self.assertNotIn("official", codes)
        self.assertIn("officialWork", codes)
        # a canonical spelling can only ever name a concept of the release
        self.assertLessEqual(
            set(dcat_graph._LICENSE_NAME_SPELLINGS.values()), codes)

    def test_building_a_graph_never_asks_a_vocabulary_host(self):
        """Export and CI are offline by design: nothing is fetched (#1899)."""
        record = self.rich_record()
        record.keywords.add(self.keyword("Georaum"))
        self.published(record)

        with patch.object(socket, "socket",
                          side_effect=AssertionError("a build stays offline")):
            graph, _ = build_catalog_graph([record], base_url=BASE)

        # the concept of the pinned NAL proves where the term came from
        self.assertEqual(
            self.objects_of(graph, self.builder().dataset_uri(record),
                            dcat_graph.R5R.hvdCategory),
            {URIRef("http://data.europa.eu/bna/c_ac64a52d")})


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


class QueryBudgetTests(GraphFixtures, SqlGuardMixin, TestCase):
    """One catalogue build answers in a constant number of statements.

    The builder reads every M2M of the nodes from the prefetch cache of
    :meth:`exportable` and resolves the publisher evidence of the whole
    selection in one batch -- the statement count of a build may not grow
    with the records it serialises (review of #1899).
    """

    def seed(self, size):
        """``size`` exportable records, each with its full node content."""
        for _ in range(size):
            # rich_record: language, keyword, category and licence rows --
            # exactly the M2M reads which must ride the prefetch
            record = self.rich_record()
            self.published(record)

    def test_the_catalogue_build_costs_no_statement_per_record(self):
        measured = self.assertQueryCountIndependent(
            sizes=(1, 10), seed=self.seed,
            run=lambda: build_catalog_graph(
                DatasetMetadataRecord.dcat_records.exportable(),
                base_url=BASE),
            per_row=0,
            label='the catalogue graph build over exportable records')
        self.assertEqual(
            measured[1], measured[10],
            'the build is constant, not linear, in the number of records')
