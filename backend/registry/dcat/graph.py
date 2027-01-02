"""The rdflib model-to-graph serialisation of dataset metadata records.

One pass over a record set answers the whole DCAT-3 question
(#1898, D2 of docs/source/development/dcat-consumer-standards-decision.rst):
each record becomes one ``dcat:Dataset`` plus its ``dcat:CatalogRecord``,
both reachable from a single ``dcat:Catalog``. The graph is the single
semantic answer -- every content negotiation format of the later endpoint
issue serialises this very graph, none maps the model again (the
one-graph rule of the decision record: Turtle, RDF/XML, JSON-LD and Pretty
JSON are views of one build, never parallel mappings).

Design rules the builder does not negotiate on:

* **Selection**: the record set comes from the one selection policy
  :meth:`registry.querys.dcat.DatasetMetadataRecordQuerySet.exportable`;
  the builder re-decides nothing and trusts the caller's queryset.
* **Authoritative sources**: the builder reads only persisted fields --
  the inventory of ``registry.mappers.configs.dataset`` is the sole
  mapping authority. :func:`assert_mapper_inventory` cross checks the
  readable names of the mapping table against that inventory and the
  models, so a rename which would silently empty a DCAT term raises
  (:class:`DcatMappingError`) instead of quietly dropping it.
* **No invented facts**: no language tag on an untagged literal (the
  model keeps no language for title and abstract), no world bbox for a
  missing extent, no distribution from the parse-only ``online_links``
  (a ``_values`` spec of the mapper which is never persisted). What a
  profile mandates and the registry cannot answer is reported as a
  :class:`DcatTermDiagnostic` -- the mapping-internal counterpart of the
  defect classes of :mod:`registry.querys.dcat`.
* **Access points, not assertions** (#1900): a dataset gets its
  ``dcat:distribution`` nodes and the shared ``dcat:DataService`` behind
  them from the derivation of :mod:`registry.dcat.distribution` -- which
  reads the live couplings of the coupling policy and names only proxy
  routes of this deployment. The graph maps that answer; it derives no
  URL of an upstream service and requests nothing itself.
* **Deterministic content**: the same records in any order produce one
  and the same graph (rdflib graph isomorphism, verified in tests);
  duplicated records collapse to the same triples.
"""
from datetime import date, datetime
from urllib.parse import quote as iri_quote
from urllib.parse import urlsplit

from django.conf import settings
from django.db.models import F
from django.utils import timezone
from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCAT, DCTERMS, FOAF, RDF, RDFS, SKOS, XSD

from registry.dcat.distribution import DcatDistributionBuilder
from registry.settings import (
    MRMAP_DCAT_ATOM_PUBLISHED,
    MRMAP_DCAT_BASE_URL,
    MRMAP_DCAT_DEFAULT_SCHEME,
    MRMAP_DCAT_CATALOG_IDENTIFIER,
    MRMAP_DCAT_DISTRIBUTION_PUBLISHED,
    MRMAP_DCAT_FREQUENCY_AUTHORITY,
    MRMAP_DCAT_LANGUAGE_AUTHORITY,
    MRMAP_DCAT_OGC_API_FEATURES_PUBLISHED,
    MRMAP_DCAT_PUBLISHER_ORGANIZATION,
)

#: the vCard RDF vocabulary GeoDCAT-AP 3.1.0 uses for contact points
VCARD = Namespace("http://www.w3.org/2006/vcard/ns#")  # NOSONAR normative vCard RDF vocabulary identifier of the linked data platform - not a network endpoint
#: the GeoDCAT-AP geometry datatypes (WKT and GML literals)
GEOSPARQL = Namespace("http://www.opengis.net/ont/geosparql#")  # NOSONAR normative GeoSPARQL RDF vocabulary identifier of the linked data platform - not a network endpoint
#: the coordinate reference system of every emitted geometry: longitude /
#: latitude order, as GeoSPARQL demands it in the literal's CRS prefix
CRS84 = URIRef("http://www.opengis.net/def/crs/OGC/1.3/CRS84")  # NOSONAR normative OGC CRS84 identifier of the linked data platform - not a network endpoint
GML = Namespace("http://www.opengis.net/ont/gml#")  # NOSONAR normative GML RDF vocabulary identifier of the linked data platform - not a network endpoint
LOCN = Namespace("http://www.w3.org/ns/locn#")  # NOSONAR normative LOCN RDF vocabulary identifier of the linked data platform - not a network endpoint
DCATAP = Namespace(
    "http://data.europa.eu/aod/namespace#")  # NOSONAR normative DCAT-AP RDF vocabulary identifier of the linked data platform - not a network endpoint
#: the EU Vocabularies data-theme authority GeoDCAT-AP 3.1.0 mandates for
#: ``dcat:theme``. Every data-theme concept of the graph is this URI plus
#: the bare NAL code of the crosswalk below -- the authority is named once.
MDR_DATA_THEME = Namespace(
    "http://publications.europa.eu/resource/authority/data-theme/")  # NOSONAR normative EU Vocabularies Named Authority List identifier of the linked data platform - not a network endpoint
#: the INSPIRE data-theme authority of the same SEMIC alignment, named once
#: for the same reason
INSPIRE_THEME = Namespace(
    "http://inspire.ec.europa.eu/theme/")  # NOSONAR normative INSPIRE Data Specification theme identifier - not a network endpoint

#: the crosswalk of the ISO 19115 topic categories -- kept in the labels
#: of ``registry.enums.iso.CategoryChoices`` -- onto the EU Vocabularies
#: data-theme NAL which GeoDCAT-AP 3.1.0 demands for ``dcat:theme``. It
#: is the composition of SEMICeu's pinned alignments
#: ``iso-topic-categories-to-inspire-themes.rdf`` and
#: ``inspire-themes-to-mdr-data-themes.rdf`` (iso-19139-to-dcat-ap,
#: commit affe07b60ce263362c66f3879ce45b8d77189574, sha256
#: 0ce082a11ecb70edf2e866c9b2a1e7e3f5eae9f0dc076a1e593a663f8a111cfb and
#: 859fc77ea0dee30f08faeccb9a00612f1afbd8a4b0dd64554ff142dd5180d244),
#: as pinned by the accepted spike of
#: docs/source/development/evidence/dcat_spike_1896_mapping.py. Five
#: categories have no counterpart in the alignments and deliberately
#: carry no theme rather than an invented one. The values are the bare NAL
#: codes; the concepts are derived from ``MDR_DATA_THEME``, the one
#: authority constant above.
MDR_THEME_CROSSWALK = {
    "farming": ("AGRI",),
    "biota": ("ENVI",),
    "boundaries": ("GOVE", "SOCI"),
    "climatologyMeteorologyAtmosphere": ("ENVI", "TECH"),
    "environment": ("ENVI",),
    "geoscientificInformation": ("ENVI", "REGI", "TECH"),
    "health": ("HEAL",),
    "imageryBaseMapsEarthCover": ("ENVI", "REGI", "TECH"),
    "location": ("REGI",),
    "oceans": ("ENVI",),
    "planningCadastre": ("ECON", "REGI"),
    "society": ("SOCI",),
    "structure": ("ECON", "ENVI", "REGI"),
    "transportation": ("TRAN",),
}

#: the INSPIRE data themes of the same alignment, emitted alongside the
#: mandatory data-theme concept: every exportable record is a spatial
#: dataset coupled to a live service, for which the INSPIRE Metadata
#: Regulation names these themes. The values are the bare theme names; the
#: concepts are derived from ``INSPIRE_THEME``, the one authority constant
#: above.
INSPIRE_THEME_CROSSWALK = {
    "farming": ("af",),
    "biota": ("sd",),
    "boundaries": ("au", "su"),
    "climatologyMeteorologyAtmosphere": ("ac", "mf"),
    "environment": ("ps",),
    "geoscientificInformation": ("ge", "so"),
    "health": ("hh",),
    "imageryBaseMapsEarthCover": ("lc", "oi"),
    "location": ("ad", "gn"),
    "oceans": ("of", "sr"),
    "planningCadastre": ("cp",),
    "society": ("pd",),
    "structure": ("bu", "ef", "pf"),
    "transportation": ("tn",),
}

#: the crosswalk of GeoDCAT-AP 3.1.0 ("maintenance and update
#: information") from the ISO 19115 maintenance frequency code list --
#: kept in the labels of ``registry.enums.iso.UpdateFrequencyChoices`` --
#: onto the EU Vocabularies Frequency Named Authority List
FREQUENCY_MDR = {
    "continual": "CONT",
    "daily": "DAILY",
    "weekly": "WEEKLY",
    "fortnightly": "BIWEEKLY",
    "monthly": "MONTHLY",
    "quarterly": "QUARTERLY",
    "biannually": "ANNUAL_2",
    "annually": "ANNUAL",
    "as needed": "AS_NEEDED",
    "irregular": "IRREG",
    "not planned": "NOT_PLANNED",
    "unknown": "UNKNOWN",
}

#: every persisted attribute the term mapping reads; each must exist as a
#: field of the dataset model or as a value the ISO dataset mapper writes
#: (``registry.mappers.configs.dataset``) -- checked by
#: :func:`assert_mapper_inventory`
MAPPED_SOURCE_NAMES = frozenset({
    "abstract", "access_constraints", "bounding_geometry", "categories",
    "code", "code_space", "dataset_contact", "date_stamp", "file_identifier",
    "keywords", "languages", "licence", "metadata_contact",
    "resource_identifier", "time_extents", "title", "update_frequency_code",
})


class DcatMappingError(Exception):
    """A mapping source of the authoritative inventory does not exist.

    Raised when the mapper configuration or a model renames a field the
    term mapping reads: a silent empty term is the failure mode this
    error exists to prevent. Also raised for a deployment which names a
    catalogue publisher organization that does not exist.
    """


class DcatTermDiagnostic:
    """One profile-mandated term the registry could not fill.

    The mapping-internal counterpart of the defect classes of
    :mod:`registry.querys.dcat`: it names the record, the dataset node,
    the DCAT term and a stable defect code. The SHACL gate of the later
    endpoint issue validates the graph against the profile shapes; this
    is the report a curator reads without a shapes file.
    """

    #: diagnostic codes, stable identifiers for curators and the API
    MISSING_TITLE = "missing_title"
    MISSING_DESCRIPTION = "missing_description"
    MISSING_IDENTIFIER = "missing_identifier"
    MISSING_DATE_STAMP = "missing_date_stamp"
    MISSING_LANGUAGE = "missing_language"
    MISSING_KEYWORDS = "missing_keywords_and_themes"
    UNKNOWN_EXTENT = "unknown_extent"
    MISSING_CONTACT = "missing_dataset_contact"
    MISSING_LICENSE = "missing_license"
    MISSING_PUBLISHER = "missing_publisher"
    THEME_UNMAPPED = "theme_unmapped_category"
    THEME_MISSING = "theme_missing_category"
    CATALOG_MISSING_PUBLISHER = "catalog_missing_publisher"
    MISSING_DISTRIBUTION = "missing_distribution"
    DISTRIBUTION_NO_FORMAT = "distribution_missing_format"

    def __init__(self, record_id, subject_iri, term, defect):
        self.record_id = str(record_id)
        self.subject_iri = str(subject_iri)
        self.term = term
        self.defect = defect

    def __eq__(self, other):
        if not isinstance(other, DcatTermDiagnostic):
            return NotImplemented
        return self.key() == other.key()

    def __hash__(self):
        return hash(self.key())

    def __repr__(self):
        return (f"<DcatTermDiagnostic {self.defect} term={self.term} "
                f"record={self.record_id}>")

    def key(self):
        return (self.record_id, self.subject_iri, self.term, self.defect)


class DcatGraphBuilder:
    """Builds the DCAT-AP.de graph of exportable dataset records.

    Args:
        base_url (str, optional): the public origin of this deployment,
            for example ``https://geoportal.example.org``. Every stable
            IRI of the graph derives from it. Defaults to the deployment
            configuration ``MRMAP_DCAT_BASE_URL`` (whose fallback is the
            ``EXTERNAL_BASE_URL`` origin); a deployment without any base
            raises instead of inventing identifiers.
    """

    def __init__(self, base_url=None):
        base = (base_url if base_url is not None
                else MRMAP_DCAT_BASE_URL) or ""
        base = base.strip().rstrip("/")
        if base and "//" not in base:
            scheme = MRMAP_DCAT_DEFAULT_SCHEME
            base = f"{scheme}://{base}"
        if not urlsplit(base).netloc:
            raise DcatMappingError(
                "no DCAT base URL: set the deployment configuration "
                "MRMAP_DCAT_BASE_URL (or pass base_url) - the builder "
                "derives every resource IRI from it and never invents one")
        self.base_url = base
        self._derivation = None

    def _distribution_derivation(self):
        """The access point derivation of this deployment, minted once.

        The gates are read at first use, so a deployment which turns on
        the ATOM or OGC API Features gate without the services behind them
        (#1889 on #1887, migration #1893, a real OGC API endpoint) hears
        about it from the first export instead of publishing an empty
        promise.
        """
        if self._derivation is None:
            self._derivation = DcatDistributionBuilder(
                self.base_url,
                atom_published=MRMAP_DCAT_ATOM_PUBLISHED,
                ogc_api_features_published=(
                    MRMAP_DCAT_OGC_API_FEATURES_PUBLISHED))
        return self._derivation

    # identities ----------------------------------------------------------

    def catalog_uri(self):
        """The stable IRI of the platform catalogue node."""
        identifier = (MRMAP_DCAT_CATALOG_IDENTIFIER
                      or urlsplit(self.base_url).netloc)
        return self._uri("backend/api/registry/dcat/catalog", identifier)

    def dataset_uri(self, record):
        """The stable IRI identifying one dataset.

        The identity is the persisted ``resource_identifier`` -- the
        concatenation of ``code_space`` and ``code``, the primary key of
        the selection policy -- falling back to the persisted
        ``file_identifier``, else the primary key. The record's own
        surrogate UUID is deliberately *not* the identity: several
        records of one dataset must resolve to one dataset node, which
        is exactly the identity policy of :mod:`registry.querys.dcat`.
        """
        return self._uri("backend/dataset", self._dataset_identifier(record))

    def _dataset_identifier(self, record):
        """The stable identity text of one dataset (see :meth:`dataset_uri`)."""
        return (getattr(record, "resource_identifier", None)
                or getattr(record, "file_identifier", None)
                or str(record.pk))

    def distribution_uri(self, record, identifier):
        """The stable IRI of one distribution of one dataset (#1900).

        The identity of the access point is prefixed with the identity of
        its dataset, so the same element delivering two datasets answers
        two stable distributions and the node never collides.
        """
        return self._uri("backend/distribution",
                         f"{self._dataset_identifier(record)}::{identifier}")

    def data_service_uri(self, identifier):
        """The stable IRI of one ``dcat:DataService`` (#1900).

        Keyed by the service identity alone, not by any dataset: one
        service serving many datasets is one shared node.
        """
        return self._uri("backend/data-service", identifier)

    def catalog_record_uri(self, record):
        """The stable IRI of the catalogue record of one dataset.

        Derived from the API detail route of the persisted metadata
        record (the ``datasetmetadata`` route of ``registry.urls``) --
        the platform's own representation of the record.
        """
        return self._uri("backend/api/registry/dataset-metadata",
                         str(record.pk))

    def organization_uri(self, organization):
        """The stable IRI of an organization node (publisher, operator)."""
        return self._uri("backend/api/registry/organization",
                         str(organization.pk))

    def _uri(self, route, identifier):
        return URIRef(f"{self.base_url}/{route}/{iri_quote(str(identifier))}")

    # the graph -----------------------------------------------------------

    def build(self, records, catalog_label=None):
        """Build the DCAT graph of a set of exportable records.

        Args:
            records (Iterable[DatasetMetadataRecord]): the record set,
                typically ``DatasetMetadataRecord.objects.dcat_records
                .exportable(...)`` -- the selection policy decides which
                records are exportable, this builder does not
            catalog_label (str, optional): human readable catalogue name;
                defaults to ``SITE_NAME``, else the host of the base URL

        Returns:
            tuple: ``(graph, diagnostics)`` with the rdflib ``Graph``
            and a deterministically sorted tuple of
            :class:`DcatTermDiagnostic`
        """
        assert_mapper_inventory()
        graph = Graph()
        self._bind(graph)
        diagnostics = []

        catalog = self.catalog_uri()
        self._catalog_node(graph, catalog, catalog_label, diagnostics)

        # one record is mapped exactly once: the selection queryset can
        # deliver the same record through more than one joined service, and
        # a second pass would mint fresh blank nodes for its extent, temporal
        # policy and contacts instead of collapsing into the same graph
        mapped = set()
        # the dcat:DataService nodes are collected across the whole build:
        # a service serves the datasets of every record which reaches it, so
        # its dcat:servesDataset can only be completed once all of them are
        # known -- emitting it per record would let earlier datasets slip
        # out of a service node discovered later
        service_nodes = {}
        for record in records:
            if record.pk in mapped:
                continue
            mapped.add(record.pk)
            self._record_node(graph, record, catalog, diagnostics,
                              service_nodes)

        self._data_service_nodes(graph, service_nodes)

        diagnostics.sort(key=lambda diagnostic: diagnostic.key())
        return graph, tuple(diagnostics)

    def build_record(self, record, catalog_label=None):
        """Build the one-graph view of a single dataset (D3).

        The single-dataset answer carries the record's ``dcat:Dataset``,
        its ``dcat:CatalogRecord`` and the catalogue entry they belong
        to: the same subgraph the catalogue graph holds for that record,
        so both views agree on every shared term.
        """
        return self.build([record], catalog_label=catalog_label)

    def serialise(self, graph, format="turtle", **options):
        """Serialise one already built graph.

        All content negotiation formats flow through this one method of
        the one graph -- a format never maps the model again.
        """
        return graph.serialize(format=format, **options)

    def _bind(self, graph):
        """Bind the conventional prefixes of the profile vocabularies."""
        for prefix, namespace in (
                ("dcat", DCAT), ("dcatap", DCATAP), ("dcterms", DCTERMS),
                ("foaf", FOAF), ("geosparql", GEOSPARQL), ("gml", GML),
                ("locn", LOCN), ("rdfs", RDFS), ("skos", SKOS),
                ("vcard", VCARD), ("xsd", XSD)):
            graph.bind(prefix, namespace, override=False)

    # nodes ---------------------------------------------------------------

    def _catalog_node(self, graph, catalog, catalog_label, diagnostics):
        graph.add((catalog, RDF.type, DCAT.Catalog))
        label = (catalog_label
                 or getattr(settings, "SITE_NAME", None)
                 or urlsplit(self.base_url).netloc)
        graph.add((catalog, DCTERMS.title, Literal(label)))
        graph.add((catalog, DCTERMS.identifier,
                   Literal(urlsplit(self.base_url).netloc)))
        publisher = self._catalog_publisher(graph, catalog, diagnostics)
        if publisher is not None:
            graph.add((catalog, DCTERMS.publisher, publisher))

    def _catalog_publisher(self, graph, catalog, diagnostics):
        """The platform organization named by the deployment, if any.

        The registry holds no platform owner of its own; the deployment
        answers with ``MRMAP_DCAT_PUBLISHER_ORGANIZATION``, the name of
        the organization which operates the catalogue. A deployment
        which names none is reported, never guessed; naming an unknown
        organization is a configuration error.
        """
        name = MRMAP_DCAT_PUBLISHER_ORGANIZATION
        if not name:
            diagnostics.append(DcatTermDiagnostic(
                catalog, catalog, "dcterms:publisher",
                DcatTermDiagnostic.CATALOG_MISSING_PUBLISHER))
            return None
        from accounts.models import Organization
        organization = Organization.objects.filter(name=name).order_by(
            "pk").first()
        if organization is None:
            raise DcatMappingError(
                f"MRMAP_DCAT_PUBLISHER_ORGANIZATION names the organization "
                f"{name!r} which the registry does not hold")
        return self._organization_node(graph, organization)

    def _record_node(self, graph, record, catalog, diagnostics,
                     service_nodes):
        dataset = self.dataset_uri(record)
        catalog_record = self.catalog_record_uri(record)
        stamp = _xsd_datetime(record.date_stamp)

        graph.add((catalog, DCAT.record, catalog_record))
        graph.add((catalog_record, RDF.type, DCAT.CatalogRecord))
        graph.add((catalog_record, FOAF.primaryTopic, dataset))
        graph.add((catalog_record, DCTERMS.isVersionOf, dataset))
        # the catalogue record's own page: the API detail route of the
        # persisted metadata record, the platform's representation of it
        graph.add((catalog_record, FOAF.page, URIRef(str(catalog_record))))
        if stamp is not None:
            graph.add((catalog_record, DCTERMS.modified, stamp))
        else:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, catalog_record, "dcterms:modified",
                DcatTermDiagnostic.MISSING_DATE_STAMP))

        self._dataset_node(graph, record, dataset, catalog, stamp,
                           diagnostics, service_nodes)

    def _dataset_node(self, graph, record, dataset, catalog, stamp,
                      diagnostics, service_nodes):
        graph.add((dataset, RDF.type, DCAT.Dataset))
        graph.add((dataset, DCTERMS.isPartOf, catalog))

        title = _text(record.title)
        if title:
            graph.add((dataset, DCTERMS.title, Literal(title)))
        else:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcterms:title",
                DcatTermDiagnostic.MISSING_TITLE))
        abstract = _text(record.abstract)
        if abstract:
            graph.add((dataset, DCTERMS.description, Literal(abstract)))
        else:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcterms:description",
                DcatTermDiagnostic.MISSING_DESCRIPTION))

        identity = _text(record.resource_identifier) or _identity(record)
        if identity:
            graph.add((dataset, DCTERMS.identifier, Literal(identity)))
        else:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcterms:identifier",
                DcatTermDiagnostic.MISSING_IDENTIFIER))

        # dcterms:language carries the persisted languages -- the
        # authoritative answer of the model. Title and abstract stay
        # untagged: the model keeps no language for them and a fabricated
        # tag would assert a fact the registry does not hold.
        self._languages(graph, record, dataset, diagnostics)

        if stamp is not None:
            graph.add((dataset, DCTERMS.issued, stamp))
            graph.add((dataset, DCTERMS.modified, stamp))
        else:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcterms:issued",
                DcatTermDiagnostic.MISSING_DATE_STAMP))

        keywords = self._keywords(graph, record, dataset)
        themes = self._themes(graph, record, dataset, diagnostics)
        if not keywords and not themes:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcat:keyword/dcat:theme",
                DcatTermDiagnostic.MISSING_KEYWORDS))

        frequency = _frequency_uri(record)
        if frequency is not None:
            graph.add((dataset, DCTERMS.accrualPeriodicity, frequency))

        access_constraints = _text(record.access_constraints)
        if access_constraints:
            graph.add((dataset, DCTERMS.accessRights,
                       Literal(access_constraints)))

        self._spatial(graph, record, dataset, diagnostics)
        self._temporal(graph, record, dataset)
        self._contacts(graph, record, dataset, diagnostics)
        self._publisher(graph, record, dataset, diagnostics)
        self._license(graph, record, dataset, diagnostics)
        self._distributions(graph, record, dataset, diagnostics,
                            service_nodes)

    def _languages(self, graph, record, dataset, diagnostics):
        """``dcterms:language`` from the persisted languages of the model.

        ``value`` is the numeric primary key of the choice model; the MDR
        authority is named by the uppercase ISO 639-2/B code, which is the
        choice label -- never the number.
        """
        languages = list(record.languages.order_by("value"))
        for language in languages:
            code = _text(language.get_label())
            if code is None:
                continue
            uri = URIRef(f"{MRMAP_DCAT_LANGUAGE_AUTHORITY}{code.upper()}")
            graph.add((dataset, DCTERMS.language, uri))
            graph.add((uri, RDFS.label, Literal(code)))
        if not languages:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcterms:language",
                DcatTermDiagnostic.MISSING_LANGUAGE))

    def _keywords(self, graph, record, dataset):
        """``dcat:keyword`` from the persisted keywords of the model."""
        keywords = sorted(
            (keyword for keyword
             in record.keywords.values_list("keyword", flat=True)
             if _text(keyword)),
            key=lambda keyword: keyword.casefold())
        for keyword in keywords:
            graph.add((dataset, DCAT.keyword, Literal(_text(keyword))))
        return keywords

    def _themes(self, graph, record, dataset, diagnostics):
        """``dcat:theme`` from the persisted ISO topic categories.

        GeoDCAT-AP 3.1.0 demands the EU Vocabularies data-theme NAL for
        the term; the categories of the model are ISO 19115 ones, so the
        concepts come from the pinned SEMIC alignment crosswalk (plus the
        equal-named INSPIRE theme of the same alignment). A category the
        alignments do not cover is reported, never guessed.
        """
        themes = []
        for category in record.categories.order_by("value"):
            label = _text(category.get_label())
            concepts = _theme_concepts(label)
            if not concepts:
                diagnostics.append(DcatTermDiagnostic(
                    record.pk, dataset, "dcat:theme",
                    DcatTermDiagnostic.THEME_UNMAPPED))
                continue
            for theme, code in concepts:
                themes.append(theme)
                graph.add((dataset, DCAT.theme, theme))
                graph.add((theme, SKOS.prefLabel, Literal(code)))
        if not themes:
            # GeoDCAT-AP demands at least one theme; a record without any
            # usable category cannot answer it and says so
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcat:theme",
                DcatTermDiagnostic.THEME_MISSING))
        return themes

    # terms ---------------------------------------------------------------

    def _spatial(self, graph, record, dataset, diagnostics):
        wkt = self._geometry_wkt(record)
        if wkt is None:
            # an unknown extent stays unknown: never a world bbox
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcat:spatial/resolvedAtLeastTo",
                DcatTermDiagnostic.UNKNOWN_EXTENT))
            return
        extent = BNode()
        graph.add((dataset, DCTERMS.spatial, extent))
        graph.add((extent, RDF.type, DCTERMS.Location))
        # GeoSPARQL requires the CRS inside the literal itself, never in a
        # separate property: the URI prefix fixes longitude/latitude order
        graph.add((extent, LOCN.geometry,
                   Literal(f"<{CRS84}> {wkt}",
                           datatype=GEOSPARQL.wktLiteral)))
        bbox = _bbox_wkt(wkt)
        if bbox is not None:
            graph.add((extent, DCAT.bbox,
                       Literal(f"<{CRS84}> {bbox}",
                               datatype=GEOSPARQL.wktLiteral)))

    def _temporal(self, graph, record, dataset):
        """dcat:TemporalPolicy from the persisted time extents."""
        for extent in record.time_extents.order_by(
                F("begin").asc(nulls_last=True),
                F("end").asc(nulls_last=True), "pk"):
            begin = _xsd_date(extent.begin)
            end = _xsd_date(extent.end)
            if begin is None and end is None:
                continue
            node = BNode()
            graph.add((dataset, DCTERMS.temporal, node))
            if begin is not None:
                graph.add((node, DCAT.startDate, begin))
            if end is not None:
                graph.add((node, DCAT.endDate, end))

    def _contacts(self, graph, record, dataset, diagnostics):
        dataset_contact = getattr(record, "dataset_contact", None)
        if dataset_contact is None:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcat:contactPoint",
                DcatTermDiagnostic.MISSING_CONTACT))
        seen = set()
        for contact in (dataset_contact, getattr(record, "metadata_contact",
                                                 None)):
            # the mapper often persists one and the same contact for both
            # roles -- the dataset then answers with one contact point, not
            # two copies of it
            if contact is not None and contact.pk not in seen:
                seen.add(contact.pk)
                graph.add((dataset, DCAT.contactPoint,
                           self._contact_node(graph, contact)))

    def _contact_node(self, graph, contact):
        """One vCard contact point of the persisted metadata contact."""
        node = BNode()
        graph.add((node, RDF.type, VCARD.Kind))
        name = _text(contact.name) or _text(contact.person_name)
        if name:
            graph.add((node, VCARD.fn, Literal(name)))
        email = _text(contact.email)
        if email:
            graph.add((node, VCARD.hasEmail, URIRef(f"mailto:{email}")))
        phone = _text(contact.phone)
        if phone:
            graph.add((node, VCARD.hasTelephone, URIRef(f"tel:{phone}")))
        return node

    def _publisher(self, graph, record, dataset, diagnostics):
        """dcterms:publisher from the evidence of the selection policy."""
        from registry.querys.dcat import publisher_organization
        organization = publisher_organization(record)
        if organization is None:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcterms:publisher",
                DcatTermDiagnostic.MISSING_PUBLISHER))
            return
        publisher = self._organization_node(graph, organization)
        graph.add((dataset, DCTERMS.publisher, publisher))
        graph.add((dataset, DCTERMS.creator, publisher))

    def _organization_node(self, graph, organization):
        node = URIRef(self.organization_uri(organization))
        graph.add((node, RDF.type, FOAF.Organization))
        name = _text(getattr(organization, "name", None))
        if name:
            graph.add((node, FOAF.name, Literal(name)))
        person = _text(getattr(organization, "person_name", None))
        if person:
            graph.add((node, VCARD.fn, Literal(person)))
        email = _text(getattr(organization, "email", None))
        if email:
            graph.add((node, VCARD.hasEmail, URIRef(f"mailto:{email}")))
        phone = _text(getattr(organization, "phone", None))
        if phone:
            graph.add((node, VCARD.hasTelephone, URIRef(f"tel:{phone}")))
        address = _address_literal(organization)
        if address is not None:
            graph.add((node, VCARD.hasAddress, address))
        return node

    def _license(self, graph, record, dataset, diagnostics):
        """dcterms:license from the persisted licence of the record."""
        licence = getattr(record, "licence", None)
        if licence is None:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcterms:license",
                DcatTermDiagnostic.MISSING_LICENSE))
            return
        node = self._license_uri(licence)
        graph.add((dataset, DCTERMS.license, node))
        graph.add((node, RDF.type, DCTERMS.LicenseDocument))
        name = _text(licence.name)
        if name:
            graph.add((node, RDFS.label, Literal(name)))
        identifier = _text(licence.identifier)
        if identifier:
            graph.add((node, DCTERMS.identifier, Literal(identifier)))
        url = _text(getattr(licence, "description_url", None))
        if url:
            graph.add((node, FOAF.page, URIRef(url)))

    def _license_uri(self, licence):
        """The stable IRI of one persisted licence.

        The dataset node and its distributions share this one node: the
        licence of a record is the single authoritative licence of the
        model, never a per-node decision.
        """
        return URIRef(self._uri("backend/license", str(licence.pk)))

    # access points ---------------------------------------------------------

    def _distributions(self, graph, record, dataset, diagnostics,
                       service_nodes):
        """``dcat:distribution`` and the ``dcat:DataService`` behind them.

        The derivation of :mod:`registry.dcat.distribution` decides which
        access points the live couplings of the record answer; this method
        maps them and registers the datasets of their services into
        ``service_nodes`` for the shared completion in :meth:`build`.
        """
        if not MRMAP_DCAT_DISTRIBUTION_PUBLISHED:
            return
        distributions, services = \
            self._distribution_derivation().for_record(record)
        if not distributions:
            # exportable means evidenced by the coupling policy; a record
            # whose evidence names no OGC access point is published as a
            # description without access and says so
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcat:distribution",
                DcatTermDiagnostic.MISSING_DISTRIBUTION))
            return
        service_uris = {}
        for service in services:
            service_uri = URIRef(self.data_service_uri(service.key()))
            service_uris[service.key()] = service_uri
            entry = service_nodes.get(service.key())
            if entry is None:
                service_nodes[service.key()] = [service_uri, service,
                                                {dataset}]
            else:
                entry[2].add(dataset)
        for distribution in distributions:
            self._distribution_node(graph, record, dataset, distribution,
                                    service_uris, diagnostics)

    def _distribution_node(self, graph, record, dataset, distribution,
                           service_uris, diagnostics):
        """One ``dcat:Distribution`` of one dataset, as the derivation answered.

        ``dcat:downloadURL`` appears only when the derivation holds a
        genuine file; an access point of a service is an access URL, never
        a download. Format and media type are emitted as the model holds
        them; both unknown is reported, never completed by a guess.
        """
        node = URIRef(self.distribution_uri(record, distribution.key()))
        graph.add((dataset, DCAT.distribution, node))
        graph.add((node, RDF.type, DCAT.Distribution))
        if distribution.title:
            graph.add((node, DCTERMS.title, Literal(distribution.title)))
        if distribution.description:
            graph.add((node, DCTERMS.description,
                       Literal(distribution.description)))
        graph.add((node, DCAT.accessURL, URIRef(distribution.access_url)))
        if distribution.download_url:
            graph.add((node, DCAT.downloadURL,
                       URIRef(distribution.download_url)))
        media_type = _text(distribution.media_type)
        if media_type:
            graph.add((node, DCAT.mediaType, Literal(media_type)))
        fmt = " ".join(
            part for part in (distribution.protocol, distribution.version)
            if part)
        if fmt:
            graph.add((node, DCTERMS.format, Literal(fmt)))
        elif not media_type:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, node, "dcterms:format/dcat:mediaType",
                DcatTermDiagnostic.DISTRIBUTION_NO_FORMAT))
        if distribution.licence is not None:
            graph.add((node, DCTERMS.license,
                       self._license_uri(distribution.licence)))
        if distribution.rights:
            graph.add((node, DCTERMS.rights, Literal(distribution.rights)))
        service = distribution.data_service
        if service is not None:
            graph.add((node, DCAT.accessService,
                       service_uris[service.key()]))

    def _data_service_nodes(self, graph, service_nodes):
        """The shared ``dcat:DataService`` nodes, complete with their datasets.

        Emitted after every record has been mapped: a service serves the
        datasets of the whole catalogue, which is only knowable once all
        of them entered the graph. Ordered by the stable identifier, every
        dataset of one node by its IRI, so the answer is deterministic.
        """
        for identifier in sorted(service_nodes):
            service_uri, service, datasets = service_nodes[identifier]
            graph.add((service_uri, RDF.type, DCAT.DataService))
            graph.add((service_uri, DCAT.endpointURL,
                       URIRef(service.endpoint_url)))
            if service.title:
                graph.add((service_uri, DCTERMS.title,
                           Literal(service.title)))
            graph.add((service_uri, DCTERMS.identifier,
                       Literal(service.identifier)))
            for dataset in sorted(datasets, key=str):
                graph.add((service_uri, DCAT.servesDataset, dataset))

    # geometry ------------------------------------------------------------

    def _geometry_wkt(self, record):
        """The record's extent as GeoDCAT-AP geometry text in CRS84.

        ``bounding_geometry`` is persisted in Web Mercator (the mapper
        normalises every parsed extent to it); GeoDCAT-AP demands
        longitude/latitude order in OGC:CRS84, so the geometry is
        transformed before its WKT is read. A missing or empty geometry
        answers ``None`` and the caller omits the term rather than
        fabricating a world bbox. A geometry without an srid answers
        ``None`` too: its coordinates belong to no known CRS and GDAL
        would silently assume lon/lat on transform -- a guess the
        profile forbids as much as a world bbox.
        """
        geometry = getattr(record, "bounding_geometry", None)
        if geometry is None or geometry.empty:
            return None
        if not geometry.srid:
            return None
        try:
            if geometry.srid != 4326:
                geometry = geometry.clone()
                geometry.transform(4326)
        except Exception:
            return None
        if geometry.empty:
            return None
        return _text(geometry.wkt)


def build_catalog_graph(records, base_url=None, catalog_label=None):
    """Functional entry: the catalogue graph of exportable records."""
    return DcatGraphBuilder(base_url=base_url).build(
        records, catalog_label=catalog_label)


def build_record_graph(record, base_url=None, catalog_label=None):
    """Functional entry: the one-graph view of a single dataset."""
    return DcatGraphBuilder(base_url=base_url).build_record(
        record, catalog_label=catalog_label)


def assert_mapper_inventory():
    """Cross check the mapping table against the sole mapping authority.

    Every readable name of :data:`MAPPED_SOURCE_NAMES` must exist as a
    field of the dataset model or as a name the ISO dataset mapper
    persists. A rename in ``registry.mappers.configs.dataset`` or in the
    models raises :class:`DcatMappingError` instead of silently emptying
    a DCAT term.
    """
    from registry.mappers.configs.dataset import XPATH_MAP
    from registry.models.metadata import DatasetMetadataRecord

    written = set()
    for node in XPATH_MAP.get(("ISO", "dataset"), {}).values():
        # the node keys ``_namespaces`` etc. are configuration, not nodes
        if not isinstance(node, dict):
            continue
        for field_name, spec in node.get("fields", {}).items():
            written.add(field_name)
            name = _spec_name(spec)
            if name:
                written.add(name)
    model_fields = {
        field.name for field in DatasetMetadataRecord._meta.get_fields()}
    missing = sorted(name for name in MAPPED_SOURCE_NAMES
                     if name not in written and name not in model_fields)
    if missing:
        raise DcatMappingError(
            f"the DCAT mapping reads {', '.join(missing)}, which neither "
            "the ISO dataset mapper inventory nor the dataset model "
            "answers - the mapping table and its authoritative source "
            "drifted apart")


# plumbing ----------------------------------------------------------------


def _spec_name(spec):
    """The persisted attribute name a mapper spec writes, if any."""
    if isinstance(spec, dict):
        return spec.get("_name") or spec.get("name")
    if isinstance(spec, str) and not spec.startswith("@"):
        return spec
    return None


def _text(value):
    """The stripped text of a model value, or ``None``."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _identity(record):
    """The fallback identity text of a record without a resource id."""
    code = _text(record.code)
    if not code:
        return None
    code_space = _text(record.code_space)
    return f"{code_space}/{code}" if code_space else code


def _xsd_datetime(value):
    """An ``xsd:dateTime`` literal from a persisted datetime, or None."""
    if isinstance(value, datetime):
        aware = (value if timezone.is_aware(value)
                 else timezone.make_aware(
                     value, timezone.get_current_timezone()))
        return Literal(aware.isoformat(), datatype=XSD.dateTime)
    if isinstance(value, date):
        return Literal(value.isoformat(), datatype=XSD.date)
    return None


def _xsd_date(value):
    """An ``xsd:date`` literal from a persisted datetime or date."""
    if isinstance(value, datetime):
        return Literal(value.date().isoformat(), datatype=XSD.date)
    if isinstance(value, date):
        return Literal(value.isoformat(), datatype=XSD.date)
    return None


def _frequency_uri(record):
    """The EU Vocabularies frequency URI of the persisted ISO code."""
    code = getattr(record, "update_frequency_code", None)
    if code is None:
        return None
    from registry.enums.iso import UpdateFrequencyChoices
    try:
        label = UpdateFrequencyChoices(code).label
    except ValueError:
        return None
    mdr = FREQUENCY_MDR.get(label)
    if mdr is None:
        return None
    return URIRef(f"{MRMAP_DCAT_FREQUENCY_AUTHORITY}{mdr}")


def _theme_concepts(label):
    """The theme concepts of one persisted ISO topic category label.

    Both crosswalks hold the bare concept codes; a concept is the one
    authority constant of its vocabulary plus the code, so the pair of
    URI and code is what the graph adds as ``dcat:theme`` and
    ``skos:prefLabel`` of it.
    """
    mdr = [(URIRef(f"{MDR_DATA_THEME}{code}"), code)
           for code in MDR_THEME_CROSSWALK.get(label, ())]
    inspire = [(URIRef(f"{INSPIRE_THEME}{code}"), code)
               for code in INSPIRE_THEME_CROSSWALK.get(label, ())]
    return mdr + inspire


def _bbox_wkt(wkt):
    """The CRS84 bounding box of a WKT geometry as WKT polygon text."""
    try:
        from django.contrib.gis.geos import GEOSGeometry
        geometry = GEOSGeometry(wkt)
    except Exception:
        return None
    if geometry.empty:
        return None
    x_min, y_min, x_max, y_max = geometry.extent
    return (f"POLYGON(({x_min} {y_min},{x_min} {y_max},{x_max} {y_max},"
            f"{x_max} {y_min},{x_min} {y_min}))")


def _address_literal(organization):
    """The vCard structured address text of a persisted contact block."""
    parts = [
        _text(getattr(organization, name, None))
        for name in ("address", "postal_code", "city", "state_or_province",
                     "country")]
    parts = [part for part in parts if part]
    if not parts:
        return None
    return Literal("\n".join(parts))
