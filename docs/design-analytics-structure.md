# Design: Analytics module structure

Analytics use generic HTTP routes but keep per-analytic implementation in layer-local modules.

Related docs:

- [Adding a turn analytic](design-adding-a-turn-analytic.md) -- step-by-step checklist for new analytics
- [Compute orchestrator](design-compute-orchestrator.md) -- unified Core compute scheduling (ADR 0005)
- [Analytic exports](design-analytic-exports.md) -- cross-analytic queries, JSONPath, materializers
- [Connections analytic](design-connections-analytic.md) -- reference for a map analytic with query params
- [Territory analytic](design-team-information-analytic.md) -- map-only nearest-planet partition, by player or by league team
- [Frontend/backend state](design-frontend-and-backend-state.md) -- shell context and turn ensure gating

## Layer responsibilities

| Layer | Owns | Does not own |
|-------|------|--------------|
| **Core** | Turn-scoped computation from `TurnInfo`; domain response shapes | SPA field names; UI semantics |
| **BFF** | Catalog metadata, response shaping, query forwarding to Core | Business logic; direct storage |
| **Frontend** | Shell orchestration, generic table/map shells, optional per-analytic UI | Core computation; bypassing BFF |

## Core API

- Shared route: `GET /api/v1/games/{game_id}/{perspective}/turns/{turn_number}/analytics/{analytic_id}`.
- Turn loading stays in `TurnLoadService`; analytics dispatch in `TurnAnalyticService.get_turn_analytics(...)` (`packages/api/api/services/turn_analytic_service.py`).
- Per-analytic response construction lives under `packages/api/api/analytics/`:
  - `base_map.py`
  - `scores.py`
  - `connections.py`
  - `stellar_cartography.py`
  - `catalog.py` -- `TURN_ANALYTIC_CATALOG` (single source of truth for ids, SPA metadata, and order), `TurnAnalyticCatalogEntry`, `catalog_entry()` lookup, and catalog-order alignment helpers; imports no Core compute
  - `registration.py` -- `TurnAnalyticRegistration`; each analytic module exports `REGISTRATION` with a ctx-first `compute` handler
  - `registry.py` -- `TURN_ANALYTIC_REGISTRATIONS` (aligned to the catalog), derived `TURN_ANALYTICS` handler map, `get_turn_analytic` dispatch
  - `compute_context.py` -- `AnalyticComputeContext` and `invoke_analytic_compute` for context-first handlers (`turn`, `options`, `diagnostics`, and later `query`)

`TurnAnalyticService` loads `TurnInfo`, builds `TurnAnalyticsOptions`, and routes registered table/map compute through the [**compute orchestrator**](design-compute-orchestrator.md) ([#202](https://github.com/SteveDraper/Planets-Console/issues/202)): cache miss / invalidation submits batch `ComputeRequest`s (`ensure_scopes`, `interactive_ensure`); cache hits short-circuit on the `inline` backend via `PersistencePolicy.is_satisfied`. Analytics without a compute profile (and scores REST, whose table is a TurnInfo projection) still dispatch `compute()` directly. The handler then shapes the table/map wire from persisted artifacts or `TurnInfo`.

**Shared catalog:** `TURN_ANALYTIC_CATALOG` in `catalog.py` is the single declarative source of truth for analytic ids, SPA metadata, and order; it imports no Core compute, so BFF and `catalog_entry()` read it without pulling in the compute graph. Core **turn analytic registration** objects (`TURN_ANALYTIC_REGISTRATIONS`) reference catalog entries and bundle compute handlers plus an export-catalog placeholder; `registry.py` derives only the `TURN_ANALYTICS` handler map and aligns registrations to the catalog with `tuple_aligned_with_turn_analytic_catalog` -- the same helper the BFF uses for its descriptors. BFF attaches table/map shaping via `AnalyticDescriptor.from_catalog_entry(...)`. The alignment helper validates each layer's keys against the catalog and preserves catalog order at import; a missing or extra registration/descriptor raises `RuntimeError` on startup. Core handlers and BFF descriptors remain registered separately (cross-layer); within Core, the handler map is derived from one registration tuple.

### Fixed analytic assets

Some analytics load static YAML or other files from the repo (distinct from `packages/api/api/storage/assets/` seed JSON).

| Rule | Detail |
|------|--------|
| **Directory** | `assets/analytics/{analytic_id}/` at repo root |
| **Id match** | The subdirectory name must equal the analytic's canonical `ANALYTIC_ID` exactly |
| **Resolution** | Subclass `FixedAssetAnalytic` (`api/analytics/fixed_asset_analytic.py`), set `ANALYTIC_ID`, and resolve paths only via `Subclass.assets_dir()` |
| **No ad-hoc strings** | Do not call `analytics_assets_dir(...)` with a string literal outside the `FixedAssetAnalytic` subclass that owns that id |

The asset directory name is always the **catalog turn analytic id** (e.g. `scores`), not a Python subpackage folder name. Features implemented in subpackages (e.g. military score build inference under `api/analytics/military_score_inference/`) load fixed assets via the parent analytic's `FixedAssetAnalytic` subclass (`Scores` in `scores_assets.py`).

Shared helper: `analytics_assets_dir(analytic_name)` in `api/analytics/assets.py` (repo-root walk-up). Only `FixedAssetAnalytic.assets_dir()` should call it for a given analytic.

### Race-specific rules vs analytic modules

Planets.nu mechanics that depend on **`raceid`** belong in **`packages/api/api/concepts/races.py`**, not inside individual analytic packages (for example `military_score_inference/accelerated_start.py`). Analytics import helpers such as `is_evil_empire()` or `evil_empire_free_starbase_fighters_per_host_turn()` from that module.

| Kind of rule | Where it lives |
|--------------|----------------|
| Per-race ids, caps, and formulas | `api/concepts/races.py` |
| Game-wide homeworld / accelerated-start baselines | `api/concepts/accelerated_scoreboard.py` |
| Military score deltas for starbase fighters and defense posts | `api/concepts/military_score.py` |
| Geometry / reachability shared across features | Other `api/concepts/` modules (`warp_well`, `flare_points`, …) |

See [CONTEXT.md](../CONTEXT.md) (**Race-specific game concept**) and [design-adding-a-turn-analytic.md](design-adding-a-turn-analytic.md) (reuse game concepts).

## BFF

- Shared routes in `packages/bff/bff/routers/analytics.py`.
- Per-analytic modules under `packages/bff/bff/analytics/` export one **`AnalyticDescriptor`** each.
- `registry.py` aggregates descriptors into `REGISTERED_ANALYTICS` and provides generic dispatch (`get_table_response`, `get_map_response`, ...).
- The router stays thin: parse HTTP query params, build diagnostics, call the registry.
- BFF modules must not import Core concept modules directly. HTTP enums and query parsing live in BFF; wire values pass through to Core.

See [Analytic descriptor](#analytic-descriptor-bff) below.

## Frontend

- Generic shell components in `src/components/`.
- Analytic-specific UI, query helpers, and map-layer behavior in `src/analytics/`.
- `AnalyticsBar` renders generic tiles and delegates specialized controls (e.g. Connections) to analytic modules.
- `MainArea` owns tabular/map orchestration; map layer combination is in `src/analytics/mapLayers.ts`.
- The analytics **list** comes from `GET /bff/analytics` -- the SPA does not maintain a parallel registry.

## Analytic descriptor (BFF)

Each BFF analytic module exports a single `DESCRIPTOR: AnalyticDescriptor` (`bff/analytics/descriptor.py`):

| Field | Purpose |
|-------|---------|
| `id`, `name`, `supports_table`, `supports_map`, `type` | From `TurnAnalyticCatalogEntry` via `from_catalog_entry` (`type` is `base`, `selectable` or `companion`) |
| `get_table` | Optional handler: Core fetch + BFF table shaping |
| `get_map` | Optional handler: Core fetch + BFF map shaping (receives `ConnectionsMapQuery`; ignore when unused) |
| `map_diagnostic_values` | Optional hook for request diagnostics on map GETs |
| `map_timing_section` | Diagnostics timing label (default `turn_analytics_from_core`) |

Adding a new analytic to the BFF requires:

1. Add a `TurnAnalyticCatalogEntry` to `TURN_ANALYTIC_CATALOG` in `api/analytics/catalog.py`.
2. Add a Core `TurnAnalyticRegistration` in `api/analytics/<id>.py` (reference `catalog_entry(analytic_id)` + ctx-first `compute`) and append it to `TURN_ANALYTIC_REGISTRATIONS` in `api/analytics/registry.py`.
3. Create `bff/analytics/<id>.py` with handlers and `DESCRIPTOR = AnalyticDescriptor.from_catalog_entry(catalog_entry(...), ...)` (`catalog_entry` from `api.analytics.catalog`).
3. Register the module descriptor in `_BFF_DESCRIPTORS_BY_ID` in `bff/analytics/registry.py`.

Dispatch is descriptor-driven -- no per-id `if/elif` chains in `registry.py`.

Unknown analytic ids and unsupported view modes return **422** (`BFFValidationError`).

### Map route query params (intentional gap)

`GET /bff/analytics/{analytic_id}/map` is a **single shared route** that always accepts Connections query params (`warpSpeed`, `flareMode`, `flareDepth`, etc.) and builds a `ConnectionsMapQuery` for every map GET. Analytics that do not use them (e.g. **base-map**) receive the query object but ignore it in `get_map`.

This is deliberate for now: one route, one OpenAPI shape, Connections works without router branching. Unused params on other analytics are harmless.

**Re-examine when adding a second map analytic with its own query contract** -- especially if param names would clash or OpenAPI would misdocument what each analytic accepts.

**Possible future direction (not implemented):** descriptor-driven query parsing -- e.g. each `AnalyticDescriptor` declares whether it uses map query params (and optionally a parser type); the router only binds/forwards params when declared. Alternatively, analytic-specific map sub-routes if contracts diverge sharply. Until then, new parametric map analytics follow the Connections pattern: extend the shared `ConnectionsMapQuery` / router params only when wire names are shared; otherwise trigger this re-examination.

## Registration touch points

Adding a **turn analytic** touches:

1. **Catalog** -- one `TurnAnalyticCatalogEntry` in `TURN_ANALYTIC_CATALOG` (`catalog.py`)
2. **Core registration** -- one `TurnAnalyticRegistration` in the analytic module (`catalog_entry` reference, ctx-first `compute` handler, `export_catalog` placeholder); append to `TURN_ANALYTIC_REGISTRATIONS` in `registry.py`
3. **Core exports** -- `analytics/<id>/exports.py` + entry in export registry (may be empty until wired in #93); see [design-analytic-exports.md](design-analytic-exports.md)
4. **BFF** -- module with `from_catalog_entry` descriptor + entry in `_BFF_DESCRIPTORS_BY_ID` (`registry.py`)

`TURN_ANALYTICS` is derived from registrations at import and aligned to the catalog; a missing or extra registration raises `RuntimeError` on startup.

Frontend **Shell chrome** is **optional** and sparse: a **shell analytic registration** (`shellAnalyticRegistry.ts`) when generic checkbox + generic table are not enough. Map fetch/merge is a sibling registry (`mapAnalyticRegistry.ts`). See [design-adding-a-turn-analytic.md §4](design-adding-a-turn-analytic.md#4-frontend-optional) and [ADR 0026](adr/0026-shell-analytic-registration.md).

Every analytics-bar row, including the generic checkbox, is `AnalyticSidebarTile`. The enable checkbox and tile chrome are that component. When an analytic has extra controls, they are the tile's children and appear only in the chevron pane, and only while the analytic is enabled for the current view mode. Do not hand-roll a second header.

### Frontend map fetch vs Shell chrome

The SPA does **not** put map GET orchestration on the shell registration, and it does **not** branch on analytic id in `MainArea`:

- **Shell analytic registration:** sidebar factory, MainArea table view, generic-route query-param adapters, GameInfo availability, table-stream lifetime.
- **Map fetch/merge registry:** query keys, fetch, merge into combined map data (`useMapAnalyticQueries`). Parametric knobs (Connections) live in an analytic-owned store (`flareMode` persisted; other knobs session-only); `buildQuerySpec` reads them; generic `fetchAnalyticMap` appends the map appender from `shellAnalyticQueryParams.ts`.
- **Map paint** (React Flow components) is not a registry slot yet ([#383](https://github.com/SteveDraper/Planets-Console/issues/383)).

Unregistered selectable ids keep generic checkbox + generic table -- not an error. **Re-examine when adding map paint that cannot live in `MapGraph` without an id switch** (#383), not by adding another `MainArea` fetch branch.

## Quick reference: existing analytics

| id | Core module | BFF module | Table | Map | Frontend extras |
|----|-------------|------------|-------|-----|-----------------|
| `base-map` | `base_map.py` | `base_map.py` | no | yes (base layer) | map fetch/merge only (no sidebar) |
| `scores` | `scores.py` | `scores.py` | yes | no | shell chrome (`src/analytics/scores/`) |
| `connections` | `connections.py` | `connections.py` | no | yes (overlay) | shell chrome + map registry (`src/analytics/connections/`) |
| `stellar-cartography` | `stellar_cartography.py` | `stellar_cartography.py` | no | yes (overlay + edges) | shell chrome + map registry (`src/analytics/stellar-cartography/`) |
| `fleet` | `fleet.py` | `fleet.py` | yes | yes (per-player overlay) | shell chrome + shell-lived stream (`src/analytics/fleet/`) |
| `visibility` | `visibility/` | `visibility.py` | no | yes (region overlays, styled from coverage saved per turn: [ADR 0002](adr/0002-analytic-persistence.md)) | shell chrome + map registry (`src/analytics/visibility/`) |
| `visibility-history` | `visibility/` | `visibility_history.py` | no | yes (region overlays of everywhere covered through the turn, chained from the prior turn) | none: a `companion` of `visibility`, not listed in the sidebar |
| `homeworld-locator` | `homeworld_locator/` | `homeworld_locator.py` | yes | yes (markers) | shell chrome + `availability` (`src/analytics/homeworld-locator/`) |
| `minefields` | `minefields.py` | `minefields.py` | no | yes (minefield pane) | shell chrome + `availability` + map registry (`src/analytics/minefields/`) |
| `team-information` | `team_information.py` | `team_information.py` | no | yes (region overlays; player or league-team partition) | shell chrome + map registry (`src/analytics/team-information/`); display name Territory |

`fleet` is the first **selectable** analytic that supports both table and map.
