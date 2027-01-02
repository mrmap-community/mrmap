"""Bounded records of what the deployment accumulated on its own.

The models of this app are the persisted side of the deployment's own
observability. ``CeleryTaskAttempt`` (#1330) is one row per *attempt* of a
Celery task - the measurement source the capacity snapshots of #1326 read;
everything which kept this file to a mere ``pass`` before was the note below,
which still holds for the post_migrate receivers of ``system/apps.py``.
"""

from datetime import timedelta

from django.db import IntegrityError, models
from django.utils import timezone

from registry.querys import media_lifecycle
from system.retention_selection import select_eligible


class AttemptOutcome(models.TextChoices):
    """How one attempt of a task ended, as the worker signals reported it.

    The empty value means *no terminal event was seen yet*: either the attempt
    is still running when its process flushed its buffer, or the worker died
    before the end. An empty outcome is never counted as a finished execution
    (#1330) - the aggregation reads active seconds only from attempts with a
    terminal outcome.
    """

    SUCCESS = "success", "Success"
    FAILURE = "failure", "Failure"
    RETRY = "retry", "Retry"
    REVOKED = "revoked", "Revoked"
    #: a fire of a ``SingletonTask`` which found the lock taken and therefore
    #: never ran its body (#1827). Terminal, because the fire is over - but
    #: without a measured duration: nothing executed, so there is nothing to
    #: put into a duration distribution. ``active_seconds`` stays NULL and
    #: every aggregate which reads durations through ``_terminal_q()`` skips
    #: it by construction; the count of such rows IS the answer.
    SKIPPED = "skipped", "Skipped"


#: every outcome which closes an attempt; the empty outcome is deliberately
#: not in it - see ``AttemptOutcome``
TERMINAL_OUTCOMES = frozenset(
    value for value, _ in AttemptOutcome.choices)


class AttemptQuality(models.TextChoices):
    """Flags which say what an attempt's row is *not* proof of (#1330).

    A row only ever carries what a worker really signalled; these flags tell
    the reader where that was less than a complete observation, so an absent
    or partial number is labelled instead of invented:

    ``abandoned``
        The sweep closed an attempt which never reported an end within the
        grace window - a lost worker, a hard time limit or a killed process.
        The attempt consumed slot time nobody measured; it contributes to
        neither the occupied seconds nor the finished-attempt counts.
    ``redelivered``
        The same attempt started a second time in the observing worker - a
        duplicate delivery of one message. Its observations are one merged
        sample, not two counted executions.
    """

    ABANDONED = "abandoned", "Abandoned"
    REDELIVERED = "redelivered", "Redelivered"


class CeleryTaskAttempt(models.Model):
    """One measured attempt of one Celery task (#1330).

    The row is written by the telemetry collector of ``system/
    capacity_telemetry.py`` from the celery signals of the worker which ran
    the attempt, in bounded batches - never synchronously per task. It
    answers three durations which the epic #1324 insists on keeping apart:

    *   the *occupied worker slot seconds* are ``active_seconds``: what the
        attempt really ran inside a worker slot, remote HTTP waiting
        included, and nothing of the time the message spent in the broker;
    *   the *queue waiting* is ``started_at`` minus ``published_at``, readable
        only when the publish stamp rode along with the message;
    *   the *end-to-end elapsed* duration of the job behind the attempt is
        **not** answered here - the run tables (``HarvestingJob``, the
        ``*MonitoringRun``, the update jobs) and #693's durations own that
        class; this row only names its correlation keys (``root_id``,
        ``periodic_name``) so a reader can join them.

    Privacy is structural, not a filter: the model has no field which could
    hold an argument, a URL, a header value or a payload - the collector
    never reads those off the request and a column which could store them
    does not exist.

    ``task_id`` alone is not an attempt: celery's ``Task.retry`` re-publishes
    the task under the *same* uuid, so the attempt counter which the retry
    raises is what tells two attempts apart; a redelivered message of one
    attempt keeps both. Rows are written insert-only and the two partial
    unique constraints are the deduplication: one open row and one terminal
    row per attempt identity, no matter how often an event arrives twice.
    Aggregations sum only the terminal rows, so an attempt is counted at most
    once even when two workers run one redelivered message concurrently -
    the second finish is dropped, which under-counts and never double-counts.
    """

    task_id = models.CharField(max_length=64)
    attempt_no = models.PositiveIntegerField(default=0)

    task_name = models.CharField(max_length=255)
    queue = models.CharField(max_length=64, blank=True, default="")
    worker = models.CharField(max_length=255, blank=True, default="")

    root_id = models.CharField(max_length=64, blank=True, default="")
    parent_id = models.CharField(max_length=64, blank=True, default="")
    periodic_name = models.CharField(max_length=255, blank=True, default="")

    published_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    active_seconds = models.FloatField(null=True, blank=True)
    #: ``started_at - published_at`` in seconds, kept as a number so the
    #: aggregates read broker waiting without interval arithmetic; None
    #: whenever the message carried no publish stamp (queue wait unknown)
    wait_seconds = models.FloatField(null=True, blank=True)

    outcome = models.CharField(
        max_length=16, blank=True, default="",
        choices=AttemptOutcome.choices)
    quality = models.JSONField(default=list, blank=True)

    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # the deduplication of the insert-only writes (#1330): an attempt
            # identity may have ONE open row (what a lost worker leaves
            # behind) and ONE terminal row (the counted execution), no matter
            # how often its events are flushed or arrive a second time
            models.UniqueConstraint(
                fields=("task_id", "attempt_no"),
                condition=models.Q(outcome=""),
                name="unique_open_celery_attempt"),
            models.UniqueConstraint(
                fields=("task_id", "attempt_no"),
                condition=~models.Q(outcome=""),
                name="unique_terminal_celery_attempt"),
        ]
        indexes = [
            # every question #1326 asks is a windowed one, and most are
            # windowed *per queue* - both start with the time bound
            models.Index(fields=("started_at",),
                         name="attempt_started_idx"),
            models.Index(fields=("queue", "started_at"),
                         name="attempt_queue_started_idx"),
            # the retention delete and the hard cap of the housekeeping
            # sweep are windowed and ordered by ``recorded_at``; without
            # this index both sweeps seq-scan the capped table (#1394)
            models.Index(fields=("recorded_at",),
                         name="attempt_recorded_idx"),
        ]

    def __str__(self):
        # names the attempt and nothing else: no argument, no url, no
        # identity beyond the task uuid (#1330's privacy boundary)
        return f"{self.task_name}#{self.task_id}/{self.attempt_no}"

    @classmethod
    def for_retention(cls, *, cutoff, age_seconds=None, cap=None, floor=0,
                      limit=None, pks=None, scope_offset=0):
        """The attempt samples one bounded retention batch may consider (#1499).

        The read plan of ``system.retention_cleanup``, on the model it selects
        (#1397). The selection itself — age OR cap, floor, the stable order,
        the paging over the queue scopes — is the arithmetic of
        :func:`system.retention_selection.select_eligible`; what is *this
        table's* business and lives here is the guard: an attempt which never
        reported an end is the open question of #1330, not retention material.
        It is the abandon sweep of ``system.tasks`` which decides what an open
        row means — it declares the lost worker an uncertain observation, which
        is the answer the aggregation of #1326 is allowed to give — and a
        retention policy which took such a row first would replace a labelled
        uncertainty with silence.

        Stated as a hold rather than as a base filter, so the preview of #1499
        can tell an operator *why* rows stayed instead of only that they did.

        Args:
            cutoff (datetime): the one instant the fire decides against.
            age_seconds (int|None): the age bound, None when age does not bound.
            cap (int|None): newest rows per queue the count protects.
            floor (int): newest rows per queue the protected floor protects.
            limit (int|None): the most ids this batch may answer.
            pks (iterable|None): the ids to re-check under the lock instead of
                choosing new ones.
            scope_offset (int): the first queue scope of the page.

        Returns:
            system.retention_selection.RetentionSelection: the eligible ids and
            the counts of what the guard held.
        """
        return select_eligible(
            cls.objects.all(),
            scope_field="queue",
            time_field="recorded_at",
            protected=(
                ("attempt without an end (#1330): the abandon sweep of "
                 "system.tasks decides it, never a retention policy",
                 models.Q(outcome="")),
            ),
            cutoff=cutoff, age_seconds=age_seconds, cap=cap, floor=floor,
            limit=limit, pks=pks, scope_offset=scope_offset)

    @property
    def is_terminal(self):
        """Whether this attempt reported an end the aggregation may count."""
        return (self.outcome in TERMINAL_OUTCOMES
                and self.active_seconds is not None)


class PendingMediaDeletion(models.Model):
    """The durable intent to remove one media file (#1501).

    The media lifecycle is a two-phase protocol and this row is phase one, the
    durable half of it. A file-bearing row which the row sweep of #1499 takes
    — a harvesting log with its attachment, a proxy log with its stored body,
    a stored xml document — is deleted *together with* an intent row, in the
    same transaction: the durable record that this file may go exists before
    the row which named it disappears. The file itself is removed only after
    that commit, never before it, so the two halves can be observed apart and
    a crash between them is a state a later fire understands rather than a
    lost fact.

    The states are a one-way street out of the open ones:

    ``pending``
        registered; nothing was asked of the storage yet.
    ``refused``
        the storage refused to remove the file, or a fire died after claiming
        it. Retryable — ``next_attempt_at`` spaces the attempts so a broken
        storage is not hammered.
    ``processing``
        claimed by a fire which intends to delete the file. A row seen in this
        state by any other fire is not touched: one file, one deleter.
    ``done``
        the file is gone because this ledger removed it.
    ``missing``
        the file was already gone. Kept apart from ``done`` on purpose: one
        state says *we deleted a file*, the other says *there was nothing to
        delete*, and an operator auditing the media storage reads exactly
        that difference.
    ``blocked``
        the name may never be deleted — it failed the path validation or sits
        outside the allowlisted namespaces. The file stays; this is a finding
        about the ledger, not an error to retry.
    ``void``
        a revalidation found a live reference — a concurrent write re-attached
        the file to a row, or a second row shares it. The file is kept for
        good and an operator is told so a human can decide. It is re-claimable
        only by a fresh registration (see :meth:`register`), never by a retry.

    The two identity columns are what makes the intent *reference-safe*
    rather than path-guessing: ``storage_backend`` names where the file lives
    and ``storage_name`` is the exact name a ``FileField`` stored, never
    reconstructed from a path convention. ``storage_backend`` is audit data —
    the flush always resolves the *current* default storage and refuses to act
    when the class path no longer matches what the ledger recorded, so an
    intent can never be executed against a storage somebody configured in the
    meantime.
    """

    PENDING = "pending"
    REFUSED = "refused"
    PROCESSING = "processing"
    DONE = "done"
    MISSING = "missing"
    BLOCKED = "blocked"
    VOID = "void"
    STATE_CHOICES = [
        (PENDING, "Pending"),
        (REFUSED, "Refused"),
        (PROCESSING, "Processing"),
        (DONE, "Done"),
        (MISSING, "Missing"),
        (BLOCKED, "Blocked"),
        (VOID, "Void"),
    ]
    #: the states which still occupy a name — an intent in one of them is the
    #: single open intent for its (storage, name)
    OPEN_STATES = (PENDING, REFUSED, PROCESSING)
    #: the states a fire may claim
    CLAIMABLE_STATES = (PENDING, REFUSED)
    #: the states which are over; a second fire against one of them answers
    #: "already done" instead of deleting a second time
    TERMINAL_STATES = (DONE, MISSING, BLOCKED, VOID)

    #: the ceiling of the spaced retry, so a storage which refuses forever is
    #: asked at most every few hours rather than every fire
    MAX_RETRY_BACKOFF = timedelta(hours=6)

    storage_backend = models.CharField(max_length=255, blank=True, default="")
    storage_name = models.CharField(max_length=1024, blank=True, default="")
    #: the inventoried namespace the name belongs to; empty when nothing
    #: registered it, which the flush treats as unallowlisted
    namespace = models.CharField(max_length=64, blank=True, default="")
    #: what registered the intent: the model whose row went, or the discovery
    #: source which found the file unreferenced
    origin = models.CharField(max_length=255, blank=True, default="")
    state = models.CharField(
        max_length=16, blank=False, default=PENDING,
        choices=STATE_CHOICES)
    #: why the intent is where it is — the storage's own answer when refused,
    #: the blocking reason when blocked or void
    reason = models.CharField(max_length=512, blank=True, default="")
    attempts = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    #: when a fire claimed the intent; a claim older than the configured lease
    #: is stale and the intent is re-queued — the crash between the commit and
    #: the delete is what this makes survivable
    claimed_at = models.DateTimeField(null=True, blank=True)
    #: not before this time will the storage be asked again
    next_attempt_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            # a fire asks for the open intents which are due, in claim order
            models.Index(fields=("state", "next_attempt_at"),
                         name="media_del_due_idx"),
        ]
        constraints = [
            # one open intent per (storage, name): two paths registering the
            # same file — the row sweep and a discovery fire — converge on one
            # intent, which is what the registration below relies on being
            # race-free. The state names are spelled out: a nested class body
            # cannot see the constants of the class it lives in.
            models.UniqueConstraint(
                fields=("storage_backend", "storage_name"),
                condition=models.Q(
                    state__in=("pending", "refused", "processing")),
                name="unique_open_media_deletion"),
        ]

    def __str__(self):
        return f"{self.state}: {self.storage_name} on {self.storage_backend}"

    @classmethod
    def register(cls, *, storage_backend, storage_name, namespace="",
                 origin="", validation_reason=None, due_at=None):
        """Register the intent to delete one file, idempotently.

        Called inside the transaction which deletes the owning row (the hook
        of the #1499 sweep) and by the orphan discovery. Re-entry must neither
        explode nor resurrect a decided file: the same file registered twice
        converges on the one open row, and a file which a previous fire
        already deleted stays deleted as far as this call is concerned.

        Args:
            storage_backend (str): dotted path of the storage class the name
                belongs to, as the caller resolved it.
            storage_name (str): the exact stored name, verbatim from the
                ``FileField`` or from the storage's own listing.
            namespace (str): the inventoried namespace id, when known.
            origin (str): what registered the intent.
            validation_reason (str|None): a known refusal from
                :func:`registry.querys.media_lifecycle.validate_deletable_name`.
                Passing it records a ``blocked`` row instead of an open one —
                an invalid name is a finding, and storing it open would put a
                path the flush must refuse into the queue of things to delete.
            due_at (datetime|None): when the storage may first be asked. A row
                the row sweep observed going is due immediately — the database
                already decided; a file discovery only *inferred* to be an
                orphan is due after the grace period, because the evidence is
                the absence of a row rather than the deletion of one.

        Returns:
            tuple: ``(intent, created)``. ``created`` is False for an existing
            open row and for a decided one alike; the returned intent may be
            ``None`` when the file is already decided, which means "there is
            nothing to do and nothing to report".
        """
        open_intent = cls.objects.filter(
            storage_backend=storage_backend,
            storage_name=storage_name,
            state__in=cls.OPEN_STATES,
        ).first()
        if open_intent is not None:
            return open_intent, False
        decided = cls.objects.filter(
            storage_backend=storage_backend,
            storage_name=storage_name,
        ).order_by("-created_at").first()
        if decided is not None:
            if validation_reason is not None:
                # it is already a finding; a second finding about the same
                # name is the same finding
                return decided, False
            if decided.state != cls.VOID:
                # done, missing or blocked: the file is gone or nobody may
                # take it. A new open row would only make the ledger claim a
                # deletion which no fire is allowed to perform.
                return decided, False
            # void: the file was spared by a revalidation. If a row took it
            # up again and now legitimately goes, that needs a fresh intent.
        intent = cls(
            storage_backend=storage_backend,
            storage_name=storage_name,
            namespace=namespace,
            origin=origin,
        )
        if validation_reason is not None:
            intent.state = cls.BLOCKED
            intent.reason = validation_reason[:512]
        elif due_at is not None:
            # an inferred orphan is not due before its grace has passed; a
            # row-observed deletion passes no due_at and is due at once
            intent.next_attempt_at = due_at
        try:
            intent.save(force_insert=True)
        except IntegrityError:
            # a concurrent registration won the partial-unique race — its
            # open row is exactly the intent wanted here
            return cls.objects.filter(
                storage_backend=storage_backend,
                storage_name=storage_name,
                state__in=cls.OPEN_STATES,
            ).first(), False
        return intent, True

    @classmethod
    def register_removal(cls, *, name, storage, namespace="", origin=""):
        """Register the removal of one file, deciding what the name permits.

        The entry point for everything which found a file and is not the file's
        owning row: the hook of the #1499 row sweep (``origin`` names the model
        and column whose row went) and the orphan discovery. The name is stored
        verbatim — never rebuilt from a path convention — and a name which the
        allowlist or the path validation refuses is not skipped silently: it is
        recorded as ``blocked``, so the report says a file was found which this
        tool may not take rather than pretending it was never seen.

        Args:
            name (str): the stored name, verbatim from the field or the listing.
            storage: the storage which holds the file; only its class is
                recorded, as the audit identity the flush re-checks.
            namespace (str): the inventoried namespace id, when known.
            origin (str): what registered the intent.

        Returns:
            tuple: ``(intent, due_now)`` — the ledger row and whether its file
            may be taken by the next fire (an open row), as opposed to being
            recorded about (a ``blocked`` finding, a decided file).
        """
        if not name:
            return None, False
        reason = media_lifecycle.validate_deletable_name(name)
        if namespace == "":
            found = media_lifecycle.namespace_for_name(name)
            namespace = found.id if found is not None else ""
        intent, created = cls.register(
            storage_backend=media_lifecycle.storage_class_path(storage),
            storage_name=name,
            namespace=namespace,
            origin=origin,
            validation_reason=reason,
        )
        due_now = bool(created and intent is not None
                       and intent.state in (cls.PENDING, cls.REFUSED))
        return intent, due_now

    # -- the state transitions -------------------------------------------

    def mark_refused(self, reason, *, backoff):
        """The storage refused; space the next attempt, keep the intent."""
        self.state = self.REFUSED
        self.reason = str(reason)[:512]
        self.attempts += 1
        self.claimed_at = None
        self.next_attempt_at = timezone.now() + min(
            backoff * (2 ** min(self.attempts - 1, 8)), self.MAX_RETRY_BACKOFF)
        self.save(update_fields=["state", "reason", "attempts",
                                 "claimed_at", "next_attempt_at"])

    def mark_processing(self):
        """Claim the intent for this fire."""
        self.state = self.PROCESSING
        self.claimed_at = timezone.now()
        self.save(update_fields=["state", "claimed_at"])

    def mark_done(self, *, already_absent=False):
        """Terminal: the file is gone — or was already gone, which is kept
        apart from the deletion because only one of them means this system
        removed a file."""
        self.state = self.MISSING if already_absent else self.DONE
        self.reason = ""
        self.claimed_at = None
        self.save(update_fields=["state", "reason", "claimed_at"])

    def mark_blocked(self, reason):
        """Terminal: the name may never be deleted (validation, namespace)."""
        self.state = self.BLOCKED
        self.reason = str(reason)[:512]
        self.claimed_at = None
        self.save(update_fields=["state", "reason", "claimed_at"])

    def mark_void(self, reason="voided by hand"):
        """Terminal: a live reference was found. The file stays, a human
        decides about it, and no fire deletes it again. The reason is optional
        — a caller which voids by hand has no reference list to name."""
        self.state = self.VOID
        self.reason = str(reason)[:512]
        self.claimed_at = None
        self.save(update_fields=["state", "reason", "claimed_at"])

    @classmethod
    def release_stale_claims(cls, *, lease):
        """Re-queue the claims no fire holds anymore (restart-safety).

        A ``processing`` row whose claim is older than ``lease`` was left
        behind by a fire which died between the claim and the delete — the
        exact window #1501 must survive. It goes back to ``refused`` with an
        immediate retry rather than a fresh ``pending``, because the attempts
        it already made are the reason it is being looked at again.

        Returns:
            int: how many intents were re-queued.
        """
        stale = cls.objects.filter(
            state=cls.PROCESSING,
            claimed_at__lt=timezone.now() - lease,
        )
        count = stale.update(state=cls.REFUSED, claimed_at=None,
                             next_attempt_at=timezone.now())
        return count
