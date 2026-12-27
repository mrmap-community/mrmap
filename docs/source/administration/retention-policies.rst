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

Both shipped selections read a windowed, ordered range, and the indexes behind
them are committed migrations:

* ``system.CeleryTaskAttempt`` — ``attempt_recorded_idx`` on ``recorded_at``,
  which both the retention delete and the housekeeping sweep of #1330 need;
  without it both seq-scan the capped table (#1394).
* ``registry.HarvestingLog`` — the existing index on ``harvesting_job``, since
  the scope of the cap and the floor is one run.
* The monitoring tables of #1504 — the plain foreign key indexes Django gives
  ``MonitoringRun.setting`` and every ``ProbeResult.run``, which are exactly the
  scope columns the selection's aggregates and newest-hood subqueries filter on;
  no new index was needed.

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
   ``HarvestingLog`` and the nine monitoring tables of #1504 — and where writing
   that resolution twice or ten times would give the deployment definitions of
   "over the cap" that can drift apart.
``<Model>.for_retention`` of the owning model
   the guards. Which rows may ever go is domain knowledge, so it lives beside the
   fields it reads and beside those rows' tests: an attempt without an end
   belongs to the abandon sweep of #1330, an ``ERROR`` line to the harvest alert
   of ``registry/querys/alerts.py``, a short-page line to the removal detection
   of #690, a row which still names a stored file to the file lifecycle of
   #1501. A policy can only ever *narrow* that selection — there is no field on
   a policy which reaches a queryset, and the executor's only door to the rows is
   the method the entry names.

No plugin loading, no dynamic model lookup and no scheduler lives anywhere in
this: an entry naming a method its model does not have is a bug the tests of
``tests.django.system.test_retention_policies`` fail on, and
``manage.py run_retention_policies`` refuses to run a registry which does not
validate.

What is registered today
------------------------

All entries ship ``enabled=False``. The two first ones were here to prove the
contract works on a table with no foreign keys and on one with them; the
monitoring entries of #1504 are the same machinery on the datasets the epic
was written for.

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

The nine monitoring entries of #1504 — three run policies and six probe-result
policies, one per concrete table — are all preview-only like the two above, and
none of them has a ``decision_gate``: the operator opt-in is the gate. The ages
are #1497's provisional 30 days.

``wms_monitoring_runs`` / ``wfs_monitoring_runs`` / ``csw_monitoring_runs``
   the runs of one monitoring setting, scoped by ``setting``, capped at the
   10 000 newest runs per setting with a protected floor of 10. ``for_retention``
   holds back four kinds of run whatever their age or the cap: a run whose
   background process has not closed — pending, running, or the delayed dispatch
   still in the queue of the beat (terminality is the *process* status: a run
   ``fail_process`` reported is finished work although it never set
   ``date_done``); the newest successful run of the setting, which is what
   ``registry/querys/alerts.py`` reads the healthy state of the service from,
   also of a service nobody has looked at for a long time; the newest failing
   run, which keeps the monitoring alert raised; and a run whose results still
   name stored response artifacts, because a run delete cascades over the
   results *without* registering media intents. Deleting the monitoring
   *settings* is not part of any of these policies — settings belong to their
   service, and that question is #1484's.

``wms_get_capabilities_results`` / ``wms_get_map_results`` / ``wfs_get_capabilities_results`` / ``wfs_get_feature_results`` / ``csw_get_capabilities_results`` / ``csw_get_records_results``
   the probe results of one run, scoped by ``run``, unbounded by count (the
   checks of the setting already bound one run) with a floor of one row per run.
   A result never outlives the protection of its run: the three run-side holds
   above are asked as memberships of the run table. Two holds are the result
   table's own: the row of a failing check leaves only with its run — the
   success of a run is annotated by the *absence* of failing results, so taking
   the failing rows of a run which stays would fabricate a healthy service — and
   a row which still names its stored response body waits for the sweep of the
   ``probe_responses`` namespace, which clears the name before the row may go.
   The artifact *files* stay with ``purge_expired_probe_response_artifacts`` and
   the #1501 ledger: no policy of this registry ever touches the storage, and
   the legacy ``MONITORING_PROBE_RESPONSE_RETENTION_DAYS`` of that sweep is
   untouched by these entries.

Read the preview of these before enabling any of them: the report counts every
held row under the guard's own sentence, so the preview is where you see that
the alert of a long-inactive service or a stored GetMap response stayed.

See also
--------

* :ref:`background-operations` — the sweeps which already exist.
* :ref:`media-lifecycle` — the file side: the durable deletion intents the row
  sweep of this executor registers for the files its deleted rows name (#1501),
  and the ``probe_responses`` namespace whose sweep the result guards wait for.
* ``docs/source/development/environment.rst`` — the settings named above.
* The tests of this feature are the specification:
  ``tests/django/system/test_retention_policies.py``,
  ``test_retention_selection.py``, ``test_retention_cleanup.py`` and
  ``test_retention_operator_surface.py``; the monitoring guards of #1504 are
  specified by ``tests/django/registry/tests_monitoring_retention_selection.py``.
