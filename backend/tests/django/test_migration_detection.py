"""Django's standard migration commands detect the registered triggers.

The retired pgviews app previously shadowed pgtrigger's command integration.
It stays out of the installed apps and out of the migration state, so the
vendor commands keep answering for this project's schema.
"""

from types import SimpleNamespace

from django.apps import apps
from django.core.management import get_commands, load_command_class
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.state import ProjectState
from django.test import SimpleTestCase
from pgtrigger import Insert, Protect
from pgtrigger.migrations import AddTrigger, MigrationAutodetectorMixin
from pgtrigger.registry import registered


class CommandLookupTest(SimpleTestCase):
    """The standard commands use pgtrigger's migration integration."""

    def test_the_standard_commands_win_the_lookup(self):
        self.assertEqual(get_commands().get('makemigrations'), 'django.core')
        self.assertEqual(get_commands().get('migrate'), 'django.core')

    def test_both_commands_share_the_trigger_autodetector(self):
        makemigrations = load_command_class('django.core', 'makemigrations')
        migrate = load_command_class('django.core', 'migrate')
        self.assertIs(migrate.autodetector, makemigrations.autodetector)
        self.assertTrue(issubclass(makemigrations.autodetector,
                                   MigrationAutodetectorMixin))

    def test_the_retired_app_stays_out_of_the_state(self):
        """The package is still installed, so the guard is that it never returns.

        Activating it again would shadow pgtrigger's command integration, which
        is what the two command lookups above keep; the view models it once
        created are gone from the code, so the migration state must not answer
        any of them either.
        """
        self.assertFalse(apps.is_installed('django_pgviews'))
        loader = MigrationLoader(None)
        self.assertNotIn(('registry', 'servicealertview'), loader.project_state().models)


class TriggerRegistrationTest(SimpleTestCase):
    """The keyword maintenance is registered on the models when ready()."""

    def test_other_metadata_keeps_its_automatic_keywords_relations(self):
        for name in ('WebMapService', 'WebFeatureService', 'CatalogueService',
                     'Layer', 'FeatureType'):
            with self.subTest(model=name):
                model = apps.get_model('registry', name)
                self.assertTrue(model.keywords.through._meta.auto_created)

    def test_registered_sql_matches_the_existing_migrations(self):
        state = MigrationLoader(None).project_state()
        for model, trigger in registered():
            with self.subTest(model=model._meta.label, trigger=trigger.name):
                stored = state.models[model._meta.app_label, model._meta.model_name]
                self.assertIn(trigger.compile(model), stored.options['triggers'])

    def test_every_maintenance_trigger_is_registered_on_its_model(self):
        from registry.models.metadata import (ApplicationMetadataRecord,
                                              ApplicationMetadataRecordKeywordsLink,
                                              DatasetMetadataRecord,
                                              DatasetMetadataRecordKeywordsLink,
                                              Keyword, ServiceMetadataRecord,
                                              ServiceMetadataRecordKeywordsLink)

        expected = {
            DatasetMetadataRecordKeywordsLink: 1,
            ServiceMetadataRecordKeywordsLink: 1,
            ApplicationMetadataRecordKeywordsLink: 1,
            DatasetMetadataRecord: 1,
            ServiceMetadataRecord: 1,
            ApplicationMetadataRecord: 1,
            Keyword: 1,
        }
        for model, count in expected.items():
            with self.subTest(model=model.__name__):
                registered = getattr(model._meta, 'triggers', [])
                self.assertEqual(len(registered), count)
                # the makemigrations autodetector reads the original attrs
                self.assertIn('triggers', model._meta.original_attrs)

        for record, link in (
                (DatasetMetadataRecord, DatasetMetadataRecordKeywordsLink),
                (ServiceMetadataRecord, ServiceMetadataRecordKeywordsLink),
                (ApplicationMetadataRecord, ApplicationMetadataRecordKeywordsLink)):
            self.assertTrue(link._meta.managed)
            self.assertIs(record.keywords.through, link)
            self.assertIs(apps.get_model('registry', link.__name__),
                          link)


class KeywordThroughMigrationStateTest(SimpleTestCase):
    """A trigger added to a link model arrives as an ordinary migration operation."""

    def test_future_link_triggers_use_ordinary_migration_operations(self):
        loader = MigrationLoader(None)
        future = ProjectState.from_apps(apps)
        # other test modules may register helper models in the registry app;
        # the autodetector would report them as CreateModel operations which
        # have nothing to do with the triggers under test
        for key in [key for key in future.models
                    if key[0] == 'registry'
                    and getattr(apps.get_model(*key), '__module__', '')
                    .startswith('tests.')]:
            del future.models[key]
        link_names = {
            'datasetmetadatarecordkeywordslink',
            'servicemetadatarecordkeywordslink',
            'applicationmetadatarecordkeywordslink',
        }
        for name in link_names:
            model_state = future.models['registry', name]
            # rebind instead of append: from_apps shares the options list with
            # the live model, the probe must not leak into the shard's registry
            model_state.options['triggers'] = [
                *model_state.options['triggers'],
                Protect(name='protect_link_probe', operation=Insert),
            ]
        live = {
            name: apps.get_model('registry', name)._meta.original_attrs['triggers']
            for name in link_names
        }
        try:
            command = load_command_class(get_commands()['makemigrations'], 'makemigrations')
            changes = command.autodetector(loader.project_state(), future).changes(
                graph=loader.graph)
        finally:
            for name, triggers in live.items():
                apps.get_model('registry', name)._meta.original_attrs['triggers'] = triggers
        operations = [operation for migration in changes['registry']
                      for operation in migration.operations]
        # A shard shares one process, so earlier modules may leave model-local
        # triggers which the stored state does not know and the autodetector
        # rightfully reports. This test owns the probes alone: every probe has
        # to arrive as one ordinary AddTrigger per link model, migrated
        # through the vendor gate -- not as custom view or DDL operations.
        probes = [operation for operation in operations
                  if getattr(operation, 'trigger', None) is not None
                  and operation.trigger.name == 'protect_link_probe']
        self.assertEqual(len(probes), 3)
        self.assertEqual({operation.model_name for operation in probes}, link_names)
        for operation in probes:
            self.assertIs(type(operation), AddTrigger)
            model = apps.get_model('registry', operation.model_name)
            self.assertTrue(operation.allow_migrate_model_trigger(
                SimpleNamespace(connection=connection), model))
