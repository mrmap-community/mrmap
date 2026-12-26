"""The durable half of the media lifecycle (#1501).

Files live on the media storage while rows name them, and the gap between
those two facts is what this module owns. A file is never removed because
something looked old: the decision needs a row fact (the row which named it
went, or no row answers for it at all), a durable intent written *with* that
decision, and a revalidation against the live database immediately before the
storage is asked. The reads which answer those questions are
``registry.querys.media_lifecycle`` (#1397); this module is the protocol
around them.

The two-phase protocol, and why neither phase may be dropped
############################################################

**Phase one is durable and transactional.** When the row sweep of #1499 takes
a file-bearing row, :func:`register_row_deletion_intents` writes the ledger
row inside the same ``transaction.atomic()`` as the row's delete. Both commit
together or neither does. Without that, a crash between "the row is gone" and
"the file is gone" leaves a file no one remembers; with the delete first and
the intent second, that window is a fact nobody can recover.

**Phase two asks the storage, after the commit.** The file is removed only
once the intent is committed — never inside the row's transaction. A storage
which is unreachable cannot roll back a row deletion which already happened,
and a storage call inside a database transaction holds row locks across I/O.
So the order is fixed: intent + row commit → storage. A death in between is
an open ledger row which the next fire retries, which is the whole point of
writing the intent first.

Three things make phase two safe rather than fast-and-loose, and each of them
is a refusal to act rather than an optimisation:

*   the name is revalidated at flush time (path shapes and the namespace
    allowlist of the inventory — a ledger row is not proof of deletability);
*   the references are re-resolved at flush time, so a concurrent write which
    gave the file back to a row between intent and delete voids the intent
    instead of destroying live data — this is the race of #1501;
*   the storage identity is re-resolved, so an intent written against one
    storage class is never executed against a different one somebody
    configured in the meantime.

Preview is the default everywhere and touches nothing
######################################################

Every entry point here has a preview path which opens no write transaction,
locks no row, registers nothing and deletes nothing; the executing paths
require ``--execute`` *and* ``MEDIA_LIFECYCLE_ENABLED``, the same double gate
as the executor of #1499. A deployment which never opted in can run the
preview forever and learns what would go, which is the state #1497 asks new
destructive policies to ship in.

The report of missing documents is read-only and keeps two answers apart
#########################################################################

:meth:`registry.querys.media_lifecycle.missing_reference_report` distinguishes
a file which is *gone* from a storage which *refused to say* — and this module
reports both without ever clearing a field or dropping a row. A missing file
is damaged metadata; the live reference stays so the operator can restore the
file, and it is never silently discarded because a probe was unhappy.
"""

import logging
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.core.files.storage import storages
from django.db import transaction
from django.utils import timezone

from registry.querys import media_lifecycle
from system.models import PendingMediaDeletion

logger = logging.getLogger(__name__)


class MediaLifecycleError(Exception):
    """The lifecycle cannot act at all — a broken inventory, not one bad row."""


@dataclass(frozen=True)
class MediaLifecycleConfig:
    """The operator bounds of one fire, read from the settings of the deployment.

    Read once per fire and passed down explicitly: a sweep which re-read the
    settings per namespace would be able to change its own bounds mid-flight,
    and the report an operator reads afterwards would describe a fire which
    never ran as a whole.
    """

    enabled: bool
    grace: timedelta
    min_age: timedelta
    batch_size: int
    max_candidates: int
    max_list_entries: int
    max_reference_names: int
    lease: timedelta
    retry_backoff: timedelta

    @classmethod
    def from_settings(cls):
        """The configured bounds. Defaults are the reviewed ones.

        Read with ``getattr`` defaults so the lifecycle is usable by a
        deployment whose settings module predates the feature and by a test
        which overrides one value: what is absent is the reviewed default,
        never an unbounded sweep.
        """
        return cls(
            enabled=getattr(settings, "MEDIA_LIFECYCLE_ENABLED", False),
            grace=timedelta(seconds=int(getattr(
                settings, "MEDIA_ORPHAN_GRACE_SECONDS", 7 * 24 * 3600))),
            min_age=timedelta(seconds=int(getattr(
                settings, "MEDIA_ORPHAN_MIN_AGE_SECONDS", 30 * 24 * 3600))),
            batch_size=int(getattr(
                settings, "MEDIA_LIFECYCLE_BATCH_SIZE", 200)),
            max_candidates=int(getattr(
                settings, "MEDIA_LIFECYCLE_MAX_CANDIDATES_PER_RUN", 2000)),
            max_list_entries=int(getattr(
                settings, "MEDIA_LIFECYCLE_MAX_LIST_ENTRIES", 5000)),
            max_reference_names=int(getattr(
                settings, "MEDIA_LIFECYCLE_MAX_REFERENCE_NAMES", 50000)),
            lease=timedelta(seconds=int(getattr(
                settings, "MEDIA_LIFECYCLE_CLAIM_LEASE_SECONDS", 600))),
            retry_backoff=timedelta(seconds=int(getattr(
                settings, "MEDIA_LIFECYCLE_RETRY_BACKOFF_SECONDS", 300))),
        )


def resolve_storage():
    """The deployment's default storage — the only one this protocol touches.

    ``FileField`` instances write through the default storage, so a file the
    ledger may take can only live there. Resolved per fire rather than
    imported: a long-lived process must notice a storage somebody reconfigured
    rather than keep deleting from the one it started with.
    """
    return storages["default"]


# --------------------------------------------------------------------------
# phase one — the durable intent, inside the row's transaction
# --------------------------------------------------------------------------

def register_row_deletion_intents(model, pks):
    """Write the deletion intent of the rows the sweep is about to take.

    The hook of the row sweep of #1499 (:func:`system.retention_cleanup._batch`
    calls it inside its ``transaction.atomic()``, immediately before the
    queryset delete). It is called for the ids the sweep *confirmed* under the
    row locks, so the intents are written for exactly the rows the delete then
    takes — and both halves land on the same commit or on neither.

    The names come from the columns themselves, never from a path convention,
    and only the columns the inventory declares deletable of this model are
    read. The rows are already locked by the caller, so this read sees the
    values the delete is about to remove.

    Args:
        model (type[models.Model]): the model whose rows go.
        pks (list): the confirmed primary keys.

    Returns:
        list: the ledger rows created for these rows, in the order they were
        written — what the caller removes from storage after the commit. An
        empty list says the model carries no inventoried file (the ordinary
        case, and the reason the hook is cheap).
    """
    pairs = media_lifecycle.deletable_fields_for_model(model)
    if not pairs:
        return []
    storage = resolve_storage()
    intents = []
    for namespace, field_name in pairs:
        # the values of exactly the confirmed rows, one read per inventoried
        # column of this model — no prefetch of the rows themselves
        values = model._default_manager.filter(
            pk__in=list(pks)).values_list(field_name, flat=True)
        for name in values:
            if not name:
                continue
            intent, due_now = PendingMediaDeletion.register_removal(
                name=name,
                storage=storage,
                namespace=namespace.id,
                origin=f"{model._meta.label}.{field_name}")
            if due_now and intent is not None:
                intents.append(intent)
    return intents


def delete_intents(intents, *, config, storage=None):
    """Remove the files of just-registered intents, after their commit.

    The second half of the protocol for the intents the row sweep wrote: their
    rows are committed, so this is allowed to touch the storage. Every intent
    goes through the same revalidation as the flush — a file which a concurrent
    write re-attached in the meantime is voided here too, which is exactly the
    window #1501 names. What this path does not do is assume success: an
    intent whose storage refused stays open and is retried by a later flush.

    Returns:
        dict: the counts of what the removal did (see :func:`flush`).
    """
    if not intents:
        return _empty_counts()
    storage = storage if storage is not None else resolve_storage()
    counts = _empty_counts()
    for intent in intents:
        _execute(intent, storage=storage, config=config, counts=counts,
                 execute=True)
    return counts


# --------------------------------------------------------------------------
# the flush — claim, revalidate, delete
# --------------------------------------------------------------------------

def _empty_counts():
    return {"claimed": 0, "deleted": 0, "already_absent": 0, "refused": 0,
            "void": 0, "blocked": 0, "requeued": 0, "failures": []}


def _undeletable_namespace(namespace):
    """Why this name's namespace forbids deletion, or ``None`` if it allows it."""
    if namespace is None:
        return "no inventoried namespace for this name"
    if not namespace.deletable:
        return "not in a deletable namespace"
    return None


def _revalidate(intent, *, storage, config, counts, execute):
    """Whether ``intent``'s file may be taken *now*, or how it was decided.

    The re-ask of the three questions the intent cannot answer for itself, in
    the order which costs least first. Returns ``True`` only when the file may
    be deleted; every other answer has already been recorded on the intent
    (or counted as held, when previewing) and is final for this fire.

    Preview records nothing — it counts what executing would decide, so the
    two paths read the same evidence without the dry run touching the ledger.
    """
    reason = media_lifecycle.validate_deletable_name(intent.storage_name)
    if reason is not None:
        counts["blocked"] += 1
        if execute:
            intent.mark_blocked(reason)
        return False
    reason = _undeletable_namespace(
        media_lifecycle.namespace_for_name(intent.storage_name))
    if reason is not None:
        counts["blocked"] += 1
        if execute:
            intent.mark_blocked(reason)
        return False
    if intent.storage_backend != media_lifecycle.storage_class_path(storage):
        # the audit identity of the intent does not name the live default
        # storage anymore: refuse rather than delete from a storage nobody
        # registered the intent against
        counts["refused"] += 1
        if execute:
            intent.mark_refused(
                f"storage backend changed: the intent names "
                f"{intent.storage_backend}", backoff=config.retry_backoff)
        return False
    references = media_lifecycle.find_references(
        intent.storage_name,
        max_reference_names=config.max_reference_names)
    if references.referenced:
        # the race of #1501: a concurrent write gave the file back to a row,
        # or a second row shares it. The file stays and a human decides.
        counts["void"] += 1
        if execute:
            intent.mark_void("still referenced by: %s"
                             % ", ".join(references.describe()))
        return False
    return True


def _execute(intent, *, storage, config, counts, execute):
    """One intent of the flush: revalidate, then ask the storage."""
    if not _revalidate(intent, storage=storage, config=config,
                       counts=counts, execute=execute):
        return
    status, error = media_lifecycle.probe(storage, intent.storage_name)
    if status == media_lifecycle.PROBE_ERROR:
        # a refusal to answer is not an absence — the intent survives and is
        # asked again later; nothing here may decide the file is gone
        counts["refused"] += 1
        if execute:
            intent.mark_refused(f"probe: {error}",
                                backoff=config.retry_backoff)
        return
    if status == media_lifecycle.ABSENT:
        counts["already_absent"] += 1
        if execute:
            intent.mark_done(already_absent=True)
        return
    if not execute:
        counts["deleted"] += 1
        return
    result, error = media_lifecycle.delete_file(storage, intent.storage_name)
    if result == media_lifecycle.DELETED:
        counts["deleted"] += 1
        intent.mark_done()
    elif result == media_lifecycle.ABSENT:
        # it went between the probe and the delete — the idempotent retry of
        # a half-finished fire, not a failure
        counts["already_absent"] += 1
        intent.mark_done(already_absent=True)
    else:
        counts["refused"] += 1
        intent.mark_refused(f"delete: {error}", backoff=config.retry_backoff)


def _claim(*, config, now):
    """Claim one bounded batch of due intents, durably.

    Every claimable intent is claimed, whatever storage it names: whether the
    storage in front of the fire is the one the ledger recorded is decided in
    one place — the revalidation which refuses the mismatch — not twice, so a
    foreign intent is refused and spaced rather than silently never claimed.

    ``select_for_update(skip_locked=True)`` in primary-key order, then the
    claim is its own committed transaction: from the commit on, another fire
    sees ``processing`` and leaves the row alone. Deleting the file happens
    after that commit, so a fire which dies holding a claim leaves a claim a
    later fire releases (:meth:`PendingMediaDeletion.release_stale_claims`)
    rather than an intent locked out of the ledger forever.
    """
    with transaction.atomic():
        ids = list(
            PendingMediaDeletion.objects
            .filter(state__in=PendingMediaDeletion.CLAIMABLE_STATES,
                    next_attempt_at__lte=now)
            .select_for_update(skip_locked=True)
            .order_by("id")[:config.batch_size]
            .values_list("id", flat=True))
        if not ids:
            return []
        claimed = list(PendingMediaDeletion.objects.filter(id__in=ids))
        for intent in claimed:
            intent.mark_processing()
    return claimed


def flush(*, execute=False, namespace_ids=None, config=None, storage=None):
    """Work the ledger: claim what is due, revalidate it, remove the files.

    Without ``execute`` this is the preview: the same claims are *not* made (a
    preview locks nothing and writes nothing) and the same revalidations are
    read, so an operator sees which intents would go, which would be voided by
    a live reference and which the storage would be refused about.

    Args:
        execute (bool): actually delete. The caller has checked the gate.
        namespace_ids (list|None): restrict to these inventoried namespaces.
        config (MediaLifecycleConfig|None): the bounds; read on demand.
        storage: the storage to act on; the default one when not given.

    Returns:
        dict: the counts of the fire plus ``"mode"`` and the namespaces it
        covered. ``failures`` is the list of what the fire could not answer.
    """
    config = config or MediaLifecycleConfig.from_settings()
    storage = storage if storage is not None else resolve_storage()
    backend = media_lifecycle.storage_class_path(storage)
    counts = _empty_counts()
    if namespace_ids is not None:
        # validated for its own sake: an unknown namespace id is a typo which
        # must not read as "nothing to do"
        media_lifecycle.deletable_namespaces(namespace_ids)
    if execute:
        counts["requeued"] = PendingMediaDeletion.release_stale_claims(
            lease=config.lease)
        claimed = _claim(config=config, now=timezone.now())
    else:
        claimed = list(
            PendingMediaDeletion.objects
            .filter(state__in=PendingMediaDeletion.CLAIMABLE_STATES,
                    next_attempt_at__lte=timezone.now())
            .order_by("id")[:config.batch_size])
    counts["claimed"] = len(claimed)
    for intent in claimed:
        if namespace_ids is not None and intent.namespace not in set(
                namespace_ids):
            continue
        _execute(intent, storage=storage, config=config, counts=counts,
                 execute=execute)
    counts["mode"] = "execute" if execute else "preview"
    counts["storage_backend"] = backend
    return counts


# --------------------------------------------------------------------------
# discovery — the orphans nobody registered
# --------------------------------------------------------------------------

def discover(*, execute=False, namespace_ids=None, config=None, storage=None,
             now=None):
    """Find the files no row answers for, and register them when told to.

    Two sources of orphan evidence, both of them a *row* fact: the inventoried
    storage trees which hold a file nothing names anymore, and the historical
    rows whose owning record is gone — the residue of a queryset delete or a
    cascade which bypassed the model's own cleanup, and of deletions made
    before the ledger existed.

    Registering is the destructive half and is opt-in: without it the fire is
    a report. A registered candidate is not due before the grace period ends,
    because discovery only *inferred* the file is an orphan — it never
    observed the row which owned it going, and a writer which was mid-flight
    while the tree was walked is not an orphan.

    Returns:
        dict: the candidates per namespace and source, what the inventory
        refused to walk, and what the registration did.
    """
    config = config or MediaLifecycleConfig.from_settings()
    storage = storage if storage is not None else resolve_storage()
    now = now or timezone.now()
    problems = media_lifecycle.validate_inventory()
    if problems:
        raise MediaLifecycleError(
            "the media inventory does not answer:\n  " + "\n  ".join(problems))
    selected = media_lifecycle.deletable_namespaces(namespace_ids)
    candidates, refused = media_lifecycle.orphan_candidates(
        storage=storage, now=now, min_age=config.min_age,
        namespace_ids=namespace_ids,
        max_list_entries=config.max_list_entries,
        max_reference_names=config.max_reference_names,
        limit=config.max_candidates)
    report = {
        "mode": "execute" if execute else "preview",
        "candidates": [
            {"name": c.name, "namespace": c.namespace, "source": c.source}
            for c in candidates],
        "namespaces": [ns.id for ns in selected],
        "not_walked": [{"where": where, "reason": reason}
                       for where, reason in refused],
        "registered": 0,
        "already_known": 0,
        "already_decided": [],
    }
    if not execute:
        return report
    due_at = now + config.grace
    for candidate in candidates:
        intent, created = PendingMediaDeletion.register(
            storage_backend=media_lifecycle.storage_class_path(storage),
            storage_name=candidate.name,
            namespace=candidate.namespace,
            origin=f"discovery:{candidate.source}",
            due_at=due_at)
        if created:
            report["registered"] += 1
        elif (intent is not None
                and intent.state in PendingMediaDeletion.OPEN_STATES):
            report["already_known"] += 1
        else:
            # decided already — a file a previous fire deleted but which the
            # storage still shows is a finding worth the report
            report["already_decided"].append(candidate.name)
    return report


# --------------------------------------------------------------------------
# the missing-document report — read-only, never a repair (#1150)
# --------------------------------------------------------------------------

def report_missing(*, namespace_ids=None, config=None, storage=None):
    """Which rows name a document the storage does not hold.

    Read-only by construction: it probes and prints. Nothing here clears a
    field, drops a row or discards a reference — the reference is the record
    that the deployment *should* have this file, and the only thing a missing
    file may do is be reported. A storage which refuses is reported apart from
    a file which is gone, because those two are different incidents (a damaged
    record versus a damaged storage) and collapsing them is what
    ``check_xml_backups`` was wrong to do.
    """
    config = config or MediaLifecycleConfig.from_settings()
    storage = storage if storage is not None else resolve_storage()
    rows, scanned, truncated = media_lifecycle.missing_reference_report(
        storage=storage, namespace_ids=namespace_ids,
        limit=config.max_reference_names)
    missing = [row for row in rows if row["finding"] == "missing"]
    refused = [row for row in rows if row["finding"] == "refused"]
    return {
        "scanned": scanned,
        "missing": missing,
        "refused": refused,
        "truncated": truncated,
    }
