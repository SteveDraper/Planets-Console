"""Unit tests for compute diagnostics scope, freeze, and observer wiring."""

from __future__ import annotations

import threading

import pytest
from api.analytics.catalog import TurnAnalyticCatalogEntry
from api.analytics.export_types import ExportScope
from api.analytics.exports.empty import empty_export_catalog_for
from api.analytics.registration import TurnAnalyticRegistration
from api.compute import (
    AnalyticComputeProfile,
    ComputeOrchestrator,
    ComputeRequest,
    ComputeScope,
    ComputeStepSpec,
    ScopeKeySpec,
    build_compute_registry,
    normalize_export_scope_to_compute_scope,
    reset_compute_worker_pool_for_tests,
)
from api.compute.diagnostics import (
    ShellContextKey,
    get_compute_diagnostics_controller,
    reset_compute_diagnostics_for_tests,
    snapshot_to_wire,
)
from api.compute.diagnostics.in_flight import in_flight_to_wire
from api.compute.diagnostics.scope import (
    collect_diagnostic_ancestor_turns,
    scope_in_diagnostic_scope,
)
from api.compute.diagnostics.single_step_preview import SingleStepPin
from api.compute.orchestrator import ComputeNodeRun
from api.compute.pools import BandedWorkItem, ComputeWorkerPool, PoolWorkItem
from api.compute.priority_band import ComputePriorityBand
from api.compute.runtime import get_compute_orchestrator, reset_orchestrators_for_tests
from api.compute.scope import format_compute_scope_key
from api.compute.submission_open import SubmissionOpen
from api.compute.wire import StepResult
from api.config import ApiConfig, set_config

from tests.compute_orchestrator_fixtures import (
    BACKGROUND_LANE_WAIT_SECONDS,
    StubPersistencePolicy,
)
from tests.compute_pool_test_helpers import QUEUED_ONLY_STEP_WORK, complete_running_pool_step
from tests.compute_published_band_helpers import enqueue_held_item
from tests.fixtures.export_framework.diamond_exports import SHARED_ID
from tests.fixtures.export_framework.harness import (
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    make_fixture_query_context,
)


def _take_queued_item(pool: ComputeWorkerPool) -> PoolWorkItem | None:
    picked = pool.take_next_item_for_tests()
    return None if picked is None else picked.item


def _queued_items(pool: ComputeWorkerPool) -> tuple[PoolWorkItem, ...]:
    return tuple(queued.item for queued in pool.snapshot_work_queue())


@pytest.fixture(autouse=True)
def _reset_compute_diagnostics_state():
    reset_compute_diagnostics_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)
    set_config(ApiConfig(storage_backend="ephemeral", compute_diagnostics=True))
    yield
    reset_compute_diagnostics_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=0)
    set_config(ApiConfig(storage_backend="ephemeral", compute_diagnostics=False))


def test_collect_diagnostic_ancestor_turns_includes_fleet_dependency_turn(sample_turn):
    from api.analytics.exports.registry import EXPORT_REGISTRY

    turns = collect_diagnostic_ancestor_turns(
        sample_turn.settings.turn,
        export_registry=EXPORT_REGISTRY,
        compute_analytic_ids=frozenset({"fleet", "scores"}),
    )
    assert sample_turn.settings.turn in turns
    assert (sample_turn.settings.turn - 1) in turns


def test_scope_in_diagnostic_scope_filters_game_and_turn():
    scope = ComputeScope(
        analytic_id="scores",
        game_id=1,
        perspective=1,
        turn=8,
        player_id=3,
    )
    assert scope_in_diagnostic_scope(
        scope,
        game_id=1,
        perspective=1,
        ancestor_turns=frozenset({8, 7}),
    )
    assert not scope_in_diagnostic_scope(
        scope,
        game_id=2,
        perspective=1,
        ancestor_turns=frozenset({8, 7}),
    )


def test_freeze_dispatch_gate_blocks_frozen_scope(sample_turn):
    ctx = make_fixture_query_context(sample_turn)
    pool = reset_compute_worker_pool_for_tests(worker_count=1)
    orchestrator = ComputeOrchestrator(
        compute_registry=build_compute_registry(()),
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    export_scope = ExportScope(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
        player_id=sample_turn.scores[0].ownerid,
    )
    scope = ComputeScope(
        analytic_id="scores",
        game_id=export_scope.game_id,
        perspective=export_scope.perspective,
        turn=export_scope.turn,
        player_id=export_scope.player_id,
    )
    node = ComputeNodeRun(
        scope=scope, dependency_scopes=(), state="ready", submission_open=SubmissionOpen()
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    assert controller._dispatch_gate(node) is False
    controller.set_allowlist(shell, frozenset({export_scope.player_id}))
    # Allowlist is focus-only; it must not free-run the player.
    assert controller._dispatch_gate(node) is False


def _thread_pool_registration(analytic_id: str) -> TurnAnalyticRegistration:
    return TurnAnalyticRegistration(
        catalog_entry=TurnAnalyticCatalogEntry(
            id=analytic_id,
            name=analytic_id,
            supports_table=True,
            supports_map=False,
            type="selectable",
        ),
        compute=lambda _ctx: {"analyticId": analytic_id},
        export_catalog=empty_export_catalog_for(analytic_id),
        scope_key_spec=ScopeKeySpec(axes=("perspective", "turn", "player_id")),
        compute_profile=AnalyticComputeProfile(
            steps=(ComputeStepSpec(step_kind="materialize", backend="thread"),),
        ),
        persistence_policy=StubPersistencePolicy(),
        build_step_job_wires=(
            ("materialize", lambda scope, **_kwargs: {"scope": scope.analytic_id}),
        ),
        run_steps=(("materialize", lambda job: {"result": job["scope"]}),),
    )


def _scores_inline_materialize_registration() -> TurnAnalyticRegistration:
    """Minimal scores registration so completion history resolves COMPUTE_REGISTRY."""
    return TurnAnalyticRegistration(
        catalog_entry=TurnAnalyticCatalogEntry(
            id="scores",
            name="scores",
            supports_table=True,
            supports_map=False,
            type="selectable",
        ),
        compute=lambda _ctx: {"analyticId": "scores"},
        export_catalog=empty_export_catalog_for("scores"),
        scope_key_spec=ScopeKeySpec(axes=("perspective", "turn", "player_id")),
        compute_profile=AnalyticComputeProfile(
            steps=(ComputeStepSpec(step_kind="materialize", backend="inline"),),
        ),
        persistence_policy=StubPersistencePolicy(),
        build_step_job_wires=(
            ("materialize", lambda scope, **_kwargs: {"scope": scope.analytic_id}),
        ),
        run_steps=(("materialize", lambda job: {"result": job["scope"]}),),
    )


def _bound_pool_orchestrator(sample_turn):
    """Bind a pool-backed orchestrator and return controller wiring for gate tests."""
    compute_registry = build_compute_registry((_thread_pool_registration(SHARED_ID),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    pool_submissions: list[ComputeScope] = []

    def pool_submitter(node, _step, **_kwargs) -> None:
        pool_submissions.append(node.scope)

    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        pool_submitter=pool_submitter,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    export_scope = ExportScope(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
        player_id=sample_turn.scores[0].ownerid,
    )
    scope = normalize_export_scope_to_compute_scope(
        export_scope,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    return controller, orchestrator, shell, scope, pool_submissions, ctx


def _player_scope(
    ctx,
    *,
    player_id: int,
    analytic_id: str,
    scope_key_spec: ScopeKeySpec,
) -> ComputeScope:
    export_scope = ExportScope(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
        player_id=player_id,
    )
    return normalize_export_scope_to_compute_scope(
        export_scope,
        analytic_id=analytic_id,
        scope_key_spec=scope_key_spec,
    )


def test_disarm_redispatches_ready_node_without_unrelated_completion(sample_turn):
    controller, orchestrator, shell, scope, pool_submissions, ctx = _bound_pool_orchestrator(
        sample_turn
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    assert pool_submissions == []
    assert orchestrator.nodes[scope].state == "ready"
    assert orchestrator.ready_scopes() == (scope,)

    controller.set_freeze_armed(shell, freeze_armed=False)
    assert pool_submissions == [scope]
    assert orchestrator.nodes[scope].state == "running"


def test_allowlist_does_not_free_run_ready_node(sample_turn):
    """Focus allowlist must not redispatch; work advances only via single-step."""
    controller, orchestrator, shell, scope, pool_submissions, ctx = _bound_pool_orchestrator(
        sample_turn
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    assert pool_submissions == []
    assert orchestrator.nodes[scope].state == "ready"

    controller.set_allowlist(shell, frozenset({scope.player_id}))
    assert pool_submissions == []
    assert orchestrator.nodes[scope].state == "ready"


def test_single_step_empty_allowlist_is_noop(sample_turn):
    controller, orchestrator, shell, scope, pool_submissions, ctx = _bound_pool_orchestrator(
        sample_turn
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    assert pool_submissions == []

    assert controller.single_step(shell) is False
    assert pool_submissions == []
    assert orchestrator.nodes[scope].state == "ready"
    assert controller._single_step.grants_remaining == 0
    assert controller._single_step.dispatch_slots_remaining == 0
    preview, reason = controller.preview_single_step(shell)
    assert preview is None
    assert reason == "empty_allowlist"
    wire = snapshot_to_wire(controller.snapshot(shell))
    assert wire["nextSingleStep"] == {"target": None, "disabledReason": "empty_allowlist"}


def test_single_step_nothing_steppable_is_noop(sample_turn):
    """Non-empty focus + freeze must not arm latent grants when preview has no target."""
    controller, orchestrator, shell, scope, pool_submissions, ctx = _bound_pool_orchestrator(
        sample_turn
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({scope.player_id}))
    # No ready focus work and no held focus pool item -- preview is nothing_steppable.
    preview, reason = controller.preview_single_step(shell)
    assert preview is None
    assert reason == "nothing_steppable"

    assert controller.single_step(shell) is False
    assert pool_submissions == []
    assert controller._single_step.grants_remaining == 0
    assert controller._single_step.dispatch_slots_remaining == 0
    assert controller._single_step.shell is None
    wire = snapshot_to_wire(controller.snapshot(shell))
    assert wire["nextSingleStep"] == {"target": None, "disabledReason": "nothing_steppable"}


def test_pool_persist_failure_under_freeze_matches_ghost_running_fingerprint(sample_turn):
    """Regression: persist raise after pool success must not freeze the DAG as running.

    User-visible fingerprint from game 628580 / player 2: last scores tier_solve node
    stays ``running``, completion history already has pool success, queues/in-flight are
    empty, and ``nextSingleStep`` is ``nothing_steppable`` so scores never updates.
    """
    persist_error = RuntimeError("persist failed")

    class _RaisingPersistence(StubPersistencePolicy):
        def persist(self, _ctx, scope, result_wire):
            del scope, result_wire
            raise persist_error

    def run_tier_solve(_job):
        return StepResult(outcome="persist", payload={"result": "tier"})

    compute_registry = build_compute_registry(
        (
            TurnAnalyticRegistration(
                catalog_entry=TurnAnalyticCatalogEntry(
                    id=SHARED_ID,
                    name=SHARED_ID,
                    supports_table=True,
                    supports_map=False,
                    type="selectable",
                ),
                compute=lambda _ctx: {"analyticId": SHARED_ID},
                export_catalog=empty_export_catalog_for(SHARED_ID),
                scope_key_spec=ScopeKeySpec(axes=("perspective", "turn", "player_id")),
                compute_profile=AnalyticComputeProfile(
                    steps=(ComputeStepSpec(step_kind="tier_solve", backend="thread"),),
                ),
                persistence_policy=_RaisingPersistence(),
                build_step_job_wires=(
                    ("tier_solve", lambda scope, **_kwargs: {"scope": scope.analytic_id}),
                ),
                run_steps=(("tier_solve", run_tier_solve),),
            ),
        )
    )
    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    pool_submissions: list[ComputeScope] = []

    def pool_submitter(node, _step, **_kwargs) -> None:
        pool_submissions.append(node.scope)

    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        pool_submitter=pool_submitter,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    scope = _player_scope(
        ctx,
        player_id=sample_turn.scores[0].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({scope.player_id}))
    orchestrator.submit(
        ComputeRequest(
            ctx=ctx,
            scope=scope,
            step_kind="tier_solve",
        )
    )
    assert orchestrator.nodes[scope].state == "ready"
    assert controller.single_step(shell) is True
    assert pool_submissions == [scope]
    assert orchestrator.nodes[scope].state == "running"

    # Simulate pool worker finish: step succeeds, then deferred persist raises.
    complete_running_pool_step(
        orchestrator,
        scope,
        result_wire=StepResult(outcome="persist", payload={"result": "tier"}),
    )

    wire = snapshot_to_wire(controller.snapshot(shell))
    assert wire["freezeArmed"] is True
    assert wire["poolQueue"] == []
    assert wire["inFlight"] == []
    assert wire["readyQueue"] == []
    assert wire["nextSingleStep"] == {"target": None, "disabledReason": "nothing_steppable"}
    # Must not leave a ghost running node after persist failure.
    assert orchestrator.nodes[scope].state != "running"
    assert orchestrator.nodes[scope].state == "failed"


def test_slow_pool_persist_under_freeze_must_not_look_idle(sample_turn):
    """Regression: persist-before-complete must not present as an idle frozen DAG.

    Empirically (game 628580 p11 t8 pl2): after tier_solve step-complete, a slow
    scores persist (~80MB rewrite) left the node ``running`` with empty queues and
    ``nothing_steppable``, so freeze looked stuck and scores never streamed
    solutions. Outstanding persist work must remain visible to the observer.
    """
    persist_entered = threading.Event()
    persist_release = threading.Event()
    step_completions: list[str] = []

    class _BlockingPersistence(StubPersistencePolicy):
        def persist(self, _ctx, scope, result_wire):
            del scope, result_wire
            persist_entered.set()
            assert persist_release.wait(timeout=5.0), "persist was not released"

    def run_tier_solve(_job):
        return StepResult(outcome="persist", payload={"result": "tier"})

    compute_registry = build_compute_registry(
        (
            TurnAnalyticRegistration(
                catalog_entry=TurnAnalyticCatalogEntry(
                    id=SHARED_ID,
                    name=SHARED_ID,
                    supports_table=True,
                    supports_map=False,
                    type="selectable",
                ),
                compute=lambda _ctx: {"analyticId": SHARED_ID},
                export_catalog=empty_export_catalog_for(SHARED_ID),
                scope_key_spec=ScopeKeySpec(axes=("perspective", "turn", "player_id")),
                compute_profile=AnalyticComputeProfile(
                    steps=(ComputeStepSpec(step_kind="tier_solve", backend="thread"),),
                ),
                persistence_policy=_BlockingPersistence(),
                build_step_job_wires=(
                    ("tier_solve", lambda scope, **_kwargs: {"scope": scope.analytic_id}),
                ),
                run_steps=(("tier_solve", run_tier_solve),),
            ),
        )
    )
    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    pool_submissions: list[ComputeScope] = []

    def pool_submitter(node, _step, **_kwargs) -> None:
        pool_submissions.append(node.scope)

    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        pool_submitter=pool_submitter,
    )

    def _on_step_complete(_scope, _node, finished_step, _step_index, terminal_state):
        step_completions.append(
            f"{finished_step.backend}:{finished_step.step_kind}:{terminal_state}"
        )

    orchestrator.observers.register_step_complete_listener(_on_step_complete)
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    scope = _player_scope(
        ctx,
        player_id=sample_turn.scores[0].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({scope.player_id}))
    orchestrator.submit(
        ComputeRequest(
            ctx=ctx,
            scope=scope,
            step_kind="tier_solve",
        )
    )
    assert controller.single_step(shell) is True
    assert pool_submissions == [scope]

    worker_error: list[BaseException] = []

    def complete_on_worker() -> None:
        try:
            complete_running_pool_step(
                orchestrator,
                scope,
                result_wire=StepResult(outcome="persist", payload={"result": "tier"}),
            )
        except BaseException as exc:  # noqa: BLE001 - capture for main-thread assert
            worker_error.append(exc)

    worker = threading.Thread(target=complete_on_worker, name="slow-persist-complete")
    worker.start()
    assert persist_entered.wait(timeout=5.0), "persist did not start"

    try:
        assert step_completions == ["thread:tier_solve:success"]
        wire = snapshot_to_wire(controller.snapshot(shell))
        assert wire["nextSingleStep"] == {
            "target": None,
            "disabledReason": "work_in_progress",
        }
        looks_idle = (
            wire["poolQueue"] == []
            and wire["inFlight"] == []
            and wire["readyQueue"] == []
            and wire["nextSingleStep"] == {"target": None, "disabledReason": "nothing_steppable"}
            and orchestrator.nodes[scope].state == "running"
        )
        assert not looks_idle, (
            "persist-before-complete must not look like an idle frozen DAG "
            f"(wire={wire!r}, state={orchestrator.nodes[scope].state!r})"
        )
    finally:
        persist_release.set()
        worker.join(timeout=5.0)

    assert not worker.is_alive()
    assert worker_error == []
    assert orchestrator.nodes[scope].state == "complete"


def test_single_step_redispatches_ready_node_into_pool(sample_turn):
    controller, orchestrator, shell, scope, pool_submissions, ctx = _bound_pool_orchestrator(
        sample_turn
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({scope.player_id}))
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    assert pool_submissions == []
    assert orchestrator.nodes[scope].state == "ready"

    preview, reason = controller.preview_single_step(shell)
    assert reason is None
    assert preview is not None
    assert preview.source == "would_dispatch"
    assert preview.analytic_id == scope.analytic_id
    assert preview.scope_key == format_compute_scope_key(scope)

    assert controller.single_step(shell) is True
    assert pool_submissions == [scope]
    assert orchestrator.nodes[scope].state == "running"


def test_single_step_inline_ready_clears_orphan_pool_grant(
    sample_turn, close_background_lane_at_teardown
):
    """Inline single-step must not leave a dequeue grant for a later frozen pool item."""
    from api.analytics.exports.catalog import AnalyticExportCatalog
    from api.analytics.exports.registry import merge_export_registry
    from api.analytics.scores.compute_orchestration import SCORES_MATERIALIZE

    scores_stub_export = AnalyticExportCatalog(
        analytic_id="scores",
        is_ensure_satisfied=lambda _ctx, _scope: True,
    )
    compute_registry = build_compute_registry((_scores_inline_materialize_registration(),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=merge_export_registry(scores_stub_export),
    )
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = close_background_lane_at_teardown(
        ComputeOrchestrator(
            compute_registry=compute_registry,
            worker_pool=pool,
        )
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    inline_scope = normalize_export_scope_to_compute_scope(
        ExportScope(
            game_id=ctx.game_id,
            perspective=ctx.perspective,
            turn=ctx.ambient_turn,
            player_id=sample_turn.scores[0].ownerid,
        ),
        analytic_id="scores",
        scope_key_spec=compute_registry["scores"].scope_key_spec,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({inline_scope.player_id}))
    handle = orchestrator.submit(
        ComputeRequest(ctx=ctx, scope=inline_scope, step_kind=SCORES_MATERIALIZE),
    )
    assert handle.state == "ready"
    assert orchestrator.nodes[inline_scope].state == "ready"

    assert controller.single_step(shell) is True
    # The inline target runs on the orchestrator's background lane.
    assert orchestrator.drain_background_lane(timeout=BACKGROUND_LANE_WAIT_SECONDS)
    assert orchestrator.nodes[inline_scope].state == "complete"
    assert controller._single_step.dispatch_slots_remaining == 0
    assert controller._single_step.grants_remaining == 0
    assert controller._single_step.shell is None

    registration_id = orchestrator.pool_registration_id
    assert registration_id is not None
    later_held = PoolWorkItem(
        orchestrator_id=registration_id,
        scope=_player_scope(
            ctx,
            player_id=sample_turn.scores[1].ownerid,
            analytic_id="scores",
            scope_key_spec=compute_registry["scores"].scope_key_spec,
        ),
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )
    enqueue_held_item(pool, later_held)
    assert controller._pool_item_is_runnable(later_held) is False
    assert _take_queued_item(pool) is None


def test_single_step_releases_exactly_one_of_multiple_ready_scopes(sample_turn):
    compute_registry = build_compute_registry((_thread_pool_registration(SHARED_ID),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    pool_submissions: list[ComputeScope] = []

    def pool_submitter(node, _step, **_kwargs) -> None:
        pool_submissions.append(node.scope)

    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        pool_submitter=pool_submitter,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    scope_a = _player_scope(
        ctx,
        player_id=sample_turn.scores[0].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    scope_b = _player_scope(
        ctx,
        player_id=sample_turn.scores[1].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({scope_a.player_id, scope_b.player_id}))
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope_a))
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope_b))
    assert pool_submissions == []
    assert orchestrator.nodes[scope_a].state == "ready"
    assert orchestrator.nodes[scope_b].state == "ready"

    assert controller.single_step(shell) is True
    assert len(pool_submissions) == 1
    released = pool_submissions[0]
    held = scope_b if released == scope_a else scope_a
    assert released in {scope_a, scope_b}
    assert orchestrator.nodes[released].state == "running"
    assert orchestrator.nodes[held].state == "ready"
    assert controller._single_step.dispatch_slots_remaining == 0
    assert controller._single_step.grants_remaining == 1


def test_single_step_only_releases_focus_ready_scope(sample_turn):
    compute_registry = build_compute_registry((_thread_pool_registration(SHARED_ID),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    pool_submissions: list[ComputeScope] = []

    def pool_submitter(node, _step, **_kwargs) -> None:
        pool_submissions.append(node.scope)

    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        pool_submitter=pool_submitter,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    focus_scope = _player_scope(
        ctx,
        player_id=sample_turn.scores[0].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    other_scope = _player_scope(
        ctx,
        player_id=sample_turn.scores[1].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({focus_scope.player_id}))
    # Submit non-focus first so ready-queue order would prefer it without focus filtering.
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=other_scope))
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=focus_scope))
    assert pool_submissions == []

    assert controller.single_step(shell) is True
    assert pool_submissions == [focus_scope]
    assert orchestrator.nodes[focus_scope].state == "running"
    assert orchestrator.nodes[other_scope].state == "ready"


def test_single_step_prefers_held_pool_item_over_ready_dispatch(sample_turn):
    """Same-band held beats ready (already queued approximates unfrozen FIFO)."""
    compute_registry = build_compute_registry((_thread_pool_registration(SHARED_ID),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    ready_scope = _player_scope(
        ctx,
        player_id=sample_turn.scores[0].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    held_scope = _player_scope(
        ctx,
        player_id=sample_turn.scores[1].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    registration_id = orchestrator.pool_registration_id
    assert registration_id is not None
    held_item = PoolWorkItem(
        orchestrator_id=registration_id,
        scope=held_scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({ready_scope.player_id, held_scope.player_id}))
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=ready_scope))
    enqueue_held_item(pool, held_item)
    assert orchestrator.nodes[ready_scope].state == "ready"

    preview, reason = controller.preview_single_step(shell)
    assert reason is None
    assert preview is not None
    assert preview.source == "held"
    assert preview.scope_key == format_compute_scope_key(held_scope)
    assert snapshot_to_wire(controller.snapshot(shell))["nextSingleStep"]["target"]["source"] == (
        "held"
    )

    assert controller.single_step(shell) is True
    assert orchestrator.nodes[ready_scope].state == "ready"
    assert controller._single_step.dispatch_slots_remaining == 0
    assert controller._single_step.grants_remaining == 1
    assert controller._pool_item_is_runnable(held_item) is True
    assert controller._single_step.grants_remaining == 1

    released = _take_queued_item(pool)
    assert released is held_item
    assert controller._single_step.grants_remaining == 0
    assert controller._pool_item_is_runnable(held_item) is False


def test_single_step_prefers_interactive_ready_over_background_held(sample_turn):
    """Higher-band ready dispatch outranks lower-band held pool work."""
    compute_registry = build_compute_registry((_thread_pool_registration(SHARED_ID),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    interactive_scope = _player_scope(
        ctx,
        player_id=sample_turn.scores[0].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    held_scope = _player_scope(
        ctx,
        player_id=sample_turn.scores[1].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    registration_id = orchestrator.pool_registration_id
    assert registration_id is not None
    held_item = PoolWorkItem(
        orchestrator_id=registration_id,
        scope=held_scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({interactive_scope.player_id, held_scope.player_id}))
    orchestrator.submit(
        ComputeRequest(ctx=ctx, scope=interactive_scope, priority_band="interactive_ensure"),
    )
    enqueue_held_item(pool, held_item)
    assert orchestrator.nodes[interactive_scope].state == "ready"

    preview, reason = controller.preview_single_step(shell)
    assert reason is None
    assert preview is not None
    assert preview.source == "would_dispatch"
    assert preview.priority_band == "interactive_ensure"
    assert preview.scope_key == format_compute_scope_key(interactive_scope)

    assert controller.single_step(shell) is True
    assert orchestrator.nodes[interactive_scope].state == "running"
    assert controller._pool_item_is_runnable(held_item) is False


def test_single_step_prefers_interactive_ready_on_singleton(sample_turn):
    """Band order wins when background then interactive_ensure share one orchestrator."""
    compute_registry = build_compute_registry((_thread_pool_registration(SHARED_ID),))
    submissions: list[tuple[ComputeScope, ComputePriorityBand]] = []

    def pool_submitter(node, _step, **_kwargs) -> None:
        submissions.append((node.scope, node.priority_band))

    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        pool_submitter=pool_submitter,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    player_id = sample_turn.scores[0].ownerid
    shared_scope = _player_scope(
        ctx,
        player_id=player_id,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({player_id}))
    orchestrator.submit(
        ComputeRequest(ctx=ctx, scope=shared_scope, priority_band="background"),
    )
    orchestrator.submit(
        ComputeRequest(ctx=ctx, scope=shared_scope, priority_band="interactive_ensure"),
    )
    assert submissions == []

    preview, reason = controller.preview_single_step(shell)
    assert reason is None
    assert preview is not None
    assert preview.priority_band == "interactive_ensure"
    assert preview.source == "would_dispatch"
    assert preview.scope_key == format_compute_scope_key(shared_scope)

    assert controller.single_step(shell) is True
    assert submissions == [(shared_scope, "interactive_ensure")]
    assert orchestrator.nodes[shared_scope].state == "running"
    assert orchestrator.nodes[shared_scope].priority_band == "interactive_ensure"


def test_dispatch_gate_rejects_wrong_orchestrator_when_pin_armed(sample_turn):
    """Gate must enforce the same orchestrator pin that commit already uses.

    When a single-step pin targets orch A, a matching ready node on orch B must
    fail the gate (not only commit) so dispatch does not rotate the ready queue.
    """
    compute_registry = build_compute_registry((_thread_pool_registration(SHARED_ID),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orch_a = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    orch_b = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orch_a, ctx)
    controller.bind_orchestrator(orch_b, ctx)
    id_a = orch_a.pool_registration_id
    id_b = orch_b.pool_registration_id
    assert id_a is not None and id_b is not None and id_a != id_b

    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    player_id = sample_turn.scores[0].ownerid
    scope = _player_scope(
        ctx,
        player_id=player_id,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({player_id}))

    with controller._lock:
        controller._single_step.shell = shell
        controller._single_step.target = SingleStepPin(
            orchestrator_id=id_a,
            scope=scope,
            execution_generation=0,
            step_index=0,
        )
        controller._single_step.dispatch_slots_remaining = 1
        controller._single_step.grants_remaining = 1

    node = ComputeNodeRun(
        scope=scope,
        dependency_scopes=(),
        state="ready",
        submission_open=SubmissionOpen(),
    )
    # Bound gates capture each orchestrator's registration id at bind time.
    assert len(orch_a._observers.dispatch_gates) == 1
    assert len(orch_b._observers.dispatch_gates) == 1
    assert orch_a._observers.dispatch_gates[0](node) is True
    assert orch_b._observers.dispatch_gates[0](node) is False
    # Commit agrees: wrong orch cannot consume the armed slot.
    assert controller._commit_single_step_dispatch(node, orchestrator_id=id_b) is False
    assert controller._single_step.dispatch_slots_remaining == 1


def test_single_step_does_not_burn_slot_when_later_gate_rejects(sample_turn):
    """A rejecting non-diagnostics gate must not leave the armed slot consumed.

    Scores global-pause registers after the diagnostics gate. If slot consume lived
    inside ``all(gate)``, pause rejecting tier_solve burned the single-step slot and
    left Run spinning on the same would_dispatch target.
    """
    compute_registry = build_compute_registry((_thread_pool_registration(SHARED_ID),))
    pool_submissions: list[ComputeScope] = []

    def pool_submitter(node, _step, **_kwargs) -> None:
        pool_submissions.append(node.scope)

    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        pool_submitter=pool_submitter,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    # Reject every node -- models scores pause blocking the selected profile step.
    orchestrator.observers.register_dispatch_gate(lambda _node: False)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    player_id = sample_turn.scores[0].ownerid
    scope = _player_scope(
        ctx,
        player_id=player_id,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({player_id}))
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    assert orchestrator.nodes[scope].state == "ready"

    assert controller.single_step(shell) is False
    assert pool_submissions == []
    assert orchestrator.nodes[scope].state == "ready"
    assert controller._single_step.dispatch_slots_remaining == 0
    assert controller._single_step.grants_remaining == 0

    preview, reason = controller.preview_single_step(shell)
    assert reason is None
    assert preview is not None
    assert preview.source == "would_dispatch"


def test_single_step_prefers_focus_held_over_non_focus_held(sample_turn):
    """Single-step must never prefer non-allowlisted held work over focus held work."""
    compute_registry = build_compute_registry((_thread_pool_registration(SHARED_ID),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=DIAMOND_FIXTURE_EXPORT_REGISTRY,
    )
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    focus_scope = _player_scope(
        ctx,
        player_id=sample_turn.scores[0].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    other_scope = _player_scope(
        ctx,
        player_id=sample_turn.scores[1].ownerid,
        analytic_id=SHARED_ID,
        scope_key_spec=compute_registry[SHARED_ID].scope_key_spec,
    )
    registration_id = orchestrator.pool_registration_id
    assert registration_id is not None
    other_item = PoolWorkItem(
        orchestrator_id=registration_id,
        scope=other_scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )
    focus_item = PoolWorkItem(
        orchestrator_id=registration_id,
        scope=focus_scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({focus_scope.player_id}))
    # Non-focus higher-priority item is first; focus item second.
    enqueue_held_item(pool, other_item)
    enqueue_held_item(pool, focus_item)

    assert controller.single_step(shell) is True
    assert controller._pool_item_is_runnable(other_item) is False
    assert controller._pool_item_is_runnable(focus_item) is True

    released = _take_queued_item(pool)
    assert released is focus_item
    assert controller._single_step.grants_remaining == 0
    assert _queued_items(pool) == (other_item,)
    assert _take_queued_item(pool) is None


def test_single_step_pool_dequeue_releases_one_held_item(sample_turn):
    controller, pool, shell, item = _pool_held_item_fixture(sample_turn, worker_count=0)

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({item.scope.player_id}))
    enqueue_held_item(pool, item)
    assert controller._pool_item_is_runnable(item) is False
    controller.single_step(shell)
    assert controller._pool_item_is_runnable(item) is True
    assert controller._single_step.grants_remaining == 1

    released = _take_queued_item(pool)
    assert released is item
    assert controller._single_step.grants_remaining == 0
    assert controller._pool_item_is_runnable(item) is False
    assert _take_queued_item(pool) is None


def test_single_step_dequeue_selects_by_priority_without_burning_grant_on_filter(
    sample_turn,
):
    """Filter must not consume the grant while scanning lower-priority frozen items."""
    controller, pool, shell, low_item = _pool_held_item_fixture(sample_turn, worker_count=0)
    high_scope = normalize_export_scope_to_compute_scope(
        ExportScope(
            game_id=shell.game_id,
            perspective=shell.perspective,
            turn=shell.turn,
            player_id=sample_turn.scores[1].ownerid,
        ),
        analytic_id="pool-analytic",
        scope_key_spec=ScopeKeySpec(axes=("perspective", "turn", "player_id")),
    )
    high_item = PoolWorkItem(
        orchestrator_id=low_item.orchestrator_id,
        scope=high_scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(
        shell,
        frozenset({low_item.scope.player_id, high_scope.player_id}),
    )
    # Lower-priority frozen item is first in the queue; higher-priority second.
    enqueue_held_item(pool, low_item)
    enqueue_held_item(pool, high_item, "interactive_ensure")
    assert controller.single_step(shell) is True
    assert controller._single_step.grants_remaining == 1

    released = _take_queued_item(pool)
    assert released is high_item
    assert controller._single_step.grants_remaining == 0
    assert _queued_items(pool) == (low_item,)
    assert controller._pool_item_is_runnable(low_item) is False
    assert _take_queued_item(pool) is None


def test_single_step_does_not_release_non_focus_held_when_focus_has_ready(
    sample_turn,
):
    """With focus allowlist, single-step must not release non-focus held work."""
    controller, pool, shell, frozen_item = _pool_held_item_fixture(sample_turn, worker_count=0)
    focus_player = sample_turn.scores[1].ownerid
    focus_scope = normalize_export_scope_to_compute_scope(
        ExportScope(
            game_id=shell.game_id,
            perspective=shell.perspective,
            turn=shell.turn,
            player_id=focus_player,
        ),
        analytic_id="pool-analytic",
        scope_key_spec=ScopeKeySpec(axes=("perspective", "turn", "player_id")),
    )
    focus_item = PoolWorkItem(
        orchestrator_id=frozen_item.orchestrator_id,
        scope=focus_scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({focus_player}))
    enqueue_held_item(pool, frozen_item)
    enqueue_held_item(pool, focus_item)
    assert controller.single_step(shell) is True

    first = _take_queued_item(pool)
    assert first is focus_item
    assert controller._single_step.grants_remaining == 0
    assert _queued_items(pool) == (frozen_item,)
    assert _take_queued_item(pool) is None


def test_single_step_grant_releases_only_one_item_under_concurrent_dequeue(
    sample_turn,
):
    """One grant must release exactly one frozen item when two workers race dequeue."""
    controller, pool, shell, first_item = _pool_held_item_fixture(sample_turn, worker_count=0)
    second_scope = normalize_export_scope_to_compute_scope(
        ExportScope(
            game_id=shell.game_id,
            perspective=shell.perspective,
            turn=shell.turn,
            player_id=sample_turn.scores[1].ownerid,
        ),
        analytic_id="pool-analytic",
        scope_key_spec=ScopeKeySpec(axes=("perspective", "turn", "player_id")),
    )
    second_item = PoolWorkItem(
        orchestrator_id=first_item.orchestrator_id,
        scope=second_scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(
        shell,
        frozenset({first_item.scope.player_id, second_scope.player_id}),
    )
    enqueue_held_item(pool, first_item)
    enqueue_held_item(pool, second_item)
    assert controller.single_step(shell) is True
    assert controller._single_step.grants_remaining == 1

    start = threading.Barrier(2)
    released: list[PoolWorkItem | None] = []
    released_lock = threading.Lock()

    def dequeue_once() -> None:
        start.wait(timeout=2.0)
        item = _take_queued_item(pool)
        with released_lock:
            released.append(item)

    workers = [threading.Thread(target=dequeue_once) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=5.0)
        assert not worker.is_alive()

    non_none = [item for item in released if item is not None]
    assert len(released) == 2
    assert len(non_none) == 1
    assert non_none[0] in {first_item, second_item}
    assert controller._single_step.grants_remaining == 0
    assert len(pool.snapshot_work_queue()) == 1
    assert _take_queued_item(pool) is None


def _pool_held_item_fixture(sample_turn, *, worker_count: int = 0):
    """Bind diagnostics to a pool-backed orchestrator and return one held work item."""
    registration = TurnAnalyticRegistration(
        catalog_entry=TurnAnalyticCatalogEntry(
            id="pool-analytic",
            name="pool-analytic",
            supports_table=True,
            supports_map=False,
            type="selectable",
        ),
        compute=lambda _ctx: {"analyticId": "pool-analytic"},
        export_catalog=empty_export_catalog_for("pool-analytic"),
        scope_key_spec=ScopeKeySpec(axes=("perspective", "turn", "player_id")),
        compute_profile=AnalyticComputeProfile(
            steps=(ComputeStepSpec(step_kind="materialize", backend="thread"),),
        ),
        persistence_policy=StubPersistencePolicy(),
        build_step_job_wires=(
            (
                "materialize",
                lambda scope, **_kwargs: {"scope": scope.analytic_id},
            ),
        ),
        run_steps=(("materialize", lambda job: {"result": job["scope"]}),),
    )
    compute_registry = build_compute_registry((registration,))
    ctx = make_fixture_query_context(sample_turn)
    pool = reset_compute_worker_pool_for_tests(worker_count=worker_count)
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    export_scope = ExportScope(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
        player_id=sample_turn.scores[0].ownerid,
    )
    scope = normalize_export_scope_to_compute_scope(
        export_scope,
        analytic_id="pool-analytic",
        scope_key_spec=compute_registry["pool-analytic"].scope_key_spec,
    )
    registration_id = orchestrator.pool_registration_id
    assert registration_id is not None
    item = PoolWorkItem(
        orchestrator_id=registration_id,
        scope=scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )
    return controller, pool, shell, item


def test_snapshot_does_not_consume_single_step_grant(sample_turn):
    controller, pool, shell, item = _pool_held_item_fixture(sample_turn, worker_count=0)

    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({item.scope.player_id}))
    enqueue_held_item(pool, item)
    assert controller._pool_item_is_runnable(item) is False

    assert controller.single_step(shell) is True
    assert controller._single_step.grants_remaining == 1

    wire = snapshot_to_wire(controller.snapshot(shell))
    assert controller._single_step.grants_remaining == 1
    assert any(row["state"] == "queued" for row in wire["poolQueue"])
    assert controller._pool_item_is_runnable(item) is True
    assert controller._single_step.grants_remaining == 1

    released = _take_queued_item(pool)
    assert released is item
    assert controller._single_step.grants_remaining == 0
    assert controller._pool_item_is_runnable(item) is False
    assert _take_queued_item(pool) is None


def test_snapshot_wire_shape_includes_required_sections(sample_turn):
    ctx = make_fixture_query_context(sample_turn)
    get_compute_orchestrator()
    controller = get_compute_diagnostics_controller()
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    wire = snapshot_to_wire(controller.snapshot(shell))
    assert set(wire) == {
        "shell",
        "freezeArmed",
        "allowlistedPlayerIds",
        "poolQueue",
        "inFlight",
        "dagNodes",
        "readyQueue",
        "nextSingleStep",
        "completionHistory",
        "recentFailures",
        "serverStreams",
        "liveOccupancy",
        "concurrencyTimeline",
        "concurrencyRollup",
    }
    assert wire["freezeArmed"] is False
    assert wire["inFlight"] == []
    assert wire["liveOccupancy"] == {
        "configuredWorkers": 1,
        "aliveWorkers": 1,
        "workerExceptionCount": 0,
        "lastDequeueMonotonic": None,
        "scopedReadyDepth": 0,
        "scopedInFlightCount": 0,
        "globalInFlightCount": 0,
        "globalQueueDepth": 0,
    }
    assert wire["concurrencyTimeline"] == []
    assert wire["concurrencyRollup"]["eventCount"] == 0
    assert "bottleneckClass" not in wire["concurrencyRollup"]
    assert wire["nextSingleStep"] == {
        "target": None,
        "disabledReason": "freeze_not_armed",
    }


def test_live_occupancy_reports_the_bound_pools_worker_health(sample_turn):
    controller, pool, shell, item = _pool_held_item_fixture(sample_turn, worker_count=0)
    pool.enqueue_for_tests(item)
    assert _take_queued_item(pool) is item
    health = pool.worker_health()
    assert health.last_dequeue_monotonic is not None

    occupancy = snapshot_to_wire(controller.snapshot(shell))["liveOccupancy"]

    assert occupancy["aliveWorkers"] == health.alive_workers == 0
    assert occupancy["workerExceptionCount"] == health.worker_exception_count == 0
    assert occupancy["lastDequeueMonotonic"] == health.last_dequeue_monotonic


def test_live_occupancy_reports_no_workers_when_no_pool_is_bound():
    controller = get_compute_diagnostics_controller()

    wire = snapshot_to_wire(controller.snapshot(ShellContextKey(game_id=1, perspective=1, turn=8)))

    occupancy = wire["liveOccupancy"]
    assert occupancy["configuredWorkers"] == 0
    assert occupancy["aliveWorkers"] == 0
    assert occupancy["workerExceptionCount"] == 0
    assert occupancy["lastDequeueMonotonic"] is None


def test_in_flight_appears_on_dequeue_and_clears_on_pool_item_finished(sample_turn):
    """Pool success step-complete keeps in-flight until the pool item finishes.

    Persist-before-complete needs the row to remain visible after solve success while
    durable write is still outstanding; ``on_item_finished`` is the authoritative clear.
    """
    controller, pool, shell, item = _pool_held_item_fixture(sample_turn, worker_count=0)
    pool.enqueue_for_tests(item)

    wire_before = snapshot_to_wire(controller.snapshot(shell))
    assert wire_before["inFlight"] == []
    assert len(wire_before["poolQueue"]) == 1

    released = _take_queued_item(pool)
    assert released is item
    assert len(controller._in_flight_snapshot()) == 1
    record = controller._in_flight_snapshot()[0]
    assert record.step_key == item.step_key
    in_flight_row = in_flight_to_wire(record)
    assert in_flight_row["scopeKey"] == format_compute_scope_key(item.scope)
    assert in_flight_row["analyticId"] == item.scope.analytic_id
    assert record.priority_band == "background"
    assert record.backend == item.backend
    assert isinstance(record.started_at, str) and record.started_at

    completed_node = ComputeNodeRun(
        scope=item.scope,
        dependency_scopes=(),
        state="succeeded",
        profile_step_index=0,
        step_index=item.step_index,
        submission_open=SubmissionOpen(),
    )
    controller._on_step_complete(
        item.scope,
        completed_node,
        ComputeStepSpec(step_kind=item.step_kind, backend=item.backend),
        item.step_index,
        "success",
        orchestrator_id=item.orchestrator_id,
    )
    assert len(controller._in_flight_snapshot()) == 1

    controller._on_pool_item_finished(item)
    assert controller._in_flight_snapshot() == ()
    wire_after = snapshot_to_wire(controller.snapshot(shell))
    assert wire_after["inFlight"] == []


def test_in_flight_clear_is_scoped_to_orchestrator_id(sample_turn):
    """Same scope on two orchestrators: completing one must not clear the other."""
    controller, pool, shell, item_a = _pool_held_item_fixture(sample_turn, worker_count=0)
    item_b = PoolWorkItem(
        orchestrator_id=item_a.orchestrator_id + 1,
        scope=item_a.scope,
        execution_generation=0,
        step_kind=item_a.step_kind,
        backend=item_a.backend,
        step_index=item_a.step_index,
        work=item_a.work,
    )
    pool.enqueue_for_tests(item_a)
    pool.enqueue_for_tests(item_b)
    assert _take_queued_item(pool) is item_a
    assert _take_queued_item(pool) is item_b
    assert len(controller._in_flight_snapshot()) == 2

    controller._on_pool_item_finished(item_a)
    remaining = controller._in_flight_snapshot()
    assert len(remaining) == 1
    assert remaining[0].step_key == item_b.step_key


def test_in_flight_clears_when_pool_item_finishes_after_abort(sample_turn):
    """Worker finish clears in-flight even when complete_pool_step is a no-op."""
    controller, pool, shell, item = _pool_held_item_fixture(sample_turn, worker_count=0)
    pool.enqueue_for_tests(item)
    assert _take_queued_item(pool) is item
    assert len(controller._in_flight_snapshot()) == 1

    # Simulate abort-before-finish: step-complete already ran; worker still finishes.
    aborted_node = ComputeNodeRun(
        scope=item.scope,
        dependency_scopes=(),
        state="failed",
        profile_step_index=0,
        step_index=item.step_index,
        submission_open=SubmissionOpen(),
    )
    controller._on_step_complete(
        item.scope,
        aborted_node,
        ComputeStepSpec(step_kind=item.step_kind, backend=item.backend),
        item.step_index,
        "failed",
        orchestrator_id=item.orchestrator_id,
    )
    assert controller._in_flight_snapshot() == ()

    # Re-record a ghost as if abort clear missed, then pool finish must clear it.
    controller._on_pool_item_dequeued(BandedWorkItem(item=item, priority_band="background"))
    assert len(controller._in_flight_snapshot()) == 1
    controller._on_pool_item_finished(item)
    assert controller._in_flight_snapshot() == ()
    assert snapshot_to_wire(controller.snapshot(shell))["inFlight"] == []


def test_snapshot_filters_orphan_in_flight_without_mutating(sample_turn):
    """Orphan in-flight is omitted from the wire; snapshot GET must not purge state."""
    controller, pool, shell, item = _pool_held_item_fixture(sample_turn, worker_count=0)
    pool.enqueue_for_tests(item)
    assert _take_queued_item(pool) is item
    assert len(controller._in_flight_snapshot()) == 1

    # Node never entered running on the bound orchestrator -- orphan for the wire.
    wire = snapshot_to_wire(controller.snapshot(shell))
    assert wire["inFlight"] == []
    assert len(controller._in_flight_snapshot()) == 1


def test_orphan_in_flight_purged_on_lifecycle_reconcile(sample_turn):
    """Orphans are purged on lifecycle reconcile / finish, not on snapshot GET."""
    controller, pool, shell, item = _pool_held_item_fixture(sample_turn, worker_count=0)
    other_item = PoolWorkItem(
        orchestrator_id=item.orchestrator_id,
        scope=ComputeScope(
            analytic_id=item.scope.analytic_id,
            game_id=item.scope.game_id,
            perspective=item.scope.perspective,
            turn=item.scope.turn,
            player_id=(item.scope.player_id or 0) + 1,
        ),
        execution_generation=0,
        step_kind=item.step_kind,
        backend=item.backend,
        step_index=item.step_index,
        work=item.work,
    )
    pool.enqueue_for_tests(item)
    pool.enqueue_for_tests(other_item)
    assert _take_queued_item(pool) is item
    assert _take_queued_item(pool) is other_item
    assert len(controller._in_flight_snapshot()) == 2

    # Snapshot filters only -- does not mutate controller state.
    assert snapshot_to_wire(controller.snapshot(shell))["inFlight"] == []
    assert len(controller._in_flight_snapshot()) == 2

    # Pool-failed step-complete clears the matching row and reconciles other orphans.
    failed_node = ComputeNodeRun(
        scope=item.scope,
        dependency_scopes=(),
        state="failed",
        profile_step_index=0,
        step_index=item.step_index,
        submission_open=SubmissionOpen(),
    )
    controller._on_step_complete(
        item.scope,
        failed_node,
        ComputeStepSpec(step_kind=item.step_kind, backend=item.backend),
        item.step_index,
        "failed",
        orchestrator_id=item.orchestrator_id,
    )
    assert controller._in_flight_snapshot() == ()

    # Finish remains the authoritative clear for the matching row after re-record.
    controller._on_pool_item_dequeued(BandedWorkItem(item=item, priority_band="background"))
    assert len(controller._in_flight_snapshot()) == 1
    controller._on_pool_item_finished(item)
    assert controller._in_flight_snapshot() == ()


def test_snapshot_held_preview_matches_empty_pool_queue(sample_turn):
    """Held next-step cannot appear when the captured pool queue is empty."""
    controller, pool, shell, item = _pool_held_item_fixture(sample_turn, worker_count=0)
    player_id = item.scope.player_id
    assert isinstance(player_id, int)
    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({player_id}))
    wire = snapshot_to_wire(controller.snapshot(shell))
    assert wire["poolQueue"] == []
    target = wire["nextSingleStep"]["target"]
    if target is not None:
        assert target.get("source") != "held"


def test_in_flight_clears_on_orchestrator_unbind(sample_turn):
    controller, pool, shell, item = _pool_held_item_fixture(sample_turn, worker_count=0)
    pool.enqueue_for_tests(item)
    assert _take_queued_item(pool) is item
    # Orphan relative to running nodes; retained until unbind / finish (snapshot
    # filters only and must not purge).
    assert len(controller._in_flight_snapshot()) == 1
    assert snapshot_to_wire(controller.snapshot(shell))["inFlight"] == []
    assert len(controller._in_flight_snapshot()) == 1

    # Locate the bound orchestrator for this pool registration and unbind it.
    bound = next(
        entry
        for entry in controller._bound_orchestrators_snapshot()
        if entry.orchestrator.pool_registration_id == item.orchestrator_id
    )
    controller.unbind_orchestrator(bound.orchestrator)
    assert controller._in_flight_snapshot() == ()


def test_in_flight_snapshot_filters_by_diagnostic_scope(sample_turn):
    controller, pool, shell, item = _pool_held_item_fixture(sample_turn, worker_count=0)
    other_scope = ComputeScope(
        analytic_id=item.scope.analytic_id,
        game_id=item.scope.game_id + 1,
        perspective=item.scope.perspective,
        turn=item.scope.turn,
        player_id=item.scope.player_id,
    )
    other_item = PoolWorkItem(
        orchestrator_id=item.orchestrator_id,
        scope=other_scope,
        execution_generation=0,
        step_kind=item.step_kind,
        backend=item.backend,
        step_index=item.step_index,
        work=item.work,
    )
    pool.enqueue_for_tests(item)
    pool.enqueue_for_tests(other_item)
    assert _take_queued_item(pool) is item
    assert _take_queued_item(pool) is other_item

    # Both recorded on the controller; raw snapshot retains them (no matching
    # running nodes -- wire live filter would omit them).
    assert len(controller._in_flight_snapshot()) == 2
    in_scope = [
        record
        for record in controller._in_flight_snapshot()
        if record.step_key.scope.game_id == item.scope.game_id
    ]
    assert len(in_scope) == 1
    assert in_scope[0].step_key == item.step_key


def test_release_orchestrator_unbinds_diagnostics_and_clears_snapshot_dag(sample_turn):
    """Singleton shutdown drops BoundOrchestrator, listeners, and snapshot DAG nodes."""
    from api.analytics.exports.catalog import AnalyticExportCatalog
    from api.analytics.exports.registry import merge_export_registry
    from api.analytics.scores.compute_orchestration import SCORES_MATERIALIZE

    scores_stub_export = AnalyticExportCatalog(
        analytic_id="scores",
        is_ensure_satisfied=lambda _ctx, _scope: True,
    )
    compute_registry = build_compute_registry((_scores_inline_materialize_registration(),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=merge_export_registry(scores_stub_export),
    )
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    assert len(controller._bound_orchestrators) == 1
    assert len(orchestrator._observers.dispatch_gates) == 1
    assert len(orchestrator._observers._step_complete_listeners) == 1

    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    scope = normalize_export_scope_to_compute_scope(
        ExportScope(
            game_id=ctx.game_id,
            perspective=ctx.perspective,
            turn=ctx.ambient_turn,
            player_id=sample_turn.scores[0].ownerid,
        ),
        analytic_id="scores",
        scope_key_spec=compute_registry["scores"].scope_key_spec,
    )
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope, step_kind=SCORES_MATERIALIZE))
    wire_before = snapshot_to_wire(controller.snapshot(shell))
    assert wire_before["dagNodes"]

    controller.unbind_orchestrator(orchestrator)
    reset_orchestrators_for_tests()

    assert controller._bound_orchestrators == []
    assert orchestrator._observers.dispatch_gates == []
    assert orchestrator._observers._step_complete_listeners == []
    wire_after = snapshot_to_wire(controller.snapshot(shell))
    assert wire_after["dagNodes"] == []
    # Safe when already shut down.
    reset_orchestrators_for_tests()


def test_shutdown_orchestrator_unbinds_diagnostics(sample_turn):
    """Runtime shutdown drops diagnostics binding and unregister callables."""
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = get_compute_orchestrator(worker_pool=pool)
    controller = get_compute_diagnostics_controller()
    assert len(controller._bound_orchestrators) == 1
    assert len(orchestrator._observers.dispatch_gates) == 1
    assert len(orchestrator._observers._step_complete_listeners) == 1

    reset_orchestrators_for_tests()

    assert controller._bound_orchestrators == []
    assert orchestrator._observers.dispatch_gates == []
    assert orchestrator._observers._step_complete_listeners == []
    # Safe when already shut down.
    reset_orchestrators_for_tests()


def test_stream_churn_does_not_grow_bound_orchestrators(sample_turn):
    """Repeated get/shutdown via runtime must not accumulate diagnostics bindings."""
    controller = get_compute_diagnostics_controller()
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    for _ in range(8):
        make_fixture_query_context(sample_turn)
        get_compute_orchestrator(worker_pool=pool)
        assert len(controller._bound_orchestrators) == 1
        reset_orchestrators_for_tests()
        assert controller._bound_orchestrators == []
    assert controller._bound_orchestrators == []


def test_unbind_is_noop_when_diagnostics_disabled(sample_turn):
    set_config(ApiConfig(storage_backend="ephemeral", compute_diagnostics=False))
    controller = get_compute_diagnostics_controller()
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = get_compute_orchestrator(worker_pool=pool)
    assert controller._bound_orchestrators == []
    reset_orchestrators_for_tests()
    assert controller._bound_orchestrators == []
    controller.unbind_orchestrator(orchestrator)


def test_completion_history_via_orchestrator_step_complete(sample_turn):
    """Orchestrator terminal steps appear on snapshot wire completionHistory."""
    from datetime import datetime

    from api.analytics.exports.catalog import AnalyticExportCatalog
    from api.analytics.exports.registry import merge_export_registry
    from api.analytics.scores.compute_orchestration import SCORES_MATERIALIZE

    scores_stub_export = AnalyticExportCatalog(
        analytic_id="scores",
        is_ensure_satisfied=lambda _ctx, _scope: True,
    )
    compute_registry = build_compute_registry((_scores_inline_materialize_registration(),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=merge_export_registry(scores_stub_export),
    )
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    controller.on_shell_context(shell)
    scope = normalize_export_scope_to_compute_scope(
        ExportScope(
            game_id=ctx.game_id,
            perspective=ctx.perspective,
            turn=ctx.ambient_turn,
            player_id=sample_turn.scores[0].ownerid,
        ),
        analytic_id="scores",
        scope_key_spec=compute_registry["scores"].scope_key_spec,
    )

    handle = orchestrator.submit(
        ComputeRequest(ctx=ctx, scope=scope, step_kind=SCORES_MATERIALIZE),
    )
    assert handle.state == "complete"

    wire = snapshot_to_wire(controller.snapshot(shell))
    history = wire["completionHistory"]
    assert len(history) >= 1
    entry = history[-1]
    assert set(entry) == {
        "scopeKey",
        "terminalState",
        "stepKind",
        "stepIndex",
        "priorityBand",
        "completedAt",
        "backend",
        "durationMs",
    }
    assert entry["scopeKey"] == format_compute_scope_key(scope)
    assert entry["terminalState"] == "success"
    assert entry["stepKind"] == SCORES_MATERIALIZE
    assert entry["stepIndex"] == 0
    assert entry["priorityBand"] == "background"
    assert entry["backend"] == "inline"
    assert entry["durationMs"] is not None
    assert entry["durationMs"] >= 0
    datetime.fromisoformat(entry["completedAt"])


def test_recent_failures_record_the_step_exception(sample_turn):
    """A failed step keeps its exception type, message, and traceback."""
    from dataclasses import replace

    from api.analytics.exports.catalog import AnalyticExportCatalog
    from api.analytics.exports.registry import merge_export_registry
    from api.analytics.scores.compute_orchestration import SCORES_MATERIALIZE

    def explode(_job: object) -> object:
        raise RuntimeError("scores materialize exploded")

    scores_stub_export = AnalyticExportCatalog(
        analytic_id="scores",
        is_ensure_satisfied=lambda _ctx, _scope: True,
    )
    registration = replace(
        _scores_inline_materialize_registration(),
        run_steps=(("materialize", explode),),
    )
    compute_registry = build_compute_registry((registration,))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=merge_export_registry(scores_stub_export),
    )
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    controller.on_shell_context(shell)
    scope = normalize_export_scope_to_compute_scope(
        ExportScope(
            game_id=ctx.game_id,
            perspective=ctx.perspective,
            turn=ctx.ambient_turn,
            player_id=sample_turn.scores[0].ownerid,
        ),
        analytic_id="scores",
        scope_key_spec=compute_registry["scores"].scope_key_spec,
    )

    handle = orchestrator.submit(
        ComputeRequest(ctx=ctx, scope=scope, step_kind=SCORES_MATERIALIZE),
    )
    assert handle.state == "failed"

    failures = snapshot_to_wire(controller.snapshot(shell))["recentFailures"]
    assert len(failures) == 1
    failure = failures[0]
    assert set(failure) == {
        "scopeKey",
        "stepKind",
        "stepIndex",
        "exceptionType",
        "message",
        "traceback",
        "failedAt",
    }
    assert failure["scopeKey"] == format_compute_scope_key(scope)
    assert failure["stepKind"] == "materialize"
    assert failure["stepIndex"] == 0
    assert failure["exceptionType"] == "RuntimeError"
    assert failure["message"] == "scores materialize exploded"
    assert "RuntimeError: scores materialize exploded" in failure["traceback"]
    assert "explode" in failure["traceback"]


def test_reset_for_tests_clears_failure_logs_with_completion_history() -> None:
    controller = get_compute_diagnostics_controller()
    shell = ShellContextKey(game_id=1, perspective=2, turn=3)
    controller._history_for_shell(shell).append(
        scope_key="scope",
        backend="inline",
        terminal_state="failed",
        step_kind="tier_solve",
        step_index=0,
        priority_band="background",
    )
    controller._failure_log_for_shell(shell).append(
        scope_key="scope",
        step_kind="tier_solve",
        step_index=0,
        error=RuntimeError("boom"),
    )
    assert controller._history_for_shell(shell).recent()
    assert controller._failure_log_for_shell(shell).recent()

    controller.reset_for_tests()

    assert controller._history_for_shell(shell).recent() == ()
    assert controller._failure_log_for_shell(shell).recent() == ()


def test_failure_log_keeps_the_most_recent_twenty() -> None:
    from api.compute.diagnostics.failures import ComputeFailureLog

    log = ComputeFailureLog()
    for index in range(25):
        log.append(
            scope_key=f"scope-{index}",
            step_kind="tier_solve",
            step_index=index,
            error=RuntimeError(f"fail-{index}"),
        )
    recent = log.recent()
    assert len(recent) == 20
    assert recent[0].message == "fail-5"
    assert recent[-1].message == "fail-24"
    assert recent[-1].exception_type == "RuntimeError"
    assert "fail-24" in recent[-1].traceback


def test_concurrency_timeline_records_inline_lifecycle_and_shares_finish_sink(sample_turn):
    """Inline ready/start/complete appear on the timeline; history duration matches."""
    from api.analytics.exports.catalog import AnalyticExportCatalog
    from api.analytics.exports.registry import merge_export_registry
    from api.analytics.scores.compute_orchestration import SCORES_MATERIALIZE

    scores_stub_export = AnalyticExportCatalog(
        analytic_id="scores",
        is_ensure_satisfied=lambda _ctx, _scope: True,
    )
    compute_registry = build_compute_registry((_scores_inline_materialize_registration(),))
    ctx = make_fixture_query_context(
        sample_turn,
        registry=merge_export_registry(scores_stub_export),
    )
    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=ctx.ambient_turn,
    )
    controller.on_shell_context(shell)
    scope = normalize_export_scope_to_compute_scope(
        ExportScope(
            game_id=ctx.game_id,
            perspective=ctx.perspective,
            turn=ctx.ambient_turn,
            player_id=sample_turn.scores[0].ownerid,
        ),
        analytic_id="scores",
        scope_key_spec=compute_registry["scores"].scope_key_spec,
    )

    handle = orchestrator.submit(
        ComputeRequest(ctx=ctx, scope=scope, step_kind=SCORES_MATERIALIZE),
    )
    assert handle.state == "complete"

    events = controller.timeline_recent(shell)
    kinds = [event.kind for event in events]
    assert "ready" in kinds
    assert "inline_start" in kinds
    assert "inline_complete" in kinds
    complete = next(event for event in events if event.kind == "inline_complete")
    assert complete.scope_key == format_compute_scope_key(scope)
    assert complete.backend == "inline"
    assert complete.duration_ms is not None
    assert complete.gauges.configured_workers == 0
    history = snapshot_to_wire(controller.snapshot(shell))["completionHistory"]
    assert history[-1]["durationMs"] == complete.duration_ms


def test_same_shell_freeze_status_preserves_allowlist_across_refetch():
    """SPA refresh rehydrates allowlist; same-shell notify must not clear it."""
    controller = get_compute_diagnostics_controller()
    shell = ShellContextKey(game_id=628580, perspective=1, turn=8)
    controller.set_freeze_armed(shell, freeze_armed=True)
    controller.set_allowlist(shell, frozenset({3, 11}))

    armed, allowlisted = controller.freeze_status(shell)
    assert armed is True
    assert allowlisted == frozenset({3, 11})
    # Second fetch (browser refresh) for the same shell keeps the focus set.
    armed_again, allowlisted_again = controller.freeze_status(shell)
    assert armed_again is True
    assert allowlisted_again == frozenset({3, 11})


def test_sticky_freeze_disarms_on_game_change():
    controller = get_compute_diagnostics_controller()
    shell_a = ShellContextKey(game_id=1, perspective=1, turn=8)
    shell_b = ShellContextKey(game_id=2, perspective=1, turn=8)
    controller.set_freeze_armed(shell_a, freeze_armed=True)
    controller.on_shell_context(shell_b)
    assert controller._freeze_state.freeze_armed_for_game(1) is False


def test_start_frozen_arms_on_first_shell_with_empty_allowlist():
    set_config(
        ApiConfig(
            storage_backend="ephemeral",
            compute_diagnostics=True,
            compute_diagnostics_start_frozen=True,
        )
    )
    controller = get_compute_diagnostics_controller()
    shell = ShellContextKey(game_id=628580, perspective=1, turn=8)
    assert controller._freeze_state.freeze_armed_for_game(shell.game_id) is False

    freeze_armed, allowlisted = controller.freeze_status(shell)
    assert freeze_armed is True
    assert allowlisted == frozenset()
    assert controller.snapshot(shell).freeze_armed is True
    assert controller.snapshot(shell).allowlisted_player_ids == ()


def test_start_frozen_ignored_when_diagnostics_disabled():
    set_config(
        ApiConfig(
            storage_backend="ephemeral",
            compute_diagnostics=False,
            compute_diagnostics_start_frozen=True,
        )
    )
    controller = get_compute_diagnostics_controller()
    shell = ShellContextKey(game_id=628580, perspective=1, turn=8)
    controller.on_shell_context(shell)
    assert controller._freeze_state.freeze_armed_for_game(shell.game_id) is False


def test_start_frozen_does_not_rearm_after_operator_disarm():
    set_config(
        ApiConfig(
            storage_backend="ephemeral",
            compute_diagnostics=True,
            compute_diagnostics_start_frozen=True,
        )
    )
    controller = get_compute_diagnostics_controller()
    shell = ShellContextKey(game_id=628580, perspective=1, turn=8)
    assert controller.freeze_status(shell)[0] is True

    controller.set_freeze_armed(shell, freeze_armed=False)
    assert controller.freeze_status(shell)[0] is False

    # Same-game shell notify must not re-arm after operator disarm.
    shell_turn_9 = ShellContextKey(game_id=628580, perspective=1, turn=9)
    assert controller.freeze_status(shell_turn_9)[0] is False


def test_start_frozen_arms_new_game_after_game_change():
    set_config(
        ApiConfig(
            storage_backend="ephemeral",
            compute_diagnostics=True,
            compute_diagnostics_start_frozen=True,
        )
    )
    controller = get_compute_diagnostics_controller()
    shell_a = ShellContextKey(game_id=1, perspective=1, turn=8)
    shell_b = ShellContextKey(game_id=2, perspective=1, turn=8)
    assert controller.freeze_status(shell_a)[0] is True
    assert controller.freeze_status(shell_b)[0] is True
    assert controller._freeze_state.freeze_armed_for_game(1) is False


def test_start_frozen_arms_on_orchestrator_bind(sample_turn):
    set_config(
        ApiConfig(
            storage_backend="ephemeral",
            compute_diagnostics=True,
            compute_diagnostics_start_frozen=True,
        )
    )
    controller, orchestrator, shell, scope, pool_submissions, ctx = _bound_pool_orchestrator(
        sample_turn
    )
    assert controller._freeze_state.freeze_armed_for_game(shell.game_id) is True
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    assert pool_submissions == []
    assert orchestrator.nodes[scope].state == "ready"


def test_a_shell_notify_disarms_freeze_on_game_change_without_diagnostics_endpoint():
    """A table-stream open's notify disarms the previous game even if the Compute tab is closed."""
    controller = get_compute_diagnostics_controller()
    shell_a = ShellContextKey(game_id=1, perspective=1, turn=8)
    shell_b = ShellContextKey(game_id=2, perspective=1, turn=8)
    controller.set_freeze_armed(shell_a, freeze_armed=True)
    assert controller._freeze_state.freeze_armed_for_game(1) is True

    controller.on_shell_context(shell_b)
    assert controller._freeze_state.freeze_armed_for_game(1) is False
    assert controller._freeze_state.freeze_armed_for_game(2) is False


def test_a_shell_notify_game_change_redispatches_ready_node(sample_turn):
    controller, orchestrator, shell, scope, pool_submissions, ctx = _bound_pool_orchestrator(
        sample_turn
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    assert pool_submissions == []
    assert orchestrator.nodes[scope].state == "ready"

    other_shell = ShellContextKey(
        game_id=shell.game_id + 1,
        perspective=shell.perspective,
        turn=shell.turn,
    )
    controller.on_shell_context(other_shell)
    assert controller._freeze_state.freeze_armed_for_game(shell.game_id) is False
    assert pool_submissions == [scope]
    assert orchestrator.nodes[scope].state == "running"


def test_sticky_freeze_stays_armed_across_turn_change_and_resets_allowlist():
    """Freeze is sticky per game; allowlist resets empty on shell context change."""
    controller = get_compute_diagnostics_controller()
    shell_turn_8 = ShellContextKey(game_id=1, perspective=1, turn=8)
    shell_turn_9 = ShellContextKey(game_id=1, perspective=1, turn=9)

    controller.set_freeze_armed(shell_turn_8, freeze_armed=True)
    controller.set_allowlist(shell_turn_8, frozenset({3, 7}))
    snap_8 = controller.snapshot(shell_turn_8)
    assert snap_8.freeze_armed is True
    assert snap_8.allowlisted_player_ids == (3, 7)

    snap_9 = controller.snapshot(shell_turn_9)
    assert snap_9.freeze_armed is True
    assert snap_9.allowlisted_player_ids == ()
    assert controller.freeze_status(shell_turn_9) == (True, frozenset())


def test_sticky_freeze_stays_armed_across_perspective_change_and_resets_allowlist():
    """Same-game perspective change keeps freeze armed and clears the allowlist."""
    controller = get_compute_diagnostics_controller()
    shell_p1 = ShellContextKey(game_id=1, perspective=1, turn=8)
    shell_p2 = ShellContextKey(game_id=1, perspective=2, turn=8)

    controller.set_freeze_armed(shell_p1, freeze_armed=True)
    controller.set_allowlist(shell_p1, frozenset({11}))
    assert controller.snapshot(shell_p1).allowlisted_player_ids == (11,)

    snap_p2 = controller.snapshot(shell_p2)
    assert snap_p2.freeze_armed is True
    assert snap_p2.allowlisted_player_ids == ()
    assert controller.freeze_status(shell_p2) == (True, frozenset())


def test_freeze_allows_work_outside_diagnostic_scope(sample_turn):
    """Armed freeze must not hold same-game work outside diagnostic scope.

    Sticky freeze across perspective change must leave the other perspective
    free-running; only compute diagnostic scope is gated.
    """
    controller, orchestrator, shell, scope, _pool_submissions, _ctx = _bound_pool_orchestrator(
        sample_turn
    )
    controller.set_freeze_armed(shell, freeze_armed=True)

    in_scope_node = ComputeNodeRun(
        scope=scope, dependency_scopes=(), state="ready", submission_open=SubmissionOpen()
    )
    assert controller._dispatch_gate(in_scope_node) is False

    other_perspective_scope = ComputeScope(
        analytic_id=scope.analytic_id,
        game_id=scope.game_id,
        perspective=shell.perspective + 1,
        turn=scope.turn,
        player_id=scope.player_id,
    )
    non_ancestor_turn_scope = ComputeScope(
        analytic_id=scope.analytic_id,
        game_id=scope.game_id,
        perspective=shell.perspective,
        turn=shell.turn + 50,
        player_id=scope.player_id,
    )
    for out_of_scope in (other_perspective_scope, non_ancestor_turn_scope):
        out_node = ComputeNodeRun(
            scope=out_of_scope,
            dependency_scopes=(),
            state="ready",
            submission_open=SubmissionOpen(),
        )
        assert controller._dispatch_gate(out_node) is True

    registration_id = orchestrator.pool_registration_id or "test-orchestrator"
    in_item = PoolWorkItem(
        orchestrator_id=registration_id,
        scope=scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )
    assert controller._pool_item_is_runnable(in_item) is False
    for out_of_scope in (other_perspective_scope, non_ancestor_turn_scope):
        out_item = PoolWorkItem(
            orchestrator_id=registration_id,
            scope=out_of_scope,
            execution_generation=0,
            step_kind="materialize",
            backend="thread",
            step_index=0,
            work=QUEUED_ONLY_STEP_WORK,
        )
        assert controller._pool_item_is_runnable(out_item) is True


def test_sticky_freeze_game_change_redispatches_ready_node(sample_turn):
    controller, orchestrator, shell, scope, pool_submissions, ctx = _bound_pool_orchestrator(
        sample_turn
    )

    controller.set_freeze_armed(shell, freeze_armed=True)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    assert pool_submissions == []
    assert orchestrator.nodes[scope].state == "ready"

    other_shell = ShellContextKey(
        game_id=shell.game_id + 1,
        perspective=shell.perspective,
        turn=shell.turn,
    )
    controller.on_shell_context(other_shell)
    assert controller._freeze_state.freeze_armed_for_game(shell.game_id) is False
    assert pool_submissions == [scope]
    assert orchestrator.nodes[scope].state == "running"


def test_operator_shell_allowlist_and_history_cover_ancestor_turn_scopes(sample_turn):
    """Focus allowlist/history use the operator shell, not bound ambient_turn.

    Diagnosing turn N with an orchestrator bound at N-1 (fleet dependency) must
    apply the turn-N focus allowlist and record completions under the turn-N history.
    """
    from tests.fixtures.export_framework.harness import clone_turn_at

    operator_turn = sample_turn.settings.turn
    ancestor_turn = operator_turn - 1
    assert ancestor_turn >= 1

    # Production analytic id so completion history resolves COMPUTE_REGISTRY.
    fleet_registration = _thread_pool_registration("fleet")
    compute_registry = build_compute_registry((fleet_registration,))
    scope_key_spec = compute_registry["fleet"].scope_key_spec
    ancestor_turn_info = clone_turn_at(sample_turn, ancestor_turn)
    ancestor_ctx = make_fixture_query_context(
        ancestor_turn_info,
        stored_turns={
            operator_turn: sample_turn,
            ancestor_turn: ancestor_turn_info,
        },
    )
    assert ancestor_ctx.ambient_turn == ancestor_turn

    pool = reset_compute_worker_pool_for_tests(worker_count=0)
    orchestrator = ComputeOrchestrator(
        compute_registry=compute_registry,
        worker_pool=pool,
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ancestor_ctx)

    operator_shell = ShellContextKey(
        game_id=ancestor_ctx.game_id,
        perspective=ancestor_ctx.perspective,
        turn=operator_turn,
    )
    player_id = sample_turn.scores[0].ownerid
    other_player_id = sample_turn.scores[1].ownerid
    ancestor_scope = normalize_export_scope_to_compute_scope(
        ExportScope(
            game_id=ancestor_ctx.game_id,
            perspective=ancestor_ctx.perspective,
            turn=ancestor_turn,
            player_id=player_id,
        ),
        analytic_id="fleet",
        scope_key_spec=scope_key_spec,
    )
    other_ancestor_scope = normalize_export_scope_to_compute_scope(
        ExportScope(
            game_id=ancestor_ctx.game_id,
            perspective=ancestor_ctx.perspective,
            turn=ancestor_turn,
            player_id=other_player_id,
        ),
        analytic_id="fleet",
        scope_key_spec=scope_key_spec,
    )

    controller.set_freeze_armed(operator_shell, freeze_armed=True)
    controller.set_allowlist(operator_shell, frozenset({player_id}))

    allowlisted_node = ComputeNodeRun(
        scope=ancestor_scope,
        dependency_scopes=(),
        state="ready",
        submission_open=SubmissionOpen(),
    )
    frozen_node = ComputeNodeRun(
        scope=other_ancestor_scope,
        dependency_scopes=(),
        state="ready",
        submission_open=SubmissionOpen(),
    )
    # Focus allowlist at turn N covers ancestor-turn N-1 scopes but does not free-run.
    assert controller._dispatch_gate(allowlisted_node) is False
    assert controller._dispatch_gate(frozen_node) is False

    registration_id = orchestrator.pool_registration_id
    assert registration_id is not None
    non_focus_held = PoolWorkItem(
        orchestrator_id=registration_id,
        scope=other_ancestor_scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )
    focus_held = PoolWorkItem(
        orchestrator_id=registration_id,
        scope=ancestor_scope,
        execution_generation=0,
        step_kind="materialize",
        backend="thread",
        step_index=0,
        work=QUEUED_ONLY_STEP_WORK,
    )
    enqueue_held_item(pool, non_focus_held)
    enqueue_held_item(pool, focus_held)
    assert controller._pool_item_is_runnable(non_focus_held) is False
    assert controller._pool_item_is_runnable(focus_held) is False
    assert controller.single_step(operator_shell) is True
    assert controller._pool_item_is_runnable(non_focus_held) is False
    assert controller._pool_item_is_runnable(focus_held) is True
    assert controller._single_step.grants_remaining == 1
    assert _take_queued_item(pool) is focus_held
    assert controller._single_step.grants_remaining == 0
    assert _queued_items(pool) == (non_focus_held,)

    completed_node = ComputeNodeRun(
        scope=ancestor_scope,
        dependency_scopes=(),
        state="succeeded",
        profile_step_index=0,
        step_index=0,
        submission_open=SubmissionOpen(),
    )
    from api.analytics.fleet.compute_orchestration import FLEET_OBSERVATION_LEG

    controller._on_step_complete(
        ancestor_scope,
        completed_node,
        ComputeStepSpec(step_kind=FLEET_OBSERVATION_LEG, backend="thread"),
        completed_node.step_index,
        "success",
    )
    operator_history = controller._history_for_shell(operator_shell).recent()
    assert len(operator_history) == 1
    wrong_shell = ShellContextKey(
        game_id=operator_shell.game_id,
        perspective=operator_shell.perspective,
        turn=ancestor_turn,
    )
    assert controller._history_for_shell(wrong_shell).recent() == ()
