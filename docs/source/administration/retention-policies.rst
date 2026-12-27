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
``cleanup_method``        the classmethod of the *same* model which retires what
                          a deleted row owns only logically — rows no foreign key
                          of the swept row points at, so its cascade never reaches
                          them (#1505's update candidates). Called with the ids
                          the batch confirmed, inside the same transaction, and
                          its file intents join the batch's own. Optional: a table
                          whose rows own nothing beyond their cascade names
                          nothing.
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
  is nothing taken rather than a partial number;
* a policy which names a ``cleanup_method`` retires the rows its deleted rows own
  only logically in that same transaction — the companion asks its question of
  the batch's own rows while they still answer, and counts them as gone already
  by excluding them from its guards; the files of those rows are removed after
  the commit by the same hook which removes the batch's own files, through the
  ledger of #1501 (#1505).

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

The shipped selections all read a windowed, ordered range, and the indexes
behind them are committed migrations:

* ``system.CeleryTaskAttempt`` — ``attempt_recorded_idx`` on ``recorded_at``,
  which both the retention delete and the housekeeping sweep of #1330 need;
  without it both seq-scan the capped table (#1394).
* ``registry.HarvestingLog`` — the existing index on ``harvesting_job``, since
  the scope of the cap and the floor is one run.
* the three concrete update-job tables — the index on ``done_at`` the abstract
  base declares, which is the window of #1505's age bound, and the
  ``(service, -date_created)`` index of each concrete table, which is the
  newest-run read of the alerts the protected floor exists for.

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
   ``HarvestingLog`` and the three concrete update-job tables of #1505 — and
   where writing that resolution four times would give the deployment four
   definitions of "over the cap" that can drift apart.
``<Model>.for_retention`` of the owning model
   the guards. Which rows may ever go is domain knowledge, so it lives beside the
   fields it reads and beside those rows' tests: an attempt without an end
   belongs to the abandon sweep of #1330, an ``ERROR`` line to the harvest alert
   of ``registry/querys/alerts.py``, a short-page line to the removal detection
   of #690, a row which still names a stored file to the file lifecycle of
   #1501, and an update run which waits for a worker, for a review, to be
   resumed or for the metadata step of #1274 to the open runs of its service
   (#1505). A policy can only ever *narrow* that selection — there is no field on
   a policy which reaches a queryset, and the executor's only door to the rows is
   the method the entry names.

No plugin loading, no dynamic model lookup and no scheduler lives anywhere in
this: an entry naming a method its model does not have is a bug the tests of
``tests.django.system.test_retention_policies`` fail on, and
``manage.py run_retention_policies`` refuses to run a registry which does not
validate.

What is registered today
------------------------

Five entries ship ``enabled=False``. The first two were #1499's proof that the
contract works on a table with no foreign keys and on one with them; the three
update-job entries are the reviewed policy #1505 declares for its own dataset.
None of them deletes anything until an operator opts in, and a preview names the
one which does not act and why.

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

``wms_update_jobs``, ``wfs_update_jobs``, ``csw_update_jobs``
   the finished runs of one kind of service update (#1505), scoped by
   ``service``: 180 days, at most 100 per service, the newest 5 of a service
   always kept. One entry per concrete table, because the base
   ``ServiceUpdateJob`` is abstract and a policy selects rows of one model. What
   an operator needs to know before enabling one of them:

   *   only a run which *answered* is material — ``NO_UPDATE_NEEDED``,
       ``UPDATED``, ``ERROR`` — and its answer is the moment its age is measured
       from (``done_at``). A run which waits for a worker, for a review, to be
       resumed, or for the metadata step of #1274 is current work and is held by
       the model's own guard, whatever its status column says; so is a run whose
       background process has not closed.
   *   the floor is a read guard, not a storage knob: ``registry/querys/alerts.py``
       reads the newest runs of a service as its newest outcome and its newest
       failing run, which is what the alerts and the service screens answer with.
   *   the companion method ``prune_update_candidates`` also takes the *candidate*
       of a service whose runs this batch retired — the temporary service under
       update, its elements and its stored document — because no foreign key of a
       candidate points at the run that staged it and an orphaned candidate keeps
       reporting an update nobody owns anymore. A service which still has an open
       run keeps its candidate, and a candidate whose run the floor or the age
       kept stays with that run. The published service and everything below it is
       never selected: only rows which belong to a candidate are.
   *   the document of a candidate goes through :ref:`media-lifecycle`: the intent
       is written while the row still names the bytes, the storage is asked only
       after the commit, and a name a live row or the history of a living row
       still claims is voided before any file is touched.
   *   what goes with the row is the per-element review record
       (``LayerMapping``/``FeatureTypeMapping``) and the ``OperationalIncident``
       rows which named it, both by ``on_delete=CASCADE``. That is the boundary
       ADR-0004 records for this dataset: the run's own answer stays in the
       process history of #1208 and in the history rows the delete writes, and
       the newest runs of a service stay by the floor.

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
