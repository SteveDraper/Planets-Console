# Design: Frontend and backend state

This document is the reference for **where state lives** in Planets Console: the SPA split between **Zustand** (client state), **TanStack Query** (server-derived state cached from the BFF), and **local React state**; and how the **Python backend** keeps no per-client session state, persists through storage, and shares one process service stack for its in-memory state.

For layering and packages, see [.cursor/rules/architecture.mdc](../.cursor/rules/architecture.mdc).

---

## 1. Frontend: Zustand (client state)

Zustand stores hold **session and shell context** that should not live in the TanStack Query cache: values that are **not** the direct JSON body of a single GET, or that must be **shared** across the tree without prop drilling.

Stores are **in-memory** unless a store explicitly adds persistence middleware. Session passwords follow project rules: **never persisted** to localStorage, sessionStorage, cookies, or URLs.

| Store | Path | Responsibility |
|--------|------|----------------|
| **Session** | `packages/frontend/src/stores/session.ts` | Login **name** and optional **password** for planets.nu-backed operations. Password is cleared after **login exchange**; name may be restored via **silent login restore**. See [ADR 0007](adr/0007-account-api-key-and-silent-login.md). |
| **Shell** | `packages/frontend/src/stores/shell.ts` | **Selected game id**, snapshot from the last successful game-info refresh (**host turn** `game.turn`, **latest turn per perspective** from BFF `latest_turns`, **perspectives** / player order, **Stellar Cartography settings gates**), **selected turn**, **viewpoint override**, and **`applyGameInfoRefresh`** (override rules and the game-switch turn reset; returns the `GameInfoChange` record). See **Turn maximum and selected turn** below. |
| **Enabled analytics** | `packages/frontend/src/stores/enabledAnalytics.ts` | Persisted sidebar master enable toggles (`planets-console-enabled-analytics`; default none enabled). |
| **Stellar Cartography layers** | `packages/frontend/src/stores/stellarCartographyLayers.ts` | Persisted per-layer map visibility toggles for the Stellar Cartography analytic (`planets-console-stellar-cartography-layers`; default all on). |
| **Visibility preferences** | `packages/frontend/src/stores/visibilityPreferences.ts` | Persisted per-kind toggles and fill colors for the Visibility analytic, and a cumulative choice for Wormholes and Planets (`planets-console-visibility-preferences`; default all kinds on with distinct colors, cumulative off). |
| **Display preferences** | `packages/frontend/src/stores/displayPreferences.ts` | Player/sector list label modes (persisted). |
| **Scores inference revision** | `packages/frontend/src/stores/scoresInferenceRevision.ts` | Monotonic per-scope revision bumped when the scores inference NDJSON stream emits evidence that can change fleet composition: every `complete` event; `solution` events when held `solutions` change or first-class `fleetTorpInputStatus` changes vs the last known value for that `(scope, playerId)`. Per-player dedup memory is cleared on stream reconnect for the scope. **Fleet table** and **fleet map layer** both consume the **fleet stream** ([ADR 0011](adr/0011-fleet-stream-behind-table-and-map.md), [#128](https://github.com/SteveDraper/Planets-Console/issues/128)); map does not use this revision counter or a separate map GET. |
| **Connections map params** | `packages/frontend/src/analytics/connections/connectionsMapParamsStore.ts` | Warp, gravitonic movement, and flare depth for the Connections map GET (session-only; reset on full page reload). **Flares** (`flareMode`) is persisted (`planets-console-connections-map-params`; invalid or missing values fall back to `include`). Shared by the sidebar tile, the Connections map appender in `shellAnalyticQueryParams.ts`, and the map-registry query key. |

**When to use Zustand:** identity or shell context needed in **multiple** places (header, main area, mutations), or **`getState()`** from outside React (e.g. inside a mutation callback).

**Do not** mirror BFF GET responses in Zustand; that belongs in TanStack Query (section 2).

---

## 2. Frontend: TanStack Query (server state)

TanStack Query owns **data fetched from the BFF** (the SPA never calls the Core REST API directly). It provides **caching**, **loading and error states**, **deduplication**, and **automatic refetch** when **query keys** change.

### Query key conventions

| Pattern | Purpose | Examples |
|---------|---------|----------|
| `['bff', '<resource>']` | BFF lists or singleton metadata | `['bff', 'analytics']`, `['bff', 'games']` |
| `['<setting>', gameId]` | **Per-game settings** the server stores | `['backfillEarlierTurns', gameId]`, `['searchEffortLevel', gameId]`. Read and saved only through `usePerGameSetting` and `usePerGameSettingEditor`; the `queryKeyName` comes from `api/perGameSettingsClient.ts`. |
| `['analytic', gameId, <id>, ...]` | **Every query that reads a game's turn content**: analytic tables and maps, concept summaries (Stellar Cartography turn summary), the fleet component catalog, the homeworld fleet-age poll | Built only through `analyticQueryKey(scope, id, ...parts)` in `packages/frontend/src/lib/analyticScopeKey.ts`. The game id sits at index 1 (null while no scope resolves), so `analyticGameQueryKey(gameId)` prefix-matches all of a game's turn-content queries (see **Invalidation on game-info change**). The rows below show the parts after the game id. |
| `['analytic', gameId, <id>, 'table', <scope>]` | Tabular analytic for a **game + turn + perspective** | Scope is `AnalyticShellScope` (or equivalent fields) so changing shell context **refetches** without manual `invalidateQueries`. |
| `['analytic', gameId, 'fleet', 'table', <scope>]` | **Fleet** tabular analytic (REST bootstrap) | Initial `componentCatalog` and first materialized records. Per-player refinement and ledger updates arrive on the fleet table NDJSON stream (`useFleetTableStream`) for **visible** players from fleet player visibility ([#169](https://github.com/SteveDraper/Planets-Console/issues/169)). Stream connect shares the same per-player ensure/materialization path as export ensure orchestration ([#109](https://github.com/SteveDraper/Planets-Console/issues/109)); the SPA does not duplicate ensure UI -- it consumes streamed `ledger_updated` / `record_refined` events. |
| `['analytic', gameId, <id>, 'map', <scope>, 'planet-v2']` | Generic map fetch in `useMapAnalyticQueries.ts` (**base-map** and other map analytics except **connections**). Mounted from `MapMainArea` in map view only. `<scope>` is `AnalyticShellScope \| null`. The `'planet-v2'` suffix invalidates cache when base-map node shape changes (e.g. `normalWellCells`). |
| `['analytic', gameId, 'connections', 'map', turn, perspective, warpSpeed, gravitonicMovement, flareMode, flareDepth]` | **Connections** map overlay (`useMapAnalyticQueries.ts`). Primitive scope + sidebar params so changing warp/flare settings refetches. |
| `['bff', 'turnData', gameId, turn, perspective, loginName, credentialsRevision]` | **Turn presence in storage** (see below) | One logical ensure per distinct shell + identity; `credentialsRevision` bumps on login/clear (not the password). Invalidated per game when the game info's turns change (see **Invalidation on game-info change**). |

**Mutations** (`useMutation`) are for operations that **change server-side** data (e.g. `POST /bff/games/{id}/info`). They may call `queryClient.invalidateQueries` for related lists (e.g. games) when needed.

**Retries (query default):** The root `QueryClient` in `packages/frontend/src/App.tsx` sets **`retry: shouldRetryTanStackQuery`** from `packages/frontend/src/lib/queryRetry.ts`. TanStack’s built-in default (retry most failures several times) is **not** used.

Rationale: **planets.nu** sometimes returns **502** for **non-transient** failures (for example, requesting another player’s data in an incomplete game). Retrying those only adds latency before the UI can show an error. The policy is **conservative**: only errors that are **commonly transient** are retried.

| Outcome | Retried? | Notes |
|---------|----------|--------|
| Likely **network** failure (`TypeError`, or message contains e.g. `Failed to fetch`, `NetworkError`, `Load failed`) | Yes | Retries until TanStack’s `failureCount` reaches **`MAX_FAILURE_COUNT_BEFORE_STOP` (3)** in `queryRetry.ts` (same cap as the previous default). |
| **408** Request Timeout, **503** Service Unavailable, **504** Gateway Timeout | Yes | Parsed from the start of the `Error.message` (e.g. `503 (GET /bff/…)`) or from phrases such as `Gateway Timeout` / `Service Unavailable`. |
| **4xx** other than the row above (404, 422, etc.) | No | Client or domain errors; fail fast. |
| **502** Bad Gateway, **500** Internal Server Error, other **5xx** | No | Treated as non-transient for this app; 502 in particular is used for forbidden-style upstream behavior. |
| **Unknown** error message (no recognizable status or phrase) | No | Avoid blind retries. |

**Mutations** (e.g. game info refresh) use **`retry: false`** on the mutation itself; this policy applies to **queries** via the shared `QueryClient` defaults.

**Refetch rule:** For turn-scoped analytics, **include game id, turn, and perspective** in the query key (via a scope object). Then a new turn or viewpoint selection updates the key and **refetches enabled analytics** (including hidden **base** map layers) without extra invalidation logic.

### Turn maximum and selected turn

- **Turn maximum per viewpoint.** The selectable (non-future) maximum is `deriveShellTurnMax(context, resolvedViewpoint)` in `shell/shellContext.ts`: Core's latest loadable turn for that perspective (`latestTurnByPerspective`, from BFF game info `latest_turns`). During an accelerated start a player's maximum is its own turn, ahead of `game.turn`; the spectator's is `game.turn`. Until the viewpoint resolves there is no maximum and no data turn, so no turn-scoped fetch starts.
- **Turn-control maximum.** The selector, stepper and keyboard shortcuts work against `deriveTurnControlMax`: the viewpoint's maximum once one resolves, and until then the highest latest turn across perspectives. A storage-only session that lands on a turn with no stored perspective therefore can still step away; the stored-perspective probe follows the selected turn (`deriveStoredPerspectivesTurn`) and a viewpoint resolves on a turn where one is stored. The data turn stays null until then.
- **Selected turn.** One pure function, `nextSelectedTurn`, sets it: a game switch resets it to null (`applyGameInfoRefresh`); a null turn takes the resolved viewpoint's maximum; a change between two resolved viewpoints to a lower maximum clamps a turn above that maximum; anything else leaves it alone, so future ("time machine") turns survive refresh and reload. `useShellContext` applies the viewpoint rules.
- **`game.turn` users.** The context also carries `hostTurn` (`game.turn`) for host-turn features such as the territory movie.

### Invalidation on game-info change

- **Write ordering.** Each fetch that feeds `applyGameInfoRefresh` takes a `GameInfoFetchTicket` before it starts: from `startGameSelection` when the user commits a game or startup bootstraps one, which also makes that game the **target game**, and from `startGameInfoFetch` for refreshes (unfinished-game refresh after login, load-all rebuild). The store drops (reporting `unchanged`) a write for any game other than the target game, so a late fetch of the previous game cannot switch the shell back after the user picks another. When a selection's fetch fails, `abandonGameSelection` makes the shown game the target again, so its refreshes keep applying. Among writes for one game it keeps the latest applied ticket and drops a write whose fetch started earlier, so a refresh still in flight when load-all finishes cannot overwrite the rebuild.
- `applyGameInfoRefresh` returns a `GameInfoChange` (`unchanged`, `game-switched`, `turns-changed`), classified against the snapshot it replaces before it writes. Every caller (bootstrap, refresh, storage-only load) passes it to `invalidateShellGameQueries`.
- `invalidateShellGameQueries` always invalidates the games list and the game's load-all status and viewpoint eligibility. On any change other than `unchanged` it then **awaits** the game's `['bff', 'turnData', gameId, ...]` invalidation (the ensure refetch overwrites a superseded stored turn) and only **then** invalidates every query for the game keyed by `analyticQueryKey`, by the prefix `analyticGameQueryKey(gameId)` (`['analytic', gameId]`). Analytic NDJSON streams (fleet table, fleet hover admission, scores inference) read turn content outside any query key: the shell's turn-ensure query fingerprints the turn content of its answer (`turnContentFingerprint`, request diagnostics excluded), `ShellContext` exposes the current answer's fingerprint, and `TurnContentFingerprintContext` hands it to `usePerPlayerAnalyticStream`, which puts it in every stream's `connectionKey`. A stream therefore reconnects when a refetched ensure returns different content (a re-stored turn after accelerated start closes), once that ensure has resolved; a refetch returning the same content or an `unchanged` change leaves it connected. A login or credentials change moves the ensure to a new key with no answer yet: the fingerprint is null until that ensure resolves, and the fleet table and scores inference streams are off meanwhile because `turnDataReady` is false. A query that reads turn content and is not built through `analyticQueryKey`, or a stream not built on `usePerPlayerAnalyticStream`, is not restarted and keeps showing a superseded turn.
- **Reconnecting on a setting.** `usePerPlayerAnalyticStream` also puts its optional `reconnectKey` in the `connectionKey`, so a stream reconnects when that value changes. Only the scores inference stream passes one: the game's saved **search effort level**, because the server reads the level once, when the stream opens. The key never holds a level whose save is still pending or has failed. The stream stays closed until the first read of the level has succeeded or failed (`isFetched`), so it does not open and then reopen. Only the stream waits: the inference column is shown meanwhile, with its rows in their initial state. After a failed first read the stream opens without a key, and reconnects once a later read succeeds.
- A successful load-all always rebuilds the context from stored game info and invalidates with the forced `turns-loaded` change. Its fetch starts after the load-all, so write ordering keeps it over any refresh that started earlier.

### Turn data ensure: one request per scope, analytics only after storage is ready

Turn blobs live in **Core storage** (`games/{gameId}/{perspective}/turns/{turn}`). The SPA must not fire turn-scoped **analytics** BFF GETs until that path is populated (either already present or loaded from Planets.nu **loadturn** via the ensure endpoint).

**Ensure query (`useShellContext`):**

- **Endpoint:** `POST /bff/games/{gameId}/turns/ensure` with `{ turn, perspective, username, password? }` (same credential pattern as game info refresh). Username may be empty **only** when the turn is **already** in storage (no Planets.nu loadturn); the shell enables this path when the selected game matches **`bff.show_initial_game`** from bootstrap config (dev/demo).
- **Query key:** `['bff', 'turnData', gameId, turn, perspective, loginName, credentialsRevision]` (primitives only; **do not** put the session password in the key). `credentialsRevision` increments in the session store on `setCredentials` / `clearSession` so a corrected password refetches ensure even when the username is unchanged.
- **Enabled** when shell scope is complete **and** either a non-empty login name is set **or** the “initial game without login” path applies (see `useShellContext` `turnEnsureEnabled`). If ensure is disabled because login is missing and the path above does not apply, the main area explains that turn data cannot be loaded.
- **Caching:** `staleTime: Infinity` and `refetchOnWindowFocus: false` so a stable scope does not trigger duplicate ensure POSTs; changing game, turn, perspective, login name, or credentials revision changes the key and runs **at most one** new ensure for that key. A game-info change to the game's turns invalidates its ensure queries (see **Invalidation on game-info change**).

**Why this yields a single ensure when turn and perspective change together (e.g. new game selection):**

1. **One derived scope per render:** `analyticScope` is a `useMemo` over `selectedGameId`, `selectedTurn`, `gameInfoContext.perspectives`, and the resolved viewpoint name. After `applyGameInfoRefresh` updates the shell store, React sees **one** committed render with the final game id, turn, and viewpoint -- not separate ensures for intermediate combinations.
2. **TanStack Query deduplication:** Identical query keys share one in-flight request (e.g. Strict Mode double mount, or rapid re-renders).

**Analytics gating (`MainArea.tsx`):**

- **`turnDataReady`** is `turnEnsureEnabled && ensureQuery.isSuccess` so it is never true when the query is disabled or has not finished successfully.
- Tabular and map **analytic** queries use `enabled: analyticScope != null && turnDataReady` (via `analyticFetchEnabled`). They **do not** run while the ensure query is pending or before it succeeds, so the BFF/Core never serves analytics for a turn that is still missing from storage.

**Backend idempotency:** `TurnLoadService.ensure_turn_loaded` returns immediately if the turn is already stored; otherwise it calls Planets.nu and writes **`rst`**. A **superseded pre-host turn** N reads as not stored, so ensure fetches it and overwrites it. Repeating ensure for the same turn is safe.

### Map display retention

While map analytic queries reload, the SPA keeps **MapGraph** mounted and may show the last displayable **combined map** so React Flow preserves zoom and pan. See **Map display retention** in [CONTEXT.md](../CONTEXT.md).

**Owner:** `useRetainedMapDisplay` in `packages/frontend/src/lib/useRetainedMapDisplay.ts`. Map queries in `MainArea.tsx` do **not** use `placeholderData: keepPreviousData`; TanStack Query cannot retain across turn or ensure gaps (new query keys plus `enabled: false` while **turn ensure** runs).

**Retention key:** `{ gameId, perspective }`. Clears **synchronously** when either changes so another viewpoint's planets never flash on screen. **Turn** is not part of the key -- stepping turns within the same game and viewpoint keeps the prior frame until fresh data arrives.

**Display rule:** When live `combined` has nodes, show it; otherwise show the retained snapshot if the retention key still matches. **`mapShellView`** (`MapShellView`) is derived in `useRetainedMapDisplay` via `deriveMapShellView` in `mapDisplayRetention.ts` from retention state plus turn-ensure and map-query loading inputs. Phases: **`full-loading`** with a loading message (turn or map fetch); **`showing-map`** keeps **MapGraph** mounted with `displayMapData` and sets **`showDeferredPending`** when the deferred "Loading additional map data…" overlay should appear (live data with secondary queries still pending -- false while showing a retained prior frame); **`error`** drives the full-pane error placeholder in `MainArea.tsx`. Tabular and map turn-ensure loading both use **`deriveTurnEnsureLoadingView`** in `mapDisplayRetention.ts` with **`ShellCenterPane`** in `components/shell/ShellPlaceholders.tsx`.

**Predicates:** `hasDisplayableMapData`, `deriveTurnEnsureLoadingView`, and `deriveMapShellView` in `mapDisplayRetention.ts` (unit-tested separately). Map retention during reload is expressed via the `MapFrame` discriminated union (`{ source: 'live' | 'retained'; data }` or `{ source: 'none' }`) passed to `deriveMapShellView`; a retained frame suppresses turn-ensure and deferred loading UI while the prior map stays visible.

**Turn ensure vs retention:** While a prior frame is retained, `deriveMapShellView` returns **`showing-map`** with **`showDeferredPending: false`** even when `turnEnsurePending && !turnDataReady`, so the map shell does not enter **`full-loading`** during turn reload. If **turn ensure** then fails (`turnEnsureIsError && !turnDataReady`), `MainArea.tsx` still renders the full-pane turn-error placeholder **before** the map shell body -- the retained frame is not shown alongside that error. The hook keeps reporting **`showing-map`** until scope or live data changes; only the shell layout decides whether the user sees the stale map or the error pane.

---

## 3. Frontend: Local React state (`useState` / `useRef`)

Some state stays in **component state** when it is **local to the shell** or **ephemeral UI** rather than global client or server cache:

- **View mode** (tabular vs map), **map zoom** and slider wiring, **shell error bar** rows (`ShellErrorItem[]`), and similar.

**Enabled analytic ids** and **Stellar Cartography layer toggles** live in persisted Zustand stores (see section 1), not in `App.tsx` local state. **Connections** warp, flare depth, and gravitonic knobs live in a Zustand store under `analytics/connections/` and reset on reload. **Flares** in that store is persisted in localStorage.

If a piece of UI state later needs to be shared widely, promote it to Zustand or derive it from query data rather than duplicating.

### Pending Backfill walk stops (client-only, in-memory)

`packages/frontend/src/lib/backfillWalkStop.ts` holds a module-level `Map<gameId, Promise<void>>`. It is neither Zustand nor TanStack Query: it is an ordering barrier between two client actions, not UI state and not server data, and it is never persisted.

- **Trigger:** `installBackfillWalkStopOnShellGameChange()` in `lib/backfillWalkStopOnShellGameChange.ts` is called once in `main.tsx`. It lives apart from the map so `api/bff.ts` can await the map without importing the shell store. It registers one `useShellStore.subscribe` listener that compares `selectedGameId` with the previous state. When the shell leaves a non-null game G (to another game or to null), it calls `requestBackfillWalkStop(G)`. The store starts with no game, so the first load and persist hydration never leave one; a same-game refresh leaves `selectedGameId` unchanged.
- **Chaining:** `requestBackfillWalkStop(G)` chains a `POST /bff/games/{G}/backfill-walks/stop` onto any stop already pending for G, so a rapid G to H to G to H sends G's stops in order. The entry for G is deleted when its chain settles, unless a later stop for G has replaced it.
- **Failure:** the stop is fire-and-forget. A failed stop is logged with `console.warn` and its chain resolves, so it never blocks re-entry.
- **Timeout:** `postBackfillWalksStop` aborts its POST after `BACKFILL_WALKS_STOP_TIMEOUT_MS` (5 s) through `AbortSignal.timeout`. A timed-out stop is a failed stop: it is logged and its chain resolves, so a hung stop holds G's requests for at most that long. The timeout belongs to the stop only; other requests have none.
- **Tests:** the map is module-level. Every test file that holds stops calls `resetPendingBackfillWalkStops()` in `afterEach`, so a stop one test leaves held does not block the next.
- **Await:** every BFF request goes through `bffRequest` in `api/bff.ts`, which takes a `BffRequestTarget` of `{ path, gameId }`. `gameId` is required: it names the game the request carries in its path (`/bff/games/{G}/...`), its `gameId` query parameter (analytic table, map, scores inference and the table streams), or its JSON body (compute diagnostics freeze, allowlist and single-step), and is null only for a request that names no game. A request for G awaits `pendingBackfillWalkStop(G)` before it is sent, so every request that re-enters G, including any compute submit, reaches the server after G's stop. Requests for other games and requests naming no game do not wait.
- **The stop is exempt:** `postBackfillWalksStop` sends through `sendBffRequest` in `api/bffSend.ts`, the lower-level send that `bffRequest` wraps, so a stop never waits on its own chain. No other request uses `sendBffRequest` directly.
- **Abort while waiting:** a request whose signal aborts while it waits is still held until G's stop settles; `fetch` then rejects it at once without sending. `connectAnalyticTableStream` reports that as `aborted`.

---

## 4. Backend: Stateless HTTP and persistent storage

The **Core REST API**, **BFF**, and **root server** process handle requests **without per-client in-memory session state**. There is no server-side map of "current user" or "selected game" for the SPA; each request is handled with injected dependencies (storage, config, clients).

**Durable** game info, turn blobs, credentials keys, and other stored data live **only** behind the **`StorageBackend`** abstraction (`packages/api/api/storage/`, import `api.storage`). With `storage_backend: file` (repo default), data is persisted as JSON documents at registry **breakpoints** under `storage_root` (default `./.data/`). Services use that protocol; routers do not touch concrete backends. See [design-storage-abstraction-and-crud-api.md](design-storage-abstraction-and-crud-api.md) §15 and [ADR 0001](adr/0001-breakpoint-file-storage.md).

The **BFF** does not introduce its own persistence; it shapes responses for the SPA and may call Core services according to the allowed import surface in architecture rules.

**One process service stack.** Core REST API requests, the BFF facade and the MCP adapter resolve their services from one process service stack, `api.storage_factory.get_process_service_stack()`, built by `api.services.stack.build_service_stack` over the process backend. Durable state lives in storage. Process-lived in-memory state lives on that stack: the fleet and homeworld invalidation generations, the fleet evidence-mark cache, the hull mask override revisions (`HullMaskOverrides`, which move the scores epoch) and the scores `InferenceRowScheduler` (stream bindings, global pause). Every entry point, and every orchestrator node it submits, therefore sees the same generations and the same scheduler. `storage_factory` owns the backend and the stack under one lock, and `clear_backend_cache()` drops both together (tests and separate processes only; a served process never clears). The MCP adapter keeps the stack it was built with at `create_app`. Process-wide singletons stay module-level: the compute orchestrator and worker pools (`api.compute.runtime`), the turn-info cache, the table-stream registries, the fleet table-stream scheduler and the module-level scores scheduler fallback (`get_inference_row_scheduler`). The same clear resets the table-stream registries and both table-stream schedulers; giving the table-stream schedulers the stack as their one owner is [#720](https://github.com/SteveDraper/Planets-Console/issues/720).

**Leaving a game is an explicit command, not server state.** Because the backend has no "current game", the SPA tells it when the shell leaves game G: `POST /bff/games/{G}/backfill-walks/stop` (Core: `POST /api/v1/games/{G}/backfill-walks/stop`). The command is stateless and returns 204 for any game id. It settles G's accepted Backfill earlier turns walks under the orchestrator lock and drains the queued work in a response background task; no record of the stop is kept. The client-side ordering of stops against re-entry is the pending-stop map in section 3.

---

## 5. Related documents

| Topic | Document |
|--------|----------|
| Layering and tech stack | [.cursor/rules/architecture.mdc](../.cursor/rules/architecture.mdc) |
| Storage protocol, CRUD, file backend | [design-storage-abstraction-and-crud-api.md](design-storage-abstraction-and-crud-api.md) §15 |
| Persistence ADR | [adr/0001-breakpoint-file-storage.md](adr/0001-breakpoint-file-storage.md) |
| Glossary | [CONTEXT.md](../CONTEXT.md) |
| Shell error bar and query/mutation failures | [design-shell-error-handling.md](design-shell-error-handling.md) |
| Game selection UX | [design-issue-13-game-selection.md](design-issue-13-game-selection.md) |
| Connections map analytic (reachability, flares, BFF) | [design-connections-analytic.md](design-connections-analytic.md) |
