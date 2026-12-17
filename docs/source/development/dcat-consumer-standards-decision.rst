.. _dcat-consumer-standards-decision:

DCAT decision record: consumers, standards, CKAN, mapping engine
================================================================

Issue #1896 (DCAT-1) of epic #1895. This page is the maintainer-review
decision record the issue asks for: the legacy-consumer inventory, the
standards matrix with exact versions, the CKAN decision, the semantic
mapping spike report and the third-party component evaluation. Every
statement is labelled **verified** (checked against this repository or a
cited upstream source on 2026-12-16/17), **measured** (produced by the spike
scripts in ``evidence/``), **operator-gated** (needs production access this
agent does not have) or **proposed** (a decision waiting for a maintainer).

Nothing here is implemented. The proposals in *Decisions* are the review
gate: no DCAT-2 follow-up should start before they are accepted or
replaced.

Legacy consumer inventory
-------------------------

The issue names the consumers a DCAT output must not break: a legacy
JSON/RDF exporter, an organisation list export, static merged exports and
a CKAN push. **Verified: none of them is implemented in the current tree
of this repository.** A content search over the backend for the
exporter/CKAN capability (``grep -ri "ckan" backend/``, and search for a
JSON/RDF metadata exporter next to ``registry/views/`` and
``registry/mappers/``) returns no implementation; the only ``dcat`` hits
are substrings of ``Catalogue`` in ``registry/views/service.py`` and
``registry/urls.py``. The repository history is a shallow checkout, so
even this is a statement about the current tree, not about deleted code.

This is *repository* evidence only. It does **not** show that no
production consumer exists: consumers can and do live outside this
codebase (harvester jobs configured against a deployment, portal-side
fetch jobs, operator tooling), and the evidence sources that could
decide the question are not reachable from this environment (see the
missing-evidence register below). The honest statement is: *no consumer
is implementable or runnable from this repository, and the external
consumer inventory is operator-gated and incomplete.* Any "there are no
consumers" claim in a later DCAT-2 scope decision must cite the closed
evidence items, not this section.

What this repository offers metadata consumers today (verified against
``registry/urls.py`` and ``registry/views/``): the CSW 2.0.2 endpoint,
the OGC security proxy for WMS/WFS, ISO 19139 XML download of registered
records, and the JSON:API used by the React-Admin frontend. A DCAT RDF
endpoint would be a new consumer surface, not a replacement.

Operator capture plan (operator-gated)
--------------------------------------

The issue asks for fixtures from the production organisations 31, 33,
970 and 1202 plus a defect register. Capturing them requires production
access; this is the plan and the templates an operator executes, and no
fixture here was fabricated.

For each organisation, one capture per record source, recorded in a
capture manifest:

=============================  ============================================
Manifest field                 Content
=============================  ============================================
``org_id`` / capture date      organisation id, UTC timestamp of capture
request                        full URL, HTTP method, query parameters,
                               authentication mode (session/Basic/token
                               name only - never the credential)
cache state                    ``Cache-Control``/``ETag``/``Last-Modified``
                               request and response headers, whether the
                               answer came from the OGC-proxy or CSW cache
payload                        response body stored verbatim under
                               ``backend/tests/django/test_data/`` with a
                               provenance entry in the style of
                               ``iso_metadata/SOURCES.md``
=============================  ============================================

Each captured record is then triaged into the defect register with the
defect classes named in the issue - ``missing_identity``,
``duplicate_identity``, ``missing_license``, ``localhost_link``,
``missing_publisher``, ``unknown_extent`` - each row naming the record,
the offending XPath into the stored ISO document, and a severity. The
spike section below shows the register classes are real: across the
in-repo fixtures the *missing publisher* class already dominates (one of
eleven records carries a ``role=publisher`` party).

Acceptance for the operator task: for each of org ids 31/33/970/1202 a
manifest entry per captured record, the verbatim payload, and one
defect-register row per observed defect, so the DCAT-2 issues can turn
each defect into a regression test.

Missing-evidence register (operator/maintainer)
-----------------------------------------------

The consumer inventory and Q1/Q3 cannot be closed from this environment.
The precise missing items, so a maintainer can assign them rather than
re-derive the question:

.. list-table::
   :header-rows: 1
   :widths: 32 34 34

   * - Missing evidence
     - Why it is needed
     - Who can supply it
   * - Harvest/harvested-from configuration and logs of any production
       job that pulls *from* MrMap deployments (CSW clients, portal
       harvesters, CKAN ``dcat_rdf_harvester`` jobs)
     - The only way to enumerate actual external consumers of metadata
       output today
     - Deployment operator
   * - HTTP access logs of a live deployment filtered on the CSW endpoint
       and on RDF/XML / ``Accept`` content negotiation
     - Identifies live consumer traffic and formats in use (input to D3
       and Q3)
     - Deployment operator
   * - Capture manifests + verbatim payloads for org 31/33/970/1202
       (plan above)
     - Regression corpus for the DCAT-2 acceptance gate (D6); currently
       *zero* of these captures exist
     - Deployment operator
   * - The legacy open.rlp.de / GovData-era export contracts, if any
       successor portal still calls them
     - Turns Q3 from speculation into a named contract or a closed
       question
     - Maintainer / portal owner
   * - Which SHACL rule set CI should gate on, given the measured
       executability results below (Q1)
     - The only executable public DE-3.0 rule set validates *every*
       spike graph vacuously, so the CI gate choice is not cosmetic
     - Maintainer decision

Until items 1-3 exist, "no production consumers" is **not verified**;
it is an open question with repository-side evidence only.

CKAN: pull, not push
--------------------

**Verified:** `ckanext-dcat <https://github.com/ckan/ckanext-dcat>`_ (CKAN
core extension, 196 stars, latest release v2.4.6 published 2026-12-10,
maintained by the CKAN tech team together with Seitenbau govdata - the
same ecosystem that runs GovData) ships ``dcat_rdf_harvester``, a harvester
that *pulls* a DCAT RDF feed from any endpoint, plus the matching
``/catalog`` DCAT serialisation on the CKAN side. It also shows recent
security advisories fixed within weeks (v2.4.5 fixed two ReDoS/recursion
advisories), i.e. a live, security-responsive maintenance.

**Proposed (D4):** MrMap exposes a DCAT-compliant RDF feed; a CKAN-based
consumer (e.g. a GovData-style portal) harvests it with
``ckanext-dcat``'s ``dcat_rdf_harvester``. MrMap does not implement a CKAN
push and does not emulate the CKAN package API. Rationale: pull turns the
consumer contract into a *published standard* (DCAT-AP.de feed) that is
versionable, cacheable and testable offline, instead of a point-to-point
integration against one installation's API; and the pulling side is
already production software with an active maintainer.

Standards matrix
----------------

All versions and dates verified on 2026-12-16 at the cited source.

======================================  ==================================================================================================================================
Artifact                                Exact version used as basis
======================================  ==================================================================================================================================
DCAT vocabulary                         DCAT 3, W3C Recommendation 22 August 2024, https://www.w3.org/TR/vocab-dcat-3/
DCAT-AP                                 DCAT-AP 3.0.1 (SEMICeu/DCAT-AP release; SHACL shapes from that release and SEMICeu/dcat-ap_shacl)
DCAT-AP.de                              DCAT-AP.de 3.0 specification, https://www.dcat-ap.de/def/dcatde/3.0/spec/ ; SHACL validation rules from GovDataOfficial/DCAT-AP.de-SHACL-Validation (its published SHACL coverage is DCAT-AP.de 2.0 - see open question Q1)
GeoDCAT-AP                              3.1.0, aligned to DCAT-AP 3.0.1 (https://semiceu.github.io/GeoDCAT-AP/releases/3.1.0/); the 2.0.0 release (23 Dec 2020) was still aligned to DCAT-AP 2.0.1
HVD profile                             DCAT-AP HVD 3.0.0 (https://semiceu.github.io/DCAT-AP/releases/3.0.0-hvd/), based on DCAT-AP 3.0.1; legally Commission Implementing Regulation (EU) 2023/138 of 21 December 2022, six thematic categories
HVD tagging good practice               INSPIRE-MIF/GeoDCAT-AP-pilot hvd-tagging good practice (the SEMIC XSLT follows it at Dataset level only)
SHACL validation                        W3C SHACL; Python-side validation via pySHACL (see component table)
======================================  ==================================================================================================================================

The alignment tension to decide (Q1): DCAT-AP.de 3.0 is the nationally
required profile for German government portals, but its SHACL rule set is
published against DCAT-AP.de 2.0. The choice is whether the CI gate
validates against the published DCAT-AP.de 2.0 SHACL, the DCAT-AP 3.0.1
shapes, or both with documented waivers.

Mapping spike 1: input-side inventory
-------------------------------------

**Method (measured):** ``evidence/dcat-spike-1896.py`` probes every stored
dataset ISO 19139 fixture in
``backend/tests/django/test_data/iso_metadata/`` (11 records: gdi-bw-01/02/04,
gdi-de-01/03/04/05, geocat-01, hessen-01/03, dataset.xml) for the
DCAT-AP.de-relevant elements, using the *authoritative* normalisation
XPaths from ``registry/mappers/configs/dataset.py`` and
``registry/mappers/configs/iso_access.py`` - the same mapper configuration
that decides what the persisted Django model contains. The runner has no
rdflib and installing is prohibited, so the spike ran with lxml alone;
the rdflib side of the comparison is therefore assessed from its
documentation and this spike measures the *input side*, which is
engine-independent. Full per-record results:
``evidence/dcat-spike-1896-results.json``.

Result classes: **persisted** (mapper stores the source element, so the
model can feed an RDF serialiser), **raw-only** (element sits in the
stored XML but no model field keeps it), **absent** (no fixture carries
it).

====================================  =========  =========  ======  ============================================================
DCAT-AP.de property                   persisted  raw-only   absent  Note
====================================  =========  =========  ======  ============================================================
``dcterms:title`` / ``description``   9          0          2       model: ``title`` / ``abstract``
``dcat:keyword``                      9          0          2       ``Keyword`` M2M
``dcat:theme``                        6          0          5       ``IsoCategory``; ISO-topic -> DCAT-theme crosswalk table needed
``dcterms:identifier``                10         0          1       ``file_identifier`` / ``code``
``dcterms:modified``                  10         0          1       ``date_stamp``
``dcterms:issued``                    0          9          2       **raw-only**: ``CI_Citation/gmd:date`` is never persisted
``dcterms:license`` (machine URL)     0          0          11      no fixture encodes it; see defect class ``missing_license``
``dcterms:rights`` (free text)        7          0          4       ``access_constraints`` / ``otherConstraints``
``useLimitation``                     0          4          7       **raw-only**, not persisted
access/security restriction codes     0          7 / 3      4 / 8   **raw-only**
``dcat:distribution`` (onLine links)  9          0          2       ``OnlineLink`` incl. protocol, function, application profile
``dcat:mediaType`` / ``format``       0          0          11      no fixture has ``MD_Format``; enum field exists, unmapped
``dcat:byteSize``                     0          0          11      no source element in any fixture
``locn:boundingBox``                  9          0          2       ``bounding_geometry``
``dcat:geoGeometry`` (polygon)        0          0          11      mapper handles polygons but no fixture carries one
``dcterms:temporal``                  4          0          7       ``TimeExtent`` M2M
``dcat:accrualPeriodicity``           6          0          5       ``update_frequency_code`` (codelist crosswalk to DCAT-AP.de list needed)
``dcterms:language``                  10         0          1       ``Language`` M2M
``dcat:contactPoint``                 9          0          2       ``MetadataContact`` (name, person, phone, email)
``dcterms:publisher`` (role party)    0          1          10      **raw-only and rare**: only 1 of 11 records names a publisher-role party
``dcterms:spatial`` (place code)      0          4          7       **raw-only** ``EX_GeographicDescription``
``dcat:thumbnail`` candidate          0          5          6       **raw-only** ``graphicOverview``
``dcat:qualifiedRelation``/inSeries   0          0          11      no source element
``dcterms:type`` / dataset series     0          3          8       **raw-only** ``spatialRepresentationType``; ``CI_Citation/series`` absent
====================================  =========  =========  ======  ============================================================

What the numbers say:

1. The persisted model already carries the DCAT-AP.de *core* set for
   dataset records. A serialiser can be written against the ORM without
   touching raw XML - the mapper configuration stays the single
   authoritative mapping.
2. The genuine gaps are finite and known. Model-side extensions needed:
   ``dcterms:issued`` from ``CI_Citation/gmd:date``, persistence of
   ``useLimitation`` and restriction codes (for ``dcterms:rights``
   completeness), ``EX_GeographicDescription`` codes, ``MD_Format`` to
   ``dcat:mediaType``, and publisher-role resolution with a documented
   fallback (only 1/11 records has an explicit publisher party - the
   issue's ``missing_publisher`` defect class measured).
3. Crosswalk tables (not code engines) carry the rest: ISO topicCategory
   -> DCAT theme, maintenance frequency -> DCAT-AP.de
   ``dcat-ap.de:accrualPeriodicity`` code list, HVD-IR 2023/138 category
   tagging. The SEMIC repository ships ``alignments/`` for exactly these.
4. The defect classes listed in the issue are all observable in real
   fixture material, which supports turning the operator defect register
   into per-class regression tests.

Mapping spike 2: paired semantic comparison
-------------------------------------------

The review of this record rejected "presence-only" as the mapping
evidence: a real comparison must execute the actual DCAT-AP semantics.
``evidence/dcat_spike_1896_mapping.py`` does that as a paired spike -
for each source record it emits **two graphs** and diffs them
predicate-by-predicate with rdflib, plus SHACL validation:

* **Oracle:** the real SEMIC ``iso-19139-to-dcat-ap.xsl`` run through
  Saxon, with the profile parameters the upstream test runner uses
  (``profile=extended``, ``CoupledResourceLookup=disabled``,
  ``include-deprecated=no``).
* **Model view:** the graph MrMap's own engine *would* emit - fields
  reachable through the authoritative mapper XPaths of
  ``registry/mappers/configs/dataset.py`` / ``iso_access.py`` (the
  Django-model view of the record, not the raw XML), encoded to DCAT-AP
  independently from SEMIC's ``Mappings.md``, with the ISO-topic →
  theme crosswalk composed from SEMIC's own ``alignments/*.rdf`` SKOS
  files (``iso-topic-categories-to-inspire-themes.rdf`` ∘
  ``inspire-themes-to-mdr-data-themes.rdf``).

Harness fidelity (**measured**): the spike reproduces upstream's own
test chain - SEMIC ``tests/run_tests.py`` validates with saxonche +
rdflib, and the spike's run of the upstream ``basic_dataset`` case is
**isomorphic (121/121 triples)** to the pinned ``expected_output.ttl``.
So the oracle side is the same toolchain upstream certifies with.
Upstream artifacts are fetched by URL pinned to a commit and
**sha256-verified** into a local cache (``--cache``); the pinned
revisions and hashes are recorded in the script's ``UPSTREAM`` table
(SEMICeu/iso-19139-to-dcat-ap @ ``affe07b6``, SEMICeu/DCAT-AP @
``4470b8ea``, SEMICeu/dcat-ap_shacl @ ``07a19dde``,
GovDataOfficial/DCAT-AP.de-SHACL-Validation @ ``c93d3ea8``). Nothing is
vendored into the repository; the committed evidence is the script, the
results JSON and the generated TTL dumps under ``evidence/dcat-mapping/``.

Reproduce with::

    python -m venv venv && venv/bin/pip install saxonche rdflib pyshacl lxml
    venv/bin/python docs/source/development/evidence/dcat_spike_1896_mapping.py \
        --cache /tmp/dcat-spike-cache

Findings (all **measured**, full numbers in
``evidence/dcat_spike_1896_mapping_results.json``):

1. *The XSLT-2.0 dependency is real and blocks the cheap route.* The
   stylesheet declares ``version="2.0"`` and uses ``xsl:sequence`` (×3),
   ``matches()`` (×1), ``string-join()`` (×4) and ``as=`` typing (×4).
   libxslt (lxml) fails to even compile it
   (``xsltCompilePattern: failed to compile '(gmd:distributionFormat``),
   while Saxon via the pure-Python ``saxonche`` wheel (bundled JRE)
   runs it. Saxon remains a deployment requirement for anyone executing
   the oracle; it is *not* needed for the model-driven serialiser of D2.
2. *Scope-code semantics diverge between MrMap ingest and SEMIC.* Every
   in-repo "dataset" fixture except ``dataset.xml`` declares
   ``hierarchyLevel/MD_ScopeCode/@codeListValue="application"``; for
   those the SEMIC extended profile emits **no ``dcat:Dataset`` at all**
   (only catalog-record/agent structures - measured: the comparison
   aborts with "dcat:Dataset subject missing in oracle graph"). MrMap's
   mapper ingests the same records as datasets. The spike therefore also
   runs a *sanitized variant* per fixture (scope normalised
   ``application`` → ``dataset``, written under
   ``evidence/dcat-mapping/normalized/``, clearly labelled as not a
   repository fixture) to get paired dataset-level comparisons. Whether
   application-scope records belong in a DCAT dataset feed at all is
   question Q7.
3. *Foreign profiles produce nothing from the oracle.* ``geocat-01``
   (Swiss ``CHE_MD_Metadata`` namespace) yields 0 oracle triples even
   with normalized scope - SEMIC's templates match the ISO 19139
   namespace only - while the model view still emits its 9 triples. For
   such sources only the model-driven engine produces output.
4. *Oracle-only predicates = the model's blind spots, confirmed
   independently of spike 1.* Across the paired dataset-scope graphs the
   oracle carries, and the model view lacks: ``dcat:keyword``,
   ``dcterms:issued``/``modified``, ``dcat:landingPage``,
   ``dcterms:purpose``, ``dcat:qualifiedAttribution``,
   ``dcat:resourceType``, ``dcat:topicCategory``,
   ``dcterms:conformsTo``, ``dcterms:referenceSystem``,
   ``prov:wasUsedBy``/``provenance``/``originator``,
   ``dcat:isPrimaryTopicOf`` (plus quality-measurement structures).
   This matches spike 1's raw-only classes from a completely different
   direction - the gap list of D5 is the same list the semantic diff
   produces.
5. *Model-only emissions are bugs-to-avoid, not features.* The model
   view emits ``dcterms:accessRights`` and ``dcat:distribution`` on
   records where the oracle emits neither (unconditional emission vs.
   SEMIC's conditional rules), and a different ``dcterms:identifier``
   shape. A production serialiser must replicate the *conditions*, not
   just the predicates - presence-only tests would not catch this.
6. *Value-level semantic gaps.* ``title``/``description`` agree only
   after stripping language tags: the oracle tags 8 of 23 literals
   (``@lang``), the model view emits none (the persisted model keeps no
   language for those fields). ``dcat:theme`` lands on different
   vocabularies (oracle: INSPIRE theme URIs plus ``topicCategory``;
   model: EU ``data-theme`` via the composed SKOS crosswalk) -
   vocabulary choice is question Q6. ``dcterms:spatial`` differs in
   representation: the oracle passes the raw ``gml:Envelope`` markup
   through as a literal, the model view emits structured location
   values; both "carry the bbox", only one is machine-parseable.
7. *SHACL executability (measured, feeds Q1):* the DCAT-AP.de 3.0
   release rule set (676 shape triples incl. imports) is the **only one
   pySHACL runs as published - and it reports conforms=True for every
   oracle and model graph, including the empty-output geocat and
   application-scope ones: as a CI gate it is vacuous.** The SEMICeu
   ``dcat-ap_shacl`` 2.x file (last commit 2021-03-16, stale) loads
   only after a recorded tool adaptation (78 ``sh:minCount`` literals
   lack their ``xsd:integer`` datatype and pySHACL's strict loader
   rejects them); once coerced it *does* discriminate (46 vs 41
   violations on ``dataset.xml``, differing per graph). The DCAT-AP
   3.0.1 release shapes are not runnable by pySHACL at all
   ("...is not a well-formed SHACL PropertyShape"). Any Q1 answer must
   state which rule set is executable at all and who owns the fixes.
8. *Upstream quality (measured):* the oracle reproduces SEMIC's known
   defect verbatim - a malformed TopicCategory URI
   (``.../TopicCategory/no category defined till now!``) from the
   hessen fixtures, which rdflib refuses to serialize (the dumps use a
   sanitized copy, recorded in the results). This is a concrete
   instance of the "unstable upstream" assessment of the SEMIC XSLT.

Scope limit of this spike: the model view is an independent encoding of
the mapper-visible fields plus the DCAT-AP rules from ``Mappings.md`` -
it is the closest offline proxy for the D2 serialiser, not that
serialiser (which does not exist yet). The spike's purpose is to measure
what the model-driven route must close relative to the reference
transformation, and it does so with the reference toolchain itself.

Third-party component evaluation
--------------------------------

All metrics verified 2026-12-16 via the cited sources. Downloads figures
are the projects' own badges/PyPI; stars/forks/push dates from the GitHub
API.

- **rdflib** - `RDFLib/rdflib <https://github.com/RDFLib/rdflib>`_,
  BSD-3-Clause. Adoption: PyPI 7.6.0 (requires Python ≥3.8.1, ``main`` is
  8-alpha), 2,579 stars, 673 forks. Maintenance: pushed 2026-12-16,
  releases current, RDFLib-org CI. **Verdict: adopt** as the single new
  runtime dependency; serialises Turtle / RDF/XML / JSON-LD natively. New
  transitive dep: ``pyparsing<4``; its ``isodate`` pin only applies to
  Python <3.11 and MrMap already pins ``isodate==0.7.2``
  (``backend/.requirements/base.txt``).

- **pySHACL** - `RDFLib/pySHACL <https://github.com/RDFLib/pySHACL>`_,
  Apache-2.0. PyPI Development Status 5 - Production/Stable, same
  maintainer team as rdflib, Drone CI of the RDFLib org. **Verdict:
  adopt** as a dev/test dependency: the CI gate validating emitted graphs
  against the pinned DCAT-AP(.de) SHACL shapes.

- **SEMIC XSLT** - `SEMICeu/iso-19139-to-dcat-ap
  <https://github.com/SEMICeu/iso-19139-to-dcat-ap>`_, EUPL-1.2. 18
  stars, 19 forks, 44 open issues; pushed 2026-11-17 but the README
  self-describes the XSLT as *proof of concept* and *unstable*, and
  manual testing "with any CSW endpoint and an XSLT 2.0 compliant
  processor" - i.e. it needs Saxon-class tooling, while lxml's XSLT
  supports only 1.0/EXSLT. **Verdict: do not vendor.** Use its
  ``alignments/`` vocabularies and ``documentation/Mappings.md`` as the
  crosswalk reference and its ``tests/test-cases`` as extra fixture
  material; vendoring would add a compulsory Saxon-class dependency and
  a second, unmaintained-by-us mapping engine. Its README confirms it
  tracks the latest GeoDCAT-AP (3.x) and follows the INSPIRE-MIF
  HVD-tagging good practice at Dataset level only.

- **ckanext-dcat** - `ckan/ckanext-dcat
  <https://github.com/ckan/ckanext-dcat>`_, listed as AGPL-3.0 on PyPI
  (licence file not re-verified locally). Latest release v2.4.6
  (2026-12-10), 196 stars; maintained by the CKAN tech team together
  with Seitenbau govdata; recent security advisories fixed in point
  releases (v2.4.5). **Verdict: external consumer only.** Two
  independent reasons, stated precisely: it is a *CKAN plugin* -
  ``dcat_rdf_harvester`` only runs inside a CKAN installation, so
  importing it into MrMap is architecturally impossible, licence aside;
  and its copyleft licence (AGPL-3.0 per PyPI, same lineage as CKAN
  core) means any MrMap code linked with it would inherit copyleft
  obligations - a licence-policy question this record does not decide.
  The recommendation is therefore "consumer-side pull only" (D4); the
  general posture on copyleft components is a maintainer review item.

- **Taxicabra** (Swedish ISO19139→GeoDCAT transformation tool) - could
  not be verified from this environment: no repository or release was
  findable. Excluded from the recommendation until verifiable.

- **GeoNetwork** - `RDF rdf/dcat API
  <https://docs.geonetwork-opensource.org/4.4/api/rdf-dcat>`_. Production
  open-source catalogue converting stored ISO19139/19115-3 to DCAT.
  **Precedent only:** confirms the "own transformation from the stored
  model, validated against pinned SHACL" pattern is how the field solves
  this.

Code-volume and dependency-count comparison (measured/verified): the
XSLT route ships one ~0.8 MB repository (``size`` field of the GitHub API:
797 KB) of XSLT that must be vendored, pinned, and kept in step with an
unstable upstream, *plus* an XSLT 2.0 processor MrMap does not have; the
rdflib route adds two maintained pure-Python packages (rdflib, and pySHACL
as dev extra) on top of the existing lxml stack, with the mapping rules
living in MrMap's own single authoritative place - the mapper
configuration inventory the spike proved already holds the core set.

Decisions (proposed - maintainer review gate)
---------------------------------------------

D1  **Profile:** target DCAT-AP.de 3.0 (spec above) on DCAT-AP 3.0.1 /
    DCAT 3, with GeoDCAT-AP 3.1.0 for geospatial properties and DCAT-AP
    HVD 3.0.0 + HVD-IR (EU) 2023/138 tagging for the HVD subset. Which
    SHACL rule set is the hard CI gate is open question Q1.

D2  **Engine:** model-to-graph serialisation with rdflib inside
    ``backend/registry`` (a new serializer module beside the mappers,
    reusing the mapper field inventory as its only mapping authority),
    validated in CI with pySHACL against pinned shapes. No vendored SEMIC
    XSLT, no compulsory Saxon, no second mapping implementation. rdflib
    (BSD-3-Clause) + pyparsing are the only new runtime dependencies.

D3  **Output formats:** Turtle, RDF/XML and JSON-LD - rdflib-native
    serialisations - exposed per catalogue and per record, content-negotiated
    at a new read-only API surface. The final format set is trimmed by the
    operator consumer inventory (only formats a named consumer needs).

D4  **CKAN:** DCAT pull via ``ckanext-dcat``'s ``dcat_rdf_harvester`` on
    the consumer side; no CKAN push, no CKAN API emulation in MrMap.

D5  **Gap policy:** DCAT properties whose source element is *raw-only*
    (spike table) are closed by extending ``registry/mappers/configs`` and
    the model - never by re-reading stored XML in the serialiser. New
    model fields needed at least for issued date, useLimitation/restriction
    codes, place codes, media type and publisher role; each lands with a
    mapper round-trip test, keeping the #1408 transform inventory invariant
    (one authoritative mapping).

D6  **Fixtures & acceptance:** the operator capture (plan above) delivers
    org 31/33/970/1202 fixtures with manifest + defect register; the
    DCAT-2 acceptance gate is "every fixture serialises to output that
    validates against the pinned SHACL shapes, with one documented waiver
    per defect-register row".

Open questions for maintainers
------------------------------

Q1  Which SHACL set is the CI hard gate? The measured executability
    results (spike 2, finding 7) narrow this: the DE-3.0 release set is
    executable but vacuous, the 3.0.1 shapes are not runnable as
    published, and only the stale 2.x SEMICeu file discriminates - and
    only after datatype coercion of its own defects. Which set gates,
    and who owns keeping it executable?
Q2  Is rdflib acceptable as a new backend runtime dependency (license and
    activity argue yes, but it widens the dependency surface the epic
    rules keep minimal)?
Q3  Does the operator inventory name any consumer that needs a format
    beyond Turtle/RDF/XML/JSON-LD (e.g. a legacy JSON shape from the old
    open.rlp.de portal)? If yes, that consumer's contract must be captured
    as a fixture before any compatibility code is written.
Q4  HVD scope: is HVD tagging (D1) in the first increment or a separate
    issue after the base profile ships?
Q5  Should the stored-XML fallback for raw-only gaps (D5) block the first
    release, or may early DCAT output ship without issued/useLimitation
    until the model extension issues land?
Q6  Theme vocabulary: the oracle emits INSPIRE theme URIs (+ raw
    ``dcat:topicCategory``), the model-driven route emits EU
    ``data-theme`` via SEMIC's own SKOS alignments (spike 2, finding 6).
    Which vocabulary is authoritative for the DCAT-AP.de ``dcat:theme``
    gate - and is ``topicCategory`` kept as a secondary property?
Q7  Application-scope records: SEMIC's extended profile refuses to emit a
    ``dcat:Dataset`` for ``hierarchyLevel=application`` records, which are
    the majority of the dataset fixtures (spike 2, finding 2), while
    MrMap ingests them as datasets. Do they belong in the DCAT dataset
    feed, be typed differently, or be excluded until the source metadata
    is corrected?

Follow-up acceptance plan
-------------------------

* DCAT-2 (operator): execute the capture plan; deliver manifests + payloads + defect register.
* DCAT-3: model/mapper extensions from D5 with round-trip tests (backend, ``registry/mappers``).
* DCAT-4: rdflib serialiser + SHACL CI gate per D1/D2/D3, fixtures from DCAT-2 as the regression corpus.
* DCAT-5: consumer-side validation run (harvest the feed with ckanext-dcat in a disposable stack, or the GovData/ITB validator), documented here.
