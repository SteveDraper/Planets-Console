# Design: Compute orchestrator

The **compute orchestrator** is the Core API's unified execution layer for turn analytics. It schedules work on a dependency graph, runs steps through declarative worker backends, coordinates caching and invalidation, and is the long-term uniform entry point for export ensure, table streams, table/map compute, BFF proxies, and future analytic MCP.

GitHub epic: [#190](https://github.com/SteveDraper/Planets-Console/issues/190).

Related:

- [ADR 0005](adr/0005-compute-orchestrator.md) -- locked architectural decisions
- [ADR 0006](adr/0006-table-stream-lifecycle-invariants.md) -- anti-thrash table-stream lifecycle invariants (cancel / drain / persist / wake)
- [Analytic exports](design-analytic-exports.md) -- export catalogs, JSONPath, probe/query envelopes (orchestrator consumes `ENSURE_DEPENDENCIES`)
- [Analytics module structure](design-analytics-structure.md) -- layer roles and registration
- [ADR 0004 addendum: table-stream session framework](adr/0004-addendum-table-stream-session-framework.md) -- stream multiplex/connect (orchestrator replaces per-analytic worker pools only)
- [CONTEXT.md](../CONTEXT.md) -- glossary (**Compute scope**, **Compute orchestrator**, **Compute step**)

---

## Summary (human-readable model)

Think of the backend as two cooperating planes:

```text
┌─────────────────────────────────────────────────────────────────┐
│  ORCHESTRATION PLANE                                            │
│  • Accepts ComputeRequest(analytic, scope, step_kind, …)        │
│  • Walks ENSURE_DEPENDENCIES → DAG of compute scopes           │
│  • Singleflight + attach_inflight for duplicate requests         │
│  • Builds job wire from completed dependency outputs           │
│  • Submits ready steps to worker pools (priority bands)        │
│  • Re-checks invalidation epoch; calls analytic persist hooks  │
│  • Emits stream / ensure progress events                       │
└───────────────────────────┬─────────────────────────────────────┘
                            │ JobWire → ResultWire (serializable)
┌───────────────────────────▼─────────────────────────────────────┐
│  COMPUTE PLANE (inline | thread)                                │
│  • Pure leaf functions: no ctx.query(), no blocking ensure       │
│  • Reads its prefetched job wire                               │
│  • Returns result wire to orchestrator                         │
└─────────────────────────────────────────────────────────────────┘
```

**Compute scope** identifies one cacheable unit of work. It generalizes the earlier `(analytic, game, perspective, turn, player)` tuple:

- Some analytics omit axes (e.g. connections ignore `player_id`).
- Some add **parameters** (e.g. connection warp speed) fingerprinted into the scope key.

**Compute node** = one DAG vertex at a compute scope. **Compute step** = one schedulable pool unit *inside* a node (scores: one tier; fleet: one turn leg). A node may need several step continuations before it is **complete**.

**Dependencies** are never resolved by blocking inside a worker. The orchestrator completes ancestor nodes first, then passes their outputs explicitly on the dependent analytic's **job wire** (or lets the worker read the persisted artifact after the ancestor is terminal).

**Persistence** is conceptually a durable cache of `compute scope → result`, but **schema, write gates, merge, and invalidation** stay per analytic via registered **persistence policy** hooks. The orchestrator coordinates *when* to persist; analytics own *what* and *how*.

**North star:** all Core compute callers (export ensure, streams, table/map handlers, later BFF HTTP, **MCP** hatch ensure) submit through the **same process-wide** orchestrator. There is one scheduler and one DAG per process -- not one orchestrator per stream or **analytic query context**. MCP never exposes `ComputeRequest`; it calls Core **analytic export ensure** in-process ([How this MCP product relates to orchestrator phase 3](https://github.com/SteveDraper/Planets-Console/issues/320)). v1 migrates export-ensure and table-stream execution; routing batch `compute()` handlers is [#202](https://github.com/SteveDraper/Planets-Console/issues/202). Singleton migration: [#209](https://github.com/SteveDraper/Planets-Console/issues/209).

---

## Goals

1. **Analytic-neutral scheduling** -- one DAG walker, one global worker pool, one singleflight model.
2. **True parallelism** -- cross-analytic and cross-player work shares cores; no pool starvation from blocking `ensure_export` inside workers.
3. **Declarative execution** -- backends (`inline`, `thread`) and scope key axes declared on registration, not hardcoded in the orchestrator.
4. **Explicit dependency data** -- dependents receive ancestor outputs on job wire, not live `ctx.query()` in parallel workers.
5. **Uniform API trajectory** -- same `ComputeRequest` surface for ensure jobs, streams, and (later) table/map compute and BFF HTTP. The **MCP adapter** is an in-process Core caller of **analytic export ensure**, not a `ComputeRequest` API ([How this MCP product relates to orchestrator phase 3](https://github.com/SteveDraper/Planets-Console/issues/320)).

Non-goals (v1 / #190 epic):

- Separate worker service or containers.
- BFF uniform HTTP proxy (phase 3).
- Connections parameter keying (ships with [#110](https://github.com/SteveDraper/Planets-Console/issues/110); mechanism defined here).

---

## Compute scope

```python
WILDCARD = "*"  # axis intentionally excluded from scope identity

@dataclass(frozen=True)
class ComputeScope:
    analytic_id: str
    game_id: int
    perspective: int | Literal["*"] = WILDCARD
    turn: int | Literal["*"] = WILDCARD
    player_id: int | Literal["*"] = WILDCARD
    parameters: tuple[tuple[str, str], ...] = ()  # canonical sorted fingerprint
```

| Concept | Meaning |
|---------|---------|
| **Concrete axis** | Integer (or analytic-specific value) participates in dedup, singleflight, persistence lookup |
| **WILDCARD** | Axis does not distinguish cache entries (not "missing required field") |
| **parameters** | Extra key material when analytic declares `parameter_fields` (connection options, etc.) |

Per-analytic **scope key spec** on registration:

```python
@dataclass(frozen=True)
class ScopeKeySpec:
    axes: tuple[Literal["perspective", "turn", "player_id"], ...]
    parameter_fields: tuple[str, ...] = ()
```

| Analytic (examples) | Key axes | Parameters |
|---------------------|----------|------------|
| scores, fleet | perspective, turn, player_id | -- |
| connections (future) | perspective, turn | connection option fields ([#110](https://github.com/SteveDraper/Planets-Console/issues/110)) |
| homeworld export branches | varies by path prefix | per export catalog |

`ExportScope` in [design-analytic-exports.md](design-analytic-exports.md) remains the export-query projection for row-scoped analytics; orchestrator normalization maps it to `ComputeScope`.

---

## Dependency graph

Provider-declared edges live on export catalogs today:

```python
ENSURE_DEPENDENCIES = (
    EnsureDependency(analytic_id="fleet", turn_delta=-1, player_id="same"),
)
```

The orchestrator builds a **DAG of compute scopes** from these edges (same walk as `walk_dependency_tree`, but execution is asynchronous and non-blocking).

| Rule | Detail |
|------|--------|
| **Cross-player** | Default: no edges; batch callers fan out to N scopes. ``EnsureDependency.player_id="all"`` expands to one scope per roster player at the dependency turn. The homeworld locator does not declare a fleet edge; it reads on-disk ledgers, stores a **fleet-age input stamp** on each aggregate, and relies on a durable **fleet-age change clock**, judged along each aggregate's evidence chain, for staleness ([Homeworld locator reading a non-final fleet ledger](https://github.com/SteveDraper/Planets-Console/issues/615)). |
| **Cross-turn unwind** | Gap turns `M..N` expand to forward-by-turn nodes (not one monolithic job) |
| **Shared read-only inputs** | e.g. `FleetTurnContext` from RST -- not graph edges; prefetch once per turn in wire builder |
| **Cycle** | Ensure-graph cycle → `ensure_cycle` (probe); resolution-stack cycle unchanged |

### Node and step granularity

| Level | Grain | Example |
|-------|-------|---------|
| **Compute node** | One DAG vertex at one scope | `scores@8,P`, `fleet@5,P` |
| **Compute step** | One pool submission inside a node | scores tier-1; fleet one turn leg |
| **Continuation** | Next pool submission for the **same** node after prior step completes | scores tier *n+1* (repeatable `step_kind`); invalidation retry leg |

Repeatable step kinds (scores `tier_solve`): the orchestrator re-queues the **same** `step_kind` until the result wire signals a terminal outcome. `step_index` on the node counts executions within that node (`0` = tier-1, `>0` = continuations) for pool fairness -- it is **not** an index into a fixed multi-entry profile when ladder length is dynamic.

Fleet gap-fill `M..N` for one player is **`2 × (N − M + 1)` nodes** (scores + fleet per turn), not one `FleetPlayerJob` chain on a single worker.

DAG **vertices** are registered on first `submit` for a scope chain; **pool work** is dependency-gated and dispatched incrementally (only `ready` nodes are submitted; dependents promote when ancestors complete).

---

## Compute step outcome

Every `run_step` result wire carries an explicit **step outcome** the orchestrator interprets:

| Outcome | Orchestrator action |
|---------|---------------------|
| **`continue`** | Increment `step_index`; re-queue the same `step_kind` for the same node |
| **`persist`** | After epoch re-check, call analytic `PersistencePolicy.persist`; when `persist_then_continue` is set, increment `step_index` instead of completing (fleet observation → finalization). Otherwise mark node `complete`. |
| **`complete`** | Mark node `complete` **without** calling `persist` |
| **`park`** | (Generic orchestrator machinery; scores production path retired.) Demote node to `parked` until an explicit `force_fresh` wake. |

### What a settled node keeps

A terminal node stays in the orchestrator map for the life of the process, so what it holds adds up. When a node completes or fails, its outcome snapshot carries the whole result wire to the outcome listeners, and the node then keeps only what its registration's `settled_result_wire` returns. The default keeps the whole wire, which fleet needs: dependents and persist elision read its ledger from the node. Scores keeps the run id alone, which decides whether a later submit joins the finished node. The row result, with its action catalog, reaches the table stream in the row's `complete` event, and the durable row omits solver diagnostics. A failed node's error keeps its traceback as a text note, since the frames of a live traceback can hold the whole wire. A parked node is not settled and keeps its whole wire.

The node also keeps its orchestration bundle, whose `AnalyticQueryContext` a recreate reuses. That context therefore holds no export snapshots: a scores snapshot can reference a whole tier ladder.

Analytics own **what** `persist` writes and **how readers** gate on terminal quality. Examples:

- **Fleet** -- two-step profile: `observation_leg` writes an **approximate fleet** (full prior ledger plus this turn's sightings; `turnEvidenceAtN` stays false; no ensure-final side channel). `finalization_leg` replaces that file once same-turn scores are terminal. A non-terminal scoreboard row leaves the approximate file in place. `EnsureDependency.quality` distinguishes observation (`has_ledger`) vs final (`has_final_ledger`). ENSURE catalog lists only prior-turn fleet `quality="final"`; same-turn scores couples on finalization via `PersistDeferredError`, not ENSURE.
- **Scores inference** -- `persist` for durable turn-evidence row statuses. Every status a tier terminal can carry is durable (`DURABLE_TURN_EVIDENCE_ROW_STATUSES`; a test pins every `STATUS_*` constant to it), and a tier job ends only in `TierJobContinue` or `TierJobRowComplete`, so there is no empty outcome. A terminal whose status is not durable breaks that contract: the step raises `ScoresTierOutcomeError` and the node fails, releasing its waiters and cascading to dependents such as same-turn fleet finalization; a later `force_fresh` replaces it. Evidence-closed skip may still `complete` without persist.

**Scores has no soft wait.** A `tier_solve` step whose claimed RowRun was retired
before the step ran (a peer claim, a cancel landing before its abort, a scheduler
clear) returns `continue`. The re-queued step builds its wire again, and wire
build re-claims a run, admits one, emits the evidence-closed skip, or raises the
"no attachable RowRun" invariant error, so the node always moves on with nothing
having to wake it. A step cannot return `waiting_deps`: the only way a node
defers onto a dependency is `PersistDeferredError` from `persist`. The scores
stream reschedule is a `force_fresh` `tier_solve` submit. The accept reads its
run live before it submits, outside the orchestrator lock, so the run can
complete in between (an admit that registered the node at connect, say). Its
request therefore carries `reuses_completed_result` naming its run: in the
submit's lock hold, a `complete` node whose result wire carries that `runId`
is joined rather than replaced, and any other terminal is still superseded. A
re-run (a stored row solved again at a higher search effort level) submits with
`runs_when_satisfied` and with its own submission open, outside the Backfill walk
under either setting. A row admitted
from inside a scores node's own step (the `materialize` and `tier_solve` wire
builds, `enqueue_step_tier_ladder`) submits nothing: the admitting node is at the
row's root scope and runs the ladder itself, so the admit emits no
`force_fresh_attach`. It registers the run and records the admitting execution's
generation in one scheduler lock hold, so a cancel of that run aborts the node;
an execution that has ended registers nothing.

Ensure edges may carry `EnsureDependency.quality` (`observation` | `final`, default
`final`). Scores declares `fleet@(N-1, quality=final)` so belief-ready prior fleet
satisfies ENSURE before tier work starts.

**Scores `tier_solve` wire invariant:** when ensure is satisfied and turn evidence is
still open, wire build must attach a `runId` (tier registry or successful scheduler
adopt) or emit the evidence-closed skip sentinel. A bare `{runId: null}` open-evidence
wait wire is forbidden.

Fleet finalization refuses persist while same-turn scores evidence is open
(`PersistDeferredError` on scores `tier_solve`). The orchestrator demotes fleet to
`waiting_deps` and recreates scores from `tier_solve` -- the sole reopen mechanism for this case.

---

## Compute request entry step

`ComputeRequest` may name an entry `step_kind` so one registration profile serves multiple callers on the same scope. Example scores profile: `(materialize, tier_solve)`.

- **Export ensure / DAG satisfaction** -- submit from profile step 0 (`materialize`, inline).
- **Inference table stream** -- submit with `step_kind="tier_solve"`. The request asks for no band: the live stream watching the shell gives the node `stream_attached` (see [Band derivation](#band-derivation)).

The orchestrator honors the entry step when creating or attaching to a node.

---

## Process-wide singleton ([#209](https://github.com/SteveDraper/Planets-Console/issues/209))

One `ComputeOrchestrator` per process. Callers submit `ComputeRequest`s; they do not own an orchestrator instance.

### Orchestration bundle (context-on-request)

The orchestrator is **not** constructed with a bound `AnalyticQueryContext`. Orchestration-plane work (DAG plan helpers, job-wire builders, `is_satisfied`, `persist`, `invalidation_generation`) uses a per-node **orchestration bundle** retained from the submitting **leader**:

| Retained on the node | Not sticky per caller |
|----------------------|------------------------|
| Analytic `export_services` injections | Perspective-visible **`load_turn`** -- keyed by `(game_id, perspective)` / shell |
| Ensure-memo ownership for orchestration-plane ensure/materialize | Full request-local query-context memo for stream admission / listeners |

Stream teardown unregisters observers only; **in-flight nodes keep their bundle until terminal**. Interest-set prune-on-close is a follow-on ([#240](https://github.com/SteveDraper/Planets-Console/issues/240)). Process/shell-scoped export services (no per-node service bag) is a follow-on ([#239](https://github.com/SteveDraper/Planets-Console/issues/239)).

### Turn cache

One **TurnInfo LRU per process**, keyed by `(game_id, perspective, turn)` (`compute/turn_cache.py`). `build_service_stack` builds it and hands it to the stack's `StoredTurnInfoReader`, which holds the only handle. The reader is the sole filler, by construction: `TurnInfoCache.get_or_fill` is called only from `stored_turn_info_reader.py` (a guard test enforces it), and every fill is the reader's own decode of the stored document, so a turn held anywhere else is never installed after a write drops it. A fill that overlaps a drop is returned but not cached. Turn writes put the written `TurnInfo` or drop the key; game-info writes drop the game's turns.

The orchestrator holds no turn cache. Orchestration-plane work reads turns through the bundle's `query_context.load_turn` unchanged; in production that loader goes through `reader.get_turn_info`, so there is one fill path and one error policy. Contexts that hold a memo (`cached_load`, `load_turn_for_ambient`) never touch the process cache.

The fleet observation job does not carry a turn. The homeworld steps (inline) and the visibility coverage step (thread) run on the turn their job-wire builder loaded, which they share with other readers and must not change. The scores timing probe reads through a reader built with no cache. This is **not** a `StorageBackend` document cache -- storage stays `JSONValue` only. The file backend may keep a distinct bounded LRU of admitted breakpoint JSON (`packages/api/api/storage/document_lru.py`); that cache does not hold `TurnInfo` and does not admit turn RST.

### Fleet persist correlation

Fleet ledger persist notifications must **not** use `id(AnalyticQueryContext)` as causal origin. In-DAG completion correlates via **compute scope** and materialization/generation identity (leaf compute treated as deterministic for a given job wire).

---

## Node lifecycle and singleflight

```text
waiting_deps → ready → running → complete | failed
                    ↘ attach_inflight (waiter; no pool worker)
running → ready | waiting_deps | failed   (requeue: epoch retry, continue)
running → waiting_deps | failed          (persist-deferred: never promoted; waits for the recreation of a superseded dependency)
running → parked   (soft park; wake only on force_fresh → ready | waiting_deps | failed)
```

**Readiness on re-entry.** A `running` or `parked` node takes no dependency-terminal refresh, so a dependency can fail without reaching it. Every path that returns such a node to dispatch (epoch retry, `continue`, parked wake) resolves its readiness (`_resolve_readiness`) instead of writing the next state: a dependency failure that cascades fails the node, exactly as it would a waiting node (an abort-failed dependency, `ComputeScopeAbortedError`, leaves it `waiting_deps`); otherwise it is `ready` when every dependency is complete, else `waiting_deps`. Dependency sweeps (`_refresh_node_readiness`) apply the same resolution to `waiting_deps` and `ready` nodes only. The dispatch pick refreshes a `ready` node whose dependencies are incomplete rather than demoting it by hand, as a backstop for that invariant. The persist-deferred demotion applies only the cascade (`_fail_on_failed_dependency`) and otherwise writes `waiting_deps`: it must not promote the node in the hold where the analytic asked it to wait. A persist-deferred recovery always recreates its dependency: it is a `force_fresh` submit entering at the recovery's named `step_kind`, which forces the dependency's root so a dependency already satisfied on disk is re-run. The step kind must be in the dependency's compute profile and the dependency analytic must be walkable (a non-empty export catalog); otherwise the node fails at demotion with `InvalidPersistDependencyRecoveryError`, before the graft, with no `persist_deferred` event and no dependency submit. Persist-deferred grafts its recovery dependency, then, before the cascade check, records the deferral on the node as `ComputeNodeRun.last_persist_deferral` (a `PersistDeferral`: the dependency scope, the node's invalidation generation, and the dependency execution it is replacing). Its `superseded` (read as `ComputeNodeRun.superseded_dependency`) is that node's `ExecutionRef` when the dependency is terminal (`complete` or `failed`), else None (an absent dependency already reads incomplete; a live one is what the `force_fresh` submit attaches to and the node waits on). Readiness reads every dependency through one lookup, `_readiness_dependency`, which treats the superseded execution as not there; the cascade check (`_failed_dependency_error`), the completeness check (`_deps_complete`, used by `_resolve_readiness` and the dispatch pick) and the recreate-aborted walk all use it. So between the demotion and the recreation's registration, a refresh that reaches the node (the plan refresh of an unrelated submission, a dependency-terminal callback, a `force_fresh` attach) neither cascades the superseded failure nor promotes the node on a superseded `complete` dependency, and the walk does not queue a second recreate of it; the node settles on the recreation's outcome. The marker goes inert once the recreation registers: execution generations are unique, so a replaced execution matches no later node. It is not cleared on success or on requeue; a later persist-deferred overwrites it. The `persist_deferred` event's detail carries `supersededExecutionGeneration` (the superseded execution's generation, or null), which explains a waiting node whose dependency reads `complete`. A cascaded persist-deferred node records no `persist_deferred` event and queues no dependency submit.

| State | Meaning |
|-------|---------|
| **waiting_deps** | Ancestor nodes incomplete; not in ready queue |
| **parked** | Soft-parked after a `park` step outcome; idle until explicit `force_fresh` wake (not dispatchable; distinct from dependency wait) |
| **ready** | Dependencies satisfied; eligible for pool |
| **running** | Leader step executing on a worker (or inline) |
| **attach_inflight** | Duplicate request joins leader; **no second pool worker** |
| **complete** | Node terminal (persisted / satisfied per analytic policy) |

**Hard invariant:** pool workers never call `ensure_export` or block on another node's completion.

Same-scope dedupe is **only** in-orchestrator singleflight on the singleton DAG. The former process-wide scope lease ([#222](https://github.com/SteveDraper/Planets-Console/issues/222)) is **retired** by [#209](https://github.com/SteveDraper/Planets-Console/issues/209) -- it compensated for multiple per-context orchestrator DAGs. Soft-park uses the first-class node state `parked` above (see [Compute step outcome](#compute-step-outcome)), not that retired lease.

### Band derivation

A node's band is derived, not stored. `ComputeRequest.priority_band` is a **standing band**, `interactive_ensure` or `background`; `stream_attached` is never requested. A submission raises the standing band of its own scope only, whether it plans the scope or attaches to it. Planned dependencies keep the default standing band.

Every dispatch pass starts by deriving each non-terminal node's band (`priority_band.derive_priority_bands`):

- A node's own band is `stream_attached` when its registration's `shell_stream_watch` reports the node's `(game, perspective, turn, player)` as watched, and its standing band otherwise. Fleet and scores register the walk watch (`walk_shell_watch.WALK_SHELL_STREAM_WATCH`), which reports every player on a live fleet or scoreboard table stream. Other registrations default to `UNWATCHED`.
- Its derived band is the highest own band over the node and every non-terminal node that transitively depends on it. Parked dependents count; terminal nodes carry no band. The walk is `dag_reach.dependency_closure`, run once per band from the nodes that hold it. Running dependents carry a band like any other non-terminal dependent.

Each watch is read once per pass, from lock-free registry snapshots. The pass writes the derived band to every non-terminal node, picks ready nodes by band (FIFO within a band), and publishes the derivation for the worker pool. A hop, a persist-deferred dependency and a recreated abort-failed dependency ask for no band: their dependents' bands reach them through the derivation. No mid-run preempt: a step keeps the band a worker picked it at.

**Scores `tier_solve` empty complete:** the skip sentinel (`runId: null`, `evidenceClosed: true`) is allowed only when turn evidence is already closed under the **same materialization probe fleet uses** (no ensure-ephemeral). Cheap ImmediateRowAdmission ensure admits write fallback-complete inference rows to disk so that probe can close; when evidence is still open, wire build must attach a `RowRun` (or fail loud if ensure claimed satisfaction without an attachable row) -- not empty-complete and not a bare open-evidence wait wire. Empty-complete falsely unlocked same-turn fleet and left the scoreboard without `rowComplete`. A claimed run also gets the sentinel when the row stored for its scope is one it should show (`stored_row_use` at the run's level is `SHOW`); a stored row always closes the evidence, and an open scoreboard paints that row through admission. The wire build asks this right after the ladder claim, for first solves and re-runs alike, and reads the stored row inside `player_row_saves_held`, so it waits for an older run's save that is already past its claim question. A run that has started its ladder (`LadderSource.CONTINUED`) is not asked again: the answer was to solve, and no older save can land after it. One that takes over another run's ladder is asked, and so is one whose ladder rebuild still waits (`LadderSource.REBUILT`): when the scores epoch moved between the step's dispatch and its claim, the orchestrator discards the answer and queues the step again.

### Terminal reuse and `force_fresh`

`ComputeRequest.force_fresh` controls terminal reuse vs supersede, parked wake, and whether a `waiting_deps` attach recreates abort-failed dependencies.

| `force_fresh` | Existing node state | Behavior |
|---------------|---------------------|----------|
| `False` (default) | `complete` or `failed` | Attach to the terminal node; return its settled `result_wire` (see [What a settled node keeps](#what-a-settled-node-keeps)) or error. No new pool work. |
| `False` (default) | `waiting_deps`, `ready`, `running` | Singleflight: attach as waiter (`attach_inflight`) or join the leader; no second worker. Raises the node's standing band (see [Band derivation](#band-derivation)). |
| `False` (default) | `parked` | Attach / singleflight; node stays `parked` (no wake without `force_fresh`). |
| `True` | `complete` or `failed` | **Supersede** the terminal node: remove it from the orchestrator map, clear any waiters, re-plan the DAG from the request's entry `step_kind`, and dispatch fresh work. A `complete` node whose result wire the request's `reuses_completed_result` accepts is instead attached as a cache hit. |
| `True` | `parked` | **Wake** the soft-parked node: resolve its readiness (fail on a cascading dependency failure, else `ready` if deps complete, else `waiting_deps`); then attach / dispatch. |
| `True` | `waiting_deps`, `ready` | Singleflight attach; in-flight work is never superseded. Refresh readiness. If the node stays `waiting_deps`, walk the `waiting_deps` chain and `force_fresh`-submit abort-failed dependencies (`ComputeScopeAbortedError`). Abort does not cascade-fail dependents and does not recreate on abort itself. |
| `True` | `running` | Same as default -- singleflight preserved; in-flight work is never superseded. |

**A dependency submit belongs to its requester's live execution.** The two dependency submits a node queues for after the lock is released -- the persist-deferred recreate of the declared dependency (a `force_fresh` submit from the recovery's `step_kind`), and the `waiting_deps` recreate of abort-failed dependencies -- carry that node's execution as `ComputeRequest.requester` (`ExecutionRef`: scope and execution generation). No other caller sets it. `_submit_locked` checks `NodeExecutionBinding.is_live_execution` (the same generation, and not terminal) in the hold that would register the plan, so an abort or replace that lands before the submit, or while it fetches its dependency chain outside the lock, refuses it. A refused submit changes nothing except to record a `dependency_submit_refused` lifecycle event on the requester's execution (detail `relatedScopeKey` names the refused dependency, as for `persist_deferred`), and raises `ComputeRequesterEndedError` from `submit`; the orchestrator's own callers treat that as the requester's end and stop submitting that batch. A node demoted to `waiting_deps` while it waits on the dependency it asked for is still live, so persist-deferred recovery is unaffected. Both submit paths share that one refusal handling (`_submit_dependencies`; the persist-deferred recovery submit, `_submit_recovery_dependency`, goes through it).

**A persist-deferred recovery submit has three outcomes.** It registers the recreation, and nothing more is needed: the replacement makes the node's superseded execution inert. It is refused because the requester ended, which only happens once that execution is terminal, so the node is not waiting and its marker is never read. Or it raises some other error, which `_settle_failed_recovery_submit` settles in one lock hold before the error is re-raised for the post-lock drain to log. The settle decides from the DAG, not from where the error came from, because `submit` can raise after it registered, from the root plan's `__exit__`. A dispatch gate or commit hook that raises in the pass the submit scheduled is logged by the post-lock drain and does not reach the submitter. It fails the node with the submit's error only while the node is still its scope's node, live as the execution that queued the submit, `waiting_deps`, with that submit's deferral still its `last_persist_deferral`, and the recovery scope holds nothing readiness counts (`_readiness_dependency`): no node, or still the superseded execution. That covers a raise before the plan opens (turn fetch, root plan open), a plan that raises (turn unavailable at plan time, a plan validation error) and a root plan that refuses the plan in `accept_plan`: planning and acceptance change nothing, so the superseded execution is still the scope's node and readiness does not count it. Otherwise the node is left alone: a registered replacement, or the live dependency a markerless recovery attached to, settles it, and a node that has moved on (running, re-deferred with a new marker, aborted or replaced) is not touched. The failure is a plain `_fail_node`, with its full blast radius: every waiter is released with the error, the scope outcome reaches streams and tiles, and the non-abort error cascades to waiting dependents (for fleet, the later-turn fleet chain and what ensures it). A later `force_fresh` replaces the terminal nodes.

**A recovery that changed nothing is not retried.** Before the graft, `_recover_after_persist_deferred` compares the new deferral with `last_persist_deferral`. When both name the same dependency scope at the same invalidation generation of the deferring node, the recreation the last recovery asked for has completed (a `waiting_deps` node only runs again once its dependencies are complete) and the persist still could not land, so recreating it again would loop. The node fails with `PersistDependencyRecoveryExhaustedError` (a `CoreAPIError`, not an abort, so it cascades to waiting dependents) and records a `persist_recovery_exhausted` lifecycle event, with no graft, no `persist_deferred` record and no dependency submit. The check, the record and the graft share one hold; reading the generation takes the analytic's generation lock under the orchestrator lock, the order the epoch check already uses. This bounds the fleet -> same-turn scores cycle when scores completes without writing its row (no scores persistence, a refused persist decision, no export scope, or fleet and scores disagreeing on whether turn evidence is closed). The key is the deferring node's own generation, which is not the dependency's evidence, so two gaps are accepted and pinned by tests: recreations that move that generation every round (for fleet, held scores solutions bump it) are not bounded, and a dependency reopened without moving it (for fleet, a scores row deleted when fleet@N-1 re-persists, after the recovery wrote it) fails a re-deferral that had a real cause. A cancel that denies scores' persist just before its abort lands is the same narrow window.

Default behavior treats terminal nodes as a **cache hit**: repeat callers for the same normalized `ComputeScope` get the prior outcome without re-execution. Opt-in `force_fresh=True` is the generic lifecycle primitive for callers that need a new run after terminal completion or failure (for example scores inference stream reschedule paths that must re-enter `tier_solve` on an already-failed or completed scope), and for a later-turn attach of a `waiting_deps` waiter (fleet after scores row-run cancel) that must restart abort-failed dependencies.

Supersession clears orchestrator node state only; analytic persistence invalidation and reader gates remain the analytic's responsibility.

**Running past a saved result.** A node whose scope already has a saved result completes at dispatch without running, and `force_fresh` does not change that: it replaces a finished node, but the new node still short-circuits. `ComputeRequest.runs_when_satisfied` (default `False`) is for a caller that wants a new result in place of a saved one that still holds.

- **Kept on the node.** The request raises `ComputeNodeRun.runs_when_satisfied` on its own scope's node, and every step of that node runs, whichever way it returns to dispatch. It is raised (`raise_runs_when_satisfied`) beside the standing band, when the root registers and when a request joins its node. A join can raise the flag, never clear it. It is read and written under the orchestrator lock.
- **The root's alone.** Dependencies do not inherit the flag, and neither does a recreated abort-failed dependency.
- **Independent of `force_fresh`.** The flag does not replace a finished node: without `force_fresh` the request is still a cache hit there.
- **Dependencies need an entry step.** The flag does not force the root's walk. A request that names an entry `step_kind` always has a forced walk, so a satisfied root is planned with its dependency edges. Without one, a satisfied root is planned with none.
- **Readers do not see it.** The scope stays satisfied for `PersistencePolicy.is_satisfied` and for export precedence, so the saved result is served until the run replaces it. Ensures of the scope do not wait for the run (see [Export ensure migration](#export-ensure-migration-204)).

**A fresh root is decided, accepted, then applied.** `submit` and both branches of `ensure_scopes` register through one path, `_register_roots`, over `RootSubmission` values: the request, what to do with a terminal root (`reuse`), whether the caller already forces the walk (`is_forced`) and whether its thread may fetch turns (`permits_fetch`). `ensure_scopes` passes each satisfied scope on its own, then the unsatisfied ones as one batch. Each attempt plans every pending root in turn outside the lock (`_plan_root`: start its evidence watches, open its root plan, prepare it), registers or joins them all in one lock hold (`_submit_locked`), and closes their root plans; the path drains once after the last attempt. The root's prepare (`_prepare_root`) chooses whether its walk is forced: it is forced when the submission is (`ensure_scopes`' unsatisfied scopes), when the request names an entry step, or when the root's `PersistencePolicy`, read once inside the open root plan and before the chain fill, is not satisfied. The first two read no satisfaction. The chain fill walks with that value and `plan_compute_dag` plans from the walk it returns, so a root whose walk check passes but whose policy fails (a scores scope its `REGISTERED` RowRun holds with no node, say) is planned with its dependency edges, and the plan never needs a turn the fill skipped. The result is a `PlannedRoot`: the request, the planned nodes, the watches, and whether a later attempt must stay forced. Under the lock, `_submit_locked` reads no storage and loads no turn. It joins the node at the scope, or reuses a completed one, or refuses an ended requester; then it checks that the plan is still current (next paragraph) and decides a fresh root (`_decide_root_registration`). Deciding records what the root will replace and register (`RootRegistration`: the superseded `force_fresh` root, every terminal it replaces, and the new nodes with their entry step indexes resolved), and changes no orchestrator state. A root the plan leaves out is still an ordinary new node: it has no dependency edges, enters at the request's step, and is not offered to `accept_plan`, so a satisfied root's empty plan writes no mark. The root plan's `accept_plan` is then offered the plan, and only after it answers `PlanAcceptance.ACCEPTED` is the decision applied (`_apply_root_registration`): emit `force_fresh_replace`, schedule the dispatch pass, replace terminals, register nodes, refresh readiness, raise the root's band. A root plan that raises refuses the submission with nothing changed, so a durable write it makes (the on-walk evidence mark) is never left without its plan or a plan without its write. What a terminal root means is the caller's typed choice (`TerminalRootReuse`): `CACHE_HIT` for `submit`, which reuses it unless `force_fresh`; `REPLACE_TERMINAL` for `ensure_scopes`, which has already found the scope unsatisfied outside the lock and replaces it without reading satisfaction again. A terminal node at a planned dependency scope is always replaced, also without a satisfaction read: the walk plans a dependency only when its durable result needs work or, on a Backfill re-walk (`backfill_rewalks_satisfied_scope`), when its own dependencies do. Either way the node holds a stale result or none, or the scope's durable result already holds. Satisfaction is decided once, at dispatch, for roots and dependencies alike: the durable-satisfaction short-circuit (`_maybe_short_circuit_satisfied`) completes the fresh node without running it (unless it is `runs_when_satisfied`), through `_settle_node`, so its outcome is published, its waiters are released and its dependents are notified. The short-circuit gets its result wire from `satisfied_wire_for`: the policy's `satisfied_result_wire`, else `{}`, which readers of a dependency output take as "read it from persistence". A `force_fresh` root can replace a finished node that a live dependent has not read yet; the dependent then waits for the fresh root and snapshots the wire its dispatch completes it with. So every `complete` node a dependent snapshots carries a result wire.

**A plan that is out of date is made again.** The plan is made outside the lock, so saved evidence it rests on can change before it is registered. Two checks under the lock find that, and each gives `StaleRoot` with nothing changed. The first is the root's evidence watches: one per analytic in its static catalog closure (`PersistencePolicy.watch_evidence`), started before the root plan opens and the walk reads, and answered from memory (`EvidenceWatch.has_losses`; see [Evidence loss](../CONTEXT.md)). The second is the root plan's own: an on-walk that must write the evidence mark compares the stored mark, under the generation lock, with the one it opened on, and answers `PlanAcceptance.STALE` when they differ, because another walk may have moved the bound forward past turns it finished. An on-walk that leaves the mark as it was writes nothing and takes no generation lock. A stale root stays pending, and `_register_roots` repeats the whole attempt for it, chain fill included, since the change can need turns the first fill never looked for. The other roots of the batch keep the registration they have. A root that was forced because its opening-turn fetch stored turn 1 stays forced (`PlannedRoot.must_stay_forced`); any other `submit` root reads its policy again. There is no attempt limit: a root repeats only when evidence it uses was lost or its mark moved. `OrchestratorMetrics.stale_plans` counts the repeats. A join rests on no plan, so it is never stale. Some changes to what a plan read are not looked for, so the outdated plan registers; [Evidence loss](../CONTEXT.md) lists them. A held-solution bump changes no saved evidence, so it leaves a plan good.

### Settling in-flight work

`settle_in_flight_work(work, policy)` (`orchestrator_settle.py`) is the one operation that changes in-flight work on a caller's behalf. Under the orchestrator lock it selects the non-terminal nodes `work` names, asks `policy` for each one's disposition, and applies them. It returns the scopes it stopped: the nodes it ended, and the running nodes whose `running_step` it raised that no kept work needs (they end after their step). A node kept by the needed exemption is not returned. `then`, when given, runs after the settle in the same lock hold, whether or not anything was stopped: the fleet evidence bump publishes its new mark and epoch there, and a changed scores re-run deletes the stale ledgers there, so no plan registers between the settle and what `then` publishes. The lock order is orchestrator, then the fleet generation lock, as planning already takes them; no holder of the generation lock calls into the orchestrator. The settle does no I/O of its own and drains no post-lock callbacks. A `then` may do I/O: a bump writes one small mark file, and a changed re-run writes at most one, lists the player's stored turns and deletes at most one ledger file per stored turn from the first affected one on, for one player. Post-lock callbacks share one queue, so the caller's drain, the drain already active on the caller's thread, or another thread's drain that runs first, applies them. The types live in `in_flight_settle.py`, and `compute/` holds no knowledge of which analytics or callers settle.

- **Selection.** `PlayerWork(game_id, perspective, player_id, analytic_ids)` selects one player's nodes; `GameWork(game_id, analytic_ids)` selects every perspective and player in a game. Scopes whose turn is not a concrete int are skipped.
- **Policy.** An `InFlightSettlePolicy` subclass decides from an `InFlightCandidate` (scope and submission open). A `running` node takes `policy.running`; any other non-terminal node (`waiting_deps`, `ready`, `parked`) takes `policy.unstarted`.

| Disposition | Applied as |
|---|---|
| `UnstartedDisposition.KEEP`, `RunningDisposition.KEEP` | Nothing changes. |
| `UnstartedDisposition.ABORT`, `RunningDisposition.ABORT` | `_abort_node_locked` fails the node with `ComputeScopeAbortedError` and records an `abort` lifecycle event (reason `settle`). Dependents do not inherit it: they stay `waiting_deps` until a later submit replaces the node. A running node also records its step as finished `failed`, and its worker's late finish is ignored. |
| `RunningDisposition.END_AFTER_STEP` | The node's `running_step` is raised to `END_AFTER_STEP`. |

**Needed exemption.** An `ABORT` becomes `KEEP` when non-running, non-terminal work the settle leaves alive still depends on the node, directly or through other non-terminal nodes. "Needed" has one home, `dag_reach.needed_scopes(nodes, alive)`: the dependency closure (`dag_reach.dependency_closure`, the band derivation's walk) started from the scopes in `alive` whose node is not running. A running node's job wire took its dependency outputs when it was dispatched, so it keeps no dependency alive on its own account; when other needed work depends on it, the walk carries on through it, because it may run again. For the bump and a changed re-run this makes the exemption a no-op: only fleet and scores ensure fleet or scores, only for the same player, and the persist-deferred graft from fleet to scores is same-player too (all pinned by `test_fleet_walk_dependency_edges.py`), so the only live work that can depend on one of its aborts is that player's own running fleet or scores node, which keeps nothing alive. A dependency replaced under a running node (a `force_fresh` or a terminal-dependency rebuild) is therefore aborted. `END_AFTER_STEP` is never exempted at the settle: the start-or-requeue gate re-derives "needed" each time it asks.

**Running-step lattice.** `ComputeNodeRun.running_step: RunningStepDisposition` (`running_step.py`) is how far a running execution may go past the step a worker picked. It has two levels, `CONTINUE < END_AFTER_STEP`, and a settle only raises it. Only a root attach lowers it, back to `CONTINUE` (in `_attach_to_existing`): a submit rooted at the node needs it again. A planned join needs no lowering, because it adds the dependent edge "needed" is derived from. `RunningStepDisposition.permits(step_exit, *, is_needed)` is the one table of what each value lets the execution do at a `StepExit` ("while needed" means only while `needed_scopes`, started from every other node, reaches it). `is_needed` is a thunk: only a cell whose answer depends on "needed" derives it, so an exit whose answer does not pays no walk:

| Exit | `CONTINUE` | `END_AFTER_STEP` |
|---|---|---|
| `PERSIST` | yes | yes |
| `COMPLETE` | yes | yes |
| `START` (pool pick, inline start, continue into the next step) | yes | while needed |
| `REQUEUE` (epoch retry, park, persist-deferred `waiting_deps`) | yes | while needed |

`END_AFTER_STEP` is what a **Backfill walk stop** leaves a picked fleet step: it finishes, persists and may stamp, and the node then starts or requeues no further step unless other non-terminal work still depends on it.

After a step succeeds, an epoch-stale step is retried first, whatever it returned, so a malformed result on a stale execution retries it rather than raising. An epoch-stale step that raised `DiscardedWorkRefused`, because a write inside the step was refused, is retried the same way. On a current execution a malformed result (`MalformedStepResultError` from `coerce_step_result`) fails the node exactly as a step that raises: the pool and inline finishes share `_finish_step`, which reports the step `failed` and settles the node, so dependents and waiters settle. Otherwise the outcome names the exit the step takes (`persist`, `complete`, `continue` → `START`, `park` → `REQUEUE`). The persist leg checks `PERSIST` before its hook and `COMPLETE` (or `START` for persist-then-continue) after it, each before its epoch retry. Only `END_AFTER_STEP` refuses an exit, a start or requeue that no work needs; the node then fails with `ComputeScopeAbortedError` (`_fail_refused_execution`), which dependents do not inherit, so a later submit replaces it. It persists nothing further and is not retried.

**Start-or-requeue gate.** `_refuse_step_exit(node, StepExit.START | StepExit.REQUEUE)` is the one gate every start and requeue passes, and it is separate from `_reset_for_requeue`. It is asked through `_begin_step`, the one start decision: at the pool pick and again after a pool step's wire build (`begin_pool_step`, which then drops the item as `pool_item_dropped` with reason `start_refused`), and before and after an inline record's wire build (dropped as `inline_item_dropped`); in `_dispatch` when a continued or re-queued execution is dispatched, and at the head of `_retry_step_after_epoch_bump` and `_recover_after_persist_deferred` (before it queues its dependency submit); park takes its gate from the outcome check in `_apply_step_result`, in the same lock hold. So the worker pick is the boundary between a step that is executing and one that is not, with no "picked" bit: a fleet hop queued before a stop is dropped at its pick, and an `END_AFTER_STEP` node whose step was epoch-stale ends at the retry rather than re-running. A fresh execution is `CONTINUE` and always passes. A step a bump aborted before a worker picked it is dropped at its pick as `pool_item_dropped` with reason `node_not_running`.

**Queued is running.** A dispatch pass commits every ready pool step it admits, so pool work that is ready and not gated is `running` in the pool queue, not `ready`. Settles therefore apply their `running` disposition to it:

- **Walk stop:** a queued fleet hop gets `END_AFTER_STEP` and is dropped at its pick as `start_refused` unless work still needs it; a queued scores step is aborted.
- **Fleet evidence bump:** a queued off-walk node on a watched turn is kept; it runs on its pre-bump `generation_at_submit`, takes the epoch retry, and never stamps the old mark. Every other queued node is aborted.
- **Under freeze:** a queued on-walk fleet hop is not ended, so the dequeue hold keeps holding it as `END_AFTER_STEP` until disarm or Single-step, when it is dropped at its pick unless the stop's reschedule attached to it as a root (which lowers it to `CONTINUE`).

**Abort.** `abort_scope` (explicit cancel) lives in the same mixin. Its lock-held body is `_abort_node_locked`. After releasing the lock it drains, or leaves the work to the drain already active on its thread.

**Draining after a settle.** `drain_post_lock_callbacks()` is the public drain for a caller that settled outside a drain of its own. The **Backfill walk stop** route (`POST /api/v1/games/{G}/backfill-walks/stop`, and the BFF's `POST /bff/games/{G}/backfill-walks/stop`) settles through `services/backfill_walk_stop.py` (`WalkStopPolicy`: on the walk, unstarted → `ABORT`, running → `analytics/fleet_walk_analytics.WALK_ANALYTIC_RUNNING_DISPOSITION`, fleet `END_AFTER_STEP` and scores `ABORT`; off the walk → `KEEP`). `stop_backfill_walks` returns its follow-up (`WalkStopFollowUp`) without running it, so the stop and its follow-up have one home. The follow-up drains that orchestrator, then rescans the live walk rows and reschedules each one whose own root the settle stopped (`analytics/walk_row_reschedule.py`). Each route schedules exactly that callable as the response's background task and returns 204, so inline steps, turn fetches and reschedules never sit on the response path. The BFF reaches the follow-up only as the value its Core client's stop returns, and never names the compute drain itself. A process with no orchestrator yet settles and drains through the stand-in in `services/in_flight_orchestrator.py`, which does nothing.

**The fleet evidence bump and its wake.** A bump of a player's fleet evidence (`InferenceInvalidationService._settle_and_bump`: a durable scores persist that bumps, a hull-mask change, or held admission) runs on its own thread, which may be a scores persist drain, a request thread or a session callback. There it scans the player's live rows to choose the settle policy, settles and publishes the new mark and epoch as the settle's `then` in one lock hold, drains the settle's post-lock callbacks, and scans the live rows again for the wake targets, which it returns. It submits nothing, fetches nothing and posts nothing: its caller posts the wake (`on_inference_evidence_updated` for a hull-mask change or held admission, `on_scores_row_persisted` for a scores persist, which merges it into the persist's one wake). The wake (each live row's cancel and re-admit through its stream controller, or a `force_fresh` submit of a fleet scope with no open stream, for held admission) goes to the background lane through `run_in_background_lane`, so a re-admit whose chain fill fetches a missing turn fetches on the lane. The post is queued behind the settle's abort listeners, so the listeners run before the wake both outside a drain (the bump's own drain runs them, then the post) and inside one (the active drain runs them after the persist callback returns). The lane may run a wake well after its scan: a live row whose stream ended since is skipped (`reschedule_walk_rows` re-checks `is_live()`), and a fleet scope whose stream ended is submitted `force_fresh` as one with no stream. Every re-admit plans after the publish, against the bumped mark and epoch or newer ones. Two bumps' wakes of one player run in post order on the lane. A durable scores persist that stamps the mark instead of bumping it settles nothing; on the persisting thread it reads the node state of the player's live fleet rows at its host turn and later (`evidence_bump.failed_fleet_rows`), and the persist posts one wake to the lane: the rows its pre-N cascade names, then each row whose own node is `failed` that the cascade did not name. Reading the state there, not on the lane, means a re-admitted row that defers and fails again waits for the next persist instead of looping; a node aborted on purpose counts as failed, and a row ended by an earlier turn's failure is not recovered. A final fleet ledger save at N-1 deletes the player's scores row N itself, on the saving thread and before the ledger file is written (`plan_dependent_row_drop`, see Epoch abort); `on_fleet_ledger_persisted` then checks on the persisting thread, after the fleet node completes, whether an open row needs a re-admit, and posts only that to the lane.

**A saved re-run and its wake.** A re-run (`ComputeRequest.runs_when_satisfied`) that saves its row goes to `services/scores_rerun.py` instead of stamping or bumping. With an unchanged answer it settles nothing and posts only the player's failed live fleet rows, read as a stamp reads them. With a changed one it reads the affected turns from the turn's settings before any lock, then settles the player's work with `RerunSettlePolicy`: every fleet and scoreboard node at an affected turn is aborted, except the re-run's own, which has not completed yet. The settle is needed because a node refused by its stale epoch requeues without replanning, and would build on a prior ledger that is gone. The settle's `then` moves the mark and deletes the ledgers (`reopen_player_ledgers`), listing them inside the generation lock so that one saved just before goes too. The fleet-age removals are sent after both locks. One lane item follows: it submits the fleet at the re-run's own turn first, `force_fresh` and off the walk under either setting, then reschedules the player's live rows at the affected turns. The submit goes first so that no later row plans that turn as a catch-up hop, which stores no final ledger. The scoreboard row at the re-run's turn is skipped only while its stream has the persisting run installed, read on the lane. A failed delete is contained and the wake is still posted; the error is then raised, so the re-run's node fails and its row shows the stored, new answer.

---

## Execution backends

Declared per analytic on `AnalyticComputeProfile` (`ComputeStepSpec` per `step_kind`):

| Backend | Use | v1 default examples |
|---------|-----|-------------------|
| **inline** | Work that needs in-process state (query context, adapter locks) and runs on the thread that hands it off | cache probe, materialize-from-persistence, JSONPath projection, homeworld baseline and refine, scores materialize, fleet finalization |
| **thread** | Work that should not hold the handing-off thread. A compute pool worker builds the wire, runs the step and reports its finish, sharing memory with the rest of the process | scores tier steps (CP-SAT releases the GIL), fleet observation leg (its wire build loads a turn), visibility coverage and history |

A step runs on the backend it declares, packaged or not. Prior-mining extraction uses its own process pool (`prior_mining/extraction_pool.py`), outside the orchestrator.

Registry built at import; unknown `step_kind` or backend → `RuntimeError` at startup.

**Inline steps may do blocking I/O.** An inline step is not cheap or dependency-free by contract, but none fetches Planets.nu turns. Fleet `finalization`'s persist callbacks may reach recovery or re-admission submits; a chain fill may not fetch inside a step, so those submits defer to the background lane (see "Where Planets.nu turns are fetched"). Scores `materialize` admits its row without submitting (see [Compute step outcome](#compute-step-outcome)), so it fetches nothing. Homeworld `baseline` reads stored turns only: `resolve_baseline_turn` takes turn 1 when it is stored, else the earliest stored turn (degraded), and `needs_baseline_recompute` reopens a degraded baseline once turn 1 is stored. Homeworld `refine` and the durable-satisfaction short-circuit read local storage only (local reads and writes are not counted as blocking). So an inline step runs on whatever thread hands it off: the submitter's or the draining thread's for `dispatch_ready_work`, and the orchestrator's background lane for a gate release (`release_ready_work`, see [Dispatch and hand-off](#scheduling)).

### Parallel worker contract

Thread steps:

- Receive **serializable `JobWire`** (orchestrator may prefetch `turn_wire`, `prior_ledger_wire`, dependency slices). The visibility coverage job instead carries the loaded, read-only `TurnInfo`, and the visibility history job the two saved coverages it joins.
- Return **`ResultWire`** with an explicit **step outcome** (`continue`, `persist`, `complete`, or `park`); see [Compute step outcome](#compute-step-outcome).
- **Never** receive `AnalyticQueryContext`, schedulers, or gap-fill coordinators on the job wire.
- **Never** block on cross-node ensure or call `ensure_fleet_export`.

Scores tiers are the one exception to working from the wire alone. They resolve per-row adapter state (`RowRun`) by `run_id` on the job wire, and that run's session can reach its query context and scheduler callbacks. Ladder progress stays adapter-owned between continuations.

### Job wire and dependency outputs

The orchestrator snapshots a step's builder inputs (`BuildStepJobWireKwargs`) once, under its lock, when it dispatches the step. Builders run outside the lock from that snapshot. An inline step's wire is built just before it runs. Every pool step carries the snapshot to the pool worker that picks it (`PoolStepWork`), and that worker builds the wire, runs the step and reports its finish. So the thread that runs a dispatch pass, often a request thread, builds no pool step's wire. The pool's `thread_executions` counter includes items dropped by the re-check after the build.

Wire builders run on the **orchestration plane** and may use the node's orchestration bundle (`export_services`, ensure-memo, shell-scoped `load_turn`) to assemble inputs:

```python
def build_fleet_materialization_job_wire(
    scope: ComputeScope,
    *,
    dependency_outputs: DependencyOutputs,
) -> FleetMaterializationJobWire:
    scores = dependency_outputs.require(
        analytic_id="scores",
        scope=scope.with_same_player(),
        paths=("$.solutions", "$.meta.searchStatus"),
    )
    return FleetMaterializationJobWire(..., scores_held_wire=scores)
```

Leaf step:

```python
def run_fleet_materialization_leg(job: FleetMaterializationJobWire) -> FleetLegResultWire:
    ...  # no ctx.query
```

This replaces in-worker `FleetInferenceMaterialization.held_inference_for_turn(...)` and stream-time `ensure_fleet_export` chains.

#### Scores prior-turn fleet overlay (inference stream)

Scores `ENSURE_DEPENDENCIES` already declare `fleet@(host_turn - 1, same player)`. For inference stream `tier_solve` wire build:

1. **No `ensure_fleet_export` inside workers or tier steps.**
2. **Pending-first, then refresh** -- first `tier_solve` wire may use `fleetTorpInputStatus: pending` when `fleet@(host_turn - 1)` is not yet terminal; when that fleet node completes, fleet invalidation bumps scores epoch, drops inference row persistence, and reschedules the open-stream row so later wires read overlay from `DependencyOutputs`.
3. **Stream open** submits orchestrator `fleet@(host_turn - 1)` per player with the `background` standing band (replaces ad-hoc warm threads). The node is stream-attached while a watched scores node depends on it. A player whose prior ledger is final is skipped; every other player is submitted `force_fresh`, because a finished fleet node over a non-final ledger is stale (a Recompute or a stored turn deleted the ledger, or the run that wrote it could not finalize). With no fleet table open, this is what rebuilds that ledger. Each open of the scoreboard costs one fleet observation leg per such player, plus one prior-turn scores solve while that turn's row is missing, including after an aborted solve; once the row is stored, later opens solve nothing there.
4. **Readers** of prior-turn fleet for overlay must use `has_final_ledger`, not `has_ledger` ([#200](https://github.com/SteveDraper/Planets-Console/issues/200) fixes `prior_turn_fleet_torp_overlay`).

---

| Layer | Mechanism |
|-------|-----------|
| **TurnInfo LRU** | One in-process cache keyed by `(game_id, perspective, turn)`, filled only by `StoredTurnInfoReader`. Orchestrator contexts read through it via `ctx.load_turn`. Distinct from the file-backend JSON-document LRU. |
| **Job wire prefetch** | Dependency outputs and turns already loaded included in wire |
| **Persistence** | Durable cache; analytic `PersistencePolicy` hooks |

---

## Scheduling

**One global worker pool** (configurable `COMPUTE_ORCHESTRATOR_WORKERS`; replaces per-analytic `*_SCHEDULER_WORKERS` over time).

**Priority bands** (high → low):

1. **Stream-attached** -- a live shell watches the node or a non-terminal dependent of it. Never requested; derived each pass (see [Band derivation](#band-derivation)).
2. **Interactive ensure** -- the standing band of a user-confirmed BFF export-ensure job ([#109](https://github.com/SteveDraper/Planets-Console/issues/109)), or of any node it depends on.
3. **Background** -- export warm, dependency-only materialization, and any node nothing above it reaches.

An accepted **Backfill earlier turns** walk with both the fleet analytic and the scoreboard disabled keeps running. Steps no worker has picked yet, and later hops, run at background. A shell-turn change while either toggle stays on leaves the walk you left running in that same waiting band, except for the turns the new shell's walk reaches: a later shell turn reaches the whole earlier walk and keeps it stream-attached, and an earlier one leaves the turns above it at background. Reopening that turn makes every step not yet picked stream-attached again. A perspective change uses that same waiting band. On a turn or perspective change an in-flight scoreboard step may persist. A homeworld locator stream watches nothing, so it never lifts a walk. A game change stops that game's accepted walks: queued hops are dropped, an in-flight scoreboard step does not persist, and an in-flight fleet step may still stamp. See [design-fleet-analytic.md](design-fleet-analytic.md) section 5.2.

A committed pool step waits in the pool queue as `running`, ranked there by band at each pick. A queued pool step carries no band of its own. Each dispatch pass starts by deriving and publishing an immutable `{scope: PublishedExecution}` map of the orchestrator's non-terminal nodes (`_derive_and_publish_bands`, the only publish site): each node's band and its execution generation. The worker pool ranks every queued candidate by that map each time a worker picks, without taking the orchestrator lock (`published_execution`). A step whose scope has no published entry (orchestrator gone, or node terminal) ranks as background. A step keeps the band it was picked at: in-flight rows and completion history report that band.

A dequeue predicate (compute-diagnostics freeze) holds live work only. An item whose execution is not the one published for its scope, or whose scope has none, has ended: the pool picks it first, in queue order and whatever the predicate says, and the binding check below drops it. An ended item ranks background, not at a replacement execution's band. The diagnostics snapshot labels each queued item held or not by the pick's own rule, in the same locked pass that captures the queue. This never releases live work. An item's generation is fixed when its node is created and is published by the pass that dispatches it, before the item is queued, and it stays published until the node goes terminal or is replaced. A pass always follows a terminal transition (`_handle_dependency_terminal` schedules one, and an abort or settle caller drains it or leaves it to the drain already active on its thread), so an ended item does not wait long; workers re-poll every 0.25 s. A mismatch is a lock-free sufficient condition of staleness. `NodeExecutionBinding.is_running_execution` stays the definition the drop applies.

A pool item is bound to the execution of its scope that dispatched it (its `execution_generation`): once that execution is no longer running, for example aborted and replaced by a newer `force_fresh` execution, a worker drops the item without running its step (recorded as `pool_item_dropped`). The record's `reason` (`StepItemIgnoredReason`) says why: `stale_execution` when the node is a newer execution, `node_not_running` when the item's own execution has ended, `missing_node` when the scope has no node, and `start_refused` when the execution was still running and the start-or-requeue gate ended it at the pick or the post-build re-check; the detail's `runningStep` names the node's running-step disposition, so a stopped walk's step (`end_after_step`) and a bump-discarded one (`finish_without_stamp`) are told apart. A worker checks at the pick and again after it builds the wire and before it runs the step, since the execution can end during the build. An inline record makes the same check (`_begin_step`) before its wire build, since it may have waited on the background lane, and after it, and a record it drops is recorded as `inline_item_dropped` with the same reasons. A step that finishes late does not complete the newer node (recorded as `pool_finish_ignored`). An inline step is bound the same way: its execution can end while the step runs outside the lock (an abort, or a settle that aborts it), and its return or raise then applies to nothing (recorded as `inline_finish_ignored`), so an ended node is never re-queued by an epoch retry or continued into its next step. `_running_execution` is the one binding check: the pool pick, pool and inline finishes (through `_running_execution_or_record_ignored`, which records an unbound finish) and a failed hand-off all bind through it. Compute diagnostics identify a pool step by orchestrator registration id, scope, execution generation, step kind, and step index, so an older execution's item never clears or overwrites the newer execution's in-flight row or open timeline execution, and its drop closes its own open timeline execution. Every finish of a running execution is reported to the step-complete listeners with the finished step's `ComputeStepSpec` and index, taken before the node moves on, so diagnostics record the finish of a step that continues into another profile step under that step's own kind and backend.

**Dispatch and hand-off.** `_run_dispatch_pass` is the one place work is dispatched. It runs two halves: `_commit_dispatch_pass` selects and commits, under the lock, and then a hand-off gets everything committed, after the lock is released (`_hand_off` for `dispatch_ready_work` and `run_until_idle`, `_hand_off_inline_to_background_lane` for a gate release; see Gate releases below). Under the orchestrator lock, `_dispatch` walks the ready queue once, in band order then FIFO, and commits every node its dispatch gates and commit hooks admit into a per-pass `DispatchedWork`, inline and pool steps alike. So ready work waits in the ready queue only while a gate or commit hook holds it (freeze, the single-step slot, inference global pause), or while no `pool_submitter` is configured (a pool step then keeps its position and ends the pass, so the hand-off never meets pool work it cannot submit). Each gate is asked once per node per pass, which is why a gate or commit hook must never admit more because of a commit earlier in the same pass. Every gate release starts a pass through `release_ready_work` (`_redispatch_after_gate_change`, `_redispatch_single_step_target`, `_dispatch_after_pause_cleared`), and a table stream's end (`InferenceRowScheduler.end_table_stream`) starts its pass on the scheduler's off-lock runner thread, because the connect `finally` that posts the end may run during garbage collection on a thread that holds the orchestrator lock. The exceptions: scheduler shutdown and `unbind_orchestrator` start no pass of their own (the stream ends a scheduler shutdown runs release pause as any end does); and a gate or commit hook that raises ends the pass. A transition that schedules no pass of its own, such as a park, a persist-deferred demotion whose recovery submit is refused, or an item dropped at its pick, therefore leaves no ready work behind. The queue is rebuilt once at the end of the pass rather than edited per commit. Everything that can raise for a node happens first, in this order: step spec, durable-satisfaction short-circuit, the start-or-requeue gate, the invalidation-generation read, and the job-wire snapshot. Only then is the node marked `running` and its record appended, which cannot raise. So a node is `running` only once its record exists. A raise while preparing one node fails that node and the pass goes on. A dispatch gate or commit hook that raises ends the pass with that error. After the lock is released, the hand-off runs in a `finally`, so every committed record is handed off even when the pass raised: pool records are submitted first, then inline records run one by one, then post-lock callbacks drain (a gate release posts the inline records to the background lane instead). Pool first, because submitting a pool record only enqueues it, so workers start before an inline step occupies the thread. Each stage runs even when an earlier one raised; a raise that escapes a stage propagates once all three have run. No stage raises on a record's own failure: a record whose hand-off fails fails only its own attempt, and only while its node still runs the execution it was dispatched for and the record has not been handed on (`PendingStep.is_handed_on`: its inline finish has started to apply, or the pool submitter returned). A pool submitter that returns has accepted the item and one that raises has enqueued nothing; the worker pool contains and logs a failing enqueue hook, so its submit never raises once the item is queued. An epoch retry keeps the execution generation and step index, so that flag is what tells the attempt from its retry. A raise while an inline finish applies fails the execution in the same lock hold if the finish left it running.

**Background lane.** Each orchestrator has one background lane: a serial daemon thread (an `OffLockRunner` named `compute-background-lane`) that runs work handed off the thread that reached it. The rule: re-admission or inline hand-off reached from a request thread, a pool worker or a post-lock drain runs on the lane, so its submit, and any Planets.nu fetch its chain fill makes, never runs on that thread. The lane is also where a Planets.nu turn fetch may run: a chain fill fetches only on a top-level lane item, an on-walk thread or a blocking ensure's prepares, never in a drain or a step, and a non-waiting submit whose fill may not fetch on its thread is retried on the lane (see "Where Planets.nu turns are fetched"). `run_in_background_lane(work)` is the one way to post there, and its docstring is the rule's home. It queues the post as a post-lock callback and then drains (or leaves it to the drain already active on the thread), so the work is posted only after every callback queued before it has run; it never waits on the lane. Items run one at a time in post order, each through `run_contained` under "Background lane work", so a failure is logged (and fails a test through the containment guard) and the next item runs. The lane is a no-wait context like a drain or a step: `ComputeHandle.wait`, `ensure_scope(s)` and `run_until_idle` raise `NestedBlockingWaitError` there, since a wait could block on an item queued behind itself, and `drain_background_lane` called on the lane returns False. The lane thread starts with the first post and is never closed in production. Test reset (`shutdown_compute_orchestrator_for_tests`) first joins the pool's workers, since a worker posts its persist's wakes after its node completes, then closes the lane, both outside the singleton lock and before the singleton is dropped: the backlog runs, then later posts are refused as contained failures and the lane never restarts. A table-stream scheduler's teardown closes its own off-lock runner first, so its queued stream ends run, then drains the bound orchestrator's lane, so what those ends handed there runs too, and only then unregisters its callbacks. The lane is serial per orchestrator, so a slow item delays the items behind it; pool steps are not delayed. Services reach it through `InFlightOrchestrator.run_in_background_lane`; with no process orchestrator the stand-in runs the work at once, contained, since no stream has bound one.

**Gate releases.** A gate release (freeze disarm, a shell or game change, Single-step, an inference pause release, including the one a table stream's end runs) calls `release_ready_work`, the gate-release form of the lane rule. Its pass commits on the releasing thread, exactly as `dispatch_ready_work`'s does, so the gates, the Single-step slot and the node states a caller reads straight after see the release; its pool records are submitted there too. Its inline records, which may do blocking I/O (see [Execution backends](#execution-backends)), are posted to the lane as one item through `run_in_background_lane`, so the item is posted only after the commit's own post-lock callbacks have run; on the lane they run in commit order, then drain, and an inline chain's next passes run there too. No inline step, and no fetch, runs on the releasing thread. A record that waits on the lane while its execution ends (an abort, or a settle that limits it to `END_AFTER_STEP` when nothing needs it) is dropped by `_begin_step` before its wire build, so its builder never runs. `_pool_hold_notify` (waking pool workers held by freeze) stays synchronous. **Single-step contract:** the slot is consumed by the caller's commit, so `single_step`'s unconsumed-slot check is unchanged, but an inline target is now `running`, not done, when `single_step` returns. Run copes: its next preview reports `work_in_progress` while a focus node runs, and offers the next step once the lane has run it. While the lane is held by a slow item, a manual second Single-step can release another ready focus node, so two releases can overlap; this, and the head-of-line delay behind a slow lane item, are accepted.

**Drains do not nest on one thread.** A drain on a thread that is already draining the same orchestrator returns at once: what its caller queued is in the shared queue, and the active drain's loop claims it next. An inline chain, whose every finish schedules its successor's pass from a callback, runs at constant stack depth however long it is, and so does work that persist callbacks and listeners submit, abort or reschedule. A caller inside a drain (`_hand_off`, `dispatch_ready_work`, `submit`, `wake_if_parked`, `abort_scope`, `complete_pool_step`, `begin_pool_step`, the public `drain_post_lock_callbacks`) therefore returns before the callbacks it queued have run. Drains on different threads, or of different orchestrators, never defer to each other.

**Submission does not dispatch.** `submit`, `wake_if_parked` and `ensure_scopes` register or join work and schedule a dispatch pass on the post-lock queue (`schedule_post_lock(dispatch_ready_work)`, as a terminal transition does); every accepted submission, join or fresh, schedules one. Each entry point drains that queue in a `finally`, so work it registered is dispatched even when its root plan raises as it closes. Passes are not merged, but the first pass that runs commits every ready root of the batch. The drain logs a raise inside the pass rather than passing it to the submitter. Two consequences: between the submitter's lock release and its pass, new nodes are visible as `ready`, not `running`, so a settle landing then applies its `unstarted` policy; and another thread's drain, or the drain already active on the submitter's thread, may run the pass, so `submit` can return before its inline work has run. Callers wait on handles; none relies on that ordering.

**Within each band:**

| Analytic | Fairness rule |
|----------|---------------|
| scores | Tier-1 steps before continuation steps (port from `InferenceRowScheduler`) |
| fleet | Round-robin across distinct `(turn, player_id)` scopes |
| cross-analytic | Round-robin across ready steps at same band |

---

## Invalidation epochs

Fleet (and similar) expose per-player **invalidation generation** today. Orchestrator generalizes:

| Checkpoint | Action |
|------------|--------|
| **Submit** | Record `generation_at_submit` |
| **Complete** | If `generation != generation_at_submit`, discard result and re-queue node |
| **Persist** | Orchestrator calls analytic `persist` hook only after epoch check and only when step outcome is `persist`. `generation_at_submit` is kept through persist-then-complete (post-lock). If the epoch advances before persist or before `_complete_node`, discard and re-queue -- do not stamp `complete` over a deleted ledger. The callback `persist` returns is always scheduled once `persist` returns without raising: after `_complete_node` when the node completes, and in the same lock hold as the re-queue or failure when the node is abandoned after the write (epoch moved, or cancelled), so a write's side effects, such as the fleet ledger-persisted notification and the later-file refresh, never depend on the node completing. Post-lock callbacks (persist, the notification `persist` returns, outcome listeners, dependent dispatch) run in one drain. Every observer fan-out, the drain and the synchronous ready-queue and inline-start listeners alike, contains failures the same way: a callback that raises is logged with its stack trace and named, the rest still run, and nothing is re-raised, so a listener cannot abort a transition or fail a node. A drain claims everything queued so far in one lock hold; if a `BaseException` escapes, the claimed callbacks not yet started go back to the head of the queue in order, and the one that raised is not rerun. |

Which mechanism catches which stale-work race:

| Mechanism | Race |
|-----------|------|
| **Stale plan retry** | A plan made outside the orchestrator lock is checked in the lock hold that would register it: its evidence watches, then the root plan's own compare of the evidence mark. An out-of-date plan registers nothing and is made again (see [Terminal reuse and `force_fresh`](#terminal-reuse-and-force_fresh)). |
| **Orchestrator epoch retry** | Before persist, and again before the node is marked complete, `generation_at_submit` is compared with the scope's current invalidation generation. A mismatch discards the result and re-queues the node. The persist hook runs only after that check releases the orchestrator lock. |
| **Bump abort** | A durable bump's settle (`BumpSettlePolicy`), or a changed scores re-run's (`RerunSettlePolicy`), aborted this node in the same lock hold that publishes the new epoch (see [Settling in-flight work](#settling-in-flight-work)). Its worker's finish is ignored, pool or inline, so it persists, stamps and retries nothing. |
| **Fleet wire epoch refusal** | `refuse_stale_fleet_epoch` is a fast fail before the ledger is built. It compares `playerInvalidationGeneration` on the fleet job wire with the player's current epoch. A missing value raises `ValidationError`. The ledger write repeats that compare under the generation lock in the same decision as the generation it stamps, and writes before releasing that lock. A concrete player whose epoch differs raises `DiscardedWorkRefused` and does not write. A durable bump publishes the new evidence mark and the player epoch before it releases the generation lock. An `END_AFTER_STEP` node (a fleet step a **Backfill walk stop** left running) reaches the epoch retry and is re-queued only while other work still needs it; otherwise it ends there with `ComputeScopeAbortedError`. A running off-walk node the bump kept (the setting off, on a turn a live row shows) is re-queued through the orchestrator epoch retry. The compare is inside fleet persist, which runs after the orchestrator releases its lock, and on persist callers outside the orchestrator. |

Same semantics as former gap-fill coordinator epoch abort ([#233](https://github.com/SteveDraper/Planets-Console/issues/233); coordinator deleted in [#204](https://github.com/SteveDraper/Planets-Console/issues/204)): mid-chain generation bumps exit the leg (`FleetGapFillEpochInvalidated`) instead of spinning sync rematerializations; orchestrator / stream reschedule / later ensure re-queues when the epoch advances or scores turn-evidence closes. Scores `invalidation_generation` reads the **turn-scoped** fleet epoch for `fleet@(host_turn - 1)` so in-flight `tier_solve` work is discarded when that prior fleet changes -- not when same-player scores/fleet activity on unrelated turns advances the player-scoped counter used by fleet compute / gap-fill. A final fleet ledger save (the first one, or one at a new evidence generation or materialization version) deletes the scores@(fleet_turn+1) row inside `put_ledger`'s generation-lock hold, after the epoch and intent checks and just before the file write, in the hold that bumps the turn generation. Work that waits for that fleet node therefore never finds the row, and a crash between the two writes costs one solve. A failed delete fails the save before the ledger is written. Fleet persistence does not know which row it is: `plan_dependent_row_drop` reads the settings before the hold and returns the delete to run inside it, which does storage I/O only. The later `on_ledger_persisted` callback only reschedules the row; **own-DAG elision** (#204) skips that only when `scores@(fleet_turn+1)` is a dependent of that fleet scope on the same DAG that has not dispatched (`waiting_deps` or `ready`), and the persist is that fleet node's own write (the event's evidence generation and materialization version match the node's published ledger). A `running` or `parked` dependent may have read its prior before the write, so it is rescheduled like an external consumer; one that had read the new ledger is then solved twice, which is accepted.

**Follow-on ([#280](https://github.com/SteveDraper/Planets-Console/issues/280)):** generalize ancestor-repersist → dependent wipe + `force_fresh` as orchestrator **reverse-ENSURE** routing (derived from catalog edges, including `player_id="all"`). Migrate scores↔fleet off the scores-specific ledger callback onto that path. Homeworld ownership does not use that path: it has no fleet `ENSURE` edge, and the change a changed build-turn map records on the **fleet-age change clock** is what reopens it ([Homeworld locator reading a non-final fleet ledger](https://github.com/SteveDraper/Planets-Console/issues/615)). Does **not** demand-wake `waiting_deps` / parked nodes (ADR 0006).

**Backfill earlier turns:** persists produced by an on-walk execution stamp **fleet evidence generation** and do not bump it, so the rest of that walk is not discarded. A scoreboard persist bumps only when no on-walk execution for that player produced it. Membership is carried, not read from the live node: the scores `tier_solve` job wire carries `onWalk` from the node's `SubmissionOpen` through the `BuildStepJobWireKwargs` channel, the persist payload copies it, and `ScoresPersistencePolicy` passes it as a typed `on_walk` to the row persistence callback. A payload without it is a `ValidationError`. A persist admitted before its node is aborted therefore still stamps. The off-screen walk submits no further hop and its discarded scopes are not re-queued by that walk. With the setting on, each live shell and live table stream submits a new walk from that turn back to the baseline for scopes that are not ensure-final. With the setting off, earlier turns are not re-queued. **Compute diagnostic mode** does not exempt that submitted work ([Diagnostics freeze during a stale recompute](https://github.com/SteveDraper/Planets-Console/issues/619)). See [design-fleet-analytic.md](design-fleet-analytic.md) section 5.2 and [ADR 0034](adr/0034-backfill-walk-stamps-without-bumping.md).

---

## Persistence ownership

| Owner | Responsibility |
|-------|----------------|
| **Orchestrator** | When to compute; singleflight; epoch gates; invoke `persist` only on `persist` outcome; handle analytic-agnostic `PersistDeferredError` (demote to `waiting_deps` + recreate the dependency from the recovery's named step; fail on a recovery it cannot recreate or on a cascading failed dependency; not soft `parked`) |
| **Analytic** (`PersistencePolicy` on registration) | Record shape; write gates; merge (e.g. homeworld user-asserted); `invalidation_generation`; `watch_evidence`, a watch on the losses of the saved evidence this analytic supplies to a root's plan (its persistence service records each loss as it makes the change); terminal-quality metadata on stored artifacts; map write-gate refuses to `PersistDeferredError` + `PersistDependencyRecovery` when rematerialization must wait on a dependency (the dependency scope and the `step_kind` its recreation enters at; the dependency must be a walkable analytic) |

Storage paths remain per [ADR 0002](adr/0002-analytic-persistence.md). Orchestrator is cache **coordinator**, not cache **schema** owner.

### Table-stream terminal persistence (fleet-aligned template)

All table-stream analytics follow the same adapter template ([#199](https://github.com/SteveDraper/Planets-Console/issues/199) fleet, [#200](https://github.com/SteveDraper/Planets-Console/issues/200) scores):

| Concern | Owner |
|---------|--------|
| Per-stream observers / gates / query-context binding | Stream adapter (registers on the **process-wide** singleton orchestrator; released on disconnect -- not one orchestrator instance per stream) |
| Durable terminal write | `PersistencePolicy.persist` on `persist` outcome |
| NDJSON wire events | Adapter `register_scope_outcome_listener` (and mid-step callbacks for incremental events) |
| Cache replay at admission | Probe persistence directly (`has_final_ledger`, inference row store, etc.) |

Stream adapters never write durable rows themselves; `PersistencePolicy.persist` is the only durable writer.

---

## Registration surface

Extend `TurnAnalyticRegistration`:

| Field | Purpose |
|-------|---------|
| `scope_key_spec` | Which axes and parameters form compute identity |
| `compute_profile` | `ComputeStepSpec` list (step_kind, backend) |
| `persistence_policy` | satisfied / persist hooks and `invalidation_generation` |
| `build_step_job_wire` | Per step_kind: scope + dependency outputs → JobWire |
| `run_step` | Per step_kind: JobWire → ResultWire (or reference to leaf function) |

Export catalog (`ENSURE_DEPENDENCIES`, materializers) stays on `export_catalog`; orchestrator reads it for the DAG.

---

## Relationship to table streams ([#175](https://github.com/SteveDraper/Planets-Console/issues/175))

**Two planes.** The compute orchestrator owns DAG scheduling (`continue` / `persist` / `complete` / `park`). The table-stream framework owns NDJSON multiplex drain and row-terminal delivery. Soft provisional / pending-wire upgrade is **stream** policy, not orchestrator DAG state -- adapters translate park/complete snapshots into shared stream-resolution triggers.

**Analytic freshness** is table presentation, not a DAG state. For a player with no stored row, the table shows turn-load only until the orchestrator accepts that player's work. From that accept until the write that stamps the mark, including while a scoreboard node waits on prior fleet, the table shows the existing in-flight chrome. See [design-fleet-analytic.md](design-fleet-analytic.md) §8.4.

**Keep** under `packages/api/api/streaming/table_stream/`:

- Multiplex, connect `finally` teardown, `TableStreamScopeGuard`, `SchedulerOrchestratorAttachment`, controller base, registry attach/detach.
- Shared `RowStreamResolution` FSM + `multiplex_closed` drain bit + `route_terminal` (queue / pending / silence). Soft is a shared capability; scores supplies soft triggers, fleet does not.
- `multiplex_closed` is the sole drain-closed source of truth (stored on the resolution registry). Sole **public** writer/reader facade is `streaming.table_stream.stream_drain` (`close` / `reopen_if_soft` / `is_closed` / `seal_canceled`) -- adapters must not call registry-private `_mark_multiplex_closed` / `_seal_canceled_finish` helpers. UUID run ids are never reused.
- Generic retained-shell vocabulary (`row_run_lifecycle.py`: `RowRunPhase`, `RowLifecycleOp`). Per-analytic registries own shells, and each analytic owns the gate its saves pass (scores: `tier_row_run_registry.is_current_ladder_claim`, asked by `TierRowPersistGuard`); scores applies lifecycle via `apply_scores_row_lifecycle` in `scores/row_lifecycle.py`. Ownership invariants: [ADR 0006](adr/0006-table-stream-lifecycle-invariants.md).

**Thin adapters** (same template for fleet and scores):

- Submit `ComputeRequest` scopes to the **process-wide** orchestrator with the default `background` standing band. An open stream's work is stream-attached because the stream watches it, not because the request asks.
- Register one process-wide `scope_outcome` listener per scheduler, and at most one pause **dispatch gate**, through `SchedulerOrchestratorAttachment`. Both live for the scheduler, outside the scheduler lock. The listener and gate filter on analytic id (and, for pause, `_globally_paused`). Adapters do **not** own an orchestrator instance, and disconnect does not unregister these callbacks.
- Retain stream-only state (scope guard, per-row run registry, global pause flag). Stream bindings store query context only.
- **Do not** own durable persistence -- that is `PersistencePolicy.persist`.
- Stream teardown drops stream ownership (and, when the closing stream still owns the scope, clears scores pause and releases the work it held) without cancelling in-flight singleton DAG work or aborting a pending `persist` solely because the stream ended ([#209](https://github.com/SteveDraper/Planets-Console/issues/209)); origin-set prune is [#240](https://github.com/SteveDraper/Planets-Console/issues/240).

**Table-stream row-run shell (generic).** Any table-stream analytic that retains per-row shells across stream detach (detach ≠ cancel) reuses `RowRunPhase` (`REGISTERED` / `DETACHED` only) and `RowLifecycleOp` (`DETACH` | `CANCEL` | `RETIRE`) from `streaming/table_stream/row_run_lifecycle.py`. Cancel never becomes a retained shell phase. Soft/hard stream resolutions stay FIFO-bounded (`MAX_STREAM_RESOLUTIONS`) and delivery-only -- they do not gate persist. Multi-step tier DAG scheduling stays in `compute/` -- do not conflate.

**Scores instance.** `tier_row_run_registry` is the scores owner of shells and ladder stamps. Whether a tier step's save may still write is one question on that registry, `is_current_ladder_claim(scope, stamp)`: the scope's `TierLadderStamp` must equal the one the step's ladder claim wrote (`ladderStamp` on the job wire and the persist payload). `TierRowPersistGuard` (`scores/persist_guard.py`) asks it inside the player's row-save lock (`player_row_saves_held`), then checks the scores epoch (`ScoresEpochPersistGuard`), and the row is written in the same hold. So a save that stalled while a newer run claimed the scope writes nothing, clears no ledger and wakes no row. A refused claim is a silent no-write (`RowRunPersistRefused`, which the policy catches); a stale epoch raises `DiscardedWorkRefused`, so a live node is queued again. Production writers must not branch on shell phase beside that question. Scores applies the three lifecycle ops through one command: `apply_scores_row_lifecycle` in `scores/row_lifecycle.py` (`RowLifecycleOp` from `row_run_lifecycle.py`). Scheduler abort_scope and stream-map pops stay on the scheduler plane.

| Op | RowRun shell | May its save still write | Stream resolution / drain | Compute token / abort |
|----|--------------|------------------|---------------------------|------------------------|
| detach | `REGISTERED` → `DETACHED` (retained); a started tier ladder stays resumable by the same scores node execution and epoch, and a run that takes the scope over (a reopened stream's run) continues it through **ladder hand-over** | yes: a run the ladder stamp names keeps the stamp (any other run is retired) | unchanged | no token cancel; no `abort_scope` |
| cancel | drop immediately (no cancel phase) | no: the ladder stamp goes with the shell it names | `CANCELED` + drain closed via `stream_drain.seal_canceled` | cancel token, then `abort_scope` outside scheduler lock. Stream `reschedule_player` that cancelled a run re-admits with `force_schedule` (`force_fresh` submit when scheduled) while the stream still includes the player -- cached-complete must not skip replace of the aborted node; Immediate/skip admission still applies. |
| retire | drop | no, as cancel | leave resolution (evict only on full invalidate) | -- (also applied inside the tier registry to every run that loses a ladder claim; the scheduler then forgets those run ids) |

Cancel silence is one operation (`stream_drain.seal_canceled`) with two justified callers: multiplex (generic token-observed seal for any analytic) and scores `apply_scores_row_lifecycle(CANCEL)` (scores-specific immediate seal before multiplex notices). That CANCEL command is: drop the shell and the ladder stamp that names it → immediate `stream_drain.seal_canceled` → session cancel token. Scheduler `cancel_run` then aborts the orchestrator scope outside the lock, by the later of two generations: the one cached when the run's submit returned, and the one the dropped ladder stamp named. The stamp covers a cancel that lands while the submit is still running and a solve has already claimed the run; a node that has not claimed it is left for the replacement run to join and claim. When the orchestrator aborts a scores node first, the scores scope-outcome listener applies the same CANCEL to the run the scope's ladder stamp names for the aborted execution (a `StampedLadderRun` target, guarded on that execution generation) in place of its plain stamp release. Detach must never be routed as cancel -- detached workers may still finish and persist. No record is kept that a run was cancelled. A save leaves its run's shell alone: a `REGISTERED` shell stays for its stream, which retires it at finalize, and the node's end releases the ladder stamp and retires a `DETACHED` one.

**Fleet cancel (intentional asymmetry).** Fleet does **not** retain row-run shells or ladder stamps. `FleetTableStreamScheduler.cancel_player_run` is **token-only**: cancel the session token and drop the scheduler map entry. Drain silence comes from the generic multiplex token-observed `stream_drain.seal_canceled` path; fleet does not call an immediate seal or `abort_scope`. Reschedule uses `force_fresh=True` on submit. Do not copy scores shell/ladder-stamp machinery into fleet -- see [ADR 0006](adr/0006-table-stream-lifecycle-invariants.md).

**Inference global pause** (scores): soft freeze via a **dispatch gate** -- orchestrator checks adapter pause state before submitting `tier_solve` to the pool. In-flight tier steps finish; every other `tier_solve`, tier-1 or continuation, waits in the ready queue behind the gate, which is the only place pause holds work. Background fleet warm and gap-fill legs are not paused.

**Replaced (#199, #200, #209):**

- Legacy `InferenceRowScheduler` and `FleetTableStreamScheduler` private worker dequeue loops (`_worker_loop`, `_work_queue`). Both are thin orchestrator stream adapters; tier and fleet leg work submits through the global compute pool.
- Per-stream / per-`AnalyticQueryContext` orchestrator instances and the process-wide scope lease that papered over them.

---

## Callers and migration phases

| Phase | Callers routed through orchestrator |
|-------|-------------------------------------|
| **v1 (#190 epic)** | Export ensure materialization; fleet/scores table-stream steps; internal wire builders for `ctx.query` |
| **Phase 2 ([#202](https://github.com/SteveDraper/Planets-Console/issues/202))** | `TurnAnalyticService.get_turn_analytics` batch compute |
| **Phase 3** | BFF uniform proxy; analytic MCP `query_compute` |

Phase 2: `get_turn_analytics` builds the analytic query context, then `ensure_table_map_compute` fans out to roster player scopes when `player_id` is in the scope key (fleet) or one unscoped node (homeworld-locator, visibility, visibility-history). It calls `ensure_scopes` (`interactive_ensure`, submit-all-then-wait) so cache misses share the DAG instead of serializing per player. Durable hits short-circuit on the **inline** backend via `PersistencePolicy.is_satisfied`. `compute()` then shapes the table/map wire from persistence / `TurnInfo`.

Self-chained analytics (`turn_delta=-1`) need contiguous stored turns from the ensure floor through the shell turn. `submit` and `ensure_scopes` call `prepare_dependency_chain_turns` **before** taking the orchestrator lock, using the login-backed `AnalyticQueryContext.ensure_turn` hook. `TurnAnalyticService` builds that context once for `(game_id, perspective, turn, username)` and every in-process compute caller uses it (table/map, fleet table-stream, scores table-stream, catalog export ensure, homeworld rematerialize). Stream adapters keep that leader ctx (scores may `replace` only the scheduler-bound scores bundle) and must not reconstruct from an analytic service bundle in a way that drops `ensure_turn`. Scores table-stream admit raises if the leader ctx is missing; scores-stream fleet warm submits that same factory ctx. That fetches missing TurnInfo via `ensure_turn` / loadturn and returns the complete dependency walk (`DependencyWalkResult`). Each scope a walk queues (`PendingEnsure`) carries its direct dependency scopes at or above the ensure floor, so `plan_compute_dag` builds nodes and edges from a walk alone: it takes no query context and reads no storage. The orchestrator plans from the walk the fill returns, so nothing walks or loads a turn under its lock. If auto-fetch is unavailable or a fetch fails, Core raises `DependencyChainFillError`, a `ValidationError` (422). Its `client_detail` is what the player reads: it names the missing turn and says what to do. `str(error)` keeps the planning detail for logs and MCP agents.

**Turn-stored reschedules and submit planning.** A fill does not recurse once per missing turn. `submit` (and `ensure_scopes`, for each unsatisfied root) reaches `fill_missing_dependency_chain_turns` through `prepare_dependency_chain_turns`; the fill works out every hole on `[floor, scope.turn)` once and fetches them in ascending order from its own frame. Each fetch goes through the login-backed turn-fetch hook (`ctx.ensure_turn`, built by `TurnAnalyticService._ensure_turn_loader`), which calls `TurnLoadService.ensure_turn_stored`. That stores the turn (storage, then the turn-info cache) before it calls the turn-stored hook, so the turn is readable from inside the turn-stored hook and is never fetched twice. The turn-fetch hook decodes nothing and returns a `TurnFetchOutcome` (`STORED`, `MISSING_LOGIN` or `FAILED`); the chain fill and the opening-turn fetch each read the turn back themselves through `ctx.load_turn`. The turn-stored hook is `TurnStoredFanOut`: the scores consumer plans the write once (`InferenceInvalidationService.plan_turn_write`, which never raises): host turns {t, t-1}, plus t+1 when stored board t+1 depends on t (its omitted change columns are derived from t's totals, `StoredTurnFacts.board_depends_on_prior`), or as a fail-safe when that lookup fails. For a plan that includes t+1 it first bumps, for every owner on boards t and t+1, the fleet player epoch and the turn generation at t (the scores epoch's fleet term for row t+1), so a fleet or scores write built on the stale board t+1 is refused; an ordinary write bumps nothing. It then deletes the planned scores rows and the fleet ledgers they cascade to, cancels the open stream's row runs there (lifecycle CANCEL plus a queued abort that plans, submits and drains nothing), and deletes every stored fleet ledger at t or later, each player's in one hold with its epoch bumps (`_delete_fleet_ledgers_from`, which a scores recompute also runs). All of that is `invalidate_for_turn_write`, with each step contained. The fan-out then runs the homeworld and visibility invalidations and hands the wake to `run_after_root_plans`: the scores re-admit (`force_schedule=True`) of the same planned turns first, then the live rows whose ledgers were deleted: those the cascade names, and every open fleet row whose own ledger was stored at t or later. Scoreboard rows go first so a fleet row's graft of its scoreboard joins that run. A fleet row whose node is still live is re-admitted too, and joins that node. No turn-stored consumer starts work above t while the turn-stored hook runs; the re-admits, held with the rest of the wake, are the only part that plans, and the only work above t. A chain fill of t started by row t+1's own ensure therefore cancels that row, and the wake restarts it once. An admission-skip write (`persist_missing_admission_skip`) takes its scores epoch before it loads its turn and writes under `ScoresEpochPersistGuard`, so a skip classified on a stale board t+1 either lands before the bump, and the delete removes it, or is refused. `submit` and `ensure_scopes` run each root plan, from its open through the fill and `accept_plan` to its close, inside `OrchestratorObservers.root_plan_block()`, so on the filling thread the re-admit is held until the outermost block exits: that exit drains once (the queued abort listeners), runs the held re-admits in order on the same thread, each contained, and the submit's own `finally` drain then runs what they queued. Only a normal or `Exception` exit runs them. Any other `BaseException` leaving the outermost block is process teardown, so the held work is dropped by design: `KeyboardInterrupt` is raised only on the main thread, and blocks run on request threadpool threads (sync routes, and MCP sync tools through `anyio.to_thread`), the background lane, pool workers and fill threads; `GeneratorExit` cannot reach a block, because `submit` never yields inside one; and `asyncio` cancellation is not injected into worker threads. Turn-stored reschedules therefore run after the submit's root plans close and their on-walk assumptions are reset, never inside them. The bound on fetches nested on one thread is 1. A held re-admit's accept runs through the admission seam, so its fill fetches on the thread only where that thread may fetch: on an on-walk thread or a lane item, which keep their permission through the block exit, the accelerated N-1 fill a held re-admit starts nests once; on a request thread, in a drain or a step, and after a blocking ensure (whose permit covers its prepares only), it defers to the lane and nests nothing there. A storer outside any root plan (Load all, the MCP turn-ensure, a step or callback in a drain) runs its re-admit at once, and that re-admit's fill likewise defers. This amends #694 D5: the re-admit is still held until root plans close, but an accept whose fill must fetch moves to the lane, where a failure closes its row (the seam's `close_failed_readmit`). Frame depth is that constant plus one `walk_dependency_tree` walk, which grows with the chain's length (one frame per level, measured for both a fixture chain and the production fleet and scores catalogs: about 305 frames for a 300-turn chain), not with the number of missing turns; that growth is accepted, and a 300-turn fill stays well under the default recursion limit. While a fill runs, the stream's rows at the planned host turns show as cancelled until the held re-admit replaces them. Invalidation failures are contained so every consumer runs, and the first is raised to the storer as `TurnStoredInvalidationError`; a failed re-admit is contained and logged, and its row is closed with an error terminal ([ADR 0006](adr/0006-table-stream-lifecycle-invariants.md) §2).

**Where Planets.nu turns are fetched.** Compute fetches Planets.nu turns at two sites: the best-effort opening-turn fetch (below), and the chain fill (`prepare_dependency_chain_turns` -> `fill_missing_dependency_chain_turns` -> `ctx.ensure_turn`), and the fill decides whether it must fetch; nothing checks ahead of it. Before its first fetch it calls `require_turn_fetch_permit`, which reads `_DrainState.may_fetch_turns`: a top-level background lane item or a `permit_turn_fetch()` block may fetch, and a drain or a step never may, even nested under either. Anywhere else the fill raises `ChainFillDeferredError` inside the root-plan block, before `accept_plan`, so nothing is registered or stored and no work is held. A non-waiting submit runs its whole accept closure through `ComputeOrchestrator.run_deferring_turn_fetch(attempt, *, on_deferred_failure)`, which posts the closure to the lane on a deferral (its liveness checks and follow-ups run again there) and hands a failure on the lane to the caller's required failure route. On a top-level lane item the closure is already permitted, so it runs in place and #669's wake order holds. Cold fills share the serial lane with wakes and released inline steps (#688 D14).

**The opening-turn fetch.** One more fetch runs beside the chain fill, best-effort. Before the fill, `_prepare_root` calls `fetch_opening_turn_if_required` (`analytics/export_turn_fill.py`), whatever the walk returns, so `ensure_scopes` is covered too. It fires when some analytic in the root's static catalog closure (`export_catalog_closure`, over each catalog's static `ensure_dependencies`, which bound every `ensure_dependencies_for`) sets `AnalyticExportCatalog.requires_opening_turn` (fleet does, so a scores root fires it too), the game is accelerated, turn 1 is not stored, and `OpeningTurnAttempts` remembers no failed fetch for the shell. With no `ensure_turn` hook (no login) it does nothing. Its permission is stricter than the chain fill's: `_DrainState.may_fetch_opening_turn` holds only on a top-level lane item or under `permit_opening_turn_fetch()`, which only `on_walk_live._readmit_shells` takes, and never in a drain or a step. There it fetches inline; when that stores turn 1 the turn write has deleted the root's ledgers, so the root's walk is forced, in this attempt and in any later one (`PlannedRoot.must_stay_forced`). Anywhere else, a blocking ensure's permitted prepare included, it posts one lane fetch through `post_opening_turn_fetch` (`run_after_root_plans`, so nothing drains while the root plan is open) and the submit proceeds without turn 1. `OpeningTurnAttempts` (owned by `StoredTurnInfoReader`) marks every fetch in flight before it runs or is posted: an inline fetch until it ends, a posted one until the lane item ends or the root-plan block drops the held post or the closed lane refuses it (`on_dropped` / `on_refused`). So a shell has one fetch at a time, and a submit that finds the mark taken proceeds without turn 1. A fetch that does not store turn 1 is remembered per (game, perspective) until the game's info is next written; a chain fill's `ChainFillDeferredError` is never recorded there. When turn 1 is stored by any path, a header load included, in an accelerated game, or when the settings lookup that decides this fails (the fail-safe), the turn-write fan-out bumps the player epoch of every roster player first (the players of stored turn 1 and the owners on boards 1 and 2), so an in-flight fleet put built without turn 1, even for a player with no stored ledger, is refused and re-run.

| Path | Thread | How it fetches |
|---|---|---|
| Blocking ensure (`ensure_export_scope_via_orchestrator` from the export query root, `ensure_fleet_export`, `ensure_homeworld_export`, `ensure_visibility_export`, `ensure_scores_export`; `ensure_table_map_compute` -> `ensure_scopes`) | request / MCP thread | On the caller: every prepare, satisfied or not, runs under a permit (`RootSubmission.permits_fetch`, applied in `_prepare_root`), since a satisfied scores scope still re-walks its chain with Backfill on. Re-admits the block holds until it exits run outside the permit and defer. `ENSURE_WAIT_TIMEOUT_SEC` bounds the wait, not the fill |
| Stream connect (`scoped_connect` -> `TableStreamConnectPolicy.run_admission_submit`) | SSE generator | Through the admission seam: defers to the lane; a failure there closes the row |
| Re-admit (`install_admission_dispatch` REDISPATCH): turn-stored wake, recompute host turn, walk-stop follow-up | storer's thread, filling thread at block exit, request thread, background task | Admission seam, as connect |
| Re-admits already on the lane (`reschedule_inference_row`, the bump `_wake`) | top-level lane item | Admission seam, in place |
| Scores `materialize` / `tier_solve` in-step admits | drain or lane step | Never: they submit nothing |
| `prior_turn_fleet_torp_overlay` warm submits, `admit_export_scope_at_background`, `wake_fleet_scope`, a changed scores re-run's wake | request / MCP thread; lane for the two wakes | `submit_deferring_turn_fetch`: through the helper; a lane failure is logged (`log_deferred_submit_failure`) |
| Dependency submits queued post-lock (`_submit_dependencies`: persist-deferred recovery, recreate of aborted dependencies) | post-lock drain (pool worker, submitter, lane) | Through the helper from a cursor: the lane resumes at the deferred request. Recovery settles its node, logs, then drains, so the cascade to dependents runs there; recreate logs |
| On-walk re-admits (`on_walk_live._readmit_shells`) | per-player `on-walk-submit-*` thread | On that thread, under `permit_turn_fetch()` and `permit_opening_turn_fetch()` for the whole re-admit |
| Opening-turn fetch (`fetch_opening_turn_if_required`, before the fill in `_prepare_root`) | top-level lane item, on-walk thread; any other submitter posts it | Inline only where `may_fetch_opening_turn`; elsewhere one lane fetch per shell through `post_opening_turn_fetch`, and the submit proceeds without turn 1 |
| `wake_if_parked` | caller | Never: it attaches only |
| Homeworld `baseline` and `ensure_homeworld_baseline` | drain, lane, request / MCP thread | Never: stored turns only |
| Turn-stored fan-out invalidations and cancel | storer's thread | Never |

Scores REST sets `AnalyticComputeProfile.route_table_map=False`: the scoreboard table is a `TurnInfo` projection; inference remains stream/ensure-only. Analytics with no compute profile (base-map, connections, stellar-cartography, minefields, team-information) skip ensure and keep calling `compute()` directly.

BFF table/map contracts are unchanged.

### Export ensure migration ([#204](https://github.com/SteveDraper/Planets-Console/issues/204))

**Ensure means DAG unwind, not a second walker.** Bringing export scope `S` to terminal quality is `orchestrator.submit(S)` (plans `ENSURE_DEPENDENCIES` via `plan_compute_dag`) plus, for designated in-process callers, **orchestration-plane** `ComputeHandle.wait(timeout=…)` (default 300s, ported from the former gap-fill waiter). Pool workers and leaf `run_step` never wait. This is enforced: `ensure_scopes`, `run_until_idle` and `ComputeHandle.wait` call `OrchestratorObservers.reject_blocking_wait` first, and raise `NestedBlockingWaitError` on a thread that is draining that orchestrator's post-lock queue or running one of its steps (an inline step's wire build or `run_step`, or a thread-backend pool step's, marked by `running_step()`). A wait there could block on work only the suspended drain would run. The check comes before any planning or turn fetch and does not depend on how far the awaited work has got; in a step the error fails that node, in a post-lock callback the drain logs it. A submit's chain fill that must fetch turns where this thread may not raises `ChainFillDeferredError` before registering anything (see "Where Planets.nu turns are fetched"); a non-waiting caller retries it on the lane through `run_deferring_turn_fetch`. Likewise `submit`, `ensure_scopes` and `wake_if_parked` call `OrchestratorObservers.reject_submit_in_root_plan` first and raise `NestedRootPlanSubmitError` on a thread that has one of that orchestrator's root-plan blocks open: work planned there would read the open plan's assumed evidence, so work that must start compute from inside a root plan goes through `run_after_root_plans` (see "Turn-stored reschedules and submit planning" above).

| Lock | Rule |
|------|------|
| Mechanism | One engine only — nested sync ensure production work and **`FleetGapFillCoordinator`** are retired (no thin Event-wait shim). Walk-time unavailability is `DependencyWalkResult.turn_unavailable` only (no second ensure walker). |
| Callers | All production ensure paths (fleet, scores, homeworld, `ctx.query` when not `ensure_blocked`) migrate in #204. |
| Priority | Standing band: cold ensure `interactive_ensure`; warm `background`. `stream_attached` is derived from live streams, never requested. |
| `force_fresh` | Ensure defaults `false` (attach / `is_satisfied` short-circuit). Wipe / reschedule callers pass `true` when they must replace a terminal; ensure does not silently override to `true` on the unsatisfied path. Hollow terminals (durable wiped, node still `complete`) are replaced for the ensure root (`TerminalRootReuse.REPLACE_TERMINAL`). Every terminal node at a planned dependency scope is replaced too, with no satisfaction read, so `force_fresh=False` rebuilds dependency chains instead of treating a stale `complete` or a `failed` dependency as final; the fresh node's dispatch short-circuit completes it from durable storage when its result holds. |
| `runs_when_satisfied` | When the scope already has a saved result and its node is `runs_when_satisfied`, ensure returns that node's handle at once, live or failed: it neither waits for the run nor raises its failure, and the caller reads the saved result. When the scope is not satisfied, ensure waits for such a node like any other. |
| Wait timeout | Fails the **waiter** only; in-flight DAG continues for attach/retry/streams. |
| `#109` | Separate BFF probe + opt-in job UX; preserve Core `probe` / `ensure_blocked` so oversized `query` does not auto full-DAG wait. |
| Fleet→scores notify | The final ledger save deletes the `scores@(fleet_turn+1)` row before it writes the file. Fire `on_ledger_persisted` on each fleet **final** node complete (no end-of-chain batch); it only reschedules. **Own-DAG elision:** if `scores@(fleet_turn+1)` is a dependent of that fleet scope on this DAG that has not dispatched (`waiting_deps` / `ready`), and the persist is that fleet node's own write (same evidence generation and materialization version as its published ledger), do **not** reschedule — first-pass dataflow is DependencyOutputs. Elision skips the reschedule; the save has already deleted the row. A dispatched (`running` / `parked`) dependent, or a write at another generation, is rescheduled. Keep the side channel for ambient/external scores consumers. |

Follow-ons (not #204): early RST-observed stream before same-turn scores ([#301](https://github.com/SteveDraper/Planets-Console/issues/301)); generic reverse-ENSURE ([#280](https://github.com/SteveDraper/Planets-Console/issues/280)); BFF ensure job surface ([#109](https://github.com/SteveDraper/Planets-Console/issues/109)).

---

## Package layout (target)

```text
packages/api/api/compute/
  scope.py           # ComputeScope, ScopeKeySpec, normalization
  orchestration_bundle.py  # Leader-retained export_services + ensure-memo (#209)
  orchestrator_observers.py  # Immutable outcome snapshots and lifecycle observers
  profile.py         # AnalyticComputeProfile, ComputeStepSpec
  orchestrator.py    # DAG, singleflight, submit, complete (process-wide singleton)
  orchestrator_settle.py  # settle_in_flight_work, abort_scope
  in_flight_settle.py     # Settle selection, policy protocol and dispositions
  running_step.py    # RunningStepDisposition lattice, its permits and refusal-error tables
  dag_reach.py       # dependency_closure, and needed_scopes: what non-running live work still needs
  turn_cache.py      # TurnInfo LRU keyed by (game_id, perspective, turn); the stored-turn reader fills it
  pools.py           # Global pool, priority dequeue, backend dispatch
  wire.py            # DependencyOutputs, base JobWire/ResultWire types
  registry.py        # Built from TurnAnalyticRegistration at import
  runtime.py         # get_compute_orchestrator singleton wiring
```

Existing `export_dependency_walk.py` remains the canonical ENSURE_DEPENDENCIES walk; orchestrator calls it for planning.

---

## Implementation slices

Tracked under [#190](https://github.com/SteveDraper/Planets-Console/issues/190):

| Slice | Issue | Deliverable |
|-------|-------|-------------|
| Foundation | [#195](https://github.com/SteveDraper/Planets-Console/issues/195) | `ComputeScope`, profiles, registry validation |
| Core scheduler | [#196](https://github.com/SteveDraper/Planets-Console/issues/196) | DAG gating, singleflight, `attach_inflight`, inline backend |
| Worker pools | [#197](https://github.com/SteveDraper/Planets-Console/issues/197) | Global pool, priority bands, step backends |
| Job wire + epochs | [#198](https://github.com/SteveDraper/Planets-Console/issues/198) | Wire builders, `DependencyOutputs`, invalidation re-check, persist coordination |
| Fleet migration | [#199](https://github.com/SteveDraper/Planets-Console/issues/199) | Fleet leg steps; delete `FleetTableStreamScheduler` worker pool |
| Scores migration | [#200](https://github.com/SteveDraper/Planets-Console/issues/200) | Tier steps; orchestrator primitives; delete `InferenceRowScheduler` worker pool; fleet overlay + `has_final_ledger` fix |
| Export ensure migration | [#204](https://github.com/SteveDraper/Planets-Console/issues/204) | Ensure = orchestrator DAG `submit(root)` + orchestration-plane wait; **`FleetGapFillCoordinator`** + nested sync ensure retired; fleet→scores notify per final persist with own-DAG elision; #109 stays separate |
| Turn cache | [#201](https://github.com/SteveDraper/Planets-Console/issues/201) | Orchestrator LRU + prefetch into job wire |
| Shared TurnInfo LRU | [#511](https://github.com/SteveDraper/Planets-Console/issues/511) | One process TurnInfo LRU; scores/storage fills; fleet observation jobs do not carry a turn |
| Singleton orchestrator | [#209](https://github.com/SteveDraper/Planets-Console/issues/209) | Process-wide orchestrator; retire per-ctx bindings + scope lease; observer registry |
| Process-scoped export services | [#239](https://github.com/SteveDraper/Planets-Console/issues/239) | Retire per-node sticky `export_services` bags |
| Origin-set prune | [#240](https://github.com/SteveDraper/Planets-Console/issues/240) | Interest tracking; cancel when no origins remain |
| Phase 2 | [#202](https://github.com/SteveDraper/Planets-Console/issues/202) | Route table/map `compute()` through orchestrator |
| Phase 3 | [#203](https://github.com/SteveDraper/Planets-Console/issues/203) | BFF uniform compute API (HTTP). MCP is in-process Core ensure, not this slice ([How this MCP product relates to orchestrator phase 3](https://github.com/SteveDraper/Planets-Console/issues/320)) |

---

## Testing

- Unit: scope normalization, WILDCARD keys, priority dequeue, epoch discard, dependency gating (no worker without deps).
- Integration: fixture analytics with mutual dependencies; fleet+scores cold gap-fill parallelism; attach_inflight does not double pool workers.
- Regression: existing `test_export_dependency_walk`, gap-fill/epoch scenarios ported off `FleetGapFillCoordinator` onto orchestrator (#204), scheduler fairness tests ported to orchestrator.
- #204: own-DAG fleet→scores elision; `ensure_blocked` without submit-and-wait; wait timeout does not abort shared work.
