# ADR 0004 addendum: shared table-stream session framework

Status: accepted (addendum to [ADR 0004](0004-fleet-per-player-persistence-and-ensure-provenance.md))

## Context

Scores table inference stream and fleet table NDJSON stream (ADR 0004 section 6) duplicated connect orchestration, multiplex draining, scope ownership, registry attach/detach, and controller lifecycle mechanics. Near-term lifecycle alignment reduced behavioral drift but left ~300 lines of parallel code per analytic and a scope-teardown gap on early connect exit paths.

## Decision

Extract a **thin shared framework** under `packages/api/api/streaming/table_stream/`:

| Module | Responsibility |
|--------|----------------|
| `multiplex.py` | Generic round-robin drain over per-row `event_queue`, `is_stream_active`, `wake_event`, terminal-type predicate |
| `scope_guard.py` | `TableStreamScopeGuard` composed into both schedulers (`begin_scope_locked`, `owns_table_stream_locked`, `end_table_stream_locked`, called under the scheduler lock); each scheduler exposes `begin_scope`, `owns_table_stream` and `end_table_stream`, which take its lock and call them |
| `scheduler_orchestrator_attachment.py` | One scope-outcome listener per scheduler, plus an optional dispatch gate (scores pause). Registered once on the live process orchestrator, outside the scheduler lock. Stream begin, preempt, and end do not register or unregister these callbacks |
| `registry.py` | Generic scope-keyed controller registry (attach/detach, in-place reschedule lookup). Publishes an immutable snapshot that readers take without a lock; writers compare-and-swap |
| `controller_base.py` | Shared controller state (`pending_wire_events`, `wake_multiplex`, scheduled-row map, per-player `admission_attempts`); safe reschedule lock choreography (`reschedule_one` / `reschedule_all` / `install_admission_dispatch` -- never hold `stream_lock` across cancel, schedule, or orchestrator submit). Each re-admit is an `AdmissionAttempt`: only starting an attempt bumps the player's number, and only the latest attempt installs (`install_admission_dispatch(attempt, dispatch, mode=...)`) or closes. A player's re-admit runs contained from its cancel through its submit; on failure `close_failed_readmit` pushes the analytic's terminal for the row (`readmit_failure_terminal`: its error, or a result shown in the error's place) onto pending wire and closes the installed run's drain (unless the analytic's `admit_readmit_failure` says the run was cancelled), then `release_attempt_run` drops the attempt's run. `release_attempt_run` is the one release for any run an attempt no longer wants: failed, stale or rolled back on a lost scope. `_push_pending_terminal_locked` is the one "push a pending terminal and close its drain" encoding |
| `connect.py` | `TableStreamConnectPolicy`, `AdmissionAttempt`, `AdmissionSubmit` and `AdmissionDispatch`. `AdmissionDispatch.schedule_failed` means only that the stream lost its scope while scheduling: the stream is ending, so nothing is installed or closed for it |
| `scoped_connect.py` | `iter_table_stream_connect_with_scope`: catalogs the registries (`registry_bootstrap`) before attach, outside every lock, starts the scheduler's off-lock runner, claims the scope, runs admission and multiplex, and in its `finally` detaches the controller and posts the scheduler's `end_table_stream` to its off-lock runner |
| `stream_scheduler.py` | `TableStreamScheduler`: `begin_scope`, `end_table_stream(scope, token, /)`, `off_lock_runner` (an `OffLockRunner` from `api/off_lock_runner.py`: one thread per scheduler that runs posted stream ends in post order, closed for good by the scheduler's shutdown) |
| `row_stream_resolution.py` | Analytic-independent row terminal FSM (`OPEN` / `SOFT_PROVISIONAL` / `HARD_TERMINAL` / `CANCELED`) plus `multiplex_closed` drain bit |
| `row_stream_resolution_registry.py` | Process-wide FIFO-bounded resolution table; stores delivery state + `multiplex_closed` (not a public drain write API) |
| `row_run_admission.py` | Generic stream-row vocabulary: retained-shell phase (`RowRunPhase`), registry-internal persist admission (`PersistAdmission`), lifecycle ops (`RowLifecycleOp`); detach≠cancel for any table-stream analytic -- not scores-private; multi-step tier DAG stays in `compute/` |
| `terminal_route.py` | `route_terminal(delivery, run_id)` → queue / pending / silence (reads drain-closed via `stream_drain.is_closed`) |
| `stream_drain.py` | Sole public writer/reader facade over `multiplex_closed` (`close` / `reopen_if_soft` / `is_closed` / `seal_canceled`); cancel silence is `seal_canceled` (FSM `CANCELED` + drain closed) |

Per-analytic code keeps:

- Worker/job execution (scores tier ladder + global pause vs fleet one-shot materialize)
- Wire event builders and transport schemas
- Admission resolution (`ImmediateRowAdmission`, cached-complete, schedule)
- Invalidation policy wiring
- Thin `*ConnectPolicy` dataclass implementing `TableStreamConnectPolicy`
- Soft-stream **triggers** and park-reason policy (scores only); fleet never fires soft provisional
- Scores shell registry + production persist gate + lifecycle applicator (`tier_row_run_registry.decide_scores_row_persist`, `PersistDecision`, `apply_scores_row_lifecycle`) -- instances of the generic stream-row pattern, not parallel ownership stories. Ownership invariants (cancel memory, sole drain ledger, persist plan, wake, fleet cancel asymmetry): [ADR 0006](0006-table-stream-lifecycle-invariants.md).

`multiplex_closed` on the process-wide resolution registry is the sole drain-closed source of truth. Sole **public** drain API is `stream_drain` -- adapters and analytics must not call registry-private `_mark_multiplex_closed` / `_seal_canceled_finish` helpers. The multiplex open-rows scan and `route_terminal` read via `stream_drain.is_closed`. UUID run ids are never reused, so closed bits remain as routing history; soft reopen clears the bit only while still `SOFT_PROVISIONAL` (`stream_drain.reopen_if_soft`). Cancel silence is one operation (`stream_drain.seal_canceled`: FSM `CANCELED` + drain closed) with two justified callers -- multiplex (generic token-observed seal for any analytic) and scores `apply_scores_row_lifecycle(CANCEL)` (immediate seal when cancel is applied). A second seal is a no-op. Adapters must not keep a parallel finished set -- use `stream_drain.close` / `route_terminal`. Soft provisional is a shared FSM capability; only scores supplies soft triggers today. Cancel is never a retained shell phase (`RowRunPhase` is `REGISTERED` / `DETACHED` only; cancel uses `PersistAdmission.CANCEL_DENY`). Fleet cancel remains token-only (ADR 0006).

## Boundaries (explicitly not unified)

- Same-scope reconnect **preempts** the prior stream token via `TableStreamScopeGuard`; there is no reject-and-retry contract.
- Wire event schemas and Zod/BFF contracts
- Scheduler classes (`InferenceRowScheduler`, `FleetTableStreamScheduler`) worker dequeue loops -- superseded by [compute orchestrator](../design-compute-orchestrator.md) ([#190](https://github.com/SteveDraper/Planets-Console/issues/190))
- Domain materialization / tier inference jobs
- Cross-analytic imports between `analytics/fleet` and `analytics/military_score_inference`

## Consequences

- Early-exit connect paths (empty `playerIds`, `schedule_failed`, mid-connect loss of stream ownership) always detach the controller and post the stream's end via the shared `finally`.
- Connect admission is an attempt like a reschedule's. Connect starts its attempt (`begin_connect_attempt`) only for a player no reschedule has reached; a player a reschedule already attempted is skipped and counted as admitted, because the reschedule owns that fresher row and has put its wire on pending. Connect installs through `install_admission_dispatch(..., mode=CONNECT)`, which installs the row only while the attempt is the latest; a stale connect attempt installs nothing, yields nothing, releases its own run and still counts as admitted, so the multiplex starts. The pre-multiplex drain (`drain_available_multiplex_events`) reads pending wire and rows under the same ordering rules as the multiplex ([ADR 0006](0006-table-stream-lifecycle-invariants.md) §2), so a skipped player's paint precedes that row's results.
- Scores ranking window: a stale connect run registered after a reschedule's run can win that run's ladder claim. The row still recovers in either order of the stale run's outcome and its release, by delivery bound to the reschedule's installed session; only the window's mid-step progress is lost (`tests/test_scores_connect_ranking_window.py`).
- Regression tests: `tests/test_table_stream_scope_teardown.py`.
- Tracked by [#175](https://github.com/SteveDraper/Planets-Console/issues/175).
