"""The deployment capacity snapshot of #1326: materialized, bounded, fail-closed.

These tests hand the builder canned observations - the topology verdict of
#1330, broker queue depths, the active/reserved backlog - and assert the
accounting rules the issue exists for, because a reader cannot tell a made-up
number from a measured one:

*   **one worker is one pool of slots**: a worker consuming two queues is
    four slots for the fleet, never eight, and its slots are only multiplied
    into a per-queue answer when that assignment is verifiable;
*   **a queue without a consumer is degraded, not infinitely fast**;
*   **``rho`` only when comparable**, and then always as a ``periodic_only``
    lower bound; **queue depth is an integer count**, never seconds;
*   everything unobserved stays ``null`` with its reason, a stale snapshot is
    *served as stale* rather than quietly re-labelled fresh, the reader path
    is a cache read - no schedule walk, no broker round trip, no
    attempt-table query, and **no rebuild a reader pays for** (#2288) - and
    beat's fire rebuilds instead of asking whether the answer still looks
    current, which is what keeps the served answer from ageing past its TTL
    while everybody insists it is fresh.
"""

import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_celery_beat.models import CrontabSchedule, PeriodicTask
from rest_framework.test import APIClient
from system.capacity_demand import FINGERPRINT_CACHE_KEY
from system.models import CeleryTaskAttempt

from system import capacity_snapshot
from system.apps import (CAPACITY_SNAPSHOT_REFRESH_TASK_NAME,
                         create_capacity_snapshot_refresh_task)
from system.capacity_snapshot import BUILD_LOCK_KEY, DATETIME_KEYS
from system.tasks import refresh_capacity_snapshot

UTC = ZoneInfo("UTC")
AT = datetime(2026, 6, 10, 7, 17, 13, tzinfo=UTC)
BEFORE = AT - timedelta(days=2)
HORIZON_SECONDS = 7 * 86400

LOC_MEM = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "capacity-snapshot-tests",
    },
}


def fleet(workers, zero_consumer_queues=()):
    """A topology verdict in #1330's shape, from ``{node: (slots, queues)}``."""
    entries = {node: {"slots": slots, "queues": queues}
               for node, (slots, queues) in workers.items()}
    consumed_by = {}
    for node, entry in entries.items():
        for queue in entry["queues"] or []:
            consumed_by.setdefault(queue, []).append(node)
    for queue in zero_consumer_queues:
        consumed_by.setdefault(queue, [])
    return {
        "available": True,
        "observed_at": timezone.now(),
        "workers": entries,
        "consumed_by": consumed_by,
        "zero_consumer_queues": list(zero_consumer_queues),
        "unknown_routing_workers": [
            node for node, entry in entries.items()
            if entry["queues"] is None],
        "declared_queues": sorted({
            queue for entry in entries.values()
            for queue in (entry["queues"] or [])}),
        "task_routes": {},
    }


UNREACHABLE = {
    "available": False,
    "reason": "no worker answered the inspect broadcast",
    "observed_at": AT,
}


def depths(lengths):
    return {
        "available": True,
        "observed_at": timezone.now(),
        "queues": {name: {"depth": depth, "reason": None}
                   for name, depth in lengths.items()},
        "delivery_backlog": {"unacked": 0, "unacked_index": 0,
                             "reason": None},
    }


NO_BACKLOG = {
    "available": True, "observed_at": AT, "workers": {},
    "totals": {"active": 0, "reserved": 0},
}


@contextmanager
def observed(topology, queue_depths=None, messages=None):
    """The build's three console/broker reads, handed canned answers.

    The topology of ``system.capacity_topology`` is patched at its own seam
    (a verdict is an input to a build); the snapshot's two own reads are
    patched here so a test says which half of the picture it is about.
    """
    with patch.object(capacity_snapshot.capacity_topology, "observe_topology",
                      return_value=topology), \
            patch.object(capacity_snapshot, "observe_queue_depths",
                         return_value=queue_depths if queue_depths is not None
                         else depths({})), \
            patch.object(capacity_snapshot, "observe_message_backlog",
                         return_value=messages if messages is not None
                         else NO_BACKLOG):
        yield


class SeededDeployment(TestCase):
    """A deployment with one hourly schedule and its measured samples."""

    def setUp(self):
        cache.clear()
        PeriodicTask.objects.filter(enabled=True).update(enabled=False)

    def hourly(self, name, task, queue, active=60.0, measured=True):
        """An hourly schedule, its dispatches measured at ``active`` seconds."""
        schedule = CrontabSchedule.objects.create(
            minute="0", hour="*", timezone=UTC)
        row = PeriodicTask.objects.create(
            name=name, task=task, queue=queue, crontab=schedule,
            last_run_at=BEFORE)
        if measured:
            for index in range(3):
                started = AT - timedelta(hours=1, minutes=index)
                CeleryTaskAttempt.objects.create(
                    task_id=f"{name}-{index}", task_name=task, queue=queue,
                    worker="celery@a", periodic_name=name, started_at=started,
                    finished_at=started + timedelta(seconds=active),
                    active_seconds=active, outcome="success", quality=[])
        return row


@override_settings(CACHES=LOC_MEM)
class SnapshotBuildTests(SeededDeployment):
    """The arithmetic of one build, against canned observations."""

    def build(self, topology, queue_depths=None, messages=None, at=AT,
              horizon_days=7):
        with observed(topology, queue_depths, messages):
            return capacity_snapshot.build_capacity_snapshot(
                at=at, horizon_days=horizon_days)

    def test_one_worker_is_one_pool_whatever_it_consumes(self):
        """The acceptance example of the issue: four slots, never eight."""
        self.hourly("probes", "registry.tasks.monitoring.run_probe_check",
                    "monitoring")
        self.hourly("updates", "registry.tasks.update.run_service_update",
                    "update")
        snapshot = self.build(
            fleet({"celery@a": (4, ["monitoring", "update"])}))

        self.assertEqual(snapshot["fleet"]["unique_worker_slots"], 4)
        self.assertEqual(snapshot["fleet"]["workers_observed"], 1)
        # 168 dispatches on each queue, 60 measured seconds each, over four
        # slots for the whole horizon
        self.assertEqual(
            snapshot["rho"]["value"],
            round(2 * 168 * 60 / (4 * HORIZON_SECONDS), 4))
        self.assertEqual(snapshot["rho"]["basis"], "periodic_only")
        self.assertIn("lower bound", snapshot["rho"]["statement"])

        # ... and the shared pool is NOT multiplied into either queue's own
        # answer: both queues carry real demand, so no verifiable assignment
        # exists and each stays null instead of both claiming the four slots
        monitoring = snapshot["queues"]["monitoring"]
        self.assertEqual(monitoring["consumers"], ["celery@a"])
        self.assertFalse(monitoring["exclusive_workers"])
        self.assertTrue(monitoring["eligible_workers_complete"])
        self.assertIsNone(monitoring["eligible_slots"])
        self.assertIsNone(monitoring["rho"])

    def test_disjoint_workers_add_up_and_their_queues_answer_rho(self):
        self.hourly("probes", "registry.tasks.monitoring.run_probe_check",
                    "monitoring")
        self.hourly("updates", "registry.tasks.update.run_service_update",
                    "update")
        snapshot = self.build(fleet({
            "celery@monitor": (4, ["monitoring"]),
            "celery@update": (4, ["update"]),
        }))
        self.assertEqual(snapshot["fleet"]["unique_worker_slots"], 8)
        monitoring = snapshot["queues"]["monitoring"]
        self.assertTrue(monitoring["exclusive_workers"])
        self.assertEqual(monitoring["eligible_slots"], 4)
        self.assertEqual(monitoring["eligible_slot_seconds"],
                         4 * HORIZON_SECONDS)
        self.assertEqual(monitoring["rho"],
                         round(168 * 60 / (4 * HORIZON_SECONDS), 4))

    def test_a_worker_without_concurrency_keeps_the_fleet_answer_null(self):
        """The denominator would be made up, so no ratio is answered at all."""
        self.hourly("probes", "registry.tasks.monitoring.run_probe_check",
                    "monitoring")
        snapshot = self.build(fleet({"celery@a": (None, ["monitoring"])}))
        self.assertIsNone(snapshot["fleet"]["unique_worker_slots"])
        self.assertEqual(snapshot["fleet"]["workers_with_unknown_slots"], 1)
        self.assertIsNone(snapshot["rho"]["value"])
        self.assertIn("conc", snapshot["rho"]["reason"])
        self.assertIn("worker_slots_unknown", snapshot["gaps"])

    def test_a_queue_without_a_consumer_is_degraded_not_infinitely_fast(self):
        """#970/#1040's starvation shape: accepted and never executed."""
        self.hourly("orphan", "registry.tasks.update.run_service_update",
                    "update")
        snapshot = self.build(fleet({"celery@a": (4, ["monitoring"])},
                                    zero_consumer_queues=["update"]))
        entry = snapshot["queues"]["update"]
        self.assertEqual(entry["status"], "degraded")
        self.assertTrue(entry["zero_consumers"])
        self.assertIsNone(entry["rho"])
        self.assertIsNone(entry["drain_estimate"])
        self.assertEqual(entry["drain_reason"][0],
                         "degraded: no consumer, wait is unbounded")
        self.assertIn("zero_consumer_queue", snapshot["gaps"])
        self.assertEqual(snapshot["confidence"], "degraded")

    def test_an_unobservable_fleet_answers_unknown_and_not_zero(self):
        self.hourly("probes", "registry.tasks.monitoring.run_probe_check",
                    "monitoring")
        snapshot = self.build(UNREACHABLE)
        self.assertEqual(snapshot["confidence"], "unknown")
        self.assertIn("topology_unavailable", snapshot["gaps"])
        self.assertIsNone(snapshot["fleet"]["unique_worker_slots"])
        self.assertIsNone(snapshot["rho"]["value"])
        monitoring = snapshot["queues"]["monitoring"]
        self.assertIsNone(monitoring["consumers"])
        self.assertIsNone(monitoring["zero_consumers"])
        self.assertEqual(monitoring["status"], "unknown")
        # the demand side is still answered: what the schedules promise does
        # not depend on reaching the fleet
        self.assertEqual(monitoring["periodic_occurrences"], 168)

    def test_uncosted_occurrences_keep_rho_null_with_their_coverage(self):
        self.hourly("probes", "registry.tasks.monitoring.run_probe_check",
                    "monitoring", measured=False)
        snapshot = self.build(fleet({"celery@a": (4, ["monitoring"])}))
        self.assertIsNone(snapshot["rho"]["value"])
        self.assertIn("periodic_cost_not_measured", snapshot["gaps"])
        entry = snapshot["queues"]["monitoring"]
        # the count is per schedule row, not per occurrence: this one
        # hourly row is entirely uncosted over the whole horizon
        self.assertEqual(entry["periodic_cost_sources"]["unknown"], 1)
        self.assertIsNone(entry["periodic_demand_worker_seconds"])
        self.assertEqual(entry["periodic_demand_coverage"], 0.0)

    def test_queue_depth_is_an_integer_count_from_the_broker(self):
        snapshot = self.build(
            fleet({"celery@a": (4, ["monitoring"])}),
            queue_depths=depths({"monitoring": 17, "update": 0}))
        monitoring = snapshot["queues"]["monitoring"]
        self.assertEqual(monitoring["queue_depth"], 17)
        self.assertIsNone(monitoring["queue_depth_reason"])
        # a queue the broker did not answer for is unknown, not empty
        self.assertIsNone(snapshot["queues"]["default"]["queue_depth"])
        self.assertIn("queue_depth_unobserved", snapshot["gaps"])
        # and the drain range stays null because the arrival rate of the
        # non-periodic work is what nobody observes
        self.assertIsNone(monitoring["drain_estimate"])
        self.assertIn("nonperiodic_arrival_rate_unobserved",
                      monitoring["drain_reason"])

    def test_the_whole_snapshot_survives_a_json_round_trip(self):
        self.hourly("probes", "registry.tasks.monitoring.run_probe_check",
                    "monitoring")
        snapshot = self.build(fleet({"celery@a": (4, ["monitoring"])}))
        body = {key: value for key, value in snapshot.items()
                if key not in DATETIME_KEYS}
        json.loads(json.dumps(body))
        # nested moments arrive as text; only the three top level ones stay
        # datetimes, for the serializer's DateTimeFields
        self.assertIsInstance(snapshot["demand"]["horizon"]["start"], str)
        self.assertIsInstance(snapshot["snapshot_at"], datetime)

    def test_the_build_asks_the_backlog_about_the_fleet_it_just_observed(self):
        """#2288: the fleet is asked for once, then believed by both rounds.

        The topology verdict is the deployment's answer of who is live; the
        backlog broadcasts of the same build collect until exactly those
        nodes replied. An unreachable fleet names nobody, so its rounds
        stay unbounded - an unknown fleet is not a fleet of zero workers.
        """
        self.hourly("probes", "registry.tasks.monitoring.run_probe_check",
                    "monitoring")
        with observed(fleet({"celery@a": (4, ["monitoring"]),
                             "celery@b": (2, ["update"])})), \
                patch.object(capacity_snapshot, "observe_message_backlog",
                             return_value=NO_BACKLOG) as backlog:
            capacity_snapshot.build_capacity_snapshot(at=AT)
        self.assertEqual(
            backlog.call_args.kwargs["expected_workers"], ["celery@a", "celery@b"])

        with observed(UNREACHABLE), \
                patch.object(capacity_snapshot, "observe_message_backlog",
                             return_value=NO_BACKLOG) as backlog:
            capacity_snapshot.build_capacity_snapshot(at=AT)
        self.assertIsNone(
            backlog.call_args.kwargs["expected_workers"])

    def test_refresh_answers_unchanged_while_the_snapshot_is_current(self):
        """Beat's cadence is cheap when nothing moved: one fingerprint read."""
        with observed(fleet({"celery@a": (4, ["monitoring"])})), \
                patch.object(capacity_snapshot, "build_capacity_snapshot",
                             wraps=capacity_snapshot.build_capacity_snapshot) as build:
            first = capacity_snapshot.refresh()
            second = capacity_snapshot.refresh()
        self.assertTrue(first["refreshed"])
        self.assertFalse(second["refreshed"])
        self.assertEqual(second["reason"], "snapshot is current")
        build.assert_called_once()


@override_settings(CACHES=LOC_MEM)
class SnapshotServingTests(SeededDeployment):
    """The reader path: a cache read, honest staleness, and never a build."""

    def setUp(self):
        super().setUp()
        self.row = self.hourly("probes",
                               "registry.tasks.monitoring.run_probe_check",
                               "monitoring")

    def read(self):
        with observed(fleet({"celery@a": (4, ["monitoring"])}),
                      queue_depths=depths({"monitoring": 0})):
            return capacity_snapshot.get_capacity_snapshot()

    def age_the_snapshot(self, seconds):
        """The cached answer as it looks ``seconds`` after its build."""
        stored = cache.get(capacity_snapshot.SNAPSHOT_CACHE_KEY)
        cache.set(capacity_snapshot.SNAPSHOT_CACHE_KEY,
                  dict(stored, built_at=stored["built_at"]
                       - timedelta(seconds=seconds)),
                  timeout=3600)

    def test_a_warm_read_costs_no_queries_and_no_observations(self):
        """The promise of the issue: no schedule walk on a request path."""
        first = self.read()
        self.assertFalse(first["stale"])
        with patch.object(capacity_snapshot,
                          "build_capacity_snapshot") as build, \
                patch.object(capacity_snapshot, "observe_queue_depths") as llen, \
                patch.object(capacity_snapshot,
                             "observe_message_backlog") as inspect, \
                CaptureQueriesContext(connection) as queries:
            second = self.read()
        build.assert_not_called()
        llen.assert_not_called()
        inspect.assert_not_called()
        self.assertEqual(len(queries), 0)
        self.assertEqual(second["queues"]["monitoring"]["queue_depth"], 0)

    def test_a_stale_snapshot_is_served_as_stale_while_another_build_runs(self):
        self.read()
        self.age_the_snapshot(2 * 3600)
        cache.set(BUILD_LOCK_KEY, True, 300)
        with patch.object(capacity_snapshot, "build_capacity_snapshot") as build:
            answer = self.read()
        build.assert_not_called()
        self.assertTrue(answer["stale"])

    def test_a_snapshot_which_aged_past_its_ttl_is_never_rebuilt_by_a_reader(self):
        """#2288: the reader of a stale answer is served, it does not walk.

        The measured bug: a request that found the snapshot past its TTL
        rebuilt it inline - seconds of schedule walk on top of its own
        130 ms of SQL, while beat was sitting on the same answer. Serving
        stale is the whole contract; replacing the answer is the row's job.
        """
        self.read()
        self.age_the_snapshot(2 * 3600)
        with patch.object(capacity_snapshot,
                          "build_capacity_snapshot") as build:
            answer = self.read()
        build.assert_not_called()
        self.assertTrue(answer["stale"])
        # and it is still the materialized answer, not a verdict
        self.assertTrue(answer["available"])
        self.assertEqual(answer["queues"]["monitoring"]["queue_depth"], 0)

    def test_a_fingerprint_move_is_answered_as_stale_until_beat_refreshes(self):
        """Same for moved definitions: the reader names the gap, beat fills it.

        The fingerprint is what tells the two apart - an aged answer and an
        answer about schedules which are no longer the schedules - so the
        reader still reads it, and still builds nothing. Beat's per-dispatch
        bookkeeping save must not move it (django-celery-beat re-saves the
        row on every dispatch), the crontab edit must.
        """
        with observed(fleet({"celery@a": (4, ["monitoring"])}),
                      queue_depths=depths({"monitoring": 0})), \
                patch.object(capacity_snapshot,
                             "build_capacity_snapshot",
                             wraps=capacity_snapshot.build_capacity_snapshot) as build:
            self.read()
            self.assertEqual(build.call_count, 1)

            # beat's per-dispatch bookkeeping save is not a schedule change
            self.row.last_run_at = timezone.now()
            self.row.total_run_count = 7
            self.row.save()
            answer = self.read()
            self.assertEqual(build.call_count, 1)
            self.assertFalse(answer["stale"])

            # the definition is - as soon as the fingerprint interval passed
            self.row.crontab.minute = "*/15"
            self.row.crontab.save()
            cache.delete(FINGERPRINT_CACHE_KEY)
            answer = self.read()
            self.assertEqual(build.call_count, 1)
            self.assertTrue(answer["stale"])

            # beat's fire is the one that replaces the answer; afterwards
            # the very same read is fresh again
            capacity_snapshot.refresh()
            self.assertEqual(build.call_count, 2)
            self.assertFalse(self.read()["stale"])

    def test_a_failing_rebuild_never_loses_the_working_answer(self):
        """A build which blows up leaves the previous answer where it is.

        The exception is beat's to see - the fire fails and celery says so;
        the endpoint degrades to the stale answer it still holds, never to
        nothing.
        """
        self.read()
        self.age_the_snapshot(2 * 3600)
        with patch.object(capacity_snapshot, "build_capacity_snapshot",
                          side_effect=RuntimeError("the walk blew up")):
            with self.assertRaises(RuntimeError):
                capacity_snapshot.refresh(force=True)
        answer = self.read()
        self.assertTrue(answer["stale"])
        self.assertIsNotNone(answer["queues"])
        self.assertIsNone(cache.get(BUILD_LOCK_KEY))

    def test_a_failed_first_build_answers_a_verdict_without_counts(self):
        with patch.object(capacity_snapshot, "build_capacity_snapshot",
                          side_effect=RuntimeError("no broker, no schedules")):
            answer = self.read()
        self.assertFalse(answer["available"])
        self.assertEqual(answer["confidence"], "unknown")
        # a stated nothing carries no counts either: nothing to read a
        # partially observed deployment out of
        for section in ("queues", "rho", "demand", "pools", "fleet"):
            self.assertNotIn(section, answer)

    def test_a_missing_snapshot_while_one_is_building_answers_a_verdict(self):
        cache.set(BUILD_LOCK_KEY, True, 300)
        answer = self.read()
        self.assertFalse(answer["available"])
        self.assertIn("being built", answer["reason"])

    def test_the_beat_fire_replaces_an_answer_which_still_reads_as_current(self):
        """#2288's other half: a fire rebuilds, it does not ask first.

        The row fires at exactly the TTL's interval and ``built_at`` is the
        *start* of the last build, so the fire arrives at an age of TTL
        minus one build duration and a freshness check says "still current"
        - decided by the duration of the very build it would have skipped.
        Measured, 89 of 95 fires answered unchanged that way while their
        readers walked the schedules themselves.
        """
        with override_settings(CAPACITY_SNAPSHOT_TTL_SECONDS=900):
            self.read()
            self.age_the_snapshot(895)
            self.assertTrue(capacity_snapshot.snapshot_is_current())
            with observed(fleet({"celery@a": (4, ["monitoring"])}),
                          queue_depths=depths({"monitoring": 0})), \
                    patch.object(capacity_snapshot,
                                 "build_capacity_snapshot",
                                 wraps=capacity_snapshot.build_capacity_snapshot) as build:
                summary = refresh_capacity_snapshot.run()
            self.assertEqual(build.call_count, 1)
            self.assertTrue(summary["refreshed"])
            # the reader of that very moment is not the one that walks
            self.assertFalse(self.read()["stale"])


@override_settings(CACHES=LOC_MEM)
class CapacityRefreshRowTests(SeededDeployment):
    """The beat row is the only thing that refreshes what is served."""

    def test_the_row_fires_at_least_once_per_ttl(self):
        """The one pair the two halves of #2288 have to keep.

        A cadence longer than the TTL would serve answers nobody refreshed
        as stale forever; the row and ``settings.py`` are the two ends of
        it, so the promise is checked where both are readable.
        """
        create_capacity_snapshot_refresh_task(sender=None)
        row = PeriodicTask.objects.get(
            name=CAPACITY_SNAPSHOT_REFRESH_TASK_NAME)
        self.assertEqual(row.task, "system.tasks.refresh_capacity_snapshot")
        minute = row.crontab.minute
        if minute.startswith("*/"):
            fires_per_hour = 60 / int(minute[2:])
        elif minute == "*":
            fires_per_hour = 60
        else:
            fires_per_hour = len([part for part in minute.split(",") if part])
        self.assertGreater(fires_per_hour, 0)
        self.assertLessEqual(
            3600 / fires_per_hour,
            capacity_snapshot._setting("CAPACITY_SNAPSHOT_TTL_SECONDS", 900))


@override_settings(CACHES=LOC_MEM, ROOT_URLCONF="system.urls")
class CapacityEndpointTests(SeededDeployment):
    """Admin only, read only, and a refusal that never pays for a snapshot."""

    def setUp(self):
        super().setUp()
        self.hourly("probes", "registry.tasks.monitoring.run_probe_check",
                    "monitoring")
        self.admin = get_user_model().objects.create_user(
            username="capacity-admin", password="x", is_staff=True)

    def client_for(self, user=None):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user=user)
        return client

    def observed_read(self, user):
        # the build reads "now" from django.utils.timezone and looks costs up
        # in the window before it; the samples were created around AT, so the
        # request's clock is pinned there or the lookback misses them and rho
        # is legitimately null
        with observed(fleet({"celery@a": (4, ["monitoring"])}),
                      queue_depths=depths({"monitoring": 3})), \
                patch.object(capacity_snapshot.timezone, "now",
                             return_value=AT):
            return self.client_for(user).get(
                "/capacity", HTTP_ACCEPT="application/vnd.api+json")

    def test_the_endpoint_is_admin_only(self):
        self.assertIn(self.client_for().get("/capacity").status_code,
                      (401, 403))
        reader = get_user_model().objects.create_user(username="reader")
        self.assertEqual(
            self.client_for(reader).get("/capacity").status_code, 403)

    def test_a_refusal_never_pays_for_or_leaks_a_snapshot(self):
        """403 comes before any observation runs."""
        reader = get_user_model().objects.create_user(username="reader")
        with patch.object(capacity_snapshot, "build_capacity_snapshot") as build:
            response = self.client_for(reader).get("/capacity")
        self.assertEqual(response.status_code, 403)
        build.assert_not_called()

    def test_the_snapshot_answers_as_the_admin_resource(self):
        response = self.observed_read(self.admin)
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual((data["type"], data["id"]),
                         ("CapacitySnapshot", "deployment"))
        attributes = data["attributes"]
        # JSON:API formats the attribute names; the sections are JSON values
        # and keep the keys the build answered them with, which is what the
        # reading guide documents
        self.assertIn("snapshotAt", attributes)
        self.assertTrue(attributes["available"])
        self.assertEqual(attributes["fleet"]["unique_worker_slots"], 4)
        self.assertEqual(attributes["queues"]["monitoring"]["queue_depth"], 3)
        self.assertEqual(attributes["rho"]["basis"], "periodic_only")

    def test_the_fail_closed_verdict_is_a_200_and_not_a_serialization_error(self):
        """An answer of "unknown" carries no sections at all."""
        with patch.object(capacity_snapshot, "build_capacity_snapshot",
                          side_effect=RuntimeError("nothing observable")):
            response = self.client_for(self.admin).get(
                "/capacity", HTTP_ACCEPT="application/vnd.api+json")
        self.assertEqual(response.status_code, 200)
        attributes = response.json()["data"]["attributes"]
        self.assertFalse(attributes["available"])
        self.assertEqual(attributes["confidence"], "unknown")
        self.assertNotIn("queues", attributes)

    def test_the_resource_is_read_only(self):
        client = self.client_for(self.admin)
        self.assertEqual(client.post("/capacity", {}).status_code, 405)
        self.assertEqual(client.delete("/capacity").status_code, 405)


@override_settings(CACHES=LOC_MEM)
class BrokerObservationTests(TestCase):
    """The two broker reads: integer depths, and the backlog in hand."""

    def setUp(self):
        cache.clear()

    def fake_app(self, client=None, error=None):
        if error is not None:
            def connection_for_read():
                raise error
            return SimpleNamespace(connection_for_read=connection_for_read)

        connection = SimpleNamespace(
            default_channel=SimpleNamespace(client=client))

        def connection_for_read():
            @contextmanager
            def opener():
                yield connection
            return opener()
        return SimpleNamespace(connection_for_read=connection_for_read)

    def test_depths_are_read_as_counts_with_the_delivery_backlog(self):
        redis = Mock()
        redis.llen.side_effect = lambda key: {
            "monitoring": 5, "update": 0}[key]
        redis.hlen.side_effect = lambda key: {"unacked": 2}[key]
        redis.zcard.return_value = 2
        with patch.object(capacity_snapshot, "app", self.fake_app(client=redis)):
            answer = capacity_snapshot.observe_queue_depths(
                ["monitoring", "update"])
        self.assertTrue(answer["available"])
        self.assertEqual(answer["queues"]["monitoring"]["depth"], 5)
        self.assertEqual(answer["queues"]["update"]["depth"], 0)
        self.assertEqual(answer["delivery_backlog"]["unacked"], 2)
        self.assertEqual(answer["delivery_backlog"]["unacked_index"], 2)
        # the queues are lists, the backlog keys are not: LLEN is issued
        # for the declared queues only, never for "unacked" (#1423)
        self.assertEqual(
            sorted(call.args[0] for call in redis.llen.call_args_list),
            ["monitoring", "update"])
        redis.hlen.assert_called_once_with("unacked")
        redis.zcard.assert_called_once_with("unacked_index")

    def test_the_unacked_hash_does_not_sink_the_section(self):
        """The #1423 regression: on a broker with a message in flight the
        unacked key is a hash, so the old ``LLEN`` answered WRONGTYPE and
        the whole queue section degraded. A transport that misanswers one
        backlog key may still not take the depths down with it."""
        redis = Mock()

        def llen(key):
            if key == "unacked":
                raise RuntimeError(
                    "WRONGTYPE Operation against a key holding the wrong "
                    "kind of value")
            return 0
        redis.llen.side_effect = llen
        redis.hlen.return_value = 3
        redis.zcard.return_value = 3
        with patch.object(capacity_snapshot, "app", self.fake_app(client=redis)):
            answer = capacity_snapshot.observe_queue_depths(["monitoring"])
        self.assertTrue(answer["available"])
        self.assertEqual(answer["queues"]["monitoring"]["depth"], 0)
        self.assertIsNone(answer["queues"]["monitoring"]["reason"])
        self.assertEqual(answer["delivery_backlog"]["unacked"], 3)
        self.assertEqual(answer["delivery_backlog"]["unacked_index"], 3)

    def test_an_unreadable_backlog_key_degrades_only_the_backlog(self):
        """A backlog key the broker cannot answer for is ``null`` with its
        reason; the depths above it and the other backlog key keep their
        answers (#1423: one wrong verb disabled every queue answer)."""
        redis = Mock()
        redis.llen.return_value = 7

        def hlen(key):
            raise RuntimeError(
                "WRONGTYPE Operation against a key holding the wrong "
                "kind of value")
        redis.hlen.side_effect = hlen
        redis.zcard.return_value = 4
        with patch.object(capacity_snapshot, "app", self.fake_app(client=redis)):
            answer = capacity_snapshot.observe_queue_depths(["monitoring"])
        self.assertTrue(answer["available"])
        self.assertEqual(answer["queues"]["monitoring"]["depth"], 7)
        backlog = answer["delivery_backlog"]
        self.assertIsNone(backlog["unacked"])
        self.assertIn("WRONGTYPE", backlog["reason"])
        self.assertEqual(backlog["unacked_index"], 4)

    def test_an_unreadable_queue_stays_null_with_its_reason(self):
        redis = Mock()

        def llen(key):
            if key == "monitoring":
                raise RuntimeError("WRONGTYPE")
            return 0
        redis.llen.side_effect = llen
        redis.zcard.return_value = 0
        with patch.object(capacity_snapshot, "app", self.fake_app(client=redis)):
            answer = capacity_snapshot.observe_queue_depths(["monitoring"])
        self.assertIsNone(answer["queues"]["monitoring"]["depth"])
        self.assertIn("unreadable", answer["queues"]["monitoring"]["reason"])

    def test_a_broker_that_answers_no_lengths_is_not_a_queue_of_zero(self):
        with patch.object(capacity_snapshot, "app", self.fake_app(client=None)):
            answer = capacity_snapshot.observe_queue_depths(["monitoring"])
        self.assertFalse(answer["available"])
        self.assertIsNotNone(answer["reason"])
        self.assertIsNone(answer["queues"]["monitoring"]["depth"])

    def test_an_unreachable_broker_fails_the_whole_section_closed(self):
        with patch.object(capacity_snapshot, "app",
                          self.fake_app(error=ConnectionError("no redis"))):
            answer = capacity_snapshot.observe_queue_depths(["monitoring"])
        self.assertFalse(answer["available"])
        self.assertIn("no redis", answer["reason"])

    def test_active_and_reserved_are_counted_per_worker(self):
        inspector = Mock()
        inspector.active.return_value = {"celery@a": [{"id": 1}, {"id": 2}]}
        inspector.reserved.return_value = {"celery@a": [{"id": 3}]}
        fake = SimpleNamespace(
            control=SimpleNamespace(inspect=lambda timeout, limit=None: inspector))
        with patch.object(capacity_snapshot, "app", fake):
            answer = capacity_snapshot.observe_message_backlog(force=True)
        self.assertTrue(answer["available"])
        self.assertEqual(answer["totals"], {"active": 2, "reserved": 1})
        self.assertEqual(answer["workers"]["celery@a"],
                         {"active": 2, "reserved": 1})

    def test_the_backlog_broadcast_waits_only_for_the_observed_fleet(self):
        """#2288: the build's two inspect rounds end with the fleet it saw.

        ``active`` and ``reserved`` are asked about the workers the topology
        verdict just enumerated, so kombu stops each collect with that many
        replies in instead of draining to the timeout - the measured 3.4 s
        build bought its numbers from workers which had answered within
        milliseconds.
        """
        inspector = Mock()
        inspector.active.return_value = {"celery@a": [{"id": 1}]}
        inspector.reserved.return_value = {"celery@a": [], "celery@b": []}
        limits = []

        def inspect(timeout, limit=None):
            limits.append(limit)
            return inspector

        fake = SimpleNamespace(control=SimpleNamespace(inspect=inspect))
        with patch.object(capacity_snapshot, "app", fake):
            answer = capacity_snapshot.observe_message_backlog(
                force=True, expected_workers=["celery@a", "celery@b"])
        self.assertEqual(limits, [2, 2])
        self.assertEqual(answer["totals"], {"active": 1, "reserved": 0})

    def test_a_fleet_that_does_not_answer_the_broadcast_is_unobserved(self):
        inspector = Mock()
        inspector.active.side_effect = ConnectionError("no console")
        inspector.reserved.return_value = None
        fake = SimpleNamespace(
            control=SimpleNamespace(inspect=lambda timeout, limit=None: inspector))
        with patch.object(capacity_snapshot, "app", fake):
            answer = capacity_snapshot.observe_message_backlog(force=True)
        self.assertFalse(answer["available"])

    def test_a_partial_answer_names_the_half_that_is_missing(self):
        inspector = Mock()
        inspector.active.return_value = {"celery@a": [{"id": 1}]}
        inspector.reserved.return_value = None
        fake = SimpleNamespace(
            control=SimpleNamespace(inspect=lambda timeout, limit=None: inspector))
        with patch.object(capacity_snapshot, "app", fake):
            answer = capacity_snapshot.observe_message_backlog(force=True)
        self.assertTrue(answer["available"])
        self.assertEqual(answer["partial"], ["reserved"])
        self.assertEqual(answer["totals"]["active"], 1)
        self.assertIsNone(answer["totals"]["reserved"])
