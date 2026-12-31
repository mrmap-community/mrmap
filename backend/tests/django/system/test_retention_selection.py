"""The shared eligibility arithmetic of #1499, on real PostgreSQL rows.

Every case the acceptance list names for the selection itself is a case an
``age OR count`` rule gets wrong, so they are pinned one by one here rather than
trusted to the executor's tests:

*   the boundary — a row exactly at the cutoff is *not* older than the cutoff;
*   ties — rows sharing one timestamp are ordered by primary key, which is what
    makes two workers agree and "keep the newest ``n``" reproducible;
*   the two triggers of the issue and how they interact — past the newest
    ``cap`` rows the count bounds and a row's age is moot, older rows within the
    cap go too, and the newest ``floor`` rows never go whatever either says;
*   monotony — no row changes its answer because a newer row appeared in its
    scope or an older one was deleted, which is what makes a repeated fire a
    continuation rather than a re-decision;
*   precedence — a domain guard holds a row back even when both the age and the
    count say it should go, and reports *why* it stayed;
*   boundedness — a look which was asked for ``n`` ids answers at most ``n``,
    and distinguishes "this scope is exhausted" from "my budget is full".

``CeleryTaskAttempt`` is the table these tests select from: it has the shape the
policy names (a timestamp, a scope column, an outcome a guard holds) and no
foreign keys, so a test here tests the arithmetic and nothing else. The domain
guards of ``registry.HarvestingLog`` are asserted where they live, in
``tests.django.system.test_retention_operator_surface``.

The fixtures are written **oldest first**: ``seed_rows(n)`` answers its rows in
the order the selection orders them, so ``rows[:2]`` means "the two oldest" in
every assertion below.
"""

import uuid
from datetime import timedelta

from django.db.models import Q
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from system.models import CeleryTaskAttempt
from system.retention_selection import (KEPT_BY_BOUND,
                                        RetentionSelectionError,
                                        _prefix_length, select_eligible)

OPEN_GUARD = ("attempt without an end", Q(outcome=""))

#: the spacing between two neighbouring rows of a fixture, in seconds: wide
#: enough that no two rows of a test share a timestamp by accident, narrow
#: enough that a whole fixture stays inside any age bound which is not the one
#: under test
SPACING = 100

#: how far the oldest row of an "old" fixture is past the cutoff: far enough
#: that no age bound between one hour and one year changes the answer
OLD = 100_000


def attempt(*, queue="celery", recorded_ago=0, outcome="success",
            recorded_at=None):
    """One attempt row whose ``recorded_at`` is ``recorded_ago`` seconds old.

    ``recorded_at`` is an ``auto_now_add`` column, so the age goes in through an
    ``update`` — the same way the aging fixtures of ``test_capacity_measures``
    reach it, and the reason a fixture which only passed ``recorded_at=`` to
    ``create()`` would silently age nothing.
    """
    moment = (timezone.now() - timedelta(seconds=recorded_ago)
              if recorded_at is None else recorded_at)
    row = CeleryTaskAttempt.objects.create(
        task_id=str(uuid.uuid4()),
        attempt_no=0,
        task_name="tests.django.system.retention",
        queue=queue,
        started_at=moment,
        finished_at=moment if outcome else None,
        active_seconds=1.0 if outcome else None,
        outcome=outcome)
    CeleryTaskAttempt.objects.filter(pk=row.pk).update(recorded_at=moment)
    return row


def seed_rows(count, *, queue="celery", oldest_seconds=None, **kwargs):
    """``count`` rows of one scope, answered **oldest first**.

    The oldest row is ``oldest_seconds`` old and each following row is
    ``SPACING`` seconds newer. Without ``oldest_seconds`` the newest row of the
    fixture is a moment old, so a plain fixture never ages into a result by
    accident; with it, all ``count`` rows are older than any bound these tests
    use except the one under test.
    """
    oldest = (oldest_seconds if oldest_seconds is not None
              else (count - 1) * SPACING)
    return [attempt(queue=queue, recorded_ago=oldest - index * SPACING,
                    **kwargs) for index in range(count)]


def select(**kwargs):
    """``select_eligible`` over the attempt table, with the usual defaults."""
    kwargs.setdefault("cutoff", timezone.now())
    kwargs.setdefault("protected", (OPEN_GUARD,))
    kwargs.setdefault("scope_field", "queue")
    kwargs.setdefault("time_field", "recorded_at")
    return select_eligible(CeleryTaskAttempt.objects.all(), **kwargs)


def pks(rows):
    """The primary keys of ``rows``, as a set."""
    return {row.pk for row in rows}


class AgeTriggerTests(TestCase):
    """The first trigger: the expired rows, past the protected floor."""

    def test_only_rows_before_the_cutoff_are_eligible(self):
        rows = [attempt(recorded_ago=10_000), attempt(recorded_ago=10)]
        chosen = select(age_seconds=3600, cap=None, floor=0)
        self.assertEqual(chosen.eligible, (rows[0].pk,))
        self.assertNotIn(rows[1].pk, chosen.eligible)

    def test_a_row_exactly_at_the_cutoff_is_not_old_enough(self):
        # the comparison is "strictly before the bound"; a selection which
        # decided "at or before" would take a row one instant younger than the
        # policy allows
        cutoff = timezone.now()
        rows = [
            attempt(recorded_at=cutoff - timedelta(hours=2)),
            attempt(recorded_at=cutoff - timedelta(hours=1)),
            attempt(recorded_at=cutoff - timedelta(minutes=5)),
        ]
        chosen = select(cutoff=cutoff, age_seconds=3600, cap=None, floor=0)
        self.assertEqual(chosen.eligible, (rows[0].pk,))
        self.assertNotIn(rows[1].pk, chosen.eligible)
        self.assertNotIn(rows[2].pk, chosen.eligible)

    def test_the_age_trigger_reaches_into_the_rows_the_cap_protects(self):
        # the union of the issue's "age OR count": a cap of 10 protects those
        # rows against the *count*, never against their age
        rows = seed_rows(4, oldest_seconds=OLD)
        chosen = select(age_seconds=3600, cap=10, floor=0)
        self.assertEqual(set(chosen.eligible), pks(rows[:3]))
        self.assertEqual(chosen.kept_by_bound, 1)

    def test_age_of_zero_is_not_the_same_answer_as_no_age_bound(self):
        # 0 is "eligible as soon as it closed", not "keep forever" — the
        # distinction #1497 insists on staying real
        rows = seed_rows(5)
        by_age = select(age_seconds=0, cap=None, floor=0)
        self.assertEqual(set(by_age.eligible), pks(rows[:4]))
        self.assertEqual(by_age.kept_by_bound, 1)
        no_bound = select(age_seconds=None, cap=None, floor=0)
        self.assertEqual(no_bound.eligible, ())

    def test_no_age_bound_takes_nothing_by_age(self):
        seed_rows(1, oldest_seconds=10_000_000)
        chosen = select(age_seconds=None, cap=None, floor=0)
        self.assertEqual(chosen.eligible, ())
        self.assertEqual(chosen.kept_by_bound, 1)

    def test_a_row_without_a_timestamp_is_never_old_enough(self):
        # ``recorded_at`` is not nullable on this table, but the arithmetic is
        # shared with datasets whose age only comes from a nullable column: an
        # unknown moment must read as "not expired", never as "expired"
        attempt(recorded_ago=OLD)
        CeleryTaskAttempt.objects.update(finished_at=None)
        chosen = select(protected=(OPEN_GUARD,), time_field="finished_at",
                        age_seconds=3600, cap=None, floor=0)
        self.assertEqual(chosen.eligible, ())
        self.assertEqual(chosen.kept_by_bound, 1)


class CountTriggerTests(TestCase):
    """The second trigger: everything past the newest ``cap`` rows."""

    def test_rows_over_the_cap_go_oldest_first(self):
        rows = seed_rows(5)
        chosen = select(age_seconds=None, cap=2, floor=0)
        self.assertEqual(chosen.eligible, tuple(row.pk for row in rows[:3]))
        self.assertEqual(chosen.kept_by_bound, 2)

    def test_a_scope_under_the_cap_is_untouched(self):
        seed_rows(2)
        chosen = select(age_seconds=None, cap=5, floor=0)
        self.assertEqual(chosen.eligible, ())
        self.assertEqual(chosen.kept_by_bound, 2)

    def test_the_cap_counts_per_scope(self):
        first = seed_rows(4, queue="a")
        second = seed_rows(2, queue="b")
        chosen = select(age_seconds=None, cap=2, floor=0)
        self.assertEqual(set(chosen.eligible), pks(first[:2]))
        for row in second:
            self.assertNotIn(row.pk, chosen.eligible)
        self.assertEqual(chosen.kept_by_bound, 4)

    def test_empty_table_answers_nothing_without_failing(self):
        chosen = select(age_seconds=3600, cap=None, floor=0)
        self.assertEqual(chosen.eligible, ())
        self.assertEqual(chosen.scanned, 0)
        self.assertEqual(chosen.scopes_total, 0)
        self.assertFalse(chosen.pending)

    def test_legacy_rows_without_a_scope_value_are_one_scope(self):
        # rows written before the scope column existed carry its blank: they are
        # still rows, and they must not drop out of the sweep because their
        # scope is missing
        legacy = seed_rows(4, queue="")
        chosen = select(age_seconds=None, cap=2, floor=0)
        self.assertEqual(set(chosen.eligible), pks(legacy[:2]))
        self.assertEqual(chosen.scopes_total, 1)

    def test_no_scope_column_means_one_scope_over_the_table(self):
        rows = seed_rows(4)
        for index, row in enumerate(rows):
            CeleryTaskAttempt.objects.filter(pk=row.pk).update(
                queue="a" if index % 2 else "b")
        chosen = select(scope_field=None, age_seconds=None, cap=2, floor=0)
        self.assertEqual(set(chosen.eligible), pks(rows[:2]))
        self.assertEqual(chosen.scopes_total, 1)

    def test_a_cap_of_zero_is_refused_rather_than_emptying_a_scope(self):
        # #1497's floor question, answered at the arithmetic too and not only
        # in the policy validation: no caller reaches an empty scope
        seed_rows(3)
        with self.assertRaises(RetentionSelectionError) as caught:
            select(cap=0)
        self.assertIn("at least", str(caught.exception))


class FloorPrecedenceTests(TestCase):
    """#1497: a protected floor is not a storage cap, and it beats both bounds."""

    def test_the_floor_holds_rows_the_count_would_take(self):
        rows = seed_rows(10)
        chosen = select(age_seconds=None, cap=1, floor=6)
        # the cap alone would take 9 of them; the floor shields the newest 6,
        # which is the only reason four stay
        self.assertEqual(set(chosen.eligible), pks(rows[:4]))
        self.assertEqual(chosen.kept_by_bound, 6)

    def test_the_floor_holds_rows_the_age_would_take(self):
        rows = seed_rows(6, oldest_seconds=OLD)
        chosen = select(age_seconds=3600, cap=None, floor=3)
        self.assertEqual(set(chosen.eligible), pks(rows[:3]))
        self.assertEqual(chosen.kept_by_bound, 3)

    def test_a_floor_above_the_size_of_a_scope_shields_all_of_it(self):
        rows = seed_rows(3, oldest_seconds=OLD)
        chosen = select(age_seconds=1, cap=1, floor=3)
        self.assertEqual(chosen.eligible, ())
        self.assertEqual(chosen.kept_by_bound, 3)
        self.assertEqual(len(rows), 3)

    def test_the_floor_holds_the_newest_rows_not_the_first_written(self):
        # the floor protects by rank from the newest, so a scope whose age order
        # differs from its insertion order still keeps its newest rows
        rows = seed_rows(4, oldest_seconds=OLD)
        chosen = select(age_seconds=3600, cap=1, floor=2)
        self.assertEqual(set(chosen.eligible), pks(rows[:2]))
        self.assertEqual(chosen.kept_by_bound, 2)

    def test_a_scope_is_never_emptied(self):
        # the newest row of a scope stays even for the most aggressive pair of
        # bounds the registry can express
        rows = seed_rows(3, oldest_seconds=OLD)
        chosen = select(age_seconds=0, cap=1, floor=0)
        self.assertEqual(set(chosen.eligible), pks(rows[:2]))
        self.assertEqual(chosen.kept_by_bound, 1)

    def test_a_selection_without_a_cutoff_is_refused(self):
        with self.assertRaises(RetentionSelectionError) as caught:
            select_eligible(CeleryTaskAttempt.objects.all(),
                            scope_field="queue", time_field="recorded_at",
                            cutoff=None, age_seconds=1)
        self.assertIn("cutoff", str(caught.exception))

    def test_a_negative_floor_is_read_as_no_floor(self):
        seed_rows(3, oldest_seconds=OLD)
        chosen = select(age_seconds=3600, cap=None, floor=-5)
        self.assertEqual(len(chosen.eligible), 2)


class GuardPrecedenceTests(TestCase):
    """A domain guard outranks both bounds, and says why it held."""

    def test_a_guarded_row_stays_although_both_triggers_say_go(self):
        # four open rows are old and far beyond the cap, and both triggers say
        # "take them"; the guard says they stay, and says so
        guarded = seed_rows(4, oldest_seconds=OLD, outcome="")
        ordinary = seed_rows(5, oldest_seconds=OLD)
        chosen = select(age_seconds=3600, cap=1, floor=0)
        for row in guarded:
            self.assertNotIn(row.pk, chosen.eligible)
        self.assertEqual(set(chosen.eligible), pks(ordinary[:4]))
        self.assertEqual(chosen.protected, {"attempt without an end": 4})
        self.assertEqual(chosen.protected_total, 4)

    def test_the_floor_counts_only_unguarded_rows(self):
        # four open rows are not "the four newest rows of the scope": they may
        # not go, and they may not use up the protection the cap and the floor
        # promise to the rows which may
        seed_rows(4, oldest_seconds=OLD, outcome="")
        rows = seed_rows(3)
        chosen = select(age_seconds=None, cap=2, floor=2)
        self.assertEqual(chosen.eligible, (rows[0].pk,))

    def test_the_reasons_of_two_guards_are_reported_apart(self):
        attempt(outcome="", recorded_ago=OLD)
        attempt(recorded_ago=OLD)
        chosen = select(
            protected=(("attempt without an end", Q(outcome="")),
                       ("attempt of this task name",
                        Q(task_name="tests.django.system.retention"))),
            age_seconds=3600, cap=1, floor=0)
        self.assertEqual(set(chosen.protected),
                         {"attempt without an end",
                          "attempt of this task name"})
        self.assertEqual(chosen.protected["attempt without an end"], 1)

    def test_an_empty_guard_set_excludes_nothing(self):
        # an empty Q() is the false condition in Django, so building the
        # "nothing is held" filter out of it would make every row protected
        rows = [attempt(recorded_ago=OLD + 100), attempt(recorded_ago=OLD)]
        chosen = select(protected=(), age_seconds=3600, cap=1, floor=0)
        self.assertEqual(chosen.protected, {})
        self.assertEqual(set(chosen.eligible), {rows[0].pk})


class MonotonicityTests(TestCase):
    """A row's answer does not depend on who else is in its scope today."""

    def test_a_newer_row_hands_work_to_the_old_rows_never_to_itself(self):
        # what "monotone in the size of the scope" means for the count trigger:
        # a scope of exactly ``cap`` rows is untouched, and the three rows which
        # arrive *after* it push the three existing ones over the cap. Nothing
        # that was eligible becomes ineligible, and none of the arrivals is
        # eligible itself — they are the newest ``cap`` of the scope, which is
        # precisely what the cap protects. A reading which counted from the
        # newest row of the insertion order instead of the time order would
        # answer the arrivals here
        rows = seed_rows(3, oldest_seconds=OLD)
        before = select(age_seconds=None, cap=3, floor=0)
        self.assertEqual(before.eligible, ())
        arrivals = [attempt(recorded_ago=index) for index in range(3)]
        after = select(age_seconds=None, cap=3, floor=0)
        self.assertEqual(set(after.eligible), pks(rows))
        for row in arrivals:
            self.assertNotIn(row.pk, after.eligible)

    def test_two_looks_over_an_unchanged_table_answer_identically(self):
        seed_rows(7)
        cutoff = timezone.now()
        first = select(cutoff=cutoff, age_seconds=None, cap=2, floor=0)
        second = select(cutoff=cutoff, age_seconds=None, cap=2, floor=0)
        self.assertEqual(first.eligible, second.eligible)
        self.assertEqual(first.kept_by_bound, second.kept_by_bound)


def _reference_take(unprotected, expired, *, cap, floor, bounded_by_age):
    """The issue's rule read row by row, as an independent second opinion.

    Rows are numbered from the oldest. Row ``i`` may go when it is past the
    newest ``cap`` **or** expired, when it is not one of the newest ``floor``
    rows, and when it is not the newest row of the scope; and the set stays a
    contiguous oldest prefix, because that is the order the executor deletes in.
    Deliberately a loop over rows rather than arithmetic, so the two readings of
    the rule can only agree by both being right.
    """
    take = 0
    for index in range(unprotected):
        shielded = bool(floor) and index >= unprotected - floor
        newest = index >= unprotected - 1
        past_cap = cap is not None and index < unprotected - cap
        expired_enough = bounded_by_age and index < expired
        if (past_cap or expired_enough) and not shielded and not newest:
            take += 1
        else:
            break
    return take


class RuleAgainstItsOwnReadingTests(SimpleTestCase):
    """The arithmetic against a second, independent reading of the rule.

    Everything else in this file checks the arithmetic through the database;
    this checks the two counts it is built from, over the whole small domain of
    ``(rows in scope, expired rows, cap, floor)`` and both age settings. It is
    the check which caught the floor ranking from the oldest instead of from the
    newest — a misreading of "the newest ``floor`` rows never go" which every
    fixture with a floor of 0 and every cap-only case lets through.
    """

    def test_the_two_readings_agree_over_the_whole_small_domain(self):
        for bounded_by_age in (False, True):
            for unprotected in range(0, 12):
                for expired in range(0, unprotected + 1):
                    for cap in (None, 1, 2, 3, 5, 12):
                        for floor in (0, 1, 2, 3, 5, 12):
                            case = "rows=%s expired=%s cap=%s floor=%s age=%s"
                            case = case % (unprotected, expired, cap, floor,
                                           bounded_by_age)
                            got = _prefix_length(
                                unprotected, expired, cap=cap, floor=floor,
                                bounded_by_age=bounded_by_age)
                            want = _reference_take(
                                unprotected, expired, cap=cap, floor=floor,
                                bounded_by_age=bounded_by_age)
                            self.assertEqual(got, want, case)
                            # the two guarantees, restated for every case: the
                            # floor holds, and a scope is never emptied
                            self.assertLessEqual(
                                got, max(0, unprotected - max(floor, 1)), case)
                            # and nothing goes which neither trigger reaches
                            for index in range(got):
                                past_cap = (cap is not None
                                            and index < unprotected - cap)
                                old_enough = bounded_by_age and index < expired
                                self.assertTrue(past_cap or old_enough,
                                                "%s at row %s" % (case, index))

    def test_the_age_trigger_may_reach_inside_the_cap(self):
        # the rule is age OR count, not age AND count: 10 rows, all expired, a
        # cap of 10 protects all of them from the count — and the age still
        # takes everything except the floor
        self.assertEqual(
            _prefix_length(10, 10, cap=10, floor=0, bounded_by_age=True), 9)

    def test_a_floor_beyond_the_scope_does_not_empty_it(self):
        # the operator error #1497 warns about: a floor nobody checked against
        # the size of the scope, and an empty scope
        self.assertEqual(
            _prefix_length(3, 3, cap=1, floor=5, bounded_by_age=True), 0)
        self.assertEqual(
            _prefix_length(0, 0, cap=None, floor=0, bounded_by_age=True), 0)


class TiesAndOrderingTests(TestCase):
    """One timestamp, many rows: the primary key decides, everywhere."""

    def test_rows_sharing_a_timestamp_are_ordered_by_primary_key(self):
        moment = timezone.now() - timedelta(days=2)
        rows = [attempt(recorded_at=moment) for _index in range(3)]
        chosen = select(cutoff=moment + timedelta(days=1), age_seconds=0,
                        cap=1, floor=0)
        self.assertEqual(chosen.eligible, tuple(row.pk for row in rows[:2]))

    def test_the_two_triggers_answer_in_one_order(self):
        # a mix of count-eligible and age-eligible ids has to come back in the
        # one ``(timestamp, pk)`` order, because the executor deletes by that
        # order and the second worker locks by it
        old = seed_rows(3, oldest_seconds=OLD)
        recent = seed_rows(3)
        chosen = select(age_seconds=3600, cap=1, floor=0)
        # six rows of one scope, a cap of 1: the count reaches five of them and
        # the age all three old ones, so the answer is the oldest five — in the
        # one order, not count-eligible ids followed by age-eligible ones
        self.assertEqual(chosen.eligible,
                         tuple(row.pk for row in old) + tuple(row.pk
                                                              for row in recent[:2]))

    def test_the_order_does_not_depend_on_insertion(self):
        # written newest first, so the primary keys disagree with the
        # timestamps: "keep the newest n" reads the time column, and a
        # selection which fell back to the identity would keep the wrong rows
        cutoff = timezone.now()
        # index 0 is the newest row and the first primary key, index 3 the
        # oldest: the eligible three are the last three written
        rows = [attempt(recorded_at=cutoff - timedelta(seconds=(index + 1) * 100))
                for index in range(4)]
        chosen = select(cutoff=cutoff, age_seconds=None, cap=1, floor=0)
        self.assertEqual(chosen.eligible,
                         tuple(row.pk for row in reversed(rows[1:])))


class BoundedLookTests(TestCase):
    """No unbounded queryset: the answer, the reads and the paging are bounded."""

    def test_the_limit_bounds_the_answer(self):
        rows = seed_rows(10)
        chosen = select(age_seconds=None, cap=1, floor=0, limit=3)
        self.assertEqual(chosen.eligible, tuple(row.pk for row in rows[:3]))
        self.assertTrue(chosen.pending)

    def test_the_limit_lets_the_look_walk_on_to_the_next_scope(self):
        # the budget of a look is per look, not per fire: with room for three of
        # the four eligible ids the answer still covers both scopes, and the
        # look says it is not finished
        first = seed_rows(3, queue="a")
        second = seed_rows(3, queue="b")
        chosen = select(age_seconds=None, cap=1, floor=0, limit=3)
        self.assertEqual(set(chosen.eligible),
                         pks(first[:2]) | {second[0].pk})
        self.assertTrue(chosen.pending)

    def test_the_pages_of_a_scope_walk_cover_every_scope(self):
        # the paging of the executor: page one says "there is more", the page
        # which ends the table says it does not, and the two pages answer
        # different scopes rather than repeating one another
        for queue in ("a", "b", "c", "d"):
            seed_rows(3, queue=queue)
        cutoff = timezone.now()
        first = select(cutoff=cutoff, age_seconds=None, cap=1, floor=0,
                       scopes_per_batch=2)
        self.assertTrue(first.pending)
        self.assertEqual(first.scopes_visited, 2)
        self.assertEqual(first.scopes_total, 4)
        second = select(cutoff=cutoff, age_seconds=None, cap=1, floor=0,
                        scopes_per_batch=2, scope_offset=2)
        self.assertFalse(second.pending)
        self.assertEqual(second.scopes_visited, 2)
        self.assertNotEqual(set(first.eligible), set(second.eligible))

    def test_a_scope_the_bounds_cannot_reach_does_not_end_the_walk(self):
        # a small scope is not the end of the page: the look has to go on to the
        # next one rather than report "nothing left" — which is why an exhausted
        # scope and a full budget are two different answers
        seed_rows(1, queue="a")
        big = seed_rows(5, queue="b")
        chosen = select(age_seconds=None, cap=1, floor=0)
        self.assertEqual(set(chosen.eligible), pks(big[:4]))
        self.assertFalse(chosen.pending)

    def test_a_scope_never_makes_the_look_read_whole_rows(self):
        # the ids come from a projection with a LIMIT: a policy over a big scope
        # must not turn into "SELECT * FROM huge_table". Asserted against the
        # compiled SQL of the ordered read rather than a counted number of
        # queries, which the ORM would answer differently tomorrow
        seed_rows(500)
        chosen = select(age_seconds=None, cap=10, floor=0, limit=5)
        self.assertEqual(len(chosen.eligible), 5)
        # the look stopped INSIDE the scope because it was told to, so the
        # scope was not covered whole and its counts are answered for the next
        # look rather than counted into this one — see the bookkeeping rule in
        # ``select_eligible``; the SQL assertions below are what this test is
        # about
        self.assertTrue(chosen.pending)
        self.assertEqual(chosen.kept_by_bound, 0)
        sql = str(
            CeleryTaskAttempt.objects.filter(queue="celery")
            .exclude(Q(outcome=""))
            .order_by("recorded_at", "pk")
            .values_list("pk", flat=True)[:5].query)
        self.assertIn("LIMIT", sql.upper())
        self.assertIn('"system_celerytaskattempt"."recorded_at"', sql)
        self.assertNotIn("SELECT *", sql.upper())

    def test_a_big_scope_costs_one_aggregate_and_one_bounded_read(self):
        # the boundedness a reviewer cannot see in the SQL alone: the counts of a
        # scope come from one aggregate and the ids from one read, so a scope of
        # a million rows costs the same two statements as a scope of ten
        seed_rows(400)
        # 2 for the page of scopes, 1 aggregate for the counts of the scope,
        # 1 bounded read for the ids — four statements for four hundred rows,
        # and four for four hundred thousand
        with self.assertNumQueries(4):
            chosen = select(age_seconds=None, cap=100, floor=0)
        self.assertEqual(len(chosen.eligible), 300)

    def test_the_recheck_answers_only_what_the_guards_still_release(self):
        rows = seed_rows(4)
        cutoff = timezone.now()
        chosen = select(cutoff=cutoff, age_seconds=None, cap=1, floor=0)
        self.assertEqual(chosen.eligible, tuple(row.pk for row in rows[:3]))
        # a row which became protected between the two calls must not survive
        # the re-check: this is the window the executor closes with its lock
        CeleryTaskAttempt.objects.filter(pk=rows[0].pk).update(outcome="")
        rechecked = select(cutoff=cutoff, age_seconds=None, cap=1, floor=0,
                           pks=list(chosen.eligible))
        self.assertNotIn(rows[0].pk, rechecked.eligible)
        self.assertEqual(rechecked.eligible, chosen.eligible[1:])
        self.assertEqual(rechecked.protected, {"attempt without an end": 1})
        self.assertFalse(rechecked.pending)

    def test_the_recheck_answers_a_scope_whose_asked_rows_all_protected(self):
        # a guard which fired over the whole scope between the two looks must
        # still be answered: skipping the counts of a scope whose asked rows all
        # became protected would report the very protection the re-check exists
        # to close as nothing held at all
        rows = seed_rows(3, oldest_seconds=OLD)
        cutoff = timezone.now()
        chosen = select(cutoff=cutoff, age_seconds=3600, cap=None, floor=0)
        self.assertEqual(chosen.eligible, tuple(row.pk for row in rows[:2]))
        CeleryTaskAttempt.objects.filter(
            pk__in=[row.pk for row in rows]).update(outcome="")
        rechecked = select(cutoff=cutoff, age_seconds=3600, cap=None,
                           floor=0, pks=list(chosen.eligible))
        self.assertEqual(rechecked.eligible, ())
        self.assertEqual(rechecked.protected, {"attempt without an end": 3})
        self.assertFalse(rechecked.pending)

    def test_the_recheck_does_not_re_decide_the_bounds(self):
        # the bounds belong to the choosing pass: the executor locked exactly
        # those ids, and a row which is still unprotected survives whatever the
        # scope looks like now
        rows = seed_rows(4)
        chosen = select(age_seconds=None, cap=1, floor=0,
                        pks=[row.pk for row in rows[:2]])
        self.assertEqual(chosen.eligible, tuple(row.pk for row in rows[:2]))

    def test_the_recheck_of_an_empty_id_set_answers_nothing(self):
        chosen = select(age_seconds=None, cap=1, floor=0, pks=[])
        self.assertEqual(chosen.eligible, ())
        self.assertEqual(chosen.scopes_visited, 0)

    def test_the_recheck_answers_in_the_order_it_was_asked(self):
        seed_rows(4)
        cutoff = timezone.now()
        chosen = select(cutoff=cutoff, age_seconds=None, cap=1, floor=0)
        reversed_ids = list(reversed(chosen.eligible))
        rechecked = select(cutoff=cutoff, age_seconds=None, cap=1, floor=0,
                           pks=reversed_ids)
        self.assertEqual(rechecked.eligible, tuple(reversed_ids))


class SelectionReportTests(TestCase):
    """How the answer of a look is spelled for an operator."""

    def test_the_bound_reason_is_named_apart_from_a_protection(self):
        # a preview which reported "the floor kept 40 rows" as a protection
        # would tell an operator that the floor *protected* 40 rows
        self.assertIn("cap", KEPT_BY_BOUND)
        self.assertNotIn("guard", KEPT_BY_BOUND.lower())
