"""A ``null`` relationship member answers 400 and not 500 (#1864).

``POST`` and ``PATCH`` bodies whose ``relationships`` member carries a non-object
value - ``{"relationships": {"service": null}}`` - were answered with an HTML 500
by every JSON:API endpoint. The parser of the pinned dependency reads each member
of the ``relationships`` object with ``field_data.get("data")``, so
``None.get("data")`` raised ``AttributeError`` while the body was still being
parsed; DRF wraps that into ``WrappedAttributeError`` and re-raises it unhandled.

That moment is before any serializer validation runs, and that is the asymmetry
the issue reports: every neighbouring malformed shape of the same document is
answered with a proper 400 JSON:API error, only this one escaped validation
entirely and logged a traceback per request.

The boundaries pinned here:

* a relationship member which is not an object is client input error and answers
  a JSON:API error object - 400, never the HTML server error page, and nothing
  written;
* the spec-valid empty to-one relationship ``{"service": {"data": null}}`` stays
  a document the parser passes and is answered by the *serializer*, which the
  relationship pointer of its error row proves.

The endpoints are the monitoring settings of two kinds of service: both expose a
required to-one relationship, both answer writes for administrators, and the
crash lived in the shared parser rather than in either view - so two resource
types is what pins "every JSON:API endpoint".
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from registry.models.monitoring import (CatalogueServiceMonitoringSetting,
                                        WebMapServiceMonitoringSetting)
from registry.views.monitoring import (
    CatalogueServiceMonitoringSettingViewSet,
    WebMapServiceMonitoringSettingViewSet)
from rest_framework.settings import api_settings
from rest_framework.test import APIClient

from extras.parsers import JSONParser

JSONAPI = "application/vnd.api+json"

CSW = "CatalogueServiceMonitoringSetting"
WMS = "WebMapServiceMonitoringSetting"
CSW_SERVICE = "9cc4889d-0cd4-4c3b-8975-58de6d30db41"

#: a crontab the serializer accepts, so an answer is about the relationship alone
CRONTAB = "*/6 * * * *"
#: a crontab the serializer refuses - the malformed neighbour of the issue table
BROKEN_CRONTAB = "1:00:00"

#: the pointer a serializer error of the required ``service`` relationship answers
SERVICE_POINTER = "/data/relationships/service"


def document(resource_type, relationships=None, crontab=CRONTAB, id=None):
    """A write document for one monitoring setting

    ``relationships=None`` leaves the member out, which is what makes the
    serializer - and not the parser - the one answering the document.
    """
    data = {"type": resource_type, "attributes": {"scheduleInterval": crontab}}
    if relationships is not None:
        data["relationships"] = relationships
    if id is not None:
        data["id"] = id
    return {"data": data}


class NullRelationshipMemberTest(TestCase):
    """What the monitoring settings answer a malformed ``relationships`` member.

    The administrator is the client these endpoints answer writes for: a viewer
    is refused by the permission check *before* the body is read, which is the
    other half of why only privileged callers could ever reach the crash.
    """

    fixtures = ["test_users.json", "test_keywords.json", "test_crs.json",
                "test_wms.json", "test_csw.json"]

    def setUp(self):
        self.client = APIClient()
        # the administrator is the client these endpoints answer writes for
        self.admin = get_user_model().objects.create_superuser(
            username="parser-probe", password="not-a-secret-pw1")
        get_user_model().objects.get_or_create(username="AnonymousUser")
        self.login(self.admin)

    def login(self, user):
        """Ask as ``user``; ``None`` asks anonymously

        The accept header goes on *after* the authentication:
        ``APIClient.credentials()`` replaces its header dict and
        ``force_authenticate(None)`` logs the client out, which clears that dict
        with it. Asked the other way round the request negotiates the browsable
        api and is answered with its HTML page.
        """
        self.client.force_authenticate(user)
        self.client.credentials(HTTP_ACCEPT=JSONAPI)

    def settings_url(self, resource_type, **kwargs):
        route = "registry:%smonitoringsetting" % (
            "catalogueservice" if resource_type == CSW else "webmapservice")
        return reverse("%s-%s" % (route, "detail" if kwargs else "list"),
                       kwargs=kwargs or None)

    def post(self, resource_type, relationships, crontab=CRONTAB):
        return self.client.post(
            self.settings_url(resource_type),
            data=document(resource_type, relationships, crontab),
            format="vnd.api+json")

    def valid_service(self):
        return {"service": {"data": {"id": CSW_SERVICE,
                                     "type": "CatalogueService"}}}

    def assert_refused_as_client_error(self, response, detail_contains=None):
        """400 with a JSON:API error object - not the HTML server error page

        The ``parse_error`` code is the parser's own: DRF answers a
        ``ParseError`` with it, which tells this refusal apart from a 400 of the
        serializer (see the rows which assert the opposite code).
        """
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(JSONAPI, response["Content-Type"])
        body = response.json()
        self.assertTrue(body.get("errors"), body)
        self.assertEqual(body["errors"][0]["code"], "parse_error", body)
        if detail_contains:
            self.assertIn(detail_contains, body["errors"][0]["detail"], body)
        return body

    def test_the_configured_parser_reaches_the_endpoints(self):
        """The mitigation is what an endpoint asks, not only a settings key.

        DRF binds ``APIView.parser_classes`` from ``DEFAULT_PARSER_CLASSES`` while
        the view class is imported, so the class attribute of the viewset is the
        resolved answer of a real request; without the setting the tests below are
        red and only they.
        """
        self.assertIs(api_settings.DEFAULT_PARSER_CLASSES[0], JSONParser)
        self.assertIs(CatalogueServiceMonitoringSettingViewSet.parser_classes[0],
                      JSONParser)
        self.assertIs(WebMapServiceMonitoringSettingViewSet.parser_classes[0],
                      JSONParser)

    def test_a_null_relationship_member_is_a_400_on_both_endpoints(self):
        """The reproduction of the issue, on two kinds of service"""
        for resource_type in (CSW, WMS):
            with self.subTest(resource_type=resource_type):
                self.assert_refused_as_client_error(
                    self.post(resource_type, {"service": None}),
                    detail_contains="Relationship Object")

    def test_a_null_member_of_a_name_the_serializer_does_not_know_is_a_400(self):
        """The parser never sees the serializer, so no field name is special"""
        self.assert_refused_as_client_error(
            self.post(CSW, {"somethingElse": None}),
            detail_contains="somethingElse")

    def test_a_member_which_is_not_an_object_is_a_400_whatever_it_is(self):
        """null, a list, a string and a number are all outside the specification"""
        for member in (None, [], ["x"], "service", 1, True):
            with self.subTest(member=member):
                self.assert_refused_as_client_error(
                    self.post(WMS, {"service": member}))

    def test_a_relationships_member_which_is_not_an_object_is_a_400(self):
        """the container itself, which the dependency never checks either"""
        for relationships in ("service", ["service"], 1):
            with self.subTest(relationships=relationships):
                self.assert_refused_as_client_error(
                    self.post(WMS, relationships))

    def test_a_null_relationship_member_of_a_patch_is_a_400(self):
        """PATCH travels the same ``parse_data`` path as POST"""
        created = self.post(CSW, self.valid_service())
        self.assertEqual(created.status_code, 201, created.content)
        pk = created.json()["data"]["id"]

        response = self.client.patch(
            self.settings_url(CSW, pk=pk),
            data=document(CSW, {"service": None}, id=pk),
            format="vnd.api+json")

        self.assert_refused_as_client_error(
            response, detail_contains="Relationship Object")
        # the refused write left the setting alone
        self.assertEqual(
            self.client.get(self.settings_url(CSW, pk=pk)).status_code, 200)

    def test_a_valid_document_is_still_answered_as_before(self):
        """the guard refuses, it does not narrow what was accepted"""
        response = self.post(CSW, self.valid_service())

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(
            response.json()["data"]["attributes"]["scheduleInterval"], CRONTAB)

    def test_the_spec_valid_empty_to_one_reaches_the_serializer(self):
        """``{"data": null}`` is a relationship object and stays a validation case

        The two kinds of 400 are told apart by their own evidence: a refusal of
        the *parser* carries no pointer, a refusal of the *serializer* names the
        relationship it rejected. The pointer below is therefore the proof that
        the document reached validation, which the issue asks to keep.
        """
        response = self.post(CSW, {"service": {"data": None}})

        self.assertEqual(response.status_code, 400, response.content)
        error = response.json()["errors"][0]
        self.assertNotEqual(error["code"], "parse_error")
        self.assertEqual(error["source"]["pointer"], SERVICE_POINTER)

    def test_the_neighbouring_malformed_shapes_still_answer_400(self):
        """the shapes which were already right before the fix, and stay right"""
        cases = [
            # no primary data (parser)
            ({"not_data": {}}, "primary data"),
            # primary data which is not an object (parser)
            ({"data": "no resource identifier"}, "Resource Identifier Object"),
            # the required relationship is missing (serializer)
            (document(CSW), "required"),
            # a broken schedule alone (serializer)
            (document(CSW, None, BROKEN_CRONTAB), "crontab"),
            # a broken schedule with a valid relationship (serializer)
            (document(CSW, self.valid_service(), BROKEN_CRONTAB), "crontab"),
        ]
        for body, expected in cases:
            with self.subTest(body=body):
                response = self.client.post(
                    self.settings_url(CSW), data=body, format="vnd.api+json")
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn(JSONAPI, response["Content-Type"])
                self.assertIn(expected, str(response.json()["errors"]),
                              response.content)

    def test_a_caller_without_the_write_grant_never_reaches_the_parser(self):
        """the permission check answers before the body is read, as before

        This is the scope of the issue: whoever may not write is refused by the
        permission and never learns anything about the document's shape.
        """
        self.login(None)

        response = self.post(CSW, {"service": None})

        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn(JSONAPI, response["Content-Type"])
        self.assertEqual(response.json()["errors"][0]["code"], "not_authenticated")

    def test_the_refused_documents_write_nothing(self):
        """the crash wrote nothing because it happened during parsing - and so
        does the refusal, which is the contract the issue states of the 500s"""
        self.post(CSW, {"service": None}, BROKEN_CRONTAB)
        self.post(WMS, {"service": None})

        self.assertEqual(CatalogueServiceMonitoringSetting.objects.count(), 0)
        self.assertEqual(WebMapServiceMonitoringSetting.objects.count(), 0)
