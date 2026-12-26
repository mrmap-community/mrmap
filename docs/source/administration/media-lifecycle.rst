.. _media-lifecycle:

Media lifecycle and orphan reconciliation
=========================================

The row side of retention — :ref:`retention-policies` — takes back table rows.
This page is the file side of the same epic (#1497, issue #1501): the media
files behind ``FileField`` columns, which outlive their rows in both directions.
A stored XML backup whose record is gone is a file nobody answers for; a file
deleted because its modification time looked old can destroy the live backup of
a record which still names it. Both are handled here, and neither is handled by
looking at a timestamp alone.

Nothing on this page runs by itself. There is no beat schedule, and unlike
:ref:`retention-policies` there is no policy registry entry either: a media
decision is not a row selection, so the feature ships as one explicitly invoked
management command, and its destructive half additionally requires a
deployment-wide opt-in.

The two switches
----------------

Nothing is deleted unless both hold:

``MRMAP_MEDIA_LIFECYCLE_ENABLED``
   the deployment-wide opt-in, off by default and staying off on upgrade. With
   it off, ``reconcile_media_lifecycle --execute`` refuses with a ``CommandError``
   before touching the database or the storage.

``--execute``
   the per-invocation half, mirroring ``run_retention_policies``. Without it
   every subcommand is read-only: no ledger row is written, no lock is taken,
   the storage is only ever asked ``exists``.

Preview needs neither. ``manage.py reconcile_media_lifecycle`` with no argument
names the deletable and protected namespaces, validates the inventory against
the live models, and reports open ledger work — all without a write.

Reporting first
---------------

::

   docker compose exec backend python manage.py reconcile_media_lifecycle
   docker compose exec backend python manage.py reconcile_media_lifecycle --json

   # what would become a deletion intent — the storage walk plus the
   # historical-name scan, with the holds applied:
   docker compose exec backend python manage.py reconcile_media_lifecycle discover

   # what is owed to the ledger — claimed, revalidated, deleted after commit:
   docker compose exec backend python manage.py reconcile_media_lifecycle flush

   # rows naming a file the storage cannot confirm — reported, never discarded:
   docker compose exec backend python manage.py reconcile_media_lifecycle missing

``discover`` and ``flush`` accept ``--namespace <id>`` (repeatable, deletable
ids only) and ``--limit`` to bound one invocation. Executing means both
``--execute`` and the environment switch::

   docker compose exec backend python manage.py reconcile_media_lifecycle flush --execute

Every subcommand ends in a report block, and every report distinguishes what
was *decided* from what could only be *observed*: ``discover`` lists its
candidates with their source (``storage`` — a file no current row names, or
``history`` — a name only a historical row of a gone owner still carries) and
lists under ``not_walked`` every prefix it could not read and why. A prefix it
could not read yields no candidates, ever; a cap reached during a walk or a
reference scan raises instead of truncating, because deleting on a truncated
reference set is exactly the failure this feature exists to prevent.

What may go, and what may never
-------------------------------

The inventory is the single allowlist: ``backend/registry/querys/media_lifecycle.py``
declares one entry per prefix a ``FileField`` writes into, with the name pattern
its files must match. Anything not in it is untouchable — the command never
walks or deletes outside the allowlist, and a name which fails path validation
(absolute, traversing, escaping its namespace's pattern) is reported, never
removed.

Deletable namespaces — files whose owning row is the only thing that can name
them:

===========================  ==================================================
``xml_documents``            stored XML backups (``xml_backup_file``)
``harvesting_logs``          per-run harvesting log files (``extented_description``)
``background_process_logs``  background process log files (``extented_description``)
``probe_responses``          stored probe response bodies (``response_body``) —
                             whose *rows* are already swept by the #1150 task;
                             this ledger is the durable half it lacked
``proxy_request_logs`` /
``proxy_response_logs``      proxied request bodies and response contents
``preview_images``           preview images under their directory prefix
===========================  ==================================================

Protected namespaces — inventoried so they are *recognised* as references, and
excluded from every deletion path:

``temporary_md_metadata_file/``
   harvest working files owned by the harvest cleanup of #1237/#1295. This
   module defers to that cleanup; a duplicate deletion mechanism for the same
   prefix is the parallel source of truth #1508 exists to avoid.
``ext_auth_keys/``
   credential material (F7 of :ref:`retention-storage-inventory`). Never
   walked, never deleted, never named in a report beyond its prefix.
media-root preview images
   fields without ``upload_to`` land flat in ``MEDIA_ROOT`` (F11); a flat
   top-level file cannot be attributed to a row through a pattern, so it is
   reported, not deleted.

A reference check reads *all* inventoried fields — protected ones included —
before a deletable file is believed orphaned. A name any live row still names
is not a candidate, whoever owns the row.

The two-phase protocol
----------------------

Deletion is a ledger transaction, not a ``storage.delete()`` call. The ledger
is ``system.PendingMediaDeletion`` — one durable row per
(storage backend, storage name):

1. **Intent, inside the row's transaction.** When the #1499 row sweep deletes a
   file-bearing row, the intent for each file the deleted rows named is written
   in the *same* ``transaction.atomic()`` as the delete. Both commit or neither
   does — there is no window in which a row is gone and no record says its file
   may go. The file itself is removed only in an ``on_commit`` hook, never
   inside the transaction, so a storage which hangs cannot hold row locks and a
   storage which fails cannot roll back rows which are already committed gone.
   A process which dies in that window leaves an open ledger row which a later
   ``flush`` finishes — this is the restart case, and it is why the intent
   exists.
2. **Revalidation, immediately before the storage is asked.** A flush claims
   due intents with ``SELECT … FOR UPDATE SKIP LOCKED`` in primary-key order
   and commits the claim, then — outside the lock — re-asks the live database
   whether anything still references the name. Anything found voids the intent;
   the file stays. It re-resolves the storage identity too: the ledger stores
   the class path it saw at registration, and a ledger row whose backend no
   longer matches the deployment's default storage is refused, not deleted from
   somewhere else.
3. **A one-way street out of the open states.** ``pending`` and ``refused``
   are claimable; ``processing`` is a held claim; ``done``, ``missing``,
   ``blocked`` and ``void`` are decided. ``done`` and ``missing`` are kept
   apart on purpose: a storage which answered "this file does not exist" to a
   probe proves absence, while a probe which *errored* is a refusal — a storage
   outage must never be recorded as an absent file. A ``void`` intent can be
   re-registered (a file re-appearing under a decided name is worth deciding
   again); a decided file is never resurrected into deletion silently.

A crashed fire's ``processing`` rows are re-queued by a lease: a claim older
than ``MEDIA_LIFECYCLE_CLAIM_LEASE_SECONDS`` is released back to ``refused``
with immediate retry. Retries are idempotent end to end — re-registering the
same open name converges on the one intent, deleting an already-absent file is
a normal outcome (counted apart as ``already_absent``), and a refused delete
is retried with backoff rather than hammered.

In-flight writers
-----------------

A file whose ``get_modified_time`` the storage reports as younger than
``MEDIA_ORPHAN_MIN_AGE_SECONDS`` is held back, and a name whose modification
time the storage cannot report at all is held back too — an unknown timestamp
is never read as "old". Even past both, the flush revalidation is the actual
safety: a writer which published the file between the walk and the delete is
caught because the row naming it answers the reference query. The timestamps
decide *when it is safe to ask*; only the database decides *whether it may go*.

What is never deleted
---------------------

* Orphan *metadata records* — this issue's scope is files whose rows are gone,
  never rows whose files are gone. ``missing`` reports a live row naming an
  absent file and keeps the reference intact; that is a #1447-shaped finding,
  not a cleanup.
* Anything in a protected namespace, or outside the allowlist, or failing
  validation.
* Anything a live row still names, including via a historical row of a living
  owner.
* Anything while either switch is off. ``discover --execute`` writes intents;
  only ``flush --execute`` asks the storage.

Operator bounds
---------------

==================================================  ======================================================================
Setting                                             Meaning
==================================================  ======================================================================
``MRMAP_MEDIA_ORPHAN_GRACE_SECONDS``                grace a candidate waits between discovery and
                                                    eligibility (default 7 days)
``MRMAP_MEDIA_ORPHAN_MIN_AGE_SECONDS``              youngest modification time a storage-sourced
                                                    candidate may have (default 30 days)
``MRMAP_MEDIA_LIFECYCLE_BATCH_SIZE``                intents claimed per flush batch (default 200)
``MRMAP_MEDIA_LIFECYCLE_MAX_CANDIDATES_PER_RUN``    candidate ceiling per discover fire
                                                    (default 2000)
``MRMAP_MEDIA_LIFECYCLE_MAX_LIST_ENTRIES``          ceiling per storage walk; hitting it raises,
                                                    it does not truncate
``MRMAP_MEDIA_LIFECYCLE_MAX_REFERENCE_NAMES``       ceiling of the reference sets
``MRMAP_MEDIA_LIFECYCLE_CLAIM_LEASE_SECONDS``       lease of one claim (default 600)
``MRMAP_MEDIA_LIFECYCLE_RETRY_BACKOFF_SECONDS``     spacing of refused retries (default 300)
==================================================  ======================================================================

All bounds are read as getattr defaults, so a deployment without any of the
environment variables runs on the reviewed values, and the reviewed values are
the ones the tests specify.

Deviation from the #1499 pattern, on purpose
--------------------------------------------

:ref:`retention-policies` gates its destructive half on a per-policy
``enabled`` field of ``RETENTION_POLICIES``. This feature adds **no**
``RETENTION_POLICIES`` entry: that registry's contract is a bounded row
selection (``select_eligible`` on a time field and a scope), and a media
decision is not that shape — its eligibility is "no row answers for this name",
which is answered by the reference scan, not by an age column. Forcing it into
the registry would mean a second meaning for ``selection_method`` and a policy
whose "rows" are files. The executor's row sweep does reuse the registry's
machinery where it belongs — the sweep's transaction is where intents are
born — and the file side is gated by its own switch instead. There is
deliberately no beat row: automatic deletion of media is not shipped even when
the switch is on, by decision, until operator-verified previews exist on real
deployments (#1447 coordination).

See also
--------

* :ref:`retention-policies` — the row side, whose sweep feeds this ledger.
* :ref:`retention-storage-inventory` — the #1498 inventory whose F5/F11/F12
  growth drivers this answers from the storage side.
* ``docs/source/development/queryset-manager-conventions.rst`` — the #1397
  conventions the reference queries of ``registry/querys/media_lifecycle.py``
  follow.
* The tests of this feature are the specification:
  ``tests/django/system/test_media_lifecycle.py`` — shared-name protection,
  cascade and queryset-update bypasses, rollback, restart between the database
  half and the storage half, storage refusal versus absence, concurrent
  re-reference, path validation, and idempotent retries.
