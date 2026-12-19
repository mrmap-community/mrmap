from django.test import TestCase
from registry.models.service import FeatureType, Layer
from tests.django.registry.tests_query_performance import SERVICES, \
    QueryMeasurementMixin


class ElementServiceFilterTest(QueryMeasurementMixin, TestCase):
    """The lists of layers and of feature types scope their rows to the service
    they are opened from - the parent service column of both lists filters by
    it, which the feature types only answered since the redesign of their list
    (#676). The search and the sort of the lists are the answer of the
    viewsets and not of this filter, so only the scoping is asked here."""

    fixtures = SERVICES

    def test_layers_filter_by_parent_service(self):
        self._assert_filters_by_service(Layer, 'layers')

    def test_feature_types_filter_by_parent_service(self):
        self._assert_filters_by_service(FeatureType, 'featuretypes')

    def _assert_filters_by_service(self, model, endpoint):
        """only the rows of the filtered service are answered"""
        service = self._service_with_elements(model)
        status, body, _ = self.request(
            f'/api/registry/{endpoint}', user='user',
            **{'filter[service]': str(service.pk)})
        self.assertEqual(status, 200)
        expected = set(
            str(pk) for pk in model.objects.filter(
                service=service).values_list('pk', flat=True))
        self.assertTrue(expected)
        self.assertEqual(set(self.ids_of(body)), expected)

    def test_layers_answer_nothing_for_a_service_without_any(self):
        self._assert_nothing_for_service_without_elements(
            Layer, 'layers')

    def test_feature_types_answer_nothing_for_a_service_without_any(self):
        self._assert_nothing_for_service_without_elements(
            FeatureType, 'featuretypes')

    def _assert_nothing_for_service_without_elements(self, model, endpoint):
        """a service of the same kind which has no element of this kind at all
        is answered empty - the filter narrows to the relation and does not
        fall back to the rows of other services"""
        service = model.objects.select_related('service').first()
        self.assertIsNotNone(service)
        empty_service = service.service.__class__.objects.exclude(
            pk__in=model.objects.values_list('service', flat=True)).first()
        if empty_service is None:
            self.skipTest(f'no {service.service.__class__.__name__} without '
                          f'a {model.__name__} in the fixtures')
        status, body, _ = self.request(
            f'/api/registry/{endpoint}', user='user',
            **{'filter[service]': str(empty_service.pk)})
        self.assertEqual(status, 200)
        self.assertEqual(self.ids_of(body), [])

    def _service_with_elements(self, model):
        """the service of the first element, so the filtered answer must hold
        at least its row"""
        element = model.objects.select_related('service').order_by('pk').first()
        self.assertIsNotNone(element, f'fixtures answer no {model.__name__}')
        return element.service
