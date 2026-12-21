.. _csw-bench:

===============================================
CSW benchmark: the CSWFacade comparison (#1906)
===============================================

Epic `#1904 <https://github.com/mrmap-community/mrmap/issues/1904>`_ asks for
an OGC API — Records surface; issue
`#1906 <https://github.com/mrmap-community/mrmap/issues/1906>`_ decides how it
is served by measuring a candidate against MrMap's own ``/csw`` under one
stated workload. This page is the runbook for that measurement. The reasoning
is in the decision record ``docs/cswfacade-benchmark-decision.md``; the
measured spike it rests on is
:doc:`../design/pygeoapi-cswfacade-evaluation` — neither is restated here.

**What is delivered and what is owed.** The tools, the workload, the seeded
datasets and the gates are in the repository, and the 24 offline checks of
``scripts/test_csw_bench.py`` prove the *judgement* reproduces without a
stack. ``scripts/csw_bench.js`` was additionally executed under k6 v2.4.0
against a local CSW stub, so the generator and the JSONL contract between it
and the analyzer are demonstrated rather than assumed. **No latency,
throughput, CPU or RSS figure of a real deployment has been measured with them
yet** — the implementing runner had no container runtime. A run on an admitted
machine owes the numbers; until then every artifact this page produces reads
its gaps by name (see `Disclosures`_).

Prerequisites
=============

* a **job-owned Compose stack** on an admitted machine, never a production
  deployment. The seeder refuses to run outside one (it requires
  ``RUNNING_IN_CONTAINER=yes``), which is the guard, not a formality.
* **k6 on the host.** k6 is a load generator; it runs where the driver sits
  and hits the stack's exposed port. It is not a service in the stack and is
  not installed by this repository. Where it is missing, run what you have and
  let the analyzer say ``k6-unavailable`` — the convention of
  :ref:`runtime-memory-regression`. Never substitute a hand-rolled loop:
  percentiles from an ad-hoc client are not the same measurement.
* the **sampler** of :ref:`runtime-memory-baselines`
  (``scripts/stack_memory_profile``) for deployment CPU and RSS, and
  ``docker``/``cgroup`` read access for it.
* optionally a **collector** for OpenTelemetry (the ``otel`` HTTP receiver,
  e.g. ``http://localhost:4318``). Tracing is k6's native output plus MrMap's
  existing integration (:ref:`observability-integration`); this benchmark adds
  no tracer of its own.

Checking the toolchain before a stack is spent
===============================================

k6 is a host tool and the analyzer is plain Python, so the generator and the
JSONL contract between the two can be exercised before a stack slot is used.
Any local HTTP server answering the two operations is enough: ``GetRecords``
with a ``SearchResults`` element whose ``numberOfRecordsMatched`` and
``numberOfRecordsReturned`` agree with the requested page (a mismatch is a
correctness error, not a pass), and ``GetRecordById`` with a document
containing ``gmd:MD_Metadata`` and no ``ExceptionReport``. The manifest is the
host-side one, which needs no database:

.. code-block:: console

    $ python3 scripts/csw_seed_dataset.py manifest \
        --dataset representative > /tmp/manifest.json
    $ k6 run --quiet \
        -e ARM=baseline -e BASE_URL=http://127.0.0.1:8099 \
        -e MANIFEST=/tmp/manifest.json -e DATASET=representative \
        -e CACHE=warm -e RUN=toolchain-check \
        -e VUS=2 -e DURATION=2s \
        -e SCENARIOS=q,detail -e SUMMARY_OUT=/tmp/summary.jsonl \
        scripts/csw_bench.js

``SUMMARY_OUT`` then holds one ``mrmap.csw-bench.v1`` line per scenario, which
``ingest`` and ``report`` consume exactly as in step 4. The percentiles of such
a run describe the stub and two VUs — they show that the workload is emitted,
tagged per scenario and read back, and say nothing about either arm.

1. Seed a disposable tier
=========================

Three tiers, deterministic per name — the same records in the same order on
every run, generated from ``random.Random(sha256("mrmap-1906:<tier>"))``:

.. list-table::
   :header-rows: 1
   :widths: auto

   * - tier
     - records
     - for
   * - ``representative``
     - 2 000
     - the small mixed corpus of a real deployment; where per-record cost is
       still visible
   * - ``hundred-thousand``
     - 100 000
     - the merged-CTE plan of #1151 under a real corpus
   * - ``five-hundred-thousand``
     - 500 000
     - the order the live defect of #1151 was seen at

Inside the container of the stack:

.. code:: console

    docker compose -p "$COMPOSE_PROJECT_NAME" exec worker \
        python3 scripts/csw_seed_dataset.py seed --dataset representative \
        --emit-ids /tmp/manifest.json

The seed **purges the same name first**, so it is idempotent, and prints a
summary with the write time it took (``seconds``) — record that number, it is
the only measured figure the seeding step produces. At 100 000 and 500 000
records the bulk of the wall time is the stored-document write, not the
``INSERT``: the plain ORM path is kept on purpose, including the
``search_vector`` triggers, because a seed that bypassed them would not be the
corpus the endpoint reads. Budget accordingly and report what you measured
rather than a projection.

Every record of a tier carries ``code_space="urn:mrmap-1906:<tier>"``, which
is what makes the tier disposable. The keyword records which the ``subject``
filter of the run joins, and the many-to-many links that connect them to the
records, are written with the records from one vocabulary; the manifest hands
the very same list to k6, so a filter scenario can never quietly measure an
empty result set, and ``keywords_list`` is left to the database trigger which
derives it from those links. The geometry is written as ``MultiPolygon``,
which is the type of the ``bounding_geometry`` column — a plain ``Polygon``
GeoJSON is rejected on insert:

.. code:: console

    docker compose -p "$COMPOSE_PROJECT_NAME" exec worker \
        python3 scripts/csw_seed_dataset.py purge --dataset representative

``manifest`` (``--emit-ids`` above, or ``manifest --dataset <tier>``) is what
makes the two arms comparable: it lists the identifiers, keywords, dates and
bboxes the workload draws from, so ``q``, ``subject``, ``bbox``, ``datetime``
and ``detail`` ask for values that are *known to exist* and the match rate is
a property of the corpus, not of chance.

2. Generate the load, per arm and per state
===========================================

One script, both arms — the direct endpoint as ``baseline``, whatever is under
test as ``facade`` — so identical client-visible semantics are structural
rather than a promise:

.. code:: console

    k6 run --features=native-tracing \
        -e K6_TRACES_OUTPUT=otel=http://localhost:4318 \
        -e ARM=baseline -e BASE_URL=http://localhost:8000 \
        -e CSW_PATH=/csw \
        -e MANIFEST=/tmp/manifest.json \
        -e DATASET=representative -e CACHE=warm -e RUN=r1 \
        -e VUS=20 -e DURATION=30s \
        -e SUMMARY_OUT=runs/baseline-warm-r1.jsonl \
        -e MRMAP_GIT_COMMIT="$MRMAP_GIT_COMMIT" \
        -e MRMAP_COMPOSE_PROJECT="$COMPOSE_PROJECT_NAME" \
        scripts/csw_bench.js

The scenario set is the one the acceptance criteria name: ``q``, ``subject``,
``bbox``, ``combined`` (bbox + keyword + type), ``datetime``, ``detail``
(``GetRecordById`` with the full stored document) and ``paging_10``,
``paging_50``, ``paging_100`` — each paging scenario asks a page from the
front and a deep page through the merged sources, because the defect class of
#1151 is depth, not page size.

The matrix is fixed, and ``gate --require-workload`` checks that it was run:

* **both arms**;
* **cold and warm** as separate groups, never blended — cold is the first run
  after a restart of the stack's application and database containers (nothing
  in the DB shared buffers, nothing in an application-level cache), warm is any
  run after that;
* **two repeats** per group (``--run r1``/``--run r2``) — the policy's
  ``min_repeats``; one number of a shared runner is an anecdote;
* **20 and 100 VUs**;
* **all three tiers**.

``handleSummary`` writes one JSONL line per scenario
(``schema: mrmap.csw-bench.v1``) with p50/p95/p99, mean, request count, error
rate, mean response size, the correctness-error counter, the ``telemetry``
label and the environment fingerprint. When k6 did not run it writes nothing
at all, which the analyzer reads as a gap rather than as a zero.

3. Sample the deployment during the same window
===============================================

Client latency alone cannot answer "at what CPU and RSS cost". Sample each
phase around the k6 process, and name the phase
``<scenario>-<cache>`` so the analyzer can join the sample to the measurement
of exactly that scenario in exactly that cache state:

.. code:: console

    scripts/stack_memory_profile sample --project "$COMPOSE_PROJECT_NAME" \
        --phase q-warm --interval 1 \
        --during 'k6 run … scripts/csw_bench.js' \
        --out runs/samples-baseline-warm-r1.jsonl

One file per (arm, cache, run), one phase per scenario. The analyzer merges
``cpu_usage_usec_delta`` and the process ``vmrss_peak`` into the matching
measurement — the honest RSS, not the cgroup peak, which also counts page
cache; it falls back to the latter only where no process was sampled. A sample
that matches no measurement becomes a ``sample-unmatched`` flag instead of
being averaged somewhere it does not belong.

Which containers count for the arm is an explicit choice, because sampling the
database and the queue along with the web workers measures the stack, not the
endpoint: ``--containers worker`` names the web lanes. State which you chose.

4. Join the query counts, from the tests that own them
======================================================

Per-request database query counts are **not observable from HTTP**, so nothing
here estimates them. They come from
``backend/tests/django/test_csw_get_records_paging.py``, which pins with
``CaptureQueriesContext`` — no mocking — that a page is one query over the
three record sources whatever its depth, and that no per-record query
multiplies with the page size (#1151). Run them on the same checkout that
served the load and pass the counts through:

.. code:: console

    python3 backend/manage.py test tests.django.test_csw_get_records_paging -v 2
    python3 scripts/csw_bench.py ingest … \
        --queries '{"q": 5, "paging_100": 5, "detail": 3}'

The numbers in that line are the shape of the input, not a claim: use the ones
the run of the test gives you. The analyzer *reports* the candidate-over-
baseline ratio of ``queries_mean`` and deliberately does **not** gate on it —
the parity property belongs to the Django test, where it is observable, and a
second copy of the rule in the analyzer would be a second authority.

5. Judge it
===========

Run ``ingest`` once per k6 run — the resource join matches a sample to the
measurement of the same run, so a run's summary and its samples belong to one
invocation. The identity is written twice — by k6 into the summary, by these
flags into the store — so a summary whose ``ARM``/``DATASET``/``RUN`` differ
from the declared flags is refused rather than filed beside the real rows:

.. code:: console

    python3 scripts/csw_bench.py ingest \
        --summary runs/baseline-warm-r1.jsonl \
        --samples runs/samples-baseline-warm-r1.jsonl --containers worker \
        --arm baseline --dataset representative --run r1 \
        --env '{"git_commit": "...", "kernel": "...", "project": "..."}' \
        --out runs/measures.jsonl

Then:

.. code:: console

    python3 scripts/csw_bench.py report --store runs/measures.jsonl
    python3 scripts/csw_bench.py compare --store runs/measures.jsonl \
        --baseline baseline --candidate facade
    python3 scripts/csw_bench.py gate    --store runs/measures.jsonl \
        --baseline baseline --candidate facade \
        --require-workload --json runs/verdict.json

``report`` prints one line per arm and workload — the median across repeats
with the coefficient of variation and the sample count, so a spread is visible
rather than smoothed away. ``compare`` prints candidate-over-baseline ratios
per metric for one shared workload digest. ``gate`` applies
``scripts/csw_bench_policy.json``:

.. list-table::
   :header-rows: 1
   :widths: auto

   * - metric
     - bound
     - reading
   * - ``p50_ms``
     - ≤ 1.10
     - median may not drift 10 %
   * - ``p95_ms``
     - ≤ 1.20
     -
   * - ``p99_ms``
     - ≤ 1.25
     - the tail gets the most room, being the noisiest
   * - ``throughput``
     - ≥ 0.90
     - a floor, not a ceiling
   * - ``cpu_seconds``, ``peak_rss_mib``
     - ≤ 1.20
     - deployment cost, per sampled phase
   * - correctness errors
     - must be 0
     - hard, ahead of every ratio

Two invocations matter. ``--require-workload`` is the one behind the decision
record: it turns every policy-named scenario, VU level and dataset tier that
was never measured on both arms into a ``workload-missing`` flag, so a partial
exploration cannot read as *the* benchmark. The plain ``gate`` leaves that open
on purpose. ``--policy-mode block`` makes the exit code mean something without
editing the policy; the shipped policy is ``warn`` (``reviewed: false``,
``block: false``) per epic #1387, so a first report never reddens a pull
request. Flipping ``block: true`` is a human decision about numbers a human has
read.

Disclosures
===========

Every gap has a name, and none of them is a zero:

.. list-table::
   :header-rows: 1
   :widths: auto

   * - flag / status
     - what it means
   * - ``k6-unavailable``
     - the summary of that arm and run was never written; its latency and
       throughput stay null
   * - ``sample-unmatched:<scenario>/<phase>``
     - a sampled phase matched no measurement — check that the phase is named
       ``<scenario>-<cache>`` and that the sample went to the same
       ``--arm``/``--run`` as the ingest
   * - ``environment-mismatch:<field>:<workload>``
     - the two arms state a different value for the same host/commit
       fingerprint field; CPU and RSS across the two are not a comparison
   * - ``environment-unverified:<workload>``
     - neither arm named its deployment; the latency stands, the resource
       verdict does not
   * - ``missing-baseline:<workload>`` / ``missing-candidate:<workload>``
     - one arm never ran that workload
   * - ``workload-missing:<axis>=<value>``
     - with ``--require-workload``: that scenario, VU level or tier is missing
       from the benchmark
   * - ``no-comparable-workload``
     - the verdict status when nothing at all could be compared — never
       ``pass``

A store whose files exist but are corrupt, or a store that does not exist, is
a hard error: a broken artifact must not degrade into an empty one.

Telemetry
=========

k6 speaks OpenTelemetry natively; there is no bespoke tracer in this
benchmark:

.. code:: console

    k6 run --features=native-tracing \
        --traces-output=otel=http://localhost:4318 … scripts/csw_bench.js

``telemetry: otel`` on a measurement line records that the flags were set; the
label comes from ``K6_TRACES_OUTPUT``, so set it as an environment variable
(``-e K6_TRACES_OUTPUT=otel=http://localhost:4318``) rather than only as the
CLI flag, which the script cannot see. ``tracesOutput`` is not a script option
and k6 warns when one exports it. The
label is a disclosure about the run, not a substitute for reading the spans.
It is not proof that spans arrived either: k6 logs an unreachable collector
and still exits 0 with that label, so confirm the receiver before the run
series, not after. On the server side the spans are the existing #1779
integration (``MRMAP_OTEL_ENABLED``, :ref:`observability-integration`), which
is what makes a client-side tail explainable as database time versus template
time. Pair the two on one collector and one time base; a benchmark run whose
spans come from different clocks cannot be reconciled afterwards.

Acceptance status
=================

.. list-table::
   :header-rows: 1
   :widths: auto

   * - acceptance criterion
     - state
   * - deterministic disposable seed datasets (representative, 100k, 500k)
     - **delivered** — generated from the tier name, disposable by
       ``code_space``, mix and geometry covered by the offline checks
   * - comparable workload semantics between arms
     - **delivered** — one script, one manifest, the digest excludes the arm,
       and two arms of different workloads are never averaged
   * - the named scenarios and page sizes at 20 and 100 VUs
     - **delivered as plan** — implemented in the script and required by
       ``--require-workload``; the script was run at 2 VUs over three
       scenarios against a stub, never at the named load levels on a stack
   * - client-visible latency plus deployment CPU/RSS
     - **tool delivered, runs open** — k6 percentiles demonstrated against a
       stub, sampler CPU/RSS joined per phase as the offline checks drive it
       with a report in the sampler's schema; no deployment figure measured
       with this tooling yet
   * - cold, warm and repeated runs with variance
     - **rule delivered, runs open** — ``min_repeats`` and the variation limit
       are gates; nothing has been repeated yet
   * - no per-record extra queries
     - **pinned elsewhere** — ``CaptureQueriesContext`` in
       ``backend/tests/django/test_csw_get_records_paging.py``, reported not
       gated by the analyzer
   * - SLO gates (110 / 120 / 125 %, throughput ≥ 90 %, CPU/RSS ≤ 120 %)
     - **delivered** — the policy file is the one authority, warn until a
       human reviews it
   * - decision record, one production variant
     - **recommendation delivered** — route B (a minimal direct provider) in
       ``docs/cswfacade-benchmark-decision.md``; the facade is not adopted and
       both variants are deliberately not implemented

References
==========

* ``docs/cswfacade-benchmark-decision.md`` — what may be concluded from a run.
* ``docs/pygeoapi-cswfacade-evaluation.md`` — the measured #1905 spike.
* ``scripts/csw_seed_dataset.py``, ``scripts/csw_bench.js``,
  ``scripts/csw_bench.py``, ``scripts/csw_bench_policy.json``,
  ``scripts/test_csw_bench.py``.
* :ref:`runtime-memory-regression` — the sampler, the repeats rule and the
  unavailable-never-zero convention.
* :ref:`observability-integration` — the server-side spans.
