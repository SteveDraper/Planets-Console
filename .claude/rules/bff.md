---
paths:
  - "packages/bff/**/*.py"
---

# BFF Layer Conventions

The BFF aggregates and reshapes responses from the Core REST API into shapes convenient for the SPA. It has no business logic of its own. See `.claude/rules/core-api.md` for the layer below.

## Router Conventions

- One `APIRouter` per domain resource in `packages/bff/bff/routers/`
- Public paths start with `/bff/...`, which the root app's mount adds. Declare routers without it; `app.py` passes the resource prefix to `include_router`
- Registered in `packages/bff/bff/app.py`, which assembles the BFF FastAPI sub-app
- The frontend codegen source is a **dedicated BFF-only OpenAPI schema endpoint**, for example `/bff/openapi.json`, rather than the whole application's `/openapi.json`

```python
# packages/bff/bff/routers/systems.py
router = APIRouter()
# in bff/app.py: app.include_router(systems.router, prefix="/systems", tags=["systems"])

@router.get("/{id}")
def get_system_view(id: str, svc: SystemService = Depends(get_system_service)):
    system = svc.get(id)        # calls Core REST API service
    return shape_for_frontend(system)   # reshape here, not in the service
```

## App Composition

App composition (root server mounting `/api`, `/bff`, `/mcp`) is in `.claude/rules/fastapi-composition.md`.

## Transport Schemas

The BFF may reuse upstream domain dataclasses only when they already match the frontend contract exactly. In practice, BFF responses will often diverge from domain models because the BFF is responsible for SPA-oriented shaping.

- Prefer dedicated response models when the BFF renames fields, combines resources, omits internals, or adds UI-oriented grouping
- Keep these transport models close to the BFF router or in a small `packages/bff/bff/transport/` module if they are shared across routes
- The BFF should be explicit about what contract it exposes; do not let frontend-facing response shapes emerge accidentally from domain internals

## Exceptions

- See `.claude/rules/server-exceptions.md` for the exception hierarchy and HTTP handling rules. All exceptions raised by the BFF must inherit from `BFFError` (in `bff.errors`). The BFF app registers a global exception handler via `make_http_exception_handler(BFFError)` (from `api.errors`).

## Layer Boundary Rules

- **No business logic** — the BFF may filter, aggregate, and rename fields, but must not compute derived state that belongs in the domain model
- **No direct storage access** — the BFF calls Core REST API services; it never touches `StorageBackend`
- **Allowed Core REST API import surface** — this list is the one definition; other rules point here:
  - `api.services` for business services, and `api.storage_factory.get_process_service_stack` to obtain the shared service stack
  - `api.handlers` for turn-scoped route logic shared by Core and the BFF
  - `api.transport` for request and response models, and `api.models` for types
  - `api.errors` for exception classes, `make_http_exception_handler`, and the client error text helpers `client_error_detail`, `log_withheld_error` and `INTERNAL_ERROR_DETAIL`
  - `api.diagnostics` for request diagnostics
  - `api.analytics.catalog` for analytic metadata, and `api.analytics.fleet.table_wire` for fleet table wire shaping
  - `api.planets_nu.PlanetsNuClient` for constructing the client passed to services
  - Do not import `api.storage`, `api.serialization`, `api.compute`, `api.concepts`, or any other `api.analytics` module

## OpenAPI Spec & Type Codegen

The BFF exposes a dedicated OpenAPI schema endpoint, such as `/bff/openapi.json`. This BFF-only schema is the **source of truth for BFF→frontend type safety** — TypeScript types for the frontend are generated from it rather than written by hand.

### Generating types

From the repo root (or `packages/frontend/` via npm):

```bash
make generate
# or: cd packages/frontend && npm run generate:api
```

Pipeline: dump full BFF OpenAPI from `bff.app` → `scripts/filter_bff_openapi.py` (per-router slices) → `openapi-typescript` emits committed `src/api/schema-<slice>.ts` , one per slice listed in the `generate:api:slices` script in `packages/frontend/package.json`. Intermediate JSON (`.bff-openapi.json`, `.bff-openapi-slices/`) is gitignored.

Application code imports the smallest `schema-<slice>.ts` only (see [ADR 0003](../../docs/adr/0003-frontend-bff-contract-codegen.md)). Do not add monolithic or barrel `schema.ts`; CI fails if `src/api/schema.ts` exists (`make check_frontend_api_no_monolithic_schema`, part of `make ci`).

- Regenerate whenever BFF response shapes change
- Commit generated TypeScript — never hand-edit `schema-*.ts`
- CI and local pre-merge: `make check_frontend_api_slices` (or `cd packages/frontend && npm run check:api:slices`) — same dump/filter pipeline as generate, then `openapi-typescript --check` per slice; plus `make check_frontend_api_no_monolithic_schema` to block monolithic `schema.ts`

Live server fallback (fetch OpenAPI JSON, then filter + slices):

```bash
cd packages/frontend && npm run generate:api:live
```

## Testing

- BFF tests verify response shaping, aggregation, and contract stability
- BFF tests do not re-test Core REST API business rules; mock service calls where practical
- Include schema-sensitive tests for routes whose response contracts are consumed heavily by the frontend
