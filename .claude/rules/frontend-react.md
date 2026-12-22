---
paths:
  - "packages/frontend/**/*.{ts,tsx}"
---

# Frontend Conventions

## Project Setup

- Vite + React + TypeScript; routing via React Router
- No component library is installed. Reuse the shared components in `src/components/` before writing a new primitive
- Styling with **Tailwind CSS** — no separate CSS files unless unavoidable
- All BFF calls go through a typed API client in `src/api/` — never `fetch` directly in components

## BFF Types — OpenAPI Codegen

TypeScript types for router-stable BFF REST are **generated from filtered BFF OpenAPI dumps** — never hand-written for those shapes. See [ADR 0003](../../docs/adr/0003-frontend-bff-contract-codegen.md).

Generated modules are `src/api/schema-<slice>.ts` (e.g. `schema-games.ts`, `schema-shell.ts`; committed, never hand-edited). Regenerate all slices by running:

```bash
npm run generate:api
```

Import the smallest slice you need (see **Generated schema import rule** in `CONTEXT.md`). `bff.ts` centralizes fetch calls: see `fetchGames` there for the pattern (response type from the slice, request through `bffRequest`).

- Add ordinary REST fetch functions to `src/api/bff.ts`; give a separate concern its own client module there (e.g. `credentialsClient.ts`)
- TanStack Query hooks in feature folders import from `src/api/` — they never call `fetch` directly
- If generated slices are out of date, run `generate:api` and fix any resulting type errors before merging; verify with `npm run check:api:slices` or `make check_frontend_api_slices` (also run by `make ci`)
- Slices must be generated from the BFF-only schema (filtered from the full BFF dump), not from a whole-process backend schema
- Do not add a barrel `schema.ts` that re-exports every slice; CI fails if `src/api/schema.ts` exists (`make check_frontend_api_no_monolithic_schema`, part of `make ci`)

## BFF types — when to use Zod instead of OpenAPI codegen

See **Frontend BFF contracts: OpenAPI codegen and Zod** in `.claude/rules/frontend-bff-contracts.md` for the full rule. In short:

- **Default:** `schema-<slice>.ts` + typed fetch helpers in `bff.ts` for normal REST JSON.
- **Zod + `z.infer`:** stream/NDJSON lines and other wire data that needs runtime validation; one module owns both types and parsing (example: `src/api/loadAllStreamEventSchema.ts` + `parseLoadAllStreamEvent.ts`).
- **Never** duplicate the same shape in OpenAPI-generated types and hand-written (or second) Zod schemas.

## State Management — The Core Rule

| Data type | Tool |
|---|---|
| Anything fetched from the BFF | **TanStack Query** |
| Ephemeral UI state (selections, open/close, filters) | **Zustand** |

Never copy server data into a Zustand store. Never use TanStack Query for purely local UI state.

```ts
// ✅ Server state — TanStack Query (names below are illustrative)
export function useItems() {
  return useQuery({ queryKey: ['items'], queryFn: fetchItems });
}

// ✅ UI state — Zustand (only for ephemeral local state)
const useFeatureUIStore = create<FeatureUIState>()(set => ({
  selectedId: null,
  setSelected: (id) => set({ selectedId: id }),
}));

// ❌ Never do this — server data does not belong in Zustand
const useItemsStore = create()(() => ({ items: [] }));
```

## Component Structure

- One component per file; filename matches component name
- Colocate hooks, types, and tests with the component they belong to
- Keep `src/components/` for components reused across analytics or the shell

### Source layout

```
src/
├── api/          # bff.ts facade, generated schema-<slice>.ts, Zod *Schema.ts + parse* modules
├── analytics/    # Shared tile/registry modules, plus one folder per analytic: analytics/<analytic_id>/
├── shell/        # Header-bar context: identity, game, turn, viewpoint, bootstrap
├── stores/       # Zustand stores for ephemeral UI state and display preferences
├── components/   # Components reused across analytics or the shell
└── main.tsx      # App entry and React Router setup
```

An analytic's components, hooks and tests live together in `src/analytics/<analytic_id>/`. Promote a component to `src/components/` once a second analytic or the shell uses it.

### Analytics sidebar

Every analytics-bar row is `AnalyticSidebarTile` (`src/analytics/AnalyticSidebarTile.tsx`): shared enable checkbox, tile chrome, and chevron. Extra controls are `children` and render only in the expanded pane. Do not copy the header markup into a new tile. See [design-adding-a-turn-analytic.md](../../docs/design-adding-a-turn-analytic.md) §4.

## Graphs — React Flow

- Wrap React Flow in a feature-specific component; never use it directly in a route
- Node and edge types defined as TypeScript types in the same feature folder

## Tables — TanStack Table

- Define column configs with `ColumnDef<T>` typed to the data model
- Render with Tailwind-styled `<table>` markup

## Testing (Vitest + RTL)

- Test files colocated with components: `Component.test.tsx`
- Prefer testing user behaviour over implementation details
- Mock BFF calls at the API client layer, not inside components
