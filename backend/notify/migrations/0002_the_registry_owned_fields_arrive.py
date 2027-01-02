"""The fields of the services their incidents and processes report on arrive.

The models of this app are created by ``0001_initial`` without them: they are
foreign keys to the records of ``registry``, which is created on the other
side of the cycle. Django answers such a cycle by splitting the initial
schema of the two apps - the tables come first, the columns crossing the
boundary arrive with the migration which depends on both initials. Nothing
else in this app depends on them, so the split stays exactly where the
autodetector put it.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('notify', '0001_initial'),
        ('registry', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='operationalincident',
            name='catalogue_service',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='operational_incidents', related_query_name='operational_incident', to='registry.catalogueservice'),
        ),
        migrations.AddField(
            model_name='operationalincident',
            name='catalogue_service_monitoring_run',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='operational_incidents', related_query_name='operational_incident', to='registry.catalogueservicemonitoringrun'),
        ),
        migrations.AddField(
            model_name='operationalincident',
            name='catalogue_service_update_job',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='operational_incidents', related_query_name='operational_incident', to='registry.catalogueserviceupdatejob'),
        ),
        migrations.AddField(
            model_name='operationalincident',
            name='harvesting_job',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='operational_incidents', related_query_name='operational_incident', to='registry.harvestingjob'),
        ),
        migrations.AddField(
            model_name='operationalincident',
            name='web_feature_service',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='operational_incidents', related_query_name='operational_incident', to='registry.webfeatureservice'),
        ),
        migrations.AddField(
            model_name='operationalincident',
            name='web_feature_service_monitoring_run',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='operational_incidents', related_query_name='operational_incident', to='registry.webfeatureservicemonitoringrun'),
        ),
        migrations.AddField(
            model_name='operationalincident',
            name='web_feature_service_update_job',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='operational_incidents', related_query_name='operational_incident', to='registry.webfeatureserviceupdatejob'),
        ),
        migrations.AddField(
            model_name='operationalincident',
            name='web_map_service',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='operational_incidents', related_query_name='operational_incident', to='registry.webmapservice'),
        ),
        migrations.AddField(
            model_name='operationalincident',
            name='web_map_service_monitoring_run',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='operational_incidents', related_query_name='operational_incident', to='registry.webmapservicemonitoringrun'),
        ),
        migrations.AddField(
            model_name='operationalincident',
            name='web_map_service_update_job',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='operational_incidents', related_query_name='operational_incident', to='registry.webmapserviceupdatejob'),
        ),
        migrations.AddIndex(
            model_name='backgroundprocess',
            index=models.Index(fields=['date_created'], name='bgproc_date_created_idx'),
        ),
        migrations.AddIndex(
            model_name='operationalincident',
            index=models.Index(fields=['status', 'last_occurred_at'], name='opinc_status_last_idx'),
        ),
        migrations.AddIndex(
            model_name='operationalincident',
            index=models.Index(fields=['dedup_key'], name='opinc_dedup_idx'),
        ),
        migrations.AddIndex(
            model_name='operationalincident',
            index=models.Index(fields=['resolved_at'], name='opinc_resolved_at_idx'),
        ),
        migrations.AddConstraint(
            model_name='operationalincident',
            constraint=models.UniqueConstraint(condition=models.Q(('status', 'active')), fields=('dedup_key',), name='opinc_active_dedup_uniq'),
        ),
        migrations.AddConstraint(
            model_name='operationalincident',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('web_map_service__isnull', True), ('web_feature_service__isnull', True), _connector='OR'), models.Q(('web_map_service__isnull', True), ('catalogue_service__isnull', True), _connector='OR'), models.Q(('web_map_service__isnull', True), ('harvesting_job__isnull', True), _connector='OR'), models.Q(('web_map_service__isnull', True), ('web_map_service_update_job__isnull', True), _connector='OR'), models.Q(('web_map_service__isnull', True), ('web_feature_service_update_job__isnull', True), _connector='OR'), models.Q(('web_map_service__isnull', True), ('catalogue_service_update_job__isnull', True), _connector='OR'), models.Q(('web_map_service__isnull', True), ('web_map_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_map_service__isnull', True), ('web_feature_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_map_service__isnull', True), ('catalogue_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_feature_service__isnull', True), ('catalogue_service__isnull', True), _connector='OR'), models.Q(('web_feature_service__isnull', True), ('harvesting_job__isnull', True), _connector='OR'), models.Q(('web_feature_service__isnull', True), ('web_map_service_update_job__isnull', True), _connector='OR'), models.Q(('web_feature_service__isnull', True), ('web_feature_service_update_job__isnull', True), _connector='OR'), models.Q(('web_feature_service__isnull', True), ('catalogue_service_update_job__isnull', True), _connector='OR'), models.Q(('web_feature_service__isnull', True), ('web_map_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_feature_service__isnull', True), ('web_feature_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_feature_service__isnull', True), ('catalogue_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('catalogue_service__isnull', True), ('harvesting_job__isnull', True), _connector='OR'), models.Q(('catalogue_service__isnull', True), ('web_map_service_update_job__isnull', True), _connector='OR'), models.Q(('catalogue_service__isnull', True), ('web_feature_service_update_job__isnull', True), _connector='OR'), models.Q(('catalogue_service__isnull', True), ('catalogue_service_update_job__isnull', True), _connector='OR'), models.Q(('catalogue_service__isnull', True), ('web_map_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('catalogue_service__isnull', True), ('web_feature_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('catalogue_service__isnull', True), ('catalogue_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('harvesting_job__isnull', True), ('web_map_service_update_job__isnull', True), _connector='OR'), models.Q(('harvesting_job__isnull', True), ('web_feature_service_update_job__isnull', True), _connector='OR'), models.Q(('harvesting_job__isnull', True), ('catalogue_service_update_job__isnull', True), _connector='OR'), models.Q(('harvesting_job__isnull', True), ('web_map_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('harvesting_job__isnull', True), ('web_feature_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('harvesting_job__isnull', True), ('catalogue_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_map_service_update_job__isnull', True), ('web_feature_service_update_job__isnull', True), _connector='OR'), models.Q(('web_map_service_update_job__isnull', True), ('catalogue_service_update_job__isnull', True), _connector='OR'), models.Q(('web_map_service_update_job__isnull', True), ('web_map_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_map_service_update_job__isnull', True), ('web_feature_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_map_service_update_job__isnull', True), ('catalogue_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_feature_service_update_job__isnull', True), ('catalogue_service_update_job__isnull', True), _connector='OR'), models.Q(('web_feature_service_update_job__isnull', True), ('web_map_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_feature_service_update_job__isnull', True), ('web_feature_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_feature_service_update_job__isnull', True), ('catalogue_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('catalogue_service_update_job__isnull', True), ('web_map_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('catalogue_service_update_job__isnull', True), ('web_feature_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('catalogue_service_update_job__isnull', True), ('catalogue_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_map_service_monitoring_run__isnull', True), ('web_feature_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_map_service_monitoring_run__isnull', True), ('catalogue_service_monitoring_run__isnull', True), _connector='OR'), models.Q(('web_feature_service_monitoring_run__isnull', True), ('catalogue_service_monitoring_run__isnull', True), _connector='OR')), name='notify_operationalincident_at_most_one_resource'),
        ),
        migrations.AddConstraint(
            model_name='operationalincident',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('resolved_at__isnull', True), ('status', 'active')), models.Q(('resolved_at__isnull', False), ('status', 'resolved')), _connector='OR'), name='notify_operationalincident_resolved_moment_matches_status'),
        ),
    ]
