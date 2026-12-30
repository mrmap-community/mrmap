import unittest
from datetime import datetime, timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from registry.models import (CatalogueService, DatasetMetadataRecord, Layer,
                             WebFeatureService, WebMapService,
                             WebMapServiceUpdateJob)
from registry.serializers.update import WebMapServiceUpdateJobSerializer

JSONAPI = 'application/vnd.api+json'

START = datetime(2026, 3, 1, 12, 0, 0)
DAY = timedelta(days=1)

ADDED = ['A layer added by the update',
         'Another layer added by the update',
         'A third layer added by the update']
UNCHANGED = ['A layer the update left alone',
             'Another layer the update left alone']
CHANGED = ['A layer the update changed',
           'Another layer the update changed']
DELETED = ['A layer the update deleted',
           'Another layer the update deleted']


def _reason(job):
    """The reason an update run leaves on each audit row it writes."""
    return f'updatejob_id: {job.pk}'


def _audit_row(layer, job, history_type, day, *, delta=None):
    """One audit row of a layer, tagged with the reason of an update run."""
    values = {
        'id': layer.pk,
        'history_relation_id': layer.pk,
        'service_id': layer.service_id,
        'mptt_tree': layer.mptt_tree,
        'mptt_lft': 1,
        'mptt_rgt': 2,
        'mptt_depth': 0,
        'title': layer.title,
        'history_type': history_type,
        'history_change_reason': _reason(job),
        'history_date': day,
    }
    if delta is not None:
        values['delta_size'] = delta
    return Layer.change_log.model.objects.create(**values)


class UpdateJobLayerAggregatesSerializerTest(TestCase):
    """The per job aggregate of added, changed, unchanged and deleted layers.

    Read directly of the serializer, which is how a detail request without the
    view's prefill answers — and the one place where the counts are taken over
    the whole audit table, so this is where a thinned trail (rows of the same
    chain removed, #1502) could quietly inflate "added".
    """

    def test_counts_layers_by_their_markers(self):
        """Added is '+', changed is '~' with a delta, unchanged is '~' without."""
        tree = Layer.objects.create(title='holder').mptt_tree
        added = [Layer.objects.create(title=title, mptt_tree=tree)
                 for title in ADDED]
        unchanged = [Layer.objects.create(title=title, mptt_tree=tree)
                     for title in UNCHANGED]
        changed = [Layer.objects.create(title=title, mptt_tree=tree)
                   for title in CHANGED]
        deleted = [Layer.objects.create(title=title, mptt_tree=tree)
                   for title in DELETED]

        rows = ([(layer, '+', None) for layer in added]
                + [(layer, '~', None) for layer in unchanged]
                + [(layer, '~', 1024) for layer in changed]
                + [(layer, '-', None) for layer in deleted])
        for index, (layer, history_type, delta) in enumerate(rows):
            Layer.change_log.model.objects.create(
                id=layer.pk, history_relation_id=layer.pk,
                mptt_tree=layer.mptt_tree, mptt_lft=1, mptt_rgt=2,
                mptt_depth=0,
                title=layer.title,
                history_type=history_type,
                delta_size=delta,
                history_date=START + timedelta(minutes=index))

        serializer = WebMapServiceUpdateJobSerializer()
        aggregates = serializer._layer_change_aggregates()
        self.assertEqual(3, aggregates['added'])
        self.assertEqual(2, aggregates['changed'])
        self.assertEqual(2, aggregates['unchanged'])
        self.assertEqual(2, aggregates['deleted'])

    def test_oldest_row_of_a_thinned_chain_is_not_read_as_created(self):
        """A '~' row whose chain lost its earlier rows stays changed or unchanged.

        The regression of #1502: while the aggregate asked whether a row has a
        predecessor instead of what simple_history marked it, retention of an
        audit trail (#1498) turned the oldest surviving row of a layer into a
        phantom creation.
        """
        layer = Layer.objects.create(
            title='a layer whose early versions were retained away',
            mptt_tree=Layer.objects.create(title='holder').mptt_tree)
        # two '~' rows survive; their predecessor rows are gone, as after a
        # bounded retention left only the floor of the chain standing
        Layer.change_log.model.objects.create(
            id=layer.pk, history_relation_id=layer.pk,
            mptt_tree=layer.mptt_tree, mptt_lft=1, mptt_rgt=2, mptt_depth=0,
            title=layer.title, history_type='~',
            history_date=START)
        Layer.change_log.model.objects.create(
            id=layer.pk, history_relation_id=layer.pk,
            mptt_tree=layer.mptt_tree, mptt_lft=1, mptt_rgt=2, mptt_depth=0,
            title=layer.title, history_type='~', delta_size=2048,
            history_date=START + DAY)

        aggregates = WebMapServiceUpdateJobSerializer()._layer_change_aggregates()
        self.assertEqual(0, aggregates['added'])
        self.assertEqual(1, aggregates['changed'])
        self.assertEqual(1, aggregates['unchanged'])
        self.assertEqual(0, aggregates['deleted'])

    def test_counts_are_cached_per_serialized_job(self):
        """The aggregate is read of a job once, whatever asks for it after."""
        Layer.change_log.model.objects.create(
            id=uuid4(), history_relation_id=None,
            history_type='+', history_date=START)

        serializer = WebMapServiceUpdateJobSerializer()
        aggregates = serializer._layer_change_aggregates()
        self.assertEqual(1, aggregates['added'])

        # the prefill path lays a different answer on the instance; the cache
        # attribute is the only thing the getters and the method read after
        setattr(serializer, '_layer_change_aggregates_cache',
                {'added': 7, 'changed': 0, 'unchanged': 0, 'deleted': 0})
        self.assertEqual(7, serializer._layer_change_aggregates()['added'])


class UpdateJobLayerAggregatesEndpointTest(TestCase):
    """The counts answered over the API of the update jobs of a service."""

    fixtures = ["test_users.json", "test_keywords.json", "test_crs.json",
                "test_wms.json", "test_wfs.json", "test_datasetmetadata.json",
                "test_csw.json"]

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.get(username='admin')

    def setUp(self):
        self.client.force_authenticate(user=self.user)
        self.service = WebMapService.objects.first()
        self.assertIsNotNone(self.service, 'the fixtures need a wms')

    def list_url(self):
        return reverse('registry:webmapserviceupdatejob-list')

    def detail_url(self, job):
        return reverse('registry:webmapserviceupdatejob-detail',
                       kwargs={'pk': job.pk})

    def get(self, url, params=None):
        response = self.client.get(url, params or {}, HTTP_ACCEPT=JSONAPI)
        self.assertEqual(response.status_code, 200, response.content)
        return response

    def new_layer(self, title):
        return Layer.objects.create(
            service=self.service,
            title=title,
            identifier=title.lower().replace(' ', '-'),
            mptt_lft=1, mptt_rgt=2, mptt_depth=0)

    def attributes_of(self, resource):
        return resource['attributes']

    def count_keys(self):
        return ('addedLayers', 'changedLayers', 'unchangedLayers',
                'deletedLayers')

    def test_job_without_history_reads_zero(self):
        """A job without audit rows of its own answers zeroes, not omissions."""
        job = WebMapServiceUpdateJob.objects.create(service=self.service)
        resource = self.get(self.list_url()).json()['data'][0]
        self.assertEqual(
            {'addedLayers': 0, 'changedLayers': 0, 'unchangedLayers': 0,
             'deletedLayers': 0},
            {key: self.attributes_of(resource)[key] for key in
             self.count_keys()})
        self.assertIsNotNone(job.pk)

    def _lay_history(self, job):
        """The audit rows of one update run: 3 added, 2 changed, 2, 2."""
        kinds = ([(self.new_layer(title), '+', None) for title in ADDED]
                 + [(self.new_layer(title), '~', 512) for title in CHANGED]
                 + [(self.new_layer(title), '~', None) for title in UNCHANGED]
                 + [(self.new_layer(title), '-', None) for title in DELETED])
        for index, (layer, history_type, delta) in enumerate(kinds):
            _audit_row(layer, job, history_type,
                       START + timedelta(minutes=index), delta=delta)

    def test_list_counts_the_run_by_reason(self):
        """Only the rows of an update run's own reasons build its counts."""
        job = WebMapServiceUpdateJob.objects.create(service=self.service)
        self._lay_history(job)
        resource = self.get(self.list_url()).json()['data'][0]
        self.assertEqual(
            {'addedLayers': 3, 'changedLayers': 2, 'unchangedLayers': 2,
             'deletedLayers': 2},
            {key: self.attributes_of(resource)[key] for key in
             self.count_keys()})

    def test_detail_counts_like_the_list(self):
        """Both routes of a job answer the same four counts."""
        job = WebMapServiceUpdateJob.objects.create(service=self.service)
        self._lay_history(job)
        attributes = self.get(self.detail_url(job)).json()['data']['attributes']
        self.assertEqual(
            {'addedLayers': 3, 'changedLayers': 2, 'unchangedLayers': 2,
             'deletedLayers': 2},
            {key: attributes[key] for key in self.count_keys()})

    def test_rows_of_another_reason_stay_out(self):
        """Rows not written by this update run do not enter its counts."""
        job = WebMapServiceUpdateJob.objects.create(service=self.service)
        self._lay_history(job)
        foreign = self.new_layer('a row of another reason entirely')
        Layer.change_log.model.objects.create(
            id=foreign.pk, history_relation_id=foreign.pk,
            service_id=self.service.pk,
            mptt_lft=1, mptt_rgt=2, mptt_depth=0,
            title=foreign.title,
            history_type='+', history_change_reason='something else',
            history_date=START + DAY)
        resource = self.get(self.list_url()).json()['data'][0]
        attributes = self.attributes_of(resource)
        self.assertEqual(3, attributes['addedLayers'])
        self.assertEqual(2, attributes['changedLayers'])

    def test_prefill_lays_the_aggregates_on_the_job(self):
        """The view's prefill answers from the run's rows, both routes alike."""
        job = WebMapServiceUpdateJob.objects.create(service=self.service)
        self._lay_history(job)
        listed = self.get(self.list_url()).json()['data']
        detailed = self.get(self.detail_url(job)).json()['data']
        self.assertEqual(
            {key: self.attributes_of(listed[0])[key]
             for key in self.count_keys()},
            {key: detailed['attributes'][key] for key in self.count_keys()})


class HistoricalChangeTypeFilterTest(TestCase):
    """The change_type filters answer markers, not the accident of thinning."""

    def _layers(self, titles):
        tree = Layer.objects.create(title='filter holder').mptt_tree
        return [Layer.objects.create(title=title, mptt_tree=tree)
                for title in titles]

    def _rows(self, layer, types, *, start=0):
        """Rows of one chain with distinct dates, oldest first."""
        rows = []
        for offset, history_type in enumerate(types):
            rows.append(Layer.change_log.model.objects.create(
                id=layer.pk, history_relation_id=layer.pk,
                mptt_tree=layer.mptt_tree, mptt_lft=1, mptt_rgt=2,
                mptt_depth=0,
                title=layer.title,
                history_type=history_type,
                history_date=START + timedelta(minutes=start + offset)))
        return rows

    def test_history_filter_added_is_the_marker_only(self):
        """'added' answers the '+' marker, never a row missing a predecessor."""
        from registry.filters.historical import HistoryFilter

        created, thinned = self._layers(
            ['a created layer', 'a layer whose first row was retained'])
        self._rows(created, ['+'])
        # a '~' row whose earlier rows are gone reads changed, not created
        self._rows(thinned, ['~', '~'])

        filtered = HistoryFilter().filter_change_type(
            Layer.change_log.all(), 'change_type', 'added')
        self.assertEqual(
            {row.history_id for row in filtered},
            {row.history_id for row in created})

    def test_history_filter_modified_and_unchanged_split_by_delta(self):
        """'modified' is a row carrying a delta, 'unchanged' is one without."""
        from registry.filters.historical import HistoryFilter

        layer, = self._layers(['a layer with both kinds of rows'])
        unchanged, modified = self._rows(layer, ['~', '~'])
        modified.delta_size = 4096
        modified.save()

        filtered = HistoryFilter().filter_change_type(
            Layer.change_log.all(), 'change_type', 'modified')
        self.assertEqual([modified.history_id],
                         [row.history_id for row in filtered])
        filtered = HistoryFilter().filter_change_type(
            Layer.change_log.all(), 'change_type', 'unchanged')
        self.assertEqual([unchanged.history_id],
                         [row.history_id for row in filtered])

    def test_history_filter_removed_is_the_deletion_marker(self):
        """Only the tombstone of a chain is 'removed'."""
        from registry.filters.historical import HistoryFilter

        layer, = self._layers(['a deleted layer'])
        self._rows(layer, ['+', '~', '-'])

        filtered = HistoryFilter().filter_change_type(
            Layer.change_log.all(), 'change_type', 'removed')
        self.assertEqual(1, filtered.count())
        self.assertEqual('-', filtered.first().history_type)

    def test_history_filter_all_keeps_everything_and_no_op_passes_through(self):
        """'all' and an empty value answer the whole trail untouched."""
        from registry.filters.historical import HistoryFilter

        layer, = self._layers(['a layer with a full trail'])
        self._rows(layer, ['+', '~', '-', '~'])

        history = Layer.change_log.all()
        self.assertEqual(4, HistoryFilter().filter_change_type(
            history, 'change_type', 'all').count())
        self.assertEqual(4, HistoryFilter().filter_change_type(
            history, 'change_type', '').count())
        self.assertEqual(4, HistoryFilter().filter_change_type(
            history, 'change_type', None).count())


class LayerHistoricalFilterSetTest(TestCase):
    """The change_type filter of the layer history route of a running job."""

    fixtures = ["test_users.json", "test_keywords.json", "test_crs.json",
                "test_wms.json", "test_wfs.json", "test_datasetmetadata.json",
                "test_csw.json"]

    def test_change_type_narrows_the_layer_trail_by_marker(self):
        """The filter answers markers even when a chain lost its rows."""
        from registry.filters.historical import LayerHistoricalFilterSet

        service = WebMapService.objects.first()
        self.assertIsNotNone(service, 'the fixtures need a wms')
        created = Layer.objects.create(
            service=service, title='a created layer',
            identifier='a-created-layer', mptt_lft=1, mptt_rgt=2,
            mptt_depth=0)
        thinned = Layer.objects.create(
            service=service, title='a thinned layer',
            identifier='a-thinned-layer', mptt_lft=1, mptt_rgt=2,
            mptt_depth=0)
        Layer.change_log.model.objects.create(
            id=created.pk, history_relation_id=created.pk,
            service_id=service.pk,
            mptt_lft=1, mptt_rgt=2, mptt_depth=0,
            title=created.title, history_type='+',
            history_date=START)
        # '~' without delta -> unchanged; '~' with delta -> modified
        Layer.change_log.model.objects.create(
            id=thinned.pk, history_relation_id=thinned.pk,
            service_id=service.pk,
            mptt_lft=1, mptt_rgt=2, mptt_depth=0,
            title=thinned.title, history_type='~', delta_size=None,
            history_date=START)
        Layer.change_log.model.objects.create(
            id=thinned.pk, history_relation_id=thinned.pk,
            service_id=service.pk,
            mptt_lft=1, mptt_rgt=2, mptt_depth=0,
            title=thinned.title, history_type='~', delta_size=8192,
            history_date=START + DAY)

        def filtered(value):
            filterset = LayerHistoricalFilterSet(
                data={'change_type': value},
                queryset=Layer.change_log.all())
            return sorted(
                (row.id, row.history_type, row.delta_size)
                for row in filterset.qs)

        # "added" of this filter intentionally includes a row without a
        # predecessor row; that is the documented behaviour of the route
        added = filtered('added')
        self.assertIn((created.pk, '+', None), added)
        self.assertEqual(1, len([r for r in added if r[0] == created.pk]))

        unchanged = filtered('unchanged')
        self.assertEqual([(thinned.pk, '~', None)], unchanged)

        modified = filtered('modified')
        self.assertEqual([(thinned.pk, '~', 8192)], modified)

        # an empty value is a no-op, as every other filter of the route
        everything = filtered('')
        self.assertEqual(4, len(everything))


if __name__ == '__main__':
    unittest.main()
