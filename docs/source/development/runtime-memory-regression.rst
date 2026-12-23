.. _runtime-memory-regression:

==========================================
Runtime memory regression checks (#1623)
==========================================

.. sidebar:: Issue #1623

   Part of epic #1612 (runtime memory), phase V1 · regression. #1613 said
   what one stack costs; this page is how a change *proves* it did not
   quietly start costing more. Admission stays where #1053/#1054/#1055 put
   it (externally, via ``scripts/agent_capacity``); nothing here decides
   whether a job may run, only whether a measured arm grew.

The tool is ``scripts/memory_regression.py``, standard library only. The
design rule is the one that makes the checks reproducible without a stack
on the reviewer's machine: **measurement and judgement are separate**. An
operator measures a live stack with the two artifact tools the epic already
owns - ``scripts/stack_memory_profile sample`` and ``scripts/http_process_bench
load`` - and ``memory_regression`` assembles those files into a *record* and
later judges two records against each other. It never touches a running
stack, so a verdict is an artifact: the same JSONL in, the same verdict out,
on any machine, and a reviewer can re-derive it from the samples it cites.
Its offline suite is ``scripts/test_memory_regression.py``, picked up by
``scripts/check_repo_tooling.sh`` like the other tools' suites.

The four commands
=================

.. code:: console

    scripts/memory_regression.py record --arm base --workload concurrent-monitoring-harvesting-update \
        --mode full --server-profile production --fixture-digest sha256:<dump> \
        --sample warmed-idle=runs.jsonl --sample api-load=runs2.jsonl \
        --bench api-load=bench.jsonl --bench-arm base --seeded --seed dump-7 \
        --repeat 1 --repeats 2 --out base.jsonl
    scripts/memory_regression.py compare base.jsonl cand.jsonl --baseline base --candidate cand
    scripts/memory_regression.py gate     base.jsonl cand.jsonl --baseline base --candidate cand
    scripts/memory_regression.py report   base.jsonl [--arm base]

``record`` reads only files: each ``--sample PHASE=FILE`` contributes the
cgroup/proc numbers of one sampled phase (bytes become MiB once, here), each
``--bench PHASE=FILE`` the latency and throughput of a load the bench ran
during that phase - a load number without a memory phase is refused, and a
bench may not name a phase no sample covers. It prints the record and
appends it to ``--out``. ``compare`` and ``gate`` take one file per arm or
one file holding both; they are read together, there is no hand
concatenation step to get wrong. Both print the same human-readable
judgement (per metric: baseline, candidate, change, verdict); only ``gate``
can block, and only a human opts it in:

* ``compare`` always exits 0 unless the two arms cannot be compared at all.
  It never reddens a pull request - that is #1387's rule carried into this
  epic.
* ``gate`` exits 1 on an incomparable pair or on policy violations, but its
  default ``--policy-mode warn`` reports violations without failing;
  ``--policy-mode block`` is the explicit opt-in, and ``--exit-zero`` makes
  even a blocking job report-only.
* ``report`` renders one file's records as the table a reviewer reads
  before trusting any verdict: per-arm digest, fixture state, environment,
  flags, and the phase totals the judgement would use.

Exit codes: 0 judged (or a ``warn``-mode verdict), 1 incomparable or
blocked, 2 harness error (bad file, unknown phase, mixed arms).

What an arm has to share to be judged
=====================================

Two records are only comparable when they measured the *same workload*. A
digest covers workload name, mode, server profile, phase set, fixture and
load plan; a mismatch refuses the comparison rather than averaging apples
into oranges. Environment is judged separately, against the
``environment_must_match`` keys of ``scripts/memory_regression_policy.json``:
kernel, docker, host memory total, cgroup limit, and the three agent
declarations. ``git_commit`` and hostname are deliberately *not* among them -
the candidate differs from the baseline in those by definition - while
``host_memory_total_mib`` is, because the #1613 baseline taken in the 16 GiB
agent cgroup and one taken on the 32 GiB development host are different
environments and must never be compared as if they were one. A fact one arm
records and the other omits is a *gap*: judging across a gap needs the
human flag ``--allow-environment-mismatch``, and the verdict says it judged
across one.

The agent declarations (``MRMAP_MEASURE_AGENT_CLIENT``,
``MRMAP_MEASURE_MCP_SERVICE``, ``MRMAP_MEASURE_MODEL_SERVICE``) keep the
profiling independent of any AI-agent tooling, per the epic's framework
independence rule: the measurement is valid with no agent client, MCP
service or model service present, and an arm that *ran beside* one is
labelled and refused as incomparable, not quietly averaged in. An arm that
did not declare is ``agent_free_unverified`` - a limitation to report,
never a silent "no".

Judging
===========

The policy file is the one authoritative answer to "what counts as a
regression", so no second copy of the thresholds exists in CI or in this
page. Only ``METRICS`` in the tool are judged, each with the direction that
is bad (memory up, throughput down, latency up). Per metric the verdict is
``ok`` within ``advisory_pct``, ``review`` past it, ``blocked`` past
``block_pct`` - per scope, with a default. Beyond the percentages:

* the epic's acceptance numbers (``< 3 GiB`` core, ``< 6 GiB`` full) are
  ``targets`` - budgets per mode and phase that a candidate must fit. They
  are validated, never assumed: #1613 measured the floor, and a candidate
  over budget blocks.
* ``memory.events.oom_kill`` in any phase blocks. A kernel that refused
  memory is a finding whatever the percentages say.
* arms need ``stability.min_repeats`` records each and a coefficient of
  variation under the limit, or the verdict is ``review``: a single noisy
  run is not evidence, which is why the record carries ``--repeat`` and
  ``--repeats``.
* a metric nobody could measure - PSS in an unprivileged container reads
  ``EPERM`` on ``smaps_rollup`` - is ``unavailable``, never zero, and by
  default decides nothing (``fail_on_unavailable`` is a policy decision).

For RSS and PSS the table names the *largest single consumer*, because
summing shared pages across processes counts the same physical memory
several times - the #1054 mistake.

Intentional increases
=====================

A deliberate growth is reviewed once, not per pull request:
``scripts/memory_regression_approvals.json`` is the human-owned file naming
workload/metric (and optionally mode/phase/container), the maximum approved
``ratio``, a ``reason``, a name - and ``reviewed: true``, which the tool
requires; the shipped example is inert. An entry with an ``expires`` date
stops answering afterwards, so a decision about one release cannot become a
permanent licence. Anything beyond an approval blocks again.

Measuring one arm
=================

The phases are the ones #1613 defined: ``cold-start``, ``warmed-idle``,
``api-load``, ``concurrent`` (monitoring, harvesting and update jobs
running together) and ``tests`` (targeted or full suite). Modes are the
#1614 tiers - ``core`` and ``full`` - as ``scripts/compose_profiles_smoke.py``
defines them, and the server profile distinguishes prod-like
gunicorn/uvicorn lanes from dev watchers (:ref:`http-process-profiles`),
because the two are different measurements of different questions.

1. Bring up the stack in a job-owned project (after external admission),
   in the mode under test, and seed the database from a named dump - an
   unseeded ``api-load`` measures an empty database, which #1613 already
   showed is a floor, not a workload.
2. Sample each phase: ``scripts/stack_memory_profile sample --project
   <project> --phase <phase> [--during '<workload command>'] --out runs.jsonl``.
3. For load phases, run the bench during the same window:
   ``scripts/http_process_bench.py load --arm <arm> --phase api-load
   --endpoint '/api/<...>' --requests N --concurrency C --out bench.jsonl``
   - the fixed-workload profile of #1881 is the intended source once it
   lands; until then the bench's own fixed endpoint plan is the shared
   plan, and no parallel custom HTTP generator is to be built.
4. ``record`` the arm (twice, ``--repeat 1``/``--repeat 2``, to satisfy
   stability), then ``compare``/``gate`` against the baseline arm's file.

Heavy runs - the full ``tests`` arm, ``--heavy`` task families - are
opt-in on a dedicated, admitted machine, never a per-PR requirement; the
task side already has its entry point:

.. code:: console

    scripts/task_perf_runner.sh --family harvesting.import_chunk --heavy \
        --repeats 3 --out backend/task-perf-heavy

Nothing here adds a mandatory full-stack job to every issue PR. The
judgement exists so that *when* someone measures - a release candidate, a
suspected regression, the scheduled campaign - the before/after comparison
is one command and a reviewable artifact instead of a new argument about
which numbers mean what.

Acceptance status
=================

This page ships the *mechanism*. The measurements it exists to schedule
are this issue's own open obligations, and #1623 is not complete until
they exist as measured artifacts - the offline suite proves the judgement
reproduces, it is not evidence about any live stack, and nothing here is
closed on synthetic tests.

.. list-table::
   :header-rows: 1
   :widths: auto

   * - acceptance criterion
     - state
   * - repeatable representative workloads, core and full
     - **plan delivered, runs open** - the phases and modes are defined and
       the record demands ``--repeat``/``--repeats``, but no repeated core
       or full run has been sampled with this tool yet; the only measured
       campaign remains #1613's single full-mode run in the 16 GiB agent
       cgroup
   * - CI artifacts compare baseline/candidate memory, latency, throughput
       and environment
     - **tool delivered, pair open** - ``compare``/``gate`` write the
       judgement artifact (``--out``) with those columns, yet no measured
       baseline/candidate record pair is shipped and no per-PR job runs
       them
   * - external host/agent changes excluded or flagged incomparable
     - **delivered** - the ``MRMAP_MEASURE_*`` declarations refuse an arm
       that ran beside an agent client, MCP or model service as
       incomparable, and an undeclared arm is ``agent_free_unverified``,
       never a silent "no"
   * - intentional memory increases remain reviewable
     - **delivered** - the approvals file with expiry and the ``reviewed``
       requirement; the shipped example is inert
   * - no mandatory new full-stack job on every issue PR
     - **holds** - ``gate`` defaults to ``warn`` and only a human opts it
       into blocking; the heavy arms stay opt-in on admitted machines

The measurements still owed, transferred from #1613 and the #1387 closure
audit, and independent of any AI-agent client, MCP or model service (the
existing 16 GiB agent numbers are historical comparison data, never
mandatory tooling, and never a projection standing in for a measurement):

* the **32 GiB Ubuntu development host** baseline with MrMap alone has
  never been sampled - no number in this repository describes that host;
  run the sequence above there and append the phases to
  :ref:`runtime-memory-baselines`, do not extrapolate the 16 GiB agent
  numbers onto it (:ref:`low-memory-operator-runbook` says the same). A
  run alongside OpenHands or another coding client is supplemental
  evidence, reported with host, optional agent and Docker/cgroup charges
  separately; unavailable supplemental access is a limitation to report,
  not a failure of this issue.
* **the full phase set on real data**: cold start, warmed idle, a seeded
  ``api-load`` (an unseeded one measures a floor, not a workload), the
  concurrent monitoring/harvesting/update phase, and the targeted and full
  ``tests`` arms - each in core *and* full mode, and the production
  gunicorn/uvicorn server profile measured separately from dev watchers
  (:ref:`http-process-profiles`).
* **per-container p50 and peak**, anon/private against reclaimable cache
  and shared mappings, PostgreSQL shared versus private memory,
  ``memory.events``/OOM, CPU, latency and throughput - which is what
  ``record`` aggregates; **PSS** is only present where the sampler could
  read ``smaps_rollup``, an unprivileged run documents that gap, and a
  separately authorized read-only context may fill it. Never invent PSS
  or sum shared RSS as physical memory.
* **baseline/candidate pairs** on equivalent fixtures and environments:
  none comparable exists yet, so the epic's ``< 3 GiB`` idle / ``< 6 GiB``
  normal budgets stay *targets* the policy validates against measured
  arms, not assumed facts, and the #1613 baseline is retained as its own
  environment.
* the **400k-record harvesting run** on #1396's opt-in harness has not
  been achieved; the command stands above, its output is recorded under
  ``backend/task-perf-heavy``, and a projected figure is not a measured
  400k run - no new mandatory CI load and no new runner.
* the **k6 fixed workload** (#1881) was not available when this landed;
  records carry a ``k6-unavailable`` flag rather than pretending, the
  bench's own fixed endpoint plan stays the shared plan meanwhile, and
  when the migration happens both arms are rebaselined - runs are never
  compared across the switch.

Measured artifacts and what limited them
========================================

Measurements arrive only as files, and this issue records no live-stack
artifact of its own: implementing it ran the offline suites (via
``scripts/check_repo_tooling.sh``), and **no stack was started** -
starting one on a job runner is exactly what external admission owns.
The artifacts of a real campaign therefore live where the operator's
``--out`` points - sampler JSONL, bench JSONL, one record file per arm
and mode, the verdict written by ``gate --out``, heavy task runs under
``backend/task-perf-heavy`` - and each carries its own environment
fingerprint and flags (``k6-unavailable``, ``agent_free_unverified``,
capacity notes via ``--flag``), so an artifact that cannot be compared
says why instead of being quietly averaged in.

The environment constrains which artifacts can exist: heavy runs - the
full ``tests`` arm, ``--heavy`` task families, large-corpus or 20-user
loads - need a dedicated, admitted machine with demonstrated capacity,
stay opt-in, and their timing and RAM verdicts remain advisory until
repeatability is shown. Nothing in this section makes a per-PR heavy job
mandatory; it records what has to be measured, by whom it may be
admitted, and what was honestly not measured here.
