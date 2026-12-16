# MrMap

Django / DRF JSON:API backend; schema-driven React-Admin / MUI frontend; PostGIS and OGC services.

## Mandatory rules
- Implement only the issue's acceptance criteria. Stop when they are satisfied.
- Read the applicable nested AGENTS.md explicitly before editing, even if discovery used shell commands.
- Prefer existing MrMap code, then native framework capabilities, standards, then maintained libraries. Compose or configure rather than reinvent.
- One authoritative implementation per business rule. Do not duplicate authorization, schema, state or validation decisions.
- Verify technical assumptions against the actual code and pinned upstream contracts. Never guess resource identifiers, permission names, API fields or framework behavior.
- Do not broaden a bug fix to unrelated resources or refactor unrelated code. Preserve API contracts, permissions, history, data integrity and backward compatibility.
- If a substantial architecture or API change, new engine, dependency, or migration is needed beyond the approved scope, explain the gap and obtain a maintainer decision before implementing it. Routine domain fixes need no extra approval.
- Never weaken tests, CI or security to obtain green checks. No generated artifact edits by hand; regenerate where required.
- Keep the runtime and development workflow independent of any particular agent or LLM. Use native GitHub capabilities; do not introduce orchestration software into MrMap.

## Before editing
1. Read the issue and determine observable acceptance criteria.
2. Locate the existing implementation and comparable working features. Search by capability and user-visible wording.
3. Identify the authoritative decision and the smallest reusable extension. Check both frontend and backend when a contract is involved.
4. Verify uncertain assumptions against installed dependencies, source or upstream documentation. If scope remains materially uncertain, stop and request a decision.
5. For a nontrivial new dependency or architectural component, document existing alternatives, upstream evidence, compatibility, security, maintenance and why custom code is necessary.

## Framework documentation
- For unfamiliar framework APIs (including MUI and MUI X), determine the exact installed dependency version from the lockfile. Prefer installed source and tests; if documentation is needed and the deployment provides `grounded_docs`, call `find_version` first and only retrieve an exact full-version match with `search_docs` (limit 3) and versioned page retrieval. Never use `fetch_url` or another version as a substitute.
- If Grounded Docs lacks the exact version or library, use installed source/tests or authorized official upstream documentation; explicitly report gaps. Do not send secrets or private project data to documentation services.
- Prefer React Admin components and hooks over raw MUI implementations, and MUI components over custom UI primitives. Prefer native Django and DRF features over custom equivalents.

## Implementation and review
- Write concise idiomatic code; comments explain non-obvious reasons, not the issue history or what the code already says.
- Avoid single-use abstractions and speculative generalization; retain useful existing abstractions.
- Derive tests independently from acceptance criteria and authoritative contracts, not from assumptions in the proposed implementation.
- Cover permitted and forbidden behavior for authorization, including direct routes, and test the actual affected boundary.
- Review the entire diff: remove unnecessary code; check unrelated behavior, complete permission identifiers, API compatibility, and whether assertions would fail on the original bug.
- Report what changed, reused components, tests actually run and outstanding checks. Never claim unexecuted tests passed.

## Verification
- Before publishing code, require successful applicable fast quality checks: backend pre-commit checks (lint, migrations, translation catalogs), frontend lint and type checking, and Git diff validation. Use the existing project commands; an isolated external preflight job may run them before publication. A failed or missing required preflight must block publication.
- When the external launcher delegates test suites to CI, write the relevant regression tests without running Django, Behave or Vitest suites on the agent runner. Otherwise run targeted tests as the environment permits. Report actual results and omitted tests; never claim an unexecuted check passed.
- Do not install system dependencies or start services unless the execution environment explicitly permits it.
- Use isolated Docker projects when local Docker is available; read the [execution reference](docs/agent-reference/root.md) before starting any stack. Never touch another job's resources or globally prune Docker.
- Set a unique job-owned `COMPOSE_PROJECT_NAME` and pass the exact project with `docker compose -p` for every operation, especially teardown. Verify ownership before removing resources; never use `--remove-orphans` during job cleanup.
- No artificial sleeps or polling loops. Batch independent reads.
- Keep translations synchronized; use generators for migrations and catalogs; do not create migrations without a schema change.
- Do not run whole-tree formatting or autofix for a scoped change. Fix Sonar findings at their source, not by moving code around them.
- For scripts, run the applicable offline suites and ensure they actually execute checks.

## Project navigation
Read the relevant instructions before touching the area:
- [Backend](backend/AGENTS.md), [registry](backend/registry/AGENTS.md)
- [Backend tests](backend/tests/AGENTS.md), [Behave](backend/tests/behave/AGENTS.md)
- [Frontend](frontend/AGENTS.md), [components](frontend/src/components/AGENTS.md), [JSON:API](frontend/src/jsonapi/AGENTS.md)

Read on demand:
- [Detailed project and execution reference](docs/agent-reference/root.md): tooling, Docker ownership, bootstrap, commands, release and documentation guardrails, human decisions.
- [Architecture](docs/architecture.md), [project structure](docs/source/development/project-structure.rst)
- [Definition of done](docs/source/development/definition_of_done.rst), [contribution rules](CONTRIBUTING.md)
- [GitHub flow](docs/source/development/github-flow.rst), [CI](.github/workflows/quality-assurance.yml)

## GitHub workflow
- One issue per independently safe PR; check dependencies, assignees and existing branches/PRs before starting. Human approval and pause labels remain human-owned. Assignment is not an atomic lock.
- Base new work on current develop; target develop unless a maintainer explicitly authorizes an exception. Never push directly to, rename, delete or force-push permanent branches. Never force-push an open review branch.
- Humans approve, merge, resolve review threads and change access/protection. External coordinator handles scheduling and publication when delegated.
- Use short lowercase commit summaries and PR title `<type>[(<scope>)][!]: <summary>` (see scripts/pr_classify types).
- Use native issue labels and sub-issue links; see the detailed reference before filing issues or requesting design decisions.
- Documentation hosting is managed Read the Docs; no custom publisher. Release promotion is protected develop-to-master only; read the detailed reference before changing either.

