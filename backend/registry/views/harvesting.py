from datetime import timedelta

from camel_converter import to_snake
from django.db.models import Case, Count, F, Prefetch, Q, Sum, When
from django.db.models.expressions import ExpressionWrapper
from django.db.models.fields import DurationField, FloatField
from django.db.models.functions import Coalesce
from django.db.models.sql.constants import LOUTER
from django_cte import CTE, with_cte
from extras.permissions import DjangoObjectPermissionsOrAnonReadOnly
from extras.viewsets import (NestedModelViewSet, PreloadNotIncludesMixin,
                             SerializerClassesMixin, SparseFieldMixin)
from notify.models import BackgroundProcess
from notify.permissions import CanRetryRegistrationReference
from registry.enums.harvesting import CollectingStatenEnum, HarvestingPhaseEnum
from registry.expressions.durations import DurationSeconds
from registry.filters.harvesting import (HarvestingJobFilterSet,
                                         HarvestingLogFilterSet)
from registry.filters.scheduling import NextRunOrderingFilter
from registry.filters.search import SearchVectorSearchFilter
from registry.managers.harvesting import (METADATA_RECORD_COUNTS,
                                          RUN_PROGRESS_FIELDS,
                                          metadata_count_annotation,
                                          metadata_count_range)
from registry.models.harvest import (HarvestedMetadataRelation, HarvestingJob,
                                     HarvestingLog, PeriodicHarvestingJob,
                                     TemporaryMdMetadataFile)
from registry.models.metadata import (ApplicationMetadataRecord, DatasetMetadataRecord,
                                      Keyword, Language, ServiceMetadataRecord)
from registry.models.monitoring import CatalogueServiceMonitoringSetting
from registry.models.service import CatalogueServiceOperationUrl
from registry.serializers.harvesting import (
    CreateHarvestingJobSerializer, HarvestedMetadataRelationSerializer,
    HarvestingJobSerializer, HarvestingLogListSerializer,
    HarvestingLogSerializer, PeriodicHarvestingJobSerializer,
    TemporaryMdMetadataFileSerializer)
from registry.views.schedule_warnings import ScheduleWarningsViewsetMixin
from rest_framework.filters import OrderingFilter
from rest_framework_json_api.django_filters.backends import DjangoFilterBackend
from rest_framework_json_api.filters import (IncludedResourcesFilter,
                                             QueryParameterValidationFilter)
from rest_framework_json_api.views import ModelViewSet

DEFAULT_HARVESTED_DATASET_METADATA_PREFETCHES = [
    Prefetch(
        "harvested_dataset_metadata",
        queryset=HarvestedMetadataRelation.objects.filter(
            collecting_state=CollectingStatenEnum.NEW.value).only("id"),
        to_attr="new_dataset_metadata"
    ),
    Prefetch(
        "harvested_dataset_metadata",
        queryset=HarvestedMetadataRelation.objects.filter(
            collecting_state=CollectingStatenEnum.UPDATED.value).only("id"),
        to_attr="updated_dataset_metadata"
    ),
    Prefetch(
        "harvested_dataset_metadata",
        queryset=HarvestedMetadataRelation.objects.filter(
            collecting_state=CollectingStatenEnum.EXISTING.value).only("id"),
        to_attr="existing_dataset_metadata"
    ),
    Prefetch(
        "harvested_dataset_metadata",
        queryset=HarvestedMetadataRelation.objects.filter(
            collecting_state=CollectingStatenEnum.DUPLICATED.value).only("id"),
        to_attr="duplicated_dataset_metadata"
    )
]

DEFAULT_HARVESTED_SERVICE_METADATA_PREFETCHES = [
    Prefetch(
        "harvested_service_metadata",
        queryset=HarvestedMetadataRelation.objects.filter(
            collecting_state=CollectingStatenEnum.NEW.value).only("id"),
        to_attr="new_service_metadata"
    ),
    Prefetch(
        "harvested_service_metadata",
        queryset=HarvestedMetadataRelation.objects.filter(
            collecting_state=CollectingStatenEnum.UPDATED.value).only("id"),
        to_attr="updated_service_metadata"
    ),
    Prefetch(
        "harvested_service_metadata",
        queryset=HarvestedMetadataRelation.objects.filter(
            collecting_state=CollectingStatenEnum.EXISTING.value).only("id"),
        to_attr="existing_service_metadata"
    ),
    Prefetch(
        "harvested_service_metadata",
        queryset=HarvestedMetadataRelation.objects.filter(
            collecting_state=CollectingStatenEnum.DUPLICATED.value).only("id"),
        to_attr="duplicated_service_metadata"
    )
]

BACKGROUND_PROCESS_PREFETCHES = [
    Prefetch("background_process",
             queryset=BackgroundProcess.objects.prefetch_related(
             )
             ),
]


class HarvestingJobViewSetMixin(SparseFieldMixin, SerializerClassesMixin,):
    # the aggregates of a deferred ``sums`` CTE, as prepared by
    # `with_harvesting_stats` for `HarvestingStatsPageQueryMixin` (#2287)
    _stats_cte = None
    # the annotation carries the display string of the serializer, so the sort
    # the generic pickers send is answered like the list they render (#1035);
    # the display string names the catalogue of the run, so the service rides
    # the select and str(job) answers without a read per row (#1045)
    queryset = HarvestingJob.objects \
        .with_string_representation() \
        .select_related("service")
    serializer_class = HarvestingJobSerializer
    serializer_classes = {
        "default": HarvestingJobSerializer,
        "create": CreateHarvestingJobSerializer,
    }
    permission_classes = [DjangoObjectPermissionsOrAnonReadOnly]
    # `date_created` is orderable again: #1079 filled the column, which #1080 had withdrawn from
    # the sort offers while it was still empty. The end of a run stays orderable - the throughput
    # of a catalogue is measured by the runs which ended last, and a run which never ended has no
    # end to order by (#692, #1080). The progress of a run joins the offer now that #1071 answers
    # it: it is no column of the row but the annotation of the run's own work, which the request
    # has to carry before anything can be ordered by it (`with_unhandled_records`) (#1071, #1130)
    ordering_fields = ["id", "date_created", "done_at", "string_representation", "phase",
                       "total_records", "progress"]
    filterset_class = HarvestingJobFilterSet

    select_for_includes = {
        # "service": ["service"],
        # "backgroundProcess": ["background_process"]
    }
    prefetch_for_includes = {
        # the service of a harvesting job is serialized, all relations of that
        # service are only answered as related resources
        "service": [
            Prefetch("service__keywords",
                     queryset=Keyword.objects.only("id")),
            Prefetch("service__languages",
                     queryset=Language.objects.only("value")),
            Prefetch("service__harvesting_jobs",
                     queryset=HarvestingJob.objects.only("id", "service")),
            Prefetch("service__periodic_harvesting_jobs",
                     queryset=PeriodicHarvestingJob.objects.only("id", "service")),
            Prefetch("service__catalogue_service_monitorings",
                     queryset=CatalogueServiceMonitoringSetting.objects.only(
                         "id", "service")),
            Prefetch("service__operation_urls",
                     queryset=CatalogueServiceOperationUrl.objects.only(
                         "id", "service_id")),
        ],
    }
    prefetch_for_not_includes = {}

    def _metadata_count_answers_asked(self):
        """The counters of the collected records which this request reads.

        The sparse fieldset names the answers a screen renders, and a request
        without one renders all of them (`check_sparse_fields_contains`). Which
        rows answer each of them is defined once, in `METADATA_RECORD_COUNTS`.
        """
        return {name for name in METADATA_RECORD_COUNTS
                if self.check_sparse_fields_contains(name)}

    def _names_one_run(self):
        """Whether the url of the request names one run by its id.

        Only such a request can answer the counters of the run from the ranges of
        its own rows; a list has to answer the counters of many runs at once, and
        that is what the aggregation of the relation table is for (#1037, #885).
        """
        pk = getattr(self, "kwargs", {}).get("pk")
        return str(pk or "").isdigit()

    def _cte_count_annotation_kwargs(self, counts_asked):
        """The counters as answers of the aggregation of the relation table.

        A request which names one run has its counters answered by the ranges of
        that run's rows (`with_metadata_record_counts`) and reaches this with
        nothing left to answer: the FILTER of such a count is applied to every row
        of the run, which is what the poll of a running harvest must not pay
        (#1037).
        """
        cte_annotation = {}
        for name, (kind, state) in METADATA_RECORD_COUNTS.items():
            if name in counts_asked:
                cte_annotation[metadata_count_annotation(kind, state)] = Count(
                    "id", filter=metadata_count_range(kind, state))
        return cte_annotation

    def _prepare_qs_for_harvesting_stats(self, qs, sums, counts_asked=()):
        if self.check_sparse_fields_contains("fetchRecordDuration"):
            qs = qs.annotate(
                fetch_record_duration=sums.col.fetch_record_duration)
        if self.check_sparse_fields_contains("mdMetadataFileToDbDuration"):
            qs = qs.annotate(
                md_metadata_file_to_db_duration=sums.col.md_metadata_file_to_db_duration)
        for name, (kind, state) in METADATA_RECORD_COUNTS.items():
            if name in counts_asked:
                annotation = metadata_count_annotation(kind, state)
                qs = qs.annotate(**{
                    annotation: Coalesce(getattr(sums.col, annotation), 0)})
        if self.check_sparse_fields_contains("recordsPerMinute"):
            qs = qs.annotate(
                harvested_records=Coalesce(sums.col.harvested_records, 0),
                measured_seconds=Coalesce(sums.col.measured_seconds, 0.0),
            ).annotate(
                # Only a run which completed measured a harvest as a whole: the sums of a run which
                # stopped half way, or broke, name the work it happened to do, not what a harvest of
                # the catalogue takes. And a run whose records carry no durations measured nothing,
                # so it answers nothing - an invented number must not be mistaken for a measured one
                # (#692).
                records_per_minute=Case(
                    When(
                        phase=HarvestingPhaseEnum.COMPLETED,
                        done_at__isnull=False,
                        measured_seconds__gt=0,
                        then=ExpressionWrapper(
                            F("harvested_records") * 60.0 / F("measured_seconds"),
                            output_field=FloatField())),
                    default=None,
                    output_field=FloatField()))

        return qs

    def _statistics_range(self):
        """The runs whose records the statistics aggregate.

        The ``sums`` CTE aggregates the whole table of the harvested metadata
        relations and is joined ``LEFT OUTER``, which answers one row per job
        anyway (#885). A request whose url names one run can only answer that
        run, so the aggregation is bounded to the records of this very run: they
        are read out of the index over the rows of a job instead of as the whole
        table - which is the table the import of a big run is writing into while
        its diagnostics are polled every few seconds (#1071, cf. #1037). The
        list names its runs itself, so its aggregation is bounded by the page
        in `HarvestingStatsPageQueryMixin.page_run_selection` (#2287).
        """
        pk = getattr(self, "kwargs", {}).get("pk")
        return Q(harvesting_job_id=pk) if self._names_one_run() else Q()

    def with_harvesting_stats(self, qs):
        counts_asked = self._metadata_count_answers_asked()
        if counts_asked and self._names_one_run():
            # The counters of one run are the records its import decided about, and
            # they are answered by exactly the rows each of them counts - not by an
            # aggregation over all records of the run, which is what made the screen
            # that watches a harvest slower the further that harvest had come
            # (#1037). Only the measurements below still need the rows themselves.
            qs = HarvestingJob.objects.with_metadata_record_counts(
                qs, answer=counts_asked)
            counts_asked = set()
        cte_annotation = {}
        if self.check_sparse_fields_contains("fetchRecordDuration"):
            cte_annotation.update({
                "fetch_record_duration": Coalesce(Sum('download_duration'), timedelta(seconds=0), output_field=DurationField()),
            })
        if self.check_sparse_fields_contains("mdMetadataFileToDbDuration"):
            cte_annotation.update({
                "md_metadata_file_to_db_duration": Coalesce(Sum('processing_duration'), timedelta(seconds=0), output_field=DurationField())
            })
        if self.check_sparse_fields_contains("recordsPerMinute"):
            # the throughput of a run are the records it stored against the time their
            # download and their way into the database measured. Both are summed right here
            # already, so the number costs no second aggregation of the harvested records (#692).
            # The records which a completed snapshot only bookkeeps as removed are not among the
            # ones a run fetched and carry no duration either.
            cte_annotation.update({
                "harvested_records": Count(
                    'id',
                    filter=~Q(collecting_state=CollectingStatenEnum.REMOVED.value)),
                "measured_seconds": DurationSeconds(
                    Coalesce(Sum('download_duration'), timedelta(seconds=0), output_field=DurationField())
                    + Coalesce(Sum('processing_duration'), timedelta(seconds=0), output_field=DurationField())
                ),
            })
        cte_annotation.update(self._cte_count_annotation_kwargs(counts_asked))
        if (cte_annotation and not self._names_one_run()
                and getattr(self, "_stats_cte_deferred", False)):
            # the list answers the rows of a page; which runs the page shows -
            # and with them which runs the aggregation may read - is only known
            # when the page is resolved, which is where the CTE is built (#2287)
            self._stats_cte = (cte_annotation, counts_asked)
            return qs
        return self._with_sums_cte(qs, cte_annotation, counts_asked)

    def _with_sums_cte(self, qs, cte_annotation, counts_asked,
                       harvesting_job_ids=None):
        """Join the aggregation of the harvested relations onto the runs.

        Args:
            qs (QuerySet): the runs to answer the statistics of
            cte_annotation (dict): the aggregates the ``sums`` CTE answers, as
                prepared by `with_harvesting_stats`
            counts_asked (set): the counter answers the request asked for
            harvesting_job_ids (list or QuerySet): the ids of the runs the
                aggregation reads, when the request bounds them; without it
                the range of `_statistics_range` decides, which for a request
                naming no single run is the whole relation table (#2287)

        Returns:
            QuerySet: the runs, annotated by the aggregation of their records
        """
        if not cte_annotation:
            # the statistics of the jobs are only added when at least one is
            # requested
            return qs
        if harvesting_job_ids is not None:
            # the runs of the page are resolved to a literal list, so the
            # aggregation names them in the IN of its own statement and reads
            # their records out of the index over the rows of a job (#2287)
            runs = Q(harvesting_job_id__in=harvesting_job_ids)
        else:
            runs = self._statistics_range()
        sums = CTE(
            queryset=HarvestedMetadataRelation.objects.filter(
                runs).values('harvesting_job_id').annotate(
                **cte_annotation),
            name="sums"
        )
        qs = with_cte(
            sums,
            select=sums.join(model_or_queryset=qs,
                             id=sums.col.harvesting_job_id,
                             _join_type=LOUTER)
        )
        return self._prepare_qs_for_harvesting_stats(qs, sums, counts_asked)

    def _progress_answers_asked(self):
        """The answers of ``RUN_PROGRESS_FIELDS`` which this request reads.

        The sparse fieldset names the answers a screen renders. A ``sort`` names
        the answer the list is ordered by, and that one is read as much as a
        column is: the offer of #1130 orders the runs of a catalogue by their
        progress whether or not the screen shows a number of it, and an answer
        which was not annotated is nothing to order by. The alerts list reads the
        annotations of a request the very same way (`querys/alerts.py`).
        """
        asked = {
            field for field in RUN_PROGRESS_FIELDS
            if self.check_sparse_fields_contains(field)}
        # a client names an answer as the api names it, while the ordering is
        # answered as the database names it - a term may arrive either way
        terms = self._sort_terms()
        asked |= {
            field for field in RUN_PROGRESS_FIELDS
            if field in terms or to_snake(field) in terms}
        return asked

    def _sort_terms(self):
        """The answers which the request orders the runs by, normalized."""
        return {term.strip().lstrip("-")
                for term in self.request.GET.get("sort", "").split(",")}

    def with_unhandled_records(self, qs):
        """Answer what a run reports about its own work.

        The steps, the progress and the measurements of a run are annotations, so
        the request decides which of them are answered: a screen which shows no
        throughput pays for no aggregation of the records (#692) and a screen
        which shows no measurement pays for no measurement (#1071). What a client
        asks the list to be ordered by belongs to that decision as much as what it
        asks to see - an offered sort whose annotation was left out would answer
        one request in the order it asked for and the next with an error (#1130).
        The annotations themselves live with the aggregate
        (`HarvestingJobManager.with_run_progress`), because the websocket payload
        of a run is built from the very same numbers: a field which was only
        annotated here would answer once and empty with the first push.
        """
        return HarvestingJob.objects.with_run_progress(
            qs, answer=self._progress_answers_asked())

    def get_queryset(self, *args, **kwargs):
        qs = super().get_queryset(*args, **kwargs)
        qs = self.with_harvesting_stats(qs)
        qs = self.with_unhandled_records(qs)
        return qs

    def filter_queryset_without_ordering(self, queryset):
        """Apply the filters of the request and leave out the order it asked for.

        ``filter_queryset`` has to be given a queryset which carries the annotations
        the sort names - an answer which cannot resolve its own order raises a
        ``FieldError``. For the number of rows that requirement is a cost without a
        benefit: the order of the rows changes nothing about how many they are, and
        the answers of a run are read from the files it left behind, which the
        overview of a deployment must not read a second time only to be told how many
        runs it lists (#870, #1130).

        The backends are asked in the order they are configured, exactly as
        ``GenericAPIView.filter_queryset`` does; only the ordering is left out. The
        page itself is still filtered with it, so an order which is not offered is
        still answered with a bad request.
        """
        for backend in self.filter_backends:
            if issubclass(backend, OrderingFilter):
                continue
            queryset = backend().filter_queryset(self.request, queryset, self)
        return queryset

    def paginate_queryset(self, queryset, *args, **kwargs):
        """Count the jobs of the answer without the statistics of a job.

        ``with_harvesting_stats`` bounds the ``sums`` CTE, which aggregates the whole
        table of the harvested metadata relations into one aggregate row per job, and
        joins it ``LEFT OUTER``: the join answers exactly as many rows as the job
        table does, so the number of rows of the answer belongs to the job table. The
        paginator does not know that and asks the annotated queryset for its
        ``COUNT``, which materializes that aggregation a second time - the whole table
        of the harvested metadata relations twice for one overview of a deployment
        which has harvested (#885).

        The number is therefore read from the rows before the statistics: the filters
        of the request are applied to the queryset without them, which is the same
        answer without the annotations, and the page itself is still taken from the
        annotated queryset. The statistics cost one materialization per request.
        Without the order of the request: the progress of a run joins the sort offer
        of #1130 as an annotation, and the queryset before the statistics does not
        carry it, so ordering it by the terms of the request would answer such a
        request with an error instead of with a number of rows.
        """
        if (getattr(queryset.query, '_with_ctes', None)
                and getattr(queryset, '_cached_count', None) is None):
            queryset = queryset.with_cached_count(
                self.filter_queryset_without_ordering(
                    super().get_queryset()).count())
        return super().paginate_queryset(queryset, *args, **kwargs)


class HarvestingStatsPageQueryMixin:
    """Bound the aggregation of the harvested relations to the runs of the page.

    The ``sums`` CTE of the list is deferred by `HarvestingJobViewSetMixin`
    (`_stats_cte_deferred`): its rows only answer the statistics of the runs
    which carry them, so aggregating the whole relation table to show a page of
    runs reads millions of relations for the dozen the client never sees -
    minutes, for a deployment which has harvested (#2287). The runs of the page
    are the complete and only set the request answers statistics of; the
    aggregation reads their rows out of the index over the rows of a job.
    """

    _stats_cte_deferred = True

    def paginate_queryset(self, queryset, *args, **kwargs):
        """Build the bounded aggregation of the page and hand it to the paginator.

        The page is a cheap selection over the runs - the filters and the order
        of the request, the ids only, with the limit of the page - and the
        aggregation reads the relations of exactly those runs, named as the
        ids the selection resolves to (see `page_run_selection`). Both
        numbers the answer needs - the page and its total - are still
        materialized once per request (#885): the total is read from the rows
        before the statistics, and the annotated page carries it as the cached
        count the paginator answers instead of counting again.
        """
        pending = getattr(self, "_stats_cte", None)
        if pending is not None:
            cte_annotation, counts_asked = pending
            self._stats_cte = None
            count = getattr(queryset, "_cached_count", None)
            if count is None:
                count = self.filter_queryset_without_ordering(
                    super().get_queryset()).count()
            if count:
                # an empty page has no runs to aggregate at all
                queryset = self._with_sums_cte(
                    queryset, cte_annotation, counts_asked,
                    harvesting_job_ids=self.page_run_selection(
                        queryset, count))
            queryset = queryset.with_cached_count(count)
        return super().paginate_queryset(queryset, *args, **kwargs)

    def _sort_reads_run_progress(self):
        """Whether the order of the request is answered from the files of a run.

        The progress is no column of the row: a sort which names it reads the
        files the run left behind (#1130). Which statements pay for that read
        is decided in `page_run_selection` (#870, #885).
        """
        terms = self._sort_terms()
        return any(field in terms or to_snake(field) in terms
                   for field in RUN_PROGRESS_FIELDS)

    def page_run_selection(self, queryset, count):
        """The runs the request shows, as a selection bound into the aggregation.

        The slice mirrors what `rest_framework.pagination.
        PageNumberPagination.paginate_queryset` will take from the very same
        queryset, so the aggregation reads the records of exactly the rows the
        answer carries; the paginator still decides the page it answers and
        still answers the errors of an impossible page itself.

        The selection is a statement of its own - the ids only, under the
        order and the limit of the request, reading no relations - so the
        aggregation can name its runs as literal ids and use the index over
        the rows of each of them directly. An order which reads the files of
        the runs is the exception: the answer pays for that read itself with
        its own order, so the selection stays a subquery of the aggregation
        rather than becoming a second statement which scans the files
        (#870, #885, #1130).

        Returns:
            list or QuerySet: the ids of the runs of the page - a literal
                list, or the lazy selection when its order reads the files of
                the runs; None when the request is not paginated and shows
                every run, which the aggregation must therefore read unbounded
        """
        paginator = self.paginator
        if paginator is None:
            # an endpoint without a paginator shows every run; the CTE is
            # built by its range alone, as before
            return None
        page_size = paginator.get_page_size(self.request)
        if not page_size:
            # a request which is not paginated shows every run; the CTE is
            # built by its range alone, as before
            return None
        try:
            page_number = self.request.query_params[paginator.page_query_param]
        except KeyError:
            page_number = 1
        if page_number in paginator.last_page_strings:
            page_number = max(1, -(-count // page_size))
        try:
            page_number = int(page_number)
        except (TypeError, ValueError):
            # an impossible page is answered by the paginator itself
            page_number = 1
        start = max(0, (page_number - 1) * page_size)
        selection = queryset.values_list('id', flat=True)[start:start + page_size]
        if self._sort_reads_run_progress():
            # the order of the answer reads the files of its runs itself; the
            # selection under this order would scan them a second time as a
            # statement of its own, so it stays the IN subquery of the one
            # statement which pays for the read (#870, #885, #1130)
            return selection
        # resolved to a literal list: the aggregation names its runs in the
        # IN of its own statement instead of embedding the page as a subquery
        return list(selection)


class HarvestingJobViewSet(
    HarvestingJobViewSetMixin,
    HarvestingStatsPageQueryMixin,
    PreloadNotIncludesMixin,
    ModelViewSet
):
    pass


class NestedHarvestingJobViewSet(
    HarvestingJobViewSetMixin,
    HarvestingStatsPageQueryMixin,
    PreloadNotIncludesMixin,
    NestedModelViewSet
):
    pass


class PeriodicHarvestingJobViewSetMixin(SparseFieldMixin,
                                        ScheduleWarningsViewsetMixin):
    """ Endpoints for resource `PeriodicHarvestingJob`

        create:
            Endpoint to register new `PeriodicHarvestingJob` object
        list:
            Retrieves all registered `PeriodicHarvestingJob` objects
        retrieve:
            Retrieve one specific `PeriodicHarvestingJob` by the given id
        partial_update:
            Endpoint to update some fields of a `PeriodicHarvestingJob`
        destroy:
            Endpoint to remove a registered `PeriodicHarvestingJob` from the system
    """
    permission_classes = [DjangoObjectPermissionsOrAnonReadOnly]
    # the display string names the catalogue of the schedule, so the service
    # rides the select instead of one read per row (#1045); the crontab rides
    # it likewise, because the next run and its reading are answered per row
    # and both ask the crontab of the schedule (#1082)
    queryset = PeriodicHarvestingJob.objects.all().select_related(
        "service", "crontab")
    serializer_class = PeriodicHarvestingJobSerializer
    select_for_includes = {
        "service": ["service"],
    }
    # the backends of every endpoint, with the ordering asked of this one by
    # the filter which answers the sort by the next run of a schedule (#1082)
    filter_backends = [
        QueryParameterValidationFilter,
        IncludedResourcesFilter,
        NextRunOrderingFilter,
        DjangoFilterBackend,
        SearchVectorSearchFilter,
    ]
    filterset_fields = {
        'id': ['exact', 'icontains', 'contains', 'in'],
        'service__id': ['exact', 'icontains', 'contains', 'in'],
        'service__title': ['exact', 'icontains', 'contains'],
        # enabled is the one answer every row of the schedules shows, so the
        # screen of all schedules facets by it as well (#1082)
        'enabled': ['exact'],
    }
    search_fields = ("id", "service", "service__title")
    # `name` is a uuid the system generates for the uniqueness of the celery
    # task, not a label an administrator orders schedules by; the readable
    # ordering of the schedules is by the catalogue they harvest (#1080). The
    # states of the row which an administrator sorts are the enabled flag, the
    # last dispatch and the next one - the last decided by the database, the
    # next by the ordering filter of `registry/filters/scheduling.py` (#1082)
    ordering_fields = ["id", "enabled", "last_run_at", "next_run_at",
                       "service__title"]


class PeriodicHarvestingJobViewSet(
    PeriodicHarvestingJobViewSetMixin,
    ModelViewSet
):
    pass


class NestedPeriodicHarvestingJobViewSet(
    PeriodicHarvestingJobViewSetMixin,
    NestedModelViewSet
):
    pass


class TemporaryMdMetadataFileViewSetMixin:
    queryset = TemporaryMdMetadataFile.objects.all()
    serializer_class = TemporaryMdMetadataFileSerializer
    # the work row is the permit store of the reference queue: reading stays
    # as open as the harvesting screen of #1083 always had it, POST/PUT/DELETE
    # stay with the model permission, and the one write #1265 adds - the
    # retry PATCH - is decided by the permission of the resource the owning
    # process reports on (#1265)
    permission_classes = [CanRetryRegistrationReference]
    ordering_fields = ["id", "request_id"]
    filterset_fields = {
        'id': ['exact', 'icontains', 'contains', 'in'],
        'job__id': ['exact', 'icontains', 'contains', 'in'],
        # the files of one catalogue: the run is only interesting through the
        # catalogue it belongs to, so the collection answers its service too (#1080)
        'job__service': ['exact', 'in'],
        'job__service__id': ['exact', 'in'],
        'has_import_error': ['exact'],
        'import_error': ['exact', 'icontains', 'contains', 'in', 'isnull'],
        # the registration reference of one collecting process, by its work
        # state and by the kind which decided it (#1263): the process card
        # links its failed references through exactly these lookups.
        'background_process__id': ['exact', 'in'],
        'state': ['exact', 'in'],
        'error_kind': ['exact', 'in'],
    }


class TemporaryMdMetadataFileViewSet(
    TemporaryMdMetadataFileViewSetMixin,
    ModelViewSet
):
    pass


class NestedTemporaryMdMetadataFileViewSet(
    TemporaryMdMetadataFileViewSetMixin,
    NestedModelViewSet
):
    pass


class HarvestedMetadataRelationViewSetMixin(PreloadNotIncludesMixin):
    queryset = HarvestedMetadataRelation.objects.all()
    serializer_class = HarvestedMetadataRelationSerializer
    permission_classes = [DjangoObjectPermissionsOrAnonReadOnly]
    ordering_fields = ["id", "history_date"]
    filterset_fields = {
        'id': ['exact', 'icontains', 'contains', 'in'],
        'harvesting_job__service': ['exact'],
        'collecting_state': ['exact', 'icontains', 'contains', 'in'],
        'harvesting_job__id': ['exact', 'icontains', 'contains', 'in'],
        "dataset_metadata_record": ["isnull"],
        "service_metadata_record": ["isnull"],
        "application_metadata_record": ["isnull"],
        "dataset_metadata_record__id": ['exact', 'icontains', 'contains', 'in'],
        "service_metadata_record__id": ['exact', 'icontains', 'contains', 'in'],
        "application_metadata_record__id": ['exact', 'icontains', 'contains', 'in'],
    }
    prefetch_for_not_includes = {
        "harvesting_job": ["harvesting_job"],
        "dataset_metadata_record": [
            Prefetch(
                "dataset_metadata_record",
                queryset=DatasetMetadataRecord.objects.only(
                    "id"
                ),
            )
        ],
        "service_metadata_record": [
            Prefetch(
                "service_metadata_record",
                queryset=ServiceMetadataRecord.objects.only(
                    "id"
                ),
            )
        ],
        "application_metadata_record": [
            Prefetch(
                "application_metadata_record",
                queryset=ApplicationMetadataRecord.objects.only(
                    "id"
                ),
            )
        ]
    }


class HarvestedMetadataRelationViewSet(
    HarvestedMetadataRelationViewSetMixin,
    ModelViewSet
):
    pass


class NestedHarvestedMetadataRelationViewSet(
    HarvestedMetadataRelationViewSetMixin,
    NestedModelViewSet
):
    pass


class HarvestingLogViewSetMixin(PreloadNotIncludesMixin,
                                SerializerClassesMixin):
    queryset = HarvestingLog.objects.all()
    serializer_class = HarvestingLogSerializer
    # the list of lines answers the description and whether an extended one
    # is stored; the content of the stored response is read per line, not
    # fetched for every row of the list (#1083)
    serializer_classes = {
        "default": HarvestingLogSerializer,
        "list": HarvestingLogListSerializer,
    }
    permission_classes = [DjangoObjectPermissionsOrAnonReadOnly]
    # every line really carries the time it was written, so the list answers
    # both directions of it and the run log reads in the order it happened (#1080)
    ordering_fields = ["id", "timestamp"]
    filterset_class = HarvestingLogFilterSet


class HarvestingLogViewSet(
    HarvestingLogViewSetMixin,
    ModelViewSet
):
    pass


class NestedHarvestingLogViewSet(
    HarvestingLogViewSetMixin,
    NestedModelViewSet
):
    pass
