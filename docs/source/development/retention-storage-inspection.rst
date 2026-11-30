.. _retention-storage-inspection:

=============================================
Retention: storage inspection and CLI (#1500)
=============================================

This page is the operator runbook for ``manage.py retention``. It answers two
questions a person has to be able to answer before opting any destructive
retention policy in: **what is occupying the storage**, and **what would a
policy take back**. It changes nothing — the deletion path is the executor of
`#1499 <https://github.com/mrmap-community/mrmap/issues/1499>`_, behind its own advisory lock and batch budget.

The command lives in the ``system`` app
(``backend/system/management/commands/retention.py``) on top of the read-only
reader ``system.retention_storage``. Both are read-only by construction: no
statement in the inspection writes, it runs in a read-only transaction with a
statement timeout, and the preview of a policy only calls a selector the policy
itself declares, and only when that selector accepts ``preview=True``.

Related: the storage inventory of `#1498 <https://github.com/mrmap-community/mrmap/issues/1498>`_ (what grows and why), the
policy registry and executor of `#1499 <https://github.com/mrmap-community/mrmap/issues/1499>`_, and epic `#1497 <https://github.com/mrmap-community/mrmap/issues/1497>`_ whose
invariants this command serves.

Run it
======

Management commands run in the ``backend`` service of the development stack, or
against any deployment's own environment:

.. code-block:: shell

   docker compose -f docker-compose.yml -f docker-compose.dev.yml \
     run --rm backend python manage.py retention inspect --format json \
     --output /tmp/retention-baseline.json

Three subcommands, one promise: nothing here deletes.

``inspect``
   Estimated **and** measured sizes per table — heap, indexes and TOAST
   separately — row counts and the bytes and file counts below the media root.
   Row counts use the planner's estimate by default; ``--count-rows`` measures
   them within ``--max-rows`` and *declines* rather than running a query over
   that budget.

``policies``
   Lists the registered retention policies with their bounds and, where the
   policy declares a preview selector on its owning manager, how many rows it
   would take back.

``cleanup``
   The gated preview of one policy. Requires ``--dry-run``, or ``--confirm``
   **together with** ``RETENTION_CLEANUP_ENABLED``. It still deletes nothing:
   the report says which mode it ran in and that it performed no mutations.

.. code-block:: shell

   # a human reading the terminal
   python manage.py retention inspect
   python manage.py retention inspect --dataset registry.GetCapabilitiesProbeResult \
       --cutoff 2026-01-01T00:00:00+00:00
   python manage.py retention policies --enabled-only --format json
   python manage.py retention cleanup --policy monitoring-probe-response \
       --dry-run --format json

Selecting policies
==================

``--policy`` takes a registered policy id and may be repeated. A selector which
does not resolve is an **error**, never a silently skipped entry, so a script
cannot report "nothing to do" for a typo. ``cleanup`` refuses both an empty
selection and ``all``: a destructive preview is taken policy by policy, over
what a person reviewed.

``policies`` on a deployment where `#1499 <https://github.com/mrmap-community/mrmap/issues/1499>`_ has not landed answers an empty
list and exits ``0``. It does not invent policies to fill the gap.

Reading the answer
==================

Every number carries its evidence class, and the two are never interchangeable:

``measured``
   PostgreSQL answered it, or the filesystem did.

``estimated``
   A planner answer with its basis named — ``reltuples`` for a row count,
   ``domain_selector`` for a policy preview. Rendered as ``~N (estimated:
   reltuples)`` in text so nobody mistakes it for a count.

``unavailable``
   No answer, plus the reason: ``table_absent``, ``not_postgresql``,
   ``no_statistics``, ``count_budget_declined``, ``no_time_column``,
   ``no_cutoff``, ``directory_absent``, ``storage_without_filesystem_location``,
   ``scan_budget_exhausted``, ``no_domain_selector``, ``unknown_policy``.

An unknown is never rendered as a zero, and a missing settings key is never
filled with a default: ``0`` ("eligible as soon as it closed") and *absent*
("no bound configured") stay two different statements, as `#1497 <https://github.com/mrmap-community/mrmap/issues/1497>`_
requires.

**Deletion is not reclamation.** ``inspect`` reports the gap between the
measured database size and the sum of its tables as ``unaccounted_bytes`` —
dead tuples, free space PostgreSQL has not returned to the operating system,
and WAL. A policy which deletes rows does not necessarily shrink the disk;
that is a separate operator action and it is deliberately not conflated here.

**Scope coverage.** The report says which datasets it measured, which it could
only estimate and which it could not answer, and which media prefixes it
scanned. A storage backend without a filesystem location is reported as a scope
this inspection does not cover, rather than answered with a guessed prefix.

Operator baseline and dry run
=============================

1. **Take a baseline before deciding anything.** Run ``inspect --format json
   --output`` and keep the file. The report carries the cutoff and the
   configured lifetimes, so two files diff into "what grew" and "what changed
   in the configuration" without a second tool.

   .. code-block:: shell

      python manage.py retention inspect --format json \
        --output "retention-$(date -u +%Y%m%dT%H%M%SZ).json"

2. **Ask about one dataset at a time when the answer is unknown.**
   ``--dataset app.Model`` names a *model*, never a table or a path; a name
   which does not resolve is reported. ``--all-datasets`` walks every registered
   model, which costs catalog lookups only.

3. **Then read the policies**, with the cutoff the deployment would actually use
   so the preview is reproducible:

   .. code-block:: shell

      python manage.py retention policies --cutoff 2026-01-01T00:00:00+00:00 \
        --format json

4. **Dry-run the policy you intend to enable**, and keep the output next to the
   baseline. A preview which answers ``no_domain_selector`` is not a broken
   command — it is the honest statement that the owning domain has not declared
   what a preview of its data means, and no number is invented to cover that.

5. **Only then** enable the policy and its deployment-wide opt-in
   (``MRMAP_RETENTION_CLEANUP_ENABLED``), and let `#1499 <https://github.com/mrmap-community/mrmap/issues/1499>`_'s executor do
   the deleting.

Exit statuses
=============

=========== =============================================================
``0``       everything was answered
``2``       a report which came back partial: a named unknown somewhere
``1``       refused: a bad selector, a destructive mode without
            ``--dry-run``/``--confirm``, or without the opt-in
=========== =============================================================

A scheduled baseline run should treat ``2`` as a failure. An unknown is a
legitimate finding for a person, but a baseline whose unknowns grew silently is
not a clean run.

Safety boundaries
=================

*   **No paths, no credentials.** The report answers bytes, counts, table names
    from Django's own metadata, settings keys and storage backend classes.
    Neither a filesystem path of the media root nor any credential appears in
    the output; the text layer formats bytes afterwards, so the data never
    carries a formatted string either.
*   **Bounded work.** Sizes are one catalog lookup per table. A row count is
    estimated unless ``--count-rows`` is asked for, and then only within
    ``--max-rows``. The media scan stops at ``--node-budget`` nodes and reports
    that it stopped, instead of paying for a tree it was not asked to enumerate.
*   **No second deletion engine.** The CLI has no delete call. The estimate of
    what a cleanup would take back comes from the owning manager's own selector
    (#1397), so the preview and the executor cannot disagree about eligibility.
*   **Read-only where it counts.** On PostgreSQL the inspection runs in a
    transaction with ``transaction_read_only = on`` and a statement timeout, so
    a pathological read costs this report its own answer, not the deployment's
    responsiveness.

What is not here yet
====================

*   **Byte-level deletion estimates.** A policy preview answers rows, because
    bytes per row are exactly what the domain does not know, and guessing them
    would present an invention as a measurement. Reclaimed-byte estimates are
    listed as follow-up work on `#1500 <https://github.com/mrmap-community/mrmap/issues/1500>`_; ``inspect`` answers the current
    bytes of the table they would come from.
*   **The registry itself** is `#1499 <https://github.com/mrmap-community/mrmap/issues/1499>`_. This command follows it: the
    policy id and the selector method name are read from the policy, so the
    seam does not have to change when the registry's field names are finalised.
*   **Media orphan reconciliation** is `#1501 <https://github.com/mrmap-community/mrmap/issues/1501>`_. The scan reports bytes and
    file counts per prefix; it does not decide which files are orphans.
