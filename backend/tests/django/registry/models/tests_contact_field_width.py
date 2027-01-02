"""#1211: a contact address of a real Capabilities document is storable.

Registering the WMS "ZDM der GDWS Standort Kiel" failed hard with
``value too long for type character varying(100)`` without naming the field:
its ``ContactInformation`` address is free ISO/OGC text over 100 characters,
while every ``MetadataContact`` field except ``name`` and ``person_name`` was
capped at 100. The INSERT of that statement is made by the persistence
handler's ``bulk_create`` with ``ignore_conflicts`` -- a path which never asks
the model for validation -- so the raw ``DataError`` refused the whole
registration transaction and the service could not be registered at all.

The nine narrow fields answer 255 now, which is what the columns of a fresh
database are built with. So the width is asked of the model, where it is
declared, and the statement which failed in the report is kept green over the
handler path which made it -- the path no model validation guards.
"""

from django.test import TestCase

from registry.mappers.persistence.handler import PersistenceHandler
from registry.models.metadata import MetadataContact

# the contact of the failing INSERT, as the issue quotes it; the long free-text
# address is what the narrow column refused, so it is carried verbatim
REPORT_CONTACT = dict(
    name='Zentrales Datenmanagement der GDWS Standort Kiel',
    address=('Zentrales Datenmanagement der GDWS Standort Kiel beim '
             'Wasserstraßen- und Schifffahrtsamt Elbe-Nordsee, Fachbereich '
             'Fachdienste und Projekte, Moorweidenstrasse 14'))

#: the nine free-text fields which were capped at 100 and answer 255 now;
#: ``name`` and ``person_name`` were never narrow and are named apart
WIDE_FIELDS = (
    'email', 'phone', 'facsimile', 'city', 'postal_code', 'address_type',
    'address', 'state_or_province', 'country')


class ContactWidthTest(TestCase):
    """The columns of a contact are wide enough for the report's address."""

    def test_the_free_text_fields_answer_255(self):
        for name in WIDE_FIELDS:
            with self.subTest(field=name):
                self.assertEqual(
                    255, MetadataContact._meta.get_field(name).max_length,
                    f'{name} is narrow again, which is what refused #1211')

    def test_the_address_of_the_report_fits_the_column_it_was_refused_by(self):
        self.assertGreater(len(REPORT_CONTACT['address']), 100)
        self.assertLessEqual(
            len(REPORT_CONTACT['address']),
            MetadataContact._meta.get_field('address').max_length)


class ContactRegistrationPathTest(TestCase):
    """The statement which failed in the report runs green on current schema."""

    def test_the_persistence_handler_stores_the_address_of_the_report(self):
        """Not a plain save: the lookup tables go through the handler's one
        ``bulk_create`` with ``ignore_conflicts``, which is the INSERT the
        issue captured with a ``CaptureQueriesContext`` and which never
        reaches a model-level validation."""
        PersistenceHandler(mapper=None)._persist_get_or_create(
            [MetadataContact(**REPORT_CONTACT)])

        self.assertEqual(
            list(MetadataContact.objects.filter(
                name=REPORT_CONTACT['name'])
                .values_list('address', flat=True)),
            [REPORT_CONTACT['address']])
