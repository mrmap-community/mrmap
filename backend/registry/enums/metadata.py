from django.db.models.enums import TextChoices
from django.utils.translation import gettext_lazy as _
from extras.enums import SmartIntegerChoices


# FUTURE: use IntegerChoices instead
class CategoryOriginEnum(TextChoices):
    """ Defines sources for categories
    """
    ISO = "iso"
    INSPIRE = "inspire"

    @classmethod
    def all_values_as_list(cls):
        return [enum.value for enum in cls]

    @classmethod
    def all_names_as_list(cls):
        return [enum.name for enum in cls]


class MetadataOriginEnum(SmartIntegerChoices):
    # FUTURE: check if this is needed... is it calculable based on relation types (MetadataRelation Model)?
    """ Defines origins from where a resource could be coming from

    """
    CAPABILITIES = 1, _("Capabilities")
    UPLOAD = 2, _("Upload")
    FILE_SYSTEM_IMPORT = 3, _("File System Import")
    EDITOR = 4, _("Editor")
    CATALOGUE = 5, _("Catalogue")


class CollectionStepOutcome(TextChoices):
    """The verdict of collecting one reference of a service's capabilities.

    The task which fetches and maps one ``RemoteMetadata`` answer carries
    this outcome so a reader can tell "a record was created" from "the
    document was parsed, but no record could be identified in it" without
    inferring it from the presence of an id (#1261). #1263 stored that
    verdict per reference: the outcome of a registration reference is the
    state and the ``error_kind`` of its work row, and the task answers this
    outcome on top of it.

    Note: This is no choice of a model field and is only used to report the
    outcome of one collected step, thats why the labels are not translated.
    """
    RECORD_CREATED = "record_created", "Record created"
    NO_IDENTIFIABLE_RECORD = (
        "no_identifiable_record", "Parsed, but no identifiable record")


class ReferenceWorkStateEnum(SmartIntegerChoices):
    """The states of one registration reference work row (#1263).

    A row of ``TemporaryMdMetadataFile`` owned by a background process is a
    disposable work item, not a ledger: the successful import deletes it, so
    there is no ``SUCCEEDED`` state - the absence of the row is the success.
    A delivery moves PENDING (or, for an explicitly authorized retry,
    FAILED) to LEASED under a claim token; the decided failure keeps the row
    as LEASED's terminal twin FAILED, with the error recorded on it, until a
    retry claims it again or the owning process is purged.

    Harvesting rows never read these states: that flow keeps deciding by
    ``has_import_error`` and its own chord (#1237 semantics stay).
    """
    PENDING = 0, _("pending")
    LEASED = 1, _("leased")
    # named apart from the update job's "failed": the catalog translates the
    # bare word into that flow's sentence and one msgid cannot serve both
    FAILED = 2, _("reference failed")


class DocumentAcquisitionStateEnum(SmartIntegerChoices):
    """The states of one shared document acquisition row (#1410).

    A row of ``RegistrationDocumentAcquisition`` is a disposable acquisition
    work item beside the reference rows which share it: the delivery which
    fetched the document once and stored it moves PENDING (or, after a lease
    ran out, LEASED) to STORED; a fetch whose last attempt failed decides
    its failure on every referring reference and drains the row away - there
    is no ``FAILED`` and no ``SUCCEEDED`` state, the absence of the row is
    the proof that no reference still waits on its document. A STORED row
    whose last reference decided is drained by whoever notices it first.
    """
    PENDING = 0, _("pending")
    LEASED = 1, _("leased")
    STORED = 2, _("stored")


class ReferenceErrorKind(TextChoices):
    """Machine-readable kinds of a failed reference (#1263).

    The failure of one work row is stored as one of these kinds beside its
    error text, so #1259's summary and #1265's retry screen can tell a
    document which was never answered from one which carries no record
    without reading free text. No kind fabricates a record identifier: the
    kinds name what failed, never what was created.

    Note: This is no choice of a model field of a translated form - the kind
    is an interface between machines; the labels are not translated.
    """
    FETCH_TIMEOUT = "fetch_timeout", "Server did not answer"
    FETCH_UNREACHABLE = "fetch_unreachable", "Server not reachable"
    NO_CONTENT = "no_content", "Server answered without a document"
    NO_IDENTIFIABLE_RECORD = (
        "no_identifiable_record", "Document carries no identifiable record")
    UNSUPPORTED_KIND = (
        "unsupported_kind", "Document kind is not supported")
    IMPORT_FAILED = "import_failed", "Import of the document failed"


class MetadataRelationPublicationEnum(SmartIntegerChoices):
    """ Defines how a MetadataRelation contributes to the xml which MrMap publishes.

        The kind is never persisted. It is calculated from the provenance fields
        `origin` and `is_internal` of the relation, see
        :meth:`registry.models.metadata.MetadataRelation.publication_kind`.

        Note: This is no choice of a model field and is only used to report the
        coupling of a relation, thats why the labels are not translated.
    """
    # The relation only documents a link which was found in a imported document. The
    # link it self is stored in the related *RemoteMetadata model and is published
    # through it, the relation adds nothing to the published xml.
    IMPORTED_EVIDENCE = 1, "Imported evidence"
    # The relation was created by a user but is not intended for publication. MrMap
    # knows the coupling, but no client shall see it.
    LOCAL_ONLY = 2, "Local only"
    # The relation was created by a curator and shall be published. It is the only
    # kind which contributes a new node to the published xml.
    CURATED_PUBLICATION = 3, "Curated publication"


class DatasetFormatEnum(SmartIntegerChoices):
    DATABASE = 1, _("Database")
    ESRI_SHAPE = 2, _("Esri shape")
    CSV = 3, _("CSV")
    GML = 4, _("GML")
    GEOTIFF = 5, _("GeoTIFF")


class ReferenceSystemPrefixChoices(TextChoices):
    EPSG = "EPSG"


class TimeExtentKind(SmartIntegerChoices):
    SINGLE_VALUE = 1, _("Single Value")
    INTERVAL = 2, _("Interval")
    ROLLING = 3, _("Rolling")


class AdvertisedLinkKindEnum(SmartIntegerChoices):
    """ What an access link of a harvested document offers.

        Derived, never persisted: #670 decides the kind from the values the
        document itself carries for a `gmd:onLine` link (protocol, URL, name,
        description, function), see
        :meth:`registry.mappers.access.extract_access_links`. The document's own
        values travel beside the kind untouched, so a reader can always check
        the classification against what was advertised.

        The value ranges group by service, like `SecureableWMSOperationEnum` and
        `SecureableWFSOperationEnum` do for the securable operations: the family
        of a kind is readable from its value. A kind of its own range is the one
        which names an OGC request without naming a service - a kind which
        guesses a service for a request the document left unqualified would
        hand the resolver of #983 an operation the record never advertised.

        Note: This is no choice of a model field and is only used to report what
        a document advertises, thats why the labels are not translated.
    """
    # an advertised link which names no recognizable OGC service
    LINK = 0, "Link"
    # CI_OnLineFunctionCode says download - or the link codes no function at
    # all and its name or description says download - and no operation names an
    # endpoint. See the download rule of `_classify`.
    DOWNLOAD = 1, "Download"
    WMS = 10, "WMS"
    WMS_GET_CAPABILITIES = 11, "WMS GetCapabilities"
    WMS_GET_MAP = 12, "WMS GetMap"
    WMS_GET_FEATURE_INFO = 13, "WMS GetFeatureInfo"
    WFS = 20, "WFS"
    WFS_GET_CAPABILITIES = 21, "WFS GetCapabilities"
    WFS_GET_FEATURE = 22, "WFS GetFeature"
    CSW = 30, "CSW"
    CSW_GET_RECORDS = 31, "CSW GetRecords"
    CSW_GET_CAPABILITIES = 32, "CSW GetCapabilities"
    # a capabilities request whose link names no service - the request is
    # OGC's, the service answering it stays unknown and is not guessed
    GET_CAPABILITIES = 40, "GetCapabilities"


class AccessExtractionFailureEnum(SmartIntegerChoices):
    """ Why nothing could be read out of a stored document (#670).

        A stored XML backup which can not be read is an answer, not a crash:
        the extraction reports one of these reasons instead of raising, so a
        consumer of #983 can tell "the document advertises nothing" from "the
        document could not be read" - the same separation #1263's
        `ReferenceErrorKind` draws for a registration reference.

        Note: This is no choice of a model field and is only used to report the
        verdict of one extraction, thats why the labels are not translated.
    """
    # the stored bytes are not well-formed XML
    INVALID_XML = 1, "Not well-formed XML"
    # readable XML which names no record: no MD_Metadata node, or no
    # hierarchyLevel for the mapper to select its config by
    NO_RECORD = 2, "No mappable record"
    # the document names a record kind MrMap has no mapping config for
    UNSUPPORTED_KIND = 3, "Record kind is not mapped"
