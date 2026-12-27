import logging
import re
from datetime import timedelta
from uuid import UUID, uuid4

from django.contrib.gis.db.models import MultiPolygonField
from django.contrib.gis.gdal.error import GDALException
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import BTreeIndex, GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.db import models
from django.db.models import F, Q
from django.db.models.expressions import CombinedExpression
from django.db.models.fields.generated import GeneratedField
from django.db.transaction import atomic
from django.utils.timezone import now
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from epsg_cache.registry import Registry
from extras.managers import (ChoiceManager, DefaultHistoryManager)
from extras.models import (AdditionalTimeFieldsHistoricalModel, ChoiceModel,
                           DeltaSizeHistoricalModel,
                           RetentionEligibleHistoricalModel)
from registry.enums.iso import (CategoryChoices, LanguageChoices,
                                MetadataCharsetChoices, UpdateFrequencyChoices)
from registry.enums.metadata import (DatasetFormatEnum, MetadataOriginEnum,
                                     MetadataRelationPublicationEnum,
                                     ReferenceSystemPrefixChoices,
                                     TimeExtentKind)
from registry.exceptions.metadata import (MetadataFetchTimeout,
                                          MetadataFetchUnreachable)
from registry.exceptions.service import NoContent
from registry.expressions.search import MetadataRecordSearchVector
from registry.managers.metadata import (ApplicationMetadataRecordManager,
                                        DcatRecordManager,
                                        DatasetMetadataRecordManager,
                                        KeywordManager,
                                        MetadataContactManager,
                                        MetadataRelationManager,
                                        ServiceMetadataRecordManager,
                                        TimeExtentManager)
from registry.mappers.factory import MDMetadataXmlMapper
from registry.mappers.persistence.handler import PersistenceHandler
from registry.models.document import MetadataDocumentModelMixin
from registry.models.metadata_query import VALID_RELATIONS
from registry.settings import REGISTRATION_REQUEST_TIMEOUT_SECONDS
from extras.ssrf import GuardedHTTPAdapter, GuardedSession
from requests import Request
from requests.exceptions import ConnectionError, Timeout
from simple_history.models import HistoricalRecords
from urllib3 import Retry

CRS_Registry = Registry()


IS_SINGLE_VALUE = Q(
    Q(begin=F("end"))
)
IS_INTERVAL = Q(
    Q(end__gte=F("begin")) &
    Q(is_relative=False)
)

IS_ROLLING = Q(
    begin__isnull=True,
    end__isnull=True,
    is_relative=True,
    resolution__gt=timedelta(0),
)


class TimeExtent(models.Model):
    """Combined modell for singlevalue und intervalls.

    - Singlevalue: begin == end
    - Interval: begin < end

    Meta information:
    - Resolution: optional, None/0 = unendlich fein


    Rolling (window) temporal extent example:
    <gmd:EX_Extent id="timeperiodExtent">
        <gmd:temporalElement>
            <gmd:EX_TemporalExtent>
                <gmd:extent>
                    <gml:TimePeriod gml:id="d146058e755a1052958">
                        <gml:beginPosition indeterminatePosition="unknown"/>
                        <gml:endPosition indeterminatePosition="now"/>
                        <gml:duration>-P3D</gml:duration>
                    </gml:TimePeriod>
                </gmd:extent>
            </gmd:EX_TemporalExtent>
        </gmd:temporalElement>
    </gmd:EX_Extent>

    Note: The valid values for indeterminatePosition are “unknown”, “after”, “before”, and “now”

    """
    begin = models.DateTimeField(
        null=True,
        blank=False,
        verbose_name=_("begin"),
        help_text=_("the begin of the time period")
    )
    end = models.DateTimeField(
        null=True,
        blank=False,
        verbose_name=_("begin"),
        help_text=_("the end of the time period")
    )
    resolution = models.DurationField(
        blank=True,
        # do not allow Null. Otherwise the unique together constraint will not work as needed.
        # None != None from db pov
        default=timedelta(0),
        verbose_name=_("resolution"),
        help_text=_(
            "The resolution of the time extent. Null or 0 means infinite fine resolution.")
    )
    is_relative = models.BooleanField(default=False)

    objects = TimeExtentManager()

    class Meta:
        ordering = ["begin"]
        indexes = [
            # BTreeIndex Index for fast Overlap- and Contains-Requests
            BTreeIndex(fields=["begin", "end"]),
            models.Index(fields=["resolution"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(IS_SINGLE_VALUE | IS_INTERVAL | IS_ROLLING),
                name="kind_check",
            ),
            models.UniqueConstraint(fields=['begin', 'end', 'resolution', 'is_relative'],
                                    name='%(app_label)s_%(class)s_unique_timerange_resolution')
        ]

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, TimeExtent):
            return NotImplemented
        return (
            self.begin == other.begin
            and self.end == other.end
            and self.resolution == other.resolution
            and self.is_relative == other.is_relative
        )

    @property
    def kind(self):
        if self.begin and self.end and self.begin == self.end:
            return TimeExtentKind.SINGLE_VALUE
        elif self.begin and self.end and self.begin < self.end:
            return TimeExtentKind.INTERVAL
        elif (
            self.is_relative
            and self.begin is None
            and self.end is None
            and not self.has_infinite_resolution
        ):
            return TimeExtentKind.ROLLING
        return None

    @property
    def is_single_value(self):
        return self.kind == TimeExtentKind.SINGLE_VALUE

    @property
    def is_rolling(self):
        return self.kind == TimeExtentKind.ROLLING

    @property
    def has_infinite_resolution(self) -> bool:
        return self.resolution == timedelta(0)

    def __str__(self):
        if self.is_single_value:
            return f"{self.begin}"
        elif self.is_rolling:
            current = now()
            return f"{current - self.resolution};{current};0"
        else:
            res = self.resolution if self.resolution.total_seconds() != 0 else 0
            return f"{self.begin};{self.end};{res}"

    def iso_resolution(self) -> str:
        """
        Convert a timedelta to ISO 8601 duration (P[n]DT[n]H[n]M[n]S).
        Only supports days, hours, minutes, seconds.
        """
        if self.has_infinite_resolution:
            return "P0D"

        days = self.resolution.days
        seconds = self.resolution.seconds
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)

        duration = "P"
        if days:
            duration += f"{days}D"
        if hours or minutes or seconds:
            duration += "T"
            if hours:
                duration += f"{hours}H"
            if minutes:
                duration += f"{minutes}M"
            if seconds:
                duration += f"{seconds}S"
        return duration

    def xml_value(self):
        """
        Serialize a single TimeExtent instance to string.
        - Single value: ISO timestamp
        - Interval: 'begin/end/resolution' (resolution as ISO 8601 duration)
        - Rolling: 'now - resolution;now;0' (dynamic)
        """
        if self.is_single_value:
            return self.begin.isoformat()

        elif self.is_rolling:
            current = now()
            start = current - self.resolution
            return f"{start.isoformat()};{current.isoformat()};0"

        else:  # Interval
            resolution_str = self.iso_resolution()
            return f"{self.begin.isoformat()}/{self.end.isoformat()}/{resolution_str}"


class MimeType(models.Model):
    mime_type = models.CharField(max_length=500,
                                 unique=True,
                                 db_index=True,
                                 verbose_name=_("mime type"),
                                 help_text=_("The Internet Media Type"))

    def __str__(self):
        return self.mime_type


class IsoCategory(ChoiceModel):
    CHOICES = CategoryChoices.choices
    value = models.PositiveSmallIntegerField(
        primary_key=True,
        choices=CHOICES,
        verbose_name=_("category"),
        help_text=_("the topic category of the dataset"))
    objects = ChoiceManager()


class Language(ChoiceModel):
    CHOICES = LanguageChoices.choices
    value = models.PositiveSmallIntegerField(
        primary_key=True,
        choices=CHOICES,
        verbose_name=_("language"),
        help_text=_("the language code as per ISO 639-2")
    )
    objects = ChoiceManager()


FK_TARGET_LAYER = "registry.Layer"


class Style(models.Model):
    layer = models.ForeignKey(to=FK_TARGET_LAYER,
                              on_delete=models.CASCADE,
                              editable=False,
                              verbose_name=_("related layer"),
                              help_text=_(
                                  "the layer for that this style is for."),
                              related_name="styles",
                              related_query_name="style")
    name = models.CharField(max_length=255,
                            editable=False,
                            verbose_name=_("name"),
                            help_text=_("The style's Name is used in the Map request STYLES parameter to lookup the "
                                        "style on server side."))
    title = models.CharField(max_length=255,
                             editable=False,
                             verbose_name=_("title"),
                             help_text=_("The Title is a human-readable string as an alternative for the name "
                                         "attribute."))

    def __str__(self):
        return f"{self.name}: {self.title}"


class LegendUrl(models.Model):
    legend_url = models.URLField(max_length=4096,
                                 editable=False,
                                 help_text=_("contains the location of an image of a map legend appropriate to the "
                                             "enclosing Style."))
    # both sizes are optional attributes of a WMS <LegendURL> (only Format and
    # OnlineResource are required), so a valid document may simply not name them
    # (#1201) - NULL means "the document does not say", no invented 0
    height = models.IntegerField(editable=False,
                                 null=True,
                                 help_text=_("the size of the image in pixels"))
    width = models.IntegerField(editable=False,
                                null=True,
                                help_text=_("the size of the image in pixels"))
    mime_type = models.ForeignKey(to=MimeType,
                                  on_delete=models.RESTRICT,
                                  editable=False,
                                  related_name="legend_urls",
                                  related_query_name="legend_url",
                                  verbose_name=_("internet mime type"),
                                  help_text=_("the mime type of the remote legend url"))
    style = models.OneToOneField(to=Style,
                                 on_delete=models.CASCADE,
                                 editable=False,
                                 verbose_name=_("related style"),
                                 help_text=_(
                                     "the style entity which is linked to this legend url"),
                                 related_name="legend_url",
                                 related_query_name="legend_url")


class Licence(models.Model):
    name = models.CharField(max_length=255)
    identifier = models.CharField(max_length=255,
                                  unique=True)
    symbol_url = models.URLField(null=True)
    description = models.TextField()
    description_url = models.URLField(null=True)
    is_open_data = models.BooleanField(default=False)

    def __str__(self):
        return "{} ({})".format(self.identifier, self.name)


class ReferenceSystem(models.Model):
    # to inspect incorrect iso metadata records with wrong referencesystem setup, we allow empty default values.
    code = models.CharField(max_length=100,
                            default="")
    prefix = models.CharField(max_length=255,
                              choices=ReferenceSystemPrefixChoices.choices,
                              default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['code', 'prefix'],
                                    name='%(app_label)s_%(class)s_unique_code_prefix')
        ]
        ordering = ["-code"]

    def __str__(self):
        return f"{self.prefix}:{self.code}" if self.prefix else self.code

    def __eq__(self, other) -> bool:
        if isinstance(other, ReferenceSystem):
            return self.code == other.code and self.prefix == other.prefix
        return NotImplemented

    @property
    def crs(self):
        if self.prefix == ReferenceSystemPrefixChoices.EPSG:
            try:
                return CRS_Registry.get(srid=self.code)
            except (ConnectionError, GDALException):
                pass

    @property
    def wkt(self):
        _crs = self.crs
        if _crs:
            return _crs.wkt

    @property
    def extent(self):
        _crs = self.crs
        if _crs:
            return _crs.extent

    @property
    def is_xy_order(self):
        _crs = self.crs
        if _crs:
            return _crs.is_xy_order

    @property
    def is_yx_order(self):
        _crs = self.crs
        if _crs:
            return _crs.is_yx_order


class MetadataContact(models.Model):
    name = models.CharField(max_length=256,
                            default='',
                            verbose_name=_("Name"),
                            help_text=_("The name of the organization"))
    person_name = models.CharField(max_length=200,
                                   default='',
                                   verbose_name=_("Contact person"))
    # the contact values of a Capabilities or ISO record are free text and
    # easily exceed 100 characters - a real-world address of 159 chars made the
    # registration of a WMS fail with a raw DataError (#1211)
    email = models.EmailField(max_length=255,
                              default='',
                              verbose_name=_('E-Mail'))
    phone = models.CharField(max_length=255,
                             default='',
                             verbose_name=_('Phone'))
    facsimile = models.CharField(max_length=255,
                                 default='',
                                 verbose_name=_("Facsimile"))
    city = models.CharField(max_length=255,
                            default='',
                            verbose_name=_("City"))
    postal_code = models.CharField(max_length=255,
                                   default='',
                                   verbose_name=_("Postal code"))
    address_type = models.CharField(max_length=255,
                                    default='',
                                    verbose_name=_("Address type"))
    address = models.CharField(max_length=255,
                               default='',
                               verbose_name=_("Address"))
    state_or_province = models.CharField(max_length=255,
                                         default='',
                                         verbose_name=_("State or province"))
    country = models.CharField(max_length=255,
                               default='',
                               verbose_name=_("Country"))

    objects = MetadataContactManager()

    class Meta:
        ordering = ["name"]
        constraints = [
            # we store only atomic contact records, identified by all fields
            # NOTE: Avoid nullable columns that are part of a unique constraint:
            # https://wladimirguerra.medium.com/only-one-null-in-unique-columns-234672fefc08
            models.UniqueConstraint(fields=['name',
                                            'person_name',
                                            'email',
                                            'phone',
                                            'facsimile',
                                            'city',
                                            'postal_code',
                                            'address_type',
                                            'address',
                                            'state_or_province',
                                            'country'],
                                    name='%(app_label)s_%(class)s_unique_together_metadata_contact')
        ]

    def __str__(self):
        if self.name:
            return self.name
        else:
            return ""


class Keyword(models.Model):
    # A keyword is free text: ISO 19115 gives gmd:keyword no length and catalogues
    # publish comma joined lists which are longer than any column width - the list
    # of the report which asked for this is 347 characters of perfectly good
    # metadata. A width on this column is therefore not a bound on bad input but a
    # reason for a whole metadata file to die: the insert of the keyword raised
    # StringDataRightTruncation, the import task judged that a record error and the
    # records of the file never entered the registry (#894).
    # The unique index over this column is the only real limit and it is not a
    # length: postgres stores a truncated key for a value it toasts, so the index
    # answers a keyword of any length (measured on this schema: 160,000 bytes
    # inserted into the unique index of a text column, block size 8 kB).
    keyword = models.TextField()

    objects = KeywordManager()

    def __str__(self):
        return self.keyword

    class Meta:
        ordering = ["keyword"]
        # no plain index over the column: the UNIQUE constraint below is a
        # btree index over exactly it, and a second, non-unique twin on a
        # Text column only doubled the insert cost of every new keyword
        # (#1481)
        constraints = [
            models.UniqueConstraint(
                name="%(app_label)s_%(class)s_unique_keywords",
                fields=["keyword"]
            ),
            models.CheckConstraint(
                condition=Q(keyword__regex=r"\S") & Q(keyword__isnull=False),
                name="%(app_label)s_%(class)s_non_empty_keywords",
            )
        ]

    def natural_key(self):
        return (self.keyword,)


def fetch_metadata_document(link, reference="the reference"):
    """Ask one advertised metadata link for its document (#1263).

    The single download seam of the collection: both the harvesting-time
    fetch of a ``RemoteMetadata`` row and the registration work rows of
    #1263 ask the advertised url through here, so the timeout, the adapter
    policy and the three ways a document can get lost are one answer, not
    two which drift apart.

    The adapter retries the *connection*, and only the connection: a
    connection which is refused is cheap to attempt again and the three
    attempts of the total budget cost a tenth of a second of backoff. A read
    is not retried here at all - ``False`` is what requests itself passes
    for that: the read is bounded by the timeout below, and repeating a
    silent window inside one delivery would hold a worker of the
    ``download`` queue through every attempt at once. The repetition of a
    transient failure belongs to celery's bounded retry of the collecting
    task, which waits without a worker and reports every attempt to the
    process the registration polls (#1260, #1207).

    Args:
        link (str): the advertised url to ask
        reference (str): how to name the asking reference in the error text

    Returns:
        str: the document text of a 200 answer with content

    Raises:
        MetadataFetchTimeout: the server accepted and stayed silent
        MetadataFetchUnreachable: the server could not be reached at all
        NoContent: an answer which is no document (status or empty body)
    """
    # the link is the onlineResource of an external metadata document: the host policy judges
    # where it may connect (#1474, SEC-16)
    session = GuardedSession()
    retries = Retry(
        total=3,
        read=False,
        backoff_factor=0.1
    )
    # the retry adapter is mounted on the prefix of the link so that only this download
    # retries, and it has to be a `GuardedHTTPAdapter`: `Session.mount` *replaces* the
    # adapter of the scheme, so mounting the plain one here would drop the host policy again
    # for exactly the path which fetches a link an upstream document advertised (#1474)
    session.mount(link, GuardedHTTPAdapter(max_retries=retries))
    # FUTURE: Re add authentication
    request = Request(method="GET",
                      url=link,
                      )

    try:
        response = session.send(
            request.prepare(),
            timeout=REGISTRATION_REQUEST_TIMEOUT_SECONDS,
        )
    except (Timeout, ConnectionError) as error:
        # Which of the two ways a document gets lost before it is answered
        # this one was, named for the person who has to fix the reference:
        # the timeout is the server which accepted the connection and then
        # stayed silent, the connection error the host which never took
        # the connection at all. Both stay inside the transient families of
        # requests which `BackgroundProcessBased.autoretry_for` retries;
        # anything else the client could not even ask is left as it is,
        # because another attempt would fail on the same mistake (#1260).
        if isinstance(error, Timeout):
            raise MetadataFetchTimeout(
                f"The server behind {link} did not answer within "
                f"{REGISTRATION_REQUEST_TIMEOUT_SECONDS} seconds.") from error
        raise MetadataFetchUnreachable(
            f"The server behind {link} could not be reached: "
            f"{error}") from error

    if response.status_code == 200 and len(response.text) > 0:
        return response.text
    elif response.status_code != 200:
        # An answer is not a timeout: the server is reachable and said
        # what it thinks of this link, so another attempt reads the same
        # answer. The status is named because it is what distinguishes a
        # reference which moved (404) from a host which is broken (500)
        # for whoever has to fix it (#1260).
        raise NoContent(
            f"Can't fetch content from remote for {reference}: the server "
            f"answered with status {response.status_code}.")
    else:
        raise NoContent(
            f"Can't fetch content from remote for {reference}: the server "
            f"answered but sent no content.")


class RemoteMetadata(models.Model):
    """ Abstract model class to store linked iso metadata records while registration processing to fetch them after
        the service was registered. This helps us to parallelize the download processing with a celery group.

        To create the concrete metadata records the following workflow is necessary:
            1. fetch the remote content with fetch_remote_content(). After that the remote content was fetched.
            2. create the concrete metadata record (ServiceMetadataRecord | DatasetMetadataRecord) with create_metadata_instance()


    """
    # FUTURE: set link unique. IF we found one RemoteMetadata object with the same link, we can copy it and update the
    #  service fk to the service which was registered. Additional: we need to refactor the GenericForeignKey... We need
    #  then m2m relations to layers, featuretypes and services
    link = models.URLField(max_length=4094,
                           verbose_name=_("download link"),
                           help_text=_("the url where the metadata could be downloaded from."))
    remote_content = models.TextField(blank=True,
                                      verbose_name=_("remote content"),
                                      help_text=_("the fetched content of the download url."))

    class Meta:
        abstract = True

    def fetch_remote_content(self, save=True):
        """ Return the fetched remote content and update the content if save is True """
        content = fetch_metadata_document(
            self.link, reference=f"RemoteMetadata with id {self.pk}")
        self.remote_content = content
        if save:
            self.save()
        return self.remote_content

    def create_metadata_instance(self, **kwargs):
        """ Return the created metadata record, based on the content_type of the described element.

        Delegates to :func:`couple_document` - the one mapping and
        persistence seam which the registration work rows of #1263 walk as
        well, with the document read from the row's own storage instead of a
        second copy in ``remote_content``.
        """
        return couple_document(
            self.remote_content.encode(), self.link, self.describes)

    def drop_superseded_relations(self, created_instance):
        """Take back the relations which an earlier collection of this link
        left on the described element, pointing at another record instance.

        Delegates to :func:`drop_superseded_relations_for_link`, the same
        bookkeeping the registration work rows of #1263 run for the url they
        consumed.
        """
        drop_superseded_relations_for_link(
            self.link, self.describes, created_instance)


def couple_document(content, link, describes):
    """Map one ISO document, persist its record and couple it to the element.

    The single mapping-and-persistence seam of an advertised metadata
    document: a ``RemoteMetadata`` row hands its fetched content in, and a
    registration work row of #1263 hands the document it downloaded into
    the very same call, so the record identity rules (#982), the
    capabilities origin stamping and the supersede bookkeeping (#1261) are
    answered once for both flows.

    Must run inside the caller's transaction: the record, its relation and
    whatever else the mapping persists belong to one decision about one
    reference, and a failure of any of them rolls all of it back together.

    Args:
        content (bytes): the ISO document
        link (str): the advertised url the document was fetched from; it
            becomes the record's ``origin_url``
        describes: the element the reference describes (may be None for a
            coupling which names no element)

    Returns:
        the created or re-asserted metadata record, or None when the
        document identifies no record - a decided failure which names no
        record, never a fabricated one (#1261)
    """
    mappers = MDMetadataXmlMapper.from_xml(content)
    try:
        data = mappers[0].xml_to_django()
        parsed_instance = data[0]
        handler = PersistenceHandler(
            mapper=mappers[0],
            defaults={
                "dataset": {
                    "origin": MetadataOriginEnum.CAPABILITIES.value,
                    "origin_url": link
                }
            }
        )
        created_instances = handler.persist_all()
        # search by unique file_identifier to get the created record.
        created_instance = next(
            (
                v for k, v in created_instances.get(parsed_instance.__class__, {}).items()
                if parsed_instance.file_identifier in k
            ),
            None
        )

        if not created_instance:
            logging.warning(
                f"can not create record with fileIdentifier: {parsed_instance.file_identifier}")
            return None

        drop_superseded_relations_for_link(link, describes, created_instance)
        created_instance.add_metadata_relation(
            related_object=describes)
        return created_instance
    finally:
        # one coupling reads the mapping of its own document and nobody reads
        # it again: a registration which couples a hundred references to one
        # document would otherwise leave a parsed copy of it in the
        # process-global cache until the TTL (#1415)
        for mapper in mappers:
            mapper.release_cache()


def drop_superseded_relations_for_link(link, describes, created_instance):
    """Take back the relations which an earlier coupling of ``link`` left on
    ``describes``, pointing at another record instance.

    The collection identifies the record of a link by its file identifier,
    so a re-registration normally re-asserts the very relation which is
    already there - measured on #1261: re-collecting one reference
    duplicates no record and no relation. When the record which a link
    resolves to *has* changed - the catalogue republished its document
    under a new file identifier - the element's old relation is stale: it
    couples the element to a record which the element no longer describes,
    and nothing removed it before (#1261). It is taken back here, through
    :meth:`MetadataRecord.remove_metadata_relation`, while the relations of
    the element to the records of *other* links and everything a curator
    added stay untouched.

    This is the "removes the stale ones" answer of #1261 and it is runtime
    bookkeeping, not a migration: rows age into a decision only until the
    next collection of their reference rewrites them, which fits the
    no-migration posture of the epic's decision D5. #1263 reads it through
    the work row's own url, so the registration keeps closing stale
    couplings after its consumer moved from ``RemoteMetadata`` to the work
    queue.

    The loop this shape replaced loaded every superseded record whole and
    DELETEd one relation-set per roundtrip; every superseded record shares
    the class of ``created_instance``, so the relation columns are the same
    for all of them and one aggregate delete answers the whole pair (#1482).
    """
    superseded_ids = list(
        created_instance.__class__.objects.filter(
            origin_url=link).exclude(pk=created_instance.pk)
        .values_list('pk', flat=True))
    if not superseded_ids:
        # nothing is taken back here, so nothing can fail either: the loud
        # answer for a described class without a column stays bound to an
        # actual removal, exactly as per-record it did
        return
    described_field, record_field = MetadataRelation.relation_columns(
        describes, created_instance)
    if described_field is None:
        raise ValueError(
            "remove_metadata_relation must be cited the described "
            "element whose coupling is taken back.")
    kwargs = {
        described_field: describes,
        f'{record_field}__in': superseded_ids,
    }
    MetadataRelation.objects.select_for_update().filter(
        is_internal=False,
        origin=MetadataOriginEnum.CAPABILITIES.value,
        **kwargs
    ).delete()


FK_TARGET_WMS = "registry.WebMapService"


REMOTE_METADATA_SERVICE_HELP_TEXT = _("the service where this remote metadata is related to. This remote metadata was found in the GetCapabilites document of the related service.")


class WebMapServiceRemoteMetadata(RemoteMetadata):
    describes = models.ForeignKey(to=FK_TARGET_WMS,
                                  on_delete=models.CASCADE,
                                  related_name="remote_metadata",
                                  related_query_name="remote_metadata",
                                  verbose_name=_("web map service"),
                                  help_text=REMOTE_METADATA_SERVICE_HELP_TEXT)


class LayerRemoteMetadata(RemoteMetadata):
    describes = models.ForeignKey(to=FK_TARGET_LAYER,
                                  on_delete=models.CASCADE,
                                  related_name="remote_metadata",
                                  related_query_name="remote_metadata",
                                  verbose_name=_("layer"),
                                  help_text=REMOTE_METADATA_SERVICE_HELP_TEXT)


FK_TARGET_WFS = "registry.WebFeatureService"


class WebFeatureServiceRemoteMetadata(RemoteMetadata):
    describes = models.ForeignKey(to=FK_TARGET_WFS,
                                  on_delete=models.CASCADE,
                                  related_name="remote_metadata",
                                  related_query_name="remote_metadata",
                                  verbose_name=_("web feature service"),
                                  help_text=REMOTE_METADATA_SERVICE_HELP_TEXT)


FK_TARGET_FEATURE_TYPE = "registry.FeatureType"


class FeatureTypeRemoteMetadata(RemoteMetadata):
    describes = models.ForeignKey(to=FK_TARGET_FEATURE_TYPE,
                                  on_delete=models.CASCADE,
                                  related_name="remote_metadata",
                                  related_query_name="remote_metadata",
                                  verbose_name=_("featuretype"),
                                  help_text=REMOTE_METADATA_SERVICE_HELP_TEXT)


FK_TARGET_CSW = "registry.CatalogueService"


class CatalogueServiceRemoteMetadata(RemoteMetadata):
    describes = models.ForeignKey(to=FK_TARGET_CSW,
                                  on_delete=models.CASCADE,
                                  related_name="remote_metadata",
                                  related_query_name="remote_metadata",
                                  verbose_name=_("catalogue service"),
                                  help_text=REMOTE_METADATA_SERVICE_HELP_TEXT)


class MetadataTermsOfUse(models.Model):
    """ Abstract model class to define some fields which describes the terms of use for an metadata

    """
    access_constraints = models.TextField(
        blank=True,
        verbose_name=_("access constraints"),
        help_text=_("access constraints for the given resource."))
    fees = models.TextField(
        blank=True,
        verbose_name=_("fees"),
        help_text=_("Costs and of terms of use for the given resource."))
    use_limitation = models.TextField(
        blank=True)
    license_source_note = models.TextField(
        blank=True)
    licence = models.ForeignKey(to=Licence,
                                on_delete=models.RESTRICT,
                                blank=True,
                                null=True)

    class Meta:
        abstract = True


#: the primary key of the generic ISO 19139 profile, seeded by the data
#: migration of #1240. A fixed uuid and not a generated one because the
#: creation paths of a record - the mapper persistence of an import and the
#: api POST - look this row up by name to answer a record created without an
#: explicit profile: every record mapped by the configs is an ISO 19139 record
#: of the generic mapping. A lookup and not a column default because the row
#: is data which a test database truncates between tests (TransactionTestCase),
#: and a default pointing at a truncated row is an IntegrityError on every
#: record insert.
GENERIC_ISO19139_PROFILE_PK = UUID("0180721f-bf34-4281-b367-648a74dd8ff9")


class MetadataProfile(models.Model):
    """The authoring profile of metadata records (#1240).

    Profiles are data and not code: the sections the editor groups its
    fields into, the mandatory/recommended flag the section rail renders
    (#1245) and the ISO structural rules validated on save (#1243) are the
    content of such a row, so shipping `iso19139-gdi-de` later is a data
    migration and not a release (design §5 of the metadata-editor document).

    The ISO 19139 element paths of the mapped fields deliberately do NOT
    live here: they stay in the mapper configs of `registry/mappers/configs/`
    and reach the client from there, as `x-iso-path` of the OpenAPI schema
    (`registry/mappers/paths.py`). A second copy here would drift.

    The row is seeded by a data migration; serving it through the api is
    ordinary json:api CRUD, writes stay with the operator and later issues.
    """
    id = models.UUIDField(primary_key=True,
                          default=uuid4,
                          editable=False)
    name = models.CharField(max_length=100,
                            unique=True,
                            verbose_name=_("name"),
                            help_text=_("the machine name of the profile, such as 'iso19139-generic'"))
    label = models.CharField(max_length=255,
                             verbose_name=_("label"),
                             help_text=_("the display name of the profile, which the editor renders in its header"))
    sections = models.JSONField(default=list,
                                blank=True,
                                verbose_name=_("sections"),
                                help_text=_("the ordered sections of the editor: the fields each section groups and the mandatory/recommended flag of every field"))
    rules = models.JSONField(default=list,
                             blank=True,
                             verbose_name=_("rules"),
                             help_text=_("the ISO structural rules which are validated on save (#1243); attribute constraints keep riding the OpenAPI schema (Q1 option C on #1243)"))

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.label or self.name

    @classmethod
    def generic(cls):
        """The seeded generic profile, or None when this database has none.

        The creation paths of a record ask for the profile of the v1 mapping
        here and not through a column default: a default names the row on
        every insert, while this answers only when the row is actually there.
        A `TransactionTestCase` truncates every table between tests, so on
        such a database the record arrives without a profile instead of
        violating the foreign key of a row no longer present (#1240).
        """
        return cls.objects.filter(pk=GENERIC_ISO19139_PROFILE_PK).first()


RELATED_METADATA = "%(class)s_metadata"


KEYWORDS_HELP_TEXT = _("all keywords which are related to the content of this metadata.")


class AbstractMetadata(MetadataDocumentModelMixin):
    """ Abstract model class to define general fields for all concrete metadata models. """
    id = models.UUIDField(primary_key=True,
                          default=uuid4,
                          editable=False)
    date_stamp = models.DateTimeField(verbose_name=_('date stamp'),
                                      help_text=_('date that the metadata was created. If this is a metadata record '
                                                  'which is parsed from remote iso metadata, the date stamp of the '
                                                  'remote iso metadata will be used.'),
                                      # Do not use this setting.
                                      # From django docs: Automatically set the field to now when the object is first created.
                                      # Useful for creation of timestamps. Note that the current date is always used;
                                      # it’s not just a default value that you can override.
                                      # So even if you set a value for this field when creating the object, it will be ignored.
                                      # If you want to be able to modify this field, set the following instead of auto_now_add=True:
                                      # auto_now_add=True,
                                      default=now,
                                      editable=False,
                                      db_index=True)
    file_identifier = models.CharField(max_length=1000,
                                       editable=False,
                                       default=uuid4,
                                       db_index=True,
                                       verbose_name=_("file identifier"),
                                       help_text=_("the parsed file identifier from the iso metadata xml "
                                                   "(gmd:fileIdentifier) OR for example if it is a layer/featuretype"
                                                   "the uuid of the described layer/featuretype shall be used to "
                                                   "identify the generated iso metadata xml."))
    origin = models.PositiveSmallIntegerField(choices=MetadataOriginEnum.choices,
                                              null=True,
                                              editable=False,
                                              verbose_name=_("origin"),
                                              help_text=_("Where the metadata record comes from."))
    origin_url = models.URLField(max_length=4096,
                                 null=True,
                                 blank=True,
                                 editable=False,
                                 verbose_name=_("origin url"),
                                 help_text=_("the url of the document where the information of this metadata record "
                                             "comes from"))
    title = models.CharField(max_length=1000,
                             verbose_name=_("title"),
                             help_text=_(
                                 "a short descriptive title for this metadata"),
                             default="")
    abstract = models.TextField(verbose_name=_("abstract"),
                                help_text=_(
                                    "brief summary of the content of this metadata."),
                                blank=True,
                                default="")
    is_broken = models.BooleanField(default=False,
                                    editable=False,
                                    verbose_name=_("is broken"),
                                    help_text=_("TODO"))
    is_customized = models.BooleanField(default=False,
                                        editable=False,
                                        verbose_name=_("is customized"),
                                        help_text=_("If the metadata record is customized, this flag is True"))
    insufficient_quality = models.TextField(default="",
                                            blank=True,
                                            editable=False,
                                            help_text=_("TODO"))
    is_searchable = models.BooleanField(default=False,
                                        verbose_name=_("is searchable"),
                                        help_text=_("only searchable metadata will be returned from the search api"))
    hits = models.PositiveIntegerField(default=0,
                                       verbose_name=_("hits"),
                                       help_text=_(
                                           "how many times this metadata was requested by a client"),
                                       editable=False, )
    keywords = models.ManyToManyField(to=Keyword,
                                      blank=True,
                                      related_name=RELATED_METADATA,
                                      related_query_name=RELATED_METADATA,
                                      verbose_name=_("keywords"),
                                      help_text=KEYWORDS_HELP_TEXT)

    languages = models.ManyToManyField(to=Language,
                                       blank=True,
                                       related_name=RELATED_METADATA,
                                       related_query_name=RELATED_METADATA,
                                       verbose_name=_("languages"),
                                       help_text=_("languages used for documenting metadata"))

    class Meta:
        abstract = True
        ordering = ["title"]
        indexes = [
            models.Index(fields=["title", "file_identifier"]),
        ]
        constraints = [
            models.UniqueConstraint(
                name="%(app_label)s_%(class)s_unique_file_identifier",
                fields=["file_identifier"]
            ),
        ]

    def __str__(self):
        return f"{self.title} ({self.pk})"

    def save(self, *args, mark_customized: bool = True, **kwargs):
        """Save the record and say with `mark_customized` who wrote it.

        An update of a record is a customization of it, which is what the flag
        answers to the editor. A write of the harvesting process is not one: the
        record came from the catalogue as the catalogue has it, and flagging every
        re-harvest as customized tells that somebody edited it (#858). Those
        writes pass `mark_customized=False`.
        """
        if not self._state.adding and mark_customized:
            self.is_customized = True

        return super().save(*args, **kwargs)

    # The threshold of the keyword list rule (#919), see
    # keyword_publishes_several_values().
    #
    # Measured before it was chosen, as the issue demands: the issue's two
    # queries ran over the keyword corpus this repository carries - the
    # fixture keyword tables plus every gmd:keyword of the real-world ISO
    # 19139 documents below tests/django/test_data (DWD, GDI-DE, GDI-BW),
    # 417 distinct keywords in 29 records. 17 of them carry a comma and all
    # of them are list-shaped for the regex of the issue; 16 are legitimate
    # single values - German appositions ("Heimerziehung, in einer
    # Einrichtung") and decimal commas ("Horizontale Auflösung von 0,0625
    # Grad") - and the longest of them is 50 characters. The reported defect
    # shape (the ten plan names of the GDI-BW record, 315 characters in the
    # corpus document) is flagged by every threshold from 50 on; the 9 single
    # valued keywords longer than 100 characters carry no delimiter and stay
    # unflagged at every threshold,
    # which is the proof that the rule does not become a length rule in
    # disguise. 100 keeps a factor of two to the longest legitimate comma
    # keyword and flags 1 of 29 corpus records - a signal, not the wall of
    # chips the issue warns about.
    KEYWORD_LIST_THRESHOLD = 100

    @classmethod
    def keyword_publishes_several_values(cls, keyword):
        """Whether one gmd:keyword element carries a list of values (#919).

        A catalogue which publishes ten values in one element should have
        published ten elements: "Keyword value" is 1..*. The comma alone is
        not the signal - a legitimate keyword can carry one as an
        apposition or as a decimal separator - so the rule is the number of
        delimiter separated parts and the length of the element together.
        What the rule deliberately does not do: judge the text. The blank
        rule of parse_keyword stays the only text judgement on a keyword,
        the keyword is never split, rejected or rewritten, and this is no
        length rule: it is about granularity, so a part count of one keeps
        every long keyword unflagged.
        """
        parts = [p.strip() for p in re.split(r"[,;]", keyword) if p.strip()]
        return len(parts) > 1 and len(keyword) > cls.KEYWORD_LIST_THRESHOLD

    def quality_findings(self, keywords=None):
        """The machine statements which the quality rules make about this record.

        One rule for now (#919), so one finding per offending keyword
        element. Each finding is a translated sentence naming the keyword it
        reports - the field renders verbatim as chip, tooltip and detail
        text in de and en, so it is translated at write time, not at read
        time. The keyword of a finding is excerpted because a keyword is as
        long as its catalogue says (#894) and a tooltip must stay readable.

        Args:
            keywords: the keyword strings to judge, the already mapped ones
                from the import hot path; None asks the stored keywords of
                a saved record instead.
        """
        if keywords is None:
            keywords = self.keywords.values_list("keyword", flat=True)
        findings = []
        for keyword in keywords:
            if self.keyword_publishes_several_values(keyword):
                parts = [p.strip() for p in re.split(r"[,;]", keyword) if p.strip()]
                excerpt = keyword if len(keyword) <= 120 else keyword[:120] + "…"
                findings.append(gettext(
                    "The keyword '%(keyword)s' publishes %(count)d values in one "
                    "gmd:keyword element; the catalogue should publish one "
                    "gmd:keyword element per value.") % {
                        "keyword": excerpt, "count": len(parts)})
        return findings

    def refresh_quality_indicators(self, keywords=None):
        """Recompute the quality indicator of #600 and answer what changed.

        The field is one slot for the agreed string of all findings, so a
        later rule joins its sentence in instead of overwriting this one.
        `is_broken` stays untouched: a comma joined keyword list is a
        quality problem, not broken metadata, and the read side of #600
        renders the two indicators apart (the quality chip warns, the
        broken chip reports damage).

        The method writes nothing. The import hands the already mapped
        keywords in and lets the answer ride the one write which the record
        costs anyway (#858); a caller which asks a saved record without
        keywords reads them from the relation.

        Args:
            keywords: the keyword strings to judge; None asks the stored
                keywords of a saved record.

        Returns:
            bool: whether the recomputed text differs from the stored one -
                the caller only writes a record on a True.
        """
        text = "\n".join(self.quality_findings(keywords))
        changed = text != self.insufficient_quality
        self.insufficient_quality = text
        return changed


class ServiceMetadata(MetadataTermsOfUse, AbstractMetadata):
    """ Concrete model class to store the parsed metadata information from the capabilities document of a given layer

        OR to store the information of the parsed iso metadata which was linked in the capabilities document.

    """
    service_contact = models.ForeignKey(to=MetadataContact,
                                        on_delete=models.RESTRICT,
                                        related_name="service_contact_%(class)s_metadata",
                                        verbose_name=_("service contact"),
                                        help_text=_("This is the contact for the service provider."))
    metadata_contact = models.ForeignKey(to=MetadataContact,
                                         on_delete=models.RESTRICT,
                                         related_name="metadata_contact_%(class)s_metadata",
                                         verbose_name=_("metadata contact"),
                                         help_text=_("This is the contact for the metadata information."))

    class Meta:
        abstract = True


class LayerMetadata(AbstractMetadata):
    """ Concrete model class to store the parsed metadata information from the capabilities document of a given layer.

        **Use cases**
            * 1. The stored information of this class will be transformed to iso metadata xml, which are stored in the
                 :class:`resource.Document` model.
            * 2. Searching for layer information

    """
    preview_image = models.ImageField(null=True, blank=True)

    class Meta:
        abstract = True


class FeatureTypeMetadata(AbstractMetadata):

    class Meta:
        abstract = True


class MetadataRelation(models.Model):
    """ Model to store relations between metadata models and service resource like models,

        to:
         * find available ogc services (wms, wfs, layer, feature_types) which can deliver relevant information by a filter constraint
         * to find metadata information by a filter constraint

        Note:
        This is the most important table in the system, to find concrete service data!
        This cross table allows us to join all the different model types in one database query

        Publication:
        Not every relation is published in the xml MrMap serves. The coupling policy is
        implemented by :class:`registry.querys.metadata.MetadataRelationQuerySet` and
        described in :attr:`publication_kind`. Only relations which are added by a curator
        with `origin=EDITOR` and `is_internal=True` contribute a metadata reference to the
        capabilities document of the related resource, see
        :attr:`registry.models.service.ServiceElement.published_metadata_links`.

    """
    # resource relations
    layer = models.ForeignKey(to=FK_TARGET_LAYER,
                              on_delete=models.CASCADE,
                              null=True,  # nullable to support polymorph using in MetadataRecord model
                              blank=True,
                              related_name="metadata_relations",
                              related_query_name="metadata_relation")
    feature_type = models.ForeignKey(to=FK_TARGET_FEATURE_TYPE,
                                     on_delete=models.CASCADE,
                                     null=True,  # nullable to support polymorph using in MetadataRecord model
                                     blank=True,
                                     related_name="metadata_relations",
                                     related_query_name="metadata_relation")
    csw = models.ForeignKey(to=FK_TARGET_CSW,
                            on_delete=models.CASCADE,
                            null=True,  # nullable to support polymorph using in MetadataRecord model
                            blank=True,
                            related_name="metadata_relations",
                            related_query_name="metadata_relation")
    wms = models.ForeignKey(to=FK_TARGET_WMS,
                            on_delete=models.CASCADE,
                            null=True,  # nullable to support polymorph using in MetadataRecord model
                            blank=True,
                            related_name="metadata_relations",
                            related_query_name="metadata_relation")
    wfs = models.ForeignKey(to=FK_TARGET_WFS,
                            on_delete=models.CASCADE,
                            null=True,  # nullable to support polymorph using in MetadataRecord model
                            blank=True,
                            related_name="metadata_relations",
                            related_query_name="metadata_relation")

    # metadata relations
    dataset_metadata = models.ForeignKey(to="DatasetMetadataRecord",
                                         on_delete=models.CASCADE,
                                         null=True,
                                         blank=True,
                                         related_name="resource_relations",
                                         related_query_name="resource_relation")

    service_metadata = models.ForeignKey(to="ServiceMetadataRecord",
                                         on_delete=models.CASCADE,
                                         null=True,
                                         blank=True,
                                         related_name="resource_relations",
                                         related_query_name="resource_relation")

    # relation describtive
    is_internal = models.BooleanField(default=False,
                                      verbose_name=_("internal relation?"),
                                      help_text=_("true means that this relation is created by a user and the dataset "
                                                  "is maybe not linked in a capabilities document for example."))
    origin = models.PositiveSmallIntegerField(choices=MetadataOriginEnum.choices,
                                              verbose_name=_("origin"),
                                              help_text=_("determines where this relation was found or it is added by a user."))

    objects = MetadataRelationManager()

    #: The column of this table which stores a described object, keyed by the
    #: class name of the object. Every kind of element which a RemoteMetadata
    #: can describe and which a curator can couple needs its column named
    #: here; a class which is not in it is refused (see relation_columns).
    DESCRIBED_OBJECT_FIELDS = {
        "Layer": "layer",
        "FeatureType": "feature_type",
        "WebMapService": "wms",
        "WebFeatureService": "wfs",
        "CatalogueService": "csw",
    }

    #: The column of this table which stores the metadata record of the
    #: coupling, keyed by the class name of the record. A record type without
    #: a column of its own has no place in this table and is refused rather
    #: than stored half-empty.
    RECORD_FIELDS = {
        "DatasetMetadataRecord": "dataset_metadata",
        "ServiceMetadataRecord": "service_metadata",
    }

    @classmethod
    def relation_columns(cls, related_object, record):
        """The names of the two columns which hold one coupling.

        Fails loudly for a class which has no column of its own: the if/elif
        chains this mapping replaced defaulted to silence and let a relation
        row through with only one of its two object columns filled, which no
        screen can render (#1261).

        Args:
            related_object: the described element (Layer, FeatureType, WMS,
                WFS, CSW) or None for a coupling which names no element
            record: the metadata record of the coupling

        Returns:
            tuple: (name of the element's column or None, name of the
                record's column)
        """
        described_field = None
        if related_object is not None:
            described_field = cls.DESCRIBED_OBJECT_FIELDS.get(
                related_object.__class__.__name__)
            if described_field is None:
                raise ValueError(
                    f"MetadataRelation can not describe a "
                    f"'{related_object.__class__.__name__}'; it has no "
                    f"column and is not in DESCRIBED_OBJECT_FIELDS.")

        record_field = cls.RECORD_FIELDS.get(record.__class__.__name__)
        if record_field is None:
            raise ValueError(
                f"MetadataRelation can not couple a "
                f"'{record.__class__.__name__}'; it has no column and is "
                f"not in RECORD_FIELDS.")

        return described_field, record_field

    class Meta:

        constraints = [
            models.CheckConstraint(
                name="one_related_object_selected",
                condition=VALID_RELATIONS
            ),
            # service like resources can only have one describing service metadata
            models.UniqueConstraint(
                name="unique_service_metadata_representation_for_layer",
                fields=["service_metadata", "layer"]
            ),
            models.UniqueConstraint(
                name="unique_service_metadata_representation_for_feature_type",
                fields=["service_metadata", "feature_type"]
            ),
            models.UniqueConstraint(
                name="unique_service_metadata_representation_for_csw",
                fields=["service_metadata", "csw"]
            ),
            models.UniqueConstraint(
                name="unique_service_metadata_representation_for_wms",
                fields=["service_metadata", "wms"]
            ),
            models.UniqueConstraint(
                name="unique_service_metadata_representation_for_wfs",
                fields=["service_metadata", "wfs"]
            ),
            # a coupling of a dataset record to one element is stored once per
            # kind of coupling (#1483). The key is the one
            # :meth:`MetadataRecord.add_metadata_relation` re-asserts on - the
            # filled columns plus `is_internal`, and `origin` is a filled
            # column - because the table holds rows of one pair on purpose:
            # the imported evidence of a document, the coupling a curator
            # maintains (`publication_kind`) and the EDITOR coupling a
            # collection finds already standing beside its own are separate
            # rows, which `tests/django/registry/tasks/
            # tests_reference_work_queue.py` pins for the collection. A key
            # without `origin` would refuse what that flow writes.
            # Only the layer and the feature type are named: the check
            # constraint `one_related_object_selected` allows a dataset record
            # beside no other element. The service block above is narrower
            # than this and predates it; these two mirror their own write path.
            models.UniqueConstraint(
                name="unique_dataset_metadata_representation_for_layer",
                fields=["is_internal", "origin", "dataset_metadata", "layer"]
            ),
            models.UniqueConstraint(
                name="unique_dataset_metadata_representation_for_feature_type",
                fields=["is_internal", "origin", "dataset_metadata",
                        "feature_type"]
            ),
            # the pair of one service metadata record and one dataset metadata
            # record is stored once per kind of coupling (#985), the same key
            # #1483 established for the element couplings: the table keeps the
            # imported evidence and the curator's declaration of one pair as
            # separate rows on purpose, and the declaration itself is asserted
            # idempotently by add_metadata_relation - re-linking an already
            # linked pair re-asserts the row instead of stacking a second one.
            models.UniqueConstraint(
                name="unique_service_metadata_operates_on_dataset_metadata",
                fields=["is_internal", "origin", "service_metadata",
                        "dataset_metadata"]
            )
        ]

    @property
    def publication_kind(self):
        """ Return the kind of publication this relation contributes to the published xml.

            :return: the calculated publication kind
            :rtype: :class:`registry.enums.metadata.MetadataRelationPublicationEnum`
        """
        if not self.is_internal:
            return MetadataRelationPublicationEnum.IMPORTED_EVIDENCE
        if self.origin == MetadataOriginEnum.EDITOR.value:
            return MetadataRelationPublicationEnum.CURATED_PUBLICATION
        return MetadataRelationPublicationEnum.LOCAL_ONLY

    @property
    def is_publishable(self) -> bool:
        """ Return True if a curator added this relation with the intention to publish it. """
        return self.publication_kind == MetadataRelationPublicationEnum.CURATED_PUBLICATION

    def coupled_objects(self) -> list:
        """The registered objects this row couples, records and element alike.

        The ends a permission decision asks about (#985): the row fills one
        or two record columns and at most one described-element column; an
        empty column answers no object. Unfilled columns never reach the
        database - the FK descriptor of a null id answers None.
        """
        columns = list(self.DESCRIBED_OBJECT_FIELDS.values()) + \
            list(self.RECORD_FIELDS.values())
        return [obj for obj in (getattr(self, column) for column in columns)
                if obj is not None]

    def take_back(self):
        """Take this curator's coupling back and republish the declaring document.

        The ``srv:operatesOn`` row which this pair serialized leaves the
        service metadata record's document WITH the relation: the publish
        names the removal of exactly the entry this pair contributes, and the
        write mapper then removes exactly that row - the evidence which the
        harvested document brought in beside it is not named and stays, which
        is D7's ownership of harvested facts (#985). A row without a service
        metadata end has no document to heal: the capabilities reference of
        an element coupling is answered live by
        :attr:`registry.models.service.ServiceElement.published_metadata_links`.
        """
        from registry.mappers.publish import publish_document

        entry = None
        service = self.service_metadata
        dataset = self.dataset_metadata
        if service is not None and dataset is not None and dataset.origin_url:
            # exactly the entry the pair serializes; a pair without a
            # printable location serialized nothing, so there is no row to
            # take out and no document to publish
            entry = {"uuidref": str(dataset.file_identifier),
                     "href": dataset.origin_url}
        with atomic():
            self.delete()
            if entry is not None:
                publish_document(service,
                                 {"operates_on": {"remove": [entry]}})

    @property
    def publication_url(self) -> str:
        """ Return the url which represents this relation in the published xml.

            The published reference is the location of the iso metadata document the
            linked dataset record was imported from. It is an empty string if the
            coupling can not be resolved to a printable location, see
            :attr:`publication_blockers`.

            :return: the url to publish or an empty string
            :rtype: str
        """
        if not self.is_publishable:
            return ""
        dataset = self.dataset_metadata
        if not dataset:
            return ""
        return dataset.origin_url or ""

    @property
    def publication_blockers(self) -> list:
        """ Return the reasons why this relation is not published.

            The strings are diagnostics for registry curators and are not translated.

            :return: a list with a reason for each blocker, empty if the relation is published
            :rtype: list
        """
        blockers = []
        if not self.is_publishable:
            blockers.append(
                f"relation of kind '{self.publication_kind.label}' is not intended for publication")
            return blockers
        if not self.dataset_metadata:
            blockers.append(
                "relation does not link a dataset metadata record, which is the only "
                "relation kind with a xml representation for a service element")
            return blockers
        if not self.dataset_metadata.origin_url:
            blockers.append(
                f"dataset metadata record '{self.dataset_metadata.file_identifier}' has no "
                f"origin url to publish")
        return blockers


RELATED_METADATA_RECORD = "%(app_label)s_%(class)s_metadata_record"

RELATED_METADATA_RECORDS = "%(app_label)s_%(class)s_metadata_records"


class MetadataRecord(MetadataTermsOfUse, AbstractMetadata):

    # the authoring profile of the record (#1240). It sits on the record and
    # not on AbstractMetadata: the profile describes the ISO 19139 document
    # behind a METADATA record, while the other inheritors of that abstract
    # (layers, services) hold denormalized metadata fields of one document
    # but answer no document of their own.
    profile = models.ForeignKey(to=MetadataProfile,
                                on_delete=models.RESTRICT,
                                blank=True,
                                null=True,
                                related_name="+",
                                verbose_name=_("metadata profile"),
                                help_text=_("the authoring profile whose sections and rules describe this record (#1240); "
                                            "records created by an import or through the api answer the seeded "
                                            "iso19139-generic profile, see MetadataProfile.generic()"))

    # FUTURE: check if this is calculate able
    inspire_interoperability = models.BooleanField(default=False,
                                                   help_text=_("flag to signal if this "))

    harvested_through = models.ManyToManyField(to=FK_TARGET_CSW,
                                               related_name=RELATED_METADATA_RECORDS,
                                               related_query_name=RELATED_METADATA_RECORD,
                                               editable=False,
                                               blank=True,
                                               verbose_name=_("services"),
                                               help_text=_("all services from which this dataset was harvested."))
    bounding_geometry = MultiPolygonField(null=True,
                                          blank=True, )
    metadata_contact = models.ForeignKey(to=MetadataContact,
                                         on_delete=models.RESTRICT,
                                         related_name="%(class)s_metadata_contact",
                                         related_query_name="%(class)s_metadata_contact",
                                         verbose_name=_("contact"),
                                         help_text=_("this is the contact which is responsible for the metadata "
                                                     "information of the dataset."))
    reference_systems = models.ManyToManyField(to=ReferenceSystem,
                                               related_name="%(class)s",
                                               related_query_name="%(class)s",
                                               blank=True,
                                               verbose_name=_("reference systems"))
    equivalent_scale = models.FloatField(null=True,
                                         blank=True,
                                         editable=False,
                                         verbose_name=_("equivalent scale"),
                                         help_text=_("1 cm : 100 cm for example"))
    ground_res = models.FloatField(null=True,
                                   blank=True,
                                   editable=False,
                                   verbose_name=_("ground resolution"),
                                   help_text=_("pixel per meter for example"))
    code = models.CharField(max_length=4096,
                            blank=True,
                            default="",  # empty code signals broken dataset metadata records; means not inspire identifiable
                            help_text=_("identifier of the remote data"))
    code_space = models.CharField(max_length=4096,
                                  blank=True,
                                  default="",
                                  help_text=_("code space for the given identifier"))
    charset = models.PositiveSmallIntegerField(null=True,
                                               blank=True,
                                               choices=MetadataCharsetChoices.choices,
                                               verbose_name=_("charset"),
                                               help_text=_("full name of the character coding standard used for the metadata set"))

    time_extents = models.ManyToManyField(
        to=TimeExtent,
        blank=True,
        editable=True,
        related_name="%(app_label)s_%(class)s",
        related_query_name="%(app_label)s_%(class)s",
        verbose_name=_("time extent"),
        help_text=_(
            "all time extents which are available for this metadata record."),
    )

    resource_identifier = GeneratedField(
        expression=CombinedExpression(
            F("code_space"),
            "||",
            F("code"),
            output_field=models.CharField()
        ),
        output_field=models.CharField(),
        db_persist=True
    )

    # the keywords of the record as one denormalized array, kept in sync by the
    # database (see registry/migrations/0021_metadatarecords_keywords_list.py).
    # Aggregating the keywords relation is not expressible in a column expression,
    # so this array is what allows a searchable representation of a record to be a
    # column of the record itself instead of a projection which has to be rebuilt.
    # A write which brings a different array is answered by the relation instead
    # (registry/migrations/0024_keep_the_keywords_list_of_a_record_on_every_write.py).
    # The element follows the column of the keyword it copies: an array of a fixed
    # width would answer another text than the relation of the very same record and
    # would refuse the long keyword on the write of the record row, which is where
    # #894 would have landed otherwise. Widening it is what asks the generated
    # vector below to be rebuilt by the migration which changes this
    # (registry/migrations/0028_a_keyword_is_as_long_as_its_catalogue_says.py).
    keywords_list = ArrayField(
        base_field=models.TextField(),
        default=list,
        editable=False,
    )

    # columns which the database owns: a mapper must never send a value for them,
    # because the parsed instance only carries the default of the field -- the
    # database refuses such a value for the array itself, but a write which names a
    # maintained column is wrong even where no trigger watches it
    db_maintained_fields = ("keywords_list",)

    # the searchable representation of the record, computed by the database for every
    # row: a record is findable the moment it is written, without a projection which
    # has to be rebuilt and without a window in which it is not (the expression and
    # the reason it is written out instead of using SearchVector live in
    # registry/expressions/search.py)
    search_vector = GeneratedField(
        expression=MetadataRecordSearchVector(),
        output_field=SearchVectorField(),
        db_persist=True
    )

    class Meta:
        abstract = True

        constraints = [
            # we store only atomic dataset metadata records, identified by the remote url and the iso metadata file
            # identifier
            models.UniqueConstraint(
                fields=['file_identifier', 'code', 'code_space'],
                # empty values signals that, this dataset is broken.
                # This is a real world problem for that we support storing "duplicated" entries
                # For all correct dataset records the unique constraint shall be used!
                condition=~Q(code="", code_space=""),
                name='%(app_label)s_%(class)s_unique_together_code__and_code_space'),
            models.CheckConstraint(
                name="%(app_label)s_%(class)s_check_scale_xor_res",
                condition=Q(equivalent_scale=None, ground_res=None)
                | Q(equivalent_scale__gte=0, ground_res=None)
                | Q(equivalent_scale=None, ground_res__gte=0)
            )
        ] + AbstractMetadata.Meta.constraints

    def add_metadata_relation(self, related_object=None, origin=None, is_internal=False):
        """Assert the coupling of this record to the described element.

        Idempotent: the get_or_create is keyed on the filled columns plus
        `is_internal`, so re-collecting the same reference re-asserts the
        relation which is already there instead of stacking a second row
        beside it. A class without a column of its own raises instead of
        writing an unrenderable half row (#1261).

        The lock is not what makes this idempotent: `select_for_update` locks a
        row which is already there and nothing at all for a missing one, so two
        writers of the same pair both see no row and both insert. What refuses
        the second one is the unique constraint of the pair in
        :class:`MetadataRelation.Meta` (#1483).
        """
        kwargs = {}
        described_field, record_field = MetadataRelation.relation_columns(
            related_object, self)
        if described_field is not None:
            kwargs[described_field] = related_object
        # the origin is a filled column of every row, also of the record to
        # record pairs of #985 which name no described element: defaulting it
        # inside the element branch only left a pair insert without a value
        # for the NOT NULL column (#985).
        kwargs["origin"] = origin if origin else MetadataOriginEnum.CAPABILITIES.value
        kwargs[record_field] = self

        with atomic():
            relation, _ = MetadataRelation.objects.select_for_update().get_or_create(
                is_internal=is_internal,
                **kwargs
            )
        return relation

    def remove_metadata_relation(self, related_object, internal, origin):
        """Take back the coupling of this record to one described element.

        Takes exactly one coupling: the element, the `internal` flag and the
        `origin` of the relation have to match, so a relation a curator added
        cannot be deleted through a reporter which reports capabilities.
        A class without a column of its own raises like in
        :meth:`add_metadata_relation` (#1261).
        """
        described_field, record_field = MetadataRelation.relation_columns(
            related_object, self)
        if described_field is None:
            raise ValueError(
                "remove_metadata_relation must be cited the described "
                "element whose coupling is taken back.")
        kwargs = {described_field: related_object, record_field: self}
        MetadataRelation.objects.select_for_update().filter(
            is_internal=internal,
            origin=origin,
            **kwargs
        ).delete()

    def add_record_relation(self, other_record, origin=None, is_internal=False):
        """Assert the coupling of this record to another metadata record (#985).

        The record to record pair of D5's "service metadata to dataset
        metadata" kind: one row, filled in the SERVICE column with the service
        metadata record and in the DATASET column with the dataset metadata
        record, no matter which of the two declares it - which is how "each
        declared directional relationship is stored once" holds when both
        screens can link the same pair. Idempotent and locked like
        :meth:`add_metadata_relation`; two records of the SAME kind have no
        combination in the table and raise instead of writing a half row.

        The declaration direction lives in the request, not in the row: the
        row answers the pair, the api answers the created row to the declaring
        side either way.
        """
        records = {self.__class__.__name__: self,
                   other_record.__class__.__name__: other_record}
        columns = [MetadataRelation.RECORD_FIELDS.get(name) for name in records]
        if None in columns or len(set(columns)) != 2:
            raise ValueError(
                "add_record_relation couples a service metadata record with a "
                "dataset metadata record; any other combination has no place "
                "in MetadataRelation.")

        kwargs = {
            MetadataRelation.RECORD_FIELDS[name]: records[name]
            for name in records
        }
        kwargs["origin"] = origin if origin else MetadataOriginEnum.EDITOR.value
        kwargs["is_internal"] = is_internal

        with atomic():
            relation, _ = MetadataRelation.objects.select_for_update().get_or_create(
                **kwargs
            )
        return relation

    def remove_record_relation(self, other_record, internal, origin):
        """Take back the coupling of this record to another metadata record.

        Keyed on the pair plus `internal` and `origin` exactly like
        :meth:`remove_metadata_relation` keys on element plus flags: a
        curator's declaration is taken back through these flags only, never
        beside them (#985).
        """
        columns = {MetadataRelation.RECORD_FIELDS.get(cls.__name__)
                   for cls in (self.__class__, other_record.__class__)}
        if None in columns or len(columns) != 2:
            raise ValueError(
                "remove_record_relation takes back the coupling of a service "
                "metadata record with a dataset metadata record.")
        kwargs = {
            MetadataRelation.RECORD_FIELDS[cls.__name__]: cls_instance
            for cls, cls_instance in
            ((record.__class__, record) for record in (self, other_record))
        }
        MetadataRelation.objects.select_for_update().filter(
            is_internal=internal,
            origin=origin,
            **kwargs
        ).delete()

    def save(self, *args, mark_customized: bool = True, **kwargs):
        """An editor-style update of a record also bumps `date_stamp` (#1241).

        The harvest overwrite gate of `get_or_create_metadatarecord` replaces a
        stored record whenever the parsed document carries a newer date stamp.
        An edit which marked the record customized but left the stamp at the
        catalogue's value would tell the next re-harvest that an older document
        is still the newer answer - the curated fields would be lost on the
        re-read despite the flag. The bump is what "the harvest overwrite gate
        (`is_customized`/`date_stamp`) is untouched" (§5 of the metadata-editor
        document, decision of the #1238 review) means for a write through the
        api: the same side effect an ORM save of a record has in the editor's
        own terms - `is_customized` set by :meth:`AbstractMetadata.save`, the
        stamp carried past every document which could still be offered.

        A write of the harvesting process keeps both the flag and the stamp the
        parsed document carried: `mark_customized=False` skips the bump for the
        same reason it skips the flag (#858). The override lives on
        `MetadataRecord`, not on `AbstractMetadata`: the date stamp of a
        layer, feature type or service is a mapped field of one parsed document
        and no row with a harvest overwrite gate of its own - the gate and its
        protection are answered by the record, which is where the bump belongs.
        """
        if not self._state.adding and mark_customized:
            self.date_stamp = now()

        return super().save(*args, mark_customized=mark_customized, **kwargs)


class DatasetMetadataRecord(MetadataRecord):
    """ Concrete model class for dataset metadata records, which are parsed from iso metadata xml.

    """
    keywords = models.ManyToManyField(
        to=Keyword,
        through="registry.DatasetMetadataRecordKeywordsLink",
        blank=True,
        related_name=RELATED_METADATA,
        related_query_name=RELATED_METADATA,
        verbose_name=_("keywords"),
        help_text=KEYWORDS_HELP_TEXT)

    self_pointing_layers = models.ManyToManyField(to=FK_TARGET_LAYER,
                                                  through=MetadataRelation,
                                                  editable=False,
                                                  related_name=RELATED_METADATA_RECORDS,
                                                  related_query_name=RELATED_METADATA_RECORD,
                                                  blank=True,
                                                  verbose_name=_("layers"),
                                                  help_text=_("all layers which are linking to this dataset metadata in"
                                                              " there capabilities."))
    self_pointing_feature_types = models.ManyToManyField(to=FK_TARGET_FEATURE_TYPE,
                                                         through=MetadataRelation,
                                                         editable=False,
                                                         related_name=RELATED_METADATA_RECORDS,
                                                         related_query_name=RELATED_METADATA_RECORD,
                                                         blank=True,
                                                         verbose_name=_(
                                                             "feature types"),
                                                         help_text=_("all feature types which are linking to this "
                                                                     "dataset metadata in there capabilities."))
    dataset_contact = models.ForeignKey(to=MetadataContact,
                                        on_delete=models.RESTRICT,
                                        related_name="%(class)s_dataset_contact",
                                        related_query_name="%(class)s_dataset_contact",
                                        verbose_name=_("contact"),
                                        help_text=_("this is the contact which provides this dataset."))
    format = models.PositiveSmallIntegerField(null=True,
                                              blank=True,
                                              choices=DatasetFormatEnum.choices,
                                              verbose_name=_("format"),
                                              help_text=_("The format in which the described dataset is stored."))
    update_frequency_code = models.PositiveSmallIntegerField(choices=UpdateFrequencyChoices.choices,
                                                             null=True,
                                                             blank=True)
    inspire_top_consistence = models.BooleanField(default=False,
                                                  help_text=_("Flag to signal if the described data has a topologically"
                                                              " consistence."))
    preview_image = models.ImageField(null=True,
                                      blank=True)

    lineage_statement = models.TextField(blank=True,
                                         default="")
    categories = models.ManyToManyField(to=IsoCategory,
                                        blank=True,
                                        related_name=RELATED_METADATA,
                                        related_query_name=RELATED_METADATA,
                                        verbose_name=_("categories"),
                                        help_text=_("the topic categories of the dataset"))

    change_log = HistoricalRecords(
        related_name="change_logs",
        excluded_fields=("keywords_list", "search_vector",),
        bases=[AdditionalTimeFieldsHistoricalModel, DeltaSizeHistoricalModel,
               RetentionEligibleHistoricalModel],
    )

    objects = DatasetMetadataRecordManager()
    #: The DCAT selection of the records (#1897), see
    #: :class:`registry.querys.dcat.DcatRecordQuerySet`. The default manager
    #: stays untouched: a DCAT serialisation reaches the policy through this.
    dcat_records = DcatRecordManager()
    change_stats = DefaultHistoryManager()

    class Meta:
        verbose_name = _("dataset metadata")
        verbose_name_plural = _("dataset metadata")
        constraints = [
        ] + MetadataRecord.Meta.constraints
        indexes = [
            models.Index(fields=["code", "code_space"]),
            # a record is found by its vector through a tsquery, which is a containment
            # over the vector and not a comparison of its text: only a GIN index answers it
            GinIndex(fields=["search_vector"]),
        ] + AbstractMetadata.Meta.indexes


RELATED_SERVICE_METADATA = "%(app_label)s_%(class)s_service_metadata"


class ServiceMetadataRecord(MetadataRecord):
    """ Concrete model class for service metadata records, which are parsed from iso metadata xml.

    """

    keywords = models.ManyToManyField(
        to=Keyword,
        through="registry.ServiceMetadataRecordKeywordsLink",
        blank=True,
        related_name=RELATED_METADATA,
        related_query_name=RELATED_METADATA,
        verbose_name=_("keywords"),
        help_text=KEYWORDS_HELP_TEXT)

    self_pointing_wms = models.ManyToManyField(to=FK_TARGET_WMS,
                                               through=MetadataRelation,
                                               editable=False,
                                               related_name=RELATED_SERVICE_METADATA,
                                               related_query_name=RELATED_SERVICE_METADATA,
                                               blank=True,
                                               verbose_name=_("web map services"),
                                               help_text=_("all wms which are linking to this service metadata in there capabilities."))
    self_pointing_wfs = models.ManyToManyField(to=FK_TARGET_WFS,
                                               through=MetadataRelation,
                                               editable=False,
                                               related_name=RELATED_SERVICE_METADATA,
                                               related_query_name=RELATED_SERVICE_METADATA,
                                               blank=True,
                                               verbose_name=_("web feature services"),
                                               help_text=_("all wfs which are linking to this service metadata in there capabilities."))
    self_pointing_csw = models.ManyToManyField(to=FK_TARGET_CSW,
                                               through=MetadataRelation,
                                               editable=False,
                                               related_name=RELATED_SERVICE_METADATA,
                                               related_query_name=RELATED_SERVICE_METADATA,
                                               blank=True,
                                               verbose_name=_("catalogue services"),
                                               help_text=_("all csw which are linking to this service metadata in there capabilities."))

    objects = ServiceMetadataRecordManager()
    change_log = HistoricalRecords(
        related_name="change_logs",
        excluded_fields=("keywords_list", "search_vector",),
        bases=[AdditionalTimeFieldsHistoricalModel, DeltaSizeHistoricalModel,
               RetentionEligibleHistoricalModel],
    )
    change_stats = DefaultHistoryManager()

    class Meta:
        indexes = [
            # see DatasetMetadataRecord.Meta.indexes
            GinIndex(fields=["search_vector"]),
        ] + AbstractMetadata.Meta.indexes
        constraints = [

        ] + MetadataRecord.Meta.constraints


class ApplicationMetadataRecord(MetadataRecord):
    """ Concrete model class for application metadata records, which are parsed from iso metadata xml.

    An application record (gmd:hierarchyLevel = application) carries its identification
    as gmd:MD_DataIdentification in every catalogue sampled for #825 -- application
    records are shaped like dataset records, not like service records. This model
    therefore mirrors the dataset record: the party which provides the application,
    its topic categories and its maintenance frequency are read from the same elements.
    Fields which no sampled application record filled at all (fees, use limitation,
    licence, lineage) are not mirrored: the mapping config declares no input for them
    and nothing writes onto them until a catalogue actually publishes them.
    """

    keywords = models.ManyToManyField(
        to=Keyword,
        through="registry.ApplicationMetadataRecordKeywordsLink",
        blank=True,
        related_name=RELATED_METADATA,
        related_query_name=RELATED_METADATA,
        verbose_name=_("keywords"),
        help_text=KEYWORDS_HELP_TEXT)

    application_contact = models.ForeignKey(to=MetadataContact,
                                            on_delete=models.RESTRICT,
                                            related_name="%(class)s_application_contact",
                                            related_query_name="%(class)s_application_contact",
                                            verbose_name=_("contact"),
                                            help_text=_("this is the contact which provides this application."))
    update_frequency_code = models.PositiveSmallIntegerField(choices=UpdateFrequencyChoices.choices,
                                                             null=True,
                                                             blank=True)
    categories = models.ManyToManyField(to=IsoCategory,
                                        blank=True,
                                        related_name=RELATED_METADATA,
                                        related_query_name=RELATED_METADATA,
                                        verbose_name=_("categories"),
                                        help_text=_("the topic categories of the application"))

    change_log = HistoricalRecords(
        related_name="change_logs",
        excluded_fields=("keywords_list", "search_vector",),
        bases=[AdditionalTimeFieldsHistoricalModel, DeltaSizeHistoricalModel,
               RetentionEligibleHistoricalModel],
    )

    objects = ApplicationMetadataRecordManager()
    change_stats = DefaultHistoryManager()

    class Meta:
        verbose_name = _("application metadata")
        verbose_name_plural = _("application metadata")
        constraints = [
        ] + MetadataRecord.Meta.constraints
        indexes = [
            # see DatasetMetadataRecord.Meta.indexes
            models.Index(fields=["code", "code_space"]),
            GinIndex(fields=["search_vector"]),
        ] + AbstractMetadata.Meta.indexes


class DatasetMetadataRecordKeywordsLink(models.Model):
    """The explicit through model of ``DatasetMetadataRecord.keywords``.

    Keep the table, columns and pair uniqueness of the original automatic M2M
    relation. This model owns its schema and the trigger in ``registry.triggers``.
    """

    # Registry defaults to BigAutoField; keep the existing AutoField columns.
    id = models.AutoField(primary_key=True)
    datasetmetadatarecord = models.ForeignKey(
        to=DatasetMetadataRecord,
        on_delete=models.CASCADE,
        related_name="+")
    keyword = models.ForeignKey(
        to=Keyword,
        on_delete=models.CASCADE,
        related_name="+")

    class Meta:
        # Preserve the old automatic M2M table until migrations are reset for
        # the first release. Then remove these db_table overrides to use
        # Django's default through-model table names.
        db_table = "registry_datasetmetadatarecord_keywords"
        constraints = [
            models.UniqueConstraint(
                fields=("datasetmetadatarecord", "keyword"),
                name="unique_keyword_per_dataset_metadata_record"),
        ]


class ServiceMetadataRecordKeywordsLink(models.Model):
    """The keywords relation of the service records, see the dataset one above."""

    id = models.AutoField(primary_key=True)
    servicemetadatarecord = models.ForeignKey(
        to=ServiceMetadataRecord,
        on_delete=models.CASCADE,
        related_name="+")
    keyword = models.ForeignKey(
        to=Keyword,
        on_delete=models.CASCADE,
        related_name="+")

    class Meta:
        # Remove at the first-release migration reset to use Django's default name.
        db_table = "registry_servicemetadatarecord_keywords"
        constraints = [
            models.UniqueConstraint(
                fields=("servicemetadatarecord", "keyword"),
                name="unique_keyword_per_service_metadata_record"),
        ]


class ApplicationMetadataRecordKeywordsLink(models.Model):
    """The keywords relation of the application records, see the dataset one above."""

    id = models.AutoField(primary_key=True)
    applicationmetadatarecord = models.ForeignKey(
        to=ApplicationMetadataRecord,
        on_delete=models.CASCADE,
        related_name="+")
    keyword = models.ForeignKey(
        to=Keyword,
        on_delete=models.CASCADE,
        related_name="+")

    class Meta:
        # Remove at the first-release migration reset to use Django's default name.
        db_table = "registry_applicationmetadatarecord_keywords"
        constraints = [
            models.UniqueConstraint(
                fields=("applicationmetadatarecord", "keyword"),
                name="unique_keyword_per_application_metadata_record"),
        ]
