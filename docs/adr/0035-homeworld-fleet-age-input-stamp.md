# Homeworld ownership reads on-disk fleet ages

Status: accepted

The homeworld locator waited on an ensure-final fleet ledger for every roster player at each refine turn. That edge is the **Backfill earlier turns** walk, which the locator does not start. A read with no later rerun was already refused: the locator can finish before fleet and then never notice a better ledger.

Each refine step reads that turn's on-disk ledger for every roster player, including an **approximate fleet**, and declares no fleet ENSURE dependency. A known `built_turn` keeps the existing ship-travel envelope strength. The **homeworld evidence aggregate** stores a **fleet-age input stamp**: the per-player known `ship_id → built_turn` map, with a missing file as its own value. The stamp records which ages that turn's refine used. It is not compared to the files when deciding whether a turn is satisfied.

A durable **fleet-age stale marker** decides satisfaction. Fleet persistence reports each create, remove, or edit of a roster player's build-turn map. The homeworld store records the earliest affected turn as `staleFromTurn` and increments a monotonic `generation`. A save that leaves the build-turn identity unchanged reports nothing. A stored aggregate is satisfied when its baseline and evidence algorithm version match and its turn is before `staleFromTurn`. That check reads one aggregate and one marker. It does not read ledger files and does not walk lower turns.

Aggregates on or above the frontier stay stored, and on screen, until a refine replaces them. Re-refine runs from the frontier through the shell being ensured. A refine reads `generation` before it reads ledger stamps and advances `staleFromTurn` past the refined turn only when the stored `generation` has not moved, so a ledger save that lands during a refine stays marked. When the frontier passes every stored aggregate, `staleFromTurn` is cleared and `generation` is kept. Turns after the shown shell are not ensured until shown.

The marker document also keeps a bounded log of recent `(generation, turn)` changes. An enabled locator polls the notice built from that log (`epoch` is the generation, `fromTurn` is the earliest turn changed after the client's epoch) and refetches its map query when the shown shell turn is at or after `fromTurn`. A client epoch ahead of the stored generation, or a log that no longer holds every change after the client epoch, answers `fromTurn = 1`, so the shown shell refetches. The poll never ensures homeworld or fleet. The document lives at `games/{gameId}/{perspective}/analytics/homeworld-locator` ([ADR 0002](0002-analytic-persistence.md)), so notices and the frontier survive a restart.

The approximate file is not ensure-final.

## Amended (2026-12-12): per-turn change clock

This replaces the stale marker and its moving frontier described above ([#790](https://github.com/SteveDraper/Planets-Console/issues/790)). On an accelerated game the evidence chain is a tree, not a line: the first reliable turn *N* reads the baseline floor, and each accelerated-window turn is its own branch off it. A single numeric frontier cannot describe staleness on a tree, so a change at a window turn left the main chain stale forever.

The perspective document is now a **fleet-age change clock**: a monotonic `generation`, plus `lastChangeByTurn`, the generation of each turn's latest build-turn identity change. The bounded `(generation, turn)` log and the refetch notice built from it are gone. A change at turn *C* increments `generation` and sets `lastChangeByTurn[C]` to it. Nothing else writes the document: refines do not advance or prune anything.

Each **homeworld evidence aggregate** stores `fleetAgeObservedGeneration`, the clock generation its refine read before it read ledger stamps. The aggregate at *T* is fleet-age stale exactly when some turn on its evidence chain (*T*, its prior, ..., the baseline floor) changed after that generation, or when its observed generation is ahead of the clock (a reset with aggregates kept). The chain's topology has one home (`HomeworldEvidenceChain`), and the staleness rule has one (`FleetAgeChangeClock.is_stale`); satisfaction, the walk probe, the floor rewrite and the refine step's prior check all use them. Satisfaction still reads one aggregate and the clock, and no ledger files.

A fleet-age-stale input never fails a refine step. A step whose prior is stale refines anyway and stores the prior's observed generation, so its result is stale by construction and is refined again by the next ensure. A stale floor at or below the baseline is shown as it is and rewritten on the next ensure.

The refetch poll asks the same rule. The map payload carries the shown aggregate's `fleetAgeObservedGeneration`; an enabled locator polls with the shown turn and that generation, and Core answers `{isStale, generation}`, where `isStale` is `FleetAgeChangeClock.is_stale` along the shown turn's evidence chain and `generation` is the clock's. The map query refetches on a stale answer when it is not already fetching, so a change off the shown chain (another branch, a later turn) no longer refetches, and a map that rendered a stale-by-construction aggregate refetches until it is current. A map query in error, or with no data yet, has no generation to send; it polls without one and refetches only when the clock generation moves, so a failing ensure is not retried on every poll. The poll reads the clock, the game-global state and stored settings only; it never ensures homeworld or fleet.

`HOMEWORLD_EVIDENCE_ALGORITHM_VERSION` moves to 6. The bump is a staleness-metadata reset: every stored aggregate fails the version check and is rewritten with an observed generation, so an absent `fleetAgeObservedGeneration` (decoded as 0) and an absent `lastChangeByTurn` (decoded as empty; old `staleFromTurn` is ignored) are never consulted on their own. Neither default is sound without that reset. The clock's generation must never go backwards while aggregates keep larger observed values; `scripts/clear_analytic_persistence.py` deletes the clock together with the aggregates.

This also revisits the rejected option of linking each aggregate to its prior: its premise ("the marker already invalidates every turn above") does not hold on accelerated games. The observed generation is not a link to the prior; it is the aggregate's own read time.

### Considered options (amendment)

- A frontier set with chain-aware advance and prune. It needs storage scans under the lock and data-dependent pruning, which can lose staleness when a save lands during a frontier turn's first refine.
- One frontier with a chain-aware range test. Passing a stale off-branch aggregate uncovers it.
- Reuse fleet and scores' **fleet evidence generation** mark (`FleetEvidenceMark`). Its inputs and triggers differ: it reads ensure-final ledgers and moves on scoreboard evidence bumps, while the locator reads any on-disk ledger and must move on build-turn identity changes that can happen at the same fleet evidence generation. Only the chain topology (`prior_chain_turn`) is shared.
- Fail the refine step when its prior is stale. A change landing during an ensure would fail the root, and a refetch joining the live root would share that failure.
- Seed `lastChangeByTurn` from the v5 change log. Unnecessary given the version bump.

## Considered options

- Keep the final-fleet ENSURE edge. Opening the locator would start the backfill walk.
- Mark a ledger only as approximate or final. A later save at the same **fleet evidence generation** can change `built_turn` values and stay short of ensure-final.
- Record that flag on each ownership provenance. Satisfaction does not read those rows, and a stamp only on the shell leaves the prior turn satisfied, so the next step refines from the old prior.
- Compare each turn's stamp to the ledger files on every satisfaction check, walking from the shell down to the baseline. A satisfaction check at turn *T* would parse every roster player's ledger at every turn at or below *T*, and the self-chain checks each lower turn in turn, so the cost grows with turns squared times players. The marker moves that cost to the rare ledger save.
- Link each aggregate to the prior aggregate it was refined from (stamp or revision counter). The marker already invalidates every turn above the changed one, so the links add stored fields without adding a case the marker misses.
- Keep refetch notices in process memory. Epochs restart at zero with the process, so a client holding a later epoch would miss changes made before the next one.
