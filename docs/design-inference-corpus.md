# Design: Inference corpus (real-turn regression)

Authoritative contract for the **inference corpus** harness (#62–#66 under epic #39). Summary and glossary: [design-military-score-build-inference-implementation.md](design-military-score-build-inference-implementation.md) section 11.2, repo root `CONTEXT.md`.

**Related:** [design-military-score-build-inference.md](design-military-score-build-inference.md), [design-military-score-build-inference-implementation.md](design-military-score-build-inference-implementation.md), [design-military-score-inference-build-priors.md](design-military-score-inference-build-priors.md).

**Distinct corpora:** This document defines the **inference regression corpus** (scoreboard row regression, #62--#66). **Inference prior mining** (#92) uses pattern-driven upstream game discovery, `loadall`, and validated starbase build observations -- see [design-military-score-inference-build-priors.md](design-military-score-inference-build-priors.md) section 10.

## 1. Layout and imports

| Path | Role |
|------|------|
| `packages/api/tests/inference_corpus/` | Harness package (discovery, classify, coverage, run, report) |
| `packages/api/tests/fixtures/inference_corpus/` | Committed RST slices + `manifest.json` |
| `packages/api/tests/test_inference_corpus_fixed.py` | CI entry (pytest): the manifest under the default time limit, and again at Balanced. Both runs are marked slow, so `make ci_full` runs them and `make ci` does not |
| `scripts/run_inference_corpus.py` | Local Typer runner (#63) |

**Import rule:** Harness code is imported as `from tests.inference_corpus.<module> import ...`. Pytest `pythonpath` for the API package is `.` (`packages/api`); `tests/` is a package (`tests/__init__.py` exists). Do **not** place harness modules under `api/`.

**Production APIs to call:**

- `turn_info_from_json` / `GameService` or `StorageBackend.get` for loads
- `infer_military_score_build(score, turn)` for Tier 1 (#62)
- `build_action_catalog_from_turn`, `build_inference_problem`, `solve_inference_problem` when coverage or constraint re-check needs the catalog (#64+)
- `GameService.player_id_for_perspective(info, perspective, game_id)` to resolve the case player

---

## 2. Case identity

A **inference corpus case** is identified by:

| Field | Meaning |
|-------|---------|
| `gameId` | planets.nu game id |
| `perspective` | 1-based slot `P` (storage path segment) |
| `hostTurn` | Host turn `N` whose builds are explained |
| `playerId` | `GameInfo.players[P - 1].id` unless manifest overrides |

**Turn documents:**

- `priorTurn` = `hostTurn` (`N`) -- inventory ground truth (older snapshot)
- `scoreTurn` = `hostTurn + 1` (`N+1`) -- scoreboard deltas and catalog inputs (newer snapshot)

**Inference call:** Load `TurnInfo` from `scoreTurn` at perspective `P`. Find `Score` where `score.ownerid == playerId`. Call `infer_military_score_build(score, turn)`.

**Do not** run scoreboard inference on `priorTurn` (turn 1 has `no_prior_turn`).

---

## 3. Manifest schema (fixed corpus / CI)

File: `packages/api/tests/fixtures/inference_corpus/manifest.json`

```json
{
  "version": 1,
  "gameInfoPath": "628580/info.json",
  "cases": [
    {
      "id": "628580-p1-host2",
      "gameId": 628580,
      "perspective": 1,
      "hostTurn": 2,
      "playerId": null,
      "priorTurnPath": "628580/1/turns/2.json",
      "scoreTurnPath": "628580/1/turns/3.json",
      "complexity": "minimal",
      "tier": 1,
      "expectedStatus": "exact",
      "requireTopK": true,
      "expectCoverage": false,
      "requiredPerspectives": [],
      "notes": "Seed build case; strict ground truth may be unavailable until combo catalog (#51)"
    },
    {
      "id": "628580-p1-host51",
      "gameId": 628580,
      "perspective": 1,
      "hostTurn": 51,
      "playerId": null,
      "priorTurnPath": "628580/1/turns/51.json",
      "scoreTurnPath": "628580/1/turns/52.json",
      "complexity": "minimal",
      "tier": 1,
      "expectedStatus": "exact",
      "requireTopK": false,
      "expectCoverage": true,
      "requiredPerspectives": [],
      "notes": "Catalog-covered empty ground truth; Tier 1 regression for #64"
    }
  ]
}
```

### Field reference

| Field | Required | Description |
|-------|----------|-------------|
| `id` | yes | Stable case id for logs |
| `gameId` | yes | Must match paths |
| `perspective` | yes | 1-based storage slot |
| `hostTurn` | yes | `N`; `scoreTurn` is `hostTurn + 1` |
| `playerId` | no | Default: slot owner from `gameInfoPath` |
| `priorTurnPath` | yes | Relative to `fixtures/inference_corpus/` |
| `scoreTurnPath` | yes | Relative to `fixtures/inference_corpus/` |
| `gameInfoPath` | no | Once per manifest; used to resolve `playerId` |
| `complexity` | no | Expected label for checks (`minimal` .. `adjunct`) |
| `tier` | no | `1` or `2`; default `1` |
| `expectedStatus` | no | Default `exact` for Tier 1; see section 7 |
| `requireTopK` | no | Default `false`; if `true`, ranking miss is hard fail (#65) |
| `expectCoverage` | no | If `true`, CI hard-fails unless `groundTruthAvailable` and catalog coverage pass (#64) |
| `requiredPerspectives` | no | Other slots required for multi-view (#66) |
| `notes` | no | Human context |

Paths are **rst-shaped JSON** (same object `turn_info_from_json` accepts), not storage breakpoint wrappers.

---

## 4. Fixture authoring

### 4.1 Recommended seed game

Use **game `628580`** for the first CI slice (already referenced in `game_info_sample.json` and local `.data`).

Example host-turn pair for discovery smoke tests: **perspective `1`, hostTurn `2`** (files `turns/2.json` + `turns/3.json` under `.data/games/628580/1/`).

### 4.2 Refresh procedure (from local store)

Single-perspective (existing seed) or **multi-perspective adjunct** (section 8) follow the same copy-then-trim loop.

1. Load-all or ensure turns exist under `.data/games/{gameId}/{perspective}/turns/{N}.json` for **every** slot the case needs (the case perspective plus each `requiredPerspectives` entry).
2. Copy rst JSON to `packages/api/tests/fixtures/inference_corpus/{gameId}/{perspective}/turns/` for each of those slots, same host-turn pair `(N, N+1)`.
3. Trim large arrays (section 4.3) so each turn file stays under ~200 KB if possible.
4. Copy or subset `games/{gameId}/info.json` to `fixtures/inference_corpus/{gameId}/info.json` (one file per game; already present for `628580`).
5. For a trade/gift hint: confirm `classify_complexity` is `adjunct` with `trade_or_capture_hint` **after** merging the other slot, and is **not** that signal on the case slot alone. If the case prior still contains the foreign-owned hull, omit that ship id from the case prior (keep it on the counterparty prior).
6. Add or update `manifest.json` rows (`requiredPerspectives`, `complexity: adjunct`). Default CI skips adjunct unless `--include-adjunct`.
7. Run `make test_api_full`, which includes the fixed corpus.

Example: copy host turns 20 and 21 for perspectives 6 and 8 of game `628580` (the committed #66 pair):

```bash
cd packages/api
PYTHONPATH=. uv run python -c "
from pathlib import Path
import shutil
root = Path('../../.data/games/628580')
dst_root = Path('tests/fixtures/inference_corpus/628580')
for perspective in (6, 8):
    dst = dst_root / str(perspective) / 'turns'
    dst.mkdir(parents=True, exist_ok=True)
    for n in (20, 21):
        shutil.copy2(root / str(perspective) / 'turns' / f'{n}.json', dst / f'{n}.json')
print('copied; trim before commit (section 4.3)')
"
```

### 4.3 Trim guidelines (v1)

Full turn dumps (~800 KB+) are too large for git. Trim **in place** keeping deserialization valid:

**Always keep:** `settings`, `game`, `player`, `players`, `races`, `scores`, `hulls`, `engines`, `beams`, `torpedos`, `ships` (see below), `planets` (only ids/owner/defense/fighters needed for defense deltas), `starbases` if present in payload.

**Ships:** For Tier 1-only fixtures, keeping **all** `ships` is acceptable if under size budget. For smaller files, keep ships where `ownerid == case playerId` plus any hull that appears on a **new** ship id in `scoreTurn` vs `priorTurn` (for ground truth in #64).

**Adjunct multi-view (#66):** Keep the transferred ship on the **counterparty** prior (foreign `ownerid` at N) and on the **case** score turn (new owner at N+1). Omit that ship id from the **case prior** when the case RST already scanned it -- otherwise the trade hint fires without a merge and `requiredPerspectives` is not doing work. Keep the planet at the transfer XY if it is needed to explain location. Empty `messages`, `notes`, `vcrs`, `ionstorms`, and other unused arrays as for single-slot trims.

**May drop:** `messages`, `events`, large history arrays, `mines`, `fights`, `chartags`, and other fields not read by `turn_info_from_json` for inference (verify with `turn_info_from_json` after trim).

After trim, run `turn_info_from_json` and one `infer_military_score_build` call in a one-off test or REPL.

---

## 5. Local discovery (#63)

Enumerate without a manifest:

1. `StoreService.read_shallow("games")` -- child game ids, or take `--game-id`.
2. For each perspective directory under `games/{id}/` (numeric child names `1`..`11`, skip non-numeric):
   - `read_shallow(f"games/{id}/{p}/turns")` -- turn numbers present.
3. For each consecutive pair `(N, N+1)` in sorted turns, emit a case with `hostTurn=N`, `perspective=p`.

Use `FileStorageBackend` with `ApiConfig(storage_backend="file", storage_root=...)`. Default storage root: load via `api.config.load_config()` (typically repo `.data`).

```bash
# From repo root (requires game turns under .data/games/{id}/)
make inference_corpus GAME_ID=628580

# Or directly:
uv run python scripts/run_inference_corpus.py --game-id 628580

# Solve every case at a search effort level instead of under a time limit:
make inference_corpus GAME_ID=628580 SEARCH_EFFORT_LEVEL=thorough

# List discovered cases with ground-truth build summaries (no solver):
uv run python scripts/run_inference_corpus.py discover --game-id 628580 --from-turn 2 --to-turn 10

# Scan every stored game, cap at routine complexity, JSON output:
PYTHONPATH=packages/api uv run python scripts/run_inference_corpus.py \
  --max-complexity routine --json
```

**What bounds a case.** The run picks one of two bounds, and the script rejects both options together:

| Option | Bound on each case |
|--------|--------------------|
| `--case-time-limit-seconds` (default 20, 0 for none) | Wall clock. The segments of an accelerated row share it equally. |
| `--search-effort-level fast\|balanced\|thorough` | That level's row allowance and tier limits, as on a live row. The allowance steers the ladder and is not a cap. Each segment of an accelerated row has the whole allowance. |

A level's results do not depend on the host or on `--workers`, so use one to compare solver changes or levels. Corpus cases have no prior fleet and cover only each viewpoint's own player, so they do not predict a level's live results.

**Finished game:** Script does not require load-all completeness; sparse pairs are valid. Optionally warn if `games/{id}/info.json` missing.

### 5.1 Local probe (`make inference_corpus_probe`)

Quick scan of a stored game (default `628580`) in **host-turn discovery order**. Stops when either:

- `--stop-after-failures` inference failures accumulate (default **10**), or
- `--probe-time-limit-seconds` elapses (default **300**).

Inference failures = `failed`, `out_of_search_space`, or `ranking_miss`. Skips do not count.

```bash
make inference_corpus_probe GAME_ID=628580 STORAGE_ROOT=.data
# overrides: STOP_AFTER_FAILURES, PROBE_TIME_LIMIT_SECONDS, PROBE_WORKERS (default 4)
```

Save machine-readable output on the first run you intend to analyze:

```bash
PYTHONPATH=packages/api uv run python scripts/run_inference_corpus.py \
  --game-id 628580 --storage-root .data \
  --stop-after-failures 100 --probe-time-limit-seconds 300 --workers 4 \
  --json > /tmp/probe.json
```

### 5.2 Investigating probe failures (do not re-run the probe)

When an agent needs **which cases failed** and **what ground truth says**, a prior probe JSON plus ground-truth extraction is enough. **Do not re-run the probe** for that question.

**What probe output includes**

| Source | Case ids | `coverageReason` / status | Ground truth |
|--------|----------|---------------------------|--------------|
| Text summary | Only `failed` (solver mismatch) rows | No | No |
| `--json` per-case records | Yes | Yes (`outcome`, `status`, `coverageReason`, ...) | **No** |

Most probe budget stops are **`out_of_search_space`** (catalog coverage gaps). They appear in JSON but **not** in the text summary.

**Better path (two steps)**

1. **Failure list** -- parse saved `--json` (or one full run with a high `--stop-after-failures` budget). Filter `outcome` in `failed`, `out_of_search_space`, `ranking_miss`. Cases appear in **discovery order**; the first *N* failures match a probe stopped at `--stop-after-failures N`.

2. **Ground truth** -- probe JSON does not carry GT. For each `caseId`, use either:
   - **`discover` subcommand** (human-readable inventory summaries, no solver):

     ```bash
     make inference_corpus_discover GAME_ID=628580 FROM_TURN=2 TO_TURN=12 STORAGE_ROOT=.data
     ```

   - **Harness APIs** (multiset + `format_ground_truth_summary`): `discover_cases_for_game`, `extract_ground_truth_v1`, `format_ground_truth_summary` in `tests/inference_corpus/ground_truth.py` (see `discover_list.py` for the listing wrapper).

**When to re-run the probe:** only after changing inference, tier policy, coverage rules, or corpus harness code -- not to look up failures or ground truth from an existing run.

---

## 6. Complexity classification

### 6.1 Levels (ordinal)

| Level | Name | `maxComplexity` cap includes |
|-------|------|------------------------------|
| 0 | `minimal` | yes |
| 1 | `routine` | yes |
| 2 | `heavy` | yes |
| 3 | `adjunct` | only with `--include-adjunct` |

CLI `--max-complexity` accepts names `minimal`, `routine`, `heavy`, `adjunct` or integers `0`–`3`. Skip when `case.level > cap`.

### 6.2 Signals (evaluate in order; highest wins)

Apply to inventory delta for **case `playerId`** between `priorTurn` and `scoreTurn`, using case perspective ships/planets/starbases first, then **multi-perspective merge** (section 8) for adjunct.

**`adjunct` (3)** if any:

- Net **ship count decrease** for owner (ships with `turnkilled` in window or id present at N gone at N+1 without matching build compensation)
- **Starbase or planet count decrease** for owner
- **Trade / capture hint:** hull appears under `playerId` at N+1 with id not in N snapshot, and same `hullid`+similar location existed under **another** `ownerid` at N in a merged perspective
- Scoreboard `militarychange` magnitude exceeds explained build/load delta by more than **500** points (unmodeled loss/combat) after naive build tally

**`heavy` (2)** if not adjunct and any:

- **>= 3** new owned ships (ids in N+1 not in N, `turnkilled == 0`)
- Or sum of new ship construction military value (rough hull MC from `ships` / hull table) implied **> 2000** MC
- Or **>= 51** total aggregate load units (fighters on ships + starbase fighters + defense posts) inferred from score deltas or inventory

**`routine` (1)** if not heavy/adjunct and any:

- **2** new owned ships, or
- **11–50** aggregate load units, or
- **>= 2** distinct aggregate action families (fighters + torps + defense, etc.)

**`minimal` (0):** otherwise (typically <=1 new ship, small loads, no losses).

Document computed `complexity` and `complexityReasons: string[]` on each case result.

### 6.3 Default skips

- `complexity == adjunct` and not `--include-adjunct` -> `skipped_complexity` (reason `adjunct_disabled`). `--include-adjunct` runs the adjunct row even when `--max-complexity` is `heavy`. `expectCoverage` is a CI assertion for rows that run (section 9.2); it does not opt adjunct into the default skip.
- Above `--max-complexity` -> `skipped_complexity`

---

## 7. Tier 1 assertions (#62)

For each case (after skips/coverage):

1. Call `infer_military_score_build`.
2. **Status:** Compare to `expectedStatus` (default `exact`). Allowed manifest values: `exact`, `no_exact_solution`, `time_limited`, `invalid_problem`, `solver_error`, `no_prior_turn`.
3. When status is `exact` and `expectedStatus` is `exact`:
   - `solutionCount >= 1`
   - **Constraint re-check** on **top solution** (index 0): rebuild sums from catalog `CandidateAction` entries matching each `actionId` in the serialized solution:

```text
sum(score_delta_2x * count) == observation.military_delta_2x
sum(warship_delta * count) == observation.warship_delta
sum(freighter_delta * count) == observation.freighter_delta
```

   Use the observation `run_inference_with_artifacts` returns on a `SolvedRun`. Do **not** assert priority-point equality (diagnostic-only per #50 / design).

4. For `heavy` cases only: allow `time_limited` if `solutionCount >= 1` and constraint re-check passes on top solution.

Implement constraint re-check in `tests/inference_corpus/verify.py` using the same catalog instance built for the run.

---

## 8. Multi-perspective ground truth (#63, #66)

When classifying **adjunct** or running **Tier 2**, merge snapshots for host turn pair `(N, N+1)`:

- Start with perspective `P` ships (and planets/starbases for defense).
- For each other perspective `Q` with both turns stored, append ships/planets visible at N and N+1.

If a trade hypothesis needs slot `Q` and `Q` is missing, **do not** promote to `adjunct` on trade alone (the merge simply lacks the foreign hull).

`requiredPerspectives` in manifest: CI **fails fast** (`failed`) if listed paths are absent in fixed fixtures. The fixed-corpus runner also merges every **sibling fixture slot** that has both turns, so classification sees the same multi-view as local discovery.

**Committed pattern (#66):** game `628580`, host turn **20**, perspectives **6** (case) and **8** (`requiredPerspectives`). Super Star Destroyer id `153` is owned by slot 8 at N and by slot 6 at N+1 at the same XY (Antonia). The case-perspective prior **omits** that foreign-owned hull so `trade_or_capture_hint` requires the merge; without perspective 8 the same pair classifies `heavy`. Default CI skips the adjunct row (`adjunct_disabled`). Ship departure and trade are catalog families (#370), so `trade_or_capture_hint` and `net_ship_count_decrease` are **not** mapped to `deferred_trade` / `deferred_ship_departure`.

**Synthetic trade pairing fixture:** game `900001`, host turn **10**, one shared perspective-1 turn pair. Two disjoint public-scoreboard trades on the same files: players 1↔2 warship military swap (unequal construction military) and players 3↔4 freighter↔warship class flip. Scoreboard `*change` on turn 11 is those two swaps only (idle player 5 is flat). Settings keep `acceleratedturns: 3` but the pair is post-accel (`scoreTurn` 11), so scoreboard backfill does not run. Manifest rows `900001-p1-host10` / `900001-p3-host10` override `playerId` and `gameInfoPath`; default CI skips both (`adjunct_disabled`). Pairing tests call `classify_public_scoreboard_pairing` / `build_action_catalog_from_turn` (not stubbed coverage). This is not 628580 history -- catalogs are cloned from a 628580 fixture; military deltas use `ship_build_military_score_delta_2x`.

---

## 9. Ground truth explanation v1 (#64)

### 9.1 Multiset format

```python
# sorted tuple for hashing/compare
GroundTruth = tuple[tuple[str, int], ...]  # (action_id, count) ascending by action_id
```

### 9.2 Extraction scope (v1)

Extract only when **adjunct** is false and complexity <= `heavy`. Otherwise set `groundTruthAvailable: false` and skip coverage/ranking/Tier 2.

**Inventory-only scope:** Ground truth is built entirely from inventory deltas between the manifest's `priorTurnPath` and `scoreTurnPath` snapshots (host turn pair). Scoreboard fields such as ``militarychange`` are **not** used for extraction or validation -- during accelerated start those scoreboard rows are unreliable while ship, planet, and starbase inventory remain authoritative. The same new ship may therefore appear in consecutive turn-pair extractions (e.g. Cat's Paw on both host turns 1 and 2 in game 628580 player 9) when earlier scoreboard rows omit reliable totals but inventory diffs still reveal the build.

**Ship builds (combo catalog, #51+):**

- New ship ids at N+1 not at N, `ownerid == playerId`, `turnkilled == 0`.
- Map each to a factored combo id via `ship_build_combo_id` from fitted hull/engine/beam/torp/count fields.
- If any new ship cannot be mapped, set `groundTruthAvailable: false`.

**Ammo on newly built ships:** do not attribute fighters or torpedoes loaded onto **new** ships to aggregate load actions. Turn snapshots reflect post-order ship state while scoreboard military deltas reflect pre-order totals; client-side build/transfer actions create a systematic mismatch. Loads on **existing** ships still use inventory deltas (with new-ship ids excluded).

**Aggregate loads (inventory-derived v1):**

When inventory shows activity on **existing** ships, planets, or starbases, map deltas directly to aggregate catalog action ids:

| Action id | When |
|-----------|------|
| `ship_fighters_added_total` | Positive fighter load delta on **existing** ships (new-ship ids excluded) |
| `ship_torps_loaded_{torpedoId}` | Torp load delta on **existing** ships (new-ship ids excluded) |
| `starbase_fighters_added_total` | Positive starbase fighter inventory delta |
| `starbase_defense_posts_added_total` | Net starbase defense ground truth (three-component model; see below) |
| `planet_defense_posts_added_total` | Net planet defense ground truth (three-component model; see below) |
| `fighters_starbase_to_ship` / `fighters_ship_to_starbase` | Only when inventory shows starbase vs ship fighter counts support transfer |

**Defense post ground truth (net):** Planet and starbase defense aggregates use a three-component model per player across `(priorTurn, scoreTurn)`:

1. **Built:** `sum(builtdefense)` on bodies at planets owned by the player on the **prior** turn.
2. **Capture gain:** `sum(defense)` on bodies at planets owned on the **score** turn that were not owned by the player on the prior turn.
3. **Capture loss:** `-sum(defense)` on bodies at planets owned by the player on the **prior** turn but not on the **score** turn.

Do **not** use `Δdefense` on continuously owned bodies (Rule A: scored builds appear in prior `builtdefense`). Net is `built + capture_gain + capture_loss` with **no clamping**; negative values are valid ground truth.

When any defense aggregate count in extracted ground truth is `< 0`, the harness sets `groundTruthAvailable: true`, outcome `skipped_pending_solver`, `skip_reason: negative_defense_gt_pending_solver`, skips catalog coverage, ranking, and Tier 1 (short-circuit before the solver). Solver support for negative defense counts is tracked separately.

If a new ship cannot be mapped to a combo id, set `groundTruthAvailable: false`. An empty inventory delta yields an empty ground-truth multiset (still available).

**Follow-on:** edge cases from other client-side actions (starbase torp builds, transfers) that appear in turn snapshots but not scoreboard deltas -- see tracker issue.

### 9.3 Catalog coverage (v1)

When `groundTruthAvailable: true`, for each `(action_id, count)` in ground truth, check against `build_action_catalog_from_turn(observation, scoreTurn)` at escalating `ship_build_tier` values (0 through max), matching solver tier progression. Ship-build combos such as Missouri may only appear at higher tiers.

**Accelerated context:** Coverage must use the same resolved observation and ``TurnInfo`` as inference for the case host turn. Unreliable accelerated scoreboard rows (score turn `< acceleratedturns`) backfill from the first reliable split via ``resolve_inference_target_for_host_turn`` (`packages/api/tests/inference_corpus/target_resolution.py`), which follows the row's ``resolve_inference_path``; the first reliable row selects the matching accelerated segment, and a row with nothing to infer (such as a pre-host turn N) resolves no target. A case that resolves no target skips coverage (and so passes an `expectCoverage` assertion once ground truth is available). Do not evaluate coverage against the raw unreliable score row alone.

When `groundTruthAvailable: true`, for each `(action_id, count)` in ground truth:

- Catalog contains `action_id`
- `count <= action.upper_bound` and `count >= action.lower_bound`

If any fail -> outcome `out_of_search_space`, `coverageReason` from section 9.4, **do not** call solver.

If `groundTruthAvailable: false` -> skip coverage and ranking; still run Tier 1.

Manifest `expectCoverage` is a **CI assertion** only: when `true`, the case must have `groundTruthAvailable: true` and pass catalog coverage (otherwise outcome `failed`, exit code 1). It does **not** gate whether coverage is evaluated; that follows `groundTruthAvailable` and whether the case resolves a target.

### 9.4 `coverageReason` enum (stable strings)

| Reason | Meaning |
|--------|---------|
| `deferred_trade` | Retained enum; not auto-assigned from `trade_or_capture_hint` after #370 |
| `deferred_ship_departure` | Retained enum; not auto-assigned from `net_ship_count_decrease` after #370 |
| `deferred_starbase_loss` | Base loss not modeled |
| `deferred_planet_loss` | Planet loss not modeled |
| `deferred_minefield` | Mine/scoop not modeled |
| `combo_not_in_catalog` | Ship build combo not generated (tier too narrow) |
| `action_not_in_catalog` | Unknown action id |
| `count_above_upper_bound` | GT count exceeds catalog cap |
| `ground_truth_unavailable` | Extractor could not build multiset |
| `residual_unexplained` | Military delta not allocatable to v1 actions |

---

## 10. Top-K ranking check (#65)

After Tier 1 passes with `status == exact`, when `groundTruthAvailable` is true and catalog coverage passed:

1. Normalize each solver solution via `solution_to_ground_truth` -- merge wire `actions` and `shipBuilds`, drop `count <= 0`, fold `evil_empire_free_starbase_fighters` into `starbase_fighters_added_total` (solver-internal race action; GT is inventory-only), sort by action id (same shape as section 9.1).
2. Scan `solutions[0:K]` in wire order (default `K=3`, CLI `--top-k`) for an order-insensitive multiset match to ground truth.
3. Miss -> outcome `ranking_miss` (distinct from `failed` and `out_of_search_space`). Per-case JSON may include `groundTruthRank` (1-based index in the full held list, or `null` when the GT multiset appears in no returned solution) and `topK`.
4. **Soft** by default for probe/local runs. **Hard** when manifest `requireTopK: true` or CLI `--fail-on-ranking-miss` -- exit code 1 while outcome stays `ranking_miss`.
5. Skip ranking for `time_limited` and other non-`exact` Tier 1 passes; outcome stays `passed` from Tier 1 alone.
6. No complexity-based auto-harden in v1 (`heavy` / `adjunct` misses stay soft unless manifest or CLI hardens).

Fixed corpus and probe/local discovery share the same `run_loaded_case` pipeline.

---

## 11. Tier 2 compatibility (#65)

When `--tier 2` or manifest `tier: 2`, after catalog coverage and before the solver:

- Recompute ground truth from **multi-perspective** inventory (section 8 merge) using section 9.2 rules without collapsing ship-level detail.
- **Pass:** every ground-truth `(action_id, count)` is compatible with the merged inventory multiset (primary counts must not exceed merged counts).
- **Fail:** outcome `failed` when ground truth contradicts merged inventory (not `ranking_miss`).
- Skip when `groundTruthAvailable: false`.
- Tier 2 does **not** compare ground truth to the solver top solution.

No `tier: 2` manifest rows are required; CLI `--tier 2` exercises the path. Multi-view inventory for classification uses the #66 fixture pair (section 8).

---

## 12. Report and exit codes

### 12.1 Per-case outcomes

`passed` | `failed` | `skipped_complexity` | `out_of_search_space` | `ranking_miss`

`ranking_miss` does not set exit code 1 unless hard mode (section 10): manifest `requireTopK: true` or `--fail-on-ranking-miss`.

### 12.2 Script exit code

- `0` -- no `failed` cases and no hard `ranking_miss`
- `1` -- one or more `failed`, or one or more hard `ranking_miss`

Print summary counts and optional `--json` array of per-case records (`caseId`, `outcome`, `status`, `complexity`, `coverageReason`, ...). A record of a case that reached the solver also names the one limit it solved on (section 5): `searchEffortLevel`, or `caseTimeLimitSeconds` with `null` for no limit. It never has both, and a case that was skipped or stopped before the solver has neither. JSON does **not** include ground truth; see **section 5.2** for investigating failures without re-running the probe.

---

## 13. Issue map

| Issue | Spec sections |
|-------|----------------|
| #62 | 1–4, 7, 12; manifest example |
| #63 | 5–6, 8, 12 |
| #64 | 8–9 |
| #65 | 10–11, 12 |
| #66 | 4, 8, manifest `requiredPerspectives` |
| #77 | Tier policy refactor; refresh fixtures when diagnostics or tier metadata change |
| #78 | Cancelled (unused global overlay); corpus unaffected |

**Solver epic ordering:** #62 parallel #50; refresh fixtures after #51; **#77** supersedes #52/#72 (YAML tier policy, slack deferral, band seeding -- see implementation doc section 8.5); re-run corpus after #77 before hardening #65 top-K checks. #66 adjunct fixtures land after #370 (ship departure / trade / acquired).

### #71 (SPA streaming) and corpus boundaries

The inference corpus harness is **not** affected by SPA NDJSON streaming or the **inference row scheduler**. It continues to call batch `infer_military_score_build` (batch JSON path).

| Layer | Time budget after #71 |
|-------|----------------------|
| SPA inference table stream | None (global pause while connected; disconnect recalculates) |
| Batch `infer_military_score_build` | Per-case `time_limit_seconds` (default 20s) -- **retained** |
| `run_inference_corpus.py` cases | Per-case time limit, or a **search effort level** (section 5) |
| `run_inference_corpus.py` orchestration | `--probe-time-limit-seconds` (stop between cases) -- **retained** |

`time_limited` remains a valid expected status for `heavy` cases and for diagnosing slow solves. The SPA dropping row time budgets does not remove batch or probe caps.

**Probe follow-ons (#71 companion or epic follow-on):**

- Per-case time override in the manifest for reproducing slow cases
- Report or filter mode foregrounding `time_limited` outcomes (candidates for **inference solve interrupt boundary** work)
- Single-case deep rerun with diagnostics (`policy_step_attempts`, `stopped_reason`, combo counts) when a case times out under a short cap

Glossary: `CONTEXT.md` **Inference corpus runner**, **Inference solve interrupt boundary**.

---

## 14. Open evolution

- Hybrid CP-SAT coverage probe when mapping says covered but solver returns `no_exact_solution` (section 11.2 parent doc).
- Combo-aware ground truth after #51 lands.
- Corpus timeout diagnosis options listed in section 13 (#71 follow-on).
- Adjunct ground-truth extraction for ship departure and trade action ids (section 9.2 still skips complexity `adjunct`).
