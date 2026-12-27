"""The typed policy registry of #1499 — the rules, and only the rules.

The issue asks for a *typed, validated* policy schema which rejects invalid
values, and for an explicit registry whose handlers are named rather than
discovered. What these tests hold the module to is therefore mostly what it
refuses:

*   null against zero — ``max_age_days=None`` is "age does not bound" and ``0``
    is "eligible as soon as it closed", and neither may collapse into the other;
*   the cap against the protected floor — a cap below the floor is a
    contradiction, and a cap of ``0`` is #1497's floor question rather than a
    licence to empty a scope;
*   the budgets, which have to be positive numbers because a fire with a budget
    of zero is a fire which never does anything;
*   the contract fields, which are asked of Django's own metadata: a model
    which does not resolve, a field which does not exist and — the one which
    keeps the design honest — a selection method the owning manager does not
    have. A policy without a domain owner cannot be added at all. The same
    rule holds for the companion method of #1505: what a row owns beyond its
    cascade is retired by a callable of the owning model which takes the
    confirmed ids, and a name which is not one is refused before the fire.

Plus the two invariants the registry has to keep for as long as it exists: ids
are unique, and every shipped policy validates against its model.
"""

import inspect
from datetime import datetime, timedelta, timezone as dt_timezone

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from system.retention_policies import (ABSOLUTE_MIN_PER_SCOPE,
                                       RetentionPolicyError,
                                       RETENTION_POLICIES,
                                       _unique_by_id, assert_enablable,
                                       enabled_policies, get_policy, policies,
                                       policy_ids, resolve_cutoff,
                                       resolve_request, validate_registry)


def policy(**overrides):
    """One policy of the registry, with ``overrides`` applied.

    Built from a shipped entry rather than from nothing: a test of a rule about
    ``max_per_scope`` should fail when that rule breaks, not when an unrelated
    required field happens to be missing from the test's own constructor call.
    """
    base = get_policy("celery_task_attempts")
    return base.narrowed(**overrides)


class GlobalSwitchTests(SimpleTestCase):
    """The deployment-wide opt-in, which every policy answer reads.

    Read from the settings object on every call rather than at import, so the
    environment of a deployment and the ``override_settings`` of a test reach
    it the same way.
    """

    def test_off_by_default(self):
        # the shipped answer of a fresh deployment: nothing may be deleted
        self.assertFalse(get_policy("celery_task_attempts").is_enabled)
        self.assertEqual(enabled_policies(), ())

    def test_disabled_names_the_switch(self):
        reason = get_policy("celery_task_attempts").skip_reason()
        self.assertIn("RETENTION_CLEANUP_ENABLED", reason)

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_enabled_policy_needs_its_own_flag_too(self):
        # the deployment switch alone opens nothing: a new destructive policy
        # stays preview-only until an operator opts it in (#1497)
        reason = get_policy("celery_task_attempts").skip_reason()
        self.assertIn("preview-only", reason)
        self.assertEqual(enabled_policies(), ())

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_opted_in_policy_is_enabled(self):
        narrowed = get_policy("celery_task_attempts").narrowed(enabled=True)
        self.assertIsNone(narrowed.skip_reason())
        self.assertTrue(narrowed.is_enabled)


class DestructivenessTests(SimpleTestCase):
    """A policy which names no bound takes nothing back and says so."""

    def test_no_bound_is_not_destructive(self):
        quiet = policy(max_age_days=None, max_per_scope=None)
        self.assertFalse(quiet.is_destructive)

    def test_age_of_zero_is_destructive(self):
        # 0 means "eligible as soon as it closed" — a real bound, not the
        # absence of one
        self.assertTrue(policy(max_age_days=0, max_per_scope=None)
                        .is_destructive)

    def test_cap_of_zero_is_destructive_and_refused(self):
        # ``max_per_scope=0`` says "count bounds", which makes the policy
        # destructive — but it is not a licence to empty a scope, so the number
        # is refused where it is answered rather than quietly rounded up
        # (#1497: the protected floor decides what a scope keeps)
        capped = policy(max_age_days=None, max_per_scope=0, protected_min=3)
        self.assertTrue(capped.is_destructive)
        with self.assertRaises(RetentionPolicyError) as caught:
            capped.bounds()
        self.assertIn("at least", str(caught.exception))

    def test_boundless_policy_refuses_the_opt_in(self):
        # a policy which names no bound cannot be opted in: the operator would
        # enable a fire which takes nothing back and report a green run
        quiet = policy(max_age_days=None, max_per_scope=None)
        with self.assertRaises(RetentionPolicyError) as caught:
            assert_enablable(quiet)
        self.assertIn("neither an age nor a cap", str(caught.exception))

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_boundless_policy_is_skipped_with_a_reason(self):
        quiet = policy(max_age_days=None, max_per_scope=None, enabled=True)
        self.assertIn("neither an age nor a cap", quiet.skip_reason())


class GatingTests(SimpleTestCase):
    """An unanswered decision of #1497 has no destructive policy behind it."""

    @override_settings(RETENTION_CLEANUP_ENABLED=True)
    def test_gated_policy_stays_preview_only(self):
        gated = get_policy("harvesting_logs").narrowed(enabled=True)
        self.assertIsNotNone(gated.decision_gate)
        self.assertFalse(gated.is_enabled)
        self.assertIn("unanswered decision", gated.skip_reason())
        # and the registry refuses to let a caller opt it in
        with self.assertRaises(RetentionPolicyError) as caught:
            resolve_request("harvesting_logs", enabled=True)
        self.assertIn("unanswered decision", str(caught.exception))

    def test_shipped_gated_policy_cannot_be_enabled_by_the_registry(self):
        gated = [entry for entry in policies() if entry.decision_gate]
        self.assertTrue(gated, "the registry must keep a gated entry visible")
        for entry in gated:
            self.assertFalse(entry.is_enabled)
            self.assertNotIn(entry.id, [p.id for p in enabled_policies()])


class NumberValidationTests(SimpleTestCase):
    """The value rules, which run without a database."""

    def assert_refused(self, **overrides):
        with self.assertRaises(RetentionPolicyError) as caught:
            policy(**overrides).validate()
        return str(caught.exception)

    def test_negative_age_is_refused(self):
        self.assertIn("max_age_days", self.assert_refused(max_age_days=-1))

    def test_negative_cap_is_refused(self):
        self.assertIn("max_per_scope", self.assert_refused(max_per_scope=-1))

    def test_negative_floor_is_refused(self):
        self.assertIn("protected_min", self.assert_refused(protected_min=-1))

    def test_boolean_is_not_a_number(self):
        # ``True`` is an int in Python and a nonsense age; the distinction
        # matters because an env-var parse of "true" would otherwise pass
        self.assertIn("whole number", self.assert_refused(max_age_days=True))

    def test_string_age_is_refused(self):
        self.assertIn("whole number", self.assert_refused(max_age_days="14"))

    def test_zero_budget_is_refused(self):
        for name in ("batch_size", "max_rows_per_run", "max_seconds_per_run",
                     "max_batches_per_run"):
            with self.subTest(name=name):
                self.assertIn(name, self.assert_refused(**{name: 0}))

    def test_cap_below_the_floor_is_refused(self):
        message = self.assert_refused(max_per_scope=4, protected_min=5)
        self.assertIn("protected floor", message)

    def test_cap_at_the_floor_is_accepted(self):
        policy(max_per_scope=5, protected_min=5).validate()

    def test_null_bounds_are_accepted_and_stay_null(self):
        quiet = policy(max_age_days=None, max_per_scope=None, protected_min=0)
        quiet.validate()
        age, cap, floor = quiet.bounds()
        self.assertIsNone(age)
        self.assertIsNone(cap)
        self.assertEqual(floor, 0)

    def test_zero_age_stays_distinct_from_null(self):
        zero = policy(max_age_days=0).bounds()[0]
        unbounded = policy(max_age_days=None).bounds()[0]
        self.assertEqual(zero, 0)
        self.assertIsNone(unbounded)

    def test_missing_identity_is_refused(self):
        self.assertIn("must name a model", self.assert_refused(id=""))
        self.assertIn("method of the model",
                      self.assert_refused(selection_method=""))
        self.assertIn("age is read from", self.assert_refused(time_field=""))


class OperatorBoundsTests(SimpleTestCase):
    """An operator bound only ever *narrows* the reviewed entry.

    This is the "policy cannot override immutable safety guards" acceptance
    criterion, and it is the reason the command line can expose the numbers at
    all: a mistyped ``--max-age-days 1`` must not turn a 14 day policy into a
    1 day policy, and a hand-typed ``--protected-min 0`` must not remove the
    protection an engineer reviewed.
    """

    def test_looser_age_is_clamped_to_the_reviewed_bound(self):
        reviewed = get_policy("celery_task_attempts")
        self.assertEqual(
            reviewed.bounds(max_age_days=1)[0], reviewed.max_age_days)

    def test_stricter_age_is_honoured(self):
        # the age bound says "a row must be at least this old", so the stricter
        # number is the HIGHER one: this fire waits longer than the reviewed
        # policy, which is the only direction a command line may move it in
        reviewed = get_policy("celery_task_attempts")
        self.assertEqual(reviewed.bounds(max_age_days=30)[0], 30)

    def test_looser_cap_is_clamped(self):
        # the cap counts the newest rows a scope KEEPS, so a smaller typed
        # number is the looser one and never reaches the fire
        reviewed = get_policy("celery_task_attempts")
        self.assertEqual(
            reviewed.bounds(max_per_scope=10)[1], reviewed.max_per_scope)

    def test_stricter_cap_is_honoured(self):
        reviewed = get_policy("celery_task_attempts")
        self.assertEqual(reviewed.bounds(max_per_scope=300_000)[1], 300_000)

    def test_lower_floor_is_clamped_up(self):
        reviewed = get_policy("celery_task_attempts")
        self.assertEqual(
            reviewed.bounds(protected_min=0)[2], reviewed.protected_min)

    def test_higher_floor_is_honoured_and_raises_the_keep(self):
        reviewed = get_policy("celery_task_attempts")
        _age, cap, floor = reviewed.bounds(protected_min=999_999)
        self.assertEqual(floor, 999_999)
        # the floor an operator raises is honoured, and it is the selection
        # which shields that many rows of every scope
        self.assertGreaterEqual(floor, reviewed.protected_min)

    def test_no_argument_answers_the_reviewed_entry(self):
        reviewed = get_policy("celery_task_attempts")
        self.assertEqual(
            reviewed.bounds(),
            (reviewed.max_age_days, reviewed.max_per_scope,
             reviewed.protected_min))

    def test_a_cap_which_would_empty_a_scope_is_refused(self):
        # ``--max-per-scope 0`` is #1497's floor question, not a licence to empty
        # a scope: answered with an error, never quietly rounded up
        reviewed = get_policy("celery_task_attempts")
        with self.assertRaises(RetentionPolicyError) as caught:
            reviewed.bounds(max_per_scope=0)
        self.assertIn("at least", str(caught.exception))

    def test_a_much_older_age_is_honoured_and_never_widens_the_take(self):
        # 9999 days waits longer than the reviewed 14, so it is the stricter
        # number and is honoured: whatever it takes, it takes a subset of what
        # the reviewed entry is allowed to take
        reviewed = get_policy("celery_task_attempts")
        self.assertEqual(reviewed.bounds(max_age_days=9999)[0], 9999)

    def test_a_policy_without_a_reviewed_age_keeps_the_operators_one(self):
        # ``None`` on the entry means "age does not bound", which must not
        # outvote a number an operator did type
        typed = policy(max_age_days=None).bounds(max_age_days=7)[0]
        self.assertEqual(typed, 7)


class SchemaValidationTests(TestCase):
    """The contract fields, asked of Django's own metadata."""

    def assert_refused(self, **overrides):
        with self.assertRaises(RetentionPolicyError) as caught:
            policy(**overrides).validate()
        return str(caught.exception)

    def test_unknown_model_is_refused(self):
        self.assertIn("no model", self.assert_refused(model_name="Nope"))

    def test_unknown_time_field_is_refused(self):
        self.assertIn("has no field", self.assert_refused(time_field="when"))

    def test_unknown_scope_field_is_refused(self):
        self.assertIn("has no field", self.assert_refused(scope_field="where"))

    def test_selection_method_the_model_lacks_is_refused(self):
        # the rule which keeps the design honest: eligibility lives with the
        # owning model, so an entry naming a method nobody wrote is a bug, not
        # an empty result
        message = self.assert_refused(selection_method="eligible_for_retention")
        self.assertIn("does not exist", message)
        self.assertIn("which owns the rows", message)

    def test_a_name_which_is_callable_but_not_a_selector_is_refused(self):
        # ``__str__`` is callable on every model and answers nothing about
        # eligibility: what makes a selector a selector is that it takes the
        # cutoff of the fire
        message = self.assert_refused(selection_method="__str__")
        self.assertIn("cutoff", message)

    def test_shipped_selection_methods_exist_on_their_models(self):
        for entry in policies():
            with self.subTest(policy=entry.id):
                selector = getattr(entry.model_class(),
                                   entry.selection_method, None)
                self.assertTrue(callable(selector))
                self.assertIn("cutoff",
                              inspect.signature(selector).parameters)

    def test_cleanup_method_the_model_lacks_is_refused(self):
        # the companion of #1505 is the same contract as the selection: what a
        # swept row owns beyond its cascade is retired by the model which owns
        # the row, so an entry naming a method nobody wrote is a bug
        message = self.assert_refused(cleanup_method="prune_something")
        self.assertIn("does not exist", message)
        self.assertIn("which owns the row", message)

    def test_a_callable_without_the_confirmed_ids_is_refused(self):
        # the companion is told which ids the batch confirmed under the row
        # locks; ``__str__`` is callable on every model and cannot be
        message = self.assert_refused(cleanup_method="__str__")
        self.assertIn("pks", message)

    def test_shipped_companion_methods_exist_on_their_models(self):
        for entry in policies():
            if entry.cleanup_method is None:
                continue
            with self.subTest(policy=entry.id):
                companion = getattr(entry.model_class(),
                                    entry.cleanup_method, None)
                self.assertTrue(callable(companion))
                self.assertIn("pks",
                              inspect.signature(companion).parameters)

    def test_registry_validates_as_a_whole(self):
        self.assertEqual(validate_registry(), [])

    def test_ids_are_unique(self):
        ids = [entry.id for entry in policies()]
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_policy_names_a_dataset_of_the_inventory(self):
        # an entry which does not tie to a #1498 dataset is a policy nobody
        # measured; it stays visible in the preview, but the registry says so
        for entry in policies():
            with self.subTest(policy=entry.id):
                self.assertTrue(entry.dataset_id)

    def test_every_destructive_policy_states_its_guards(self):
        for entry in policies():
            if not entry.is_destructive:
                continue
            with self.subTest(policy=entry.id):
                self.assertTrue(
                    entry.protected_dependencies,
                    "a destructive policy must name the guards which hold "
                    "rows back, next to the manager which enforces them")

    def test_unknown_policy_names_the_known_ones(self):
        with self.assertRaises(RetentionPolicyError) as caught:
            get_policy("nope")
        for known in policy_ids():
            self.assertIn(known, str(caught.exception))

    def test_selection_method_is_the_only_door(self):
        # no policy field names a table, a path or a model class: the executor
        # reaches rows only through the method the contract names
        for entry in policies():
            with self.subTest(policy=entry.id):
                self.assertTrue(entry.app_label and entry.model_name)
                self.assertIsNone(getattr(entry, "table", None))
                self.assertIsNone(getattr(entry, "path", None))


class CutoffTests(SimpleTestCase):
    """The one instant a fire decides against."""

    def test_now_when_nothing_is_given(self):
        before = timezone.now()
        cutoff = resolve_cutoff()
        after = timezone.now()
        self.assertTrue(before <= cutoff <= after)
        self.assertTrue(timezone.is_aware(cutoff))

    def test_a_pinned_instant_survives_untouched(self):
        moment = datetime(2026, 1, 1, tzinfo=dt_timezone.utc)
        self.assertEqual(resolve_cutoff(moment), moment)

    def test_iso_text_is_parsed(self):
        self.assertEqual(
            resolve_cutoff("2026-01-01T00:00:00+00:00"),
            datetime(2026, 1, 1, tzinfo=dt_timezone.utc))

    def test_naive_text_is_read_in_the_current_timezone(self):
        # a naive instant is a real ambiguity, and the answer is the project's
        # configured zone rather than the machine's — the same rule every other
        # timestamp of the deployment follows
        self.assertEqual(
            resolve_cutoff("2026-01-01T00:00:00"),
            timezone.make_aware(datetime(2026, 1, 1))
            .astimezone(dt_timezone.utc))

    def test_unparsable_text_is_refused(self):
        with self.assertRaises(RetentionPolicyError) as caught:
            resolve_cutoff("last tuesday")
        self.assertIn("ISO 8601", str(caught.exception))

    def test_non_datetime_is_refused(self):
        with self.assertRaises(RetentionPolicyError) as caught:
            resolve_cutoff(1750000000)
        self.assertIn("datetime", str(caught.exception))

    def test_two_looks_over_a_quiet_database_answer_identically(self):
        # the idempotence of a repeated fire rests on this: the boundary of a
        # fire is taken once and never re-read
        moment = timezone.now() - timedelta(days=3)
        self.assertEqual(resolve_cutoff(moment), resolve_cutoff(moment))


class DuplicateRegistryTests(SimpleTestCase):
    """Two entries under one id are a registry nobody can address."""

    def test_the_shipped_registry_is_addressable_by_id(self):
        self.assertEqual(len(_unique_by_id(RETENTION_POLICIES)),
                         len(RETENTION_POLICIES))

    def test_a_duplicate_id_is_refused(self):
        # driven directly, because the failure mode of the plain dict
        # comprehension this replaces is silent: the second entry under an id
        # is never reachable, so the policy an operator enables is not the one
        # which fires
        duplicated = list(RETENTION_POLICIES) + [RETENTION_POLICIES[0]]
        with self.assertRaises(ImproperlyConfigured) as caught:
            _unique_by_id(duplicated)
        self.assertIn(RETENTION_POLICIES[0].id, str(caught.exception))


class ShippedRegistryTests(SimpleTestCase):
    """The entries a deployment inherits, as an operator meets them.

    The safety promise of #1499 is about the shipped content, not about the
    machinery: nothing this registry merges deletes anything — neither the two
    proof entries of #1499 nor the three update-job entries of #1505. These
    are the tests which fail the moment somebody flips an ``enabled=`` or adds
    an entry whose guards nobody reviewed, which is what the "preview-only"
    claim in the documentation has to rest on.
    """

    def test_the_shipped_registry_deletes_nothing(self):
        for entry in policies():
            with self.subTest(policy=entry.id):
                self.assertFalse(entry.enabled,
                                 "%s must ship preview-only" % entry.id)
                self.assertFalse(entry.is_enabled)
                self.assertIsNotNone(entry.skip_reason())
        self.assertEqual(enabled_policies(), ())

    def test_every_destructive_shipped_policy_names_the_models_guards(self):
        # a policy which could delete but names no selection method of its own
        # model has no domain owner for its guards, and is the one thing the
        # registry must not let anyone add
        for entry in policies():
            with self.subTest(policy=entry.id):
                if entry.is_destructive:
                    self.assertTrue(entry.selection_method)
                    self.assertTrue(entry.protected_dependencies)
                    if entry.max_per_scope is not None:
                        self.assertGreaterEqual(entry.max_per_scope,
                                                ABSOLUTE_MIN_PER_SCOPE)


class UpdateJobPoliciesTests(TestCase):
    """The three entries of R8 (#1505), as the reviewed content they are.

    The three concrete update-job tables share one safety argument, so the
    registry builds them from one factory; what these tests hold the shipped
    content to is that each of the three names its own table, the same
    reviewed bounds, and the companion which retires the candidate a job
    staged — and that none of them is enabled.
    """

    reviewed = (
        ("wms_update_jobs", "WebMapServiceUpdateJob"),
        ("wfs_update_jobs", "WebFeatureServiceUpdateJob"),
        ("csw_update_jobs", "CatalogueServiceUpdateJob"),
    )

    def test_the_three_tables_are_registered(self):
        for policy_id, model_name in self.reviewed:
            with self.subTest(policy=policy_id):
                entry = get_policy(policy_id)
                self.assertIs(entry.model_class(),
                              apps.get_model("registry", model_name))
                # one inventory row for the three tables: their columns are
                # the fields of one abstract base and their guard is one answer
                self.assertEqual(entry.dataset_id, "service_update_job")
                # the age of a run is the moment it closed, and "newest" is
                # newest per service — the read of the alerts and the frame of
                # the candidate question
                self.assertEqual(entry.time_field, "done_at")
                self.assertEqual(entry.scope_field, "service")
                self.assertEqual(entry.selection_method, "for_retention")
                self.assertEqual(entry.cleanup_method,
                                 "prune_update_candidates")

    def test_the_reviewed_bounds(self):
        for policy_id, _model in self.reviewed:
            with self.subTest(policy=policy_id):
                entry = get_policy(policy_id)
                self.assertEqual(entry.bounds(), (180, 100, 5))
                self.assertFalse(entry.enabled,
                                 "a new destructive policy ships preview-only")
                self.assertIsNone(entry.decision_gate)
                self.assertTrue(entry.protected_dependencies)

    def test_the_guards_name_the_boundary_of_the_dataset(self):
        # the sentences an operator weighs before opting in, and the record
        # ADR-0004 keeps for R8: what never goes and why
        for policy_id, _model in self.reviewed:
            with self.subTest(policy=policy_id):
                guards = " ".join(get_policy(policy_id).protected_dependencies)
                for named in ("OPEN_RUN", "update_candidate_of",
                              "OperationalIncident", "xml_backup_file",
                              "OgcService"):
                    self.assertIn(named, guards)

    def test_the_three_entries_validate_against_their_models(self):
        # model, fields, the selection and the companion — asked of the real
        # classes rather than of a fake, because this is shipped content
        for policy_id, _model in self.reviewed:
            with self.subTest(policy=policy_id):
                get_policy(policy_id).validate()
