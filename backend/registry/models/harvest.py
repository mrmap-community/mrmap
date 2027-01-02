import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum, auto
from typing import Optional
from uuid import uuid4

from celery import chord, current_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.gis.db import models
from django.contrib.postgres.indexes import HashIndex
from django.core.exceptions import ObjectDoesNotExist
from django.core.files.base import ContentFile
from django.core.validators import MinValueValidator
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import F, UniqueConstraint
from django.db.models.fields.files import FieldFile
from django.db.models.query_utils import Q
from django.utils import timezone
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_celery_beat.models import PeriodicTask
from extras.locks import SingleFlight
from extras.models import (AdditionalTimeFieldsHistoricalModel,
                           RetentionEligibleHistoricalModel)
from lxml import etree
from MrMap import celery_queues
from MrMap.celery import app
from notify.enums import ProcessNameEnum, ProcessStatusEnum
from registry.enums.harvesting import (CollectingStatenEnum,
                                       HarvestingPhaseEnum, LogKindEnum,
                                       LogLevelEnum)
from registry.enums.metadata import (DocumentAcquisitionStateEnum,
                                     MetadataOriginEnum,
                                     ReferenceErrorKind,
                                     ReferenceWorkStateEnum)
from registry.exceptions.harvesting import InternalServerError
from registry.helper.xml import parse_untrusted
from registry.managers.harvesting import (HarvestedMetadataRelationQuerySet,
                                          HarvestingJobManager,
                                          TemporaryMdMetadataFileManager)
from registry.mappers.factory import MDMetadataXmlMapper
from registry.mappers.persistence.handler import PersistenceHandler
from registry.mappers.utils import make_instance_key
from registry.models.metadata import (ApplicationMetadataRecord,
                                      DatasetMetadataRecord,
                                      ServiceMetadataRecord)
from registry.models.service import CatalogueService
from registry.ows_lib.xml.consts import NAMESPACE_LOOKUP
from registry.settings import (HARVESTING_PAGE_LEASE_GRACE_SECONDS,
                               HARVESTING_PAGE_POLL_MAX_SECONDS,
                               HARVESTING_PAGE_POLL_SECONDS,
                               HARVESTING_PAGE_WAIT_CAP_SECONDS,
                               HARVESTING_REQUEST_TIMEOUT_BASE_SECONDS,
                               HARVESTING_REQUEST_TIMEOUT_MAX_SECONDS,
                               HARVESTING_REQUEST_TIMEOUT_PER_RECORD_SECONDS,
                               MIN_STEP_SIZE, MRMAP_CSW_PK)
from registry.tasks.harvest import (TERMINAL_HARVESTING_PHASES,
                                    call_chord_md_metadata_file_to_db)
from requests import Response
from simple_history.models import HistoricalRecords
from system.retention_selection import select_eligible

logger = logging.getLogger(__name__)

# A service which refuses a request answers with an exception report, and the prefix of its element
# is the remote's own choice: a namespaced <ows:ExceptionReport> says the same as the unprefixed
# <ExceptionReport> and as a WMS style <ServiceExceptionReport>. Only the local name identifies the
# answer, and a substring of the document cannot know it (#815).
EXCEPTION_REPORT_XPATH = ("//*[local-name()='ExceptionReport'"
                          " or local-name()='ServiceExceptionReport']")

#: The prefix of the claim one planned page of one run is fetched under. The key
#: names the run, its catalogue, its credentials and the exact GetRecords request,
#: so two pages of two runs cannot share a claim (#1411).
PAGE_CLAIM_PREFIX = "harvesting/page/"

#: What a delivery which holds a page's claim leaves behind for the deliveries
#: which joined it, as ``(kind, records)``: the records the page brought, a page
#: the catalogue refused, or an answer which carried no record at all. A joined
#: delivery works with these exactly as with its own answer, so the halving of
#: #694 and the trace of #690 decide about a page whether or not this delivery is
#: the one that asked for it.
PAGE_STORED = "stored"
PAGE_REFUSED = "refused"
PAGE_EMPTY = "empty"


def _setting(name, default):
    """A harvesting bound the deployment may name, the registry default otherwise."""
    return getattr(settings, name, default)


class AnswerOutcome(Enum):
    """what reading a catalogue's answer yielded: the requested document, the exception
    report of a refusing service, or nothing to work with - malformed XML or a status
    which is not ok. A server error class is no outcome to carry: it raises into the
    task's retry before an answer is ever classified (#689)."""
    DOCUMENT = auto()
    EXCEPTION_REPORT = auto()
    UNUSABLE = auto()


@dataclass(frozen=True)
class CheckedResponse:
    """the answer of a catalogue, read once by ``HarvestingJob._check_answer``.

    A successful answer carries the tree its caller works on, so one answer is never
    parsed a second time for storage or for a count read out of it (#1412). The tree
    lives exactly as long as the call which read the answer: it is never kept across
    tasks and never serialized through Celery, which keeps a large document bounded."""
    response: Response
    outcome: AnswerOutcome
    document: Optional[etree._Element] = None

    @property
    def ok(self) -> bool:
        """whether the answer is the document the request asked for"""
        return self.outcome is AnswerOutcome.DOCUMENT


CREATED_DATETIME_VERBOSE_NAME = _('Created DateTime')


class ProcessingData(models.Model):
    phase = models.CharField(
        max_length=512,
        verbose_name=_('phase'),
        help_text=_('Current phase of the process'))
    date_created = models.DateTimeField(
        # Do not use this setting.
        # From django docs: Automatically set the field to now when the object is first created.
        # Useful for creation of timestamps. Note that the current date is always used;
        # it’s not just a default value that you can override.
        # So even if you set a value for this field when creating the object, it will be ignored.
        # If you want to be able to modify this field, set the following instead of auto_now_add=True:
        default=now,
        # A default and not auto_now_add: the harvesting, the migration of 0038 and the tests of
        # #870 all hand a moment of their own to a run, and auto_now_add would ignore every one of
        # them. `null` stays: a run whose creation cannot be known - a row of a deployment whose
        # change log is gone - has to stay markable as unknown, and the screens of #1071 answer it
        # "not recorded" instead of inventing a moment.
        verbose_name=CREATED_DATETIME_VERBOSE_NAME,
        help_text=_('Datetime field when the process was created in UTC'),
        null=True,
        blank=True)
    done_at = models.DateTimeField(
        verbose_name=_('Completed DateTime'),
        help_text=_('Datetime field when the process was completed in UTC'),
        null=True,
        blank=True,
        editable=False)

    class Meta:
        abstract = True
        ordering = ["-date_created"]
        get_latest_by = "-date_created"
        indexes = [
            models.Index(fields=["date_created"]),
            models.Index(fields=["done_at"]),
        ]
        constraints = []


class HarvestedMetadataRelation(AdditionalTimeFieldsHistoricalModel):
    harvesting_job = models.ForeignKey(
        to="registry.HarvestingJob",
        on_delete=models.CASCADE,
        related_name="harvested_metadata_relations",
        related_query_name="harvested_metadata_relation")
    dataset_metadata_record = models.ForeignKey(to="registry.DatasetMetadataRecord",
                                                on_delete=models.CASCADE,
                                                null=True,
                                                related_name="harvested_dataset_metadata_relations",
                                                related_query_name="harvested_dataset_metadata_relation")
    service_metadata_record = models.ForeignKey(to="registry.ServiceMetadataRecord",
                                                on_delete=models.CASCADE,
                                                null=True,
                                                related_name="harvested_service_metadata_relations",
                                                related_query_name="harvested_service_metadata_relation")
    application_metadata_record = models.ForeignKey(to="registry.ApplicationMetadataRecord",
                                                    on_delete=models.CASCADE,
                                                    null=True,
                                                    related_name="harvested_application_metadata_relations",
                                                    related_query_name="harvested_application_metadata_relation")
    collecting_state = models.PositiveSmallIntegerField(
        choices=CollectingStatenEnum.choices)
    download_duration = models.DurationField(null=True,
                                             blank=True,
                                             verbose_name=_(
                                                 "download duration"),
                                             help_text=_("This is the duration it tooked proportionately to download this record. "
                                                         "This means if the GetRecords response contains 50 records for example, the request duration was 50 * self.download_duration"
                                                         "To get the download duration over all for one harvesting job, aggregate this col."))
    processing_duration = models.DurationField(null=True,
                                               blank=True,
                                               verbose_name=_(
                                                   "processing duration"),
                                               help_text=_("This is the duration it tooked to handle the processing of creating or updating this record."))
    history_date = models.DateTimeField(auto_now_add=True,
                                        verbose_name=CREATED_DATETIME_VERBOSE_NAME,
                                        help_text=_(
                                            'Datetime field when the relation was created'),
                                        )

    objects = HarvestedMetadataRelationQuerySet.as_manager()

    class Meta:
        indexes = [
            # The daily harvesting statistics group the relations by exactly
            # these three columns (#1316): the card's page reads them in the
            # order of the days until its page is full and its total is the
            # number of distinct grouping tuples - both are answered from this
            # index without the table, which replaces the two full reads of
            # the table the card used to pay per render.
            models.Index(
                fields=["history_day", "collecting_state", "harvesting_job"],
                name="harvested_day_state_job"),
            # The counters a run answers about the records it collected are one
            # count per kind of record and collecting state. Read as a FILTER over
            # the rows of the run, every one of them walks the whole of it - which
            # is the table the import of a big run is writing into while the screen
            # which shows those counters is polled (#1037). Held as two partial
            # indexes over the job and the state, one per kind of record, a counter
            # is the range of the rows it counts and is answered out of the index
            # alone; see `HarvestingJobManager.with_metadata_record_counts`.
            models.Index(
                fields=["harvesting_job", "collecting_state"],
                condition=Q(dataset_metadata_record__isnull=False),
                name="harvested_dataset_job_state"),
            models.Index(
                fields=["harvesting_job", "collecting_state"],
                condition=Q(service_metadata_record__isnull=False),
                name="harvested_service_job_state"),
            models.Index(
                fields=["harvesting_job", "dataset_metadata_record"]),
            models.Index(
                fields=["harvesting_job", "dataset_metadata_record", "collecting_state"]),
            models.Index(
                fields=["harvesting_job", "service_metadata_record"]),
            models.Index(
                fields=["harvesting_job", "service_metadata_record", "collecting_state"]),
            models.Index(
                fields=["harvesting_job", "application_metadata_record"]),
            models.Index(
                fields=["harvesting_job", "application_metadata_record", "collecting_state"]),
            models.Index(
                fields=["harvesting_job", "id"]),
        ]
        constraints = [
            # exactly one of the three record columns carries the record of a relation; the
            # disjunction spells "exactly one" for three columns, because a chained ^ on three
            # boolean columns is not the parity it reads as for two (#827)
            models.CheckConstraint(
                name="dm_record_or_sm_record_or_am_record",
                condition=(
                    (Q(dataset_metadata_record__isnull=False)
                     & Q(service_metadata_record__isnull=True)
                     & Q(application_metadata_record__isnull=True))
                    | (Q(dataset_metadata_record__isnull=True)
                       & Q(service_metadata_record__isnull=False)
                       & Q(application_metadata_record__isnull=True))
                    | (Q(dataset_metadata_record__isnull=True)
                       & Q(service_metadata_record__isnull=True)
                       & Q(application_metadata_record__isnull=False))
                ),
                violation_error_message="wrong relation type. dataset_metadata_record, service_metadata_record or application_metadata_record, exactly one is required."
            ),
            models.UniqueConstraint(
                name="atomic_new_updated_or_exsisting_collecting_state_for_dm_record",
                fields=["harvesting_job",
                        "dataset_metadata_record",
                        "collecting_state"],
                # new, updated, existing can only be set one time per harvesting job.
                # IF one of this states are set, for an existing record, it is deliverd multiple times by the remote service.
                # To support analyzing this failure behaviour of remote services,
                # we support storing collecting_state="duplicated" multiple times per harvesting job
                condition=~Q(
                    collecting_state=CollectingStatenEnum.DUPLICATED.value)
            ),
            models.UniqueConstraint(
                name="atomic_new_updated_or_exsisting_collecting_state_for_sm_record",
                fields=["harvesting_job",
                        "service_metadata_record",
                        "collecting_state"],
                # new, updated, existing can only be set one time per harvesting job.
                # IF one of this states are set, for an existing record, it is deliverd multiple times by the remote service.
                # To support analyzing this failure behaviour of remote services,
                # we support storing collecting_state="duplicated" multiple times per harvesting job
                condition=~Q(
                    collecting_state=CollectingStatenEnum.DUPLICATED.value)
            ),
            models.UniqueConstraint(
                name="atomic_new_updated_or_exsisting_collecting_state_for_am_record",
                fields=["harvesting_job",
                        "application_metadata_record",
                        "collecting_state"],
                # new, updated, existing can only be set one time per harvesting job.
                # IF one of this states are set, for an existing record, it is deliverd multiple times by the remote service.
                # To support analyzing this failure behaviour of remote services,
                # we support storing collecting_state="duplicated" multiple times per harvesting job
                condition=~Q(
                    collecting_state=CollectingStatenEnum.DUPLICATED.value)
            )
        ]


APPLICATION_JSON = "application/json"

# The lazy reference of the process which owns the work rows of harvesting
# and registration. Named once because three aggregates spell it
# identically; a ForeignKey ``to`` deconstructs to the same resolved string
# either way, so the migration state is untouched (#1410).
BACKGROUND_PROCESS_REF = "notify.BackgroundProcess"


class HarvestingJob(ProcessingData):
    """ helper model to visualize harvesting job workflow """
    service: CatalogueService = models.ForeignKey(
        to=CatalogueService,
        on_delete=models.CASCADE,
        null=True,  # possible for file import jobs
        verbose_name=_("service"),
        help_text=_("the csw for that this job is running"),
        related_name="harvesting_jobs",
        related_query_name="harvesting_job")
    max_step_size = models.PositiveSmallIntegerField(
        verbose_name=_("max step size"),
        help_text=_(
            "the step size this job asks the catalogue with by a single "
            "GetRecords request. A job which is started without one takes the "
            "step size the catalogue is known to answer."),
        default=50,
        validators=[MinValueValidator(MIN_STEP_SIZE)])
    harvest_datasets = models.BooleanField(default=True)
    harvest_services = models.BooleanField(default=True)
    # like datasets and services, every harvest requests application records by
    # default (epic #824 scope decision); a catalogue which never offers them just
    # answers none, which the snapshot math of #903 accounts for as 0
    harvest_applications = models.BooleanField(default=True)
    total_records: int = models.PositiveIntegerField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("total records"),
        help_text=_("total count of records which will be harvested by this job"))
    harvested_dataset_metadata = models.ManyToManyField(
        to=DatasetMetadataRecord,
        through=HarvestedMetadataRelation,
        related_name="harvesting_jobs",
        related_query_name="harvesting_job",
        editable=False,
        blank=True)
    harvested_service_metadata = models.ManyToManyField(
        to=ServiceMetadataRecord,
        through=HarvestedMetadataRelation,
        related_name="harvesting_jobs",
        related_query_name="harvesting_job",
        editable=False,
        blank=True)
    harvested_application_metadata = models.ManyToManyField(
        to=ApplicationMetadataRecord,
        through=HarvestedMetadataRelation,
        related_name="harvesting_jobs",
        related_query_name="harvesting_job",
        editable=False,
        blank=True)
    phase = models.PositiveSmallIntegerField(
        verbose_name=_('phase'),
        help_text=_('Current phase of the process'),
        choices=HarvestingPhaseEnum,
        default=HarvestingPhaseEnum.PENDING.value,
        blank=True,
    )
    log_level = models.PositiveSmallIntegerField(
        choices=LogLevelEnum,
        default=LogLevelEnum.INFO,
        blank=True
    )
    background_process = models.ForeignKey(
        to=BACKGROUND_PROCESS_REF,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="harvesting_job_processes",
        related_query_name="harvesting_job_process",
        verbose_name=_('background process'),
        help_text=_('the background process which reports this job'))
    # The bookkeeping of the import watchdog (``registry.tasks.harvest``). An open
    # job which reports "records to db" can mean either that its import works or
    # that nothing imports its records anymore, and the api answered both the same
    # while the chord which was supposed to end the run had given up quietly
    # (#1038). Only the watchdog writes these three; they are its memory and its
    # verdict, not something a client hands in.
    import_backlog_seen = models.PositiveIntegerField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("import backlog seen"),
        help_text=_(
            "how many records of this job the import watchdog last counted "
            "as waiting for their import"))
    import_backlog_seen_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("import backlog seen at"),
        help_text=_(
            "the moment the import watchdog counted that many records "
            "waiting; the same count at the next look is a backlog which "
            "did not move"))
    import_stalled_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("import stalled at"),
        help_text=_(
            "since when the import watchdog sees the import backlog of this "
            "job untouched; the run is not waiting on work which somebody is "
            "doing. What the watchdog could do about it is on its harvesting "
            "log"))
    change_log = HistoricalRecords(
        related_name="change_logs",
        bases=[AdditionalTimeFieldsHistoricalModel,
               RetentionEligibleHistoricalModel],
    )

    objects = HarvestingJobManager()

    class Meta(ProcessingData.Meta):
        verbose_name = _("Harvesting Job")
        verbose_name_plural = _("Harvesting Jobs")
        # the capability the role catalogue of #731 gives to 'harvester':
        # starting harvests is not the same act as editing a service, so it is
        # its own codename; the carrier is this model because a harvest is the
        # aggregate it starts
        permissions = [('harvest', 'Can run a harvesting job')]
        ordering = ProcessingData.Meta.ordering
        get_latest_by = ProcessingData.Meta.get_latest_by
        # the newest job of one service answers its harvesting alerts - with
        # this composite, the `ORDER BY date_created DESC LIMIT 1` of the top-N
        # is an index read and not a sort over the jobs of the service (#1030)
        indexes = ProcessingData.Meta.indexes + [
            models.Index(fields=["service", "-date_created"]),
        ]
        constraints = ProcessingData.Meta.constraints + [
            models.CheckConstraint(
                condition=Q(service__isnull=True) | ~Q(service=MRMAP_CSW_PK),
                name="harvesting_job_excludes_internal_csw",
            ),
            UniqueConstraint(
                fields=["service"],
                condition=Q(done_at__isnull=True),
                name="only_one_unfinished_job_per_service",
                violation_error_message=_(
                    "There is an existing noncompleted job for this service.")
            )
        ]

    def __str__(self):
        """The catalogue this run harvested, named by the run's own id.

        The registry renders every resource as ``<meaningful> (<pk>)``; the
        meaningful part of a run is the title of its catalogue and the
        parenthesized part names what the number is the id of, so it is never
        read as the catalogue's own pk. A run without a catalogue is a file
        import - it has no title to lead with (#1045).
        """
        if self.service_id:
            return f"{self.service.title} (harvesting job {self.pk})"
        return f"harvesting job {self.pk}"

    def append_celery_task_ids(self, ids, creation=False):
        """Register the ids of the tasks this job is publishing.

        Every id is one row which the task removes again when it reports in
        (see ``registry/tasks/harvest.py``, ``HarvestingTask.after_return``).
        The bookkeeping of a harvest thus stays with the tasks it names
        instead of growing inside the row of the job, which every ordinary
        read of the job used to parse (#892). An id which is registered
        twice is the redelivery of one publishing and stays one task, so the
        unique key of the row is what makes this thread safe - the job row
        does not need to be locked for it anymore either.

        A ``creation`` id is the delivery of the task which created the job.
        It is kept when the job ends, because a redelivery of that message
        has to find this job instead of starting a second harvest (see
        ``registry/tasks/harvest.py``, ``create_harvesting_job``).
        """
        HarvestingJobTaskId.objects.bulk_create(
            (HarvestingJobTaskId(job_id=self.pk, task_id=_id, creation=creation)
             for _id in ids),
            ignore_conflicts=True)

    def abort(self):
        self.phase = HarvestingPhaseEnum.ABORTED.value
        self.done_at = now()
        # From celery notes https://docs.celeryq.dev/en/latest/userguide/workers.html#revoke-by-stamped-headers-revoking-tasks-by-their-stamped-headers
        # Warning:
        # The revoked headers mapping is not persistent across restarts,
        # so if you restart the workers, the revoked headers will be lost and need to be mapped again.
        current_task_id = current_task.request.id if current_task else None
        task_ids = [str(_id) for _id in
                    self.celery_task_ids.values_list('task_id', flat=True)
                    if str(_id) != current_task_id]
        if task_ids:
            # A failing task can abort its own harvest. Store the terminal state and
            # log before terminating siblings, and let the current task finish.
            transaction.on_commit(lambda: app.control.revoke(task_ids, terminate=True))
        # The ids of the work of this run are bookkeeping for the revocation
        # above alone: a job which is aborted never aborts again, so its own
        # ids are dead with it and go. The creation id stays (see
        # append_celery_task_ids).
        self.celery_task_ids.filter(creation=False).delete()
        # What this run stored but never imported is definitively not consumed
        # anymore: a job which is aborted never resumes, so its backlog is not
        # the recovery material of a running one. The deletion of the stored
        # records goes behind the commit of this terminal state - a storage
        # file must not be gone before the row which references it is
        # committedly gone with the abort (#1237).
        from registry.tasks.harvest import \
            schedule_cleanup_of_harvest_temp_files  # to avoid circular import errors
        schedule_cleanup_of_harvest_temp_files(self.pk)
        # Another option would be to call the `app.control.revoke(related_task_ids, terminate=True)`,
        # but there will be a memory limit which is 50000 by default.
        # But Harvesting jobs can have a way far more tasks that are currently in the queue.
        # BKG csw for example provides more than 600000 records. So there will be minimum that number of tasks in the queue.
        #
        # From celery notes https://docs.celeryq.dev/en/latest/userguide/workers.html#revoke-revoking-tasks
        # Note:
        # The maximum number of revoked tasks to keep in memory can be specified using the
        # CELERY_WORKER_REVOKES_MAX environment variable, which defaults to 50000.
        # The release raises that window on the worker itself: docker-compose.yml
        # hands CELERY_WORKER_REVOKES_MAX (2000000) to the celery-worker service,
        # because celery reads that name from the environment in
        # celery/worker/state.py and not from the app configuration (#1615).
        # The revocation only names the tasks which could still be stopped, as
        # the tasks which reported in removed their ids themselves (#892).

    def has_live_import_run(self):
        """True while the database shadow of this job says a run is live.

        The ids the job registered and has not seen report in are its database
        shadow of the messages of its last chord in the broker (#892), and the
        files still waiting for their import are the backlog those messages
        carry. The answer is the question for the broker, not the verdict: an
        id whose message the broker dropped stays registered for the rest of
        the job's life, and only
        ``registry.tasks.harvest.import_run_message_state`` can tell such a
        shadow from messages which really could still run - a shadow left
        alone as if it were a live chord holds the backlog hostage forever
        (#972). With both, and a broker which confirms, the messages of this
        backlog are still to be consumed and publishing a new chord would
        stack the whole backlog a second time onto the queue - a queue growing
        per worker restart and gigabytes of redis at the size of a real
        catalogue (#891). Without waiting files a re-publish is free: it builds
        no chord and ends the harvest instead, which is what completes a run
        whose chord was consumed while its callback was lost. The creation id
        names no work of the backlog and stays out of this (see
        append_celery_task_ids).
        """
        return (
            self.celery_task_ids.filter(creation=False).exists()
            and TemporaryMdMetadataFile.objects.filter(
                job_id=self.pk, has_import_error=False).exists())

    def log(self,
            description,
            extented_description=None,
            level=LogLevelEnum.INFO.value,
            kind=None
            ):
        if level <= self.log_level:
            log_obj = HarvestingLog(
                harvesting_job=self,
                level=level,
                kind=kind,
                description=description,
            )
            if extented_description:
                log_obj.extented_description.save(
                    name=f"{uuid4()}.txt",
                    content=ContentFile(content=extented_description))
            else:
                log_obj.save()
            return log_obj

    def add_harvested_metadata_relation(
            self,
            related_object,
            collecting_state,
            download_duration,
            processing_duration):
        model = HarvestedMetadataRelation
        # the column which carries the record of a relation is named by the class of the
        # record; the application counterpart mirrors the two existing paths (#827)
        record_field = {
            "DatasetMetadataRecord": "dataset_metadata_record",
            "ServiceMetadataRecord": "service_metadata_record",
            "ApplicationMetadataRecord": "application_metadata_record",
        }.get(related_object.__class__.__name__, "service_metadata_record")
        kwargs = {record_field: related_object,
                  "harvesting_job": self,
                  "collecting_state": collecting_state,
                  "download_duration": download_duration,
                  "processing_duration": processing_duration}
        try:
            with transaction.atomic():
                return model.objects.create(**kwargs)
        except IntegrityError as e:
            if "unique constraint" in str(e.args).lower():
                kwargs.update(
                    {"collecting_state": CollectingStatenEnum.DUPLICATED.value})
                db_obj = model.objects.create(**kwargs)
                return db_obj

    def handle_adding(self, *args, **kwargs):
        # atomic block is needed. Otherwise the on_commit() will fire immediately:
        # see docs: https://docs.djangoproject.com/en/5.1/topics/db/transactions/#timing-of-execution
        with transaction.atomic():
            from registry.tasks.harvest import \
                call_fetch_total_records  # to avoid circular import errors

            # save to get the id of the object
            ret = super(HarvestingJob, self).save(*args, **kwargs)

            task_id = uuid4()
            task = call_fetch_total_records.s(
                harvesting_job_id=self.pk,
                http_request=self._http_request()
            )
            task.set(task_id=str(task_id))
            self.append_celery_task_ids([task_id])

            transaction.on_commit(func=lambda: task.apply_async())
            return ret

    def handle_total_records_defined(self, recovering=False):
        """total records is known now. Calculate roundtrips and start parallel harvesting tasks"""
        with transaction.atomic():
            self.phase = HarvestingPhaseEnum.DOWNLOAD_RECORDS.value

            round_trips = (self.total_records //
                           self.max_step_size)
            round_trips += 1 if self.total_records % self.max_step_size > 0 else 0

            from registry.tasks.harvest import \
                call_fetch_records  # to avoid circular import errors
            # The request context is the job's own, decided by nothing the loop
            # changes: read it ONCE. It answers `change_log.first()` and the
            # user row of that history per call, and this loop ran it per round
            # trip - the fan-out of a big catalogue paid two SELECTs per
            # planned page for a dict which never varied (#1392).
            http_request = self._http_request()
            task_ids = []
            tasks = []
            for number in range(0, round_trips):
                task_id = uuid4()
                task = call_fetch_records.s(
                    harvesting_job_id=self.pk,
                    start_position=number * self.max_step_size + 1,
                    recovering=recovering,
                    http_request=http_request
                )
                task.set(task_id=str(task_id))
                task_ids.append(task_id)
                tasks.append(task)

            callback_id = uuid4()
            callback = call_chord_md_metadata_file_to_db.s(
                harvesting_job_id=str(self.pk),
                http_request=http_request,
            )
            callback.set(task_id=str(callback_id))

            self.append_celery_task_ids(task_ids + [callback_id])

            # the harvest runs from now on: the process of the job tells the
            # overview of the background activity what the job is doing
            self.report_process(
                ProcessStatusEnum.RUNNING,
                phase=str(HarvestingPhaseEnum.DOWNLOAD_RECORDS.label),
                total_steps=round_trips + self.total_records + 1)

            # publishing tasks on commit was successfully
            transaction.on_commit(
                lambda: chord(
                    tasks,
                    callback
                ).apply_async(
                    max_retries=300,
                    interval=1)
            )

        self.log(
            description=f"phase {HarvestingPhaseEnum.DOWNLOAD_RECORDS.value} started. {round_trips} round trips with step size {self.max_step_size} are needed."
        )

    # FUTURE: implement three phases
    # 1. fetch total_records
    # 2. get statistic information about the average response duration with different step sizes
    # 3. start harvesting with the best average response duration step settings

    def build_process(self):
        """Build the process which reports this job in the background activity.

        A harvest is long running work which is done by workers without a
        request to attach a process to, so the job creates its process while it
        is created and the tasks of the job keep it up to date until the job
        decided about itself.

        Returns:
            BackgroundProcess: a process naming the catalogue which is harvested
        """
        # imported here, because the process only reports this job and is not a
        # part of its result
        from notify.models import BackgroundProcess

        service = self.service if getattr(self, 'service_id', None) else None
        title = getattr(service, 'title', None)
        return BackgroundProcess.objects.create(
            phase="Background process created",
            process_type=ProcessNameEnum.HARVESTING.value,
            description=f"Harvesting of the catalogue {title}"[:512] if title
            else str(self._meta.verbose_name),
            related_resource_type=ContentType.objects.get_for_model(service)
            if service else None,
            related_id=service.pk if service else None)

    def report_process(self, status, phase=None, total_steps=None):
        """Mirror the state of this job in the process which reports it.

        Args:
            status (ProcessStatusEnum): the status to report
            phase (str): current phase of the harvest, optional
            total_steps (int): amount of steps the harvest is made of, optional

        Returns:
            int: amount of processes which were updated
        """
        from notify.models import BackgroundProcess

        return BackgroundProcess.objects.report(
            self.background_process_id, status, phase=phase,
            total_steps=total_steps)

    def fail_process(self, error):
        """Report that a task of this job gave up.

        A page which keeps failing never completes the harvest, so without this
        report the harvest would stay as running in the overview of the
        background activity although it ended.
        """
        from notify.models import BackgroundProcess

        BackgroundProcess.objects.log(
            self.background_process_id, f"An error occurred: {error}")
        return self.report_process(
            ProcessStatusEnum.FAILED,
            phase=f"An error occurred: {str(error)[:400]}")

    def report_process_attention(self, flag, phase=None):
        """Tell the process which reports this job that a human is awaited.

        The import watchdog of #1038 decides that a run stands until somebody
        acts - the backlog is queued and nobody consumes it, or its messages
        are gone and the supported repair is a command. The verdict is on the
        job; the flag here is what makes the state of the process answer the
        same thing for the background job center (#1207).

        Args:
            flag (bool): whether the run stands for a human
            phase (str): phase to report with the decision, optional

        Returns:
            int: amount of processes which were updated
        """
        from notify.models import BackgroundProcess

        return BackgroundProcess.objects.set_action_required(
            self.background_process_id, flag, phase=phase)

    def save(self, skip_history_when_saving=True, *args, **kwargs):
        if self._state.adding and self.background_process_id is None:
            self.background_process = self.build_process()
        if self._state.adding and self.service:
            return self.handle_adding(*args, **kwargs)
        elif self.phase == HarvestingPhaseEnum.ABORT.value:
            with transaction.atomic():
                self.abort()
                saved = super(HarvestingJob, self).save(*args, **kwargs)
                self.report_process(
                    ProcessStatusEnum.ABORTED,
                    phase=str(HarvestingPhaseEnum.ABORTED.label))
                return saved
        elif self.total_records == 0 and self.phase != HarvestingPhaseEnum.ABORTED.value:
            # Valid empty SearchResults answers complete with zero records.
            # Unusable and refused answers are marked ABORT before save.
            self.done_at = now()
            self.phase = HarvestingPhaseEnum.COMPLETED.value
            saved = super(HarvestingJob, self).save(*args, **kwargs)
            self.report_process(
                ProcessStatusEnum.COMPLETED,
                phase=str(HarvestingPhaseEnum.COMPLETED.label))
            return saved

        # see docs of django-simple-history
        # https://django-simple-history.readthedocs.io/en/latest/querying_history.html#save-without-creating-historical-records
        # we only create a record by default for creating objects.
        self.skip_history_when_saving = skip_history_when_saving

        ret = super(HarvestingJob, self).save(*args, **kwargs)
        del self.skip_history_when_saving
        return ret

    def _http_request(self):
        if self.service:
            first_history = self.change_log.first()
            created_by = first_history.history_user if first_history else None
            return {
                "path": "somepath",
                "method": "GET",
                "content_type": APPLICATION_JSON,
                "data": {},
                "user_pk": created_by.pk
            } if created_by else None
        else:
            # a run without a catalogue is the file import: it is started by the
            # deployment itself, no request stands behind it and its history names
            # no user. Its context is the superuser the deployment seeded - named
            # by the value the deployment configured (settings.MRMAP_USER), never
            # by a username hardcoded in the code, which aborted the first stored
            # file of such a run on every deployment naming its admin differently
            # (#1278)
            return {
                "path": "somepath",
                "method": "GET",
                "content_type": APPLICATION_JSON,
                "data": {},
                "user_pk": get_user_model().objects.get(
                    username=settings.MRMAP_USER).pk
            }

    def get_record_types(self):
        record_types = []
        if self.harvest_datasets:
            record_types.append("dataset")
        if self.harvest_services:
            record_types.append("service")
        if self.harvest_applications:
            record_types.append("application")
        return record_types

    def get_total_records(self, document):
        """how many records the catalogue counted for its answer; the tree is the one
        document the check of that answer parsed, its bytes are read no second time
        (#1412)"""
        ns = {
            "csw": NAMESPACE_LOOKUP["csw_2_0_2"]
        }
        search_results = document.find(
            ".//csw:SearchResults",
            namespaces=ns
        )
        if search_results is None:
            # a response document which is well typed but names no SearchResults names no records;
            # the AttributeError of the missing node was an MrMap crash which aborted the whole run
            # instead of leaving it to the fallback and the log of a count which stays 0 (#815)
            return 0
        matched = search_results.get("numberOfRecordsMatched", "")
        return int(matched) if matched.isascii() and matched.isdecimal() else 0

    def fetch_total_records(self) -> int:
        client = self.service.client

        first_response: Response = client.send_request(
            request=client.get_records_request(
                xml_constraint=client.get_constraint(record_types=self.get_record_types())),
            timeout=60)

        checked = self._check_answer(first_response)
        if not checked.ok:
            self.total_records = 0
            self.phase = HarvestingPhaseEnum.ABORT.value
            self.save()
            return self.total_records

        self.total_records = self.get_total_records(checked.document)
        if not self.total_records:
            second_response: Response = client.send_request(
                request=client.get_records_request(
                    type_names="csw:Record",
                    xml_constraint=client.get_constraint(record_types=self.get_record_types())),
                timeout=60)

            checked = self._check_answer(second_response)
            if not checked.ok:
                self.total_records = 0
                self.phase = HarvestingPhaseEnum.ABORT.value
                self.save()
                return self.total_records

            search_results = checked.document.find(
                ".//csw:SearchResults", namespaces={"csw": NAMESPACE_LOOKUP["csw_2_0_2"]})
            matched = None if search_results is None else search_results.get("numberOfRecordsMatched")
            if matched is None or not matched.isascii() or not matched.isdecimal():
                self.total_records = 0
                self.phase = HarvestingPhaseEnum.ABORT.value
                self.log(
                    description="GetTotalRecords failed",
                    extented_description=(
                        f"The fallback answer from {second_response.request.url} "
                        "contains no valid csw:SearchResults numberOfRecordsMatched.\n"
                        f"http status code: {second_response.status_code}\n"
                        f"response:\n{second_response.text}"),
                    level=LogLevelEnum.ERROR.value,
                    kind=LogKindEnum.REMOTE_ERROR.value,
                )
                self.save()
                return self.total_records

            self.total_records = int(matched)

        if self.total_records:
            # the size the fan-out is planned with is what the catalogue answers, not a default
            # nobody chose (#694); the probe shrinks max_step_size before this save, so the run
            # is planned and remembered with the size the service is known to answer
            self.probe_max_step_size()

        self.save()
        return self.total_records

    def get_request_timeout(self, max_records: int) -> int:
        """How long one GetRecords request for a page of this size may take (#694).

        The time scales with the requested size: a catalogue which answers a big page slowly
        must not be answered with a timeout, because that would read as a size which does not
        work and shrink the harvest towards smaller pages for no reason.
        """
        return int(min(
            HARVESTING_REQUEST_TIMEOUT_MAX_SECONDS,
            HARVESTING_REQUEST_TIMEOUT_BASE_SECONDS
            + max_records * HARVESTING_REQUEST_TIMEOUT_PER_RECORD_SECONDS))

    def probe_max_step_size(self) -> int:
        """Ask the catalogue which page size it answers, before the fan-out is planned (#694).

        One GetRecords request with resultType=hits asks about a size without asking for
        records; a catalogue which cannot answer that many records per request refuses such a
        request the same way it refuses the real ones. Halving down to MIN_STEP_SIZE finds the
        biggest size the service answers, and that size is what handle_total_records_defined
        plans the fan-out with - and what complete_harvest keeps on the catalogue as the size
        this service is known to answer. The size the run starts from is never exceeded, the
        probe only ever shrinks it. A server error is no answer about a size: it raises like
        anywhere else on the request path and gets retried or ends the job as #690 defines.
        """
        client = self.service.client
        planned = self.max_step_size
        hint = client.advertised_max_records()
        size = min(planned, hint) if hint else planned
        while True:
            response: Response = client.send_request(
                request=client.get_records_request(
                    result_type="hits",
                    max_records=size,
                    start_position=1,
                    xml_constraint=client.get_constraint(
                        record_types=self.get_record_types())),
                timeout=self.get_request_timeout(size))
            if not self._check_xml_response(response):
                break
            if size <= MIN_STEP_SIZE:
                # even the smallest size is refused; the run stays at it and every page of it
                # leaves the trace of missing records which #690 defines
                break
            halved = max(size // 2, MIN_STEP_SIZE)
            self.log(
                level=LogLevelEnum.WARNING.value,
                description=f"catalogue refused GetRecords with maxRecords={size}, probing {halved}")
            size = halved
        if size != planned:
            self.max_step_size = size
            self.log(
                description=f"catalogue answers GetRecords with maxRecords={size}; the harvest is planned with that size")
        return self.max_step_size

    def _log_response_error(self, response):
        extented_description = {
            "url": response.request.url,
            "status_code": response.status_code,
            "content": response.content
        }
        self.log(
            level=LogLevelEnum.ERROR.value,
            kind=LogKindEnum.REMOTE_ERROR.value,
            description="Response Error",
            extented_description=str(extented_description),
        )

    def log_missing_records(self, request, start_position, received):
        """Name the records a page of this run did not deliver.

        A page which came back short and a page which the catalogue refused both leave a snapshot
        behind which is shorter than the run planned. The log of it is what makes such a run visibly
        incomplete: the harvest history keeps it out of the complete snapshots and the harvest alert
        of the catalogue answers it (#690).
        """
        should_return_count = self.max_step_size if start_position + \
            self.max_step_size < self.total_records else self.total_records - start_position

        if received >= should_return_count:
            return
        self.log(
            level=LogLevelEnum.WARNING.value,
            kind=LogKindEnum.COUNT_MISSMATCH.value,
            description=f"{received}<{should_return_count}",
            extented_description=f"Only {received} received from {should_return_count} possible records.\n" +
            f"URL: {request.url}"
        )

    def _parse_answer(self, content):
        """the document a remote service answered with, or None when it is no XML at all; entities
        and the network are off, because this document is not ours"""
        try:
            return parse_untrusted(content)
        except Exception:
            return None

    def _check_answer(self, response) -> CheckedResponse:
        """read a catalogue's answer once and classify it (#1412).

        The hardened parser of ``_parse_answer`` is the only read of the bytes: a
        successful answer hands its tree to the caller, so the page storage and the
        count read work on this document instead of parsing the same bytes again. A
        refusal is the exception report of whichever namespace prefix the service
        chose (#815); malformed XML or a status which is not ok is nothing to work
        with. An answer which cannot be worked on leaves the Response Error of #689
        in the run's log, and only the server error class raises for a retry. The
        tree lives no longer than the call which stored its page."""
        document = None if not response.ok else self._parse_answer(response.content)
        if document is not None:
            if not document.xpath(EXCEPTION_REPORT_XPATH):
                return CheckedResponse(
                    response=response,
                    outcome=AnswerOutcome.DOCUMENT,
                    document=document)
            outcome = AnswerOutcome.EXCEPTION_REPORT
        else:
            outcome = AnswerOutcome.UNUSABLE
        self._log_response_error(response=response)
        # only the server error class is worth another request; a chained comparison like
        # ">= 500 <= 600" asks "500 <= 600" and would retry everything from 500 upwards (#689)
        if 500 <= response.status_code < 600:
            raise InternalServerError
        return CheckedResponse(response=response, outcome=outcome)

    def _check_xml_response(self, response):
        """whether the answer is no document to work with: no XML at all, or an exception report of
        whichever namespace prefix the service chose instead of the requested document (#815). The
        bool facade of ``_check_answer`` for callers which need no tree."""
        return not self._check_answer(response).ok

    def get_stored_page_count(self, request) -> int:
        """how many records this job already stores for exactly this request; the requested url
        carries maxRecords and startPosition, so it is the identity of a page"""
        return TemporaryMdMetadataFile.objects.filter(
            job=self, requested_url=request.url).count()

    def fetch_records(self, start_position, check_existing=True) -> int:
        """Download the records of one planned page.

        The page is asked for with the step size this job plans with. A catalogue which refuses
        exactly that size is not answered with the loss of the whole page: the still missing part
        of the page's range is asked again with a halved size, down to MIN_STEP_SIZE - bounded
        and inside this one task, so the chord of the run stays flat (#694). A page which stays
        without records even at the smallest size is answered the way #690 defines it: the log
        names the records this run did not deliver.
        """
        client = self.service.client
        request = client.get_records_request(
            max_records=self.max_step_size,
            start_position=start_position,
            result_type="results",
            xml_constraint=client.get_constraint(
                record_types=self.get_record_types())
        )

        # a page whose records are already stored is complete, so nothing is asked of the remote
        # service for it again: every scheduled tick which fires while a harvest is running
        # redelivers the whole fan-out and would otherwise download every page a second time
        # (#688). The transactional check inside _store_page stays in place, because the row
        # count read under the job lock is what guards two workers storing the same page at the
        # same time.
        if check_existing:
            existing_count = self.get_stored_page_count(request)
            if existing_count:
                return existing_count

        received = self._fetch_range(
            client=client,
            start_position=start_position,
            size=self.max_step_size,
            check_existing=check_existing)

        if received is None:
            # the job was completed or aborted while this page was downloading
            return 0

        self.log_missing_records(
            request=request, start_position=start_position, received=received)
        return received

    def _fetch_range(self, client, start_position, size, check_existing):
        """Fetch the records of the range [start_position, start_position + size) and answer how
        many arrived; None if the job closed while the range was downloading.

        The whole range is asked for with `size` first, and a catalogue which answers that
        request - even with fewer records than asked for - ends the page with one request like
        before: fewer records than promised is the answer of the end of a catalogue as much as of
        a silent cap, and only the trace of #690 tells the two apart, so re-asking smaller sizes
        on every short page would multiply the requests to the remote service for a guess. Only
        a request which comes back without any record - the usual answer to a maxRecords the
        catalogue refuses - makes the missing part of the range ask again with a halved size.
        Once the range is on a smaller size which answers, its rest is harvested at that size;
        a page grows back to the planned size only with the next run, where the probe of #694
        measures it against the catalogue again.
        """
        position = start_position
        remaining = size
        step_size = size
        received = 0
        while remaining > 0:
            request = client.get_records_request(
                max_records=step_size,
                start_position=position,
                result_type="results",
                xml_constraint=client.get_constraint(
                    record_types=self.get_record_types())
            )
            stored, refused, planned_page = self._fetch_range_step(
                client, request, position, check_existing, step_size, size)
            if stored is None:
                return None
            if stored:
                received, position, remaining = self._advance_range(
                    stored, received, position, remaining)
                if planned_page:
                    # the catalogue answered the planned size; the page is done with its answer,
                    # a possible shortage is the trace of #690
                    break
                continue
            step_size = self._halved_step_size(
                received, position, step_size, size, refused)
            if step_size is None:
                break
        return received

    def _fetch_range_step(self, client, request, position, check_existing,
                          step_size, size):
        """One iteration of the range: the records another run already
        stored for this request when the range re-asks existing ones, the
        catalogue's answer otherwise.

        Answers the number of stored records - None when the job is not
        open for downloading anymore, 0 when the request was refused or
        came back without records - together with whether it was refused,
        and whether this answer ends the page at the planned size.
        """
        if check_existing:
            stored = self.get_stored_page_count(request)
            if stored:
                return stored, False, step_size == size
        stored, refused = self._fetch_range_response(
            client, request, position, step_size)
        return stored, refused, bool(stored) and step_size == size

    @staticmethod
    def _advance_range(stored, received, position, remaining):
        """The counters after one page of the range took its records in."""
        return received + stored, position + stored, remaining - stored

    def _fetch_range_response(self, client, request, position, step_size):
        """Ask the catalogue for one step of the range and store the answer.

        Two deliveries of exactly this step which overlap ask the catalogue once
        (#1411): the one which takes the page's claim makes the request, the other
        joins what it finds out instead of making a request of its own. What the page
        is worth to the run does not depend on which of them downloaded it - the
        records are stored by whoever brought them, and the count of a joined page is
        the count its holder stored. Which size a refused step is asked next (#694)
        and what a page which stays without records costs the snapshot (#690) are
        decided from the same answer either way. A delivery which arrives after the
        flight is over is not a joiner: it asks, like every attempt before this
        change.

        Answers the number of stored records - 0 when the request was
        refused or came back without records - together with whether it
        was refused, and None stored count when the job is not open for
        downloading anymore.
        """
        claim = self._page_claim(request, step_size)
        joined = self._joined_page(claim, request)
        if joined is not None:
            return joined
        try:
            return self._fetch_page(client, request, position, step_size, claim)
        except Exception:
            # the task retries this page, and the retry - like every delivery
            # waiting for the page - must not wait out a claim nobody works under
            # anymore; the rows of a page whose storage failed are not stored, so
            # the claim is the only thing to hand back here
            claim.release()
            raise

    def _fetch_page(self, client, request, position, step_size, claim):
        """Ask the catalogue one step of the range, store its answer and leave
        behind what the deliveries which joined this page have to know about it.

        The outcome is left after the transaction which stored the page, so a
        delivery which reads it reads a page whose records are in the backlog.
        """
        response: Response = client.send_request(
            request=request,
            timeout=self.get_request_timeout(step_size))
        checked = self._check_answer(response)
        if not checked.ok:
            claim.finish((PAGE_REFUSED, 0))
            return 0, True
        stored = self._store_page(checked, request, start_position=position)
        if stored is None:
            # the job closed while the page was downloading: nothing is stored and
            # the page stays unclaimed, so a delivery waiting for it takes it over
            # and closes the same way
            claim.release()
            return None, False
        claim.finish((PAGE_STORED, stored) if stored else (PAGE_EMPTY, 0))
        return stored, False

    def _joined_page(self, claim, request):
        """What this delivery learns about a page another delivery is fetching.

        Answers the records and the refusal of that page - the shape
        ``_fetch_range_response`` answers a page in - or None when this delivery has
        to ask the catalogue itself: nobody held the page, the delivery which did is
        gone with its claim, or it stayed silent past the wait this delivery is
        willing to wait for it.

        The claim is taken before anything is read, and an outcome is only read by a
        delivery which found the claim held. An outcome belongs to the deliveries
        which overlapped with the request it answers: the next attempt of the run is
        expected to ask a refusing catalogue again (#694) and to find records an
        earlier attempt did not store (#690), so answering it from the leftover of a
        finished flight would silence exactly the retries those answers exist for.

        The wait reads the claim and never the backlog: the rows of a page are
        visible only once the transaction which stored them committed, which is the
        moment its holder leaves its outcome behind anyway, and a page whose records
        the import already consumed is gone from the backlog without ever having
        been missing.
        """
        if claim.acquire():
            # nobody works under this page's claim, so this delivery is not a waiter
            # - it is the one which asks the catalogue
            return None
        pause = _setting("HARVESTING_PAGE_POLL_SECONDS", HARVESTING_PAGE_POLL_SECONDS)
        pause_max = max(pause, _setting(
            "HARVESTING_PAGE_POLL_MAX_SECONDS", HARVESTING_PAGE_POLL_MAX_SECONDS))
        deadline = time.monotonic() + self._page_wait_seconds(claim)
        while time.monotonic() < deadline:
            time.sleep(pause)
            pause = min(pause * 2, pause_max)
            answer = claim.answered()
            if answer is not None:
                return self._page_outcome(answer)
            if not claim.held() and claim.acquire():
                # the delivery which claimed the page is gone: it died, or its
                # request outlived the claim it took. This one takes the page over
                # under a claim of its own, which the next delivery joins.
                return None
        # the claim is held past everything this delivery was willing to wait for.
        # Asking for the page anyway is the honest answer: a page which is never
        # fetched is missing from the snapshot, while two deliveries bringing one
        # page is a race the storage of the page settles under the job's lock
        # anyway (#688).
        self.log(
            level=LogLevelEnum.WARNING.value,
            description="fetched a page another delivery still claims",
            extented_description=(
                "The GetRecords request was claimed by another delivery which did "
                f"not answer within the wait this run waits for.\nURL: {request.url}"))
        return None

    @staticmethod
    def _page_outcome(answer):
        """The outcome another delivery left for a page, in the shape this flow
        answers a page in."""
        kind, records = answer
        return records, kind == PAGE_REFUSED

    def _page_claim(self, request, step_size) -> SingleFlight:
        """The single flight of exactly this page of exactly this run (#1411).

        The claim lasts as long as the request it protects - the timeout this page
        is asked with, plus the time its answer costs to store - so a healthy
        delivery is never cut short by the claim it holds, while a delivery which
        died keeps the page from a second attempt for no longer than one request.
        """
        return SingleFlight(
            key=self._page_claim_key(request),
            lease_seconds=self.get_request_timeout(step_size)
            + _setting("HARVESTING_PAGE_LEASE_GRACE_SECONDS",
                       HARVESTING_PAGE_LEASE_GRACE_SECONDS))

    def _page_claim_key(self, request) -> str:
        """The fingerprint of one planned page: this run, its catalogue, the
        credentials the request goes out with and the GetRecords request itself.

        The url carries the effective query - the constraint, the type names, the
        result type, the size and the position - which is what
        ``get_stored_page_count`` already treats as the identity of a page. The run
        and its credentials are what no url tells apart: two runs of one catalogue
        are two snapshots and never share a page, and the same url asked of a
        service with someone else's credentials is a different question. A digest
        because the url of a catalogue is up to 4096 characters long and a cache key
        wants a fixed size.
        """
        auth = None
        if self.service_id is not None:
            try:
                # the client of the service read the credentials to build its
                # session, so this is the related object it already has
                auth = self.service.auth
            except ObjectDoesNotExist:
                auth = None
        fingerprint = hashlib.sha256(json.dumps({
            "job": str(self.pk),
            "service": str(self.service_id),
            "auth": None if auth is None else f"{type(auth).__name__}:{auth.pk}",
            "request": request.url,
        }, sort_keys=True).encode("utf-8")).hexdigest()
        return f"{PAGE_CLAIM_PREFIX}{fingerprint}"

    def _page_wait_seconds(self, claim) -> float:
        """How long this delivery waits for a page it joined.

        Bounded by the claim of the page - a delivery which is healthy answers
        within the time it asked for - and by what the deployment is willing to
        stand a waiting worker for.
        """
        cap = _setting("HARVESTING_PAGE_WAIT_CAP_SECONDS",
                       HARVESTING_PAGE_WAIT_CAP_SECONDS)
        return claim.lease_seconds if cap is None else min(claim.lease_seconds, cap)

    def _halved_step_size(self, received, position, step_size, size, refused):
        """What a page without any record means for the size of the next
        request: this range is done at the end of the catalogue or at the
        floor size, or the missing part is asked with a halved size.
        """
        if received and self.total_records is not None and position > self.total_records:
            # this range reaches beyond the records the catalogue counted for this run; what
            # is missing is answered by log_missing_records, not by more requests
            return None
        if step_size <= MIN_STEP_SIZE:
            return None
        halved = max(step_size // 2, MIN_STEP_SIZE)
        self.log(
            level=LogLevelEnum.WARNING.value,
            description=(
                f"GetRecords with maxRecords={step_size} at startPosition {position} "
                f"{'was refused' if refused else 'came back without records'}, "
                f"the missing part is asked with {halved}"))
        return halved

    def _store_page(self, checked, request, start_position):
        """Store the records of one answered GetRecords response.

        The records are cut out of the tree the check of the answer parsed - the page
        body is not read a second time (#1412), and the tree stays inside this call.

        Answers None when the job is not open for downloading anymore, and the number of stored
        records otherwise - which is the count another worker stored when it won the race for
        exactly this request under the job lock (#688).
        """
        tree = checked.document

        # Preserve profile roots as well as ISO roots for the existing importer.
        # Only direct result children are records: nested MD_Metadata elements
        # belong to their enclosing record and must never become extra rows.
        md_elements = tree.xpath(
            "//csw:SearchResults/*", namespaces={"csw": NAMESPACE_LOOKUP["csw_2_0_2"]})
        md_elements = [node for node in md_elements if isinstance(node.tag, str)]
        iso_root = f"{{{NAMESPACE_LOOKUP['gmd']}}}MD_Metadata"
        unsupported = sorted({node.tag for node in md_elements if node.tag != iso_root})
        if unsupported:
            self.log(
                level=LogLevelEnum.WARNING.value,
                kind=LogKindEnum.REMOTE_ERROR.value,
                description="GetRecords returned non-standard metadata roots",
                extented_description=(
                    f"URL: {request.url}\nRecord roots: {', '.join(unsupported)}\n"
                    "Records are retained for import and error inspection."))
        datestamp = timezone.now()

        with transaction.atomic():
            job = HarvestingJob.objects.select_for_update().get(pk=self.pk)
            if job.done_at is not None or job.phase > HarvestingPhaseEnum.DOWNLOAD_RECORDS:
                return None
            existing_count = self.get_stored_page_count(request)
            if existing_count:
                return existing_count
            db_md_metadata_file_list = []
            records_count = len(md_elements)

            for idx, md_metadata in enumerate(md_elements, start=1):
                db_md_metadata_file: TemporaryMdMetadataFile = TemporaryMdMetadataFile(
                    job=self,
                    request_id=datestamp,
                    requested_url=request.url,
                    download_duration=checked.response.elapsed / records_count
                )

                # save the file without saving the instance in db... this will be done with bulk_create
                xml_bytes = etree.tostring(
                    md_metadata,
                    xml_declaration=True,
                    encoding="UTF-8",
                    pretty_print=True
                )

                db_md_metadata_file.md_metadata_file.save(
                    name=f"record_nr_{idx + start_position}",
                    content=ContentFile(content=xml_bytes),
                    save=False)
                db_md_metadata_file_list.append(db_md_metadata_file)

            db_objs = TemporaryMdMetadataFile.objects.bulk_create(
                objs=db_md_metadata_file_list,
                ignore_conflicts=True,
                batch_size=50
            )
            return len(db_objs)


class HarvestingJobTaskId(models.Model):
    """The id of a task which a harvesting job published and has not seen report in.

    The job used to carry these ids in an array field of its own row, which grew
    with every chord it published and which every ordinary read of the job loaded
    and parsed - a job which survived a few crash/recoveries of a 411k backlog
    had one of those rows parse for seconds per request (#892). One row per id
    keeps the row of the job constant: an id is registered when its task is
    published and removed when the task reports in (see
    ``registry/tasks/harvest.py``, ``HarvestingTask.after_return``) or when the
    job is aborted (see ``HarvestingJob.abort``), so the table holds the tasks
    which could still be revoked - and no history of the ones which finished.
    """
    job = models.ForeignKey(
        to=HarvestingJob,
        on_delete=models.CASCADE,
        related_name="celery_task_ids",
        related_query_name="celery_task_id")
    task_id = models.UUIDField(unique=True)
    # the delivery of the task which created the job: its id is kept when the
    # job ends, because a redelivery of that message has to find this job
    # instead of starting a second harvest (see create_harvesting_job)
    creation = models.BooleanField(default=False)


#: The subdirectory of MEDIA_ROOT under which a harvesting run stores the
#: records it downloaded; the cleanup in ``registry/tasks/harvest.py`` knows
#: no other place these files live and never deletes outside it (#1237)
TEMPORARY_MD_METADATA_FILE_SUBDIR = "temporary_md_metadata_file"

#: The sub-path inside that directory which holds the documents of a
#: registration's reference work rows (#1263). It is a path segment, never a
#: job id, so the harvesting cleanup - which discovers jobs by numeric
#: directory names and refuses names outside its own prefix - cannot reach a
#: registration file, and a registration sweep never reaches a harvest file.
#: No row is ever stored under a ``None`` directory of a new layout: a
#: registration file names its owning process, a harvesting file its job.
REGISTRATION_FILE_SUBDIR = "registration"


def response_file_path(instance, filename):
    # registration work rows live below a distinct per-process prefix; they
    # have no job and must never share the harvesting layout (#1263). The
    # shared document acquisitions of #1410 store below the very same
    # prefix - the registration sweep owns that tree for both kinds of row.
    if instance.background_process_id is not None:
        return (f'{TEMPORARY_MD_METADATA_FILE_SUBDIR}/'
                f'{REGISTRATION_FILE_SUBDIR}/{instance.background_process_id}/{filename}')
    # file will be uploaded to MEDIA_ROOT/temporary_md_metadata_file/<job_id>/<filename>
    return f'{TEMPORARY_MD_METADATA_FILE_SUBDIR}/{instance.job_id}/{filename}'


def _single_described_resource_q():
    """The Q which exactly one selected described resource of a work row answers.

    A registration reference names the element it describes with one concrete
    foreign key - never a GenericForeignKey, never an inference from title or
    url (#1263). This is that declaration as a database constraint.
    """
    described = [
        "described_wms", "described_wfs",
        "described_layer", "described_featuretype"]
    single = Q()
    for selected in described:
        condition = Q()
        for field in described:
            condition &= Q(**{f"{field}__isnull": field != selected})
        single |= condition
    return single


class TemporaryMdMetadataFile(models.Model):
    """This are the unhalded records.

    A row of this table is a disposable work item, not a ledger (#1263): the
    owner of the row differs by flow and is exclusive. A harvesting run owns
    its rows through ``job`` and decides them through ``has_import_error``;
    a registration owns its rows through ``background_process`` and decides
    them with the claim/lease state below. A successful import deletes the
    row and, after the commit, its stored file - the absence of the row is
    the proof of success, and a duplicate delivery which finds no row does
    nothing. A final failure keeps the row and, when one was downloaded, its
    file for inspection and for the retry of #1265.
    """
    job: HarvestingJob = models.ForeignKey(
        to=HarvestingJob,
        on_delete=models.CASCADE,
        verbose_name=_("harvesting job"),
        null=True,
        related_name="temporary_md_metadata_files",
        related_query_name="temporary_md_metadata_file")
    # the collecting background process of a registration reference (#1263).
    # Distinct from ``job``: exactly one owner holds a valid row, the failed
    # work item of a registration lives and dies with its process - deleting
    # the process (explicitly or through the retention of #1208) takes the
    # row and its file, while the permanent records and their relations stay.
    background_process = models.ForeignKey(
        to=BACKGROUND_PROCESS_REF,
        on_delete=models.CASCADE,
        verbose_name=_("background process"),
        null=True,
        editable=False,
        related_name="registration_work_items",
        related_query_name="registration_work_item")
    # the shared document acquisition this reference draws its document
    # from (#1410).
    # Rows planned before #1410 - and a retried reference whose acquisition
    # drained in between - answer None: such a reference fetches and stores
    # its own document exactly the way #1263 always did. The reference row
    # stays the unit of the outcome whatever shares the fetch: SET_NULL
    # keeps it readable after its acquisition drained with the last open
    # reference pointing at it.
    acquisition = models.ForeignKey(
        to="registry.RegistrationDocumentAcquisition",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("document acquisition"),
        related_name="references",
        related_query_name="reference")
    md_metadata_file: FieldFile = models.FileField(
        verbose_name=_("response"),
        help_text=_(
            "the content of the http response, or of the imported file"),
        upload_to=response_file_path)
    re_schedule = models.BooleanField(
        default=False,
        help_text=_("to re run to db task"))
    has_import_error = models.BooleanField(
        default=False,
        editable=False,
        help_text=_("signals if this object can't be imported")
    )
    import_error = models.TextField(
        verbose_name=_("import error"),
        help_text=_("raised error while importing"),
        default="",
        blank=True)
    request_id = models.DateTimeField(null=True)
    requested_url = models.URLField(
        max_length=4096,
        null=True)
    download_duration = models.DurationField(
        null=True,
        blank=True,
        verbose_name=_("download duration"),
        help_text=_("This is the duration it tooked proportionately to download this record. "
                    "This means if the GetRecords response contains 50 records for example, "
                    "the request duration was 50 * self.download_duration"))

    # ---- registration reference identity and work state (#1263) ----------
    # The fixed-size identity of one logical reference: the SHA-256 digest of
    # (described resource label, described resource pk, exact advertised url)
    # computed at planning time. It replaces the full 4096-character url in
    # any unique key; unique per owning process (see Meta), and never set on
    # a harvesting row, whose old identity and indexes stay untouched.
    reference_key = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("reference key"),
        help_text=_(
            "sha-256 digest of the described resource and the advertised "
            "url of this reference; set only on registration work rows"))
    # The described element, concretely typed - one of these four on a
    # registration row (see the check constraint), none on a harvesting row.
    # CASCADE removes the work row with the described resource; SET_NULL would
    # leave a background-process row with no described resource and violate
    # the planned-row check constraint during deletion (#1759).
    described_wms = models.ForeignKey(
        to="registry.WebMapService",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        editable=False,
        related_name="registration_work_items",
        related_query_name="registration_work_item")
    described_wfs = models.ForeignKey(
        to="registry.WebFeatureService",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        editable=False,
        related_name="registration_work_items",
        related_query_name="registration_work_item")
    described_layer = models.ForeignKey(
        to="registry.Layer",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        editable=False,
        related_name="registration_work_items",
        related_query_name="registration_work_item")
    described_featuretype = models.ForeignKey(
        to="registry.FeatureType",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        editable=False,
        related_name="registration_work_items",
        related_query_name="registration_work_item")
    # the minimal immutable display snapshot: a reference of a run which
    # outlives its described element still answers what it described.
    described_display = models.CharField(
        max_length=512,
        blank=True,
        default="",
        editable=False,
        verbose_name=_("described resource"),
        help_text=_(
            "the readable name the described element carried at planning "
            "time; kept when the element was removed since"))

    # the work state of a registration reference (see ReferenceWorkStateEnum);
    # a successful import never lands here - it deletes the row. Harvesting
    # rows carry the default and never read it; that flow decides by
    # ``has_import_error``.
    state = models.PositiveSmallIntegerField(
        choices=ReferenceWorkStateEnum.choices,
        default=ReferenceWorkStateEnum.PENDING.value,
        editable=False,
        verbose_name=_("work state"),
        help_text=_(
            "pending, leased or failed state of a registration reference; "
            "harvesting rows never move it"))
    # the single-use permit of the current delivery: only a worker holding
    # the token stored here may report an outcome for this row (#1263).
    claim_token = models.UUIDField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("claim token"),
        help_text=_(
            "token of the delivery which currently leases this row; an "
            "outcome reported under another token is discarded"))
    lease_expires_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("lease expires at"),
        help_text=_(
            "until when the current claim may work; a row whose lease ran "
            "out is eligible for a new claim and for recovery"))
    attempt_count = models.PositiveIntegerField(
        default=0,
        editable=False,
        verbose_name=_("attempt count"),
        help_text=_(
            "how many deliveries have claimed this row; retries included, "
            "and an attempt which never decided the row leaves the process "
            "counters untouched"))
    error_kind = models.CharField(
        max_length=64,
        blank=True,
        default="",
        editable=False,
        choices=ReferenceErrorKind.choices,
        verbose_name=_("error kind"),
        help_text=_(
            "machine-readable kind of the last failed decision of this "
            "reference; empty while it never failed"))
    error_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("error at"),
        help_text=_(
            "the moment the last failed decision of this reference was "
            "recorded"))

    objects: TemporaryMdMetadataFileManager = TemporaryMdMetadataFileManager()

    class Meta:
        indexes = [
            models.Index(
                fields=["job_id", "-id"]),
            # the duplicate guard of a stored page (#688) asks how many files
            # of this job already carry exactly this requested url; without
            # an index on the url the count reads every file row of the job
            # per page - the audit row "_store_page" of
            # celery-task-orm-audit (#1392). The access method is HASH, not
            # the default btree on purpose, twice over: the guard is a pure
            # equality (a hash index answers equality only, which is all
            # this shape asks), and a btree refuses index rows over ~2.7 KB
            # while this URLField stores 4096 - a GetRecords GET carrying a
            # big filter XML would break the INSERT of the file itself once
            # indexed that way (#1263 learned the same lesson for the
            # registration identity). Postgres hash indexes are
            # single-column, so the index names the url alone: the url
            # repeats across jobs at most by page, and the job filter then
            # reads a handful of rows instead of the whole backlog.
            HashIndex(
                fields=["requested_url"],
                name="tmpmd_page_dedup_idx"),
            # the count of the files of a job which failed to import, which is one
            # of the numbers of the progress of a job, is answered out of this index
            # alone: without it the count reads the entries of every file of the job
            # to find the failed ones among them (#886)
            models.Index(
                fields=["job_id", "has_import_error"]),
            # recovery and the paged inspection of outstanding work read a
            # process's rows by state; without this index every eligibility
            # scan would read the harvesting backlog too (#1263)
            models.Index(
                fields=["background_process_id", "state"],
                condition=Q(background_process__isnull=False),
                name="tmpmd_reg_process_state_idx"),
        ]
        constraints = [
            # exactly one owner holds a row. The both-null shape stays
            # allowed and is audited at migration time (#1263): rows written
            # before any owner existed are unknown history and must be read,
            # not silently dropped; new code always names an owner.
            models.CheckConstraint(
                name="tmpmd_metadata_file_single_owner",
                condition=(
                    Q(job__isnull=False, background_process__isnull=True)
                    | Q(job__isnull=True, background_process__isnull=False)
                    | Q(job__isnull=True, background_process__isnull=True))),
            # a registration row is a planned logical reference: it names its
            # identity and exactly one concrete described resource. Harvesting
            # rows answer the first alternative and keep their old identity
            # and indexes untouched.
            models.CheckConstraint(
                name="tmpmd_metadata_file_planned_row_complete",
                condition=(
                    Q(background_process__isnull=True)
                    | (Q(reference_key__isnull=False)
                       & _single_described_resource_q()))),
            # one logical reference per process: the same url advertised for
            # the same resource is one row, while the same url advertised for
            # two different resources are two rows - the key is per described
            # resource and the unique is per process (#1263). The full url
            # never enters a B-tree key.
            models.UniqueConstraint(
                fields=["background_process", "reference_key"],
                condition=Q(background_process__isnull=False),
                name="tmpmd_metadata_file_reference_per_process"),
        ]

    @staticmethod
    def build_reference_key(described, url):
        """The stable identity of one logical reference.

        The SHA-256 digest of the described resource's model label, its
        primary key and the exact advertised url - computed at planning time
        and nowhere else, so a re-plan of the same advertised reference
        reaches the same key and cannot duplicate the work row (#1263). No
        normalization of the url: the contract is the exact capabilities
        advertised string.

        Args:
            described: the concrete element the reference describes (Layer,
                FeatureType, WebMapService or WebFeatureService)
            url (str): the exact advertised reference url

        Returns:
            str: the 64-character hex digest stored in ``reference_key``
        """
        meta = described._meta
        payload = f"{meta.app_label}.{meta.model_name}|{described.pk}|{url}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @property
    def described_resource(self):
        """The concrete element this work row describes, or None for a harvest row."""
        return (self.described_wms or self.described_wfs
                or self.described_layer or self.described_featuretype)

    def claim_for_processing(self, background_process_pk, lease_seconds,
                             allow_failed=False):
        """Take the single-use processing permit of this registration row.

        A delivery claims the existing row - never creates a missing one -
        under a fresh claim token and a bounded lease. Lock order is the
        one the whole collection shares: the background process first, the
        work row second. With the process row locked, the claim also answers
        whether the process still exists: a process deleted while a message
        waited leaves nothing to claim and nothing to publish about.

        Only these shapes are claimable: a PENDING row, a row whose LEASE
        has expired (the previous attempt died with it), and - for the
        explicitly authorized retry of #1265 only - a FAILED row. A
        duplicate concurrent delivery of an unexpired lease claims nothing
        and must do no work with the row.

        Args:
            background_process_pk: the process the signature names as owner
            lease_seconds (int): how long the claim may work
            allow_failed (bool): whether a decided failure may be claimed
                again (the manual retry; automatic deliveries never do)

        Returns:
            tuple|None: ``(claim_token, retried)`` where ``retried`` says the
                row was already FAILED - the outcome of this attempt then
                moves the last-outcome counters instead of the decided ones
                - or None when no claim was given
        """
        from notify.models import BackgroundProcess  # local import: models cycle

        with transaction.atomic():
            process = BackgroundProcess.objects.select_for_update().filter(
                pk=background_process_pk).first()
            if process is None:
                return None
            if process.done_at is not None and not (
                    allow_failed
                    and process.status == ProcessStatusEnum.COMPLETED):
                # the run decided itself while this message waited: a first
                # delivery must not keep writing records for an operation
                # which is over, and only a COMPLETED run is the shape the
                # authorized retry of #1265 works under - a FAILED or
                # ABORTED process is never reopened through a reference
                # claim, whatever a caller asks for.
                return None
            row = TemporaryMdMetadataFile.objects.select_for_update(of=("self",)).filter(
                pk=self.pk).first()
            if (row is None
                    or str(row.background_process_id)
                    != str(background_process_pk)):
                # the row was consumed by a successful worker, belongs to
                # another process, or never existed: a redelivery is a no-op
                return None
            if row.state == ReferenceWorkStateEnum.LEASED.value and (
                    row.lease_expires_at is None or row.lease_expires_at > timezone.now()):
                # an unexpired lease: another delivery is working this very row
                return None
            if row.state == ReferenceWorkStateEnum.FAILED.value and not allow_failed:
                # a decided failure waits for the explicit retry (#1265), not
                # for a redelivery of the original fan-out
                return None

            retried = row.state == ReferenceWorkStateEnum.FAILED.value
            token = uuid4()
            TemporaryMdMetadataFile.objects.filter(pk=self.pk).update(
                state=ReferenceWorkStateEnum.LEASED.value,
                claim_token=token,
                lease_expires_at=timezone.now() + timedelta(seconds=max(60, int(lease_seconds))),
                attempt_count=F("attempt_count") + 1)
            return token, retried

    def release_claim(self, claim_token):
        """Hand a still-undecided leased row back for the next attempt.

        The transport retry of a download releases its lease so the row
        reads PENDING again - the attempt failed, nothing was decided - and
        a competing delivery can claim it. Only the holder of the token may
        release it; a stale worker's release of a re-claimed row would hand
        out the permit twice, which the token check refuses.
        """
        return TemporaryMdMetadataFile.objects.filter(
            pk=self.pk,
            state=ReferenceWorkStateEnum.LEASED.value,
            claim_token=claim_token).update(
                state=ReferenceWorkStateEnum.PENDING.value,
                claim_token=None,
                lease_expires_at=None)

    def import_registration_reference(self):
        """Map, persist and couple the stored document of this registration row.

        The registration-owned import path of the work row (#1263): it reads
        the document from the row's own storage, not from a second copy in
        ``RemoteMetadata.remote_content``, and runs the existing mapping and
        persistence seam - the same :func:`~registry.models.metadata.
        couple_document` a harvesting import of a capabilities- advertised
        document walks. Must run inside the caller's transaction: a failure
        rolls the record, the relation and the counters back together, and
        the row stays eligible for the failure/retry path.

        Returns:
            the created metadata record, or None when the document carries
            no identifiable record - which is a decided failure, not a
            missing identifier to fabricate (#1261, #1263)
        """
        from registry.models.metadata import couple_document  # local import: cycle

        with self.md_metadata_file.open("rb") as document:
            return couple_document(
                document.read(),
                self.requested_url,
                self.described_resource)

    def save(self, *args, **kwargs) -> None:
        adding = self._state.adding or self.re_schedule
        retried = self.re_schedule
        if self.re_schedule and self.background_process_id is None:
            # the harvesting semantics of ``re_schedule``: the last
            # verdict is wiped so the next delivery reports fresh. A
            # registration retry (#1265) deliberately keeps its verdict
            # fields: the failed reference must stay inspectable - what
            # kind and what text decided it - until the new attempt
            # overwrites them or consumes the row with success.
            self.has_import_error = False
            self.import_error = ""
        self.re_schedule = False

        ret = super().save(*args, **kwargs)

        if adding:
            task_id = uuid4()

            if self.background_process_id is not None:
                # a registration work row schedules its own consumer,
                # addressed by the row's pk and its owning process - never by
                # a RemoteMetadata pk which would invite a re-create (#1263).
                # The planner publishes its fan-out as a chord itself; this
                # branch is the single-row seam (an admin re-save and the
                # retry of #1265), and a duplicated message meets the claim
                # guard, not a second import. The process carries no request
                # snapshot, so this seam writes history without one - the
                # planner's chord is the path which knows the registering
                # client. A retried row carries the ``allow_failed``
                # authorization of #1265: only then may the claim reopen the
                # decided FAILED state, and never for any other delivery.
                from registry.tasks.service import \
                    collect_reference  # local import: circularity
                task = collect_reference.s(
                    background_process_pk=self.background_process_id,
                    temporary_md_metadata_file_id=self.pk,
                    allow_failed=retried)
                task.set(task_id=str(task_id))
                transaction.on_commit(lambda: task.apply_async())
            elif self.job_id is not None:
                from registry.tasks.harvest import \
                    call_md_metadata_file_to_db  # to avoid circular import errors
                task = call_md_metadata_file_to_db.s(
                    md_metadata_file_id=self.pk,
                    harvesting_job_id=self.job.pk,  # to provide the job id for TaskResult db objects
                    background_process_pk=self.job.background_process_id,
                    http_request=self.job._http_request(),
                )
                task.set(task_id=str(task_id))

                self.job.append_celery_task_ids([task_id])

                transaction.on_commit(lambda: task.apply_async())
            # a both-null insert is re-saved legacy history (#1263): no run
            # to import into, no process waiting - nothing to schedule. The
            # row stays readable and is audited, never worked.
        return ret

    def delete(self, *args, **kwargs):
        storage = self.md_metadata_file.storage
        name = self.md_metadata_file.name
        ret = super().delete(*args, **kwargs)
        if name:
            transaction.on_commit(lambda: storage.delete(name))
        return ret

    @property
    def change_reason(self):
        """Why the records of this stored file are written, for their history rows.

        The run names the catalogue the document came from; that is what the
        administrator who reads the history of a record is told. An import without
        a run behind it is a file which somebody handed in.
        """
        if self.job is None:
            return None
        return 'fileimport' if self.job.service is None else f'csw:{self.job.service}'

    def _drop_record_for_wrong_bucket(self, mapper):
        """Post-filter of the application bucket (#827, decision note of #826).

        A document which the catalogue delivered for this run passed the run's type
        filter - which is what the catalogue's own type index says about it, never what
        the document says. The mapper already keys everything by the detected
        ``hierarchyLevel``, so requiring the detected level to name one of the buckets
        the run actually requests is free to compute: a record the index tagged into a
        bucket the run does not harvest (the spike of #825 measured 0/10 violations, so
        this is a guard rail) never lands in the registry, because storing it by the
        claimed filter value instead of the detected level would pollute the per type
        counts which gate the snapshot math of #903. It is dropped as unhandled and
        loud: the file keeps its import error for inspection and the run gets a
        harvesting log entry, the way #690 traces records a catalogue did not deliver.

        Returns:
            bool: whether the document of this file was dropped
        """
        # an import without a catalogue behind it is no bucket delivery: the document
        # was handed in by somebody who chose its bucket by importing it
        if self.job is None or not self.job.service_id:
            return False
        requested = self.job.get_record_types()
        # the mapper was built with the detection answer of this very node;
        # a harvesting import never forces a kind, so the answer is there.
        # A mapper which carries none - a future caller which forced one -
        # still gets the document asked the way it was before (#1415).
        detected = mapper.hierarchy_level
        if detected is None:
            detected = MDMetadataXmlMapper._detect_hierarchy_level(
                mapper.xml_root)
        if detected in requested:
            return False
        file_identifier = "".join(mapper.xml_root.xpath(
            ".//*[local-name()='fileIdentifier']//text()")).strip()
        self.has_import_error = True
        self.import_error = str({
            "reason": "hierarchy_level_mismatch",
            "file_identifier": file_identifier,
            "detected_hierarchy_level": detected,
            "requested_record_types": requested,
        })
        self.save()
        self.job.log(
            level=LogLevelEnum.ERROR.value,
            description=(
                f"Unhandled record: hierarchyLevel '{detected}' delivered for the "
                f"buckets {requested} of file {self.md_metadata_file.name}"[:512]),
            extented_description=(
                f"Metadata record: {file_identifier}\n"
                f"Source file: {self.md_metadata_file.name}\n"
                f"Requested url: {self.requested_url}\n"
                f"The catalogue's type index delivered this document for {requested}, "
                f"but its XML names hierarchyLevel '{detected}'. The run stores records "
                "by the level the XML names, never by the filter the index passed, so "
                "this record is not imported and its run is no snapshot."
            ),
        )
        return True

    def md_metadata_file_to_db(self):
        """Import the stored document, answering one (record, updated, existed) per instance.

        The answer is always a list - also on the DUPLICATED path - because the
        import task iterates it: a bare tuple is iterated as its own elements,
        handing the record out as an "entry", and the TypeError that raises
        rolls the duplicated diagnosis and its relation back while the task's
        handler overwrites the diagnosis with the traceback (#1039). The error
        of the document itself is documented on the file and re-raised.
        """
        with self.md_metadata_file.open('rb') as _file:
            mappers = []
            try:
                with transaction.atomic():
                    start_db_processing = now()

                    mappers = MDMetadataXmlMapper.from_xml(_file.read())
                    if self._drop_record_for_wrong_bucket(mappers[0]):
                        return []
                    instances = mappers[0].xml_to_django()
                    result = []
                    for instance in instances:
                        outcome, rows = self._import_mapped_instance(
                            mappers[0], instance, start_db_processing)
                        result.extend(rows)
                        # the whole method answers a list of (record, updated,
                        # existed) - the duplicated entry is one such row, so
                        # the import task which iterates the result does not
                        # crash and the DUPLICATED relation of #827 stays
                        # committed. The rows the earlier instances of this
                        # file collected stay in the answer too: they were
                        # imported by this very call and the task has to be
                        # told about them (#1039).
                        if outcome == 'duplicated':
                            return result
                    return result

            except OperationalError:
                raise
            except Exception as e:
                # the import_error ledger is answered verbatim by the API,
                # so the row names the failing answer and no more: the
                # traceback stays in the server log (#2030)
                self.import_error = f"{type(e).__name__}: {e}"
                self.has_import_error = True
                self.save()
                logger.exception(
                    f'importing the metadata document of temporary file '
                    f'{self.pk} into the db failed')
                raise e
            finally:
                # the next reader of these parsed instances is another
                # import, which maps the document again under a fresh uuid;
                # holding them in the process-global cache until its TTL is
                # holding a parsed copy of every file this worker imported
                # (#1415)
                for mapper in mappers:
                    mapper.release_cache()

    def _import_mapped_instance(self, mapper, instance, start_db_processing):
        """Persist one mapped instance and tell what the import answered.

        Answers ('ok', rows) with the row this instance adds to the
        result, or ('duplicated', rows) when the relation of #827
        diagnosed a duplicate: that outcome ends the file's import.
        """
        # #919: the keyword quality indicator is evaluated on the
        # keywords which this document just mapped - no second
        # XML parse - so its answer rides the one write which the
        # record costs anyway (#858). The keyword rows themselves
        # stay exactly as the catalogue published them.
        mapped_keywords = [
            keyword.keyword
            for keyword in getattr(instance, "_keywords_parsed", None) or []
        ]
        instance.refresh_quality_indicators(mapped_keywords)
        origin, origin_url = self._record_provenance(instance)
        provenance = {"origin": origin, "origin_url": origin_url}
        handler = PersistenceHandler(
            mapper=mapper,
            change_reason=self.change_reason,
            defaults={
                bucket: dict(provenance)
                for bucket in ("dataset", "service", "application")
            }
        )
        created_instances = handler.persist_all()
        key = make_instance_key(instance)

        created_instance = created_instances.get(
            instance.__class__, {}).get(key, None)
        # after persit handler has created the instances on db side, the objects are no longer identical

        if not created_instance:
            return 'ok', []
        return self._account_created_instance(
            mapper, instance, created_instance, mapped_keywords,
            start_db_processing)

    def _record_provenance(self, instance):
        """The provenance of the record, computed once per record file: the
        three buckets of the handler name the same url, so asking the client
        three times only paid three document reads and parses per imported
        record (#1044). The client reads the catalogue's stored capabilities
        document only - a document which is gone from the storage raises
        CapabilitiesBackupMissing for the run instead of the import working
        around a broken service per record.
        """
        if self.job.service_id:
            return (
                MetadataOriginEnum.CATALOGUE.value,
                self.job.service.client.get_record_by_id_request(
                    id=instance.file_identifier).url,
            )
        return (MetadataOriginEnum.FILE_SYSTEM_IMPORT.value,
                "http://localhost")

    def _account_created_instance(self, mapper, instance, created_instance,
                                  mapped_keywords, start_db_processing):
        """Write what the import of one persisted record decided: the
        quality answer of #919, the relation of the run, the warnings of
        the mapping and the row this file's result gains.
        """
        created, update = created_instance._custom_state
        # #919: the answer of the rule belongs to the stored
        # record even when the row was not written at all -
        # a record which a run re-harvests unchanged is
        # evaluated too, which is what flags the records
        # that entered the registry before the rule
        # existed and clears the flag once the catalogue
        # has fixed its keyword. Only a difference is
        # written.
        quality_changed = created_instance.refresh_quality_indicators(
            mapped_keywords)
        if quality_changed:
            created_instance._change_reason = "quality"
            created_instance.save(mark_customized=False)
        if self.job:
            end_db_processing = now()
            relation = self.update_relations(
                not created,
                update,
                created_instance,
                end_db_processing - start_db_processing
            )
            if relation.collecting_state == CollectingStatenEnum.DUPLICATED.value:
                return 'duplicated', self._mark_duplicated(
                    created_instance, created, update)
        if self.job:
            self._log_mapping_warnings(mapper, instance)
            self._log_quality_warning(
                created_instance, instance, created, update,
                quality_changed)
        self.delete()
        return 'ok', [(created_instance, update, not created)]

    def _mark_duplicated(self, created_instance, created, update):
        """Diagnose the duplicated record on the file and answer its row;
        the diagnosis is kept for analyze purposes."""
        # do not delete this entries for analyze purposes
        import_error = {
            "reason": "duplicated",
            "db_metadata.pk": created_instance.pk,
            "db_metadata.file_identifier": created_instance.file_identifier,
            "db_metadata.code_space": created_instance.code_space,
            "db_metadata.code": created_instance.code,
        }
        self.has_import_error = True
        self.import_error = str(import_error)
        self.save()
        return [(created_instance, update, not created)]

    def _log_mapping_warnings(self, mapper, instance):
        for warning in mapper.warnings:
            self.job.log(
                level=LogLevelEnum.WARNING.value,
                description=warning[:512],
                extented_description=(
                    f"Metadata record: {instance.file_identifier}\n"
                    f"Source file: {self.md_metadata_file.name}\n"
                    f"{warning}\n"
                    "The remaining metadata was imported."
                ),
            )

    def _log_quality_warning(self, created_instance, instance, created,
                             update, quality_changed):
        if not (created_instance.insufficient_quality
                and (created or update or quality_changed)):
            return
        self.job.log(
            level=LogLevelEnum.WARNING.value,
            description=(
                "Keyword quality: "
                f"{created_instance.insufficient_quality}")[:512],
            extented_description=(
                f"Metadata record: {instance.file_identifier}\n"
                f"Source file: {self.md_metadata_file.name}\n"
                f"{created_instance.insufficient_quality}\n"
                "The record was imported; the keyword list rule "
                "flags it as of insufficient quality."
            ),
        )

    def update_relations(self, exists, update, db_metadata, duration):
        # FUTURE: is this relation still needed?
        # Or is it enough to collect the harvested through by the harvested_metadata_relations?
        if self.job.service:
            db_metadata.harvested_through.add(self.job.service)

        if exists and update:
            collecting_state = CollectingStatenEnum.UPDATED.value
        elif exists:
            collecting_state = CollectingStatenEnum.EXISTING.value
        else:
            collecting_state = CollectingStatenEnum.NEW.value
        return self.job.add_harvested_metadata_relation(
            db_metadata,
            collecting_state,
            self.download_duration,
            duration)


class RegistrationDocumentAcquisition(models.Model):
    """One shared document acquisition of one collecting run (#1410).

    The capabilities of a service advertise the same ISO document from many
    references - the service-level reference and every Layer or FeatureType
    pointing at one url. #1263 made each of those references its own work
    row, which is what the outcome, the retry and the API need; what must
    not multiply with them is the HTTP request. A row of this table is that
    shared half: keyed by the process and the identity of the *request*
    (the exact advertised url under one auth scope), it carries the fetch
    lease, the stored bytes and the one decode the referring references
    import from. The reference row stays the permit of its own outcome;
    this row is the permit of the fetch only.

    It is a disposable work row like the reference rows above: created with
    the sealed plan, deleted when the last reference it serves has decided
    (the drain of #1410) or when its process is purged. It is never a
    ledger and never exposed by the API - the acquisition key and the claim
    token authorize work like the reference row's own permits.
    """
    background_process = models.ForeignKey(
        to=BACKGROUND_PROCESS_REF,
        on_delete=models.CASCADE,
        verbose_name=_("background process"),
        editable=False,
        related_name="document_acquisitions",
        related_query_name="document_acquisition")
    # the fixed-size identity of one request within one collecting run: the
    # SHA-256 digest of the exact advertised url and the auth scope which
    # answers it (see ``build_acquisition_key``). Unique per owning process
    # (see Meta); the full url never enters a B-tree key twice.
    acquisition_key = models.CharField(
        max_length=64,
        editable=False,
        verbose_name=_("acquisition key"),
        help_text=_(
            "sha-256 digest of the advertised url and the auth scope of "
            "this acquisition; set only on shared document work rows"))
    requested_url = models.URLField(
        max_length=4096,
        null=True,
        verbose_name=_("download link"),
        help_text=_(
            "the url where the metadata could be downloaded from."))
    # when this acquisition was planned - the age a sweep may one day
    # measure a never-claimed row by, mirroring the reference rows.
    request_id = models.DateTimeField(null=True)
    # the work state of the fetch (see DocumentAcquisitionStateEnum); a
    # fetch which decided its failure does not land here - its failure is
    # decided on every referring reference and the row drains away.
    state = models.PositiveSmallIntegerField(
        choices=DocumentAcquisitionStateEnum.choices,
        default=DocumentAcquisitionStateEnum.PENDING.value,
        editable=False,
        verbose_name=_("work state"),
        help_text=_(
            "pending, leased or stored state of a shared document "
            "acquisition; draining takes a decided row away"))
    # the single-use permit of the fetching delivery: only a delivery
    # holding the token stored here may store the document of this
    # acquisition - an outcome reported under another token is discarded,
    # like the reference rows' claim (#1263 fences, #1410 reuses it).
    claim_token = models.UUIDField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("claim token"),
        help_text=_(
            "token of the delivery which currently leases this row; an "
            "outcome reported under another token is discarded"))
    lease_expires_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("lease expires at"),
        help_text=_(
            "until when the current claim may work; a row whose lease ran "
            "out is eligible for a new claim and for recovery"))
    attempt_count = models.PositiveIntegerField(
        default=0,
        editable=False,
        verbose_name=_("attempt count"),
        help_text=_(
            "how many deliveries have claimed this row; retries included"))
    # the document fetched once for every referring reference. The name
    # carries the fetcher's claim token, so a lost attempt's bytes are an
    # orphan the registration sweep reads out of the prefix, never a
    # rewrite of what a decided acquisition points at.
    md_metadata_file: FieldFile = models.FileField(
        verbose_name=_("response"),
        help_text=_(
            "the content of the http response, or of the imported file"),
        upload_to=response_file_path,
        blank=True)

    class Meta:
        constraints = [
            # one shared document per identical request identity within one
            # collecting run (#1410): the same url advertised for two
            # resources is ONE acquisition, a url whose query differs is a
            # different request and never collapses into it.
            models.UniqueConstraint(
                fields=["background_process", "acquisition_key"],
                name="registration_document_per_process"),
        ]

    @staticmethod
    def build_acquisition_key(url, auth_scope=""):
        """The stable identity of one request for one document.

        The SHA-256 digest of the exact advertised url and the auth scope
        which answers it - computed at planning time and nowhere else. No
        normalization of the url: like the reference key of #1263 the
        contract is the exact capabilities-advertised string, so queries
        which mean different requests (``?a=1`` vs ``?a=1&b=2``, a
        case-different path, a different version parameter) never collapse
        into one acquisition.

        The auth scope distinguishes credential contexts: two references
        whose documents must be fetched with different stored authentications
        are different requests even on one url. V1 fetches every advertised
        reference without authentication (see
        ``registry.models.metadata.fetch_metadata_document``), so the scope
        is empty everywhere. Whoever re-adds authentication must pass an
        opaque scope identity - the primary key of the stored authentication
        row, never its secret - because the key is a digest, not a vault:
        the acquisition must never carry a credential or a digest an attacker
        can precompute from one.

        Args:
            url (str): the exact advertised url
            auth_scope (str): opaque identity of the credential context

        Returns:
            str: the 64-character hex digest stored in ``acquisition_key``
        """
        payload = f"{auth_scope}|{url}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def claim_for_processing(self, background_process_pk, lease_seconds):
        """Take the single-use fetch permit of this acquisition row.

        The same posture as the reference row's claim of #1263: lock the
        background process first, this row second; claim what is claimable
        and refuse everything else without writing. Only a PENDING row or a
        LEASE whose holder never reported is claimable - a STORED row needs
        no fetcher, its bytes answer, and a row whose fetch decided a
        failure is gone with its decision through the drain. No lock is
        held across the network: the claim answers a token and the fetch
        happens behind it, outside any transaction.

        Args:
            background_process_pk: the process the signature names as owner
            lease_seconds (int): how long the claim may work

        Returns:
            tuple|None: ``(claim_token, retried)`` - ``retried`` tells a
                claim over an expired lease apart from a first attempt -
                or None when no claim was given
        """
        from notify.models import BackgroundProcess  # local import: models cycle

        with transaction.atomic():
            process = BackgroundProcess.objects.select_for_update().filter(
                pk=background_process_pk).first()
            if process is None or process.done_at is not None:
                # the run decided itself or is gone: a fetch nobody waits
                # for is a request nobody asked for
                return None
            row = RegistrationDocumentAcquisition.objects \
                .select_for_update(of=("self",)).filter(
                    pk=self.pk).first()
            if (row is None
                    or str(row.background_process_id)
                    != str(background_process_pk)):
                return None
            if row.state == DocumentAcquisitionStateEnum.STORED.value:
                # the bytes are there: the reader imports from them, nobody
                # pays for the document a second time
                return None
            if row.state == DocumentAcquisitionStateEnum.LEASED.value and (
                    row.lease_expires_at is None
                    or row.lease_expires_at > timezone.now()):
                # an unexpired lease: another delivery is fetching right now
                return None
            retried = (
                row.state
                == DocumentAcquisitionStateEnum.LEASED.value)
            token = uuid4()
            RegistrationDocumentAcquisition.objects.filter(
                pk=self.pk).update(
                    state=DocumentAcquisitionStateEnum.LEASED.value,
                    claim_token=token,
                    lease_expires_at=timezone.now() + timedelta(
                        seconds=max(60, int(lease_seconds))),
                    attempt_count=F("attempt_count") + 1)
            return token, retried

    def release_claim(self, claim_token):
        """Hand a still-undetached leased row back for the next attempt.

        A transport failure is not a decision about the document: the fetch
        lease goes back to the holder of the token only, and a competing
        delivery may claim the row again - the release of a re-claimed row
        is refused by the token check, like the reference rows' (#1263).
        """
        return RegistrationDocumentAcquisition.objects.filter(
            pk=self.pk,
            state=DocumentAcquisitionStateEnum.LEASED.value,
            claim_token=claim_token).update(
                state=DocumentAcquisitionStateEnum.PENDING.value,
                claim_token=None,
                lease_expires_at=None)

    def store_document(self, claim_token, storage_name):
        """Attach the fetched bytes while the storing delivery still holds
        the fetch permit (#1410).

        One conditional UPDATE behind the token: a lease lost while the
        document was in flight means a recovery already re-drove this row,
        and this delivery's bytes belong to the sweep, not to the row.

        Returns:
            bool: whether the row is STORED under this token now
        """
        return bool(RegistrationDocumentAcquisition.objects.filter(
            pk=self.pk,
            state=DocumentAcquisitionStateEnum.LEASED.value,
            claim_token=claim_token).update(
                state=DocumentAcquisitionStateEnum.STORED.value,
                md_metadata_file=storage_name,
                claim_token=None,
                lease_expires_at=None))

    def delete(self, *args, **kwargs):
        storage = self.md_metadata_file.storage
        name = self.md_metadata_file.name
        ret = super().delete(*args, **kwargs)
        if name:
            transaction.on_commit(lambda: storage.delete(name))
        return ret


def registration_document_file_names(process_pks):
    """The stored file names of the shared acquisitions of these processes.

    The same reading rule as ``registration_work_file_names`` (#1263): a
    cascade takes rows and never bytes, so whoever deletes a collecting
    process names the acquisitions' files while the rows still exist (#1410).
    """
    if not process_pks:
        return []
    return list(
        RegistrationDocumentAcquisition.objects.filter(
            background_process_id__in=list(process_pks))
        .exclude(md_metadata_file="")
        .exclude(md_metadata_file=None)
        .values_list("md_metadata_file", flat=True))


def registration_work_file_names(process_pks):
    """The stored file names of the registration work rows of these processes.

    Read before the rows are deleted (#1263): a database cascade takes the
    rows and never touches the storage, so whoever deletes a collecting
    process - explicitly or through the retention of #1208 - has to name its
    files while the rows still exist. Bounded by the plan of each process;
    a process which collected nothing answers no names.
    """
    if not process_pks:
        return []
    return list(
        TemporaryMdMetadataFile.objects.filter(
            background_process_id__in=list(process_pks))
        .exclude(md_metadata_file="")
        .exclude(md_metadata_file=None)
        .values_list("md_metadata_file", flat=True))


def extented_description_file_path(instance, filename):
    # file will be uploaded to MEDIA_ROOT/HarvestingLog/<job pk>/<filename>;
    # the path is built from the id of the job, never from str(instance): a
    # display string is no stable identifier and would carry spaces and
    # parentheses into MEDIA_ROOT and into the url of the attachment (#1045)
    return f'HarvestingLog/{instance.harvesting_job_id}/{filename}'


class HarvestingLog(models.Model):
    harvesting_job = models.ForeignKey(
        to=HarvestingJob,
        on_delete=models.CASCADE,
        related_name='logs',
        related_query_name='log'
    )
    timestamp = models.DateTimeField(
        # Do not use this setting.
        # From django docs: Automatically set the field to now when the object is first created.
        # Useful for creation of timestamps. Note that the current date is always used;
        # it’s not just a default value that you can override.
        # So even if you set a value for this field when creating the object, it will be ignored.
        # If you want to be able to modify this field, set the following instead of auto_now_add=True:
        # auto_now_add=True,
        default=now,
        verbose_name=CREATED_DATETIME_VERBOSE_NAME,
        help_text=_('Datetime field when the task result was created in UTC')
    )
    level = models.PositiveSmallIntegerField(
        choices=LogLevelEnum,
        default=LogLevelEnum.INFO.value,
        blank=True,
    )
    kind = models.PositiveSmallIntegerField(
        choices=LogKindEnum.choices,
        blank=True,
        null=True,
    )
    description = models.CharField(
        max_length=512,
        default="",
        verbose_name=_('Description'),
        blank=True,
    )
    extented_description = models.FileField(
        null=True,
        verbose_name=_("Extented Description"),
        help_text=_("this can be the response content for example"),
        upload_to=extented_description_file_path)

    def __str__(self):
        """The message of the log, named by the log's own id.

        The description is what a log line says and answers without reading
        over the job to its catalogue; the id in parentheses tells the rows
        which repeat one message apart. A log without a message - the column
        is blankable - falls back to the name of its kind (#1045).
        """
        return f"{self.description or self._meta.verbose_name} ({self.pk})"

    @classmethod
    def for_retention(cls, *, cutoff, age_seconds=None, cap=None, floor=0,
                      limit=None, pks=None, scope_offset=0):
        """The log lines one bounded retention batch may consider (#1499).

        The read plan of ``system.retention_cleanup`` on the rows of one run,
        which is the scope the cap and the floor are counted in (#1397). The
        arithmetic — age OR cap, the floor, the stable ``(timestamp, pk)``
        order, the paging over runs — is
        :func:`system.retention_selection.select_eligible`; what is this
        table's business and lives here are the four holds, each named so the
        preview of #1499 can tell an operator why a row stayed:

        *   a line of a run which has not closed is live work. ``ABORT`` is
            the request to stop, not a closed phase, so a run carrying it is
            still winding down.
        *   an ``ERROR`` or ``FATAL`` line is the trace of a failed harvest,
            and ``registry/querys/alerts.py`` reads exactly those of the
            newest run of a catalogue to decide a harvest alert.
        *   a line of the short-page kind is what makes a run read as an
            incomplete snapshot (#690) — the removal-detection evidence #1498
            says a policy must not cut into.
        *   a row which still names a stored extended description is file
            lifecycle work, which #1501 owns: until the executor can take the
            bytes with the row, the row stays. The reader which names those
            bytes belongs to that issue, next to the field which owns the
            path.

        Args:
            cutoff (datetime): the one instant the fire decides against.
            age_seconds (int|None): the age bound, None when age does not bound.
            cap (int|None): newest rows per run the count protects.
            floor (int): newest rows per run the protected floor protects.
            limit (int|None): the most ids this batch may answer.
            pks (iterable|None): the ids to re-check under the lock instead of
                choosing new ones.
            scope_offset (int): the first run scope of the page.

        Returns:
            system.retention_selection.RetentionSelection: the eligible ids and
            the counts of what each hold answered.
        """
        return select_eligible(
            cls.objects.all(),
            scope_field="harvesting_job",
            time_field="timestamp",
            protected=(
                ("log of a run which has not closed: live work, and ABORT is "
                 "the request to stop rather than a closed phase",
                 ~Q(harvesting_job__phase__in=TERMINAL_HARVESTING_PHASES)),
                ("error or fatal line: the trace of a failed harvest, and the "
                 "reading of registry/querys/alerts.py (#690)",
                 Q(level__lte=LogLevelEnum.ERROR.value)),
                ("short-page line: what makes a run read as an incomplete "
                 "snapshot, so removal detection still needs it (#690)",
                 Q(kind=LogKindEnum.COUNT_MISSMATCH.value)),
                ("line which still names a stored extended description: "
                 "taking the bytes with the row is the file lifecycle of "
                 "#1501, so until then the row stays",
                 ~Q(extented_description="")
                 & ~Q(extented_description=None)),
            ),
            cutoff=cutoff, age_seconds=age_seconds, cap=cap, floor=floor,
            limit=limit, pks=pks, scope_offset=scope_offset)


class PeriodicHarvestingJob(PeriodicTask):
    service: CatalogueService = models.ForeignKey(
        to=CatalogueService,
        on_delete=models.CASCADE,
        related_name="periodic_harvesting_jobs",
        related_query_name="periodic_harvesting_job",
        verbose_name=_("catalogue service"),
        help_text=_("this is the service which shall be harvested"))

    def __init__(self, *args, **kwargs) -> None:
        # FUTURE: move to save(), cause init will manipulate the object we will see on django-admin interface etc.
        super().__init__(*args, **kwargs)
        if not self.pk:
            if not self.task:
                self.task = "registry.tasks.harvest.create_harvesting_job"
            if not self.queue:
                # named by the one module which holds the queue names; it
                # must stay what the task this row fires declares (#1455)
                self.queue = celery_queues.DEFAULT
            if not self.name:
                self.name = str(uuid4())
            if not self.kwargs or self.kwargs == '{}':
                system_user, _ = get_user_model().objects.get_or_create(username="system")
                http_request = {
                    "path": "/periodic-harvesting-job",
                    "method": "GET",
                    "content_type": APPLICATION_JSON,
                    "data": {},
                    "user_pk": str(system_user.pk)
                }
                self.kwargs = json.dumps({
                    "service_id": str(self.service.pk),
                    "http_request": http_request,
                })

    class Meta:
        verbose_name = _('Periodic Harvesting Job')
        verbose_name_plural = _('Periodic Harvesting Jobs')
        constraints = [
            models.CheckConstraint(
                condition=~Q(service=MRMAP_CSW_PK),
                name="periodic_harvesting_excludes_internal_csw",
            ),
        ]

    def __str__(self):
        """The catalogue this schedule harvests, named by the schedule's id.

        Same shape as the run it starts: the title leads and the parenthesis
        says what the number is the id of (#1045).
        """
        return f"{self.service.title} (periodic harvesting job {self.pk})"
