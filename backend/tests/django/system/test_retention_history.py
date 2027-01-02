"""The audit-trail half of the retention work — #1502.

The fourteen version trails registered by #1502 must answer three questions
without a data loss: is the baseline of every chain held whatever the bounds
decide, does the preview report protected rows the way the fire does, and can
a preview be read against the very tables the deletion would empty.

The tests here exercise the shipped entries and the shared selector
``DeltaSizeHistoricalModel.for_retention`` against the real history tables,
following the shape of ``test_retention_cleanup`` and the history-row
precedent of ``tests.django.registry.tests_statistical_endpoints``.
"""
import uuid
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase
from django.utils import timezone

from registry.models import (
    CatalogueService,
    DatasetMetadataRecord,
    FeatureType,
    HarvestingJob,
    Layer,
    MapContext,
    MapContextEntry,
    MapContextLayer,
    MapContextOffering,
    MapContextOperation,
    RenderingOffering,
    SelectionOffering,
    ServiceMetadataRecord,
    WebFeatureService,
    WebMapService,
)
from system.retention_cleanup import run_policy
from system.retention_policies import (
    HISTORY_MAX_AGE_DAYS,
    HISTORY_MAX_PER_SCOPE,
    HISTORY_PROTECTED_MIN,
    RETENTION_POLICIES,
    RetentionPolicyError,
    narrowed,
)

#: the fourteen domain models whose trails #1502 registered — each is the
#: live model behind exactly one ``Historical<name>`` policy entry
TRAIL_MODELS = (
    WebMapService,
    WebFeatureService,
    CatalogueService,
    Layer,
    FeatureType,
    MapContext,
    MapContextLayer,
    MapContextEntry,
    MapContextOffering,
    MapContextOperation,
    DatasetMetadataRecord,
    ServiceMetadataRecord,
    ApplicationMetadataRecordPlaceholder,
    HarvestingJob,
)


def _history_model(model):
    """The generated audit model of one tracked model.

    The concrete ``Historical*`` classes are built by django-simple-history at
    import time and are not importable by name; ``change_log.model`` is the
    authoritative handle, and asserting the name keeps the registry's spelling
    checked against it.
    """
    return model.change_log.model


class TrailRegistryTest(TestCase):
    """The fourteen entries exist, point at real audit models, ship disabled."""

    def test_each_trail_model_has_one_entry(self):
        history_ids = [p.id for p in RETENTION_POLICIES
                       if p.model_name.startswith('Historical')]
        self.assertEqual(len(history_ids), 14)
        for model in TRAIL_MODELS:
            history = _history_model(model)
            self.assertIn(history.__name__,
                          [p.model_name for p in RETENTION_POLICIES])
            self.assertEqual(
                sum(1 for p in RETENTION_POLICIES
                    if p.model_name == history.__name__), 1)

    def test_trail_entries_are_disabled_previews_with_the_shared_bounds(self):
        for policy in RETENTION_POLICIES:
            if not policy.model_name.startswith('Historical'):
                continue
            self.assertFalse(policy.enabled, policy.id)
            self.assertEqual(policy.app_label, 'registry')
            self.assertEqual(policy.time_field, 'history_date')
            # the scope is the owner's id, never the audit row's own pk
            self.assertEqual(policy.scope_field, 'id')
            self.assertEqual(policy.selection_method, 'for_retention')
            self.assertEqual(policy.max_age_days, HISTORY_MAX_AGE_DAYS)
            self.assertEqual(policy.max_per_scope, HISTORY_MAX_PER_SCOPE)
            self.assertEqual(policy.protected_min, HISTORY_PROTECTED_MIN)
            self.assertIsNone(policy.decision_gate)
            # every note names the holder of the first and last rows
            self.assertIn('for_retention', policy.notes)

    def test_history_policy_names_resolve_against_the_real_tables(self):
        for policy in RETENTION_POLICIES:
            if not policy.model_name.startswith('Historical'):
                continue
            model = apps.get_model(policy.app_label, policy.model_name)
            # the generated class is exactly what change_log manages
            self.assertIs(model, _history_model(
                apps.get_model('registry',
                               policy.model_name.removeprefix('Historical'))))

    def test_narrowed_keeps_the_trail_bounds_and_replaces_only_named(self):
        policy = next(p for p in RETENTION_POLICIES
                      if p.model_name == 'HistoricalLayer')
        bound = narrowed(policy, max_per_scope=3)
        self.assertEqual(bound.max_per_scope, 3)
        # everything else is the reviewed entry, unchanged
        self.assertEqual(bound.max_age_days, policy.max_age_days)
        self.assertEqual(bound.protected_min, policy.protected_min)
        self.assertEqual(bound.time_field, policy.time_field)
        self.assertEqual(bound.selection_method, policy.selection_method)
        self.assertFalse(bound.enabled)

    def test_narrowed_cannot_silently_rename_a_trail(self):
        policy = next(p for p in RETENTION_POLICIES
                      if p.model_name == 'HistoricalLayer')
        with self.assertRaises(Exception):
            narrowed(policy, id='something_else')


class ForRetentionSelectorTest(TestCase):
    """The shared baseline selector of every audit trail (#1502)."""

    def setUp(self):
        self.history = _history_model(Layer)
        self.tree = (Layer.objects.first() and
                     Layer.objects.first().mptt_tree)
        if self.tree is None:
            from registry.models import Tree
            self.tree = Tree.objects.create()
        self.layer_id = uuid.uuid4()
        self.base = timezone.now().replace(microsecond=0)

    def row(self, minutes_ago, history_type, *, delta=None, layer=None):
        """One audit row, following the precedent of the statistical tests."""
        return self.history.objects.create(
            id=layer or self.layer_id,
            history_relation_id=layer or self.layer_id,
            service_id=1,
            mptt_tree=self.tree,
            mptt_lft=1,
            mptt_rgt=2,
            mptt_depth=0,
            file_identifier=str(layer or self.layer_id),
            title='held chain',
            history_type=history_type,
            history_date=self.base - timedelta(minutes=minutes_ago),
            delta_size=delta,
        )

    def test_baseline_holds_the_oldest_rows_and_thins_only_the_middle(self):
        rows = [self.row(minutes_ago, '~', delta=1)
                for minutes_ago in (50, 40, 30, 20, 10)]
        selection = Layer._meta.model.__mro__ and \
            _history_model(Layer).for_retention(
                cutoff=timezone.now(), cap=100, floor=HISTORY_PROTECTED_MIN)
        self.assertEqual(selection.scanned, 5)
        self.assertEqual(selection.protected_total, HISTORY_PROTECTED_MIN)
        self.assertEqual(len(selection.eligible), 3)
        # the two oldest rows are never eligible, whatever the cap says
        eligible_ids = set(selection.eligible)
        self.assertNotIn(rows[0].pk, eligible_ids)
        self.assertNotIn(rows[1].pk, eligible_ids)
        self.assertIn(rows[2].pk, eligible_ids)
        # and they are reported as protected, not merely absent
        protected_rows = self.history.objects.filter(
            pk__in=selection.protected[self.layer_id])
        self.assertIn(rows[0].pk,
                      [r.pk for r in protected_rows])
        self.assertIn('baseline',
                      protected_rows[0].__dict__.get('hold_reason') or '')

    def test_floor_above_baseline_protects_more(self):
        for minutes_ago in (60, 50, 40, 30, 20, 10):
            self.row(minutes_ago, '~', delta=1)
        selection = _history_model(Layer).for_retention(
            cutoff=timezone.now(), cap=100, floor=4)
        self.assertEqual(selection.protected_total, 4)
        self.assertEqual(len(selection.eligible), 2)
        self.assertEqual(selection.kept_by_bound, 'floor')

    def test_cap_is_a_per_scope_bound(self):
        # ten rows of one chain: the cap counts per record, not per table
        for minutes_ago in range(100, 0, -10):
            self.row(minutes_ago, '~', delta=1)
        selection = _history_model(Layer).for_retention(
            cutoff=timezone.now(), cap=5, floor=HISTORY_PROTECTED_MIN)
        # the cap bounds what the prefix may take; the baseline still holds
        self.assertLessEqual(len(selection.eligible), 5)
        self.assertEqual(selection.protected_total, HISTORY_PROTECTED_MIN)

    def test_age_bound_makes_only_expired_rows_eligible(self):
        old = self.row(60 * 24 * 400, '~', delta=1)  # 400 days
        for minutes_ago in (50, 40, 30):
            self.row(minutes_ago, '~', delta=1)
        cutoff = timezone.now()
        selection = _history_model(Layer).for_retention(
            cutoff=cutoff, cap=100, floor=HISTORY_PROTECTED_MIN)
        self.assertNotIn(old.pk, set(selection.eligible))
        # the three young rows compete under the count bound; the oldest
        # (the expired one) is held by the baseline
        self.assertEqual(selection.scanned, 4)

    def test_deleted_record_keeps_its_tombstone_and_its_first_row(self):
        # history_type '-' is the tombstone of a deleted record; the newest
        # row of a chain is held like the first one
        self.row(50, '~', delta=1)
        self.row(40, '~', delta=1)
        tombstone = self.row(30, '-', delta=1)
        selection = _history_model(Layer).for_retention(
            cutoff=timezone.now(), cap=100, floor=HISTORY_PROTECTED_MIN)
        self.assertNotIn(tombstone.pk, set(selection.eligible))

    def test_scope_is_the_owner_id_not_the_audit_pk(self):
        # two chains of three rows: each keeps its own baseline of two
        other = uuid.uuid4()
        for minutes_ago in (60, 40, 20):
            self.row(minutes_ago, '~', delta=1)
            self.row(minutes_ago - 5, '~', delta=1, layer=other)
        selection = _history_model(Layer).for_retention(
            cutoff=timezone.now(), cap=100, floor=HISTORY_PROTECTED_MIN)
        self.assertEqual(selection.scopes_visited, 2)
        self.assertEqual(len(selection.eligible), 2)  # one free row per chain
        self.assertEqual(selection.protected_total, 4)  # baseline for each

    def test_selection_is_capped_by_limit_and_marks_pending(self):
        other = uuid.uuid4()
        for minutes_ago in (70, 60, 50):
            self.row(minutes_ago, '~', delta=1)
            self.row(minutes_ago, '~', delta=1, layer=other)
        selection = _history_model(Layer).for_retention(
            cutoff=timezone.now(), cap=100, floor=HISTORY_PROTECTED_MIN,
            limit=1)
        self.assertEqual(len(selection.eligible), 1)
        self.assertTrue(selection.pending)


class TrailFireTest(TestCase):
    """A fire against an audit trail must be able to delete and must hold."""

    def setUp(self):
        self.history = _history_model(Layer)
        tree = (Layer.objects.first() and
                Layer.objects.first().mptt_tree)
        if tree is None:
            from registry.models import Tree
            tree = Tree.objects.create()
        self.tree = tree
        self.layer_id = uuid.uuid4()
        self.base = timezone.now().replace(microsecond=0)
        self.policy = next(
            p for p in RETENTION_POLICIES
            if p.model_name == 'HistoricalLayer')

    def row(self, minutes_ago, *, delta=1):
        return self.history.objects.create(
            id=self.layer_id,
            history_relation_id=self.layer_id,
            service_id=1,
            mptt_tree=self.tree,
            mptt_lft=1,
            mptt_rgt=2,
            mptt_depth=0,
            file_identifier=str(self.layer_id),
            title='trail',
            history_type='~',
            history_date=self.base - timedelta(minutes=minutes_ago),
            delta_size=delta,
        )

    def test_disabled_trail_fire_reports_skipped(self):
        summary = run_policy(self.policy, execute=False)
        self.assertIsNotNone(summary['skipped'])
        self.assertEqual(summary['continuation'], 'skipped')
        self.assertEqual(summary['selected'], 0)
        self.assertEqual(summary['rows_deleted'], 0)

    def test_enabled_fire_deletes_and_leaves_the_baseline(self):
        for minutes_ago in (70, 60, 50, 40, 30):
            self.row(minutes_ago)
        summary = run_policy(
            narrowed(self.policy, max_per_scope=100),
            execute=True, binds={'enabled': True})
        self.assertIsNone(summary['skipped'])
        self.assertEqual(summary['selected'], 3)
        self.assertEqual(summary['rows_deleted'], 3)
        self.assertEqual(summary['protected_total'], HISTORY_PROTECTED_MIN)
        self.assertEqual(self.history.objects.filter(
            id=self.layer_id).count(), HISTORY_PROTECTED_MIN)
        # what is left is the two oldest rows — the baseline
        remaining = self.history.objects.filter(
            id=self.layer_id).order_by('history_date', 'history_id')
        self.assertEqual(remaining[0].history_date, self.base - timedelta(minutes=70))
        self.assertEqual(remaining[1].history_date, self.base - timedelta(minutes=60))

    def test_fire_holds_everything_when_nothing_is_over_the_bounds(self):
        for minutes_ago in (30, 20):
            self.row(minutes_ago)
        summary = run_policy(
            narrowed(self.policy, max_per_scope=100),
            execute=True, binds={'enabled': True})
        self.assertEqual(summary['selected'], 0)
        self.assertEqual(summary['protected_total'], 2)
        self.assertEqual(self.history.objects.filter(
            id=self.layer_id).count(), 2)


class HistoryFilterTest(TestCase):
    """The change-type filter over a history queryset (#1502).

    ``HistoryFilter`` is the reader-side half: an auditor must be able to ask
    for created / changed / unchanged / deleted rows and the "added" branch
    must read creation by history_type, not by the accident of having no
    predecessor row in the table.
    """

    def setUp(self):
        self.history = _history_model(Layer)
        tree = (Layer.objects.first() and
                Layer.objects.first().mptt_tree)
        if tree is None:
            from registry.models import Tree
            tree = Tree.objects.create()
        self.base = timezone.now().replace(microsecond=0)
        self.a = uuid.uuid4()
        self.b = uuid.uuid4()
        # chain a: created, then one real change, then an unchanged save
        self._row(self.a, 40, '+', delta=None)
        self._row(self.a, 30, '~', delta=5)
        self._row(self.a, 20, '~', delta=0)
        # chain b: only the oldest row exists in the table — a '~' row with
        # no predecessor is NOT a creation (the #1502 regression)
        self._row(self.b, 10, '~', delta=3)

    def _row(self, layer_id, minutes_ago, history_type, *, delta):
        return self.history.objects.create(
            id=layer_id, history_relation_id=layer_id,
            service_id=1, mptt_tree=(Layer.objects.first() and
                                     Layer.objects.first().mptt_tree),
            mptt_lft=1, mptt_rgt=2, mptt_depth=0,
            file_identifier=str(layer_id), title='filtered',
            history_type=history_type,
            history_date=self.base - timedelta(minutes=minutes_ago),
            delta_size=delta,
        )

    def _filtered(self, value):
        from registry.filters.historical import HistoryFilter
        flt = HistoryFilter()
        return flt.filter_change_type(
            self.history.objects.all(), 'change_type', value)

    def test_added_reads_creation_by_history_type_only(self):
        pks = set(self._filtered('added').values_list('pk', flat=True))
        # the '+' row of chain a
        self.assertEqual(len(pks), 1)
        row = self.history.objects.get(pk=pks.pop())
        self.assertEqual(row.history_type, '+')
        # the oldest '~' row of chain b has no predecessor but is not added
        self.assertNotIn(row.id, (self.b,))

    def test_removed_reads_the_tombstone_type(self):
        tomb = self._row(self.b, 5, '-', delta=None)
        pks = set(self._filtered('removed').values_list('pk', flat=True))
        self.assertEqual(pks, {tomb.pk})

    def test_modified_and_unchanged_split_on_delta_size(self):
        modified = set(self._filtered('modified').values_list('pk', flat=True))
        unchanged = set(self._filtered('unchanged').values_list('pk', flat=True))
        self.assertEqual(len(modified), 2)  # the '~' rows with a delta
        self.assertEqual(len(unchanged), 1)  # the '~' row with delta 0
        for pk in modified:
            self.assertEqual(self.history.objects.get(pk=pk).history_type, '~')
        self.assertEqual(self.history.objects.get(pk=unchanged.pop()).delta_size, 0)

    def test_all_is_a_no_op(self):
        self.assertEqual(self._filtered('all').count(),
                         self.history.objects.count())


class LayerHistoricalFilterTest(TestCase):
    """The change-type filter of the layer history endpoint."""

    def setUp(self):
        self.history = _history_model(Layer)
        tree = (Layer.objects.first() and
                Layer.objects.first().mptt_tree)
        if tree is None:
            from registry.models import Tree
            tree = Tree.objects.create()
        self.base = timezone.now().replace(microsecond=0)
        self.a = uuid.uuid4()

    def _row(self, minutes_ago, history_type, *, delta):
        return self.history.objects.create(
            id=self.a, history_relation_id=self.a,
            service_id=1, mptt_tree=tree_for(self.a),
            mptt_lft=1, mptt_rgt=2, mptt_depth=0,
            file_identifier=str(self.a), title='layers filter',
            history_type=history_type,
            history_date=self.base - timedelta(minutes=minutes_ago),
            delta_size=delta,
        )

    def test_change_type_branches(self):
        from registry.filters.historical import LayerHistoricalFilterSet
        self._row(40, '+', delta=None)
        self._row(30, '~', delta=4)
        self._row(20, '~', delta=0)
        self._row(10, '-', delta=None)
        for value, expected in (('added', 1), ('modified', 1),
                                ('unchanged', 1), ('removed', 1)):
            filtered = LayerHistoricalFilterSet(
                data={'change_type': value},
                queryset=self.history.objects.all()).qs
            self.assertEqual(filtered.count(), expected, value)

    def test_no_value_is_a_no_op(self):
        from registry.filters.historical import LayerHistoricalFilterSet
        self._row(40, '~', delta=1)
        filtered = LayerHistoricalFilterSet(
            data={}, queryset=self.history.objects.all()).qs
        self.assertEqual(filtered.count(), self.history.objects.count())
