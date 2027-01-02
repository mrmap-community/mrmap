"""The audit rows answer their own diff size (#856, #1240).

``delta_size`` is a column of the audit tables already - the tracked models
declare it - but the number in it is written by the database: a per-table
plpgsql function compares a row with its predecessor and a ``BEFORE INSERT OR
UPDATE OF`` trigger calls it, so every write path - ``save()``, ``create()``
and ``bulk_create()`` alike - is answered the same way without a correlated
subquery per request.

The column list of a table is the tracked, editable fields of its record,
which is what ``registry.querys.historical.with_delta_size()`` compares;
``tests/django/registry/tests_history_delta_size.py`` holds this list against
the models so a field a resource starts to track afterwards cannot be missed
here in silence. The three record types count ``profile_id`` with them: a
record authored under another profile is a change the numbers have to see.

Two decisions the statements encode, both held by the same test module:

* A row without a predecessor has no diff size at all rather than zero. That
  is what tells a record which was created before history existed apart from
  a record which was saved without changing anything.
* A delete row is compared too. It carries the values of its predecessor, so
  it answers zero; what makes it a delete is its ``history_type``, never its
  diff.

The predecessor is looked up by ``(history_date, history_id)``, the very
comparison ``with_prev_record_id()`` uses, so two rows of one record written
by one statement -- which is what a bulk harvest does -- are still in front
of each other. A ``BEFORE INSERT`` trigger sees the rows an inserting
statement has already placed, which is what makes the bulk path answer the
same as a save. And because the value is derived from the tracked fields, the
trigger is a ``BEFORE INSERT OR UPDATE OF`` those fields: a writer which
rewrites a row without knowing the column -- ``loaddata`` is the one that
matters -- gets it computed again instead of overwritten.

Nothing is backfilled: this is the first thing the audit tables ever see, so
there is no row whose answer could still be missing.
"""

from django.db import migrations

# the audit tables which answer their own diff size, with the columns the
# comparison covers -- the tracked, editable fields of the record, which is
# what registry.querys.historical.with_delta_size() compares
HISTORY_TABLES = {
    "registry_historicaldatasetmetadatarecord": (
        "access_constraints", "abstract", "bounding_geometry", "charset",
        "code", "code_space", "dataset_contact_id", "fees", "format",
        "inspire_interoperability", "inspire_top_consistence",
        "is_searchable", "licence_id", "license_source_note",
        "lineage_statement", "metadata_contact_id", "preview_image",
        "profile_id", "title", "update_frequency_code", "use_limitation",
    ),
    "registry_historicalservicemetadatarecord": (
        "access_constraints", "abstract", "bounding_geometry", "charset",
        "code", "code_space", "fees", "inspire_interoperability",
        "is_searchable", "licence_id", "license_source_note",
        "metadata_contact_id", "profile_id", "title", "use_limitation",
    ),
    "registry_historicalapplicationmetadatarecord": (
        "access_constraints", "abstract", "application_contact_id",
        "bounding_geometry", "charset", "code", "code_space", "fees",
        "inspire_interoperability", "is_searchable", "licence_id",
        "license_source_note", "metadata_contact_id", "profile_id", "title",
        "update_frequency_code", "use_limitation",
    ),
    "registry_historicalwebmapservice": (
        "access_constraints", "abstract", "fees", "is_active", "is_searchable",
        "licence_id", "license_source_note", "metadata_contact_id",
        "service_contact_id", "title", "use_limitation",
    ),
    "registry_historicalwebfeatureservice": (
        "access_constraints", "abstract", "fees", "is_active", "is_searchable",
        "licence_id", "license_source_note", "metadata_contact_id",
        "service_contact_id", "title", "use_limitation",
    ),
    "registry_historicalcatalogueservice": (
        "access_constraints", "abstract", "fees", "is_active", "is_searchable",
        "licence_id", "license_source_note", "max_step_size",
        "metadata_contact_id", "service_contact_id", "title",
        "use_limitation",
    ),
    "registry_historicallayer": (
        "abstract", "is_active", "is_searchable", "preview_image", "title",
    ),
    "registry_historicalfeaturetype": (
        "abstract", "default_reference_system_id",
        "describe_feature_type_document", "is_active", "is_searchable", "title",
    ),
}

# the predecessor lookup: the very comparison with_prev_record_id() uses,
# tuple and tie breaker included, so that two rows of one record written by
# one statement are still in front of each other -- {previous} is the older
# row, {row} the one being answered for
PREDECESSOR_FILTER = """{previous}.id = {row}.id
                   AND ({previous}.history_date, {previous}.history_id)
                       < ({row}.history_date, {row}.history_id)"""

PREDECESSOR_ORDER = "{previous}.history_date DESC, {previous}.history_id DESC"


def comparison(previous, row, columns):
    """How many of the given columns the two rows differ in.

    ``IS DISTINCT FROM`` per column, so that a field which is empty on both
    sides counts as unchanged and one which is empty on one side counts as a
    change -- the same two decisions ``IsDistinctFrom()`` encodes.
    """
    return "\n                    + ".join(
        "(%s.%s IS DISTINCT FROM %s.%s)::int" % (previous, column, row, column)
        for column in columns
    )


def selected_columns(alias, columns):
    return ", ".join("{}.{}".format(alias, column) for column in columns)


def function_name(table):
    return "registry_delta_size_" + table[len("registry_"):]


def trigger_name(table):
    return table + "_delta_size"


DIFF_SIZE_FUNCTION = """
CREATE OR REPLACE FUNCTION {function}()
    RETURNS TRIGGER
    LANGUAGE plpgsql
AS $function$
DECLARE
    -- the row this one precedes, if the record has one at all
    previous RECORD;
BEGIN
    SELECT {selected}
      INTO previous
      FROM {table} AS written
     WHERE {filter}
     ORDER BY {order}
     LIMIT 1;

    IF NOT FOUND THEN
        -- nothing to compare with, which is not the same as nothing changed
        NEW.delta_size := NULL;
        RETURN NEW;
    END IF;

    NEW.delta_size := {comparison};
    RETURN NEW;
END;
$function$;
"""


def trigger_sql(table, columns):
    """The trigger which writes the diff size of a row of one audit table.

    ``UPDATE OF`` the compared fields, and not every update of the row: the
    value is derived from those fields and from nothing else, so a statement
    which writes another column of the row leaves the answer it already has
    alone, while a statement which writes the data the answer is computed out
    of has it computed again.

    That half is not decoration. ``loaddata`` ends in ``save_base(raw=True)``
    without ``update_fields``, which writes every column of the row from the
    instance the fixture built -- so a column the fixture does not name is
    written as its default. A second load of the same fixture, which is what
    every behave feature asking for ``test_wms.json`` does, used to reset the
    column of every audit row it touched. ``delta_size`` is named next to the
    compared fields so that a write of the answer alone is answered by the
    database too: the column is not a writer's to set.
    """
    return """
DROP TRIGGER IF EXISTS {trigger} ON {table};
CREATE TRIGGER {trigger}
    BEFORE INSERT OR UPDATE OF {columns} ON {table}
    FOR EACH ROW
    EXECUTE FUNCTION {function}();
""".format(trigger=trigger_name(table), table=table,
           columns=", ".join(tuple(columns) + ("delta_size",)),
           function=function_name(table))


def create_sql(tables):
    return "".join(
        DIFF_SIZE_FUNCTION.format(
            function=function_name(table),
            table=table,
            selected=selected_columns("written", columns),
            filter=PREDECESSOR_FILTER.format(previous="written", row="NEW"),
            order=PREDECESSOR_ORDER.format(previous="written"),
            comparison=comparison("previous", "NEW", columns))
        + trigger_sql(table, columns)
        for table, columns in tables.items())


DROP_SQL = "".join(
    "DROP TRIGGER IF EXISTS {} ON {};\n".format(trigger_name(table), table)
    + "DROP FUNCTION IF EXISTS {}();\n".format(function_name(table))
    for table, _columns in HISTORY_TABLES.items()
)


class Migration(migrations.Migration):

    dependencies = [
        ('registry', '0002_data'),
    ]

    operations = [
        migrations.RunSQL(create_sql(HISTORY_TABLES), DROP_SQL),
    ]
