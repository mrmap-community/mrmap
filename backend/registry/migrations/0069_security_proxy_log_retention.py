# Hand-written for #1506 (no makemigrations on the runner): the operations
# mirror the field additions and null/index alterations of
# registry/models/security.py one to one. CI's makemigrations --check is the
# authority; regenerate rather than amend if it disagrees.

import registry.models.security
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('registry', '0068_backfill_map_context_entries'),
    ]

    operations = [
        migrations.AddField(
            model_name='webfeatureservicehttprequestlog',
            name='body_expired_at',
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='webfeatureservicehttprequestlog',
            name='retention_hold',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='webfeatureservicehttpresponselog',
            name='content_expired_at',
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='webfeatureservicehttpresponselog',
            name='retention_hold',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='webmapservicehttprequestlog',
            name='body_expired_at',
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='webmapservicehttprequestlog',
            name='retention_hold',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='webmapservicehttpresponselog',
            name='content_expired_at',
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='webmapservicehttpresponselog',
            name='retention_hold',
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name='webfeatureservicehttprequestlog',
            name='timestamp',
            field=models.DateTimeField(db_index=True),
        ),
        migrations.AlterField(
            model_name='webmapservicehttprequestlog',
            name='timestamp',
            field=models.DateTimeField(db_index=True),
        ),
        migrations.AlterField(
            model_name='webfeatureservicehttprequestlog',
            name='body',
            field=models.FileField(max_length=1024, null=True, upload_to=registry.models.security.request_body_path),
        ),
        migrations.AlterField(
            model_name='webfeatureservicehttpresponselog',
            name='content',
            field=models.FileField(max_length=1024, null=True, upload_to=registry.models.security.response_content_path),
        ),
        migrations.AlterField(
            model_name='webmapservicehttprequestlog',
            name='body',
            field=models.FileField(max_length=1024, null=True, upload_to=registry.models.security.request_body_path),
        ),
        migrations.AlterField(
            model_name='webmapservicehttpresponselog',
            name='content',
            field=models.FileField(max_length=1024, null=True, upload_to=registry.models.security.response_content_path),
        ),
    ]
