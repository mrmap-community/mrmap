============================================
The keyword maintenance triggers of records
============================================

A searchable metadata record answers its keywords from the ``keywords_list``
column of its own row. The column cannot be a generated column because its
value aggregates the keywords *relation* of the record, so the database keeps
it honest with three kinds of triggers:

``*_keywords_list_sync``
    ``AFTER INSERT OR UPDATE OR DELETE`` on the keywords relation of every
    maintained record type. Every write of the relation -- the orm, a bulk
    ``.set()``, plain sql -- is answered with the aggregate the relation says.

``*_keywords_list_keep``
    ``BEFORE UPDATE`` on every maintained record table. A write of a *record
    row* which brings an array it never read (a fixture, a built instance)
    gets the value of the relation instead. Being a BEFORE trigger is what
    lets the stored ``search_vector`` compute from the array which is really
    written.

``keyword_sync_to_metadatarecords``
    ``AFTER UPDATE OF keyword`` on ``registry_keyword``. A rename is the one
    change which does not pass through a keywords relation, so it is fanned
    out over the records holding the keyword.

These rules were introduced as hand written ``CREATE FUNCTION`` / ``CREATE
TRIGGER`` statements in registry migrations. Since #1009 they are managed by
`django-pgtrigger <https://django-pgtrigger.readthedocs.io/>`_: the statements
live in ``backend/registry/triggers.py`` and, in the rebuilt chain, arrive as
``AddTrigger`` operations of the initial migration, so a change of a rule
still arrives as a reviewable migration operation. The aggregate inside all of
them carries the empty array of the widened element type, the one thing #1075
answered differently on the original statements.


Working with the triggers
=========================

The definitions live in ``backend/registry/triggers.py`` and are registered on
their models when the app registry is ready (``registry/apps.py`` imports the
module). The three record types share trigger classes; table and foreign-key
names come from their Django model metadata. To change a rule, edit its class
there and run::

    python manage.py makemigrations registry

The autodetector compares the registered triggers with the migration state and
writes a ``pgtrigger.migrations.AddTrigger`` / ``RemoveTrigger`` operation. To
see what the database holds::

    python manage.py pgtrigger ls

Three facts matter when reading or extending this:

*   A trigger is declared **on a model**, and the trigger objects in the
    database are named ``pgtrigger_<name>_<hash>``, not by the ``name``
    attribute alone. The legacy names (``registry_sync_metadatarecord_
    keywords_list`` and friends) do not exist in a database built from the
    rebuilt chain.
*   A trigger on a keywords **relation** sits on the explicit, managed
    ``*KeywordsLink`` through models of ``registry/models/metadata.py``.
    Each record's ``keywords`` field names its through model; that model owns
    the existing relation table, including the unique record/keyword pair,
    and uses ordinary ``pgtrigger.migrations.AddTrigger`` operations.
    The through models keep the table names of the former automatic keywords
    relations through their ``db_table`` overrides. Other metadata types
    retain their automatic keywords relations.
*   The reverse of a trigger migration drops the trigger but leaves the
    ``pgtrigger_`` function behind (this is how the package removes triggers);
    a later forward migration or ``manage.py pgtrigger uninstall`` removes it.


Migration compatibility
=======================

``django-pgtrigger`` patches Django's standard ``makemigrations`` and
``migrate`` commands. Its migration integration is enabled by default.
No project-specific commands or combined autodetector are needed now that
``django_pgviews`` is no longer an installed app.

The earlier workaround in commit ``7db0a0ebc`` combined pgviews' autodetector
with pgtrigger's because pgviews' commands shadowed Django's patched commands.
The consumers of pgviews have all been retired: ``e05e171d3`` removed the
searchable projections, ``1711ab1ec`` removed the statistics materialized views,
and ``1b1db1855`` replaced the final alerts view with stored rows. The combined
autodetector, command wrappers, missing-view startup hook and view settings
are therefore obsolete.

``django-pgviews-redux`` is no longer an installed app and nothing imports
its view operations any more: the rebuilt migration chain holds no view
operations, and the old keyword SQL and the historical link-trigger operation
which existed to replay the retired transfer migration are gone with the
chain they served. The package stays a dependency only as a guard -- the test
in ``tests/django/test_migration_detection.py`` pins that it never returns to
the installed apps -- and dropping it entirely is a separate decision.

The live tests check installation through pgtrigger's status API and retain
the keyword value, fixture, history and long-keyword regressions in
``tests/django/registry/models/tests_keywords.py`` and
``tests/django/registry/tests_keywords_list.py``.


Writing a new trigger
=====================

Register it in an imported module (``registry/triggers.py`` is the pattern)::

    import pgtrigger
    from pgtrigger import Protect, Update, Delete

    @pgtrigger.register(Protect(name="append_only", operation=Update | Delete))
    class SomeModel(models.Model):
        ...

then ``makemigrations registry`` and ``migrate``. Prefer
``pgtrigger.Protect``, ``pgtrigger.Search`` or another contrib trigger before
writing raw plpgsql; where raw sql is unavoidable (as in the keyword rules,
which aggregate per row and fan out by name) keep the statements of the
trigger classes small and copy-test the value semantics in
``tests/django/registry/tests_keywords_list.py``.
