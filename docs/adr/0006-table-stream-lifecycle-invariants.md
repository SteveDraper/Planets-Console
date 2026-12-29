# Table-stream lifecycle invariants (anti-thrash)

Status: accepted

## Context

Scores and fleet table streams share multiplex/connect infrastructure ([ADR 0004 addendum](0004-addendum-table-stream-session-framework.md)) and submit work through the process-wide compute orchestrator ([ADR 0005](0005-compute-orchestrator.md)). While closing concurrency thrash (cancel-after-unregister persist races, soft-park hangs, dual drain ledgers), implementation briefly oscillated across several cancel/persist memory designs:

- UUID tombstones for cancelled runs
- Process-lifetime / FIFO cancel fences
- Retained `CANCELLED` RowRun shells as persist denial
- A scope-keyed record of the cancelled run, read by a persist decision separate from the write
- Dual drain ledgers (`finished_run_ids` vs `multiplex_closed`)
- Orchestrator demand / ENSURE auto-wake of parked nodes

Those experiments converged on a multi-plane ownership model. Reopening “where a cancel is remembered” or adding a second persist gate beside the ladder claim question (§3) restarts the thrash. This ADR freezes the invariants.

Full behavioral specification: [design-compute-orchestrator.md](../design-compute-orchestrator.md) (table-stream relationship section). Shared framework modules: [ADR 0004 addendum](0004-addendum-table-stream-session-framework.md).

## Decision

The following are **invariants**, not preferences. A bug that seems to need a new store, fence, shell phase, or parallel cancel API is a design discussion first -- not a local `if` in persist or teardown.

### 1. No cancel memory (scores)

Scores keeps no record that a run was cancelled. A cancel drops the run's shell, and with it the scope's ladder stamp when the stamp names the run. That alone refuses the run's saves (§3): a save may write only under the scope's current stamp, and a cancelled run's stamp is gone.

- Never a retained shell phase (`RowRunPhase` is `REGISTERED` | `DETACHED` only).
- Never a UUID tombstone set, a cancel-fence side table or a per-scope record of the cancelled run.
- Anything that must know a run was cancelled after its stamp is gone amends this ADR first.

### 2. Drain closed

Drain-closed is only `RowStreamResolution.multiplex_closed`, written/read through `streaming.table_stream.stream_drain` (`close` / `reopen_if_soft` / `is_closed` / `seal_canceled`).

- No parallel finished-set on controllers or adapters.
- A row's queued terminal is the last event delivered for its run. Both multiplex loops (`iter_multiplexed_stream_events` and `drain_available_multiplex_events`) read a row through one reader, `multiplex._yield_row_event`, which closes the drain, yields the terminal and stops, even mid-expansion of one raw event. Anything queued after it (a `work_accepted`, a late `ledger_write`) stays unread.
- A run's paint precedes its results. A re-admit puts its paint on pending wire before it submits its run, so `_yield_row_event` yields pending wire after it takes an event from the row's queue and before it delivers that event. It then drops the event if that wire held the run's terminal, if the run's cancel token is set (which also seals the run), or if a newer run has replaced this one on the row: the newer run's paint may be delivered already, and an older result must not land on it.
- Cancel silence is one operation: `stream_drain.seal_canceled` (FSM `CANCELED` + drain closed).
- Exactly two justified **immediate or token-observed** seal callers: multiplex (generic token-observed, any analytic) and scores `apply_scores_row_lifecycle(CANCEL)` (immediate). A second seal is a no-op.
- A failed re-admit closes its row through pending wire, not the session queue: `TableStreamControllerBase.close_failed_readmit` pushes the analytic's terminal for the row (`readmit_failure_terminal`: its error, or a result shown in the error's place) onto `pending_wire_events`, which the multiplex yields before it checks a cancel token, and closes the drain, only while the attempt is still the player's latest and the analytic admits the failure. Scores admits through `transition_soft_provisional`, so the row is `SOFT_PROVISIONAL` and the orphan node's later outcome repaints it: a durable completion upgrades it, and an empty completion repaints the admission wire when admission can paint and otherwise leaves the error. A row already cancelled stays silent. Scores releases the failed run by `DETACH` (§4); fleet by token-only `cancel_player_run` (§7).

### 3. Whether a save may write (scores)

A tier step's row save may write only while its **ladder claim** is still the scope's current one. That is one question, `tier_row_run_registry.is_current_ladder_claim(scope, stamp)`: the scope's `TierLadderStamp` must equal the stamp the step's claim wrote, which the job wire and the persist payload carry as `ladderStamp`.

- The whole stamp is compared (run id, node execution generation, scores epoch), so a newer execution's claim refuses an older one's save also when both name the same run.
- No stamp means no save. A cancel, a retire and the node's end each release the stamp; `DETACH` keeps it, so a detached step still saves.
- The question is asked inside the lock that serialises the player's row saves (`scores.epoch.player_row_saves_held`, the player's hull mask key lock), and the write is made in the same hold. A save that stalled before the lock while a newer run claimed the scope therefore writes nothing.
- `TierRowPersistGuard` owns the order: the player's row-save lock; the claim question, under the registry's lock, which is released again; then `ScoresEpochPersistGuard`, which takes fleet's generation lock for the scores epoch. The question comes before that lock because no other lock may be taken inside it.
- A save already past the question cannot be refused, so a newer run waits for it: right after its claim, before it solves, its wire build reads the stored row inside the same lock. It ends without solving when that row is one it should show (`stored_row_use`). A run that has started its ladder is not asked again: the answer was to solve, and no older save can land after it. A run whose ladder rebuild still waits is asked at every claim, because the orchestrator discards an answer whose scores epoch moved before the claim.
- A refused claim raises `RowRunPersistRefused`, which the persist policy catches: a silent no-write, with no evidence loss and no notification. A stale scores epoch raises `DiscardedWorkRefused`, so a node that is still live is queued again.

A cancel that lands before the question refuses the save; one that lands after it does not stop the write. The save does not retire the run's shell: the node's end releases the stamp and retires a `DETACHED` shell. Production persist policy must not read `RowRunPhase` beside the claim question. Stream-resolution FSM state does not gate persist.

### 4. Lifecycle mutation (scores)

Detaching, cancelling or retiring a run (its shell, the cancel seal and the session token cancel) goes only through `apply_scores_row_lifecycle` (`RowLifecycleOp`: `DETACH` | `CANCEL` | `RETIRE`).

- No parallel `cancel_intent` module or second cancel entrypoint.
- Scheduler `abort_scope` and stream-map pops stay on the scheduler plane (outside the lifecycle command), invoked from `cancel_run` after CANCEL -- not from DETACH.
- The tier registry applies the same RETIRE side internally, without a new op, when a `tier_solve` ladder claim stamps one run for a scope, the top of the scope's ranking (the latest stream run, then the stamped run, then the earliest background run; `tier_row_run_registry._rank_scope_runs_locked`): every other `REGISTERED` or `DETACHED` run for that scope is retired (ladder hand-over), as a `DETACHED` shell whose ladder lost the scope already was. Until that claim, a run that loses the ranking stays registered, so it can win once the runs above it leave.
- `DETACH` keeps a shell, as `DETACHED`, only while the scope's ladder stamp names it (a mid-ladder row that may resume, be handed over or persist late). Any other run has no step in flight and no persist to come, so `DETACH` applies the RETIRE side to it ([#698](https://github.com/SteveDraper/Planets-Console/issues/698)).
- A ladder rebuild ([#656](https://github.com/SteveDraper/Planets-Console/issues/656)) replaces a run's ladder without a lifecycle op: the shell and its phase are unchanged.
- `CANCEL` takes a run id or a guarded target, `StampedLadderRun(scope, execution_generation)`: the run the scope's tier-ladder stamp names for that scores node execution. The registry drops the shell the stamp names, and the stamp with it, in one hold, and only while the stamp still has that generation; a stamp written for a newer execution is untouched. This is the same op through the same entry point, not a second cancel API.
- Two orders reach CANCEL. Explicit `cancel_run` applies CANCEL, then aborts. When the orchestrator aborts first (a game change stopping a walk), the scores scope-outcome listener applies CANCEL on the stamped target for the aborted execution, in place of its plain stamp release, then forgets the run on the scheduler plane. In either order the CANCEL releases the stamp, so it refuses a save that has not yet asked its claim question; a save that has asked may still write (§3).
- An intentional abort is not a row terminal. `ScopeLifecycleSnapshot.is_intentional_abort` (failed with `ComputeScopeAbortedError`) is the one test, read by the scores listener above and by the fleet listener (§7). Whoever ended the node owns the row's next step: an explicit cancel re-admits or tears down the row itself, and a settle reschedules the live rows whose own root it stopped (`analytics/walk_row_reschedule.py`, through `OnWalkStreamController.reschedule_player`). The **Backfill walk stop** does this in its follow-up, after its drain, so a row still open on the game (a second tab, or a stop that arrives late) restarts its walk instead of erroring or hanging.
- A `tier_solve` claim made for an execution that has already ended changes nothing: it neither stamps nor retires, so a late wire build cannot take a reopened stream's run.

### 5. Scores has no soft wait

A scores ``tier_solve`` step never waits for a wake:

- A tier terminal whose status does not close turn evidence is a broken
  contract: the step raises ``ScoresTierOutcomeError`` and the node fails. There
  is no soft stream row for it; the stream sees the failure through
  ``SCOPE_OUTCOME`` like any other failed node.
- A step that finds its claimed RowRun gone returns ``continue``, and the
  rebuilt wire re-claims, admits, skips on closed evidence or raises.

The only ways a scores node is reopened are the stream reschedule (a plain
``force_fresh`` ``tier_solve`` submit) and fleet's persist-deferred recovery
below.

- Entering the DAG does not make a dependent wake a ``waiting_deps`` / parked
  node. Every fresh submission (``_apply_root_registration``) does re-resolve the
  readiness of every ``waiting_deps`` and ``ready`` node, so an unrelated submit
  can promote a waiting node whose dependencies are complete; nothing relies on
  that as a wake.
- Admission's soft-provisional claim is stream policy
  (``stream_terminal_policy``), not DAG completion.
- **Fleet's reopen:** when fleet finalization persist refuses for open turn
  evidence, it raises ``FleetScoresEvidenceOpenError`` carrying a
  ``PersistDependencyRecovery`` of the scores scope from ``tier_solve``.
  Orchestrator persist-deferred recovery then ``submit``s that scope with
  ``force_fresh=True``, which recreates absent or terminal nodes and attaches to
  a live one. Fleet must **not** also submit scores for the same reopen -- that
  would be a second encoding of one policy. If fleet defers again at the same
  invalidation generation after that recreation completed, the orchestrator
  fails fleet with ``PersistDependencyRecoveryExhaustedError`` instead of
  recreating scores again. Details:
  [design-compute-orchestrator.md](../design-compute-orchestrator.md).

Generic orchestrator ``park`` / ``wake_if_parked`` machinery may remain for
non-scores use; scores production no longer emits ``outcome="park"``.

### 6. Overlay / observation locks stay out of lifecycle PRs

Fleet observation option-lock refine (foreign-hull drop, keep-prior empty refine, hull catalog masks) is a separate plane from cancel/persist/drain. Do not bundle observation-lock fixes into lifecycle ownership changes.

### 7. Fleet cancel (intentional asymmetry)

Fleet does **not** adopt scores shell/ladder-stamp machinery.

- `cancel_player_run` is **token-only** (cancel session token + drop scheduler map).
- Drain silence uses the generic multiplex token-observed `seal_canceled` path.
- No `abort_scope` on fleet cancel; reschedule submits with `force_fresh=True`.
- Fleet reschedule passes no run lookup: it cancels only the installed row's run, and a run from an overtaken attempt is released by that attempt's own install.
- The fleet scope-outcome listener paints no error for an intentional abort of any node on a row's chain (§4); the settle that ended it reschedules the row.

Copying scores retained shells / ladder stamps into fleet to “unify cancel” is out of scope unless a future ADR revises this asymmetry.

## Consequences

- Whether a scores save may write is decided only by the ladder claim question and the scores epoch, asked in the hold that writes the row (§3).
- New cancel/persist races are fixed inside the existing planes (ladder claim, `stream_drain`, lifecycle op, wake reasons) or by amending this ADR.
- Design doc table-stream section and ADR 0004 addendum defer to these invariants for ownership; ADR 0005 remains the orchestrator singleton decision.
- Tests for lifecycle should stay split by ownership plane (shell/ladder claim, drain/resolution, detach persist, scope preempt) so the next race fix does not grow a single scrapbook suite.

## See also

- [design-compute-orchestrator.md](../design-compute-orchestrator.md)
- [ADR 0004 addendum](0004-addendum-table-stream-session-framework.md)
- [ADR 0005](0005-compute-orchestrator.md)
