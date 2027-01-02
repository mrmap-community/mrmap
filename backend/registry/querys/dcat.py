"""The one selection policy of the public DCAT catalogue (#1897).

Every DCAT serialisation of MrMap -- the catalogue as a whole, one
organization's slice of it, the open-data flavour and the single record
(D3 of docs/source/development/dcat-consumer-standards-decision.rst) --
answers the same question: which dataset metadata records does the
platform actually publish, and which one represents a dataset when the
registry holds several records for it. The answer lives here and only
here; a serialiser composes these methods, it never re-decides a rule.

The policy reads the evidence the registry already holds; it knows no
second store of publication state and needs no new column:

* **publication evidence**: a record is published when a curator coupled
  it with :meth:`MetadataRelationQuerySet.publishable
  <registry.querys.metadata.MetadataRelationQuerySet.publishable>` -- the
  curated kind of the coupling policy, the one statement of a deliberate
  publication -- or when :meth:`imported_evidence
  <registry.querys.metadata.MetadataRelationQuerySet.imported_evidence>`
  delivers it through a live element: an active layer or feature type of a
  service which is registered, active and no update candidate -- the state
  the security proxy demands before it answers anything of a service. The
  ``local_only`` kind of the coupling policy is no evidence by
  construction: it is never asked for. A record without any coupling --
  metadata without a download -- is not published either.
* **organization**: the publisher of a record is the owner of the service
  behind one of its evidencing relations (``OgcService.owner``, #733). A
  record whose evidence carries no owner -- the legacy rows without an
  organization and the records of an ownerless service -- has no resolvable
  publisher and is excluded, not guessed.
* **visibility**: a caller sees a record as far as the permission facade of
  #734 sees it (``extras.permissions.objects_for_user``) and as far as the
  public axis of #739 opens it for every caller; a record taken back of the
  public catalogue is gone from the list and from the detail at once.
* **open data**: ``Licence.is_open_data`` is the only statement of it. A
  record without a licence, or with a licence which is not open, is not
  open; an absent licence never reads as one.
* **identity**: a dataset is identified by ``resource_identifier`` (the
  stored ``code_space || code`` of the record) and, when the record
  carries no code, by its ``file_identifier``. Several records of one
  identity -- the same dataset delivered by several services, or a
  duplicate identifier -- are deduplicated deterministically: most
  evidence first, newest ``date_stamp`` first, then the identifiers, then
  the primary key. Nothing is ever registered, merged or invented here.

Records which are excluded are not silently dropped: :meth:`excluded`
answers them with the diagnostic annotations of :meth:`with_dcat_identity`
which name the missing piece -- a caller which exports nothing for a
record can say why (``dcat_missing_title``, ``dcat_missing_identity``,
``dcat_no_publication_evidence``, ``dcat_no_organization``) and how many
records share its identity (``dcat_identity_copies``).

All rules are query annotations and ``EXISTS`` subqueries over
:class:`registry.models.metadata.MetadataRelation`, so no rule multiplies
rows before the deduplication and none filters in python.
"""

from django.db.models import (BooleanField, Case, Count, Exists, F,
                              IntegerField, OuterRef, Q, Value, When, Window)
from django.db.models.functions import RowNumber
from django.db.models.query import QuerySet

#: The permission which guards reading a dataset metadata record; the one
#: complete identifier the visibility axis of the catalogue asks.
DCAT_VIEW_PERMISSION = "registry.view_datasetmetadatarecord"


def _live_service(prefix):
    """Q for a service reached over ``prefix`` which the public may use."""
    return Q(**{f"{prefix}update_candidate_of__isnull": True,
                f"{prefix}is_active": True})


# an element which delivers its metadata to the public right now: itself
# active and the service it belongs to registered, active and no candidate
_DELIVERS_LAYER = Q(layer__isnull=False, layer__is_active=True) \
    & _live_service("layer__service__")
_DELIVERS_FEATURE_TYPE = Q(feature_type__isnull=False,
                           feature_type__is_active=True) \
    & _live_service("feature_type__service__")
_DELIVERING_ELEMENT = _DELIVERS_LAYER | _DELIVERS_FEATURE_TYPE

# a relation row only evidences something when every service it names is a
# live one
_ALL_NAMED_SERVICES_LIVE = Q(
    Q(layer__isnull=True) | _live_service("layer__service__"),
    Q(feature_type__isnull=True) | _live_service("feature_type__service__"),
    Q(wms__isnull=True) | _live_service("wms__"),
    Q(wfs__isnull=True) | _live_service("wfs__"),
    Q(csw__isnull=True) | _live_service("csw__"),
)


def _curated_relations(record_ref=OuterRef("pk"), organization=None):
    """The publishable couplings of the record (the curator's decision).

    Args:
        record_ref: expression naming the record whose rows are asked
        organization: when given, only rows whose owning service belongs to
            this organization answer

    Returns:
        QuerySet: the ``publishable()`` rows of the coupling policy which
        evidence a public dataset record
    """
    from registry.models.metadata import MetadataRelation

    rows = MetadataRelation.objects.publishable().filter(
        _ALL_NAMED_SERVICES_LIVE, dataset_metadata=record_ref)
    return _of_organization(rows, organization)


def _delivered_relations(record_ref=OuterRef("pk"), organization=None):
    """The imported couplings the public is delivered through right now.

    Args:
        record_ref: expression naming the record whose rows are asked
        organization: when given, only rows whose owning service belongs to
            this organization answer

    Returns:
        QuerySet: the ``imported_evidence()`` rows of the coupling policy
        which deliver a dataset record through a live element
    """
    from registry.models.metadata import MetadataRelation

    rows = MetadataRelation.objects.imported_evidence().filter(
        _ALL_NAMED_SERVICES_LIVE, _DELIVERING_ELEMENT,
        dataset_metadata=record_ref)
    return _of_organization(rows, organization)


def _of_organization(rows, organization):
    """Narrow evidencing rows to those published by ``organization``.

    The publisher of a row is the owner of the service behind the element
    or service the row names; a row which names no owner publishes nothing.
    """
    if organization is None:
        return rows
    return rows.filter(
        _DELIVERS_LAYER & Q(layer__service__owner=organization)
        | _DELIVERS_FEATURE_TYPE & Q(
            feature_type__service__owner=organization)
        | Q(wms__isnull=False) & _live_service("wms__") & Q(
            wms__owner=organization)
        | Q(wfs__isnull=False) & _live_service("wfs__") & Q(
            wfs__owner=organization)
        | Q(csw__isnull=False) & _live_service("csw__") & Q(
            csw__owner=organization))


def _names_an_owner(rows):
    """Evidencing rows which name an owning organization at all."""
    return rows.filter(Q(layer__service__owner__isnull=False)
                       | Q(feature_type__service__owner__isnull=False)
                       | Q(wms__owner__isnull=False)
                       | Q(wfs__owner__isnull=False)
                       | Q(csw__owner__isnull=False))


#: the (owner lookup path, row condition) pairs of the publisher evidence:
#: the owner of the service behind a delivering element or live service
_OWNER_PATHS = (
    ("layer__service__owner", _DELIVERS_LAYER),
    ("feature_type__service__owner", _DELIVERS_FEATURE_TYPE),
    ("wms__owner", Q(wms__isnull=False) & _live_service("wms__")),
    ("wfs__owner", Q(wfs__isnull=False) & _live_service("wfs__")),
    ("csw__owner", Q(csw__isnull=False) & _live_service("csw__")),
)


def publisher_organizations(records):
    """The publishing organization of every record, decided in one pass.

    The batched form of :func:`publisher_organization` and its one
    authoritative implementation: the two evidence sets of the policy are
    asked once for all records and grouped by ``dataset_metadata``, so a
    catalogue build reads the publisher evidence in a constant number of
    statements instead of ten per record. The verdict per record is the
    single-record verdict, in the same order: curated evidence first,
    delivered evidence second, lowest organization primary key on several
    owners. The answer maps every given record primary key to its
    organization or ``None``.
    """
    from accounts.models import Organization
    from registry.models.metadata import MetadataRelation

    pks = list(dict.fromkeys(record.pk for record in records))
    #: dataset pk -> the owner ids of the first evidence set which named
    #: any, mirroring the short circuit of the single-record decision
    evidence = {}
    for rows in (
            MetadataRelation.objects.publishable().filter(
                _ALL_NAMED_SERVICES_LIVE),
            MetadataRelation.objects.imported_evidence().filter(
                _ALL_NAMED_SERVICES_LIVE, _DELIVERING_ELEMENT)):
        pending = [pk for pk in pks if pk not in evidence]
        if not pending:
            break
        owners = {}
        for path, is_owner in _OWNER_PATHS:
            for dataset_pk, owner_pk in rows.filter(
                    dataset_metadata__in=pending).filter(
                        is_owner).values_list("dataset_metadata", path):
                if owner_pk is not None:
                    owners.setdefault(dataset_pk, set()).add(owner_pk)
        evidence.update({pk: owner_ids for pk, owner_ids in owners.items()
                         if owner_ids})
    known = {
        organization.pk: organization
        for organization in Organization.objects.filter(pk__in={
            owner_pk for owner_ids in evidence.values()
            for owner_pk in owner_ids})
    }
    return {
        pk: min((known[owner_pk] for owner_pk in evidence.get(pk, ())
                 if owner_pk in known),
                key=lambda organization: organization.pk,
                default=None)
        for pk in pks
    }


def publisher_organization(record):
    """The organization which publishes one record, decided by evidence.

    The node-side counterpart of this selection policy, so the publisher
    node and the exportability decision can never disagree: curated rows
    (the curator's deliberate publication) are asked first, delivered rows
    (a live element or live service) second. When several organizations
    evidence one record the lowest primary key answers, which keeps the
    response stable across runs. ``None`` when no evidence names an owner
    -- a serialiser reports that as a missing publisher and never invents
    one.

    One record is the one-record case of :func:`publisher_organizations`;
    a caller which maps many records passes them there in one batch.
    """
    return publisher_organizations([record]).get(record.pk)


class DcatRecordQuerySet(QuerySet):
    """The selection of dataset metadata records for DCAT output.

    Reached through ``DatasetMetadataRecord.dcat_records``; every method
    returns a queryset and composes with the others. Each annotation block
    is added once, so the methods call each other without stacking a rule
    twice.
    """

    def _with_evidence(self):
        if "dcat_publication_evidenced" in self.query.annotations:
            return self
        return self.annotate(
            dcat_curated_evidence=Exists(_curated_relations()),
            dcat_delivered_evidence=Exists(_delivered_relations()),
            dcat_publication_evidenced=Case(
                When(Q(dcat_curated_evidence=True)
                     | Q(dcat_delivered_evidence=True), then=Value(True)),
                default=Value(False),
                output_field=BooleanField()),
            dcat_has_organization=Case(
                When(Q(Exists(_names_an_owner(_curated_relations())))
                     | Q(Exists(_names_an_owner(_delivered_relations()))),
                     then=Value(True)),
                default=Value(False),
                output_field=BooleanField()),
        )

    def _with_identity(self):
        if "dcat_identity" in self.query.annotations:
            return self
        return self._with_evidence().annotate(
            dcat_identity=Case(
                When(~Q(resource_identifier=""),
                     then=F("resource_identifier")),
                When(~Q(file_identifier=""), then=F("file_identifier")),
                default=Value(""),
                output_field=self.model._meta.get_field("file_identifier")),
            dcat_evidence_rank=Case(
                When(dcat_curated_evidence=True, then=Value(3)),
                When(dcat_delivered_evidence=True, then=Value(2)),
                default=Value(1),
                output_field=IntegerField()),
        )

    def _with_diagnostics(self):
        if "dcat_missing_title" in self.query.annotations:
            return self
        return self._with_identity().annotate(
            dcat_identity_copies=Window(
                expression=Count("pk"),
                partition_by=[F("dcat_identity")]),
            dcat_missing_title=Case(
                When(Q(title=""), then=Value(True)),
                default=Value(False),
                output_field=BooleanField()),
            dcat_missing_identity=Case(
                When(Q(resource_identifier="", file_identifier=""),
                     then=Value(True)),
                default=Value(False),
                output_field=BooleanField()),
            dcat_no_publication_evidence=Case(
                When(Q(dcat_publication_evidenced=False), then=Value(True)),
                default=Value(False),
                output_field=BooleanField()),
            dcat_no_organization=Case(
                When(Q(dcat_has_organization=False), then=Value(True)),
                default=Value(False),
                output_field=BooleanField()),
        )

    def with_dcat_evidence(self):
        """Annotate the evidence booleans of the coupling policy.

        ``dcat_curated_evidence``: a publishable relation of a curator
        exists; ``dcat_delivered_evidence``: an imported coupling through a
        live element exists; ``dcat_publication_evidenced``: one of both;
        ``dcat_has_organization``: one evidencing row names an owning
        organization.
        """
        return self._with_evidence()

    def with_dcat_identity(self):
        """Annotate identity, evidence rank and the export diagnostics.

        Adds ``dcat_identity`` and ``dcat_evidence_rank`` of
        :meth:`canonical`, the number of records sharing the identity
        (``dcat_identity_copies``) and the diagnostics of the export rules:
        ``dcat_missing_title``, ``dcat_missing_identity``,
        ``dcat_no_publication_evidence`` and ``dcat_no_organization``.
        """
        return self._with_diagnostics()

    def publication_evidenced(self):
        """Only records which the registry publishes as datasets."""
        return self._with_evidence().filter(
            Q(dcat_curated_evidence=True) | Q(dcat_delivered_evidence=True))

    def viewable_by(self, user):
        """Only records ``user`` may read, by the facade's own axes.

        An authenticated caller asks ``extras.permissions.objects_for_user``
        -- the facade's list axes: break-glass superuser, platform role,
        object grants. A dataset metadata record stores no owner, so the
        facade decides its rows by grants alone and returns before its
        organization axis; the public axis behind that axis therefore never
        runs for this model. It is widened here with the facade's own
        statement of it (``public_object_ids``), which is what
        ``authorized_public_object_grant`` applies on the detail endpoint for
        every caller -- list and detail answer one and the same question
        (#734). The anonymous caller (``None`` or an anonymous user) sees
        exactly the rows the anonymous viewer grant of #739 opens, and
        nothing when no such grant exists.
        """
        from extras.permissions import objects_for_user, public_object_ids

        public_ids = public_object_ids(self.model, DCAT_VIEW_PERMISSION)
        if user is None or not getattr(user, "is_authenticated", False):
            if public_ids is None:
                return self.none()
            return self.filter(pk__in=public_ids)
        queryset = objects_for_user(user, DCAT_VIEW_PERMISSION, self)
        if public_ids is not None:
            queryset = queryset | self.filter(pk__in=public_ids)
        return queryset

    def from_organization(self, organization):
        """Only records published by ``organization``.

        The publisher is the owner of a service behind an evidencing
        relation; a record coupled under two organizations is part of both
        organizations' catalogues.

        For an organization's catalogue ask :meth:`exportable` with its
        ``organization`` parameter instead of filtering an answered page:
        the winner of an identity must be decided within the organization,
        not before it.

        Raises:
            ValueError: when no organization is named. The ownerless half of
                the registry is never a catalogue somebody asks for -- it is
                excluded by :meth:`exportable`, not selected by asking for
                ``None``.
        """
        if organization is None:
            raise ValueError(
                "from_organization() names no organization; the ownerless "
                "records of the registry are excluded by exportable(), they "
                "are never selected by asking for None.")
        return self.filter(
            Q(Exists(_curated_relations(organization=organization)))
            | Q(Exists(_delivered_relations(organization=organization))))

    def open_data(self):
        """Only records under an open licence.

        ``Licence.is_open_data`` is the one statement of it: a record
        without a licence and a record under a closed licence both stay
        out. A falsy ``licence_id`` never means open.

        For the open-data catalogue ask :meth:`exportable` with its
        ``open_data`` parameter instead of filtering an answered page: an
        identity whose winner is closed-licensed stays in the catalogue
        through its open copy, which a filter applied after the
        deduplication would drop.
        """
        return self.filter(licence__is_open_data=True)

    def complete(self):
        """Only records which carry a title and an identity of their own.

        A missing title or identity is a defect of the record, not a reason
        to invent a placeholder: the serialiser never exports a record the
        diagnostics name as incomplete.
        """
        return self._with_diagnostics().filter(
            dcat_missing_title=False, dcat_missing_identity=False)

    def canonical(self):
        """One record per dataset identity, decided by the database.

        The winner of an identity is the record with the most evidence --
        curated before delivered -- then the newest ``date_stamp``, then the
        ``file_identifier``, then the primary key: two runs answer the same
        winner, also when two services deliver the same dataset or a harvest
        stored the same identifier twice. Every other copy is shadowed;
        ``dcat_identity_copies`` of :meth:`with_dcat_identity` counts them so
        a diagnostic can name the ambiguity.
        """
        if "_dcat_row" in self.query.annotations:
            return self
        if "dcat_identity" not in self.query.annotations:
            self = self._with_identity()
        return self.annotate(
            _dcat_row=Window(
                expression=RowNumber(),
                partition_by=[F("dcat_identity")],
                order_by=[
                    F("dcat_evidence_rank").desc(),
                    F("date_stamp").desc(nulls_last=True),
                    F("file_identifier"),
                    F("pk"),
                ],
            ),
        ).filter(_dcat_row=1)

    def exportable(self, user=None, organization=None, open_data=False):
        """The public catalogue as ``user`` sees it, one row per dataset.

        The full policy in one statement: publication evidence, a
        resolvable organization, title and identity present, visible to
        ``user``, deduplicated to one record per identity, ordered
        deterministically.

        The operator's views name their scope as parameters, never on top
        of the answered rows: ``organization`` narrows to the records the
        given organization publishes and ``open_data`` to those under an
        open licence, and both are decided before :meth:`canonical` picks
        the winner of an identity. Filtering an answered page afterwards
        would drop a dataset whenever the global winner of its identity
        falls out of the scope while a copy of the same dataset would not:
        a record coupled under two organizations must answer both
        organizations' catalogues, and an identity whose delivered winner
        is closed-licensed must stay in the open-data catalogue through its
        open copy. The answer is the same as composing the filters onto an
        un-deduplicated selection, which is why the order of a correctly
        composed call does not matter while filtering a finished page does.

        The M2M rows of the DCAT nodes -- languages, categories, keywords,
        time extents -- travel with the answered rows so a graph build
        reads them from the prefetch cache, in ``DcatGraphBuilder``'s own
        deterministic python order, instead of asking the M2M table once
        per record. A build therefore takes this queryset, not a
        re-dissected list of its rows.
        """
        queryset = self._with_diagnostics().filter(
            dcat_publication_evidenced=True,
            dcat_has_organization=True,
            dcat_missing_title=False,
            dcat_missing_identity=False,
        )
        if organization is not None:
            queryset = queryset.from_organization(organization)
        if open_data:
            queryset = queryset.open_data()
        queryset = queryset.viewable_by(user)
        return queryset.canonical().order_by(
            "dcat_identity", "pk").select_related(
                "licence", "profile", "dataset_contact",
                "metadata_contact").prefetch_related(
                    "languages", "categories", "keywords",
                    "time_extents").defer("search_vector")

    def excluded(self, user=None):
        """The records :meth:`exportable` answers not, with their reasons.

        The complement over the same policy, taken over the rows ``user``
        may see: every record the caller may read and an export would miss,
        annotated by :meth:`with_dcat_identity` so the caller reads which
        rule refused it. Records the permission facade hides are never
        named here either -- the diagnostics answer for the visible half of
        the registry and nothing beyond it, so list, detail and diagnostics
        answer one and the same question (#734). A record shadowed by the
        winner of its identity is excluded without a diagnostic of its own
        -- the winner's row carries the identity and
        ``dcat_identity_copies`` counts the shadowed copies.
        """
        kept = self.exportable(user=user).values("pk")
        return self._with_diagnostics().exclude(pk__in=kept)\
            .viewable_by(user).order_by("pk")
