.. _storage-baseline-operator-runbook:

===================================
Storage baseline operator runbook
===================================

The read-only baseline of issue `#1498
<https://github.com/mrmap-community/mrmap/issues/1498>`_ for epic `#1497
<https://github.com/mrmap-community/mrmap/issues/1497>`_: the exact commands
which measure where a deployment's persistent data lives and how big it is, and
what each reading does and does not answer. The inventory those readings fill in
is :doc:`retention-storage-inventory
<../development/retention-storage-inventory>`; the decisions behind it are
:doc:`ADR-0004
<../design/decisions/ADR-0004-retention-and-storage-growth-policy>`.

This page is a runbook, not a tool. It adds no script to ``scripts/`` and no
reader to the platform, because every command here is one a host operator
already has: ``psql`` with native PostgreSQL functions, and ``du``, ``df`` and
``df -i``. Nothing below writes to the database, deletes a file, or changes a
setting.

What a reading is, and what it is not
=====================================

The four sizes a storage audit meets are different questions. They are not
interchangeable and they do not add up to each other:

- **Logical bytes** — the bytes the application would write again to produce the
  same content today.
- **Allocated relation size** — what PostgreSQL holds for a table including its
  TOAST, its indexes and its dead tuples. Compression can reduce the stored size.
- **Reusable space** — allocated space that is free for the next row. A vacuumed
  table which was once huge keeps its high-water mark: a purge which frees
  gigabytes often leaves ``pg_database_size`` unchanged, and that is correct
  behaviour rather than a failed cleanup.
- **What the host pays for** — the volume's usage, including the write-ahead log
  and anything PostgreSQL cannot see.

So the three layers of this runbook are read separately and never summed:

.. code-block:: text

    database relations  ->  what PostgreSQL allocated
    mounted storage     ->  what the volumes hold
    filesystem          ->  what the host has left

A missing reading is reported as **unavailable with its reason** — timeout, no
permission, unsupported function, no such path — and never as zero. Zero is a
measurement; a failure to measure is not one. The same rule covers statistics:
a negative or ``NULL`` row estimate from ``pg_stat_user_tables`` means the
planner has not analysed that table recently, and must be reported as unknown.

Growth is a second-order claim. **One baseline answers size; growth needs two
comparable samples** of the same queries against the same deployment with the
elapsed wall time recorded. Any figure below labelled "growth" without two
samples is a mistake in the report, not in the deployment.

Before starting
===============

Run every database reading as a **read-only role** on a replica or a maintenance
window, and always with both timeouts:

- ``statement_timeout`` bounds a single statement inside the server, so a
  runaway catalog query cannot occupy the cluster.
- The ``timeout`` before ``psql`` bounds the whole reading from the operator
  side, so a hung connection cannot hang the audit. Neither substitutes for
  the other; a statement which is killed by the client timeout is reported as
  unavailable, not empty.

Use a read-only role with access to the intended database. The application
reads ``SQL_DATABASE`` and ``SQL_USER``. Confirm these against the live deployment.
Save only the SQL blocks below in a local file called ``baseline.sql``. With
a libpq service profile configured locally, run:

.. code-block:: bash

    timeout -k 5s 120s psql -X -w -v ON_ERROR_STOP=1 \
      -d "service=mrmap_audit" -f baseline.sql

Replace the profile name with the operator's read-only profile. On any failure
discard partial output and record the failing step and exit status locally.

Never copy request bodies, response bodies, extended-auth keys, session or
token contents, or full file paths of the guarded media subpaths
(``logs``, ``ext_auth_keys``, ``security_proxy/logs``,
``temporary_md_metadata_file`` — the list which the media route guards in
``backend/system/views.py``) into a shared report. Counts and byte sizes of
those prefixes are safe; names, paths, URLs and headers are not.

Layer 1 — the database
======================

Total size and the age of the statistics
----------------------------------------

The whole database first, then whether the row estimates that follow can be
trusted at all:

.. code-block:: sql

    SET statement_timeout = '15s';
    SET default_transaction_read_only = on;
    SET idle_in_transaction_session_timeout = '120s';

    SELECT current_database()             AS database,
           pg_database_size(current_database()) AS bytes,
           pg_size_pretty(pg_database_size(current_database())) AS size;

    SELECT max(last_autoanalyze)  AS newest_autoanalyze,
           max(last_analyze)      AS newest_analyze,
           count(*) FILTER (WHERE last_analyze IS NULL
                                 AND last_autoanalyze IS NULL) AS never_analysed
    FROM   pg_stat_user_tables;

Treat all planner row counts as estimates. Negative ``reltuples`` means
unknown. Do not refresh statistics as part of this read-only audit.

Relations per category, with the four sizes kept apart
------------------------------------------------------

The inventory groups relations by what they are. The pattern match for history
tables is taken from the catalog rather than from a hard-coded list of table
names, because the history tables of an audited model are named
``<app_label>_historical<model>`` by ``django-simple-history`` and the audited
set grows with the code:

.. code-block:: sql

    SET statement_timeout = '15s';
    SET default_transaction_read_only = on;

    SELECT CASE
             WHEN c.relname LIKE 'pg\_%' OR ns.nspname = 'pg_catalog' THEN 'catalog'
             WHEN c.relname LIKE 'spatial_ref_sys'
                  OR c.relname LIKE 'raster_columns'
                  OR c.relname LIKE 'raster_overviews'
                  OR c.relname LIKE 'geometry_columns'               THEN 'gis catalog'
             WHEN c.relname LIKE 'django\_%'                          THEN 'framework'
             WHEN c.relname LIKE 'guardian%objectpermission'
                  OR c.relname LIKE '%guardian%'                      THEN 'object grants'
             WHEN c.relname LIKE '%historical%'                       THEN 'audit history'
             WHEN c.relname LIKE '%\_log' OR c.relname LIKE '%log'    THEN 'log tables'
             ELSE 'domain'
           END                                    AS category,
           ns.nspname || '.' || c.relname         AS relation,
           CASE WHEN c.reltuples >= 0 THEN c.reltuples::bigint END AS estimated_rows,
           pg_table_size(c.oid)                   AS table_bytes,
           pg_indexes_size(c.oid)                 AS index_bytes,
           pg_total_relation_size(c.oid)          AS total_bytes,
           pg_size_pretty(pg_total_relation_size(c.oid)) AS total
    FROM   pg_class c
    JOIN   pg_namespace ns ON ns.oid = c.relnamespace
    WHERE  c.relkind = 'r' AND ns.nspname NOT LIKE 'pg_toast%'
    ORDER  BY pg_total_relation_size(c.oid) DESC
    LIMIT  60;

Reading it correctly:

- ``table_bytes`` is ``pg_table_size``: the table's own forks and its TOAST
  table, excluding indexes. ``index_bytes`` is ``pg_indexes_size``. Per the
  PostgreSQL documentation, ``total_bytes`` is ``pg_total_relation_size`` and
  equals the two added together — cite ``total_bytes`` as "this relation" and
  use the split to see whether a wide column or an index is what grew.
- Large tables with few estimated rows may contain wide values or stale
  statistics. Size and dead tuple estimates alone cannot quantify free space.

- The category of a relation is the report's grouping, not the database's. A
  name which the ``CASE`` cannot place stays in ``domain``; do not invent a
  category to make the table look complete.

Only ``relkind = 'r'`` is measured. A materialized view (``'m'``) would be a
different question — refresh cost and staleness — and the platform's own nine
statistics views are not created at all: the old chain dropped them by
``registry/0026_drops_the_statistics_materialized_views.py`` under #857, which
also removed the task that rebuilt them, and the rebuilt chain of #1849 starts
from the models as they are, so a fresh installation has none. A baseline which
still sees one is a deployment on the pre-#1849 chain. (The ETF conformity
tables went the same way by ``registry/0062_retire_conformity_check_family.py``;
neither family is a growth driver on a current deployment.)

Bloat, and the space which is free but not gone
-----------------------------------------------

.. code-block:: sql

    SET statement_timeout = '15s';
    SET default_transaction_read_only = on;

    SELECT relname,
           n_live_tup,
           n_dead_tup,
           last_vacuum,
           last_autovacuum,
           last_analyze,
           last_autoanalyze
    FROM   pg_stat_user_tables
    ORDER  BY n_dead_tup DESC
    LIMIT  30;

Inspect vacuum history alongside estimated dead tuples. Ordinary vacuum
can make space reusable without returning it to the OS.

Index usage since the last statistics reset:

.. code-block:: sql

    SET statement_timeout = '15s';
    SET default_transaction_read_only = on;

    SELECT relname, indexrelname,
           pg_relation_size(indexrelid)                       AS index_bytes,
           pg_size_pretty(pg_relation_size(indexrelid))       AS size,
           idx_scan, idx_tup_read
    FROM   pg_stat_user_indexes
    ORDER  BY pg_relation_size(indexrelid) DESC
    LIMIT  40;

``idx_scan = 0`` alone cannot justify dropping an index. Check the statistics
window and the deployment's workload, including infrequent jobs.

Indexes a proposed sweep would need
-----------------------------------

A retention delete is a ``WHERE <time column> < cutoff`` over a large table, so
the index question is the deployment blocker, and it is answered from the
catalog rather than by assuming the models declared one:

.. code-block:: sql

    SET statement_timeout = '15s';
    SET default_transaction_read_only = on;

    SELECT i.tablename, i.indexname, i.indexdef
    FROM   pg_indexes i
    WHERE  i.tablename IN (
             'registry_harvestingjob',
             'registry_harvestinglog',
             'registry_monitoringrun',
             'notify_backgroundprocess',
             'notify_operationalincident',
             'system_celerytaskattempt',
             'registry_webmapservicehttprequestlog',
             'registry_layermapping',
             'registry_historicalharvestingjob'
           )
    ORDER  BY i.tablename, i.indexname;

Compare the ``indexdef`` against the column a candidate sweep would filter on.
Where none exists, the candidate needs an index — and an index on a large table
is a migration: it locks in the ``CREATE INDEX`` phase and its ``CONCURRENTLY``
variant cannot run inside a transaction, both of which are reasons it belongs to
a maintenance window in #1499 rather than to a policy default. The last row of
the query is history-table-specific and answers the same question for the audit
trail; where the table does not exist in the deployment, report it as not
present and move on.

Layer 2 — mounted storage
=========================

The roots are the ones this project's own compose file and settings name. They
are listed explicitly on purpose: a storage report which walks ``/`` looking for
large directories picks up other tenants' data, is slow, and its output cannot
be shared.

.. code-block:: text

    MEDIA_ROOT      MRMAP_MEDIA_DIR, else /var/mrmap/backend/media,
                    else the check_path_access fallback backend/media
    LOG_DIR         MRMAP_LOG_DIR, else /var/log/mrmap
    FILE_IMPORT_DIR MRMAP_FILE_IMPORT_DIR, else /var/mrmap/import
    celery state    /var/run/celery
    compose volumes backend-media, backend-log, backend-import, celery-state,
                    db-data-19, mem-db-data, vlogs-data, vm-data, vt-data,
                    grafana-data

The previous PostgreSQL 18 volume, ``db-data-18``, remains declared but
unmounted for explicit migration or restore. Do not remove it until its data
has been migrated or deliberately retired.

Verify actual mounts and any fallback directories before measuring them.
Run these examples with Bash and GNU utilities in the relevant mount namespace.
For a remote storage backend, record the measurement as unavailable here.
Keep paths and error output local. Only share the category and resulting count
or reason. Never add child totals to their parent.

.. code-block:: bash

    for ROOT in /var/mrmap/backend/media /var/log/mrmap/backend /var/mrmap/import /var/run/celery; do
      if result=$(timeout -k 5s 300s du -sx -B1 -- "$ROOT"); then
        printf '%s\n' "$result"
      else
        printf 'UNAVAILABLE (du exit %s)\n' "$?"
      fi
    done

Measure known media prefixes separately after confirming the effective root.
An exit status of 124 indicates a timeout. Record missing mounts, permission
errors, and interrupted measurements separately. Discard partial results.

.. code-block:: bash

    (
      cd /var/mrmap/backend/media || exit 1
      for P in logs security_proxy/logs temporary_md_metadata_file probe_responses \
               xml_documents BackgroundProcessLog ext_auth_keys preview_images; do
        if result=$(timeout -k 5s 120s du -sx -B1 -- "$P"); then
          printf '%s\n' "$result"
        else
          printf '%s UNAVAILABLE (du exit %s)\n' "$P" "$?"
        fi
      done
    )

Individual files directly under the media root can include unprefixed previews.
A byte total cannot establish how many of those files have live references.
Reconcile live, shared and historical references separately before considering
any orphan policy. These measurements authorize no deletion.

Layer 3 — the filesystem
========================

Capacity and inodes of the filesystems which host those roots — never presented
as a per-prefix file count, because ``df`` measures the whole filesystem:

.. code-block:: bash

    for ROOT in /var/mrmap/backend/media /var/log/mrmap /var/mrmap/import; do
      printf '%s\n' "$ROOT"
      timeout 60 df -hP "$ROOT" 2>/dev/null || echo "  UNAVAILABLE (no such mount)"
      timeout 60 df -iP "$ROOT" 2>/dev/null || echo "  UNAVAILABLE (inodes unsupported)"
    done

An inode-exhausted filesystem with free bytes is a real failure mode for an
application which writes many small files, which is why ``df -i`` belongs in a
storage baseline and not only ``df -h``.

For Compose volumes, obtain the actual mount from the deployment and use
the same bounded checks on a confirmed local root. Record remote or inaccessible
volumes as unavailable. Keep cluster volume sizes separate from database sizes.

Reporting a baseline
====================

A report is a table with these columns and no conclusions beyond them:

- **what was read** — the query or command, verbatim from this page,
- **value** — bytes or count, or **unavailable (<reason>)**,
- **trust** — measured, or a planner estimate from ``reltuples``,
- **freshness** — the sample time and, for row estimates, the ``last_analyze``
  of that table,
- **layer** — database, storage or filesystem, so nothing gets summed across
  them.

Then, only if a second sample exists, the growth section: the same queries, the
elapsed time between the samples, and the delta per relation and per prefix.
Two samples taken on either side of a re-harvest measure the harvest, not the
steady state; say so.

No repository-wide measurement exists yet
=========================================

As of this page's writing, no representative deployment was reachable from the
work on #1498, and the repository contains no measured database or volume size
for a current deployment. The one figure which *is* measured and on the record
is the harvesting temporary-file backlog of #1295 — 849k files and 24.4 GB of
ended runs — which :ref:`development-environment` records. Everything else in
this issue's inventory is unmeasured, and the inventory says so per row. The
first operator who runs these commands against a representative deployment
produces the baseline the policy decisions of ADR-0004 are waiting for; until
then the honest answer to "how big is it" is the command above plus the reason
it was not run.

Related
========

- :doc:`retention-storage-inventory <../development/retention-storage-inventory>`
  — what each measured object is and who owns it
- :doc:`ADR-0004 <../design/decisions/ADR-0004-retention-and-storage-growth-policy>`
  — the decisions and the open gates
- :doc:`low-memory-operator-runbook` — the psql reading style this runbook
  follows
- :ref:`development-environment` — the ``MRMAP_*`` reference for every retention knob that
  exists today
