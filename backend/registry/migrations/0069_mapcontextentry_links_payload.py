# Written by hand for issue #1284 (MC-4), in the shape ``makemigrations``
# answers for it; the deployment runner has no django install to generate it.
#
# ``MapContextEntry.links_payload`` stores the ``properties.links`` member of
# an imported OWS Context feature verbatim: its relation types and its
# ``via`` reference name external documents which are no registered records
# and could not be derived from anything else, so the export answers them
# from the row and the document survives save/reopen unchanged. The history
# table carries the column as simple_history builds it (#1284).
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('registry', '0068_backfill_map_context_entries'),
    ]

    operations = [
        migrations.AddField(
            model_name='mapcontextentry',
            name='links_payload',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='the links of this entry as imported, stored '
                          'verbatim, including the via reference of a by '
                          'reference content.',
                verbose_name='links payload'),
        ),
        migrations.AddField(
            model_name='historicalmapcontextentry',
            name='links_payload',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='the links of this entry as imported, stored '
                          'verbatim, including the via reference of a by '
                          'reference content.',
                verbose_name='links payload'),
        ),
    ]
