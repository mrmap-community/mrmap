.. _retention-policies:

Retention policies
==================

Retention is what takes rows back from the tables a deployment fills on its own:
the attempt samples of the Celery telemetry, the log lines of a harvesting run,
the records of a background process. #1499 (epic #1497) ships the machinery — a
typed policy registry and a bounded cleanup executor — and **no enabled
destructive policy**: every shipped entry is preview-only until an operator opts
in, and the datasets whose age is a normative question (is an error log audit
evidence?) are gated on a decision of #1497 which no flag can open.

Read the preview before you enable anything, and enable one policy at a time.

The two switches
----------------

Nothing is deleted unless both hold:

``MRMAP_RETENTION_CLEANUP_ENABLED``
   the deployment-wide opt-in, off by default and staying off on upgrade. With
   it off, ``RETENTION_POLICIES`` answers no enabled policy, the beat task
   answers ``disabled`` without a single query, and the beat row is not created
   at all.

``enabled`` of one policy
   the per-dataset opt-in, which is a field of the reviewed registry entry in
   ``backend/system/retention_policies.py``. It is reviewed content: the pull
   request which sets it is the review.

A preview needs neither. ``manage.py run_retention_policies`` with no argument
reports what the policies would take — and, for the ones which may not act, why.

Reporting first
---------------

::

   docker compose exec backend python manage.py run_retention_policies --list
   docker compose exec backend python manage.py run_retention_policies
   docker compose exec backend python manage.py run_retention_policies \
       --policy harvesting_logs --json

The dry run opens no write transaction, takes no row lock, deletes nothing and
dispatches no task: the only database work is the reads of the domain selection
methods. Its counts are produced by the same call with the same arguments as the
executing path, so the numbers you read are the numbers the run reports
afterwards. Pin the instant with ``--cutoff 2026-01-01T00:00:00+00:00`` and run
it twice over a quiet database to see that it answers identically.

One report block per policy answers:

``would delete`` / ``rows deleted``
   what the fire selected, and what it actually took.
``scanned``, ``kept … by …``, ``protected``
   how many rows the look counted, how many its newest-``keep`` protection held
   back, and how many a **domain guard** held back — with the guard's own
   sentence as the key, e.g. *"error or fatal line: the trace of a failed
   harvest…"*. A bound and a protection are counted apart on purpose: the floor
   kept rows because of a number, a guard kept rows because those rows are
   still needed.
``over X of Y scopes``, ``continuation``
   how far into the scope page the fire got and whether the next fire has work
   left: ``done``, ``continued`` (a budget of rows, batches or seconds ran out)
   or ``failed``.

A failing policy is reported and gives exit status ``1`` — one broken dataset
costs its own bounds, never the others'.

What one policy says
--------------------

An entry of ``RETENTION_POLICIES`` separates the fields an operator tunes from
the fields an engineer reviewed:

========================= ====================================================
``max_age_days``          the age bound. ``None`` is *unbounded by age*; ``0``
                          is *eligible as soon as it closed*. Two different
                          answers, kept apart deliberately.
``max_per_scope``         the cap. ``None`` is uncapped. Never below the
                          protected floor, and a scope always keeps at least
                          one row.
``protected_min``         the protected floor: the newest rows per scope which
                          never go, whatever the age or the cap say. A floor is
                          not a storage cap (#1497).
``batch_size`` /
``max_rows_per_run`` /
``max_seconds_per_run`` /
``max_batches_per_run``   the budget of one fire. A fire which runs out leaves
                          the rest to the next fire; running out is the normal
                          case, not a failure.
``scope_field``           what "per scope" means (``queue``, ``harvesting_job``).
``selection_method``      the classmethod of the owning model which selects the
                          ids and counts the guards. The only door to the rows.
``decision_gate``         an unanswered decision of #1497. Non-empty keeps the
                          entry preview-only whatever ``enabled`` says.
========================= ====================================================

A row is eligible when it is old **or** past the cap — and never when a guard or
the floor holds it. The order is always ``(timestamp, primary key)``, oldest
first, which is what makes two workers agree on the same rows and makes "keep
the newest *n*" independent of insertion order.

Operator bounds only ever **narrow** the reviewed entry: a mistyped
``--max-age-days 1`` cannot turn a 14-day policy into a one-day policy, and
``--protected-min 0`` cannot remove a protection a reviewer approved. ``--enable``
opts a reviewed policy in for one run; it does not change the registry and it
cannot open a gated policy.

Executing
---------

::

   docker compose exec backend python manage.py run_retention_policies \
       --policy celery_task_attempts --enable celery_task_attempts \
       --max-per-scope 200000 --execute

``--execute`` is one half of the permission and the registry the other: a policy
the registry does not deem enabled is answered as ``skipped`` and takes nothing.

Deleting is bounded and re-checked. Per batch the executor selects ids, locks
them with ``SELECT … FOR UPDATE SKIP LOCKED`` **in primary-key order** and asks
the model its question again inside the same short transaction — the bounds as
well as the guards, because the rows another fire deleted since this batch chose
its ids moved the newest rows of their scope — then deletes by key set and
commits. So:

* no fire ever holds a table or runs one long transaction — one transaction per
  batch, at most ``max_batches_per_run`` of them;
* a second worker meets rows it cannot lock, drops them and answers "nothing
  here"; two workers partition the deletable rows and neither cuts into the
  protected floor;
* a fire which dies is restarted as a continuation, not a repetition: the
  selection is a deterministic function of the database state at one cutoff, and
  what the dead fire deleted is gone for both;
* a batch whose database read fails rolls back as a unit and is reported in
  ``failures`` — the rows of a failed batch are all still there, and the answer
  is nothing taken rather than a partial number.

Scheduling
----------

While ``MRMAP_RETENTION_CLEANUP_ENABLED`` is on, the application creates the
beat row ``run retention policies`` on migrate, firing
``system.tasks.run_retention_policies`` on the ``db-routines`` queue every
``MRMAP_RETENTION_CLEANUP_INTERVAL_MINUTES`` minutes (default 60). Switch the
feature off and the row is removed again — a deployment which never opted in
pays no fire to discover that.

The row is keyed by its own name, so a cadence you chose over the API survives
the next migrate: registration is idempotent and preserves operator edits. The
task is a ``SingletonTask``, so beat never stacks two fires of one schedule onto
each other.

The cadence decides how fast a backlog drains, not how much one fire may take —
that is the budget of the policy itself.

Indexing and lock ordering
--------------------------

Every shipped selection reads a windowed, ordered range, and the indexes behind
them are committed migrations:

* ``system.CeleryTaskAttempt`` — ``attempt_recorded_idx`` on ``recorded_at``,
  which both the retention delete and the housekeeping sweep of #1330 need;
  without it both seq-scan the capped table (#1394).
* ``registry.HarvestingLog`` — the existing index on ``harvesting_job``, since
  the scope of the cap and the floor is one run.
* the three monitoring run tables — the index on ``(setting, date_created
  DESC)`` which the top-N of #1030 already committed; it is the same ordered
  range the fire selects from, so a fire over a large deployment reads that
  index rather than sorting the table (#1504).
* the proxy log trio of #1506 — ``db_index`` on the ``timestamp`` of the two
  concrete request tables, which is the one column all three levels read: the
  request selection reads it directly, the response and the analysis reach it
  over their ``request`` joins, since neither row carries a date of its own.
  The three bases are abstract, so the index is migrated per concrete table.

Every batch locks its candidate ids in primary-key order. One global order for
every policy and every worker is what keeps two fires from each holding rows the
other waits for; ``skip_locked`` is what turns the remaining contention into
"not this fire's work" instead of a wait. Both numbers of a look follow from its
budget, never from the size of a table: a scope is counted in one aggregate read
and its ids come from one bounded ``LIMIT``.

Why the shared code exists
--------------------------

#1497 allows shared code only for *proven* common batching and validation and
keeps eligibility and reference guards with the owning managers, so the split is
explicit in code:

``backend/system/retention_selection.py``
   the arithmetic every policy shares and nothing else: age **or** count, cap
   and floor, the stable order, the bounded paging over scopes, the re-check of
   a locked id set. It reads no settings, imports no model, knows no policy,
   dispatches no task and deletes nothing. The proof it is allowed to exist is
   the datasets which select on the same shape — ``CeleryTaskAttempt``,
   ``HarvestingLog`` and the monitoring runs of #1504 — and where writing that
   resolution twice would give the deployment two definitions of "over the cap"
   that can drift apart.
``<Model>.for_retention`` of the owning model
   the guards. Which rows may ever go is domain knowledge, so it lives beside the
   fields it reads and beside those rows' tests: an attempt without an end
   belongs to the abandon sweep of #1330, an ``ERROR`` line to the harvest alert
   of ``registry/querys/alerts.py``, a short-page line to the removal detection
   of #690, a row which still names a stored file to the file lifecycle of
   #1501, and a monitoring run which has not closed or whose results still name
   a stored body to the probe lifecycle and the artifact sweep of #682.
   A policy can only ever *narrow* that selection — there is no field on
   a policy which reaches a queryset, and the executor's only door to the rows is
   the method the entry names.

No plugin loading, no dynamic model lookup and no scheduler lives anywhere in
this: an entry naming a method its model does not have is a bug the tests of
``tests.django.system.test_retention_policies`` fail on, and
``manage.py run_retention_policies`` refuses to run a registry which does not
validate.

What is registered today
------------------------

Every entry ships ``enabled=False``, and every one of them is here to prove the
contract works on a table with no foreign keys and on one with them — the
datasets of the epic are the domain issues' own to declare. The three
monitoring entries of #1504 are preview-only until an operator reads their
preview and opts in.

``celery_task_attempts``
   the attempt samples of #1330, scoped by ``queue``. Preview-only also because
   the sweep of ``system.tasks`` already bounds this table: enabling this while
   that beat row still fires is the parallel source of truth #1508 exists to
   avoid, which is why this entry is the reviewed *target* of that move rather
   than a second sweep.

``harvesting_logs``
   the log lines of a harvesting run, scoped by ``harvesting_job``. Gated on the
   #1497 question whether an error log is audit evidence. Its guards already
   exclude every line which names a problem, which is what letting the routine
   ``INFO`` lines of a closed run age out would rest on — and that reading is
   #1503's to make.

``monitoring_runs_wms`` / ``monitoring_runs_wfs`` / ``monitoring_runs_csw``
   the finished monitoring runs of one kind of service, scoped by ``setting``,
   with #1497's provisional bounds 30 d / 10000 per setting / floor 10 until
   operators confirm (#1504). One entry per concrete run model, because the cap
   and the floor are counted per table. What stays is decided by the named
   holds of ``MonitoringRun.for_retention``: a run which has not closed — its
   probes are still dispatched or delayed, its process still reports, a failed
   probe still sits in its retry window; the newest run of a setting, which the
   run list and the top-N read, and the newest *closed* one, which the schedule
   warnings read even while a newer run is open; the newest failing run of a
   service, the very rule of ``registry/querys/alerts.py`` which keeps the
   monitoring alert of a long-inactive service alive; and a run whose results
   still name a stored response body, which waits for the artifact sweep below
   so a taken row never orphans a file.

   Two contracts an operator must know before enabling them:

   *   ``MRMAP_MONITORING_PROBE_RESPONSE_RETENTION_DAYS`` must stay **below**
       ``max_age_days`` (7 d against 30 d is the proposal; the shipped default
       stays the legacy 30 until an operator opts into the shorter window). A
       run still holding a body is held indefinitely, so with the artifact
       retention at ``0`` — keep bodies forever — its run is never taken. This
       is also why the fire deletes no files of its own: the bytes go with the
       sweep of :ref:`media-lifecycle` first, the row goes after it, and there
       is no second sweeper (#1501).
   *   probe rows themselves are never retention material — they are the
       configured checks of a setting, not run history — and the result rows of
       a run are never selected apart from it: the health of a run is derived
       from them, so they leave by CASCADE with the run and never dangle behind
       a kept run, where they would fabricate health and statistics (#1484).

   V1 bounds the *rows*: chart ranges beyond the kept horizon stay empty until
   the rollups of V2 summarize them, and nothing in here pretends a thinned
   history is a healthy one.

``security_proxy_*`` — the six proxy tables of #1506
   ``security_proxy_wms_analyzed_responses``, ``security_proxy_wfs_analyzed_responses``,
   ``security_proxy_wms_responses``, ``security_proxy_wfs_responses``,
   ``security_proxy_wms_requests`` and ``security_proxy_wfs_requests`` are
   the three levels of one logged proxy exchange of #1506 — the analysis of the
   image, the response it counted, the request it answered — one policy per
   level and service type, all table-wide in scope and aged at the provisional
   90 days of the issue. Three things make these six readable before any of
   them is enabled:

   *   **the registry order is the deletion order**: analyses, then responses,
       then requests, so the ``PROTECT`` edges of the chain are walked from the
       leaf. And each level holds its own children back in its guards, so
       enabling *one* of the six never deletes against a standing child.
   *   **the raw payload is not their business**: the body under a request or a
       response went earlier, under the raw TTL of the hourly purge
       ``registry.tasks.security.delete_expired_proxy_log_bodies`` (the two
       ``MRMAP_SECURITY_PROXY_*_BODY_RETENTION_DAYS`` knobs of
       ``docs/source/development/environment.rst``). A row whose file is still
       inside that shorter promise is refused by its own guard — even with
       ``max_age_days`` set below the TTL.
   *   **live work and audit holds stay back**: a response which may still be
       waited an analysis for, and any row of an exchange whose
       ``retention_hold`` an operator set, are named by no selection. The
       preview counts every one of those holds apart, so the report says why a
       row stayed and not only how many went.

   All six are gated on the audit and privacy question #1506 reserves: how long
   the traces of a proxied exchange may stand is a compliance decision, and no
   flag opens it. Read the preview of one level over a quiet database first.

See also
--------

* :ref:`background-operations` — the sweeps which already exist.
* :ref:`media-lifecycle` — the file side: the durable deletion intents the row
  sweep of this executor registers for the files its deleted rows name (#1501).
* ``docs/source/development/environment.rst`` — the settings named above.
* The tests of this feature are the specification:
  ``tests/django/system/test_retention_policies.py``,
  ``test_retention_selection.py``, ``test_retention_cleanup.py`` and
  ``test_retention_operator_surface.py``.
