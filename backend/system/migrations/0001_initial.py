"""The tables of the deployment itself (#1849).

The samples of the Celery attempts and the queue of the pending media
deletions, exactly as the models of this app declare them today. The chain
was rebuilt from the present models for the 0.x reset of ADR-0002 §5; the
statements which only ever moved an existing database from one state to the
next - the retired periodic task, the columns turning NOT NULL - have no row
to act on here and are gone with the rest of the old chain.
"""

import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
    ]

    operations = [
        migrations.CreateModel(
            name='CeleryTaskAttempt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('task_id', models.CharField(max_length=64)),
                ('attempt_no', models.PositiveIntegerField(default=0)),
                ('task_name', models.CharField(max_length=255)),
                ('queue', models.CharField(blank=True, default='', max_length=64)),
                ('worker', models.CharField(blank=True, default='', max_length=255)),
                ('root_id', models.CharField(blank=True, default='', max_length=64)),
                ('parent_id', models.CharField(blank=True, default='', max_length=64)),
                ('periodic_name', models.CharField(blank=True, default='', max_length=255)),
                ('published_at', models.DateTimeField(blank=True, null=True)),
                ('started_at', models.DateTimeField()),
                ('finished_at', models.DateTimeField(blank=True, null=True)),
                ('active_seconds', models.FloatField(blank=True, null=True)),
                ('wait_seconds', models.FloatField(blank=True, null=True)),
                ('outcome', models.CharField(blank=True, choices=[('success', 'Success'), ('failure', 'Failure'), ('retry', 'Retry'), ('revoked', 'Revoked'), ('skipped', 'Skipped')], default='', max_length=16)),
                ('quality', models.JSONField(blank=True, default=list)),
                ('recorded_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'indexes': [models.Index(fields=['started_at'], name='attempt_started_idx'), models.Index(fields=['queue', 'started_at'], name='attempt_queue_started_idx'), models.Index(fields=['recorded_at'], name='attempt_recorded_idx')],
                'constraints': [models.UniqueConstraint(condition=models.Q(('outcome', '')), fields=('task_id', 'attempt_no'), name='unique_open_celery_attempt'), models.UniqueConstraint(condition=models.Q(('outcome', ''), _negated=True), fields=('task_id', 'attempt_no'), name='unique_terminal_celery_attempt')],
            },
        ),
        migrations.CreateModel(
            name='PendingMediaDeletion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('storage_backend', models.CharField(blank=True, default='', max_length=255)),
                ('storage_name', models.CharField(blank=True, default='', max_length=1024)),
                ('namespace', models.CharField(blank=True, default='', max_length=64)),
                ('origin', models.CharField(blank=True, default='', max_length=255)),
                ('state', models.CharField(choices=[('pending', 'Pending'), ('refused', 'Refused'), ('processing', 'Processing'), ('done', 'Done'), ('missing', 'Missing'), ('blocked', 'Blocked'), ('void', 'Void')], default='pending', max_length=16)),
                ('reason', models.CharField(blank=True, default='', max_length=512)),
                ('attempts', models.PositiveIntegerField(default=0)),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('claimed_at', models.DateTimeField(blank=True, null=True)),
                ('next_attempt_at', models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                'ordering': ['created_at', 'id'],
                'indexes': [models.Index(fields=['state', 'next_attempt_at'], name='media_del_due_idx')],
                'constraints': [models.UniqueConstraint(condition=models.Q(('state__in', ('pending', 'refused', 'processing'))), fields=('storage_backend', 'storage_name'), name='unique_open_media_deletion')],
            },
        ),
    ]
