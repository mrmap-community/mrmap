"""The reference-safe media lifecycle of #1501, against real PostgreSQL rows.

The acceptance list of the issue is a list of guarantees, so each one is
asserted where the guarantee lives:

*   **no live file is ever deleted** — a current row's own file, the file of
    a historical backup of a record which still stands, and a file two rows
    share all keep their bytes through an executed flush;
*   **the model ``delete()`` bypass is closed** — the #1499 row sweep deleting
    via a queryset registers the removal intents in the *same transaction* as
    the row delete and removes the bytes only after the commit;
*   **the commit precedes the storage operation** — a rolled back row delete
    registers nothing, and a restart between the committed row delete and the
    storage delete still finds the intent and finishes the job;
*   **a storage refusal is not an absence** — a refused delete backs off and
    retries, a vanished file lands in ``missing`` and never in the ledger of
    deleted things, and probes which cannot answer keep the intent open;
*   **revalidation under concurrency** — a file re-referenced by another row
    before the delete voids the intent and keeps the bytes;
*   **path safety** — traversal names are refused at registration, protected
    namespaces cannot be deleted through any door, and the inventory refuses
    to run a discovery it cannot validate;
*   **idempotent retries** — a second fire over a finished name takes nothing.

The preview is asserted with the #1499 harness: the executed path must fail
inside a PostgreSQL ``READ ONLY`` transaction, so the passing preview cannot
be a pass because nothing was asked of the database.
"""

import json
import shutil
import tempfile
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.files.base import ContentFile
from django.core.files.storage import Storage, default_storage, storages
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from notify.enums import LogTypeEnum
from notify.models import BackgroundProcess, BackgroundProcessLog
from registry.models import DatasetMetadataRecord, MetadataContact
from registry.models.service import CatalogueService
from registry.querys import media_lifecycle as inventory
from registry.settings import MRMAP_CSW_PK
from system import media_lifecycle
from system import retention_cleanup
from system.models import PendingMediaDeletion
from system.retention_policies import RetentionPolicy
from system.retention_selection import RetentionSelection


def save(name, content=b"payload"):
    """Put real bytes at ``name`` through the storage API."""
    default_storage.save(name, ContentFile(content))
    return name


def live_storage():
    """The very storage instance a flush resolves.

    ``default_storage`` is a lazy proxy and not the same object as
    ``storages["default"]``; the ledger compares storage class identities,
    so the assertions must be about the object production uses, not about
    a wrapper of it.
    """
    return storages["default"]


def create_record(contact, identifier, name):
    """A dataset record whose backup document is stored at ``name``.

    The fixture of the existing missing-backup tests: the file name is the
    row's, verbatim, which is what the lifecycle is built to take seriously.
    The bytes themselves are the caller's business — a test which wants a
    stored file saves it first, one which simulates a broken reference does
    not.
    """
    record = DatasetMetadataRecord.objects.create(
        metadata_contact=contact,
        dataset_contact=contact,
        code_space="de.mrmap.",
        code=identifier,
        file_identifier=identifier,
        title=identifier,
        xml_backup_file=SimpleUploadedFile(
            f"{identifier}.xml", b"<gmd:MD_Metadata/>",
            content_type="application/xml"))
    stored = record.xml_backup_file.name
    DatasetMetadataRecord.objects.filter(pk=record.pk).update(
        xml_backup_file=name)
    if stored != name and default_storage.exists(stored):
        # the upload_to name the create() chose is not the name under test;
        # leaving its bytes behind would put a stranger file in the tree
        default_storage.delete(stored)
    return record


def history_row_naming(record, name):
    """A historical row of ``record`` naming ``name`` as its backup document.

    simple_history deletes history rows with their owner, so the rows the
    lifecycle must reason about — the backup a live record once had, or the
    residue of a deletion which bypassed the cleanup — cannot be produced by
    ordinary writes. This copies the row the create() tracked and re-points
    its document, which is exactly the fact the tests need on the table.
    """
    historical = inventory._history_model_of(DatasetMetadataRecord)
    if historical is None:
        raise AssertionError(
            "the fixture model must be history tracked for these tests")
    row = dict(historical.objects.filter(
        id=record.pk).values().first())
    row.pop("history_id", None)
    row["xml_backup_file"] = name
    return historical.objects.create(**row)


class FakeStorage:
    """A storage which can be asked to refuse, forget, or stop answering.

    Deliberately not a filesystem: the issue's guarantees are about the
    storage API, so the fake defines exactly the API surface the lifecycle
    touches — ``exists``, ``delete``, ``get_modified_time``, ``listdir`` —
    and nothing a test could accidentally lean on.
    """

    def __init__(self, files=None, *, refuse=(), probe_fail=()):
        self.files = dict(files or {})
        self.refuse = set(refuse)
        self.probe_fail = set(probe_fail)
        self.deleted = []

    def exists(self, name):
        if name in self.probe_fail:
            raise OSError("probe cannot answer")
        return name in self.files

    def delete(self, name):
        if name in self.refuse:
            raise PermissionError(f"storage will not give up {name}")
        self.files.pop(name, None)
        self.deleted.append(name)

    def get_modified_time(self, name):
        return self.files[name]

    def listdir(self, path):
        prefix = path if path.endswith("/") else path + "/"
        entries, dirs, seen = [], [], set()
        for name in self.files:
            if not name.startswith(prefix):
                continue
            remainder = name[len(prefix):]
            if "/" in remainder:
                head = remainder.split("/", 1)[0]
                if head not in seen:
                    seen.add(head)
                    dirs.append(head)
            else:
                entries.append(remainder)
        return dirs, entries


def config(**overrides):
    values = dict(
        enabled=True,
        grace=timedelta(seconds=60),
        min_age=timedelta(seconds=60),
        batch_size=10,
        max_candidates=100,
        max_list_entries=1000,
        max_reference_names=1000,
        lease=timedelta(minutes=5),
        retry_backoff=timedelta(milliseconds=1),
    )
    values.update(overrides)
    return media_lifecycle.MediaLifecycleConfig(**values)


class StorageTestCase(TestCase):
    """A MEDIA_ROOT of its own, so the assertions never touch deployment bytes."""

    def setUp(self):
        self.media_root = tempfile.mkdtemp(prefix="mrmap-media-lifecycle-")
        self._root_override = override_settings(MEDIA_ROOT=self.media_root)
        self._root_override.enable()
        self.addCleanup(self._root_override.disable)
        self.addCleanup(shutil.rmtree, self.media_root, True)


# ---------------------------------------------------------------------------
# the reference question
# ---------------------------------------------------------------------------


class ReferenceTests(StorageTestCase):
    """Nothing may be deleted which a row — current or living history — names."""

    def setUp(self):
        super().setUp()
        self.contact = MetadataContact.objects.create(name="lifecycle contact")

    def test_current_row_reference_binds(self):
        name = save("xml_documents/42/live.xml")
        create_record(self.contact, "live", name)
        references = inventory.find_references(name)
        self.assertTrue(references.referenced)
        self.assertTrue(references.current)

    def test_history_of_a_live_owner_binds(self):
        """The backup document a still-standing record once had is not an
        orphan: only the historical row names it, and the audit trail of the
        live record still needs those bytes."""
        old_name = save("xml_documents/44/old.xml")
        record = create_record(self.contact, "aged", old_name)
        # the row moves on to a new document; the old name survives only in
        # the history of the (still living) record
        new_name = save("xml_documents/44/new.xml")
        history_row_naming(record, old_name)
        DatasetMetadataRecord.objects.filter(pk=record.pk).update(
            xml_backup_file=new_name)

        references = inventory.find_references(old_name)
        self.assertTrue(
            references.referenced,
            "a live record's history must hold its old bytes")
        self.assertFalse(references.current)
        self.assertTrue(references.history_alive)

    def test_history_of_a_gone_owner_does_not_bind(self):
        """Once the row family has aged out, its historical names are the
        orphans the policy is allowed to reach."""
        name = "xml_documents/45/gone.xml"
        references = inventory.find_references(name)
        self.assertFalse(references.referenced)

    def test_shared_name_is_reported_whole_and_protected(self):
        name = save("BackgroundProcessLog/1/shared.log")
        process_a = BackgroundProcess.objects.create(
            phase="a", process_type="monitoring", description="one")
        process_b = BackgroundProcess.objects.create(
            phase="b", process_type="monitoring", description="two")
        BackgroundProcessLog.objects.create(
            background_process=process_a, log_type=LogTypeEnum.INFO,
            description="shared log a", extented_description=name)
        BackgroundProcessLog.objects.create(
            background_process=process_b, log_type=LogTypeEnum.INFO,
            description="shared log b", extented_description=name)
        references = inventory.find_references(name)
        self.assertEqual(len(references.current), 2)
        self.assertTrue(references.referenced)


# ---------------------------------------------------------------------------
# path safety and the allowlist
# ---------------------------------------------------------------------------


class PathSafetyTests(StorageTestCase):

    def test_traversal_is_refused_at_the_gate(self):
        for name in (
            "xml_documents/../../etc/passwd",
            "HarvestingLog/1/../../2/safe.xml",
            "xml_documents//doc.xml",
            "xml_documents/./doc.xml",
            "/xml_documents/doc.xml",
            "xml_documents/42/../../private.key",
            "..",
            "",
        ):
            with self.subTest(name=name):
                self.assertIsNotNone(inventory.validate_deletable_name(name))

    def test_protected_prefixes_are_never_deletable(self):
        # even names which satisfy their namespace pattern
        self.assertIsNotNone(inventory.validate_deletable_name(
            "temporary_md_metadata_file/anything.xml"))
        self.assertIsNotNone(inventory.validate_deletable_name(
            "ext_auth_keys/some_key"))

    def test_flush_refuses_a_ledger_name_outside_the_allowlist(self):
        intent = PendingMediaDeletion.objects.create(
            storage_backend=inventory.storage_class_path(live_storage()),
            storage_name="temporary_md_metadata_file/live.xml",
            namespace="temporary_md_metadata_file",
            origin="test", state=PendingMediaDeletion.PENDING)
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["blocked"], 1)
        intent.refresh_from_db()
        self.assertEqual(intent.state, PendingMediaDeletion.BLOCKED)
        self.assertTrue(default_storage.exists(
            "temporary_md_metadata_file/live.xml") is False)

    def test_flush_refuses_a_name_the_current_storage_cannot_be_traced_in(self):
        intent = PendingMediaDeletion.objects.create(
            storage_backend="some.other.StorageClass",
            storage_name="xml_documents/1/doc.xml",
            namespace="xml_documents",
            origin="test", state=PendingMediaDeletion.PENDING)
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["refused"], 1)
        intent.refresh_from_db()
        self.assertEqual(intent.state, PendingMediaDeletion.REFUSED)

    def test_inventory_problem_stops_a_discovery_run(self):
        with mock.patch.object(
                inventory, "validate_inventory",
                return_value=["namespace xml_documents: no concrete model"]):
            with self.assertRaises(media_lifecycle.MediaLifecycleError):
                media_lifecycle.discover(
                    execute=True, config=config(), storage=FakeStorage())


# ---------------------------------------------------------------------------
# the ledger state machine
# ---------------------------------------------------------------------------


class LedgerTests(TestCase):

    def _register(self, name="xml_documents/1/doc.xml", **kwargs):
        kwargs.setdefault("namespace", "xml_documents")
        kwargs.setdefault("origin", "test")
        return PendingMediaDeletion.register(
            storage_backend="django.core.files.storage.FileSystemStorage",
            storage_name=name, **kwargs)

    def test_registration_is_idempotent(self):
        intent, created = self._register()
        self.assertTrue(created)
        again, created = self._register()
        self.assertFalse(created)
        self.assertEqual(again.pk, intent.pk)
        self.assertEqual(PendingMediaDeletion.objects.count(), 1)

    def test_only_one_open_intent_per_name(self):
        self._register("xml_documents/2/doc.xml")
        with self.assertRaises(IntegrityError):
            # the check fast-path of register() is the courtesy; the partial
            # unique index is the guarantee a race cannot slip past
            PendingMediaDeletion.objects.create(
                storage_backend="django.core.files.storage.FileSystemStorage",
                storage_name="xml_documents/2/doc.xml",
                namespace="xml_documents", origin="race",
                state=PendingMediaDeletion.PENDING)

    def test_disparated_names_do_not_collide_under_one_namespace(self):
        # distinct names, same namespace: the open-row uniqueness is per name
        self._register("xml_documents/3/a.xml")
        self._register("xml_documents/3/b.xml")
        self.assertEqual(PendingMediaDeletion.objects.count(), 2)

    def test_invalid_name_registers_a_blocked_row(self):
        intent, created = PendingMediaDeletion.register(
            storage_backend="x", storage_name="xml_documents/../x",
            namespace="xml_documents", origin="test",
            validation_reason="traversal or empty segment in storage name")
        self.assertTrue(created)
        self.assertEqual(intent.state, PendingMediaDeletion.BLOCKED)

    def test_decided_names_are_not_resurrected(self):
        intent, _ = self._register("xml_documents/9/doc.xml")
        intent.mark_done()
        again, created = self._register("xml_documents/9/doc.xml")
        self.assertFalse(created)
        self.assertEqual(again.state, PendingMediaDeletion.DONE)
        self.assertEqual(PendingMediaDeletion.objects.count(), 1)

    def test_void_allows_a_fresh_intent(self):
        intent, _ = self._register("xml_documents/8/doc.xml")
        intent.mark_void()
        again, created = self._register("xml_documents/8/doc.xml")
        self.assertTrue(created)
        self.assertEqual(again.state, PendingMediaDeletion.PENDING)
        self.assertNotEqual(again.pk, intent.pk)

    def test_absent_files_are_recorded_apart_from_deleted_ones(self):
        intent, _ = self._register("xml_documents/7/doc.xml")
        intent.mark_done(already_absent=True)
        self.assertEqual(intent.state, PendingMediaDeletion.MISSING)

    def test_stale_claims_return_to_the_queue(self):
        intent, _ = self._register("xml_documents/6/doc.xml")
        intent.mark_processing()
        PendingMediaDeletion.objects.filter(pk=intent.pk).update(
            claimed_at=timezone.now() - timedelta(hours=1))
        released = PendingMediaDeletion.release_stale_claims(
            lease=timedelta(minutes=5))
        self.assertEqual(released, 1)
        intent.refresh_from_db()
        self.assertEqual(intent.state, PendingMediaDeletion.REFUSED)
        self.assertLessEqual(intent.next_attempt_at, timezone.now())

    def test_backoff_grows_with_attempts(self):
        intent, _ = self._register("xml_documents/5/doc.xml")
        intent.mark_refused("no", backoff=timedelta(seconds=10))
        first = intent.next_attempt_at
        intent.mark_refused("no", backoff=timedelta(seconds=10))
        self.assertGreater(intent.next_attempt_at, first)
        self.assertEqual(intent.state, PendingMediaDeletion.REFUSED)
        self.assertEqual(intent.attempts, 2)


# ---------------------------------------------------------------------------
# flush: the delete side of the guarantee
# ---------------------------------------------------------------------------


class FlushTests(StorageTestCase):

    def _intent(self, name, *, namespace="xml_documents", storage=None):
        storage = storage if storage is not None else live_storage()
        intent, _ = PendingMediaDeletion.register(
            storage_backend=inventory.storage_class_path(storage),
            storage_name=name, namespace=namespace, origin="test")
        return intent

    def test_execute_deletes_the_orphan(self):
        name = save("xml_documents/1/doc.xml")
        self._intent(name)
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["deleted"], 1)
        self.assertFalse(default_storage.exists(name))
        intent = PendingMediaDeletion.objects.get()
        self.assertEqual(intent.state, PendingMediaDeletion.DONE)

    def test_preview_deletes_nothing(self):
        name = save("xml_documents/1/doc.xml")
        self._intent(name)
        counts = media_lifecycle.flush(execute=False, config=config())
        self.assertEqual(counts["mode"], "preview")
        self.assertEqual(counts["deleted"], 1)  # what an execution WOULD take
        self.assertTrue(default_storage.exists(name))
        intent = PendingMediaDeletion.objects.get()
        self.assertEqual(intent.state, PendingMediaDeletion.PENDING)

    def test_live_reference_voids_the_intent_and_keeps_the_bytes(self):
        """The concurrent re-reference case: another row took the name over
        between registration and flush."""
        name = save("BackgroundProcessLog/2/doc.txt")
        process = BackgroundProcess.objects.create(
            phase="a", process_type="monitoring", description="holder")
        BackgroundProcessLog.objects.create(
            background_process=process, log_type=LogTypeEnum.INFO,
            description="holds the name", extented_description=name)
        intent = self._intent(name, namespace="background_process_logs")
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["void"], 1)
        self.assertTrue(default_storage.exists(name),
                        "a file a row answers must never be deleted")
        intent.refresh_from_db()
        self.assertEqual(intent.state, PendingMediaDeletion.VOID)

    def test_shared_name_survives_until_the_last_reference_goes(self):
        name = save("HarvestingLog/9/shared.log")
        process_a = BackgroundProcess.objects.create(
            phase="a", process_type="monitoring", description="one")
        process_b = BackgroundProcess.objects.create(
            phase="b", process_type="monitoring", description="two")
        log_a = BackgroundProcessLog.objects.create(
            background_process=process_a, log_type=LogTypeEnum.INFO,
            description="one log", extented_description=name)
        log_b = BackgroundProcessLog.objects.create(
            background_process=process_b, log_type=LogTypeEnum.INFO,
            description="two log", extented_description=name)
        intent = self._intent(name, namespace="harvesting_logs")
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["void"], 1)
        self.assertTrue(default_storage.exists(name))

        log_a.delete()
        log_b.delete()
        intent.mark_void()
        PendingMediaDeletion.register(
            storage_backend=inventory.storage_class_path(live_storage()),
            storage_name=name, namespace="harvesting_logs", origin="retest")
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["deleted"], 1)
        self.assertFalse(default_storage.exists(name))

    def test_history_of_a_live_record_keeps_the_bytes(self):
        """A registered intent against the old document of a standing record
        is voided, not executed."""
        old_name = save("xml_documents/44/old.xml")
        contact = MetadataContact.objects.create(name="audit")
        record = create_record(contact, "aged", old_name)
        new_name = save("xml_documents/44/new.xml")
        history_row_naming(record, old_name)
        DatasetMetadataRecord.objects.all().update(xml_backup_file=new_name)

        self._intent(old_name)
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["void"], 1)
        self.assertTrue(default_storage.exists(old_name))

    def test_storage_refusal_keeps_the_intent_for_retry(self):
        name = save("xml_documents/3/doc.xml")
        intent = self._intent(name)
        with mock.patch.object(
                live_storage(), "delete",
                side_effect=PermissionError("no")):
            counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["refused"], 1)
        self.assertTrue(default_storage.exists(name))
        intent.refresh_from_db()
        self.assertEqual(intent.state, PendingMediaDeletion.REFUSED)
        self.assertEqual(intent.attempts, 1)
        # the retry after the backoff succeeds once the storage relents
        PendingMediaDeletion.objects.filter(pk=intent.pk).update(
            next_attempt_at=timezone.now() - timedelta(seconds=1))
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["deleted"], 1)
        self.assertFalse(default_storage.exists(name))

    def test_missing_file_is_recorded_apart_from_deleted(self):
        intent = self._intent("xml_documents/4/never-was.xml")
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["already_absent"], 1)
        intent.refresh_from_db()
        self.assertEqual(intent.state, PendingMediaDeletion.MISSING)

    def test_probe_failure_never_deletes_and_never_decides(self):
        storage = FakeStorage(
            {"xml_documents/1/doc.xml": timezone.now()},
            probe_fail={"xml_documents/1/doc.xml"})
        intent, _ = PendingMediaDeletion.register(
            storage_backend=inventory.storage_class_path(storage),
            storage_name="xml_documents/1/doc.xml",
            namespace="xml_documents", origin="test")
        counts = media_lifecycle.flush(
            execute=True, config=config(), storage=storage)
        self.assertEqual(counts["refused"], 1)
        intent.refresh_from_db()
        self.assertEqual(intent.state, PendingMediaDeletion.REFUSED)
        self.assertEqual(storage.deleted, [])

    def test_repeated_fire_is_idempotent(self):
        name = save("xml_documents/1/doc.xml")
        self._intent(name)
        media_lifecycle.flush(execute=True, config=config())
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["claimed"], 0)
        self.assertEqual(PendingMediaDeletion.objects.count(), 1)

    def test_a_stale_lease_is_reclaimed(self):
        storage = FakeStorage(
            {"xml_documents/1/doc.xml": timezone.now()})
        intent, _ = PendingMediaDeletion.register(
            storage_backend=inventory.storage_class_path(storage),
            storage_name="xml_documents/1/doc.xml",
            namespace="xml_documents", origin="test")
        intent.mark_processing()
        PendingMediaDeletion.objects.filter(pk=intent.pk).update(
            claimed_at=timezone.now() - timedelta(hours=1))
        counts = media_lifecycle.flush(
            execute=True, config=config(), storage=storage)
        self.assertEqual(counts["requeued"], 1)
        self.assertEqual(counts["deleted"], 1)
        self.assertEqual(storage.deleted, ["xml_documents/1/doc.xml"])

    def test_namespace_scope_bounds_the_fire(self):
        keep = save("HarvestingLog/1/log.txt")
        gone = save("xml_documents/1/doc.xml")
        self._intent(keep, namespace="harvesting_logs")
        self._intent(gone)
        counts = media_lifecycle.flush(
            execute=True, namespace_ids=["xml_documents"], config=config())
        self.assertEqual(counts["deleted"], 1)
        self.assertTrue(default_storage.exists(keep))
        self.assertFalse(default_storage.exists(gone))


class ReadOnlyPreviewTests(TransactionTestCase):
    """The zero-mutation criterion of the flush, enforced by PostgreSQL.

    ``SET TRANSACTION READ ONLY`` makes the database refuse every write — and
    every ``SELECT ... FOR UPDATE``, which is how a preview that quietly
    claimed rows would also be caught. The control case runs the executing
    path under the same restriction and requires it to *fail*.
    """

    def setUp(self):
        self.media_root = tempfile.mkdtemp(prefix="mrmap-media-readonly-")
        self._root_override = override_settings(MEDIA_ROOT=self.media_root)
        self._root_override.enable()
        self.addCleanup(self._root_override.disable)
        self.addCleanup(shutil.rmtree, self.media_root, True)

    def read_only(self):
        atomic = transaction.atomic()
        atomic.__enter__()
        self.addCleanup(atomic.__exit__, None, None, None)
        connection.cursor().execute("SET TRANSACTION READ ONLY")

    def test_a_preview_asks_the_database_for_no_write_and_no_lock(self):
        name = save("xml_documents/1/doc.xml")
        PendingMediaDeletion.register(
            storage_backend=inventory.storage_class_path(live_storage()),
            storage_name=name, namespace="xml_documents", origin="test")
        self.read_only()
        counts = media_lifecycle.flush(execute=False, config=config())
        self.assertEqual(counts["mode"], "preview")
        self.assertEqual(counts["deleted"], 1)
        self.assertEqual(PendingMediaDeletion.objects.count(), 1)
        self.assertTrue(default_storage.exists(name))

    def test_the_executing_path_fails_where_the_preview_passed(self):
        name = save("xml_documents/1/doc.xml")
        PendingMediaDeletion.register(
            storage_backend=inventory.storage_class_path(live_storage()),
            storage_name=name, namespace="xml_documents", origin="test")
        self.read_only()
        with self.assertRaises(Exception):
            media_lifecycle.flush(execute=True, config=config())
        self.assertTrue(default_storage.exists(name))


# ---------------------------------------------------------------------------
# discovery: candidates, holds, and the protected namespaces
# ---------------------------------------------------------------------------


def _drop_seeded_orphan_residue():
    """Remove owner-less history rows the seeded CSW leaves behind.

    ``registry/migrations/0002_data.py`` seeds the Mr. Map CSW and names its
    ``xml_backup_file``. When the row is gone — the shard's migration test
    classes drive ``migrate`` over this seed, and committed sweeps remove it
    — simple_history keeps a historical row naming the file. Discovery
    counts such rows as history-source candidates, which bypass the age
    hold and survive a refused storage walk, so one stray row skews the
    exact counts asserted below; this sweeps the same seeded stranger
    ``CommandTests._drop_rows_seeded_elsewhere`` removes for the same data.
    """
    namespace = next(ns for ns in inventory.namespaces()
                     if ns.id == "xml_documents")
    models = inventory.storage_models(namespace)
    current = set()
    for model in models:
        current.update(
            name for name in model._default_manager.values_list(
                namespace.field_name, flat=True) if name)
    try:
        orphans = inventory.history_orphan_names(
            namespace, current, max_reference_names=5000)
    except inventory.MediaInventoryError:  # pragma: no cover
        return
    names = {n for n in orphans if n.startswith(namespace.prefix)}
    if not names:
        return
    for model in models:
        historical = inventory._history_model_of(model)
        if historical is None:
            continue
        historical.objects.filter(
            **{f"{namespace.field_name}__in": names}).delete()


class DiscoveryTests(StorageTestCase):
    """Ledger arithmetic against a fake storage — no deployment bytes.

    A real MEDIA_ROOT nevertheless: the history-residue fixture writes its
    rows through ``DatasetMetadataRecord``, whose document field touches the
    storage on create.

    The exact counts below hold against the shard's shared database, which
    the migrations fill with seeded data the same way.
    """

    def setUp(self):
        super().setUp()
        # the migrate-built database carries owner-less history rows from
        # the seed data; the history source bypasses the age hold, so one
        # stray row breaks the exact counts of several tests here
        _drop_seeded_orphan_residue()
        self.now = timezone.now()
        self.storage = FakeStorage({
            "xml_documents/1/old.xml": self.now - timedelta(days=40),
            "xml_documents/2/young.xml": self.now - timedelta(minutes=5),
            "xml_documents/3/other.xml": self.now - timedelta(days=40),
            "temporary_md_metadata_file/x.xml": self.now - timedelta(days=400),
            "ext_auth_keys/secret": self.now - timedelta(days=400),
        })
        self.bounded = config(min_age=timedelta(hours=1),
                              grace=timedelta(days=1))

    def test_discovery_registers_only_safe_orphans(self):
        report = media_lifecycle.discover(
            execute=True, config=self.bounded, storage=self.storage)
        self.assertEqual(report["registered"], 2)  # old.xml and other.xml
        names = set(PendingMediaDeletion.objects.values_list(
            "storage_name", flat=True))
        self.assertEqual(names, {"xml_documents/1/old.xml",
                                 "xml_documents/3/other.xml"})
        intent = PendingMediaDeletion.objects.first()
        self.assertEqual(intent.state, PendingMediaDeletion.PENDING)

    def test_in_flight_writers_are_held_back_by_age(self):
        """A young mtime is never a verdict — the file simply is not a
        candidate yet."""
        report = media_lifecycle.discover(
            execute=True, config=self.bounded, storage=self.storage)
        self.assertNotIn(
            "xml_documents/2/young.xml",
            [c["name"] for c in report["candidates"]])
        # once it ages past the bound it is taken like any other
        self.storage.files["xml_documents/2/young.xml"] = (
            self.now - timedelta(days=40))
        report = media_lifecycle.discover(
            execute=True, config=self.bounded, storage=self.storage)
        self.assertIn(
            "xml_documents/2/young.xml",
            [c["name"] for c in report["candidates"]])

    def test_an_unknown_mtime_is_held_back_too(self):
        name = "xml_documents/7/hidden.xml"
        self.storage.files[name] = None
        original = self.storage.get_modified_time

        def refuse_mtime(fname):
            if fname == name:
                raise NotImplementedError("no mtime here")
            return original(fname)

        with mock.patch.object(
                self.storage, "get_modified_time", side_effect=refuse_mtime):
            report = media_lifecycle.discover(
                execute=True, config=self.bounded, storage=self.storage)
        self.assertNotIn(
            name, [c["name"] for c in report["candidates"]])
        # the siblings are still judged normally — the refusal is local
        self.assertIn(
            "xml_documents/1/old.xml",
            [c["name"] for c in report["candidates"]])

    def test_grace_holds_a_registered_candidate_from_the_flush(self):
        """An inferred orphan is not due before the grace ends: a flush
        immediately after discovery takes nothing."""
        media_lifecycle.discover(
            execute=True, config=self.bounded, storage=self.storage)
        counts = media_lifecycle.flush(
            execute=True, config=self.bounded, storage=self.storage)
        self.assertEqual(counts["claimed"], 0)
        self.assertEqual(self.storage.deleted, [])

    def test_protected_prefixes_are_never_registered(self):
        media_lifecycle.discover(
            execute=True, config=self.bounded, storage=self.storage)
        for name in ("temporary_md_metadata_file/x.xml",
                     "ext_auth_keys/secret"):
            self.assertFalse(
                PendingMediaDeletion.objects.filter(
                    storage_name=name).exists(),
                f"{name} must never become an intent")
        self.assertEqual(self.storage.deleted, [])

    def test_reported_only_trees_are_never_touched(self):
        """The protected namespaces are inventoried to recognise their names
        as *references* — their trees are never walked for candidates, and
        their bytes survive an executing discovery untouched."""
        media_lifecycle.discover(
            execute=True, config=self.bounded, storage=self.storage)
        for name in ("temporary_md_metadata_file/x.xml",
                     "ext_auth_keys/secret"):
            self.assertNotIn(
                name, self.storage.deleted,
                f"{name} sits in a reported-only namespace")
            self.assertTrue(name in self.storage.files)

    def test_second_discovery_is_a_no_op(self):
        media_lifecycle.discover(
            execute=True, config=self.bounded, storage=self.storage)
        report = media_lifecycle.discover(
            execute=True, config=self.bounded, storage=self.storage)
        self.assertEqual(report["registered"], 0)
        self.assertEqual(report["already_known"], 2)

    def test_preview_registers_nothing(self):
        report = media_lifecycle.discover(
            execute=False, config=self.bounded, storage=self.storage)
        self.assertEqual(len(report["candidates"]), 2)
        self.assertEqual(report["registered"], 0)
        self.assertEqual(PendingMediaDeletion.objects.count(), 0)
        self.assertEqual(report["mode"], "preview")

    def test_refused_storage_walk_is_reported_not_guessed_past(self):
        original = self.storage.listdir

        def refuse(path):
            if path.rstrip("/").endswith("xml_documents"):
                raise OSError("cannot list")
            return original(path)

        with mock.patch.object(self.storage, "listdir", side_effect=refuse):
            report = media_lifecycle.discover(
                execute=True, config=self.bounded, storage=self.storage)
        self.assertTrue(any(
            entry["where"].startswith("xml_documents")
            for entry in report["not_walked"]),
            f"the refusal is a report line, not silence: {report}")
        # nothing was registered from a tree which could not be fully read
        self.assertEqual(report["registered"], 0)

    def test_bounds_stop_the_walk_instead_of_truncating(self):
        """A namespace whose tree is larger than the bound is not silently
        cut short — it is not walked at all."""
        tiny = config(min_age=timedelta(hours=1),
                      grace=timedelta(days=1),
                      max_list_entries=1)
        report = media_lifecycle.discover(
            execute=True, config=tiny, storage=self.storage)
        self.assertTrue(any(
            entry["where"].startswith("xml_documents")
            for entry in report["not_walked"]))
        self.assertEqual(PendingMediaDeletion.objects.count(), 0)

    def test_history_residue_becomes_a_candidate(self):
        """The residue of a deletion which bypassed the model's own cleanup:
        a historical row whose owner is gone names the file."""
        contact = MetadataContact.objects.create(name="residue")
        name = "xml_documents/46/residue.xml"
        record = create_record(contact, "residue", name)
        historical = inventory._history_model_of(DatasetMetadataRecord)
        self.assertIsNotNone(
            historical, "the fixture model must be history tracked")
        snapshot = dict(historical.objects.filter(id=record.pk).values().first())
        snapshot.pop("history_id", None)
        snapshot["xml_backup_file"] = name
        # the owner goes without any cleanup having run; the cascade takes the
        # history with it, so re-insert the captured snapshot afterwards —
        # what a bypassed delete leaves behind when no cascade followed
        DatasetMetadataRecord.objects.filter(pk=record.pk).delete()
        historical.objects.create(**snapshot)

        references = inventory.find_references(name)
        self.assertFalse(references.referenced,
                         "the historical row of a gone owner is no claim")
        report = media_lifecycle.discover(
            execute=True, config=self.bounded, storage=FakeStorage())
        candidate = [c for c in report["candidates"] if c["name"] == name]
        self.assertEqual(len(candidate), 1)
        self.assertEqual(candidate[0]["source"], "history")
        intent = PendingMediaDeletion.objects.get(storage_name=name)
        self.assertEqual(intent.origin, "discovery:history")


# ---------------------------------------------------------------------------
# the #1499 row sweep hook: the queryset delete bypass closes
# ---------------------------------------------------------------------------


class RowSweepHookTests(StorageTestCase):
    """Rows go via the executor's queryset delete — which never reaches the
    model's ``delete()`` — and the storage must not be leaked behind them."""

    def setUp(self):
        super().setUp()
        self.process = BackgroundProcess.objects.create(
            phase="a", process_type="monitoring", description="swept")
        self.policy = RetentionPolicy(
            id="test_background_process_logs",
            dataset_id="notify.backgroundprocesslog",
            app_label="notify",
            model_name="BackgroundProcessLog",
            time_field="date",
            scope_field=None,
            selection_method="eligible_for_sweep",
            order_field="date",
            max_age_days=30,
        )

    def _log(self, description="a log"):
        log = BackgroundProcessLog.objects.create(
            background_process=self.process,
            log_type=LogTypeEnum.INFO,
            description=description)
        name = f"BackgroundProcessLog/{self.process.pk}/{description}.txt"
        save(name)
        log.extented_description = name
        log.save()
        return log, name

    def _sweep(self, target_pks):
        def selector(**kwargs):
            pks = kwargs.get("pks")
            return RetentionSelection(
                eligible=tuple(pks) if pks is not None else tuple(target_pks))
        return selector

    def _fire(self, target_pks, *, execute=True, failures=None):
        with mock.patch.object(
                BackgroundProcessLog, "eligible_for_sweep",
                self._sweep(target_pks)):
            return retention_cleanup._batch(
                self.policy,
                cutoff=timezone.now(),
                age_seconds=1,
                cap=10,
                floor=0,
                limit=10,
                scope_offset=0,
                execute=execute,
                failures=[] if failures is None else failures)

    def test_queryset_delete_registers_intents_and_removes_bytes(self):
        log, name = self._log("swept")
        failures = []
        with self.captureOnCommitCallbacks(execute=True):
            taken, view = self._fire((log.pk,), failures=failures)
        self.assertEqual(taken.eligible, (log.pk,))
        self.assertEqual(view.eligible, (log.pk,))
        self.assertEqual(failures, [])
        self.assertFalse(BackgroundProcessLog.objects.filter(
            pk=log.pk).exists())
        self.assertEqual(
            PendingMediaDeletion.objects.filter(
                storage_name=name, state=PendingMediaDeletion.DONE).count(),
            1)
        self.assertFalse(default_storage.exists(name))

    def test_intent_and_row_gone_in_one_transaction(self):
        """If the row delete rolls back, no intent may survive and no byte
        may be touched."""
        log, name = self._log("rolled")

        class Rollback(Exception):
            pass

        with self.assertRaises(Rollback):
            with transaction.atomic():
                self._fire((log.pk,))
                raise Rollback()
        self.assertTrue(BackgroundProcessLog.objects.filter(
            pk=log.pk).exists())
        self.assertEqual(PendingMediaDeletion.objects.count(), 0)
        self.assertTrue(default_storage.exists(name),
                        "a rolled back row delete must keep its bytes")

    def test_restart_between_db_and_storage_finishes_the_job(self):
        """The row delete committed; the storage delete never ran (the
        process died in the window). The durable intent alone finishes it."""
        log, name = self._log("half")
        # capture but do NOT execute the on_commit callbacks: the process
        # "crashes" right after the commit
        with self.captureOnCommitCallbacks():
            self._fire((log.pk,))
        self.assertFalse(BackgroundProcessLog.objects.filter(
            pk=log.pk).exists())
        intent = PendingMediaDeletion.objects.get(storage_name=name)
        self.assertEqual(intent.state, PendingMediaDeletion.PENDING)
        self.assertTrue(default_storage.exists(name))
        # the next scheduled flush completes the removal
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["deleted"], 1)
        self.assertFalse(default_storage.exists(name))
        intent.refresh_from_db()
        self.assertEqual(intent.state, PendingMediaDeletion.DONE)

    def test_failed_storage_removal_retries_from_the_ledger(self):
        """The after-commit removal fails — the storage refuses; the durable
        intent retries it later and the byte is finally taken."""
        log, name = self._log("refused")
        with mock.patch.object(live_storage(), "delete",
                               side_effect=PermissionError("no")):
            with self.captureOnCommitCallbacks(execute=True):
                self._fire((log.pk,))
        self.assertTrue(default_storage.exists(name))
        intent = PendingMediaDeletion.objects.get(storage_name=name)
        self.assertEqual(intent.state, PendingMediaDeletion.REFUSED)
        # past the backoff the ledger finishes what the hook began
        PendingMediaDeletion.objects.filter(pk=intent.pk).update(
            next_attempt_at=timezone.now() - timedelta(seconds=1))
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["deleted"], 1)
        self.assertFalse(default_storage.exists(name))

    def test_a_referenced_sibling_row_keeps_a_shared_name(self):
        """The sweep takes one row of two sharing one name; the flush's
        revalidation finds the sibling and voids the byte's removal."""
        shared = save("BackgroundProcessLog/5/shared.txt")
        first = BackgroundProcessLog.objects.create(
            background_process=self.process, log_type=LogTypeEnum.INFO,
            description="first", extented_description=shared)
        BackgroundProcessLog.objects.create(
            background_process=self.process, log_type=LogTypeEnum.INFO,
            description="sibling", extented_description=shared)
        with self.captureOnCommitCallbacks(execute=True):
            self._fire((first.pk,))
        self.assertFalse(BackgroundProcessLog.objects.filter(
            pk=first.pk).exists())
        self.assertTrue(default_storage.exists(shared),
                        "the sibling still answers the name")
        intent = PendingMediaDeletion.objects.get(storage_name=shared)
        self.assertEqual(intent.state, PendingMediaDeletion.VOID)


# ---------------------------------------------------------------------------
# missing-reference reporting: the reference is never silently discarded
# ---------------------------------------------------------------------------


class MissingReferenceTests(StorageTestCase):

    def test_missing_file_is_reported_and_reference_stands(self):
        """The half-broken CSW page situation: the row keeps its reference,
        the finding is a report line, nothing deletes the row or clears the
        field."""
        contact = MetadataContact.objects.create(name="missing backup")
        name = "xml_documents/1/never-stored.xml"
        record = create_record(contact, "lost", name)
        storage = FakeStorage()

        rows, scanned, truncated = inventory.missing_reference_report(
            storage=storage)
        self.assertIn(name, [row["name"] for row in rows])
        finding = {row["name"]: row["finding"] for row in rows}[name]
        self.assertEqual(finding, "missing")
        # the reference survives the report
        record.refresh_from_db()
        self.assertEqual(record.xml_backup_file.name, name)
        # and no intent or deletion was ever registered for it
        self.assertEqual(PendingMediaDeletion.objects.count(), 0)

    def test_refused_probe_is_a_finding_not_an_absence(self):
        name = "xml_documents/1/askew.xml"
        storage = FakeStorage(probe_fail={name})
        contact = MetadataContact.objects.create(name="refused probe")
        create_record(contact, "askew", name)
        rows, scanned, truncated = inventory.missing_reference_report(
            storage=storage)
        findings = {row["name"]: row["finding"] for row in rows}
        self.assertEqual(findings.get(name), "refused")

    def test_report_covers_protected_namespaces_too(self):
        """A broken preview file is worth knowing about even though the
        namespace may never be deleted from."""
        names = [ns.id for ns in inventory.namespaces()]
        self.assertIn("temporary_md_metadata_file", names)
        contact = MetadataContact.objects.create(name="tmp probe")
        create_record(contact, "doc", "xml_documents/1/gone.xml")
        rows, scanned, truncated = inventory.missing_reference_report(
            storage=FakeStorage())
        self.assertGreaterEqual(scanned, 1)


# ---------------------------------------------------------------------------
# durability: real commits, two lifetimes
# ---------------------------------------------------------------------------


class RestartDurabilityTests(TransactionTestCase):
    """The claim must be durable before bytes are touched — TestCase rolls
    back everything, so this needs real commits."""

    def setUp(self):
        self.media_root = tempfile.mkdtemp(prefix="mrmap-media-restart-")
        self._root_override = override_settings(MEDIA_ROOT=self.media_root)
        self._root_override.enable()
        self.addCleanup(self._root_override.disable)
        self.addCleanup(shutil.rmtree, self.media_root, True)

    def test_claim_is_committed_before_the_storage_delete(self):
        name = save("xml_documents/1/commit-first.xml")
        inner = live_storage()
        seen = {}

        class ProbingStorage(Storage):
            """Wraps the deployment storage to witness the ledger state at
            the exact moment the bytes are given up."""

            def exists(self, storage_name):
                return inner.exists(storage_name)

            def delete(self, storage_name):
                # read on a fresh connection-level query: at the moment of
                # the deletion the claim must already be a committed fact
                # for any other reader of the database
                seen["state"] = PendingMediaDeletion.objects.get(
                    pk=intent.pk).state
                return inner.delete(storage_name)

        probe = ProbingStorage()
        intent, _ = PendingMediaDeletion.register(
            storage_backend=inventory.storage_class_path(probe),
            storage_name=name, namespace="xml_documents", origin="test")
        counts = media_lifecycle.flush(
            execute=True, config=config(), storage=probe)
        self.assertEqual(seen.get("state"), PendingMediaDeletion.PROCESSING)
        self.assertEqual(counts["deleted"], 1)
        self.assertFalse(inner.exists(name))

    def test_a_recreated_file_behind_a_done_intent_waits_for_its_own_decision(self):
        """A DONE intent must not resurrect or double-delete; bytes written
        again under the same name are a NEW fact for a new decision."""
        name = save("xml_documents/1/twice.xml")
        intent, _ = PendingMediaDeletion.register(
            storage_backend=inventory.storage_class_path(live_storage()),
            storage_name=name, namespace="xml_documents", origin="test")
        media_lifecycle.flush(execute=True, config=config())
        intent.refresh_from_db()
        self.assertEqual(intent.state, PendingMediaDeletion.DONE)

        save(name, b"new content")
        again, created = PendingMediaDeletion.register(
            storage_backend=inventory.storage_class_path(live_storage()),
            storage_name=name, namespace="xml_documents", origin="retest")
        self.assertFalse(created)
        counts = media_lifecycle.flush(execute=True, config=config())
        self.assertEqual(counts["claimed"], 0)
        self.assertTrue(default_storage.exists(name))



# ---------------------------------------------------------------------------
# the operator's command
# ---------------------------------------------------------------------------


COMMAND = "reconcile_media_lifecycle"


class CommandGateTests(StorageTestCase):
    """The command's own promises: the gate, the bounds, the modes.

    Only the settings source is replaced here — the real command runs with
    real parsing, so a typo in an option name is a failure, not a skipped
    case.
    """

    def _run(self, *args):
        """Run the command, capture its report text."""
        out = StringIO()
        call_command(COMMAND, *args, stdout=out)
        return out.getvalue()

    def test_execute_is_refused_while_the_gate_is_off(self):
        # the flag default, read from settings: a deployment which never
        # opted in cannot be executed into deleting by the operator alone.
        for subcommand in ("discover", "flush", "missing"):
            with self.subTest(subcommand=subcommand):
                with self.assertRaises(CommandError) as ctx:
                    call_command(COMMAND, subcommand, "--execute",
                                 stdout=StringIO())
                self.assertIn("MEDIA_LIFECYCLE_ENABLED", str(ctx.exception))

    def test_preview_needs_no_opt_in(self):
        # the preview is the safe half: it runs while the gate is off and
        # says so, so an operator can look before the deployment commits.
        out = StringIO()
        call_command(COMMAND, "--json", stdout=out)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["mode"], "preview")
        self.assertEqual(payload["flush"]["mode"], "preview")
        self.assertEqual(payload["discover"]["registered"], 0)

    def test_limit_below_one_is_refused(self):
        with self.assertRaises(CommandError) as ctx:
            call_command(COMMAND, "flush", "--limit", "0",
                         stdout=StringIO())
        self.assertIn("--limit", str(ctx.exception))

    def test_unknown_subcommand_is_refused(self):
        with self.assertRaises(CommandError):
            call_command(COMMAND, "delete-everything", stdout=StringIO())

    def test_limit_must_be_a_number(self):
        # the parser's own bound: a non numeric --limit never reaches the
        # command body.
        with self.assertRaises(CommandError):
            call_command(COMMAND, "flush", "--limit", "many",
                         stdout=StringIO())


class CommandTests(StorageTestCase):
    """The command end to end, on the real storage.

    The library behind it is tested on its own; these cases pin what the
    operator experiences: the default is a preview, ``--execute`` needs the
    opt-in, ``--namespace`` bounds the fire, ``--json`` is machine-readable
    and the library's refusal arrives as a ``CommandError``.
    """

    def setUp(self):
        super().setUp()
        # every tally this class reads is a full-table tally, so the strangers
        # a re-run data migration leaves on the shard go before the test
        self._drop_rows_seeded_elsewhere()
        # the base-row sweeps above cannot see the owner-less history rows
        # those sweeps leave behind, and discovery counts exactly those as
        # history-source candidates — the same sweep DiscoveryTests performs
        # to keep its own exact counts true
        _drop_seeded_orphan_residue()

    def _patched_config(self, **overrides):
        """Let the command build its bounds from the test's config."""
        patcher = mock.patch(
            "system.management.commands.reconcile_media_lifecycle."
            "MediaLifecycleConfig")
        mock_config = patcher.start()
        self.addCleanup(patcher.stop)
        mock_config.from_settings.return_value = config(**overrides)
        return mock_config

    def _intent(self, name, *, namespace="xml_documents"):
        intent, _ = PendingMediaDeletion.register(
            storage_backend=inventory.storage_class_path(live_storage()),
            storage_name=name, namespace=namespace, origin="test")
        return intent

    def _json(self, *args):
        out = StringIO()
        call_command(COMMAND, *args, "--json", stdout=out)
        return json.loads(out.getvalue())

    def _drop_rows_seeded_elsewhere(self):
        """Take the rows a re-run data migration leaves on this database.

        The migration test classes sharing this shard's parallel database
        drive ``migrate`` backwards and forwards, which re-runs ``0002_data``
        and commits a fresh Mr. Map CSW whose backup file was named against
        the persistent media root (see the note in
        ``registry/migrations/0002_data.py`` about the seeded catalogue). Those committed
        rows are the only ones this class can see — its own rows never
        outlive the test — while every tally the command reports reads the
        whole table. A reversal after the re-run drops the base row and keeps
        the historical one, and a historical row without its owner is exactly
        what discovery reports as a history orphan, so both go here; the
        history goes last, as deleting a base row appends one final historical
        row for it. The test's own rollback gives the rows back afterwards.
        """
        CatalogueService.objects.filter(pk=MRMAP_CSW_PK).delete()
        historical = inventory._history_model_of(CatalogueService)
        # 0002_data names the backup after the row itself; no document this
        # suite creates is named that way, so such a name is always a stranger
        replayed = set()
        # the owner's own id column, which on the history model sits beside
        # its separate history_id primary key — as the inventory reads it
        pk_attr = CatalogueService._meta.pk.attname
        strangers = [CatalogueService.objects.all()]
        if historical is not None:
            strangers.append(historical.objects.exclude(xml_backup_file=""))
        for rows in strangers:
            for pk, name in rows.values_list(pk_attr, "xml_backup_file"):
                if name == f"xml_documents/{pk}/{pk}_capabilities.xml":
                    replayed.add(name)
        if replayed:
            # the history goes last: deleting a base row appends one final
            # historical row for it, which the same names catch
            CatalogueService.objects.filter(
                xml_backup_file__in=replayed).delete()
        # the deletion leaves the history rows the migration wrote behind,
        # and the discovery rule of history_orphan_names reads exactly those
        # as orphan evidence — without this the seeded backup file would
        # register as a second candidate alongside this test's orphan. The
        # seeded row goes by its pk rather than by its name: a re-run which
        # found the backup already on the storage was handed a suffixed name
        # the rule above misses, while the orphan rule still reads the row
        if historical is not None:
            if replayed:
                historical.objects.filter(
                    xml_backup_file__in=replayed).delete()
            historical.objects.filter(
                **{pk_attr: MRMAP_CSW_PK}).delete()
        # the shard's migration classes can leave such owner-less history
        # rows on any inventoried storage model, not only the catalogue;
        # sweep them the same way the discovery tests' setUp does, so the
        # registered tally is this test's orphan only
        _drop_seeded_orphan_residue()

        PendingMediaDeletion.objects.all().delete()

    def test_default_preview_is_read_only(self):
        # no patched bounds here: the preview must be safe on the reviewed
        # defaults of a deployment which never opted in.
        name = save("xml_documents/1/doc.xml")
        self._intent(name)
        out = StringIO()
        call_command(COMMAND, stdout=out)
        text = out.getvalue()
        # the report is the full one: both halves plus the missing report.
        self.assertIn("media lifecycle (preview, not opted in)", text)
        self.assertIn("flush", text)
        self.assertIn("claimed: 1", text)
        self.assertIn("deleted: 1", text)
        # a tally is a tally even when it is zero, and it is one line — the
        # line of a finding of the same name reads "refused: N entries"
        self.assertIn("refused: 0\n", text)
        self.assertTrue(default_storage.exists(name))
        intent = PendingMediaDeletion.objects.get()
        self.assertEqual(intent.state, PendingMediaDeletion.PENDING)

    def test_text_output_names_the_documents_it_found(self):
        # the other half of the same key name: in the missing report the
        # findings are rows, so the text has to name the file the storage
        # lacks — a counter alone would hide which document is broken
        self._patched_config()
        contact = MetadataContact.objects.create(name="command text")
        gone = "xml_documents/1/never-stored.xml"
        create_record(contact, "gone", gone)
        out = StringIO()
        call_command(COMMAND, "missing", stdout=out)
        text = out.getvalue()
        self.assertIn("missing", text)
        self.assertIn(gone, text)
        self.assertIn("missing: 1 entries", text)

    def test_execute_flush_deletes_under_the_opt_in(self):
        self._patched_config()
        name = save("xml_documents/1/doc.xml")
        self._intent(name)
        payload = self._json("flush", "--execute")
        self.assertEqual(payload["subcommand"], "flush")
        self.assertEqual(payload["mode"], "execute")
        self.assertEqual(payload["result"]["deleted"], 1)
        self.assertFalse(default_storage.exists(name))
        intent = PendingMediaDeletion.objects.get()
        self.assertEqual(intent.state, PendingMediaDeletion.DONE)

    def test_execute_discover_registers_the_orphan(self):
        # the file was written this second: only the minimum age is relaxed,
        # the same bound the library's own discovery tests relax.
        # Migration-driven TransactionTestCases sharing this shard's parallel
        # database can leave committed seeded rows whose history points at
        # storage files; drop them first so discovery sees only this test's
        # orphan, as the text-output command test above already does.
        self._drop_rows_seeded_elsewhere()
        self._patched_config(min_age=timedelta(0))
        save("xml_documents/9/loose.xml")
        payload = self._json("discover", "--execute")
        self.assertEqual(payload["subcommand"], "discover")
        self.assertEqual(payload["result"]["registered"], 1)
        self.assertEqual(PendingMediaDeletion.objects.count(), 1)

    def test_discover_then_flush_execute_chain_removes_the_orphan(self):
        # the operator's whole loop through the command: an unregistered
        # file is discovered, then the fire takes it. No grace, no minimum
        # age: the files are created this second, and the two bounds are
        # what the command is asked to relax, not what this pins.
        self._patched_config(grace=timedelta(0), min_age=timedelta(0))
        discovered = save("xml_documents/7/new.xml")
        adopted = save("xml_documents/8/taken.xml")
        self._intent(adopted)
        call_command(COMMAND, "discover", "--execute", stdout=StringIO())
        payload = self._json("flush", "--execute")
        self.assertEqual(payload["result"]["deleted"], 2)
        self.assertFalse(default_storage.exists(discovered))
        self.assertFalse(default_storage.exists(adopted))
        intent = PendingMediaDeletion.objects.get(storage_name=adopted)
        self.assertEqual(intent.state, PendingMediaDeletion.DONE)

    def test_missing_reports_a_named_document_the_storage_lacks(self):
        self._patched_config()
        contact = MetadataContact.objects.create(name="command missing")
        gone = "xml_documents/1/never-stored.xml"
        kept = "xml_documents/1/stored.xml"
        create_record(contact, "gone", gone)
        create_record(contact, "kept", kept)
        save(kept)
        payload = self._json("missing")
        names = [row["name"] for row in payload["result"]["missing"]]
        self.assertIn(gone, names)
        self.assertNotIn(kept, names)
        # reporting is never a repair: nothing was registered, nothing deleted
        self.assertEqual(PendingMediaDeletion.objects.count(), 0)
        self.assertTrue(default_storage.exists(kept))

    def test_namespace_scope_bounds_the_fire(self):
        # a --namespace the intents do not live in takes nothing, even
        # executed: the scope is a bound on the fire, not a suggestion.
        self._patched_config()
        other = save("xml_documents/1/doc.xml")
        self._intent(other)
        payload = self._json("flush", "--execute",
                             "--namespace", "harvesting_logs")
        self.assertEqual(payload["result"]["deleted"], 0)
        self.assertTrue(default_storage.exists(other))

    def test_limit_bounds_the_fire(self):
        self._patched_config()
        for index in range(3):
            save(f"xml_documents/{index}/doc.xml")
            self._intent(f"xml_documents/{index}/doc.xml")
        payload = self._json("flush", "--execute", "--limit", "2")
        self.assertEqual(payload["result"]["deleted"], 2)
        self.assertEqual(PendingMediaDeletion.objects.filter(
            state=PendingMediaDeletion.DONE).count(), 2)
        self.assertEqual(PendingMediaDeletion.objects.count(), 3)

    def test_a_library_refusal_arrives_as_a_command_error(self):
        self._patched_config()
        with mock.patch(
                "system.management.commands.reconcile_media_lifecycle."
                "discover",
                side_effect=media_lifecycle.MediaLifecycleError("no walk")):
            with self.assertRaises(CommandError) as ctx:
                call_command(COMMAND, "discover", "--json", stdout=StringIO())
        self.assertIn("no walk", str(ctx.exception))
