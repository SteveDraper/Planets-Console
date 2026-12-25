# Design: Analytic exports (cross-analytic queries)

Turn analytics can query structured values from one another during Core computation. The mechanism is generic, self-describing (future analytic MCP), and independent of SPA enablement.

GitHub: issue **#93**.

Related:

- [CONTEXT.md](../CONTEXT.md) -- glossary (**Analytic export**, **Analytic query context**, **Analytic export ensure**, …)
- [Compute orchestrator](design-compute-orchestrator.md) -- DAG execution, scopes, worker pools (ADR 0005)
- [Analytics module structure](design-analytics-structure.md) -- layer roles and registration
- [Adding a turn analytic](design-adding-a-turn-analytic.md) -- checklist including exports
- [Analytic persistence ADR](adr/0002-analytic-persistence.md) -- persisted slices merged by materializers
- [Military score build inference](design-military-score-build-inference.md) -- `$.solutions` branch and streaming
- [Homeworld locator](design-homeworld-locator-analytic.md) -- `$.slots`, `$.evidence` branches (exports ship with **#33**, not #93)

---

## Goals

1. **Generic** -- not tied to one consumer (fleet, exploration route, inference priors).
2. **Uniform access** -- consumers always use **Analytic query context**; providers may delegate to `api/concepts/` internally (**concept-shim analytic**).
3. **Self-describing** -- JSON Schema tree + path-prefix scope rules + ensure dependencies per analytic; MCP can list schema and query JSONPath + scope later.
4. **Separation** -- analytics stay independent except for explicit queries; game rules remain in **game concepts**.
5. **Scoped** -- turn, **perspective**, **Player** (and options such as connection settings) on the query; ambient defaults from enclosing compute.
6. **Author pattern** -- documented fourth registration touch point beside catalog, Core handler, BFF descriptor.

Non-goals (v1 / #93):

- Nested HTTP **export query** routes (in-process `ctx.query(...)` only; MCP adapter later).
- Server knowledge of SPA sidebar enablement.
- BFF JSONPath export-query endpoints.
- **Truncated pseudo-baseline unwind** (fast mode with neutral priors at turn *N−K*) -- deferred; per-player **fleet materialization provenance** (ADR 0004) is prerequisite; truncation marker is a follow-on on top of provenance flags.
- **Homeworld locator exports** -- ship with homeworld analytic (**#33**).
- **Fleet analytic** and other consumers -- separate features after framework + provider slices land.

---

## Architecture

```
TurnAnalyticService.get_turn_analytics(...)
  builds AnalyticQueryContext (game, turn, perspective, storage, options)
  handler(ctx)  -- consumer may ctx.query(...) or ctx.probe(...)

ctx.probe(root_scope)  -- DFS declared ENSURE_DEPENDENCIES; persistence/scheduler checks only
  ensure-graph cycle -> unavailable reason ensure_cycle (no ensure side effects)
ctx.query(analytic_id, paths, scope)
  -> ensure_export(scope) -> bool   -- idempotent; True when scope needs no further ensure work
  -> export_registry materialize + JSONPath
  memo key: (analytic_id, normalized scope, normalized path set)
  resolution stack: same tuple re-entered during materialize -> hard error (exception)
  ensure-graph cycle during ensure walk -> hard error (exception)
  scope excludes TurnAnalyticsOptions connection fields (#108 skeleton; #110 keying)
```

| Piece | Location |
|-------|----------|
| **AnalyticQueryContext** | `api/analytics/export_context.py` |
| **Analytic export registry** | `api/analytics/exports/registry.py` -- **`EXPORT_REGISTRY` derived at import** from each `TurnAnalyticRegistration.export_catalog` in `TURN_ANALYTIC_REGISTRATIONS` (do not register catalogs manually here) |
| Per-analytic catalog + materializer | Wired on **`TurnAnalyticRegistration.export_catalog`**; non-empty implementations may live in `api/analytics/<id>/exports.py` |
| JSONPath engine | `api/analytics/exports/jsonpath.py` -- in-repo RFC 9535-ish subset (not `jsonpath-ng`) |
| **BFF export ensure orchestration** | `packages/bff/bff/routers/export_ensure.py` (probe + background job stream) |

Table/map handlers receive the same `ctx` and should call the same **materialize_export_tree** (or shared helpers) where the export tree is the domain source of truth.

### BFF transport (v1)

| Surface | In v1? | Purpose |
|---------|--------|---------|
| In-process `ctx.query(...)` | Yes | Cross-analytic reads during Core compute |
| BFF export **query** routes | **No** | JSONPath export queries stay Core-only |
| BFF export **ensure orchestration** | **Yes** | Probe missing steps, confirm UX, background unwind job + NDJSON progress |

---

## Analytic export ensure

Export materialization is **not** read-only. `ctx.query(...)` runs **analytic export ensure** before building the tree.

| Rule | Detail |
|------|--------|
| **Idempotent** | Re-ensure for an already terminal/persisted scope is cheap (read cache). |
| **In-flight attach** | If the same scope is already on the inference scheduler/stream, ensure attaches and reflects live state -- no duplicate jobs. |
| **Ensure scope** | Typically `(game_id, perspective, turn, player_id)` for row-scoped exports (e.g. **scores** `$.solutions.*`). No batch ensure API in v1. |
| **Unwind direction** | Turn *N* reads *N−1* only. Example chain: Fleet@N <- Scores@N <- Fleet@N−1 <- Scores@N−1 <- … |
| **Small probe** | Inline ensure allowed for cheap probe/schedule admission when step count is at or below threshold. |
| **Large probe** | Block inline ensure; user confirms; **background full-unwind job** with progress stream. |
| **Current shell turn** | Expensive work (e.g. scores inference) stays **async** -- attach stream / return `in_progress`. |
| **Historical scores** | Same admission as ambient: schedule a ``RowRun``; CP-SAT runs only on orchestrator ``tier_solve`` (thread pool), never sync on materialize/ensure. |
| **Persistence gate** | Only full-unwind authoritative results are persistable for chain use (no approximate rows in #93). |

Ensure does **not** rely on the user having opened each analytic in visit order.

---

## Analytic export ensure probe

Dry-run before expensive work:

1. DFS **provider-declared** `ENSURE_DEPENDENCIES` from the requested root scope.
2. Check persistence and scheduler status at each step (no CP-SAT, no full materialization).
3. Return missing steps `{ analytic_id, turn, player_id, status }` for confirm UI and progress denominator.

**#108 skeleton:** the in-process probe walk calls provider `is_ensure_satisfied`
when defined, otherwise `is_persisted`, plus `is_scope_ensured` on the query
context to **omit** already-satisfied scopes from the walk. Baseline scopes are
also skipped. **`is_persisted`** remains chain-complete / authoritative
persistence only; **`is_ensure_satisfied`** means probe/ensure should skip
because no further ensure *admit* work is needed (including an in-progress
scores scheduler `RowRun` -- attach, do not re-schedule). That is weaker than
**terminal scores evidence** used by fleet `turnEvidenceAtN`
(`ScoresExportDecision.is_turn_evidence_closed`): a scheduled RowRun must not
close fleet provenance, because later scores persist invalidates fleet ledgers
from that host turn. Steps that need work appear in `missing_steps` with
`status: "not_persisted"` only -- satisfied, in-progress, and baseline scopes
are omitted rather than returned with `persisted`, `in_progress`, or
`baseline`. Full status discrimination is planned for
[#109](https://github.com/SteveDraper/Planets-Console/issues/109) BFF export
ensure orchestration.

When `totalMissing` exceeds a tunable threshold, inline ensure is blocked; the SPA calls BFF orchestration to start a background job.

**Ensure-graph cycles:** if the declared `ENSURE_DEPENDENCIES` edges revisit the same
`(analytic_id, scope)` during the walk (e.g. A -> B -> A at the same turn), probe returns
root **`unavailable`** with reason **`ensure_cycle`** and performs no ensure work. BFF
orchestration should treat this as a configuration error, not an inline-able job. See
**Cycle detection** below for the distinction from resolution-stack cycles and from valid
cross-turn chains.

---

## Analytic export ensure dependencies

Each provider's `exports.py` declares upstream requirements -- **not** consumers.

```python
ENSURE_DEPENDENCIES = (
    EnsureDependency(analytic_id="fleet", turn_delta=-1, player_id="same"),
)
```

| Provider | Typical dependency |
|----------|-------------------|
| **scores** @ *N* | **fleet** @ *N−1*, same `player_id` (wired in scores `exports.py`) |
| **fleet** @ *N* | **scores** @ *N*, same `player_id` |

Probe and ensure unwind follow these edges. Cross-turn scopes differ, so unwind is **not** a cycle (see below).

**Fleet ensure-final gate (ADR 0004):** for `fleet@N` + `player_id`, `is_ensure_satisfied` is `true` only when that player's persisted ledger has **fleet materialization provenance** `(turnEvidenceAtN, priorLedgerAtNMinus1) = (true, true)`. File existence or partial gap-fill is insufficient. One player final does not imply all players final at the same turn document. An **approximate fleet** fails this gate. While **Backfill earlier turns** is on, an enabled fleet analytic or scoreboard submits the unsatisfied chain for each roster player from the shell turn back to the ensure baseline. Disabling both leaves an accepted walk running, with the rest of it at background. A shell-turn change while either toggle stays on leaves the walk you left running in that waiting band. A perspective change uses that same band. Reopening that turn brings the not-yet-executing steps back ahead. A game change stops that game's accepted walks. A **fleet evidence generation** bump stops that player's off-screen walk the same way: queued hops are dropped, an in-flight step does not persist, and the walk submits no further hop. With the setting on, a live shell or live table stream submits a new walk from that turn back to the baseline. **Compute diagnostic mode** does not exempt that walk ([Diagnostics freeze during a stale recompute](https://github.com/SteveDraper/Planets-Console/issues/619)). The homeworld locator does not submit it. The locator reads the on-disk ledger, including an **approximate fleet**, and records those ages in a **fleet-age input stamp**, with a durable **fleet-age change clock** deciding when a turn must be refined again ([Homeworld locator reading a non-final fleet ledger](https://github.com/SteveDraper/Planets-Console/issues/615)). See [design-fleet-analytic.md](design-fleet-analytic.md) sections 5.2 and 5.3.

### Compute graph and execution

Export ensure walks a **dependency DAG** of **compute scopes** declared via `ENSURE_DEPENDENCIES`. Probe, query envelopes, path-prefix rules, and ensure-final gates in this document define the **export contract**. **Scheduling, parallelism, worker backends, job wire, singleflight, and persistence coordination** are owned by the [**compute orchestrator**](design-compute-orchestrator.md) ([ADR 0005](adr/0005-compute-orchestrator.md), epic [#190](https://github.com/SteveDraper/Planets-Console/issues/190)).

At a glance:

| Topic | Where defined |
|-------|----------------|
| `ENSURE_DEPENDENCIES`, probe/query, `ExportScope` | This document |
| `ComputeScope`, node lifecycle, pools, job wire | [design-compute-orchestrator.md](design-compute-orchestrator.md) |
| Fleet per-player gap-fill grain | [design-compute-orchestrator.md](design-compute-orchestrator.md); [#179](https://github.com/SteveDraper/Planets-Console/issues/179) |

### Concurrent fleet gap-fill (scores stream + ensure)

Multiple callers can request overlapping fleet nodes for the same `(gameId, perspective, playerId)` and turn range -- fleet table stream tile, scores export ensure (`fleet` @ *N*−1), and scores inference stream **orchestrator `background`-band** `fleet@(host_turn - 1)` warm ([#200](https://github.com/SteveDraper/Planets-Console/issues/200)). They are not semantic conflicts when materialization inputs match; see [design-fleet-analytic.md](design-fleet-analytic.md) section 5.1. Export ensure may finish `fleet@(N - 1)` before the stream's first `complete` with `fleetTorpInputStatus: pending` -- acceptable per section 8.8.5 of [design-military-score-build-inference-implementation.md](design-military-score-build-inference-implementation.md). Coordination: [#161](https://github.com/SteveDraper/Planets-Console/issues/161) (singleflight, forward unwind); per-player scope: [#179](https://github.com/SteveDraper/Planets-Console/issues/179).

### Ensure dependency target validation

Every **non-empty** provider catalog is checked at registry build time: each `ensure_dependencies` entry must reference an `analytic_id` that exists in the same registry and has a **non-empty** export catalog. Empty catalogs declare no queryable surface and are not valid ensure targets.

| When | Where | On failure |
|------|-------|------------|
| **Production import** | `EXPORT_REGISTRY` build in `exports/registry.py` (`validate_ensure_dependency_targets`, `role="production"`) | `RuntimeError` at process startup |
| **Test fixture merge** | `merge_export_registry(...)` after overlaying extra catalogs (`role="merged"`) | `RuntimeError` when the harness or test imports the merged registry |
| **Ensure walk** | `walk_dependency_tree` before recursing into each dependency (`validate_ensure_dependency_target`, `role="query"`) | `RuntimeError` -- miswired edges are not silently skipped |

Authors should treat miswired `ensure_dependencies` as a **configuration error** caught at import (or fixture merge), not as a deferred `ctx.query` failure. The query-time check is a fail-loud safety net if a registry is assembled without going through `validate_export_catalogs` / `merge_export_registry`.

Typical failure messages:

- `ensure_dependencies references missing analytic_id` -- target id not in the registry
- `ensure_dependencies references empty catalog` -- target exists but `is_empty` (e.g. `empty_export_catalog_for`)

Empty provider catalogs skip ensure-target validation entirely (no `ensure_dependencies` to validate).

### Ensure baseline

Unwind stops when:

1. **Already satisfied** -- step is persisted/terminal or in-flight with attachable state.
2. **Analytic-specific baseline** -- e.g. **fleet** @ turn 1 has implicit empty composition; **scores** @ turn 1 has no **fleet** @ turn 0 (game-start neutral priors).
3. **Accelerated-start floor** -- when `settings.acceleratedturns = N` (`N > 0`) and the requesting scope turn is **at or above N**, ensure unwind and fleet gap-fill treat turn **N** (first reliable scoreboard row) as the baseline. Dependencies on turns `1..N-1` are skipped (same as turn 0), even if those turns are stored, because scoreboard data there is unreliable and peer views are often missing while accelerated start is still open. Scopes below N still use the ordinary turn-1 baseline.
4. **Storage floor** -- if a dependency turn *at or above* the ensure floor is not stored for the **perspective**, probe reports `turn_not_stored` (root **unavailable**), not a neutral baseline. Compute DAG planning (`submit` / `ensure_scopes`) auto-fetches those turns when a login-backed `ensure_turn` hook is on the query context; otherwise it fails with `ValidationError`.

---

## One value schema tree per analytic

Each turn analytic publishes **one** JSON-shaped **analytic export value schema** (JSON Schema dict in `exports.py`). Structure does **not** vary by scope -- scope selects which slice of the tree is populated.

### Map the analytic's normal output shape

Export trees should **mirror the analytic's canonical domain output**, not ad hoc projections tuned for one consumer. Cross-analytic callers query the same structures the analytic already produces for row inference, table/map handlers, or persistence -- so a held top-K explanation stays one queryable solution object (ships, aggregates, arithmetic together), not flattened arrays that lose grouping.

Practical rules:

| Rule | Detail |
|------|--------|
| **Prefer existing wire/persistence shapes** | Reuse serializers and field names from the analytic's normal output (e.g. scores held `solutions[]` matches inference row wire). |
| **Lifecycle in `meta`** | Materialization status (`searchStatus`, `solutionsHeld`, …) lives under `$.meta`; domain payloads stay separate. |
| **Ordering semantics** | Document array ordering in the catalog (e.g. `$.solutions[0]` = top ranked explanation). |
| **Projections are queries, not schema** | Consumers may JSONPath into nested fields (`$.solutions[0].shipBuilds[0]`); the schema still owns full solution objects. |

### Self-describing field descriptions (#98)

Every property node in **`value_schema`** must carry a non-empty JSON Schema **`description`**. Registry import validates non-empty catalogs at startup (and fixture catalogs merged in tests). Future **analytic MCP** adapters (issue **#98**) surface these strings so clients can discover export trees without reading implementation code.

| Rule | Detail |
|------|--------|
| **Root + branches** | The schema root and every declared `properties` entry need descriptions. |
| **Array items** | When `items` is an object with `properties`, the items schema and each nested property are described too. |
| **Open objects** | Branches with evolving payloads (e.g. `diagnostics`) may use `additionalProperties`; document known top-level keys and describe the branch role. |
| **Wire names** | Descriptions explain semantics; renaming wire fields still requires a coordinated contract change. |

Example branches (scores):

```json
{
  "meta": {
    "searchStatus": "complete",
    "solutionsHeld": 2,
    "hostTurn": 41
  },
  "status": "exact",
  "solutions": [
    {
      "objectiveValue": 99,
      "actions": [ { "actionId": "planet_defense_posts_added_total", "label": "…", "count": 3 } ],
      "shipBuilds": [ { "hullId": 12, "engineId": 5, "comboId": "…", "…": "…" } ],
      "militaryScoreArithmetic": { }
    }
  ],
  "diagnostics": { },
  "hullCatalogMask": { "enabledHullIds": [1, 2, 3] }
}
```

`$.solutions` uses the same held top-K shape as scores row inference wire/persistence. For each scoreboard turn scope, **`$.solutions`** is the authoritative functional branch: it describes the **host turn implied by that row** (`hostTurn = scoreboardTurn - 1`), including accelerated backfill rows and split segments. Export materialization **normalizes per scope** -- when a persisted inference row carries multiple accelerated segments in **`hostTurnTargets`** (wire/persistence-only on inference rows, **not** an export tree branch), the materializer selects the matching segment and exposes only **`$.solutions`** for the requested scoreboard turn. Cross-analytic consumers query **`$.solutions`** at the correct scoreboard turn; they must not parse **`$.diagnostics.accelerated_segments`** or **`hostTurnTargets`**. A consumer that needs another host turn from the same row uses the scores module's typed selector, `payload_for_host_turn_from_row` (fleet at the first reliable turn takes the accelerated window's builds this way). **`$.diagnostics`** is optional and for developer panels only; cross-analytic ingest must not depend on it. `$.solutions[0]` is the full top explanation (all `shipBuilds` and `actions` for that rank). `$.meta.searchStatus` carries lifecycle only.

Product **`status`**, leftover (`unexplainedMilitaryDelta2x` or tagged **unknown-loss leftover**), **`placeholders`**, **`latticeSignatures`**, **`departureReceivers`**, and **`donorLedgers`** are siblings of **`$.solutions`**. Residual / `no_exact_solution` rows expose leftover plus `placeholders` (unknown military ship hull `-1` and observation-derived generic freighter hull `0` when remainders are positive). `uncharacterized_roster` rows expose tagged leftover, **placeholder departure**s, and lattice signatures; a bound leftover is not a point `unexplainedMilitaryDelta2x`. Any row whose public scoreboard pairing was classified exposes its **departure receiver**s; an empty array means none were found, and the branch is omitted when the row did not record them. `donorLedgers` has the ledger coverage of each warship donor; an empty array means the row had none, and the branch is omitted when the row was not evaluated or is still being solved. A warship arrival in `$.solutions[].actions[]` lists the donor's matching fleet records as `donorRecords`. Admission-skip rows expose per-reason `status` and empty `placeholders` with leftover omitted. Do not collapse skip / residual / no-solution / roster into the five generic `searchStatus` values. Stale `$.solution.ships` / `$.solution.diagnostics` paths are gone.

**`objectiveValue` (Plausibility):** each solution's `objectiveValue` is the **inference solution rank weight** shown in the UI as *Plausibility*. Higher integer = more plausible. It is built from **scaled log-probability prior terms** (Laplace-smoothed histogram weights on magnitude bins and ship combos, composed additively in the solver objective) plus **non-likelihood ranking heuristics** (partial weapon-slot fill penalties, tier-overflow penalties). Consumers may treat it as **plausibility on a pseudo log-likelihood scale**: monotonic with prior support and useful for ordering held explanations, but **not** a calibrated probability, percentage, or exact joint log-likelihood (bucketed aggregates use one bin penalty per action, not per-unit iid terms). The wire field name `objectiveValue` is retained from the CP-SAT solver; do not rename without a coordinated contract change.

Example branches (homeworld locator -- **#33**, not #93):

```json
{
  "slots": [ … ],
  "orphans": [ … ],
  "evidence": [ … ]
}
```

**Concept-shim (connections):** tree wraps **Connections engine** output (routes, reachability) with connection **options** taken from scope/options, not duplicated concept logic.

---

## Scope

Scope parameters on each query:

| Param | Typical default | Notes |
|-------|-----------------|-------|
| `game_id` | ambient | Always from context |
| `turn` | ambient shell turn | Parametric for cross-turn chains |
| `perspective` | ambient | Whose stored turns are visible |
| `player_id` | often **required** for scoreboard rows | Does not default from viewpoint name |
| Connection options | from `TurnAnalyticsOptions` | Affect values, not tree shape |

### Connection options excluded from scope identity (#108)

The #108 export-framework skeleton defines **`ExportScope`** as
`(game_id, perspective, turn, player_id)` only. Connection fields on
**`TurnAnalyticsOptions`** (`connection_warp_speed`, `connection_gravitonic_movement`,
`connection_flare_mode`, `connection_flare_depth`, `connection_include_illustrative_routes`)
are ambient on **`AnalyticQueryContext.options`** and are **not** fingerprinted in:

- query memo keys (`ResolutionKey`)
- materialized-tree cache (`(analytic_id, ExportScope)`)
- ensure idempotency sets
- cycle-detection stack keys

That is intentional for the skeleton: most analytics do not depend on connection
settings, and scope stays small. **Connections exports ([#110](https://github.com/SteveDraper/Planets-Console/issues/110))**
must define correct cache keying (e.g. an options fingerprint on scope or a
connections-specific memo partition) before callers can vary connection options
within one request and get distinct cached export trees.

**Path-prefix scope rules** in the catalog (examples):

| Prefix | Rule |
|--------|------|
| `$.solutions.*` | requires `player_id` |
| `$.status` | requires `player_id` (product inference outcome) |
| `$.placeholders.*` | requires `player_id` |
| `$.leftover` | requires `player_id` (tagged leftover, including unknown-loss bound) |
| `$.latticeSignatures.*` | requires `player_id` (uncharacterized roster lattice alternatives) |
| `$.departureReceivers.*` | requires `player_id` (players that may have received the row's departures) |
| `$.donorLedgers.*` | requires `player_id` (ledger coverage of the row's warship donors) |
| `$.unexplainedMilitaryDelta2x` | requires `player_id` (residual leftover) |
| `$.diagnostics.*` | requires `player_id` (scores row inference diagnostics) |
| `$.evidence.*` | uses ambient **perspective** only; override forbidden |
| `$.slots.*` | game-global; turn param ignored (baseline resolved inside materializer) |

Missing stored turn at requested **perspective** -> root **`unavailable`: `turn_not_stored`**. Do not silently fall back to ambient turn.

---

## JSONPath queries

- Dialect: **JSONPath** (RFC 9535-ish subset).
- Catalog documents **ordering semantics**: e.g. `$.solutions` sorted descending by **inference solution rank weight** (`objectiveValue`), so `$.solutions[0]` is the top held explanation.
- **Batched export query:** one scope binding, multiple paths, e.g. `["$.solutions[0]", "$.meta.searchStatus"]`.

### Path results (under root `ok`)

| Path result | Meaning |
|-------------|---------|
| **`value`** | Selector matched; JSON payload |
| **`none`** | Valid selector, zero matches (e.g. empty `solutions` array -> `$.solutions[0]`) |
| **`invalid_path`** | Not allowed by catalog or bad syntax |

Root **`unavailable`** when the tree cannot be established for scope. **`query`** returns an
envelope; **`probe`** uses the same reason strings where applicable.

| Reason | Typical cause |
|--------|----------------|
| **`turn_not_stored`** | Requested or dependency turn not in storage for **perspective** |
| **`invalid_scope`** | Path-prefix rule violated (e.g. `$.payload.*` without `player_id`) |
| **`empty_catalog`** | Analytic has no queryable export surface yet |
| **`ensure_blocked`** | Missing-step count exceeds inline threshold (`query` only) |
| **`ensure_cycle`** | `ENSURE_DEPENDENCIES` graph revisits the same `(analytic_id, scope)` (**`probe` only**; see **Cycle detection**) |
| **`unknown_analytic`** | `analytic_id` not in export registry |

**Important:** `none` is not bad data. **`complete`** meta + `none` on `$.solutions[0]` = authoritative "no held explanations."

### Projections on empty arrays

| Path | `solutions: []` |
|------|-----------------|
| `$.solutions[0]` | **`none`** |
| `$.solutions[0].shipBuilds[0]` | **`none`** |
| `$.solutions` | **`value: []`** (branch exists, empty) |

---

## Analytic export meta

`$.meta` carries **materialization lifecycle**, not solver-specific outcomes.

### `searchStatus` (generic)

| Status | Consumer action (e.g. fleet) |
|--------|--------------------------------|
| **`not_started`** | Warn; offer refresh / start background ensure |
| **`in_progress`** | Warn; offer refresh |
| **`paused`** | Warn; offer refresh / resume |
| **`stopped`** | Warn; partial or empty; offer refresh |
| **`complete`** | Trust path results, including **`none`** |

When materializing from the live inference scheduler, ladder state with **`time_limited=True`** maps to export **`stopped`**, not **`in_progress`**. The solver may still hold partial top-K solutions, but that outcome is terminal for export lifecycle: consumers should warn and offer refresh rather than wait for further progress on the same run. On an accelerated row this applies only to the last segment: a time limit on an earlier one ends that segment, not the row, which stays **`in_progress`** because another segment is solved next. A ladder marked cancelled is **`stopped`** on any row and any segment, with or without a time limit. A running solve marks the ladder when it sees the cancel; a ladder not yet marked exports as it did before the cancel.

A live ladder serves the export only when it was computed for the export's **scores epoch** (the fleet@(N-1) term plus the player's hull mask revision, read from one mask snapshot before anything else is gathered). A ladder from an older scores epoch, or one no claim has rebuilt yet, exports as **`in_progress`** with nothing held (no solutions, diagnostics or tier emissions) until its rebuild runs; a global pause still reports **`paused`**. `hullCatalogMask` comes from the same mask snapshot, so a live ladder's solutions are never shown beside a mask from another revision.

A live ladder of an accelerated row serves only the segment for the host turn the row shows: nothing held before that segment starts, the ladder itself while it solves, and the finished segment's solve while another segment solves. **`searchStatus`** describes the whole row, not the segment it shows: a row whose own segment has finished stays **`in_progress`** while another segment solves, until the row completes or is **`stopped`** under the rules above.

The export also re-checks that revision after the rows are read: when the published mask revision is no longer the one the export was built from (a mask change landed while it was gathered, or since an earlier read in the same request), it is built again, up to three more times. If the revision is still moving after that, a query or hatch read fails with **409** (retryable); the orchestrator's materialize and tier-solve wire builds take the last result instead, since a step built on a moved revision is discarded by its scores epoch.

Do **not** warn on **`complete`** even when all solution paths are **`none`**.

**Analytic freshness** (turn-load only, Provisional, Partial, first compute in progress, complete) is the on-screen per-player state of the fleet and scoreboard tables ([design-fleet-analytic.md](design-fleet-analytic.md) §8.4). It is not `searchStatus` and it does not replace this field.

Optional: **`solutionsHeld`**, **`hostTurn`**.

Solver-specific lifecycle must not enter **`searchStatus`**. Scores product `status`, leftover (`unexplainedMilitaryDelta2x` or tagged **unknown-loss leftover**), `placeholders`, **lattice signature**s, and **departure receiver**s live on the functional export tree as siblings of `$.solutions` ([Inference product-status persist and stream contract](https://github.com/SteveDraper/Planets-Console/issues/360) / design §3.8; shipped by [Scores analytic exports](https://github.com/SteveDraper/Planets-Console/issues/97)). Band residual and named compute failures stay under **`$.diagnostics`**. Accelerated segment detail may appear in **`$.diagnostics`** for debugging; the export tree exposes functional per-host-turn solutions only via **`$.solutions`** at the correct scoreboard turn (export normalizes split-row **`hostTurnTargets`** from persistence into scope-local **`$.solutions`**); in-process, `payload_for_host_turn_from_row` selects one host turn from a stored row.

---

## Cycle detection

Two mechanisms apply during in-process export resolution. They use different keys and
different surfaces.

### Resolution-stack cycles (`query` / materialize)

While materializing and resolving paths, the context keeps a **resolution stack** keyed by:

```
(analytic_id, normalized scope parameters, normalized path set)
```

Normalized scope parameters are **`ExportScope`** fields only; connection options
on **`TurnAnalyticsOptions`** are excluded (see **Connection options excluded from
scope identity** above).

- Re-entering the **same** key during one `query(...)` (e.g. materializer calls back into `query` with identical scope and paths) -> hard error (`ExportCycleDetectedError`, HTTP 422).
- Cross-turn chains are **not** cycles: fleet turn *N* -> scores turn *N−1* -> fleet turn *N−1* differ in scope.
- Different paths at same scope (`$.solutions[0]` vs `$.diagnostics`) are **not** a cycle.
- Per-request memoization for identical keys.

### Ensure-graph cycles (`ENSURE_DEPENDENCIES` walk)

The probe and pre-ensure walk DFS **provider-declared** `ENSURE_DEPENDENCIES`. Revisiting
the same `(analytic_id, ExportScope)` on the active walk stack is an **ensure-graph
cycle** (invalid catalog wiring). Cross-turn unwind is **not** a cycle: scopes differ by
turn.

| Surface | Ensure-graph cycle behavior |
|---------|----------------------------|
| **`probe(...)`** | Root **`unavailable`**, reason **`ensure_cycle`**; no ensure callbacks, no missing-step denominator |
| **`query(...)`** | `ExportCycleDetectedError` (same exception type as resolution-stack cycles) |

BFF export-ensure orchestration should call **probe** first; **`ensure_cycle`** means the
job cannot proceed until catalog dependencies are fixed, not that the user should confirm
inline ensure.

---

## Availability vs enablement

Export queries ignore SPA sidebar enablement (**client preference** in localStorage). Enablement controls table/map wire fetches only.

---

## Author registration

Fourth touch point (required; empty catalog allowed): set **`export_catalog`** on the analytic's **`TurnAnalyticRegistration`** in `packages/api/api/analytics/<id>.py`. **`EXPORT_REGISTRY`** in `exports/registry.py` is built automatically from those registrations -- **do not** add manual entries there.

```python
from api.analytics.exports.empty import empty_export_catalog_for

REGISTRATION = TurnAnalyticRegistration(
    catalog_entry=catalog_entry(ANALYTIC_ID),
    compute=compute_my_analytic,
    export_catalog=empty_export_catalog_for(ANALYTIC_ID),  # or a real AnalyticExportCatalog
)
```

| Catalog state | Author action |
|---------------|---------------|
| **Empty (no queryable exports yet)** | `export_catalog=empty_export_catalog_for(ANALYTIC_ID)` inline on registration (no stub `exports.py` required) |
| **Non-empty** | Define catalog in `packages/api/api/analytics/<id>/exports.py`, import `EXPORT_CATALOG`, pass `export_catalog=EXPORT_CATALOG` on registration |

Non-empty `exports.py` modules typically export an **`AnalyticExportCatalog`** (or build one inline) with:

| Field / hook | Purpose |
|--------------|---------|
| **`value_schema`** | JSON Schema dict for the one tree; every declared property must include a non-empty `description` (validated at registry import; surfaced by future MCP -- #98) |
| **`path_prefix_scope_rules`** | Scope validation by path prefix |
| **`ordering_semantics`** | Documented array ordering for index paths |
| **`ensure_dependencies`** | Provider-declared upstream ensure edges |
| **`ensure_export(ctx, scope) -> bool`** | Idempotent ensure; returns True when the scope needs no further ensure work (optional if materialize-only) |
| **`materialize_export_tree(ctx, scope) -> dict`** | Build tree after ensure (memoized on ctx) |

Import-time validation in `exports/registry.py` (`validate_export_catalogs`):

1. Every `TURN_ANALYTIC_CATALOG` id must have a matching `export_catalog` on its registration (no missing or extra ids).
2. Every **non-empty** catalog's `ensure_dependencies` must point at registry ids with **non-empty** catalogs (see **Ensure dependency target validation** above).
3. Every **non-empty** catalog with `ensure_dependencies` must provide `ensure_export`.

`EXPORT_REGISTRY` is built once at import; any mismatch raises `RuntimeError` before the server accepts traffic. Tests that add fixture catalogs use `merge_export_registry`, which re-runs ensure-target validation on the merged map.

See [Adding a turn analytic -- Core exports](design-adding-a-turn-analytic.md#23-core--exports-required).

---

## Consumer examples (future)

### Exploration route

```python
routes = ctx.query(
    "connections",
    paths=["$.routes"],
    scope={"turn": ambient_turn},
)

hw = ctx.query(
    "homeworld-locator",
    paths=["$.slots[?(@.perspective==3)].planetId"],
    scope={},
)
```

### Fleet analytic

```python
prior = ctx.query(
    "scores",
    paths=["$.solutions[0]", "$.meta.searchStatus"],
    scope={"turn": turn - 1, "player_id": player_id},
)
if prior.paths["$.meta.searchStatus"].value != "complete":
    mark_row_warning("Prior-turn build inference not complete")
top_build = prior.paths["$.solutions[0]"].value  # full top explanation when present
```

### Inference fleet overlay (#87, #156)

Prior-turn fleet export at `(turn - 1, player_id)` supplies **belief-set** component histograms for scores inference. Glossary: `CONTEXT.md` (**Inference fleet launcher belief set**, **Inference component tech-gap prior**).

```python
composition = ctx.query(
    "fleet",
    paths=[
        "$.composition.launcherTypes",   # #87 belief set
        "$.composition.hullTypes",     # #156 ceilings
        "$.composition.engineTypes",
        "$.composition.beamTypes",
        "$.composition.maxTechLevel",
    ],
    scope={"turn": turn - 1, "player_id": player_id},
)
```

**#87 (torp slice):** derive **inference fleet launcher belief set** from `launcherTypes` (sighted + inferred option-set union). Drives **inference aggregate admission** on early torp tiers and **inference torp misalignment penalty** (`fleetInferenceTuning.torpMisalignmentLogPenalty` in tier policy YAML). Empty histogram: no early torp admission; all types strongly down-weighted at **inference torp escape tier**. Absent overlay behaves like empty belief set (not legacy full admission).

**#156 (follow-on):** per-axis tech ceilings from the same composition rows; **inference component tech-gap prior** via `fleetInferenceTuning.componentTechGapLogPenaltyPerLevel`. No positive histogram boosts beyond **inference build prior** (#86).

Production wiring: **#133**. Stream diagnostics and SPA UX: **#158** (see [design-military-score-build-inference-implementation.md](design-military-score-build-inference-implementation.md) section 8.8.5). Catalog filter widens for collision twins use step-local `includeComponentIds` (#226), not a cancelled #78 resolve-time overlay.

See [design-military-score-build-inference-implementation.md](design-military-score-build-inference-implementation.md) section 8.8.

---

## Future MCP

Same materializers and catalog metadata. The MCP surface is a hybrid ([ADR 0017](adr/0017-mcp-catalog-named-tools-and-export-hatch.md)): **MCP named gameplay tool**s and **MCP shell tool**s for distilled questions, plus this **MCP export query hatch** -- not a JSONPath over **TurnInfo**, not a named tool per export path. Exact v1 names: [ADR 0022](adr/0022-mcp-v1-named-tool-catalog.md).

The hatch is three tools ([ADR 0020](adr/0020-mcp-export-hatch-describe-query-ensure.md)) -- not table/map GET twins, not **table stream**s, not a query that starts ensure:

- `list_analytic_exports` -- optional `analytic_id`; `detail=summary|full`. Omit id defaults to **MCP export catalog summary**; named id defaults to full catalog (value schema, path-prefix rules, ordering semantics, ensure dependencies). Omit-id + `detail=full` is refused ([ADR 0024](adr/0024-mcp-result-size-and-query-cost.md)).
- `query_analytic_export(analytic_id, scope, paths[])` -- same result envelope as Core **analytic export hatch-read** (`AnalyticQueryContext.hatch_read`: ensure-final materialize), not `ctx.query` (which admits ensure). Does not admit new **analytic export ensure**. Materializes only persisted / ensure-final. Otherwise `unavailable` with `needs_ensure` or `in_progress`. Agent polls until `ok`. Successful payloads are capped by the **MCP hatch result budget** ([ADR 0024](adr/0024-mcp-result-size-and-query-cost.md)). JSONPath stays the Core subset; top-K is a batched index list, not a slice. Hatch parity tests: [ADR 0025](adr/0025-mcp-testing-and-contract.md).
- `ensure_analytic_export` -- optional `dry_run` = **analytic export ensure probe**. Live call returns immediately `already_satisfied` or `accepted`. Admit is Core **analytic export ensure** in-process at `background` (orchestrator via [Export ensure + gap-fill migration](https://github.com/SteveDraper/Planets-Console/issues/204)); not a waiter, not a `ComputeRequest` tool, and not blocked on [Compute orchestrator (phase 3): uniform BFF compute API](https://github.com/SteveDraper/Planets-Console/issues/203). [How this MCP product relates to orchestrator phase 3](https://github.com/SteveDraper/Planets-Console/issues/320). No MCP Tasks in v1.

No second implementation path. Auth and identity for the adapter: [ADR 0014](adr/0014-mcp-login-identity-and-visibility.md) (**MCP login identity**, **MCP visibility ceiling**). **Viewpoint eligibility** of the named slot: [ADR 0019](adr/0019-viewpoint-eligibility-in-core.md). Scope on query and ensure is the same per-call **shell context** as other turn-scoped MCP tools ([ADR 0018](adr/0018-mcp-shell-context-binding.md)); list is login-only. First-slice human-parity (TurnInfo is **MCP TurnInfo fallback**, not the advisor API): [ADR 0016](adr/0016-mcp-turninfo-fallback-and-disk-proximity.md). Testing and contract (no OpenAPI; Core owns hatch-read gates; adapter owns envelope equality): [ADR 0025](adr/0025-mcp-testing-and-contract.md). Design index: [design-mcp.md](design-mcp.md).

### Deferred: truncated pseudo-baseline

Stopping unwind at turn *N−K* with neutral priors/empty fleet may return faster approximate results. **Not in initial F7 work.** [ADR 0004](adr/0004-fleet-per-player-persistence-and-ensure-provenance.md) defines per-player provenance for fleet; truncated unwind adds an explicit truncation marker on top. Invalidation when deeper history is later ensured remains required for any fast mode.

---

## Testing

### Framework fixture analytics (required)

Production catalog stays unchanged. Framework tests use **test-only** mutual-dependency fixture analytics under `packages/api/tests/fixtures/export_framework/` (e.g. `export-test-alpha` / `export-test-beta`), registered via a test harness -- **not** in `TURN_ANALYTIC_CATALOG`.

Must cover: probe step counts, threshold policy, inline vs background ensure, unwind to baseline, `turn_not_stored`, `ensure_cycle` on probe, resolution and ensure-graph cycle detection, diamond DAG dedupe, memoization, `none` vs `unavailable`, cross-turn chain allowed.

### Per-analytic and integration

- Unit tests per `exports.py`: materialize against fixtures; JSONPath golden paths; path-prefix scope rejection.
- **Connections** and **scores** export golden tests.
- Registry: every production catalog id has `export_catalog` on its registration; `EXPORT_REGISTRY` validates catalog sync and ensure dependency targets at import; `merge_export_registry` validates merged fixture catalogs; empty catalogs skip ensure-target checks.
- **Analytic export hatch-read** ([#333](https://github.com/SteveDraper/Planets-Console/issues/333)): Core tests own ensure-final / `needs_ensure` / `in_progress` vs `ctx.query` (fixture alpha/beta gates; **connections** empty-catalog equality). `mcp_adapter` tests (when the adapter ships) assert tool envelope equality to `AnalyticQueryContext.hatch_read` (fixture + **connections**) and must not re-golden export trees ([ADR 0025](adr/0025-mcp-testing-and-contract.md)).

---

## #93 implementation slices

| Slice | Issue | Deliverable |
|-------|-------|-------------|
| **#93a** | [#108](https://github.com/SteveDraper/Planets-Console/issues/108) | `export_types`, `export_context` (query, probe, ensure), `export_registry`, JSONPath resolver, handler plumbing, empty catalogs for current production analytics, **fixture pair tests** |
| **#93b** | [#109](https://github.com/SteveDraper/Planets-Console/issues/109) | BFF export ensure orchestration (probe + background job NDJSON stream) |
| **#93c** | [#110](https://github.com/SteveDraper/Planets-Console/issues/110) | `connections/exports.py` -- concept-shim reference |
| **#93d** | [#111](https://github.com/SteveDraper/Planets-Console/issues/111) | `scores/exports.py` -- `$.solutions`, `$.meta`, scheduler/persistence; **`ENSURE_DEPENDENCIES = ()`** until fleet ships |
| **Follow-on** | Homeworld exports (**#33**); [fleet analytic](design-fleet-analytic.md) F7 per-player provenance ([ADR 0004](adr/0004-fleet-per-player-persistence-and-ensure-provenance.md)); truncated unwind after provenance ships |
