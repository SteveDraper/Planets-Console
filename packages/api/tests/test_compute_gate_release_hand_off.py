"""Gate releases commit on the releasing thread and run their inline steps on the background lane.

A freeze disarm, a Single-step and an inference pause release each call
``release_ready_work``: its pass commits, and submits pool steps, before the
call returns, and the inline records it commits go to the orchestrator's
background lane as one item, posted after the commit's post-lock callbacks.
A record that waits there while its execution ends is dropped by
``_begin_step``, the start decision the pool shares, before its wire builds.
``dispatch_ready_work`` still runs inline steps on its caller.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace
from functools import partial

import pytest
from api.analytics.export_context import (
    AnalyticQueryContext,
    backfill_earlier_turns_disabled,
    make_analytic_query_context,
)
from api.analytics.exports.catalog import AnalyticExportCatalog
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.homeworld_locator.compute_orchestration import HOMEWORLD_SCOPE_KEY_SPEC
from api.analytics.homeworld_locator.compute_services import build_ephemeral_homeworld_services
from api.analytics.homeworld_locator.constants import ANALYTIC_ID as HOMEWORLD_ID
from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
from api.analytics.homeworld_locator.registration import REGISTRATION as HOMEWORLD_REGISTRATION
from api.analytics.options import TurnAnalyticsOptions
from api.compute import (
    ComputeOrchestrator,
    ComputeRequest,
    ComputeScope,
    build_compute_registry,
    normalize_export_scope_to_compute_scope,
    reset_compute_worker_pool_for_tests,
)
from api.compute.diagnostics import (
    ShellContextKey,
    get_compute_diagnostics_controller,
    reset_compute_diagnostics_for_tests,
)
from api.compute.diagnostics.controller import ComputeDiagnosticsController
from api.compute.errors import ComputeScopeAbortedError
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.compute.orchestrator_observers import StepItemIgnoredReason
from api.compute.profile import AnalyticComputeProfile, ComputeStepSpec
from api.compute.running_step import RunningStepDisposition
from api.compute.runtime import reset_orchestrators_for_tests
from api.compute.wire import StepResult
from api.config import ApiConfig, set_config
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import turn_settings_from

from tests.compute_orchestrator_fixtures import (
    BACKGROUND_LANE_WAIT_SECONDS,
    HoldBackgroundLane,
    RecordingPoolSubmitter,
    inline_compute_registration,
    make_compute_scope,
    make_export_scope,
    pool_compute_registration,
)
from tests.fixtures.export_framework.diamond_exports import SHARED_ID
from tests.fixtures.export_framework.harness import (
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    make_fixture_query_context,
)

STEP_KIND = "step"


@pytest.fixture(autouse=True)
def _diagnostics_enabled():
    reset_compute_diagnostics_for_tests()
    reset_orchestrators_for_tests()
    set_config(ApiConfig(storage_backend="ephemeral", compute_diagnostics=True))
    yield
    reset_compute_diagnostics_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=0)
    set_config(ApiConfig(storage_backend="ephemeral", compute_diagnostics=False))


@dataclass
class _StepThreads:
    """Which thread built and ran each inline step, in order."""

    calls: list[tuple[str, str]] = field(default_factory=list)

    def build(self, scope: ComputeScope, **_kwargs: object) -> dict[str, str]:
        self.calls.append(("build", threading.current_thread().name))
        return {"scope": scope.analytic_id}

    def run(self, job: dict[str, str]) -> dict[str, str]:
        self.calls.append(("run", threading.current_thread().name))
        return {"result": job["scope"]}


def _recording_inline_registration(threads: _StepThreads, *, steps: int = 1):
    """SHARED_ID with ``steps`` inline steps, each recording its build and run thread.

    Every step but the last continues into the next.
    """
    step_kinds = tuple(f"{STEP_KIND}_{index}" for index in range(steps))

    def continue_after(job: dict[str, str]) -> StepResult:
        return StepResult(outcome="continue", payload=threads.run(job))

    return replace(
        inline_compute_registration(SHARED_ID),
        compute_profile=AnalyticComputeProfile(
            steps=tuple(ComputeStepSpec(step_kind=kind, backend="inline") for kind in step_kinds)
        ),
        build_step_job_wires=tuple((kind, threads.build) for kind in step_kinds),
        run_steps=tuple(
            (kind, threads.run if kind == step_kinds[-1] else continue_after) for kind in step_kinds
        ),
    )


@dataclass(frozen=True)
class _Diagnosed:
    """One orchestrator bound to compute diagnostics, with one inline scope."""

    orchestrator: ComputeOrchestrator
    controller: ComputeDiagnosticsController
    ctx: AnalyticQueryContext
    shell: ShellContextKey
    scope: ComputeScope
    threads: _StepThreads

    def submit(self) -> None:
        self.orchestrator.submit(ComputeRequest(ctx=self.ctx, scope=self.scope))

    def state(self) -> str:
        [node] = [
            node
            for node in self.orchestrator.diagnostics_snapshot().nodes
            if node.scope == self.scope
        ]
        return node.state

    def drain_lane(self) -> None:
        assert self.orchestrator.drain_background_lane(timeout=BACKGROUND_LANE_WAIT_SECONDS)


def _diagnosed(sample_turn, close_at_teardown, *, steps: int = 1) -> _Diagnosed:
    threads = _StepThreads()
    orchestrator = close_at_teardown(
        ComputeOrchestrator(
            compute_registry=build_compute_registry(
                (_recording_inline_registration(threads, steps=steps),)
            )
        )
    )
    ctx = make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    # The shell's perspective is the bound context's, so the preview reads this orchestrator.
    scope = make_compute_scope(
        SHARED_ID, replace(make_export_scope(sample_turn), perspective=ctx.perspective)
    )
    controller = get_compute_diagnostics_controller()
    controller.bind_orchestrator(orchestrator, ctx)
    shell = ShellContextKey(game_id=scope.game_id, perspective=scope.perspective, turn=scope.turn)
    return _Diagnosed(orchestrator, controller, ctx, shell, scope, threads)


@pytest.fixture
def diagnosed(sample_turn, close_background_lane_at_teardown) -> _Diagnosed:
    return _diagnosed(sample_turn, close_background_lane_at_teardown)


LANE = BACKGROUND_LANE_THREAD_NAME
ON_THE_LANE = [("build", LANE), ("run", LANE)]


def test_a_freeze_disarm_runs_the_released_inline_step_on_the_lane(diagnosed, hold_background_lane):
    diagnosed.controller.set_freeze_armed(diagnosed.shell, freeze_armed=True)
    diagnosed.submit()
    assert diagnosed.state() == "ready"
    release = hold_background_lane(diagnosed.orchestrator)

    diagnosed.controller.set_freeze_armed(diagnosed.shell, freeze_armed=False)

    assert diagnosed.state() == "running"
    assert diagnosed.threads.calls == []
    release.set()
    diagnosed.drain_lane()
    assert diagnosed.threads.calls == ON_THE_LANE
    assert diagnosed.state() == "complete"


def test_a_single_step_commits_its_inline_target_and_runs_it_on_the_lane(
    diagnosed, hold_background_lane
):
    diagnosed.controller.set_freeze_armed(diagnosed.shell, freeze_armed=True)
    diagnosed.controller.set_allowlist(diagnosed.shell, frozenset({diagnosed.scope.player_id}))
    diagnosed.submit()
    release = hold_background_lane(diagnosed.orchestrator)

    assert diagnosed.controller.single_step(diagnosed.shell) is True

    assert diagnosed.state() == "running"
    assert diagnosed.controller._single_step.dispatch_slots_remaining == 0
    assert diagnosed.threads.calls == []
    release.set()
    diagnosed.drain_lane()
    assert diagnosed.threads.calls == ON_THE_LANE
    assert diagnosed.state() == "complete"


def test_run_steps_through_an_inline_chain_while_the_lane_is_held(
    sample_turn, close_background_lane_at_teardown, hold_background_lane
):
    chain = _diagnosed(sample_turn, close_background_lane_at_teardown, steps=2)
    chain.controller.set_freeze_armed(chain.shell, freeze_armed=True)
    chain.controller.set_allowlist(chain.shell, frozenset({chain.scope.player_id}))
    chain.submit()

    for step_index in range(2):
        release = hold_background_lane(chain.orchestrator)
        assert chain.controller.single_step(chain.shell) is True
        assert chain.controller.preview_single_step(chain.shell) == (None, "work_in_progress")
        assert chain.orchestrator.nodes[chain.scope].step_index == step_index
        release.set()
        chain.drain_lane()

    assert chain.threads.calls == ON_THE_LANE * 2
    assert chain.state() == "complete"
    assert chain.controller.preview_single_step(chain.shell) == (None, "nothing_steppable")


def _held_then_released(
    diagnosed: _Diagnosed, hold_background_lane: HoldBackgroundLane
) -> threading.Event:
    """Commit the scope's inline record to a held lane through a gate release."""
    hold = diagnosed.orchestrator.observers.register_dispatch_gate(lambda _node: False)
    diagnosed.submit()
    hold()
    release = hold_background_lane(diagnosed.orchestrator)
    diagnosed.orchestrator.release_ready_work()
    assert diagnosed.state() == "running"
    return release


def _dropped_step_records(orchestrator: ComputeOrchestrator) -> list[tuple[str, object]]:
    dropped: list[tuple[str, object]] = []

    def on_lifecycle(kind, _scope, _node, _generation, _step_kind, _step_index, detail) -> None:
        if kind.endswith("_item_dropped"):
            dropped.append((kind, detail["reason"]))

    orchestrator.observers.register_lifecycle_listener(on_lifecycle)
    return dropped


def test_an_inline_record_aborted_while_it_waits_on_the_lane_never_builds(
    diagnosed, hold_background_lane
):
    dropped = _dropped_step_records(diagnosed.orchestrator)
    release = _held_then_released(diagnosed, hold_background_lane)

    assert diagnosed.orchestrator.abort_scope(diagnosed.scope, ComputeScopeAbortedError("stop"))
    release.set()
    diagnosed.drain_lane()

    assert diagnosed.threads.calls == []
    assert dropped == [("inline_item_dropped", StepItemIgnoredReason.NODE_NOT_RUNNING)]
    assert diagnosed.state() == "failed"


def test_an_inline_record_stopped_after_its_step_while_it_waits_never_builds(
    diagnosed, hold_background_lane
):
    dropped = _dropped_step_records(diagnosed.orchestrator)
    release = _held_then_released(diagnosed, hold_background_lane)

    with diagnosed.orchestrator.observers.condition:
        diagnosed.orchestrator.nodes[
            diagnosed.scope
        ].running_step = RunningStepDisposition.END_AFTER_STEP
    release.set()
    diagnosed.drain_lane()

    assert diagnosed.threads.calls == []
    assert dropped == [("inline_item_dropped", StepItemIgnoredReason.START_REFUSED)]
    assert diagnosed.state() == "failed"


def test_the_inline_item_runs_after_the_callbacks_its_commit_queued(diagnosed):
    order: list[str] = []
    orchestrator = diagnosed.orchestrator
    hold = orchestrator.observers.register_dispatch_gate(lambda _node: False)
    diagnosed.submit()
    hold()

    def commit_hook(_node) -> bool:
        orchestrator.observers.schedule_post_lock(lambda: order.append("commit callback"))
        return True

    orchestrator.observers.register_dispatch_commit_hook(commit_hook)
    orchestrator.observers.register_inline_start_listener(
        lambda _scope, _node, _step_kind: order.append("inline step")
    )

    orchestrator.release_ready_work()
    diagnosed.drain_lane()

    assert order == ["commit callback", "inline step"]


@pytest.mark.parametrize("surface", ["pool", "inline"])
def test_both_surfaces_share_one_start_decision(diagnosed, hold_background_lane, surface):
    dropped = _dropped_step_records(diagnosed.orchestrator)
    hold = diagnosed.orchestrator.observers.register_dispatch_gate(lambda _node: False)
    diagnosed.submit()
    generation = diagnosed.orchestrator.nodes[diagnosed.scope].execution_generation
    hold()
    begin = partial(
        diagnosed.orchestrator._begin_step,
        surface,
        diagnosed.scope,
        generation,
        step_kind=f"{STEP_KIND}_0",
        step_index=0,
    )

    assert begin() is False
    release = hold_background_lane(diagnosed.orchestrator)
    diagnosed.orchestrator.release_ready_work()
    assert begin() is True
    with diagnosed.orchestrator.observers.condition:
        diagnosed.orchestrator.nodes[
            diagnosed.scope
        ].running_step = RunningStepDisposition.END_AFTER_STEP
    assert begin() is False
    release.set()
    diagnosed.drain_lane()

    # The lane's own record, dropped after the explicit asks, comes last.
    assert dropped[:2] == [
        (f"{surface}_item_dropped", StepItemIgnoredReason.NODE_NOT_RUNNING),
        (f"{surface}_item_dropped", StepItemIgnoredReason.START_REFUSED),
    ]
    assert diagnosed.threads.calls == []


def test_dispatch_ready_work_still_runs_inline_steps_on_its_caller(diagnosed):
    hold = diagnosed.orchestrator.observers.register_dispatch_gate(lambda _node: False)
    diagnosed.submit()
    hold()

    diagnosed.orchestrator.dispatch_ready_work()

    caller = threading.current_thread().name
    assert diagnosed.threads.calls == [("build", caller), ("run", caller)]
    assert diagnosed.state() == "complete"


def test_a_release_with_only_pool_work_submits_it_before_returning_and_posts_nothing(
    sample_turn, monkeypatch
):
    submitter = RecordingPoolSubmitter()
    orchestrator = ComputeOrchestrator(
        compute_registry=build_compute_registry(
            (pool_compute_registration(SHARED_ID, backend="thread"),)
        ),
        pool_submitter=submitter,
    )
    ctx = make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    scope = make_compute_scope(SHARED_ID, make_export_scope(sample_turn))
    hold = orchestrator.observers.register_dispatch_gate(lambda _node: False)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    hold()
    lane_posts: list[object] = []
    monkeypatch.setattr(orchestrator, "run_in_background_lane", lane_posts.append)

    orchestrator.release_ready_work()

    assert submitter.submissions == [(scope, "materialize")]
    assert orchestrator.nodes[scope].state == "running"
    assert lane_posts == []


def test_a_released_homeworld_baseline_reads_stored_turns_only(
    sample_turn, close_background_lane_at_teardown
):
    late = replace(sample_turn, settings=replace(sample_turn.settings, turn=111))
    turn_one = replace(sample_turn, settings=replace(sample_turn.settings, turn=1))
    turns = {111: late}
    fetched_turns: list[int] = []

    def ensure_turn(turn_number: int):
        fetched_turns.append(turn_number)
        return turn_one

    services = build_ephemeral_homeworld_services(
        persistence=HomeworldLocatorPersistenceService(MemoryAssetBackend(initial={})),
        fleet_persistence=FleetSnapshotPersistenceService(MemoryAssetBackend(initial={})),
        game_id=late.game.id,
        perspective=late.player.id,
        load_turn=turns.get,
        turn_settings=turn_settings_from(turns.get),
        list_stored_turns=lambda: sorted(turns),
    )
    # A homeworld catalog with no ensure dependencies, so the submit fills no chain turns.
    ctx = make_analytic_query_context(
        late,
        TurnAnalyticsOptions(),
        game_id=services.game_id,
        perspective=services.perspective,
        load_turn=turns.get,
        export_services={HOMEWORLD_ID: services},
        ensure_turn=ensure_turn,
        export_registry={HOMEWORLD_ID: AnalyticExportCatalog(analytic_id=HOMEWORLD_ID)},
        read_backfill_earlier_turns=backfill_earlier_turns_disabled,
    )
    scope = normalize_export_scope_to_compute_scope(
        replace(make_export_scope(late), perspective=services.perspective),
        analytic_id=HOMEWORLD_ID,
        scope_key_spec=HOMEWORLD_SCOPE_KEY_SPEC,
    )
    orchestrator = close_background_lane_at_teardown(
        ComputeOrchestrator(compute_registry=build_compute_registry((HOMEWORLD_REGISTRATION,)))
    )
    hold = orchestrator.observers.register_dispatch_gate(lambda _node: False)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    hold()

    orchestrator.release_ready_work()

    assert orchestrator.drain_background_lane(timeout=BACKGROUND_LANE_WAIT_SECONDS)
    assert fetched_turns == []
    stored_state = services.persistence.get_game_state(services.game_id)
    assert stored_state is not None
    assert (stored_state.baseline_turn, stored_state.baseline_degraded) == (111, True)
    # The baseline finished and the chain went on to refine, which needs evidence
    # this fixture does not store.
    assert orchestrator.nodes[scope].profile_step_index == 1
