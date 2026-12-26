"""The plain descriptors the download resolver answers (#1887).

Frozen dataclasses only: no model access, no database, no behaviour. They
are the contract the ATOM feed, the metadata detail and the map viewer
consume, so the fields keep the identities apart which the legacy feed
collapsed: the dataset identity (``dataset_uuid``, ``code``/``code_space``,
``file_identifier``) is never mixed with the service identity
(:class:`ServiceIdentity`) or with the source identity of a link.

Every field is a plain value (str, dict, tuple) so a consumer can serialize
a descriptor without importing Django; None means "the record does not
declare it", never a placeholder.
"""
from dataclasses import dataclass
from django.db.models import TextChoices


class ExtentProvenance(TextChoices):
    """Where the extent of a descriptor comes from (the open question 4 of
    the inventory: the three extents are kept apart, never merged).

    ``EXTERNAL_GEOMETRY``
        the geometry a curator assigned to the record
        (:attr:`DatasetMetadataRecord.bounding_geometry`),
    ``ISO_BBOX``
        the bounding box the stored ISO document carries, read through the
        mapper at resolve time,
    ``NONE``
        neither exists; a consumer must not invent an extent.
    """

    EXTERNAL_GEOMETRY = "external_geometry", "external geometry"
    ISO_BBOX = "iso_bbox", "ISO bounding box"
    NONE = "none", "no extent"


class Enumeration(TextChoices):
    """How the parts of a source are reached.

    ``DIRECT``
        one request to ``url`` answers the representation,
    ``DEFERRED``
        the url is an operation endpoint whose parts (tiles of a WMS
        GetMap) are enumerated by the consumer at render time; the resolver
        never fetches them.
    """

    DIRECT = "direct", "direct"
    DEFERRED = "deferred", "deferred"


@dataclass(frozen=True)
class DownloadRepresentation:
    """One way to get one source: the link as the document states it.

    ``format``, ``crs`` and ``language`` are derived from the link itself
    (url and protocol/profile tokens), never guessed from the record.
    """

    url: str
    function: str | None = None
    name: str | None = None
    description: str | None = None
    protocol: str | None = None
    application_profile: str | None = None
    format: str | None = None
    crs: str | None = None
    language: str | None = None
    enumeration: str = Enumeration.DIRECT


@dataclass(frozen=True)
class DownloadSource:
    """One downloadable source, identified by its normalized url.

    ``source_id`` is the per-source handle a consumer keys on: it is derived
    from the record and the source identity, so it survives any resolution in
    which the source is answered again - including one where the document
    gained, lost or reordered another link - and one id never names two
    sources. Links whose urls differ stay distinct sources even when every
    other field agrees - the legacy collapse of layer 61681 and 61689 must not
    be repeatable.
    """

    source_id: str
    url: str
    origin: str
    enumeration: str
    representations: tuple[DownloadRepresentation, ...]


@dataclass(frozen=True)
class LicenceDescriptor:
    """The licence row of the record, as stored (no placeholders)."""

    name: str
    identifier: str | None = None
    symbol_url: str | None = None
    description_url: str | None = None
    is_open_data: bool = False


@dataclass(frozen=True)
class RightsDescriptor:
    """What the record declares about use; None fields stay None.

    The resolver only answers a descriptor when at least one of these is
    declared - publishing a download without any rights statement is not
    consented, whatever the capabilities of a linked layer say.
    """

    licence: LicenceDescriptor | None = None
    access_constraints: str | None = None
    use_limitation: str | None = None


@dataclass(frozen=True)
class ServiceIdentity:
    """The map-server context a dataset is delivered in, kept separate
    from the dataset and the source identities.

    Only relations which pass the coupling policy of
    :class:`registry.querys.metadata.MetadataRelationQuerySet` contribute
    one, so a curator-published layer reference is reported, an imported
    hint is not.
    """

    service_uuid: str
    service_type: str
    version: str
    service_title: str | None = None
    element_identifier: str | None = None


@dataclass(frozen=True)
class DatasetDownloadDescriptor:
    """The complete answer for one dataset.

    ``sources`` is empty only when the document declares no eligible
    download link; a record without rights or without the user's read
    access is not answered at all by the resolver.
    """

    dataset_uuid: str
    code: str | None = None
    code_space: str | None = None
    file_identifier: str | None = None
    title: str | None = None
    origin_url: str | None = None
    extent: dict | None = None
    extent_provenance: str = ExtentProvenance.NONE
    rights: RightsDescriptor = RightsDescriptor()
    sources: tuple[DownloadSource, ...] = ()
    service_identities: tuple[ServiceIdentity, ...] = ()
