# Design: Fleet analytic

Per-player inferred fleet composition for the Planets Console **turn analytic** id `fleet`. Decisions below were resolved in design review; glossary terms live in [CONTEXT.md](../CONTEXT.md).

Related:

- [Adding a turn analytic](design-adding-a-turn-analytic.md)
- [Analytic exports](design-analytic-exports.md) -- cross-analytic queries, ensure dependencies, `fleet` / `scores` unwind chain
- [Military score build inference](design-military-score-build-inference.md) -- `shipBuilds` source for **fleet inferred acquisition**
- [Analytic persistence ADR](adr/0002-analytic-persistence.md) -- turn-scoped analytic paths
- [Fleet per-player persistence ADR](adr/0004-fleet-per-player-persistence-and-ensure-provenance.md) -- **fleet ledger persistence**, **fleet materialization provenance**, table stream
- [Homeworld locator](design-homeworld-locator-analytic.md) -- future starbase region constraints (follow-on)

GitHub: parent epic [#114](https://github.com/SteveDraper/Planets-Console/issues/114); child slices [#115](https://github.com/SteveDraper/Planets-Console/issues/115)--[#128](https://github.com/SteveDraper/Planets-Console/issues/128); follow-ons [#129](https://github.com/SteveDraper/Planets-Console/issues/129)--[#134](https://github.com/SteveDraper/Planets-Console/issues/134); **F7** per-player persistence/provenance/stream [#163](https://github.com/SteveDraper/Planets-Console/issues/163)--[#169](https://github.com/SteveDraper/Planets-Console/issues/169) ([ADR 0004](adr/0004-fleet-per-player-persistence-and-ensure-provenance.md)).

---

## 1. Purpose

Players need a consolidated view of each **Player**'s fleet -- not only ships visible on the current turn, but acquisitions inferred from scoreboard deltas and prior sightings. The **fleet analytic**:

1. Maintains a **fleet acquisition ledger** per **Player** as of shell turn `T`
2. Combines **fleet observed ship** evidence from `TurnInfo.ships` (turns `1..T` at shell **perspective** `P`)
3. Adds **fleet inferred acquisition** rows from **military score build inference** (`shipBuilds` on host turns in the same range)
4. Represents partial knowledge with structured **fleet field constraint** values and **fleet build option set** lists (consistent tuples, not per-field Cartesian products)
5. Exposes **map** layers (**fleet location ring**s and **fleet heading trail**s; §7.3 says when that paint is the stored ledger and when it is this turn's ships) and **tabular** tiles (one per enabled **Player**)
6. Participates in the **analytic export** graph (`fleet@N` <-> `scores@N` / `scores@N-1` ensure chain)

**Not in scope for v1:** omniscient merge across perspectives; guessed disposition changes on ship-count decreases; user-facing **fleet reconciliation correction** UI; report parsing; homeworld-derived starbase regions on map.

---

## 2. Shell scope and observation model

Computed at `(game_id, turn T, perspective P)`.

| Rule | Detail |
|------|--------|
| **Fleet observation scope** | Stored turns `1..T` at **perspective** `P` only |
| **Players tracked** | Every **Player** in **GameInfo** (not limited to viewpoint) |
| **Direct evidence** | Ships in `turn.ships` on those snapshots |
| **Build evidence** | **Scores** held solutions per `player_id` on host turns in `1..T` |
| **Turn 1 baseline** | **Fleet ensure baseline**: implicit empty fleet per **Player**; also seed from turn-1 sightings when present. On the first reliable accelerated scoreboard row, and on the non-accelerated opening reveal (turn 2 when `acceleratedturns` is 0), seed **homeworld starting inventory** rows for the ships that row's baseline subtracts from the build deltas (starting freighter, and any baseline warships). Counts on the opening reveal come from the owner's baseline (Horwasp keeps the freighter with no starbase). On that opening reveal, a built-turn-1 sighting of the starting freighter hull already on the ledger fills that freighter slot. Accelerated first-reliable seeding uses the settings snapshot and counts only previously seeded rows, so a built-turn-1 freighter leaves the starter seed unchanged. `homeworld_seed_counts` in `concepts/accelerated_scoreboard.py` returns that seed decision, including whether a starter sighting fills the freighter slot |
| **Cross-perspective** | Out of scope -- no union across stored perspective slots |

---

## 3. Fleet ship record model

### 3.1 Record grain

One **fleet ship record** = one acquired ship tracked across turns until retired. Fields (each wrapped in **fleet field constraint** where needed):

| Field | Notes |
|-------|-------|
| `recordId` | Stable uuid within ledger (not host ship id) |
| `shipId` | Host ship id when known or bounded |
| `hull`, `engine`, `beams`, `launchers` | Component ids / labels; may be unknown or option-set-driven |
| `builtTurn` | **First appearance turn**: the turn the ship first appears (`ship.turn`). Observed rows hold `known(ship.turn)`. Scoreboard placeholders hold the turns their segment's builds can first appear: `known` for one turn, `options` for the accelerated window's `2..N-1` |
| `lastSeen` | Turn, `x/y`, optional planet id |
| `disposition` | **Fleet ship disposition**: `active`, `lost`, `traded`, `unknown`, `merged` |
| `qualifiers` | **Fleet possibly lost**, **fleet alibi** (row-level; not disposition) |
| `buildOptionSets` | List of **fleet build option set** while ambiguous; observed rows carry a single confirmed fit for slot fills |
| `events` | Append-only **fleet evidence event** timeline |

### 3.2 Field constraint shapes

| Kind | Wire role | UI |
|------|-----------|-----|
| `known` | Single value | Definite cell |
| `unknown` | No constraint | `?` |
| `bounded` | e.g. `shipId <= maxId` | `<= 318` |
| `options` | Finite set on one field when others fixed | Rare alone; prefer build option sets |
| `region` | Planet ids, SB coords, or map overlay | Region label / deferred map geometry |

### 3.3 Build option sets

When top-K **scores** solutions disagree on a build, attach a list of **fleet build option set** entries -- each a consistent fitted spec (hull + engine + beams + launchers + slot fills) from one `shipBuilds` row in one held solution.

**Do not** expose independent per-field unions (e.g. `(Cruiser | Destroyer) x (W6 | Transwarp)`) that admit impossible combinations.

Display default: highest **inference solution rank weight** option set. Row expander lists alternates.

**Observed ships:** direct `TurnInfo.ships` sightings also attach option-set ground truth for fitted components. Full-information sightings (`ledger.player_id == perspective`) attach a **single confirmed** option set carrying fitted beam/launcher slot fills (`ship.beams` / `ship.torps`) alongside type ids, and lock all component fields (including known-zero weapons). Partial foreign sightings typically lock **hull** only; fog-of-war zeros are left unknown (`beamId`/`torpId` null and `beamCount`/`launcherCount` null on the option set -- display as `?`) and must not be treated as confirmed empty weapons. `fields.beams` / `fields.launchers` remain type-id constraints for belief-set and reconciliation; counts are not stored on those fields. A lone confirmed set is not ambiguity -- the row expander stays collapsed.

### 3.4 Disposition vs qualifiers

| Concept | When |
|---------|------|
| **`active` disposition** | Ship still in fleet accounting |
| **`merged` disposition** | Identity absorbed into another row via **fleet count collapse** (§4.7); not strong-evidence loss |
| **`lost` / `traded` disposition** | Only with **strong evidence**: an exact-set **departure pin** on scores persist retires named **fleet ship record**s at fleet@T (`traded` when a **trade** matched or the same turn shows the ship under another owner, §4.8, else `lost`), and the **donor trim** (§4.8) retires a row `traded` when this turn's ships show its known ship id under another owner. Spec-only pins do not name ids. Reports remain a follow-on. Every retirement goes through one setter (`fleet/disposition.retire_record`), which sets the disposition, a typed **fleet retirement** (outcome, turn, source, class, and the **fleet scoreboard departure** it is charged to, or unbacked) and one `disposition_change` **fleet evidence event** together. Only an active row whose known class matches the retiring class is retirable (`retirable_record`); a pin naming any other row is stale and skipped. A **fleet retirement** is present exactly on `lost` / `traded` rows; `put_ledger` refuses a ledger that breaks this or the departure-charge invariants (`fleet/ledger_invariants`). |
| **`unknown` disposition** | Reserved: no writer, and it carries no **fleet retirement** |
| **Fleet possibly lost** | Candidate for loss after count decrease; row stays `active` |
| **Fleet alibi** | Sighting after a destruction event proves this row was not the one lost |
| **Fleet count discrepancy** | Player-level: implied count < active rows; no guessed row demotion |

---

## 4. Evidence and reconciliation

### 4.1 Evidence sources (v1)

| Source | Events |
|--------|--------|
| `TurnInfo.ships` | Sighting, position update, **fleet alibi**; a sighting under another owner retires the ledger's row `traded` (**donor trim**, §4.8) |
| Scoreboard deltas | `+N` / `-N` warship/freighter; triggers inferred row placeholders |
| **Scores** inference | Solution updates; **fleet build option set** refresh; exact-set **departure pin** retirement |
| Reports | Event type + hook only in v1 (no parser) |

### 4.2 Inferred row placeholders

When scoreboard shows `+2 warship` and inference is `in_progress` with 0 solutions: create **two** inferred rows with unknown specs. Refine as solutions stream in. Each placeholder's `scoreboard_delta` event carries its **segment scoreboard turn** (`segmentScoreboardTurn`): the scoreboard turn that reports its builds. That is the placeholder's identity (with the shell turn and ship class); `builtTurn` is not. Fleet at a turn refines only from that turn's **scores** row, read once, and applies held solutions only (no reads of **`$.diagnostics`**). Ordinary placeholders, and reported host-turn placeholders on the first reliable accelerated shell turn `N`, use the row's own **`$.solutions`**. Accelerated-window placeholders use what the same `scores@N` row holds for the window, through the scores module's `payload_for_host_turn_from_row`. They never read the backfill row `scores@(N-1)`, so that row's state and completion cannot change what `fleet@N` holds; persisting or removing that row may still cause an unnecessary rebuild of `fleet@N`. The window shows what the closed row *N* holds: a row halted or time-limited in the window gives what it had found, and a row with no window result (skipped, failed, or halted before the window was judged) leaves those placeholders unrefined. The two rows can rank the window's builds differently, so the scoreboard at `N-1` and `fleet@N` may disagree. Turn 1 and the unreliable accelerated turns `1..N-1` make no placeholders, nor does an accelerated window with no turn to hold its builds (`N = 2`).

### 4.3 Observation-inference merge

When a sighting of ship id `S` arrives (owner = ledger player; sightings under other owners reach the ledger only through the **donor trim**, §4.8, which runs after this match), process sightings in `turn.ships` order (greedy: a claimed row leaves the pool for later sightings on the same turn). Tracker: [#120](https://github.com/SteveDraper/Planets-Console/issues/120).

1. **Exact known id** -- if an active row has `shipId` **known** equal to `S`, update that row only (sighting / position update + field and option-set merge). Do not run option-set arbitration.
2. **Else candidate pool** -- active rows where all of the following hold:
   - id constraint **allows** `S` (e.g. `lte maxId`; not a different known id)
   - no prior direct observation (`sighting` / `position_update`) -- unlinked acquisitions only
   - at least one **match-eligible** **fleet build option set** (see match kinds below). Empty `buildOptionSets` are not eligible.
   - the **ship id hold** rule admits the row (§4.4.1): no different ship held `S` on a turn from the row's `builtTurn` upper bound to `T-1`
3. **Select** among the pool by match-kind preference, then maximize the matching set's **inference solution rank weight** (`solutionRankWeight`). Per row, use the best eligible set (kind first, then weight). Ties within a kind: earliest `builtTurn` upper bound (the known turn, or the latest turn of an `options` value -- the turn by which the ship certainly existed), then stable ledger order. FIFO is a tie-break only -- not the primary rule.

**Match kinds** (higher preference first):

| Kind | When |
|------|------|
| `standard` | Option set passes ordinary observation locks (positively observed axes; fog zeros are not locks) |
| `generic_freighter` | Option set hull is the **generic freighter hull sentinel** (`hullId` **0**, not a host hull id -- "some freighter"); other axes lock-compatible; observed hull is a true freighter (catalog: no beam/tube/bay slots) |
| `fed_refit` | **Solar Federation only** (`raceid` 1): same generic freighter sentinel may match **any** observed hull (Super Refit can arm an unarmed military build later). Always a fallback -- never preferred over `standard` or `generic_freighter` when those are available |

4. **On match:** append `option_set_match` (record `shipId`, `optionSetIndex`, `solutionRankWeight`, `matchKind`, tie-break reason, candidate-set size, and, when the hold rule removed candidates, `otherHolderTurn` -- the latest turn a different ship held `S` among them -- and `excludedByIdHold`, how many it removed) then ordinary `sighting` / `position_update`; set `shipId` to **known** `S`; collapse **observation-reliable** fields and apply observation locks to option sets as today. Never delete prior events; do not change disposition -- support future **fleet reconciliation correction**.
5. **No match:** new **fleet observed ship** row. A sole id-bound candidate with incompatible option sets must not be force-merged. When the hold rule removed every candidate, the new row's `sighting` event carries `otherHolderTurn` and `excludedByIdHold`.

**Ordering:** scores refine must run **before** observation matching on the turn so inferred option sets exist for arbitration. Orchestrator phase 1 creates placeholders (and id bounds) only; phase 2 persist refines, then observes. Sync/gap-fill paths refine then observe in one delta.

Global max-weight assignment across same-turn sightings is out of scope for v1.

**Refine must not overwrite observation-known elements.** After a sighting has linked a scoreboard placeholder:

- **Full-information** (`ledger.player_id == perspective`): confirmed option set and known component fields are locked; later scores refine is a no-op for that row's fit.
- **Partial** (foreign ship): preserve observation-known axes (typically hull; other axes only when positively observed). Refine and ingest keep only option sets **compatible** with those locks (drop foreign-hull / contradictory fits -- never stamp an observed hull onto an incompatible Deep-Space-Scout-style set). Compatible sets receive locked ids/counts via merge; unknown weapon/engine axes stay open. When a lock filter would empty the sets, **keep prior** sets (often a hull-only observation seed) rather than wiping to `[]`. Fog zeros are not observation locks.

### 4.4 Id bounds

Sequential host ship id allocation: if turn `N-1` had `X` ships globally and turn `N` had `Y` builds, `maxId <= X + Y` (refine when sighting fixes id).

**Ordering invariant:** when a max ship-id bound is computable for the shell turn (scoreboard totals present), apply id bounds to scoreboard and homeworld inferred acquisitions **before** observation matching on that turn. Unconstrained `shipId` on those rows while a bound was computable is invalid -- not a legitimate observation-merge path. Scores refine also runs before observation so option sets exist for arbitration (orchestrator: refine in persist, then observe).

Bounds depend on the acquisition the row's `scoreboard_delta` event records, keyed for build placeholders by the **segment scoreboard turn**:

| Row kind | Id bound source |
|----------|-----------------|
| Homeworld starting inventory | Global ship count after each player receives starting ships (`players * (baseline freighters + baseline warships)`) |
| Placeholder made on the first reliable accelerated turn `N` (the window segment `2..N-1` and the reported host turn `N`) | Current shell-turn bound on row `N`, plus, for each roster player with no turn-`N` row, that player's starting ships plus one build per accelerated host turn `1..N-1` (`accelerated_start_ship_id_bound`) |
| Normal scoreboard-delta rows | Current shell-turn bound |

The current shell-turn bound is summed per scoreboard row: prior total plus builds, read through `scoreboard_row_changes` in `concepts/scoreboard_deltas.py`. A row whose changes are not known (`ScoreChangeSource.UNKNOWN`: no usable prior row; `JOINED`: a late joiner's first row) contributes its current total instead, which takes prior plus builds as current with no losses that turn -- the same approximation the formula makes for known rows. A late joiner's current total is its starting ships.

On the first reliable accelerated turn `N` a roster player can have no turn-`N` row (for example a player who has not played their accelerated turns). Its ships still hold ids, so every placeholder made on `N` takes one bound: the current shell-turn bound plus, per rowless roster player, `accelerated_start_max_ships_per_player` in `concepts/accelerated_scoreboard.py` (starting ships plus `N-1`). That count assumes at most one build per accelerated move, from the single homeworld starbase. Window and reported host-turn placeholders share the bound because players host their accelerated turns separately and in any order, so a window build can take an id after another player's reported host-turn builds. The extra term applies only on `N`: from `N+1` every player's ships are in the prior totals of the scoreboard rows.

A late joiner's first row (`JOINED`) reports no builds, so it gets no scoreboard placeholders; instead `homeworld_seed_counts` seeds that owner's homeworld starting inventory on that shell turn, in the opening-reveal form (the owner's baseline, a built-turn-1 starter sighting fills the freighter slot). Those rows take the starting-inventory id bound below. Starter ships appear to take slot ids when the game is created, so a late joiner's starter keeps a low id.

Opening-reveal starting-inventory rows use that same homeworld id bound (settings snapshot times roster size). The per-owner seed count is separate: a Horwasp freighter is still seeded when `homeworldhasstarbase` is false, and the bound stays 0 when the settings snapshot has no starting ships. `homeworld_starting_inventory_counts` in `concepts/accelerated_scoreboard.py` is that snapshot count; `homeworld_seed_counts` is the per-owner seed.

Missing or stale bounds are not re-tightened to a looser value when a row already has a tighter `lte` bound.

#### 4.4.1 Ship id holds

A new ship takes a ship id that is free when it is built, ids form one pool shared by all players, and ids never change (captures and gifts included). So when turn `t`'s data shows a different ship holding id `S`, a ship holding `S` later first appeared on turn `t+1` or later. Only "held at the end of a host" (what a turn's data shows) excludes: an id freed during a host can be refilled by that host's second build phase. Turn numbers are first-appearance turns, the unit of `builtTurn`. Lowest-free-id allocation is not assumed.

**Hold rule** (`fleet/id_bound_ingest.id_hold_admits`): a row may be the ship claiming id `S` unless a different ship held `S` on some turn from the row's `builtTurn` upper bound `ub` to `T-1`. A row with no upper bound is always admitted. The claim's identity comes only from observation: a sighting claims its hull and shown built turn; an id-known survivor (§4.7) claims its known hull and the built turn its turn-`T` sighting shows, never its own `builtTurn`, which can be inferred or inherited. Two holders are different ships when both hulls are known and differ, else both classes are known and differ, or both shown built turns differ. The lookup is `ShipIdHolds` in `concepts/ship_id_holds.py`, over per-turn **ship id census**es cached by the stored-turn reader; nothing is persisted.

**Sources:**

| Source | Hold |
|--------|------|
| Sightings | Each live sighting on a stored turn is a one-turn hold. Turns below the accelerated ensure floor and unreliable accelerated turns `1..N-1` (micro-host snapshots, which other players' hosts have not caught up with) are not read |
| Starting ships, order-free | When homeworlds with a starbase give each receiving slot exactly one starting freighter and no extra ships are handed out, ids `1..K_min` are starting freighters of unknown owners. `K_min` counts roster slots with a known race that receives a creation starter (not Horwasp); a hidden race may be a Horwasp, and starting ids are a contiguous prefix. Each is held from turn 1 through the minimum over roster slots of each slot's close |
| Starting ships, owner-known | Id `p` is slot `p`'s starting freighter (hull 16, built turn 1) when the game passes an evidence-bounded gate: accelerated start, fixed team positions, no `pls` or other extra ships, homeworlds with one starting freighter each, every slot at or below `p` with a known non-Horwasp race, and turn 1 showing the viewpoint's own starter on its slot id. Held from turn 1 (or a joiner's first row) through the slot's own close. Without stored turn 1 this level is off |

Starter holds follow a slot's freighter count across readable boards (not unreliable accelerated turns, nor the all-zero turn 1 of a game without accelerated start). A slot's **close** is the last readable turn before its count first falls below its previous row, compared across gaps; its last row when rows stop; turn 1 when it has no row. A **joiner** (no row on an earlier readable board that has other owners' rows) starts its hold at its first row, which is compared with the settings starting count: lower is a fall. Starting ships appear to take slot ids when the game is created, and slots joined later appear to inherit their creation starters; no stored game shows a slot truly joined after turn 1, so this is a hedge.

**Exemptions** (one table in `id_bound_ingest`): build placeholders made on the first reliable accelerated turn `N` are always admitted, because players host their accelerated turns separately and in any order and nothing bounds how late; every starting-inventory row is admitted, because a late joiner's seed `builtTurn` 1 is a convention.

**Accepted gap (flat counts):** starter holds read only net board counts, so a host in which an owner loses its starter and gains another freighter shows no fall and keeps the hold open. The replacement's true build row is then ruled out, the sighting becomes a new observed row, and the extra row shows as a **fleet count discrepancy**.

### 4.5 Location constraints (deferred enrichment)

Builds occur at starbases: initial location may be constrained to builder's SBs or a region. v1 may emit **unknown** location until planet/SB positions and **homeworld locator** inputs exist. Schema must accept **region** constraints when added.

### 4.6 Ship-count decreases

When scoreboard implies fewer ships than **active** rows:

- Record **fleet count discrepancy** at player level. Because **fleet count collapse** keeps a departed but unretired row (its class cap includes unretired **fleet scoreboard departure**s), a loss or gift the ledger cannot explain shows a discrepancy from that turn on every later turn until the departed row is retired
- Mark candidate rows **fleet possibly lost** when evidence supports candidacy
- Apply **fleet alibi** when a row has post-event sighting
- The **donor trim** (§4.8) is strong evidence too: a row whose known ship id this turn's ships show under another owner retires `traded`, charged to the earliest unretired departure after the row was last seen as the player's, which brings the collapse cap back to implied
- **Do not** change disposition without strong evidence (no FIFO demotion in v1)
- Exact-set **departure pin**s on scores persist are that strong evidence: fleet@T sets the named **fleet ship record**s to `lost` or `traded`. The outcome comes from a sighting of the record's known ship id under another owner on that turn (§4.8), else from the pin: `traded` only when a **trade** matched, `lost` otherwise. The `disposition_change` event records the scores row's **departure receiver**s of the pin's class as `candidateReceivers`: a hint that never filters a sighting, `[]` when none were found and absent when the row did not record them. A pin retirement is charged to its own turn's **fleet scoreboard departure** when that entry has room in the pin's class, and is unbacked (charges nothing) otherwise. A pin naming a missing, non-active, or other-class row is stale and skipped, charging nothing. Spec-only pins omit ids and do not retire anyone. **Placeholder departure**s are not ingested as **fleet inferred acquisition**s (no explode, no envelope copy).
- Combat / explosion report extras remain [#485](https://github.com/SteveDraper/Planets-Console/issues/485)

### 4.7 Active-row over-count (count collapse)

When observation-inference match (#120) leaves more **active** rows in a ship class than its cap, **fleet count collapse** absorbs surplus inferred rows into id-known survivors of the same class. The cap is the scoreboard-implied count (`capitalships` / `freighters`) plus that class's unretired **fleet scoreboard departure**s (its recorded drops minus the **fleet retirement**s charged to them), so a row that left on the scoreboard (loss, gift, capture) but is not yet retired is not merged into an unrelated survivor. Tracker: [#259](https://github.com/SteveDraper/Planets-Console/issues/259).

**Trigger:** after id bounds, per-sighting observation match and the **donor trim** on the turn (`apply_id_bounds_then_observations`), per class compare active row count to the cap (`scoreboardImplied + unretiredDrops`). When `activeCount > cap`, collapse only the residual over-count. **Fleet count discrepancy** does not use the cap: it still compares active rows to the scoreboard-implied total (§4.6).

**Direction:** always unknown/unobserved absorbable → id-known survivor within the same class. Survivor class comes from the observed hull via the freighter hull catalog rule; absorbable class comes from placeholder evidence (`shipClass`).

**Absorbable pool:** `active`, unobserved (no prior `sighting` / `position_update`), `shipId` not known (unknown or bounded only), class from placeholder `shipClass`.

**Survivor pool:** `active`, `shipId` **known**, class from hull via `hull_is_freighter`.

**Pair legality:** absorbable `shipId` **fleet field constraint** must admit the survivor's known id (`ship_id_matches_constraint`; an unknown `shipId` admits every id), and the **ship id hold** rule (§4.4.1) must admit the absorbable as the survivor's ship. A pair the hold rule rules out leaves its residual over-count in place, which shows as a **fleet count discrepancy** (§4.6).

**Selection:**

| Step | Rule |
|------|------|
| Absorbable order | Most-constrained id first (`eq` / singleton before tighter numeric bounds before looser bounds before fully unknown); ties: earlier `builtTurn` upper bound (known turn, or latest `options` turn), then ledger order |
| Survivor pick | Among free compatible survivors: **lowest known `shipId`** |

**On absorption:**

1. Set absorbed row `shipId` to **known**(survivor id); set disposition to **`merged`**.
2. Append **`count_collapse`** **fleet evidence event** on **both** rows (peer record id, known `shipId`, `constraintTightness`, `tieBreak`, `candidateSetSize`, `remainingSurplus`). Never delete prior events.
3. **Soft inherit** onto survivor only when empty/unknown there: `builtTurn` (any non-unknown value, `known` or `options`), **fleet build option set**s, and `displayDefaultOptionSetIndex`. Do not copy other field axes, duplicate prior events, or weaken observation locks.

**Ordering vs #120:** collapse runs only on residual over-count after observation match; it does not replace or weaken #120 eligibility (empty `buildOptionSets` stay ineligible for sighting match).

**Missing scoreboard:** skip collapse for that class when the player's scoreboard class count is unavailable -- do not invent a cap. Residual over-count remains for **fleet count discrepancy** detection ([#122](https://github.com/SteveDraper/Planets-Console/issues/122)); collapse does not write or clear `ledger.discrepancy`.

**Identity caveat:** collapse chooses absorbables by the selection rules above, not by which row departed, so when a class holds both a departed placeholder and a genuine duplicate it may absorb the departed placeholder instead of the duplicate: the count is right, the identity possibly wrong.

**Accepted gaps in the cap:** no departures are recorded on turn 1, on unreliable accelerated rows, on rows whose changes are unknown (`UNKNOWN`), or on a late joiner's first row (`JOINED`); on the first reliable accelerated row only the reported host turn is read, so losses in the accelerated window are not recorded. A same-class build nets against losses on one turn, so retirements beyond the net drop are unbacked and the ledger can end a row short with nothing reporting it. A drop on a ledger that was already short leaves room for a ship that never had a row, so the cap stays high and a later genuine duplicate is not collapsed. An active row with no attributable class that departs and is never named by a pin raises its class's cap without ever being in that pool. An approximate turn runs no pins, so its drops stay unretired on a terminal next turn built on it until the approximate turn is replaced terminal and the refresh walk rebuilds the next turn. Every gap errs toward not merging, and **fleet count discrepancy** still shows the surplus (§4.6).

**Hook:** closing step of `apply_id_bounds_then_observations` (after id bounds and the turn's sightings, `apply_sightings_for_turn`) so orchestrator finalization and chain/gap-fill share one path. No-op when per-class active count is already within the cap (`scoreboardImplied + unretiredDrops`).

### 4.8 Donor trim

When player P gives ship S to player B, P's ledger keeps S's row active until something retires it. The **donor trim** retires it from B's ownership of S as seen in a turn's ships. Tracker: [#389](https://github.com/SteveDraper/Planets-Console/issues/389).

**Where:** `observation_ingest.apply_sightings_for_turn` is one turn's sightings on one ledger: own-owner match (§4.3), then the trim (`fleet/donor_trim.apply_donor_trim`), a second loop over `turn.ships`. The terminal path calls it inside `apply_id_bounds_then_observations`, so the trim runs after pins (scores refine) and before **fleet count collapse**; the approximate path calls it too (§5.3). Each turn's trim reads only that turn's ships, so the next turn does not trim again, and a terminal replacement of an approximate turn re-derives from the prior, so it retires once.

**Rule**, per sighting in `turn.ships` order, skipping killed ships, ships with no hull or owner, and ships owned by P:

1. P's active row with known `shipId == S` (`known_ship_identity.active_row_with_known_ship_id`; ledger validation allows at most one).
2. Identity (`foreign_transfer_agreement`, which applies the skips above and `known_id_transfer_agreement`): the row's hull admits the observed hull (known hull equal, or unknown), and the built turn does not disagree: the row's built-turn constraint against the observed built turn (`ship.turn`, often not shown on foreign ships), and an observed built turn later than the row's `last_seen` turn is a new build. Otherwise the id was recycled and the row stays.
3. Class: the row's class, else the observed hull's class from the catalog (a transfer keeps the hull). A row of unknown class whose observed hull is not in the catalog is left active.
4. `retire_record` with outcome `traded` to B, source `fleet.donor_trim` and `FleetTradeSighting` evidence (`shipId`, `hullId`, `builtTurnAgreement`: `agrees` or `unknown`). The charge mode is `AFTER_LAST_SEEN`: the earliest entry in the class with `last_seen.turn < scoreboardTurn <= T` and room, else unbacked. A drop before P last saw S cannot be S leaving.

Because the collapse cap counts unretired departures (§4.7), a gift seen many turns after it happened is culled then and the cap returns to implied. A later own-owner sighting of a traded S is a re-acquisition: §4.3 opens a new active row and the cap keeps the count right. Retired rows have no **fleet alibi**.

**Pinned on the same turn:** pins run first, so an **exact-set** pin that names S at T retires it and the trim finds no active row. The pin applies the same sighting rule: when T's ships show S under B, it retires S `traded` to B whatever the pin said, including `traded` to someone else. It stays one retirement and one event, with source `scores.inference`, charged to T's own entry (`EXACT_TURN`); the event adds the `FleetTradeSighting` fields. A recycled id leaves the pin's outcome. A sighting on a later turn does not correct a pin's `lost` ([#846](https://github.com/SteveDraper/Planets-Console/issues/846)).

**Residuals (accepted):**

- **Pin on a different row:** a pin at T that retires another row for the same one-ship drop, while T shows S under B, leaves the trim retiring S too (unbacked or charged earlier), so P ends one row short with no discrepancy.
- **Unbacked swap:** a gift and a receipt in one class on one turn net to no drop, so the trim retires S unbacked and P shows one row short of implied, with no discrepancy, until the received ship is sighted.
- **Uncataloged hull:** a row of unknown class sighted on a hull the turn's catalog lacks is not trimmed.
- **Shared hull, no visible built turn:** the trim and a pin's sighting both accept a shared hull when the built turn is not shown, so an id destroyed and rebuilt on the same hull reads `traded` instead of `lost`; the count is right.
- **Gift-back built turn** ([#825](https://github.com/SteveDraper/Planets-Console/issues/825)): once S's row is `traded`, a returning sighting no longer exact-matches it and may option-set-match P's new placeholder, whose segment-turn `builtTurn` is kept over the observed one. A later visible-built-turn transfer of S may then read `disagrees`.
- **Cross-player scores staleness** ([#824](https://github.com/SteveDraper/Planets-Console/issues/824)): B's scores read P's active rows on every row where a warship may have arrived from P: for the recorded values of the arrival and for B's incoming-warship floor. P's ledger persist does not invalidate B's scores.
- **Charging before gift-aware pairing** ([#822](https://github.com/SteveDraper/Planets-Console/issues/822)): the charge is stored once, so it may take the gift's own entry or an earlier unrelated drop in the window before gift-aware charging exists.

---

## 5. Persistence

**Fleet ledger persistence** (per **Player**) at turn scope. One file per player:

`games/{gameId}/{perspective}/turns/{turn}/analytics/fleet/{playerId}`

Each file is that player's **fleet acquisition ledger**, **fleet materialization provenance**, `materializationVersion`, and **fleet evidence generation**. See [ADR 0004](adr/0004-fleet-per-player-persistence-and-ensure-provenance.md).

| Rule | Detail |
|------|--------|
| **Grain** | One ledger per `player_id` per turn; not one monolithic all-players blob for ensure semantics |
| **Chain** | Materialize turn `T` for player P from P's ledger at `T-1` + evidence on turn `T` for P only. When P is eliminated on `T`, do not read `T-1` or a baseline; the ledger is empty |
| **Baseline** | Turn 1: empty ledger or sightings-only seed per **Player**. Skipped when the player is eliminated on the turn being materialized |
| **Provenance** | Per ledger: `(turnEvidenceAtN, priorLedgerAtNMinus1)`. Both `true`, plus current materialization version and a matching **fleet evidence generation** (or a turn before the mark's `appliesFromTurn`) --> persisted ledger is **final** for ensure/probe. Otherwise the scope needs further ensure work. A non-final file stays readable. **Exception:** a player eliminated on this turn (`is_eliminated_at_turn`) is final via `eliminatedAtTurn` with both input flags false and no ship records |
| **Events** | Copied forward per player; new events appended; corrections add events at `T` without erasing `T-1` |
| **Invalidation** | Turn document replace at `T`, or a **scores inference recompute** of host turn `T`: delete fleet ledger files at turns `>= T` at that **perspective**, each player's in one hold with its epoch bumps (a turn-1 write in an accelerated game, or one whose settings lookup failed (the fail-safe), first bumps the player epoch of every roster player of turns 1-2, ledger or not, since fleet reads turn 1 there without requiring it), then re-admit the open fleet rows whose own ledger was deleted, after the scoreboard rows. Durable scores evidence for player P at host *H*: bump P's evidence mark only, except persists produced by an on-walk execution of a **Backfill earlier turns** walk, which stamp the mark and do not bump it (section 5.2). A persist that stamps re-admits P's open fleet rows at *H* and later whose own node has failed. A re-run of P's stored row at *H* whose answer changed deletes P's ledgers from *H* on instead of bumping (section 5.2). Held-solution admission bumps the in-memory epoch only and does not touch ledger files |
| **Materialization version** | Per ledger file. Bump conservatively when materialization semantics change. Stale version --> delete that player's file and treat as a cache miss |
| **Invalidation generation** | In-memory per `(gameId, perspective, playerId)` counter bumped on fleet invalidation; gap-fill aborts mid-chain when it advances (see section 5.1). Durable **fleet evidence generation** is a separate per-player mark |
| **Migration** | Legacy monolithic snapshot, then the shared turn document, split into `fleet/{playerId}` files by the storage migration in [ADR 0033](adr/0033-storage-versioned-breakpoint-migrations.md) when the directory opens. Fleet reads do not detect that shape |
| **Shared turn context** | Global id-bound inputs from RST scoreboard totals are read once per turn; not stored as a cross-player mutable ledger |

### 5.1 Gap-fill scope, concurrency, and `ConflictError`

Gap-fill is **deterministic** for a given anchor, stored RST sequence, and scores inference materialization inputs per **Player**. Each `put_ledger` writes one player's ledger for that turn with honest **fleet materialization provenance** -- partial provenance is allowed on disk but must not be treated as ensure-final. The system does **not** compare competing writers byte-for-byte or pick a semantic winner when two paths materialize the same player turn.

#### 5.1.1 Player-scoped unwind (target)

A fleet materialization request is scoped to **one compute scope** `(fleet, game_id, perspective, turn, player_id)` -- see [design-compute-orchestrator.md](design-compute-orchestrator.md). Gap fill for player P from turn `M` through `N` unwinds only P's ensure subgraph, forward by turn:

```text
scores@M,P → fleet@M,P → scores@(M+1),P → fleet@(M+1),P → … → scores@N,P → fleet@N,P
```

| Entry point | Scope |
|-------------|--------|
| `ensure_fleet_export(ctx, scope)` | `scope.player_id` only |
| `get_or_materialize_fleet_ledger_for_player(P, …)` | P only |
| Fleet table stream tile job | That tile's `player_id` only |
| `get_or_materialize_fleet_snapshot` | **Fan-out helper** for callers that explicitly need every roster player at one turn (e.g. `compute_fleet` table wire). Must loop N player nodes internally -- not the implementation path for single-player ensure |

**Must not:** when any caller requests one player, materialize other roster players, require all-roster ensure-final before short-circuiting one player, or loop `iter_turn_players` inside a single-player coordinator unwind. Implementation: [#179](https://github.com/SteveDraper/Planets-Console/issues/179).

**Shared turn context** (`FleetTurnContext` id bounds from RST totals) may be computed once per turn and reused across player materializers on the same turn; it is read-only and not a cross-player dependency.

#### 5.1.2 Concurrency and epoch abort

**Mid-chain invalidation:** when invalidation generation bumps during a coherent gap-fill unwind, the leader **exits that leg** with `FleetGapFillEpochInvalidated` (after checking for a peer-written ensure-final ledger). It does **not** spin synchronous rematerializations (`GAP_FILL_MAX_RETRIES` was removed). Torn-chain prevention stays: abort mid-unwind rather than persisting later turns on a stale generation.

**Re-queue:** orchestrator fleet nodes already discard on epoch mismatch (`generation_at_submit` → re-queue), including the persist-then-complete window. Scores evidence updates that clear fleet ledgers call `reschedule_fleet_table_player` when a fleet table stream is open for that turn; otherwise they `force_fresh`-submit the fleet compute scope (`wake_fleet_scope`) so a hollow terminal (durable gone, DAG still `complete`) is replaced even after the user has left that turn. A requeued node keeps its old plan, so on its own it would store a ledger without the ships of a prior ledger deleted since. A changed re-run (section 5.2) therefore stops the player's work at the affected turns in the lock hold that deletes the ledgers, and its wake `force_fresh`-submits the fleet at its own turn outside the Backfill walk. The reschedules and submits run on the orchestrator's background lane ([design-compute-orchestrator.md](design-compute-orchestrator.md), The fleet evidence bump and its wake). Export `ensure_fleet_export` catches `FleetGapFillEpochInvalidated` and returns unsatisfied so a later ensure / DAG submit can complete once evidence is stable. Ensure-final still requires `has_final_ledger` (both provenance flags, or `eliminatedAtTurn` on an empty ledger); non-final ledgers, including the eliminated observation write, must not short-circuit ensure.

**Host-turn persist gate:** `FleetPersistencePolicy.persist` re-resolves provenance after scores refine. If `turnEvidenceAtN` is still false, it raises `FleetScoresEvidenceOpenError` (HTTP 409, a `PersistDeferredError`) carrying a `PersistDependencyRecovery` that force_freshes same-turn scores `tier_solve`, instead of writing a non-final ledger and completing the fleet node. **Eliminated player:** when `is_eliminated_at_turn` is true for that player's row at the scope turn (`status == ELIMINATED` and `turn >= statusturn`, including the elimination turn), the ensure walk and DAG drop `fleet` at `turn - 1`, and materialization does not load a prior ledger or baseline (chain gap-fill included, and the skip-missing-prefix seed). The observation job wire is the `eliminatedAtTurn` flag only. Observation persist writes an empty ledger with every closure flag false, so `has_final_ledger` stays false and `on_ledger_persisted` does not fire. Finalization persist writes that empty ledger with `eliminatedAtTurn` and does not raise `FleetScoresEvidenceOpenError`. That flag is the finality rule; it does not mean `turnEvidenceAtN` or `priorLedgerAtNMinus1` arrived. Turns before `statusturn`, and an active player with `statusturn` set (slot takeover), keep the prior-fleet edge and this scores gate. `username == "dead"` or `statusturn` alone is not elimination. Completing with open scores evidence unlocked dependents and left the chain with a non-final ledger and no automatic rematerialization after #233 removed sync gap-fill spin. The orchestrator handles `PersistDeferredError` generically: demotes the node to `waiting_deps` (not soft `parked`) and submits the declared dependency so a durable close rematerializes fleet (stream-only reschedule cannot wake historical/background DAG nodes). Scores `is_satisfied` / skip-complete uses the same materialization probe as fleet (no ensure-ephemeral). Cheap ImmediateRowAdmission ensure admits persist fallback-complete disk rows (`no_prior_turn` / `player_not_found`) with `put_row_without_notify` so that probe can close without relying on ephemeral-only state and without firing fleet invalidation mid gap-fill.

**Approximate fleet persist:** section 5.3 writes that non-final ledger while same-turn scores is open. The write does not complete the fleet scope as ensure-final and does not fire `on_ledger_persisted`. Finalization still raises `FleetScoresEvidenceOpenError` when it would complete the scope with `turnEvidenceAtN` false.

**Concurrent callers:** multiple entry points can request the same fleet node `(gameId, perspective, playerId, turn)` -- fleet table stream tile, scores export ensure (`fleet` @ *N*−1), and the scores inference stream's prior-turn warm, which requests the **`background`** standing band and is stream-attached only while a watched node depends on it ([#200](https://github.com/SteveDraper/Planets-Console/issues/200)). They share storage and the per-player invalidation-generation counter.

**Phase 1 (shipped):** before failing an abort path, re-read the target player's ledger cache; return it if another path already finished ensure-final. Background warm / ensure treat a peer-written final ledger as success without rematerializing.

**Phase 2 ([#161](https://github.com/SteveDraper/Planets-Console/issues/161)):** **fleet gap-fill coordinator** (singleflight) with forward scores↔fleet unwind via export ensure; deferred per-player ledger notifications; epoch aligned with invalidation generation. **Superseded by [#204](https://github.com/SteveDraper/Planets-Console/issues/204)** — the coordinator was deleted; gap-fill is orchestrator per-turn DAG nodes + singleflight only.

**Phase 2b ([#179](https://github.com/SteveDraper/Planets-Console/issues/179)):** narrow coordinator dedupe to `(gameId, perspective, playerId)`; per-player gap-start and cache-hit gates; ensure path uses per-player materialization only. Waiters for the same player share one in-flight unwind to `max(requested_turn)`; requests for different players do not block each other. Per-player scope identity remains; the Event-wait coordinator does not.

**Phase 3 ([#233](https://github.com/SteveDraper/Planets-Console/issues/233)):** replace sync invalidation spin with single-attempt abort + orchestrator / ensure re-queue (this section).

**Scores invalidation coupling ([#182](https://github.com/SteveDraper/Planets-Console/issues/182), [#184](https://github.com/SteveDraper/Planets-Console/issues/184), grill [#204](https://github.com/SteveDraper/Planets-Console/issues/204)):** a save of a player's final `fleet@(N - 1)` ledger deletes that player's scores row at host turn *N*, since the row was solved before that ledger existed. This covers the first final save and a save at a new evidence generation or materialization version; a final rewrite at the same generation and version leaves the row. `put_ledger` deletes it in its generation-lock hold, just before it writes the file, so every writer of the ledger gets the delete and nothing that waits for this fleet can close on the old row. A failed delete fails the save, and the stored ledger stays. Once the fleet node completes, the `on_ledger_persisted` side channel reschedules an open table-stream row, on the orchestrator's background lane. This is **not** how first-pass DAG dataflow works (`waiting_deps` + `DependencyOutputs`). Under #204: fire the side channel on each fleet node **final** complete (no coordinator end-of-chain batch). **Own-DAG elision:** if `scores@N` is a node on the same orchestrator DAG that depends on that `fleet@(N-1)` scope and has not dispatched (`waiting_deps` or `ready`), and the persist is that fleet node's own write (same evidence generation and materialization version as the ledger it published), do **not** reschedule: the dependent dispatches anyway and reads the new ledger. Elision skips the reschedule; the save has already deleted the row, so a row another writer stored earlier cannot satisfy the dependent at dispatch. A `running` or `parked` dependent may have read its prior before the write, so it is rescheduled. Keep the channel for ambient/external consumers (e.g. open scores stream that completed with pending prior fleet). It is the only fleet-persist notification to scores; there is no roster-level snapshot callback.

### 5.2 Backfill earlier turns

**Backfill earlier turns** is off by default. While it is off, a stale open turn may materialize earlier fleet ledgers and must not schedule scoreboard solves on those earlier turns ([Stale turn while backfill is off](https://github.com/SteveDraper/Planets-Console/issues/591)). While it is on, the same dependency chain runs. There is no second materializer.

An MCP client reads this setting with `get_backfill_earlier_turns` ([MCP access to Backfill earlier turns](https://github.com/SteveDraper/Planets-Console/issues/620), [design-mcp.md](design-mcp.md)). The Settings checkbox is the only writer. The read does not submit the walk.

The walk is submitted for a shell turn when the **fleet analytic** or the scoreboard is enabled there. Enabled means the sidebar toggle is on, including when the current view mode greys that row. The **homeworld locator** does not submit it. It reads each refine turn's on-disk ledger, including an **approximate fleet**, and does not treat that file as ensure-final ([Homeworld locator reading a non-final fleet ledger](https://github.com/SteveDraper/Planets-Console/issues/615)). Disabling both the fleet analytic and the scoreboard leaves a walk the orchestrator has already accepted running through to the baseline, including hops not yet scheduled. Its persists are still produced by on-walk executions, so they stamp. A step a worker has already picked finishes in the band it was picked at. Steps not yet picked drop to background, and hops scheduled after both toggles are off run at background. Leaving either toggle on keeps the walk stream-attached. Turning either toggle back on for that same walk makes every step not yet picked stream-attached again. A walk's band is derived each dispatch pass from the live streams watching its nodes ([design-compute-orchestrator.md](design-compute-orchestrator.md), Band derivation). The homeworld locator does not keep that walk stream-attached ([Disabling fleet and scoreboard during a backfill walk](https://github.com/SteveDraper/Planets-Console/issues/616)). Changing shell turn while either toggle stays on leaves the walk for the turn you left running through to the baseline. Steps not yet inside expensive execution wait behind the turn you are watching, and hops scheduled after the change are submitted in that waiting band. A step already inside expensive execution finishes in its current band, and on a turn or perspective change a scoreboard step already executing may persist. Reopening that turn while the walk is still running makes steps not yet picked stream-attached again, and the turn just left waits behind. A step the walk of the shell you are watching depends on is stream-attached until a worker picks it, including a hop shared with a waiting walk. A step already inside expensive execution is not preempted. Changing perspective follows the same rule as changing shell turn. Coming back to a game while a fleet step from a stopped walk is still executing lets the new walk join that step. The stopped walk still submits no further hop. Changing game stops every accepted walk for the game you left. Hops not yet inside expensive execution are dropped, and no further hop of that walk is submitted. A scoreboard step already executing aborts and does not persist. A fleet step already executing finishes and may stamp, since an on-walk execution produced that persist. Other compute for that game keeps its own rules ([Walk priority after changing turn or game](https://github.com/SteveDraper/Planets-Console/issues/617)).

For each roster **Player** on that shell turn, the walk goes from the shell turn back to the **analytic export ensure baseline** (turn 1, or the accelerated-start floor). A player eliminated on the shell turn keeps today's rule: no prior-fleet dependency. A scope on the walk is scheduled when it is not ensure-final: the file is missing, its **fleet evidence generation** is behind the mark, or the ledger is an **approximate fleet**. An ensure-final scope is skipped, and that player's walk stops there. A missing ledger before the mark's `appliesFromTurn` is not ensure-final, so the walk continues through it. Turns after the shell turn are not part of this walk. A dependency turn that is not stored keeps the existing storage floor.

The shell turn's scoreboard is the root. It runs when that player's prior fleet is ensure-final. There is no extra scoreboard solve against an approximate prior. A stored scoreboard row does not stand in for that walk: while the row's prior fleet is not ensure-final under the current mark, its stream admission schedules the row instead of painting the stored row as cached-complete (`military_score_inference/prior_fleet_walk.row_awaits_its_walk`), so the walk is submitted, including for a scoreboard-only row after a bump. Submitting the walk does not change first paint: a stored ledger is shown immediately, and **turn-load only** is the paint when that player has no ledger yet.

**A running fleet step under a game change.** The SPA sends the **Backfill walk stop** for the game it left ([design-compute-orchestrator.md](design-compute-orchestrator.md), Settling in-flight work). A fleet node on the walk whose step a worker has picked takes `END_AFTER_STEP`; every on-walk fleet hop no worker has picked is aborted, or dropped at its pick if it was already queued. The picked step is normally the observation leg. Its persist writes the **approximate fleet** and stamps the walk's generation (ADR 0034), and the node then ends at the start of finalization, so finalization never runs and no same-turn scoreboard is submitted. When non-terminal work outside the stopped walk still depends on the node, it runs on to completion instead: finalization may defer on same-turn scoreboard evidence and submit that scoreboard with the stopped walk's submission open, which then stamps, and its final persist fires `on_fleet_ledger_persisted` as usual. A **fleet evidence generation** bump aborts the node at its settle; a ledger write already past the abandon check refuses under the generation lock. A submit rooted at the node (a reopen of that turn) lifts `END_AFTER_STEP`; a reopen's walk that only depends on the node keeps it running through that dependency.

On an absent mark (generation 0, `appliesFromTurn` unset), the on-mode walk still runs to the baseline. Before the first persist, the mark becomes generation 1 and `appliesFromTurn` is the ensure baseline. When a mark already exists, its generation stays put, and `appliesFromTurn` moves backward only to the earliest turn this walk refreshes. Every fleet and scoreboard persist produced by an on-walk execution stamps that generation and does not bump the mark ([ADR 0034](adr/0034-backfill-walk-stamps-without-bumping.md)). A scoreboard persist bumps only when no on-walk execution for that player produced it. Membership is the producing execution's, taken when its work was admitted: the scores `tier_solve` job wire carries `onWalk` from the node's submission open, and the persist payload copies it. The live node is not read, so a scoreboard persist admitted before its node is aborted still stamps for its walk. That bump follows one rule under either setting, through the player's live fleet and scoreboard rows (`services/evidence_bump.py`, `DurableRecompute`). It aborts that player's in-flight fleet and scoreboard work: hops not yet inside expensive execution are dropped, and a step already inside expensive execution does not persist and does not stamp the new generation. The one exception is, with the setting off, a step already executing off the walk on a turn a live row shows (`BumpSettlePolicy`, watched turns from `bump_watched_turns`). That player's accepted walk stops and submits no further hop. Coming back does not adopt it. Another player's walk keeps the turn-change rule above. A fleet step a game change left running is aborted too. The settle, the new mark and the new epoch happen in one orchestrator lock hold, so no plan registers against the old mark. The bump then drains the abort listeners its settle queued and reschedules the player's live rows at the bumped turn and later, and any live row whose own work it stopped; a failed mark write still reschedules them before the error is raised. A durable bump runs inside a scores persist callback, so its drain call returns at once and the active drain runs those listeners after the persist; there the reschedules re-admit rows before their abort listeners run, which the fleet, scores and on-walk listeners tolerate. A rescheduled row re-admits with the current setting: with the setting on, each live shell and each live table stream submits a new walk from that turn back to the baseline, scheduling scopes that are not ensure-final under the new mark. That new walk is the submitter for earlier turns. The stopped off-screen walk submits nothing. With the setting off, each rescheduled row recomputes under the stale-open rule and earlier turns stay on disk until opened. A turn no live row shows, including a turn whose stream has closed, stays at the old generation until it is shown ([Generation bump during an off-screen solve](https://github.com/SteveDraper/Planets-Console/issues/618)). Held-solution admission keeps its own rule: it settles nothing and wakes every known fleet turn of the player.

**A re-run.** A re-run solves a stored scoreboard row again at a higher **search effort level**. Only a scoreboard table stream starts one, when it admits a stored row that was cut off below the level the stream opened at (`resolve_row_stream_admission`, `rerun_below`). A row that awaits its walk is not a re-run: the walk replaces its prior fleet, and with it the row. The run is submitted outside the walk under either setting, so planning it neither assumes nor moves the mark, and the stored row closes its turn's evidence until the new one is saved. The fleet table, an export, an MCP read and the walk itself use the stored row as it is. A re-run's persist neither stamps nor bumps (`services/scores_rerun.py`), and it runs no **pre-N cascade**. The guarded persist compares the new row with the stored one inside its hold (`is_same_turn_evidence`); a stored row that is gone or cannot be decoded counts as different. With the same answer, only the row file changes, and the player's live fleet rows at that turn or later whose own node failed are re-admitted, as after a stamp. With another answer, `rerun_affected_turns` names the stale turns: that turn and every later one; in an accelerated game with first reliable turn *N*, turn 2 on for row *N*, and only up to *N-1* for a row before *N*. The player's fleet and scoreboard work at those turns is stopped, except the re-run's own node, and in the same orchestrator lock hold `reopen_player_ledgers` moves the mark back to the re-run's turn (not for a row before *N*) and deletes the stored ledgers there. The generation stays. One background-lane item then rebuilds the fleet at the re-run's turn, outside the walk under either setting so that planning it moves no mark, and reschedules the player's live rows at the affected turns. The scoreboard row at the re-run's turn is left out while its stream still has that run installed; a stream opened since repaints from the new row. Later turns with no live row stay without a ledger until they are opened. A crash between the row write and the delete leaves the old ledgers final.

**Compute diagnostic mode** applies to that recompute with no exemption ([Diagnostics freeze during a stale recompute](https://github.com/SteveDraper/Planets-Console/issues/619)). Freeze, single-step, and the allowlist stay the controls they already are. A fleet or scoreboard node inside the active shell's **compute diagnostic scope** does not auto-dispatch or dequeue. The allowlist does not free-run it. Single-step and Run release one **compute step** for a focused player, then freeze again. An empty allowlist releases nothing, including under start-frozen. The walk is still submitted and may sit ready. **Analytic freshness** is unchanged: once the orchestrator accepts that player's work, the existing busy chrome shows, with Provisional still amber. A node outside that scope keeps running, including a walk left behind after a turn or perspective change and a live table stream on a later turn. A **fleet evidence generation** bump still drops hops not yet inside expensive execution, including hops freeze is holding ready. A step already executing is aborted; its worker's finish is ignored, so it does not persist or stamp the new generation. A replacement walk submitted for a live shell is frozen the same way. **Inference global pause** is unchanged.

Toggling the setting does not delete a ledger already at the latest generation, and it does not change a walk the orchestrator has already accepted. A running scoreboard solve still refines fleet when it finishes. Turning the setting on re-admits each live fleet and scoreboard row of that game where that analytic is enabled, exactly as a fresh connect with the setting on would admit it (`readmit_player` on `TableStreamControllerBase`, called from `api/analytics/on_walk_live.py`). The connect admission decision runs first, after the row's stream reloads its stored host turn (a failed reload skips the decision and closes the row with its error). A row it would schedule goes through the existing `reschedule_player`: its run (or a run holding its scope) is cancelled, the row repaints, its work is accepted and its on-walk submitted, and it reaches a terminal. For fleet that is a player with no stored ledger or one with any **evidence gap**; for the scoreboard, no stored row, a stored row whose prior fleet is incomplete (`row_awaits_its_walk`), or one its stream would re-run. A row the decision would finish from what is stored is left as it is: nothing is cancelled or repainted. So a scoreboard row whose only gap is `fleet_history_behind_mark` is not recomputed, and a generation-0 chain under an absent mark is not rebuilt. A player's scoreboard row is re-admitted before its fleet row (`FLEET_WALK_READMIT_ORDER`), so the fleet walk's graft of that scoreboard joins its run. Streams stay open. Stored rows do not return to turn-load only. A re-admit may abort an in-flight scoreboard step another caller started; a blocking export ensure on that scope then fails with `ComputeScopeAbortedError`, as it does under any reschedule. If that player still has a non-terminal fleet node from a walk accepted while the setting was off, the re-admit waits for the last such node to complete, then runs on that player's own thread after the orchestrator releases its lock. That submit runs only when the setting is still on and that shell still has a live enabled fleet or scoreboard stream. It is not a lock, a poll, or a worker wait. The off-setting nodes still write their approximate ledgers first. A shell whose stream has closed is not submitted; opening that turn later submits the walk because the setting is still on.

### 5.3 Approximate fleet

Resolved on [What an approximate fleet stores](https://github.com/SteveDraper/Planets-Console/issues/594).

An **approximate fleet** is that player's fleet ledger file, written without a same-turn scoreboard solve. There is no second file beside `fleet/{playerId}`.

The write copies the full prior **fleet acquisition ledger** (every **fleet ship record**, disposition, evidence event, and **fleet scoreboard departure**), including when that file is stale or itself an approximate fleet, records this turn's **fleet scoreboard departure** from the player's own scoreboard row, then matches this turn's visible ships onto it and appends the sighting evidence events. The same sightings run the **donor trim** (§4.8), so an approximate write may retire rows `traded`. Recording departures is the first step the terminal replacement shares (`start_turn_ledger`), so a terminal ledger built on an approximate prior keeps the prior's departures. It adds no **fleet inferred acquisition** from this turn's scoreboard columns or from a stored solution. It does not run **fleet count collapse** or add **fleet possibly lost** badges. Badges already on the folded rows stay. A this-turn sighting may record a **fleet alibi**.

No prior file starts the copy from an empty ledger and does not create the missing prior, whether or not **Backfill earlier turns** is on. The first paint is this turn's sightings and is not gated on the walk. With the setting on, the walk still builds that prior, and a later save replaces this file.

The file records a **fleet count discrepancy** only when the columns imply fewer active ships than the roster. A shortfall, or missing columns, leaves the field unset. A discrepancy copied from the prior ledger is not kept. Filling the two numbers stays with [Fleet F3.1: Ship-count discrepancy detection](https://github.com/SteveDraper/Planets-Console/issues/122).

**Fleet materialization provenance** is `turnEvidenceAtN` false. `priorLedgerAtNMinus1` is true only when the folded prior is ensure-final or this turn is the **fleet ensure baseline**. Generation and **analytic freshness** stay as resolved on [Stale turn while backfill is off](https://github.com/SteveDraper/Planets-Console/issues/591), sharpened on [Toggling Backfill earlier turns](https://github.com/SteveDraper/Planets-Console/issues/596): an approximate fleet on the current mark is **complete**, including while a backfill walk is accepted for it. Ensure-final is a separate bar.

No consumer treats the file as ensure-final. The homeworld locator reads its known `built_turn` values under a **fleet-age input stamp** and does not admit fleet work ([Homeworld locator reading a non-final fleet ledger](https://github.com/SteveDraper/Planets-Console/issues/615)). While **Backfill earlier turns** is off, the next turn's scoreboard may read this ledger as its prior fleet. While it is on, the missing same-turn scoreboard is work for the chain, and there is no extra scoreboard solve against an approximate prior. An eliminated player on this turn stays on the empty-ledger path. That file is not an approximate fleet.

A terminal same-turn scoreboard result replaces the file. When the prior is already in the ledger, the replacement folds that result into this ledger, matches sightings again, runs **fleet count collapse**, and recomputes the discrepancy, clearing it when the surplus is gone. That replacement is not an approximate fleet. A non-terminal scoreboard row leaves the approximate fleet in place.

A prior ledger saved after this file was written, including one that replaces a stale prior, replaces this file by copying that prior and matching this turn's sightings again. That write stays an approximate fleet until the same-turn scoreboard result is terminal. When the result is already terminal, the copied-prior write is the replacement above.

Those replacements run in turn order from the saved turn and stop at the first later turn whose fleet node is a pending hop of an on-walk (a node not yet `complete` or `failed` whose submission open carries `on_walk`, read through `ScopeNodeView.is_pending_on_walk`). That turn and every later file are left to the walk: the hop's finalization re-reads its prior from disk and, being on-walk, replaces later files with no ceiling, so it reaches at least as far. A pending node off the walk does not stop the replacement. Without that stop, each hop of a walk would rewrite every later approximate file again (`refresh_following_approximate_fleets`, [#665](https://github.com/SteveDraper/Planets-Console/issues/665)). The replacement also stops at a later turn that is missing, eliminated, or already ensure-final, and when the player's fleet job epoch has moved since the save. The put itself repeats the epoch compare and the ensure-final check under the generation lock (`FleetLedgerWriteIntent.REPLACE_NON_FINAL`), so a final ledger that a fleet node off the walk stores after the replacement read the target is not overwritten; the refused put stops the replacement.

---

## 6. Analytic exports

Register `analytics/fleet/exports.py`:

```python
ENSURE_DEPENDENCIES = (
    EnsureDependency(analytic_id="fleet", turn_delta=-1, player_id="same", quality="final"),
)
```

Same-turn **scores** is not an ENSURE edge on fleet observation. Finalization waits on scores via `PersistDeferredError` (orchestrator `waiting_deps` + `force_fresh` on scores `tier_solve`). An eliminated player at the scope turn drops the `turn_delta=-1` edge for that scope (`fleet_ensure_dependencies_for`) and does not wait on scores. That observation job wire is the `eliminatedAtTurn` flag only; observation writes an empty non-final ledger and continues; finalization writes the empty final ledger (`eliminatedAtTurn`, no scores refine). Living players follow the usual compute profile: `observation_leg` (thread, on a compute pool worker; the **approximate fleet** write in section 5.3, then continue) then `finalization_leg` (inline; the section 5.3 replacement once same-turn scores is terminal).

Wire **scores** provider edge for prior-turn belief:

```python
EnsureDependency(analytic_id="fleet", turn_delta=-1, player_id="same", quality="final"),
```

Export tree mirrors ledger: per-player records, discrepancies, `meta.searchStatus` when scores materialization incomplete for the scoped `player_id`. `is_ensure_satisfied` for `fleet@N` requires a per-player ledger that `has_final_ledger` accepts: provenance `(true, true)`, or `eliminatedAtTurn` on an empty ledger. A stored non-final document is not enough. See [design-analytic-exports.md](design-analytic-exports.md) and [ADR 0004](adr/0004-fleet-per-player-persistence-and-ensure-provenance.md).

---

## 7. BFF wire contracts

### 7.1 Table (`GET /bff/analytics/fleet/table`)

```text
players[]:
  playerId, discrepancy?, records[]
records[]:
  recordId, disposition, qualifiers, fields{...}, buildOptionSets[], displayDefaultOptionSetIndex?,
  militaryEstimate2x?, motion?
```

Optional `militaryEstimate2x` is Core-attached on table/stream wire only (not durable ledger). Same fill policy as §7.2: unknown beam/tube slots at minimal-tech catalog parts via the shared ship-build military helper.

Optional `motion` is Core-attached on table/stream wire only when the record has a known ship id present in the current-turn `TurnInfo.ships` that is underway (`targetx`/`targety` ≠ position) with usable warp and a resolvable heading (vector to the waypoint; `Ship.heading` only if the waypoint coincides with position). Shape:

```text
motion:
  heading          -- degrees, 0 = north, clockwise (vector to waypoint)
  warp             -- host warp 1--9
  travelLyPerTurn  -- one-turn ly (warp² ×2 gravitonic; or HYP jump length when
                     hyperjump)
  trailStop        -- {x,y} forward-extension clamp (waypoint, or planet when
                     warp >= 2 and waypoint is on/in a normal warp well; W1
                     keeps the raw waypoint; HYP landing when hyperjump);
                     always present when motion is present
  hyperjump?       -- true when the ship is performing a hyperjump this turn
                     (hyperdrive hull, FC HYP case-insensitive, warp > 0,
                     neutronium ≥ 50, waypoint > 20 ly)
```

Parked ships (target equals position), inferred / never-sighted rows (no matching current-turn ship), and rows without usable warp/heading omit `motion`.

Default consumer filter: `disposition == active`.

### 7.2 Map live path (fleet stream projection)

SPA map does **not** use `GET …/fleet/map` as the live path ([ADR 0011](adr/0011-fleet-stream-behind-table-and-map.md)). Progressive ledger state comes from the **fleet stream** (same NDJSON session as table). Each record already carries `lastSeen` / fields / option sets; Core also attaches **fleet ship military estimate** (`militaryEstimate2x`) on table/stream records via the shared ship-build military helper (unknown beam/tube slots filled at minimal tech; engines passed for API uniformity -- contribution rules stay inside that helper). When known and underway, Core also attaches wire-only **`motion`** (heading / warp / `travelLyPerTurn` / `trailStop` / optional `hyperjump`) for **fleet heading trail** paint ([#290](https://github.com/SteveDraper/Planets-Console/issues/290)).

Client projects **fleet player visibility**-filtered **`active`** rows whose `lastSeen.turn` equals the shell turn and that have known `lastSeen` `(x, y)` into **fleet location ring**s (exact coordinate stacks). The same filter plus optional `motion` feeds **fleet heading trail** rays (current-turn segment by default; optional multi-turn extend; HYP is always current-turn dotted only). Stale last-seen positions from earlier turns are excluded. Region overlays remain deferred.

`GET …/fleet/map` may remain a no-op scaffold for catalog symmetry; it is not required for the console map layer ([#126](https://github.com/SteveDraper/Planets-Console/issues/126) superseded).

### 7.3 When the map paints

Resolved on [Fleet map from the loaded turn](https://github.com/SteveDraper/Planets-Console/issues/592).

Per player. A stored fleet ledger for the shell turn is that player's paint, including an **approximate fleet** and a ledger whose **analytic freshness** is Provisional or Partial. Opening a turn that already has that ledger paints it: rings, heading trails, and **fleet location ring strength**. That player does not flash a turn-load frame.

**Turn-load only** is that player's paint while no ledger for this turn is stored. It comes from this turn's ships: **fleet location ring**s at sighted coordinates, **fleet heading trail**s from those ships' waypoint, warp, and hull, and a sighting-only **fleet ship military estimate** (known components as scanned; unknown beam, tube, and engine slots filled full at minimal tech). That paint does not read a previous turn's ledger and does not wait on the compute DAG. One map can show a stored ledger for one player and turn-load only for another.

The map holds that picture until a new ledger for that player is saved, then replaces that player's rings, trails, and strength in place. Those saves are the approximate ledger where none existed, the later ledger that replaces that approximate fleet, and any newer ledger saved after that. If nothing later is saved, the approximate fleet stays on the map. Stream updates that have not saved a ledger leave the map unchanged.

Ships that share a coordinate share one ring. Diameter, arc shares, and one **fleet location ring strength** are recomputed from the players painted at that save. One player's new ledger can change another player's arc length and the shared opacity.

A **fleet inferred acquisition** not sighted this turn stays off the map. A this-turn sighting keeps that ship's coordinates. A ship leaves the ring when the saved ledger no longer has it active with `lastSeen` on this turn.

---

## 8. Frontend

### 8.1 Sidebar

- Master fleet analytic enable (global localStorage, like other analytics)
- **Fleet player visibility** checklist: one toggle per **Player** for **both** map and table
- Default: all **Players** on until the user toggles an override
- Persisted globally (not per game), same pattern as **Cartography layer**
- Per-player row includes a small always-visible **player color** swatch (`usePlayerColor`, same paint as map rings/trails) between the checkbox and truncated label; swatch stays when unchecked (dimmed). Row `title` shows the full untruncated label ([#303](https://github.com/SteveDraper/Planets-Console/issues/303))
- Hovering a row (checkbox, swatch, or name) sets **fleet location ring emphasis** for that player while Fleet is enabled in map view, including when the toggle is off (see 8.2). Toggling the checkbox does not clear that hover

### 8.2 Map (fleet stream → location rings)

- Own the **fleet stream** session above table vs map **view mode** (call site survives `viewMode` toggles -- e.g. shell main area -- not only inside the table tile)
- Paint source and update timing are §7.3. Recompute a player's rings, trails, and **fleet location ring strength** when that player's ledger for the shell turn is saved
- Keep registry map analytic registration for enablement; paint via a dedicated **screen-fixed** overlay pane (homeworld-markers pattern), not `mergeLayer` planet nodes and not map-LY-scaled disks
- **Fleet location ring** encoding (AFK constants for #128):
  - Outer diameter (px): `min(20, 14 + 2 * floor(log2(max(1, shipCount))))` (1 ship → 14px; 8+ → 20px)
  - Arc length ∝ that player's ship count / stack total
  - Strength fraction: `E` is **fleet location ring strength**, the sum of host mil points (`militaryEstimate2x / 2`) in the stack; `scale` = `FLEET_LOCATION_RING_DEFAULT_STRENGTH_SCALE` (`10000`, frontend AFK constant); `t = clamp(E / scale, 0, 1)`. One `E` for the ring, shared by every arc
  - Stroke opacity: `clamp(0.50 + 0.55 * t, 0.50, 0.95)`
  - **Fleet location ring emphasis**: hovering a ring emphasises every player with an arc on it (full opacity, thin contrasting outline) across every rest ring; other players stay at rest paint. Hovering a **fleet player visibility** row emphasises that one player. A visibility-off row hover paints that player's rings from a side **fleet stream** admission that does not reconnect or blank players already on screen. Those rings use that player's ships alone, do not change a co-located rest ring, and do not show the **fleet table tile** or **fleet heading trail**s. Emphasis is not persisted, does not pulse, and is absent in tabular **view mode** or while the fleet analytic is off. Map hover does not reveal a visibility-off player.
  - Annulus stroke width (inward from outer radius `R`): `maxStroke = max(0, R - 3)` (min inner hole radius 3px); stroke `min(maxStroke, max(2.5px, t * maxStroke))` (when the ring is too small for both floors, the hole floor wins); SVG paint radius `R - strokeWidth/2` keeps the outer edge fixed
  - Colors from **player color** module
- Hover: per-player header, then indented ship lines (shared hull icon, id, hull name, mil-score host points). Omit alibi / possibly-lost on map tooltip (table owns status)
- **Fleet heading trail**s: for each visible **active** ship with wire `motion`, draw player-colored rays from the location-ring origin along `heading`, length `travelLyPerTurn` per segment (forward legs clamp to `trailStop` or, when warp ≥ 2, a planet/well stop from base-map centers + shipped `normalWellCells` -- exact planet on the segment, or end-of-turn in a well cell; backward legs likewise, and are omitted when the origin is already on a planet / in a well). **W1** skips SPA planet/well path clamps (host well-pull exemption) but still honors `trailStop`. Sidebar **Trail** control `N` ∈ 0..5 (persisted): `0` = current-turn segment only (default); `N > 0` adds forward `+1..N` and backward `-1..-N` with opacity `f(|turnOffset|)` (current highest). Backward rays are estimate-only (reverse of current heading/speed). Performing **hyperjump** (`motion.hyperjump`): dotted current-turn ray to the HYP landing only -- never multi-turn extend, and no mid-path planet/well clamps. Omit all heading trails (and disable the Trail control) when the shell selected turn is **future** (`selectedTurn` > hosted turn) -- no movement simulation beyond hosted data. [#290](https://github.com/SteveDraper/Planets-Console/issues/290)
- Region overlays deferred

### 8.3 Table (same stream, tabular projection)

- One **fleet table tile** per visible **Player** in tabular **view mode**
- Columns: id, hull, engine, beams, launchers, built, last seen, status icons
- Row expander for **fleet build option set** alternates
- Tile header: **fleet count discrepancy** banner

### 8.4 Analytic freshness on the tables

Resolved on [Analytic freshness on fleet and scoreboard tables](https://github.com/SteveDraper/Planets-Console/issues/595) and [Scores Provisional label ignores appliesFromTurn](https://github.com/SteveDraper/Planets-Console/issues/751). Map paint stays §7.3. This section is the fleet table and the scoreboard table. The words are the same on both tables. `displayStatus` and `searchStatus` stay as they are.

Every stored paint carries `evidenceGaps`, the stored ledger's or row's **evidence gap**s (§5, ADR 0004). Each row also has a run phase, kept only in the frontend reducer: `connecting` until the first admission signal, `admitted` after an admission paint, `accepted` once work is accepted (or progress or a held result arrives), and `settled` at the row's terminal (`complete` or `error`). The label is picked from the two. No label means the evidence is complete.

| State | Visible label | When |
| --- | --- | --- |
| Connecting | none | A row seeded for a new connection, before any admission signal |
| Turn-load only | **Turn load**, slate | Nothing stored, the row is admitted, and no computed result has been shown since the connection began |
| First compute in progress | none | Nothing stored and that player's work is accepted. The existing busy chrome is this state |
| Provisional | **Provisional**, amber, same family as the fleet count-discrepancy line | Stored ledger or row with at least one gap, and the row's run is open (admitted or accepted). Work in flight may replace it; it may not fill the gap |
| Partial | **Partial**, sky | Stored ledger or row with at least one gap, and the row's run has settled |
| Complete | none | Stored ledger or row with no gap, or nothing stored after a result was shown or the run settled |

The hover names each gap, one sentence per kind:

| Gap | Hover |
| --- | --- |
| `fleet_history_behind_mark` | Earlier fleet history may have changed since this was saved. |
| `this_turn_scoreboard` | This turn's scoreboard result is not included yet. |
| `prior_fleet_incomplete` | Built on a previous-turn fleet that is missing or not final. |

Provisional adds "Updating." Partial adds "Turn on Backfill earlier turns to fill this in." only when the setting is off and `prior_fleet_incomplete` is one of its gaps, since that walk is what fills it; otherwise Partial adds nothing about completion. The view reads the setting once and passes it down.

The amber label stays while the busy chrome is also up. Busy chrome is the fleet spinner line **Fleet materialization in progress**, and on the scoreboard the searching solution badge (**Build inference in progress**). Neither string is replaced. An **approximate fleet** carries `this_turn_scoreboard`, so it is Provisional while its run is open and Partial once it settles. The searching badge comes on at accept, including while earlier turns of the walk are still ahead of this turn's solve. The fleet spinner comes on only while this turn's ledger is being written. **Turn load** is usually a short gap: opening an enabled scoreboard schedules the solve, and waiting on an ensure-final prior fleet is already first compute in progress. The gap stretches only while a missing dependency turn is fetched before the orchestrator accepts the node. A row whose stored result was shown and then deleted and rescheduled does not return to **Turn load**. **Compute diagnostic mode** does not change these labels. A walk submitted while freeze is holding dispatch is already accepted, and freeze sends no terminal, so a frozen row with a gap stays Provisional ([Diagnostics freeze during a stale recompute](https://github.com/SteveDraper/Planets-Console/issues/619)).

An internal reconnect keeps each row's gaps and run phase. A new connection key (for example a turn-content change) re-seeds every row at `connecting`, so labels clear until the admission paints arrive. Fleet reconnects while any row's run phase is not `settled`, as the scoreboard does.

**Fleet tile.** The label sits on the header line, immediately after the player name. The discrepancy line stays beneath the name. The spinner line stays beneath that, and only while materializing. The ship Status column stays possibly-lost and alibi.

Before a ledger file exists, the tile lists this turn's sighted ships, one row per ship, in turn-file order. Scanned fields are filled. Unknown fields use the existing empty-field treatment. The Status column shows the existing empty mark, with no possibly-lost and no alibi. This is not the map's sighting-only **fleet ship military estimate** (unknown slots filled full at minimal tech). Those rows stay through first compute in progress. The **Turn load** label leaves when the schedule is accepted; the spinner line is the freshness signal from then until the ledger save replaces the rows. Zero sightings is a header with an empty body, and the tile does not say "Waiting for fleet records." A stored empty ledger that is complete keeps today's "No active fleet records."

**Scoreboard row.** The label is the leading text inside the Build inference cell, to the left of the inference status control, in the same cluster as the fleet-torpedo indicator and the hull-catalog button. Not a new column. Not on the Player (race) cell.

During the turn-load gap the cell shows **Turn load** and no inference status: no solution badge and no em dash. The hull-catalog button stays when the row has a player id. The fleet-torpedo indicator stays absent until a status exists. When the schedule is accepted, **Turn load** comes off and the existing status chrome takes over, including the fleet-torpedo indicator once a status exists.

A skipped inference cell (the em dash, including a dead player) carries no gap, stored or not, so it has no label: the dash alone. The same pairing applies to every other inference status: the freshness label sits beside it, and only in the three states that have a label.

Two windows are accepted. A final fleet rewrite at turn P deletes scoreboard row P+1 only when its node completes, so row P+1 paints with no gap from the rewrite until that delete and its reschedule; a crash in that window leaves it with no gap. Gaps already painted on an open stream are not repainted when the mark moves without new work for that row, for example a bump at a later host turn for the same player.

---

## 9. Architecture

```mermaid
flowchart TB
  subgraph inputs [Evidence inputs]
    TI[TurnInfo.ships 1..T at P]
    SC[Scores inference host 1..T]
  end
  subgraph core [Core API]
    ENG[Fleet ledger engine]
    SNAP[Fleet turn snapshot persistence]
    EXP[fleet/exports.py]
    TI --> ENG
    SC --> ENG
    ENG --> SNAP
    ENG --> EXP
  end
  subgraph bff [BFF]
    TBL[table handler]
    STR[fleet stream]
    EXP --> TBL
    EXP --> STR
  end
  subgraph spa [Frontend]
    VIS[fleet player visibility]
    SES[fleet stream session]
    TILE[fleet table tiles]
    LAYER[fleet map layer]
    STR --> SES
    SES --> TILE
    SES --> LAYER
    VIS --> TILE
    VIS --> LAYER
  end
```

### Core modules (planned)

F0.2 registration uses a single `api/analytics/fleet.py` module (same pattern as `connections.py` and `base_map.py`); split into the package layout below when phase 1 domain types and persistence land.

| Module | Responsibility |
|--------|----------------|
| `api/analytics/fleet/` | Types, ledger engine, snapshot chain, table/map compute |
| `api/analytics/fleet/exports.py` | Export catalog, ensure, materialize |
| `api/analytics/fleet/persistence.py` | Snapshot read/write, invalidation hooks |

---

## 10. Registration

| Touch point | Value |
|-------------|-------|
| `analytic_id` | `fleet` |
| `supports_table` | `true` |
| `supports_map` | `true` |
| `type` | `selectable` |

---

## 11. Testing

| Area | Tests |
|------|-------|
| Constraint serialization | known / unknown / bounded / option sets / region round-trip |
| Snapshot chain | T-1 -> T; turn-1 baseline; invalidation on turn replace |
| Observation ingest | Sighting creates/updates row; id bounds |
| Inference ingest | Placeholder rows from delta; option sets from top-K; exact-set pin retirement (#490); placeholder departures are not inferred acquisitions |
| Reconciliation | Exact known id vs id-bound + lock-compatible option sets; max rank weight then `builtTurn` upper bound; event append immutability; bounds before observation; count collapse (#259) |
| Discrepancy | Player flag without disposition change; alibi excludes possibly-lost |
| Exports | Ensure deps; materialize shape; scores edge registration |
| BFF | Table wire golden fixtures; stream events |
| Frontend | Player visibility persistence; tile filter; location-ring merge; stream session shared across view modes |

---

## 12. Implementation phases

| Phase | Focus | Issue |
|-------|-------|-------|
| **0** | Design doc + registration shell | [#114](https://github.com/SteveDraper/Planets-Console/issues/114), [#115](https://github.com/SteveDraper/Planets-Console/issues/115) |
| **1** | Domain types + snapshot persistence + observation ingest | [#116](https://github.com/SteveDraper/Planets-Console/issues/116)--[#118](https://github.com/SteveDraper/Planets-Console/issues/118) |
| **2** | Scores integration + reconciliation + exports | [#119](https://github.com/SteveDraper/Planets-Console/issues/119)--[#121](https://github.com/SteveDraper/Planets-Console/issues/121) |
| **3** | Discrepancy + qualifiers + report hook stub | [#122](https://github.com/SteveDraper/Planets-Console/issues/122)--[#124](https://github.com/SteveDraper/Planets-Console/issues/124) |
| **4** | BFF table wire (+ map REST superseded) | [#125](https://github.com/SteveDraper/Planets-Console/issues/125); [#126](https://github.com/SteveDraper/Planets-Console/issues/126) closed (ADR 0011) |
| **5** | Frontend sidebar, map layer, table tiles | [#127](https://github.com/SteveDraper/Planets-Console/issues/127)--[#128](https://github.com/SteveDraper/Planets-Console/issues/128) |
| **6** | Follow-ons | [#129](https://github.com/SteveDraper/Planets-Console/issues/129)--[#134](https://github.com/SteveDraper/Planets-Console/issues/134) |

Critical path: `0 -> 1 -> 2 -> 3 -> 4 -> 5`.

---

## 13. Out of scope (v1)

- Omniscient multi-perspective fleet merge
- FIFO disposition demotion on `-N` warship without strong evidence
- Per-field Cartesian ambiguity display
- **Fleet reconciliation correction** UI (representation required; UI deferred)
- Report message parsing
- Starbase region overlays on map
- Wandering Tribes fleet-at-spawn special case

---

## 14. Follow-on coupling

| Feature | Use |
|---------|-----|
| **Scores** **#133** | Production consumer for **inference fleet launcher belief set** from prior-turn `$.composition`; stream warm, invalidation reschedule, `fleetTorpInputStatus` UX -- [design-military-score-build-inference-implementation.md](design-military-score-build-inference-implementation.md) section 8.8.5 |
| **Homeworld locator** | SB / planet positions for **region** constraints on inferred builds |
| **Scores** **#87** | **Inference fleet launcher belief set** from `$.composition` (torp admission + misalignment prior); see below |
| **Scores** **#156** | Per-axis tech ceilings from same `$.composition` rows (**inference component tech-gap prior**) |
| Reports ingest | Strong evidence for loss/trade row selection |
| Export ensure orchestration (#109) | Background unwind when fleet@N requires deep scores chain; per-player provenance drives missing-step sets |
| **Fleet gap-fill coordinator** ([#161](https://github.com/SteveDraper/Planets-Console/issues/161), scope [#179](https://github.com/SteveDraper/Planets-Console/issues/179)) | Historical; **deleted by [#204](https://github.com/SteveDraper/Planets-Console/issues/204)** — orchestrator DAG + singleflight replaces it (see section 5.1) |
| **Fleet F7** (ADR 0004) | Per-player persistence, provenance, table stream -- [#163](https://github.com/SteveDraper/Planets-Console/issues/163) epic; section 15 |
| **#143** | Neutral scores-inference revision for fleet refetch; superseded for refinement updates once F7 stream ships |
| **Player color Settings** [#289](https://github.com/SteveDraper/Planets-Console/issues/289) | Settings UI for **player color mode** (per-player overrides + diplomacy-family); #128 ships defaults + storage seam; [ADR 0013](adr/0013-player-color-resolution-context.md) |
| **Fleet sidebar color key** [#303](https://github.com/SteveDraper/Planets-Console/issues/303) | Small always-visible player-color swatch + full-label `title` on fleet player visibility rows (section 8.1) |
| **Fleet heading trails** [#290](https://github.com/SteveDraper/Planets-Console/issues/290) | Map rays for known heading/speed (observed ships); optional multi-turn forward/back opacity ramp; stream wire enrichment |

### `$.composition` export branch (#154)

Per-player, scoped by `player_id`. Materialized from active `FleetShipRecord` rows for the scoped player(s). Feeds **#87** / **#156** via analytic export query at prior turn (see [design-analytic-exports.md](design-analytic-exports.md)); production wiring **#133**.

**Belief-set rule (scores inference):** component ids on a row come from **known** field constraints **or** from every **fleet build option set** on inferred rows (union of consistent tuples -- no per-field Cartesian product, no top-1-only slice). Scores inference is a first-class signal; sightings alone are insufficient because **known** launchers do not promote from inference on later turns.

| Path | Shape | Rule |
|------|-------|------|
| `$.composition.hullTypes` | `{ "<hullId>": <shipCount>, ... }` | Belief-set hull ids (known or any option set) |
| `$.composition.engineTypes` | `{ "<engineId>": <shipCount>, ... }` | Belief-set engine ids (known or any option set) |
| `$.composition.beamTypes` | `{ "<beamId>": <shipCount>, ... }` | Belief-set beam ids with positive id |
| `$.composition.launcherTypes` | `{ "<torpId>": <shipCount>, ... }` | Belief-set launcher/torp ids with positive id (**inference fleet launcher belief set** for #87) |
| `$.composition.torpedoTypesLoaded` | same histogram shape | Loaded-torp ids on rows when persisted (future); empty in v1 |
| `$.composition.maxTechLevel` | `{ "hulls"?, "engines"?, "launchers"?, "beams"? }` | Max `techlevel` from turn catalog over ids present in the matching type histogram for that axis |

Unknown-only, bounded-only, and region field constraints contribute no ids until resolved to known or option-set tuples. Known zero for beams/launchers (no fitted weapons) is excluded. Turn 1 baseline: empty histograms and `{}` `maxTechLevel` (scores inference treats absent overlay like empty belief set).

---

## 15. Per-player persistence, provenance, and stream (F7)

Parent epic and slices implement [ADR 0004](adr/0004-fleet-per-player-persistence-and-ensure-provenance.md). Shippable phases; each slice includes tests and doc updates.

| Slice | Issue | Deliverable |
|-------|-------|-------------|
| **F7 epic** | [#163](https://github.com/SteveDraper/Planets-Console/issues/163) | ADR 0004, design docs, slice tracking |
| **F7.1** | [#164](https://github.com/SteveDraper/Planets-Console/issues/164) | Per-player `ledgers/{playerId}` persistence, provenance wire types, legacy snapshot migration, unit tests |
| **F7.2** | [#165](https://github.com/SteveDraper/Planets-Console/issues/165) | Per-player materialization chain; honest provenance on write; shared turn-context reads for id bounds |
| **F7.3** | [#166](https://github.com/SteveDraper/Planets-Console/issues/166) | Ensure/probe `is_ensure_satisfied` and fleet export gates use provenance; fleet compute does not short-circuit on partial ledgers |
| **F7.4** | [#167](https://github.com/SteveDraper/Planets-Console/issues/167) | Per-player invalidation when scores rows change; turn-reload hooks |
| **F7.5** | [#168](https://github.com/SteveDraper/Planets-Console/issues/168) | Fleet table NDJSON stream (Core scheduler + BFF); event schema and integration tests |
| **F7.6** | [#169](https://github.com/SteveDraper/Planets-Console/issues/169) | Frontend per-player stream connect; tile-level updates; reduce dependence on [#143](https://github.com/SteveDraper/Planets-Console/issues/143) revision bump |

**Stream sketch (F7.5):** connect with `playerIds[]`; admit all requested players (cached finals may short-circuit), then multiplex per-player event queues onto one wire -- events tagged with `playerId` (`ledger_updated`, `record_refined`, `provenance`, `complete`, `error`; exact wire in implementation). Pool completions for any admitted player reach the SPA as they finish (completion-order, not admission-order serialization). Background ensure from [#109](https://github.com/SteveDraper/Planets-Console/issues/109) may share the same per-player outstanding-work queue built from provenance gaps.
