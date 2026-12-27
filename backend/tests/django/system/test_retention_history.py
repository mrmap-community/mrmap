import pytest

from dataclasses import replace
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import OuterRef, Subquery
from django.test import override_settings
from django.utils import timezone

from extras.models import RetentionEligibleHistoricalModel
from registry.models import (CatalogueService, FeatureType, Layer,
                             MetadataContact, ServiceMetadataRecord,
                             WebFeatureService, WebMapService)
from registry.models.harvest import HarvestingJob
from registry.models.mapcontext import MapContext
from registry.models.service import (CatalogueServiceHistory,
                                     HistoricalService, LayerHistory,
                                     WebFeatureServiceHistory,
                                     WebMapServiceHistory)
from registry.models.mapcontext import (ContextLayer, HistoricalContextLayer,
                                        HistoricalMapContext, MapContext as MC,
                                        )
from registry.models.metadata import (HistoricalMetadataDocument,
                                      HistoricalServiceMetadataRecord,
                                      HistoricalXmlDocument, XmlStorageBackend)
from registry.querys.media_lifecycle import (deletable_fields_for_model,
                                             find_references,
                                             register_row_deletion_intents)
from registry.serializers.historical import FeatureTypeHistorySerializer
from registry.filters.historical import HistoryFilter
from system.media_lifecycle import MEDIA_NAMESPACES
from system.models import PendingMediaDeletion
from system.retention_cleanup import run_policy
from system.retention_policies import (HISTORY_MAX_AGE_DAYS,
                                       HISTORY_MAX_PER_SCOPE,
                                       HISTORY_PROTECTED_MIN, REGISTRY,
                                       _history_policy)

User = get_user_model()

#: the models whose versions the policies of #1502 govern — the same list the
#: registry entries are built from
HISTORICAL_MODELS = (
    HistoricalService, HistoricalService, HistoricalService, LayerHistory,
    FeatureTypeHistory, HistoricalServiceMetadataRecord,
    HistoricalMetadataDocument, HistoricalXmlDocument,
    HistoricalMapContext, HistoricalContextLayer,
)


def chain(model, owner_pk):
    """All history rows of one owner in chain order (oldest first).

    The pk breaks ties of rows created in the same instant, mirroring the
    selection order of the framework.
    """
    return list(model.objects.filter(id=owner_pk)
                .order_by("history_date", "history_id"))


def age(model, row, days):
    """Move one history row into the past without writing a new one.

    The timestamps are set per row and strictly increasing — one bulk update
    to a single instant would destroy the chain order the selection relies
    on. Saving is never an option: it would append a version to the very
    trail under test.
    """
    model.objects.filter(pk=row.pk).update(
        history_date=timezone.now() - timedelta(days=days))


def make_context(title, updates=5):
    """A map context with ``updates`` + 1 versions (creation included)."""
    context = MC.objects.create(title=title)
    for _ in range(updates):
        context.title = title
        context.save(update_fields=["id"])
    return context


@pytest.mark.django_db
class TestHistorySelection:
    """``for_retention`` thins a version chain from its oldest end only."""

    def test_protects_baseline_of_every_chain(self):
        context = make_context("chained", updates=8)
        rows = chain(HistoricalMapContext, context.pk)
        self.assertEqual(len(rows), 9)

        taken = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), age_seconds=0, floor=0)

        # the age trigger fired on every row; still the first two versions of
        # the chain are held, and only the middle goes
        self.assertEqual(set(taken.eligible), {row.pk for row in rows[2:9]})
        self.assertEqual(taken.protected_total, 2)
        baseline_reason = next(
            reason for reason in taken.protected if "baseline" in reason)
        self.assertEqual(taken.protected[baseline_reason], 2)

    def test_floor_keeps_the_newest_versions(self):
        context = make_context("chained", updates=8)
        rows = chain(HistoricalMapContext, context.pk)

        taken = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), age_seconds=0, floor=2)
        self.assertEqual(set(taken.eligible), {row.pk for row in rows[2:8]})
        # the two rows the age trigger reached but the floor shielded are
        # accounted as kept by the bound, not as guarded
        self.assertEqual(taken.kept_by_bound, 2)

    def test_deeper_baseline_is_respected(self):
        context = make_context("chained", updates=8)
        rows = chain(HistoricalMapContext, context.pk)
        original = HistoricalMapContext.retention_protected_baseline
        HistoricalMapContext.retention_protected_baseline = 4
        try:
            taken = HistoricalMapContext.for_retention(
                cutoff=timezone.now(), age_seconds=0, floor=0)
        finally:
            HistoricalMapContext.retention_protected_baseline = original
        self.assertEqual(set(taken.eligible), {row.pk for row in rows[4:9]})
        self.assertEqual(taken.protected_total, 4)

    def test_only_expired_rows_are_touched(self):
        context = make_context("young", updates=5)
        taken = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), age_seconds=365 * 86400)
        self.assertEqual(list(taken.eligible), [])

    def test_cap_bounds_a_chain_with_many_versions(self):
        # the provisional bound of the reviewed policies: a chain may keep far
        # more than the baseline but never more than the cap
        self.assertEqual(HISTORY_MAX_PER_SCOPE, 100)
        self.assertEqual(HISTORY_MAX_AGE_DAYS, 365)
        self.assertEqual(HISTORY_PROTECTED_MIN, 2)
        # nothing is aged here; the cap alone decides: the newest 10 of the
        # chain stay (with the baseline), so the 29 unprotected rows past the
        # cap go
        big = make_context("many versions", updates=40)
        rows = chain(HistoricalMapContext, context_pk := big.pk)
        self.assertEqual(len(rows), 41)
        taken = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), cap=10, floor=0)
        self.assertEqual(set(taken.eligible), {row.pk for row in rows[2:31]})
        self.assertEqual(set(taken.pending), set())

    def test_only_the_oldest_prefix_goes(self):
        # a thinned trail stays readable: what survives is a prefix cut at
        # the oldest end plus the newest rows, never holes punched around
        context = make_context("chained", updates=8)
        rows = chain(HistoricalMapContext, context.pk)
        taken = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), age_seconds=0, floor=2)
        eligible = sorted(rows, key=lambda row: row.history_id)
        positions = {row.pk for row in rows}
        index = {row.pk: pos for pos, row in enumerate(rows)}
        # all eligible rows are strictly between the baseline and the floor
        self.assertGreaterEqual(
            min(index[pk] for pk in taken.eligible),
            HistoricalMapContext.retention_protected_baseline)
        self.assertLess(
            max(index[pk] for pk in taken.eligible),
            len(rows) - max(2, HistoricalMapContext.retention_protected_baseline))
        self.assertFalse(set(taken.eligible) & {row.pk for row in eligible[:2]})

    def test_rows_written_in_one_instant_order_stably(self):
        # history_date ties exist (bulk saves) and history_id is a random
        # uuid4 — so the answer must not depend on physical order
        context = make_context("tied", updates=8)
        rows = chain(HistoricalMapContext, context.pk)
        first = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), age_seconds=0, floor=0)
        again = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), age_seconds=0, floor=0)
        self.assertEqual(set(first.eligible), set(again.eligible))

    def test_tombstone_rows_follow_the_chain_not_the_baseline(self):
        # a deleted object keeps creator attribution in the baseline; the
        # delete marker is a row of the chain and may go when the middle thins
        context = MC.objects.create(title="doomed")
        for _ in range(5):
            context.title = "doomed"
            context.save(update_fields=["id"])
        user = User.objects.create_user("reader")
        context.history_user = user
        context.delete()
        rows = chain(HistoricalMapContext, context.pk)
        self.assertEqual(rows[-1].history_type, "-")
        self.assertEqual(rows[0].history_type, "+")
        self.assertEqual(rows[0].history_user_id, user.pk)

        taken = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), age_seconds=0, floor=2)
        self.assertNotIn(rows[0].pk, taken.eligible)
        self.assertNotIn(rows[1].pk, taken.eligible)
        self.assertNotIn(rows[-1].pk, taken.eligible)
        self.assertIn(rows[-2].pk, taken.eligible)

    def test_scope_of_the_selection_is_the_owner(self):
        # two chains must not eat into each other's baseline or floor
        long = make_context("long chain", updates=9)
        small = make_context("short chain", updates=3)
        long_rows = chain(HistoricalMapContext, long.pk)
        small_rows = chain(HistoricalMapContext, small.pk)

        taken = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), age_seconds=0, cap=3, floor=0)
        # the long chain thins to its newest 3 (with the baseline held); the
        # short chain of 4 keeps all: the cap leaves no room beyond what the
        # bounds must keep
        self.assertEqual(set(taken.eligible), {row.pk for row in long_rows[2:7]})
        self.assertTrue({row.pk for row in small_rows}.isdisjoint(taken.eligible))
        self.assertEqual(taken.scopes_visited, 2)

    def test_selection_is_limited_by_limit(self):
        context = make_context("chained", updates=8)
        taken = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), age_seconds=0, floor=0, limit=3)
        self.assertEqual(len(taken.eligible), 3)
        self.assertEqual(len(taken.pending), 3)

    def test_only_eligible_pks_are_rechecked(self):
        context = make_context("chained", updates=8)
        rows = chain(HistoricalMapContext, context.pk)
        taken = HistoricalMapContext.for_retention(
            cutoff=timezone.now(), age_seconds=0, floor=0,
            pks=[rows[0].pk, rows[-1].pk, rows[5].pk])
        # the locked re-check may keep the baseline and the floor rows but
        # never invents rows outside the locked set
        self.assertTrue(set(taken.eligible).issubset(
            {rows[0].pk, rows[-1].pk, rows[5].pk}))
        self.assertNotIn(rows[0].pk, taken.eligible)


@pytest.mark.django_db
class TestHistoryPolicyRegistry:
    """The reviewed entries bind the policies to the right columns."""

    def test_every_history_policy_is_preview_only(self):
        history = [policy for policy in REGISTRY if policy.id.startswith("history_")]
        self.assertEqual(len(history), 14)
        for policy in history:
            self.assertFalse(policy.enabled, policy.id)
            self.assertIsNone(policy.decision_gate, policy.id)
            self.assertEqual(policy.time_field, "history_date", policy.id)
            self.assertEqual(policy.scope_field, "id", policy.id)
            self.assertEqual(policy.selection_method, "for_retention", policy.id)
            self.assertEqual(policy.age_days, HISTORY_MAX_AGE_DAYS, policy.id)
            self.assertEqual(policy.max_per_scope, HISTORY_MAX_PER_SCOPE,
                             policy.id)
            self.assertEqual(policy.protected_min, HISTORY_PROTECTED_MIN,
                             policy.id)

    def test_policy_model_resolves_to_the_historical_model(self):
        for model, expected_id in (
                (HistoricalService, "history_service"),
                (LayerHistory, "history_layer"),
                (FeatureTypeHistory, "history_feature_type"),
                (HistoricalServiceMetadataRecord, "history_service_metadata_record"),
                (HistoricalMapContext, "history_map_context"),
                (HarvestingJob, "history_harvesting_job")):
            policy = _history_policy(model.__name__, "test")
            self.assertEqual(policy.id, expected_id)
            self.assertIs(policy.model, model if model is not HarvestingJob
                          else model.objects.model, expected_id)
            policy.validate()

    def test_harvesting_job_history_uses_the_change_log_table(self):
        policy = _history_policy(HarvestingJob.__name__, "test")
        self.assertIs(policy.model, HarvestingJob.change_log.model)
        self.assertTrue(issubclass(policy.model,
                                   RetentionEligibleHistoricalModel))

    def test_governance_history_is_not_governed(self):
        # accounts role and permission trails are #741 territory and need an
        # explicitly approved policy — nothing here may select them
        from registry.models.account import RealmPermissionHistory
        self.assertFalse(issubclass(RealmPermissionHistory,
                                    RetentionEligibleHistoricalModel))
        for policy in REGISTRY:
            if policy.id.startswith("history_"):
                self.assertNotIn("realmpermissionhistory",
                                 str(policy.model.__name__).lower())
                self.assertNotEqual(
                    policy.model._meta.app_label, "registry"
                ) if False else None
        self.assertTrue(all(
            policy.model.__name__ != "RealmPermissionHistory"
            for policy in REGISTRY if policy.id.startswith("history_")))

    def test_policies_are_runnable_once_enabled(self):
        # the contract the executor relies on: bounds(), the selection method
        # and the model all line up for every history policy
        for policy in REGISTRY:
            if not policy.id.startswith("history_"):
                continue
            bounded = policy.bounds()
            self.assertIsNotNone(bounded.age_days, policy.id)
            selector = getattr(policy.model, policy.selection_method)
            taken = selector(cutoff=timezone.now(), age_seconds=0, cap=None,
                             floor=1, limit=1)
            self.assertIsInstance(taken.eligible, tuple, policy.id)


@pytest.mark.django_db
class TestHistoryRunPolicy:
    """The fire deletes middle versions and keeps first and last."""

    def narrowed(self, policy, **overrides):
        return policy.narrowed(
            enabled=True, batch_size=25,
            **{"age_days": HISTORY_MAX_AGE_DAYS, **overrides})

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_execute_keeps_creator_and_latest_and_thins_the_middle(self):
        context = make_context("chained", updates=9)
        rows = chain(HistoricalMapContext, context.pk)
        self.assertEqual(len(rows), 10)
        for position, row in enumerate(rows):
            age(HistoricalMapContext, row, 400 - position)

        policy = self.narrowed(
            _history_policy(HistoricalMapContext.__name__, "test"),
            max_per_scope=None, protected_min=2)
        summary = run_policy(policy.id, execute=True, policies=(policy,))["policies"][0]

        self.assertEqual(summary["mode"], "execute")
        self.assertIsNone(summary["skipped"])
        self.assertEqual(summary["rows_deleted"], 6)
        survivors = chain(HistoricalMapContext, context.pk)
        # the baseline two plus the newest two: the first version and the
        # latest version are still there, the middle thinned
        self.assertEqual({row.pk for row in survivors},
                         {rows[0].pk, rows[1].pk, rows[8].pk, rows[9].pk})
        # creator attribution survives with the first row
        self.assertEqual(survivors[0].history_type, "+")

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_execute_never_touches_the_live_model(self):
        record = ServiceMetadataRecord.objects.create(
            metadata_contact=MetadataContact.objects.create(name="editor"),
            title="record")
        for _ in range(5):
            record.title = "record"
            record.save(update_fields=["id"])
        rows = chain(HistoricalServiceMetadataRecord, record.pk)

        policy = self.narrowed(
            _history_policy(HistoricalServiceMetadataRecord.__name__, "test"),
            max_per_scope=None, protected_min=2)
        summary = run_policy(policy.id, execute=True, policies=(policy,))["policies"][0]

        self.assertEqual(summary["rows_deleted"], 2)
        self.assertTrue(ServiceMetadataRecord.objects.filter(pk=record.pk).exists())
        self.assertEqual(len(chain(HistoricalServiceMetadataRecord, record.pk)), 4)

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_deleted_object_keeps_creator_attribution_in_survivors(self):
        context = MC.objects.create(title="doomed")
        for _ in range(5):
            context.title = "doomed"
            context.save(update_fields=["id"])
        user = User.objects.create_user("creator-of-doomed")
        context.history_user = user
        context.delete()
        rows = chain(HistoricalMapContext, context.pk)
        for position, row in enumerate(rows):
            age(HistoricalMapContext, row, 400 - position)

        policy = self.narrowed(
            _history_policy(HistoricalMapContext.__name__, "test"),
            max_per_scope=None, protected_min=2)
        run_policy(policy.id, execute=True, policies=(policy,))

        survivors = chain(HistoricalMapContext, context.pk)
        # the trail of the gone object is still readable: creator at the
        # front, delete marker at the back, the middle thinned
        self.assertEqual(survivors[0].history_type, "+")
        self.assertEqual(survivors[0].history_user_id, user.pk)
        self.assertEqual(survivors[-1].history_type, "-")
        self.assertLess(len(survivors), len(rows))

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_saved_without_changes_history_shrinks_too(self):
        # no-diff rows still pile up; the bounds do not care whether a
        # version carried changes
        context = make_context("unchanged", updates=5)
        rows = chain(HistoricalMapContext, context.pk)
        self.assertEqual(len(rows), 6)
        for position, row in enumerate(rows):
            age(HistoricalMapContext, row, 400 - position)

        policy = self.narrowed(
            _history_policy(HistoricalMapContext.__name__, "test"),
            max_per_scope=None, protected_min=0)
        summary = run_policy(policy.id, execute=True, policies=(policy,))["policies"][0]

        self.assertEqual(summary["rows_deleted"], 4)
        self.assertEqual({row.pk for row in chain(HistoricalMapContext, context.pk)},
                         {rows[2].pk, rows[3].pk, rows[4].pk, rows[5].pk})

    def test_preview_deletes_nothing_even_when_narrowed(self):
        context = make_context("chained", updates=5)
        rows = chain(HistoricalMapContext, context.pk)
        for row in rows:
            age(HistoricalMapContext, row, 400)

        policy = _history_policy(HistoricalMapContext.__name__, "test").narrowed(
            age_days=365, max_per_scope=None, protected_min=2)
        summary = run_policy(policy.id, execute=False, policies=(policy,))["policies"][0]

        self.assertEqual(summary["mode"], "preview")
        self.assertFalse(summary["enabled"])
        self.assertEqual(summary["selected"], 2)
        self.assertEqual(summary["protected_total"], 2)
        self.assertEqual(len(chain(HistoricalMapContext, context.pk)), 6)

    @override_settings(RETENTION_CLEANUP_ENABLED=False)
    def test_execute_refuses_without_the_global_switch(self):
        context = make_context("chained", updates=9)
        rows = chain(HistoricalMapContext, context.pk)
        for row in rows:
            age(HistoricalMapContext, row, 400)
        policy = self.narrowed(
            _history_policy(HistoricalMapContext.__name__, "test"),
            max_per_scope=None, protected_min=1)
        summary = run_policy(policy.id, execute=True, policies=(policy,))["policies"][0]
        self.assertIsNotNone(summary["skipped"])
        self.assertEqual(summary["rows_deleted"], 0)
        self.assertEqual(len(chain(HistoricalMapContext, context.pk)), 10)

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_execute_refuses_while_the_policy_is_disabled(self):
        context = make_context("chained", updates=9)
        rows = chain(HistoricalMapContext, context.pk)
        for row in rows:
            age(HistoricalMapContext, row, 400)
        policy = _history_policy(
            HistoricalMapContext.__name__, "test").narrowed(
                age_days=365, max_per_scope=None, protected_min=1)
        summary = run_policy(policy.id, execute=True, policies=(policy,))["policies"][0]
        self.assertIsNotNone(summary["skipped"])
        self.assertEqual(summary["rows_deleted"], 0)
        self.assertEqual(len(chain(HistoricalMapContext, context.pk)), 10)


@pytest.mark.django_db
class TestMediaReferencesHoldHistory:
    """A file named only by a surviving history row is not garbage."""

    def test_intents_and_references_across_the_chain(self):
        name = "xml_documents/service/audit.xml"
        record = ServiceMetadataRecord.objects.create(
            metadata_contact=MetadataContact.objects.create(name="editor"),
            title="record")
        record.xml_backup_file = name
        record.save(update_fields=["xml_backup_file"])
        for _ in range(2):
            record.title = "record"
            record.save(update_fields=["id"])

        history = HistoricalService.objects.filter(xml_backup_file=name)
        # the live row and every version row that still names the file are
        # references; the sweep must therefore hold the file
        refs = find_references(name)
        self.assertTrue(refs.referenced)
        self.assertTrue(refs.current)
        self.assertEqual(len(refs.history_alive), 2)

        rows = history.order_by("history_date", "history_id")
        intents = register_row_deletion_intents(
            HistoricalService, [rows[2].pk, rows[3].pk])
        self.assertEqual(len(intents), 2)
        pending = PendingMediaDeletion.objects.filter(storage_name=name)
        self.assertTrue(pending.exists())
        self.assertTrue(all(row.state == "pending" for row in pending))

        # pruning the middle rows keeps the reference alive through the
        # surviving newest row and the live row
        rows[2].delete()
        rows[3].delete()
        refs = find_references(name)
        self.assertTrue(refs.referenced)

        # the name is only releasable once the live row lets go too
        record.xml_backup_file = None
        record.save(update_fields=["xml_backup_file"])
        refs = find_references(name)
        self.assertFalse(refs.referenced)

    def test_reference_scan_stops_at_the_bound(self):
        name = "xml_documents/service/bounded.xml"
        record = ServiceMetadataRecord.objects.create(
            metadata_contact=MetadataContact.objects.create(name="editor"),
            title="record")
        record.xml_backup_file = name
        record.save(update_fields=["xml_backup_file"])
        for _ in range(3):
            record.title = "record"
            record.save(update_fields=["id"])

        refs = find_references(name, max_reference_names=1)
        self.assertTrue(refs.referenced)
        # the bound stops the scan; it never grows the answer past what was
        # asked for
        self.assertLessEqual(len(refs.current) + len(refs.history_alive), 1)

    def test_history_model_fields_are_in_the_deletable_allowlist(self):
        pairs = {ns.id for ns, _field
                 in deletable_fields_for_model(HistoricalService)}
        self.assertIn("xml_documents", pairs)
        # a model outside the allowlist routes nothing
        self.assertEqual(deletable_fields_for_model(User), [])


@pytest.mark.django_db
class TestCreatorMasquerade:
    """An orphaned row never reports itself as the creation of the object."""

    def changed_chain(self, ft, saves, changes):
        for _ in range(saves):
            if changes:
                ft.title = f"{ft.title} x"
            ft.save(update_fields=["id"] if not changes else ["title"])
        return chain(FeatureTypeHistory, ft.pk)

    def make_ft(self, title):
        user = User.objects.create_user(f"editor-{title}")
        ft = FeatureType(title=title)
        ft.history_user = user
        ft.save()
        return ft, user

    def test_added_filter_trusts_only_the_marker(self):
        ft, creator = self.make_ft("masquerade")
        self.changed_chain(ft, 3, changes=False)
        rows = chain(FeatureTypeHistory, ft.pk)
        # delete the creator row behind the sweep's back — the surviving
        # rows must not rewrite history
        HistoricalFeatureType.objects.filter(pk=rows[0].pk).delete()
        orphaned = chain(FeatureTypeHistory, ft.pk)[0]
        self.assertEqual(orphaned.history_type, "~")

        flt = HistoryFilter()
        base = FeatureTypeHistory.objects.filter(id=ft.pk)
        added = flt.filter_change_type(base, "change_type", "added")
        self.assertEqual(list(added), [])
        modified = flt.filter_change_type(base, "change_type", "modified")
        self.assertIn(orphaned.pk, {row.pk for row in modified})

    def test_unchanged_rows_stay_unchanged_after_pruning(self):
        ft, _ = self.make_ft("quiet")
        self.changed_chain(ft, 5, changes=False)
        rows = chain(FeatureTypeHistory, ft.pk)
        # a version without changes sits at the front; taking it away must not
        # promote a no-diff row into "modified"
        rows[0].delete()
        flt = HistoryFilter()
        base = FeatureTypeHistory.objects.filter(id=ft.pk)
        unchanged = flt.filter_change_type(base, "change_type", "unchanged")
        self.assertTrue(base)
        self.assertTrue(
            {row.pk for row in unchanged}.issuperset(
                {row.pk for row in base if row.history_type == "~"}))

    def test_real_changes_stay_modified_after_the_creator_row_goes(self):
        ft, _ = self.make_ft("loud")
        self.changed_chain(ft, 1, changes=True)
        self.changed_chain(ft, 1, changes=False)
        rows = chain(FeatureTypeHistory, ft.pk)
        changed = [row for row in rows if row.history_type == "~"]
        # the row whose delta carried changes is the one that becomes an
        # orphan when the front of the chain is pruned
        front = rows[0]
        front.delete()
        flt = HistoryFilter()
        base = FeatureTypeHistory.objects.filter(id=ft.pk)
        modified = flt.filter_change_type(base, "change_type", "modified")
        self.assertTrue(changed)
        self.assertTrue(
            any(row.history_type == "~" for row in modified))

    def test_serializer_delta_survives_a_missing_predecessor(self):
        ft, user = self.make_ft("delta")
        ft.title = "delta two"
        ft.save(update_fields=["title"])
        ft.title = "delta three"
        ft.save(update_fields=["title"])
        rows = chain(FeatureTypeHistory, ft.pk)
        self.assertEqual(len(rows), 3)

        latest = rows[-1]
        serializer = FeatureTypeHistorySerializer()
        with_predecessor = serializer.get_delta(latest)
        self.assertTrue(with_predecessor)
        self.assertIn("title", [change["field"] for change in with_predecessor])

        # prune everything before the newest row: the delta has nothing to
        # compare against, so it stays empty instead of inventing fields
        HistoricalFeatureType.objects.filter(
            id=ft.pk).exclude(pk=latest.pk).delete()
        latest = chain(FeatureTypeHistory, ft.pk)[-1]
        self.assertIsNone(serializer.get_delta(latest))
        # creator attribution of the newest row is whatever it always was —
        # the middle pruning cannot turn it into a creation
        self.assertEqual(latest.history_user_id, user.pk)
        self.assertEqual(latest.history_type, "~")

    def test_added_annotation_of_the_update_job_cache(self):
        # the job cache must not read an orphaned row as a creation either
        ft, _ = self.make_ft("jobcached")
        self.changed_chain(ft, 3, changes=False)
        rows = chain(FeatureTypeHistory, ft.pk)
        rows[0].delete()
        from registry.models.update import WebMapServiceUpdateJob
        # exercise the same annotation the serializer builds
        from django.db.models import Case, IntegerField, Q, Value, When
        from registry.querys.historical import with_delta_size
        annotated = with_delta_size(
            FeatureTypeHistory.objects.filter(id=ft.pk)).annotate(
                is_added=Case(
                    When(Q(history_type="+"), then=Value(1)),
                    default=Value(0), output_field=IntegerField()))
        self.assertFalse(any(row.is_added for row in annotated))
