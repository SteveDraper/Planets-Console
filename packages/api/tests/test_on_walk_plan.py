"""On-walk planning: scope selection and evidence-mark establishment."""

from __future__ import annotations

import threading
from dataclasses import replace

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.types import FleetEvidenceMark, FleetMaterializationProvenance
from api.analytics.on_walk import _OnWalkShell
from api.analytics.scores.exports import is_scores_export_ensure_satisfied
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.dag import plan_compute_dag
from api.compute.errors import ComputeWaitTimeoutError
from api.compute.orchestrator import ComputeOrchestrator, ComputeRequest
from api.compute.scope import compute_scope_to_export_scope
from api.concepts.accelerated_scoreboard import accelerated_ensure_floor
from api.errors import ValidationError
from api.models.enums import PlayerStatus
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import (
    enable_backfill_earlier_turns,
    export_chain_query_context,
)

from tests.compute_dag_test_helpers import run_after_plans
from tests.fleet_exports_helpers import host_turn_at
from tests.off_mode_catch_up_helpers import (
    FLEET_SCORES_REGISTRY,
    context_at_turn,
    planned_scope_keys,
    player_ledger,
    store_generation,
    write_evidence_mark,
)
from tests.on_walk_helpers import (
    accept_shell,
    fleet_persistence,
    held_pool_orchestrator,
    player_node_keys,
    shell_scope,
    store_final_ledger,
    store_scoreboard_row,
    submit_shell,
)
from tests.scores_exports_helpers import first_player_id
from tests.test_fleet_eliminated_player import _stamp_player


def test_on_walk_plan_refreshes_until_an_ensure_final_fleet(sample_turn):
    """Missing, approximate, and behind-mark turns stay on the walk.

    An ensure-final ledger stops the walk. A missing ledger before
    appliesFromTurn stays on it. Turns after the shell are not scheduled.
    """
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    write_evidence_mark(
        persistence,
        ctx.game_id,
        ctx.perspective,
        player_id,
        generation=4,
        applies_from=8,
    )
    for turn in (1, 2, 3):
        store_final_ledger(persistence, ctx, turn, player_id, 4)
    store_generation(
        persistence,
        ctx.game_id,
        ctx.perspective,
        7,
        player_id,
        1,
        ship_id=7,
    )
    store_final_ledger(persistence, ctx, 8, player_id, 1)

    planned = planned_scope_keys(ctx, FLEET_ANALYTIC_ID, 10, player_id)

    assert (FLEET_ANALYTIC_ID, 4) in planned
    assert (FLEET_ANALYTIC_ID, 6) in planned
    assert (FLEET_ANALYTIC_ID, 7) in planned
    assert (FLEET_ANALYTIC_ID, 8) in planned
    assert (FLEET_ANALYTIC_ID, 10) in planned
    assert (FLEET_ANALYTIC_ID, 3) not in planned
    assert (FLEET_ANALYTIC_ID, 1) not in planned
    assert (FLEET_ANALYTIC_ID, 11) not in planned


def test_scoreboard_on_walk_includes_the_prior_fleet(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)

    planned = planned_scope_keys(ctx, SCORES_ANALYTIC_ID, 10, player_id)

    assert (SCORES_ANALYTIC_ID, 10) in planned
    assert (FLEET_ANALYTIC_ID, 9) in planned
    assert (FLEET_ANALYTIC_ID, 11) not in planned
    assert (SCORES_ANALYTIC_ID, 11) not in planned


def _count_registered_plans(monkeypatch) -> dict[str, int]:
    calls = {"n": 0}
    real = plan_compute_dag

    def counting(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr("api.compute.orchestrator_submission.plan_compute_dag", counting)
    return calls


def _scoreboard_context(sample_turn, turn_number: int):
    host, stored = host_turn_at(sample_turn, turn_number)
    ctx = export_chain_query_context(
        host,
        stored_turns=stored,
        persistence=InferenceRowPersistenceService(MemoryAssetBackend(initial={})),
    )
    return host, ctx


def test_stored_scoreboard_submit_walks_prior_fleet(sample_turn, monkeypatch):
    """A stored row does not end the walk, and the registered plan widens the mark.

    The submit leaves step_kind unset, so the root is not forced. Missing,
    behind-mark, and approximate fleets stay on the walk. An ensure-final
    fleet ends it. The shell scoreboard is on that plan.
    """
    host, ctx = _scoreboard_context(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    write_evidence_mark(
        persistence,
        ctx.game_id,
        ctx.perspective,
        player_id,
        generation=4,
        applies_from=8,
    )
    for turn in (1, 2, 3):
        store_final_ledger(persistence, ctx, turn, player_id, 4)
    store_generation(
        persistence,
        ctx.game_id,
        ctx.perspective,
        7,
        player_id,
        1,
        ship_id=7,
    )
    store_final_ledger(persistence, ctx, 8, player_id, 1)
    store_scoreboard_row(ctx, host, player_id, 10)
    scope = shell_scope(ctx, SCORES_ANALYTIC_ID, 10, player_id)
    assert is_scores_export_ensure_satisfied(ctx, compute_scope_to_export_scope(scope))

    plans = _count_registered_plans(monkeypatch)
    orchestrator = submit_shell(ctx, SCORES_ANALYTIC_ID, 10, player_id)

    assert plans["n"] == 1
    planned = player_node_keys(orchestrator, player_id)
    assert (SCORES_ANALYTIC_ID, 10) in planned
    assert orchestrator.nodes[scope].state == "waiting_deps"
    assert (FLEET_ANALYTIC_ID, 4) in planned
    assert (FLEET_ANALYTIC_ID, 6) in planned
    assert (FLEET_ANALYTIC_ID, 7) in planned
    assert (FLEET_ANALYTIC_ID, 8) in planned
    assert (FLEET_ANALYTIC_ID, 9) in planned
    assert (FLEET_ANALYTIC_ID, 3) not in planned
    assert (FLEET_ANALYTIC_ID, 1) not in planned
    assert (FLEET_ANALYTIC_ID, 11) not in planned
    assert (SCORES_ANALYTIC_ID, 9) not in planned
    assert (SCORES_ANALYTIC_ID, 11) not in planned
    assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == FleetEvidenceMark(
        evidence_generation=4,
        applies_from_turn=4,
    )


def test_absent_mark_generation_zero_ledger_stays_on_the_walk(sample_turn, monkeypatch):
    """A generation-0 final ledger is behind the mark the walk establishes first.

    The submit leaves step_kind unset. The mark is generation 1 at the ensure
    baseline, and that earlier turn is scheduled.
    """
    host, ctx = _scoreboard_context(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    store_final_ledger(persistence, ctx, 9, player_id, 0)
    assert persistence.has_final_ledger(ctx.game_id, ctx.perspective, 9, player_id)
    store_scoreboard_row(ctx, host, player_id, 10)
    scope = shell_scope(ctx, SCORES_ANALYTIC_ID, 10, player_id)
    assert is_scores_export_ensure_satisfied(ctx, compute_scope_to_export_scope(scope))
    baseline = accelerated_ensure_floor(host.settings, 10)

    plans = _count_registered_plans(monkeypatch)
    orchestrator = submit_shell(ctx, SCORES_ANALYTIC_ID, 10, player_id)

    assert plans["n"] == 1
    assert (FLEET_ANALYTIC_ID, 9) in player_node_keys(orchestrator, player_id)
    assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == FleetEvidenceMark(
        evidence_generation=1,
        applies_from_turn=baseline,
    )
    assert not persistence.has_final_ledger(ctx.game_id, ctx.perspective, 9, player_id)


def test_empty_on_walk_leaves_the_mark_absent(sample_turn, monkeypatch):
    """A plan that schedules nothing writes no mark."""
    host, ctx = _scoreboard_context(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    store_final_ledger(persistence, ctx, 9, player_id, 1)
    store_scoreboard_row(ctx, host, player_id, 10)
    scope = shell_scope(ctx, SCORES_ANALYTIC_ID, 10, player_id)
    assert is_scores_export_ensure_satisfied(ctx, compute_scope_to_export_scope(scope))

    plans = _count_registered_plans(monkeypatch)
    orchestrator = submit_shell(ctx, SCORES_ANALYTIC_ID, 10, player_id)

    assert plans["n"] == 1
    assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == FleetEvidenceMark()
    assert (FLEET_ANALYTIC_ID, 9) not in player_node_keys(orchestrator, player_id)
    shell = orchestrator.nodes[scope]
    assert shell.state == "complete"
    assert shell.dependency_scopes == ()


def test_existing_baseline_mark_survives_an_empty_plan(sample_turn, monkeypatch):
    """A mark already at generation 1 and the baseline is kept by an empty plan."""
    host, ctx = _scoreboard_context(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    baseline = accelerated_ensure_floor(host.settings, 10)
    kept = FleetEvidenceMark(evidence_generation=1, applies_from_turn=baseline)
    write_evidence_mark(
        persistence,
        ctx.game_id,
        ctx.perspective,
        player_id,
        generation=1,
        applies_from=baseline,
    )
    store_final_ledger(persistence, ctx, 9, player_id, 1)
    store_scoreboard_row(ctx, host, player_id, 10)
    scope = shell_scope(ctx, SCORES_ANALYTIC_ID, 10, player_id)
    assert is_scores_export_ensure_satisfied(ctx, compute_scope_to_export_scope(scope))

    plans = _count_registered_plans(monkeypatch)
    orchestrator = submit_shell(ctx, SCORES_ANALYTIC_ID, 10, player_id)

    assert plans["n"] == 1
    assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == kept
    assert (FLEET_ANALYTIC_ID, 9) not in player_node_keys(orchestrator, player_id)
    shell = orchestrator.nodes[scope]
    assert shell.state == "complete"
    assert shell.dependency_scopes == ()


def test_assumed_mark_reads_only_in_this_context_and_only_while_absent(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    assumed = FleetEvidenceMark(evidence_generation=1, applies_from_turn=3)
    stored = FleetEvidenceMark(evidence_generation=2, applies_from_turn=4)
    seen_by_other_thread: list[FleetEvidenceMark] = []

    def read_elsewhere() -> None:
        seen_by_other_thread.append(
            persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id)
        )

    with persistence.assuming_evidence_mark(ctx.game_id, ctx.perspective, player_id, assumed):
        assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == assumed
        other = threading.Thread(target=read_elsewhere)
        other.start()
        other.join()
        assert (
            persistence.stored_evidence_mark(ctx.game_id, ctx.perspective, player_id)
            == FleetEvidenceMark()
        )
        assert persistence.replace_evidence_mark_if_unchanged(
            ctx.game_id,
            ctx.perspective,
            player_id,
            expected=FleetEvidenceMark(),
            updated=stored,
        )
        assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == stored

    assert seen_by_other_thread == [FleetEvidenceMark()]
    assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == stored


def test_a_join_neither_establishes_nor_widens_the_mark(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    orchestrator = submit_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id)
    scope = shell_scope(ctx, FLEET_ANALYTIC_ID, 10, player_id)
    assert not orchestrator.nodes[scope].is_terminal

    enable_backfill_earlier_turns(ctx)
    submit_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id, orchestrator=orchestrator)

    assert not orchestrator.nodes[scope].submission_open.backfill_earlier_turns
    assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == FleetEvidenceMark()


def test_eliminated_shell_player_has_no_prior_fleet(sample_turn):
    shell_turn = 10
    stamped = _stamp_player(
        sample_turn,
        first_player_id(sample_turn),
        status=int(PlayerStatus.ELIMINATED),
        statusturn=shell_turn,
        turn_number=shell_turn,
    )
    host, ctx = context_at_turn(stamped, shell_turn)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)

    fleet_plan = planned_scope_keys(ctx, FLEET_ANALYTIC_ID, shell_turn, player_id)
    scores_plan = planned_scope_keys(ctx, SCORES_ANALYTIC_ID, shell_turn, player_id)

    assert (FLEET_ANALYTIC_ID, shell_turn - 1) not in fleet_plan
    assert (FLEET_ANALYTIC_ID, shell_turn - 1) not in scores_plan
    orchestrator = submit_shell(ctx, FLEET_ANALYTIC_ID, shell_turn, player_id)
    assert not any(node.submission_open.on_walk for node in orchestrator.nodes.values())
    assert (
        fleet_persistence(ctx).evidence_mark(ctx.game_id, ctx.perspective, player_id)
        == FleetEvidenceMark()
    )


def test_unstored_dependency_turn_keeps_the_plan_floor(sample_turn):
    host, stored = host_turn_at(sample_turn, 5)
    del stored[3]
    ctx = export_chain_query_context(host, stored_turns=stored)
    enable_backfill_earlier_turns(ctx)

    with pytest.raises(ValidationError, match="turn unavailable"):
        planned_scope_keys(ctx, FLEET_ANALYTIC_ID, 5, first_player_id(host))


def test_absent_mark_is_generation_one_at_the_baseline_before_persist(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    baseline = accelerated_ensure_floor(host.settings, 10)

    accept_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id)
    assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == FleetEvidenceMark(
        evidence_generation=1,
        applies_from_turn=baseline,
    )

    accept_shell(ctx, SCORES_ANALYTIC_ID, 10, player_id)
    assert (
        persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id).evidence_generation == 1
    )


def _submit_walk(orchestrator: ComputeOrchestrator, request: ComputeRequest) -> None:
    orchestrator.submit(request)


def _ensure_walk(orchestrator: ComputeOrchestrator, request: ComputeRequest) -> None:
    with pytest.raises(ComputeWaitTimeoutError):
        orchestrator.ensure_scopes((request,), timeout=0)


@pytest.mark.parametrize("enter_walk", [_submit_walk, _ensure_walk], ids=["submit", "ensure"])
def test_no_walk_node_is_dispatched_before_the_mark_is_established(
    sample_turn,
    monkeypatch,
    enter_walk,
):
    """Another thread cannot dispatch a walk node while the plan registers its mark.

    The assumed mark is visible only to the planning thread. A dispatch gate
    keeps the walk's first ready node queued past the submitting thread's own
    dispatch, then opens while the mark is being established. The competing
    dispatch finds the orchestrator lock held, so the walk step reaches the
    pool only after the mark is stored.
    """
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    marks_at_pool_submit: list[FleetEvidenceMark] = []

    def record_pool_submit(*_args, **_kwargs) -> None:
        marks_at_pool_submit.append(
            persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id)
        )

    orchestrator = ComputeOrchestrator(
        compute_registry=FLEET_SCORES_REGISTRY,
        pool_submitter=record_pool_submit,
    )
    is_gate_open = False
    orchestrator.observers.register_dispatch_gate(lambda _node: is_gate_open)
    competing_dispatch: list[str] = []

    def compete() -> None:
        nonlocal is_gate_open
        is_gate_open = True
        if not orchestrator._condition.acquire(blocking=False):
            competing_dispatch.append("blocked")
            return
        orchestrator._condition.release()
        orchestrator.dispatch_ready_work()
        competing_dispatch.append("dispatched")

    real_accept_plan = _OnWalkShell.accept_plan

    def accept_plan_with_competitor(shell, planned):
        competitor = threading.Thread(target=compete)
        competitor.start()
        competitor.join()
        return real_accept_plan(shell, planned)

    monkeypatch.setattr(_OnWalkShell, "accept_plan", accept_plan_with_competitor)

    enter_walk(
        orchestrator,
        ComputeRequest(scope=shell_scope(ctx, FLEET_ANALYTIC_ID, 10, player_id), ctx=ctx),
    )
    orchestrator.dispatch_ready_work()

    assert competing_dispatch == ["blocked"]
    assert marks_at_pool_submit == [
        FleetEvidenceMark(
            evidence_generation=1,
            applies_from_turn=accelerated_ensure_floor(host.settings, 10),
        )
    ]


def test_existing_mark_moves_applies_from_backward_only(sample_turn):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    write_evidence_mark(
        persistence,
        ctx.game_id,
        ctx.perspective,
        player_id,
        generation=4,
        applies_from=8,
    )
    for turn in (1, 2, 3):
        store_final_ledger(persistence, ctx, turn, player_id, 4)

    accept_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id)
    assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == FleetEvidenceMark(
        evidence_generation=4,
        applies_from_turn=4,
    )

    # A later plan whose earliest turn is higher must not move the bound forward.
    final_at_bound = replace(
        player_ledger(player_id, ship_id=4),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=True,
        ),
        evidence_generation=4,
    )
    persistence._write_player_ledger(ctx.game_id, ctx.perspective, 4, player_id, final_at_bound)
    accept_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id)
    assert persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id) == FleetEvidenceMark(
        evidence_generation=4,
        applies_from_turn=4,
    )


def test_a_widened_mark_is_stored_before_registration_and_read_by_every_dispatch_pass(sample_turn):
    """A narrower stored mark is widened before any walk node is queued.

    The submitter's own dispatch pass and a later pass on another thread both
    read the widened mark, so every pass agrees on what the walk established.
    A dispatch gate reads the mark on the pass's own thread; it holds the
    submitter's pass so the other thread's pass dispatches the first hop.
    """
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    write_evidence_mark(
        persistence,
        ctx.game_id,
        ctx.perspective,
        player_id,
        generation=4,
        applies_from=8,
    )
    for turn in (1, 2, 3):
        store_final_ledger(persistence, ctx, turn, player_id, 4)
    widened = FleetEvidenceMark(evidence_generation=4, applies_from_turn=4)

    def stored_mark() -> FleetEvidenceMark:
        return persistence.evidence_mark(ctx.game_id, ctx.perspective, player_id)

    marks_at_first_enqueue: list[FleetEvidenceMark] = []
    marks_at_gate: list[FleetEvidenceMark] = []
    marks_at_pool_submit: list[FleetEvidenceMark] = []
    orchestrator = ComputeOrchestrator(
        compute_registry=FLEET_SCORES_REGISTRY,
        pool_submitter=lambda *_args, **_kwargs: marks_at_pool_submit.append(stored_mark()),
    )

    def on_ready_queue_changed(ready_scopes) -> None:
        if ready_scopes and not marks_at_first_enqueue:
            marks_at_first_enqueue.append(stored_mark())

    orchestrator.observers.register_ready_queue_listener(on_ready_queue_changed)
    is_gate_open = False

    def gate(_node) -> bool:
        marks_at_gate.append(stored_mark())
        return is_gate_open

    orchestrator.observers.register_dispatch_gate(gate)

    submit_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id, orchestrator=orchestrator)
    is_gate_open = True
    other_pass = threading.Thread(target=orchestrator.dispatch_ready_work)
    other_pass.start()
    other_pass.join()

    assert (FLEET_ANALYTIC_ID, 4) in player_node_keys(orchestrator, player_id)
    assert marks_at_first_enqueue == [widened]
    # One gate read per pass: the submitter's, then the other thread's.
    assert marks_at_gate == [widened, widened]
    assert marks_at_pool_submit == [widened]


# --- the mark moves between the plan and its registration ---


def _stored_mark(ctx, player_id: int) -> FleetEvidenceMark:
    return fleet_persistence(ctx).evidence_mark(ctx.game_id, ctx.perspective, player_id)


def _fleet_dependency_turns(ctx, orchestrator: ComputeOrchestrator, turn: int, player_id: int):
    node = orchestrator.nodes[shell_scope(ctx, FLEET_ANALYTIC_ID, turn, player_id)]
    return [scope.turn for scope in node.dependency_scopes]


def test_a_mark_widened_after_the_plan_plans_again_over_the_turn_it_now_covers(
    sample_turn, monkeypatch
):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    place = (persistence, ctx.game_id, ctx.perspective, player_id)
    write_evidence_mark(*place, generation=4, applies_from=10)
    store_final_ledger(persistence, ctx, 9, player_id, 1)
    plans = run_after_plans(
        monkeypatch, lambda: write_evidence_mark(*place, generation=4, applies_from=9)
    )

    orchestrator = submit_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id)

    assert [node.dependency_scopes for node in plans[0]] == [()]
    assert _fleet_dependency_turns(ctx, orchestrator, 10, player_id) == [9]
    assert orchestrator.metrics.stale_plans == 1


def test_a_first_mark_stored_after_an_off_walk_plan_plans_again(sample_turn, monkeypatch):
    """With no mark an off-walk plan walks no earlier turn; the first mark puts turn 9 behind."""
    host, ctx = context_at_turn(sample_turn, 10)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    store_final_ledger(persistence, ctx, 9, player_id, 0)
    plans = run_after_plans(
        monkeypatch,
        lambda: write_evidence_mark(
            persistence, ctx.game_id, ctx.perspective, player_id, generation=1, applies_from=3
        ),
    )

    orchestrator = submit_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id)

    assert [node.dependency_scopes for node in plans[0]] == [()]
    assert _fleet_dependency_turns(ctx, orchestrator, 10, player_id) == [9]
    assert orchestrator.metrics.stale_plans == 1


def _mark_and_finish_two_turns(ctx, player_id: int, baseline: int) -> None:
    """Another walk stores the first mark, then finishes the turns at its bound."""
    persistence = fleet_persistence(ctx)
    write_evidence_mark(
        persistence, ctx.game_id, ctx.perspective, player_id, generation=1, applies_from=baseline
    )
    for turn in (baseline, baseline + 1):
        store_final_ledger(persistence, ctx, turn, player_id, 1)


def _finish_the_hole_and_the_turn_at_the_bound(ctx, player_id: int, baseline: int) -> None:
    """The baseline turn is saved, then the bound's own, which moves the bound forward only."""
    persistence = fleet_persistence(ctx)
    for turn in (baseline, baseline + 1):
        store_final_ledger(persistence, ctx, turn, player_id, 1)


@pytest.mark.parametrize(
    ("mark_starts_at_offset", "finish_turns"),
    [
        pytest.param(None, _mark_and_finish_two_turns, id="mark-absent-at-open"),
        pytest.param(1, _finish_the_hole_and_the_turn_at_the_bound, id="bound-moved-forward-only"),
    ],
)
def test_an_overtaken_on_walk_plan_does_not_move_the_mark_back_over_finished_turns(
    sample_turn, monkeypatch, mark_starts_at_offset, finish_turns
):
    """The first plan starts at the baseline, which another walk then finishes and passes.

    In the forward-only case no evidence is lost, so only the root plan's own
    comparison of the mark finds the plan out of date.
    """
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    baseline = accelerated_ensure_floor(host.settings, 10)
    if mark_starts_at_offset is not None:
        write_evidence_mark(
            fleet_persistence(ctx),
            ctx.game_id,
            ctx.perspective,
            player_id,
            generation=1,
            applies_from=baseline + mark_starts_at_offset,
        )
    plans = run_after_plans(monkeypatch, lambda: finish_turns(ctx, player_id, baseline))

    orchestrator = submit_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id)

    assert min(node.scope.turn for node in plans[0]) == baseline
    assert orchestrator.metrics.stale_plans == 1
    assert _stored_mark(ctx, player_id) == FleetEvidenceMark(
        evidence_generation=1, applies_from_turn=baseline + 2
    )
    assert player_node_keys(orchestrator, player_id) == {
        (FLEET_ANALYTIC_ID, turn) for turn in range(baseline + 2, 11)
    }


def test_a_batch_whose_first_turn_joins_live_work_still_stores_the_second_turns_mark(sample_turn):
    """The first turn's open plan assumes a mark, which the second must not take as stored."""
    host, ctx = context_at_turn(sample_turn, 10)
    player_id = first_player_id(host)
    orchestrator = submit_shell(ctx, FLEET_ANALYTIC_ID, 8, player_id)
    enable_backfill_earlier_turns(ctx)

    with pytest.raises(ComputeWaitTimeoutError):
        orchestrator.ensure_scopes(
            [
                ComputeRequest(scope=shell_scope(ctx, FLEET_ANALYTIC_ID, turn, player_id), ctx=ctx)
                for turn in (8, 10)
            ],
            timeout=0,
        )

    assert not orchestrator.nodes[
        shell_scope(ctx, FLEET_ANALYTIC_ID, 8, player_id)
    ].submission_open.on_walk
    assert _stored_mark(ctx, player_id) == FleetEvidenceMark.first_at(
        accelerated_ensure_floor(host.settings, 10)
    )
    assert orchestrator.metrics.stale_plans == 0


# --- plans that stay good ---


def test_a_bound_moved_forward_leaves_a_plan_that_writes_no_mark_good(sample_turn, monkeypatch):
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    write_evidence_mark(
        persistence, ctx.game_id, ctx.perspective, player_id, generation=1, applies_from=3
    )
    run_after_plans(monkeypatch, lambda: store_final_ledger(persistence, ctx, 3, player_id, 1))

    orchestrator = submit_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id)

    assert orchestrator.metrics.stale_plans == 0
    assert _stored_mark(ctx, player_id) == FleetEvidenceMark(
        evidence_generation=1, applies_from_turn=4
    )


def test_overlapping_fleet_and_scoreboard_walks_of_a_first_open_plan_one_of_them_twice(
    sample_turn, monkeypatch
):
    """The scoreboard walk registers, and stores the first mark, between the fleet plan and lock."""
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    orchestrator = held_pool_orchestrator()
    plans = run_after_plans(
        monkeypatch,
        lambda: submit_shell(ctx, SCORES_ANALYTIC_ID, 10, player_id, orchestrator=orchestrator),
    )

    submit_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id, orchestrator=orchestrator)

    assert len(plans) == 3
    assert orchestrator.metrics.stale_plans == 1
    assert {(FLEET_ANALYTIC_ID, 10), (SCORES_ANALYTIC_ID, 10)} <= player_node_keys(
        orchestrator, player_id
    )
