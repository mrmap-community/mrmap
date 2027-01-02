from django.utils.translation import gettext_lazy as _
from os import environ

from registry.enums.service import OGCOperationEnum

MRMAP_CSW_PK = "650d436a-5837-4cc3-9cb5-6a0a5488ff09"

SECURE_ABLE_WMS_OPERATIONS = [OGCOperationEnum.GET_MAP,
                              OGCOperationEnum.GET_FEATURE_INFO]
SECURE_ABLE_WFS_OPERATIONS = [OGCOperationEnum.GET_FEATURE,
                              OGCOperationEnum.TRANSACTION]
SECURE_ABLE_OPERATIONS = SECURE_ABLE_WMS_OPERATIONS + SECURE_ABLE_WFS_OPERATIONS
SECURE_ABLE_OPERATIONS_LOWER = [operation.label.lower()
                                for operation in SECURE_ABLE_OPERATIONS]

# The step sizes a harvesting run may ask a catalogue with. A GetRecords request
# has to ask for at least one record, and the size a run works with is stored in
# a smallint of the job (see registry.models.harvest.HarvestingJob), so 32767 is
# the largest size a run can carry. A catalogue which names a size outside of
# this range cannot be harvested at all and is answered with a validation error.
MIN_STEP_SIZE = 1
MAX_STEP_SIZE = 32767


# How long one GetRecords request may take. The time scales with the requested page size, so a
# big page which is only slow is not mistaken for a refused one and shrunk away (#694). The
# per-record share is what the flat 60 s of the historical step size of 50 meant, the base covers
# connect and parse time, and the cap keeps a pathological size from occupying a worker forever.
HARVESTING_REQUEST_TIMEOUT_BASE_SECONDS = 10
HARVESTING_REQUEST_TIMEOUT_PER_RECORD_SECONDS = 1.2
HARVESTING_REQUEST_TIMEOUT_MAX_SECONDS = 900


# The bounds of the single flight which keeps concurrent deliveries of one
# GetRecords page from asking the catalogue twice (#1411). A delivery claims the
# page it downloads for as long as the request it makes may take plus GRACE, the
# time the storage of the answer costs beyond the request itself; a delivery
# which arrives while the page is claimed waits for the outcome of the request
# instead of making one of its own.
# WAIT_CAP bounds how long a worker may stand idle for a page it could fetch
# itself: a deployment which would rather pay the second request than park a
# worker caps the wait below the lease, and 0 never waits. Nothing is lost by
# capping it - a delivery which stops waiting fetches the page, and the storage
# of a page two workers brought in already settles under the lock of the job.
# POLL and POLL_MAX bound how often a waiting delivery looks at the claim: the
# wait is as long as a request and the look is a cache read, which is cheaper the
# less often it is taken.
HARVESTING_PAGE_LEASE_GRACE_SECONDS = 60
HARVESTING_PAGE_WAIT_CAP_SECONDS = None
HARVESTING_PAGE_POLL_SECONDS = 0.25
HARVESTING_PAGE_POLL_MAX_SECONDS = 2


# How long one request of a service registration may wait for its server: the
# capabilities document and every remote metadata document which that document
# references. The value is shared on purpose - both requests are asked of the
# same host within one registration, so a host which cannot answer a plain GET
# within this window is a host Mr. Map must not wait for. It has to be said
# explicitly because the request timeout is the first bound of these requests:
# the global task time limits of the deployment (#1454, the CELERY_TASK_*
# limits of MrMap/settings.py) only cut a task attempt seconds or minutes
# after a bounded request would already have returned, and they take the
# whole slot with them - a server which accepts the connection and then stays
# silent is ended here, politely and per request, and not by losing the work
# of the slot at the task limit (#1260).
REGISTRATION_REQUEST_TIMEOUT_SECONDS = 15


# The bounds of the registration reference work queue (#1263). A delivery of
# one reference holds its work row under a lease: long enough that a healthy
# fetch-and-import is never cut short (one request is itself bounded by
# REGISTRATION_REQUEST_TIMEOUT_SECONDS, the import is a local persist), short
# enough that a worker which dies with a claim is back in play within one
# recovery pass of the hourly sweep. The recovery batch bounds what one pass
# re-drives, so a long incident recovers progressively instead of flooding
# the ``download`` queue. The grace is how long an unreferenced file below a
# process prefix may survive: the window between writing a document to
# storage and committing the row which names it is bounded by one import, and
# the grace must comfortably exceed it - the sweep rather leaves a byte for
# the next pass than deletes a document a live attempt is reading.
REGISTRATION_REFERENCE_LEASE_SECONDS = 900
REGISTRATION_RECOVERY_BATCH_SIZE = 500
REGISTRATION_ORPHAN_FILE_GRACE_SECONDS = 120


# Defines monitoring constants
MONITORING_TIME = "23:59:00"
MONITORING_REQUEST_TIMEOUT = 30  # seconds

# Define some thresholds for monitoring health check
WARNING_RESPONSE_TIME = 300  # time in ms (milliseconds)
CRITICAL_RESPONSE_TIME = 600  # time in ms (milliseconds)
WARNING_RELIABILITY = 95  # percentage
CRITICAL_RELIABILITY = 90  # percentage

MONITORING_THRESHOLDS = {'WARNING_RESPONSE_TIME': WARNING_RESPONSE_TIME,
                         'CRITICAL_RESPONSE_TIME': CRITICAL_RESPONSE_TIME,
                         'WARNING_RELIABILITY': WARNING_RELIABILITY,
                         'CRITICAL_RELIABILITY': CRITICAL_RELIABILITY, }

# Some pre defined health messages
MONITORING_DEFAULT_UNKNOWN_MESSAGE = _(
    'The health state is unknown, cause no health checks runs for this resource.')

METADATA_URL_BLACKLIST = ["request=GetMetadata"]

# DCAT-AP.de publication (#1898)
#
# The public origin every resource IRI of the DCAT graph is derived from
# (docs/source/development/dcat-ap-de-mapping.rst). It falls back to the
# deployment's own EXTERNAL_BASE_URL, which already names the origin the
# platform is served under. Like it, the value may be given with or
# without a scheme; without one EXTERNAL_SCHEME completes it. A
# deployment which sets neither answers a clear configuration error from
# the graph builder -- stable identifiers are never invented.
MRMAP_DCAT_BASE_URL = (environ.get("MRMAP_DCAT_BASE_URL", "")
                       or environ.get("EXTERNAL_BASE_URL", ""))

# The scheme which completes a schemeless DCAT base URL: the deployment's
# own statement of its protocol, https as the last resort.
MRMAP_DCAT_DEFAULT_SCHEME = environ.get("EXTERNAL_SCHEME", "https") or "https"

# The identifier of the catalogue node itself; defaults to the host of
# the base URL, which is the stable name the deployment is served under.
MRMAP_DCAT_CATALOG_IDENTIFIER = environ.get("MRMAP_DCAT_CATALOG_IDENTIFIER",
                                            "")

# The name of the Organization which operates the catalogue and answers
# as dcterms:publisher of the dcat:Catalog. The registry holds no platform
# owner of its own, so the deployment names one; without it the catalogue
# is published with a missing-publisher diagnostic, never a guess.
MRMAP_DCAT_PUBLISHER_ORGANIZATION = environ.get(
    "MRMAP_DCAT_PUBLISHER_ORGANIZATION", "")

# Whether exportable datasets are published with their ``dcat:distribution``
# access points and the ``dcat:DataService`` nodes behind them (#1900). The
# access points derive from the live couplings of the coupling policy and
# name only security proxy routes of this deployment; turning the gate off
# returns the graph to the description-only answer of #1898.
MRMAP_DCAT_DISTRIBUTION_PUBLISHED = environ.get(
    "MRMAP_DCAT_DISTRIBUTION_PUBLISHED", "on").strip().lower() in (
    "on", "1", "true")

# Reserved gates for access points this base cannot derive yet: ATOM feed
# distributions need the published ATOM services of #1889 on the resolver of
# #1887 (migration #1893), OGC API Features distributions need a real
# authorized endpoint. Neither model exists here, so the gates default to
# off and the derivation of registry.dcat.distribution raises with one on --
# an access point is never emitted for a service the registry does not hold.
MRMAP_DCAT_ATOM_PUBLISHED = environ.get(
    "MRMAP_DCAT_ATOM_PUBLISHED", "").strip().lower() in ("on", "1", "true")
MRMAP_DCAT_OGC_API_FEATURES_PUBLISHED = environ.get(
    "MRMAP_DCAT_OGC_API_FEATURES_PUBLISHED", "").strip().lower() in (
    "on", "1", "true")

# The EU Vocabularies Named Authority Lists the code lists of the
# registry crosswalk to (GeoDCAT-AP 3.1.0); the codes of a record are
# appended to these URIs.
MRMAP_DCAT_LANGUAGE_AUTHORITY = "http://publications.europa.eu/resource/authority/language/"  # NOSONAR normative EU Vocabularies Named Authority List identifier of the linked data platform - not a network endpoint
MRMAP_DCAT_FREQUENCY_AUTHORITY = "http://publications.europa.eu/resource/authority/frequency/"  # NOSONAR normative EU Vocabularies Named Authority List identifier of the linked data platform - not a network endpoint
