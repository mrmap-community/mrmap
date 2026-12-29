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

Every IRI is ``{base_url}/{route}/{identifier}`` (percent-safe quoted). No
IRI is ever invented beyond these rules:

* ``dcat:Catalog`` --
  ``backend/api/registry/dcat/catalog/{MRMAP_DCAT_CATALOG_IDENTIFIER or host}``
* ``dcat:Dataset`` --
  ``backend/dataset/{resource_identifier or file_identifier or pk}``. This
  is the identity policy of :mod:`registry.querys.dcat`: several records
  of one dataset share one node; the record's surrogate UUID is
  deliberately *not* the identity.
* ``dcat:CatalogRecord`` -- ``backend/api/registry/dataset-metadata/{pk}``,
  the platform's own API detail route of the persisted record.
* ``foaf:Organization`` -- ``backend/api/registry/organization/{pk}``
* ``dcterms:LicenseDocument`` -- ``backend/license/{pk}``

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
* ``dcterms:language`` (0..n, URIRef into ``MRMAP_DCAT_LANGUAGE_AUTHORITY``
  plus one ``rdfs:label`` per concept) -- the ``record.languages`` M2M of
  ISO 639-2 choice rows. ``value`` is the numeric primary key of the choice
  model, so the MDR concept is named by the **uppercase label** ("deu" ->
  ``.../language/DEU``), never by the number.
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
  ``dcterms:LicenseDocument`` node with ``rdfs:label`` (name),
  ``dcterms:identifier`` and ``foaf:page`` (description URL) as plain
  literals.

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

Access points: ``dcat:distribution`` and ``dcat:DataService``
#############################################################

#1900 closes the gap #1898 left open: an exportable dataset is published
with the access points the registry actually delivers it through. The
derivation lives in ``registry/dcat/distribution.py``
(``DcatDistributionBuilder``); the graph maps its answer and decides
nothing about services itself.

* **Source -- the coupling policy, again**: the rows the access points
  derive from are exactly the rows which evidence the record's publication
  right now -- the curator's ``publishable()`` rows and the imported rows
  delivering through a live element (:func:`registry.querys.dcat
  .delivering_relations`, bulk-prefetched by ``with_dcat_distributions()``
  on the selection queryset). One layer of selection, never two.
* **MrMap URLs only**: every ``dcat:accessURL`` and ``dcat:endpointURL``
  is a route of *this* deployment below ``MRMAP_DCAT_BASE_URL`` -- the
  security proxy routes ``wms-layer-capabilities`` and
  ``wfs-featuretype-capabilities`` per element, ``wms-operation`` and
  ``wfs-operation`` as the whole-service access point and the endpoint of
  the ``dcat:DataService``. An upstream URL is never published: it can
  carry credentials in its query, name a host the public may not reach, or
  point at ``localhost`` of the harvesting machine. The proxy authorizes
  the request when it arrives.
* **A download is a file**: ``dcat:downloadURL`` appears only for a
  genuine file the model holds a persisted URL for. A WMS capabilities
  document, an HTML viewer and an ATOM manifest are access points, never
  downloads -- and this base holds no file for a dataset record, so none
  is emitted (see the known gaps).
* **Format and media type are the model's**: ``dcterms:format`` is the
  OGC protocol plus the persisted version label of the delivering service
  (``OGC:WMS 1.3.0``); ``dcat:mediaType`` comes from
  ``FeatureType.output_formats`` or the mime types of the service's GetMap
  operation URLs. An unknown format stays unknown -- the term is omitted
  and reported, never guessed.
* **Shared service nodes**: ``dcat:accessService`` points at the one
  ``dcat:DataService`` keyed by the delivering service (``wms/<pk>``,
  ``wfs/<pk>``); its ``dcat:servesDataset`` is completed after all
  datasets of the catalogue entered the graph, so a service discovered at
  one record serves the datasets found at any other.
* **Rights are the record's**: every distribution carries the dataset's
  licence node (the same node, not a copy) and its ``access_constraints``
  as ``dcterms:rights``. A per-distribution licence which the model does
  not hold is never assumed to differ from it.
* **Nothing is requested**: deriving access points reads persisted
  columns only -- no GetMap, no GetFeature, no ATOM tile expansion while
  a catalogue is serialised.
* **Gates**: ``MRMAP_DCAT_DISTRIBUTION_PUBLISHED`` (default on) returns
  the description-only answer of #1898 when off.
  ``MRMAP_DCAT_ATOM_PUBLISHED`` and
  ``MRMAP_DCAT_OGC_API_FEATURES_PUBLISHED`` default to off and **raise**
  when turned on: this base holds neither the published ATOM services of
  #1889 (resolver #1887, migration #1893) nor an authorized OGC API
  Features endpoint, and an access point is never emitted for a service
  the registry does not hold.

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
* ``missing_publisher`` -- the selection evidence names no owner
  organization.
* ``missing_distribution`` -- an exportable record whose coupling rows
  name no OGC access point: a description without delivery, said aloud.
* ``distribution_missing_format`` -- a distribution which can answer
  neither ``dcterms:format`` nor ``dcat:mediaType``.
* ``theme_unmapped_category`` -- a persisted category the alignments do
  not cover.
* ``theme_missing_category`` -- no category yielded any theme.
* ``catalog_missing_publisher`` -- ``MRMAP_DCAT_PUBLISHER_ORGANIZATION``
  unset.

Known gaps (deliberate, reported not hidden)
############################################

* **``dcat:downloadURL``**: distributions are the OGC access points of
  the live couplings; the ISO mapper parses online-resource links into
  parse-time ``_values`` only -- they are never persisted on the dataset
  record -- and the model holds no other persisted file for a dataset.
  There is therefore no genuine file to name, and the derivation emits no
  ``downloadURL`` at all. Fabricating one from transient parser state, or
  passing off a capabilities document, an HTML viewer or an ATOM manifest
  as a file, would violate the one-authority rule; persisting real
  downloads is a separate mapper decision which the derivation will pick
  up.
* **ATOM and OGC API Features access points**: the gates
  ``MRMAP_DCAT_ATOM_PUBLISHED`` and
  ``MRMAP_DCAT_OGC_API_FEATURES_PUBLISHED`` exist for them and fail fast
  when opened -- the published ATOM services of #1889 (resolver #1887,
  migration #1893) and a real authorized OGC API Features endpoint are
  not on this base.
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
the exact diagnostic sets of deficient records.
``backend/tests/django/registry/tests_dcat_distributions.py`` specifies
the access points of #1900 on the same fixtures: proxy-only URLs with an
upstream-token sweep over every URI of the graph, ``dcat:downloadURL``
never emitted for a service access point, format and media type from the
persisted model, the shared ``dcat:DataService`` whose
``dcat:servesDataset`` covers datasets found at other records whichever
record discovered the service, licence and rights shared with the
dataset, the bulk prefetch answering the same graph as the per-record
policy, the no-upstream-request guard (``requests.Session.request``
patched to raise) and the gate behaviour -- off returns the answer of
#1898, ATOM/OGC-API on raises. rdflib is pinned in
``backend/.requirements/base.txt``; pySHACL in ``dev.txt`` for the SHACL
gate of the endpoint issue.
