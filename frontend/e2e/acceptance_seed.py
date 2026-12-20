# Deterministic seed for the #1034 browser acceptance stack, hardened for
# #1694 ("disposable full-stack fixtures with real workers and deterministic
# OGC").
#
# Runs against the development database of the DISPOSABLE acceptance stack,
# from the repository root, e.g.:
#
#   docker compose -p "$MRMAP_AGENT_PROJECT" exec -T \
#     -e E2E_DISPOSABLE_STACK=yes -e E2E_TEST_REVISION="$(git rev-parse HEAD)" \
#     backend python manage.py shell -c "$(cat frontend/e2e/acceptance_seed.py)"
#
# It loads the repository's own behave fixtures (the same deterministic rows
# the Gherkin suite pins by PK), creates the dedicated login user plus the
# twenty synthetic identities of #1881, repoints every OGC endpoint the jobs
# under test contact at services INSIDE the stack (mapserver for WMS, the
# backend's own /csw for CSW) — including the stored capabilities documents
# every client composes its requests from — and gives the dataset records the
# three geometry shapes of #947: valid, EMPTY, absent.
#
# Seeding is destructive (flush) and therefore guarded by an explicit
# disposable-stack confirmation: it must never run against an existing
# deployment. It is rerunnable: every step below is a flush-and-reload or an
# update_or_create keyed by a stable identifier, so a second run leaves the
# same rows as the first.

import os
import uuid

from django.apps import apps
from django.core.management import call_command
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.gis.geos import MultiPolygon, Polygon

# 0) the destructive guard (#1881): this seed flushes a database. That is only
#    legitimate against the disposable acceptance stack, so the operator has
#    to name the stack disposable; nothing here guesses it from DEBUG or a
#    hostname, both of which an existing deployment can also present.
if os.environ.get("E2E_DISPOSABLE_STACK") != "yes":
    raise RuntimeError(
        "refusing to flush: this seed is destructive and belongs to the disposable "
        "acceptance stack only. Confirm the stack (and re-read frontend/e2e/README.md "
        "'The fixtures') by setting E2E_DISPOSABLE_STACK=yes, and NEVER run it against "
        "an existing deployment.")

# The revision under test travels from the runner into the seeded database and
# back out through the SEED-OK line and the artifact report
# (support/environment.ts); an unstamped run is reported as "unknown", never
# as a guessed SHA.
REVISION = (os.environ.get("E2E_TEST_REVISION") or "").strip() or "unknown"

# 1) the acceptance database is disposable: flush makes the seed rerunnable.
# `interactive` is the dest of --noinput, so it is the only spelling that
# actually skips the "Type 'yes' to continue" prompt. `no_input=True` is not
# a valid option for flush and raises an error. This seed runs in the already
# started backend container, so it can safely run without an interactive TTY.
call_command("flush", interactive=False, verbosity=0)

# 2) the repo's own deterministic fixtures: users, the WMS service with its
#    layer tree, the CSW service the dataset relations point at, and two
#    dataset metadata records (PKs pinned by the behave suite as well).
#    `test_background` and `test_harvesting_states` seed the two screens whose
#    lists were EMPTY in the first acceptance run: the `background processes`
#    and `harvesting list` examples of record-lists.feature passed while their
#    datagrid held no row at all, because the old row locator accepted a card
#    (#1689 review, finding 1). A screen the Gherkin layer asserts rows on has
#    to have rows, otherwise the assertion cannot fail.
#    `test_monitoring` is #1694: the WMS monitoring setting, its GetCapabilities
#    and GetMap probes and the periodic task which drives them, so the
#    monitoring lifecycle of AC 2 runs on the real stack instead of being
#    described around it.
for fixture in ("test_users", "test_keywords", "test_crs", "test_csw", "test_wms",
                "test_datasetmetadata", "test_background", "test_harvesting_states",
                "test_monitoring"):
    print("LOADING", fixture)
    call_command("loaddata", fixture, verbosity=0)

# 2b) put the integer primary-key sequences back in sync with the loaded rows.
# `flush` restarts every sequence at 1, but the fixtures pin integer PKs — the
# django_celery_beat CrontabSchedule and PeriodicTask PK 1 which make the
# reloaded `test_monitoring` pair self-contained, the notify BackgroundProcess
# rows PK 1-4, the guardian rows — and a loaddata with explicit PKs leaves the
# sequences untouched behind. Without this reset the next pk-less INSERT, and
# the first one is the BackgroundProcess every live job creates through
# `MonitoringRun.build_process` next to those fixture rows, collides on a
# duplicate key. Django's own `sequence_reset_sql` (the sqlsequencereset
# machinery, same as TransactionTestCase.reset_sequences) sets each sequence to
# `max(pk)` of the rows actually present with `is_called`, so the next value is
# one past the highest loaded row and the reload of `test_monitoring` and every
# later INSERT of a triggered job stay durable.
from django.core.management.color import no_style
from django.db import connection

with connection.cursor() as cursor:
    for statement in connection.ops.sequence_reset_sql(
            no_style(), apps.get_models(include_auto_created=True)):
        cursor.execute(statement)

# 3) dedicated login user for the acceptance run (this stack only, not a real
#    credential): superuser sees every record through the audited break-glass
#    of decision Q6=A
User = get_user_model()
if not User.objects.filter(username="acceptance").exists():
    User.objects.create_superuser(username="acceptance", email="acceptance@example.invalid",
                                  password="Acceptance-e2e")

# 4) the twenty synthetic identities of #1881 ("shared production-like
#    workload fixtures"): stable PKs derived from one fixed namespace, so two
#    runs of the seed — or the opt-in larger corpus of #1881 building on them —
#    address the SAME users, and no fixture depends on a personal credential.
#    The passwords are unusable on purpose: these rows exist to give lists,
#    owners and group memberships real content, not to log in. Logins stay the
#    single `acceptance` user of step 3.
IDENTITY_NS = uuid.UUID("7c9e6679-7425-40de-944b-e07fc1f90ae7")
ACCEPTANCE_GROUPS = ("acceptance_readers", "acceptance_writers", "acceptance_admins")
for group_name in ACCEPTANCE_GROUPS:
    Group.objects.get_or_create(name=group_name)
for i in range(1, 21):
    name = f"e2e-identity-{i:02d}"
    user = User.objects.filter(username=name).first()
    if user is None:
        user = User(username=name, pk=uuid.uuid5(IDENTITY_NS, name),
                    email=f"{name}@example.invalid")
        user.set_unusable_password()
        user.save()
    # role membership is round-robin over the three deterministic groups: every
    # identity has exactly one, every group is populated, and the distribution
    # is a function of the index — nothing to randomize, nothing to drift.
    user.groups.set([Group.objects.get(name=ACCEPTANCE_GROUPS[i % len(ACCEPTANCE_GROUPS)])])

# 5) make WMS1 reachable inside the stack so the viewer and the GetMap probe of
#    the monitoring fixture get real answers from the compose mapserver. The
#    probe asks for `LAYERS=node1` (the layer identifier, see
#    GetMapProbe.build_request), which docker/mapserver/mapfiles/wfs_test_data.map
#    renders from the same shapefile as the WFS Countries layer.
from registry.models.service import (WebMapService, Layer, CatalogueService,
                                     OgcService,
                                     WebMapServiceOperationUrl,
                                     CatalogueServiceOperationUrl)
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
WMS_URL = "http://mrmap-mapserver/cgi-bin/mapserv?map=/etc/mapserver/mapfiles/wfs_test_data.map"
WebMapService.objects.filter(pk="cd16cc1f-3abb-4625-bb96-fbe80dbe23e3").update(service_url=WMS_URL)
# the fixture keeps the deeper layers of the tree inactive; the acceptance
# screens list the whole tree and the viewer draws all of them
Layer.objects.filter(service__pk="cd16cc1f-3abb-4625-bb96-fbe80dbe23e3").update(is_active=True)
# the fixture's GetMap probe leaves the request FKs null and build_request puts
# str(reference_system) into CRS= — str(None) would be a broken request. The
# loaded fixtures' ReferenceSystem pk 1 is EPSG:4326, which the probe mapfile
# projects. FORMAT needs nothing: build_request falls back to image/png, the
# only type that mapfile renders.
GetMapProbe = apps.get_model("registry", "GetMapProbe")
GetCapabilitiesProbe = apps.get_model("registry", "GetCapabilitiesProbe")
# The fixture stores the two search string fields as JSON lists, but they are
# plain CharFields whose checks iterate `.split(',')`
# (`Probe.check_does_contain` and `.check_does_not_contain`,
# registry/models/monitoring.py). A list only survives as its `str()` repr, so
# the probe would search for the literal "['title>', 'abstract>']" and no run
# could ever be successful. The behave suite never executes a probe, which is
# why this stayed a latent fixture error; the acceptance stack DOES execute
# them, so the rows get real comma separated search strings here -- chosen from
# what the compose mapserver actually answers for wfs_test_data.map: its WEB
# METADATA has an ows_title, every WMS capabilities document has a <Service>,
# and a healthy answer contains no exception report.
DOES_NOT_CONTAIN = "ServiceExceptionReport>,ServiceException>"
cap_probe = GetCapabilitiesProbe.objects.get(pk=1)
cap_probe.check_response_does_contain = "Title>,Service>"
cap_probe.check_response_does_not_contain = DOES_NOT_CONTAIN
cap_probe.save()
probe = GetMapProbe.objects.get(pk=1)
probe.reference_system_id = 1
probe.check_response_does_not_contain = DOES_NOT_CONTAIN
# Saving the probes only completes the fixture's request parameters and check
# strings: the background process and its dispatch belong to MonitoringRun.save,
# which runs when a run is created (registry/models/monitoring.py), not to
# Probe.save.
probe.save()

# 6) deterministic OGC (#1694 AC 2 and AC 4). Two things decide whether a job of
#    AC 2 runs inside this stack or against somebody else's server:
#
#    * the STORED capabilities document. Every request builder composes its URLs
#      from it (OgcClient.get_operation_url_by_name_and_method), so without one
#      `service.client` raises CapabilitiesBackupMissing and the job dies before
#      it sends anything, while a document taken from a live endpoint would send
#      every job back out to that endpoint.
#    * the GetCapabilities operation URL row. `Service.get_capabilities_url`
#      reads it and no fixture carries it, so an update job would build its
#      comparison request from None.
#
#    So each live OGC service gets both, and every URL in them names a service
#    of this stack: the compose mapserver for WMS, the backend's own /csw for
#    catalogues. The documents are the repository's own XML -- the identical
#    files tests/django/registry/tasks/tests_harvesting.py and
#    test_csw_harvest_roundtrip.py prove the harvester parses -- with every
#    operation href rewritten to that one stack-local base. Any operation,
#    GetRecord as much as GetCapabilities or GetMap, therefore lands on a service
#    this stack provides and which answers, instead of dialing somebody else's
#    server. No acceptance job dials a live CSW or WMS endpoint, no map tile or
#    map service of anyone else, and no fixture carries a personal credential.
#
#    The URL columns are repointed to agree with the documents, because the
#    screens list them and #1036's CSW client composes from them. Historical
#    rows keep what was registered: django-simple-history has to show the
#    original, exactly like tests/django/test_csw_harvest_roundtrip.py leaves it.
LOCAL_CSW_URL = "http://backend:8001/csw"
CAPABILITIES_DOCS = {
    "wms": ("tests/django/test_data/capabilities/wms/1.3.0.xml", WMS_URL),
    "csw": ("tests/django/test_data/capabilities/csw/2.0.2.xml", LOCAL_CSW_URL),
}
# the same two anchors tests/behave/environment.py resolves a fixture-named
# document path with
from MrMap.settings import BASE_DIR
from registry.settings import MRMAP_CSW_PK


def _attach_document(instance, filename, content):
    """Store content as the instance's xml_backup_file.

    A fixture can name a file but cannot ship its content, which is why the
    behave environment attaches the bytes after loaddata (#912 shows what a
    missing document does to the /csw response) and so does this seed. The
    previous file is deleted first: the media storage outlives a flush, and
    Django would suffix a second write to the same MEDIA_ROOT path
    (``xml_documents/<pk>/<filename>``) instead of replacing it.
    """
    from django.core.files.uploadedfile import SimpleUploadedFile

    if instance.xml_backup_file:
        instance.xml_backup_file.delete(save=False)
    instance.xml_backup_file = SimpleUploadedFile(filename, content)
    instance.save()


def _attach_capabilities_backup(service, relative_document_path, local_url):
    """Attach a stack-local rewritten capabilities document to a service."""
    from lxml import etree

    with open(f"{BASE_DIR}/{relative_document_path}", mode="rb") as handle:
        document = etree.parse(handle)
    # ``xlink:href`` is an ATTRIBUTE (WMS spells it on an OnlineResource child,
    # OWS protocols on the Get/Post element itself), so the rewrite walks the
    # attributes of every element. Comment and ProcessingInstruction nodes
    # answer ``.tag`` with a callable, hence the isinstance guard.
    for node in document.iter():
        if not isinstance(node.tag, str):
            continue
        for name in node.attrib:
            if isinstance(name, str) and name.endswith("}href"):
                node.set(name, local_url)
    _attach_document(
        service,
        "capabilities.xml",
        etree.tostring(document, xml_declaration=True, encoding="UTF-8"))


# The stack's own /csw record: csw/views.py answers GetCapabilities and
# GetRecords from exactly this row, and the flush above removed it -- every
# deployment gets it from the data migration, so the seed calls that
# migration's function instead of repeating its values. It is get_or_create
# throughout, which makes a rerun a no-op.
from importlib import import_module
import_module("registry.migrations.0002_data").load_initial_data(apps, None)

# the blanket update is deterministic: the database was flushed above, so every
# live row is fixture data. MRMAP_CSW_PK is excluded for the same reason
# tests/django/test_csw_harvest_roundtrip.py protects it: the endpoint answers
# from that row and has to keep its own registered URL.
CatalogueService.objects.exclude(pk=MRMAP_CSW_PK).update(origin_url=LOCAL_CSW_URL)
for catalogue in CatalogueService.objects.exclude(pk=MRMAP_CSW_PK):
    CatalogueServiceOperationUrl.objects.update_or_create(
        service=catalogue,
        method=HttpMethodEnum.GET.value,
        operation=OGCOperationEnum.GET_CAPABILITIES.value,
        defaults={"url": LOCAL_CSW_URL})
    _attach_capabilities_backup(catalogue, *CAPABILITIES_DOCS["csw"])
for wms in WebMapService.objects.all():
    WebMapServiceOperationUrl.objects.update_or_create(
        service=wms,
        method=HttpMethodEnum.GET.value,
        operation=OGCOperationEnum.GET_CAPABILITIES.value,
        defaults={"url": WMS_URL})
    _attach_capabilities_backup(wms, *CAPABILITIES_DOCS["wms"])

# A GetRecords on /csw answers from the STORED document of every matched
# metadata record: csw/views.py reads them to compose the response, and #912
# turned a missing one into a refused response which names the record. The
# dataset fixture names a file but cannot ship its content, so the two RBSN
# records get their bytes attached here -- the identical files
# tests/behave/environment.py attaches for these very PKs after loaddata.
# Doing this before step 7 also gives the copied "without geometry" record a
# readable document: it shares the valid row's file.
from registry.models.metadata import DatasetMetadataRecord
for pk, document in (
        ("d8b50d33-2ad7-4a41-bd0d-2d518ea10fd4",
         "tests/django/test_data/RBSN_RR.xml"),
        ("9e57ada9-d3bf-403f-bd6c-eb4d38f0ef8e",
         "tests/django/test_data/RBSN_RH.xml")):
    with open(f"{BASE_DIR}/{document}", mode="rb") as handle:
        _attach_document(DatasetMetadataRecord.objects.get(pk=pk),
                         "md_metadata.xml", handle.read())

# every OGC service of the stack can answer a client now, which is the whole
# point of the section: a job of AC 2 which found no document would die in
# `service.client` before sending a request. It is asserted instead of counted
# in the SEED-OK line, because a service without a document is not a degraded
# run but a broken fixture.
services_without_document = [
    str(service.pk) for service in OgcService.objects.all()
    if not service.xml_backup_file]
assert not services_without_document, (
    f"these seeded OGC services have no stored capabilities document, so their "
    f"jobs cannot run: {services_without_document}")

# 7) dataset geometries for #947: one valid, one EMPTY, one absent (a copy of
#    the valid row with its own identifiers - the unique together of
#    file_identifier/code/code_space forbids duplicating them). The copy is
#    keyed by the PK helpers/fixtures.ts pins it by, exactly like the two
#    fixture rows above, and removed by its record_name first, so a rerun
#    updates its own row instead of growing a second one. (Assigning no PK at
#    all, which this step used to do, let Django insert a fresh random UUID on
#    every seed while the spec kept asserting the old one — the determinism
#    half of #1694 AC 1.)
valid = MultiPolygon(Polygon.from_bbox((6.0, 47.0, 15.0, 55.0)), srid=4326)
DatasetMetadataRecord.objects.filter(pk="d8b50d33-2ad7-4a41-bd0d-2d518ea10fd4").update(
    bounding_geometry=valid)
empty = MultiPolygon(srid=4326)
DatasetMetadataRecord.objects.filter(pk="9e57ada9-d3bf-403f-bd6c-eb4d38f0ef8e").update(
    bounding_geometry=empty, title="Relative Feuchte an RBSN Stationen (empty geometry)")
DatasetMetadataRecord.objects.filter(record_name="e2e-dataset-without-geometry").delete()
row = DatasetMetadataRecord.objects.get(pk="d8b50d33-2ad7-4a41-bd0d-2d518ea10fd4")
row.pk = "ebdf480c-2c43-483b-bdba-258fd1b333f2"
row.title = "E2E Dataset Without Geometry"
row.record_name = "e2e-dataset-without-geometry"
row.file_identifier = "e2e-dataset-without-geometry-id"
row.code = "e2e-dataset-without-geometry"
row.bounding_geometry = None
row.save(force_insert=True)

print("SEED-OK",
      "revision:", REVISION,
      "users:", User.objects.count(),
      "groups:", Group.objects.count(),
      "wms:", WebMapService.objects.count(),
      "csw:", CatalogueService.objects.count(),
      # every service of this count passed the document assertion above
      "documents:", OgcService.objects.exclude(xml_backup_file="").count(),
      "datasets:", DatasetMetadataRecord.objects.count(),
      "background:", apps.get_model("notify", "BackgroundProcess").objects.count(),
      "harvesting:", apps.get_model("registry", "HarvestingJob").objects.count(),
      "monitoring:", apps.get_model("registry", "WebMapServiceMonitoringSetting").objects.count())
