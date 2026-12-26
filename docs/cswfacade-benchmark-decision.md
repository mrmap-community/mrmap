# Benchmarking the CSWFacade option for OGC API Records — decision record

**Status:** Recommendation, ready for maintainer decision. The benchmark
contract and its tooling are in the repository; the numbers that would close
this record do not exist yet, because the runner this was written on has no
container runtime, and the seeded tiers plus the deployment CPU/RSS samples
need one. k6 is installed there and did run the generator against a local CSW
stub, so the toolchain is executed rather than merely written — but no number
in that run describes MrMap. Nothing below is a measurement of latency.
Issue [#1906](https://github.com/mrmap-community/mrmap/issues/1906), epic
[#1904](https://github.com/mrmap-community/mrmap/issues/1904). It builds on
the measured spike of
[#1905](https://github.com/mrmap-community/mrmap/issues/1905), which is
[evaluated separately](pygeoapi-cswfacade-evaluation.md) and is not restated
here beyond what the decision consumes.

## The question, narrowed

Epic #1904 wants an OGC API — Records surface. Two ways to get one were on the
table:

| | A. pygeoapi CSWFacade in front of `/csw` | B. Minimal direct provider |
|---|---|---|
| How | A `pygeoapi` process whose CSWFacade provider answers the Records operations by acting as a CSW 2.0.2 **client** of MrMap's `/csw` | Django code inside MrMap that reads the same record sources `csw.views` reads, and serves them as Records items |
| Authorization | none of its own; one anonymous downstream identity for every caller (#1897 pending) | MrMap's own object permissions, the same guardian rules every other read path uses |
| Hops per request | two uncache downstream HTTP requests (GetCapabilities + GetRecords/GetRecordById) | none beyond the request being answered |
| Record shape | speaks only the CSW Dublin Core profile; MrMap publishes `gmd:MD_Metadata` | reads the stored documents MrMap already has |
| New dependency | `pygeoapi` and its transitive surface; `owslib`, which pygeoapi does not declare | none |
| Fits the issue's SLOs | can only be measured as a cost, never as a win (§ Why the benchmark cannot rescue A) | measured against the direct endpoint as its own regression guard |

**Recommendation: route B.** Route A is not adopted, and per the issue's own
constraint the two production variants are deliberately not both implemented.

## Why the benchmark cannot rescue A

The spike ran the actual packages — pygeoapi 0.25.0 with OWSLib 0.36.0
against MrMap at `c5aca88` — and recorded, as *measured*:

- Every `GetRecords` and `GetRecordById` **record response comes back empty
  while `numberOfRecordsMatched` is non-zero**: the facade parses
  exclusively the DC `csw:Record` profile, MrMap answers `gmd:MD_Metadata`.
  This is a shape mismatch, not a configuration gap, and it is upstream of
  any timing.
- `q`, `bbox` and `datetime` are refused by MrMap's constraint handling and
  `sortby` is silently dropped (an element-namespace mismatch in OWSLib's
  sort block).
- `GetRecordById` through the KVP binding posts a hardcoded DC
  `outputSchema`, which MrMap refuses, and the resulting `ExceptionReport`
  escapes uncaught.
- Two downstream HTTP requests per API request, GetCapabilities uncached,
  OWSLib's default 10 s timeout held inside the serving worker.
- No authorization concept at all; undeclared `owslib` dependency.

A benchmark measures how fast an endpoint answers. It cannot measure the
speed of an endpoint whose answer is empty, and a latency table over an empty
result set would be a number that means nothing. That is why
`scripts/csw_bench.py` judges correctness **before** ratios: a candidate
scenario with any correctness error fails whatever its timings say, so a
facade of this shape can never turn a pass out of an empty page.

Closing the shape mismatch would require a maintained fork of the facade with
an ISO 19139 profile (the spike's blocker 2) plus the six smaller fixes it
lists. That is a decision far beyond #1906's scope and is not implemented
here.

## What this issue delivers instead

The benchmark is retained, because route B needs exactly what it measures:
an unchanged direct `/csw` under a stated workload, with a machine-readable
gate in front of any future change to that path.

| Artifact | What it does |
|---|---|
| `scripts/csw_seed_dataset.py` | generates the three disposable tiers of the issue (`representative`, `hundred-thousand`, `five-hundred-thousand`) deterministically from `random.Random(sha256("mrmap-1906:<tier>"))`, in the realistic 70/20/10 dataset/service/application mix, with German geoportal keywords, a 2016–2025 date spread and polygons inside the German extent. Every record of a tier carries `code_space="urn:mrmap-1906:<tier>"`, which is what `purge` deletes on |
| `scripts/csw_bench.js` | one native k6 script answering both arms with identical client-visible semantics: `q`, `subject`, `bbox`, `combined`, `datetime`, `detail`, and paging at `maxRecords` 10/50/100, at 20 or 100 VUs. It draws identifiers and keywords from the seeder's manifest, so match rates are a property of the corpus, not of chance |
| `scripts/csw_bench.py` | `ingest` / `report` / `compare` / `gate` over a JSONL store (`schema: mrmap.csw-bench.v1`): normalizes k6 summaries, merges the CPU and peak RSS of the matching `stack_memory_profile` phase, joins DB query counts, and prints verdicts |
| `scripts/csw_bench_policy.json` | the one authoritative answer to "what counts as a pass" — the approved SLOs, the stability rule, and the workload shape a run must cover to count as *the* benchmark |
| `scripts/test_csw_bench.py` | 24 offline checks that hold the decision rules themselves: comparable-workload-only, correctness-before-speed, repeats, honest nulls, exit codes |
| `docs/source/development/csw-bench.rst` | the runbook: seed, run cold and warm, sample, judge |

## The measurement contract

Two numbers may be compared only under these rules; they are enforced by the
analyzer, not by convention.

- **Identical workload semantics.** The comparison key is
  `(dataset, cache, run-independent: scenario, vus, duration)`. Its SHA-256
  digest is stored with every measurement and the arm is deliberately absent
  from it, so a candidate and a baseline from different workloads are never
  averaged (the rule #1613 established for memory).
- **Both cache states, cold and warm**, as separate groups — never blended.
- **Repeats.** Fewer than `stability.min_repeats` (2) runs of a group cannot
  pass: one number of a shared runner is an anecdote. Repeats that disagree
  by more than the coefficient of variation the policy allows are reported
  `unstable` and fail.
- **Deployment cost, not only client latency.** Full client-visible latency
  comes from k6; deployment CPU seconds and peak RSS come from
  `scripts/stack_memory_profile sample --phase <scenario> --during 'k6 run
  …'`. Two arms are compared on resources only when they state the same
  environment fingerprint; otherwise the run carries an
  `environment-mismatch:<field>:<workload>` or `environment-unverified:<workload>`
  flag and forces an overall fail.
- **DB query counts are not guessed.** HTTP cannot observe them, so
  `ingest --queries` joins counts measured where they are observable, and
  `backend/tests/django/test_csw_get_records_paging.py` pins the real
  no-per-record-extra-query property (#1151) with a captured query count.
  The ratio is reported; it is not gated here, because a Django test is the
  authoritative place for it.
- **Telemetry is not bespoke.** k6 uses its native OpenTelemetry output
  (`--features=native-tracing --traces-output=otel=…`), MrMap uses the
  existing #1779 integration. No tracer is written for this benchmark.
- **An unmeasured number stays null.** A runner without k6 gets a
  `k6-unavailable` flag and nulls — the convention of
  `docs/source/development/runtime-memory-regression.rst`. Nulls are never
  invented zeros.

## The gates

From `scripts/csw_bench_policy.json`; every value is candidate-over-baseline
on the same workload digest, baseline being the direct endpoint
(`arm=baseline`), candidate being whatever is under test (`arm=facade` for a
facade run):

| Metric | Bound | Reading |
|---|---|---|
| `p50_ms` | ≤ 1.10 | median may not drift 10 % |
| `p95_ms` | ≤ 1.20 | |
| `p99_ms` | ≤ 1.25 | tail gets the most room, being the noisiest |
| `throughput` | ≥ 0.90 | a floor, not a ceiling |
| `cpu_seconds` | ≤ 1.20 | deployment cost, sampled per phase |
| `peak_rss_mib` | ≤ 1.20 | deployment cost, sampled per phase |
| correctness errors | must be 0 | hard, ahead of every ratio |

Latency, CPU and RSS are ceilings: an arm that is *faster* than the baseline
is reported as such, not punished. The gate ships in **warn** mode
(`reviewed: false`, `block: false`) per epic #1387's standing decision — a
first report never reddens a pull request. `--policy-mode block` overrides
per invocation without editing the file; making `block: true` authoritative
is a human decision about numbers a human has read.

## What was verified here, and what was not

Measured on this runner:

- the 24 offline checks of `scripts/test_csw_bench.py` pass — they generate
  summaries and sampler reports and drive the whole loop from two arms to a
  verdict, so the decision rules are executable facts, not intentions;
- `scripts/csw_seed_dataset.py manifest` produces, deterministically and per
  record, the identifiers, keywords, dates and bboxes the workload asks for,
  the correct mix boundaries, and an `xml_backup` that parses;
- both Python tools compile and the seeder refuses to run outside a
  job-owned stack (`RUNNING_IN_CONTAINER=yes`), so it cannot touch a
  production deployment by accident;
- `scripts/csw_bench.js` runs under k6 v2.4.0 — against a local CSW KVP stub,
  with the manifest of the representative tier — and emits one
  `mrmap.csw-bench.v1` line per scenario. Feeding those files through
  `ingest`, `report`, `compare` and `gate` produced the real ratio verdicts,
  the `candidate-incorrect` reason for a stub that returned one record too
  many, the `block` exit code and every `workload-missing` flag. Those
  latencies describe a stub and a two-VU run, so they are evidence that the
  contract holds, not evidence about either arm.

**Not measured, and not claimed:** any p50/p95/p99, any throughput, any CPU
or RSS figure, any PostgreSQL timing at 100 000 or 500 000 records. Those
require the stack, and the runbook is the only sanctioned way to produce
them. Until they exist, this record is a recommendation with a toolchain, not
a benchmark result.

## What a maintainer is asked to decide

1. **Adopt route B** (minimal direct provider inside MrMap, under MrMap's own
   authorization) as the OGC API Records path of epic #1904 — or keep route A
   alive, which requires accepting a maintained pygeoapi fork (§ Why the
   benchmark cannot rescue A).
2. **Confirm the SLO bounds** in `scripts/csw_bench_policy.json` as the
   contract future Records work is measured against, and set
   `reviewed`/`block` when it has read a real run.
3. If route B is adopted, decide where its items are served from (a new
   `registry/ows_lib/records` surface beside the CSW builder, reusing the
   merged-CTE query of #1151) before code is written — that is an architecture
   question, not an implementation detail.

## Reproducing

The full procedure is the runbook,
`docs/source/development/csw-bench.rst`. Its shortest honest form, from the
repository root on a host with the stack:

```console
# inside the job-owned stack, never against production
python3 scripts/csw_seed_dataset.py seed --dataset representative \
    --emit-ids /tmp/manifest.json
# per arm, per cache state, per repeat: k6 under the sampler
python3 scripts/stack_memory_profile sample --project "$COMPOSE_PROJECT_NAME" \
    --phase q-warm --during 'k6 run --features=native-tracing \
    --traces-output=otel=http://localhost:4318 -e ARM=baseline \
    -e MANIFEST=/tmp/manifest.json -e DATASET=representative -e CACHE=warm \
    -e RUN=r1 -e VUS=20 scripts/csw_bench.js' \
    --out /tmp/samples.jsonl
python3 scripts/csw_bench.py ingest --summary /tmp/baseline.jsonl \
    --samples /tmp/samples.jsonl --arm baseline --dataset representative \
    --run r1 --out /tmp/measures.jsonl
python3 scripts/csw_bench.py gate --store /tmp/measures.jsonl \
    --baseline baseline --candidate facade --require-workload \
    --json /tmp/verdict.json
```

## References

- `docs/pygeoapi-cswfacade-evaluation.md` — the measured #1905 spike this
  record consumes; every "measured" claim above is sourced there.
- `docs/source/development/csw-bench.rst` — the runbook.
- `docs/source/development/runtime-memory-regression.rst` — the
  unavailable-never-zero disclosure convention this tool inherits.
- `docs/architecture/decisions/ADR-0003-low-overhead-observability.md` — the
  observability contract the k6 and MrMap spans are read against.
- OGC API — Records 1.0 (OGC 20-004r1); OGC CSW 2.0.2 (OGC 07-066r1).
