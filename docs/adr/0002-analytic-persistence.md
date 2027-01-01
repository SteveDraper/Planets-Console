# Analytic persistence in the logical store

Status: accepted

Some **turn analytics** are expensive to recompute and accumulate state across turns or user edits. The **homeworld locator** is the first consumer: it caches inferred **homeworld candidates**, merges **homeworld inference evidence** from later turns, and stores durable **asserted** provenances (ownership and location axes) that must survive inference refreshes ([ADR 0010](0010-homeworld-assertion-provenance-strength.md)). **Scores inference row persistence** (issue #83) is the first **turn-scoped** consumer: terminal **military score build inference** results per scoreboard row. Re-running full inference on every map/table request or holding results only in browser storage would waste work and lose cross-session annotations.

We persist analytic output **server-side** under a dedicated path convention, not at the game root (which would collide with future keys like `info` or ad-hoc feature blobs):

- **Game-global:** `games/{gameId}/analytics/{analytic_id}`
- **Perspective supplement:** `games/{gameId}/{perspective}/analytics/{analytic_id}/...` (nested keys such as `evidence` live inside the document at the analytic-id breakpoint)
- **Turn-scoped supplement:** `games/{gameId}/{perspective}/turns/{turn}/analytics/{analytic_id}/...` (one JSON document per shell turn and **perspective**, **separate** from the **TurnInfo** file at `.../turns/{turn}`)

These paths are registered as breakpoints in `boundaries.py`:

- `games/*/analytics/*`
- `games/*/*/analytics/*`
- `games/*/*/turns/*/analytics/*`

Longest-prefix rules match ADR 0001: one JSON **document** per breakpoint; trailing segments are in-document keys. The turn-scoped pattern is longer than `games/*/*/turns/*`, so `games/{id}/{perspective}/turns/{turn}/analytics/scores` is its own file, not nested inside the **TurnInfo** document. **Core** owns read, merge, invalidation, and write (including `POST .../analytics/{analytic_id}/assertions` upserts). The **BFF** shapes responses for the SPA and proxies mutations; it does not touch **StorageBackend** directly.

**Record shape (homeworld):** machine evidence and **asserted** provenances live in typed provenance lists on the ownership and location axes; map/table **homeworld candidate records** are a materialized view (derived confidence / owner / asserted cue). Recompute must not drop **asserted** provenances unless the user revokes them. See [ADR 0010](0010-homeworld-assertion-provenance-strength.md).

**Split scope:** game-global state holds facts shared across viewers (homeworld **asserted** provenances, **Scores** hull catalog mask overrides, and other game-wide analytic annotations). Perspective supplements hold sensor-picture-dependent accumulation (e.g. homeworld evidence from turns stored for that **perspective** only). Turn-scoped supplements hold computed output tied to one **inference host turn** at one **perspective** (e.g. completed build-inference rows). For homeworld, a thin merge layer above persistence read unions game-global asserts with the shell evidence aggregate so processing sees one provenance list per axis.

## Scores inference row persistence (#83)

Logical path: `games/{gameId}/{perspective}/turns/{hostTurn}/analytics/scores/inference_rows/{playerId}` (one file per player). A shared `.../analytics/scores` document that still holds an `inference_rows` map is split into those files by the storage migration in [ADR 0033](0033-storage-versioned-breakpoint-migrations.md) when the directory opens, then removed when nothing else remains. Scores reads do not detect that shape. Row-content upgrade stays on read, in memory only: a read never writes the upgraded row back.

- **Write gate (shipped, #366; `uncharacterized_roster` added #489):** persist terminal `complete` outcomes with functional status `exact`, `no_exact_solution`, `moderate_residual`, `mine_score_residual`, or `uncharacterized_roster`; also fallback-complete **inference admission skip** statuses (`viewpoint_owner`, `dead`, `full_alliance`, `horwasp`, `no_prior_turn`, `player_not_found`) plus `invalid_problem` / `solver_error`, and `stopped` / `time_limited` for turn-evidence close. See [Inference product-status persist and stream contract](https://github.com/SteveDraper/Planets-Console/issues/360) / design §3.8. Do not persist `fetch_error`, in-progress, or `paused`.
- **Durable payload:** status, summary, solutions, `placeholders`, leftover (point `unexplainedMilitaryDelta2x` or tagged **unknown-loss leftover**), `latticeSignatures`, exact-set `departurePins`, `departureReceivers` (`[]` when none were found, absent when not recorded), `donorLedgers` (`[]` when the row had no warship donor, absent when not evaluated), `searchEffort` (the **search effort level** and whether its limits cut the search off, absent when no search ran), and host-turn functional targets. Do **not** persist solver `diagnostics` (action catalogs / ship-build combo lists and band residual belong on the wire and in memory only). Do not write a point leftover number for an unknown-loss bound.
- **Stream replay:** on table-stream open, replay valid rows as a single terminal `complete` event (full solutions embedded); do not schedule tier jobs for cache hits.
- **Invalidation:** hull catalog mask save/reset for one **Player** deletes that player's stored rows at every host turn and **perspective** of the game, inside the mask key hold and before the mask-file write (host-turn documents and other players' rows stay); then one durable fleet evidence bump per affected **perspective** (one with swept rows, with a live scoreboard row of that **Player**, or the request **perspective**), from its earliest such turn, wakes that player's live rows there by **in-place row reschedule** (see **Scores inference row invalidation** in `CONTEXT.md`). The change also moves the player's scores epoch at every turn and **perspective** (the hull mask revision, [#656](https://github.com/SteveDraper/Planets-Console/issues/656)), so in-flight scores steps across the change are discarded; turn document `put` at turn *T* deletes that turn's inference row files and any leftover shared scores document at `.../turns/{T}/analytics/scores` and, when *T-1 >= 1*, the same pair at `.../turns/{T-1}/analytics/scores` (pair-aware), and the pair at *T+1* too when stored board *T+1* depends on *T* (its omitted change columns are derived from *T*'s totals) or that lookup fails; only such a widened write first bumps the fleet player epoch and the turn generation at *T* of every owner on boards *T* and *T+1*, so an admission-skip write (guarded by the scores epoch it took before loading its turn) or a fleet write built on the stale board *T+1* is refused; if the open stream matches the cleared host turn, **in-place full-table reschedule**. User **scores inference recompute** (`POST .../inference/recompute`) clears host-turn persistence, full-table reschedules in-place while still paused, then clears **inference global pause** (even when the reschedule fails).
- **Row supersede reports:** every row mutation that removes or overwrites stored rows (one row's delete, a host turn's delete, the turn-write pair delete, the hull mask sweep, and a guarded persist over an existing row) returns a `RowsSuperseded` report naming the game's rows by **perspective**, **Player** and host turn. A guarded persist tells an overwrite from a first write with one listing of the host turn's row files inside its guard hold, never a row read, and hands the report to its `on_row_persisted` callback. Only a **re-run** (a stored row solved again at a higher **search effort level**) also reads the stored row in that hold, to tell whether its answer differs. A mutation that fails after removing some rows raises `RowsSupersededPartially` carrying them. The raw admission-skip write supersedes nothing and reports nothing.
- **Pre-N cascade:** in an accelerated game with first reliable scoreboard turn *N*, a fleet ledger at a backfill turn `2..N-1` can close from the stored row *N*. Each caller of a row mutation dispatches its report, with no lock held, to `InferenceInvalidationService.cascade_superseded`: for each **Player** whose row *N* it names, that player's ledgers at every backfill turn are deleted together with the player's fleet epoch and those turns' generations in one generation-lock hold, so no fleet write built from the old row *N* lands after the delete. The evidence mark and its `appliesFromTurn` do not move. The guarded persist cascades before it classifies the mark, except a re-run's, which has its own rule ([ADR 0034](0034-backfill-walk-stamps-without-bumping.md)); the hull mask change before its bumps; the fleet ledger callback on its own row delete; a stored turn *N* or *N+1* and a recompute in their invalidation phase, with only the wake of the deleted turns' live rows after root plans. A cascade failure is contained and raised after the dispatcher's other work. Accepted: a fleet write landing between the row change and the ledger delete stays final until the delete, a crash between the two leaves final ledgers on the old row *N*, the epoch bump aborts the player's in-flight fleet work at every turn (a synchronous gap-fill answers 409), and one row-*N* supersede can cost up to about *N-3* serial chain invalidations.
- **SPA:** no client stream abort on mask save; remove `refreshInference()` token pattern. Product recompute control in the build-inference column header.

Hull catalog mask overrides remain game-global at `games/{gameId}/analytics/scores/inference_hull_catalog_masks/{playerId}`.

## Homeworld locator persistence (#34)

| Document | Path |
|----------|------|
| Game-global state | `games/{gameId}/analytics/homeworld-locator` |
| Evidence aggregate (turn-scoped) | `games/{gameId}/{perspective}/turns/{turn}/analytics/homeworld-locator` |
| Fleet-age change clock (perspective) | `games/{gameId}/{perspective}/analytics/homeworld-locator` |

- **Fleet-age change clock:** one document per game and perspective holding a monotonic `generation`, and `lastChangeByTurn` (the generation of each turn's latest fleet build-turn change). Each evidence aggregate stores the generation its refine observed; an aggregate is not satisfied when a turn on its evidence chain changed after that generation, and stays stored until refined again. See [ADR 0035](0035-homeworld-fleet-age-input-stamp.md).
- **Model:** durable **homeworld evidence aggregate** at each turn is refined from game-global inputs + aggregate at *T−1* + observations at *T*. The **homeworld candidate view** (tiers for map/table) is materialized on read from game-global state + aggregate at the shell turn. Shell-turn **layout prior** selection (`isMostProbable` planet ids) is persisted on that aggregate under `layoutPriorSelection` with an algorithm version; not the primary durable artifact for evidence, but reused across map/table reads until version bump or evidence invalidation.
- **Compute:** Issue #34 registers baseline ensure with the **compute orchestrator**. [#36](https://github.com/SteveDraper/Planets-Console/issues/36) phase 2 adds the linear self-chain (`homeworld-locator@T` depends on `homeworld-locator@(T−1)`) and refines evidence aggregates through the shell turn from the baseline floor. Baseline ensure writes game-global candidates + floor evidence aggregate at the baseline turn (turn 1, or degraded earliest). Layout prior runs on shell candidate-view materialize only (not per refine turn).
- **Invalidation:** **TurnInfo** store/replace at *T* clears evidence aggregates at turns `>= T` (fleet-like), including any shell `layoutPriorSelection`, and bumps the perspective's in-memory invalidation generation in the same lock hold, even when no aggregate was stored; **GameInfo** re-fetch with changed homeworld-relevant settings invalidates inferred game-global candidates (**asserted** provenances preserved); turn 1 newly available after a **baseline degraded** run triggers baseline recompute; a fleet ledger save that creates, removes, or edits a roster player's `ship_id → built_turn` map records that turn's change on the **fleet-age change clock** without deleting aggregates; layout-prior algorithm changes bump `LAYOUT_PRIOR_ALGORITHM_VERSION` (stale selection recomputed on next materialize); manual **homeworld locator refresh** (#37) clears machine state and rebuilds via ensure / `force_fresh` while preserving game-global asserts.
- **Guarded saves:** a compute step reads that generation before its turn and saved inputs, and carries it in its result. The save compares it and writes in one hold of the same lock, so an aggregate built from a replaced turn is never saved after the clear: the write raises `DiscardedWorkRefused` and the orchestrator re-queues the step. A recomputed baseline compares, clears the chain it replaces and writes in one hold. It bumps only when it cleared an aggregate; that bump re-queues its own step once, which then finds the baseline current. A refused layout-prior write-back is dropped and the view is still served.
- **Ownership:** thin shared path helpers (`api.analytics.persistence_paths`) + homeworld-owned persistence -- not a generic analytic merge service.

## Visibility coverage persistence

Two analytics, each with one document per turn:

- `games/{gameId}/{perspective}/turns/{turn}/analytics/visibility`: the coverage of that turn alone, with no dependency on any other turn.
- `games/{gameId}/{perspective}/turns/{turn}/analytics/visibility-history`: the **cumulative** coverage, which is everywhere covered on any turn through that one, for the cumulative-capable region kinds only.

They are separate because their dependencies and lifetimes differ. One analytic would make a single-turn view calculate every earlier turn.

- **Model:** the document holds the algorithm version, the host turn, and coverage geometry (disks and nebula patches) for exactly the region kinds of its analytic. A kind that covers nothing is saved as empty. Color and opacity are not saved: the map handler adds them on read. A malformed document of the current version is an error, never an empty map.
- **Version:** `COVERAGE_ALGORITHM_VERSION` is bumped when a coverage rule changes or a region kind is added or removed. It covers both documents. A document of another version counts as not saved, and the next view replaces it.
- **Invalidation:** **TurnInfo** store/replace at *T* deletes the single-turn coverage of *T* only, and the history of *T* and every later turn. In the same lock hold, and before the deletes, it bumps the perspective's in-memory invalidation generation, even when no coverage was stored.
- **Guarded saves:** each compute step reads that generation before its turn or any saved input. The save compares it and writes in one hold of the same lock, and raises `DiscardedWorkRefused` when it moved, so the orchestrator re-queues the step.
- **History chain:** the history of *T* is the union of the saved coverage of *T* and the saved history of the prior turn, so a view calculates only the turns after the newest saved history, and an interrupted chain resumes from what it saved. The chain starts at turn 1, or at the first reliable scoreboard turn *N* of an accelerated-start game once the viewed turn reaches *N* (`prior_chain_turn`). Missing turns are fetched by the shared chain fill.
- **Missing history input:** the history step reads both inputs from storage, never from the orchestrator's dependency outputs, which leave out a dependency that was already saved at planning. An input that is gone by then is never read as empty: the save raises `PersistDeferredError`, the orchestrator rebuilds the input, and the step runs again.
- **Lost between ensure and read:** a map request whose coverage a turn write deletes after the ensure fails with a retryable 503.
- **Accepted:** an old turn file without a range setting takes it from **GameInfo**, so a **GameInfo** refresh that changes the range leaves that turn's saved coverage as it was.

## Fleet ledger persistence (ADR 0004)

Logical path: `games/{gameId}/{perspective}/turns/{turn}/analytics/fleet/{playerId}` (one file per player). A legacy shared `.../analytics/fleet` document is split into these files by the storage migration in [ADR 0033](0033-storage-versioned-breakpoint-migrations.md) when the directory opens, then removed. Fleet reads do not detect that shape.

- **Provenance:** each ledger stores **fleet materialization provenance** `(turnEvidenceAtN, priorLedgerAtNMinus1)`. Ensure also requires the current materialization version and a matching **fleet evidence generation** (or a turn before the mark's `appliesFromTurn`).
- **Migration:** legacy monolithic snapshot shape, then the shared per-turn document, become per-player files in the storage-versioned breakpoint migration ([ADR 0033](0033-storage-versioned-breakpoint-migrations.md)), not on fleet read.
- **Invalidation:** a durable scores evidence update for player P at host *H* bumps P's evidence mark and does not rewrite ledger files. Held admission bumps the in-memory epoch only. Turn `put` at *T* deletes ledger files at turns `>= T`. Superseding an accelerated game's row *N* deletes the player's ledgers at the backfill turns (see **Pre-N cascade** above).
- **Stream:** fleet table NDJSON stream (F7.5) delivers per-player ledger updates; see [design-fleet-analytic.md](../design-fleet-analytic.md) section 15.

Supersedes monolithic fleet snapshot semantics for new writes. See [ADR 0004](0004-fleet-per-player-persistence-and-ensure-provenance.md).

## Considered options

- **Recompute on every request** — simple but too slow for multi-turn evidence accumulation and repeated map loads.
- **Browser localStorage keyed by game id** — no server writes, but annotations do not travel with stored games, cannot participate in Core definite-tier logic for tabular output, and bypass the storage model.
- **`games/{gameId}/{analytic_id}` at game root** — rejected; top-level segments under `games/{id}/` should stay reserved for stable domain documents (`info`, turns, `analytics/` namespace).
- **Single monolithic analytic cache per game** — rejected; perspective-scoped evidence would force either redundant copies or lossy merging.
- **Turn key inside perspective `scores` document** (`games/.../{perspective}/analytics/scores/inference_rows/{turn}/{playerId}`) — rejected; one file per perspective would grow unbounded across turns; turn belongs at the breakpoint.
- **Nest inference cache inside the TurnInfo document** (`games/.../turns/{turn}` with `analytics/scores/...` suffix) — rejected; mixes host snapshot with computed cache and couples invalidation to turn import shape.

## Consequences

- Every new persisted analytic needs a registered breakpoint pattern (if not already covered by the wildcards), Core merge/invalidation logic, and optional BFF routes.
- `boundaries.py`, conformance tests, and **CONTEXT.md** (**Analytic persistence**) must stay aligned when adding analytics that persist.
- Homeworld locator invalidation (new stored turns, **GameInfo** settings change, manual refresh) is analytic-specific; the path convention is shared.
- Scores inference invalidation hooks turn `put` (including loadall paths) even though `ensure_turn_loaded` today skips already-stored turns — future force-refresh must behave correctly.
- File-backend multi-worker caution from ADR 0001 applies to concurrent assertion writes; single-process dev assumption until locking is addressed.

See also: [CONTEXT.md](../../CONTEXT.md) (**Analytic persistence**, **Scores inference row persistence**, **Scores inference row invalidation**, **Scores inference recompute**), [ADR 0001](0001-breakpoint-file-storage.md), GitHub issue #83.
