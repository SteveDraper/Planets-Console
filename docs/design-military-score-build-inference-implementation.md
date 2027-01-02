# Design: Military score inference implementation with OR-Tools

This document turns [design-military-score-build-inference.md](design-military-score-build-inference.md) into a phased implementation plan using OR-Tools CP-SAT.

The implementation should make exact feasibility the first-class contract: observed score and scoreboard deltas are hard constraints when enabled, while probability heuristics are encoded as an integer objective so the solver finds plausible explanations before low-probability noise.

**Related:** [design-military-score-build-inference.md](design-military-score-build-inference.md), [design-analytics-structure.md](design-analytics-structure.md), [design-planets-api-data-model.md](design-planets-api-data-model.md), [vga-planets-domain-context.md](vga-planets-domain-context.md).

---

## 1. Dependency choice

Use the Python package `ortools` for CP-SAT.

| Property | Decision |
|----------|----------|
| Package | `ortools` |
| Solver API | `ortools.sat.python.cp_model` |
| License | Apache-2.0 |
| Package location | `packages/api/pyproject.toml` |
| Lockfile update | via `uv` |

The dependency belongs in the Core API package because the inference model is domain logic. The BFF should only reshape Core results for the SPA, and the frontend should only render the analytic.

When adding the dependency, respect the dependency cooldown rule. At design time, the current OR-Tools release observed was older than seven days and supports the repo's Python 3.14 baseline.

---

## 2. Data flow

```mermaid
flowchart LR
    Scores["Adjacent scoreboard rows"] --> Observations["InferenceObservation"]
    Observations --> Agg["Aggregate actions"]
    Observations --> Combos["Ship build combos"]
    Agg --> Model["CP-SAT model"]
    Combos --> Model
    Model --> Solutions["Top-K feasible explanations"]
    Solutions --> CoreScores["Core scores payload"]
    CoreScores --> BffScores["BFF scores table"]
    BffScores --> Frontend["Scoreboard table with inference column"]
```

The first implementation solves each player independently. Cross-player coupling is deferred until ship trading, ship capture, and ownership transfers are modeled.

---

## 3. Module layout

Start with a small Core API subpackage so the solver and scoring model do not crowd the existing `scores` analytic:

```text
packages/api/api/analytics/military_score_inference/
|-- __init__.py
|-- accelerated_start.py    # observation deltas, backfill gate, synthetic prior row
|-- actions.py              # aggregate noisy actions (defense, ammo load, transfers)
|-- ship_build_combos.py    # eligible hull/engine/beam/torp combos (Phase 1G+)
|-- component_eligibility.py # hull/component id resolution for policy filters and catalog build
|-- tier_policy.py          # YAML policy load and resolve (#77)
|-- policy_ladder.py        # walk YAML policy steps, seed carry-forward, merge top-K
|-- inference_path.py       # prior-turn gate and path-variant resolve-then-dispatch
|-- inference_target.py     # observations from scoreboard rows; accelerated backfill source loading
|-- constraints.py          # hard equality targets and band-retry slack for observations
|-- models.py               # dataclasses for observations, actions, problems, solutions
|-- scoring.py              # scaled military-score contribution formulas
|-- score_arithmetic.py     # solution score breakdown for API diagnostics
|-- solver.py               # OR-Tools CP-SAT adapter
|-- inference_api_payload.py # inference result and solution API payload serialization
`-- analytic.py             # run_inference_with_artifacts entry; path dispatch to solver paths
```

Phase 1F shipped an interim flat `build_{hull}_{preset}` catalog in `actions.py`. Phase 1G moves ship builds into `ship_build_combos.py` and leaves aggregate actions in `actions.py`.

### 3.1 Accelerated start scoreboard (`concepts/accelerated_scoreboard.py`, `accelerated_start.py`)

**Domain rules:** [design-military-score-build-inference.md](design-military-score-build-inference.md) section 3.3.

When `settings.acceleratedturns = N` with `N > 0`:

- **Unreliable rows** (`1 <= turn < N`): scoreboard deltas are not trustworthy for a single-host-turn solve. `has_inferable_scoreboard_row(score, turn)` in `accelerated_start.py` returns false for these rows, for turn 1, and for a row that does not report its own turn (`score.turn != settings.turn`, see `api/concepts/scoreboard_rows.py`) -- every row of a pre-host turn N while accelerated start is open, which carries the game's turn-1 board.
- **First reliable row** (`turn == N`): `accelerated_inference_segments(score, turn)` splits activity into an optional `accel_window` segment (host turn `N-2`) and a `reported_host_turn` segment (host turn `N-1`). Each segment gets its own observation and a full YAML **policy ladder** solve via `policy_ladder.py` (`AcceleratedSplitPath`).
- **Later rows** (`turn > N`): use normal scoreboard deltas through `reported_scoreboard_deltas(score, turn)` and the single-row policy ladder (`PolicyLadderPath`).

**Resolve-then-dispatch:** `run_inference_with_artifacts` in `analytic.py` calls `resolve_inference_path` in `inference_path.py` before any observation is built or solver work runs. It returns one variant per path, each carrying only what that path infers from, and every consumer (admission, `build_inference_row_plan`, `run_inference_with_artifacts`, the corpus target resolver) dispatches with a `match`. Each inferable variant's `row_observation(score, turn)` is the row's observation. The run returns `InferenceRun = SolvedRun | SkippedRun`: a skipped run carries only the `no_prior_turn` payload, a solved run also the observation and catalog. `build_inference_row_plan` raises `NoPriorTurnRowPlanError` for a `NoPriorTurnPath` row, since admission skips those rows first; it gives split and backfill rows an `InferenceStreamOrchestration` over the variant itself.

| Path | When | Solver behavior |
|------|------|-----------------|
| `NoPriorTurnPath` | A row whose change columns are not known (`unknown` or `joined_at_baseline`, decided before every other path), turn 1, a row that does not report its own turn, or unreliable accelerated row with no backfill | Return `no_prior_turn` without CP-SAT |
| `AcceleratedBackfillPath(source, target_segment)` | Unreliable accelerated row; first reliable turn stored and its split has a segment for this row's host turn | Re-run split inference from the carried source (never reloaded); show the target segment. The row observation is the target segment's, on the row's own turn |
| `AcceleratedSplitPath(deltas, segments)` | First reliable row (`turn == N`) | Per-segment policy ladders, accelerated window first; `reported_host_turn` solves with the window's ships as fleet evidence (section 8.8.1); the row shows `reported_host_turn` |
| `PolicyLadderPath(deltas)` | Normal rows with a prior scoreboard row | Single `solve_with_policy_ladder` call |

**Inference admission skip** ([#356](https://github.com/SteveDraper/Planets-Console/issues/356)) is a cheaper gate than these path variants: viewpoint owner, Dead (elimination turn inclusive), live inbound Full Alliance, Stealth Mode, Horwasp, `no_prior_turn`, and `player_not_found` never submit `tier_solve`. Stealth greys **Include build inference** and keeps the Scores table. Share Intel is not a skip. See [design-military-score-build-inference.md](design-military-score-build-inference.md) §3.4.

**Accelerated backfill:** Unreliable accelerated rows (`turn < N`) can still produce inference when the game store holds turn `N`. `resolve_inference_path` loads the first reliable scoreboard turn once via `load_scoreboard_turn` (through `inference_target.py`), recomputes `accelerated_inference_segments` from that stored row, and `analytic.py` runs the same split solve once. The row's host turn (`turn - 1`) selects which segment's solutions and catalog are returned. Diagnostics include `accelerated_backfill`, `accelerated_backfill_source_turn`, and `accelerated_backfill_host_turn`. The scores analytic supplies `load_scoreboard_turn` when storage is available; callers without it (e.g. bare `infer_military_score_build`) cannot backfill.

**When `no_prior_turn` still applies:**

- **Unknown or joined row** -- the row's change columns are not known: no usable prior row on an omitting board, or a late joiner's first row (`ScoreChangeSource`).
- **Turn 1** -- no prior host turn (`diagnostics.reason`: `first_turn`).
- **Row that does not report its own turn** -- a pre-host turn N while accelerated start is open.
- **Unreliable accelerated row** (`turn < N`) when backfill cannot run: no `load_scoreboard_turn`, first reliable turn not stored, player missing on source turn, source row N does not report turn N (pre-host), or no segment for the target host turn (`diagnostics.reason`: `accelerated_backfill_unavailable`).

**Each segment is judged alone.** A segment refused before SAT (`uncharacterized_roster`) is recorded like any other segment result, and solving goes on to the next one. A row shows the status and product of its own host turn: row `N` its `reported_host_turn` segment, a backfill row its target segment. Another segment's status never changes the row's, whatever it is. Row `N` is stored with its own status even when the window ended `time_limited`: only the window's target keeps that status, which exports read as `stopped`, and no automatic retry follows. `hostTurnTargets` and `diagnostics.accelerated_segments` hold every solved segment, refused ones included, on both kinds of row, so an export finds each host turn that has a segment. A target's leftover and placeholders are the ones a row showing that segment has. A segment counts as missing only when it never ran, as in a row stopped before reaching it.

**Module split:** `api/concepts/accelerated_scoreboard.py` owns the game rules shared with the fleet analytic: homeworld baseline constants, `ScoreboardSnapshot`, `AcceleratedInferenceSegment`, the first reliable row's segment split and `is_accelerated_backfill_scoreboard_turn` (which rows backfill from that split). `accelerated_start.py` keeps the scores-analytic reading of score rows: `scoreboard_host_turn` and the partition slack. The row's deltas come from `concepts/scoreboard_deltas.py`, and the first reliable row's split from `concepts/accelerated_scoreboard_split.py`. The scaled military score deltas for starbase fighters and starbase and planet defense posts live in `api/concepts/military_score.py`.

**Homeworld baseline:** `starting_scoreboard_snapshot(settings)` in `concepts/accelerated_scoreboard.py` derives turn-1 military totals from Starmap flags (e.g. `homeworldhasstarbase`, standard homeworld starbase fighters and defense posts, one starting freighter, one planet).

**Diagnostics (not solver inputs):**

- `synthetic_scoreboard_before_reported_deltas(score)` -- totals at host turn `N-1` inferred by subtracting row deltas from turn `N` totals.
- `infer_accelerated_window_ship_builds(score, turn)` -- splits freighter/warship build counts across the accelerated window vs the reported host turn `N-1` delta fields; used in tests and future UI copy, not in CP-SAT constraints today.

**Tests:** `packages/api/tests/test_accelerated_start_scoreboard.py` (store-backed cases when `.data` is present; fixture-backed cases that need committed corpus JSON live alongside the inference corpus harness tests).

Do not register `military_score_inference` as a separate user-facing analytic. The solver package should be called by the existing `scores` analytic when inference is requested.

BFF and frontend files should follow existing analytics structure:

```text
packages/bff/bff/analytics/scores.py
packages/bff/bff/analytics/registry.py
packages/frontend/src/analytics/scores/
```

The implementation should not put solver logic in the BFF or frontend.

---

## 4. Core dataclasses

Use plain dataclasses in the Core package.

```python
@dataclass(frozen=True)
class InferenceObservation:
    player_id: int
    turn: int
    military_delta_2x: int
    warship_delta: int
    freighter_delta: int
    priority_point_delta: int
    starbases_owned: int
    is_after_ship_limit: bool


@dataclass(frozen=True)
class CandidateAction:
    id: str
    label: str
    score_delta_2x: int
    warship_delta: int = 0
    freighter_delta: int = 0
    priority_point_delta: int = 0
    build_slot_usage: int = 0
    lower_bound: int = 0
    upper_bound: int = 0
```

The important modeling rule is that action variables are non-negative integers, but action contribution vectors may contain positive or negative values. Aggregate actions carry no scalar probability weight: their plausibility is expressed entirely through count-dependent probability bins (`ProbabilityBucket`), including a leading `none` bin for `count == 0` (see section 5.1).

```python
@dataclass(frozen=True)
class ProbabilityBucket:
    label: str
    lower_count: int
    upper_count: int
    marginal_weight: int
```

Use buckets when the probability of `n` repeated actions is not `n` independent repetitions of the same event. For example, building 10 defense posts is plausible, building 100 is much less plausible, but 100 defense posts should not be penalized as 100 independent rare choices.

```python
@dataclass(frozen=True)
class InferenceProblem:
    observation: InferenceObservation
    actions: tuple[CandidateAction, ...]
    probability_buckets_by_action_id: dict[str, tuple[ProbabilityBucket, ...]]
    max_solutions: int = 20
    time_limit_seconds: float = 20.0
```

**Target extension (Phase 1G+):** ship builds become structured combos; aggregate noisy actions stay flat.

```python
@dataclass(frozen=True)
class ShipBuildCombo:
    combo_id: str
    hull_id: int
    engine_id: int
    beam_id: int | None       # None = no beams fitted
    torp_id: int | None       # None = no torp tubes fitted
    beam_count: int           # 0 .. hull.beams
    launcher_count: int       # 0 .. hull.launchers
    labels: tuple[str, ...]   # display labels; multiple when score-equivalent
    score_delta_2x: int
    warship_delta: int
    freighter_delta: int
    probability_weight: int


@dataclass(frozen=True)
class InferenceProblem:
    observation: InferenceObservation
    aggregate_actions: tuple[CandidateAction, ...]
    ship_build_combos: tuple[ShipBuildCombo, ...]
    ship_build_tier: int
    probability_buckets_by_action_id: dict[str, tuple[ProbabilityBucket, ...]]
    max_solutions: int = 20
    time_limit_seconds: float = 20.0
```

The solver sums contributions from **both** aggregate action counts and ship-build combo counts into the same hard constraints.


@dataclass(frozen=True)
class InferenceSolutionAction:
    action_id: str
    label: str
    count: int


@dataclass(frozen=True)
class InferenceSolution:
    objective_value: int
    actions: tuple[InferenceSolutionAction, ...]


@dataclass(frozen=True)
class InferenceResult:
    status: str
    solutions: tuple[InferenceSolution, ...]
    diagnostics: dict[str, object]
```

These contracts can be refined during implementation, but the boundary should stay explicit: observations and candidate actions go into the solver; ranked feasible explanations come out.

---

## 5. CP-SAT formulation

For each `CandidateAction`, create one integer variable:

```text
count[action] in [lower_bound, upper_bound]
```

Add hard constraints:

```text
sum(score_delta_2x[action] * count[action]) == observation.military_delta_2x
sum(warship_delta[action] * count[action]) == observation.warship_delta
sum(freighter_delta[action] * count[action]) == observation.freighter_delta
sum(priority_point_delta[action] * count[action]) == observation.priority_point_delta
sum(build_slot_usage[action] * count[action]) <= observation.starbases_owned
```

Priority points should be configurable at first. If queue behavior is not yet confirmed for a scenario, run the solve with priority points as a diagnostic or optional constraint rather than silently accepting a wrong queue model.

Add an integer objective:

```text
maximize ranking_penalties + ranking_heuristic_terms
```

Ranking penalties are scaled integer values derived from catalog marginal weights (inverted so higher is better). For example, a common race-appropriate hull receives a better penalty than an unusual one, and generic defense-post explanations receive a worse penalty so they do not crowd out more informative ship-build explanations.

### 5.1 Count-dependent probability terms

Some actions need probability as a function of count, not as a constant per unit. Define **magnitude bins** (`ProbabilityBucket`): each bin has a count range and a marginal weight. The catalog assigns an ordered tuple of bins per bucketed action.

Example for planetary defense posts:

| Bin | Count range | Marginal meaning |
|-----|-------------|------------------|
| none | 0-0 | action did not happen (occurrence prior) |
| modest build-up | 1-10 | plausible local development |
| heavy build-up | 11-50 | less likely but common in border areas |
| extreme build-up | 51-100 | possible but strongly penalized |

Every bucketed action has a leading **`none` bin** `[0, 0]` ahead of its positive magnitude bins, so `count == 0` ("did not happen") is a first-class outcome that carries its own marginal weight (the **occurrence prior**). The action still has a single integer count variable (`defense_posts_total`). CP-SAT does **not** decompose that count into per-bin integer variables. Instead, for each bin the solver adds one **ranking bin indicator** boolean that is active when the count falls in that bin's range:

```text
for each bin i with range [lower_i, upper_i]:
  ranking_bin_i active => lower_i <= defense_posts_total <= upper_i
sum(ranking_bin_i) == 1
```

Exactly one bin indicator is always active. When the count is zero the `none` bin is active; when the count is positive, the bin whose range contains the count is active.

The objective applies **one rescaled penalty per active bin**, not a per-unit sum across bins. Each active indicator contributes `-ranking_penalty_from_marginal_weight(bin.marginal_weight, max_marginal_weight)` where `max_marginal_weight` is the largest marginal weight among that action's bins. The `none` bin has penalty `0` only when it is the max-weight bin; any positive bin then sits below it by the **occurrence cost**, so an action that fires pays a fixed occurrence penalty on top of its magnitude cost. When a positive bin is heavier, leaving the action out pays the difference. This keeps the CP-SAT objective linear while avoiding the wrong assumption that 100 defense posts are as unlikely as 100 fully independent one-post actions.

Every aggregate action is bucketed this way. The sole exception is `evil_empire_free_starbase_fighters`, which is non-bucketed and contributes no ranking term. Ship-build combo counts use per-unit combo penalties (plus partial-weapon-slot penalties when configured).

**Ranking heuristics** layer on top of bin and action penalties (see `ranking_heuristics.py`):

- **Occurrence prior (none bin):** the gap from the `none` bin down to any active bin is the per-action occurrence cost. It is encoded directly in the bin marginals (data-derived from the asset `0:` seed), not as a separate parsimony term; it reproduces the legacy flat parsimony penalty (`LEGACY_PARSIMONY_OCCURRENCE_PENALTY`).
- **Tier overflow:** when tier policy raises an action's upper bound above its admission cap, a flat boolean fires when count exceeds the admission cap and adds one overflow marginal penalty (not per unit above the cap).
- **Action-family diversity caps:** hard constraints limiting how many distinct torpedo-load or fighter-channel member actions may be active simultaneously.

This bin-indicator pattern applies to:

- starbase defense posts,
- starbase fighter increases,
- loaded fighter increases,
- loaded torpedoes by type,
- future mine-laying quantities.

**Inference build priors (#86):** population-level weights for ship combos and aggregate magnitude bins are loaded from per-**inference game category** YAML assets, converted from un-normalized counts to log-probability integer weights at catalog build. Authoritative spec: [design-military-score-inference-build-priors.md](design-military-score-inference-build-priors.md).

---

## 6. Top-K solving

Do not enumerate all feasible solutions. Low-value actions can produce many exact but unhelpful combinations.

Use repeated optimization:

1. Build the model and solve for the best objective value.
2. Extract the non-zero action counts.
3. Add a no-good cut excluding that exact action vector.
4. Re-solve for the next best solution.
5. Stop when `max_solutions`, solver status, stream cancel (#71 SPA), or **batch** time budget is reached.

A no-good cut requires at least one count to differ from the excluded assignment. `BuiltModel.count_differs_from` gives the one indicator variable per count and value that detects this. All cuts on a model share those indicators, because most counts are 0 in every excluded assignment, and a clone keeps them. Cuts stay inside `near_best_structural_search.py`, so the rest of the analytic only sees top-K results.

**Phase 1H (#71):** the policy ladder and per-tier top-K loop emit the **full held top-K** on the NDJSON wire whenever a new **inference explanation signature** is admitted (incremental-only via solver `on_solution` -- no post-solve re-merge), before the row is complete, so the UI can show an **inference solution count indicator** (and open a partial modal) while later alternatives are still enumerating. Cross-row **inference row scheduler** interleaves tier jobs. SPA uses one multiplexed **inference table stream** plus **inference global pause**; a turn or perspective change detaches the old stream's rows (no cancel), and implicit stream cancellation remains for disabling build inference and explicit cancel/recompute. Batch JSON still returns only after top-K or per-case time budget.

The solver should return:

- `exact` when at least one feasible solution is found,
- `no_exact_solution` when the model is infeasible under enabled constraints,
- `time_limited` when the **batch** time budget is reached before proving optimality (not used as the primary SPA stop mechanism after #71),
- `stopped` when the stream is cancelled (#71 SPA implicit cancel, such as disabling build inference; a turn or perspective change detaches and is not cancel),
- `invalid_problem` when generated action bounds or observations are inconsistent before solving.

---

## 7. Scoreboard integration

The user-facing feature belongs to the existing **Scores** analytic. It should not appear as a separate analytic in the analytics list.

### 7.1 Analytics pane

Add an option inside the existing Scores tile:

- label: `Include build inference`,
- control: checkbox,
- default: off,
- disabled state: disabled only when Scores itself is unavailable,
- behavior: when checked, the scoreboard table requests or computes inference details in addition to normal score rows.

The checkbox should preserve the normal Scores analytic behavior. Turning it off should return the current scoreboard table shape with no inference column.

### 7.2 Scoreboard table

When inference is enabled, add one extra column to the existing scoreboard table.

| Icon | Meaning | Hover text | Click behavior |
|------|---------|------------|----------------|
| **Inference solution count indicator** | Outlined badge with **N** = rows currently held in **inference merged top-K**. Exact is green; complete **mine-score residual** with **ship-first near-solution**s is the same badge in blue. While search is in flight and **N = 0**, show a **dashed-border badge with 0** (same count-badge chrome, not a separate hourglass icon). When **N > 0** on the exact path, use a solid border; **N** rises toward K while search continues until `isComplete`. Overshooting ship-first lists do not appear mid-search. In-progress search adds an animation affordance on the badge. | summarize top solution when **N > 0** (blue badge: N first, leftover second); show that inference is still running when **N = 0** | open modal with ranked held solutions when **N > 0** (exact: grows while streaming until plateau at K; residual list arrives on `complete`). Exact path: no modal until the first held leftover-0 arrives |
| Paused | row frozen by **inference global pause** | paused summary; held count when **N > 0** | modal when **N > 0**; resume all via column header |
| Red cross | natural completion with no exact explanation, invalid problem, or solver failure | summarize failure status and key diagnostics | no modal in #48; tooltip only (failure diagnostic modal is a later option) |
| Residual / skip chrome (#360 persist shipped in #366; stream/SPA chrome shipped in #367; ship-first list persist #413 / chrome shipped #415) | Distinct from the single red X: muted skip (no modal); empty-list `moderate_residual` vs `mine_score_residual` markers + leftover; complete **mine-score residual** with **N > 0** uses the blue count badge (not hexagon). `no_exact_solution` keeps the red X. Design §3.8. | empty-list: status + leftover; blue N: count first, leftover second | skip: no modal; residual / complete-failure: existing detail, no new modal |
| Global pause (column header) | freeze or resume all rows on this scope | pause/resume all build inference | `POST/DELETE .../inference/global-pause` |

The row-level dashed-zero badge means the frontend should track inference status per player, not block the whole scoreboard table until all rows are solved. The table should remain useful while slower rows are still pending. With Phase 1H streaming (#71), the badge transitions from dashed **0** to a solid count when the first `solution` event arrives with a non-empty held top-K (`N` becomes 1), not when top-K enumeration or the full policy ladder finishes.

### 7.3 Solution detail modal

**Authoritative UX spec:** [design-military-score-inference-solution-modal.md](design-military-score-inference-solution-modal.md) (issue **#48**).

Summary:

- Opens when **N > 0** and row status is `success`, `paused`, or complete `mine_score_residual` with **ship-first near-solution**s; exact path live-updates while search runs (residual list arrives on `complete` only).
- Player-facing header: turn/host-turn context, observed constraint deltas (scoreboard units). No `appliedEqualities`, no 2× parentheticals, no `summary` body, no PP diagnostic note, and no spectator delta-source note in the modal (those appear in the Scores diagnostics panel only).
- All held top-K solutions, each with **Plausibility** header (`objectiveValue`) and an icon | action | military subtotal table plus explained-vs-observed footer. **Ship-first near-solution** headers include a family chip (`Mine leftover` / `Ammo top-up`); a mixed-list subtitle appears when both families are present (shipped #415).
- **Accelerated-start segments** are internal: modal uses top-level row `solutions` and `constraints` only (Core already promotes the row-relevant segment).
- Hull row icons via frontend `hullImageUrl()`; aggregate rows use Lucide fallbacks until #89.
- Relative probability pruning and tail collapse: follow-on **#88**.

### 7.4 API shape

Keep the Core solver as an internal component. The Core `scores` analytic should accept an option such as `include_military_score_inference`. When false, it returns the current score rows. When true, each row may include an `inference` object:

```json
{
  "status": "exact",
  "summary": "Feasible build explanation found",
  "solutionCount": 4,
  "isComplete": true,
  "solutions": []
}
```

Inference is fetched **per scoreboard row** at the solver layer. Three wire paths:

| Path | Consumer | Completion |
|------|----------|------------|
| **Batch JSON** | Inference corpus harness, CI | Returns after top-K enumeration, or at the per-case `time_limit_seconds` (default 20s) or the limits of a requested **search effort level** |
| **NDJSON table stream** | SPA (#71) primary | One connection per shell scope; multiplexed row events |

**Batch (current):** `GET .../scores/inference?playerId=...` returns one JSON payload when the row solve completes or hits the time budget.

**Table stream (Phase 1H, #71, SPA primary):** `GET .../scores/inference/table-stream?playerIds=...` returns one NDJSON connection for all requested rows. Events: `solution`, optional `progress`, `globalPause`, terminal `complete` / `error`. Row-scoped events include `playerId`. Follow the load-all progress pattern (`readNdjsonStream`, Zod-owned event shapes). Each `solution` event carries the **full held top-K** for that row (ranked explanations plus **inference solution rank weight**); the consumer replaces local held state from the payload (server owns merge and K-best eviction). Terminal `complete` events include the same `solutions` array shape when the row finishes; the consumer replaces local held state from the terminal payload (authoritative final top-K). Terminal `complete` diagnostics include **`fleetTorpInputStatus`** for every row that ran its search (section 8.8.5). On stream connect, orchestrator **`background`-band** submissions for `fleet@(host_turn - 1)` per player may run in parallel with row scheduling ([#200](https://github.com/SteveDraper/Planets-Console/issues/200)). The dashed-zero badge transitions to a solid count when the first `solution` arrives with `solutions.length >= 1`; the badge and modal track `solutions.length` while search continues.

**Stream disconnect:** when the table stream ends (client `AbortSignal`, refresh, network loss, or natural completion after all rows finish), teardown is **detach-only** ([ADR 0006](adr/0006-table-stream-lifecycle-invariants.md)): clear **inference global pause** when the closing stream still owns the scope (a superseded stream leaves the newer stream's pause alone), keep a row shell `DETACHED` only while the scope's ladder stamp names it (a mid-ladder row that may resume, be handed over or persist late) and retire every other row shell, leave in-flight solve tokens alone, and unregister stream observers. A row whose `tier_solve` ladder has started keeps solving after the stream closes: each tier wire build claims the scope's ladder through `claim_tier_ladder`, which stamps it with `(run_id, execution_generation, scores_epoch)`, and the next continuation of the same scores node resumes that `DETACHED` RowRun instead of restarting the ladder or re-admitting. The resume is guarded on read: a replaced scores node (new execution generation) or a changed scores epoch retires the `DETACHED` shell and the step takes the admit path. The scores epoch is the fleet@N-1 turn generation plus the player's **hull mask revision** ([#656](https://github.com/SteveDraper/Planets-Console/issues/656)): a mask override applies at every turn and perspective, so a mask save or reset moves the epoch of all the player's scores scopes, the orchestrator discards any of their steps that ran across the change, and no retained ladder built from the old mask resumes or is handed over. The stamp is also released when its run is cancelled or retired and when the scores node reaches `complete` or `failed`, which retires a `DETACHED` shell. A node execution that ends by abort (`ComputeScopeAbortedError`) instead cancels the run its stamp names (`CANCEL` on a `StampedLadderRun`, ADR 0006 §4), so its solve stops and its late persist is refused; a wire build for an execution that has already ended claims nothing. A mid-ladder reopen, or a stream that opens at a hop a walk's background run is solving, registers its own stream run, which the next wire build claims. The claim's winner is the top of one ranking of the scope's runs, decided on read (`tier_row_run_registry._rank_scope_runs_locked`): the latest-registered stream run, then the run the serving stamp names, then the earliest-registered background run. A run that loses the ranking stays registered and wins a later claim once the runs above it leave; a background run never displaces a stream's run or a stamped ladder. **Ladder hand-over** ([#632](https://github.com/SteveDraper/Planets-Console/issues/632)): when that stamp replaces one that still serves the node execution and scores epoch, the unfinished ladder (one `TierLadder` value: `ladder_state`, `orchestration` and `scores_epoch`, the scores epoch its content was computed for) moves to the new run and continues from the same tier; a finished or stale ladder is not inherited. The kept `scores_epoch` is what lets an analytic export serve the handed-over ladder: an export serves a scheduler run's ladder only while that epoch is the export's own, and a ladder from another epoch, or one no claim has rebuilt (`scores_epoch` None), exports `in_progress` with nothing held ([design-analytic-exports.md](design-analytic-exports.md#searchstatus-generic)). A winner runs its own ladder only when the serving stamp names it and a tier step has started that ladder; any other winner (a fresh run, a new node execution even at the same scores epoch, a run left behind by a moved epoch such as a hull mask change, or a run whose earlier rebuild no tier step has taken) gets a **pending ladder rebuild** from the claim's mask snapshot, which the next tier step applies under the run's `tier_lock` before it solves ([#656](https://github.com/SteveDraper/Planets-Console/issues/656)). The ladder a row registers with is a placeholder: the first claim always rebuilds it. An open stream sees the rebuilt ladder from its next held-solutions update; no reset event is sent. The tier wire carries the claim's stamp (`ladderStamp`) to the step's persist, and `ScoresPersistencePolicy.persist` writes the row only through a guard (`TierRowPersistGuard`) that holds the player's hull mask key lock across the write. Under that lock the guard first asks whether the stamp is still the scope's; when it is not, because the run was cancelled or a newer run or node execution claimed the ladder, the save silently writes nothing (ADR 0006 §3). It then refuses the write with `DiscardedWorkRefused` when the stamp's scores epoch is no longer current. The orchestrator re-queues that refused step; a mask change therefore either lands before the write is checked or after it is written. Choosing the run, the hand-over, the retire and the stamp are one registry operation, so a run registered while a wire build is choosing survives it and is ranked at the next claim. Every other run for the scope is retired at the claim, the scheduler forgets those run ids, and the new run's stream gets the held top-K of the turn its row shows, when the moved ladder has any, without an inference evidence announcement (no fleet epoch bump). The reopened stream sees progress from the next tier boundary; a reopen during the last tier gets its terminal through the scope-outcome orphan delivery. Reopening the table stream on the same scope **replays** durable **scores inference row persistence**; rows without a valid persisted terminal still schedule fresh work. **Disable build inference** is cancel, not disconnect -- it drops shells and the ladder stamps that name them, seals drain, cancels tokens, and aborts orchestrator scopes.

**Global pause:** `POST/DELETE .../scores/inference/global-pause` freezes or resumes all scheduler work for the current scope **while the table stream is connected**. Open streams receive `globalPause` events; held top-K remains visible with paused chrome. The frontend syncs pause-control state from stream `globalPause` events.

**Re-admit failure:** when a row's re-admit raises (a reschedule whose dependency-chain fill cannot fetch a turn, say), the row gets an `error` terminal on pending wire and stays `SOFT_PROVISIONAL`, so the orphan node's later outcome still repaints it ([ADR 0006](adr/0006-table-stream-lifecycle-invariants.md) §2).

**SPA time budget:** none. A row runs until the ladder completes, **inference global pause** freezes it (on an open stream), or the stream is **cancelled** (disable build inference, explicit cancel/recompute, and from #633 a game change that stops an accepted walk -- **not** client disconnect, and **not** a turn or **perspective** change, which detaches). Implicit cancel may emit `complete` with `status: stopped`, `isComplete: true`, and the last held top-K on the wire when applicable. Disconnect does not imply that terminal; reconnect may still show persisted terminals without recalculating.

**#77 batch path (before #71 stream UI):** same merge semantics (section 8.5.4) without wire events; `solutionCount` in the batch payload reflects final held top-K size.

### 7.5 Inference row scheduler (#71)

Thin stream adapter over the process-wide **compute orchestrator** (glossary: `CONTEXT.md` **Inference row scheduler**; [design-compute-orchestrator.md](design-compute-orchestrator.md)). Retains scope guard, per-row **inference row run** registry, **inference global pause** dispatch gate, and stream event emission via orchestrator **scope-outcome listeners**; submits `tier_solve` **compute step**s instead of draining a private worker queue. The legacy private `threading.Thread` worker pool and FIFO `_work_queue` dequeue path are removed.

1. When the table stream schedules a row, construct a tier-1 **inference tier job** (deltas, player id, ladder entry state) and submit `tier_solve` on the scores scope. The request asks for no band: the open stream watches the row's shell, so the node and its dependencies derive `stream_attached` ([design-compute-orchestrator.md](design-compute-orchestrator.md), Band derivation).
2. When a tier step completes with `continue`, submit that row's tier-(n+1) continuation (seeds, held solutions, signatures). Per-row tier chains are strictly sequential on one analytic compute node.
3. Cross-row fairness (tier-1-before-continuations) lives in the global orchestrator pool, not an adapter-owned queue.
4. Emit `solution` events (full held top-K) from merge-admit hooks inside the tier step.
5. Soft non-durable terminals **park** the DAG node (scores-owned wake); they do not hot-continue. Durable terminals go through `ScoresPersistencePolicy.persist`, gated by the step's ladder claim (`TierRowPersistGuard`).

One schedulable step = one full **inference search tier** for one scoreboard row (catalog build, exact/band passes, within-tier top-K, merge, seed output).

**Table stream multiplexing:** per-row event queues are round-robin drained into one NDJSON generator; `playerId` tags identify the row on the wire.

**Global pause (soft):** pause broadcasts `globalPause` and blocks new `tier_solve` dispatches via an orchestrator **dispatch gate**, the only place pause holds work: tier-1 and continuation steps wait in the ready queue behind the gate, and a row admitted while paused is still submitted. In-flight pool work already running continues until the current tier step completes and may still emit `solution` events. Resume clears pause and runs one dispatch pass, releasing the gate-held nodes. A turn or perspective switch clears pause the same way: the new stream's scope claim runs that dispatch pass. Applies only while the table stream stays connected. **Stream disconnect** of the stream that still owns the scope clears server-side global pause, releasing held work as Resume does (a superseded stream's close leaves the newer stream's pause alone), and **detaches** row shells (does not cancel in-flight tokens); reconnect replays durable row persistence where present.

**Accelerated-start rows:** same scheduler path as normal rows in v1; internal accel segments stay inside the row path (no per-segment SPA time split).

**Cancellation vs disconnect:** each row run has a cancel token. Disabling build inference and explicit cancel/recompute call `cancel_run` (lifecycle `CANCEL` + `abort_scope`), which cooperatively stops in-flight work and refuses late persist. **Client disconnect and a turn or perspective change are not cancel** -- a stream detaches its own rows when it ends, retaining shells for late persist, and claiming a new scope (`begin_scope`) detaches no run. There is no per-row halt API in the SPA. See [ADR 0006](adr/0006-table-stream-lifecycle-invariants.md).

**Accelerated-start lifecycle:** segment chaining and terminal row-complete assembly live in `InferenceStreamOrchestration`; the scheduler delegates after each segment's ladder finishes. Batch JSON uses `solve_accelerated_segments` with per-segment time budgets (see module docstring in `inference_accelerated.py`). Both paths build the row with `accelerated_row`, so they show the same status, product and `hostTurnTargets`. Both paths take each segment's prior fleet from `prior_fleet_for_segment` (section 8.8.1). The stream path derives it at every tier step, under the run's `tier_lock`, from the segment solves the ladder carries, so a hand-over keeps the window evidence and a ladder rebuild drops it.

**Inference solve interrupt boundary (v1):** cooperative cancel at sub-step boundaries inside a tier job (top-K iterations, seed attempts, exact vs band passes) plus `StopSearch()` when cancel fires mid-`Solve()`. Disconnect is **not** this boundary. OR-Tools CP-SAT cannot resume internal search state across `Solve()` calls. **Known gap:** a long first-feasible `Solve()` on a huge catalog may block cancel until that call returns. **Follow-on:** retry `UNKNOWN` sub-steps until feasible or cancelled (see `CONTEXT.md` **Inference solve interrupt boundary**).

---

## 8. Action catalog

The catalog has **two layers** that feed the same CP-SAT hard constraints:

1. **Aggregate actions** -- flat `CandidateAction` rows for repeated or location-agnostic effects.
2. **Ship build combos** -- sparse `(hull, engine, beam?, torp?, counts)` tuples with integer count variables (Phase 1G+).

Do **not** fold build-time fighter or torpedo **ammo** into ship combos. Loaded fighters and loaded torpedoes are separate aggregate actions that can take non-zero counts alongside ship builds.

### 8.1 Ship build combos (target model)

Each combo describes **one ship construction configuration** built at a starbase:

- one hull type;
- `hull.engines` copies of **one** engine type;
- `beam_count` copies of **one** beam type, or zero beams fitted;
- `launcher_count` copies of **one** torp tube type (via a torp's `launchercost`), or zero tubes fitted.

**Independence of beams and tubes:** omitting beams, omitting launchers, or omitting both is always allowed when the hull has the corresponding slots. Beams and tubes are not required to be fitted together.

**Same-type rule:** when `beam_count > 0`, all fitted beams share one beam type. When `launcher_count > 0`, all fitted tubes share one torp type (`launchercost`).

**Construction score** (scaled `score_delta_2x`):

```text
hull.cost
+ hull.engines * engine.cost
+ beam_count * beam.cost            (if beam_count > 0)
+ launcher_count * torp.launchercost (if launcher_count > 0)
plus minerals via megacredits + 5 * minerals
times 2 for military score scaling
```

Ammo (fighters loaded on ships, torpedoes loaded into tubes) is **not** part of this formula.

**Warship vs freighter:** a hull is a warship when it has `beams > 0`, `launchers > 0`, or `fighterbays > 0`; otherwise it counts as a freighter for `shipchange` / `freighterchange` constraints.

**Buildable hulls:** intersection of `player.activehulls`, race hull lists, `turn.racehulls`, and hulls present in `turn.hulls`. Do not filter hull catalog rows on `Hull.isbase`; Planets.nu marks normal starships with `isbase: true`.

**Eligible components** (widened by search tier -- see 8.5):

- engines from `player.activeengines` intersect `turn.engines`;
- beams from `player.activebeams` intersect `turn.beams`;
- torps from `player.activetorps` intersect `turn.torpedos` (tube cost only).

**Combo families by tier:**

| Tier focus | Beam / launcher counts | Typical use |
|------------|------------------------|-------------|
| Early tiers | `0` or maximum slot count only (`beam_count in {0, hull.beams}`, `launcher_count in {0, hull.launchers}`) | Default search; covers almost all practical builds |
| Later tiers | Intermediate counts `1 .. hull.beams - 1` and `1 .. hull.launchers - 1` | Niche partial-fit builds; lower priority |

Early tiers still include **minimal** builds `(beam_count=0, launcher_count=0)` for hulls with slots, including unarmed warships and torp hulls with empty tubes and/or empty beams.

**Global linking** (same hard constraints as today, summed over both layers):

```text
sum_agg(score_delta_2x * count)
  + sum_combo(score_delta_2x * build) == military_delta_2x

sum_agg(warship_delta * count)
  + sum_combo(warship_delta * build) == warship_delta

sum_agg(freighter_delta * count)
  + sum_combo(freighter_delta * build) == freighter_delta

sum(build_slot_usage) <= starbases_owned
```

Ship combos use `build_slot_usage = 1` per ship. Priority-point deltas on ship builds remain **zero** in production except **idle-dock PP equality** (design §3.7 / [#359](https://github.com/SteveDraper/Planets-Console/issues/359): shipped, [#370](https://github.com/SteveDraper/Planets-Console/issues/370)). Post-limit spend is [#364](https://github.com/SteveDraper/Planets-Console/issues/364). Off-lattice or planet/SB drop: PP stays diagnostic-only.

**Solution shape:** emit structured rows `{ hull, engine, beam?, torp?, beam_count, launcher_count, count }` rather than opaque `build_*` preset IDs.

### 8.2 Interim flat ship builds (Phase 1F -- to be replaced)

Phase 1F shipped a reduced flat catalog (`build_{hull}_{preset}`) with known gaps:

- single default engine (lowest ID in `turn.engines`);
- single default beam and torp type for armed presets;
- no beam-type or engine-type enumeration;
- preset names `empty` / `torpedoes` only.

This was enough to prove the pipeline but produces frequent INFEASIBLE results when the true build used other components. Phase 1G replaces this block with section 8.1.

### 8.3 Aggregate noisy actions

Aggregate actions where location detail is not yet known:

- `planet_defense_posts_added_total`,
- `starbase_defense_posts_added_total`,
- `starbase_fighters_added_total`,
- `ship_fighters_added_total`,
- `ship_torps_loaded_{torpedo_id}` for each torp type in `turn.torpedos`.

These variables still have exact score contributions, but they avoid one variable per planet or starbase in the initial version.

**#77 deferral:** aggregate noisy actions from section 8.3 enter only via cumulative **tier aggregate allowlist** on higher policy steps (section 8.5.2). `evil_empire_free_starbase_fighters` remains outside the allowlist.

### 8.4 Negative actions

Support signed contribution vectors from the start:

- fighter transfer from ship to starbase: negative score delta,
- fighter transfer from starbase to ship: positive score delta,
- **ship departure** and **trade** (shipped, [#370](https://github.com/SteveDraper/Planets-Console/issues/370)): design §3.7. A **gift** is a **departure receiver** of a ship departure, not a family. Bounds are **prior-fleet decrease candidate**s, not unbounded cancellation and not inverted ship-build combos.

Negative actions need explicit upper bounds. Without bounds, positive and negative actions can create cancellation loops and a huge number of equivalent solutions.

### 8.5 Inference search tier ladder (#77)

**GitHub:** #77 (static YAML policy). **#78** (global resolve-time overlay) was cancelled; runtime catalog widens use step-local mechanisms such as `includeComponentIds` for **hull collision twin** admission (#226). **Supersedes** interim hardcoded tiers 0--4 (#52, #72) and partial-slot step #54 (absorbed into policy). Glossary: `CONTEXT.md` (**Inference search tier**, **Inference tier policy**, **Fine-grained slack action**, etc.).

A full cross product of buildable hulls times eligible engines, beams, and launcher torpedo types can reach **low thousands to ~10k** combo variables in worst cases. Prefer a **variable-length unified ladder** loaded from static YAML over a fixed four-step ship-build loop with always-on aggregate actions.

#### 8.5.1 Interim implementation (pre-#77)

Phase 1G shipped `_solve_with_tier_retry` with hardcoded tiers 0--4 in code (`START_SHIP_BUILD_TIER`, `MAX_SHIP_BUILD_TIER`). Component defaults use **lowest engine/beam id** and **lowest torpedo tech level** -- not explicit early-game tech bands. **All** aggregate noisy actions from section 8.3 are included at every tier. That combination produces false positives: **fine-grained slack actions** pad military score before the true ship build appears at a higher tier.

#### 8.5.2 Policy asset

- **Path:** `assets/analytics/scores/tier_policy.yaml` at repo root (`assets/analytics/<analytic_id>/` pattern for analytic static config; distinct from `packages/api/api/storage/assets/` test/seed JSON).
- **Loader:** `resolve_tier_policies(base_path)` in `tier_policy.py`.
- **Steps:** ordered list of **inference tier policy** records. Each step is a strict superset of the prior step on every dimension it controls.

Per-step fields (informal schema; exact YAML shape is implementation-owned):

| Field | Meaning |
|-------|---------|
| `id` | Stable step id for diagnostics |
| `filters` | Catalog constraints for all four ship-build axes (see below) |
| `beamSlotCounts` / `launcherSlotCounts` | `none` (0 or max only) vs `partial` (niche intermediate counts); dedicated policy step before `partial` |
| `aggregateAllowlist` | Cumulative **tier aggregate allowlist**: action id -> max count |
| `alpha` | Military-score band tolerance in **2x** units; **final step must be `0`** |
| `maxSeeds` | Band near-solutions to carry to next step (default **5**) |
| `allowShipOnlyExactEarlyStop` | When `true`, the ladder may stop after this step if a ship-builds-only exact meets `shipOnlyExactEarlyStopMinPlausibility`. Default `false` when omitted. |
| `hullCollisionTwinWiden` | When `true`, the ladder loads hull-collision twin assets and may union admitted high-tech hull ids via runtime `includeComponentIds` (or skip when no partners). Default `false` when omitted. Gated by this flag, not by step `id`. |
| `endsShipFirstPrefix` | When `true`, the in-regime ship-first prefix ends at this step (item 15 / design §3.10). Default `false` when omitted. At most one step may set it; the default asset must have exactly one. |
| `nearBestObjectiveThreshold` | Optional per-step override of `solverThresholds.nearBestObjectiveThreshold`. Omit to inherit the global default. When present, must be a non-negative int (null is rejected; banding is always on). |

Top-level `solverThresholds` (required ints unless noted):

| Key | Meaning |
|-----|---------|
| `shipOnlyExactEarlyStopMinPlausibility` | Minimum `objectiveValue` for ship-only exact early-stop (#226). |
| `noNewExactSignaturesEarlyStopMinPlausibility` | Minimum best-held `objectiveValue` before a catalog-noop / no-new-signature step may halt the ladder (#236). Production YAML uses the same value as ship-only exact early-stop. |
| `nearBestObjectiveThreshold` | Default within-tier near-best band width T (ranking obj in `[Z*-T, sliding max]` after first maximize). Defaults to **250** when omitted. Individual steps may override with the same key; omit on a step to inherit this global default. |
| `recentMinefieldObservationTurns` | Default **3**. Host-turn window for **recent minefield observation**. Regime entry (i) is any owner field `units > 0` in that window. `largeMinefieldObservationMinUnits` is dropped (#411). |

**`filters` object:** required keys `hulls`, `engines`, `beams`, `launchers`. Each value uses the same shape:

| Subfield | Meaning |
|----------|---------|
| `all: true` | **Widened** eligibility on that axis (not "every turn-catalog id"). **hulls:** all buildable hull ids for the player, no tech band. **engines / beams / launchers:** player `active*` intersect turn catalog; **empty active list jumps to full turn catalog** for that axis. Mutually exclusive with `techLevels`. |
| `techLevels: [...]` | Non-empty tech-level allowlist; component ids derived at runtime. **hulls:** intersect buildable hull set. **Other axes:** filter turn catalog by `techlevel`. Required when `all` is false or absent. |
| `raiseMaxTechFromPriorFleet` | When `true` on a `techLevels` axis, raise the band ceiling from prior-turn fleet max tech (`1..max(configured_max, observed_max)`) when fleet input status is `applied` (#227; section 8.5.8). Mutually exclusive with `all`. Default `false`. |
| `componentIds: [...]` | Optional future refinement: further restrict resolved ids (e.g. when multiple ids share a tech level). Parsed but unused in v1 eligibility unless non-empty. |

Static YAML steps widen by **strict superset on `techLevels` lists** or by switching an axis from `techLevels` to `all: true` (one-way; cannot narrow back).

**Fine-grained slack deferral:** v1 **tier aggregate allowlist** admits only:

- `planet_defense_posts_added_total`
- `starbase_defense_posts_added_total`
- `starbase_fighters_added_total`
- `ship_fighters_added_total`
- `ship_torps_loaded_{torpedo_id}` (per type, with per-type caps)
- `fighters_starbase_to_ship` / `fighters_ship_to_starbase` (via `fighter_transfers_per_direction`)

**Not** deferred: `evil_empire_free_starbase_fighters` (race-specific, high-probability informational action when EE resources allow). Upper bound is one host turn of free production: `evil_empire_free_starbase_fighters_per_host_turn(settings) × starbases_owned`, intersected with residual-score and configured fighter caps.

#### 8.5.3 v1 ladder (sketch A)

Tunable constants in YAML; high-prior aggregates run before noisy full-catalog ship polish:

| Step | Ship-build scope | Aggregate allowlist (cumulative caps) | `alpha` | Early-stop? | Effort envelope |
|------|------------------|---------------------------------------|---------|-------------|-----------------|
| 0 `early_game_bands` | Hulls tech 1--6, engines all, beams/launchers tech 1--5 | none | 50 | no | max 0.339 |
| 1 `widen_launchers` | Widen launchers to tech 1--8 | none | 50 | no | max 0.847 |
| 2 `collision_hull_widen` | Same as step 1 + runtime twin high-tech hulls (#226) | none | 50 | no | max 0.466 |
| 3 `widen_hulls` | Widen hulls (`filters.hulls.all`) | none | 50 | no | max 0.576 |
| 4 `admit_ship_torpedoes` | Full components + partial slots | belief `ship_torps_per_type` ≤40 | 30 | no | min 0.351 / max 1.000 |
| 5 `modest_planet_defense` | Same | + planet defense ≤16 | 50 | no | min 0.080 / max 0.466 |
| 6 `full_components` | Full catalog polish (retain prior aggregates) | torps + PD | 50 | yes | max 0.466 |
| … | Heavier SB defense / torp escape / full catalog | cumulative widen | … | yes | … |

**Per-tier effort envelopes (reserved soft global):** each stream row keeps one soft-global **inference search effort** allowance that **steers** target slices. Its **search effort level** sets that allowance and a scale for every tier's `minEffort` and `maxEffort`:

| Level | `rowAllowance` | `tierEffortScale` |
|-------|----------------|-------------------|
| `fast` | 1.0 | 1 |
| `balanced` (default) | 2.0 | 1 |
| `thorough` | 16.4 | 4 |

The values live in `tier_policy.yaml` under `searchEffortLevels`. The loader requires exactly these levels, positive values that never fall from one level to the next, and an allowance that covers the scaled `minEffort` total. A row's ladder takes its limits from the session's level when it is built, and keeps them through a hand-over and into later accelerated segments. A rebuilt ladder takes the session's level again. Step diagnostics record the scaled limits.

The envelopes in the table above are the unscaled ones. `maxEffort` is that tier's p90 deterministic time on game 683364 turn 27, in ladders limited to 20 wall seconds with 8 solver workers and skipped finishes excluded. `collision_hull_widen` and `full_components` measured zero there; both use 0.466, the p90 of `modest_planet_defense`. See [ADR 0032](adr/0032-inference-search-effort.md). With the scaled envelopes, step `i` receives

- `reserved = sum(minEffort_j for j > i)`
- `spendable = max(0, global_remaining_effort - reserved)`
- `steered = min(spendable, maxEffort_i)` (omit `maxEffort` ⇒ uncapped within spendable)
- `allowance = max(minEffort_i, steered)`

`minEffort` is an **absolute floor**: a tier always gets at least its min even when soft-global remainder / spendable is insufficient (intentional overshoot). Soft global and later-step reservations steer how much *above* min early steps take; exhausting a tier's allowance stops **that step** and continues the ladder. Soft-global exhaustion alone does not abort an in-flight funded tier, complete the row, or deny later steps with `minEffort > 0` -- those still receive their absolute floor. Steps with `minEffort == 0` and zero spendable skip.

Effort is OR-Tools `max_deterministic_time` with `num_workers` 1. The solve clip sets the thread count, so `MILITARY_SCORE_INFERENCE_NUM_SEARCH_WORKERS` applies only to wall-clock solves. Effort is spent only while `Solve()` runs. Queue wait, exclusive drain, and catalog build do not spend it. Wall clock is only the **inference search hang fuse** (900s per row). A fuse hit fails the step closed and does not persist a partial scores or fleet result. Effort exhaustion still records `time_limited`. Batch and corpus solves keep per-case wall limits unless the corpus runs at a **search effort level**.

**Torpedo-free pass (inside a step, not a tier):** most of the cost of a step that admits torpedoes is finding and proving its best objective `Z*`. Each free catalog solve that can load a torpedo therefore runs in three parts:

1. Maximize the torpedo-free problem: the same problem with `upper_bound` 0 on every `ship_torps_loaded_*` action (`solver.torpedo_free_problem`). Fittings that cannot reach the military window without torpedoes are pruned, so this model is small. Its best objective is `Z0`. If it is infeasible there is no bound.
2. Maximize a clone of the full model with `objective >= Z0`.
3. Enumerate the near-best band `[Z*-T, Z*]` on the full model, which never carries the bound.

The pass is **lossless for a search that completes**: it holds the same objectives as a search without the pass, and the same solutions unless more than K tie at the cut-off.

- Every torpedo-free solution solves the full problem at the same objective, so `Z0 <= Z*`. The torpedo actions stay in the model at 0 because an unused type still pays its none-bin penalty; without that cost `Z0` could exceed `Z*`. Both models use the same step catalog, ranking scale, pins and held no-goods.
- The bound applies to one maximize. It does not reach the band or a later step.
- **Stratified hold** (item 16 below) needs no exemption: the band is unchanged, so the hold sees the same candidates of both families.

**At the effort limit** a step can hold a different set, and occasionally a worse best solution, than it would without the pass, because the pass spends the step's own allowance. If the allowance ends before the full maximize finds a hit, the pass's solution is the step's one hit and the step is `time_limited`. A cancel or hang fuse in either maximize discards it. A full maximize that is proven infeasible above `Z0` breaks the contract and fails the step (`InferenceSearchInvariantError`).

**A row stops running the pass once one runs out.** A pass that reaches its effort limit before it finds or rules out a solution leaves the full maximize no allowance, and the row's later passes nearly always end the same way. From then on the row's ladder skips the pass (`PolicyLadderState.torpedo_free_pass_ran_out`), and each later step spends its allowance on the full search. A pass that proves the torpedo-free problem infeasible does not count, even at the limit. On a wall-clock budget the rule never applies, because a pass that runs out there leaves the row no time for later steps. The flag belongs to one ladder: a rebuilt ladder and the next accelerated segment start with the pass again.

Only `BAND_ENUMERATION` solves run the pass; seed passes and the successive comparison walk do not. Diagnostics record `restrictedObjective` (`Z0`, when found), `restrictedEffort`, and `restrictedRanOut` on a pass that ran out of effort with nothing. The search itself (`near_best_structural_search.py`) takes any `restricted` model that meets this contract and does not know about torpedoes.

#### 8.5.3a Homogeneous per-axis degrade → aggregate probe

Cheap **exploitation** when held ship-only exacts already have the right hulls: rewrite \(C \rightarrow C' + A\) without a full-catalog CP-SAT retread. Exploration of new hulls stays on the ladder.

| Item | Rule |
|------|------|
| Hook | Start of any policy step with ``runDegradeAggregateProbe: true`` (after catalog build, before seed / free search). Production YAML sets this on ``admit_ship_torpedoes`` only. |
| Candidates | Ship-builds-only held exacts; aggregate \(A\) from the step catalog (v1: belief-eligible `ship_torps_loaded_*`) |
| Decision unit | **(ship, axis)** for axes with \(k > 0\) fitted type \(c\) (engine / beam / launcher) |
| Rewrite | Keep \(c \times k\), or replace with exactly one \(c'\) where \(\mathrm{tech}(c') \le \mathrm{tech}(c)\) and \(c' \neq c\), still \(c' \times k\) |
| Gap | \(\mathrm{score}(A) \cdot n = \sum_{\text{changed axes}} k(\mathrm{score}(c)-\mathrm{score}(c'))\), \(n \ge 1\), at least one axis degraded |
| Mixed fittings | Impossible by construction (one type per axis per ship) |
| Merge | Probe hits admit via the same `merge_exact_solutions` / on-admitted path as solver solutions |
| Catalog gate | Rewritten fittings must resolve to existing catalog `combo_*` ids; admissions must pass hard equalities. Synthetic `degrade_probe:` ids are never emitted. |

Module: `degrade_aggregate_probe.py`. Out of scope for v1: planet-defense degrade probe, multi-aggregate joint solves, inventing new hulls.

#### 8.5.4 Per-player solve loop

Replace `_solve_with_tier_retry` hardcoded 0--4 with policy-driven loop:

1. Walk policy steps until a step adds **no new distinct exact solution signatures** to the merged top-K, the stream is cancelled (#71 SPA), or the **batch** per-case time budget is exhausted (corpus / batch JSON path only).
2. Build catalog: policy constraints intersect turn catalog intersect player actives; apply **tier aggregate allowlist** and caps.
3. **Exact solve first** (military, warship, freighter equalities -- section constraints module).
4. If INFEASIBLE and `alpha > 0`, **band retry** on military score only: `explained_2x >= observed_2x - alpha`; warship and freighter stay exact. **In-regime ship-first prefix does not take this branch** (item 15 / design §3.10).
5. **Exact solutions** from any step merge into **inference merged top-K** immediately (user-facing). **Do not** carry exact solutions forward as seeds -- no remainder to refine. Merge rules:
   - **Accumulate across the full ladder.** Catalog widen at a step (new ship-build combo ids and/or newly admitted aggregate action ids) does **not** discard previously merged exact solutions. Later tiers are strict supersets on every dimension they control; an explanation exact at step *N* remains valid for the observation when re-checked against the final catalog reached.
   - **Dedup:** identity is **inference explanation signature** (sorted multiset of aggregate action ids with counts plus ship-build combo ids with counts). Re-discovery at a later step is suppressed; first discovery wins. The same rule applies to batch merge and to stream emission in #71.
   - **K-best retention:** default top-K is 20. When *K* distinct signatures are held, the ladder **continues** climbing tiers (do not stop solely because the buffer is full). A new signature is admitted only if its **inference solution rank weight** exceeds the current worst held row, which is then evicted. **In-regime ship-first lists** use **ship-first stratified hold** instead (item 16 / design §3.11).
   - **Batch terminal status:** `exact` when **any** held row satisfies hard equalities (military, warship, freighter) against the **final** catalog at ladder end. Do not emit `exact` when rank-1 alone fails hard equalities but another held row would pass.
6. **Band near-solutions** (up to `maxSeeds` distinct per step) seed the **next** step only:
   - **Fix** ship-build combo counts from the seed.
   - Admit newly unlocked aggregate actions to close residual military score.
   - If infeasible, **widen** to a neighborhood around fixed counts.
   - If still infeasible, **free search** on the step catalog.
7. Band-feasible results are **internal**; they do not appear in the UI unless the full ladder produces zero exact solutions (see section 8.5.5).
8. **Ship-only exact early-stop (#226):** after a step completes, if that step's `allowShipOnlyExactEarlyStop` is `true` **and** the best held solution is a ship-builds-only exact whose objective meets `solverThresholds.shipOnlyExactEarlyStopMinPlausibility`, stop climbing. Steps with the flag `false` never early-stop on this rule (even when a plausible Valiant-only exact is already held).
9. **No-new-signatures early-stop (#236):** after a step completes with held exact(s), if the step added neither new ship-build combo ids nor new aggregate action ids **and** admitted no new exact signatures, stop climbing **only when** the best held solution's objective meets `solverThresholds.noNewExactSignaturesEarlyStopMinPlausibility`. Below that floor the ladder continues so later aggregate-widening tiers can still run (e.g. empty-belief `admit_ship_torpedoes` must not cut off planet/SB defense). Production YAML uses the same numeric floor as ship-only exact early-stop (`-300`).
10. **Inference expensive-tier abort (shipped #368; entry-gate overlay shipped #411; leftover-0 skip / prefix shipped #413):** after cheap steps through `full_components`, if there is no hard-equality exact and the **hopeless classifier** fires, do not enter `admit_starbase_defense_posts` / `torp_escape_tier` / `full_catalog_exact`. Shipped classifier and N-window: design §3.5 and [Mine-score residual likelihood and expensive-tier abort](https://github.com/SteveDraper/Planets-Console/issues/357). **#411:** fold the 1000-unit size gate; abort follows **mine-contaminated regime** entry (any owner field `units > 0` in the window, decrease-shaped leftover beyond the moderate floor with mine-plausible counts, or sticky) and still refuses the expensive tail. Moderate 1-11 with no (i)/(iii) still aborts without sticky. YAML `largeMinefieldObservationMinUnits` dropped. **#413:** leftover-0 skip and ship-first prefix. Distinct from items 8-9 and from [#244](https://github.com/SteveDraper/Planets-Console/issues/244) per-step entry gates.
11. **Unknown military ship placeholder (shipped, #369):** after a no-list outcome (empty-list residual / moderate / `no_exact_solution`), emit post-unsat placeholders (not catalog combos, not `solutions[]`). Not emitted when the row holds **ship-first near-solution**s. Contract: design §3.6 and [Unknown military ship placeholder contract](https://github.com/SteveDraper/Planets-Console/issues/358).
12. **Ship departure and trade (shipped, #370; mixed gift+build #387):** admit departure / trade / **acquired ship** families and lattice-gated **idle-dock PP equality** from the first ship-bearing cheap step (superset thereafter). Pairing also uses idle-dock PP vs the columns (and dock-cap `rise > starbases`) so mixed build+transfer is not cancelled in the raw count columns. One transfer class rule (donor's departing classes ∩ receiver's arrival classes, from both rows' **row lattice**s) gates raw and PP-gap matches alike, after a trade pass over every row. Several `excess_out` peers are alternative donors for the same **forced arrivals** -- a solution takes at most the forced arrivals from all donors together, so it can combine donors when more than one ship arrived, but it need not use every peer. Gift matches add no actions: they are the row's `departureReceivers`, and each class that did not rise on a row without a trade offers one `ship_departure:<class>:<military>` action per prior-fleet group, capped at the group's size. Emitted `militaryScoreArithmetic` tightens interval-action envelopes to leftover after the other elements of that solution; the catalog envelope stays the search domain. Contract: design §3.7. Prevents ship-only empty-exact on loss+replace. Post-limit PP is [#364](https://github.com/SteveDraper/Planets-Console/issues/364). Unpaired incoming stays `no_exact_solution`. Leftover odd PP after idle-dock (kill/recycle) is a follow-on.
13. **Product status persist (shipped, #366) and stream/SPA chrome (shipped, #367; ship-first residual persist shipped #413; chrome shipped #415; `uncharacterized_roster` persist shipped #489; roster chrome shipped #491):** first-class residual / skip / roster statuses on the persist write gate; skip rows fallback-complete; sticky prior from T-1 `mine_score_residual` including when that row holds **ship-first near-solution**s. Empty-list `complete` carries leftover + `placeholders[]`. **Mine-score residual** with a non-empty ship-first list persists ranked `solutions[]` + rank-1 leftover and `placeholders []`; those lists ride on `complete` only (no in-flight `solution` events). Roster terminals persist tagged leftover + lattice signatures and do not start sticky. Exact-set persist names `departurePins`. BFF `displayStatus` stays `mine_score_residual` for that status; `uncharacterized_roster` maps to itself. SPA: exact green N; residual with N>0 blue N (leftover in tooltip/aria); empty-list mine / moderate keep markers + leftover. Roster: distinct non-exact marker, bound leftover as `≥N`, lattice signatures in the existing modal without plausibility. Non-empty `placeholders[]` shipped by #369. Contract: design §3.8, [Inference product-status persist and stream contract](https://github.com/SteveDraper/Planets-Console/issues/360), and [Residual rows with ranked near-solutions: persist, stream, and SPA](https://github.com/SteveDraper/Planets-Console/issues/402).
14. **Worthwhile remainder bound (loader shipped #412; CP-SAT shipped #413):** in-regime ship-first overshoot is a hard cap, not score band. Exact-turn p90 of positive-stock units and field count, equal-split decay to leftover 2x, **remainder-bound turn mixture** (`n_total/(n_total+20)`, same-race isotonic leftover vs T, hold last knot), **observed-stock floor** from current-turn visible owner fields (exact per-field decay). Solve-time `cap_2x = floor(bound)` from `assets/analytics/scores/mine_stock_{category}.yaml`; diagnostics record the bound; the overshoot overlay uses that cap. Contract: design §3.9.
15. **Ship-first overshoot constraint (shipped #413):** runtime overlay on each prefix step through the step flagged `endsShipFirstPrefix` (currently `admit_ship_torpedoes`), replacing band retry. Military window `observed + slack < explained <= observed + cap_2x`; warship/freighter stay equalities. Not `alpha`, not widened partition slack. Current-turn owner fields with `units > 0` skip leftover-0 exact. Otherwise exact-preempt, then overshoot-if-unsat. No in-regime under-explain retry; overshoots are not seeds. Same maximize-weight + near-best as exact; leftover is post-sort only. In-regime K-eviction: item 16. Contract: design §3.10.
16. **Ship-first family tag and stratified hold (shipped #414; chrome shipped #415):** belief torps stay in the prefix catalog (YAML 40 / diversity 2). No extra hard torp-military fraction of the **worthwhile remainder bound**. Core structural tag on each in-regime solution: non-torp military (exclude `ship_torps_loaded_*`) `> observed + slack` → `mine_overshoot`, else `ammo_top_up` when torps lift into the window. Wire `shipFirstFamily`. Stratified hold when both families have hits: floor 3 each (or all hits if fewer); rest of K by weight then leftover. One family may fill all K. SPA chips / mixed tooltip / modal subtitle shipped #415. Contract: design §3.11.
17. **Pinned vs uncharacterized departure (design #483; pin determination shipped #486; SAT admission shipped #487; emit shipped #488; persist/stream/export shipped #489; fleet retire shipped #490; chrome shipped #491):** `RowLattice` in `public_scoreboard_pairing.py` owns the **row lattice** count facts (visible and **hidden departure**s, forced and possible arrivals with their class bounds, the two unknown-class refusals); `count_lattice.py` owns **departure pin**. `military_sat_admission.py` refuses `tier_solve` military catalog when a class is count-short (freighters included), a warship pin fails, or a departure or arrival has unknown class. Case-2 product is `uncharacterized_roster` with **placeholder departure**s, tagged **unknown-loss leftover**, and **lattice signature**s (`uncharacterized_roster.py`; not `solutions[]`). Durable persist writes that status through the ADR 0002 gate; exact-set persist names `departurePins` (spec-only omits ids). Unique-fill persist is not a pin and does not open extra-warship capacity. Fleet@T retires named exact-set records to `lost` / `traded` and does not ingest placeholder departures as inferred acquisitions. Chrome: distinct cell marker, bound leftover as a lower bound, lattice signatures in the modal without plausibility. Combat/explosion extras: #485. Contract: design §3.12.

Record in diagnostics: policy step `id`, index, `tiersAttempted`, resolved constraint snapshot, `alpha`, `comboCount`, seed count, band residual when used, and (for `collision_hull_widen`) twin overlay diagnostics.

#### 8.5.5 User-facing outcomes

| Outcome | UI |
|---------|-----|
| At least one **exact** solution from any policy step | **Inference solution count indicator** with **N** = held top-K size; merged top-K across steps |
| Full ladder, zero exact | Red cross / `no_exact_solution`; diagnostics include best band residual from internal retries |
| **Inference moderate residual** / empty-list **mine-score residual** / `no_exact_solution` (stream/SPA chrome shipped, #367; abort classifier shipped, #368; placeholders shipped #369) | Distinct statuses; leftover + `placeholders[]` on persist / `complete`; not an inexact action list. Design §3.6 / §3.8. Cheap-unsat rows take **inference expensive-tier abort** when the hopeless classifier fires. |
| **Mine-score residual** with **ship-first near-solution**s (#402 persist shipped #413 / overshoot encoding #401 / family tag shipped #414 / chrome shipped #415) | Status stays `mine_score_residual`; ranked `solutions[]` + `shipFirstFamily` + rank-1 leftover; `placeholders []`. Blue count badge (N first; mix in tooltip). List on `complete` only. Moderate residual does not get this list. Overshoot sits in the **ship-first overshoot constraint** window (design §3.10) inside the **worthwhile remainder bound** (design §3.9 / #399). Families and stratified hold: design §3.11. Design §3.8. |
| **Uncharacterized roster** (design #483; chrome shipped #491) | Status `uncharacterized_roster`; `solutions[]` empty; **placeholder departure** + **lattice signature**s + tagged **unknown-loss leftover**. Distinct non-exact cell; bound leftover as `≥N`. Not `exact`. Design §3.12. |
| Stream cancelled (#71 implicit cancel; not a turn or perspective change) | `status: stopped` when applicable; count badge when **N > 0** on the terminal wire event (not preserved server-side across reconnect) |
| Band near-solution | Never shown directly; seeds next step only |

While search is in flight (#71), show a dashed-border **0** badge until the first exact is held, then **N** rises from 1 toward K as new signatures are admitted and plateaus at K when the buffer is full (eviction swaps membership without changing **N**). Red cross only after natural terminal `complete` / batch response with zero held exact. Halt is not failure.

Do not emit `exact-with-deferred-risk` for band-feasible multisets in #77; that status remains for future deferred-effect modeling (#49).

#### 8.5.6 Runtime catalog widens (step-local; #78 cancelled)

**#78** proposed a global **inference tier policy overlay** merged at `resolve_tier_policies` time. That mechanism was removed unused: no production caller, and fleet torp needs are covered by **inference fleet probability overlay** (section 8.8). Catalog widening that depends on prior-step solutions uses step-local fields instead -- notably `includeComponentIds` on steps with `hullCollisionTwinWiden: true` for **hull collision twin** admission (#226; section 8.5.7).

**Distinct from #87 / #156 / #227:** fleet-informed **ranking** and torp **aggregate admission** use **inference fleet probability overlay** (section 8.8). Early **tech-band admission** raises from prior-fleet max tech use step-local `raiseMaxTechFromPriorFleet` (section 8.5.8), not a global resolve-time overlay.

#### 8.5.7 Hull collision twin assets and conditional widen (#226)

Single-warship **score collisions** between early-tier hulls and higher-tech twins can cause ship-only exact early-stop to miss the true build (e.g. Birds Valiant Wind vs Resolute at military change 2749). Checked-in twin tables encode those collisions as `(lowHullId, highHullId, militaryChange)` triples so a later ladder step can admit only the colliding high-tech hulls for the observed score -- not a flat high-tech allowlist. Assets persist triples and provenance only; distinct `(low, high)` pairs are derived at load for diagnostics and are not written to YAML.

| Item | Location |
|------|----------|
| Assets | `assets/analytics/scores/hull_collision_twins_{standard,epic,campaign}.yaml` |
| Loader / schema | `hull_collision_twins_asset.py` |
| Regenerator | `scripts/early_stop_hull_collisions.py --write-asset` |
| Ladder step | `collision_hull_widen` in `tier_policy.yaml` (`hullCollisionTwinWiden: true`, after `widen_launchers`) |
| Runtime plan | `collision_hull_widen.py` |

**Ordering:** `collision_hull_widen` sits **after `widen_launchers`** (launchers tech 1--8) so twin combos that need launcher tech above the early band (e.g. Gamma Bomb tubes on Resolute) are expressible. Non-hull axes match `widen_launchers`; hulls stay tech 1--6 plus a **runtime** `includeComponentIds` union of admitted twin high-tech hulls. Twin load / plan / skip is driven by `hullCollisionTwinWiden`, not by matching step `id`.

**Step behavior:**

1. Collect hull ids from exact solutions already in merged top-K.
2. Look up twin high-tech partners for those lows at `military_change = military_delta_2x // 2`, intersected with buildable hulls.
3. If the admitted set is empty, **skip** the step (no catalog growth; no `no_new_exact_signatures` stop from the skip itself).
4. Otherwise solve with prior hull eligibility ∪ admitted ids.
5. `allowShipOnlyExactEarlyStop: false` on this step (and all steps before high-prior aggregates); `true` from `full_components` onward.
6. `hullCollisionTwinWiden: true` on this step only.

Regenerate when prior weights or component catalogs change:

```bash
uv run python scripts/early_stop_hull_collisions.py --game-type epic --game-id 628580 --write-asset
uv run python scripts/early_stop_hull_collisions.py --game-type standard --game-id 628580 --write-asset
uv run python scripts/early_stop_hull_collisions.py --game-type campaign --game-id 628580 --write-asset
```

The human-readable census report remains the default stdout; `--write-asset` also writes the machine-readable twin table (full-race census only -- omit `--race`). Missing category assets fall back to standard (same spirit as prior weights).

#### 8.5.8 Raise early tech gates from prior-turn fleet (#227)

Companion to hull collision twin widen (#226). Twins cover **score collisions without fleet proof**; this mechanism covers **tech already evidenced on the prior-turn fleet**.

When a step axis sets `raiseMaxTechFromPriorFleet: true` and prior-fleet input status is `applied`, replace that axis's `techLevels` with `1 .. max(configured_constant, observed_max)` where `configured_constant = max(techLevels)` and `observed_max` is the max catalog `techlevel` over component ids on that axis from the player's prior-turn fleet records (same `has_final_ledger` provenance as section 8.8 torp overlay; empty/pending/unavailable leaves the YAML constant unchanged).

**Skip:** when prior-fleet input is **applied** and every flagged axis on the step saturates (`effective_max >= max techlevel in the turn catalog` for that axis) and the step does **not** open hulls via `filters.hulls.all`, omit the step (no solve; advance; do not treat as `no_new_exact_signatures`). Pending/unavailable fleet never skips via this rule (YAML constants unchanged; step still solves). Steps such as `widen_hulls` still run so hull `all` widening is not dropped.

**Production YAML:** flag enabled on hulls/beams/launchers for `early_game_bands`, `widen_launchers`, and `collision_hull_widen`, and on beams/launchers for `widen_hulls` (monotonicity when earlier steps raised those axes). Distinct from #156 tech-gap **penalties** (ranking only).

Diagnostics under `priorFleetTechRaise`: per-axis configured/observed/effective/catalog max, `saturated`, and `skippedDueToPriorFleetTechSaturation`.

### 8.6 Score-equivalent combos (solver-side merge)

Multiple combos may share the same `(score_delta_2x, warship_delta, freighter_delta)` but differ in labels or probability weights (different hull names with identical construction cost, or different components that collide after scaling).

For **feasibility**, the solver may merge such combos into one integer variable carrying multiple `labels`.

For **top-K enumeration**, equal score does **not** imply equal probability. Distinct labels with the same score should still produce **distinct ranked solutions** when their probability weights differ. Implementation options:

- keep separate objective terms until after solve, or
- expand merged variables back into label-specific solution rows during extraction.

Do not treat score-equivalent combos as interchangeable in the UI ranking solely because the military score constraint cannot distinguish them.

A held solution seeds a no-good on the merged assignment so later tiers search for a new structure. That cut stays on the score class. Before the tier solves, if the widened catalog adds fittings to a class that is already held, expand that held assignment against the current member list and admit any new label whose current-catalog objective enters the top K. The label chosen when the class was first found can then sit beside a higher-weight fitting that the earlier hull or component band could not express.

### 8.7 Inference tier policy overlay (#78) -- cancelled

**#78** global resolve-time `TierPolicyOverlay` merge was cancelled and removed. Use step-local widens (`includeComponentIds` for collision twins; section 8.5.7) and fleet torp overlay (section 8.8) instead. See `CONTEXT.md` **Inference tier policy asset**.

### 8.8 Inference fleet overlay (#87, #156)

Per-player, per-solve overlay on top of **inference build prior** (#86) weights and torp catalog admission. Glossary: `CONTEXT.md` (**Inference fleet launcher belief set**, **Inference aggregate admission**, **Inference torp escape tier**, **Inference torp misalignment penalty**, **Inference component tech-gap prior**, **Inference fleet inference tuning**, **Inference fleet torp input status**). Production input: prior-turn fleet `$.composition` export ([#133](https://github.com/SteveDraper/Planets-Console/issues/133), [design-fleet-analytic.md](design-fleet-analytic.md)); resolved via `resolve_prior_turn_fleet_torp_overlay` and wired into scores inference (batch, export ensure, and table stream).

**Tuning** (`tier_policy.yaml`):

```yaml
fleetInferenceTuning:
  torpMisalignmentLogPenalty: <int>              # #87
  optionSetMassThreshold: 0.25                   # soft option sets for belief-set admission + max-tech
  # componentTechGapLogPenaltyPerLevel: <int>   # #156 -- out of scope until enabled
```

#### 8.8.1 Belief set

**Inference fleet launcher belief set** = torp ids fitted on ships the player is believed to own at prior turn:

- **Fleet observed ship** rows with known launchers (always)
- **Fleet inferred acquisition** rows from prior-turn scores (required)
- Ambiguous rows: soft **fleet build option set**s whose per-row softmax probability meets **`optionSetMassThreshold`** (default 0.25; same floor as max-tech)

Empty when no active row has a known launcher or a mass-eligible soft tube fit. **Absent overlay behaves like empty belief set** (turn 1 included) -- not legacy admit-all torps on early tiers.

**Accelerated window evidence:** no fleet ledger covers the ships built in the accelerated window when the first reliable row's `reported_host_turn` segment solves. `prior_fleet_for_segment` (`accelerated_window_fleet.py`) builds one in-memory ship record per window warship from the window segment's solutions, with the slot rule the fleet ledger uses (`option_sets_by_slot`), and resolves them like a ledger: same threshold, belief mass and max tech. The result replaces the overlay and max tech of the row's prior-turn fleet for that segment, including when an earlier row backfills from the split. The prior-turn ship records are unchanged, so window ships are not departure candidates. A window with no warship option sets, or a disabled overlay, changes nothing.

**Inference fleet launcher belief mass** (#253) scales ranking separately from admission membership:

- **Hard**: known positive `fields.launchers` → mass 1 for that torp id from the row
- **Soft** (ambiguous rows): softmax over all option sets on the row (including beam-only), log-score = `solution_rank_weight / INFERENCE_PROBABILITY_WEIGHT_SCALE`; soft mass for torp `t` = sum of probabilities of sets with `torp_id == t` (not gated by the admission threshold)
- Player mass = **max** over active rows
- Effective misalignment = `round(P * (1 - mass))` with `P = torpMisalignmentLogPenalty`

The same prior-turn fleet resolution also exposes **per-axis max tech** (`max_tech_by_axis`: `hulls` / `engines` / `beams` / `launchers`) for early tech-gate **admission** (#227; section 8.5.8). Contributing component ids are known fitted components plus option sets whose per-row softmax probability meets **`optionSetMassThreshold`** (default 0.25). That path reuses final-ledger provenance; it does not read `$.composition.maxTechLevel` from the export tree. #156 tech-gap penalties (when implemented) remain ranking-only and are separate from admission.

#### 8.8.2 Torp aggregate (#87)

Two coordinated mechanisms address combinatorial `ship_torps_loaded_{id}` noise:

| Mechanism | Effect |
|-----------|--------|
| **Inference aggregate admission** | On early torp-admitting tiers (`admit_ship_torpedoes` through `admit_starbase_defense_posts`): materialize torp-load actions for belief-set ids only, or **none** when belief set empty |
| **Inference torp escape tier** | New penultimate ladder step (`alpha > 0`): first admit all `eligible_torp_ids` |
| **Inference torp misalignment penalty** | Log down-weight on active torp bins scaled by belief mass (`round(P * (1 - mass))`); full `P` when mass is 0 (including empty-belief escape tier) |

`full_catalog_exact` remains the final exact pass. Prior merge is log-additive on #86 weights.

#### 8.8.3 Ship-build tech gap (#156)

Follow-on to #87. Per-axis fleet ceiling = max catalog `techlevel` over mass-threshold-filtered component ids on that axis (same rule as #227). Sum `componentTechGapLogPenaltyPerLevel * max(0, component_tech - ceiling)` on each ship build combo. No positive fleet histogram boosts beyond #86. Ranking penalty itself may ship later; ceiling gating (#253) does not require enabling the YAML knob.

#### 8.8.4 Integration

- Optional fleet overlay input on `build_action_catalog` / `build_inference_problem` (fleet torp path; section 8.8 -- not a global tier-policy overlay)
- Diagnostics: belief-set summary, per-torp belief mass, effective misalignment penalties, escape tier used, tuning constants loaded; `fleetTorpOverlay` on complete payloads when catalog diagnostics are emitted

#### 8.8.5 Production wiring, stream warm, and input-status UX (#133, #158)

**Resolver:** `resolve_prior_turn_fleet_torp_overlay` loads `fleet@(host_turn - 1)` from the persisted snapshot only by default (inference table stream, scores wire builds); no blocking export ensure runs on those paths. The single-row inference endpoint passes `ensure=True` and blocks on the prior fleet export ensure. Scores export ensure materializes fleet@(N−1) through its ensure dependencies on the DAG.

**Background warm:** on table-stream connect, `schedule_background_prior_turn_fleet_warm` submits a `background`-band `fleet@(host_turn - 1)` per player whose prior ledger is not final, with `force_fresh` so a stale finished node there reruns ([design-compute-orchestrator.md](design-compute-orchestrator.md), scores prior-turn fleet overlay). It does not block the stream; see [design-fleet-analytic.md](design-fleet-analytic.md) section 5.1 for concurrent gap-fill behavior.

**Invalidation reschedule:** when a player's ensure-final `fleet@(N - 1)` ledger is persisted, the save drops that player's scores inference row at host turn *N*, and their open table-stream row is then rescheduled (`force_schedule`) so overlay input can move from provisional to authoritative without a full stream reconnect. Coupling is per-player, via `plan_dependent_row_drop` for the drop and `on_ledger_persisted` for the reschedule, not roster-level snapshot persist. A final `fleet@(N - 1)` write that supersedes the stored final ledger (a new ledger, or a new evidence generation or materialization version) drops the row and bumps that turn's generation inside the same fleet generation-lock hold as the file write, the drop before the write. A failed drop fails the save. That generation is the fleet term of scores@*N*'s epoch, and the scores persist guard holds the same lock from its epoch compare through its row write, so a scores@*N* write the guard already admitted lands before that hold and is dropped in it, and a scores@*N* write claimed before the ledger write is refused. Only a superseding write drops the row and notifies; a final rewrite at the same generation and version does neither.

**Wire diagnostics (`complete` events):**

| Field | Values | Meaning |
|-------|--------|---------|
| `diagnostics.fleetTorpInputStatus` | `not_applicable` \| `pending` \| `applied` \| `unavailable` | Whether prior-turn fleet overlay input was authoritative when the row ended. On every row that ran its search, finished or halted; absent on a skipped row |
| `diagnostics.fleetTorpOverlay.beliefSetTorpIds` | `number[]` | Torp ids in the belief set used for admission: from the prior-turn fleet when the status is `applied`, or from accelerated window evidence, which leaves the status unchanged |
| `diagnostics.fleetTorpOverlay.launcherBeliefMassByTorpId` | `{ "<torpId>": number }` | Per-torp **inference fleet launcher belief mass** used for ranking |
| `diagnostics.fleetTorpOverlay.effectiveTorpMisalignmentLogPenaltyByTorpId` | `{ "<torpId>": number }` | Effective misalignment penalties applied |

The status is that of the row's own prior fleet. An accelerated backfill row therefore reports `fleet@(its turn - 1)`, whichever turn its segments solve on. The stored row takes its status from the `complete` event.

| Status | When |
|--------|------|
| `not_applicable` | No prior-turn fleet ledger in the chain: turn 1, or the first reliable accelerated turn `N`. Accelerated window evidence does not change it |
| `pending` | Prior-turn RST exists but `fleet@(host_turn - 1)` snapshot not yet available at schedule time |
| `applied` | Overlay read from persisted prior-turn fleet snapshot |
| `unavailable` | Fleet export services not available for this scope |

**SPA UX (#158):** when any row reports `pending`, show a scope banner and a non-blocking ship icon on the build-inference badge; surface status in the inference detail modal and Diagnostics scores tab; `aria-live` announces transitions (e.g. `pending` → `applied`). **Acceptable:** if another caller (fleet table, export ensure) finishes gap-fill before the first `complete` with `pending`, rows may go straight to `applied` and the banner never appears.

---

## 9. Bounds and performance

The solver should receive a bounded catalog. Ship builds use **tiered combo generation** (section 8.5) rather than materializing the full cross product on the first attempt.

Use these bounds before building the CP-SAT model:

- **Residual score bound:** `abs(action.score_delta_2x) * count` cannot exceed a conservative residual cap unless the action is explicitly allowed to offset another signed action.
- **Build slot bound:** total ship builds cannot exceed starbases owned in the initial no-loss model.
- **Count-delta bound:** warship and freighter build actions are bounded by observed count deltas plus prior-fleet departure capacity, minus reserved incoming **acquired ship** counts (§3.7). Replacement combo slots (**extra warship/freighter capacity**) come from **known spec** decrease candidates only. Unique-fill persist and envelope-only fans are not a **departure pin** and do not open the eligibility catalog. A failed pin on a military-moving class, or a **row lattice** departure or arrival of unknown class, refuses military SAT entirely (#487), and so does a class with fewer unalibied prior ships than must have departed; an unpinned true-freighter drop with enough prior ships still SAT. Do not replay 683364 combo counts as assertions.
- **Capacity bound:** ship fighters and torpedoes should be capped by plausible loadout capacity where known.
- **Noisy-action cap:** defense posts, starbase fighters, and generic ammo adjustments should have conservative caps and lower probability weights.
- **Policy step cap:** stop climbing the inference search tier ladder when a step adds no new exact signatures **and** the best held exact meets `noNewExactSignaturesEarlyStopMinPlausibility` (#236), the stream is cancelled (#71 SPA), or the **batch** per-case time budget is exhausted (section 8.5.4).
- **Top-K cap:** default to 20 per player; when combo cardinality exceeds **5000**, interim policy forces `max_solutions=1` on the batch path so enumeration finishes within the time budget (revisit after #71 streaming + global pause ship; may no longer be needed).
- **Time cap (batch / corpus only):** default **20 seconds** per case (`DEFAULT_INFERENCE_TIME_LIMIT_SECONDS` in `actions.py`) on the batch JSON path. **SPA NDJSON streams have no row time budget** -- global pause freezes rows; implicit cancel (disable build inference, explicit cancel/recompute) ends them, and a turn or perspective change only detaches them. Corpus orchestration may additionally cap whole probe runs (`--probe-time-limit-seconds`).

Expect **hundreds to low thousands** of variables per player at mid tiers; worst-case full catalogs may approach **~10k** combo variables before partial-count expansion. Staged solving (#77 YAML ladder), inference table streaming (#71), and the **inference row scheduler** (cross-row tier-1 interleaving) are the primary SPA mitigations. Column generation remains a later option if tier search is still too slow.

---

## 10. Implementation phases

These phases are intentionally small enough to hand to junior engineers. Each phase should be a reviewable PR unless the team explicitly batches adjacent phases.

### Phase 1A: Add the solver dependency

Goal: make OR-Tools available to Core API tests without changing product behavior.

Files:

- `packages/api/pyproject.toml`,
- `uv.lock`.

Steps:

1. Add `ortools` to the API package dependencies with `uv`.
2. Confirm the selected release satisfies the dependency cooldown rule.
3. Add a tiny import smoke test in `packages/api/tests/test_military_score_inference_solver.py`.
4. Do not create inference model code yet.

Done when:

- `PYTHONPATH=packages/api uv run python -m pytest packages/api/tests/test_military_score_inference_solver.py` passes,
- `make lint` passes.

### Phase 1B: Add Core contracts and score helpers

Goal: define the data shapes and deterministic score arithmetic before using CP-SAT.

Files:

- `packages/api/api/analytics/military_score_inference/models.py`,
- `packages/api/api/analytics/military_score_inference/scoring.py`,
- `packages/api/api/analytics/military_score_inference/__init__.py`,
- `packages/api/tests/test_military_score_inference_scoring.py`.

Steps:

1. Add dataclasses for observations, candidate actions, probability buckets, problems, solutions, and diagnostics.
2. Add scaled score helpers for fighters, torpedoes, starbase fighters, starbase defense posts, and planet defense posts.
3. Keep ship construction score as a helper that accepts already-known hull/component costs if full catalog data is not ready.
4. Add tests for exact scaled values, including half-point components multiplied by two.

Done when:

- score helper tests pass,
- dataclasses are frozen or otherwise safe to share between catalog and solver code,
- no OR-Tools model code exists outside the solver adapter planned for Phase 1C.

### Phase 1C: Add minimal CP-SAT exact solver

Goal: solve small synthetic inference problems exactly.

Files:

- `packages/api/api/analytics/military_score_inference/solver.py`,
- `packages/api/tests/test_military_score_inference_solver.py`.

Steps:

1. Convert each `CandidateAction` into a bounded integer variable.
2. Add hard equality constraints for scaled military score, warship count, freighter count, and priority points.
3. Add the build-slot upper-bound constraint.
4. Add support for signed action contribution vectors.
5. Return structured statuses instead of raising for infeasible models.

Tests:

- one exact positive-action solution,
- one solution using a negative action contribution,
- one infeasible problem,
- one invalid problem with bad action bounds.

Done when:

- solver tests pass with small synthetic catalogs,
- all solver-specific OR-Tools imports are isolated to `solver.py`.

### Phase 1D: Add ranked top-K solving

Goal: return the best few feasible solutions without enumerating the whole feasible space.

Files:

- `packages/api/api/analytics/military_score_inference/solver.py`,
- `packages/api/tests/test_military_score_inference_solver.py`.

Steps:

1. Add the integer objective for constant action weights.
2. Solve for the best feasible solution.
3. Add no-good cuts to exclude each returned action vector.
4. Re-solve until `max_solutions`, infeasibility, or time budget stops the loop.
5. Include objective value and non-zero action counts in each solution.

Tests:

- higher-weight solution sorts first,
- no-good cuts prevent duplicate solutions,
- top-K stops at the configured limit,
- time-limited or non-optimal status is surfaced in diagnostics.

Done when:

- top-K tests demonstrate descending objective order,
- the solver never enumerates all feasible solutions by default.

### Phase 1E: Add bucketed probability terms

Goal: support count-dependent probability for repeated low-value actions.

Files:

- `packages/api/api/analytics/military_score_inference/models.py`,
- `packages/api/api/analytics/military_score_inference/solver.py`,
- `packages/api/tests/test_military_score_inference_solver.py`.

Steps:

1. Add `ProbabilityBucket` support to `InferenceProblem`.
2. For each bucketed action, add ranking bin indicators (a leading `none` bin plus the positive magnitude bins) with `sum(indicators) == 1` so exactly one bin is always active.
3. Apply one rescaled bin penalty per active indicator in the objective.
4. Prefer bin-indicator penalties for defense posts, starbase fighters, loaded fighters, and loaded torpedoes.

Tests:

- 10 defense posts has a different marginal penalty from 100 defense posts,
- a bucketed action still satisfies the exact score constraint,
- exactly one bin indicator is active for every bucketed count (the `none` bin when count is zero).

Done when:

- count-dependent priors are covered by tests,
- constant-weight actions still work unchanged.

### Phase 1F: Add initial action catalog

Goal: generate a bounded catalog for the first useful scoreboard-inference cases.

Status: **delivered** with interim flat ship-build presets (section 8.2). Replace in Phase 1G.

Files:

- `packages/api/api/analytics/military_score_inference/actions.py`,
- `packages/api/tests/test_military_score_inference_actions.py`.

Steps:

1. Add aggregate variables for low-value repeated actions.
2. Add interim flat ship-build actions from a small preset catalog.
3. Bound ship-build actions by observed warship/freighter deltas and starbase count.
4. Bound noisy actions by residual score and configured caps.
5. Add negative fighter-transfer actions with explicit caps.

Done when:

- action catalog tests pass,
- generated catalog size is logged or exposed in diagnostics for performance checks.

### Phase 1G: Factored ship build combos and tiered search

Goal: replace flat ship-build presets with structured combos (section 8.1) and staged tier widening (section 8.5).

Files:

- `packages/api/api/analytics/military_score_inference/ship_build_combos.py` (new),
- `packages/api/api/analytics/military_score_inference/actions.py` (aggregate actions only),
- `packages/api/api/analytics/military_score_inference/models.py`,
- `packages/api/api/analytics/military_score_inference/solver.py`,
- `packages/api/api/analytics/military_score_inference/analytic.py`,
- `packages/api/tests/test_military_score_inference_ship_build_combos.py` (new),
- updates to existing inference tests.

Steps:

1. Add `ShipBuildCombo` generation with validity rules (independent beam/tube omission, same-type rule, `hull.engines` engine count in score).
2. Early tiers: combo counts limited to `{0, max slots}` per axis; later tier adds partial beam/launcher counts.
3. Implement tier policy with **jump** when `activeengines` / `activebeams` / `activetorps` are empty.
4. Extend `InferenceProblem` and CP-SAT model to sum aggregate actions and combo counts into shared constraints.
5. Extend no-good cuts and solution extraction for combo variables; emit structured build rows.
6. Optional solver-side merge of score-equivalent combos; preserve distinct top-K rows when probability weights differ (section 8.6).
7. Expose `ship_build_tier`, `tiers_attempted`, and combo counts in diagnostics.
8. Remove interim flat `build_{hull}_{preset}` actions once parity tests pass.

Tests:

- combo validity and construction score for minimal, beam-only, tube-only, and fully armed builds;
- multi-engine hulls multiply engine cost by `hull.engines`;
- tier widening finds a feasible solution when tier 0 is too narrow;
- empty `active*` lists jump tiers without false INFEASIBLE from single-default components;
- score-equivalent merge does not collapse distinct probability-ranked solutions.

Done when:

- real-turn cases that failed under Phase 1F (wrong engine/torp/beam type) become feasible at an documented tier,
- diagnostics report tier and combo cardinality,
- `make lint` and inference package tests pass.

### Phase 1I: YAML inference search tier policy (#77)

Goal: replace hardcoded ship-build tiers 0--4 and always-on aggregate slack with the unified policy ladder (section 8.5).

GitHub: **#77** (supersedes #52, #72, absorbs #54). **#78** (global overlay merge) cancelled; step-local widens via #226.

Files:

- `assets/analytics/scores/tier_policy.yaml` (new),
- `packages/api/api/analytics/military_score_inference/tier_policy.py` (new),
- `packages/api/api/analytics/military_score_inference/policy_ladder.py` (ladder walk and top-K merge),
- refactors to `actions.py`, `ship_build_combos.py`, `component_eligibility.py`, `analytic.py`, `constraints.py` (band retry only; warship/freighter stay exact).

Done when:

- acceptance criteria in #77 are met,
- section 8.5 is authoritative over interim Phase 1G tier code paths.

#### Branch composition and merge planning

The **Issue_77** branch may bundle tier policy, accelerated-start inference, corpus probe tooling, and frontend diagnostics in one PR. The slices below are **logical review units** for attribution and merge discussion -- not a mandate to split git history unless explicitly requested.

| Slice | Role | Primary ownership |
|-------|------|-------------------|
| **A** (merge gate) | Tier policy core per section 8.5; satisfies **#77** acceptance criteria | `tier_policy.yaml`, `tier_policy.py`, `policy_ladder.py`, `component_eligibility.py`; refactors to `actions.py`, `constraints.py` (band retry), `ship_build_combos.py`, `solver.py`, `analytic.py`; `test_military_score_inference_tier_policy.py` and related inference tests |
| **B** (companion) | Accelerated-start inference dispatch | `accelerated_start.py`, `inference_target.py`, `inference_path.py`; scoreboard wiring in `scores.py`, `turn_analytic_service.py`; `test_accelerated_start_scoreboard.py` |
| **C** (companion, optional split) | Corpus probe harness; inventory-only ground truth | `Makefile` targets (`inference_corpus`, `inference_corpus_discover`, `inference_corpus_probe`), `scripts/run_inference_corpus.py`, `packages/api/tests/inference_corpus/` (`worker.py`, `ground_truth.py`, `run.py`, `verify.py`, discovery/coverage/report), `test_inference_corpus_*.py`; spec touch-ups in `docs/design-inference-corpus.md` |
| **D** (companion, optional split) | Frontend solution modal and wire parsing | `scoresWireParsers.ts`, `diagnosticsFromTable.ts`, `inferenceConstraints.ts`, `InferenceDetailModal.tsx`, `hullImageUrl.ts`; matching `*.test.ts(x)`. Accelerated segments stay in diagnostics only (see [solution modal spec](design-military-score-inference-solution-modal.md)). |

**Merge gate:** slice **A** closes **#77**. Slices **B--D** are companion changes on the same branch that depend on or exercise the ladder but are not required to meet **#77** acceptance criteria.

**Review recommendation:** approve **A + B** as one unit (backend tier policy plus accelerated-start solve dispatch). **C** and **D** can ship with the branch or split into follow-on PRs under epic **#39** (corpus harness **#62--#66**, frontend diagnostic polish) without blocking **#77** merge once **A** (and typically **B**) pass.

### Phase 1H: Solution streaming, scheduler, and global pause (NDJSON)

Goal: expose exact explanations **within each scoreboard row** as they are admitted to **inference merged top-K**, interleave tier work fairly across rows, and let the user pause open-ended searches globally.

GitHub: **#71**. Depends on **#77** ladder merge semantics (section 8.5.4): cross-tier accumulation, signature dedup, K-best eviction.

Files:

- `packages/api/api/analytics/military_score_inference/inference_scheduler.py` (orchestrator stream adapter: scope guard, row-run registry, pause gate, `tier_solve` submit; no private worker pool),
- `packages/api/api/analytics/military_score_inference/policy_ladder.py` (emit hook on merge admit),
- `packages/api/api/analytics/military_score_inference/solver.py` (callback per within-tier solution; sub-step cancel checks),
- Core + BFF inference routes (NDJSON stream alongside existing batch JSON),
- `packages/frontend/src/api/` (Zod schemas + parser for stream events, including `stopped`),
- `packages/frontend/src/analytics/scores/useScoresInferenceByRow.ts` (consume stream, count badge, global pause sync, partial modal),
- tests at API, BFF, and frontend layers.

Steps:

1. Define NDJSON event types: `solution`, optional `progress`, `globalPause`, terminal `complete` / `error`. `complete.status` includes `exact`, `no_exact_solution`, `stopped`, etc. Table-stream row events include `playerId`.
2. Implement **inference row scheduler** (section 7.5) as a thin orchestrator adapter: register process-wide listeners/gates; submit `tier_solve` per row; chain continuations on `continue`; soft non-durable terminals `park`. Add **inference global pause** (dispatch gate + broadcast).
3. Emit `solution` when the ladder admits a **new** **inference explanation signature** to held top-K. Payload is the **full held top-K** for that row (ranked explanation rows plus **inference solution rank weight**). Do not emit on suppressed re-discoveries. Consumer replaces local held state; no client-side merge.
4. Refactor the within-tier top-K loop to flush each feasible solution to the emit hook before the next no-good cut.
5. Add stream endpoint on Core and BFF; document in BFF OpenAPI for visibility; treat Zod as authoritative for frontend parsing.
6. **SPA:** no row time budget. **Inference global pause** in column header (while table stream connected); implicit **cancel** on disable build inference (and, from #633, a game change that stops an accepted walk); a turn or **perspective** change detaches the old stream's rows and does not cancel. **Disconnect** detaches shells and, when the closing stream still owns the scope, clears pause (releasing held work) without cancelling in-flight tokens; reconnect replays durable row persistence. No per-row halt API.
7. **Batch JSON:** retain for corpus harness with per-case `time_limit_seconds`. Do not remove batch time limits when SPA drops them.
8. Cooperative cancel at **inference solve interrupt boundaries** (section 7.5); `cancel_run` applies lifecycle CANCEL + `abort_scope`. Document follow-on: sub-step retry on `UNKNOWN` if cancel responsiveness is insufficient.
9. Revisit combo-count `max_solutions=1` batch fallback after streaming + global pause proven.

**Corpus probe follow-ons** (companion PR or epic follow-on acceptable):

- Per-case time override CLI or manifest field
- Report/filter mode for `time_limited` outcomes (interrupt-boundary diagnosis)
- Single-case deep rerun with rich diagnostics when a case times out under a short cap

Done when:

- first admitted solution appears before top-K enumeration and policy-ladder completion on large catalogs,
- tier-1 jobs for all active rows start without waiting behind another row's deep ladder climb,
- count badge **N** always matches modal row count (held top-K, not cumulative discoveries above K),
- global pause and implicit stream cancel work, and a turn or perspective change detaches without cancelling; partial rows are not misclassified as failure,
- batch JSON + corpus time limits still work,
- `make lint` and relevant package tests pass.

### Phase 2: Integrate with the existing Core scores analytic

Goal: enrich `scores` rows with optional inference data while preserving current behavior when disabled.

Files:

- `packages/api/api/analytics/scores.py`,
- `packages/api/api/analytics/options.py`,
- `packages/api/api/analytics/military_score_inference/analytic.py`,
- `packages/api/tests/test_analytics_registry.py`,
- `packages/api/tests/test_military_score_inference_analytic.py`.

Steps:

1. Add a scores option such as `include_military_score_inference`.
2. Keep `get_scores_table(turn)` behavior unchanged when the option is false.
3. When enabled, build one `InferenceObservation` per score row with enough adjacent-turn data available.
4. Call the internal solver package per player.
5. Attach an `inference` object to each Core scores row.
6. Do not add a new Core analytic ID for the user-facing feature.

Tests:

- current scores output remains unchanged when disabled,
- enabled output includes per-row inference status,
- missing prior score data produces a row-level diagnostic status,
- one player's solver failure does not remove other players' score rows.

Done when:

- Core scores tests cover both disabled and enabled behavior,
- the analytics registry still exposes `scores` as the user-facing analytic.

### Phase 3: Add BFF request and table shaping

Goal: expose the optional inference column through the existing BFF scores table.

Files:

- `packages/bff/bff/analytics/scores.py`,
- `packages/bff/bff/analytics/models.py` if query options need to expand,
- `packages/bff/bff/routers/analytics.py` if table query parsing needs a new option,
- `packages/bff/tests/test_analytics.py`.

Steps:

1. Add a BFF query option for `includeBuildInference`.
2. Forward the option to the Core scores analytic.
3. Keep existing scores table columns unchanged when the option is false.
4. Add an inference column when the option is true.
5. Shape each inference cell with status, summary text, and detail payload or detail lookup key.

Tests:

- disabled BFF response exactly matches the current table contract,
- enabled response adds the inference column,
- exact, in-progress, and failure statuses format predictably,
- diagnostics from Core are preserved enough for hover text.

Done when:

- BFF tests prove backward-compatible default behavior,
- no solver logic exists in BFF code.

### Phase 4: Add frontend scoreboard controls and status cells

Goal: let users enable inference from the Scores tile and see row-level status in the scoreboard.

Files:

- `packages/frontend/src/analytics/scores/` or the existing scores-related frontend module,
- `packages/frontend/src/AnalyticsBar.tsx` or the generic tile component that owns per-analytic controls,
- `packages/frontend/src/MainArea.tsx` if query keys or table rendering need option wiring,
- frontend tests near the touched components.

Steps:

1. Add a checkbox labeled `Include build inference` to the Scores analytic controls.
2. Include the checkbox state in the scores query key.
3. Render the inference column only when enabled.
4. Render inference solution count indicator (dashed **0** or solid **N**) or red cross based on row status.
5. Add hover text with the row summary.
6. Keep the normal scoreboard table fast and unchanged when the checkbox is off.

Tests:

- checkbox toggles the query option,
- disabled state shows the current scoreboard columns,
- enabled state renders the inference column,
- each status renders the expected icon and accessible label.

Done when:

- frontend tests pass,
- the scoreboard remains usable while inference is disabled.

### Phase 5: Solution detail modal (#48)

Goal: let users inspect ranked solutions for rows with feasible explanations.

**UX spec:** [design-military-score-inference-solution-modal.md](design-military-score-inference-solution-modal.md).

Files:

- `packages/frontend/src/analytics/scores/InferenceDetailModal.tsx` and helpers,
- `packages/frontend/src/concepts/hullImageUrl.ts` (frontend-only Planets.nu CDN URLs),
- frontend tests for modal and hull URL helpers.

Steps:

1. Open the modal when the user clicks the count badge with **N > 0** (`success` or `paused` only).
2. Live-update held solutions while search continues; state-specific banners (continuing / paused).
3. Player-facing constraints header; per-solution icon table and plausibility header; reconciliation footer.
4. Remove accelerated-segment multi-section UI; use top-level row payload only.
5. Do not open the modal for **N = 0** or red-cross rows (tooltip only).

Tests:

- clicking a count badge opens the modal,
- solutions in rank order with plausibility and icon table,
- rows with **N = 0** are non-clickable,
- modal closes cleanly and does not reset the Scores checkbox,
- `hullImageUrl` golden tests.

Done when:

- #48 acceptance criteria pass,
- detailed rendering does not require BFF or frontend to understand OR-Tools internals.

### Phase 6: richer constraints and deferred effects

Add action families and constraints only after Phase 1G ship-build combos are measurable.

Candidates:

- mine laying and scooping (out of the #352 quality bar and out of [#394](https://github.com/SteveDraper/Planets-Console/issues/394); **mine-score residual** may carry **ship-first near-solution**s, which is not laying/scooping as catalog families),
- planet and starbase losses (out of that bar),
- prior inventory for minerals/cash/locations (departing ships: §3.7 / #359),
- per-location defense post and fighter attribution,
- production-queue priority-point effects **after** ship-limit ([#364](https://github.com/SteveDraper/Planets-Console/issues/364); pre-limit idle-dock is §3.7),
- fleet-informed inference overlay (#87 torp slice, #156 tech-gap prior; section 8.8).

Ship trades, captures, and losses are **not** Phase 6 leftovers -- design §3.7 / [#359](https://github.com/SteveDraper/Planets-Console/issues/359). [Extended action families](https://github.com/SteveDraper/Planets-Console/issues/49) is restated by [Hygiene: remaining inference tickets vs this quality bar](https://github.com/SteveDraper/Planets-Console/issues/361).

Each addition should include tests showing both new feasible explanations and cases where the new action removes a previous false unsat.

---

## 11. Testing strategy

Keep most unit tests below HTTP boundaries until the model stabilizes. See also **inference corpus** integration tests below (real finished-game turns).

### 11.1 Unit and integration layers (existing)

| Layer | Tests |
|-------|-------|
| Scoring helpers | exact scaled contribution values for ships, fighters, torpedoes, defenses |
| Aggregate action catalog | bounds, signed actions, noisy-action aggregation, bucket assignments |
| Ship build combos | validity rules, tier widening, construction score, partial counts (later tier) |
| Solver | exact fit, top-K, no-good cuts over aggregate + combo vars, tier diagnostics, infeasible status |
| Core scores analytic | disabled behavior, enabled row enrichment, per-player results, diagnostics |
| BFF scores table | default table contract, optional inference column, hover summaries |
| Frontend scores UI | checkbox control, row status icons, modal behavior |

Prefer synthetic fixtures with small combo catalogs. Large real-turn fixtures should include tier and combo-count regression checks.

### 11.2 Inference corpus (real-turn regression)

**Authoritative contract:** [design-inference-corpus.md](design-inference-corpus.md) (manifest schema, complexity rubric, ground truth v1, coverage reasons, Tier 1 re-check, discovery, issue map #62–#66). This subsection is a summary only.

The **inference corpus** exercises production inference APIs against stored **TurnInfo** from finished games. Harness code lives under the API **test hierarchy** (`packages/api/tests/inference_corpus/`), not under `api/` business modules. A thin Typer entrypoint lives at `scripts/run_inference_corpus.py`. Import as `tests.inference_corpus` with API package `pythonpath` `.` (see spec section 1).

Glossary terms: repo root `CONTEXT.md` (**Inference corpus case**, **Inference host turn**, **Catalog coverage**, **Out of search space**, etc.).

#### Two runner modes

| Mode | Purpose | Data source |
|------|---------|-------------|
| **Fixed corpus** | Full validation (`make ci_full`, through `test_api_full`); `make test_api` and pull request CI leave it out | `packages/api/tests/fixtures/inference_corpus/manifest.json` plus trimmed RST slices |
| **Local corpus** | Dev / nightly against downloaded games | `scripts/run_inference_corpus.py --game-id <id>` reading the **file backend** store (default storage root from config, typically `.data`) |

Both modes call the same harness library (`tests.inference_corpus`). Both use the **batch JSON** inference path only (not the SPA NDJSON stream). Per-case `time_limit_seconds` remains on the batch path after #71, and a run can use a **search effort level** instead; orchestration may cap whole probe runs (`--probe-time-limit-seconds`). See [design-inference-corpus.md](design-inference-corpus.md) section 13.

#### Case discovery (local mode)

Enumerate stored paths under `games/{gameId}/`. For each **perspective** `P` and each host turn `N` where **both** `games/{id}/P/turns/N` and `.../N+1` exist, emit one **inference corpus case**:

- **Inference host turn:** `N` (activity being explained).
- **Scoreboard input:** `TurnInfo` at turn **N+1** from perspective `P` (deltas on that document describe host turn `N`).
- **Default player scope:** the **Player** at perspective slot `P` (what that slot built on host turn `N`).

Sparse storage is valid: only perspectives and turn pairs that exist are discovered.

#### Complexity grading and culling

Before running the solver, classify each case into `minimal`, `routine`, `heavy`, or `adjunct` from **ground-truth inventory change** between turns `N` and `N+1` for the case player. Signals include ship build count, defense/fighter load-ups, and adjunct effects (losses, trades, captures).

- **Multi-perspective ground truth:** adjunct detection (e.g. trades) may merge ship visibility from every perspective that has both turns stored. If a required other perspective is missing from the fixture tree, the fixed corpus **fails fast**. Do not infer a trade from the case slot alone when the foreign hull is only on another slot.
- **`--max-complexity`:** skip cases above the cap (recorded reason, not a failure).
- **Level 3 (`adjunct`):** skipped by default unless `--include-adjunct`.

#### Per-case pipeline

1. Skip if complexity > `--max-complexity`.
2. Classify complexity (optional multi-perspective merge for adjunct signals).
3. Extract **ground truth explanation** when the extractor supports this case; if unavailable, run **Tier 1 only** (observation closure).
4. **Catalog coverage** (v1: action-level mapping of ground truth to the catalog built from turn `N+1` `TurnInfo`; later: optional CP-SAT feasibility probe when mapping says covered but solver is INFEASIBLE). If not covered, emit **out of search space** with `coverageReason` (e.g. `deferred_starbase_loss`, `combo_not_in_catalog`) and **do not** run the solver. `trade_or_capture_hint` / `net_ship_count_decrease` are **not** deferred after #370.
5. **Tier 1:** `infer_military_score_build` for the case player on turn `N+1`. For `minimal` / `routine`: require `exact`, at least one solution, and programmatic verification of hard equalities on the top solution. For `heavy`: same, or allow `time_limited` with at least one feasible solution. CI fixed rows are `minimal` / `routine` with implicit `exact` expectation; manifest may add `expectedStatus` for known regressions.
6. **Tier 2** (when enabled, e.g. `--tier 2`): assert ground truth is **compatible** with inventory (hard fail on mismatch).
7. **Top-K ranking check** (default `K=3`, `--top-k`): when ground truth is available and catalog coverage passed, require the ground-truth action multiset to appear among the top `K` ranked solutions. A miss is an **investigation signal** (soft by default; manifest may set `requireTopK: true` for hard fail on selected CI rows). Levels 0-1: soft everywhere until priors stabilize.

#### Outcome buckets (reporting)

| Bucket | Meaning |
|--------|---------|
| `passed` | Tier 1 (and Tier 2 if enabled) satisfied |
| `failed` | Hard Tier 1/2 failure |
| `skipped_complexity` | Above `--max-complexity` |
| `out_of_search_space` | Ground truth not expressible in current catalog (distinct from solver `no_exact_solution`) |
| `ranking_miss` | `exact` but ground truth not in top-K (investigation, optionally hard) |

Script exit code `0` when no hard failures; stdout supports human summary and optional `--json`.

#### CI fixed corpus content

- Small trimmed finished-game slice under `tests/fixtures/inference_corpus/`.
- Manifest lists explicit cases with `hostTurn`, `perspective`, `complexity`, optional `requiredPerspectives`, optional `requireTopK`.
- Most rows: `minimal` / `routine`, Tier 1 `exact` only.
- **Adjunct multi-perspective snippet (#66):** game `628580`, host turn 20, case perspective 6 plus required perspective 8. Super Star Destroyer 153 is a same-XY owner change 8→6. The case prior omits the foreign-owned hull so classification is `heavy` alone and `adjunct` (`trade_or_capture_hint`) after the merge. Default CI skips the row (`adjunct_disabled`). Refresh from a local load-all copy of those two slots, then trim per [design-inference-corpus.md](design-inference-corpus.md) section 4.
- **Synthetic #370 pairing fixture:** game `900001`, host turn 10, shared `900001/1/turns/{10,11}.json`. Two disjoint trades (warship military swap 1↔2; freighter↔warship class flip 3↔4). Post-accel so `scoreTurn` change fields are reliable. Default CI skips the adjunct rows; pairing tests exercise `trade:` catalog/pairing directly.

#### Ordering relative to solver work (GitHub epic #39)

| When | Corpus milestone |
|------|------------------|
| Parallel with #50 | Harness + Tier 1 + CI fixed corpus on current flat catalog |
| After #50 | Fewer false `no_exact_solution` from priority-point gaps; corpus Tier 1 more meaningful |
| After #51, #52 | Revisit catalog coverage mapping for **ship build combos**; expand fixed corpus with combo-tier regressions |
| After #53 | Optional manifest rows tied to combo diagnostics shapes |
| With #370 (decrease families; #66 fixtures) | Expand adjunct multi-view classification; ship departure and trade are catalog families, not `deferred_trade`. #49 no longer owns those families. |

Epic #39 Phase 1G tracker: #50, #51, #52, #53, #54, #55. Solution detail modal UX: **#48** ([spec](design-military-score-inference-solution-modal.md)). Modal follow-ons: **#88** (relative plausibility pruning), **#89** (aggregate-action icons). Per-row solution streaming: **#71** (Phase 1H). Corpus harness: #62, #63, #64, #65, #66 (spec: [design-inference-corpus.md](design-inference-corpus.md)).

---

## 12. Risks and mitigations

| Risk | Mitigation |
|------|------------|
| Too many low-probability exact solutions | optimize by probability first, top-K only, aggregate noisy actions |
| Ship-build catalog too narrow (INFEASIBLE) | factored combos with tiered widening; jump tiers when `active*` empty |
| Ship-build catalog too wide (slow solve) | tier caps, inference row scheduler, streaming + global pause (#71), batch/corpus time limits, combo-count diagnostics |
| Score-equivalent combos hide UI diversity | merge for feasibility only; split labels for top-K when weights differ |
| Incorrect priority-point model | priority-point equality soft/diagnostic until queue semantics are modeled |
| False confidence | return multiple explanations and expose ambiguity |
| Scoreboard regression | keep inference disabled by default and test the existing table contract |
| Row-level solving blocks the table | per-row NDJSON streams (#71); inference row scheduler for cross-row fairness; dashed-zero badge transitions to solid count on first admitted solution |
| Open-ended SPA search consumes CPU | global pause; scope cancel; orchestrator pool concurrency caps; batch/corpus stay time-bounded |
| Cancel blocked by long CP-SAT call | sub-step interrupt boundaries; follow-on UNKNOWN retry if needed |
| Dependency/platform issue | keep solver isolated behind an adapter so a fallback can be added |
| Hard-to-debug CP-SAT models | emit diagnostics with tier, combo counts, bounds, constraint targets, solver status |

---

## 13. Acceptance criteria

Phase 1 should be considered complete when:

- OR-Tools is isolated to the Core API solver adapter,
- synthetic CP-SAT tests pass for positive and negative action vectors,
- bucketed probability terms pass count-dependent objective tests,
- top-K ranked solving returns distinct feasible explanations,
- infeasible cases return diagnostics rather than exceptions,
- `make lint` and the relevant package tests pass.

The user-facing scoreboard integration should be considered complete when:

- inference remains disabled by default,
- the existing Scores table contract is unchanged when inference is disabled,
- the Scores tile includes an `Include build inference` checkbox,
- enabling inference adds an inference column with row-level status,
- rows with **N > 0** open the solution detail modal per [design-military-score-inference-solution-modal.md](design-military-score-inference-solution-modal.md) (#48),
- global pause freezes in-flight inference without losing partial held top-K while the table stream stays open; stream disconnect **detaches** and, when the closing stream still owns the scope, clears pause (late persist allowed; durable terminals may replay on reconnect); implicit **cancel** (not disconnect, not a turn or perspective change) may emit `status: stopped` with the last held top-K on the wire,
- BFF and frontend code never import OR-Tools or encode solver rules directly,
- `make lint` and the relevant API, BFF, and frontend tests pass.
