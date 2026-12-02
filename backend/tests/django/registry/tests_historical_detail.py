"""The detail route of the changelog answers the row the list answers (#1809).

The list attaches the previous audit row per page, so ``delta`` was answered
there; ``retrieve`` serialized the object without it and the fallback of the
serializer raised a ``TypeError`` - every detail route of every model trailing
``HistoricalViewSetMixin`` answered 500 with the html error page, for the
administrator as for the plain reader, while its list answered 200. The
detail is public api - the changelog screens read the list today, but the
route is routed to be read from - so the one row asked directly must answer
what the same row asks in the collection.
"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from registry.models.service import WebMapService
from rest_framework.test import APIClient

JSONAPI_ACCEPT = "application/vnd.api+json"

#: the two audit rows of WMS1 in ``test_wms.json``: the creation and one
#: change of title and abstract
CREATION = "639cb553-8c30-4e72-a38d-10351ce81cf1"
CHANGE = "40d6bddd-6e8b-4487-b3ed-ee2a4ac5dee2"

#: what the change row changed against its predecessor, named by the field
#: and sorted as the serializer sorts it
CHANGED = [
    {"field": "abstract", "old": "wms1 abstract", "new": "wms1 abstract hihi"},
    {"field": "title", "old": "WMS1", "new": "WMS1 huhu"},
]


class HistoricalDetailTests(TestCase):
    fixtures = ["test_users.json", "test_keywords.json", "test_wms.json"]

    def setUp(self):
        self.client = APIClient()
        # guardian maps an anonymous request to the user named AnonymousUser;
        # a TransactionTestCase run earlier in the process flushed the row
        # post_migrate created (see tests/AGENTS.md)
        get_user_model().objects.get_or_create(username="AnonymousUser")

    def listed(self):
        response = self.client.get(
            "/api/registry/historical-wms", HTTP_ACCEPT=JSONAPI_ACCEPT)
        self.assertEqual(response.status_code, 200, response.content)
        return {row["id"]: row["attributes"]
                for row in response.json()["data"]}

    def test_the_detail_of_an_audit_row_answers_its_delta(self):
        """The row read directly carries the delta the list carries.

        Before the fix this answered 500 with the html error page: the
        serializer's fallback called the ``Logger`` class as if it were an
        instance, and the detail route was the only consumer which reached
        that fallback. The first row of the trail - no predecessor at all -
        is asked too, since "no delta" and "fallback taken" must not be
        told apart by the answer.
        """
        listed = self.listed()
        # the list answers every audit row of every service - including the
        # rows which loading the fixture itself wrote for the live services,
        # since simple-history audits every save. What both routes are held
        # against here are the two rows of WMS1 which the fixture names.
        self.assertIn(CREATION, listed)
        self.assertIn(CHANGE, listed)

        for history_id, delta in ((CREATION, None), (CHANGE, CHANGED)):
            with self.subTest(history_id=history_id):
                response = self.client.get(
                    f"/api/registry/historical-wms/{history_id}",
                    HTTP_ACCEPT=JSONAPI_ACCEPT)
                self.assertEqual(response.status_code, 200, response.content)
                answered = response.json()["data"]["attributes"]
                self.assertEqual(answered["delta"], delta)
                self.assertEqual(answered, listed[history_id])

    def test_a_reader_gets_the_same_detail_answer(self):
        """The gate keeps reads open for a caller who may see the row.

        The changelog is read under the facade of the API; a plain reader
        of the service reads its past too, and the answer is the same one
        the anonymous list and detail give.
        """
        reader = get_user_model().objects.get(username="User1")
        self.client.force_authenticate(user=reader)
        response = self.client.get(
            f"/api/registry/historical-wms/{CHANGE}",
            HTTP_ACCEPT=JSONAPI_ACCEPT)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["data"]["attributes"]["delta"], CHANGED)

    def test_the_detail_route_is_not_writable(self):
        """Reading the fix must not have reopened the write it never had.

        #1449 took ``patch`` off the endpoint; the detail route answers the
        read now, but the verb is still absent - and the row of the fixture
        still reads what the fixture wrote.
        """
        self.client.force_authenticate(
            user=get_user_model().objects.create_superuser(
                "detail-admin", password="not-a-secret-pw1"))
        response = self.client.patch(
            f"/api/registry/historical-wms/{CHANGE}",
            data={"data": {"type": "HistoricalWebMapService",
                           "attributes": {"title": "tampered"}}},
            format="vnd.api+json", HTTP_ACCEPT=JSONAPI_ACCEPT)
        self.assertEqual(response.status_code, 405, response.content)
        self.assertNotEqual(
            WebMapService.change_log.get(pk=CHANGE).title, "tampered")
