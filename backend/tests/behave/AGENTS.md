# Backend Behave scenarios

Follow root, backend and tests AGENTS.md. Read the [scenario reference](../../../docs/agent-reference/behave.md) before changing scenarios: it contains the existing step vocabulary, fixtures, known gaps, filter/sort rules, CSW semantics and exact commands.

## Rules
- Test observable behavior through existing Gherkin steps; search the vocabulary before adding a step.
- Derive scenarios from requirements and actual API contracts; make assertions specific and meaningful. A green scenario must actually assert the expected outcome.
- Prefer small scenarios with deterministic fixtures and explicit actors; cover allowed and forbidden behavior when relevant.
- Reuse existing fixture tags and setup; follow the reference's rules for outlines, filter/sort cases and test data.
- Do not hide failures by weakening expectations, removing steps or skipping coverage.
- Preserve JSON:API and OGC semantics; consult the reference for CSW refusals before editing them.

## Verification
- T0 checks step wiring; T1 runs one scenario; T2 runs an area; T3 is the full CI suite. Use the documented commands in the reference.
- Use isolated Compose projects only when admitted by the execution environment. Never share a test database with another suite.
- Run available targeted checks; report any not run locally. Full CI is authoritative.
- Check the scenario definition of done in the reference before submitting.
