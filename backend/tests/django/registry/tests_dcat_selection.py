"""The one selection policy of the DCAT catalogue (#1897).

``registry.querys.dcat.DcatRecordQuerySet`` decides which dataset metadata
records a DCAT serialisation exports, and which record represents a dataset
when the registry holds several of them. Pinned here, from the acceptance
criteria of the issue and the authoritative contracts - the coupling policy
of ``MetadataRelationQuerySet``, the owner of ``OgcService`` (#733), the
permission facade of #734 with the public axis of #739, and
``Licence.is_open_data``:

* publication is evidence, never a second state: the curated kind of the
  coupling policy publishes, an imported coupling publishes through a live
  element, the ``local_only`` kind never publishes, and a record without any
  coupling - metadata without a download - is not published;
* the publisher is the owner of the service behind an evidencing relation:
  a record whose evidence names no owner is excluded with
  ``dcat_no_organization``, never assigned to an organization by guessing;
* identity is ``resource_identifier``, falling back to ``file_identifier``:
  the same dataset of several services, or a duplicated identifier, is
  exported exactly once, decided deterministically by evidence, date stamp,
  identifier and primary key - identical on every run;
* a missing title or identity excludes the record with a diagnostic naming
  the defect; no placeholder is ever invented for it;
* open data is ``Licence.is_open_data`` alone - an absent licence is not
  open, a closed licence is not open;
* visibility is the facade's own answer, the anonymous caller sees exactly
  the rows the anonymous viewer grant opens;
* the whole answer is one bounded statement, the heavy columns deferred.
"""
from datetime import datetime, timezone
from uuid import uuid4

from accounts.models.groups import Organization
from accounts.utils import ensure_anonymous_viewer
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from extras.permissions import set_public
from guardian.shortcuts import assign_perm
from mptt2.models import Tree
from registry.enums.metadata import MetadataOriginEnum
from registry.models.metadata import (DatasetMetadataRecord, Licence,
                                      MetadataContact, MetadataRelation,
                                      ReferenceSystem, ServiceMetadataRecord)
from registry.models.service import (FeatureType, Layer, WebFeatureService,
                                     WebMapService)

EDITOR = MetadataOriginEnum.EDITOR.value
CAPABILITIES = MetadataOriginEnum.CAPABILITIES.value


class DcatFixtures:
    """The parts a DCAT selection is decided over, one call each."""

    # an explicit ``organization=None`` of published() is a real fixture --
    # a service without an owner -- and must not fall back to the default
    _UNSET = object()

    @classmethod
    def setUpTestData(cls):
        ensure_anonymous_viewer()
        cls.contact = MetadataContact.objects.create(name="DCAT contact")
        cls.organization = Organization.objects.create(name="DCAT org")
        cls.other_organization = Organization.objects.create(
            name="DCAT other org")
        cls.open_licence = Licence.objects.create(
            identifier="dcat-open", name="Open", description="",
            is_open_data=True)
        cls.closed_licence = Licence.objects.create(
            identifier="dcat-closed", name="Closed", description="",
            is_open_data=False)
        # the blank reference system is committed by the coupling dedupe migration's
        # TransactionTestCase into the shared parallel database - reuse it
        cls.reference = ReferenceSystem.objects.get_or_create(
            code='', prefix='')[0]
        user_model = get_user_model()
        cls.user = user_model.objects.create(username="dcat-user")
        cls.superuser = user_model.objects.create(
            username="dcat-admin", is_superuser=True, is_staff=True)

    def wms(self, organization=None, is_active=True, candidate_of=None,
            url=None):
        return WebMapService.objects.create(
            title="DCAT wms", version=130, origin=CAPABILITIES,
            service_url=url or f"https://example.com/wms/{uuid4().hex}",
            metadata_contact=self.contact, service_contact=self.contact,
            owner=organization, is_active=is_active,
            update_candidate_of=candidate_of)

    def wfs(self, organization=None, is_active=True):
        return WebFeatureService.objects.create(
            title="DCAT wfs", version=200, origin=CAPABILITIES,
            service_url=f"https://example.com/wfs/{uuid4().hex}",
            metadata_contact=self.contact, service_contact=self.contact,
            owner=organization, is_active=is_active)

    def layer(self, service, is_active=True):
        return Layer.objects.create(
            service=service, title="DCAT layer",
            identifier=f"dcat-layer-{uuid4().hex}", is_active=is_active,
            mptt_tree=Tree.objects.create(), mptt_lft=1, mptt_rgt=2,
            mptt_depth=0)

    def feature_type(self, service, is_active=True):
        return FeatureType.objects.create(
            service=service, title="DCAT feature type",
            identifier=f"dcat-ft-{uuid4().hex}",
            default_reference_system=self.reference, is_active=is_active)

    def record(self, title="DCAT dataset", code_space="de.mrmap.",
               code=None, file_identifier=None, **kwargs):
        if code is None:
            code = f"dcat-{uuid4().hex}"
        if file_identifier is None:
            file_identifier = f"de.mrmap.{code}"
        return DatasetMetadataRecord.objects.create(
            metadata_contact=self.contact, dataset_contact=self.contact,
            title=title, code_space=code_space, code=code,
            file_identifier=file_identifier, **kwargs)

    def couple(self, record, element, curated=True):
        """Couple a record to a layer or feature type, curated or imported.

        The two kinds of evidence of the coupling policy: the curator's own
        publish decision (``publishable()``) and a link found in an imported
        document (``imported_evidence()``).
        """
        return record.add_metadata_relation(
            element,
            origin=EDITOR if curated else CAPABILITIES,
            is_internal=curated)

    def published(self, record, organization=_UNSET, curated=True):
        """The shortest way to an exportable record: one live owned layer.

        Only an unnamed organization defaults to ``cls.organization``; an
        explicit ``None`` publishes through a service without an owner --
        the ownerless half of the registry, which ``exportable`` excludes.
        """
        service = self.wms(
            self.organization if organization is self._UNSET else organization)
        element = self.layer(service)
        self.couple(record, element, curated=curated)
        return service, element

    def ids(self, queryset):
        return list(queryset.values_list("pk", flat=True))


class PublicationEvidenceTests(DcatFixtures, TestCase):
    """Publication is the evidence of the coupling policy, nothing else."""

    def test_a_curated_record_is_exported_a_record_without_evidence_is_not(self):
        published = self.record(code="curated")
        self.published(published)
        silent = self.record(code="silent")

        exported = self.ids(DatasetMetadataRecord.dcat_records.exportable(
            user=self.superuser))

        self.assertEqual(exported, [published.pk])
        excluded = DatasetMetadataRecord.dcat_records.excluded(
            user=self.superuser).get(pk=silent.pk)
        self.assertTrue(excluded.dcat_no_publication_evidence)
        self.assertFalse(excluded.dcat_publication_evidenced)

    def test_an_imported_coupling_delivers_through_a_live_element(self):
        record = self.record(code="imported")
        self.published(record, curated=False)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser)),
            [record.pk])

    def test_an_imported_coupling_of_an_inactive_service_delivers_nothing(self):
        record = self.record(code="inactive")
        service = self.wms(self.organization, is_active=False)
        element = self.layer(service, is_active=False)
        self.couple(record, element, curated=False)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser)), [])
        row = DatasetMetadataRecord.dcat_records.excluded(
            user=self.superuser).get(pk=record.pk)
        self.assertTrue(row.dcat_no_publication_evidence)

    def test_an_imported_coupling_of_an_inactive_element_delivers_nothing(self):
        """A deactivated layer of a live service delivers nothing either."""
        record = self.record(code="inactive_layer")
        service = self.wms(self.organization)
        self.couple(record, self.layer(service, is_active=False),
                    curated=False)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser)), [])

    def test_a_candidate_service_delivers_nothing(self):
        """The pending update of a service is not the published service."""
        published_service = self.wms(self.organization,
                                     url="https://example.com/wms/live")
        candidate = self.wms(self.organization, candidate_of=published_service,
                             url="https://example.com/wms/candidate")
        record = self.record(code="candidate")
        self.couple(record, self.layer(candidate), curated=False)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser)), [])

    def test_a_local_only_relation_evidences_nothing(self):
        """The hidden kind of the coupling policy never publishes (#1483)."""
        record = self.record(code="hidden")
        service = self.wms(self.organization)
        element = self.layer(service)
        record.add_metadata_relation(
            element, origin=CAPABILITIES, is_internal=True)
        row = MetadataRelation.objects.get(dataset_metadata=record)
        self.assertFalse(row.is_publishable)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser)), [])

    def test_a_record_pair_without_a_service_names_no_publisher(self):
        """Metadata without a download: evidenced, but nobody publishes it."""
        record = self.record(code="pair-only")
        service_record = ServiceMetadataRecord.objects.create(
            metadata_contact=self.contact, title="DCAT service metadata",
            code="dcat-service-record",
            file_identifier="de.mrmap.dcat-service-record")
        record.add_record_relation(
            service_record, origin=EDITOR, is_internal=True)

        # the curator's pair is the curated kind of the coupling policy, so it
        # is evidence -- but it names no service and therefore no publisher
        self.assertTrue(
            DatasetMetadataRecord.dcat_records
            .publication_evidenced().filter(pk=record.pk).exists())
        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser)), [])
        row = DatasetMetadataRecord.dcat_records.excluded(
            user=self.superuser).get(pk=record.pk)
        self.assertTrue(row.dcat_publication_evidenced)
        self.assertFalse(row.dcat_no_publication_evidence)
        self.assertTrue(row.dcat_no_organization)


class OrganizationTests(DcatFixtures, TestCase):
    """The publisher is the owner of the evidencing service (#733)."""

    def test_a_record_whose_evidence_names_no_owner_is_excluded_not_guessed(self):
        record = self.record(code="ownerless")
        self.published(record, organization=None)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser)), [])
        row = DatasetMetadataRecord.dcat_records.excluded(
            user=self.superuser).get(pk=record.pk)
        self.assertTrue(row.dcat_publication_evidenced)
        self.assertFalse(row.dcat_has_organization)
        self.assertTrue(row.dcat_no_organization)

    def test_a_record_of_two_organizations_answers_both_catalogues(self):
        record = self.record(code="two-orgs")
        self.published(record, organization=self.organization)
        self.couple(record, self.feature_type(
            self.wfs(self.other_organization)))

        dcat = DatasetMetadataRecord.dcat_records
        self.assertEqual(
            self.ids(dcat.exportable(user=self.superuser,
                                     organization=self.organization)),
            [record.pk])
        self.assertEqual(
            self.ids(dcat.exportable(user=self.superuser,
                                     organization=self.other_organization)),
            [record.pk])

    def test_from_organization_of_the_other_organization_narrows_the_page(self):
        own = self.record(code="own")
        self.published(own, organization=self.organization)
        foreign = self.record(code="foreign")
        self.published(foreign, organization=self.other_organization)

        dcat = DatasetMetadataRecord.dcat_records
        self.assertEqual(
            self.ids(dcat.exportable(user=self.superuser,
                                     organization=self.organization)),
            [own.pk])
        self.assertEqual(
            self.ids(dcat.exportable(user=self.superuser,
                                     organization=self.other_organization)),
            [foreign.pk])

    def test_a_duplicate_identity_spanning_organizations_answers_both_catalogues(self):
        """The scope is decided within the organization, not after the dedup.

        The fixture of the cross-organization duplicate: one identity, one
        record of each organization, equal evidence and equal date stamps --
        so the winner of the global answer is this organization's row. The
        other organization's catalogue must still answer the dataset through
        its own row of that organization: filtering an already deduplicated
        page would drop it, which is why the scope is a parameter of
        :meth:`exportable` decided before ``canonical``.
        """
        same_date = datetime(2020, 1, 1, tzinfo=timezone.utc)
        own = self.record(code="cross", code_space="de.mrmap.",
                          file_identifier="de.mrmap.cross.first",
                          date_stamp=same_date)
        self.published(own, organization=self.organization, curated=False)
        foreign = self.record(code="cross", code_space="de.mrmap.",
                              file_identifier="de.mrmap.cross.second",
                              date_stamp=same_date)
        self.published(foreign, organization=self.other_organization,
                       curated=False)

        dcat = DatasetMetadataRecord.dcat_records
        # globally the identity is represented by this organization's row
        self.assertEqual(
            self.ids(dcat.exportable(user=self.superuser)), [own.pk])
        # and both organization catalogues answer the dataset
        self.assertEqual(
            self.ids(dcat.exportable(user=self.superuser,
                                     organization=self.organization)),
            [own.pk])
        self.assertEqual(
            self.ids(dcat.exportable(user=self.superuser,
                                     organization=self.other_organization)),
            [foreign.pk])
        # the same answer as deciding the scope onto an un-deduplicated
        # selection before the deduplication
        self.assertEqual(
            self.ids(dcat.from_organization(
                self.other_organization).exportable(user=self.superuser)),
            [foreign.pk])

    def test_the_open_data_catalogue_keeps_the_open_copy_of_an_identity(self):
        """A closed-licensed winner does not drop the dataset from open data.

        The delivered winner of the identity carries a closed licence while
        the copy of the other organization is open data: the registry does
        hold an open dataset of that identity, so the open-data catalogue
        must answer it through its open copy.
        """
        same_date = datetime(2020, 1, 1, tzinfo=timezone.utc)
        closed = self.record(code="licence-duel", code_space="de.mrmap.",
                             file_identifier="de.mrmap.licence-duel.a",
                             date_stamp=same_date,
                             licence=self.closed_licence)
        self.published(closed, curated=False)
        open_copy = self.record(code="licence-duel", code_space="de.mrmap.",
                                file_identifier="de.mrmap.licence-duel.b",
                                date_stamp=same_date,
                                licence=self.open_licence)
        self.published(open_copy, organization=self.other_organization,
                       curated=False)

        dcat = DatasetMetadataRecord.dcat_records
        # globally the closed-licensed copy represents the identity ...
        self.assertEqual(
            self.ids(dcat.exportable(user=self.superuser)), [closed.pk])
        # ... the open copy keeps the dataset in the open-data catalogue
        self.assertEqual(
            self.ids(dcat.exportable(user=self.superuser, open_data=True)),
            [open_copy.pk])

    def test_asking_for_no_organization_is_refused(self):
        with self.assertRaises(ValueError):
            DatasetMetadataRecord.dcat_records.from_organization(None)


class IdentityTests(DcatFixtures, TestCase):
    """One dataset is exported once, decided deterministically."""

    def test_the_same_dataset_of_two_services_is_exported_once(self):
        # equal evidence and equal date stamps: the winner of the identity
        # is decided by the file_identifier, the third tie break of canonical
        same_date = datetime(2020, 1, 1, tzinfo=timezone.utc)
        first = self.record(code="same", code_space="de.mrmap.",
                            file_identifier="de.mrmap.same.first",
                            date_stamp=same_date)
        self.published(first, organization=self.organization, curated=False)
        second = self.record(code="same", code_space="de.mrmap.",
                             file_identifier="de.mrmap.same.second",
                             date_stamp=same_date)
        self.published(second, organization=self.other_organization,
                       curated=False)

        dcat = DatasetMetadataRecord.dcat_records
        exported = list(dcat.exportable(user=self.superuser))
        self.assertEqual([record.pk for record in exported], [first.pk])
        self.assertEqual(exported[0].dcat_identity, "de.mrmap.same")
        self.assertEqual(exported[0].dcat_identity_copies, 2)

    def test_the_stronger_evidence_wins_an_identity(self):
        delivered = self.record(code="duel",
                                file_identifier="de.mrmap.duel.delivered")
        self.published(delivered, curated=False)
        curated = self.record(code="duel",
                              file_identifier="de.mrmap.duel.curated")
        self.published(curated, organization=self.other_organization,
                       curated=True)

        exported = self.ids(DatasetMetadataRecord.dcat_records.exportable(
            user=self.superuser))
        self.assertEqual(exported, [curated.pk])

    def test_the_newest_date_stamp_wins_equal_evidence_deterministically(self):
        older = self.record(code="equal", file_identifier="de.mrmap.equal.a",
                            date_stamp=datetime(2020, 1, 1, tzinfo=timezone.utc))
        self.published(older, curated=False)
        newer = self.record(code="equal", file_identifier="de.mrmap.equal.b",
                            date_stamp=datetime(2024, 1, 1, tzinfo=timezone.utc))
        self.published(newer, organization=self.other_organization,
                       curated=False)

        dcat = DatasetMetadataRecord.dcat_records
        first = self.ids(dcat.exportable(user=self.superuser))
        second = self.ids(dcat.exportable(user=self.superuser))
        self.assertEqual(first, [newer.pk])
        self.assertEqual(first, second, "the deduplication is not deterministic")

    def test_the_file_identifier_is_the_identity_of_a_record_without_a_code(self):
        record = self.record(code="", code_space="",
                             file_identifier="de.mrmap.identity.only")
        self.published(record)

        exported = list(DatasetMetadataRecord.dcat_records.exportable(
            user=self.superuser))
        self.assertEqual([item.pk for item in exported], [record.pk])
        self.assertEqual(exported[0].dcat_identity,
                         "de.mrmap.identity.only")

    def test_a_duplicated_identity_is_exported_once_and_counted(self):
        first = self.record(code="dup", code_space="de.mrmap.",
                            file_identifier="de.mrmap.dup.one")
        self.published(first)
        second = self.record(code="dup", code_space="de.mrmap.",
                             file_identifier="de.mrmap.dup.two")
        self.published(second, organization=self.other_organization)

        dcat = DatasetMetadataRecord.dcat_records
        winners = list(dcat.exportable(user=self.superuser))
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0].dcat_identity_copies, 2)
        shadowed = dcat.excluded(user=self.superuser).get(pk=second.pk) \
            if winners[0].pk == first.pk else \
            dcat.excluded(user=self.superuser).get(pk=first.pk)
        self.assertEqual(shadowed.dcat_identity, "de.mrmap.dup")


class CompletenessTests(DcatFixtures, TestCase):
    """A defect of the record is a diagnostic, never a placeholder."""

    def test_a_record_without_a_title_is_excluded_with_its_diagnostic(self):
        record = self.record(title="", code="untitled")
        self.published(record)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser)), [])
        row = DatasetMetadataRecord.dcat_records.excluded(
            user=self.superuser).get(pk=record.pk)
        self.assertTrue(row.dcat_missing_title)
        self.assertFalse(row.dcat_missing_identity)

    def test_a_record_without_any_identity_is_excluded_never_invented(self):
        record = self.record(code="", code_space="", file_identifier="")
        self.published(record)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser)), [])
        row = DatasetMetadataRecord.dcat_records.excluded(
            user=self.superuser).get(pk=record.pk)
        self.assertTrue(row.dcat_missing_identity)
        self.assertEqual(row.dcat_identity, "")

    def test_complete_narrows_to_the_records_carrying_title_and_identity(self):
        complete = self.record(code="complete")
        self.published(complete)
        nameless = self.record(title="", code="nameless")
        self.published(nameless)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records
                     .publication_evidenced().complete()),
            [complete.pk])


class OpenDataTests(DcatFixtures, TestCase):
    """Open data is the licence's own statement, never its absence."""

    def test_only_a_licence_which_is_open_data_is_open_data(self):
        open_data = self.record(code="open", licence=self.open_licence)
        self.published(open_data)
        closed = self.record(code="closed", licence=self.closed_licence)
        self.published(closed)
        unlicensed = self.record(code="unlicensed")
        self.published(unlicensed)

        dcat = DatasetMetadataRecord.dcat_records
        self.assertEqual(
            self.ids(dcat.exportable(user=self.superuser, open_data=True)),
            [open_data.pk])
        self.assertEqual(
            self.ids(dcat.open_data().filter(
                pk__in=[closed.pk, unlicensed.pk])), [])


class VisibilityTests(DcatFixtures, TestCase):
    """Visibility is the answer of the facade of #734, list and detail alike."""

    def setUp(self):
        self.public = self.record(code="public")
        self.published(self.public)
        self.internal = self.record(code="internal")
        self.published(self.internal,
                       organization=self.other_organization)

    def test_the_anonymous_caller_sees_the_public_half_only(self):
        set_public(self.public, True)

        dcat = DatasetMetadataRecord.dcat_records
        self.assertEqual(
            self.ids(dcat.exportable()), [self.public.pk])
        self.assertEqual(
            self.ids(dcat.exportable(user=self.user)), [self.public.pk])
        # the granted user reaches this row only through the public-axis
        # union of viewable_by(); the policy annotations the serialiser
        # reads off exportable() rows must survive that path
        exported = list(dcat.exportable(user=self.user))
        self.assertEqual(exported[0].dcat_identity, "de.mrmap.public")
        self.assertEqual(exported[0].dcat_identity_copies, 1)

    def test_unpublishing_takes_the_record_back_of_the_public_catalogue(self):
        set_public(self.public, True)
        set_public(self.public, False)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable()), [])

    def test_a_granted_user_sees_the_granted_record(self):
        assign_perm("registry.view_datasetmetadatarecord", self.user,
                    self.internal)

        self.assertEqual(
            self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.user)), [self.internal.pk])

    def test_the_superuser_sees_the_whole_catalogue(self):
        self.assertEqual(
            set(self.ids(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser))),
            {self.public.pk, self.internal.pk})

    def test_excluded_is_the_complement_of_exportable(self):
        """For a caller allowed everything the answer is the whole table."""
        set_public(self.public, True)

        dcat = DatasetMetadataRecord.dcat_records
        kept = set(self.ids(dcat.exportable(user=self.superuser)))
        missed = set(self.ids(dcat.excluded(user=self.superuser)))
        all_records = set(DatasetMetadataRecord.objects.values_list(
            "pk", flat=True))
        self.assertEqual(kept | missed, all_records)
        self.assertFalse(kept & missed)

    def test_excluded_answers_only_records_the_caller_may_read(self):
        """The diagnostics never name a row the facade hides (#734).

        The complement of :meth:`exportable` is taken over the rows the
        caller may see: a record the permission facade keeps from this user
        is absent from the diagnostics too, so a diagnostics endpoint can
        never answer the private inventory of the registry.
        """
        set_public(self.public, True)

        dcat = DatasetMetadataRecord.dcat_records
        kept = set(self.ids(dcat.exportable(user=self.user)))
        missed = set(self.ids(dcat.excluded(user=self.user)))
        viewable = set(self.ids(dcat.viewable_by(self.user)))

        self.assertEqual(kept | missed, viewable)
        self.assertFalse(kept & missed)
        self.assertEqual(kept, {self.public.pk})
        self.assertNotIn(self.internal.pk, missed)
        self.assertNotIn(self.internal.pk, viewable)

    def test_the_anonymous_excluded_answers_the_public_rows_only(self):
        set_public(self.public, True)

        dcat = DatasetMetadataRecord.dcat_records
        # a published public record without any evidence is the only
        # diagnostic the anonymous caller is told about
        silent_public = self.record(code="silent-public")
        set_public(silent_public, True)
        self.assertTrue(set(self.ids(dcat.excluded())).issubset(
            set(self.ids(dcat.viewable_by(None)))))
        self.assertEqual(set(self.ids(dcat.excluded())), {silent_public.pk})
        row = dcat.excluded().get(pk=silent_public.pk)
        self.assertTrue(row.dcat_no_publication_evidence)


class BoundedQueryTests(DcatFixtures, TestCase):
    """The whole catalogue answers in one bounded statement."""

    def test_the_whole_selection_is_one_query_without_the_heavy_columns(self):
        for index in range(5):
            record = self.record(code=f"bounded-{index}")
            self.published(record)

        with CaptureQueriesContext(connection) as queries:
            exported = list(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser))

        self.assertEqual(len(exported), 5)
        record_queries = [query["sql"] for query in queries.captured_queries
                          if '"registry_datasetmetadatarecord"'
                          in query["sql"]]
        self.assertEqual(
            len(record_queries), 1,
            "the selection needed one statement per catalogue, not per row")
        for sql in record_queries:
            self.assertNotIn('"search_vector"', sql)

    def test_a_scoped_catalogue_stays_one_statement(self):
        """The scope joins the dedup statement, it is no second pass."""
        record = self.record(code="scoped", licence=self.open_licence)
        self.published(record)

        with CaptureQueriesContext(connection) as queries:
            exported = list(DatasetMetadataRecord.dcat_records.exportable(
                user=self.superuser, organization=self.organization,
                open_data=True))

        self.assertEqual([record.pk], [item.pk for item in exported])
        record_queries = [query["sql"] for query in queries.captured_queries
                          if '"registry_datasetmetadatarecord"'
                          in query["sql"]]
        self.assertEqual(
            len(record_queries), 1,
            "the scoped selection needed one statement per catalogue too")
