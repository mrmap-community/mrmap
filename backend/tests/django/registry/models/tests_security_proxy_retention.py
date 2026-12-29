"""The bounded retention of the security proxy's logged exchanges (#1506).

Two promises decide one logged exchange: the raw payload TTL, under which the
body purge takes the file back while the row stays with its expired stamp, and
the row age, under which the retention policies of the registry may take the
row out. The guards of the three selections — analysis, response, request —
keep the shorter promise true whatever an operator sets the longer one to, and
keep the ``PROTECT`` edges of the chain honoured per policy: a child always
leaves before its parent, whatever subset of the six entries an operator
enables. These tests pin exactly those boundaries; the arithmetic of the
selection itself belongs to :mod:`system.retention_selection`.
"""
import tempfile
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from django_celery_beat.models import CrontabSchedule, PeriodicTask
from registry.apps import PROXY_LOG_BODY_PURGE_TASK_NAME
from registry.models.security import (
    WebFeatureServiceAnalyzedResponseLog, WebFeatureServiceHttpRequestLog,
    WebFeatureServiceHttpResponseLog, WebMapServiceAnalyzedResponseLog,
    WebMapServiceHttpRequestLog, WebMapServiceHttpResponseLog)
from registry.models.service import WebFeatureService, WebMapService
from registry.tasks.security import delete_expired_proxy_log_bodies
from system.models import PendingMediaDeletion
from system.retention_policies import RETENTION_POLICIES, get_policy

WMS_PK = "cd16cc1f-3abb-4625-bb96-fbe80dbe23e3"
WFS_PK = "9cc4889d-0cd4-4c3b-8975-58de6d30db41"

#: every row a selection test ages past the trigger; the guards, not the
#: age, are what these tests decide against
ANY_OLD = timedelta(days=100)
#: the age bound a selection test hands to ``for_retention``: rows written
#: more than a minute ago are age-eligible, so a row stays back only when a
#: guard holds it
AGE_SECONDS = 60


def _held_count(selection, fragment):
    """Rows one named guard held back, found by the fragment of its reason."""
    return sum(count for reason, count in selection.protected.items()
               if fragment in reason)


class LoggedExchangeMixin:
    """Creating logged exchanges the way the proxy's models store them."""

    fixtures = ["test_users.json", "test_keywords.json", "test_wms.json",
                "test_wfs.json"]

    def setUp(self):
        media_root = tempfile.TemporaryDirectory(prefix="mrmap-proxy-retention-")
        self.addCleanup(media_root.cleanup)
        override = self.settings(MEDIA_ROOT=media_root.name)
        override.enable()
        self.addCleanup(override.disable)
        self.user = get_user_model().objects.get(username="User1")
        self.wms = WebMapService.objects.get(pk=WMS_PK)
        self.wfs = WebFeatureService.objects.get(pk=WFS_PK)

    def logged_exchange(self, *, wms=True, age=ANY_OLD, body=None,
                        content=None, analyzed=False, response=True,
                        request_hold=False, response_hold=False):
        """One logged exchange of the proxy, written ``age`` ago.

        Returns the tuple of the rows which exist: the request, the response
        and the analyzed row, any of them ``None`` when the switches left it
        out — which is exactly the state a drained chain is in while a policy
        is deciding.
        """
        request_cls = (WebMapServiceHttpRequestLog if wms
                       else WebFeatureServiceHttpRequestLog)
        response_cls = (WebMapServiceHttpResponseLog if wms
                        else WebFeatureServiceHttpResponseLog)
        analyzed_cls = (WebMapServiceAnalyzedResponseLog if wms
                        else WebFeatureServiceAnalyzedResponseLog)
        when = timezone.now() - age
        request = request_cls.objects.create(
            timestamp=when,
            elapsed=timedelta(seconds=1),
            method="GET",
            url="http://testserver/mrmap-proxy/service",
            headers={},
            service=self.wms if wms else self.wfs,
            user=self.user,
            retention_hold=request_hold,
        )
        if body is not None:
            request.body.save("request.xml", ContentFile(body))
        logged_response = None
        if response:
            logged_response = response_cls(
                status_code=200,
                reason="OK",
                elapsed=timedelta(seconds=1),
                headers={},
                url="http://mapserver.example.org/service",
                request=request,
                retention_hold=response_hold,
            )
            if content is None:
                logged_response.save()
            else:
                logged_response.content.save(
                    "response.bin", ContentFile(content))
        analyzed_row = None
        if analyzed and logged_response is not None:
            analyzed_row = analyzed_cls.objects.create(
                response=logged_response,
                entity_count=1.25,
                entity_total_count=2.5,
            )
        return request, logged_response, analyzed_row


class RequestSelectionTests(LoggedExchangeMixin, TestCase):
    """What the request policy may take and what its guards refuse it."""

    def select(self, *, cls=WebMapServiceHttpRequestLog, **exchange):
        self.logged_exchange(**exchange)
        return cls.for_retention(cutoff=timezone.now(),
                                 age_seconds=AGE_SECONDS)

    def test_a_closed_request_without_a_body_is_eligible(self):
        # the chain above it is drained, its body is gone: nothing but age
        # stands between this row and the policy
        selection = self.select(response=False)
        self.assertEqual(len(selection.eligible), 1)
        self.assertEqual(selection.protected_total, 0)

    def test_a_request_is_held_while_its_response_stands(self):
        # the PROTECT of #1506's deletion order, enforced per policy: this
        # entry alone never deletes against a response which still stands
        selection = self.select()
        self.assertEqual(selection.eligible, ())
        self.assertEqual(_held_count(selection, "response still stands"), 1)

    def test_a_body_within_its_raw_ttl_holds_the_row(self):
        # three days old, under the seven day promise of the raw TTL: the
        # row policy would take the file with the row through the ledger
        selection = self.select(age=timedelta(days=3), body=b"<x/>",
                                response=False)
        self.assertEqual(selection.eligible, ())
        self.assertEqual(_held_count(selection, "raw body still stands"), 1)

    def test_a_body_past_its_raw_ttl_does_not_hold_the_row(self):
        # ten days old: the purge owes this file and the row must not stand
        # forever because the sweep has not run yet
        selection = self.select(age=timedelta(days=10), body=b"<x/>",
                                response=False)
        self.assertEqual(len(selection.eligible), 1)

    def test_an_audit_held_request_is_named_by_no_selection(self):
        selection = self.select(request_hold=True)
        self.assertEqual(selection.eligible, ())
        self.assertEqual(_held_count(selection, "audit hold"), 1)

    def test_eligible_ids_come_back_oldest_first_and_bounded(self):
        pks = []
        for age in (timedelta(days=103), timedelta(days=102),
                    timedelta(days=101)):
            request, _response, _analysis = self.logged_exchange(
                age=age, response=False)
            pks.append(request.pk)
        selection = WebMapServiceHttpRequestLog.for_retention(
            cutoff=timezone.now(), age_seconds=AGE_SECONDS, limit=2)
        # the two oldest of the three, oldest first
        self.assertEqual(list(selection.eligible), pks[:2])

    def test_the_selection_never_names_a_held_row_even_beyond_the_limit(self):
        held, _response, _analysis = self.logged_exchange(request_hold=True)
        self.logged_exchange(response=False)
        selection = WebMapServiceHttpRequestLog.for_retention(
            cutoff=timezone.now(), age_seconds=AGE_SECONDS)
        self.assertNotIn(held.pk, selection.eligible)
        self.assertEqual(len(selection.eligible), 1)


class ResponseSelectionTests(LoggedExchangeMixin, TestCase):
    """What the response policy may take and what its guards refuse it."""

    def select(self, *, cls=WebMapServiceHttpResponseLog, **exchange):
        self.logged_exchange(**exchange)
        return cls.for_retention(cutoff=timezone.now(),
                                 age_seconds=AGE_SECONDS)

    def test_a_response_is_held_while_its_analysis_stands(self):
        # the child of the PROTECT leaves first — and the analysis policy
        # says YES to that very row at the same moment
        selection = self.select(analyzed=True)
        self.assertEqual(selection.eligible, ())
        self.assertEqual(_held_count(selection, "analysis still stands"), 1)
        analysis_selection = WebMapServiceAnalyzedResponseLog.for_retention(
            cutoff=timezone.now(), age_seconds=AGE_SECONDS)
        self.assertEqual(len(analysis_selection.eligible), 1)

    def test_a_response_inside_the_analysis_window_is_live_work(self):
        # ten minutes: async_analyze_log may still be on its way
        # (SECURITY_PROXY_ANALYSIS_HOLD_SECONDS defaults to an hour)
        selection = self.select(age=timedelta(minutes=10))
        self.assertEqual(selection.eligible, ())
        self.assertEqual(_held_count(selection, "waited an analysis for"), 1)

    def test_a_response_whose_window_passed_left_no_analysis_is_eligible(self):
        # legitimately unanalysed — a non-image, a service type with nothing
        # to count — it must not stand forever just because it was never
        # waited a row for
        selection = self.select()
        self.assertEqual(len(selection.eligible), 1)

    def test_a_content_within_its_raw_ttl_holds_the_row(self):
        selection = self.select(age=timedelta(days=3), content=b"pixels",
                                analyzed=False)
        self.assertEqual(selection.eligible, ())
        self.assertEqual(_held_count(selection, "raw content still stands"), 1)

    def test_a_content_past_its_raw_ttl_does_not_hold_the_row(self):
        selection = self.select(age=timedelta(days=10), content=b"pixels")
        self.assertEqual(len(selection.eligible), 1)

    def test_a_response_under_an_audit_hold_is_named_by_no_selection(self):
        selection = self.select(response_hold=True)
        self.assertEqual(selection.eligible, ())
        self.assertEqual(_held_count(selection, "audit hold"), 1)

    def test_a_response_of_a_held_request_is_part_of_the_held_exchange(self):
        # the request is the provenance anchor: holding it holds the answer
        selection = self.select(request_hold=True)
        self.assertEqual(selection.eligible, ())
        self.assertEqual(
            _held_count(selection, "request is under an audit hold"), 1)


class AnalysisSelectionTests(LoggedExchangeMixin, TestCase):
    """The leaf of the chain: only the audit holds of its exchange hold it."""

    def select(self, *, cls=WebMapServiceAnalyzedResponseLog, **exchange):
        self.logged_exchange(**exchange)
        return cls.for_retention(cutoff=timezone.now(),
                                 age_seconds=AGE_SECONDS)

    def test_an_analysis_leaves_even_while_its_parents_stand(self):
        # nothing references the leaf, so no PROTECT can be violated from
        # below — which is why the registry fires this family first
        selection = self.select(analyzed=True)
        self.assertEqual(len(selection.eligible), 1)

    def test_an_analysis_of_a_held_response_leaves_with_the_evidence(self):
        selection = self.select(analyzed=True, response_hold=True)
        self.assertEqual(selection.eligible, ())
        self.assertEqual(_held_count(selection, "response under an audit hold"),
                         1)

    def test_an_analysis_of_a_held_request_leaves_with_the_evidence(self):
        selection = self.select(analyzed=True, request_hold=True)
        self.assertEqual(selection.eligible, ())
        self.assertEqual(_held_count(selection, "request under an audit hold"),
                         1)

    def test_both_service_types_select_through_their_own_tables(self):
        self.logged_exchange(wms=True, analyzed=True)
        self.logged_exchange(wms=False, analyzed=True)
        for cls in (WebMapServiceAnalyzedResponseLog,
                    WebFeatureServiceAnalyzedResponseLog):
            with self.subTest(model=cls.__name__):
                selection = cls.for_retention(
                    cutoff=timezone.now(), age_seconds=AGE_SECONDS)
                self.assertEqual(len(selection.eligible), 1)


class BodyPurgeTests(LoggedExchangeMixin, TestCase):
    """The raw payload TTL: the file goes, the row stays, the stamp says so."""

    def test_the_purge_takes_an_expired_body_and_stamps_the_row(self):
        request, _response, _analysis = self.logged_exchange(body=b"<x/>")
        stored_name = request.body.name
        self.assertTrue(default_storage.exists(stored_name))

        purged = WebMapServiceHttpRequestLog.purge_expired_bodies()

        self.assertEqual(purged, 1)
        request.refresh_from_db()
        self.assertFalse(request.body)
        self.assertTrue(request.body_expired)
        self.assertIsNotNone(request.body_expired_at)
        self.assertFalse(default_storage.exists(stored_name))
        # the ledger settled every intent it was handed
        self.assertEqual(
            PendingMediaDeletion.objects.filter(
                state=PendingMediaDeletion.PENDING).count(), 0)

    def test_the_purge_takes_an_expired_content_of_the_response_model(self):
        _request, logged_response, _analysis = self.logged_exchange(
            content=b"pixels")
        stored_name = logged_response.content.name

        purged = WebMapServiceHttpResponseLog.purge_expired_bodies()

        self.assertEqual(purged, 1)
        logged_response.refresh_from_db()
        self.assertFalse(logged_response.content)
        self.assertTrue(logged_response.content_expired)
        self.assertIsNotNone(logged_response.content_expired_at)
        self.assertFalse(default_storage.exists(stored_name))

    def test_the_purge_leaves_the_content_of_a_held_request(self):
        # the hold of the request holds the whole exchange: the purge holds
        # exactly what the selection of the same row holds
        _request, logged_response, _analysis = self.logged_exchange(
            content=b"pixels", request_hold=True)
        stored_name = logged_response.content.name

        self.assertEqual(
            WebMapServiceHttpResponseLog.purge_expired_bodies(), 0)

        logged_response.refresh_from_db()
        self.assertFalse(logged_response.content_expired)
        self.assertTrue(default_storage.exists(stored_name))

    def test_the_purge_leaves_a_body_inside_its_ttl(self):
        request, _response, _analysis = self.logged_exchange(
            age=timedelta(days=3), body=b"<x/>")
        stored_name = request.body.name

        self.assertEqual(WebMapServiceHttpRequestLog.purge_expired_bodies(), 0)

        request.refresh_from_db()
        self.assertTrue(request.body)
        self.assertFalse(request.body_expired)
        self.assertTrue(default_storage.exists(stored_name))

    def test_the_purge_leaves_the_body_of_held_evidence(self):
        # the hold says the operator wants the evidence, not only the row
        request, _response, _analysis = self.logged_exchange(
            body=b"<x/>", request_hold=True)
        stored_name = request.body.name

        self.assertEqual(WebMapServiceHttpRequestLog.purge_expired_bodies(), 0)

        request.refresh_from_db()
        self.assertTrue(request.body)
        self.assertTrue(default_storage.exists(stored_name))

    def test_a_purged_row_is_never_asked_again_and_its_stamp_survives(self):
        request, _response, _analysis = self.logged_exchange(body=b"<x/>")
        WebMapServiceHttpRequestLog.purge_expired_bodies()
        request.refresh_from_db()
        stamp = request.body_expired_at

        self.assertEqual(WebMapServiceHttpRequestLog.purge_expired_bodies(), 0)

        request.refresh_from_db()
        self.assertEqual(request.body_expired_at, stamp)

    def test_the_purge_spares_a_name_a_younger_row_still_names(self):
        # the race #1501 names, read from the other side: the ledger's
        # revalidation is what keeps a shared name from being taken out from
        # under the row which still names it
        old, _response, _analysis = self.logged_exchange(body=b"<shared/>")
        young, _response, _analysis = self.logged_exchange(
            age=timedelta(days=3), body=b"<shared/>")
        shared_name = old.body.name
        WebMapServiceHttpRequestLog.objects.filter(
            pk=young.pk).update(body=shared_name)

        self.assertEqual(WebMapServiceHttpRequestLog.purge_expired_bodies(), 1)

        # the expired row lost its reference, the file survived its intent
        old.refresh_from_db()
        self.assertFalse(old.body)
        young.refresh_from_db()
        self.assertEqual(young.body.name, shared_name)
        self.assertTrue(default_storage.exists(shared_name))

    def test_a_row_whose_body_was_taken_still_deletes_without_the_file(self):
        # the executor of #1499 bulk-deletes rows; the model delete of a row
        # whose body was purged must not stumble over the absent file. The
        # response is left out: a request whose response still stands is held
        # by its PROTECT, so the drained exchange is the only state a request
        # deletion really meets — the same one the request selection deletes.
        request, _response, _analysis = self.logged_exchange(
            body=b"<x/>", response=False)
        WebMapServiceHttpRequestLog.purge_expired_bodies()

        request.delete()

        self.assertFalse(
            WebMapServiceHttpRequestLog.objects.filter(pk=request.pk).exists())

    def test_a_request_which_never_logged_a_body_purges_without_a_stamp(self):
        request, _response, _analysis = self.logged_exchange()

        self.assertEqual(WebMapServiceHttpRequestLog.purge_expired_bodies(), 0)

        request.refresh_from_db()
        self.assertFalse(request.body_expired)


class ProxyLogBodyPurgeTaskTests(LoggedExchangeMixin, TestCase):
    """One fire of the scheduled sweep must reach each log model exactly once."""

    def test_the_sweep_sweeps_the_four_log_models_once(self):
        # the models of the sweep are a tuple: a model named twice sweeps its
        # rows twice and a model left out keeps its raw payloads forever, so
        # the answer of one fire names the count of every model
        wms_request, _response, _analysis = self.logged_exchange(
            wms=True, body=b"<wms/>")
        _request, wms_response, _analysis = self.logged_exchange(
            wms=True, content=b"wms pixels")
        wfs_request, _response, _analysis = self.logged_exchange(
            wms=False, body=b"<wfs/>")
        _request, wfs_response, _analysis = self.logged_exchange(
            wms=False, content=b"wfs pixels")
        stored = [wms_request.body.name, wms_response.content.name,
                  wfs_request.body.name, wfs_response.content.name]

        answer = delete_expired_proxy_log_bodies.run()

        self.assertEqual(answer["purged"], {
            "WebMapServiceHttpRequestLog": 1,
            "WebMapServiceHttpResponseLog": 1,
            "WebFeatureServiceHttpRequestLog": 1,
            "WebFeatureServiceHttpResponseLog": 1,
        })
        self.assertEqual(answer["total"], 4)
        for name in stored:
            self.assertFalse(default_storage.exists(name))


class ProxyRetentionPolicyRegistryTests(SimpleTestCase):
    """The six entries of #1506 as the registry must hold them."""

    TRIO = {
        "security_proxy_wms_analyzed_responses": (
            "WebMapServiceAnalyzedResponseLog", "response__request__timestamp"),
        "security_proxy_wfs_analyzed_responses": (
            "WebFeatureServiceAnalyzedResponseLog",
            "response__request__timestamp"),
        "security_proxy_wms_responses": (
            "WebMapServiceHttpResponseLog", "request__timestamp"),
        "security_proxy_wfs_responses": (
            "WebFeatureServiceHttpResponseLog", "request__timestamp"),
        "security_proxy_wms_requests": (
            "WebMapServiceHttpRequestLog", "timestamp"),
        "security_proxy_wfs_requests": (
            "WebFeatureServiceHttpRequestLog", "timestamp"),
    }

    def test_every_trio_entry_is_registered_preview_only(self):
        for policy_id, (model_name, time_field) in self.TRIO.items():
            with self.subTest(policy=policy_id):
                entry = get_policy(policy_id)
                self.assertFalse(
                    entry.enabled,
                    "#1506 ships its trio preview-only until the operator's "
                    "audit decides")
                self.assertEqual(entry.model_name, model_name)
                self.assertEqual(entry.time_field, time_field)
                self.assertEqual(entry.selection_method, "for_retention")
                self.assertIsNone(
                    entry.scope_field,
                    "the proxy log is one table-wide scope per service type")
                self.assertEqual(entry.max_age_days, 90)
                self.assertEqual(entry.protected_min, 10)
                self.assertTrue(entry.is_destructive)
                self.assertTrue(
                    entry.protected_dependencies,
                    "a destructive policy must name its guards")

    def test_the_registry_fires_children_before_parents(self):
        # not only per guard: the tuple order is the deletion order, so the
        # whole fire drains analysis -> response -> request
        order = [entry.id for entry in RETENTION_POLICIES]

        def positions(*levels):
            return [order.index(f"security_proxy_{service}_{level}")
                    for level in levels
                    for service in ("wms", "wfs")]

        self.assertEqual(len(order), len(set(order)),
                         "policy ids must stay unique in the registry")
        self.assertLess(max(positions("analyzed_responses")),
                        min(positions("responses")),
                        "analyses leave before their responses")
        self.assertLess(max(positions("responses")),
                        min(positions("requests")),
                        "responses leave before their requests")

    def test_every_trio_selector_is_the_models_own_method(self):
        for policy_id, (model_name, _time_field) in self.TRIO.items():
            with self.subTest(policy=policy_id):
                entry = get_policy(policy_id)
                model = entry.model_class()
                selector = getattr(model, entry.selection_method)
                self.assertTrue(callable(selector))
                if "analyzed" not in policy_id:
                    # the row models carry the raw TTL of their own service
                    # type; a model which forgot it fails the purge loudly
                    self.assertIsInstance(model.body_retention_days, int)
                    self.assertGreater(model.body_retention_days, 0)


class ProxyLogBodyPurgeBeatRowTest(TestCase):
    """Beat reads its schedule from the database, so the purge needs its row."""

    def test_the_purge_is_scheduled_hourly(self):
        row = PeriodicTask.objects.get(name=PROXY_LOG_BODY_PURGE_TASK_NAME)
        self.assertEqual(
            row.task,
            "registry.tasks.security.delete_expired_proxy_log_bodies")
        self.assertEqual(row.crontab.minute, "35")

    def test_a_rescheduled_row_survives_the_next_migrate(self):
        """the row is keyed by its name: a deployment which chose its own
        schedule over the api keeps it when the handler runs again"""
        from registry.apps import create_proxy_log_body_purge_task

        row = PeriodicTask.objects.get(name=PROXY_LOG_BODY_PURGE_TASK_NAME)
        other, _ = CrontabSchedule.objects.get_or_create(
            minute="3", hour="*/6", day_of_week="*",
            day_of_month="*", month_of_year="*")
        row.crontab = other
        row.save()

        create_proxy_log_body_purge_task(None)

        self.assertEqual(PeriodicTask.objects.filter(
            name=PROXY_LOG_BODY_PURGE_TASK_NAME).count(), 1)
        row.refresh_from_db()
        self.assertEqual(row.crontab_id, other.id)
