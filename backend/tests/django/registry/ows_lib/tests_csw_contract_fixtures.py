"""The CSW client contract and the documents it is built against (#1537).

``docs/csw-client.md`` is the contract a builder, an execution layer and a response
viewer are implemented from, and those three pieces land separately. This suite is
what keeps them integrable: it parses every fixture the note cites and checks the
shape the note cites for it, and it checks the note's own examples against its own
tables. A contract nobody checks is a document, so each rule the note states as a
documented shape is asserted here against the bytes.

Nothing here touches the database, the network or an XML schema location: the
namespace URIs are compared as the strings they are, which is exactly the rule the
note gives for them.

The fixtures travel with ``./backend``, so they are always readable. The note, the
module sources its claims are anchored to and the workflows it credits a check to
are above that directory, which ``docker-compose.dev.yml`` does not mount into
``django-tests``; those reads are skipped out loud where the checkout is not in
reach, as ``tests/django/test_http_security_settings.py`` does for its host files.
So the run which is evidence about the note is the one made from a checkout which
carries ``docs/``.
"""
import os
import re
import unittest
from pathlib import Path
from urllib.parse import parse_qsl
from xml.etree import ElementTree

from django.test import SimpleTestCase

from registry.ows_lib.response.exceptions import \
    OWS_COMMON_EXCEPTION_REPORT_VERSION

CSW = "http://www.opengis.net/cat/csw/2.0.2"
OGC = "http://www.opengis.net/ogc"
OWS = "http://www.opengis.net/ows"
GMD = "http://www.isotc211.org/2005/gmd"
GCO = "http://www.isotc211.org/2005/gco"
XLINK = "http://www.w3.org/1999/xlink"

DJANGO_TESTS = Path(__file__).resolve().parents[2]
CSW_DATA = DJANGO_TESTS / "test_data" / "csw"
RECORDS = CSW_DATA / "get_records.xml"
HITS = CSW_DATA / "hits.xml"
RECORD = CSW_DATA / "md_metadata.xml"
POST_REQUEST = CSW_DATA / "get_records_post.xml"
DOMAIN = CSW_DATA / "get_domain.xml"
REFUSAL = CSW_DATA / "exception_operation_not_supported.xml"
CAPABILITIES = CSW_DATA.parent / "capabilities" / "csw" / "2.0.2.xml"


def _repository_root():
    """The checkout this contract is stated about, or ``None`` without it.

    Counting directories upwards from this file is what worked until the tree
    around it changed: in ``django-tests`` the module lives at ``/opt/mrmap``, so
    the same count names ``/opt`` - a directory which exists and holds nothing of
    the checkout. Anchoring on the two directories a repository root is known by,
    and letting ``MRMAP_REPO_ROOT`` name it where the layout is unusual, cannot
    produce a root which is merely a parent of the container.
    """
    configured = (os.environ.get("MRMAP_REPO_ROOT") or "").strip()
    candidates = ([Path(configured).expanduser()] if configured else []) + [
        candidate for candidate in Path(__file__).resolve().parents]
    return next((candidate for candidate in candidates
                 if (candidate / "backend").is_dir()
                 and (candidate / "docs").is_dir()),
                None)


REPO = _repository_root()


def repo_file(*parts):
    """A file above ``./backend``, or ``None`` where this tree is only ``backend``."""
    return REPO.joinpath(*parts) if REPO else None


NOTE = repo_file("docs", "csw-client.md")
# the three sources the note anchors its claims to, and the files the own server
# advertises with: all of them are above ``./backend``, so all of them are read
# through ``host_file`` / ``host_document``
PREVIEW_PY = repo_file("backend", "registry", "helper", "preview.py")
ACTION_PY = repo_file("backend", "registry", "views", "service.py")
CLIENT_PY = repo_file("backend", "registry", "ows_lib", "csw", "csw.py")
# spelled as the file on disk is spelled
SERVER_CAPABILITIES = repo_file("backend", "csw", "capabilitites.xml")
SERVER_QUERYABLES = repo_file("backend", "csw", "queryables.py")

# the KVP names of the note's parameter table, lower-cased: the binding spells them
# case-insensitively, so the check below must not be case sensitive either
DOCUMENTED_PARAMETERS = {
    "service", "version", "request", "typenames", "namespace", "outputschema",
    "elementsetname", "resulttype", "maxrecords", "startposition", "constraint",
    "constraintlanguage", "sortby", "id",
}


def tag(namespace, name):
    return f"{{{namespace}}}{name}"


def parse(path):
    return ElementTree.parse(path).getroot()


def shape(element):
    """A document as data: tags, attributes, children and element text, without the
    insignificant whitespace a pretty-printed file carries."""
    return (element.tag,
            tuple(sorted(element.attrib.items())),
            tuple(shape(child) for child in element),
            (element.text or "").strip())


def _reaching(path, what):
    """``path`` when this tree can read it, otherwise a skip saying so."""
    if path is None or not path.is_file():
        raise unittest.SkipTest(
            f"{path} is not in reach of this tree, so {what} is only checkable "
            f"where the whole checkout is mounted")
    return path


def host_file(path, what):
    """Read a file above ``./backend``, or skip where this tree does not carry it.

    The convention of ``tests/django/test_http_security_settings.py`` for a host
    file: skip it out loud. Reading it by guess, or failing to even locate the
    checkout it should be read from, would have the suite assert about a file it
    has never seen - the one thing a green contract guard must never mean.
    """
    return _reaching(path, what).read_text(encoding="utf-8")


def host_document(path, what):
    """Parse a file above ``./backend``, or skip where this tree does not carry it."""
    return parse(_reaching(path, what))


def the_note():
    """The contract note this module is the guard of."""
    return host_file(NOTE, "what it promises")


def fenced(language, at_least=1):
    """The fenced code blocks of the note in one language, at least ``at_least`` of
    them.

    The minimum is a precondition, not a wish: every check below reads an example
    out of these blocks, and a note which lost the example leaves such a check
    looping over nothing - green while guarding nothing. A check which only forbids
    something says so by asking for none.
    """
    blocks = re.findall(rf"^```{language}\n(.*?)^```",
                        the_note(), re.DOTALL | re.MULTILINE)
    if len(blocks) < at_least:
        raise AssertionError(
            f"the note carries {len(blocks)} fenced block(s) of {language!r}, "
            f"fewer than the {at_least} its checks are meant to read")
    return blocks


def block_with(blocks, needle, what):
    """The block of ``blocks`` which carries ``needle``.

    An example the note no longer shows is a broken contract, not a check with
    nothing to do. Naming the needle tells a reader which example went missing;
    a bare ``next(...)`` of an empty search only reports ``StopIteration``.
    """
    try:
        return next(block for block in blocks if needle in block)
    except StopIteration:
        raise AssertionError(
            f"no fenced block of the note carries {needle!r}, so {what} has "
            f"nothing to be checked against")


def request_line(block):
    """The request line of a fenced ``http`` example as ``(method, target, version)``.

    The three parts of one are required, not assumed: a KVP example without them is
    no example of the GET binding, and Pygments' HTTP lexer refuses it - which is
    how a fence of this note once failed the documentation build.
    """
    try:
        method, target, version = next(
            line.strip() for line in block.splitlines() if line.strip()).split()
    except (StopIteration, ValueError):
        raise AssertionError(f"this block carries no HTTP request line:\n{block}")
    return method, target, version


def parameters(block):
    """The KVP parameters of a fenced ``http`` example.

    The note wraps a long request onto continuation lines for readability only, so
    they are folded back onto the target of the request line; keys are lower-cased,
    because KVP names are case-insensitive - the note's own rule.
    """
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    target = request_line(block)[1]
    if "?" not in target:
        raise AssertionError(f"this request line carries no query string:\n{block}")
    query = target.split("?", 1)[1] + "".join(lines[1:])
    return {key.lower(): value for key, value in
            parse_qsl(query, keep_blank_values=True)}


def kvp_example(action):
    """The one KVP example of the note which asks ``action``.

    A count and a page are two different requests and each is shown once; an
    example which is missing is a broken contract, not a check with nothing to do.
    """
    matching = [block for block in fenced("http", at_least=2)
                if f"REQUEST={action}" in block]
    if len(matching) != 1:
        raise AssertionError(
            f"the note is to show exactly one KVP request for {action}, "
            f"it shows {len(matching)}")
    return matching[0]


def document_in(blocks, marker):
    """The one fenced document of the note which carries a marker."""
    matching = [block for block in blocks if marker in block]
    if len(matching) != 1:
        raise AssertionError(
            f"the note is to carry exactly one document containing {marker!r}, "
            f"it carries {len(matching)}")
    return shape(ElementTree.fromstring(matching[0]))


class TheNoteNamesRealThings(SimpleTestCase):
    """A contract is read years after it was written; a path it names has to exist."""

    PATHS = re.compile(
        r"(?:backend|frontend|scripts|docs)/"
        r"[\w./-]*\.(?:py|md|rst|json|xml|txt|tsx|ts)"
        # the note names the jobs which guard it, and a job of a workflow which is
        # not there is a guard which never runs
        r"|\.github/workflows/[\w.-]+\.ya?ml")

    def test_every_path_the_note_names_exists(self):
        note = the_note()
        self.assertEqual(
            sorted({path for path in self.PATHS.findall(note)
                    if not (REPO / path).exists()}),
            [],
            msg="the note names a file which is not in the repository")

    def test_the_note_cites_the_discovery_documents(self):
        note = the_note()
        # spelled from the ``backend`` directory the fixture was read from, so the
        # citation is checked against the bytes this run actually has
        for name in (RECORDS, HITS, RECORD, POST_REQUEST, DOMAIN, REFUSAL,
                     CAPABILITIES):
            cited = "backend/" + name.relative_to(DJANGO_TESTS.parents[1]).as_posix()
            self.assertIn(cited, note, msg=f"{cited} is a fixture of the contract")

    def test_the_note_points_at_the_one_implementation_of_each_rule(self):
        """Every rule the contract states has an authoritative implementation in
        this repository; a builder which reinvents one of them is the second
        implementation this note exists to prevent."""
        note = the_note()
        for authority in ("PreviewSession", "parse_untrusted",
                          "extras.permissions.allowed", "_catalogue_preview_paging",
                          "CatalogueServiceClient", "CSWBuilder", "OGCRequest",
                          "GuardedSession"):
            self.assertIn(authority, note,
                          msg=f"{authority} is the authoritative implementation "
                              f"of a rule this contract states")

    # where the note sends a reader to a check, the job it credits has to be a job
    # of the workflow it names, and the name to look for has to be the name that
    # workflow reports: a green which is not the one promised is the green this
    # note exists to rule out
    ATTRIBUTES = re.compile(
        r"`(?P<job>[\w-]+)`\s+job\s+of\s+`(?P<file>\.github/workflows/[\w.-]+\.ya?ml)`")
    LOOKS_FOR = re.compile(r"the checks named (?P<names>.*?)\.\s", re.DOTALL)

    def test_every_check_the_note_sends_a_reader_to_is_reported(self):
        note = the_note()
        files = sorted({match["file"] for match in self.ATTRIBUTES.finditer(note)})
        self.assertTrue(files,
                        msg="the note sends a reader to no job of no workflow")
        workflows = {path: host_file(REPO / path, "the job credited to it is read from")
                     for path in files}
        for match in self.ATTRIBUTES.finditer(note):
            self.assertRegex(
                workflows[match["file"]], rf"(?m)^  {re.escape(match['job'])}:\s*$",
                msg=f"{match['file']} has no job called {match['job']}")
        reported = "\n".join(workflows.values())
        for sentence in self.LOOKS_FOR.finditer(note):
            names = re.findall(r"`([^`]+)`", sentence["names"])
            self.assertTrue(names,
                            msg="nothing is named to look for after 'the checks named'")
            for name in names:
                self.assertTrue(
                    re.search(rf"(?m)^  {re.escape(name)}:\s*$", reported)
                    or f"name: {name}" in reported,
                    msg=f"no job of {' and '.join(files)} reports a check called "
                        f"{name}")


class TheKvpExamplesSendWhatTheTablePromises(SimpleTestCase):
    def test_examples_carry_the_service_identity_and_the_supported_version(self):
        for block in fenced("http", at_least=2):
            params = parameters(block)
            self.assertEqual(params["service"], "CSW")
            self.assertEqual(params["version"], "2.0.2")

    def test_examples_send_no_parameter_the_table_does_not_name(self):
        for block in fenced("http", at_least=2):
            self.assertFalse(
                parameters(block).keys() - DOCUMENTED_PARAMETERS,
                msg="a request outside the parameter matrix must never leave the"
                    " deployment, so the note may not show one either")

    def test_the_count_request_sends_what_a_count_needs_and_nothing_of_a_page(self):
        """A count is asked for with ``resultType=hits`` and without a page size.

        ``get_records_request`` adds ``maxRecords`` only when it has a value, so
        ``maxRecords=0`` is no spelling of a count - and a count which carries one
        is a page request wearing the wrong label.
        """
        count = parameters(kvp_example("GetRecords"))
        self.assertEqual(count["resulttype"], "hits")
        self.assertNotIn("maxrecords", count)
        self.assertEqual(
            set(count),
            {"service", "version", "request", "typenames", "resulttype",
             "outputschema", "elementsetname", "namespace"})

    def test_every_example_asks_the_url_the_capabilities_advertise(self):
        """An example which asks some other URL teaches the wrong contract: the
        operation URL of a stored ``CatalogueServiceOperationUrl`` is the only
        target a discovery request has."""
        advertised = {
            element.attrib[f"{{{XLINK}}}href"]
            for element in parse(CAPABILITIES).iter()
            if f"{{{XLINK}}}href" in element.attrib}
        for block in fenced("http", at_least=2):
            method, target, version = request_line(block)
            self.assertEqual((method, version), ("GET", "HTTP/1.1"),
                             msg="the GET binding is asked for as an HTTP request")
            target = target.split("?", 1)[0]
            self.assertIn(target, advertised,
                          msg=f"{target} is no href of {CAPABILITIES.name}")

    def test_the_record_request_is_built_from_the_identifier_of_the_record(self):
        """One identifier means one thing: the ``fileIdentifier`` of the record."""
        params = parameters(kvp_example("GetRecordById"))
        self.assertEqual(
            params["id"],
            parse(RECORD).findtext(tag(GMD, "fileIdentifier")
                                   + "/" + tag(GCO, "CharacterString")))
        self.assertFalse(set(params) - {"service", "version", "request", "id",
                                        "outputschema", "elementsetname"})

    def test_every_documented_parameter_has_a_row_in_the_table(self):
        note = the_note()
        for name in ("service", "version", "request", "typeNames", "NAMESPACE",
                     "outputSchema", "elementSetName", "resultType", "maxRecords",
                     "startPosition", "constraint", "constraintLanguage", "SortBy",
                     "Id"):
            self.assertIn(f"| `{name}` |", note,
                          msg=f"{name} is sent by an example but not documented")


class APageOfRecords(SimpleTestCase):
    """``get_records.xml`` - the answer a page of results is specified against."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.root = parse(RECORDS)
        cls.search = cls.root.find(tag(CSW, "SearchResults"))

    def test_it_is_a_csw_search_answer(self):
        self.assertEqual(self.root.tag, tag(CSW, "GetRecordsResponse"))
        self.assertIsNotNone(self.search)

    def test_every_record_of_the_page_is_an_iso_metadata_document(self):
        for child in self.search:
            self.assertEqual(child.tag, tag(GMD, "MD_Metadata"))

    def test_the_paging_attributes_describe_the_records_that_are_there(self):
        """The check ``_catalogue_preview_paging`` makes of a page."""
        returned = int(self.search.get("numberOfRecordsReturned"))
        self.assertEqual(len(self.search), returned)
        self.assertGreater(int(self.search.get("numberOfRecordsMatched")), returned)
        self.assertEqual(int(self.search.get("nextRecord")), returned + 1)
        self.assertEqual(self.search.get("elementSet"), "full")

    def test_the_answer_the_note_shows_is_the_answer_the_code_returns(self):
        """The viewer is written against the object the note documents; it stays a
        contract only while that is the object ``catalogue_preview`` returns."""
        answered = re.search(
            r"def catalogue_preview\(.*?\n    return \{(?P<body>.*?)\}\s*\n",
            host_file(PREVIEW_PY, "the answer the note documents is this function's"),
            re.DOTALL)
        self.assertIsNotNone(answered,
                             msg="catalogue_preview returns nothing readable")
        shown = block_with(fenced("json"), '"matched"',
                           "the answer of the preview")
        self.assertEqual(
            set(re.findall(r'"(\w+)":', answered.group("body"))) | {"source"},
            set(re.findall(r'"(\w+)":', shown)),
            msg="the documented answer differs from the returned one")
        self.assertIn('result["source"] = str(service.title)',
                      host_file(ACTION_PY, "the note names this action as the "
                                           "one that adds source"),
                      msg="source is added by the action, as the note says")
        self.assertIn(f"the {len(self.search)} gmd:MD_Metadata documents", shown,
                      msg="the example describes the records of this fixture")
        for key, attribute in (("next", "nextRecord"),
                               ("matched", "numberOfRecordsMatched")):
            documented = re.search(rf'"{key}": (\d+)', shown)
            self.assertIsNotNone(documented, msg=f"{key} is not in the example answer")
            self.assertEqual(int(documented.group(1)), int(self.search.get(attribute)),
                             msg=f"the example {key} is not the answer of the fixture")

    def test_every_record_carries_the_one_identifier_of_the_contract(self):
        identifier = tag(GMD, "fileIdentifier") + "/" + tag(GCO, "CharacterString")
        identifiers = [child.findtext(identifier) for child in self.search]
        for value in identifiers:
            self.assertTrue(value and value.strip(),
                            msg="a record without a fileIdentifier cannot be read"
                                " back with GetRecordById")
        self.assertIn(
            parse(RECORD).findtext(identifier), identifiers,
            msg="the single record of the contract is one of the records of the page")


class ACountCarriesNoRecords(SimpleTestCase):
    """``hits.xml`` - and that is the reason the count cannot be read as a page."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.search = parse(HITS).find(tag(CSW, "SearchResults"))

    def test_a_count_names_the_total(self):
        self.assertGreater(int(self.search.get("numberOfRecordsMatched")), 0)

    def test_a_count_carries_no_records_although_it_returned_something(self):
        """The attributes of a real ``hits`` answer: the number of records it names
        is not the number of children, which is why the count must not be judged by
        the rule that a page's ``numberOfRecordsReturned`` equals its records."""
        self.assertEqual(len(self.search), 0)
        self.assertGreater(int(self.search.get("numberOfRecordsReturned")), 0)

    def test_the_note_shows_this_answer_and_not_an_ideal_one(self):
        """A contract which shows the answer a server *should* send is a contract
        nobody can build against; the note shows the one this fixture holds."""
        self.assertEqual(
            document_in(fenced("xml"), 'numberOfRecordsMatched="447773"'),
            shape(self.search))


class ARecord(SimpleTestCase):
    """``md_metadata.xml`` - the four fields the viewer shows are the four the ISO
    mapper declares, so they have to be there to be extracted from."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.root = parse(RECORD)

    def test_it_is_an_iso_metadata_document(self):
        self.assertEqual(self.root.tag, tag(GMD, "MD_Metadata"))

    def test_it_carries_the_fields_the_viewer_shows(self):
        identification = (tag(GMD, "identificationInfo") + "/"
                          + tag(GMD, "MD_DataIdentification"))
        for name, path in (
                ("fileIdentifier", tag(GMD, "fileIdentifier")),
                ("title", identification + "/" + tag(GMD, "citation") + "/"
                 + tag(GMD, "CI_Citation") + "/" + tag(GMD, "title")),
                ("abstract", identification + "/" + tag(GMD, "abstract"))):
            text = self.root.findtext(
                path + "/" + tag(GCO, "CharacterString"))
            self.assertTrue(text and text.strip(), msg=f"{name} is empty")

    def test_it_names_its_hierarchy_level(self):
        """The mapper detects the scope of a record and refuses one that names none,
        so the fixture of a record has to name one."""
        self.assertIsNotNone(self.root.find(
            ".//" + tag(GMD, "hierarchyLevel") + "/" + tag(GMD, "MD_ScopeCode")))

    def test_it_carries_a_bounding_box_the_map_can_draw(self):
        box = self.root.find(".//" + tag(GMD, "EX_GeographicBoundingBox"))
        self.assertIsNotNone(box)

        def bound(name):
            return float(box.findtext(
                tag(GMD, name) + "/" + tag(GCO, "Decimal")))

        self.assertLess(bound("westBoundLongitude"), bound("eastBoundLongitude"))
        self.assertLess(bound("southBoundLatitude"), bound("northBoundLatitude"))


class ThePostRequestDocument(SimpleTestCase):
    """``get_records_post.xml`` - the document the builder has to emit."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.raw = POST_REQUEST.read_text(encoding="utf-8")
        cls.root = parse(POST_REQUEST)
        cls.query = cls.root.find(tag(CSW, "Query"))

    def test_the_operation_carries_the_identity_and_the_paging_as_attributes(self):
        self.assertEqual(self.root.tag, tag(CSW, "GetRecords"))
        self.assertEqual(self.root.attrib, {
            "service": "CSW", "version": "2.0.2", "resultType": "results",
            "outputSchema": GMD, "maxRecords": "25", "startPosition": "1",
            # allowed to be present, never followed: the document is read by its
            # namespaces, which is what the note gives as the rule
            "{http://www.w3.org/2001/XMLSchema-instance}schemaLocation":
                "http://www.opengis.net/cat/csw/2.0.2 "
                "http://schemas.opengis.net/csw/2.0.2/CSW-discovery.xsd"})

    def test_the_element_set_is_an_element_of_the_query_not_an_attribute(self):
        self.assertNotIn("elementSetName", self.root.attrib)
        self.assertEqual(
            self.query.findtext(tag(CSW, "ElementSetName")), "full")

    def test_the_filter_is_a_constraint_of_the_fes_version_this_deployment_parses(self):
        """The deployment parses FES 1.1.0, so a request which names another version
        asks for an answer nothing here can read."""
        constraint = self.query.find(tag(CSW, "Constraint"))
        self.assertEqual(constraint.get("version"), "1.1.0")
        self.assertEqual(
            constraint.find(tag(OGC, "Filter") + "/"
                            + tag(OGC, "PropertyIsEqualTo")).find(
                                tag(OGC, "PropertyName")).text, "type")

    def test_every_prefix_the_request_uses_is_bound_on_the_document(self):
        for prefix, namespace in (("csw", CSW), ("gmd", GMD), ("ogc", OGC)):
            self.assertIn(f'xmlns:{prefix}="{namespace}"', self.raw,
                          msg="a QName with an unbound prefix is not a type name")

    def test_the_note_shows_this_very_document(self):
        self.assertEqual(document_in(fenced("xml"), "<csw:GetRecords "),
                         shape(self.root))


class TheOptionalValueList(SimpleTestCase):
    """``get_domain.xml`` - a catalogue which implements the optional operation."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.root = parse(DOMAIN)
        cls.domain = cls.root.find(tag(CSW, "DomainValues"))

    def test_it_answers_the_values_of_one_property(self):
        self.assertEqual(self.root.tag, tag(CSW, "GetDomainResponse"))
        self.assertEqual(self.domain.get("type"), "csw:Record")
        self.assertEqual(self.domain.findtext(tag(CSW, "PropertyName")), "type")

    def test_the_values_are_plain_characters(self):
        values = [value.text for value in
                  self.domain.find(tag(CSW, "ListOfValues"))]
        self.assertEqual(values, ["dataset", "series", "non-geographic dataset"])

    def test_the_note_shows_this_very_document(self):
        self.assertEqual(document_in(fenced("xml"), "<csw:GetDomainResponse"),
                         shape(self.root))


class ARefusedOptionalOperation(SimpleTestCase):
    """``exception_operation_not_supported.xml`` - the same question refused, which
    the deployment's own catalogue does: a refusal may never be a broken panel."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.root = parse(REFUSAL)
        cls.exception = cls.root.find(tag(OWS, "Exception"))

    def test_it_is_the_ows_common_report_this_deployment_builds(self):
        self.assertEqual(self.root.tag, tag(OWS, "ExceptionReport"))
        self.assertEqual(self.root.get("version"),
                         OWS_COMMON_EXCEPTION_REPORT_VERSION)

    def test_it_names_the_refusal_and_the_operation_it_is_about(self):
        self.assertEqual(self.exception.get("exceptionCode"),
                         "OperationNotSupported")
        self.assertEqual(self.exception.get("locator"), "GetDomain")
        self.assertTrue(self.exception.findtext(tag(OWS, "ExceptionText")).strip())

    def test_the_note_shows_this_very_document(self):
        self.assertEqual(
            document_in(fenced("xml"), "<ows:ExceptionReport"), shape(self.root))


class WhatTheStoredCapabilitiesAdvertise(SimpleTestCase):
    """The binding, the queryables and the URLs are read from the stored document -
    ``capabilities/csw/2.0.2.xml`` is the document they are read out of."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.root = parse(CAPABILITIES)
        cls.operations = {operation.get("name"): operation
                          for operation in cls.root.iter(tag(OWS, "Operation"))}

    def test_it_is_a_supported_capabilities_document(self):
        self.assertEqual(self.root.tag, tag(CSW, "Capabilities"))
        self.assertEqual(self.root.get("version"), "2.0.2")

    def _methods(self, operation_name):
        http = self.operations[operation_name].find(
            tag(OWS, "DCP") + "/" + tag(OWS, "HTTP"))
        methods = {}
        for child in http:
            methods.setdefault(child.tag.rsplit("}", 1)[-1], []).append(
                child.get("{http://www.w3.org/1999/xlink}href"))
        return methods

    def test_the_discovery_operations_advertise_both_bindings(self):
        for operation_name in ("GetRecords", "GetRecordById", "GetDomain"):
            with self.subTest(operation=operation_name):
                methods = self._methods(operation_name)
                self.assertEqual(sorted(methods), ["Get", "Post"])
                for hrefs in methods.values():
                    for href in hrefs:
                        self.assertTrue(href.startswith(("http://", "https://")),
                                        msg="an operation URL must be a URL")

    def test_an_operation_may_advertise_only_one_binding(self):
        """Which binding is used is decided from the document, so the document has
        to be able to say "only one" - GetRepositoryItem does."""
        self.assertEqual(sorted(self._methods("GetRepositoryItem")), ["Get"])

    def test_queryables_are_spelled_differently_by_everyone(self):
        """The reason the read of them has to be tolerant: this catalogue names three
        of them as constraints of GetRecords rather than as a parameter, and the
        fourth one not even there but on OperationsMetadata."""
        names = {constraint.get("name")
                 for constraint in self.operations["GetRecords"].iter(
                     tag(OWS, "Constraint"))}
        self.assertEqual({"SupportedISOQueryables", "SupportedDublinCoreQueryables",
                          "AdditionalQueryables"}, names)
        self.assertEqual({"XPathQueryables": ["allowed"],
                          "PostEncoding": ["XML", "SOAP"],
                          "MaxRecordDefault": ["1000"]},
                         {constraint.get("name"): [value.text for value
                                                   in constraint.iter(tag(OWS, "Value"))]
                          for constraint in self.root.find(
                              tag(OWS, "OperationsMetadata"))
                          .findall(tag(OWS, "Constraint"))})

    def test_the_advertised_page_size_is_out_of_reach_of_the_existing_read(self):
        """``advertised_max_records`` reads only the constraints of the GetRecords
        operation, and this catalogue names ``MaxRecordDefault`` one level above it -
        so the probe, not the stored document, is the authority for a page size (#694)."""
        self.assertEqual([], [constraint.get("name")
                              for constraint in self.operations["GetRecords"].iter(
                                  tag(OWS, "Constraint"))
                              if re.fullmatch(r"(\w+:)?maxrecords",
                                              constraint.get("name") or "",
                                              re.IGNORECASE)])

    def test_the_parameters_the_note_sends_are_advertised(self):
        """The note sends ``FILTER``/``CQL_TEXT`` and one of three element sets; a
        catalogue refuses what it does not advertise, so the advertisement is checked."""
        advertised = {}
        for parameter in self.operations["GetRecords"].iter(tag(OWS, "Parameter")):
            advertised[parameter.get("name")] = {
                value.text for value in parameter.iter(tag(OWS, "Value"))}
        self.assertEqual({"CQL_TEXT", "FILTER"}, set(advertised["CONSTRAINTLANGUAGE"]))
        self.assertEqual({"brief", "summary", "full"}, set(advertised["ElementSetName"]))

    def test_what_get_domain_answers_is_advertised_and_not_any_property(self):
        """The values of ``ParameterName`` are the only answer this operation promises,
        and this catalogue promises request parameters - no record property."""
        values = [value.text for parameter
                  in self.operations["GetDomain"].iter(tag(OWS, "Parameter"))
                  if parameter.get("name") == "ParameterName"
                  for value in parameter.iter(tag(OWS, "Value"))]
        self.assertTrue(values)
        for value in values:
            operation, _, parameter_name = value.partition(".")
            self.assertIn(operation, self.operations,
                          msg=f"{value!r} is a request parameter of a known operation")
            self.assertTrue(parameter_name, msg=f"{value!r} names a parameter")


class HowTheClientAlreadyReadsTheAdvertisement(SimpleTestCase):
    """The note tells a builder to follow the tolerant of the two existing reads of
    the capabilities. That advice is only true if the two really differ the way the
    note says, which is checked here against the source of the client."""

    @classmethod
    def setUpClass(cls):
        # read before Django's class level setup: a skip raised after it would
        # leave that setup behind, since unittest never tears down a skipped class
        source = host_file(CLIENT_PY, "how the client reads an advertisement "
                                      "is in this source")
        super().setUpClass()
        cls.source = source

    def test_the_max_records_read_ignores_how_the_document_prefixes_it(self):
        """``advertised_max_records`` matches local names, so the same read works for
        every spelling of the ``ows`` prefix."""
        self.assertIn("[local-name()='OperationsMetadata']", self.source)
        self.assertIn("[local-name()='Constraint']", self.source)
        self.assertIn(r're.compile(r"^(\w+:)?maxrecords$", re.IGNORECASE)',
                      self.source)

    def test_the_constraint_read_depends_on_the_prefixes_of_the_document(self):
        """The other read spells the prefix into the expression and resolves it
        through the document's own map - the difference the note points at."""
        self.assertRegex(
            self.source,
            r"\"\./ows:OperationsMetadata/ows:Operation\[@name='GetRecords'\]"
            r"/ows:Constraint/ows:Value\",\s*\n\s*namespaces=self\._capabilities_etree\.nsmap")

    def test_the_note_names_both_of_them(self):
        note = the_note()
        for method in ("advertised_max_records()", "get_records_constraints",
                       "queryable_type_name()"):
            with self.subTest(read=method):
                self.assertIn(f"`{method}`", note)


class WhatOwnServerAdvertises(SimpleTestCase):
    """The note contrasts a third party catalogue with the ``/csw`` of this
    deployment, so both documents have to say what the note reads out of them."""

    ADVERTISED_ISO_QUERYABLES = {"Abstract", "Title", "ResourceIdentifier",
                                 "Type", "Modified"}

    @classmethod
    def setUpClass(cls):
        # parsed before Django's class level setup, which a skip raised after it
        # would leave behind: unittest never tears down a skipped class
        root = host_document(SERVER_CAPABILITIES,
                             "what this deployment's /csw advertises stands in "
                             "this document")
        super().setUpClass()
        cls.root = root

    def constraints(self, operation_name):
        operations = {operation.get("name"): operation
                      for operation in self.root.iter(tag(OWS, "Operation"))}
        return {constraint.get("name"): [value.text for value
                                         in constraint.iter(tag(OWS, "Value"))]
                for constraint in operations[operation_name].iter(tag(OWS, "Constraint"))}

    def test_the_advertised_iso_queryables_are_the_five_the_note_names(self):
        advertised = self.constraints("GetRecords")
        self.assertEqual(["SupportedISOQueryables"],
                         [name for name in advertised if name.endswith("Queryables")])
        self.assertEqual(["XML"], advertised["PostEncoding"])
        self.assertEqual(sorted(self.ADVERTISED_ISO_QUERYABLES),
                         sorted(advertised["SupportedISOQueryables"]))

    def test_the_note_names_each_of_them(self):
        note = the_note()
        for name in self.ADVERTISED_ISO_QUERYABLES:
            with self.subTest(queryable=name):
                self.assertIn(f"`{name}`", note)

    def test_what_the_server_accepts_is_wider_than_what_it_advertises(self):
        """``FIELD_MAP`` answers spellings no capabilities document names, which is the
        reason the send is checked against the advertisement and not against the map."""
        source = host_file(SERVER_QUERYABLES, "what the server accepts is in "
                                              "this module")
        accepted = set(re.findall(r'^\s+"([^"]+)":', source, re.MULTILINE))
        self.assertTrue({"dc:title", "dc:abstract", "ows:BoundingBox", "dc:modified",
                         "dc:type", "AnyText"} <= accepted)
        self.assertFalse({"dc:title", "AnyText"} & self.ADVERTISED_ISO_QUERYABLES)
