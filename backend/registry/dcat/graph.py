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
  (a ``_values`` spec of the mapper which is never persisted), no HVD
  category without keyword evidence of one of the six Annex I categories
  of the HVD regulation. What a profile mandates and the registry cannot
  answer is reported as a :class:`DcatTermDiagnostic` -- the
  mapping-internal counterpart of the defect classes of
  :mod:`registry.querys.dcat`.
* **Pinned vocabularies**: the DCAT-AP.de licence list, the six HVD
  categories and the theme, frequency and language crosswalks are
  versioned constants of this module -- :data:`DCAT_VOCABULARIES` names
  the pinned release of each. A build never asks a vocabulary host for
  anything; export and CI are offline by design.
* **Deterministic content**: the same records in any order produce one
  and the same graph (rdflib graph isomorphism, verified in tests);
  duplicated records collapse to the same triples.
"""
import re
from datetime import date, datetime, timezone as datetime_timezone
from urllib.parse import quote as iri_quote
from urllib.parse import urlsplit

from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCAT, DCTERMS, FOAF, RDF, RDFS, SKOS, XSD

from registry.settings import (
    MRMAP_DCAT_BASE_URL,
    MRMAP_DCAT_DEFAULT_SCHEME,
    MRMAP_DCAT_CATALOG_IDENTIFIER,
    MRMAP_DCAT_FREQUENCY_AUTHORITY,
    MRMAP_DCAT_LANGUAGE_AUTHORITY,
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
#: the property vocabulary of the DCAT-AP High Value Datasets profile,
#: source of ``r5r:applicableLegislation`` and ``r5r:hvdCategory``
R5R = Namespace("http://data.europa.eu/r5r/")  # NOSONAR normative DCAT-AP HVD RDF vocabulary identifier of the linked data platform - not a network endpoint
#: the DCAT-AP.de licence authority -- the only scheme a
#: ``dcterms:license`` node of a mapped licence may use
DCAT_AP_LICENSES = "http://dcat-ap.de/def/licenses/"  # NOSONAR normative DCAT-AP.de licence vocabulary identifier of the linked data platform - not a network endpoint

#: the pinned release of every vocabulary this module crosswalks; the
#: version manifest of the one-graph rule -- an export never asks a
#: vocabulary host, it uses these constants (issue #1899)
DCAT_VOCABULARIES = {
    "dcat-ap-de-licenses": "20210721",
    "hvd-categories": "2.2 (20240612-0)",
    "dcat-ap-hvd": "3.0.0-hvd",
}
#: the ELI URI of Commission Implementing Regulation (EU) 2023/138, the
#: High Value Datasets regulation whose Annex I defines the categories
HVD_APPLICABLE_LEGISLATION = URIRef(
    "http://data.europa.eu/eli/reg_impl/2023/138/oj")  # NOSONAR normative ELI identifier of the linked data platform - not a network endpoint
#: the versioned scheme URI the DCAT-AP HVD 3.0.0-hvd SHACL shapes demand
#: for the range of ``r5r:hvdCategory``
HVD_CATEGORY_SCHEME = URIRef(
    "http://data.europa.eu/bna/asd487ae75")  # NOSONAR normative EU Vocabularies scheme identifier of the linked data platform - not a network endpoint
#: the six Annex I categories of Regulation (EU) 2023/138 as concepts of
#: the EU Vocabularies high-value-dataset-category NAL; the preferred
#: labels are the English ones of the pinned DCAT-AP HVD release, the
#: German ones are the Annex I wording of the regulation itself (verified
#: against EUR-Lex CELEX 32023R0138)
HVD_CONCEPTS = {
    "geospatial": ("bna/c_ac64a52d", "Geospatial", "Georaum"),
    "earth_observation_environment": (
        "bna/c_dd313021", "Earth observation and environment",
        "Erdbeobachtung und Umwelt"),
    "meteorological": ("bna/c_164e0bf5", "Meteorological", "Meteorologie"),
    "statistics": ("bna/c_e1da4e07", "Statistics", "Statistik"),
    "companies_company_ownership": (
        "bna/c_a9135398", "Companies and company ownership",
        "Unternehmen und Eigentümerschaft von Unternehmen"),
    "mobility": ("bna/c_b79e35eb", "Mobility", "Mobilität"),
}
#: the concept URI of each category: the scheme above plus the NAL code
HVD_CONCEPT_URIS = {
    category: URIRef(
        f"{str(HVD_CATEGORY_SCHEME).rsplit('/', 1)[0]}/{suffix}")
    for category, (suffix, _, _) in HVD_CONCEPTS.items()
}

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

#: The ISO 639-2/T codes which are aliases of an ISO 639-2/B code (the 20
#: entries of the ISO 639-2 change note: the T codes were added as aliases
#: and the EU MDR language authority is based on the B code list). A choice
#: row stores whichever form its harvested ``codelist`` document named --
#: ``language_to_enum`` persists the codeListValue verbatim -- so a harvested
#: record can name ``ger`` where the authority's concept is ``DEU``. Both
#: forms of a pair share the B code as the label-based enum name, so
#: normalizing to B and uppercasing names exactly one MDR concept per
#: language; every other code already equals its own concept.
ISO_639_2_T_TO_B = {
    "alb": "sqi", "arm": "hye", "baq": "eus", "bur": "mya", "chi": "zho",
    "cze": "ces", "dut": "nld", "fre": "fra", "geo": "kat", "ger": "deu",
    "gre": "ell", "ice": "isl", "mac": "mkd", "mao": "mri", "may": "msa",
    "per": "fas", "rum": "ron", "slo": "slk", "tib": "bod", "wel": "cym",
}

#: the authority suffixes of the licences which the spelling table below
#: also names: one definition per licence, the value of
#: ``_LICENSE_NAME_SPELLINGS``, so a suffix is never spelled differently
#: in the two tables; every one of them is a concept of the pinned
#: release of the manifest
_LICENSE_DL_BY_DE = "dl-by-de/2.0"
_LICENSE_DL_ZERO_DE = "dl-zero-de/2.0"
_LICENSE_CC_BY = "cc-by/4.0"
_LICENSE_CC_BY_SA = "cc-by-sa/4.0"
_LICENSE_CC_BY_ND = "cc-by-nd/4.0"
_LICENSE_CC_BY_NC = "cc-by-nc/4.0"
_LICENSE_CC_ZERO = "cc-zero"

#: the licence list of the release pinned as
#: ``DCAT_VOCABULARIES["dcat-ap-de-licenses"]`` (``20210721``), transcribed
#: from the authority document ``http://dcat-ap.de/def/licenses/20210721.ttl``
#: in its own order: every ``skos:Concept`` of the scheme with the source
#: URL of its own ``foaf:homepage``. This manifest is the sole authority of
#: what a licence of the vocabulary is -- no entry is ever added or
#: reworded by hand, and updating the release means transcribing the new
#: document whole. The five ``other-*`` concepts state a category and
#: answer no homepage of their own; the graph's use of a source URL is
#: recognition input only, the emitted licence URI is always the authority
#: ``DCAT_AP_LICENSES`` URI of the suffix.
DCAT_AP_DE_LICENSES_MANIFEST = (
    ("dl-zero-de/2.0", "https://www.govdata.de/dl-de/zero-2-0"),
    ("dl-by-de/2.0", "https://www.govdata.de/dl-de/by-2-0"),
    ("cc-by/4.0", "http://creativecommons.org/licenses/by/4.0/"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("apache", "http://www.apache.org/licenses"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("bsd", "http://www.opensource.org/licenses/bsd-license.php"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("cc-by", "http://www.opendefinition.org/licenses/cc-by"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("cc-by-de/3.0", "https://creativecommons.org/licenses/by/3.0/de/"),
    ("cc-by-sa", "http://www.opendefinition.org/licenses/cc-by-sa"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("cc-by-sa-de/3.0",
     "https://creativecommons.org/licenses/by-sa/3.0/de/"),
    ("cc-by-sa/4.0", "http://creativecommons.org/licenses/by-sa/4.0/"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("ccpdm/1.0", "http://creativecommons.org/publicdomain/mark/1.0/"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("cc-zero", "http://www.opendefinition.org/licenses/cc-zero"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("dl-by-de/1.0", "https://www.govdata.de/dl-de/by-1-0"),
    ("geonutz/20130319",
     "https://sg.geodatenzentrum.de/web_public/gdz/lizenz/geonutzv.pdf"),
    ("geoNutz/20131001", "http://www.stadtentwicklung.berlin.de/geoinformation/download/nutzIII.pdf"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("gfdl", "http://www.opendefinition.org/licenses/gfdl"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("gpl/3.0", "http://www.opensource.org/licenses/gpl-3.0.html"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("mozilla", "http://www.mozilla.org/MPL"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("odbl", "http://www.opendefinition.org/licenses/odc-odbl"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("odby", "http://www.opendefinition.org/licenses/odc-by"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("odcpddl", "http://www.opendefinition.org/licenses/odc-pddl"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("officialWork", "http://www.gesetze-im-internet.de/urhg/__5.html"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("other-open", None),
    ("other-opensource", None),
    ("cc-by-nc", "http://creativecommons.org/licenses/by-nc/"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("cc-by-nc-de/3.0", "https://creativecommons.org/licenses/by-nc/3.0/de/"),
    ("cc-by-nc/4.0", "http://creativecommons.org/licenses/by-nc/4.0/"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("cc-by-nd", "http://creativecommons.org/licenses/by-nd/3.0/"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("cc-by-nd/3.0", "http://creativecommons.org/licenses/by-nd/3.0/"),  # NOSONAR normative DCAT-AP.de licence manifest URI of the linked data platform - recognition input only, never fetched
    ("cc-by-nd/4.0", "https://creativecommons.org/licenses/by-nd/4.0/"),
    ("dl-by-nc-de/1.0", "https://www.govdata.de/dl-de/by-nc-1-0"),
    ("other-closed", None),
    ("other-commercial", None),
    ("other-freeware", None),
)

#: the RDF property of the licence node of a distribution; the same term the
#: recognition diagnostics of :meth:`DcatGraphBuilder._license` name
_LICENSE_TERM = "dcterms:license"

#: the crosswalk of the persisted ``registry.models.Licence`` identity onto
#: the official URI, derived from the manifest above and nothing else: the
#: authority suffix onto the source URL of its authority document where the
#: document knows one -- that URL is one of the three recognition inputs of
#: a persisted licence. A licence which none of the recognition inputs
#: answers stays a local node or the authority's own "other" statement and
#: is reported, never guessed into an open or closed bucket by this module:
#: ``Licence.is_open_data`` stays the sole statement of openness, which
#: this mapping never derives from a URI.
DCAT_AP_DE_LICENSES = dict(DCAT_AP_DE_LICENSES_MANIFEST)


#: the canonical spellings of the recognised licences as the authority and
#: their publishers write them, onto the authority suffix above. The
#: spelling is not significant: every key and every persisted identity is
#: judged through :func:`_vocab_key`, so case, punctuation, spacing and the
#: German umlauts never decide a match. An "unknown"-like statement has no
#: entry here at all -- it names no licence, so it maps nothing.
_LICENSE_NAME_SPELLINGS = {
    "Datenlizenz Deutschland - Namensnennung - Version 2.0": _LICENSE_DL_BY_DE,
    "DL-By-DE": _LICENSE_DL_BY_DE,
    "DL-By-DE Version 2.0": _LICENSE_DL_BY_DE,
    "Datenlizenz Deutschland - Zero - Version 2.0": _LICENSE_DL_ZERO_DE,
    "DL-Zero-DE": _LICENSE_DL_ZERO_DE,
    "CC-BY 4.0": _LICENSE_CC_BY,
    "Creative Commons Namensnennung 4.0 International": _LICENSE_CC_BY,
    "CC-BY-SA 4.0": _LICENSE_CC_BY_SA,
    "Creative Commons Namensnennung - Weitergabe unter gleichen "
    "Bedingungen 4.0 International": _LICENSE_CC_BY_SA,
    "CC-BY-ND 4.0": _LICENSE_CC_BY_ND,
    "Creative Commons Namensnennung - Keine Bearbeitungen "
    "4.0 International": _LICENSE_CC_BY_ND,
    "CC-BY-NC 4.0": _LICENSE_CC_BY_NC,
    "Creative Commons Namensnennung - Nicht kommerziell "
    "4.0 International": _LICENSE_CC_BY_NC,
    "CC0 1.0 Universell": _LICENSE_CC_ZERO,
    "Creative Commons CC0 1.0 Universell": _LICENSE_CC_ZERO,
    "Public Domain Mark 1.0": "ccpdm/1.0",
    "Gesetz ueber die Lizenzierung geographischer Daten": "geonutz/20130319",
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
    LICENSE_UNMAPPED = "license_unmapped"
    LICENSE_UNKNOWN_CLOSED = "license_unknown_closed"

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

    # identities ----------------------------------------------------------

    def catalog_uri(self):
        """The stable IRI of the platform catalogue node.

        A minted IRI of the semantic layer, deliberately not an API route:
        the catalogue is the graph's own aggregate, not a persisted row
        with a resource of its own.
        """
        identifier = (MRMAP_DCAT_CATALOG_IDENTIFIER
                      or urlsplit(self.base_url).netloc)
        return self._uri("backend/api/registry/dcat/catalog", identifier)

    def dataset_uri(self, record):
        """The stable IRI identifying one dataset.

        A minted IRI of the semantic layer, deliberately not an API route:
        the identity is the persisted ``resource_identifier`` -- the
        concatenation of ``code_space`` and ``code``, the primary key of
        the selection policy -- falling back to the persisted
        ``file_identifier``, else the primary key. The record's own
        surrogate UUID is deliberately *not* the identity: several
        records of one dataset must resolve to one dataset node, which
        is exactly the identity policy of :mod:`registry.querys.dcat`.
        """
        identifier = (getattr(record, "resource_identifier", None)
                      or getattr(record, "file_identifier", None)
                      or str(record.pk))
        return self._uri("backend/dataset", identifier)

    def catalog_record_uri(self, record):
        """The stable IRI of the catalogue record of one dataset.

        The platform's own API detail route of the persisted metadata
        record, reverse-derived from the URLconf
        (``registry:datasetmetadata-detail``): the route table is the
        sole authority of the path, so the IRI can never drift from the
        URL the API actually answers on.
        """
        return self._route_uri("registry:datasetmetadata-detail", record.pk)

    def organization_uri(self, organization):
        """The stable IRI of an organization node (publisher, operator).

        The identity policy is the platform's own API detail route of the
        row (``accounts:organization-detail``), which is the persisted
        primary key -- reverse-derived from the URLconf, so the IRI is
        the URL the API actually answers on. A migrated CKAN UUID is
        deliberately *not* the identity: the model holds no such field,
        so an external UUID would be an invented fact, and two
        organizations can never collide on one URI because the primary
        key is unique. An unsaved organization has no identity to mint an
        IRI from and raises rather than emitting a URI of ``None``.
        """
        if organization.pk is None:
            raise DcatMappingError(
                f"the organization {organization!r} is unsaved and has no "
                f"stable URI to mint")
        return self._route_uri("accounts:organization-detail",
                               organization.pk)

    def _uri(self, route, identifier):
        """A minted IRI of the semantic layer: base URL, path, quoted id."""
        return URIRef(f"{self.base_url}/{route}/{iri_quote(str(identifier))}")

    def _route_uri(self, route_name, identifier):
        """The IRI of one of the platform's own API detail routes.

        The URLconf is the sole authority of the path; ``base_url`` only
        supplies the origin of this deployment.
        """
        return URIRef(
            f"{self.base_url}{reverse(route_name, args=(str(identifier),))}")

    # the graph -----------------------------------------------------------

    def build(self, records, catalog_label=None):
        """Build the DCAT graph of a set of exportable records.

        Args:
            records (Iterable[DatasetMetadataRecord]): the record set,
                typically ``DatasetMetadataRecord.objects.dcat_records
                .exportable(...)`` -- the selection policy decides which
                records are exportable, this builder does not. Pass the
                prefetching queryset of :meth:`exportable` (or
                :meth:`canonical`): the node builders read every M2M from
                its prefetch cache, ordering in python, never with
                ``order_by()`` or ``values_list()``, which would drop the
                cache and re-query the M2M table per record. A bare list
                answers correct triples at linear-in-records query cost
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

        # the publisher evidence of the whole selection is answered once --
        # the relations of the policy are queried per batch, not ten times
        # per record (D2)
        records = list(records)
        from registry.querys.dcat import publisher_organizations
        publishers = publisher_organizations(records)

        # one record is mapped exactly once: the selection queryset can
        # deliver the same record through more than one joined service, and
        # a second pass would mint fresh blank nodes for its extent, temporal
        # policy and contacts instead of collapsing into the same graph
        mapped = set()
        for record in records:
            if record.pk in mapped:
                continue
            mapped.add(record.pk)
            self._record_node(graph, record, catalog, diagnostics,
                              publishers)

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
                     publishers=None):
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
                           diagnostics, publishers)

    def _dataset_node(self, graph, record, dataset, catalog, stamp,
                      diagnostics, publishers=None):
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

        # the persisted keywords are read once; the HVD evidence below is a
        # judgement over the very same rows, not a second query
        keyword_rows = list(record.keywords.all())
        keywords = self._keywords(graph, record, dataset, keyword_rows)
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
        self._publisher(graph, record, dataset, diagnostics, publishers)
        self._license(graph, record, dataset, diagnostics)
        self._hvd(graph, record, dataset, keyword_rows)

    def _languages(self, graph, record, dataset, diagnostics):
        """``dcterms:language`` from the persisted languages of the model.

        ``value`` is the numeric primary key of the choice model; the MDR
        authority is named by the uppercase ISO 639-2 code, which is the
        choice label -- never the number. A harvested row can carry an
        ISO 639-2/T alias of its B code (the parser persists the
        codeListValue verbatim), so the label is normalized through
        :data:`ISO_639_2_T_TO_B` before uppercasing: the two forms name the
        one concept the authority holds and collapse into a single term.
        The concept URI is self-describing, so the graph states no
        ``rdfs:label`` for it -- row literals belong on the record's own
        nodes, not on an authority term.
        """
        languages = sorted(record.languages.all(),
                           key=lambda row: (row.value, row.pk))
        codes = set()
        for language in languages:
            code = _text(language.get_label())
            if code is None:
                continue
            codes.add(
                ISO_639_2_T_TO_B.get(code.lower(), code.lower()).upper())
        for code in sorted(codes):
            graph.add((dataset, DCTERMS.language,
                       URIRef(f"{MRMAP_DCAT_LANGUAGE_AUTHORITY}{code}")))
        if not languages:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, "dcterms:language",
                DcatTermDiagnostic.MISSING_LANGUAGE))

    def _keywords(self, graph, record, dataset, keywords):
        """``dcat:keyword`` from the persisted keywords of the model.

        ``keywords`` are the record's ``Keyword`` rows, materialized once by
        the caller: :meth:`_hvd` judges the high-value claim on the very
        same rows.
        """
        texts = sorted(
            (text for text in (_text(keyword.keyword)
                               for keyword in keywords) if text),
            key=lambda text: text.casefold())
        for text in texts:
            graph.add((dataset, DCAT.keyword, Literal(text)))
        return texts

    def _themes(self, graph, record, dataset, diagnostics):
        """``dcat:theme`` from the persisted ISO topic categories.

        GeoDCAT-AP 3.1.0 demands the EU Vocabularies data-theme NAL for
        the term; the categories of the model are ISO 19115 ones, so the
        concepts come from the pinned SEMIC alignment crosswalk (plus the
        equal-named INSPIRE theme of the same alignment). A category the
        alignments do not cover is reported, never guessed. As for the
        language concepts, the graph states no ``skos:prefLabel`` on the
        authority URIs: they are self-describing.
        """
        themes = []
        for category in sorted(record.categories.all(),
                               key=lambda row: (row.value, row.pk)):
            label = _text(category.get_label())
            concepts = _theme_concepts(label)
            if not concepts:
                diagnostics.append(DcatTermDiagnostic(
                    record.pk, dataset, "dcat:theme",
                    DcatTermDiagnostic.THEME_UNMAPPED))
                continue
            for theme, _code in concepts:
                themes.append(theme)
                graph.add((dataset, DCAT.theme, theme))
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
        """dcat:TemporalPolicy from the persisted time extents.

        The rows come from the prefetch cache; the persisted order --
        earliest ``begin``, then ``end``, nulls last, pk as tiebreak -- is
        reproduced in python rather than with ``order_by()``, which would
        drop the cache and re-query the M2M table for every record.
        """
        for extent in sorted(record.time_extents.all(),
                             key=_time_extent_order):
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

    def _publisher(self, graph, record, dataset, diagnostics,
                   publishers=None):
        """dcterms:publisher from the evidence of the selection policy."""
        from registry.querys.dcat import publisher_organization
        organization = (publisher_organization(record) if publishers is None
                        else publishers.get(record.pk))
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
            # the DCAT-AP human readable name of the agent, alongside the
            # foaf:name of the platform's own vocabulary
            graph.add((node, RDFS.label, Literal(name)))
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
        """dcterms:license from the persisted licence of the record.

        A licence recognised by any of its three persisted identity
        inputs -- identifier, name or official description URL -- is the
        DCAT-AP.de authority URI of the pinned release. An unrecognised
        one is judged by the model's own openness statement and nothing
        else: closed answers with the authority's own "closed, other"
        term plus the ``license_unknown_closed`` report -- the vocabulary
        states the answer, the report names the row no curator has
        identified --, open keeps its local node and is reported as
        ``license_unmapped``. This module never brands an unknown licence
        as CC0 or "other-open", and openness stays the statement of
        ``Licence.is_open_data``, never of a URI. The row's own literals
        travel on its local node only: the graph never asserts statements
        onto the authority's URIs.
        """
        licence = getattr(record, "licence", None)
        if licence is None:
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, _LICENSE_TERM,
                DcatTermDiagnostic.MISSING_LICENSE))
            return
        mapped = self._licence_uri(licence)
        if mapped is not None:
            node = URIRef(f"{DCAT_AP_LICENSES}{mapped}")
        elif getattr(licence, "is_open_data", False):
            # open by the model's statement yet unknown to the authority
            # list: the local node stands and carries the row's own
            # literals, a curator decides, no URI of the authority is
            # ever guessed towards openness
            node = self._uri("backend/license", str(licence.pk))
            self._licence_literals(graph, node, licence)
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, _LICENSE_TERM,
                DcatTermDiagnostic.LICENSE_UNMAPPED))
        else:
            # closed and unnamed: "other-closed" is the authority's own
            # statement of exactly that, not a guess of one licence; the
            # diagnostic still names the row a curator has not identified
            node = URIRef(f"{DCAT_AP_LICENSES}other-closed")
            diagnostics.append(DcatTermDiagnostic(
                record.pk, dataset, _LICENSE_TERM,
                DcatTermDiagnostic.LICENSE_UNKNOWN_CLOSED))
        graph.add((dataset, DCTERMS.license, node))
        graph.add((node, RDF.type, DCTERMS.LicenseDocument))

    @staticmethod
    def _licence_literals(graph, node, licence):
        """The persisted statements of one licence row, on its local node.

        Attribution and per-distribution conditions: ``rdfs:label``,
        ``dcterms:identifier`` and ``foaf:page`` are statements the
        platform makes *about its own row*, so they are never asserted on
        a URI of the licence authority, which answers for the vocabulary
        alone.
        """
        name = _text(licence.name)
        if name:
            graph.add((node, RDFS.label, Literal(name)))
        identifier = _text(licence.identifier)
        if identifier:
            graph.add((node, DCTERMS.identifier, Literal(identifier)))
        url = _text(getattr(licence, "description_url", None))
        if url:
            graph.add((node, FOAF.page, URIRef(url)))

    @staticmethod
    def _licence_uri(licence):
        """The DCAT-AP.de suffix of one persisted licence, or ``None``.

        Recognition reads only the persisted identity of the row -- its
        identifier, its name, the official source URL of the authority --
        each judged by :func:`_vocab_key` and :func:`_url_key`, so no
        spelling, case, slash or scheme decides a match. A licence none of
        them answers is not a licence of the authority; the caller decides
        what that means and this module never maps a name it does not know.
        """
        for value in (getattr(licence, "identifier", None),
                      getattr(licence, "name", None)):
            key = _vocab_key(value)
            if key in _LICENSED_KEYS:
                return _LICENSED_KEYS[key]
        return _LICENSED_URLS.get(
            _url_key(getattr(licence, "description_url", None)))

    def _hvd(self, graph, record, dataset, keywords):
        """The High Value Datasets terms of the persisted keywords.

        A dataset is high-value only on evidence: a persisted keyword
        which names one of the six Annex I categories of Regulation
        (EU) 2023/138. The service type, an INSPIRE lineage or any other
        "geodata" heuristic never sets the flag -- without matched
        evidence the dataset stays silent, which is the unknown answer,
        not a denial. Where evidence matched, both mandatory terms of
        the DCAT-AP HVD 3.0.0-hvd shape travel together: the ELI URI of
        the regulation and the NAL concept of the category. The
        ``keywords`` rows are the ones the caller materialized for
        ``dcat:keyword``: one read, judged twice, never a second query.
        """
        for category in _hvd_categories(keyword.keyword
                                        for keyword in keywords):
            _, english, german = HVD_CONCEPTS[category]
            concept = HVD_CONCEPT_URIS[category]
            graph.add((dataset, R5R.applicableLegislation,
                       HVD_APPLICABLE_LEGISLATION))
            graph.add((dataset, R5R.hvdCategory, concept))
            graph.add((concept, RDF.type, SKOS.Concept))
            graph.add((concept, SKOS.inScheme, HVD_CATEGORY_SCHEME))
            graph.add((concept, SKOS.prefLabel, Literal(english, lang="en")))
            graph.add((concept, SKOS.prefLabel, Literal(german, lang="de")))

    # geometry ------------------------------------------------------------

    def _geometry_wkt(self, record):
        """The record's extent as GeoDCAT-AP geometry text in CRS84.

        ``bounding_geometry`` is persisted in Web Mercator (the mapper
        normalises every parsed extent to it); GeoDCAT-AP demands
        longitude/latitude order in OGC:CRS84, so the geometry is
        transformed before its WKT is read. A missing or empty geometry
        answers ``None`` and the caller omits the term rather than
        fabricating a world bbox.
        """
        geometry = getattr(record, "bounding_geometry", None)
        if geometry is None or geometry.empty:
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


def _instant_order(value):
    """Sortable key of a persisted datetime which may be naive; nulls last.

    The python counterpart of the database's nulls-last timestamp order:
    both forms are compared as their UTC instant, so naive and aware rows
    of one record order as the database ordered them.
    """
    if value is None:
        return (1, "")
    aware = (value if timezone.is_aware(value)
             else timezone.make_aware(value, timezone.get_current_timezone()))
    return (0, aware.astimezone(datetime_timezone.utc).isoformat())


def _time_extent_order(extent):
    """The persisted order of a time extent, judged without a query."""
    return (_instant_order(extent.begin), _instant_order(extent.end),
            extent.pk)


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
    authority constant of its vocabulary plus the code. The code travels
    as the crosswalk identity: the graph adds only the URI as
    ``dcat:theme`` and never a ``skos:prefLabel`` on the authority term.
    """
    mdr = [(URIRef(f"{MDR_DATA_THEME}{code}"), code)
           for code in MDR_THEME_CROSSWALK.get(label, ())]
    inspire = [(URIRef(f"{INSPIRE_THEME}{code}"), code)
               for code in INSPIRE_THEME_CROSSWALK.get(label, ())]
    return mdr + inspire


def _vocab_key(text):
    """The matching key of a vocabulary label: case, whitespace,
    punctuation and the German umlauts normalised, nothing else."""
    text = _text(text)
    if text is None:
        return ""
    text = text.casefold()
    for umlaut, digraph in (("ä", "ae"), ("ö", "oe"), ("ü", "ue")):
        text = text.replace(umlaut, digraph)
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)


def _url_key(url):
    """The matching key of a source URL: like :func:`_vocab_key`, but the
    scheme never decides -- the authority hosts answer on http and https
    alike, and a persisted ``description_url`` is the same statement then."""
    url = _text(url)
    if url is None:
        return ""
    return _vocab_key(re.sub(r"^https?://", "", url, flags=re.I))


#: every identity which names one licence of the authority -- the authority
#: suffix itself plus each canonical spelling of the table above -- keyed by
#: the matching key of the identity
_LICENSED_KEYS = {_vocab_key(suffix): suffix
                  for suffix in DCAT_AP_DE_LICENSES}
_LICENSED_KEYS.update({
    _vocab_key(spelling): suffix
    for spelling, suffix in _LICENSE_NAME_SPELLINGS.items()
})

#: the source URLs of the authority, keyed by the matching key of the URL:
#: the persisted ``description_url`` of a licence is the unambiguous
#: statement of exactly one licence of the authority
_LICENSED_URLS = {_url_key(url): suffix
                  for suffix, url in DCAT_AP_DE_LICENSES.items() if url}


#: the six category names keyed by the matching key of every pinned
#: preferred label (English and German alike)
_HVD_LABEL_KEYS = {
    _vocab_key(label): category
    for category, (_, *labels) in HVD_CONCEPTS.items()
    for label in labels
}


def _hvd_categories(keywords):
    """The HVD categories evidenced by a set of persisted keywords.

    Evidence is an exact match -- after :func:`_vocab_key` normalisation
    -- of a persisted keyword label against one of the twelve pinned
    preferred labels. A keyword which merely mentions geodata, an
    INSPIRE theme or a service type is not evidence; nothing is inferred
    beyond the six categories.
    """
    matched = {
        _HVD_LABEL_KEYS[key] for key in map(_vocab_key, keywords)
        if key in _HVD_LABEL_KEYS
    }
    return tuple(category for category in HVD_CONCEPTS if category in matched)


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
