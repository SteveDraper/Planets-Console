# Design: Military score build inference

This document describes an approach for inferring likely per-turn builds from scoreboard military-score deltas and related scoreboard constraints.

The goal is not to prove what happened. Military score is deliberately lossy: several combinations of ships, ammunition, and defenses can produce the same delta. The analytic should therefore return feasible explanations, rank them by plausibility, and make ambiguity visible.

**Related:** [design-military-score-build-inference-implementation.md](design-military-score-build-inference-implementation.md), [vga-planets-domain-context.md](vga-planets-domain-context.md), [design-analytics-structure.md](design-analytics-structure.md), [design-planets-api-data-model.md](design-planets-api-data-model.md).

---

## 1. Purpose

Given scoreboard data for a player on turn **T**, infer possible actions that explain the observation deltas for that row (normally the transition from turn **T-1** to **T**; see [section 3.3](#33-accelerated-start-scoreboard) when **Accelerated Start** applies). The inputs are:

- change in military score,
- change in number of military ships,
- change in number of freighters,
- change in priority points,
- hulls buildable by that player,
- number of starbases owned by that player,
- whether the turn is before or after the ship limit.

The output should be a small ranked set of explanations per player, not one forced answer. A typical explanation might be "built one Rush and loaded 18 fighters" or "built one medium warship, added starbase fighters, and transferred fighters from a starbase to ships."

---

## 2. Military score model

The Planets.nu military score is based on AutoScore-style construction value. The score counts warships, loaded ship torpedoes and fighters, starbase defense posts and fighters, planetary defense posts, and minefields. Mobile military assets count at full value. Fixed-position assets count at half value.

The score has half-point components, so the inference model should multiply all score contributions by 2 and solve with integers:

| Component | Military score | Scaled contribution |
|-----------|----------------|---------------------|
| Warship hull, engines, beams, tubes | construction value | `2 * value` |
| Loaded ship fighter | `125` | `250` |
| Loaded ship torpedo | torpedo MC cost | `2 * torpedo_mc_cost` |
| Starbase fighter | `62.5` | `125` |
| Starbase defense post | `7.5` | `15` |
| Planet defense post | `5.5` | `11` |
| Minefields | derived from mine units | deferred initially |

Construction value is `megacredits + 5 * minerals`. For ships, the value includes hull, engines, beams, and torpedo tubes, but not cargo and not cloning surcharge. A ship counts as a military ship for score purposes if it has at least one beam, torpedo tube, or fighter bay. Freighters can still affect constraints through freighter count and priority points, but usually do not add military score except through edge cases that should be handled by the ship catalog rules.

---

## 3. Initial scope

### 3.1 In scope

The first version should model these action families:

- **Ship builds:** one built hull at a starbase, with a concrete engine type, optional beam type and count, and optional torp tube type and count. Construction score includes hull, engines (`hull.engines` copies of one type), fitted beams, and tube hardware (`launchercost`). Beams and tubes may be omitted independently. **Do not** include fighters or torpedo ammo loaded at build time; those are separate aggregate actions.
- **Freighter builds:** constrained by `freighterchange`, buildable hull list, starbase count, and priority-point behavior (diagnostic until queue model lands).
- **Warship builds:** constrained by `shipchange`, buildable hull list, starbase count, and priority-point behavior (diagnostic until queue model lands).
- **Loaded torpedoes:** score increase from torpedoes loaded onto ships.
- **Ship fighters:** score increase from fighters loaded onto ships.
- **Starbase fighters:** score contribution at half value.
- **Starbase defense posts:** score contribution at half value.
- **Planet defense posts:** score contribution at half value.
- **Fighter transfers:** movement of fighters between ships and starbases, changing score by `+62.5` when a fighter moves from starbase to ship and `-62.5` in the reverse direction.

### 3.2 Deferred

The first version should not try to explain:

- mine laying or mine scooping,
- planet losses, including planets with defense posts,
- starbase losses, including bases with fighters or defense,
- ship destruction or combat ammo use (as distinct families -- a **ship departure** in §3.7 does not split combat vs recycle vs glory),
- hard prior constraints from minerals, cash, or ship locations (departing **ships** are **prior-fleet decrease candidate**s in §3.7).

Ship trades, captures, and losses for this quality bar are §3.7 (shipped, #370) -- not deferred into [extended action families](https://github.com/SteveDraper/Planets-Console/issues/49).

The design should still make remaining extensions natural. Deferred effects should be added as new action families and constraints, not as special-case patches to the solver.

### 3.3 Accelerated start scoreboard

Planets.nu **Accelerated Start** (`settings.acceleratedturns = N`, `N > 0`) lets players run their first **N** host turns without waiting for the full game. During that window the persisted **scoreboard rows on turns 1..N-1 are unreliable** (zeroed or incomplete totals and deltas). The **first reliable scoreboard row** is on host turn **N**.

Inference implications:

| Turn | Prior row available? | Observation source |
|------|----------------------|--------------------|
| `T < N` (accelerated window) | No -- treat as `no_prior_turn` | Do not run build inference |
| `T = N` (first reliable row) | Synthetic -- homeworld baseline, not turn `N-1` | See below |
| `T > N` | Yes -- normal prior row | `militarychange`, `shipchange`, `freighterchange` on row **T** |

**First reliable row (`T = N`):** The score row shows **current totals** plus **deltas for host turn N-1 only** (not cumulative over the whole accelerated window). Military inference must still explain **all military score gained since game start**, because builds on host turns 1..N-1 are folded into the totals even when their per-turn deltas were not reported correctly.

Observation mapping on turn **N** (implementation: `accelerated_inference_segments` in `concepts/accelerated_scoreboard_split.py`):

- **Military (2x):** `2 * (militaryscore - homeworld_baseline.militaryscore)` -- cumulative since turn-1 baseline under normal Starmap homeworld rules (`homeworldhasstarbase`, starting starbase fighters and defense posts, one starting freighter when applicable).
- **Warships:** `capitalships - homeworld_baseline.capitalships` -- cumulative warship builds since baseline (not only `shipchange`).
- **Freighters:** `freighterchange` on the row -- **host N-1 only**; freighters built earlier in the accelerated window appear in totals (`freighters` count) but not in `freighterchange`. Diagnostics may use `infer_accelerated_window_ship_builds` to split window vs reported-host-turn ship counts; the solver observation still uses `freighterchange` as the hard freighter constraint.
- **Priority points:** `prioritypointchange` as on a normal row.

**After turn N:** Use the same hard constraints as section 4, with observation fields taken from the score row delta columns (`militarychange`, `shipchange`, `freighterchange`, `prioritypointchange`) scaled for military score as elsewhere in this document.

**Non-accelerated opening reveal (`acceleratedturns = 0`, turn 2):** Turn 1 score rows are zeros. Turn 2 change columns equal the totals, so they are deltas from 0 and include the homeworld baseline (one planet; military 2110, one starting freighter, and one starbase when `homeworldhasstarbase`). `reported_scoreboard_deltas` in `concepts/scoreboard_deltas.py` is the one place that chooses between totals minus the owner's baseline (every subtracted field, including planets and military, comes from one baseline snapshot) and the change columns. Inference observations, fleet placeholder build counts, and public scoreboard pairing rows all take their deltas from it. It returns none for a row whose change columns are not known (`unknown` or `joined_at_baseline`), and that row skips as `no_prior_turn`. Omitting boards are normalized when a turn is decoded, so inference reads derived columns at face value and has no fallback of its own. Horwasp rows take the same path with a smaller baseline: the homeworld and the starting freighter, no starbase, and military 0 (burrows instead of defense posts). The baseline needs the owner's race, so a score owner missing from the turn roster raises `ValueError` on this row rather than guessing. Fleet inserts those subtracted starting ships on the same row when `homeworld_seed_counts` returns counts (`None` on any other turn). On this opening-reveal row, a built-turn-1 sighting of the starting freighter hull already on the ledger fills that slot, so a visible MDSF is not seeded again. Accelerated first-reliable seeding uses the same function and the settings snapshot, and counts only previously seeded rows, so a built-turn-1 freighter leaves the starter seed unchanged. Turn 3 and later keep the change columns and do not seed. This is not the accelerated first-reliable split: that split assumes the change columns are the last host turn only, and it still does. Setting `acceleratedturns` to 1 or 2 does not describe this row. The Scores table shows each row's change columns through `scoreboard_row_changes` as stored (so turn 2 increments stay as sent, and derived columns show on an omitting board), and no increment on an `unknown` or `joined_at_baseline` row.

Corpus and regression fixtures for accelerated games (e.g. game `628580`) should document that a case with `scoreTurn = N` is explaining activity through the first reliable scoreboard snapshot, not a single host turn in isolation. See [design-inference-corpus.md](design-inference-corpus.md) case notes when authoring manifests.

**Race-specific candidate actions** (e.g. Evil Empire free starbase fighters) use Planets.nu race ids and settings from **`api.concepts.races`**. **`api/concepts/accelerated_scoreboard.py`** holds the cross-race accelerated-start and homeworld baseline rules. See [design-analytics-structure.md](design-analytics-structure.md) (race-specific rules).

### 3.4 Inference admission skip

Rows in the **inference admission skip** set never submit `tier_solve`. This is identity or visibility **before** the scoreboard delta, distinct from the **hopeless classifier** (post-admission, cheap tiers still run). Locked in [Inference admission skip set](https://github.com/SteveDraper/Planets-Console/issues/356):

| Skip | Detector | Why certain before the delta |
|------|----------|------------------------------|
| Viewpoint owner | `player_id ==` shell **perspective** for slots `1..N` | That **TurnInfo** is the empire's RST. Spectator `0` has no owner row. |
| Dead | `is_eliminated_at_turn` inclusive of the elimination turn | Host Dead/vacant-ineligible flag, not 0 planets. Death-turn ship strip is administrative, not a build. |
| Live inbound Full Alliance | Mutual `relationfrom` and `relationto` at Full Alliance, or team-locked FA | Hull and mounts are already on the turn; scoreboard inference adds little. One-way FA does not skip. Share Intel does not skip. |
| Stealth Mode | `settings.stealthmode` | Military column unpublished for every row (including the viewpoint). **Scores** stays available; **Include build inference** greys out. |
| Horwasp | Race identity | Catalog does not model the race; never search. |
| `no_prior_turn` | Turn 1, or accelerated window with no backfill | No comparable prior scoreboard. Backfill/split when turn `N` is stored still solve. |
| `player_not_found` | No scoreboard row for that `player_id` | No observation. |

Not in the set: inbound Share Intel (hull locks constrain a later follow-on), 0-planet living players, idle/missed turns, fog-of-war, mine/moderate residual, hopeless.

Cheap skip terminals persist as fallback-complete so fleet evidence can close. Mixed-table chrome: keep the build-inference column; muted skip cell and tooltip; no red X; no modal. Wire statuses are per-reason (`viewpoint_owner`, `dead`, `full_alliance`, `horwasp`, `no_prior_turn`, `player_not_found`). Stealth uses **build inference availability** instead of per-row skip hover. Persist, stream, and chrome: [§3.8](#38-product-status-persist-and-stream).

### 3.5 Hopeless classifier and expensive-tier abort

Locked in [Mine-score residual likelihood and expensive-tier abort](https://github.com/SteveDraper/Planets-Console/issues/357). **Hopeless classifier / expensive-tier abort shipped** ([Implement hopeless classifier and expensive-tier abort](https://github.com/SteveDraper/Planets-Console/issues/368)). Cheap exact **inference search tiers** always run through `full_components` (ships + belief torps + modest planet posts + last modest-cap ship polish). **Inference expensive-tier abort** refuses `admit_starbase_defense_posts`, `torp_escape_tier`, and `full_catalog_exact`. It does not skip the row and does not add unconstrained negative slack.

The **hopeless classifier** is evaluated only after that cheap run. A hard-equality exact from cheap tiers is kept; the classifier does not fire, and **mine-residual sticky prior** plus N-window carry-forward both clear. T+1 may open a new observation window from its own RST. The in-regime ship-first path ([§3.10](#310-ship-first-overshoot-constraint), [#413](https://github.com/SteveDraper/Planets-Console/issues/413)) revises leftover-0: current-turn owner fields with `units > 0` skip exact.

On cheap-unsat, any one of the following is sufficient for expensive-tier abort (planet/SB **count** drops and race vetoes still block the scoreboard mine-shaped path; a warship-count drop is not mine-shaped -- see [Ship loss, gift, and trade as exact families](https://github.com/SteveDraper/Planets-Console/issues/359)):

1. Decrease-shaped unexplained military beyond the **inference moderate residual** floor (1-11 after the ship/freighter construction envelope). The envelope takes each added warship at the catalog's cheapest warship build. On a row whose forced arrivals allow a warship and whose donors can fill them, it is instead the least cost of the arrivals the row offers plus its builds ([§3.7](#37-ship-departure-trade-and-acquired-ship)): a recorded ship at its cheapest value and an envelope arrival at 0. So the price of an arrival does not make a row look mine-contaminated.
2. **Mine-residual sticky prior** (previous turn for that player was **mine-score residual** / expensive-tier abort -- not raw `no_exact_solution`, not **inference admission skip**).
3. **Large minefield observation** (historical #368): max `units` among that owner's fields in the **recent minefield observation** window (default 3 host turns, default minimum 1000 units). Folded by [#411](https://github.com/SteveDraper/Planets-Console/issues/411) -- see overlay below. Classifier-only RST existence; not a decay model and not an observed vs unobserved solver split. Remainder sign does not matter.

Window length is overridable on the **inference tier policy asset** (`solverThresholds`): `recentMinefieldObservationTurns` (default 3). `largeMinefieldObservationMinUnits` is dropped.

| This turn after cheap | Expensive tail | Status this contract names | Sticky prior |
|----------------------|----------------|----------------------------|--------------|
| Hard-equality exact | Already exact | `exact` | Clear; drop N-window carry-forward |
| Unsat, leftover 1-11, no sticky, no large observation | Expensive-tier abort | **inference moderate residual** | Do not start |
| Unsat, decrease-shaped >11 | Expensive-tier abort | **mine-score residual** | Start / keep |
| Unsat, sticky prior, remainder either sign | Expensive-tier abort | **mine-score residual** | Keep |
| Unsat, large observation in N-window, remainder either sign | Expensive-tier abort | **mine-score residual** | Start / keep |
| Unsat, positive leftover, no sticky, no large observation | Climb expensive | Then `exact`, junk-exact, or `no_exact_solution` | Unchanged |

Abort is the anti-junk mechanism. Classifier misses that still get slack-padded expensive exacts remain a named **junk-exact** failure; no second slack-ratio detector here. Persist, stream, and SPA chrome for `moderate_residual` / `mine_score_residual` / `no_exact_solution`: [§3.8](#38-product-status-persist-and-stream). This abort is not [Scores inference: unify ladder early-stop into optional per-tier entry gates](https://github.com/SteveDraper/Planets-Console/issues/244) (that issue's per-step entry gates stay a leftover for hygiene).

**#394 overlay -- entry gate shipped** ([Implement mine-contaminated regime entry overlay](https://github.com/SteveDraper/Planets-Console/issues/411); tracker rewrite [Hygiene: this map vs the previous quality bar and implementation epic](https://github.com/SteveDraper/Planets-Console/issues/403)). The shipped table above is the #352 / #357 / #368 contract. **Shipped #411:** fold the 1000-unit **large minefield observation** entry gate -- that term is not current glossary. **Mine-contaminated regime** entry is (i) any owner field `units > 0` in the **recent minefield observation** window, (ii) cheap-unsat decrease-shaped leftover beyond the moderate floor with mine-plausible counts, or (iii) **mine-residual sticky prior**. **Hopeless classifier** still aborts the expensive tail, and is wider than the regime: **inference moderate residual** (1-11, no (i)/(iii)) aborts without sticky or near-solve. `largeMinefieldObservationMinUnits` is dropped from the inference tier policy asset. **Shipped #413:** leftover-0 skip and in-regime ship-first prefix ([§3.10](#310-ship-first-overshoot-constraint)): do not treat pad-inclusive hard-equality as success; leftover-0 `exact` only with no current-turn owner fields.

### 3.6 Unknown military ship placeholder

Locked in [Unknown military ship placeholder contract](https://github.com/SteveDraper/Planets-Console/issues/358). **Shipped** ([Implement unknown military ship and residual freighter placeholders](https://github.com/SteveDraper/Planets-Console/issues/369)).

When the row has no ranked action list (**inference moderate residual**, empty-list **mine-score residual**, `no_exact_solution`), inference emits count-constrained **post-unsat** placeholders so ship and priority-point constraints still surface. These are not CP-SAT catalog combos and not ranked `solutions[]` entries. A **mine-score residual** row with **ship-first near-solution**s does not emit placeholders ([§3.8](#38-product-status-persist-and-stream)).

**Unknown military ship**

- One row, `count = N` unexplained **positive** `shipchange` remainder after any exact families on that row.
- No emit when `N <= 0`, or when the player's legal-warship construction envelope is empty (catalog hole / decrease-family miss, not a fake range).
- Per-unit military bounds: race construction envelope in `score_delta_2x` (min cheapest legal warship fill, max most expensive legal fill; engines fill every slot; weapons may be below max; carriers count at 0 beams). Residual size stays on the row; leftover (including mine leftover) is not assigned to the ships.
- Starbase slots: `build_slot_usage = 1` per unit, matching the **generic freighter combo**. Priority-point equality is not a hard constraint; observed `prioritypointchange` surfaces on the row. Optional per-unit PP envelope (`1 + ceil(mass/50)`, mass cap 1000 KT) is display-only metadata.
- Residual / no-exact rows do not emit cheap-tier aggregates, band seeds, or junk-exact padding.

**Generic freighter on the same row**

- Observation-derived post-unsat **generic freighter combo** (hull id 0) for unexplained positive `freighterchange`. Same sentinel as the solver combo; not a ranked solution. Exact 0-military solves still emit `combo_freighter` in `solutions[]` as today. Negative freighter count is a **ship departure** or **trade** when there is a **departure pin** ([§3.7](#37-ship-departure-trade-and-acquired-ship)); otherwise a **placeholder departure** ([§3.12](#312-pinned-vs-uncharacterized-departure)).

**Wire**

- Dedicated row-level collection (not `solutions[].shipBuilds`).
- Typed id `unknown_military_ship`; hull sentinel `-1` (not generic-freighter `0`).
- Fields: `count`, per-unit `militaryScoreDelta2xMin` / `Max`, `buildSlotUsage: 1`, optional PP envelope. No `probability_weight` / rank.
- Label "Unknown military ship" / `Nx …`. Not a proved hull, not a mine explanation.

**Fleet cardinality interface**

Fleet explodes `count = N` to N unit **fleet inferred acquisition** rows and copies the per-unit envelope onto each hull-sentinel build option set (`hullId` `-1` for unknown military, `0` for generic freighter; no engine/beam/torp fills). Do not introduce multi-ship fleet rows.

Persist, stream `complete`, and export carry the collection as `placeholders` ([§3.8](#38-product-status-persist-and-stream)).

### 3.7 Ship departure, trade, and acquired ship

First locked in [Ship loss, gift, and trade as exact families](https://github.com/SteveDraper/Planets-Console/issues/359). [#803](https://github.com/SteveDraper/Planets-Console/issues/803) reverses the part that made **gift** its own family: a lost ship and a given one are identical to the solver (same military, class, PP and ranking penalty), so both are one **ship departure**, and pairing lists the players that may have received it. **Shipped** ([Implement ship loss, gift, trade, and acquired ship](https://github.com/SteveDraper/Planets-Console/issues/370)).

**Distinguishability** uses **public scoreboard pairing** (other players' public `shipchange` / `freighterchange` / `militarychange` as observations, plus idle-dock PP / dock-cap **transfer budgets**). A peer whose change columns are not known (`unknown` or `joined_at_baseline`) is left out of pairing rather than read as zero: it is then missing from the **departure receiver**s, and a real trade with it is not recognized as one. The CP-SAT stays per scoreboard row -- not a joint multi-player solve, not RST ship-id identity, not a new **fleet analytic** feature.

| Fingerprint | Family | Notes |
|-------------|--------|-------|
| Net count drop | **Ship departure** | Offered with or without a compatible counter-delta elsewhere. Combat, recycle, glory, mines, black hole are not split. Recycle `+1` PP is off the idle-dock lattice, so PP is skipped that row. |
| Net count drop + compatible +count / +military elsewhere | **Gift**: that row is a **departure receiver** of the **ship departure** | Not a family of its own. Includes capture (tow, combat prize, Force Surrender). Host **trade** is two gifts. Military sign gate applies on this raw-drop path. The matched drop only proposes the pair; the **transfer class rule** below decides it. |
| Idle-dock `k = starbases − PP/2` vs the columns, or dock-cap `rise > starbases`, with a peer's `excess_out` / **forced arrivals** | **Gift** (a **departure receiver**) / **Acquired ship** | Mixed build+transfer. Same outcomes as raw complementary-drop. Do not require opposite signs on the same class column. Relax the military sign gate on this path only (both rows may go up). The two counts only propose the pair, with the smaller of them as its count; the **transfer class rule** below decides its classes. Several peers with `excess_out` are **alternatives** for the same forced arrivals: a solution takes at most the forced arrivals from all donors together, so it can combine donors when more than one ship arrived, but it need not use every peer. `excess_out` with no raw count drop is PP-only. The part of `excess_out` the raw class columns do not show as a drop is the row's **hidden departure** count (§3.12 **Row lattice**); the PP-gap count here still reads all of `excess_out`. If the row has forced arrivals and no peer has `excess_out`, stay `no_exact_solution` -- no unpaired / unknown-source acquired. |
| Counts flat, military swapped and/or warship↔freighter columns flip | **Trade** | Pairing fingerprint, not a host mechanic. With both columns flat it is a same-class **warship swap**, shown as possible (below). |
| Matched incoming hull on this row | **Acquired ship** | Score-increasing. Not a **ship build combo**. |

**Transfer class rule.** One rule decides every non-trade match, raw or PP-gap. A transfer never changes a ship's class: class is decided by armament, and only Super Refit can change that, on the owner's own row. So a pair's classes are the classes that can have left the donor **and** can have arrived at the receiver, both read from each row's **row lattice** (§3.12):

- A class can leave the donor when its column drops, or when the donor has a hidden departure (which can be either class). At most `visible departures of the class + H` ships of it left.
- A class can arrive at the receiver when its column rises and the row's own builds do not explain the whole rise of both columns. At most `min(rise of the class, possible arrivals)` ships of it arrived, where the row's **possible arrivals** are the rise of both columns less the build count `k` when `k` is known, else the whole rise.
- A row that traded shows no visible departure and no arrival, because the trade explains its columns. Its hidden departures can still be donated.
- No class in common: that proposal is no match.

Each match carries limits: a maximum per class and a total, each the smallest of the proposed count and what the two rows allow. When the total is below the sum of the class maxima, the class split is not known.

Pairing runs in two passes. Trades are matched first, for this row and for every peer among all the rows, because a row's lattice depends on whether it traded. Each peer without a trade with this row then takes the first proposal that leaves a class: raw gift, PP-gap gift, raw acquired, PP-gap acquired.

**Departure receivers.** The row carries one list of the players that may have received its departures: per class, the gift matches' maxima, plus the shared total when a player's two classes compete for fewer arrivals. Being lost is always the other explanation, so a receiver never removes or shrinks a departure, and several receivers are alternatives, not amounts to add up. The list is not exhaustive: a peer with an unknown build count and no forced arrivals, or one that fails the military sign gate, may be missing.

**Departure capacity.** A class can depart when its column did not rise and the row did not trade. Each prior-fleet group (the prior-turn ships of one class with one departure military value or envelope) can depart up to its full size. The class and idle-dock build equalities bound the total: with `k` known and no arrival implied it is exactly the drop, and with `k` unknown a row may lose more ships than its column shows and build the difference back ("lose 2, build 1"). Only ships left after the **fleet alibi cull** (§3.12) count, on every column, so the catalog and the **departure pin** read the same ships: one seen this turn still owned by the player adds no departure, no trade group and no replacement build slot.

**Same-class swap.** When both columns are flat and another player's military changed by the opposite amount, the row is offered one action per such player, labelled "Possible warship swap": the swap is inferred from the matching military changes alone. Its military is this row's own change, never the departing ship's value, so any warship left after the cull is enough, priced or not. The warship class cap therefore counts every such record; each other departure is still held to its priced group. A class-flip trade shows in the columns and is labelled "Trade <class>". Core labels never name the other player; it is `counterpartyPlayerId` on the action. The SPA words these actions from the action id and that player's name ("Trade warship with Fred (Lizard)"), and builds the row's "Best: ..." summary the same way.

**Acquired ship** actions are one per donor and class, each bounded by that class's maximum. Over all donors, the solver takes at most the row's forced arrivals: in total, and per class the most of them that can be of that class.

**Recorded arrivals.** When a row's forced arrivals allow a warship, the ladder reads the prior-turn fleet ledger of each warship donor once, and keeps what it read until the ladder ends. A usable ledger is an ensure-final one. A donor's candidates are its active warships that this turn does not show still with the donor or with a third player. Each candidate that has a price gives its military values. Its build option sets come first, less those that contradict its known fields: every set that gives a full fit (hull, engine and mounts) gives one value, and partial sets then add nothing. Without a full fit, a known hull gives the value of every legal warship fill that agrees with what is known; a beam or torpedo seen without its count is fitted at least once. The donor's warship action then carries those records in place of its envelope, and takes at most as many ships as there are priced records and as the most warship arrivals the row can have. This holds for both pairing sources (raw drop and PP gap), with the same action id. A candidate without a price adds no value and does not stop the others from being used.

**Interval fallback.** A donor without a usable ledger, or without a priced candidate, keeps the envelope; the other donors of the row keep their records. The whole row keeps envelopes in two cases. The first is three or more warship arrivals: the sums of that many distinct records are too many for a solve within its budget, so such a row names no ship. The second is a row that cannot afford its recorded ships. The cost compared is the least the row's added warships can have: the arrivals filled at least cost from distinct records, each donor giving at most its action's bound and an envelope arrival costing 0, plus the other added warships at the player's cheapest legal warship. The recorded ships are too expensive when that cost is above the top of the solve window (the overshoot window's top on a row that solves one), or when the donors cannot fill the arrivals. Fighters moved to a starbase lower the score, but are not counted. A cost within the window does not promise a solution.

Each warship donor has a coverage status for its ledger: `recorded` (every candidate priced), `partial`, `unpriced`, `no_warships`, `missing` or `not_final`, with the number of candidates without a price (ships of unknown class included) and the number priced from inferred option sets. The status describes the ledger, so a donor can be `recorded` on a row that fell back to envelopes. Accelerated segments read no ledger, so their donors are `missing`. The row carries these as `donorLedgers` ([§3.8](#38-product-status-persist-and-stream)).

Catalog military envelopes on interval actions (a PP-gap acquired ship without recorded values `[0, this row's military]`, unknown-hull loss, etc.) stay wide for search. Each ranked `solutions[]` row's `militaryScoreArithmetic` intersects those envelopes with leftover after the other elements of **that** solution so line-item military is self-consistent and maximally tight. Floor slack stays as a residual band on the line item when it still has width.

**One stored value per arrival.** When a solve's hit becomes solutions, each acquired warship gets one military total, stored on the solution and shared by all of the hit's hull labels. The totals are chosen so that the **explained** military, over all of the solution's elements, lies in the solve window and as close to the observed change as possible; on a tie the lower explained total wins. When several arrivals can split that total, the split with the lowest totals in donor order is stored. The exact check, the overshoot leftover and family tag ([§3.11](#311-ship-first-family-tag-and-stratified-hold)), and `militaryScoreArithmetic` all read the stored total, so they cannot price the arrival differently. An exact row still shows an interval arrival's minimum and maximum beside it. An arrival action can carry the priced fleet records of its donor instead of an envelope (above): `n` arrivals then have one value from each of `n` distinct records, and every record that can take part in the best fit is listed with the stored total, or with the lowest total at which it takes part. The assignment is not part of the **inference explanation signature**.

**Reserved incoming.** One rule on the **row lattice** (§3.12) sizes the reserve, the acquired caps and the unknown-class refusal: the row's **forced arrivals** `A`, the rise of both columns that the most builds leave unexplained. The class build bound reserves the fewest forced arrivals of that class, so the row's own builds never explain a ship that must have arrived. A falling column beside a rising one changes nothing: +2/-1 with no build has two warship arrivals, although the net is +1.

**Incoming-warship floor.** On a row that skips the leftover-0 pass (§3.10), an incoming warship can be named without a solve. This applies only when one warship arrival explains both count columns: the row is +1/0, its forced arrivals allow a warship, and the tier's catalog has no **ship build combo**. Each donor whose action carries recorded ships (above) then gives one transfer solution when one of their values fits, and the ladder stops. A value fits from 1 up to the top of the row's solve window, the same limit that decides whether the row can afford recorded ships, so a ship slightly above the rise can fit and no separate rule covers a rise of 0 or less. The donor's value closest to the rise is the arrival's stored total, and its ships are named; the leftover is that value minus the rise, so it can be negative, zero or positive. The donors are admitted closest first, on a tie in donor order, so a donor is not announced and then dropped for a closer one. The floor reads no ledger itself. A donor on its envelope names no ship and gets no floor answer, whether its ledger was not usable or the row fell back; a turn that starts its chain (turn 1, or the first reliable turn of an accelerated start) and the accelerated segments (§3.3) have no donor ledger, so neither gets one. Every other row, and a row with no fitting donor, goes on to the overshoot search, so a donor listed on a row whose builds can explain the rise gets no floor answer.

**Unknown build count.** When the row is off the idle-dock PP lattice, `k` is not known and the row can have built anything from no ship to one per starbase. The reserve, the caps, the refusal and the PP-gap count then use forced arrivals, with one build per starbase. Pairing's transfer class rule uses possible arrivals, with no build, so it still names every donor that can explain part of the rise. A donor can therefore offer more ships than the solver may take: with `A = 0` no acquired ship is taken, although the donors are listed.

Several PP-gap donors are alternatives for the same forced arrivals, so the reserve is not `max(raw, pp)` and not the sum of the donors' transfer totals. Raw-drop acquired matches name counterparties; they do not size the reserve.

Solutions that use different donors or trade partners are distinct ranked **inference explanation signature**s, and each acquired or trade action carries its counterparty player id. Several compatible receivers are not: they share one **ship departure**, which names no player.

**Catalog.** Departures are **prior-fleet decrease candidate**s: **active** **fleet ship record**s on that player's prior-turn **fleet acquisition ledger** that survive the **fleet alibi cull** (§3.12). Hull-known or option-set-bounded records contribute that military; unknown-hull inferred records contribute only that record's envelope. Cannot lose more warships or freighters than the rows of that class left after the cull. Do **not** invert the ship-build combo catalog as `warship_delta = -1` fills (junk-exact). Missing or non-final prior ledger uses the same wait / **scores inference row invalidation** path as today's prior-turn fleet overlay.

These families are ranked `solutions[]` actions (counts, plus the counterparty of a trade or acquired ship), not post-unsat placeholders, and they require a **departure pin** on every military-moving class that dropped, and no count-short class ([§3.12](#312-pinned-vs-uncharacterized-departure)). **Unknown military ship** still only for unexplained **positive** remainder after them (`N <= 0` does not emit). Same-row negative freighter count is a departure family when pinned, else a **placeholder departure**.

**Idle-dock PP equality** binds on the same steps: pre-limit PQ/PPQ, planet/SB counts did not drop, observed PP on `2 × (starbases − ships built)`. Off-lattice or planet/SB count drop: skip PP enforcement; still admit decrease families. Classic PBP and PLS: no idle-dock constraint. After ship-limit: [Post-limit PP accounting for military score build inference](https://github.com/SteveDraper/Planets-Console/issues/364).

**Cheap ladder.** Decrease families and lattice-gated idle-dock PP enter at the first ship-bearing cheap step (`early_game_bands` / ship-only); every later step is a superset. They are not delayed to `full_components` or the expensive tail -- otherwise ship-only exact can empty-exact a loss+replace (`shipchange = 0`) and fighters/SB posts can junk-pad. Departure count is bounded by the prior active rows left after the **fleet alibi cull**, not an unbounded slack action. A warship-count drop is still not mine-shaped ([§3.5](#35-hopeless-classifier-and-expensive-tier-abort)).

**#49.** This bar takes **ship departure**, **trade**, and **acquired ship** (shipped #370). Mines, ammo spend, negative defense, and planet/SB loss stay out of this map and out of [#394](https://github.com/SteveDraper/Planets-Console/issues/394). Laying/scooping stay on [extended action families](https://github.com/SteveDraper/Planets-Console/issues/49); **ship-first near-solution**s on a **mine-score residual** are not those families ([Hygiene: this map vs the previous quality bar and implementation epic](https://github.com/SteveDraper/Planets-Console/issues/403)). Prior inventory on #49 shrinks to minerals/cash/locations. Per-location defense/fighters and fleet-histogram priors stay on #49. Post-limit PP is #364, not #49.

### 3.8 Product status persist and stream

Locked in [Inference product-status persist and stream contract](https://github.com/SteveDraper/Planets-Console/issues/360). **Persist / first-class `status` shipped** ([Implement inference admission skip and product-status persist](https://github.com/SteveDraper/Planets-Console/issues/366)). **Table-stream `complete` payload, BFF `displayStatus`, and SPA cell chrome shipped** ([Implement inference status stream and SPA cell chrome](https://github.com/SteveDraper/Planets-Console/issues/367)). **Export product `status` / leftover / `placeholders` shipped** ([Scores analytic exports](https://github.com/SteveDraper/Planets-Console/issues/97)). **Non-empty `placeholders[]` shipped** ([Implement unknown military ship and residual freighter placeholders](https://github.com/SteveDraper/Planets-Console/issues/369)). **Ship-first near-solutions on residual rows** persist half shipped ([Implement ship-first overshoot constraint and residual persist](https://github.com/SteveDraper/Planets-Console/issues/413)). **`uncharacterized_roster` persist/stream/export shipped** ([Persist, stream, and export uncharacterized roster](https://github.com/SteveDraper/Planets-Console/issues/489)). **Stream events and SPA chrome shipped** ([Implement ship-first residual stream and SPA chrome](https://github.com/SteveDraper/Planets-Console/issues/415)).

**Wire `status`** is first-class (same field as today). The player-facing contracts:

| Product | `status` |
|---------|----------|
| Exact (including **ship departure** / **trade** / **acquired ship**) | `exact` |
| **Uncharacterized roster** ([§3.12](#312-pinned-vs-uncharacterized-departure); chrome shipped #491) | `uncharacterized_roster` |
| **Inference moderate residual** | `moderate_residual` |
| **Mine-score residual** | `mine_score_residual` |
| No-solution after a search we meant to finish | `no_exact_solution` |
| **Inference admission skip** | Per-reason: `viewpoint_owner`, `dead`, `full_alliance`, `horwasp`, `no_prior_turn`, `player_not_found` |

"Intractable residual" is informal for `no_exact_solution`, not a distinct status. **Stealth Mode** is **build inference availability**, not a row status. `invalid_problem`, `solver_error`, `time_limited`, `stopped`, `paused`, `pending`, `fetch_error` stay as today. Junk-exact, long unsat, and catalog hole stay named diagnostics; junk-exact remains `exact` chrome.

**Persist.** `exact` / `no_exact_solution` / `moderate_residual` / `mine_score_residual` / `uncharacterized_roster` join functional persist. Skip statuses join fallback-complete with `no_prior_turn` / `player_not_found` (and existing `invalid_problem` / `solver_error`). All of those close fleet turn evidence. Do not persist `fetch_error`, in-progress, or `paused`. **Mine-residual sticky prior** is derived from the prior host-turn persisted row (`status === mine_score_residual`), including when that row holds **ship-first near-solution**s; no parallel sticky flag. `uncharacterized_roster` does **not** start sticky. Cleared when the persisted row is `exact` (leftover within partition slack). Current-turn owner fields with `units > 0` skip leftover-0, so sticky cannot clear that turn ([§3.10](#310-ship-first-overshoot-constraint)). ADR 0002 write gate includes `uncharacterized_roster` ([#489](https://github.com/SteveDraper/Planets-Console/issues/489)).

**Functional payload.** Residual shapes:

- Leftover within partition slack is `exact` (existing exact payload; leftover field omitted) -- only when this turn's viewpoint-RST has no owner field with `units > 0`.
- **Mine-score residual** with a non-empty **ship-first near-solution** list: same `solutions[]` wire as exact (rank weight, actions, ship-builds, `militaryScoreArithmetic`) plus Core **ship-first family tag** per solution; `solutionCount = N`; `placeholders []`; `unexplainedMilitaryDelta2x` = rank-1 overshoot `explained - observed` (2x units). No per-solution leftover field -- arithmetic already has explained vs observed.
- Empty-list **mine-score residual**, **inference moderate residual**, and `no_exact_solution`: `solutions[]` empty; `placeholders[]` is the §3.6 collection (**unknown military ship** hull `-1` with per-unit military bounds; observation-derived **generic freighter combo** hull `0`); leftover on the row is a **point leftover** (today's observation delta, not explained-minus-observed).
- **Uncharacterized roster** ([§3.12](#312-pinned-vs-uncharacterized-departure)): `solutions[]` empty; `placeholders[]` includes **placeholder departure**s (+count builds still §3.6); **lattice signature**s on a sibling collection; leftover is **unknown-loss leftover** (point or bound). Not mine sticky.

**Donor fields** ([§3.7](#37-ship-departure-trade-and-acquired-ship)), in persist, stream `complete` and export:

- `donorLedgers[]` on the row: one `{playerId, status, unpricedWarships, inferredWarships}` per warship donor. `[]` means the row had no warship donor or can take no arrival. It is absent when the row was not evaluated (solved before it recorded its donors, refused, or stopped before a catalog existed) and while the row is still being solved.
- `donorRecords[]` on a warship arrival action: one `{recordId, total2x}` per donor fleet record that can explain the arrival, where `total2x` is the whole arrival's military when that record takes part. Entries whose `total2x` equals the arrival's line item are the ships behind it; the others are equally good alternatives. It is absent for an arrival on its envelope. When several ships arrived, two listed records need not fit together. A donor's ledger can be rebuilt after the row is stored, so a consumer skips an id it cannot find.

Neither field is shown in the SPA.

Skip: status + summary only. Band residual and named compute failures stay diagnostics (wire/live-only). **Inference moderate residual** and `no_exact_solution` do not carry user-facing near-solutions.

**Stream.** Incremental `solution` events remain leftover-0 / `exact` only (full held top-K, as today). Overshooting **ship-first near-solution** lists do not emit `solution` events; they ride on terminal `complete` with `status` `mine_score_residual` (and persist replay of that `complete`). Empty-list residual / skip / `no_exact_solution` / `uncharacterized_roster` terminals still emit one `complete` with that functional payload and `solutionCount` 0. No `solution` event for placeholders or **lattice signature**s. Fleet and MCP read persist/export, not this NDJSON stream. Option-set / id-constraint mapping for **unknown military ship** stays unspecified.

**Export.** `$.meta.searchStatus` stays lifecycle-only (`complete` for these terminals). Product `status`, leftover (point or **unknown-loss leftover**), `placeholders`, and **lattice signature**s are siblings of `$.solutions`. `$.solutions` may be non-empty on `mine_score_residual`. Shipped by [Scores analytic exports](https://github.com/SteveDraper/Planets-Console/issues/97); tagged leftover and `uncharacterized_roster` persist/stream/export shipped [#489](https://github.com/SteveDraper/Planets-Console/issues/489). Export precedence is unchanged.

**SPA chrome** (not modal layout). BFF `displayStatus` stays `mine_score_residual` when `status` is that value (does not flip to `success` because `solutionCount > 0`). Skip: muted cell, tooltip, no modal. Exact: green solid N. Complete **mine-score residual** with **N > 0**: the same **inference solution count indicator** in blue (probable build first; leftover secondary -- tooltip / accessible name, not a second numeral). When the list mixes **mine-overshoot** and **ammo-top-up**, tooltip/aria names the mix and still quotes rank-1 leftover. Empty-list **mine-score residual** and **inference moderate residual**: distinct residual markers + leftover size. `no_exact_solution` keeps the red X. **Uncharacterized roster** ([#491](https://github.com/SteveDraper/Planets-Console/issues/491) shipped): BFF `displayStatus` `uncharacterized_roster` (not `success`, not skipped, not red-X `failure`); cell is a distinct non-exact marker plus leftover; bound leftover shows as a lower bound (`≥N`) whose tooltip/aria names unknown lost-ship contribution; click opens the existing **inference solution detail modal** with empty `solutions[]`, **placeholder departure**s, **lattice signature**s without `objectiveValue` / plausibility, and point vs bound leftover. Do not silently reuse `exact` or render a bound as a point leftover. Ranked-list click path is unchanged: one weight-ordered list + explained-vs-observed mismatch when **N > 0**; **ship-first family tag** chip on each header; mixed-list subtitle when both families are present; summary when the list is empty. Do not design a new modal, split N, family sections, or leftover-on-cell beside N. Family tag / **ship-first stratified hold**: [§3.11](#311-ship-first-family-tag-and-stratified-hold).

### 3.9 Worthwhile remainder bound

Locked in [Remainder bound percentile and turn partitioning](https://github.com/SteveDraper/Planets-Console/issues/399). Arithmetic: [Mine-stock to leftover military arithmetic](https://github.com/SteveDraper/Planets-Console/issues/397). Asset grain: [Mine-stock prior mining surface](https://github.com/SteveDraper/Planets-Console/issues/396) / [Collect mine-stock histograms from finished games](https://github.com/SteveDraper/Planets-Console/issues/398). Map: [#394](https://github.com/SteveDraper/Planets-Console/issues/394). **Loader and solve-time bound shipped** ([Implement worthwhile remainder bound](https://github.com/SteveDraper/Planets-Console/issues/412)). **CP-SAT overshoot window shipped** ([Implement ship-first overshoot constraint and residual persist](https://github.com/SteveDraper/Planets-Console/issues/413)).

In the **mine-contaminated regime**, a **ship-first near-solution** is feasible only when overshoot leftover satisfies `slack < leftover_2x <= floor(worthwhile remainder bound)` in solver 2x (`leftover_2x = explained - observed`). Leftover within partition slack is `exact` only with no current-turn owner field (`units > 0`); with those fields leftover 0 is not produced ([§3.10](#310-ship-first-overshoot-constraint)). Rank by **inference solution rank weight**; leftover is a post-collection tie-break and this hard cap, not the CP-SAT objective. In-regime K-membership is **ship-first stratified hold** ([§3.11](#311-ship-first-family-tag-and-stratified-hold)). The cap is not **inference score band** and not a ranking-only penalty. Integerize the real bound once at the constraint: `cap_2x = floor(bound)`. If `cap_2x <= slack`, the overshoot window is empty.

**Empirical cell (exact host turn, no 10-turn lookup band).** Category file × race × host turn on the **mine-stock prior**. Drop empty-stock `0:` from the percentile. Take p90 of `totalUnits` and p90 of `fieldCount` independently, convert that pair with equal-split default decay (`round(0.95x) - 1` per implied field, `54L/100` 2x). Do not re-mine a leftover histogram. Do not race-pool. Do not use **inference ship-limit band**.

**Remainder-bound turn mixture.** Let `n_total` be owner-turns in the cell (including empty stock) and `n0 = 20`. Empirical leftover is the cell p90 above, or **0** when there are no positive-stock samples. Mixed leftover is `w * empirical + (1-w) * interp(T)` with `w = n_total / (n_total + n0)`. `interp(T)` is a same-race isotonic (non-decreasing) series of leftover 2x vs host turn, weighted by `n_total`; beyond the last knot, hold that value (do not extrapolate the superlinear tail). A cell with `n_total = 0` is 100% interpolant. This is the sparse-cell policy: no refuse-a-bound, no race pooling, no mine-time turn-banding.

**Observed-stock floor.** `bound = max(mixed, observed)`. `observed` is exact per-field default decay of this scoreboard turn's viewpoint-RST owner fields with `units > 0` (sizes are on the RST; do not equal-split observed totals). No visible owner fields → floor 0 (prior stands). This **floors** the cap when early laying beats a p90 of 0. It does **not** tighten (`min` with visible units): fogged other-player RSTs would collapse the cap. Not window-max over the entry-(i) N-turn window. The same current-turn fields skip leftover-0 exact ([§3.10](#310-ship-first-overshoot-constraint)).

Sweep, scoop, and mutual-elim leftover above decay of stock stays unmodeled: overshoot past the bound yields an empty near-solve list, not a larger percentile. Two-threshold worthwhile policy remains not-yet-specified on #394.

### 3.10 Ship-first overshoot constraint

Locked in [Near-solve overshoot constraint vs inference score band](https://github.com/SteveDraper/Planets-Console/issues/401). Prefix: [Ship-first near-solve prefix on the current ladder](https://github.com/SteveDraper/Planets-Console/issues/395). Cap: [§3.9](#39-worthwhile-remainder-bound) / [#399](https://github.com/SteveDraper/Planets-Console/issues/399). Persist leftover: [§3.8](#38-product-status-persist-and-stream) / [#402](https://github.com/SteveDraper/Planets-Console/issues/402). Map: [#394](https://github.com/SteveDraper/Planets-Console/issues/394). **Shipped** ([Implement ship-first overshoot constraint and residual persist](https://github.com/SteveDraper/Planets-Console/issues/413)). Stream/SPA chrome shipped ([Implement ship-first residual stream and SPA chrome](https://github.com/SteveDraper/Planets-Console/issues/415)).

In-regime military score on the ship-first prefix is a new constraint identity, not **inference score band** and not widened `military_partition_slack_2x`. Production observations always carry slack `1` (half-point rounding); the shipped CP-SAT adder applies two-sided `±slack` before `alpha`, so band retry is shadowed in production. Do not reuse that slot.

**Window.** Warship and freighter stay equalities. Military:

```text
observed + slack < explained <= observed + cap_2x
```

with `leftover_2x = explained - observed` and `cap_2x = floor(worthwhile remainder bound)`. Exact iff `matchesObserved` (`|explained - observed| <= slack`). Near-solutions require leftover strictly above slack. Do not add slack on top of the cap. Empty-list residual leftover stays today's observation delta; a non-empty ship-first list stores rank-1 raw overshoot.

**Current-turn owner fields** (`units > 0` on this scoreboard turn's viewpoint-RST -- same evidence as **observed-stock floor**, not the N-turn window, not sticky-only, not the 1000-unit gate): skip the exact pass. Leftover 0 is not a legal outcome; sticky cannot clear. Fogged absence does not undermine leftover-0.

**No current-turn owner fields:** leftover-0 on the prefix preempts. Exact (`±slack`) first; if any leftover-0 is held, status is `exact` and overshoots are discarded. Overshoot only if that exact pass is unsat.

**Overlay.** Runtime overlay on each prefix step through the step flagged `endsShipFirstPrefix` (currently `admit_ship_torpedoes`), replacing band retry -- not a YAML `alpha` and not a new policy step. No current-turn fields: exact then overshoot-if-unsat. Current-turn fields: overshoot only. In-regime prefix never runs under-explain `alpha` retry and never emits band seeds. Out-of-regime cheap exact keeps exact-then-band as shipped.

**Search.** Same maximize **inference solution rank weight** + near-best band as exact. Leftover is post-sort only, not a CP-SAT objective term. In-regime K-eviction is **ship-first stratified hold** ([§3.11](#311-ship-first-family-tag-and-stratified-hold)), then the leftover closest to 0 among equal weight. Overshoot hits merge into the user-facing list; they are not **inference near-solution seed**s. If `cap_2x <= slack`, the overshoot window is empty (empty-list residual unless leftover-0 exact ran).

### 3.11 Ship-first family tag and stratified hold

Locked in [Belief-torp remainder cap against the worthwhile bound](https://github.com/SteveDraper/Planets-Console/issues/400). Window: [§3.10](#310-ship-first-overshoot-constraint). Persist/chrome: [§3.8](#38-product-status-persist-and-stream) / [#402](https://github.com/SteveDraper/Planets-Console/issues/402). Map: [#394](https://github.com/SteveDraper/Planets-Console/issues/394). **Shipped** ([Implement ship-first family tag and stratified hold](https://github.com/SteveDraper/Planets-Console/issues/414)). SPA chips / mixed tooltip / modal subtitle shipped ([Implement ship-first residual stream and SPA chrome](https://github.com/SteveDraper/Planets-Console/issues/415)).

Belief-set torps stay on the prefix catalog (YAML `ship_torps_per_type: 40` and diversity cap 2 unchanged). There is **no** extra hard torp-military fraction of the **worthwhile remainder bound**: an **ammo-top-up near-solution** *is* torps closing that solution's gap. The standing preference is coexistence in **inference merged top-K**, not deleting that family.

**Family tag (structural, Core-owned).** On each feasible **ship-first near-solution**, non-torp military is everything except `ship_torps_loaded_*` (ship builds, decrease / pairing / **acquired ship**, other prefix aggregates). An acquired warship counts at its stored total ([§3.7](#37-ship-departure-trade-and-acquired-ship)), also when its catalog military is an envelope. Compare in solver 2x:

- `non_torp > observed + slack` → **mine-overshoot near-solution** (`mine_overshoot`). Leftover is unmodeled mine decrease; modest torps may still appear and only inflate leftover.
- `non_torp <= observed + slack` and belief torps lift the total into the overshoot window → **ammo-top-up near-solution** (`ammo_top_up`). Still `explained > observed + slack`, not under-explain vs observed.

No ternary mixed family. No leftover-fraction classifier. Tag omitted on leftover-0 exact. Wire field on each in-regime solution: `shipFirstFamily`. SPA chips and tooltip read that field; they do not re-derive it.

**Stratified hold.** Default K = 20. When both families have at least one hit: floor **3** per family (or every hit if that family has fewer than 3); remaining slots by rank weight, then by the leftover closest to 0 (its absolute value: an answer of the incoming-warship floor, [§3.7](#37-ship-departure-trade-and-acquired-ship), can leave a negative one); never evict below the floor while the other family is over it. The final list of the row is sorted by the same key, and equal keys keep the order in which they were held. When only one family is feasible, that family may fill all K (no empty-family padding). Exact leftover-0 top-K stays weight-only eviction.

**Chrome.** Cell stays one blue **N** ([#402](https://github.com/SteveDraper/Planets-Console/issues/402)). Mixed-list tooltip/aria names both families and still quotes rank-1 leftover. Modal stays one weight-ordered list (not sections or tabs). Each ship-first header includes a family chip (`Mine leftover` / `Ammo top-up`). Mixed-list subtitle when both families are present; omit the subtitle when the held list is one family. Rank-1 row leftover is unchanged.

### 3.12 Pinned vs uncharacterized departure

Locked in [Pinned vs uncharacterized departure: design (docs only)](https://github.com/SteveDraper/Planets-Console/issues/483) (**design only**). Implementation follow-ons: pin [#486](https://github.com/SteveDraper/Planets-Console/issues/486) (shipped), SAT admission [#487](https://github.com/SteveDraper/Planets-Console/issues/487) (shipped), emit [#488](https://github.com/SteveDraper/Planets-Console/issues/488) (shipped), persist [#489](https://github.com/SteveDraper/Planets-Console/issues/489) (shipped), fleet [#490](https://github.com/SteveDraper/Planets-Console/issues/490) (shipped), chrome [#491](https://github.com/SteveDraper/Planets-Console/issues/491) (shipped). Combat / explosion report extras: [#485](https://github.com/SteveDraper/Planets-Console/issues/485). Unique-fill persist is not a **departure pin** and does not open replacement catalog width.

Fog-of-war departures are usually a class count plus a military delta, not a hull. Exact-solving that with a construction catalog is spurious independently of SAT cost. Two current failure modes are the same mistake in opposite directions: unpriced warships collapse replacement capacity to 0; a last-turn `scores.inference` unique-fill opens the full replacement catalog. Unique-fill is not a **departure pin**.

**Row lattice.** `RowLattice` (`public_scoreboard_pairing.py`) is the one home of a scoreboard row's count facts: its class columns, the **trade**s pairing matched, and its idle-dock / dock-cap `TransferBudget`. It assumes the minimal lattice -- no departure beyond the trade and `excess_out`. Not a walk of **prior-fleet decrease candidate**s.

- **Visible departures** of a class are its raw column drop (`max(0, -shipchange)` or `max(0, -freighterchange)`). Under a **trade** the raw columns hide an arrival, so no drop counts as visible.
- **Hidden departures** `H` are the `excess_out` the visible departures do not cover, floored at 0. Their class is never known when `H > 0`: with `k` idle-dock builds on a non-trade row, `H = max(0, k − max(0, shipchange) − max(0, freighterchange))`, and the builds can split between the classes so that any number from 0 to `H` of the hidden departures are warships. A row's own columns never pin that class. `H > 0` implies `k` is known.
- **Forced arrivals** `A = max(0, rise − M)` are the ships that must have arrived. The rise is the sum of the rising columns, whatever the other column lost, and `M` is the most builds: `k` when known, else the starbase count. At most `min(r, A)` of them are of a class that rose by `r`, and at least `max(0, A − rise of the other class)`. Under a **trade** `A = 0`, because the rise is the traded ship.
- **Possible arrivals** are the ships that can have arrived: the same count with the fewest builds (`k` when known, else 0). They equal the forced arrivals when `k` is known, and only pairing reads them (§3.7).
- The class split of the forced arrivals is known exactly when each class's least equals its most: one column rises, or every rise is an arrival (`A` = the whole rise).
- Two facts refuse military SAT: an **unknown-class departure** (`H > 0`) and an **unknown-class arrival** (forced arrivals whose class split is not known). So +2/-1 with no build is admitted, subject to its **departure pin**s, and so is +1/+1 with no build; +1/+1 with one build is refused.

**Fleet alibi cull (before pin and catalog).** Drop prior-ledger rows whose **known `shipId`** appears in this-turn viewpoint `TurnInfo.ships` still owned by that player. Scores at T cannot wait on fleet@T. Un-id'd inferred rows cannot be alibied. Hull-only match is not v1. The same cull sets departure capacity (§3.7). On a flat warship column it removes loss+replace when every prior warship is still seen; on a flat freighter column it changes no score, because losing and replacing a freighter moves no military.

**Departure pin (per class).** After alibi, remainders `R`, class drop `D`. Checked in this order:

- **Count-short** if `R` has fewer rows than ships that must have departed, whatever their specs. That number is `D`, or one warship when the row matched a same-class swap (a **trade** with both columns flat), whose departure no column shows. Every row of the class counts, priced or not. A swap counts only when a prior fleet was loaded, even an empty one. With none loaded (turn 1, the first reliable turn of an accelerated start, a prior ledger that is missing or not final) the fleet is unknown, so nothing shows that no warship could have left: the swap is not count-short and the row solves with no swap action. A column drop still is count-short then, because no prior ship is known to meet it. Accelerated window evidence is not a loaded fleet.
- No pin when `D = 0`. A swap with enough warships is therefore not pinned: the ship swapped out is not identified, so no record is named for fleet@T.
- Fail if any row in `R` lacks **known spec** (RST / later collapse already on the ledger -- not option-set unique-fill, not envelope-only).
- `|R| == D` and every remainder has known spec: **exact-set pin** (mixed hulls allowed). Those record ids are named for fleet@T.
- `|R| > D` and every remainder has known spec **and** they share hull+mounts: **spec-only pin** (military determined, ids not named). Do not retire fleet rows.
- `|R| > D` with mixed specs: fail.

`extras` (combat / explosion / VCR) is [#485](https://github.com/SteveDraper/Planets-Console/issues/485), not v1.

**SAT admission.** Refuse the entire military SAT only when either class is count-short, when a warship drop has a failed pin, or when the **row lattice** has an unknown-class departure or arrival. A count-short class refuses even when it is **true-freighter**: too few of its prior ships can have left to meet the class count, and no unnamed departure is added to make up the number. The refused result's diagnostics give the `reason`: `departure_count_short`, or `unpinned_military_departure` for the other refusals. A **gift** whose class split is not known needs no rule of its own: its donor either has a hidden departure, or drops in both columns and each drop is judged by its own pin. A **true-freighter** drop with enough prior rows but a failed pin does not refuse SAT, including a visible freighter drop that covers an idle-dock budget's `excess_out` (no hidden departure). No hull catalog, fighters, posts, ammo, or departure envelope as solver slack on a refused row. Planet/SB deltas stay observation. On an accelerated row (§3.3) each segment is admitted or refused alone: a refused window does not refuse the reported host turn, which solves like one after any window that holds no solutions.

**Case 1 (pin holds on every military-moving class).** SAT as §3.7: priced **ship departure** / **trade** / **acquired ship**. Exact-set pin: scores persist names record ids plus `lost` vs `traded`. Only a **trade** match persists `traded`, with its counterparty; every other pinned departure persists `lost`, and the players that may have received it are the row's **departure receiver**s; fleet@T retires those **fleet ship record**s. When the same turn's ships show a pinned record's known ship id under another player, fleet retires it `traded` to that player, whatever the pin says ([design-fleet-analytic.md](design-fleet-analytic.md) §4.8). Spec-only pin does not retire anyone (**fleet count discrepancy** / **fleet possibly lost** stay fleet's job).

**Case 2 (SAT refused).** Status **uncharacterized roster**. `solutions[]` empty. No `tier_solve` military catalog. Do not start **mine-residual sticky prior**. Close the count / PP lattice by emit:

- **Placeholder departure** on `placeholders[]`: class warship|freighter, one per class with a visible departure, `count` = that class's drop. None on a trade row. It names no player: the row's **departure receiver**s are row-level, as on exact rows. Hidden departures are never put on a class here. Sign lives in the type, not hull `-1`.
- Hidden **builds** reuse +count **unknown military ship** / **generic freighter combo**.
- No per-unit military envelope on the departure placeholder (would become a next-turn decrease candidate).
- **Lattice signature**s (sibling of `solutions[]`): whenever the row has hidden departures (`H > 0`), emit **both** warship and freighter pairs (build + departure) as alternatives. Build count and departure count are both `H`: the other builds are the +count placeholders, so on a non-trade row the placeholders, the visible departures and either signature together reproduce both class columns and the build count. The two pairs are the extreme splits; for `H ≥ 2` mixed splits also fit. Not SAT-ranked, not `solution` stream events, not fake `objectiveValue`.
- Leftover is **unknown-loss leftover** (below).

**Unknown-loss leftover (persist, stream, export, chrome).** Sum type, not a display envelope on the placeholder:

- `point` -- today's `unexplainedMilitaryDelta2x` (SAT admitted: pinned military-moving classes, or a freighter-only failed pin).
- `unknown_loss_bound` -- `lowerBound2x = max(0, observed_drop_2x − max_possible_lost_construction_2x)`. The max is the sum of the highest construction maxes, one for each departure that could be a warship: the warships that must have departed (as in **count-short**) plus `H`. The prior rows that could be one are those left after the **fleet alibi cull**, except freighters; a row of unknown class stays in. Each counts at its own envelope max. A row with no envelope counts at the race warship construction max, and so does each departure beyond the rows that remain. Interpretable as a lower bound on actual unexplained military (includes unknown lost-ship contribution). A 0 bound with this tag is still not a point leftover.

**Occupancy.** An `uncharacterized_roster` persist must not unique-fill into next turn's replacement catalog. **Placeholder departure**s are not ingested as **fleet inferred acquisition**s.

**SPA chrome** shipped [#491](https://github.com/SteveDraper/Planets-Console/issues/491): must not reuse `exact`, must not render a bound as a point leftover, must surface lattice signatures without plausibility ranking. Design-doc names the wire.

**Tests (implementation follow-ons, not this design PR).** Table-driven row lattice (class deltas x build count, against an enumeration of the build splits) and pin/fail (alibi, count-short, same-class swap, exact-set, spec-only, unique-fill is not a pin, unpinned sibling fails). Lattice emit (net -1 warship, idle-dock 0-build +1 PP with both class signatures, a drop with a **departure receiver**). Unique-fill persist combo does not pin. Case 1 still SAT when fields are RST-known. Do not replay 683364 combo counts as assertions. SAT admission tests (#487) replace the #482 unique-fill catalog-width lock.

---

## 4. Problem formulation

For one player and one scoreboard observation (see section 3.3 when accelerated start applies), define candidate actions in **two layers**:

1. **Aggregate actions** -- flat integer variables for defense posts, starbase fighters, ship ammo loading, fighter transfers, and similar location-agnostic effects.
2. **Ship build combos** -- sparse integer variables for `(hull, engine, beam?, torp?, beam_count, launcher_count)` configurations. See [design-military-score-build-inference-implementation.md](design-military-score-build-inference-implementation.md) section 8.

Each aggregate action or ship build combo has:

- a scaled military-score delta,
- a warship-count delta,
- a freighter-count delta,
- a priority-point delta,
- a starbase build-slot usage,
- optional resource or inventory effects for later phases,
- a heuristic log-probability contribution.

The solver chooses non-negative integer counts subject to hard constraints summed over **both** layers:

```text
sum(action.score_delta_2x * count) == observation.military_delta_2x
sum(action.warship_delta * count) == observation.warship_delta
sum(action.freighter_delta * count) == observation.freighter_delta
sum(action.priority_delta * count) == observation.priority_point_delta
sum(action.build_slot_usage * count) <= starbases_owned
```

(`observation.*` is built from adjacent score rows in the normal case, or from accelerated-start rules on the first reliable row; see section 3.3.)

Additional constraints depend on the queue and ship-limit state. Before the ship limit, the build-slot constraint dominates. **Priority-point equality is diagnostic-only in the initial model** until production-queue semantics (standard vs priority build) are encoded per ship-build combo.

The objective is not simply "minimize score error"; score equality is a hard constraint for the initial model. Among feasible solutions, rank by heuristic probability:

```text
maximize sum(action.log_probability * count) + explanation_adjustments
```

Probability heuristics should be isolated from legality. If a low-probability explanation is the only feasible solution, it should still appear.

---

## 5. Candidate algorithms

### 5.1 Integer programming / CP-SAT

Model each candidate action as an integer variable and solve the linear constraints exactly. Use the objective for probability ranking, and ask for top-K feasible solutions.

**Pros**

- Directly matches the integer-constrained formulation.
- Cleanly separates hard constraints from ranking heuristics.
- Easy to add new action families, upper bounds, and prior-knowledge constraints.
- Mature solvers can prune large search spaces far better than brute force.
- Unsatisfiable cases produce useful diagnostics: which constraints conflict or how much residual score remains if relaxed.

**Cons**

- Adds a solver dependency and a modeling layer.
- Top-K enumeration needs care because many solutions can differ only by small ammo or defense changes.
- Solver behavior can feel opaque unless explanations and diagnostics are designed well.

**Fit:** Best default approach. CP-SAT is especially attractive because all variables are integer and constraints are linear after score scaling.

### 5.2 Domain-specific branch-and-bound

Search over action families in a fixed order, pruning branches by remaining score, count deltas, priority points, starbase slots, and probability bound.

**Pros**

- No solver dependency.
- Easy to encode domain-specific pruning and explanation ordering.
- Can stream partial results and stop after enough high-quality solutions.
- Transparent when debugging a single player's inference.

**Cons**

- More bespoke algorithm code to maintain.
- Extension pressure can make pruning logic complicated.
- Harder to guarantee good performance across all game states.
- Top-K correctness depends on careful bound design.

**Fit:** Good fallback or solver-independent implementation, but more fragile as constraints grow.

### 5.3 Multiple-choice knapsack / dynamic programming

Treat each build slot or action group as a knapsack choice, with dimensions for scaled score, ship deltas, freighter deltas, and priority points.

**Pros**

- Deterministic and exact within bounded dimensions.
- Can be fast when score deltas and build slots are small.
- Naturally returns counts or ways to reach a target delta.

**Cons**

- Multi-dimensional state can explode quickly.
- Less natural for unbounded ammo, defense posts, and transfer actions.
- Hard to express later constraints such as prior inventory or per-planet ownership changes.

**Fit:** Useful as a subroutine for bounded ship-build combinations, not as the whole architecture.

### 5.4 Meet-in-the-middle enumeration

Split candidate actions into groups, enumerate partial sums for each group, and join compatible partials.

**Pros**

- Exact for bounded action sets.
- Often much faster than naive enumeration.
- Good for combining ship-build possibilities with non-ship score adjustments.

**Cons**

- Requires tight bounds before enumeration.
- Memory can grow quickly with several constraint dimensions.
- Awkward for top-K ranking unless partial states keep probability summaries and backpointers.

**Fit:** Useful optimization inside a branch-and-bound or custom exact solver.

### 5.5 Best-first / A* top-K search

Explore partial explanations by descending optimistic probability, using admissible bounds to avoid lower-quality branches.

**Pros**

- Produces the most plausible explanations early.
- Can stop once the UI has enough explanations.
- Works well when good heuristics exist.

**Cons**

- Requires an admissible or at least conservative upper bound to avoid missing better solutions.
- Still needs strong feasibility pruning to avoid large open sets.
- More complex than CP-SAT for the same hard constraints.

**Fit:** Attractive for a later ranking layer or custom solver, but not the simplest first implementation.

### 5.6 Bayesian or factor-graph inference

Represent builds, ammo, defenses, transfers, and observed deltas as random variables, then infer posterior probabilities.

**Pros**

- Conceptually matches "several explanations with probabilities."
- Can incorporate soft evidence from previous turns, race tendencies, visible economy, and known fleet composition.
- Handles uncertainty explicitly.

**Cons**

- Exact inference is still hard; practical methods become approximate or solver-backed.
- Requires calibrated priors to avoid false confidence.
- More difficult to explain to users than a constrained solution list.

**Fit:** Good long-term framing for probability calibration, but too heavy as the initial solving mechanism.

### 5.7 Genetic algorithms

Evolve candidate explanations and score them by constraint fit and probability.

**Pros**

- Simple to prototype for very large spaces.
- Can find plausible approximate explanations when exact modeling is incomplete.

**Cons**

- No guarantee of feasibility or completeness.
- Poor fit for equality constraints where exact score and count deltas matter.
- Reproducibility and user trust are weak unless heavily constrained.

**Fit:** Not recommended for the first version.

### 5.8 Simulated annealing

Randomly walk the explanation space, sometimes accepting worse moves to escape local optima.

**Pros**

- Can explore rough probability landscapes with little solver infrastructure.
- Useful for stress-testing heuristic objectives.

**Cons**

- Approximate, stochastic, and hard to explain.
- May miss exact feasible solutions.
- Requires tuning schedules and move operators.

**Fit:** Not recommended for the first version.

### 5.9 SAT / SMT

Encode action counts and constraints into a satisfiability or SMT solver, optionally optimizing with repeated calls.

**Pros**

- Precise hard-constraint reasoning.
- Unsat cores can help diagnose impossible observations.
- SMT handles richer constraints than linear integer programming if needed.

**Cons**

- Linear integer optimization is the natural shape here; SMT adds complexity without much initial benefit.
- Optimization and top-K enumeration can be less straightforward than CP-SAT.

**Fit:** Consider if later constraints become non-linear or highly logical.

### 5.10 Column generation

Generate only promising composite actions, solve a restricted master problem, then add columns that can improve the explanation set.

**Pros**

- Scales when the full action catalog is huge.
- Separates "generate possible builds" from "fit observed deltas."

**Cons**

- More architecture than the initial problem needs.
- Harder to debug and test.

**Fit:** A later scaling technique if tiered combo generation is still too slow after Phase 1G.

---

## 6. Recommended approach

Use a hybrid exact-plus-ranking architecture:

1. **Build a two-layer catalog** for the player and turn: aggregate actions (defense, ammo load, transfers) plus **ship build combos** from eligible hulls and components. Use **tiered widening** when a narrow combo set is INFEASIBLE; jump tiers when `activeengines` / `activebeams` / `activetorps` are empty. Early tiers use beam/launcher counts of `0` or full slot fill; partial slot counts are a later tier (niche builds).
2. **Apply cheap bounds before solving.** Drop actions whose score contribution cannot fit the residual, whose ship class cannot match count deltas, or whose priority-point behavior is impossible for the ship-limit state.
3. **Solve hard constraints with CP-SAT or an integer-programming adapter.** Treat exact score, ship-count, and freighter-count as mandatory; treat priority-point fit as diagnostic until the queue model is added. Enforce starbase build-slot limits.
4. **Enumerate top-K feasible solutions.** Use no-good cuts over both aggregate and combo variables. Score-equivalent combos may share solver variables for feasibility, but distinct labels/weights should still yield distinct ranked explanations when probabilities differ.
5. **Rank by heuristic log-probability.** Prefer common builds, race-appropriate hulls, and plausible ammo loads. Keep the heuristic model separate from hard constraints.
6. **Return ambiguity deliberately.** Show several explanations when they are close in probability, and report when no exact explanation exists under the current scope and tier.

The solver interface should hide the concrete backend:

```text
InferenceProblem -> [AggregateActions + ShipBuildCombos] -> ConstraintSolver -> FeasibleExplanation[] -> Ranker
```

This keeps the first implementation independent of whether the backend is CP-SAT, another integer-programming solver, or a domain-specific branch-and-bound fallback.

---

## 7. Extensibility

The design should grow by adding action families and constraints:

- **Mine laying:** add minefield-score actions with negative torpedo inventory and positive minefield score (out of this quality bar; **mine-score residual**).
- **Ship trades, captures, and losses:** §3.7 (shipped, #370). Per-row **public scoreboard pairing** plus **prior-fleet decrease candidate**s; not a joint multi-player CP-SAT.
- **Planet losses:** add negative planet defense-post score and planet-count changes (out of this quality bar).
- **Starbase losses:** add negative base fighter and defense score, plus starbase-count changes (out of this quality bar).
- **Prior inventory:** minerals, cash, and locations remain deferred; departing ships are **prior-fleet decrease candidate**s (§3.7).
- **Resource feasibility:** add mineral, cash, supply, and tech-level constraints when enough data is known.
- **Post-limit PP:** [Post-limit PP accounting for military score build inference](https://github.com/SteveDraper/Planets-Console/issues/364). Pre-limit PQ/PPQ is **idle-dock PP equality** (§3.7).

The important rule is that every new phenomenon becomes either:

- a new candidate action with a contribution vector,
- a new hard constraint,
- a new prior probability term,
- or a diagnostic residual category.

It should not be embedded directly in the military-score equation.

---

## 8. Output shape

The inference engine should return a per-player list of explanations that can enrich the existing scoreboard analytic:

- observed deltas,
- constraints used,
- status: exact, no-exact-solution, stopped (implicit cancel on the SPA stream, such as disabling build inference, #71), or skipped (`exact-with-deferred-risk` reserved for deferred-effect modeling in #49); `time_limited` remains on the batch / corpus path,
- ranked explanations (leftover-0 exact in user-facing top-K; **ship-first near-solution**s on **mine-score residual** also user-facing -- [§3.8](#38-product-status-persist-and-stream); band-feasible **inference near-solution seed**s from tier search stay internal -- section 8.5.5 of implementation doc),
- explanation probability or score,
- action breakdown,
- residuals in diagnostics when the full policy ladder yields zero exact solutions (band retry best miss),
- warnings about ignored deferred effects,
- a compact summary suitable for a scoreboard cell.

The user-facing feature should be an optional capability of the existing Scores analytic rather than a separate analytic. When enabled, the scoreboard adds an inference column with row-level status: an **inference solution count indicator** -- an outlined badge with **N** = held top-K size (green for exact; blue for complete **mine-score residual** with **ship-first near-solution**s). While search is in flight and **N = 0**, the badge shows a dashed-border **0** with an in-progress animation (same count-badge chrome, not a separate hourglass icon); when **N > 0** on the exact path, the border is solid and the count rises toward K. Overshooting ship-first lists do not appear mid-search (no in-flight `solution` events). Paused chrome when **inference global pause** is active; red cross when the row completes naturally with no exact explanation or on solver failure; empty-list residual keeps marker + leftover. The column header hosts the global pause control. Hover text should summarize the result (for blue N: count first, leftover second). Clicking the badge opens the **inference solution detail modal** with ranked held explanations: per-solution icon tables, plausibility headers, and military-score reconciliation. See [design-military-score-inference-solution-modal.md](design-military-score-inference-solution-modal.md).

**Analytic freshness** sits beside that status control and does not replace `displayStatus`. Copy, placement, and the turn-load gap are [design-fleet-analytic.md](design-fleet-analytic.md) §8.4.

**Streaming (#71):** the SPA opens one multiplexed **inference table stream** for all scoreboard rows on the current scope; each leftover-0 `solution` event carries the full held top-K for one row (dashed-zero badge transitions to solid count when **N** becomes 1; the badge and modal grow while search continues). Overshooting **ship-first near-solution** lists do not use `solution` events -- they arrive on terminal `complete` ([§3.8](#38-product-status-persist-and-stream)). **Inference global pause** freezes all rows without losing partial held top-K **while the stream stays open**; resume via the column header. **Stream disconnect** is detach-only: clears server-side pause when the closing stream still owns the scope (a superseded stream leaves the newer stream's pause alone), keeps a row shell `DETACHED` only while the scope's ladder stamp names it (a mid-ladder row that may resume, be handed over or persist late) and retires every other row shell, and leaves in-flight solve tokens alone; reconnect replays durable **scores inference row persistence** and only recalculates rows that lack a valid persisted terminal. A thin **inference row scheduler** (orchestrator stream adapter) submits `tier_solve` work through the process-wide **compute orchestrator** so quick-to-solve players are not blocked behind another row's deep ladder climb. SPA searches are open-ended (no row time budget). A turn or perspective change is not cancel either: the old stream detaches its own rows when it ends, so the walk you left keeps running. **Inference stream cancellation** (disable build inference, explicit cancel/recompute -- **not** disconnect, **not** a turn or perspective change) drops shells and the ladder stamps that name them, so a late persist is refused, and aborts orchestrator scopes. Ownership: [ADR 0006](adr/0006-table-stream-lifecycle-invariants.md). See [design-military-score-build-inference-implementation.md](design-military-score-build-inference-implementation.md) sections 7.4--7.5, Phase 1H, and section 8.5.4.

---

## 9. Validation strategy

Validation should start before any UI work:

- Unit-test the scaled score contribution for each component type.
- Use synthetic turn transitions with known builds and ammo changes.
- Test unsatisfiable cases, especially score deltas that require deferred minefield or loss effects.
- Test ambiguous cases where multiple hulls or ammo mixes fit the same score.
- Compare inferred explanations against real turn histories where the player's own builds are known.
- Track solver runtime per player; corpus and batch JSON retain per-case time limits after the SPA drops row budgets (#71).

The first implementation should prefer correct "unknown or ambiguous" output over overconfident guesses.

---

## 10. Design decisions

### Resolved

| Topic | Decision |
|-------|----------|
| Solver backend | OR-Tools CP-SAT in Core API (`design-military-score-build-inference-implementation.md`) |
| Buildable hulls | `activehulls` intersect race and turn catalogs; ignore `Hull.isbase` as a build filter |
| Build-time ammo | Not on ship combos; use aggregate `ship_fighters_added_total` and `ship_torps_loaded_*` |
| Beams vs tubes | May be omitted independently; same-type rule within each fitted component |
| Partial slot fills | Allowed; `{0, max}` counts in early tiers; intermediate counts in later tier (niche) |
| Ship build catalog shape | Factored combos (Phase 1G), not flat cross-product preset IDs |
| Catalog widening | Variable-length **inference search tier** ladder from YAML policy (#77); jump when `active*` lists are empty |
| Fine-grained slack | Deferred to higher policy steps via **tier aggregate allowlist** (planet/SB defense posts, ship torps); not always-on |
| Score band + seeding | Out-of-regime: exact-first per step; band retry when infeasible and `alpha > 0`; near-solutions seed next step only (max 5); final step `alpha = 0`. In-regime prefix: [§3.10](#310-ship-first-overshoot-constraint) overlay, no `alpha` retry, no seeds. |
| User-facing exact | Any policy step may contribute exact solutions to top-K; band results never shown directly |
| Policy overlay | **#78** cancelled; step-local widens (`includeComponentIds` for collision twins, #226) |
| Score-equivalent combos | Solver-side merge for feasibility; distinct top-K when probability differs |
| Priority points | Diagnostic-only except **idle-dock PP equality** (§3.7 / #359) on pre-limit PQ/PPQ lattice-gated rows. Post-limit: [#364](https://github.com/SteveDraper/Planets-Console/issues/364). |
| Fleet-informed ranking | **#87** torp admission + misalignment prior; **#156** component tech-gap prior; tunables in `fleetInferenceTuning` (tier policy YAML). Catalog filter widens are step-local (#226), not a parallel #78 overlay. Absent fleet overlay == empty belief set. |
| SPA streaming (#71) | One multiplexed **inference table stream** per shell scope |
| Cross-row scheduling (#71) | **Inference row scheduler**: thin orchestrator adapter; `tier_solve` via process-wide compute pool ([design-compute-orchestrator.md](design-compute-orchestrator.md)) |
| Global pause (#71) | Freeze/resume all rows on current scope while stream connected; cleared on disconnect (detach, not cancel) |
| SPA time budget (#71) | None; global pause while connected; disconnect detaches (late persist allowed); cancel ends scopes |
| Stream cancel terminal (#71) | `stopped` on implicit **cancel** (not disconnect, not a turn or perspective change); last held top-K on wire when applicable; durable row persistence may survive reconnect |
| Batch / corpus time limits | Retained on batch JSON path; probe orchestration cap (`--probe-time-limit-seconds`) |
| Solve interrupt (v1) | Sub-step boundaries + `StopSearch()`; UNKNOWN sub-step retry follow-on if needed |
| Accelerated-start rows (#71) | Same stream and scheduler as normal rows; segments internal to row path |
| Inference admission skip (#356) | Never `tier_solve` for owner, Dead (inclusive), live inbound Full Alliance, Stealth (grey inference, keep Scores), Horwasp, `no_prior_turn`, `player_not_found`. Persist fallback-complete. Share Intel is not a skip. |
| Hopeless classifier / expensive-tier abort (#357 / shipped #368; entry-gate overlay shipped #411; leftover-0 skip / prefix shipped #413) | **Shipped:** cheap always through `full_components` out of regime. Abort `admit_starbase_defense_posts`+ on cheap-unsat if decrease-shaped >11, sticky prior, or any owner field `units > 0` in the N-window (`recentMinefieldObservationTurns`, default 3). Moderate 1-11 with no (i)/(iii) aborts expensive without starting sticky. Not #244. **#411:** folded the 1000-unit gate; YAML `largeMinefieldObservationMinUnits` dropped. **#413:** in-regime prefix through the step flagged `endsShipFirstPrefix` (no planet/SB posts); current-turn owner fields skip leftover-0. |
| Unknown military ship placeholder (#358 / shipped #369) | Post-unsat artifact, not a catalog combo or ranked solution. One row `count = N` unexplained +warships; per-unit race construction envelope in `score_delta_2x`; residual stays on the row. Dedicated collection, hull sentinel `-1`. Same-row post-unsat **generic freighter combo** for +freighters. Fleet explodes to N unit inferred rows. |
| Ship departure and trade (#359 / shipped #370; mixed gift+build #387; one departure family #803) | Per-row **public scoreboard pairing**; departures from **prior-fleet decrease candidate**s (not inverted build catalog). A **gift** (which includes capture) is a **departure receiver** of a **ship departure**, not a family. Incoming matched hull is **acquired ship**, not a **ship build combo**. **Idle-dock PP equality** pre-limit PQ/PPQ lattice-gated. PP-gap / dock-cap transfer budgets pair mixed build+transfer when net columns cancel. Families from first ship-bearing cheap step. **Unknown military ship** still `N > 0` only. Post-limit PP: #364. #49 no longer owns these families. |
| Product status persist and stream (#360; ship-first residual list #402; persist shipped #413; `uncharacterized_roster` persist shipped #489; chrome shipped #491) | First-class `status` (`exact`, `moderate_residual`, `mine_score_residual`, `no_exact_solution`, `uncharacterized_roster`, per-reason skip). Write-gate includes `uncharacterized_roster`. Empty-list residuals functional-persist with `placeholders` + leftover; **mine-score residual** with **ship-first near-solution**s persists ranked `solutions[]` + rank-1 leftover and `placeholders []` (#413). Roster leftover is tagged **unknown-loss leftover** plus **lattice signature**s; exact-set persist names `departurePins`. Skips fallback-complete. Sticky derived from T-1 `mine_score_residual` (including non-empty list); leftover within slack is `exact` and clears sticky except when current-turn owner fields skip leftover-0 (§3.10). `uncharacterized_roster` does not start sticky. Stream: incremental `solution` events leftover-0 / exact only; overshooting lists on `complete` only (SPA chrome shipped #415); roster terminals are one `complete` with no `solution` events. BFF `displayStatus` stays `mine_score_residual` when that is `status`; `uncharacterized_roster` maps to itself (not `success`). Exact: green N. Residual with N>0: same badge in blue (leftover in tooltip/aria). Empty-list mine / moderate: marker + leftover. Roster: distinct non-exact marker; bound leftover as `≥N` with unknown lost-ship aria. No new modal. Export: product `status` / leftover / `placeholders` / `latticeSignatures` / `departureReceivers` / `donorLedgers` siblings of `$.solutions` (solutions may be non-empty on mine residual). `departureReceivers` lists the row's **departure receiver**s on persist, stream `complete` and export, at every status whose row had a classified pairing: `[]` means none were found, and an absent list means the row did not record them. `donorLedgers` and the arrival actions' `donorRecords` are described in §3.8. Mid-stream `solution` events carry neither row list; `searchStatus` stays lifecycle-only. |
| Worthwhile remainder bound (#399 / loader shipped #412; CP-SAT shipped #413) | Hard overshoot cap for in-regime **ship-first near-solution**s. Exact host turn; p90 of positive-stock units and field count, equal-split decay convert; **remainder-bound turn mixture** `n_total/(n_total+20)` with same-race isotonic leftover vs T (hold last knot); **observed-stock floor** from current-turn visible owner fields (exact per-field decay). Solve-time `cap_2x = floor(bound)` on `mine_stock_{category}.yaml` (diagnostics and CP-SAT window). Not score band, not RST tighten, not a 10-turn lookup band. §3.9. |
| Ship-first overshoot constraint (#401 / shipped #413) | New military window on the in-regime prefix, not `alpha` and not widened partition slack. `observed + slack < explained <= observed + cap_2x`. Current-turn owner fields (`units > 0`) skip leftover-0 exact. No those fields: exact-preempt, then overshoot. Overlay per prefix step, replacing band retry; no in-regime `alpha` retry; overshoots are not seeds. Rank weight + near-best as exact; leftover post-sort only. §3.10. |
| Ship-first family tag / stratified hold (#400 / shipped #414) | Belief torps stay in the prefix; no extra torp-military fraction of the bound. Structural Core tag: non-torp `> observed + slack` is **mine-overshoot**, else **ammo-top-up** (torps lift into the window). Wire `shipFirstFamily`. Stratified hold: floor 3 per family when both have hits; rest of K by weight then leftover. One family may fill all K. SPA chips / mixed tooltip / modal subtitle shipped #415. §3.11. |
| Pinned vs uncharacterized departure (#483 design; pin #486 / SAT #487 / emit #488 / persist #489 / fleet #490 / chrome #491 shipped) | **Row lattice** count facts from the class columns and idle-dock budget, not unique-fill; a **hidden departure** never has a known class. **Departure pin** after **fleet alibi** cull: exact-set or spec-only **known spec**; last-turn inference singleton is not a pin. Refuse military SAT only when a class is count-short (freighters included) or an unpinned or unknown class can move military. Case 2: **uncharacterized roster**, **placeholder departure**, **unknown-loss leftover**, **lattice signature**s (not `solutions[]`); persist/stream/export shipped #489. Exact-set pin names persist `departurePins`; fleet@T retires those records (`lost` / `traded`); spec-only omits ids. Placeholder departures are not ingested as inferred acquisitions. Chrome shipped #491. Combat/explosion extras: #485. §3.12. |

### Still open

- Engine/hull tech-legality rules beyond active component lists.
- How much of the probability model should be user-configurable.
- Whether BFF returns full solutions inline or lazily per row at scale.
- Column generation if full-catalog combo search remains too slow after streaming + scheduler + global pause (#71).
- Corpus probe options for timeout-case deep diagnosis (per-case time override, `time_limited` filters).

These decisions affect implementation, not the overall approach. The core design remains: exact integer feasibility first, probabilistic ranking second.
