# Backend tests

Follow root and backend AGENTS.md. [Detailed test reference](../../docs/agent-reference/backend-tests.md).

- Mirror app layout in tests/django; follow existing test module naming and fixture conventions.
- Prefer TestCase; use TransactionTestCase only when real commits are required. Use captureOnCommitCallbacks for on-commit behavior.
- Use APIClient for full API contracts; APIRequestFactory for isolated view tests. Assert correct JSON:API response, not implementation details.
- Derive expected behavior from requirements and actual endpoint/framework contracts. A test must fail on the unfixed behavior.
- For permissions cover authenticated allowed/denied users, anonymous access and relevant scope/expiry. Use complete permission identifiers.
- Reuse external system mocks and fixtures; do not call production systems.
- For query regressions reuse existing query-count helpers and request-scoped permission checker; consult reference for exact semantics.
- For Celery/task guards consult the detailed reference; preserve real lifecycle behavior.
- Fix production behavior rather than weakening assertions or introducing migrations to satisfy tests.
- Run targeted tests where available; CI owns full suites when delegated. Do not overlap suites in the same database/Compose project.
