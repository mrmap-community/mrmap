"""The coupling of one dataset record to one element is stored once (#1483).

``MetadataRecord.add_metadata_relation`` asserts a coupling with
``get_or_create`` inside ``select_for_update``. The lock answers the case where
the row is already there; for a missing row it locks nothing at all, so two
writers of one couple - the same reference collected twice, a registration
beside an update - both saw no row and both wrote one. The service side of the
same table never had that hole, because its pairs are unique constraints since
their first migration; the dataset side is closed the same way here.

The key of the new constraints is the key the write path itself re-asserts on:
the pair beside ``is_internal`` and ``origin``, the two columns which say
*which* coupling of a pair a row is. The table holds rows of one couple on
purpose - the imported evidence of a document, the internal coupling a curator
maintains (``MetadataRelation.publication_kind``) and the EDITOR coupling a
collection finds standing beside the one it asserts itself, which
``tests/django/registry/tasks/tests_reference_work_queue.py`` pins - and a key
which left ``origin`` out refuses what that flow writes.

``DatasetCouplingUniquenessTests`` pins what the schema answers for the live
model: the constraints are part of the table since the initial migration, so
the refusal is asked of the schema itself.
"""

from django.db import IntegrityError, transaction
from django.test import TestCase

from mptt2.models import Tree

from registry.enums.metadata import MetadataOriginEnum
from registry.models.metadata import (DatasetMetadataRecord, MetadataContact,
                                      MetadataRelation, ReferenceSystem)
from registry.models.service import (FeatureType, Layer, WebFeatureService,
                                     WebMapService)

#: the described elements a dataset record may be coupled to. The check
#: constraint of ``MetadataRelation`` allows a dataset record beside these two
#: only, so they are also the only pair columns which need a constraint.
ELEMENTS = ('layer', 'feature_type')

#: the kinds of coupling one couple keeps a row of its own for: ``origin`` and
#: ``is_internal``, the columns ``add_metadata_relation`` keys its
#: ``get_or_create`` on beside the pair, which is what the pair constraint of
#: #1483 therefore compares
KINDS = {
    'imported evidence': (MetadataOriginEnum.CAPABILITIES.value, False),
    'curated coupling': (MetadataOriginEnum.EDITOR.value, True),
    # the shape the collection of an advertised document finds standing:
    # another origin, the same flag
    'curated from the catalogue': (MetadataOriginEnum.EDITOR.value, False),
}


class CouplingParts:
    """One dataset record, one layer and one feature type to couple it to."""

    def make_coupling_parts(self):
        """Create the couple's three parts for this test run.

        Not ``setUpTestData``: the rows are written per test so a case which
        mutates a coupling cannot leave its shape to the next one.
        """
        contact = MetadataContact.objects.create(name='Coupling contact')
        self.dataset = DatasetMetadataRecord.objects.create(
            metadata_contact=contact, dataset_contact=contact,
            title='Coupled dataset', code_space='de.mrmap.',
            code='coupled-dataset',
            file_identifier='de.mrmap.coupled-dataset')
        wms = WebMapService.objects.create(
            title='Coupling wms', version=130, origin=1,
            service_url='https://example.com/wms/coupling',
            metadata_contact=contact, service_contact=contact)
        self.layer = Layer.objects.create(
            service=wms, title='Coupled layer', identifier='coupled-layer',
            mptt_tree=Tree.objects.create(), mptt_lft=1, mptt_rgt=2,
            mptt_depth=0)
        wfs = WebFeatureService.objects.create(
            title='Coupling wfs', version=200, origin=1,
            service_url='https://example.com/wfs/coupling',
            metadata_contact=contact, service_contact=contact)
        self.feature_type = FeatureType.objects.create(
            service=wfs, title='Coupled feature type',
            identifier='coupled-feature-type',
            # committed by this file's own TransactionTestCase into the shared
            # parallel database - reuse it instead of colliding with it
            default_reference_system=ReferenceSystem.objects.get_or_create(
                code='', prefix='')[0])

    def element(self, name):
        """The described element one couple is about"""
        return getattr(self, name)


class DatasetCouplingUniquenessTests(CouplingParts, TestCase):
    """What the schema answers for one couple of a dataset record."""

    def setUp(self):
        super().setUp()
        self.make_coupling_parts()

    def test_the_same_reference_is_re_asserted_and_not_stacked(self):
        """The idempotence ``add_metadata_relation`` promises, unchanged.

        This is what the ``get_or_create`` was written for: collecting the same
        reference again answers the coupling which is already there.
        """
        first = self.dataset.add_metadata_relation(
            related_object=self.element('layer'))
        again = self.dataset.add_metadata_relation(
            related_object=self.element('layer'))

        self.assertEqual(first.pk, again.pk)
        self.assertEqual(MetadataRelation.objects.count(), 1)

    def test_the_second_row_of_a_couple_of_one_kind_is_refused(self):
        """The write the missing constraint let through (#1483).

        Each subtest names the element and the kind whose row is repeated: the
        two elements are separate constraints, so a copy-paste in one of them
        reads as green for the other, and a kind the key does not compare would
        let the race of #1483 through under its own ``origin``.
        """
        for element in ELEMENTS:
            for kind, (origin, is_internal) in KINDS.items():
                with self.subTest(element=element, kind=kind):
                    described = self.element(element)
                    self.dataset.add_metadata_relation(
                        related_object=described, origin=origin,
                        is_internal=is_internal)

                    with self.assertRaises(IntegrityError):
                        with transaction.atomic():
                            MetadataRelation.objects.create(
                                dataset_metadata=self.dataset,
                                **{element: described},
                                origin=origin, is_internal=is_internal)

                    self.assertEqual(
                        MetadataRelation.objects.filter(
                            dataset_metadata=self.dataset, origin=origin,
                            is_internal=is_internal,
                            **{element: described}).count(), 1,
                        'a second row of one coupling survived the constraint')

    def test_every_kind_of_a_couple_stays_a_row_of_its_own(self):
        """Why ``origin`` and ``is_internal`` belong to the key.

        Three rows of one pair are production readings, not test shapes: the
        evidence a capabilities document carried, the coupling a curator
        maintains in MrMap, and the EDITOR coupling a collection finds standing
        beside the one it asserts itself. A constraint over the bare pair - or
        over the pair plus one of the two columns - would refuse one of them,
        and the write path would answer an IntegrityError for a coupling it
        neither wrote nor may drop.
        """
        for element in ELEMENTS:
            with self.subTest(element=element):
                described = self.element(element)
                asserted = {
                    kind: self.dataset.add_metadata_relation(
                        related_object=described, origin=origin,
                        is_internal=is_internal).pk
                    for kind, (origin, is_internal) in KINDS.items()}

                self.assertEqual(
                    len(set(asserted.values())), len(KINDS),
                    'two kinds of one couple share a row')
                self.assertEqual(
                    MetadataRelation.objects.filter(
                        dataset_metadata=self.dataset,
                        **{element: described}).count(), len(KINDS))

                # and asserting one of them again answers its own row
                for kind, (origin, is_internal) in KINDS.items():
                    self.assertEqual(
                        self.dataset.add_metadata_relation(
                            related_object=described, origin=origin,
                            is_internal=is_internal).pk,
                        asserted[kind],
                        're-asserting a kind answered another kind of the pair')

    def test_a_row_without_an_element_is_no_couple_of_anything(self):
        """The record-only rows of the table are no pairs to compare.

        ``add_metadata_relation`` accepts no described element at all; the pair
        columns of such a row stay empty, which no pair constraint of the table
        has ever compared - not before this one and not after it.
        """
        for _ in range(2):
            MetadataRelation.objects.create(
                dataset_metadata=self.dataset,
                origin=MetadataOriginEnum.CATALOGUE.value)

        self.assertEqual(
            MetadataRelation.objects.filter(
                dataset_metadata=self.dataset, layer__isnull=True,
                feature_type__isnull=True).count(), 2)
