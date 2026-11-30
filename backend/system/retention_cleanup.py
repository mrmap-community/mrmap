"""The bounded cleanup executor of #1499 — preview first, delete only on request.

One fire of one policy walks one path, and the path is the safety guarantee:

1.  the policy is validated against the model it names — an unvalidated policy
    never runs;
2.  the cutoff is taken **once** and handed to every batch, so the boundary of a
    fire does not move underneath it;
3.  the selection method of the owning model answers candidate ids, in the one
    stable order and bounded by the row budget
    (:mod:`system.retention_selection`);
4.  executing only: those ids are locked with ``select_for_update(skip_locked=
    True)`` **in primary-key order** and re-checked against the domain guards
    inside the same short transaction;
5.  executing only: the surviving ids are deleted by key set, the transaction
    commits, and the next batch begins — so no fire holds a table or a long
    transaction.

The two paths of the issue
##########################

:func:`preview` performs step 3 and nothing after it: no transaction is opened,
nothing is locked, no row is deleted, no task is dispatched. It answers
structured counts, the protection reasons of every guard, the continuation and
the failures — which is what an operator reads before being asked to opt in.
Both paths call the same selection with the same arguments, so a preview which
predicted a different run than it caused is a bug in this module rather than a
surprise for an operator.

:func:`execute` performs all five steps, and refuses any policy the registry
does not deem enabled: an execution never invents a policy any more than a
preview ever deletes.

Two workers and a crash
#######################

The task is a ``SingletonTask``, so beat never stacks two fires of one schedule.
Nothing here relies on that for correctness: a second worker meets rows it
cannot lock, drops them, and what the first worker deleted is gone for both. The
selection is a deterministic function of the database state, so a fire which
dies and is retried continues rather than repeating, and the rows the floor
protects stay protected through any number of restarts.
"""

import time
from collections import OrderedDict

from django.db import DatabaseError, IntegrityError, transaction

from system.retention_policies import (RetentionPolicyError, get_policy,
                                       policies, resolve_cutoff,
                                       validate_registry)
from system.retention_selection import (KEPT_BY_BOUND, RetentionSelection,
                                        RetentionSelectionError)

#: how many distinct guard reasons one summary reports before the rest are
#: folded into one line: a sweep over a dataset with thousands of distinct
#: reasons must not build an unbounded log record. The fold is reported, never
#: silent.
MAX_REASONS_IN_SUMMARY = 25

#: what a summary says about the reasons it folded away
TRUNCATED_REASONS = "(remaining reasons folded)"


class RetentionExecutionError(Exception):
    """A fire which could not be run as asked, as an error to report."""


def _reasons(protected):
    """``protected`` as a summary-safe mapping: bounded, and saying so."""
    if len(protected) <= MAX_REASONS_IN_SUMMARY:
        return dict(protected)
    items = list(protected.items())
    kept = OrderedDict(items[:MAX_REASONS_IN_SUMMARY])
    kept[TRUNCATED_REASONS] = sum(count for _reason, count in
                                  items[MAX_REASONS_IN_SUMMARY:])
    return kept


class _Budget:
    """What one fire may still spend, and whether the clock says stop.

    A budget is asked before every batch, never assumed: a fire which runs out
    of rows, batches or seconds leaves the rest to the next fire instead of
    starting a second concurrent one. That is also why a fire is safe to
    interrupt — running out of budget is the normal case, not a failure.
    """

    def __init__(self, policy):
        self.rows = policy.max_rows_per_run
        self.batches = policy.max_batches_per_run
        self.deadline = time.monotonic() + policy.max_seconds_per_run

    def can_run_another_batch(self):
        return (self.rows > 0 and self.batches > 0
                and time.monotonic() < self.deadline)

    def charge(self, rows):
        self.rows -= rows
        self.batches -= 1


def _summary(policy, cutoff, *, mode, selected, rows_deleted, protected,
             kept_by_bound, scanned, scopes_visited, scopes_total, batches,
             continuation, failures, started, age_days, cap, floor):
    """The structured answer of one policy, as the log line and the CLI print it.

    One builder for both paths on purpose: the counts of a preview and the
    counts of a run have to mean the same thing, and two builders is where that
    equivalence would quietly die.
    """
    return {
        "policy": policy.id,
        "model": policy.label,
        "mode": mode,
        "enabled": policy.is_enabled,
        "skipped": policy.skip_reason(),
        "destructive": policy.is_destructive,
        "cutoff": cutoff.isoformat(),
        "age_days": age_days,
        "max_per_scope": cap,
        "protected_min": floor,
        "selected": selected,
        "would_delete": selected,
        "rows_deleted": rows_deleted,
        "protected": _reasons(protected),
        "protected_total": sum(protected.values()),
        "kept_by_bound": kept_by_bound,
        "kept_reason": KEPT_BY_BOUND,
        "scanned": scanned,
        "scopes_visited": scopes_visited,
        "scopes_total": scopes_total,
        "batches": batches,
        "continuation": continuation,
        "failures": failures,
        "seconds": round(time.monotonic() - started, 3),
    }


def _batch(policy, *, cutoff, age_seconds, cap, floor, limit, scope_offset,
           execute, failures):
    """One bounded batch of one policy: choose, (lock, re-check), delete.

    The two selection calls of an executing batch live inside one
    ``transaction.atomic()`` together with the delete, so the re-check sees
    exactly the rows the delete then takes and no window opens between them.
    ``skip_locked`` is what makes a second worker answer "nothing here" instead
    of waiting: a row another fire is holding is not lost, it is simply not
    this fire's work, and the next fire meets it again.

    Returns:
        tuple: ``(taken, view)`` — the ids the batch may delete and the
        selection whose scope counts describe what the look covered; both are
        the same answer for a preview. ``(None, None)`` when the batch failed,
        which is recorded in ``failures`` and ends this policy's fire, not the
        schedule's.

        ``view`` is the *choosing* pass even for an executing batch, and the
        caller adds its counts once: an executing batch also makes a re-check
        call, which answers ids and no scopes, and adding both would count a
        scope's protection into one fire twice.
    """
    model = policy.model_class()
    selector = getattr(model, policy.selection_method)
    try:
        # the one call both paths share: the choosing pass, which is also the
        # whole of a preview and where the scope bookkeeping of the batch comes
        # from — a re-check answers ids, not scopes
        chosen = selector(cutoff=cutoff, age_seconds=age_seconds, cap=cap,
                          floor=floor, limit=limit,
                          scope_offset=scope_offset)
        if not execute or not chosen.eligible:
            return chosen, chosen
        with transaction.atomic():
            # locked in primary-key order: one global order for every policy
            # and every worker is what keeps two fires from each holding rows
            # the other one waits for
            locked = list(
                model.objects.select_for_update(skip_locked=True)
                .filter(pk__in=list(chosen.eligible))
                .order_by("pk")
                .values_list("pk", flat=True))
            if not locked:
                # every candidate is another fire's work right now: this batch
                # took nothing, and answering ``chosen`` here would have the
                # caller count those ids as deleted
                return RetentionSelection(), chosen
            confirmed = selector(cutoff=cutoff, age_seconds=age_seconds,
                                 cap=cap, floor=floor, pks=locked)
            if not confirmed.eligible:
                return confirmed, chosen
            deleted = model.objects.filter(
                pk__in=list(confirmed.eligible)).delete()
            taken = deleted[1].get(model._meta.label, 0)
            if taken != len(confirmed.eligible):
                failures.append(
                    f"batch deleted {taken} of {len(confirmed.eligible)} "
                    "confirmed rows; a cascade decided differently")
            return confirmed, chosen
    except (DatabaseError, IntegrityError, RetentionPolicyError,
            RetentionSelectionError) as error:
        # the batch's own transaction (if any) is rolled back by the exception,
        # so the rows of a failed batch are all still there: the fire reports
        # the failure and answers nothing taken rather than a partial number
        failures.append(f"{type(error).__name__}: {error}")
        return None, None


def run_policy(policy, *, cutoff=None, execute=False, binds=None):
    """One fire over one policy, as a bounded and structured summary.

    Args:
        policy (RetentionPolicy): the policy to fire; validated here, so no
            caller can reach a policy which does not answer its own contract.
        cutoff (datetime|None): the instant to decide against, taken once and
            handed to every batch.
        execute (bool): delete, rather than only report. Set by
            :func:`execute` and by nothing which calls itself a preview.
        binds (dict|None): the operator's ``max_age_days`` / ``max_per_scope``
            / ``protected_min`` for this fire, handed to
            :meth:`RetentionPolicy.bounds` — which only ever narrows the
            reviewed entry with them.

    Returns:
        dict: the summary of the fire. A policy which fails on its own does not
            raise: the failure is in ``failures``, so one broken dataset cannot
            stop the bounds of the others.
    """
    policy.validate()
    cutoff = resolve_cutoff(cutoff)
    if execute and not policy.is_enabled:
        # the gate is here rather than only in the walk, so no caller can reach
        # a delete under a policy the registry does not deem enabled. A preview
        # is not gated: the counts of a policy which is not allowed to delete
        # are exactly what an operator reads before opting it in.
        return _skipped(policy, cutoff)
    age_days, cap, floor = policy.bounds(**(binds or {}))
    age_seconds = None if age_days is None else age_days * 86400
    budget = _Budget(policy)
    failures = []
    protected = OrderedDict()
    kept_by_bound = 0
    scanned = 0
    scopes_visited = 0
    scopes_total = 0
    selected = 0
    rows_deleted = 0
    batches = 0
    pending = False
    started = time.monotonic()
    # the scope page walks forward while the fire is long: a fire which kept
    # re-looking at the first scopes would never reach the last ones and would
    # report the same page's protection counts once per batch
    scope_offset = 0

    while budget.can_run_another_batch():
        taken, view = _batch(
            policy, cutoff=cutoff, age_seconds=age_seconds, cap=cap,
            floor=floor, limit=min(policy.batch_size, budget.rows),
            scope_offset=scope_offset, execute=execute, failures=failures)
        if view is None:
            break
        batches += 1
        count = len(taken.eligible)
        budget.charge(count)
        selected += count
        rows_deleted += count if execute else 0
        # the selection counts a scope only once it has covered it whole, so
        # these numbers may be added unconditionally and still describe every
        # scope of the table exactly once — and the walk advances by exactly the
        # scopes which were covered, never past one whose counts are missing
        scanned += view.scanned
        scopes_visited += view.scopes_visited
        scopes_total = max(scopes_total, view.scopes_total)
        kept_by_bound += view.kept_by_bound
        for reason, in_count in view.protected.items():
            protected[reason] = protected.get(reason, 0) + in_count
        scope_offset += view.scopes_visited
        pending = view.pending
        if not pending or not execute:
            # a look which did not report ``pending`` covered every scope there
            # is, and a preview takes nothing — so looking at the same page
            # again would answer the same ids a second time. One bounded look is
            # a preview; the walk only goes on where rows actually go away.
            break

    if failures:
        continuation = "failed"
    elif pending or not budget.can_run_another_batch():
        continuation = "continued"
    else:
        continuation = "done"
    return _summary(
        policy, cutoff, mode="execute" if execute else "preview",
        age_days=age_days, cap=cap, floor=floor,
        selected=selected, rows_deleted=rows_deleted,
        protected=protected, kept_by_bound=kept_by_bound,
        scanned=scanned, scopes_visited=scopes_visited,
        scopes_total=scopes_total, batches=batches,
        continuation=continuation, failures=failures, started=started)


def _skipped(policy, cutoff, binds=None):
    """The report of a policy which is not allowed to delete.

    A skipped policy is answered rather than left out: an operator asking "what
    would retention do here?" needs the reason a policy does nothing as much as
    the counts of the ones which do.
    """
    return {
        "policy": policy.id,
        "model": policy.label,
        "mode": "preview",
        "enabled": False,
        "skipped": policy.skip_reason(),
        "destructive": policy.is_destructive,
        "cutoff": cutoff.isoformat(),
        # the bounds a fire of this policy would have used: the same effective
        # numbers ``_summary`` reports, so the two paths of one report never
        # disagree about what a policy allows
        "age_days": policy.bounds(**(binds or {}))[0],
        "max_per_scope": policy.bounds(**(binds or {}))[1],
        "protected_min": policy.bounds(**(binds or {}))[2],
        "selected": 0,
        "would_delete": 0,
        "rows_deleted": 0,
        "protected": {},
        "protected_total": 0,
        "kept_by_bound": 0,
        "kept_reason": KEPT_BY_BOUND,
        "scanned": 0,
        "scopes_visited": 0,
        "scopes_total": 0,
        "batches": 0,
        "continuation": "skipped",
        "failures": [],
        "seconds": 0.0,
    }


def _run(policy_ids, *, cutoff, execute, binds=None):
    """The shared walk of both paths, so they cannot drift apart.

    The cutoff is resolved once for the whole call, so two policies of one fire
    decide against the same instant even when the first of them took minutes.
    """
    problems = validate_registry()
    if problems:
        raise RetentionExecutionError(
            "the retention registry does not answer: " + "; ".join(problems))
    requested = tuple(policy_ids) if policy_ids else tuple(
        policy.id for policy in policies())
    fire_at = resolve_cutoff(cutoff)
    summaries = []
    for policy_id in requested:
        policy = get_policy(policy_id)
        if execute and not policy.is_enabled:
            summaries.append(_skipped(policy, fire_at, binds))
            continue
        summaries.append(run_policy(policy, cutoff=fire_at, execute=execute,
                                    binds=binds))
    return {
        "mode": "execute" if execute else "preview",
        "cutoff": fire_at.isoformat(),
        "registry_problems": problems,
        "policies": summaries,
        "rows_deleted": sum(summary["rows_deleted"] for summary in summaries),
    }


def preview(policy_ids=None, *, cutoff=None, binds=None):
    """What the policies would take, with no mutation of any kind.

    No transaction is opened for writing, nothing is locked, no row is deleted
    and no task is dispatched — the only database work is the reads of the
    domain selection methods. #1499's acceptance asks for a dry run with zero
    writes, and ``tests.django.system.test_retention_cleanup`` holds this
    function to it by running it under a wrapper which fails on any write.

    Args:
        policy_ids (iterable|None): the policies to look at; every declared one
            by default — a disabled policy is previewed too, because its counts
            are what an operator weighs before opting it in, and its ``skipped``
            field explains why it takes nothing.
        cutoff (datetime|None): pin the instant, to answer the same question
            twice and get the same answer.
        binds (dict|None): the operator's bounds, narrowed against the reviewed
            entry by :meth:`RetentionPolicy.bounds` — the same arguments the
            executing path is given, so a preview which predicted a different
            run than it caused is a bug rather than a surprise.

    Returns:
        dict: the mode, the cutoff, one entry per policy and the problems of
            the registry itself.
    """
    return _run(policy_ids, cutoff=cutoff, execute=False, binds=binds)


def execute(policy_ids=None, *, cutoff=None, binds=None):
    """Take back what the enabled policies allow, in bounded batches.

    Reached only from ``system.tasks.run_retention_policies`` and from the
    management command's ``--execute``. A policy the registry does not deem
    enabled is reported as skipped and takes nothing: the switch is the
    registry's decision, never a caller's argument. ``binds`` are the operator's
    bounds and only ever narrow the reviewed entry.
    """
    return _run(policy_ids, cutoff=cutoff, execute=True, binds=binds)
