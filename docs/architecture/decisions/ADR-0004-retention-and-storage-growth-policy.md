# ADR-0004: Retention and storage growth policy

**Status:** Proposed

**Date:** 2026-12-16

**Issue:** [#1498](https://github.com/mrmap-community/mrmap/issues/1498),
epic [#1497](https://github.com/mrmap-community/mrmap/issues/1497)

**Source baseline:** `c5aca88e3c16cf8694a4c27fe5f765cdf893c8d0` (`develop`)

**Evidence:** the retention and storage inventory
{doc}`docs/source/development/retention-storage-inventory.md </development/retention-storage-inventory>`
and the storage baseline operator runbook
{doc}`docs/source/administration/storage-baseline-operator-runbook.rst </administration/storage-baseline-operator-runbook>`,
both written by this record.

## Context

Epic #1497 asks that a Mr.Map deployment stops growing without limit. The
platform has a great deal of retention behaviour already, and none of it is
central: age and count bounds exist for the capacity telemetry of #1299, the
background process records of #1379, the operational incidents of #1360, the
slow request dumps of #1390 and the harvesting temporaries of #1237, each with
its own setting, its own periodic task, its own `0` and its own idea of what a
`0` means. The writers which have no bound at all — the security proxy logs,
monitoring runs and results, harvesting runs, decided update jobs, the audit
history, expired tokens and sessions — are the ones which actually decide where
a deployment ends up.

What the epic does **not** have yet is a measurement. The repository has never
recorded the size of its own persistence, in any environment. The only measured
figure anywhere in its history is the one #1295 had to work with: about 849 000
files and 24.4 GB in one media volume. Every statement in this record about what
grows is therefore derived from the code which writes it, and is labelled as
such; nothing here is a measured growth rate, and no deployment was touched to
produce this document.

One earlier attempt matters to how this record is read. PR #1738 answered the
same issue with an application-side storage reader: a `StorageSizeReader`
abstraction, an exporter, a CLI and a size endpoint. It was closed unmerged. The
objection was not that those parts were wrong but that they came before the
evidence — a tool which reports sizes had no baseline to be checked against, and
it re-implemented, in application code, measurements that PostgreSQL and
coreutils already answer exactly. This record keeps the useful evidence from
that attempt and drops its code.

Three facts shape every decision below:

- **The sizes are not one number.** Logical bytes of stored values, allocated
  relation size including TOAST and indexes, space which is free but not returned
  to the operating system, write-ahead log, and what the filesystem still holds
  for deleted-but-open files answer different questions, and no two of them add
  up to a total. A policy written against the wrong one deletes the wrong data.
- **A deletion is a reference problem before it is a size problem.** `FileField`
  names, foreign keys, `PROTECT`-ed users, simple-history rollback, the
  aggregations behind `registry/views/statistical.py` and the CSV export of
  #1294 all read rows that a naive sweep would take away.
- **A sweep which cannot say what it kept is a risk, not a feature.** The
  observability gates of epic #1775 already refuse to retire a signal whose
  consumer is unmapped; the same standard applies to data nobody has counted.

## Decision

### D1 — Evidence comes before deletion, and the evidence is operator-side

No new automatic deletion may be introduced into the application for any family
in the inventory until a baseline of that family exists in a representative
deployment, taken with the commands of the runbook, twice, in the same shape.
This phase ships documentation and that runbook only: no storage reader, no
size endpoint, no exporter, no CLI, no monitoring code, no new dependency.

Measuring is done with what is already there. PostgreSQL answers
`pg_database_size`, `pg_total_relation_size`, `pg_table_size`,
`pg_indexes_size` and `pg_stat_user_tables` exactly, at a cost which is a
catalog lookup or a stat read; `du`, `df` and `df -i` answer mounted storage. An
application reader adds a code path, an authentication surface and a failure
mode to obtain a worse version of the same answer. A reader earns its place only
when something must act on the numbers from inside the request cycle, and that
is #1499's decision to make, not this one's.

`SELECT count(*)` on a large table is not a cheap read-only function and is not
part of the baseline; row counts come from the catalog estimates, and a precise
count needs an operator's explicit decision.

### D2 — Unknown is a value, zero is not

Any reporting of storage state, in a document, a log line, a command's output or
a future endpoint, must distinguish *measured* from *unavailable* and give the
reason — a missing program, an unreadable root, a remote mount, a statement or
overall timeout. Unavailable is never reported as `0`, and a partial answer is
never presented as a complete one. The same rule covers statistics: a table
which `pg_stat_user_tables` has no row for has unknown size and activity, not an
empty one, and `reltuples = -1` means never analyzed.

`df` is a filesystem-wide answer: its inode columns describe the whole
filesystem, never one prefix, so a prefix's file count is counted or it is
unknown.

### D3 — Nothing destructive is on by default, and no `0` changes meaning

Any policy added later is **disabled by default and operator opt-in**, with an
explicit setting per family, following the naming of the existing
`*_RETENTION_DAYS` knobs, and no migration which deletes data. Where a family
already has a bound, the change is to its default at most, and only with a
measurement to justify it.

The meaning of an existing `0` is part of the interface and is not redefined:
for the age and count bounds of the capacity telemetry, the probe responses and
the slow request dumps, `0` disables that one bound while the other keeps
working; for the background processes and incidents, it keeps everything which
has no other claimant; and `MRMAP_HARVEST_TEMP_FILE_RETENTION_DAYS = 0` does not
mean "keep" at all but "take the temporaries with the run which produced them",
the minimum rather than the absence of a bound. A new setting must say which of
these it follows.

Deletion is bounded by age **and** count wherever the row shape allows both, as
the capacity telemetry does, because an age bound alone does not stop a burst and
a count bound alone does not stop a quiet deployment from holding years.

### D4 — Candidates and their gates

The inventory decides *what* could be bounded; this table is the record of what
may not be decided without the named evidence or the named maintainer answer.
Nothing in the last column is settled by this record.

| Family | Candidate | Gate which must close first |
| --- | --- | --- |
| R1 — security proxy request/response/analysis logs and their body files | Age and count bound, per-tenant floor, file-side deletion with the row | Privacy decision on how long proxied payloads may be kept at all; an answer for `user`'s `PROTECT` and for deleting a user with logs; an index decision (there is no date index today) |
| R2 — monitoring runs, results and `system_celerytaskattempt` | Nothing on runs and results; a tighter default for the attempts table only after a baseline | The attempts table is already age- and count-bounded, so it is not a growth finding; the runs only carry the composite `(setting, -date_created)` index which serves the "newest run" read of the alerts, no result table indexes its date at all, and `OperationalIncident` cascades from the run it was raised for |
| R5 — background process records and their log files | Keep as is | Already age-bounded and file-side handled; any change collides with the reaper's liveness rules and the in-progress exclusion |
| R8 — decided update jobs | Age bound for decided jobs only | `LayerMapping` and `FeatureTypeMapping` name the concrete job with `CASCADE`, so the per-element review record goes with it; `OperationalIncident` does too; a job awaiting review is not old, it is current. #1505 registered the candidate as a preview-only policy and answers the last clause with guards of the model itself — a run awaiting review, resume or the metadata step of #1274 never ages out, and the newest runs of a service stay — so what remains is the operator's opt-in and how long a deployment wants to answer "why did this service change" |
| R9 — harvesting jobs, logs and `HarvestedMetadataRelation` | Age bound for terminal jobs, with the files of F12 collected first | `registry/views/statistical.py` aggregates over the relations, and the completeness accounting of #903 reads them; the snapshot semantics of #903 must be satisfied by whatever is kept; `OperationalIncident` cascades from the job |
| R10 — simple-history tables | **No candidate.** Not a disk decision | An audit, privacy and legal decision which the maintainers own; needs its own issue and its own record |
| R11 — expired Knox tokens | Delete long-expired tokens, batched | Confirm the index on `expiry_date`; decide the grace period; keep `TOKEN_LIMIT_PER_USER` semantics intact |
| R12 — `django_session` | Keep as is | `SESSION_SAVE_EVERY_REQUEST` keeps an active session's expiry current, so the table is already age-bounded by the cookie lifetime |
| F5 / F11 — superseded document backups and replaced previews | Orphan removal, storage side | Measurement: whether the storage actually spread copies, and the fact that both prefixes are public media the frontend opens |
| F6 — deleted records' media trees | Orphan removal | F5's deletion gap must be settled first, or the sweep deletes files a row still names |

### D5 — Coverage and observability gates

A sweep which removes rows another feature reads is a behavior change, and the
platform's chart and export coverage of epic #1775 must still pass with it
enabled before it can be on by default anywhere: the statistics endpoints of
#857 (which are aggregations over the audit records and over harvested
relations), the history screens, the operational CSV export of #1294, and the
monitoring screens. Concretely: a candidate may not go beyond the age it can
justify in front of the feature that reads it, and its tests must include the
reader's test, not only its own.

The observability drain may not retire the retention sweeps themselves. Rows H6
and D3 of the observability inventory
{doc}`docs/source/development/observability-inventory.md </development/observability-inventory>`
keep the dump
deletion and the attempt-table sweep alive through that migration; a retention
change may not quietly make one of them unreachable.

### D6 — Privacy and audit boundary

Sensitive content is treated differently from bulk content, and the difference is
a decision rather than an implementation detail:

- The security proxy logs (R1/F2) hold proxied request and response payloads.
  They are the only unbounded writer of content whose retention is somebody
  else's secret, so they carry both a disk finding and a privacy finding, and any
  report about them names counts and bytes only — never file names, paths or
  record identifiers.
- The guarded media prefixes (`logs`, `ext_auth_keys`, `security_proxy/logs`,
  `temporary_md_metadata_file`) must not appear with their contents in any
  artifact shared with a maintainer, an issue or a third party.
- History (R10) is the accountability record of the platform. Keeping it is the
  default; removing it needs a named human decision about audit and privacy
  obligations, and is out of scope for the epic as approved.
- User deletion is a retention question the platform has not answered: R1 pins
  users with `PROTECT`, so "delete a user and everything about them" is not
  currently possible, which is a finding for this epic and not for the access
  model to fix by accident.

### D7 — Index, migration and execution constraints

Every sweep in the codebase deletes in small batches inside a transaction with
an advisory lock, ordered by a date column, and that shape is required, not
incidental: it keeps row locks short and makes a sweep restartable.

Before any new sweep is written, its `WHERE` and `ORDER BY` columns must be
checked against `pg_indexes` in a real deployment. Some candidates are already
indexed for a windowed delete — the harvesting jobs index `date_created`,
`done_at` and `(service, -date_created)` — and several are not: the security
proxy logs have no index on `timestamp`, no probe result table indexes its date,
and `registry_harvestinglog.timestamp` is unindexed. An unindexed sweep would
scan the table it is trying to shrink; the index comes first, as
`CREATE INDEX CONCURRENTLY`, outside a transaction, in its own migration, during
a maintenance window. An index is not free — it is written to on every insert and
it consumes the space this epic is trying to reclaim — so an index exists only
for a sweep which is actually enabled.

No retention change may run as a data migration, and no migration may delete
files. A sweep only ever runs from a periodic task on the beat worker, never
from a web worker or at startup.

### D8 — Overlap with existing work

This record deliberately leaves the named work untouched, and a change here which
touches any of it is out of scope:

| Work | Relationship |
| --- | --- |
| #1499 (epic #1497) | Owns implementation: policies, settings, tasks, tests, rollout. This record constrains it; it does not implement it. |
| #1775 / #1776 (observability) | Independent drain. Shares the "no consumer unmapped" standard and the two sweeps it must not retire. |
| #1528 (ETF retirement gate) | Retiring the conformity tables removed a whole family of growth from the picture and must not be reopened by a retention change. |
| #1237 / #1295 (harvesting temporaries) | The only measured storage incident in the repository's history and the source of the guarded-prefix rules. |
| #1294 (operational CSV export) | A reader of rows any sweep may delete; part of D5's coverage gate. |
| #903 (harvest snapshots) | Reads harvested relations for completeness accounting; part of R9's gate. |
| #1234 / #1457 (backups) | Backups are how a wrong retention decision is undone. No retention policy substitutes for them, and no retention change may weaken them. |

## Validation

A later change which claims to honour this record must produce:

1. **A baseline pair.** Two comparable readings of the affected family, from the
   runbook's catalog queries and the same `du`/`df` commands, with the deployment
   shape, command version and collection time named. A growth claim without two
   samples is invalid, and an unmeasured family may not receive a policy.
2. **Measured effect.** Before and after bytes for the family under the new
   policy, from the same query, plus the wall time of one sweep and the row count
   it kept.
3. **Reference integrity.** A test that the named readers still answer after the
   sweep: the statistics endpoints, the history screens, the CSV export, and the
   foreign keys which must survive or cascade deliberately. The fixture table of
   the inventory, under "Representative fixture and expected deletion behaviour",
   is the starting set; a candidate adds its own row before it is merged. Each
   sweep additionally needs a test which fails when the sweep itself is removed —
   an assertion which passes with the task disabled is not evidence that the task
   works — and a test at the reader boundary which consumes the family, not only
   at the task which deletes it.
4. **Default-off proof.** A test that a fresh instance purges nothing under the
   new policy, and that a periodic task a human disabled in the admin stays
   disabled across an upgrade — no code path may recreate it.
5. **Zero and unavailable semantics.** Tests for the `0` of each new setting in
   the direction it actually means, and for an unavailable measurement reporting
   a reason rather than `0`.
6. **No report leak.** A test that a report about a guarded prefix names counts
   and bytes only.
7. **No new application reader** unless #1499 shows the request cycle needs one,
   and then with the same unavailable-never-zero and timeout rules.

The baseline of the day this record was written is deliberately empty of
measurements: no representative deployment was available, so this record's own
contribution is the commands and the inventory, and the absence is stated rather
than filled in.

## Consequences

**Becomes possible**

- An operator can answer "where is the space, and what of it is ours" with
  commands they can audit, on a host the platform does not own, without
  installing anything.
- Every future retention change arrives with a before-and-after measurement and
  a named reader it must not break, instead of an intuition about what is old.
- The two findings which are genuinely urgent — the security proxy logs and the
  four unbounded row families — are separated from the merely large ones, so
  review effort goes where the risk is.

**Becomes harder**

- Shipping a retention feature as a side effect of another change. A sweep needs
  its baseline, its index and its reader tests first.
- Reporting a size casually. Anything which cannot measure must say so, which
  rules out the convenient `0`.
- Reusing the rejected approach: an application-side size reader now needs the
  justification of D1, not a re-implementation.

**Accepted risks**

- Without a reader, growth is not visible inside the product. It stays an
  operator practice until #1499 decides otherwise.
- Several families keep growing while their gates are open, R1 above all. Naming
  the risk is not the same as bounding it, and this record does not pretend
  otherwise.
- History stays unbounded by design, so a long-lived deployment's audit trail can
  outgrow everything this epic bounds.
- The media-side leak family (F5, F11, F12) is described from code and may turn out
  not to happen; the baseline answers that, and until it does the finding is a
  hypothesis with a measurement attached.

## Implementation

This record changes documentation only: the inventory, this ADR and the runbook
are its whole diff. It adds no settings, no tasks, no models, no migrations, no
scripts and no endpoints, and it was produced without running anything against a
deployment.

#1499 implements the parts whose gates this record leaves open, in the risk order
of the inventory, each as its own independently reviewable change. The R1 privacy
question, the R10 audit question, R8's review-record boundary and R9's snapshot
completeness are maintainer decisions and are recorded here as gates rather than
answered.
