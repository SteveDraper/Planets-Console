"""Tests for compute worker pool dispatch and orchestrator integration.

Pick-order and published-band tests live in ``test_compute_pool_published_bands``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest
from api.analytics.catalog import TurnAnalyticCatalogEntry
from api.analytics.export_types import ExportScope
from api.analytics.exports.registry import merge_export_registry
from api.analytics.registration import TurnAnalyticRegistration
from api.compute import (
    AnalyticComputeProfile,
    ComputeOrchestrator,
    ComputeRequest,
    ComputeScope,
    ComputeStepSpec,
    ComputeWorkerPool,
    PoolStepWork,
    PoolWorkItem,
    ScopeKeySpec,
    build_compute_registry,
    normalize_export_scope_to_compute_scope,
)
from api.compute.pools import (
    PoolWorkerHealth,
    get_compute_worker_pool,
    reset_compute_worker_pool_for_tests,
)
from api.compute.submission_open import SubmissionOpen
from api.compute.wire import RunStepFn, StepResult

from tests.compute_orchestrator_fixtures import (
    StubPersistencePolicy,
)
from tests.compute_pool_test_helpers import (
    QUEUED_ONLY_STEP_WORK,
    ok_thread_step_work,
)
from tests.fixtures.export_framework.fixture_catalog import make_fixture_catalog
from tests.fixtures.export_framework.harness import make_fixture_query_context

_ROW_SCOPE_KEY = ScopeKeySpec(axes=("perspective", "turn", "player_id"))
_BLOCKED_STEP_WAIT_SECONDS = 5.0
_ANALYTIC_ID = "pool-fairness"
_FLEET_ANALYTIC_ID = "pool-fleet"

_POOL_EXPORT_REGISTRY = merge_export_registry(
    make_fixture_catalog(_ANALYTIC_ID),
    make_fixture_catalog(_FLEET_ANALYTIC_ID),
)


@pytest.fixture(autouse=True)
def _isolate_compute_pool_singleton():
    """Prevent process-wide pool singleton pollution from other test modules."""
    from api.compute.pools import shutdown_compute_worker_pool_for_tests
    from api.compute.runtime import reset_orchestrators_for_tests

    shutdown_compute_worker_pool_for_tests()
    reset_orchestrators_for_tests()
    yield
    shutdown_compute_worker_pool_for_tests()
    reset_orchestrators_for_tests()


def _catalog_entry(analytic_id: str = _ANALYTIC_ID) -> TurnAnalyticCatalogEntry:
    return TurnAnalyticCatalogEntry(
        id=analytic_id,
        name=analytic_id,
        supports_table=True,
        supports_map=False,
        type="selectable",
    )


def _scope_for_player(sample_turn, player_id: int) -> ComputeScope:
    export_scope = ExportScope(
        game_id=sample_turn.game.id,
        perspective=1,
        turn=sample_turn.settings.turn,
        player_id=player_id,
    )
    return normalize_export_scope_to_compute_scope(
        export_scope,
        analytic_id=_ANALYTIC_ID,
        scope_key_spec=_ROW_SCOPE_KEY,
    )


def _work_item(
    *,
    scope: ComputeScope,
    step_index: int = 0,
    orchestrator_id: int = 0,
    step_kind: str | None = None,
    work: PoolStepWork = QUEUED_ONLY_STEP_WORK,
) -> PoolWorkItem:
    return PoolWorkItem(
        orchestrator_id=orchestrator_id,
        scope=scope,
        execution_generation=0,
        step_kind=step_kind or ("tier1" if step_index == 0 else "tier2"),
        backend="thread",
        step_index=step_index,
        work=work,
    )


def _multi_step_thread_registration(
    execution_order: list[tuple[int, int]],
    gate: threading.Event,
) -> TurnAnalyticRegistration:
    def run_tier1(job):
        player_id = job["player_id"]
        execution_order.append((player_id, 0))
        gate.wait(timeout=1.0)
        return StepResult(outcome="continue")

    def run_tier2(job):
        player_id = job["player_id"]
        execution_order.append((player_id, 1))
        gate.wait(timeout=1.0)
        return StepResult(
            outcome="persist",
            payload={"result": "tier2", "player_id": player_id},
        )

    return TurnAnalyticRegistration(
        catalog_entry=_catalog_entry(),
        compute=lambda _ctx: {"analyticId": _ANALYTIC_ID},
        export_catalog=make_fixture_catalog(_ANALYTIC_ID),
        scope_key_spec=_ROW_SCOPE_KEY,
        compute_profile=AnalyticComputeProfile(
            steps=(
                ComputeStepSpec(step_kind="tier1", backend="thread"),
                ComputeStepSpec(step_kind="tier2", backend="thread"),
            ),
        ),
        persistence_policy=StubPersistencePolicy(),
        build_step_job_wires=(
            (
                "tier1",
                lambda scope, **_kwargs: {
                    "player_id": scope.player_id,
                    "scope": scope.analytic_id,
                },
            ),
            (
                "tier2",
                lambda scope, **_kwargs: {
                    "player_id": scope.player_id,
                    "scope": scope.analytic_id,
                },
            ),
        ),
        run_steps=(
            ("tier1", run_tier1),
            ("tier2", run_tier2),
        ),
    )


def test_pool_tier_one_jobs_run_before_continuations_from_other_scopes(sample_turn):
    """Integration: worker pool applies tier-1-before-continuation fairness."""
    execution_order: list[tuple[int, int]] = []
    gate = threading.Event()
    gate.set()
    compute_registry = build_compute_registry(
        (_multi_step_thread_registration(execution_order, gate),)
    )
    ctx = make_fixture_query_context(sample_turn, registry=_POOL_EXPORT_REGISTRY)
    pool = ComputeWorkerPool(worker_count=1)
    orchestrator = ComputeOrchestrator(compute_registry=compute_registry, worker_pool=pool)

    player_ids = [row.ownerid for row in sample_turn.scores[:2]]
    scope_a = _scope_for_player(sample_turn, player_ids[0])
    scope_b = _scope_for_player(sample_turn, player_ids[1])

    orchestrator.submit(
        ComputeRequest(ctx=ctx, scope=scope_a, priority_band="interactive_ensure"),
    )
    gate.clear()
    time.sleep(0.05)
    orchestrator.submit(
        ComputeRequest(ctx=ctx, scope=scope_b, priority_band="interactive_ensure"),
    )
    gate.set()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if len(execution_order) >= 3:
            break
        time.sleep(0.01)

    pool.shutdown()
    assert execution_order[:3] == [
        (player_ids[0], 0),
        (player_ids[1], 0),
        (player_ids[0], 1),
    ]


def test_pool_continuation_jobs_round_robin_across_scopes(sample_turn):
    execution_order: list[tuple[int, int]] = []
    gate = threading.Event()
    gate.set()
    compute_registry = build_compute_registry(
        (_multi_step_thread_registration(execution_order, gate),)
    )
    ctx = make_fixture_query_context(sample_turn, registry=_POOL_EXPORT_REGISTRY)
    pool = ComputeWorkerPool(worker_count=1)
    orchestrator = ComputeOrchestrator(compute_registry=compute_registry, worker_pool=pool)

    player_ids = [row.ownerid for row in sample_turn.scores[:2]]
    scope_a = _scope_for_player(sample_turn, player_ids[0])
    scope_b = _scope_for_player(sample_turn, player_ids[1])

    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope_a, priority_band="interactive_ensure"))
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope_b, priority_band="interactive_ensure"))
    gate.set()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if len(execution_order) >= 4:
            break
        time.sleep(0.01)

    pool.shutdown()
    assert execution_order[:4] == [
        (player_ids[0], 0),
        (player_ids[1], 0),
        (player_ids[0], 1),
        (player_ids[1], 1),
    ]


def test_configured_worker_count_reads_environment(monkeypatch: pytest.MonkeyPatch):
    from api.compute.pools import configured_worker_count

    monkeypatch.setenv("COMPUTE_ORCHESTRATOR_WORKERS", "7")
    assert configured_worker_count() == 7


def test_configured_worker_count_default_is_eight(monkeypatch: pytest.MonkeyPatch):
    from api.compute.pools import configured_worker_count

    monkeypatch.delenv("COMPUTE_ORCHESTRATOR_WORKERS", raising=False)
    assert configured_worker_count() == 8


def _echo_player_id(job: dict[str, int]) -> dict[str, int]:
    return {"result": job["player_id"]}


def _single_step_thread_registration(
    run_materialize: RunStepFn = _echo_player_id,
) -> TurnAnalyticRegistration:
    return TurnAnalyticRegistration(
        catalog_entry=_catalog_entry(),
        compute=lambda _ctx: {"analyticId": _ANALYTIC_ID},
        export_catalog=make_fixture_catalog(_ANALYTIC_ID),
        scope_key_spec=_ROW_SCOPE_KEY,
        compute_profile=AnalyticComputeProfile(
            steps=(ComputeStepSpec(step_kind="materialize", backend="thread"),),
        ),
        persistence_policy=StubPersistencePolicy(),
        build_step_job_wires=(
            ("materialize", lambda scope, **_kwargs: {"player_id": scope.player_id}),
        ),
        run_steps=(("materialize", run_materialize),),
    )


def _block_worker_in_step(
    sample_turn,
    pool: ComputeWorkerPool,
    *,
    after_release: Callable[[], None] = lambda: None,
) -> threading.Event:
    """Occupy a worker of ``pool`` with a step that ends once the returned event is set."""
    has_started = threading.Event()
    release = threading.Event()

    def run_until_released(job):
        has_started.set()
        assert release.wait(timeout=_BLOCKED_STEP_WAIT_SECONDS)
        after_release()
        return _echo_player_id(job)

    orchestrator = ComputeOrchestrator(
        compute_registry=build_compute_registry(
            (_single_step_thread_registration(run_until_released),)
        ),
        worker_pool=pool,
    )
    ctx = make_fixture_query_context(sample_turn, registry=_POOL_EXPORT_REGISTRY)
    scope = _scope_for_player(sample_turn, next(row.ownerid for row in sample_turn.scores))
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    assert has_started.wait(timeout=_BLOCKED_STEP_WAIT_SECONDS)
    return release


def _release_step_when_joined(
    monkeypatch: pytest.MonkeyPatch, pool: ComputeWorkerPool, release: threading.Event
) -> list[bool]:
    """Set ``release`` only once shutdown joins ``pool``'s one worker.

    Returns a list that gains, per join, whether the worker ended during it. A
    worker that needs a lock the joining thread holds cannot.
    """
    (worker,) = pool._workers  # noqa: SLF001
    join_worker = worker.join
    ended_during_join: list[bool] = []

    def release_then_join(timeout: float | None = None) -> None:
        del timeout
        release.set()
        join_worker(timeout=_BLOCKED_STEP_WAIT_SECONDS)
        ended_during_join.append(not worker.is_alive())

    monkeypatch.setattr(worker, "join", release_then_join)
    return ended_during_join


def test_shutdown_does_not_hold_the_pool_condition_while_joining_workers(sample_turn, monkeypatch):
    """A finishing step takes the pool condition, so shutdown must join without holding it."""
    pool = ComputeWorkerPool(worker_count=1)
    release = _block_worker_in_step(sample_turn, pool)
    ended_during_join = _release_step_when_joined(monkeypatch, pool, release)

    pool.shutdown()

    assert ended_during_join == [True]


def test_singleton_reset_does_not_hold_the_singleton_lock_while_joining_workers(
    sample_turn, monkeypatch
):
    """A finishing step may ask for the process pool, so reset must join without the lock."""
    pool = reset_compute_worker_pool_for_tests(worker_count=1)
    pools_seen_by_step: list[ComputeWorkerPool] = []
    release = _block_worker_in_step(
        sample_turn,
        pool,
        after_release=lambda: pools_seen_by_step.append(get_compute_worker_pool()),
    )
    ended_during_join = _release_step_when_joined(monkeypatch, pool, release)

    reset_compute_worker_pool_for_tests(worker_count=0)

    assert ended_during_join == [True]
    (pool_during_reset,) = pools_seen_by_step
    assert pool_during_reset is not pool
    pool_during_reset.shutdown()


def test_two_orchestrators_shared_pool_interleaved_submits(sample_turn):
    """One orchestrator on a shared pool completes interleaved cross-scope submits."""
    gate = threading.Event()

    def run_when_gate_opens(job):
        gate.wait(timeout=1.0)
        return _echo_player_id(job)

    compute_registry = build_compute_registry(
        (_single_step_thread_registration(run_when_gate_opens),)
    )
    ctx = make_fixture_query_context(sample_turn, registry=_POOL_EXPORT_REGISTRY)
    pool = ComputeWorkerPool(worker_count=1)
    orchestrator = ComputeOrchestrator(compute_registry=compute_registry, worker_pool=pool)

    player_ids = [row.ownerid for row in sample_turn.scores[:2]]
    scope_a = _scope_for_player(sample_turn, player_ids[0])
    scope_b = _scope_for_player(sample_turn, player_ids[1])

    gate.set()
    handle_a = orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope_a))
    gate.clear()
    time.sleep(0.05)
    handle_b = orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope_b))
    gate.set()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if handle_a.state == "complete" and handle_b.state == "complete":
            break
        time.sleep(0.01)

    pool.shutdown()
    assert handle_a.state == "complete", handle_a.error
    assert handle_b.state == "complete", handle_b.error
    assert orchestrator.nodes[scope_a].result_wire == {"result": player_ids[0]}
    assert orchestrator.nodes[scope_b].result_wire == {"result": player_ids[1]}


def test_concurrent_submit_with_multiple_pool_workers(sample_turn):
    """Submit from several threads while pool workers complete steps concurrently."""
    compute_registry = build_compute_registry((_single_step_thread_registration(),))
    ctx = make_fixture_query_context(sample_turn, registry=_POOL_EXPORT_REGISTRY)
    pool = ComputeWorkerPool(worker_count=2)
    orchestrator = ComputeOrchestrator(compute_registry=compute_registry, worker_pool=pool)

    player_ids = [row.ownerid for row in sample_turn.scores[:4]]
    scopes = [_scope_for_player(sample_turn, player_id) for player_id in player_ids]
    errors: list[BaseException] = []
    lock = threading.Lock()

    def submit_scope(scope: ComputeScope) -> None:
        try:
            handle = orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if handle.state in {"complete", "failed"}:
                    break
                time.sleep(0.01)
            if handle.state != "complete":
                with lock:
                    if handle.error is not None:
                        errors.append(handle.error)
                    else:
                        errors.append(RuntimeError(f"scope {scope.player_id} did not complete"))
        except BaseException as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=submit_scope, args=(scope,)) for scope in scopes]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5.0)

    pool.shutdown()
    assert errors == []
    for scope in scopes:
        assert orchestrator.nodes[scope].state == "complete"
        assert orchestrator.nodes[scope].result_wire == {"result": scope.player_id}


def _fleet_profile_registration(run_observation_leg: RunStepFn) -> TurnAnalyticRegistration:
    """Fleet's own compute profile over fixture job wires, with the given observation step."""
    from api.analytics.fleet.compute_orchestration import (
        FLEET_COMPUTE_PROFILE,
        FLEET_FINALIZATION_LEG,
        FLEET_OBSERVATION_LEG,
    )
    from api.analytics.fleet.compute_plane.finalization_leg import run_fleet_finalization_leg

    def build_job_wire(scope, *, dependency_outputs, ctx, **_kwargs):
        del dependency_outputs, _kwargs
        if ctx.load_turn(scope.turn) is None:
            raise RuntimeError(f"turn {scope.turn} required for fleet leg test job wire")
        return {
            "gameId": scope.game_id,
            "perspective": scope.perspective,
            "playerId": scope.player_id,
            "materializeTurn": scope.turn,
        }

    def build_finalization_wire(
        scope,
        *,
        dependency_outputs,
        node_result_wire,
        **_kwargs,
    ):
        del scope, dependency_outputs, _kwargs
        if not isinstance(node_result_wire, dict):
            raise RuntimeError("fleet finalization test wire requires observation result")
        return dict(node_result_wire)

    return TurnAnalyticRegistration(
        catalog_entry=_catalog_entry(_FLEET_ANALYTIC_ID),
        compute=lambda _ctx: {"analyticId": _FLEET_ANALYTIC_ID},
        export_catalog=make_fixture_catalog(_FLEET_ANALYTIC_ID),
        scope_key_spec=_ROW_SCOPE_KEY,
        compute_profile=FLEET_COMPUTE_PROFILE,
        persistence_policy=StubPersistencePolicy(),
        build_step_job_wires=(
            (FLEET_OBSERVATION_LEG, build_job_wire),
            (FLEET_FINALIZATION_LEG, build_finalization_wire),
        ),
        run_steps=(
            (FLEET_OBSERVATION_LEG, run_observation_leg),
            (FLEET_FINALIZATION_LEG, run_fleet_finalization_leg),
        ),
    )


def test_fleet_observation_leg_runs_on_the_pool_worker_thread(sample_turn):
    from api.analytics.fleet.compute_plane.observation_leg import run_fleet_observation_leg

    observation_threads: list[threading.Thread] = []

    def run_observation_leg(job_wire):
        observation_threads.append(threading.current_thread())
        return run_fleet_observation_leg(job_wire)

    compute_registry = build_compute_registry((_fleet_profile_registration(run_observation_leg),))
    ctx = make_fixture_query_context(sample_turn, registry=_POOL_EXPORT_REGISTRY)
    pool = ComputeWorkerPool(worker_count=1)
    orchestrator = ComputeOrchestrator(compute_registry=compute_registry, worker_pool=pool)
    scope = _scope_for_player(sample_turn, next(row.ownerid for row in sample_turn.scores))
    scope = ComputeScope(
        analytic_id=_FLEET_ANALYTIC_ID,
        game_id=scope.game_id,
        perspective=scope.perspective,
        turn=scope.turn,
        player_id=scope.player_id,
    )

    handle = orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    try:
        handle.wait(timeout=3.0)
    finally:
        pool.shutdown()

    assert isinstance(handle.result_wire, dict)
    assert "persistedLedgerWire" not in handle.result_wire
    assert handle.result_wire["fleetPersistLeg"] == "finalization"
    assert handle.result_wire["materializeTurn"] == scope.turn
    assert observation_threads == pool._workers  # noqa: SLF001


def test_on_item_enqueued_runs_outside_pool_lock(sample_turn):
    """Enqueue hooks must not nest under the pool condition (ABBA with dequeue).

    Workers hold the pool condition then take the diagnostics controller lock in
    predicate / on_dequeued. If on_enqueued runs under the pool lock and also takes
    the controller lock, those paths deadlock.
    """
    from api.compute.orchestrator import ComputeNodeRun

    pool = ComputeWorkerPool(worker_count=0)
    seen: dict[str, bool] = {}

    def on_enqueued(_item, depth: int) -> None:
        # Must be able to take the pool lock from the hook (hook is outside it).
        acquired = pool._lock.acquire(blocking=False)
        seen["acquired_pool_from_hook"] = acquired
        seen["depth"] = depth
        if acquired:
            pool._lock.release()

    try:
        pool.set_on_item_enqueued(on_enqueued)
        scope = _scope_for_player(sample_turn, next(row.ownerid for row in sample_turn.scores))
        node = ComputeNodeRun(
            scope=scope, dependency_scopes=(), step_index=0, submission_open=SubmissionOpen()
        )
        step = ComputeStepSpec(step_kind="materialize", backend="thread")
        pool.submit(0, node, step, work=QUEUED_ONLY_STEP_WORK)

        assert seen.get("acquired_pool_from_hook") is True
        assert seen.get("depth") == 1
        assert len(pool.snapshot_work_queue()) == 1
    finally:
        pool.shutdown()


def test_worker_health_reports_alive_workers() -> None:
    pool = ComputeWorkerPool(worker_count=2)
    try:
        health = pool.worker_health()
        assert health == PoolWorkerHealth(
            alive_workers=2,
            worker_exception_count=0,
            last_dequeue_monotonic=None,
        )
    finally:
        pool.shutdown()


def test_worker_survives_on_dequeued_exception(sample_turn) -> None:
    """A raised on_dequeued hook must not kill the worker thread permanently."""
    pool = ComputeWorkerPool(worker_count=1)
    dequeues = {"n": 0}
    second_finished = threading.Event()

    def on_dequeued(_item, _depth: int) -> None:
        dequeues["n"] += 1
        if dequeues["n"] == 1:
            raise RuntimeError("on_dequeued boom")

    def on_finished(item: PoolWorkItem) -> None:
        if item.step_index == 1:
            second_finished.set()

    class OkOrch:
        def published_execution(self, scope):
            return None

        def begin_pool_step(self, *args, **kwargs):
            return True

        def complete_pool_step(self, *args, **kwargs):
            return None

    try:
        pool.set_on_item_dequeued(on_dequeued)
        pool.set_on_item_finished(on_finished)
        orch_id = pool.register(OkOrch())  # type: ignore[arg-type]
        scope = _scope_for_player(sample_turn, next(row.ownerid for row in sample_turn.scores))
        work = ok_thread_step_work(make_fixture_query_context(sample_turn))
        for step_index in (0, 1):
            pool.enqueue_for_tests(
                _work_item(scope=scope, orchestrator_id=orch_id, step_index=step_index, work=work)
            )

        assert second_finished.wait(timeout=3.0), "worker did not recover after on_dequeued boom"
        health = pool.worker_health()
        assert health.alive_workers == 1
        assert health.worker_exception_count >= 1
        assert health.last_dequeue_monotonic is not None
    finally:
        pool.shutdown()
