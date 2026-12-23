"""The ATOM source adapter which turns one external feed into a context (#1891).

``registry/ows_lib/atom.py`` answers the transient OWS Context of one INSPIRE
style ATOM feed for ``registry/views/ows_import.py``; the document is the
referenced manifest an import hands to the frontend, which validates it with
the same cardinalities an export is validated with. This suite specifies the
adapter's promises:

- a declared service reference becomes an offering, and nothing which is not
  declared becomes one (no operation, format, crs or rights is ever inferred
  from prose);
- hostile references (other schemes, credentials, missing hosts) are dropped
  with their reason, and a credential of a link never reaches the answer;
- the fetched bytes are hostile input: hardened streaming parse, bounded in
  bytes, entries, links, depth and time, and every bound is answered, never a
  silent truncation;
- the transport is the guarded session of the deployment - no redirect, no
  internal host - and its failures are import errors which never quote the
  fetched content or a url the import did not check.

Nothing here touches the database or the network: the bytes of every response
are built on the spot or read from ``docs/fixtures/atom``, and the session is
a stand-in, as ``tests_live_preview.py`` does for the preview helpers. The
fixture directory is above ``./backend``, which ``docker-compose.dev.yml``
does not mount into ``django-tests``; those checks are skipped out loud where
the checkout is not in reach, as ``tests_csw_contract_fixtures.py`` does.
"""
import importlib.util
import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from registry.ows_lib import atom
from registry.ows_lib.atom import (AtomImportError, FeedSession,
                                   import_atom_feed, parse_feed,
                                   sections_summary)

ATOM_NS = ('xmlns="http://www.w3.org/2005/Atom" '
           'xmlns:georss="http://www.georss.org/georss"')
FEED_URL = "https://feeds.example/atom/feed"


def feed(inner, extra=""):
    """One Atom document with the namespaces the adapter reads."""
    doc = (f'<?xml version="1.0" encoding="UTF-8"?><feed {ATOM_NS} {extra}>'
           f'{inner}')
    if not doc.rstrip().endswith("</feed>"):
        doc += "</feed>"
    return doc.encode()


def entry(title, inner="", updated="2026-01-01T00:00:00Z"):
    stamp = (f"<updated>{updated}</updated>" if updated else "")
    return f"<entry><title>{title}</title>{stamp}{inner}</entry>"


def response(content, content_type="application/atom+xml", url=FEED_URL):
    result = requests.Response()
    result.status_code = 200
    result._content = content
    result._content_consumed = True
    result.headers["Content-Type"] = content_type
    result.url = url
    return result


class FakeSession:
    """The one exchange of one import, answered from bytes on hand."""

    def __init__(self, content, content_type="application/atom+xml", url=None):
        self.content, self.content_type, self.url = content, content_type, url
        self.sent = []

    def prepare_request(self, prepared):
        return prepared

    def send(self, prepared):
        self.sent.append(prepared)
        return response(self.content, self.content_type,
                        self.url or prepared.url)


def run(content, url=FEED_URL, **session_kwargs):
    """One import of ``content``; the prepared requests are on the session."""
    session = FakeSession(content, **session_kwargs)
    return import_atom_feed(url, session=session), session


def import_error(fn, name="the call"):
    """The ``AtomImportError`` of ``fn``; ``AssertionError`` when it answers."""
    try:
        fn()
    except AtomImportError as error:
        return error
    raise AssertionError(f"{name} raised no AtomImportError")


def _repository_root():
    """The checkout carrying ``docs/fixtures/atom``, or ``None`` without it.

    Same anchoring as ``tests_csw_contract_fixtures.py``: the two directories
    a repository root is known by, with ``MRMAP_REPO_ROOT`` naming it where
    the layout is unusual, so no container can name a parent as a root.
    """
    configured = (os.environ.get("MRMAP_REPO_ROOT") or "").strip()
    candidates = ([Path(configured).expanduser()] if configured else []) + [
        candidate for candidate in Path(__file__).resolve().parents]
    return next((candidate for candidate in candidates
                 if (candidate / "backend").is_dir()
                 and (candidate / "docs").is_dir()),
                None)


REPO = _repository_root()
FIXTURES = REPO / "docs" / "fixtures" / "atom" if REPO else None
GENERATOR = REPO / "scripts" / "gen_atom_stress_fixture.py" if REPO else None


def fixture(name):
    return (FIXTURES / name).read_bytes()


def have_fixtures():
    return FIXTURES is not None and FIXTURES.is_dir()


WFS_FIXTURE = "feed-dataset-wfs-example.xml"
METADATA_FIXTURE = "feed-dataset-metadata.xml"


class FeedShapeTests(SimpleTestCase):
    """The answer of one honest feed, in the shape the viewer reads."""

    def test_alternate_service_link_becomes_an_offering_with_its_declared_data(self):
        content = feed("""
<title>WMS Feed</title><id>urn:uuid:f</id>
<updated>2026-01-01T00:00:00Z</updated><rights>CC0-1.0</rights>
<author><name>ACME</name></author>
<link href="/atom/feed" rel="self" type="application/atom+xml" hreflang="de"/>
""" + entry("Layer A", """
  <id>urn:uuid:e1</id>
  <category term="http://www.opengis.net/def/crs/EPSG/0/4258"/>
  <category term="http://www.opengis.net/def/crs/EPSG/0/25832"/>
  <category term="http://www.opengis.net/def/crs/EPSG/"/>
  <link rel="alternate" type="image/png"
        href="https://ows.example/wms?SERVICE=WMS&amp;REQUEST=GetMap&amp;FORMAT=image/png&amp;LAYERS=a"/>
  <georss:polygon>47.0 7.0 47.0 8.0 48.0 8.0 48.0 7.0</georss:polygon>
""", updated="2026-01-02T10:00:00+01:00"))
        payload, session = run(content)
        # exactly one exchange, and it is the posted address
        self.assertEqual(len(session.sent), 1)
        self.assertEqual(session.sent[0].url, FEED_URL)

        context = payload["context"]
        self.assertEqual(context["type"], "FeatureCollection")
        self.assertTrue(context["id"].startswith("urn:uuid:"))
        properties = context["properties"]
        self.assertEqual(properties["links"],
                         {"profiles": [atom.OWS_CONTEXT_CORE_PROFILE]})
        self.assertEqual(properties["title"], "WMS Feed")
        self.assertEqual(properties["lang"], "de")  # the feed's xml:lang
        self.assertEqual(properties["updated"], "2026-01-01T00:00:00Z")
        self.assertEqual(properties["rights"], "CC0-1.0")
        self.assertEqual(payload["source_uri"], FEED_URL)
        self.assertEqual(payload["feed"]["id"], "urn:uuid:f")
        self.assertEqual(payload["feed"]["author"], "ACME")

        feature, = context["features"]
        self.assertEqual(feature["type"], "Feature")
        self.assertEqual(feature["properties"]["title"], "Layer A")
        self.assertEqual(feature["properties"]["updated"],
                         "2026-01-02T10:00:00+01:00")
        self.assertEqual(feature["properties"]["identifier"], "urn:uuid:e1")
        self.assertEqual(feature["properties"]["provider"], "ACME")
        self.assertEqual(feature["properties"]["offerings"], [{
            "code": "http://www.opengis.net/spec/owc-geojson/1.0/req/wms",
            "operations": [{
                "code": "GetMap", "method": "GET", "active": True,
                "type": "image/png",
                "href": "https://ows.example/wms?SERVICE=WMS&REQUEST=GetMap"
                        "&FORMAT=image/png&LAYERS=a"}]}])
        self.assertEqual(feature["properties"]["crs"], "EPSG:4258")
        self.assertEqual(feature["properties"]["crs_alternatives"],
                         ["EPSG:25832"])
        self.assertEqual(feature["properties"]["formats"], ["image/png"])
        # lat/lon of the feed to the lon/lat of GeoJSON
        self.assertEqual(feature["geometry"]["type"], "Polygon")
        self.assertEqual(feature["geometry"]["coordinates"][0][0], [7.0, 47.0])
        # a service reference is an offering, never also a plain link
        self.assertNotIn("links", feature["properties"])

    def test_language_falls_back_to_the_deployment_language(self):
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       + entry("E", ""))
        payload, _ = run(content)
        self.assertEqual(payload["context"]["properties"]["lang"],
                         str(settings.LANGUAGE_CODE))

    def test_updated_falls_back_to_the_feed_and_then_to_now(self):
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       + entry("E", "", updated=""))
        payload, _ = run(content)
        self.assertEqual(
            payload["context"]["features"][0]["properties"]["updated"],
            "2026-01-01T00:00:00Z")
        content = feed("<title>F</title>"
                       + entry("E", "", updated=""))
        payload, _ = run(content)
        self.assertRegex(
            payload["context"]["features"][0]["properties"]["updated"],
            atom.RFC_3339_PATTERN)

    def test_the_context_satisfies_the_frontend_cardinalities(self):
        """Every answer carries what ``validation.ts`` demands of a document."""
        if not have_fixtures():
            self.skipTest("docs/fixtures/atom is not mounted")
        for name in (WFS_FIXTURE, METADATA_FIXTURE):
            with self.subTest(fixture=name):
                payload, _ = run(fixture(name))
                properties = payload["context"]["properties"]
                self.assertTrue(properties.get("title"))
                self.assertTrue(properties.get("lang"))
                self.assertRegex(properties["updated"], atom.RFC_3339_PATTERN)
                for feature in payload["context"]["features"]:
                    self.assertTrue(feature["properties"].get("title"))
                    self.assertRegex(feature["properties"]["updated"],
                                     atom.RFC_3339_PATTERN)


class OfferingMappingTests(SimpleTestCase):
    """An operation exists only where the feed declares one."""

    def test_undeclared_service_and_operation_never_become_an_offering(self):
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       + entry("E", """
<link rel="alternate" href="https://x.example/svc?SERVICE=WMS&amp;REQUEST=DoBad"/>
<link rel="describedby" href="https://m.example/meta"/>
<link rel="alternate" href="https://x.example/svc?SERVICE=WFS&amp;REQUEST=GetFeature"/>
"""))
        payload, _ = run(content)
        feature, = payload["context"]["features"]
        codes = {operation["code"]
                 for group in feature["properties"].get("offerings", [])
                 for operation in group["operations"]}
        self.assertEqual(codes, {"GetFeature"})  # the wfs one only
        hrefs = {link["href"] for link in feature["properties"]["links"]}
        self.assertIn("https://x.example/svc?SERVICE=WMS&REQUEST=DoBad", hrefs)
        self.assertIn("https://m.example/meta", hrefs)

    def test_missing_request_uses_the_declared_service_default(self):
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       + entry("E", """
<link rel="alternate" href="https://x.example/wfs?service=wfs&amp;version=2.0.0&amp;typename=p:ps"/>
"""))
        payload, _ = run(content)
        feature, = payload["context"]["features"]
        self.assertEqual(
            feature["properties"]["offerings"][0]["operations"][0]["code"],
            "GetFeature")


class UrlSafetyTests(SimpleTestCase):
    """Hostile references are answered, never fetched, never quoted."""

    def test_hostile_links_are_dropped_with_their_reason(self):
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       + entry("JS", """
<link rel="alternate" href="javascript:alert(1)"/>
<link rel="alternate" href="file:///etc/passwd"/>
<link rel="alternate" href="ftp://x.example/d.tif"/>
""")
                       + entry("Cred", """
<link rel="alternate" href="https://user:secretpw@x.example/wms?SERVICE=WMS"/>
""")
                       + entry("Ok", """
<link rel="alternate" href="https://x.example/wms?SERVICE=WMS&amp;REQUEST=GetMap"/>
"""))
        payload, _ = run(content)
        self.assertEqual(len(payload["context"]["features"]), 1)
        self.assertEqual([item["title"] for item in payload["skipped"]],
                         ["JS", "Cred"])
        answer = str(payload)
        self.assertNotIn("secretpw", answer)
        self.assertNotIn("user:", answer)

    def test_credentials_and_schemes_are_refused_before_any_fetch(self):
        for url in ("https://us:pw@feeds.example/f", "javascript:alert(1)",
                    "ftp://feeds.example/f", "feeds.example/f",
                    "https:///no-host", ""):
            with self.subTest(url=url):
                session = FakeSession(b"")
                error = import_error(
                    lambda: import_atom_feed(url, session=session))
                self.assertEqual(error.code, "invalid_url")
                self.assertEqual(error.status, 400)
                self.assertEqual(session.sent, [])

    def test_xml_base_references_resolve_nearest_declared_base_first(self):
        content = feed("""
<title>F</title><updated>2026-01-01T00:00:00Z</updated>
""" + entry("E", """
<link rel="alternate" href="tiles/data.tif"/>
<link rel="alternate" xml:base="https://base.example/d/" href="deep.tif"/>
<link rel="alternate" xml:base="/rel/dir/" href="rel.tif"/>
<link rel="section" href="../up/sec.tif" type="image/tiff"/>
"""), extra='xml:base="https://feeds.example/atom/"')
        payload, _ = run(content)
        feature, = payload["context"]["features"]
        self.assertEqual(
            {link["href"] for link in feature["properties"]["links"]}, {
                # no own xml:base: the feed level one is the base
                "https://feeds.example/atom/tiles/data.tif",
                # the nearest declared base wins, an absolute one is used raw
                "https://base.example/d/deep.tif",
                # a relative base is resolved over the fetched address
                "https://feeds.example/rel/dir/rel.tif"})
        self.assertEqual(
            payload["sections"]["links"][0]["href"],
            "https://feeds.example/up/sec.tif")

    def test_the_fetched_address_is_the_base_without_a_declared_one(self):
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       + entry("E", """
<link rel="alternate" href="rel/data.tif"/>
"""))
        payload, _ = run(content, url="https://h.example/a/b/feed.php?id=1")
        self.assertEqual(
            payload["context"]["features"][0]["properties"]["links"][0]["href"],
            "https://h.example/a/b/rel/data.tif")


class GeometryHonestyTests(SimpleTestCase):
    """What a feed does not say is missing data, never an invented shape."""

    def test_georss_shapes_arrive_as_declared_and_nothing_else(self):
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       + entry("Box", """
<georss:box>47.0 7.0 48.0 8.0</georss:box>
<link rel="alternate" href="https://x.example/wms?SERVICE=WMS&amp;REQUEST=GetMap"/>
""")
                       + entry("Blank", """
<georss:polygon>   </georss:polygon>
<link rel="alternate" href="https://x.example/wms?SERVICE=WMS&amp;REQUEST=GetMap"/>
""")
                       + entry("Line", """
<georss:line>47 7 48 8</georss:line>
<link rel="alternate" href="https://x.example/wms?SERVICE=WMS&amp;REQUEST=GetMap"/>
""")
                       + entry("Bad", """
<georss:polygon>999 7 47 8</georss:polygon>
<link rel="alternate" href="https://x.example/wms?SERVICE=WMS&amp;REQUEST=GetMap"/>
""")
                       + entry("LinkBBox", """
<link rel="alternate" bbox="47.1 7.1 48.2 8.2"
      href="https://x.example/wms?SERVICE=WMS&amp;REQUEST=GetMap"/>
"""))
        payload, _ = run(content)
        features = {feature["properties"]["title"]: feature
                    for feature in payload["context"]["features"]}
        self.assertEqual(features["Box"].get("bbox"), [7.0, 47.0, 8.0, 48.0])
        self.assertNotIn("geometry", features["Box"])
        warnings = payload["warnings"]
        # a blank or out-of-range polygon is discarded out loud
        self.assertTrue(any("polygon discarded" in warning
                            for warning in warnings))
        self.assertNotIn("geometry", features["Blank"])
        self.assertNotIn("bbox", features["Blank"])
        self.assertNotIn("geometry", features["Bad"])
        # an unsupported shape is answered as a warning, not as a geometry
        self.assertNotIn("geometry", features["Line"])
        self.assertTrue(any("line" in warning for warning in warnings))
        # the legacy per-link bbox: lat/lon to the GeoJSON [w, s, e, n]
        self.assertEqual(features["LinkBBox"].get("bbox"),
                         [7.1, 47.1, 8.2, 48.2])

    def test_section_links_shape_the_feature_without_becoming_references(self):
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       + entry("Grid", """
<link rel="section" bbox="52.0 13.0 52.1 13.1" href="https://x.example/s0"
      type="image/tiff"/>
"""))
        payload, _ = run(content)
        feature, = payload["context"]["features"]
        # the tile grid is usable through its sections: its own bbox and the
        # formats of its parts, but no offerings and no plain links
        self.assertEqual(feature.get("bbox"), [13.0, 52.0, 13.1, 52.1])
        self.assertNotIn("geometry", feature)
        self.assertEqual(feature["properties"]["formats"], ["image/tiff"])
        self.assertNotIn("links", feature["properties"])
        self.assertNotIn("offerings", feature["properties"])
        self.assertEqual(payload["sections"]["total"], 1)


class PlaceholderHonestyTests(SimpleTestCase):
    """A placeholder says nothing, and an import must not read more into it."""

    def test_rights_placeholders_never_become_context_rights(self):
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       "<rights>NONE</rights>"
                       + entry("E", """
<rights>No information about conditions/fees found in original metadata</rights>
<link rel="alternate" href="https://x.example/wms?SERVICE=WMS&amp;REQUEST=GetMap"/>
"""))
        payload, _ = run(content)
        self.assertNotIn("rights", payload["context"]["properties"])
        self.assertNotIn("rights",
                         payload["context"]["features"][0]["properties"])

    @unittest.skipUnless(have_fixtures(), "docs/fixtures/atom is not mounted")
    def test_the_placeholder_feed_is_answered_with_skips_not_with_invention(self):
        payload, _ = run(fixture(METADATA_FIXTURE))
        self.assertEqual(payload["context"]["features"], [])
        self.assertTrue(payload["skipped"])
        self.assertTrue(all(
            item["reason"].startswith("no usable reference")
            for item in payload["skipped"]))
        properties = payload["context"]["properties"]
        self.assertNotIn("rights", properties)
        self.assertEqual(properties["lang"], "de")  # the feed's link hreflang
        self.assertTrue(properties["title"].startswith("INSPIRE Datensatz Feed"))

    @unittest.skipUnless(have_fixtures(), "docs/fixtures/atom is not mounted")
    def test_the_wfs_variant_inherits_the_feed_references_honestly(self):
        payload, _ = run(fixture(WFS_FIXTURE))
        features = payload["context"]["features"]
        self.assertEqual(len(features), 4)
        operations = [operation
                      for group in features[0]["properties"]["offerings"]
                      for operation in group["operations"]]
        # the entries carry no own links; they arrive from the feed level
        self.assertTrue(any("wfs" in operation["href"].lower()
                            for operation in operations))
        self.assertEqual(payload["context"]["properties"]["rights"],
                         "license odbl Version 3.0")


class HostileDocumentTests(SimpleTestCase):
    """The bytes of a feed are hostile input under the hardened parse."""

    def test_broken_input_is_answered_with_a_code_and_status(self):
        cases = (
            ("malformed", feed("<title>F</title><entry><title>o</entry>"),
             "malformed", 422),
            ("rss root", b"<rss><channel/></rss>", "not_a_feed", 422),
            ("empty body", b"", "malformed", 422))
        for name, content, code, status in cases:
            with self.subTest(case=name):
                error = import_error(lambda body=content: run(body))
                self.assertEqual(error.code, code)
                self.assertEqual(error.status, status)

    def test_a_nested_document_stops_at_the_depth_bound(self):
        deep = (b'<feed ' + ATOM_NS.encode() + b'>' + b"<a>" * 40
                + b"</a>" * 40 + b"</feed>")
        error = import_error(
            lambda: parse_feed(deep, FEED_URL, max_depth=30))
        self.assertEqual((error.code, error.status), ("malformed", 422))

    def test_a_declaration_never_reads_the_deployment(self):
        entity = (b'<?xml version="1.0"?><!DOCTYPE feed [<!ENTITY secret '
                  b'SYSTEM "file:///etc/passwd">]><feed ' + ATOM_NS.encode()
                  + b"><title>&secret;</title></feed>")
        parsed = parse_feed(entity, FEED_URL)
        self.assertNotIn("root:", parsed.title or "")

    def test_the_answer_never_carries_the_fetched_content(self):
        marker = "CANARY-never-quoted"
        error = import_error(
            lambda: run(b"<rss><title>" + marker.encode() + b"</title></rss>"))
        self.assertNotIn(marker, error.message)


class BoundTests(SimpleTestCase):
    """Every bound is answered; a bound is never a silent truncation."""

    def test_entry_and_link_bounds_mark_the_answer_truncated(self):
        links = '<link rel="alternate" href="https://x.example/a"/>' * 30
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       + entry("E", links) * 5)
        parsed = parse_feed(content, FEED_URL, max_entries=3, max_links=10)
        self.assertEqual(len(parsed.entries), 3)
        self.assertTrue(parsed.truncated)
        self.assertTrue(parsed.entries[0].links_truncated)
        self.assertEqual(len(parsed.entries[0].links), 10)

    def test_sections_are_counted_beyond_the_sample_bound(self):
        sections = "".join(
            f'<link rel="section" href="https://x.example/s{i}'
            f'?SERVICE=WMS&amp;REQUEST=GetMap&amp;FORMAT=image/tiff" '
            f'type="image/tiff" bbox="47.0 7.0 48.0 8.0"/>'
            for i in range(300))
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>"
                       + entry("E", sections))
        parsed = parse_feed(content, FEED_URL)
        summary = sections_summary(parsed)
        self.assertEqual(parsed.sections_total, 300)
        self.assertTrue(parsed.truncated)
        self.assertLessEqual(summary["returned"], atom.MAX_SECTION_SAMPLES)
        self.assertTrue(summary["truncated"])
        self.assertLessEqual(len(summary["links"]), atom.MAX_SECTION_SAMPLES)


class ChunkedResponse:
    """A streamed body which never stops, past any byte bound."""

    def __init__(self, chunk=b"x" * 8, count=1000):
        self.chunk, self.count = chunk, count

    def iter_content(self, size):
        for _ in range(self.count):
            yield self.chunk


class FeedSessionFetchTests(SimpleTestCase):
    """The bounded exchange itself, below the mapping code."""

    def fake_exchange(self, status=200, body=b"<feed/>", error=None):
        """Stubs the guarded parent; ``exchange.kwargs`` records the binding."""
        parent = requests.Response()
        parent.status_code = status
        parent.iter_content = lambda size: iter([body])

        def exchange(_self, request, **kwargs):
            exchange.kwargs = kwargs
            if error is not None:
                raise error
            return parent

        return exchange, parent

    def test_the_exchange_is_bounded_as_a_fetch_must_be(self):
        session = FeedSession()
        prepared = requests.Request("GET", FEED_URL).prepare()
        exchange, _ = self.fake_exchange()
        with patch.object(atom.GuardedSession, "send", exchange):
            session.send(prepared)
        self.assertEqual(exchange.kwargs["timeout"],
                         (session.connect_timeout, session.read_timeout))
        self.assertTrue(exchange.kwargs["stream"])
        self.assertIs(exchange.kwargs["allow_redirects"], False)

    def test_a_redirect_is_refused_at_the_own_address(self):
        session = FeedSession()
        prepared = requests.Request("GET", FEED_URL).prepare()
        exchange, _ = self.fake_exchange(status=302)
        with patch.object(atom.GuardedSession, "send", exchange):
            error = import_error(lambda: session.send(prepared))
        self.assertEqual((error.code, error.status), ("redirect", 502))

    def test_authentication_refusals_are_the_import_being_denied(self):
        for status in (401, 403):
            with self.subTest(status=status):
                session = FeedSession()
                prepared = requests.Request("GET", FEED_URL).prepare()
                exchange, _ = self.fake_exchange(status=status)
                with patch.object(atom.GuardedSession, "send", exchange):
                    error = import_error(lambda: session.send(prepared))
                self.assertEqual((error.code, error.status), ("denied", 403))

    def test_an_unreachable_feed_is_answered_without_quoting_the_url(self):
        session = FeedSession()
        prepared = requests.Request("GET", FEED_URL).prepare()
        exchange, _ = self.fake_exchange(
            error=requests.exceptions.ConnectionError(
                "Failed to establish a new connection to "
                "169.254.169.254:80"))
        with patch.object(atom.GuardedSession, "send", exchange):
            error = import_error(lambda: session.send(prepared))
        self.assertEqual((error.code, error.status), ("unreachable", 502))
        self.assertNotIn("169.254", error.message)
        self.assertNotIn(FEED_URL, error.message)

    def test_a_body_past_the_byte_bound_is_answered_413(self):
        session = FeedSession(max_bytes=10)
        session._started_at = time.monotonic()
        error = import_error(lambda: session._buffer(ChunkedResponse()))
        self.assertEqual((error.code, error.status), ("too_large", 413))

    def test_a_body_past_the_time_bound_is_answered_504(self):
        session = FeedSession(time_limit=0)
        # started an hour ago: the very first chunk is already too late
        session._started_at = time.monotonic() - 3600
        error = import_error(lambda: session._buffer(ChunkedResponse()))
        self.assertEqual((error.code, error.status), ("unreachable", 504))


class ContentTypeGateTests(SimpleTestCase):
    """What is not a feed is refused before it is parsed."""

    def test_a_foreign_content_type_is_refused(self):
        error = import_error(lambda: run(b"<feed/>", content_type="text/html"))
        self.assertEqual((error.code, error.status), ("content_type", 415))

    def test_the_legacy_xhtml_spellings_are_still_feeds(self):
        content = feed("<title>F</title>"
                       "<updated>2026-01-01T00:00:00Z</updated>")
        payload, _ = run(content, content_type="application/xhtml+xml;charset=utf-8")
        self.assertEqual(payload["context"]["properties"]["title"], "F")


class StressFeedTests(SimpleTestCase):
    """The tile grid feed: 246068 section links, streamed and bounded.

    The document is not stored in the tree; ``scripts/gen_atom_stress_fixture.py``
    rebuilds it from its manifest, which is what an upstream really answers
    for the 128 MB grid. The import must answer it as data: one feature, the
    sections counted fully and sampled within bounds, inside the time limit.
    """

    @staticmethod
    def load_generator():
        spec = importlib.util.spec_from_file_location(
            "gen_atom_stress_fixture", GENERATOR)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_the_grid_is_counted_and_sampled_not_carried(self):
        if GENERATOR is None or not GENERATOR.is_file():
            self.skipTest("the stress fixture generator is not in reach")
        gen = self.load_generator()
        manifest = gen.load_manifest()
        document = "".join(gen.iter_document(manifest)).encode()
        self.assertEqual(len(document), manifest["expected"]["bytes"])
        started = time.monotonic()
        payload, _ = run(document)
        elapsed = time.monotonic() - started
        context = payload["context"]
        feature, = context["features"]
        self.assertEqual(feature["properties"]["formats"], ["image/tiff"])
        self.assertEqual(feature["properties"]["crs"], "EPSG:25832")
        # the geometry comes from the tail polygon, in lon/lat
        self.assertEqual(feature["geometry"]["type"], "Polygon")
        self.assertEqual(feature["geometry"]["coordinates"][0][0], [6.0, 48.9])
        # the 246k parts are none of them carried into the document
        self.assertNotIn("links", feature["properties"])
        self.assertNotIn("offerings", feature["properties"])
        self.assertEqual(payload["skipped"], [])
        sections = payload["sections"]
        self.assertEqual(sections["total"], 246068)
        self.assertLessEqual(sections["returned"], atom.MAX_SECTION_SAMPLES)
        self.assertTrue(sections["truncated"])
        self.assertTrue(payload["truncated"])
        # bounded work, not a worker eating the machine
        self.assertLess(elapsed, 60, f"the stream took {elapsed:.1f}s")


class AtomImportViewTests(SimpleTestCase):
    """The import endpoint: plain json both ways, nothing created."""

    def setUp(self):
        self.client = APIClient()
        self.url = reverse("registry:atom-feed-import")

    def post_feed(self, body):
        """One POST of the plain ``{"url": ...}`` body the view parses.

        The test settings offer json:api only, which cannot render a plain
        dict body, so the bytes are encoded by hand exactly as the frontend
        sends them and the view's pinned ``JSONParser`` reads them.
        """
        return self.client.post(self.url, data=json.dumps(body),
                                content_type="application/json")

    def test_anonymous_requests_are_refused(self):
        response = self.post_feed({"url": FEED_URL})
        self.assertIn(response.status_code, (401, 403))

    def test_only_post_is_offered(self):
        self.client.force_authenticate(user=User(username="importer"))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 405)

    def test_the_body_must_carry_a_non_empty_string_url(self):
        self.client.force_authenticate(user=User(username="importer"))
        for body in ({}, {"url": ""}, {"url": "   "}, {"url": 42},
                     {"url": ["https://x.example/f"]}):
            with self.subTest(body=body):
                response = self.post_feed(body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response["Content-Type"], "application/json")
                self.assertEqual(response.json()["error"]["code"],
                                 "invalid_url")

    def test_the_import_answer_is_answered_as_plain_json(self):
        self.client.force_authenticate(user=User(username="importer"))
        payload = {"context": {"type": "FeatureCollection", "features": []},
                   "source_uri": FEED_URL}
        with patch("registry.views.ows_import.import_atom_feed",
                   return_value=payload) as imported:
            response = self.post_feed({"url": FEED_URL})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(response.json(), payload)
        imported.assert_called_once_with(FEED_URL)

    def test_an_import_error_keeps_its_code_and_status(self):
        self.client.force_authenticate(user=User(username="importer"))
        with patch("registry.views.ows_import.import_atom_feed",
                   side_effect=AtomImportError("denied", "the feed said no",
                                               403)):
            response = self.post_feed({"url": FEED_URL})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(),
                         {"error": {"code": "denied",
                                    "message": "the feed said no"}})
