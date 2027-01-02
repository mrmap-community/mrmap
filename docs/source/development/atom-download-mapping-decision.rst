.. _atom-download-mapping-decision:

ATOM download mapping: generic mapper integration decision
==========================================================

Issue #1887 (PR #2292), epic #1885. The review of the download resolver
asked one blocking question: do the new download descriptors integrate with
the existing generic XML mapper (``registry/mappers/``), or do they start a
parallel ATOM-specific serialization framework? This page is the decision
record: the demonstrated compatibility, the exact capability gaps of the
generic mapper, and the smallest reusable extension that closed them. The
executable proof is ``tests/django/registry/mappers/tests_atom_feed_mapping.py``;
the configuration is ``registry/mappers/configs/atom.py``.

Decision
--------

**The ATOM feed is a mapper configuration, not a mapper engine.** The
descriptor contract of ``registry/atom/descriptors.py`` is serialized with
the generic ``XmlMapper`` driven by a declarative config, exactly like the
WMS/WFS/CSW/ISO configs of ``registry/mappers/configs/``. No ATOM-specific
serialization module exists or is planned. The resolver keeps its
authorities - permission checks, source classification, grouping, rights
resolution - and hands plain frozen descriptors to the mapper; the mapper
owns nothing but XML extraction and generation.

What the generic mapper already covered (verified, no change needed)
--------------------------------------------------------------------

* **Namespaces**: per-config ``_namespaces`` merged over the central
  ``NAMESPACE_LOOKUP`` (``ows_lib/xml/consts.py``), used for both read
  (XPath) and write (prefixes of created elements). The ATOM and GeoRSS
  URIs joined ``NAMESPACE_LOOKUP``; the config declares which of them it
  uses.
* **Repeated elements**: value specs (``_values: True`` with ``_base_xpath``)
  traverse every element their xpath answers - ``ENTRIES`` maps all
  ``./atom:entry`` children, ``DOWNLOAD_LINKS`` all ``./atom:link`` children
  of an entry.
* **Attributes**: field paths ending in ``@name`` read and write attributes
  (``./@rel``, ``./@href``, ``./@type``, ``./@hreflang``).
* **Schema child order**: ``_element_order`` tables position created
  elements (``ATOM_ELEMENT_ORDER``, the style of
  ``ISO_19139_ELEMENT_ORDER``).
* **Nested collections**: a value spec field whose own path is a value spec
  nests - the entry's ``links`` field is the ``DOWNLOAD_LINKS`` spec.
* **Text nodes**: a field path ending in ``/`` addresses the element text
  (``./atom:title/``).
* **Idempotence**: ``_value_row_equals`` skips a write when the document
  already carries the row, so repeated saves never move or duplicate
  existing elements.

The gaps and the smallest reusable extension
--------------------------------------------

Extraction and generation were *not* equivalent before this issue; the
generic write path (issue #1242) could only write rows of a nested value
spec into an already-parsed document. Writing the descriptors needed three
generic additions, all in ``registry/mappers/xml_mapper.py``, none
ATOM-specific:

1. **Top-level value specs** (read and write). Value specs were only
   reachable as model fields (``_model``-bound mapping entries). A feed is
   not a model: ``FEED`` is a single-row value spec with ``_base_xpath:
   "."`` and no model, so ``xml_to_django``/``mapped_values`` and
   ``write_mapped_values`` now route top-level ``is_value_spec`` entries to
   the same row traversal and row writers as field-level specs.
2. **Nested value-spec fields** (read and write). ``handle_value_fields``
   reads a field whose path is itself a value spec into a list of dicts
   (``_extract_value_rows``); ``_write_row_values`` writes such a field
   through ``_write_value_field`` with the owning row element as base, so
   nested rows are created, replaced and removed inside their own entry and
   the removal stop boundary never climbs past it.
3. **Explicit base element for generation**. Writing requires a pre-parsed
   base element - ``write_mapped_values`` creates elements *under* the
   current element, it does not conjure a document root. The feed root is
   therefore two lines of lxml in the driver (``etree.Element`` for the
   ``atom:feed`` root with its namespace declarations), mirroring how the
   CSW endpoint builds its ``csw:Record`` skeleton. This is the documented
   boundary of the generic writer, not a gap to close by adding a root
   factory: every consumer that generates a document knows its root, and
   inventing one centrally would duplicate the ``XSDSkeletonBuilder``
   (which needs an XSD; no ATOM XSD ships in ``ows_lib/xml/schemas``).

The DTOs of ``registry/atom/descriptors.py`` stay: they are the reusable
contract the ATOM feed, the metadata detail and the map viewer consume
(the review's own criterion), they carry no serialization behaviour, and
the mapper config maps *from* their plain values, not *to* Django models.

Evidence
--------

``tests/django/registry/mappers/tests_atom_feed_mapping.py``:

* generates a feed from plain descriptor dicts through the config alone:
  feed-level values in the order the element order table declares, one
  entry per download source (the two sources of one dataset stay two
  entries - the legacy collapse is not repeatable), repeated ``atom:link``
  children with their attributes, the ``georss:box`` of the resolver's
  extent, all under the namespaces the config names;
* asserts the mapper invents nothing: a ``None`` value is not written and a
  source without representations answers no ``atom:link``;
* reads the generated document back through the same config and answers the
  rows unchanged; writing the same rows again is byte-stable and writing
  back what was read is canonically neutral - the idempotence guarantees of
  the write path;
* asserts content the config does not map (the writer's own
  ``atom:generator`` element) keeps its bytes and its schema position.

The resolver guarantees of #1887 are untouched: the mapper reads and writes
XML only, never fetches a link, and knows nothing about permissions - the
resolver remains the single authority for which descriptors a user may see.

Follow-up
---------

The ATOM feed endpoint itself (view, content negotiation, pagination) is
out of this issue's scope; it consumes ``ATOM_FEED_MAPPING`` the same way
the PoC driver does. If the endpoint ever needs a stored-XML write path
through ``MDMetadataXmlMapper``, the top-level value spec added here is
already on that path.
