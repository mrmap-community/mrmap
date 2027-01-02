"""The real access points of the DCAT graph (#1900).

``registry.dcat.distribution`` derives the ``dcat:Distribution`` and
``dcat:DataService`` nodes of an exportable dataset record from the live
couplings of the coupling policy. Derived from the acceptance criteria of
the issue and the DCAT-AP.de profile, not from the implementation:

* a coupled layer answers a distribution whose ``dcat:accessURL`` is the
  proxy route of the platform, whose ``dcterms:format`` names the OGC
  protocol and the persisted service version, and whose
  ``dcat:accessService`` is a shared ``dcat:DataService`` carrying
  ``dcat:endpointURL`` and ``dcat:servesDataset``;
* no URL of an upstream service is ever published -- not its capabilities,
  not a viewer, not ``localhost`` of the harvesting machine;
* ``dcat:downloadURL`` appears only for a genuine file -- a WMS or WFS
  access point is never one;
* a dataset delivered by several services holds several distributions,
  a service serving several datasets is one shared node, and the answer
  is order invariant;
* media types come from the persisted model only (``output_formats`` of a
  feature type, GetMap operation URLs of a map service);
* the licence and the access constraints of the record answer every
  distribution of the dataset;
* building requests nothing: no GetMap, no GetFeature, no upstream call.
"""
from unittest.mock import patch

from django.test import TestCase
from rdflib import Graph, URIRef
from rdflib.compare import is_isomorphic
from rdflib.namespace import DCAT, DCTERMS, FOAF, RDFS, RDF
from registry.dcat import (DcatDistribution, DcatDistributionBuilder,
                           DcatDistributionError, DcatTermDiagnostic,
                           build_catalog_graph, build_record_graph)
from registry.dcat import graph as dcat_graph
from registry.enums.metadata import MetadataOriginEnum
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
from registry.models.metadata import (DatasetMetadataRecord, Licence, MimeType)
from registry.models.service import WebMapServiceOperationUrl
from registry.querys.dcat import delivering_relations
from tests.django.registry.tests_dcat_selection import DcatFixtures

BASE = "https://geo.example.de"
WMS_FORMAT = "OGC:WMS 1.3.0"
WFS_FORMAT = "OGC:WFS 2.0.0"


class DistributionFixtures(DcatFixtures):
    """The fixture parts access points are derived over, on top of #1897."""

    def mime(self, text):
        mime_type, _ = MimeType.objects.get_or_create(mime_type=text)
        return mime_type

    def wfs_delivering(self, record, curated=True, output_formats=()):
        """Couple a record to a feature type of a live owned WFS."""
        service = self.wfs(self.organization)
        feature_type = self.feature_type(service)
        for text in output_formats:
            feature_type.output_formats.add(self.mime(text))
        self.couple(record, feature_type, curated=curated)
        return service, feature_type

    def getmap_mime(self, service, text):
        """Persist a GetMap operation URL with one media type."""
        url = WebMapServiceOperationUrl.objects.create(
            service=service, operation=OGCOperationEnum.GET_MAP.value,
            method=HttpMethodEnum.GET.value,
            url=f"https://example.com/wms/getmap/{service.pk}")
        url.mime_types.add(self.mime(text))
        return url

    def builder(self):
        return dcat_graph.DcatGraphBuilder(base_url=BASE)

    def distributions_of(self, graph, dataset):
        """The distribution nodes of one dataset."""
        return set(graph.objects(dataset, DCAT.distribution))

    def service_of(self, graph, distribution):
        """The data service node behind one distribution."""
        return next(iter(graph.objects(distribution, DCAT.accessService)))

    def upstream_free(self, graph, *tokens):
        """No URI of the graph names an upstream service."""
        for subject, _predicate, obj in graph:
            if isinstance(obj, URIRef):
                for token in tokens:
                    self.assertNotIn(token, str(obj),
                                     f"upstream URL published at {subject}")


class LayerDistributionTests(DistributionFixtures, TestCase):
    """A live layer answers one genuine OGC access point."""

    def setUp(self):
        self.record = self.record(code="dop")
        self.service, self.layer = self.published(self.record)
        self.graph, self.diagnostics = build_record_graph(
            self.record, base_url=BASE)
        self.dataset = self.builder().dataset_uri(self.record)
        self.nodes = self.distributions_of(self.graph, self.dataset)

    def test_the_layer_answers_one_typed_distribution(self):
        self.assertEqual(len(self.nodes), 1)
        node = next(iter(self.nodes))
        self.assertIn((node, RDF.type, DCAT.Distribution), self.graph)

    def test_the_access_url_is_the_proxy_route_never_the_upstream(self):
        node = next(iter(self.nodes))
        self.assertEqual(
            self.graph.value(node, DCAT.accessURL),
            URIRef(f"{BASE}/mrmap-proxy/wms/layer/{self.layer.pk}"))
        # the harvested upstream URL of the service is nowhere in the graph
        self.upstream_free(self.graph, "example.com")

    def test_format_and_media_type_come_from_the_persisted_model(self):
        node = next(iter(self.nodes))
        self.assertEqual(str(self.graph.value(node, DCTERMS.format)),
                         WMS_FORMAT)
        self.assertIsNone(self.graph.value(node, DCAT.mediaType))
        self.getmap_mime(self.service, "image/png")
        graph, _ = build_record_graph(self.record, base_url=BASE)
        node = next(iter(self.distributions_of(
            graph, self.builder().dataset_uri(self.record))))
        self.assertEqual(str(graph.value(node, DCAT.mediaType)), "image/png")

    def test_the_access_service_is_a_data_service_with_endpoint_and_datasets(self):
        node = next(iter(self.nodes))
        service_node = self.service_of(self.graph, node)
        self.assertIn((service_node, RDF.type, DCAT.DataService), self.graph)
        self.assertEqual(
            self.graph.value(service_node, DCAT.endpointURL),
            URIRef(f"{BASE}/mrmap-proxy/wms/{self.service.pk}"))
        self.assertIn((service_node, DCAT.servesDataset, self.dataset),
                      self.graph)
        self.assertEqual(str(self.graph.value(service_node,
                                              DCTERMS.identifier)),
                         f"wms/{self.service.pk}")

    def test_a_service_access_point_is_never_a_download(self):
        # a WMS capabilities document is an access point, never a file
        for triple in self.graph.triples((None, DCAT.downloadURL, None)):
            self.fail(f"downloadURL invented for a service access point: "
                      f"{triple}")

    def test_the_distribution_carries_the_label_of_the_element(self):
        node = next(iter(self.nodes))
        self.assertEqual(str(self.graph.value(node, DCTERMS.title)),
                         "DCAT layer")


class FeatureTypeDistributionTests(DistributionFixtures, TestCase):
    """A live feature type answers a WFS access point with its formats."""

    def setUp(self):
        self.record = self.record(code="hauskoordinaten")
        self.service, self.feature_type = self.wfs_delivering(
            self.record, output_formats=("application/gml+xml; version=3.2",))
        self.graph, _ = build_record_graph(self.record, base_url=BASE)
        self.dataset = self.builder().dataset_uri(self.record)
        self.node = next(iter(self.distributions_of(self.graph, self.dataset)))

    def test_the_access_url_and_endpoint_are_proxy_routes(self):
        self.assertEqual(
            self.graph.value(self.node, DCAT.accessURL),
            URIRef(f"{BASE}/mrmap-proxy/wfs/featuretype/{self.feature_type.pk}"))
        service_node = self.service_of(self.graph, self.node)
        self.assertEqual(
            self.graph.value(service_node, DCAT.endpointURL),
            URIRef(f"{BASE}/mrmap-proxy/wfs/{self.service.pk}"))
        self.upstream_free(self.graph, "example.com")

    def test_the_media_type_is_the_persisted_output_format(self):
        self.assertEqual(str(self.graph.value(self.node, DCAT.mediaType)),
                         "application/gml+xml; version=3.2")
        self.assertEqual(str(self.graph.value(self.node, DCTERMS.format)),
                         WFS_FORMAT)

    def test_a_feature_type_without_output_formats_omits_the_media_type(self):
        # the access point still answers; only the format stays unknown
        self.feature_type.output_formats.clear()
        graph, _ = build_record_graph(self.record, base_url=BASE)
        node = next(iter(self.distributions_of(graph, self.dataset)))
        self.assertIn((node, RDF.type, DCAT.Distribution), graph)
        self.assertIsNone(graph.value(node, DCAT.mediaType))


class MultipleDistributionTests(DistributionFixtures, TestCase):
    """Several services deliver one dataset; one service serves many."""

    def test_a_dataset_delivered_by_wms_and_wfs_holds_both_distributions(self):
        record = self.record(code="bauleitplan")
        _, layer = self.published(record)
        _, feature_type = self.wfs_delivering(record)

        graph, _ = build_record_graph(record, base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        nodes = self.distributions_of(graph, dataset)
        self.assertEqual(len(nodes), 2)
        access_urls = {str(graph.value(node, DCAT.accessURL))
                       for node in nodes}
        self.assertEqual(access_urls, {
            f"{BASE}/mrmap-proxy/wms/layer/{layer.pk}",
            f"{BASE}/mrmap-proxy/wfs/featuretype/{feature_type.pk}"})
        # both are served, by two distinct stable data service nodes
        services = {self.service_of(graph, node) for node in nodes}
        self.assertEqual(len(services), 2)
        for service_node in services:
            self.assertIn((service_node, DCAT.servesDataset, dataset),
                          graph)

    def test_one_service_serving_two_datasets_shares_one_service_node(self):
        first = self.record(code="wald-forst")
        second = self.record(code="wald-jagd")
        service = self.wms(self.organization)
        self.couple(first, self.layer(service))
        self.couple(second, self.layer(service))

        # the record which discovers the service is the FIRST one built:
        # the second dataset must still land in servesDataset -- it is
        # only known when the catalogue is complete
        graph, _ = build_catalog_graph([first, second], base_url=BASE)
        service_uri = URIRef(
            self.builder().data_service_uri(f"wms/{service.pk}"))
        served = set(graph.objects(service_uri, DCAT.servesDataset))
        self.assertEqual(served, {self.builder().dataset_uri(first),
                                  self.builder().dataset_uri(second)})

    def test_the_answer_is_invariant_under_record_order(self):
        first = self.record(code="alpha-plan")
        second = self.record(code="beta-plan")
        shared = self.wms(self.organization)
        self.couple(first, self.layer(shared))
        self.published(second)
        self.wfs_delivering(second)

        graph_one, _ = build_catalog_graph([first, second], base_url=BASE)
        graph_two, _ = build_catalog_graph([second, first], base_url=BASE)
        self.assertTrue(is_isomorphic(graph_one, graph_two))

    def test_prefetched_distributions_answer_the_same_graph(self):
        """The bulk prefetch of the selection answers what the policy answers."""
        record = self.record(code="gedeckelt")
        self.published(record)
        self.wfs_delivering(record)

        plain, _ = build_catalog_graph([record], base_url=BASE)
        prefetched = DatasetMetadataRecord.dcat_records.filter(
            pk=record.pk).with_dcat_distributions()
        covered, _ = build_catalog_graph(prefetched, base_url=BASE)
        self.assertTrue(is_isomorphic(plain, covered))


class DistributionRightsTests(DistributionFixtures, TestCase):
    """Rights of a distribution are the rights of its dataset record."""

    def setUp(self):
        self.record = self.record(
            code="lizenziert", access_constraints="Zugang eingeschränkt")
        self.record.licence = self.open_licence
        self.record.save(mark_customized=False)
        self.published(self.record)
        self.graph, _ = build_record_graph(self.record, base_url=BASE)
        self.dataset = self.builder().dataset_uri(self.record)
        self.node = next(iter(self.distributions_of(self.graph, self.dataset)))

    def test_the_distribution_shares_the_licence_node_of_the_dataset(self):
        self.assertEqual(self.graph.value(self.node, DCTERMS.license),
                         self.graph.value(self.dataset, DCTERMS.license))
        self.assertIsNotNone(self.graph.value(self.node, DCTERMS.license))

    def test_the_access_constraints_answer_dcterms_rights(self):
        self.assertEqual(str(self.graph.value(self.node, DCTERMS.rights)),
                         "Zugang eingeschränkt")


class MissingDistributionTests(DistributionFixtures, TestCase):
    """What the registry does not deliver it does not promise."""

    def test_a_record_without_any_delivery_reports_the_missing_access(self):
        """The metadata-only forest: description, no invented access."""
        forest = self.record(code="wald-nur-metadaten")

        graph, diagnostics = build_record_graph(forest, base_url=BASE)

        dataset = self.builder().dataset_uri(forest)
        self.assertEqual(self.distributions_of(graph, dataset), set())
        self.assertIn(
            (str(forest.pk), str(dataset), "dcat:distribution",
             DcatTermDiagnostic.MISSING_DISTRIBUTION),
            {d.key() for d in diagnostics})

    def test_no_upstream_request_happens_while_building(self):
        """Deriving access points reads persisted columns only."""
        record = self.record(code="ohne-netz")
        self.published(record)
        self.wfs_delivering(record)

        with patch("requests.Session.request",
                   side_effect=AssertionError("upstream request")):
            graph, _ = build_catalog_graph([record], base_url=BASE)
        self.assertTrue(self.distributions_of(
            graph, self.builder().dataset_uri(record)))


class DistributionGateTests(DistributionFixtures, TestCase):
    """The publication gates of #1900, #1889 and #1887 hold the promise."""

    def setUp(self):
        self.record = self.record(code="gegated")
        self.published(self.record)

    def test_the_distribution_gate_off_returns_the_answer_of_1898(self):
        with patch.object(dcat_graph, "MRMAP_DCAT_DISTRIBUTION_PUBLISHED",
                          False):
            graph, diagnostics = build_record_graph(
                self.record, base_url=BASE)
        dataset = self.builder().dataset_uri(self.record)
        self.assertEqual(self.distributions_of(graph, dataset), set())
        self.assertEqual(
            {d.key() for d in diagnostics
             if d.term == "dcat:distribution"}, set())

    def test_the_atom_gate_on_without_atom_services_raises(self):
        """#1889 has not landed: the gate cannot silently promise feeds."""
        with patch.object(dcat_graph, "MRMAP_DCAT_ATOM_PUBLISHED", True):
            with self.assertRaises(DcatDistributionError):
                build_record_graph(self.record, base_url=BASE)

    def test_the_ogc_api_gate_on_without_an_endpoint_raises(self):
        with patch.object(dcat_graph, "MRMAP_DCAT_OGC_API_FEATURES_PUBLISHED",
                          True):
            with self.assertRaises(DcatDistributionError):
                build_record_graph(self.record, base_url=BASE)


class ServiceDistributionTests(DistributionFixtures, TestCase):
    """A relation naming a service without an element delivers the service.

    The third branch of the derivation: the access point is the service
    itself, its ``dcat:accessURL`` is the platform's service route, and
    it shares the ``dcat:DataService`` node of that service.
    """

    def setUp(self):
        self.record = self.record(code="dienste")
        self.wfs_service = self.wfs()
        self.wms_service = self.wms()
        for service in (self.wfs_service, self.wms_service):
            self.record.add_metadata_relation(
                service, origin=MetadataOriginEnum.EDITOR.value,
                is_internal=True)

    def test_each_named_service_answers_one_distribution(self):
        distributions, services = (
            DcatDistributionBuilder(BASE).for_record(self.record))
        self.assertEqual(
            [d.identifier for d in distributions],
            [f"wfs-service/{self.wfs_service.pk}",
             f"wms-service/{self.wms_service.pk}"])
        self.assertEqual(len(services), 2)
        for distribution in distributions:
            self.assertIsNone(distribution.media_type)
            self.assertIsNone(distribution.download_url)
            self.assertIsNotNone(distribution.data_service)

    def test_the_access_url_is_the_platform_service_route(self):
        graph, diagnostics = build_record_graph(self.record, base_url=BASE)
        dataset = self.builder().dataset_uri(self.record)
        nodes = self.distributions_of(graph, dataset)
        self.assertEqual(len(nodes), 2)
        self.assertSetEqual(
            {str(graph.value(node, DCAT.accessURL)) for node in nodes},
            {f"{BASE}/mrmap-proxy/wfs/{self.wfs_service.pk}",
             f"{BASE}/mrmap-proxy/wms/{self.wms_service.pk}"})
        self.assertListEqual(
            [d for d in diagnostics
             if d.defect == DcatTermDiagnostic.DISTRIBUTION_NO_FORMAT], [])

    def test_a_delivered_service_without_an_element_is_no_access_point(self):
        """Only elements deliver: an imported service row stays private."""
        record = self.record(code="gelieferter-dienst")
        record.add_metadata_relation(
            self.wms(), origin=MetadataOriginEnum.CAPABILITIES.value,
            is_internal=False)
        distributions, services = (
            DcatDistributionBuilder(BASE).for_record(record))
        self.assertEqual(distributions, ())
        self.assertEqual(services, ())


class ServiceNodeDerivationTests(DistributionFixtures, TestCase):
    """Version, title and format of a service come from the model only."""

    def setUp(self):
        self.record = self.record(code="dienst-knoten")
        self.service = self.wms()
        self.record.add_metadata_relation(
            self.service, origin=MetadataOriginEnum.EDITOR.value,
            is_internal=True)

    def service_node(self):
        distribution = DcatDistributionBuilder(BASE).for_record(
            self.record)[0][0]
        return distribution.data_service

    def test_a_service_version_answers_its_label_or_literal(self):
        # the enum label for a persisted choice, the own text for a value
        # the enum does not know (data drift)
        self.service.version = 130
        self.assertEqual(self.service_node().version, "1.3.0")
        self.service.version = "3.1.4"
        self.assertEqual(self.service_node().version, "3.1.4")

    def test_a_versionless_service_has_no_version(self):
        self.service.version = None
        self.assertIsNone(self.service_node().version)

    def test_a_service_without_title_answers_the_protocol(self):
        self.service.title = ""
        self.assertEqual(self.service_node().title, "OGC:WMS")

    def test_a_versionless_service_answers_a_single_part_format(self):
        self.service.version = None
        graph, diagnostics = build_record_graph(self.record, base_url=BASE)
        dataset = self.builder().dataset_uri(self.record)
        node = next(iter(self.distributions_of(graph, dataset)))
        self.assertEqual(str(graph.value(node, DCTERMS.format)), "OGC:WMS")
        self.assertListEqual(
            [d for d in diagnostics
             if d.defect == DcatTermDiagnostic.DISTRIBUTION_NO_FORMAT], [])

    def test_a_coupled_element_without_title_answers_its_identifier(self):
        record = self.record(code="element-titel")
        _, layer = self.published(record)
        layer.title = ""
        layer.save()
        distribution = DcatDistributionBuilder(BASE).for_record(
            record)[0][0]
        self.assertEqual(distribution.title, layer.identifier)

    def test_a_blank_element_description_is_not_published(self):
        record = self.record(code="element-leer")
        _, layer = self.published(record)
        layer.abstract = "   "
        layer.save()
        graph, _ = build_record_graph(record, base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        node = next(iter(self.distributions_of(graph, dataset)))
        self.assertIsNone(graph.value(node, DCTERMS.description))

    def test_a_persisted_element_description_answers_dcterms_description(self):
        record = self.record(code="element-beschreibung")
        _, layer = self.published(record)
        layer.abstract = "Kurzbeschreibung des Dienstes"
        layer.save()
        graph, _ = build_record_graph(record, base_url=BASE)
        dataset = self.builder().dataset_uri(record)
        node = next(iter(self.distributions_of(graph, dataset)))
        self.assertEqual(
            str(graph.value(node, DCTERMS.description)),
            "Kurzbeschreibung des Dienstes")


class PrefetchedDistributionTests(DistributionFixtures, TestCase):
    """The prefetch answers the curated and the delivered rows together."""

    def test_merged_prefetch_answers_the_ondemand_derivation(self):
        record = self.record(code="gemischt")
        wms_service = self.wms()
        layer = self.layer(wms_service)
        self.couple(record, layer, curated=True)
        wfs_service = self.wfs()
        feature_type = self.feature_type(wfs_service)
        self.couple(record, feature_type, curated=False)

        fetched = (DatasetMetadataRecord.objects
                   .dcat_records.filter(pk=record.pk)
                   .with_dcat_distributions().get())
        self.assertEqual(len(fetched.dcat_curated_relations), 1)
        self.assertEqual(len(fetched.dcat_delivered_relations), 1)

        distributions, _ = DcatDistributionBuilder(
            BASE).for_record(fetched)
        self.assertEqual(
            [d.identifier for d in distributions],
            [f"wfs-featuretype/{feature_type.pk}",
             f"wms-layer/{layer.pk}"])
        on_demand = DcatDistributionBuilder(BASE).for_record(record)[0]
        self.assertEqual(distributions, on_demand)


class NoFormatDiagnosticTests(DcatFixtures, TestCase):
    """A distribution without any format answer is reported, not dropped."""

    def setUp(self):
        self.builder = dcat_graph.DcatGraphBuilder(BASE)
        self.record = self.record(code="diag")
        self.dataset = URIRef(f"{BASE}/distribution/diag")
        self.distribution = DcatDistribution(
            identifier="wms-service/no-format",
            title="Ohne Format",
            access_url=f"{BASE}/distribution/no-format",
            protocol="",
            version=None,
            media_type=None,
            download_url=None,
            data_service=None)

    def node_of(self, graph, distribution, diagnostics):
        self.builder._distribution_node(
            graph, self.record, self.dataset, distribution, {}, diagnostics)
        node = graph.value(self.dataset, DCAT.distribution)
        self.assertIsNotNone(node)
        return node

    def test_a_distribution_without_format_answers_a_diagnostic(self):
        graph, diagnostics = Graph(), []
        node = self.node_of(graph, self.distribution, diagnostics)
        self.assertIsNone(graph.value(node, DCTERMS.format))
        self.assertIsNone(graph.value(node, DCAT.mediaType))
        self.assertIsNone(graph.value(node, DCAT.downloadURL))
        self.assertListEqual(
            [d.defect for d in diagnostics],
            [DcatTermDiagnostic.DISTRIBUTION_NO_FORMAT])

    def test_a_media_type_prevents_the_diagnostic(self):
        graph, diagnostics = Graph(), []
        distribution = DcatDistribution(**{
            **self.distribution.__dict__, "media_type": "image/png"})
        node = self.node_of(graph, distribution, diagnostics)
        self.assertEqual(str(graph.value(node, DCAT.mediaType)), "image/png")
        self.assertListEqual(diagnostics, [])

    def test_a_protocol_and_version_answer_a_format_without_diagnostic(self):
        graph, diagnostics = Graph(), []
        distribution = DcatDistribution(**{
            **self.distribution.__dict__,
            "protocol": "OGC:WMS", "version": "1.3.0"})
        node = self.node_of(graph, distribution, diagnostics)
        self.assertEqual(str(graph.value(node, DCTERMS.format)),
                         "OGC:WMS 1.3.0")
        self.assertListEqual(diagnostics, [])


class SameServiceSharingTests(DistributionFixtures, TestCase):
    """Several elements of one service answer one shared service node."""

    def setUp(self):
        self.record = self.record(code="zwei-ebenen")
        self.service = self.wms(self.organization)
        self.layer_one = self.layer(self.service)
        self.layer_two = self.layer(self.service)
        self.couple(self.record, self.layer_one)
        self.couple(self.record, self.layer_two)

    def test_two_layers_of_one_service_share_one_distribution_service(self):
        # both relations resolve the same service through the per-record
        # cache: one DcatDataService object, one DataService node
        distributions, services = DcatDistributionBuilder(BASE).for_record(
            self.record)
        self.assertEqual(len(distributions), 2)
        self.assertEqual(len(services), 1)
        self.assertIs(distributions[0].data_service,
                      distributions[1].data_service)
        graph, _ = build_record_graph(self.record, base_url=BASE)
        nodes = self.distributions_of(
            graph, self.builder().dataset_uri(self.record))
        self.assertEqual(len(nodes), 2)
        service_nodes = {self.service_of(graph, node) for node in nodes}
        self.assertEqual(len(service_nodes), 1)

    def test_the_layer_abstract_answers_the_distribution_description(self):
        self.layer_one.abstract = "Kurzbeschreibung der Ebene"
        self.layer_one.save()
        graph, _ = build_record_graph(self.record, base_url=BASE)
        dataset = self.builder().dataset_uri(self.record)
        descriptions = {str(graph.value(node, DCTERMS.description))
                        for node in self.distributions_of(graph, dataset)
                        if graph.value(node, DCTERMS.description)}
        self.assertEqual(descriptions, {"Kurzbeschreibung der Ebene"})


class LayerMediaTypeTests(DistributionFixtures, TestCase):
    """The media type reads the persisted operation URLs, first hit wins."""

    def test_a_media_type_answers_from_the_first_url_holding_one(self):
        # the first GetMap URL holds no media type, the second does: the
        # derivation walks the persisted URLs and answers the first answer
        record = self.record(code="medientyp")
        service, _layer = self.published(record)
        WebMapServiceOperationUrl.objects.create(
            service=service, operation=OGCOperationEnum.GET_MAP.value,
            method=HttpMethodEnum.GET.value,
            url=f"https://example.com/wms/getmap-a/{service.pk}")
        self.getmap_mime(service, "image/png")

        distributions, _services = DcatDistributionBuilder(
            BASE).for_record(record)
        self.assertEqual(len(distributions), 1)
        self.assertEqual(distributions[0].media_type, "image/png")


class LicenceNodeTermsTests(DistributionFixtures, TestCase):
    """The licence node carries the persisted licence terms and page."""

    def setUp(self):
        self.licence = Licence.objects.create(
            name="Datenlizenz Deutschland", identifier="dl-de-by-2-1",
            description="",
            description_url="https://example.com/licenses/dl-de-by")
        self.record = self.record(
            code="lizenz-knoten", licence=self.licence,
            access_constraints="CC BY 4.0 N.L.")
        self.published(self.record)
        self.graph, _ = build_record_graph(self.record, base_url=BASE)
        self.dataset = self.builder().dataset_uri(self.record)
        self.node = next(iter(self.distributions_of(self.graph, self.dataset)))
        self.licence_node = self.graph.value(self.node, DCTERMS.license)

    def test_the_licence_node_answers_its_terms_and_page(self):
        self.assertIsNotNone(self.licence_node)
        self.assertEqual(str(self.graph.value(self.licence_node, RDFS.label)),
                         "Datenlizenz Deutschland")
        self.assertEqual(
            self.graph.value(self.licence_node, FOAF.page),
            URIRef("https://example.com/licenses/dl-de-by"))
        self.assertEqual(str(self.graph.value(self.node, DCTERMS.rights)),
                         "CC BY 4.0 N.L.")


class DeliveringRelationsTests(DcatFixtures, TestCase):
    """The delivering row set merges curated and imported evidence."""

    def test_curated_and_delivered_rows_answer_ordered_and_complete(self):
        record = self.record(code="ausliefernd")
        other = self.record(code="andere-karte")
        service = self.wms(self.organization)
        curated_layer = self.layer(service)
        delivered_layer = self.layer(service)
        inactive_layer = self.layer(service, is_active=False)
        self.couple(record, curated_layer)
        self.couple(record, delivered_layer, curated=False)
        # imported evidence of another record is never an answer here
        self.couple(other, inactive_layer, curated=False)

        rows = delivering_relations(record)
        self.assertEqual([row.pk for row in rows],
                         sorted(row.pk for row in rows))
        self.assertEqual(len(rows), 2)
        self.assertEqual({row.layer_id for row in rows},
                         {curated_layer.pk, delivered_layer.pk})
        # the imported row of the inactive element is excluded, its service
        # would deliver but no live element does
        self.assertNotIn(inactive_layer.pk,
                         {row.layer_id for row in rows})
