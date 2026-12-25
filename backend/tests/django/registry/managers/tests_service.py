"""The proxy read plan of a web map service (#2320).

The security proxy answers ``GetCapabilities`` by rendering the service from
the database, and the mapper reads the mime types of every operation url while
doing so (``registry.mappers.parsers.wms.reverse_parse_operation_urls``). The
read plan behind that render is ``WebMapServiceQuerySet.prefetch_whole_service``,
whose WFS counterpart already names ``operation_urls__mime_types``. This pins
that the WMS plan covers the relation too, so the render costs no statement of
its own per operation url.
"""
from django.test import TestCase
from registry.models.service import WebMapService

from tests.django.utils import QueryPlanMixin


class PrefetchWholeServiceTest(QueryPlanMixin, TestCase):
    """the statements the proxy read plan of a web map service answers with"""

    fixtures = ['test_users.json', 'test_keywords.json', 'test_wms.json']

    # the fixture service carries three operation urls over three distinct
    # mime types (four assignments), which is the shape the render of #2320
    # reads row by row
    SERVICE_PK = "cd16cc1f-3abb-4625-bb96-fbe80dbe23e3"

    def test_the_plan_reads_the_mime_types_of_the_operation_urls(self):
        """rendering every operation url costs no statement of its own"""
        service = WebMapService.objects.prefetch_whole_service().get(
            pk=self.SERVICE_PK)
        # the rows are there and carry mime types, so the measurement below
        # cannot pass vacuously
        self.assertEqual(service.operation_urls.count(), 3)
        self.assertEqual(
            sum(op.mime_types.count() for op in service.operation_urls.all()),
            4)
        _, sqls = self.measure(
            lambda: [list(op.mime_types.all())
                     for op in service.operation_urls.all()])
        self.assertEqual(sqls, [])
