from django.conf import settings
from django.db.models import (Count, ForeignKey, OuterRef, Q, SET_NULL,
                              Subquery, Value)
from django.db.models import Model
from django.db.models.expressions import F, Func
from django.db.models.fields import (DateField, DateTimeField, IntegerField,
                                     PositiveSmallIntegerField)
from django.db.models.fields.generated import GeneratedField
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from system.retention_selection import select_eligible


class HistoricalRecordMixin:

    def save(self, *args, without_historical: bool = False, **kwargs):
        # ``without_historical`` is keyword-only on purpose (#1480): the
        # positional parameters of ``Model.save`` are ``force_insert`` and
        # ``force_update``, and a signature reading ``save(self,
        # without_historical=False, *args)`` silently reinterpreted every
        # ``save(True)`` of the whole framework - an intended forced INSERT
        # became a save without an audit row, and the caller heard nothing.
        if without_historical:
            self.skip_history_when_saving = True
        try:
            ret = super().save(*args, **kwargs)
        finally:
            if without_historical:
                del self.skip_history_when_saving
        return ret

# FUTURE: use get_current_timezone() to get the current timezone info for template purpose? #from django.utils.timezone import get_current_timezone


class AdditionalTimeFieldsHistoricalModel(Model):
    """
    Abstract model for history models to pre calculate time fields to use them for grouping by time periodes => statistical purpose
    """
    history_day = GeneratedField(
        expression=Func(
            F("history_date"),
            function="TIMEZONE",
            template="(%(function)s('EUROPE/BERLIN', %(expressions)s))::date",
            output_field=DateField(),
        ),
        output_field=DateField(),
        db_persist=True,
        db_index=True
    )
    # Week number (1–53, nach ISO-Standard in PostgreSQL)
    history_week = GeneratedField(
        expression=Func(
            F("history_date"),
            function="EXTRACT",
            template="EXTRACT(WEEK FROM (TIMEZONE('EUROPE/BERLIN', %(expressions)s)))",
            output_field=IntegerField(),
        ),
        output_field=IntegerField(),
        db_persist=True,
        db_index=True,
    )

    # Month (1–12)
    history_month = GeneratedField(
        expression=Func(
            F("history_date"),
            function="EXTRACT",
            template="EXTRACT(MONTH FROM (TIMEZONE('EUROPE/BERLIN', %(expressions)s)))",
            output_field=IntegerField(),
        ),
        output_field=IntegerField(),
        db_persist=True,
        db_index=True,
    )

    # Year (z. B. 2025)
    history_year = GeneratedField(
        expression=Func(
            F("history_date"),
            function="EXTRACT",
            template="EXTRACT(YEAR FROM (TIMEZONE('EUROPE/BERLIN', %(expressions)s)))",
            output_field=IntegerField(),
        ),
        output_field=IntegerField(),
        db_persist=True,
        db_index=True,
    )

    class Meta:
        abstract = True


class DeltaSizeHistoricalModel(Model):
    """Abstract model for history models which answer their own diff size.

    ``delta_size`` is how many of the tracked fields the row differs in from the
    row it precedes, written by the database when the row is inserted (see
    ``registry`` migration ``0025``). It is what the per-day statistics need to
    tell an update which changed something from a save which changed nothing --
    until now they answered it by comparing every row with its predecessor per
    request, which is why they could only be answered from a rebuild.

    Kept apart from ``AdditionalTimeFieldsHistoricalModel`` on purpose, although
    every model which uses this one also uses that one: the time fields are
    inherited by ``HarvestedMetadataRelation`` itself, which is not a history
    model but a resource of the api, and a column only the history needs must
    not appear in that resource.

    ``NULL`` means the row has no predecessor, which is not the same as ``0``:
    an audit row of a record which was created before history existed is not an
    update, it is the first thing known about that record.
    """
    delta_size = PositiveSmallIntegerField(
        null=True,
        editable=False,
        verbose_name=_("delta size"),
        help_text=_("how many tracked fields this record differs in from the "
                    "record which precedes it, empty without a predecessor"),
    )

    class Meta:
        abstract = True


class RetentionEligibleHistoricalModel(Model):
    """The bounded retention selector of an audit trail (#1502).

    An abstract base for the ``bases`` of a ``HistoricalRecords`` declaration —
    the same pattern as :class:`AdditionalTimeFieldsHistoricalModel` and
    :class:`DeltaSizeHistoricalModel`, which is how #741 adds behaviour to the
    generated ``Historical*`` model without a manager of its own. Adds no
    field, so no migration.

    The framework of #1499 is the only reader: a ``RetentionPolicy`` names this
    method as its ``selection_method`` on the ``Historical*`` model, and the
    executor of ``system.retention_cleanup`` hands the same bounded call to
    every batch. The arithmetic — age OR cap, the newest-``floor`` hold, the
    stable order, the paging over the owner scopes — is
    :func:`system.retention_selection.select_eligible`. What is this table's
    business, and lives here, is the baseline hold.

    The hold exists because the two bounds reach from opposite ends. The age
    trigger reaches from the oldest row, the floor and the cap protect the
    newest ones — so without a guard the first row a long-living record ever
    wrote is the first to go. That row is not "an old version": it is the
    creation of the record, and readers name it as such — the creator and the
    first state of a service or layer are read from it, the changelog answers
    ``"created"`` from it, and the harvesting job reads its start time from
    its own first row where the live record no longer carries one. The
    baseline guard therefore protects the oldest ``protected_min`` rows of
    every record's chain, whatever the bounds decide. Together with the floor
    a chain can only be thinned in the middle: first and last rows are never
    retention material, for live and for deleted records alike — the tombstone
    row of a deleted record is the newest of its chain and belongs to the
    protected last rows. Thinning a chain beyond what the bounds allow, or
    taking a whole chain, is not a decision this selector makes.

    The scope is the ``id`` column: the copy of the owner's primary key every
    row of the chain carries. It is not ``history_id`` — on a ``Historical*``
    table that is the primary key of the audit row itself, so scoping by it
    would make every row its own scope and freeze every chain at its floor.
    """

    #: The smallest number of oldest rows per record this selector never
    #: touches, whatever the policy binds. The shipped baseline is 2 — the
    #: creation row plus one — because the readers above need the first row
    #: and an operator thinning a trail should never be one bound away from
    #: losing it entirely.
    retention_protected_baseline = 2

    @classmethod
    def for_retention(cls, *, cutoff, age_seconds=None, cap=None, floor=0,
                      limit=None, pks=None, scope_offset=0):
        """The audit rows one bounded retention batch may consider (#1502).

        The read plan of ``system.retention_cleanup``, on the audit rows of
        one table, which is the scope the cap and the floor are counted in
        (#1397). Stated as a hold rather than as a base filter, so the
        preview of #1499 can tell an operator *why* rows stayed.

        Args:
            cutoff (datetime): the one instant the fire decides against.
            age_seconds (int|None): the age bound, None when age does not bound.
            cap (int|None): newest rows per record the count protects.
            floor (int): newest rows per record the protected floor protects.
            limit (int|None): the most ids this batch may answer.
            pks (iterable|None): the ids to re-check under the lock instead of
                choosing new ones.
            scope_offset (int): the first record scope of the page.

        Returns:
            system.retention_selection.RetentionSelection: the eligible ids and
            the counts of what each hold answered.
        """
        baseline = max(int(cls.retention_protected_baseline), 1)
        # how many rows of the same record's chain precede this one, in the
        # (history_date, history_id) order the framework itself orders a
        # changelog by; ties on history_date are broken by the row's own
        # history_id, the same tie-break the previous-record annotation of
        # registry.querys.historical uses, so two writes of one instant keep
        # a stable order across the guard and the changelog
        older = (
            cls._default_manager
            .filter(id=OuterRef("id"))
            .filter(
                Q(history_date__lt=OuterRef("history_date"))
                | Q(history_date=OuterRef("history_date"),
                    history_id__lt=OuterRef("history_id"))
            )
            .values("id")
            .annotate(older_count=Count("history_id"))
            .values("older_count")[:1]
        )
        return select_eligible(
            cls._default_manager.all().annotate(
                _retention_older=Coalesce(Subquery(older), Value(0),
                                          output_field=IntegerField())),
            scope_field="id",
            time_field="history_date",
            protected=(
                (f"one of the oldest {baseline} rows of its record: the "
                 "baseline of #1502 — the creation and the first state are "
                 "read from these, never thinned by a bound",
                 Q(_retention_older__lt=baseline)),
            ),
            cutoff=cutoff, age_seconds=age_seconds, cap=cap, floor=floor,
            limit=limit, pks=pks, scope_offset=scope_offset)

    class Meta:
        abstract = True


class ChoiceModel(Model):
    """Abstract Modell für Choice-based Entities such as Language, Charset, etc."""
    value = PositiveSmallIntegerField(
        choices=[],
        primary_key=True,
        verbose_name=_("value")
    )

    class Meta:
        abstract = True
        ordering = ["value"]

    def __str__(self):
        return self.get_label()

    def get_label(self):
        choices = getattr(self, "CHOICES", [])
        return dict(choices).get(self.value, _("Unknown"))


class GrantMetadataMixin(Model):
    """Who wrote this object grant, and when (#740).

    Guardian keeps one row per object permission; a deployment which must
    answer "who granted what to whom" (#741) needs the decision next to the
    grant rather than in a second store which could disagree with it. The
    through-models of django-guardian are our own concrete subclasses
    (``accounts/models/guardian.py``, ``registry/models/guardian.py`` - the
    performance tables of #735), so the two columns live here and every
    concrete grant table gains them together.

    ``granted_by`` is the person the write is credited to. ``NULL`` is a
    meaningful answer, not a gap: the creation bootstrap of
    ``accounts.signals`` and the migrations of the role work write grants as
    a mechanical consequence of a creation, where no separate decision
    exists. Only paths which *are* a decision - a share of #740, an accepted
    ``PublishRequest`` - name one.

    ``created_at`` is written on every row, including bootstrap rows: when a
    grant appeared is a fact also of the grants nobody personally decided.

    One trap for the concrete classes: this mixin brings a ``Meta`` into the
    MRO, and Django takes the options of the FIRST base that has one - the
    guardian base's ``unique_together`` would silently drop out of the model
    state (and the next ``makemigrations`` would drop the constraint). Every
    concrete class therefore names its guardian base Meta explicitly:
    ``class Meta(UserObjectPermissionBase.Meta): pass``.
    """

    granted_by = ForeignKey(
        to=settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=SET_NULL,
        # the user-table accessor would collide with the through-model's own
        # "user" key (fields.E304); per-class names keep both readable
        related_name="%(class)s_granted_object_grants",
        verbose_name=_("granted by"),
        help_text=_(
            "the user who wrote this grant; empty for a grant the creation "
            "bootstrap or a migration wrote, where no person decided"),
    )
    created_at = DateTimeField(
        default=timezone.now,
        editable=False,
        verbose_name=_("created at"),
        help_text=_("when this grant row was written"),
    )

    class Meta:
        abstract = True
