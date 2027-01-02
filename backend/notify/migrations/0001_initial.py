"""What the deployment reports about itself (#1849).

The incidents and the background processes as the models of this app declare
them today, without the foreign keys which reach into ``registry``: those
cross the cycle between the two apps and arrive with ``0002``. The chain was
rebuilt from the present models for the 0.x reset of ADR-0002 §5; the
statements which only ever moved an existing database forward - the retired
threads relation being emptied into ``celery_task_ids`` and the log before it
went - have no row to act on here.
"""

import django.contrib.postgres.fields
import django.db.models.deletion
import django.utils.timezone
import notify.models
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('contenttypes', '0002_remove_content_type_name'),
    ]

    operations = [
        migrations.CreateModel(
            name='OperationalIncident',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, help_text='the stable identifier of the incident, referable by later integrations independently of its dedup key', primary_key=True, serialize=False, verbose_name='id')),
                ('dedup_key', models.CharField(editable=False, help_text='the stable key of the problem behind this incident; while an incident with the key is active, a recurrence of the same problem raises its count instead of creating another row', max_length=255, verbose_name='dedup key')),
                ('code', models.CharField(help_text='the structured incident code, stable per meaning; publishers of the same problem report the same code and never a new one', max_length=64, verbose_name='code')),
                ('source', models.CharField(choices=[('harvesting', 'harvesting'), ('update', 'update'), ('monitoring', 'monitoring'), ('system', 'system')], help_text='which domain of the deployment raised the incident: harvesting, update, monitoring or the deployment itself', max_length=32, verbose_name='source')),
                ('severity', models.CharField(choices=[('warning', 'warning'), ('error', 'error')], help_text='how much attention the incident asks for; a retry is a warning, its exhaustion an error of the same code', max_length=16, verbose_name='severity')),
                ('status', models.CharField(choices=[('active', 'active'), ('resolved', 'resolved')], default='active', editable=False, help_text='the lifecycle of the incident: active while the problem stands, resolved once recovery resolved it; a resolution is terminal', max_length=16, verbose_name='status')),
                ('first_occurred_at', models.DateTimeField(editable=False, help_text='the moment the incident was reported for the first time', verbose_name='first occurrence')),
                ('last_occurred_at', models.DateTimeField(editable=False, help_text='the moment the incident was reported for the last time; every recurrence moves it', verbose_name='last occurrence')),
                ('occurrence_count', models.PositiveIntegerField(default=1, editable=False, help_text='how often the problem behind the dedup key was reported while the incident was active', verbose_name='occurrence count')),
                ('summary', models.CharField(help_text='the safe, human readable summary of the incident; it never carries a credential, a raw response or a stack trace', max_length=512, verbose_name='summary')),
                ('details', models.JSONField(blank=True, default=dict, help_text='redacted, bounded structured metadata of the incident; the full evidence stays in the log of the reported process', verbose_name='details')),
                ('retry_count', models.PositiveIntegerField(default=0, editable=False, help_text='how many retries the reporting operation told with its last report, or none where it knows none', verbose_name='retry count')),
                ('retry_scheduled_until', models.DateTimeField(blank=True, editable=False, help_text='until when the next attempt of the reported operation is due; while this window is open the incident reports a retry, not a failure', null=True, verbose_name='retry scheduled until')),
                ('resolved_at', models.DateTimeField(blank=True, editable=False, help_text='the moment recovery resolved the incident, empty while it is active', null=True, verbose_name='resolved at')),
                ('date_created', models.DateTimeField(default=django.utils.timezone.now, editable=False, help_text='Datetime field when the incident was created in UTC', verbose_name='Created DateTime')),
            ],
            options={
                'verbose_name': 'Operational Incident',
                'verbose_name_plural': 'Operational Incidents',
                'ordering': ['-last_occurred_at', 'id'],
            },
        ),
        migrations.CreateModel(
            name='BackgroundProcess',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('status', models.PositiveSmallIntegerField(choices=[(0, 'pending'), (1, 'running'), (2, 'completed'), (3, 'failed'), (4, 'aborted')], default=0, editable=False)),
                ('celery_task_ids', django.contrib.postgres.fields.ArrayField(base_field=models.UUIDField(), blank=True, default=list)),
                ('date_created', models.DateTimeField(blank=True, default=django.utils.timezone.now, help_text='Datetime field when the process was created in UTC', null=True, verbose_name='Created DateTime')),
                ('done_at', models.DateTimeField(blank=True, help_text='Datetime field when the process was completed in UTC', null=True, verbose_name='Completed DateTime')),
                ('phase', models.CharField(help_text='Current phase of the process', max_length=512, verbose_name='phase')),
                ('total_steps', models.IntegerField(default=None, help_text='total steps of processing', null=True, verbose_name='total')),
                ('done_steps', models.IntegerField(default=0, help_text='done steps of processing', verbose_name='done')),
                ('process_type', models.CharField(choices=[('harvesting', 'Harvesting'), ('monitoring', 'Monitoring'), ('registering', 'Registering'), ('update', 'Update')], help_text='tells you what kind of process this is', max_length=32, verbose_name='process type')),
                ('description', models.CharField(help_text='Human readable description of what this process does', max_length=512, verbose_name='description')),
                ('related_id', models.UUIDField(blank=True, null=True)),
                ('revision', models.PositiveIntegerField(default=0, editable=False, help_text='counter of the state reports of this process; every message about the process carries the revision it reported, so a client which receives an older one out of order can drop it', verbose_name='revision')),
                ('action_required', models.BooleanField(default=False, editable=False, help_text='a reporter decided that this process stands until a human acts; it is set by the watchdog of a stalled import and by an update which waits for its review and cleared when the work goes on', verbose_name='action required')),
                ('retry_count', models.PositiveIntegerField(default=0, editable=False, help_text='how many retries of its tasks the process has reported since it was created', verbose_name='retry count')),
                ('retry_reason', models.CharField(blank=True, default='', editable=False, help_text='what the last reported retry of a task of this process failed on', max_length=512, verbose_name='retry reason')),
                ('retry_scheduled_until', models.DateTimeField(blank=True, editable=False, help_text='until when the next attempt of the retried task is due; while this window is open the process reports itself as retrying', null=True, verbose_name='retry scheduled until')),
                ('references_total', models.IntegerField(default=None, editable=False, help_text='how many metadata references the collection of this process planned; empty where the process collected no references', null=True, verbose_name='references total')),
                ('references_stored', models.IntegerField(default=None, editable=False, help_text='how many references of the collection produced a stored metadata record', null=True, verbose_name='references stored')),
                ('references_failed', models.IntegerField(default=None, editable=False, help_text='how many references of the collection could not be collected, including the documents which carry no identifiable record', null=True, verbose_name='references failed')),
                ('references_skipped', models.IntegerField(default=None, editable=False, help_text='how many references the collection planned but never reported an outcome for', null=True, verbose_name='references skipped')),
                ('references_plan_sealed', models.BooleanField(default=False, editable=False, help_text='the collection of this process planned its references exactly once; a duplicate planning delivery never reopens it', verbose_name='references plan sealed')),
                ('related_resource_type', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, to='contenttypes.contenttype')),
            ],
            options={
                'verbose_name': 'Background Process',
                'verbose_name_plural': 'Background Processes',
            },
        ),
        migrations.CreateModel(
            name='BackgroundProcessLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('log_type', models.CharField(choices=[('error', 'Error'), ('warning', 'Warning'), ('info', 'Info')], max_length=10)),
                ('description', models.TextField(blank=True, default='', verbose_name='Description')),
                ('date', models.DateTimeField(default=django.utils.timezone.now, help_text='Datetime field when the task result was created in UTC', verbose_name='Created DateTime')),
                ('extented_description', models.FileField(help_text='this can be the response content for example', null=True, upload_to=notify.models.extented_description_file_path, verbose_name='Extented Description')),
                ('background_process', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='logs', related_query_name='log', to='notify.backgroundprocess')),
            ],
        ),
    ]
