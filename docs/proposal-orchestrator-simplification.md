# Proposal: simplify the compute orchestrator and speed up cold runs

Status: agreed. The work is tracked in [epic 873](https://github.com/SteveDraper/Planets-Console/issues/873). The review changed no product code. Based on `6f086bbf`, reviewed 2026-12-24. Phase 0 has since been done; its section gives the results.

## Summary

The slowdown that matters is from the mid-teens up to the ship limit, and it is worst in the packaged app. This order is built around that.

1. **macOS was throttling the packaged app, and that is now fixed.** It has no window, so macOS put it into App Nap, which made a cold run more than twice as slow. With App Nap turned off it matches an unpackaged run (phase 0, done).
2. **Two quick changes cut turns 14-35 from about 204 s to about 139 s** and memory from about 3 GB to 1.3 GB (phase 1).
3. **After that, the solver is about three quarters of the work, and 84% of its effort finds nothing.** Offer Fast, Balanced and Thorough levels. Balanced takes about 103 s and answers as many rows as today (phase 2).
4. **The orchestrator is not where the CPU goes**, but it is larger than its three users need. Its best simplification is to declare fleet's dependency on same-turn scores (phases 3 to 5).
5. **One process per player would give roughly another 1.8x** in these turns (phase 6, decide later).

## How it was measured

- Workload: game 628580, viewpoint 8, 11 players. Fleet table for turn 10, Backfill on, no stored analytics. That is 88 fleet nodes, 88 scores nodes, 548 tier steps and 2,136 solver calls.
- Machine: M5 Max, 18 cores, other programs running. Default 8 workers unless stated.
- The real service stack ran on scratch copies of the data, with each idea patched in at run time.
- The baseline ran three times (87.7, 86.7, 86.4 s). Other results are single runs.

| Run | Wall time | CPU time |
|---|---|---|
| Current code, 8 workers | 86-88 s | 141 s |
| Current code, 1 worker | 135 s | 136 s |
| Fleet interpreter step moved to a thread | 88 s | 142 s |
| Solution announcements grouped per solve | 84 s | 138 s |
| **Shared cut variables** | **61 s** | **104 s** |
| One process per player (11) | 41 s | 227 s |
| One process per player + shared cut variables | 30 s | 186 s |

Eight workers are only 1.6x faster than one. Most tier-step time is Python, which runs one thread at a time. Only the solver itself runs in parallel.

### Longer runs

These three ran side by side, so compare CPU and memory rather than wall time. Each cell is CPU seconds for those turns, then memory footprint at the end.

| Turns | Current code | Shared cuts | Shared cuts + release finished work |
|---|---|---|---|
| 1-10 | 166 s, 2.2 GB | 122 s, 2.5 GB | 124 s, 2.1 GB |
| 11-20 | 274 s, 4.3 GB | 189 s, 4.7 GB | 195 s, 2.2 GB |
| 21-30 | 205 s, 4.1 GB | 210 s, 6.3 GB | 219 s, 2.3 GB |
| 31-45 | not run | 136 s, 7.4 GB | not run |

- The shared-cut saving is about 30% of CPU through turn 20 and nothing from 21 to 30. Over all 30 turns it is 19%. These runs competed for the machine; the separate runs for turns 14-35 below are the better guide to wall time.
- The solver's share of CPU rises from about 40% (turns 1-10) to about 66% (turns 21-45), so threads already do better later in a game.
- Turns past 45 were not timed.

### Mid-teens to the ship limit

Turns 14-35 of the same game: about 170 ships at turn 14, reaching the 500-ship limit around turn 34. Each run started from the same stored turn 13.

| Run | Wall time | CPU time | Memory footprint |
|---|---|---|---|
| Current code (2 runs) | 203 s, 205 s | 453 s, 468 s | 3.1 GB, 2.8 GB |
| **Shared cuts + release finished work** (4 runs) | **133-144 s** | 367-396 s | 1.2-1.4 GB |
| Same, one process per player | 79 s including startup | - | up to 0.9 GB each |

- No single player holds everyone up. The slowest player finished at 141 s and six others between 120 s and 135 s.
- The slow rows are spread out: the heaviest 10% take 24% of the CPU.
- This game had only 1-2 minefields visible before turn 35, so heavy minefield turns are not covered.

## Phase 0 (done): stop macOS throttling the packaged app

The packaged app [runs a Mac event loop without a window](../packages/server/server/process_host/native_macos.py#L57), and the browser is in front of it. macOS therefore put it into App Nap and ran its work at background priority. [Pull request 894](https://github.com/SteveDraper/Planets-Console/pull/894) turns App Nap off when the app starts.

The real packaged app, on turns 14-25 with scratch data:

| Run | Wall time | Process priority |
|---|---|---|
| Not packaged | 139 s | 31 |
| Packaged, before the fix (2 runs) | 345 s, 336 s, both an error at the 300 s wait limit | drops to 4 |
| **Packaged, with the fix** (2 runs) | **136 s, 137 s** | stays at 46 |

### How the cause was found

Before that, I froze the benchmark with PyInstaller and ran the same turns in a stand-in app using the same event-loop code:

| Run | Wall time | Process priority |
|---|---|---|
| Not packaged | 136 s | - |
| Packaged, run directly | 138 s | - |
| Packaged, opened as an app, no event loop | 139 s | 46 |
| **Packaged, opened as an app, with the event loop** (2 runs) | **over 300 s, hit the wait limit** | **4** |
| Same, asking macOS for user-initiated activity (2 runs) | 153 s, 156 s | 20 |
| Same, with App Nap turned off for the app | 143 s | 46 |

- Packaging itself costs nothing. The event loop without a window does.
- **The fix:** the app registers `NSAppSleepDisabled` for its own process before it creates the Mac application object. Nothing is saved to the user's preferences. Turning App Nap off worked better than an activity request, so it is always off. The idle app used about 0.1 s of CPU in two minutes. [ADR 0027](adr/0027-console-package-bundler-and-process-host.md) records the choice.
- **Likely cause of [the 2.4x packaged gap](https://github.com/SteveDraper/Planets-Console/issues/545).** That ticket's own case has not been measured again, so it is still open.
- **Not yet timed:** a normal launch with the browser open in front. The runs above opened the app in the background without a browser tab.
- **Still to do, keep it fixed:** end users get the packaged app, so it should stay close to an unpackaged run. [Add a release check](https://github.com/SteveDraper/Planets-Console/issues/875) that runs the same workload both ways, with the app in the background, and fails if the packaged run is more than about 10% slower.
- **Still to do, Windows:** it has its own power saving for background apps. [Whether that affects the Windows package](https://github.com/SteveDraper/Planets-Console/issues/876) has not been checked.

No release up to 0.1.11 has the fix. That includes 0.1.3, where the slowdown was first noticed. Older versions also had other causes that have since been fixed.

## Phase 1: quick wins

### 1a. Share the cut variables

[`add_no_good_cut`](../packages/api/api/analytics/military_score_inference/near_best_structural_search.py#L118) stops the solver from returning an answer it already found. For every held answer it adds one new variable and two constraints for *every* action and ship combo. Most of those say the same thing: "this count is not 0".

Create one variable per (count variable, value) and reuse it in every cut. The map must be copied when a built model is cloned.

- **Benefit:** 29% less wall time and 26% less CPU on the 10-turn run. With 1b, about a third less wall time on turns 14-35.
- **Correctness:** both encodings gave exactly the same solution sets on 400 small random models, checked against brute force and including clones.
- **Risk:** the solver can still reach equally valid answers in a different order. Saved solution lists differed in 18 of 88 rows, against 13 of 88 between two runs of today's code. The number of answers or the top answer differed in 3 rows in both cases. Run the inference corpus before merging.

### 1b. Release finished work

Two things keep finished rows alive:

- [`export_snapshot_for`](../packages/api/api/analytics/export_context.py#L132) keeps snapshots as long as the query context, and every finished node keeps its context.
- Finished scores nodes keep the full result, including [`actionCatalog`](../packages/api/api/analytics/military_score_inference/analytic.py#L196). That was 247 MB as JSON for 88 nodes. The saved rows I looked at were 26-45 KB each.

Give snapshots a bounded life, and have a completed node keep only what later readers need. Disabling both together held memory flat for about 3% more CPU. I did not measure them separately.

- **Risk:** the Diagnostics scores tab reads `actionCatalog`. Check where it gets it for finished rows before removing it (decision 1).
- This is evidence for [the retained-heap issue](https://github.com/SteveDraper/Planets-Console/issues/526), which asks for a cause before any eviction policy.

### 1c. Avoid needless decoding

- [`has_final_ledger`](../packages/api/api/analytics/fleet/persistence.py#L466) loads the whole ledger to answer a yes/no question. Ledgers average 29 KB at turn 10 and 718 KB at turn 111, so this grows with the game.
- [`_persist_finalization`](../packages/api/api/analytics/fleet/compute_orchestration.py#L408) decodes a full ledger only to check its player id.
- Both homeworld steps turn the game turn into JSON and straight back, in the same thread.

The gain is small at turn 10 and should grow later. I have not measured it.

## Phase 2: stop fruitless solver searches sooner

Each row has a fixed allowance of solver effort. In turns 14-35:

- 84% of all solver effort went to searches that used up their limit without finding any answer. An empty search passes nothing on to the next one.
- About half of that was on rows that ended with answers anyway. The other half was on rows that ended `time_limited` with none.
- The torpedo-free first pass added on 23 December accounts for about half of the empty effort.

### Offer three effort levels

Let the user choose how long to wait. I scored several limits against what the players really built, taken from each player's own stored view of this finished game. 122 of the solved rows had real builds.

| Setting | Row limit | Tier limits | Time, turns 14-35 | Rows with an answer | Top answer has the right hulls | Right hulls in any listed answer |
|---|---|---|---|---|---|---|
| **Fast** | 1.0 | as today | 77 s | 76 | 15 | 31 |
| **Balanced** (new default) | 2.0 | as today | 103 s | 86 | 15 | 35 |
| Today | 4.1 | as today | 135-144 s | 86 | 15 | 35 |
| Double | 8.2 | doubled | 163 s | 100 | 18 | 37 |
| **Thorough** | 16.4 | 4x | 243 s | 113 | 16 | 35 |

All rows include the phase 1 changes. "Hulls" compares ship types only, not engines or weapons.

- **Balanced loses almost nothing against today.** Across all 198 rows, one lost its answers and another gained some.
- **More effort explains more rows, but does not make the top answer more reliable.** It was right 15 to 18 times in 122 at every setting. The labels should promise "more complete", not "more accurate". Better ranking of the answers would be separate work.
- **Raising only the row limit would do little.** Each tier has its own limit, and together they add up to about 4.5. Thorough must raise both. For the lower levels, cutting only the row limit worked better: halving both took 114 s and answered 76 rows.
- These values come from one game and need a corpus run before they are fixed.

**How it should behave**

- Store the choice per game on the server, as Backfill earlier turns is, so the console and agents get the same results.
- Save the level with each row, and whether any search was cut off. Saved rows record neither today.
- Lowering the level affects only new work. Better saved rows are kept.
- Raising it re-runs only rows that were cut off at a lower level, and only when their turn is opened. This needs care: a changed row can also change that player's later turns.
- Rows already running finish at the level they started with.
- Effort is counted in solver steps, not seconds, so a level should give the same answers packaged or not, on fast and slow machines. Only the wait differs. ADR 0032's rule that hosts must agree then applies per level.

**Repeated torpedo-free passes (done):** after an empty torpedo-free pass, the row's next search was another one in 284 cases, and 282 of those were empty too. They used about a quarter of all solver effort. Stopping after the first saves about 5-7% of the time at every level; the row's later steps now skip the pass and still run their full search ([883](https://github.com/SteveDraper/Planets-Console/issues/883)).

## Phase 3: delete what nothing uses

The first row below, the interpreter and process backends, is done ([885](https://github.com/SteveDraper/Planets-Console/issues/885)).

| Remove | Why |
|---|---|
| Interpreter and process backends, the packaged-build remap, their diagnostics | The only user is fleet's [`observation_leg`](../packages/api/api/analytics/fleet/compute_plane/observation_leg.py#L20), which copies about five values. The real fleet work happens when the result is saved, in the main interpreter. Moving the step to a thread changed nothing. |
| The `park` outcome and `wake_if_parked` | No analytic returns it. |
| Scope `parameter_fields` | No analytic sets it. |
| `AnalyticQueryContext.query()` | No production caller found. |
| The scores `materialize` step | It builds an export tree, and the review found no later step reading it. |

This would also close [the packaged-interpreter spike](https://github.com/SteveDraper/Planets-Console/issues/668) and [the executor band-order issue](https://github.com/SteveDraper/Planets-Console/issues/687) as no longer needed. If phase 6 goes ahead, it needs a different design from today's per-step process backend, so little is lost.

**Risk:** low. It amends ADR 0005, which names interpreters as the preferred backend for fleet.

## Phase 4: declare fleet's dependency on scores

This is the main architectural change.

**Today:** fleet's final step needs scores for the same turn, but that is not declared. The step runs, fails with `FleetScoresEvidenceOpenError`, and the orchestrator recovers: it adds the dependency, restarts scores and runs the step again. In the cold run this happened 88 times for 88 fleet nodes, so it is the normal path, not an exception.

**Proposed:** let a step declare what it needs before it starts. Fleet's final step declares scores for the same turn and player. The node waits as it does for any other dependency.

This removes the persist-deferred recovery: the special exception, the grafted edge, the requester tracking, the "recovery changed nothing" check and the recovery failure path. Fleet is its only user.

**What the design must keep:**

- The approximate ledger is still saved, and shown, before scores finishes.
- Catch-up hops must not start a solve, so the declaration has to depend on the kind of run.
- Eliminated players need no scores.
- A finished scores node whose evidence is open again must be replaced, which the forced restart does today.

**Then:** move fleet's real work out of the save callback and into its steps. Saves run one after another in whichever thread is draining the queue, so heavy work there delays unrelated nodes.

**Risk:** medium. It touches ADR 0005 and ADR 0006 and needs a design note first. The speed gain is small; the reason to do it is fewer states and fewer bugs.

## Phase 5: do less under the global lock

- [`_decide_root_registration`](../packages/api/api/compute/orchestrator_submission.py#L419) plans the graph under the lock, and planning can read storage. The chain has already been walked once outside the lock.
- [`_maybe_short_circuit_satisfied`](../packages/api/api/compute/orchestrator_step_execution.py#L384) checks saved results on every step, also under the lock. Checking when a node first becomes ready should be enough.
- Several steps scan every node, and finished nodes are never removed. Keep a reverse-dependency index and a count of live nodes instead.

Threads spent 200-245 thread-seconds waiting for this lock in the 10-turn run, although it was held for only about 20 s. Most of that wait comes from Python running one thread at a time, so **do not expect much throughput**. Grouping announcements cut dispatch passes by more than half and saved about 2%. The gain is steadier response while a run is in progress, plus simpler code.

## Phase 6 (decide later): one process per player chain

Each player's turns depend on each other, but players are nearly independent, so a player's whole chain is the natural unit.

- **Best case:** 41 s against 86 s today, or 30 s against 61 s with shared cuts. Solver calls were the same.
- **Limit:** the slowest player alone takes 33 s today, so more processes would not help further.
- **Turns 14-35:** 79 s including startup, against 133-144 s with the quick wins alone.
- **Cost:** 61% more total CPU on turns 1-10, and up to about 2 GB of resident memory per process.
- **Open questions:** who writes storage, how cancel and live progress cross processes, and packaged builds.

Earlier work moved a single solve or a single tier to a process, and [was not adopted](https://github.com/SteveDraper/Planets-Console/issues/504) because cheap steps in the packaged app stayed slow. A whole chain sends far less between processes, so that result does not settle this.

Python without the global lock would be simpler, but the solver library (OR-Tools 9.15) has no macOS build for it today.

## Larger ideas, not recommended yet

- **Let the scores node own its solver state.** One running row's state now lives in six places. Estimated 900-1,200 fewer lines, but high risk.
- **One queue per table stream.** Estimated 800-1,000 fewer lines, at medium to high risk.
- **Remove the second fleet path in `fleet/chain.py`.** Estimated 600-700 lines. One export path still uses it.
- **Trim fleet event history.** Events are 88% of the largest ledger. Keeping the first and last per record shrinks it from 3.3 to 0.7 MB, but changes exported data.

These line counts and usage claims come from the read-only review and were not tested.

## Leave alone

- One solver thread per solve, and threads for live scores work.
- The atomic "check the epoch, then write" step and the rule that a final ledger is never replaced by an approximate one.
- Separate checks for discarding running work and for trusting saved work. They look alike but answer different questions.
- The background lane, turn-fetch limits and turn-stored ordering.

## Possible bug seen on the way

[`_policy_step_diagnostics`](../packages/api/api/analytics/military_score_inference/policy_ladder_tier_finish.py) builds its list of buildable hulls without passing the user's hull mask, so Diagnostics may list hulls the user excluded. I read this in the code but did not reproduce it.

## Decisions made

These are also listed in [the epic](https://github.com/SteveDraper/Planets-Console/issues/873). Each links to the ticket that carries it out.

1. **May Diagnostics lose the full action catalog for finished rows?** Yes, with a check first. The catalog stays available while a row runs and is dropped once it finishes. If that would lose something users rely on, it is rebuilt on demand. ([878](https://github.com/SteveDraper/Planets-Console/issues/878))
2. **Delete the interpreter and process backends, or keep them for later?** Delete them. Prior mining has its own process pool, which stays. ([885](https://github.com/SteveDraper/Planets-Console/issues/885))
3. **Does phase 4 need a design note before any code?** Yes, with review passes until one is clean. ([888](https://github.com/SteveDraper/Planets-Console/issues/888))
4. **When the effort level is raised, when do cut-off rows re-run?** When their turn is opened. Only cut-off rows re-run, and lowering the level never replaces a better saved row. This also starts with a design note, because a re-run row can change that player's later turns. ([881](https://github.com/SteveDraper/Planets-Console/issues/881))

## Limits of this review

- One game, one machine and mostly single runs.
- Turns past 45, Windows and the browser streams were not timed. The real packaged app was timed only for turns 14-25.
- In the per-process test each process saw only its own player's ledgers, so some evidence from other players was missing.
- The exact chain of references that keeps finished rows alive was not fully traced. The memory effect of removing both holders was measured.
