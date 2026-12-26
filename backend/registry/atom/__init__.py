"""ATOM feed support (#1885 epic): the resolver of eligible download resources.

The resolver is the single authoritative answer to "which download resources
does this dataset publish for this user" for the ATOM feed, the metadata
detail and the map viewer. It reads, it never fetches: no HTTP request to a
linkage, no service registration, no persistent state of its own.
"""
from registry.atom.descriptors import (
    DatasetDownloadDescriptor,
    DownloadRepresentation,
    DownloadSource,
    Enumeration,
    ExtentProvenance,
    LicenceDescriptor,
    RightsDescriptor,
    ServiceIdentity,
)
from registry.atom.resolver import (
    DatasetDownloadResolver,
    classify_online_link,
    resolve_downloads,
)

__all__ = [
    "DatasetDownloadDescriptor",
    "DatasetDownloadResolver",
    "DownloadRepresentation",
    "DownloadSource",
    "Enumeration",
    "ExtentProvenance",
    "LicenceDescriptor",
    "RightsDescriptor",
    "ServiceIdentity",
    "classify_online_link",
    "resolve_downloads",
]
