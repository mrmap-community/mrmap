.. _dcat-ap-de-mapping:

======================================
DCAT-AP.de Term Mapping (Issue #1898)
======================================

This document is the authoritative term mapping table of the DCAT graph the
registry publishes (``registry/dcat/graph.py``). It implements D2 of
:doc:`dcat-consumer-standards-decision`: **one rdflib model-to-graph
serialisation is the single semantic answer** of the platform -- Turtle,
RDF/XML, JSON-LD and Pretty-JSON of the later endpoint issue are views of
this one build, none maps the model again.

Profile (D1): DCAT-AP.de 3.0 on DCAT-AP 3.0.1 / DCAT 3, with GeoDCAT-AP
3.1.0 for the spatial terms. Every entry below names the authoritative
source in the persisted model and the multiplicity the graph emits. The
builder reads **only persisted fields**; the inventory of
``registry.mappers.configs.dataset`` is the sole mapping authority and
``registry.dcat.graph.assert_mapper_inventory`` cross checks it at build
time: a renamed mapper field raises
``registry.dcat.graph.DcatMappingError`` instead of silently emptying a
term.

Selection is *not* part of this mapping: the record set comes from the one
selection policy of :mod:`registry.querys.dcat` (#1897). The builder
re-decides nothing about publication, visibility or identity deduplication.
The vocabulary side of the mapping -- publisher and contact agents, the
licence list, the High Value Datasets categories and the pinned controlled
vocabularies -- is #1899.

Deployment configuration
########################

``registry/settings.py`` reads these constants (documented with their
environment semantics in :doc:`environment`):

* ``MRMAP_DCAT_BASE_URL`` -- origin of every emitted IRI; falls back to
  ``EXTERNAL_BASE_URL``, completed by ``EXTERNAL_SCHEME``; without either
  the build refuses with ``DcatMappingError``.
* ``MRMAP_DCAT_CATALOG_IDENTIFIER`` -- identifier seed of the catalogue
  node; defaults to the host of the base URL.
* ``MRMAP_DCAT_PUBLISHER_ORGANIZATION`` -- name of the ``Organization``
  operating the catalogue (publisher of the ``dcat:Catalog``).
* ``MRMAP_DCAT_LANGUAGE_AUTHORITY`` / ``MRMAP_DCAT_FREQUENCY_AUTHORITY``
  -- the EU Vocabularies authority URIs the code lists crosswalk to.

The language and frequency authorities are deliberately **not** environment
variables: they are fixed by the profile; redirecting them would leave the
profile rather than configure the deployment.

Stable resource identifiers
###########################

Two kinds of IRIs exist and both are derived, never hand written. Minted
IRIs of the semantic layer are ``{base_url}/{route}/{identifier}``
(percent-safe quoted); route IRIs are reverse-derived from the URLconf with
``django.urls.reverse``, so their path is whatever the API actually answers
on and can never drift from it. No IRI is invented beyond these rules:

* ``dcat:Catalog`` -- **minted**:
  ``backend/api/registry/dcat/catalog/{MRMAP_DCAT_CATALOG_IDENTIFIER or host}``.
  The catalogue is the graph's own aggregate, not a persisted row, so it
  has no API route of its own.
* ``dcat:Dataset`` -- **minted**:
  ``backend/dataset/{resource_identifier or file_identifier or pk}``. This
  is the identity policy of :mod:`registry.querys.dcat`: several records
  of one dataset share one node; the record's surrogate UUID is
  deliberately *not* the identity.
* ``dcat:CatalogRecord`` -- **route**: ``reverse`` of
  ``registry:datasetmetadata-detail``, i.e.
  ``/api/registry/dataset-metadata/{pk}`` on this deployment -- the
  platform's own API detail route of the persisted record.
* ``foaf:Organization`` -- **route**: ``reverse`` of
  ``accounts:organization-detail``, i.e. ``/api/accounts/organizations/{pk}``
  on this deployment. The persisted primary key is the whole identity
  policy (#1899): the model holds no migrated CKAN UUID, so minting one
  would invent a fact, and the unique key makes collisions impossible. An
  unsaved organization has no identity and raises ``DcatMappingError``
  rather than minting a URI of ``None``.
* ``dcterms:LicenseDocument`` -- **minted**: ``backend/license/{pk}``, the
  node of a licence the pinned licence vocabulary does not name and which
  the model states as open data (see below). It is the only node the
  platform asserts its own literals on; the authority URIs of the licence
  vocabulary never carry statements of the platform.

The catalogue view and the single-dataset view (``build_record_graph``,
D3) are built by the same code path, so they agree on every shared triple;
the tests assert graph isomorphism between the record's subgraph in the
catalogue graph and the single-record graph.

``dcat:Catalog``
################

* ``rdf:type`` -- constant ``dcat:Catalog`` (1).
* ``dcterms:title`` (1, plain literal) -- ``catalog_label`` argument, else
  ``SITE_NAME``, else the host of the base URL.
* ``dcterms:identifier`` (1, plain literal) -- host (netloc) of the base
  URL.
* ``dcterms:publisher`` (0..1, URIRef to a FOAF node) --
  ``MRMAP_DCAT_PUBLISHER_ORGANIZATION`` looked up as
  ``accounts.models.Organization`` by name.
* ``dcat:record`` (0..n, URIRef) -- one per built record.

The registry holds no platform owner of its own, so the deployment names
the catalogue publisher. Unset -> ``catalog_missing_publisher`` diagnostic
(never a guessed publisher); a name the registry does not hold ->
``DcatMappingError`` (a configuration mistake, not a data state).

``dcat:CatalogRecord``
######################

* ``rdf:type`` -- constant ``dcat:CatalogRecord`` (1).
* ``foaf:primaryTopic`` (1, URIRef) -- the ``dcat:Dataset`` IRI of the
  record.
* ``dcterms:isVersionOf`` (1, URIRef) -- the same dataset IRI.
* ``foaf:page`` (1, URIRef) -- the catalogue record IRI itself: the API
  detail route of the persisted record, the platform's representation of
  it.
* ``dcterms:modified`` (0..1, ``xsd:dateTime``) --
  ``DatasetMetadataRecord.date_stamp``; naive datetimes are made aware in
  the current timezone.

``dcat:Dataset``
################

* ``rdf:type`` -- constant ``dcat:Dataset`` (1).
* ``dcterms:isPartOf`` (1, URIRef) -- the ``dcat:Catalog`` IRI.
* ``dcterms:title`` (0..1, plain literal) -- ``DatasetMetadataRecord.title``.
  **Never language-tagged**: the model keeps no language for the title and
  a fabricated tag would assert a fact the registry does not hold.
* ``dcterms:description`` (0..1, plain literal) --
  ``DatasetMetadataRecord.abstract``, same tagging policy as the title.
* ``dcterms:identifier`` (0..1, plain literal) --
  ``resource_identifier``; fallback ``code_space/code`` or ``code``.
* ``dcterms:language`` (0..n, URIRef into ``MRMAP_DCAT_LANGUAGE_AUTHORITY``)
  -- the ``record.languages`` M2M of ISO 639-2 choice rows, deduplicated.
  ``value`` is the numeric primary key of the choice model and the label is
  the ISO 639-2 code as the harvested document held it, which may be the
  **T alias** of a language ("ger"). The MDR authority names its concepts by
  the **B code**, so the label is normalised through the pinned
  ``ISO_639_2_T_TO_B`` table before the uppercase concept is minted ("ger"
  and "deu" both -> ``.../language/DEU``, one concept), never by the number.
  The concept URI is self-describing: the graph states no ``rdfs:label`` of
  its own on it.
* ``dcterms:issued`` (0..1, ``xsd:dateTime``) and ``dcterms:modified``
  (0..1, ``xsd:dateTime``) -- ``date_stamp``.
* ``dcat:keyword`` (0..n, plain literals) -- the ``record.keywords`` M2M
  ``Keyword.keyword`` values, blank-free, in case-folded stable order.
* ``dcat:theme`` (0..n, URIRef) -- the ``record.categories`` through the
  pinned SEMIC alignment crosswalk (see below).
* ``dcterms:accrualPeriodicity`` (0..1, URIRef into
  ``MRMAP_DCAT_FREQUENCY_AUTHORITY``) -- ``update_frequency_code`` through
  ``FREQUENCY_MDR`` (the ISO 19115 maintenance codes onto the EU
  Vocabularies Frequency NAL: continual -> CONT, fortnightly -> BIWEEKLY,
  biannually -> ANNUAL_2, "as needed" -> AS_NEEDED, "not planned" ->
  NOT_PLANNED and the equal-named rest). An unknown code emits nothing.
* ``dcterms:accessRights`` (0..1, plain literal) -- the
  ``access_constraints`` text.
* ``dcterms:spatial`` (0..1, blank node typed ``dcterms:Location``) --
  ``bounding_geometry`` (see the geometry policy below).
* ``dcterms:temporal`` (0..n, blank nodes carrying ``dcat:startDate`` /
  ``dcat:endDate`` as ``xsd:date``) -- the ``record.time_extents`` M2M
  ordered by ``begin``, ``end``, ``pk`` (nulls last); extents without any
  date are skipped.
* ``dcterms:contactPoint`` (0..2, blank node typed ``vcard:Kind``) --
  ``dataset_contact`` first, plus ``metadata_contact`` only when it is a
  *different* ``MetadataContact`` row (deduplicated by PK -- the mapper
  often persists one row for both roles). Nodes carry ``vcard:fn``
  (``name``, fallback ``person_name``), ``vcard:hasEmail`` (``mailto:``
  URIRef) and ``vcard:hasTelephone`` (``tel:`` URIRef).
* ``dcterms:publisher`` and ``dcterms:creator`` (each 0..1, URIRef) --
  ``registry.querys.dcat.publisher_organization()``: the owner of a service
  behind a curated or delivering ``MetadataRelation``, lowest PK first.
  The decision comes from the selection policy itself, so publisher node
  and exportability can never disagree. No evidence, no publisher:
  diagnostic, never a guess.
* ``dcterms:license`` (0..1, URIRef) -- ``record.licence`` as a
  ``dcterms:LicenseDocument`` node; only the local node of an unmapped
  open licence carries the row's own ``rdfs:label`` (name),
  ``dcterms:identifier`` and ``foaf:page`` (description URL) as plain
  literals -- the authority URIs of the vocabulary never carry statements
  of the platform. Which URI that node is follows from the pinned licence
  vocabulary below, and openness is never read from it.

Organization nodes additionally carry ``foaf:name``, ``vcard:fn`` from
``person_name``, ``vcard:hasEmail``, ``vcard:hasTelephone`` and a
``vcard:hasAddress`` literal joining ``address``/``postal_code``/``city``/
``state_or_province``/``country``.

``dcat:theme`` and the open question Q6
#######################################

GeoDCAT-AP 3.1.0 mandates the EU Vocabularies data-theme NAL for
``dcat:theme``; the model stores ISO 19115 topic categories
(``registry.enums.iso.CategoryChoices``). The concepts therefore come from
the composition of SEMICeu's pinned alignments
``iso-topic-categories-to-inspire-themes.rdf`` and
``inspire-themes-to-mdr-data-themes.rdf`` (repository ``iso-19139-to-dcat-ap``,
commit ``affe07b60ce263362c66f3879ce45b8d77189574``, sha256
``0ce082a11ecb70edf2e866c9b2a1e7e3f5eae9f0dc076a1e593a663f8a111cfb`` and
``859fc77ea0dee30f08faeccb9a00612f1afbd8a4b0dd64554ff142dd5180d244``), as
pinned by the accepted spike of ``evidence/dcat_spike_1896_mapping.py``. The
crosswalk is embedded in ``registry/dcat/graph.py``
(``MDR_THEME_CROSSWALK``, ``INSPIRE_THEME_CROSSWALK``) keyed by the ISO
category labels.

14 of the 19 categories map. Five -- ``economy``, ``elevation``,
``intelligenceMilitary``, ``inlandWaters``, ``utilitiesCommunications`` --
have no counterpart in the alignments and **deliberately carry no theme**
rather than an invented one; they report ``theme_unmapped_category``. A
record which yields no usable theme at all reports ``theme_missing_category``.

**Q6 of the decision record stays formally open**: the crosswalk is the
best maintained alignment available, not a decision by a theme authority.
When a maintenance body (or the DCAT-AP.de profile itself) later assigns
canonical MDR themes for the unmapped categories, only the two constants
change; the tests pin the composed crosswalk URIs, so such a change is
visible.

Licence vocabulary (issue #1899)
################################

``dcterms:license`` is answered by the DCAT-AP.de licence list. The list is
the constant ``DCAT_AP_DE_LICENSES_MANIFEST`` in ``registry/dcat/graph.py``:
a transcription of the pinned release ``20210721``, i.e. every
``skos:Concept`` of ``http://dcat-ap.de/def/licenses/20210721.ttl`` with the
source URL of its own ``foaf:homepage`` (the five ``other-*`` concepts state
a category and answer no homepage). ``DCAT_AP_DE_LICENSES`` -- the crosswalk
of the persisted licence identity onto the official suffix -- is derived
from that manifest and nothing else: updating the release means
transcribing the new document whole, no entry is ever added or reworded by
hand. Every URI of a mapped licence is that authority:
``http://dcat-ap.de/def/licenses/{suffix}``. A test guards the crosswalk
against the manifest, so a concept the release does not name (no
``cc-by-nc-sa/4.0``, no ``cc-by-nc-nd/4.0``, no ``official`` -- the authority
spells the official-work term ``officialWork``) can never enter the module.

* **Recognition** reads only the three persisted identity inputs of the
  row -- ``Licence.identifier``, ``Licence.name``, ``Licence.description_url``
  -- never a guess of intent. Each is judged through the one normalizer
  ``_vocab_key`` (casefolded, German umlauts as digraphs, every
  non-alphanumeric removed), URLs additionally through ``_url_key`` (which
  drops the scheme, because the authority hosts answer on http and https
  alike). So ``cc-by/4.0``, ``CC-BY 4.0``, "Creative Commons Namensnennung
  4.0 International", ``DL-By-DE`` and ``http://www.govdata.de/dl-de/by-2-0``
  all reach their authority term, while an unmatched spelling matches
  nothing: there is exactly one matching implementation.
* **The four answers** are exhaustive: a licence of the list is its
  authority URI; a licence the list does not name and which the model
  states as *closed* is ``licenses/other-closed`` -- the authority's own
  statement of "closed and unnamed" -- reported as
  ``license_unknown_closed`` so the report still names the row no curator
  has identified; a licence the list does not name and which the model
  states as *open* keeps its local
  ``backend/license/{pk}`` node and reports ``license_unmapped`` for a
  curator to name it; no licence at all reports ``missing_license`` and
  omits the term.
* **Never**: no CC0, no ``other-open``, no generic open licence for a name
  this module does not know. Openness is ``Licence.is_open_data`` alone --
  the graph never derives openness from a licence URI, and a licence of the
  list keeps its authority URI whatever the openness statement says.
  Attribution and per-distribution conditions stay with the licence's own
  persisted literals (``rdfs:label``, ``dcterms:identifier``,
  ``foaf:page``) on its local node only -- never asserted onto a URI of
  the authority; distributions of their own are not built (see Known gaps).

High Value Datasets (issue #1899)
#################################

A dataset is high-value **on evidence only**: a persisted ``Keyword`` label
which names one of the six Annex I categories of Commission Implementing
Regulation (EU) 2023/138. The category names, their concept URIs and both
preferred labels are the constant ``HVD_CONCEPTS``; the English labels are
those of the pinned DCAT-AP HVD release, the German ones the Annex I
wording of the regulation itself (EUR-Lex CELEX ``32023R0138``).

* **Evidence is exact match, never inference.** The service type, an
  INSPIRE or geodata lineage, a "Geodaten"/"geospatial data" keyword or any
  other heuristic never sets the flag; only one of the twelve pinned
  preferred labels does, judged through the same ``_vocab_key`` as the
  licences.
* **Matched evidence emits both mandatory terms together** --
  ``r5r:applicableLegislation`` (the ELI URI
  ``http://data.europa.eu/eli/reg_impl/2023/138/oj``) and
  ``r5r:hvdCategory`` (the EU Vocabularies concept of the category in the
  scheme ``http://data.europa.eu/bna/asd487ae75``), each concept typed
  ``skos:Concept`` with its ``skos:prefLabel`` in ``en`` and ``de``.
* **No evidence means silence**, which is the *unknown* answer, not a
  denial: no HVD term and no HVD diagnostic. The graph is therefore not a
  compliance statement -- validation against the DCAT-AP HVD shapes belongs
  to the SHACL gate of the endpoint issue.

Pinned vocabulary releases
##########################

Every controlled vocabulary the graph crosswalks is a versioned constant of
``registry/dcat/graph.py``; ``DCAT_VOCABULARIES`` names the pinned release of
each one (``dcat-ap-de-licenses`` 20210721, ``hvd-categories``
2.2 (20240612-0), ``dcat-ap-hvd`` 3.0.0-hvd, besides the theme, frequency
and language authorities above). **A build never asks a vocabulary host for
anything** -- export and CI are offline by design, which the tests assert by
building a graph with ``socket.socket`` patched out. Updating a vocabulary
means changing its constant and its release in the manifest together.

Geometry policy
###############

``bounding_geometry`` is persisted in Web Mercator (EPSG:3857 -- the mapper
normalises every parsed extent to it). GeoDCAT-AP 3.1.0 demands
longitude/latitude order in OGC:CRS84, and GeoSPARQL encodes the CRS
**inside the literal**, not in a separate property (rdflib 7.6.0's
``DCTERMS`` namespace does not even define ``srsName``). Therefore both
``locn:geometry`` and ``dcat:bbox`` are emitted as::

    "<http://www.opengis.net/def/crs/OGC/1.3/CRS84> POLYGON((...))"^^<http://www.opengis.net/ont/geosparql#wktLiteral>

The pipeline: ``transform(4326, clone=True)`` (only when the SRID demands
it), then WKT, prefixed with the CRS84 URI. A missing, empty or
untransformable geometry **omits the term** and reports ``unknown_extent``
-- an unknown extent stays unknown; the builder never fabricates a world
bbox. The ``dcat:bbox`` polygon is derived from the transformed geometry's
extent.

Diagnostics
###########

A build answers ``(graph, diagnostics)``; diagnostics are
``registry.dcat.graph.DcatTermDiagnostic`` records naming record, subject
IRI, term and a **stable defect code**, deterministically sorted by that
key. They are the curator-readable counterpart of the SHACL gate of the
later endpoint issue -- a report without a shapes file, never a silently
missing term:

* ``missing_title`` -- no title.
* ``missing_description`` -- no abstract.
* ``missing_identifier`` -- no ``resource_identifier`` and no code
  fallback.
* ``missing_date_stamp`` -- no ``date_stamp``; reported on the catalogue
  record's ``dcterms:modified`` and the dataset's ``dcterms:issued``.
* ``missing_language`` -- ``record.languages`` is empty.
* ``missing_keywords_and_themes`` -- neither keywords nor any usable theme.
* ``unknown_extent`` -- no usable ``bounding_geometry``.
* ``missing_dataset_contact`` -- no ``dataset_contact``.
* ``missing_license`` -- no licence on the record.
* ``license_unmapped`` -- an open licence the pinned licence vocabulary does
  not name: the local node stands until a curator names it.
* ``license_unknown_closed`` -- a closed licence the pinned licence
  vocabulary does not name: the graph answers with the authority's own
  ``other-closed`` term, the report names the row for a curator to identify.
* ``missing_publisher`` -- the selection evidence names no owner
  organization.
* ``theme_unmapped_category`` -- a persisted category the alignments do
  not cover.
* ``theme_missing_category`` -- no category yielded any theme.
* ``catalog_missing_publisher`` -- ``MRMAP_DCAT_PUBLISHER_ORGANIZATION``
  unset.

Known gaps (deliberate, reported not hidden)
############################################

* **``dcat:Distribution``**: the ISO mapper parses online-resource links
  into parse-time ``_values`` only -- they are never persisted on the
  dataset record, so no distribution can be built from the authoritative
  store. Fabricating one from transient parser state would violate the
  one-authority rule; persisting the links is a separate mapper decision.
* **Language-tagged literals**: the model holds record-level languages
  only, no per-string language; title and abstract stay untagged rather
  than asserting a tag the registry does not hold.
* **Hierarchy level (Q7)**: ``hierarchyLevel`` waits for the decision
  record's Q7 outcome; nothing is pre-guessed meanwhile.
* **Harvested ISO records** without any service coupling are excluded by
  the selection policy (#1897), so they never appear as empty datasets.

Verification
############

``backend/tests/django/registry/tests_dcat_graph.py`` specifies the mapping
against the deterministic ``DcatFixtures`` of the selection tests --
representative records (LVermGeo-like coupling evidence, extent-bearing
records, bare records) assert: stable IRIs, single-pass iteration over the
record iterable (one build, one pass, no repeated parse/query loops), one
graph feeding all serialisations, semantic equality of the catalogue view
and the single-record view via **rdflib graph isomorphism**
(``Graph.isomorphic``, order-independent), the CRS-in-literal geometry, and
the exact diagnostic sets of deficient records. The #1899 side is specified
by the licence states (mapped, unmapped-open with ``license_unmapped``,
unmapped-closed as ``other-closed`` with ``license_unknown_closed``,
absent), recognition across spellings, umlauts and URL schemes, the row's
literals on its local node and never on an authority URI, the crosswalk
guard against the pinned release manifest, the positive, negative and
unknown HVD answers with their mandatory terms, the route-derived IRIs
asserted against ``django.urls.reverse`` including the unsaved-organization
error, and one build with ``socket.socket`` patched out
to prove no vocabulary host is ever asked. rdflib is pinned in
``backend/.requirements/base.txt``; pySHACL in ``dev.txt`` for the SHACL
gate of the endpoint issue.
