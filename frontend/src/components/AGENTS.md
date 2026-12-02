# Components

Follow frontend and root AGENTS.md. [Detailed component reference](../../../docs/agent-reference/components.md).

- Resource screens live in components/Resource/<Resource>; shared screens/components in existing generic areas. Keep feature-specific helpers local.
- Search existing components by capability and translated wording before creating a new file.
- Prefer adding an optional prop, using existing context, or a thin wrapper over copying a shared component.
- Use React-Admin/MUI and existing record/list context; avoid unnecessary prop drilling and duplicate requests.
- If reuse requires fields not currently returned, inspect the existing schema/serializer and assess API impact before expanding the contract.
- Use schema-driven inputs/fields and relationships; explicit field names for presentation only.
- If no existing component fits, explain the alternatives and place the new component at the appropriate reuse boundary.
- Maintain en/de translations, accessibility and existing interaction patterns.
- Colocate Vitest specs. Cover actual user interactions and denied/loading states for permission-related changes.
- Run targeted tests where available; no whole-tree autofixes. See reference for inventory and exact commands.
