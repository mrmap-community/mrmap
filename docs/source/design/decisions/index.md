(decision-records)=

# Architecture decisions

The records of decisions that shaped the system, rendered from
``docs/architecture/decisions/``. A record is a historical document: once
accepted it is not edited in place, only succeeded by a record that supersedes
it, so reading one tells you what was known and chosen at the time - not
necessarily what is true today. The numbering, status and supersession
conventions are in ``docs/architecture/decisions/README.md``.

| Record | What it decided |
| --- | --- |
| ADR-0001-autonomous-documentation-architecture-and-coverage-contract | The architecture this portal is built under: deterministic extraction over generated prose, evidence as the unit of trust, the audience taxonomy the sections above follow, the artifact schema, and the validation gates #1597 through #1610 are measured against. |
| ADR-0002-semantic-versioning-and-release-baseline-policy | The accepted release policy of epic #1577: the first published tag and the tag shape, what each change class does to the version, the docs-chore suppression, the supported upgrade window and its two-MINOR deprecation unit, and the single application version as the external contract. |
| ADR-0003-low-overhead-observability | Proposed technical observability contract: direct OTLP, pinned evaluation versions, privacy and process boundaries, independent metrics and gates before legacy diagnostics can retire. |
| ADR-0004-retention-and-storage-growth-policy | Proposed retention contract: measurement before any deletion, the sizes which are not one number, unavailable never zero, existing `0` semantics preserved, destructive policies off by default, and the gate each unbounded family must close before it may be swept. |
| ADR-README | The conventions the records are written under: numbering, what each status commits the project to, and how a record is superseded rather than edited. Read this before reading any record. |

```{toctree}
:hidden:
:maxdepth: 1

ADR-0001-autonomous-documentation-architecture-and-coverage-contract
ADR-0002-semantic-versioning-and-release-baseline-policy
ADR-0003-low-overhead-observability
ADR-0004-retention-and-storage-growth-policy
ADR-README
```
