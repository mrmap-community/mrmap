"""The typed retention policy registry of #1499 — the rules, never the deletion.

#1498 declares *which* datasets grow; this module declares *what a bounded
cleanup is allowed to take back* of them, as validated data, and nothing else:
whether a policy is enabled at all, which rows are eligible (older than the age
bound **or** beyond the per-scope cap, while the protected floor and every
domain guard hold their rows back), and what the budget of one fire is.

The inventory itself is not here and this module does not read one: #1498 is
still open, and a policy which depended on a module nobody has written would be
a second, quieter source of truth for the same list. What ties a policy to the
inventory is its ``dataset_id``, a tag naming the row of #1498 this policy is
the lifecycle of.

Three rules follow from the standard-first decision of #1497 and bound what
this module may become:

*   **A registry, not a framework.** A policy is one entry of
    :data:`RETENTION_POLICIES`, naming a model and the method of that model
    which selects its rows. There is no plugin loading, no dynamic model lookup
    and no scheduler here: the executor of :mod:`system.retention_cleanup` calls
    the named method, and an entry naming a method the model does not have is a
    bug the tests of this package fail on.
*   **Eligibility stays with the domain.** The age, the cap, the floor and the
    budgets are policy; "which rows may ever go" is not. Every guard lives in the
    selection method of the model which owns the rows (#1397), beside the fields
    it reads and beside those rows' tests, and a policy can only ever *narrow*
    that selection: no policy field can re-include a row the domain excluded.
    That is what "policy cannot override immutable safety guards" means in code.
*   **An unknown stays unknown.** ``max_age_days=None`` is unbounded by age and
    ``0`` means eligible as soon as the row closed — a real difference, kept
    apart exactly as the sibling knobs of #888, #682 and #1295 keep theirs.
    ``None`` never becomes a zero and ``0`` never becomes "keep forever".
"""

import inspect
import re
from dataclasses import dataclass, fields, replace
from datetime import datetime, timezone as dt_timezone
from typing import Optional

from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured
from django.utils.dateparse import parse_datetime

#: the newest per-scope rows a cap always keeps, whatever its number says: a cap
#: of 0 is #1497's floor question ("keep nothing beyond the floor") and never a
#: licence to empty a scope
ABSOLUTE_MIN_PER_SCOPE = 1

#: the fields whose null/zero states are meaningful and must stay distinct:
#: ``None`` answers "this bound does not exist", 0 answers "the bound is now"
NULLABLE_BOUNDS = ("max_age_days", "max_per_scope")

#: the fields which are budgets and therefore have to be a positive number: a
#: fire with a budget of 0 would run forever without ever doing anything
REQUIRED_POSITIVE = ("batch_size", "max_rows_per_run", "max_seconds_per_run",
                     "max_batches_per_run")

#: the one decision gate of the #1506 security proxy trio: the same compliance
#: question word-for-word for all six policies of the family, so no single
#: policy can drift away from the audit hold the others carry
SECURITY_PROXY_DECISION_GATE = (
    "the audit and privacy decision #1506 reserves: how long the traces of a "
    "proxied exchange may stand is a compliance question, and the issue ships "
    "the trio preview-only until the operator's audit decides it"
)


class RetentionPolicyError(Exception):
    """A policy which cannot be answered with, as an error to report."""


def global_retention_enabled():
    """The deployment-wide opt-in of #1497, read on every call.

    Read through the settings object rather than at import, so a test's
    ``override_settings`` and a deployment's environment both reach it: a new
    destructive policy stays preview-only until an operator says so, and the
    whole feature can be switched off again without a migrate.
    """
    from django.conf import settings

    return bool(getattr(settings, "RETENTION_CLEANUP_ENABLED", False))


def resolve_cutoff(moment=None):
    """The one instant a fire decides against.

    A fire takes the cutoff once and hands the same value to every batch of
    every policy it walks, so a run which lasts hours cannot decide differently
    about two rows written at the same moment. That is what makes a repeated fire
    over a quiet database idempotent, and what a preview can pin with
    ``--cutoff`` to answer the same question twice.

    Args:
        moment (datetime|str|None): the instant to decide against, optional

    Returns:
        datetime: ``moment`` as an aware UTC datetime, or ``timezone.now()``
    """
    if moment is None:
        from django.utils import timezone

        return timezone.now()
    if isinstance(moment, str):
        parsed = parse_datetime(moment)
        if parsed is None:
            raise RetentionPolicyError(
                f"cutoff {moment!r} is not an ISO 8601 timestamp")
        moment = parsed
    if not isinstance(moment, datetime):
        raise RetentionPolicyError(
            f"cutoff must be a datetime, not {type(moment).__name__}")

    from django.utils import timezone

    # ``dt_timezone``, not ``django.utils.timezone.utc``: Django 6 removed the
    # latter, and the offset asked for here is the constant one
    if timezone.is_naive(moment):
        return timezone.make_aware(
            moment, timezone.get_current_timezone()).astimezone(dt_timezone.utc)
    return moment.astimezone(dt_timezone.utc)


@dataclass(frozen=True)
class RetentionPolicy:
    """One bounded cleanup rule, in the shape #1499's scope list asks for.

    The fields fall into two groups and the split is the contract: the *policy*
    fields are what an operator tunes, the *contract* fields are what an
    engineer reviewed in the pull request which added the entry. Nothing in the
    policy group opens a model, a table or a path — the executor reaches the
    rows only through the method the contract names.

    Attributes:
        id (str): stable key of the policy, unique in the registry; the beat
            row and the CLI argument both use it.
        dataset_id (str): the row of the #1498 inventory this policy is the
            lifecycle of, as the ``app.model`` spelling that issue uses. A tag
            for a reviewer and for the preview output — this module never reads
            an inventory, because #1498 has not landed one yet.
        app_label (str), model_name (str): where the rows live, resolved
            through Django's own metadata, so a renamed table changes the
            policy by changing the model.
        time_field (str): the column the age bound and the ordering read.
        order_field (str|None): the column the stable order and the cap count
            read, ``time_field`` by default. A dataset whose age is only
            knowable through a fallback names that column and states why in
            ``ordering_notes``.
        scope_field (str|None): what "per scope" means, as a lookup relative to
            the model (``harvesting_job``, or ``harvesting_job__service`` for a
            scope one step further up). ``None`` answers one scope for the
            whole table.
        selection_method (str): the method of the model which answers the
            eligible ids and the protection counts. Required, and the only door
            to the rows: it is owned by the domain and is where every guard
            lives. Its contract is spelled out in
            :mod:`system.retention_cleanup`.
        enabled (bool): the operator's opt-in. ``False`` is the shipped state of
            every new destructive policy (#1497).
        max_age_days (int|None): the age bound; None is unbounded, 0 is
            "eligible as soon as it closed".
        max_per_scope (int|None): the per-scope cap; None is uncapped.
        protected_min (int): the newest rows per scope which never go, whatever
            the age or the cap say.
        batch_size (int): rows one transaction of one fire handles.
        max_rows_per_run (int): rows one fire deletes at most.
        max_seconds_per_run (int): the wall clock one fire may spend.
        max_batches_per_run (int): transactions one fire may open.
        protected_dependencies (tuple): the guards which must not go with the
            rows, in the ``app.model:reason`` spelling #1498 introduced. Prose
            for a reviewer and for the preview output.
        ordering_notes (str|None): what the age is measured against when no
            single column answers it, and why the ordering is stable.
        decision_gate (str|None): the open decision of #1497 a policy here
            waits for. Non-empty keeps the entry preview-only whatever
            ``enabled`` says — an unresolved decision has no destructive policy.
        notes (str|None): semantics no other field carries.
    """

    id: str
    dataset_id: str
    app_label: str
    model_name: str
    time_field: str
    scope_field: Optional[str]
    selection_method: str
    order_field: Optional[str] = None
    enabled: bool = False
    max_age_days: Optional[int] = None
    max_per_scope: Optional[int] = None
    protected_min: int = 0
    batch_size: int = 500
    max_rows_per_run: int = 5000
    max_seconds_per_run: int = 60
    max_batches_per_run: int = 20
    protected_dependencies: tuple = ()
    ordering_notes: Optional[str] = None
    decision_gate: Optional[str] = None
    notes: Optional[str] = None

    @property
    def label(self):
        """The model this policy selects rows of, in Django's own spelling."""
        return f"{self.app_label}.{self.model_name}"

    @property
    def order_column(self):
        """The column the stable order and the cap count read."""
        return self.order_field or self.time_field

    @property
    def is_destructive(self):
        """Whether acting on this policy could take anything back at all.

        ``0`` is a bound here, not the absence of one — an age of 0 means
        "eligible as soon as the row closed" — so the age is asked whether it
        *is set*, exactly as :attr:`max_per_scope` is. ``bool()`` on the age
        would read 0 as "no bound" and let a policy which is ready to delete
        answer that it takes nothing.
        """
        return (self.max_age_days is not None
                or self.max_per_scope is not None)

    @property
    def is_enabled(self):
        """Whether one fire of this policy may delete.

        Four things have to hold, and :func:`skip_reason` names the one which
        does not, so a preview can explain itself instead of going quiet: an
        operator opted in, a bound exists, the dataset's decision of #1497 is
        answered, and the deployment switched the feature on.
        """
        return self.skip_reason() is None

    def skip_reason(self):
        """Why this policy takes nothing back right now, or ``None``.

        Returns:
            str|None: one sentence naming the unmet condition, for the preview
                output and the operator documentation
        """
        if not global_retention_enabled():
            return "RETENTION_CLEANUP_ENABLED is off"
        if not self.enabled:
            return "the policy is disabled; new destructive policies are " \
                   "preview-only until an operator opts in (#1497)"
        if not self.is_destructive:
            return "the policy names neither an age nor a cap"
        if self.decision_gate is not None:
            return f"gated by an unanswered decision of #1497: " \
                   f"{self.decision_gate}"
        return None

    def validate(self):
        """Check this policy against the model it names.

        Two halves, in this order: the value rules first and without a database,
        so a typo costs an error message instead of a fire, then the schema rules
        against Django's own metadata. A method which is not callable and a field
        which does not exist are both a wrong contract, not an empty result, and
        are refused here.

        Raises:
            RetentionPolicyError: anything to fix before this policy may run
        """
        self._check_values()
        self._check_schema()

    def _check_values(self):
        """The bounds of this entry as numbers, without touching the database.

        A negative age, cap or floor is nonsense, a budget of zero would be a
        fire which never does anything, and a cap below the protected floor is a
        contradiction an operator has to resolve rather than something the
        executor guesses at.
        """
        if not self.id or not self.app_label or not self.model_name:
            raise RetentionPolicyError(
                f"policy {self.id or '<missing id>'} must name a model")
        if not self.selection_method:
            raise RetentionPolicyError(
                f"policy {self.id} must name the method of the model which selects "
                "its rows; there is no default selection")
        if not self.time_field:
            raise RetentionPolicyError(
                f"policy {self.id} must name the column its age is read from")
        for name in REQUIRED_POSITIVE:
            self._check_number(name, getattr(self, name), minimum=1,
                               allow_none=False)
        for name in NULLABLE_BOUNDS:
            self._check_number(name, getattr(self, name), minimum=0,
                               allow_none=True)
        self._check_number("protected_min", self.protected_min, minimum=0,
                           allow_none=False)
        if self.max_per_scope is not None:
            if self.max_per_scope < self.protected_min:
                raise RetentionPolicyError(
                    f"policy {self.id}: the cap {self.max_per_scope} would cut "
                    f"below the protected floor {self.protected_min}")
            if self.max_per_scope < ABSOLUTE_MIN_PER_SCOPE:
                raise RetentionPolicyError(
                    f"policy {self.id}: a scope always keeps at least "
                    f"{ABSOLUTE_MIN_PER_SCOPE} row(s), the protected floor "
                    f"decides the rest")

    def _check_schema(self):
        """The fields and the domain door this entry names, of the model itself.

        The door to the rows is a classmethod of the owning model, next to the
        fields its guards read — a manager of the model would do too, but neither
        a plain instance method nor a field, which the signature check below is
        what separates from a real selector.
        """
        model = self.model_class()
        for name in (self.time_field, self.order_column, self.scope_field):
            if name is None:
                continue
            try:
                model._meta.get_field(name.split("__")[0])
            except FieldDoesNotExist:
                raise RetentionPolicyError(
                    f"policy {self.id}: {self.label} has no field {name}") from None
        selector = getattr(model, self.selection_method, None)
        if not callable(selector):
            raise RetentionPolicyError(
                f"policy {self.id}: {self.label}.{self.selection_method}() does "
                "not exist; the selection and its guards belong to the model "
                "which owns the rows")
        if "cutoff" not in inspect.signature(selector).parameters:
            raise RetentionPolicyError(
                f"policy {self.id}: {self.label}.{self.selection_method} is not "
                "a domain selection method: it must take the keyword-only "
                "``cutoff`` of the fire")

    def _check_number(self, name, value, minimum, allow_none):
        """One bound of this policy as a whole number of the given bound."""
        if value is None:
            if not allow_none:
                raise RetentionPolicyError(
                    f"policy {self.id}: {name} must not be null")
            return
        if isinstance(value, bool) or not isinstance(value, int):
            raise RetentionPolicyError(
                f"policy {self.id}: {name} must be a whole number, not "
                f"{value!r}")
        if value < minimum:
            raise RetentionPolicyError(
                f"policy {self.id}: {name} must be >= {minimum}, got {value}")

    def model_class(self):
        """The model of this policy, resolved from Django's own metadata."""
        from django.apps import apps

        try:
            return apps.get_model(self.app_label, self.model_name)
        except LookupError as error:
            raise RetentionPolicyError(
                f"policy {self.id}: no model {self.label}") from error

    def bounds(self, *, max_age_days=None, max_per_scope=None,
               protected_min=None):
        """The effective (age days, cap, floor) of one fire.

        An operator bound only ever *narrows* the reviewed entry: a mistyped
        ``--max-age-days`` must not be able to take more than the reviewed
        policy allows, and a hand-typed ``--protected-min 0`` cannot remove the
        protection an engineer reviewed — so the age and the cap meet at the
        stricter of the two numbers and the floor at the higher one. A caller
        which passes nothing gets the reviewed entry unchanged.

        A cap which would empty a scope is refused the way :meth:`validate`
        refuses it on the reviewed entry, rather than quietly rounded up: a
        mistyped bound is a question, not a decision.

        Returns:
            tuple: (age days or None, cap or None, floor) — the two bounds and
            the floor, exactly as :func:`system.retention_selection.select_eligible`
            takes them. How many rows per scope the cap protects is that
            function's arithmetic, not a third number a caller could get wrong.
        """
        # the three bounds are narrowed in one direction only, and it is the
        # direction which takes *less* back: the age of a fire may only ask for
        # older rows than the reviewed entry, the cap (the newest rows a scope
        # keeps) and the floor may only protect more of them. The number an
        # operator typed is checked against the absolute bound first, so a
        # ``--max-per-scope 0`` is answered with the refusal it deserves instead
        # of disappearing into the reviewed number it could never have loosened
        if max_per_scope is not None and max_per_scope < ABSOLUTE_MIN_PER_SCOPE:
            raise RetentionPolicyError(
                f"policy {self.id}: a scope always keeps at least "
                f"{ABSOLUTE_MIN_PER_SCOPE} row(s), the protected floor decides "
                f"the rest; got {max_per_scope}")
        age = (self.max_age_days if max_age_days is None
               else _stricter_of(max_age_days, self.max_age_days))
        cap = (self.max_per_scope if max_per_scope is None
               else _stricter_of(max_per_scope, self.max_per_scope))
        if cap is not None and cap < ABSOLUTE_MIN_PER_SCOPE:
            raise RetentionPolicyError(
                f"policy {self.id}: a scope always keeps at least "
                f"{ABSOLUTE_MIN_PER_SCOPE} row(s), the protected floor decides "
                f"the rest; got {cap}")
        floor = (self.protected_min if protected_min is None
                 else max(protected_min, self.protected_min))
        return age, cap, floor

    def narrowed(self, **overrides):
        """A copy of this policy with ``overrides`` applied.

        Used by the CLI's ``--enable`` and by the tests, never by the registry:
        a policy an operator narrowed is a local value for one fire and cannot
        reach another consumer.
        """
        return replace(self, **overrides)


def _stricter_of(operator, reviewed):
    """The safer of two bounds which both mean "keep / wait at least this much".

    ``None`` on either side says the bound is not asked for at all: an unbounded
    reviewed policy may be narrowed by an operator, and a reviewed bound is
    never lifted by an operator who left the option out.
    """
    if operator is None:
        return reviewed
    if reviewed is None:
        return operator
    return max(operator, reviewed)


def _unique_by_id(declared):
    """The registry keyed by id, refusing a duplicate instead of hiding one.

    The failure mode of a plain dict comprehension is silent — the second entry
    under an id is simply never reachable, so the policy an operator thinks they
    enabled is not the one which fires.
    """
    keyed = {}
    for entry in declared:
        if entry.id in keyed:
            raise ImproperlyConfigured(
                f"retention policy ids must be unique, got {entry.id} twice")
        keyed[entry.id] = entry
    return keyed


def assert_enablable(policy):
    """Refuse an opt-in which would enable a policy that takes nothing back.

    Two answers are refused because honouring them would report a green run for
    no work: a policy whose decision of #1497 is still open (an operator opts a
    reviewed policy in, they do not answer a normative question of the epic by
    typing a flag), and a policy which names neither an age nor a cap.

    Raises:
        RetentionPolicyError: the opt-in is refused, with the reason
    """
    if policy.decision_gate is not None:
        raise RetentionPolicyError(
            f"policy {policy.id} is gated by an unanswered decision of "
            f"#1497 ({policy.decision_gate}); it stays preview-only")
    if not policy.is_destructive:
        raise RetentionPolicyError(
            f"policy {policy.id} names neither an age nor a cap, so enabling "
            "it would take nothing back")


#: the provisional bounds #1497 gives an audit trail, until an operator decides
#: otherwise: 365 days of versions, the newest 100 of a record always kept, and
#: the newest 2 of them protected by the floor as well as by the cap.
HISTORY_MAX_AGE_DAYS = 365
HISTORY_MAX_PER_SCOPE = 100
HISTORY_PROTECTED_MIN = 2

_SNAKE = re.compile(r"(?<!^)(?=[A-Z])")


def _history_policy(model_name, notes):
    """One audit trail entry of #1502, in the one reviewed shape they share.

    The fourteen generated ``Historical*`` tables of the tracked domain models
    (services and elements, map contexts, metadata records, harvesting jobs)
    are the same dataset decided as a whole: one selection method,
    ``for_retention`` of
    :class:`extras.models.RetentionEligibleHistoricalModel`, holds what the
    bounds may not reach — the oldest rows of a record's chain (its creation,
    from which the creator attribution and the first state are read) and the
    newest ones (the floor; for a deleted record the tombstone row). What
    differs per table is only the name and the ``notes``, so the shared shape
    is written exactly once here rather than fourteen times.

    Every entry ships **disabled**: preview-only until the operator opts in
    (#1497), which needs both ``RETENTION_CLEANUP_ENABLED`` and the entry's
    own ``enabled``. The governance histories of ``accounts`` (#741 — roles
    and their permissions) are deliberately absent: an answer to "who decided
    this?" is not thinning material, and #741 owns any policy over them.

    Args:
        model_name (str): the generated history model, e.g.
            ``HistoricalWebMapService``.
        notes (str): what an operator must know about this table beyond the
            shared semantics.

    Returns:
        RetentionPolicy: the entry, ready for the registry tuple.
    """
    snake = "_".join(_SNAKE.split(model_name)).lower()
    # the key an operator types names the record, not the generated class
    # twice: ``history_web_map_service`` for the audit trail of a WMS
    key = snake.removeprefix("historical_")
    return RetentionPolicy(
        id=f"history_{key}",
        dataset_id=snake,
        app_label="registry", model_name=model_name,
        time_field="history_date",
        # the copy of the owner's primary key which every row of a chain
        # carries — NOT history_id, which is the primary key of the audit row
        # itself and would make every row its own scope
        scope_field="id",
        selection_method="for_retention",
        enabled=False,
        max_age_days=HISTORY_MAX_AGE_DAYS,
        max_per_scope=HISTORY_MAX_PER_SCOPE,
        protected_min=HISTORY_PROTECTED_MIN,
        protected_dependencies=(
            "registry.HistoricalRecordMixin.history_type '+': the creation "
            "row carries the creator attribution and the first state readers "
            "name — the baseline hold of for_retention keeps the oldest rows "
            "of every chain whatever the bounds decide (#1502)",
            "the newest rows of a chain: the floor keeps them, and for a "
            "deleted record the tombstone row is the newest one — its last "
            "state and the moment it went",
        ),
        ordering_notes="ordered by history_date, written once when the audit "
                       "row was inserted and never rewritten, and by "
                       "history_id for the stable tie-break the changelog "
                       "itself uses",
        decision_gate=None,
        notes=notes,
    )


_HISTORY_NOTES = (
    "preview-only until the operator opts in (#1497): RETENTION_CLEANUP_ENABLED "
    "plus this entry's own enabled; the baseline hold of for_retention keeps "
    "the creation row and the floor keeps the newest rows, so a chain can only "
    "be thinned in the middle"
)


def _history_notes(extra):
    """The shared history note plus what one table adds to it."""
    return f"{_HISTORY_NOTES}; {extra}"


#: every retention policy of the deployment, in registry order.
#:
#: An entry is reviewed content: the pull request which adds or changes one IS
#: the review, exactly as #1498 states for the inventory, which is why this is a
#: plain module-level tuple and not something loaded at runtime. Two invariants
#: hold over it and ``tests.django.system.test_retention_policies`` asserts
#: both: every policy validates against the model it names, and every policy
#: which could delete names the selection method of that model — so a policy
#: without a domain owner for its guards cannot be added.
#:
#: Every shipped entry is **preview-only**: #1499 establishes the machinery,
#: the domain issues (#1502 – #1506) own the policies of their own datasets, and
#: #1508 migrates the housekeeping which already exists. What is registered here
#: is one dataset of this app's own telemetry, one whose decision #1498 leaves
#: open, and the fourteen audit trails of #1502 — the services and elements, map
#: contexts, metadata records and harvesting jobs whose version rows the bounds
#: may thin in the middle while the selection method holds first and last.
RETENTION_POLICIES = (
    RetentionPolicy(
        id="celery_task_attempts",
        dataset_id="celery_task_attempt",
        app_label="system", model_name="CeleryTaskAttempt",
        time_field="recorded_at",
        scope_field="queue",
        selection_method="for_retention",
        # disabled on purpose: the sweep of #1330 already bounds this table and
        # #1508 owns moving it. This entry is the reviewed target that move has,
        # and the registry's demonstration that the contract works on a table
        # with no foreign keys of its own.
        enabled=False,
        max_age_days=14,
        max_per_scope=200_000,
        protected_min=100,
        protected_dependencies=(
            "system.CeleryTaskAttempt.outcome:an attempt which never reported "
            "an end is the open question of #1330, not retention material — "
            "the abandon sweep of system.tasks decides it, never a policy",
            "system/capacity_snapshot.py:the #1326 snapshot aggregates the "
            "recent window of these rows, so the floor keeps that window "
            "answerable whatever the cap says",
        ),
        ordering_notes="ordered by recorded_at, the moment the row was "
                       "written, and by pk; started_at is the moment the "
                       "attempt ran and an abandoned row may never get an end "
                       "at all, so the write time is the stable one",
        decision_gate=None,
        notes="duplicates the sweep of system.tasks."
              "bound_task_attempt_samples as a TARGET only: enabling this while "
              "that beat row still fires is the parallel source of truth #1508 "
              "exists to avoid, which is why the entry ships disabled",
    ),
    RetentionPolicy(
        id="harvesting_logs",
        dataset_id="harvesting_log",
        app_label="registry", model_name="HarvestingLog",
        time_field="timestamp",
        scope_field="harvesting_job",
        selection_method="for_retention",
        enabled=False,
        max_age_days=30,
        max_per_scope=1000,
        protected_min=10,
        protected_dependencies=(
            "registry.HarvestingLog.level:an ERROR or FATAL line is the trace "
            "of a failed harvest, and registry/querys/alerts.py reads the "
            "ERROR lines of the newest run of a catalogue for its alert",
            "registry.HarvestingLog.kind:the short-page lines are what makes a "
            "run read as an incomplete snapshot (#690), so they are the "
            "removal-detection evidence of #1498 and stay",
            "registry.HarvestingJob.phase:a log of a run which has not closed "
            "is live work, and ABORT (4711) is the request to stop rather "
            "than a closed phase",
            "registry.HarvestingLog.extented_description:a row which still "
            "names a stored file is file lifecycle work, which #1501 owns — "
            "the guard holds those rows until then",
        ),
        ordering_notes="ordered by the row's own timestamp, which is written "
                       "when the line happens, and by pk",
        decision_gate="whether an error log is audit evidence (#1498 declares "
                      "the same gate). The guards of the selection method already "
                      "exclude every line which names a problem, which is what "
                      "letting the routine INFO lines of a closed run age out "
                      "would rest on — and that reading is #1503's to make",
        notes="the age is #1497's provisional 30 d and the cap bounds one "
              "run's log, which a chatty catalogue can make longer than the "
              "retention window is worth",
    ),
    # the audit trails of #1502 — the fourteen tracked domain models, one
    # entry each, all sharing the reviewed shape of :func:`_history_policy`
    _history_policy(
        "HistoricalWebMapService",
        "the creator attribution and the first published state of a service "
        "are read from the oldest rows of its chain, which the baseline hold "
        "of for_retention keeps whatever the bounds decide"),
    _history_policy(
        "HistoricalWebFeatureService",
        "the creator attribution and the first published state of a service "
        "are read from the oldest rows of its chain, which the baseline hold "
        "of for_retention keeps whatever the bounds decide"),
    _history_policy(
        "HistoricalCatalogueService",
        "the creator attribution and the first published state of a service "
        "are read from the oldest rows of its chain, which the baseline hold "
        "of for_retention keeps whatever the bounds decide"),
    _history_policy(
        "HistoricalLayer",
        "the changelog of an update job counts the added layers on this "
        "trail's creation rows, and the creation row of a layer is its "
        "first state — both under the baseline hold"),
    _history_policy(
        "HistoricalFeatureType",
        "the creator attribution and the first state of a feature type are "
        "read from the oldest rows of its chain, which the baseline hold of "
        "for_retention keeps whatever the bounds decide"),
    _history_policy(
        "HistoricalMapContext",
        "a context is a versioned document; the creation row of a chain is "
        "the only record of who published it first, held by the baseline"),
    _history_policy(
        "HistoricalMapContextLayer",
        "the creation row of an element chain is its first state, held by "
        "the baseline of for_retention"),
    _history_policy(
        "HistoricalMapContextEntry",
        "the creation row of an element chain is its first state, held by "
        "the baseline of for_retention"),
    _history_policy(
        "HistoricalMapContextOffering",
        "the creation row of an element chain is its first state, held by "
        "the baseline of for_retention"),
    _history_policy(
        "HistoricalMapContextOperation",
        "the creation row of an element chain is its first state, held by "
        "the baseline of for_retention"),
    _history_policy(
        "HistoricalDatasetMetadataRecord",
        "a row which names a stored xml document registers its deletion "
        "intent with the row in the same transaction (#1501); the rows of a "
        "record which still stands keep referencing the file there, so the "
        "bytes only go once no row claims them"),
    _history_policy(
        "HistoricalServiceMetadataRecord",
        "a row which names a stored xml document registers its deletion "
        "intent with the row in the same transaction (#1501); the rows of a "
        "record which still stands keep referencing the file there, so the "
        "bytes only go once no row claims them"),
    _history_policy(
        "HistoricalApplicationMetadataRecord",
        "a row which names a stored xml document registers its deletion "
        "intent with the row in the same transaction (#1501); the rows of a "
        "record which still stands keep referencing the file there, so the "
        "bytes only go once no row claims them"),
    _history_policy(
        "HistoricalHarvestingJob",
        "the job reads its run start from the oldest row of its own trail "
        "where the live row no longer carries one, which the baseline hold "
        "covers; the log lines of a run are the harvesting_logs dataset "
        "above, not this trail"),
    # the security proxy log trio of #1506: one policy family per level of
    # the chain analysis -> response -> request, one concrete model per
    # service type. The registry order is the deletion order — an analysis
    # is a leaf, a response holds its analysis and a request holds its
    # response under PROTECT — and the guards of each family's selection
    # method hold the child side too, so every one of these is safe while it
    # is the ONLY one enabled. All six ship disabled behind the audit and
    # privacy decision of #1506; the raw payload TTL they respect is owned by
    # the body purge, not by them, and their guards keep that promise true
    # whatever age an operator narrows one of them to.
    RetentionPolicy(
        id="security_proxy_wms_analyzed_responses",
        dataset_id="security_proxy_wms_analyzed_response",
        app_label="registry", model_name="WebMapServiceAnalyzedResponseLog",
        time_field="response__request__timestamp",
        scope_field=None,
        selection_method="for_retention",
        enabled=False,
        max_age_days=90,
        max_per_scope=None,
        protected_min=10,
        protected_dependencies=(
            "registry.AnalyzedResponseLog:the analyzed row is the leaf of "
            "the proxy log chain — nothing references it, so this policy "
            "alone never deletes against a PROTECT and the registry fires "
            "it first",
            "registry.HttpResponseLog.retention_hold:the counts belong to "
            "their response, and an audit hold on that response holds them "
            "with it",
            "registry.HttpRequestLog.retention_hold:an audit hold on the "
            "request holds the whole exchange, counts included",
        ),
        ordering_notes="ordered by the timestamp of the request behind the "
                       "response — the moment the exchange happened, over "
                       "two joins — and by pk; the analyzed row carries no "
                       "timestamp of its own",
        decision_gate=SECURITY_PROXY_DECISION_GATE,
        notes="the age is #1506's provisional 90 d; the raw content under "
              "such a row went earlier under the body purge, so what ages "
              "out here is the count of an exchange whose payload was "
              "already gone",
    ),
    RetentionPolicy(
        id="security_proxy_wfs_analyzed_responses",
        dataset_id="security_proxy_wfs_analyzed_response",
        app_label="registry", model_name="WebFeatureServiceAnalyzedResponseLog",
        time_field="response__request__timestamp",
        scope_field=None,
        selection_method="for_retention",
        enabled=False,
        max_age_days=90,
        max_per_scope=None,
        protected_min=10,
        protected_dependencies=(
            "registry.AnalyzedResponseLog:the analyzed row is the leaf of "
            "the proxy log chain, so this policy alone never deletes "
            "against a PROTECT and the registry fires it first",
            "registry.HttpResponseLog.retention_hold:the counts belong to "
            "their response, and an audit hold on that response holds them "
            "with it",
            "registry.HttpRequestLog.retention_hold:an audit hold on the "
            "request holds the whole exchange, counts included",
        ),
        ordering_notes="ordered by the timestamp of the request behind the "
                       "response — the moment the exchange happened, over "
                       "two joins — and by pk; the analyzed row carries no "
                       "timestamp of its own",
        decision_gate=SECURITY_PROXY_DECISION_GATE,
        notes="the age is #1506's provisional 90 d; the WFS analysis counts "
              "feature types and shares the chain and the holds of its WMS "
              "sibling",
    ),
    RetentionPolicy(
        id="security_proxy_wms_responses",
        dataset_id="security_proxy_wms_response",
        app_label="registry", model_name="WebMapServiceHttpResponseLog",
        time_field="request__timestamp",
        scope_field=None,
        selection_method="for_retention",
        enabled=False,
        max_age_days=90,
        max_per_scope=None,
        protected_min=10,
        protected_dependencies=(
            "registry.WebMapServiceAnalyzedResponseLog.response:the "
            "analyzed row is the PROTECTed child of the response, so the "
            "selection holds every response whose analysis still stands "
            "and the child always leaves first",
            "registry/tasks/security.py:async_analyze_log is one plain "
            "message per response with no attempt ledger (#1330), so a "
            "young response still waited an analysis for is live work and "
            "held; past the window a response is judged by what its "
            "analysis left",
            "registry.HttpResponseLog.content:a content still inside its "
            "own raw TTL keeps its row, because the row policy takes the "
            "file with the row through the ledger of #1501 and the raw TTL "
            "is the shorter promise",
            "registry.HttpResponseLog.retention_hold:an audit hold names "
            "the response, its request and their bodies",
        ),
        ordering_notes="ordered by the timestamp of its request, which is "
                       "the moment the exchange happened, and by pk; the "
                       "response row carries no timestamp of its own and "
                       "the join is one row per row",
        decision_gate=SECURITY_PROXY_DECISION_GATE,
        notes="the age is #1506's provisional 90 d, always the longer of the "
              "two promises: the raw content TTL (7 d by default) is kept by "
              "the body purge and enforced by the guards even when an "
              "operator narrows this age below it",
    ),
    RetentionPolicy(
        id="security_proxy_wfs_responses",
        dataset_id="security_proxy_wfs_response",
        app_label="registry", model_name="WebFeatureServiceHttpResponseLog",
        time_field="request__timestamp",
        scope_field=None,
        selection_method="for_retention",
        enabled=False,
        max_age_days=90,
        max_per_scope=None,
        protected_min=10,
        protected_dependencies=(
            "registry.WebFeatureServiceAnalyzedResponseLog.response:the "
            "analyzed row is the PROTECTed child of the response, so the "
            "selection holds every response whose analysis still stands "
            "and the child always leaves first",
            "registry/tasks/security.py:async_analyze_log is one plain "
            "message per response with no attempt ledger (#1330), so a "
            "young response still waited an analysis for is live work and "
            "held; past the window a response is judged by what its "
            "analysis left",
            "registry.HttpResponseLog.content:a content still inside its "
            "own raw TTL keeps its row, because the row policy takes the "
            "file with the row through the ledger of #1501 and the raw TTL "
            "is the shorter promise",
            "registry.HttpResponseLog.retention_hold:an audit hold names "
            "the response, its request and their bodies",
        ),
        ordering_notes="ordered by the timestamp of its request, which is "
                       "the moment the exchange happened, and by pk; the "
                       "response row carries no timestamp of its own and "
                       "the join is one row per row",
        decision_gate=SECURITY_PROXY_DECISION_GATE,
        notes="the age is #1506's provisional 90 d, always the longer of the "
              "two promises: the raw content TTL (7 d by default) is kept by "
              "the body purge and enforced by the guards even when an "
              "operator narrows this age below it",
    ),
    RetentionPolicy(
        id="security_proxy_wms_requests",
        dataset_id="security_proxy_wms_request",
        app_label="registry", model_name="WebMapServiceHttpRequestLog",
        time_field="timestamp",
        scope_field=None,
        selection_method="for_retention",
        enabled=False,
        max_age_days=90,
        max_per_scope=None,
        protected_min=10,
        protected_dependencies=(
            "registry.WebMapServiceHttpResponseLog.request:the response is "
            "the PROTECTed child of the request, so the selection holds "
            "every request whose response still stands and the child "
            "always leaves first — enabling this policy alone simply "
            "deletes nothing until the response policy has drained above it",
            "registry.HttpRequestLog.body:a body still inside its own raw "
            "TTL keeps its row, because the row policy takes the file with "
            "the row through the ledger of #1501 and the raw TTL is the "
            "shorter promise",
            "registry.HttpRequestLog.retention_hold:an audit hold names "
            "the request, its response and their bodies",
        ),
        ordering_notes="ordered by the request's own timestamp, written when "
                       "the proxy answered, and by pk",
        decision_gate=SECURITY_PROXY_DECISION_GATE,
        notes="the age is #1506's provisional 90 d, always the longer of the "
              "two promises: the raw body TTL (7 d by default) is kept by "
              "the body purge and enforced by the guards even when an "
              "operator narrows this age below it",
    ),
    RetentionPolicy(
        id="security_proxy_wfs_requests",
        dataset_id="security_proxy_wfs_request",
        app_label="registry", model_name="WebFeatureServiceHttpRequestLog",
        time_field="timestamp",
        scope_field=None,
        selection_method="for_retention",
        enabled=False,
        max_age_days=90,
        max_per_scope=None,
        protected_min=10,
        protected_dependencies=(
            "registry.WebFeatureServiceHttpResponseLog.request:the "
            "response is the PROTECTed child of the request, so the "
            "selection holds every request whose response still stands and "
            "the child always leaves first — enabling this policy alone "
            "simply deletes nothing until the response policy has drained "
            "above it",
            "registry.HttpRequestLog.body:a body still inside its own raw "
            "TTL keeps its row, because the row policy takes the file with "
            "the row through the ledger of #1501 and the raw TTL is the "
            "shorter promise",
            "registry.HttpRequestLog.retention_hold:an audit hold names "
            "the request, its response and their bodies",
        ),
        ordering_notes="ordered by the request's own timestamp, written when "
                       "the proxy answered, and by pk",
        decision_gate=SECURITY_PROXY_DECISION_GATE,
        notes="the age is #1506's provisional 90 d, always the longer of the "
              "two promises: the raw body TTL (7 d by default) is kept by "
              "the body purge and enforced by the guards even when an "
              "operator narrows this age below it",
    ),
)

_BY_ID = _unique_by_id(RETENTION_POLICIES)

#: the field names of :class:`RetentionPolicy`, read from the dataclass so a new
#: field is narrowed by :func:`resolve_request` without anyone remembering to
#: restate a list
POLICY_FIELDS = tuple(field.name for field in fields(RetentionPolicy))


def policies():
    """Every declared policy, enabled or not.

    Returns:
        tuple[RetentionPolicy]: all of them — a preview which showed only the
            enabled ones could not explain why one is not
    """
    return RETENTION_POLICIES


def policy_ids():
    """The keys an operator may ask for."""
    return tuple(_BY_ID)


def get_policy(policy_id):
    """The policy ``policy_id`` names.

    Raises:
        RetentionPolicyError: no such policy. The message names the keys which
            do exist, because the caller typed one.
    """
    try:
        return _BY_ID[policy_id]
    except KeyError:
        raise RetentionPolicyError(
            f"unknown retention policy {policy_id!r}; known policies: "
            + ", ".join(sorted(_BY_ID))) from None


def enabled_policies():
    """The policies which may delete right now.

    The single answer the executor, the task and the schedule registration all
    agree on, so no consumer can disagree about what is destructive today.
    """
    return tuple(policy for policy in RETENTION_POLICIES if policy.is_enabled)


def validate_registry():
    """Ask every policy to check itself against its model.

    Called before anything runs: a fire which deletes under nineteen of twenty
    reviewed rules because the twentieth is broken is worse than a fire which
    refuses to start.

    Returns:
        list[str]: the problems found, empty when the registry answers
    """
    problems = []
    for policy in RETENTION_POLICIES:
        try:
            policy.validate()
        except RetentionPolicyError as error:
            problems.append(str(error))
    return problems


def resolve_request(policy_id, *, enabled=None, max_age_days=None,
                    max_per_scope=None, protected_min=None):
    """The policy ``policy_id``, narrowed by what an operator asked for.

    The bound arguments of the CLI arrive here and nowhere else. Asking to
    enable a policy which the registry gates, or one which names no bound, is
    refused rather than honoured: ``--enable`` opts a reviewed policy in, it
    does not answer a decision of #1497 on an operator's behalf.

    Returns:
        tuple: (policy, (age days, cap, floor)) — the copy to fire and the
        effective bounds of one fire of it, exactly as :meth:`bounds` answers

    Raises:
        RetentionPolicyError: unknown policy, a refused opt-in, or a policy
            which does not validate
    """
    policy = get_policy(policy_id)
    if enabled is not None and enabled != policy.enabled:
        if enabled:
            assert_enablable(policy)
        policy = policy.narrowed(enabled=enabled)
    policy.validate()
    return policy, policy.bounds(max_age_days=max_age_days,
                                 max_per_scope=max_per_scope,
                                 protected_min=protected_min)
