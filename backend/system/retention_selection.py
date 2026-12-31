"""The eligibility arithmetic every retention policy shares, and nothing else (#1499).

The standard-first decision of #1497 allows shared code only "for proven common
batching/validation" and keeps "eligibility and reference guards with owning
models". This module is that line drawn in code. What is genuinely common to
every policy — *age OR count exceeded, floor and cap, the stable order, the
bounded paging over scopes, the re-check of a locked id set* — lives here as
plain arithmetic over ORM arguments. What belongs to the domain — which rows may
ever go, and which rows a reference, an alert or a live run still needs — is
passed **in** by the selection method of the owning model as a base queryset
plus named guards, and stays where its author and its tests are (#1397).

The proof this helper is allowed to exist is the one #1497 asks for: two
policies (``system.CeleryTaskAttempt`` and ``registry.HarvestingLog``) select on
the same shape — a timestamp, an optional scope column, a cap, a floor and a
set of holds — and writing that resolution twice would give the deployment two
definitions of "over the cap" that can drift apart. Everything policy-specific,
model-specific and guard-specific stays outside it: this module reads no
settings, imports no model, knows no policy, dispatches no task and deletes
nothing. A reviewer who wants to know what a policy takes reads the model's own
selection method, not this file.

The contract a domain selection method implements
##################################################

``Model.<selection_method>(cutoff=, age_seconds=, cap=, floor=, limit=None,
pks=None, scope_offset=0)`` returning a :class:`RetentionSelection`, built from
:func:`select_eligible`. The executor calls it twice per batch and both calls
must stay side-effect free:

*   to **choose** — ``pks=None``: the next ``limit`` candidate ids of the scope
    page starting at ``scope_offset``;
*   to **re-check** — with ``pks`` set to the ids the executor just locked under
    ``select_for_update``: which of them the bounds and the guards still let go,
    against the table as it is now. The lock, the budget and the delete are the
    executor's business; the method only re-answers its own question.

The order is ``(time_field, pk)``, oldest first, everywhere. That single order
is what makes two workers walk the same rows in the same sequence instead of
racing, what makes "keep the newest rows of the scope" independent of insertion
order, and what makes the age-eligible rows a **prefix** — so knowing how many
of them there are is knowing which ones they are, and the ids can come from one
bounded ``LIMIT`` instead of a scan.
"""

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import timedelta

from django.db.models import Count, Min, Q

#: how many scopes one batch of one fire looks at. A scope is the unit the cap
#: and the floor are counted in, so this is also the bound on how many
#: per-scope reads a batch may issue.
DEFAULT_SCOPES_PER_BATCH = 20

#: the newest rows a scope always keeps, whatever a cap says — the same rule
#: :data:`system.retention_policies.ABSOLUTE_MIN_PER_SCOPE` states for a policy
#: entry, repeated here because a selection must not depend on the registry
ABSOLUTE_MIN_PER_SCOPE = 1

#: the reason an operator sees for the rows the cap and the floor kept — a
#: bound, not a protection, and named apart on purpose so a preview cannot
#: report "the floor kept 40 rows" as "40 rows were protected"
KEPT_BY_BOUND = "newest rows of its scope (cap and protected floor)"


class RetentionSelectionError(Exception):
    """A selection which cannot be answered, as an error to report."""


@dataclass(frozen=True)
class RetentionSelection:
    """What one bounded look over one page of scopes answered.

    Attributes:
        eligible (tuple): the primary keys a fire may take, oldest first.
        protected (dict): guard reason to the rows it held back within the
            page — the domain's own words, which is what the preview of #1499
            shows an operator before anyone is asked to enable anything.
        kept_by_bound (int): rows the cap and the protected floor kept.
        scanned (int): rows the page counted.
        scopes_visited (int): scopes the page covered.
        scopes_total (int): scopes with any deletable row at all, the
            denominator the continuation reports to an operator.
        pending (bool): whether the look stopped before the work was done, so
            the next batch or the next fire continues rather than repeats.
    """

    eligible: tuple = ()
    protected: dict = field(default_factory=dict)
    kept_by_bound: int = 0
    scanned: int = 0
    scopes_visited: int = 0
    scopes_total: int = 0
    pending: bool = False

    @property
    def protected_total(self):
        """Rows held back by a domain guard, whatever the reason."""
        return sum(self.protected.values())


def _prefix_length(unprotected, expired, *, cap, floor, bounded_by_age,
                   keep_newest=ABSOLUTE_MIN_PER_SCOPE):
    """How many oldest rows of a scope its two triggers reach.

    One definition of the issue's "age OR count" rule, used by the choosing pass
    and by the re-check alike: two spellings of the same bound is where a policy
    would start answering differently under a lock than it does without one.

    Both numbers are monotone in the size of the scope, so no row changes its
    answer because a newer row appeared in its scope or an older one went away —
    with one exception the re-check exists to close: the reference frame of the
    *newest* rows moves whenever any row goes away, which is why the executor
    asks this function again under its lock.

    ``keep_newest`` is how many newest rows of the table the clamp always
    spares. The default keeps the last row of any table with rows standing,
    which is what the age OR count promise means for a scoped policy. A
    policy without scopes whose fire may empty the table entirely passes
    ``0``: there is no newest-per-scope to spare there, only the rows the
    fire is for.
    """
    # the rows are numbered from the oldest, so the newest ``floor`` of them are
    # the last ``floor`` indices: the age trigger reaches the expired rows which
    # are not in that shielded tail, and the count trigger everything past the
    # newest ``cap``. Both are prefix lengths and both are monotone in the size
    # of the scope, so no row changes its answer because an older row went away;
    # the newest-``floor`` rank is why the executor re-asks this under its lock.
    by_count = 0 if cap is None else max(0, unprotected - cap)
    by_age = (0 if not bounded_by_age
              else min(expired, max(0, unprotected - floor)))
    # and a scope is never emptied whatever the two triggers add up to: its
    # newest rows stay even for a cap of 1 and an age of 0 -- unless the
    # policy fired for the whole table, which asks for no shielded tail
    return min(max(by_count, by_age),
               max(0, unprotected - max(floor, keep_newest)))


def select_eligible(queryset, *, scope_field, time_field, protected=(),
                    cutoff, age_seconds=None, cap=None, floor=0, limit=None,
                    pks=None, scope_offset=0, scopes_per_batch=None,
                    keep_newest=ABSOLUTE_MIN_PER_SCOPE):
    """The ids one policy may take, as far as one bounded look can tell.

    Number the ``np`` rows of a scope which no guard holds by their index from
    the oldest. The eligible set is the **contiguous oldest prefix** of them,
    whose length is the larger of what the two triggers reach::

        by_count = 0              if cap is None else max(0, np - cap)
        by_age   = 0              if age_seconds is None
                                 else min(expired, max(0, np - floor))
        take     = min(max(by_count, by_age),
                       max(0, np - max(floor, keep_newest)))

    ``by_count`` is the cap: everything past the newest ``cap`` rows goes and
    its age is moot. ``by_age`` is the age: of the rows the floor does
    not shield, the expired ones — and because the order is ``(time, pk)``, the
    expired rows are a prefix too, so their union with a prefix is a prefix.
    ``cap=None`` answers "count never bounds", ``age_seconds=None`` answers "age
    never bounds", and the newest ``floor`` rows never go whatever either says
    (#1497: a floor is not a storage cap).

    One aggregate answers ``np``, every guard count and the number of expired
    rows; one bounded ``LIMIT`` read answers the ids. The number of rows a look
    reads therefore follows from the budget it was handed and never from the
    size of a scope — which is what "no unbounded queryset" has to mean here.

    Args:
        queryset (QuerySet): the domain's base — only rows which may ever go.
        scope_field (str|None): column the cap and the floor count within;
            ``None`` answers one scope over the whole table.
        time_field (str): column the age bound and the order read.
        protected (tuple): ``(reason, Q)`` pairs the domain owns; a row matching
            any of them is never eligible and is counted under its reason.
        cutoff (datetime): the single instant this fire decides against.
        age_seconds (int|None): the age bound, ``None`` when age does not bound.
        cap (int|None): newest rows per scope the count protects; ``None`` when
            the count does not bound. Never below one — a scope always keeps a
            row — and never below the floor, which :meth:`RetentionPolicy.bounds`
            guarantees and this function re-checks.
        floor (int): newest rows per scope the protected floor protects.
        limit (int|None): the most ids this look may answer.
        pks (iterable|None): the ids to re-check instead of choosing new ones.
        scope_offset (int): the first scope of the page, in the order the page
            walks them — a scope's oldest row first.
        scopes_per_batch (int|None): how many scopes the page covers.
        keep_newest (int): how many newest rows of the table the clamp always
            spares, by default :data:`ABSOLUTE_MIN_PER_SCOPE`. A policy without
            scopes whose fire may empty the table entirely passes ``0``, since
            there is no per-scope newest row to spare when nothing is scoped.

    Returns:
        RetentionSelection: bounded in every dimension.

    Raises:
        RetentionSelectionError: a call which cannot be answered — no cutoff, a
            cap which would empty a scope, or a negative floor.
    """
    if cutoff is None:
        raise RetentionSelectionError(
            "a selection needs the cutoff it decides against")
    if cap is not None and cap < ABSOLUTE_MIN_PER_SCOPE:
        raise RetentionSelectionError(
            f"a scope always keeps at least {ABSOLUTE_MIN_PER_SCOPE} row(s), "
            f"got a cap of {cap}")
    floor = max(0, int(floor))
    page_size = max(1, int(scopes_per_batch or DEFAULT_SCOPES_PER_BATCH))
    limit = None if limit is None else max(0, int(limit))
    # the age bound as the instant a row must predate: one subtraction per
    # look, so every batch of a fire decides against the same instant
    age_bound = None if age_seconds is None else cutoff - timedelta(
        seconds=age_seconds)

    guards = tuple((str(reason), query) for reason, query in protected)
    # an empty guard set has to exclude nothing, and an empty Q() would exclude
    # everything: an IN over no values is the false condition this needs
    held = Q(pk__in=[])
    for _reason, query in guards:
        held |= query

    if pks is not None:
        return _recheck(queryset, scope_field=scope_field,
                        time_field=time_field, guards=guards, held=held,
                        pks=list(pks), cutoff=cutoff, age_seconds=age_seconds,
                        cap=cap, floor=floor, keep_newest=keep_newest)

    scopes, total_scopes = _scope_page(
        queryset, scope_field=scope_field, time_field=time_field,
        offset=scope_offset, page_size=page_size)
    return _choose(queryset, scope_field=scope_field, time_field=time_field,
                   guards=guards, held=held, age_bound=age_bound,
                   scopes=scopes, scope_offset=scope_offset,
                   total_scopes=total_scopes, cap=cap, floor=floor,
                   limit=limit, keep_newest=keep_newest)


def _choose(queryset, *, scope_field, time_field, guards, held, age_bound,
            scopes, scope_offset, total_scopes, cap, floor, limit,
            keep_newest=ABSOLUTE_MIN_PER_SCOPE):
    """The choosing pass over one page of scopes: ids, and what held them back.

    The body of :func:`select_eligible` once its arguments are settled, kept
    apart because the two answer different questions: that function decides what
    a look is *allowed* to reach, this walks the scopes it was handed.

    Three answers the fire reads together: ``pending`` says this look stopped
    before the work was done, ``counted`` says which scopes its numbers
    describe — so the executor advances past exactly those and no scope is ever
    counted into one fire twice. One pass per fire is the design: a scope left
    behind is the next fire's work, and the next fire finding it again is what
    makes a restart a continuation rather than a repetition.
    """
    eligible = []
    reasons = OrderedDict()
    kept = 0
    scanned = 0
    counted = 0
    pending = total_scopes > scope_offset + len(scopes)

    for scope in scopes:
        if limit is not None and len(eligible) >= limit:
            pending = True
            break
        counts = _scope_counts(queryset, scope_field=scope_field, scope=scope,
                               guards=guards, held=held,
                               time_field=time_field, age_bound=age_bound)
        unprotected = counts["unprotected"]
        take = _prefix_length(
            unprotected, counts.get("expired", 0), cap=cap, floor=floor,
            bounded_by_age=age_bound is not None, keep_newest=keep_newest)
        room = take if limit is None else min(take, limit - len(eligible))
        taken = () if room <= 0 else _oldest(
            queryset, scope_field=scope_field, scope=scope, held=held,
            time_field=time_field, limit=room)
        if len(taken) < take:
            # the look stopped inside this scope because it was told to, not
            # because the scope ran out. Its counts are therefore NOT added: a
            # scope counts into one fire only once it has been covered whole,
            # which is what lets the caller add every answer it gets and still
            # describe each scope exactly once. The rows this batch did take are
            # gone, so the next look of the same page answers less
            pending = True
            eligible.extend(taken)
            break
        counted += 1
        eligible.extend(taken)
        scanned += counts["total"]
        kept += unprotected - take
        for reason, _query in guards:
            if counts[reason]:
                reasons[reason] = reasons.get(reason, 0) + counts[reason]

    return RetentionSelection(
        eligible=tuple(eligible), protected=dict(reasons),
        kept_by_bound=kept, scanned=scanned, scopes_visited=counted,
        scopes_total=total_scopes, pending=pending)


def _recheck(queryset, *, scope_field, time_field, guards, held, pks,
             cutoff, age_seconds, cap, floor,
             keep_newest=ABSOLUTE_MIN_PER_SCOPE):
    """Which of the locked ids the bounds and the guards still release.

    The second call of a batch, made under the row lock. It re-answers *both*
    halves of the decision, because the reference frame of the first one moved:
    the fire which deleted rows since this batch chose them shrank the scopes
    those rows sit in, and a row safely past the cap when it was chosen can by
    now be one of the newest ``floor`` of its scope. Re-answering only the
    guards — the first reading of this function — would have made the protected
    floor a race outcome instead of a guarantee.

    The candidates of a scope are the oldest ``k`` unprotected rows of it as of
    the choosing pass, because both datasets order by a column written when the
    row was created (the ``ordering_notes`` of each registry entry): nothing
    which appeared since sorts before them. Which of the ``k`` still stand is
    therefore a function of two counts, and one aggregate per scope answers it —
    never a scan, and never a read of the whole scope.

    Returns:
        RetentionSelection: the survivors, in the order they were asked for;
            ``kept_by_bound`` counts what the bound keeps of every scope it
            covers whole — the rows of the scope outside the eligible prefix,
            the protected ones among them —, ``protected`` the rows a guard now
            holds.
    """
    if not pks:
        return RetentionSelection()
    wanted = queryset.filter(pk__in=list(pks))
    age_bound = (None if age_seconds is None
                 else cutoff - timedelta(seconds=age_seconds))
    # ordered the way the choosing pass ordered them, because "the first
    # ``take`` of the candidates" is only the surviving prefix if the candidates
    # are ranked: an unordered read here would let PostgreSQL answer the locked
    # ids in any order and the wrong subset of a scope would survive
    scope_column = scope_field if scope_field is not None else "pk"
    rows = list(wanted.order_by(time_field, "pk")
                .values_list("pk", scope_column))
    if scope_field is None:
        # one scope for the whole table: the second column was only there to
        # give the read its rank
        rows = [(pk, None) for pk, _rank in rows]
    # a row which became protected in between (it named a file, its run left its
    # terminal phase) is out of the ranking before it is compared to it: the
    # choosing pass ranked the free rows, and only free rows may survive
    still_free = set(wanted.exclude(held).values_list("pk", flat=True))

    # every scope an asked row sits in is re-answered, not only the scopes which
    # still have a free asked row: a scope whose asked rows all became protected
    # in between is exactly the race the re-check exists to close, and skipping
    # its counts would hide the very protection the preview reports
    candidates = OrderedDict()
    for pk, scope in rows:
        in_scope = candidates.setdefault(scope, [])
        if pk in still_free:
            in_scope.append(pk)

    allowed = set()
    protected = {}
    scanned = 0
    kept = 0
    for scope, in_scope in candidates.items():
        counts = _scope_counts(queryset, scope_field=scope_field, scope=scope,
                               guards=guards, held=held,
                               time_field=time_field, age_bound=age_bound)
        unprotected = counts["unprotected"]
        scanned += counts["total"]
        for reason, _query in guards:
            if counts[reason]:
                protected[reason] = protected.get(reason, 0) + counts[reason]
        take = _prefix_length(
            unprotected, counts.get("expired", 0), cap=cap, floor=floor,
            bounded_by_age=age_bound is not None, keep_newest=keep_newest)
        # the candidates are the oldest of their scope, so the first ``take`` of
        # them are exactly the ones still inside the prefix
        allowed.update(in_scope[:take])
        # what the bound keeps is the whole scope minus the prefix, not merely
        # the asked rows outside it: the rows of the scope which were not asked
        # about are kept by the very same bound, and a re-check which counted
        # only the asked ones would report a scope the choosing pass said it
        # keeps as keeping nothing
        kept += max(0, counts["total"] - take)
    return RetentionSelection(
        eligible=tuple(pk for pk in pks if pk in allowed),
        protected=protected,
        kept_by_bound=kept,
        scanned=scanned)


def _scope_page(queryset, *, scope_field, time_field, offset, page_size):
    """The scopes one look covers, oldest first, and how many there are.

    Ordered by the age of a scope's oldest row rather than by the scope column
    or by arrival: a bounded look takes back what has waited longest, and a
    scope id says nothing about age. The order is still one the workers share —
    the scope column breaks a tie between two scopes of the same age, so a
    second worker meets the page the first is locking instead of choosing a
    different one and both deleting into each other's work. Enumerated over
    **all** rows rather than the free ones: a scope whose every row a guard
    holds is still a scope, and leaving it out would hide exactly the protection
    counts the preview exists to report. One aggregate answers the page; the
    grouping is over scopes, never over rows.
    """
    if scope_field is None:
        return [None], 1
    total = (queryset.values_list(scope_field, flat=True)
             .distinct().count())
    # the default ordering of the model would join into the grouping, so it is
    # dropped before the aggregation; the grouping already answers one row per
    # scope, which is why no distinct is needed on top of it
    grouped = (queryset.order_by().values(scope_field)
               .annotate(oldest=Min(time_field)))
    page = [row[scope_field] for row in
            grouped.order_by("oldest", scope_field)
            [offset:offset + page_size]]
    return page, total


def _scope_counts(queryset, *, scope_field, scope, guards, held,
                  time_field, age_bound):
    """The row counts of one scope — total, per guard, expired — in one aggregate.

    One ``COUNT(*) FILTER`` read answers the cap question, the floor question,
    the age question and every reason the preview reports, so the numbers a fire
    reports cost it a statement and not a pass over the data. The expired count
    is what makes the id read a bounded ``LIMIT``: the age-eligible rows are a
    prefix of the ordered scope, so knowing how many they are is knowing which
    ones they are.
    """
    filters = {} if scope_field is None else {scope_field: scope}
    aggregates = {"total": Count("pk"),
                  "unprotected": Count("pk", filter=~held)}
    if age_bound is not None:
        # ``__lt`` answers false for a null moment: an unknown time is never
        # past an age bound
        aggregates["expired"] = Count(
            "pk", filter=Q(**{f"{time_field}__lt": age_bound}) & ~held)
    # the reasons are sentences for an operator and a column alias may not
    # contain spaces or colons, so the guards aggregate under positional
    # aliases and are mapped back to their wording below — the wording an
    # operator reads stays the domain's own
    for index, (_reason, query) in enumerate(guards):
        aggregates[f"guard_{index}"] = Count("pk", filter=query)
    row = queryset.filter(**filters).aggregate(**aggregates)
    counts = {key: value or 0 for key, value in row.items()}
    for index, (reason, _query) in enumerate(guards):
        counts[reason] = counts.pop(f"guard_{index}")
    return counts


def _oldest(queryset, *, scope_field, scope, held, time_field, limit):
    """The ids of the oldest ``limit`` rows of one scope which no guard holds.

    A projection over the primary key with a ``LIMIT``: never model instances,
    never a whole scope, and in exactly the ordering the executor locks in.
    """
    filters = {} if scope_field is None else {scope_field: scope}
    return list(
        queryset.exclude(held).filter(**filters)
        .order_by(time_field, "pk")
        .values_list("pk", flat=True)[:limit])
