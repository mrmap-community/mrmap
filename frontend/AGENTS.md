# MrMap frontend

Follow root AGENTS.md. [Detailed frontend reference](../docs/agent-reference/frontend.md).

## Architecture
- React-Admin and MUI first; use native hooks, components and styling APIs before custom implementations.
- OpenAPI/JSON:API parsed schema is authoritative for resource metadata, relationships, inputs and validation. Extend existing jsonapi hooks/components rather than hardcoding duplicate schema.
- Keep domain-specific presentation in components/Resource; generic schema and API behavior in jsonapi; auth/data in providers; shared state in context.
- Read components/AGENTS.md or jsonapi/AGENTS.md explicitly before editing those areas.
- Use strict TypeScript; avoid any. New functions are arrow functions, reusable ones assigned to const; default exports on separate lines.
- Search existing screens/components by capability and translated wording. Compose, extend or wrap rather than fork.
- Explicit field names are fine for presentation choices, not duplicate schema or inferred authorization contracts.
- Preserve routing, resource names, JSON:API relationships, filters and sort contracts. Verify actual backend semantics before changing them.

## UI quality
- Use existing authProvider/canAccess and backend-authoritative permissions. Never infer full Django permission names from resource names or discard app labels.
- Test both visibility and direct-route access, including loading/denied states, when fixing authorization UI.
- Preserve accessible labels, keyboard interaction, loading/error states and both en/de translations.
- Do not generalize a fix to unrelated screens without demonstrating compatibility.

## Verification
- Colocate Vitest specs; test user-visible behavior and actual rendering where relevant, not just helper return values.
- Run targeted tests, strict type checking and lint where available; report omitted checks, full CI remains authoritative.
- npm run lint is read-only; avoid whole-tree lint:fix or format.
- Consult reference for exact commands, folder responsibilities and quality gates.
