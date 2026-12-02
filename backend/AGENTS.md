# MrMap backend

Follow the root AGENTS.md. Read [backend reference](../docs/agent-reference/backend.md) for detailed navigation, commands, test coverage and translation procedures.

## Implementation
- Django / DRF JSON:API / drf-spectacular: preserve resource types, relationships, filters, pagination, errors and schema compatibility.
- Inspect existing viewsets, serializers, managers and extras helpers before adding code. Keep domain logic in models/managers/mappers/tasks as appropriate.
- Reuse serializer fields across list/detail; do not duplicate API contracts. Check consumers before API-facing edits.
- Authorization: inspect extras/permissions.py and the endpoint's actual permission class. Use the existing authoritative permission decision. Full Django permission identifiers include app_label and codename; do not infer them from JSON:API names.
- Preserve queryset visibility, object permissions and scoped roles; test both permitted and denied requests.
- Reuse lazy querysets/managers, database annotations and existing select/prefetch helpers. Avoid N+1 and Python-side filtering. Verify query counts where relevant.
- Preserve simple-history in bulk operations; service updates must preserve candidate and published semantics.
- Do not introduce migrations unless schema changes require them; regenerate, never hand-edit generated files.

## Verification
- Add targeted Django regression tests and relevant Behave scenarios for API/workflow changes. Read tests/AGENTS.md and tests/behave/AGENTS.md before editing those areas.
- Use existing fixtures, TestCase and API request patterns. For local Docker follow root isolation rules; one django-tests container per stack.
- Run targeted checks available locally; full suites may be delegated to CI. Report actual results and omitted checks.
- Keep German django.po and generated django.mo synchronized; fill msgstr and clear fuzzy flags. See reference for exact commands.
- Consult the reference before touching task guards, feature specifications, migrations, or test infrastructure.
