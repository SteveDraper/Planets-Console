"""Tests for cross-row fairness in the inference row scheduler."""

from __future__ import annotations

import threading
import time
from dataclasses import replace

from api.analytics.military_score_inference.analytic import build_inference_observation
from api.analytics.military_score_inference.inference_scheduler import (
    reset_inference_row_scheduler_for_tests,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.tier_policy import resolve_tier_policies
from api.analytics.scores.tier_row_run_registry import get_row_run

from tests.scores_exports_helpers import accept_stream_bound, minimal_stream_query_context
from tests.scores_row_lifecycle_test_helpers import _patch_scores_dag_without_fleet_deps


def _session_for_player(
    sample_turn,
    *,
    player_id: int,
    game_id: int = 628580,
    perspective: int = 1,
) -> InferenceRowStreamSession:
    score = next(row for row in sample_turn.scores if row.ownerid == player_id)
    return InferenceRowStreamSession(
        player_id=player_id,
        observation=build_inference_observation(score, sample_turn),
        turn=sample_turn,
        game_id=game_id,
        perspective=perspective,
        turn_number=sample_turn.settings.turn,
        query_context=minimal_stream_query_context(
            sample_turn,
            game_id=game_id,
            perspective=perspective,
        ),
    )


def test_tier_one_jobs_run_before_continuations_from_other_rows(
    make_inference_scheduler, sample_turn, monkeypatch
):
    """A later row's tier-1 job must not wait behind an earlier row's tier-2+ jobs."""
    from api.compute.pools import reset_compute_worker_pool_for_tests

    # The scheduler reset also replaces the compute worker pool, so it runs
    # first and the one-worker pool this test needs is configured last.
    reset_inference_row_scheduler_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)
    _patch_scores_dag_without_fleet_deps(monkeypatch)
    scheduler = make_inference_scheduler()
    scope = InferenceStreamScope(
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )
    stream_token = scheduler.begin_scope(scope)

    execution_order: list[tuple[int, int]] = []

    def fake_tier_step(
        state: PolicyLadderState,
        observation,
        turn,
        *,
        time_limit_seconds=None,
        cancel_token=None,
        on_admitted=None,
        **_budget,
    ) -> None:
        player_id = observation.player_id
        step_index = state.next_step_index
        execution_order.append((player_id, step_index))
        state.policy_steps_attempted.append(state.policy_steps[step_index].id)
        state.next_step_index += 1
        if state.next_step_index >= len(state.policy_steps):
            state.ladder_complete = True

    monkeypatch.setattr(
        "api.analytics.military_score_inference.inference_row_runner.run_policy_ladder_tier_step",
        fake_tier_step,
    )
    monkeypatch.setattr(
        scheduler,
        "_finalize_row_run",
        lambda session: scheduler.unregister_session(session.run_id),
    )
    player_ids = [row.ownerid for row in sample_turn.scores[:2]]
    assert len(player_ids) >= 2
    session_a = _session_for_player(sample_turn, player_id=player_ids[0])
    session_b = _session_for_player(sample_turn, player_id=player_ids[1])

    scheduler.pause_globally(scope)
    registration_a = scheduler.enqueue_tier_ladder(session_a, stream_token=stream_token)
    registration_b = scheduler.enqueue_tier_ladder(session_b, stream_token=stream_token)
    # Paused runs are accepted like any other; the pause gate holds their tier_solve.
    accept_stream_bound(registration_a)
    accept_stream_bound(registration_b)
    scheduler.resume_globally(scope)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if len(execution_order) >= 3:
            break
        time.sleep(0.01)

    assert execution_order[:3] == [
        (player_ids[0], 0),
        (player_ids[1], 0),
        (player_ids[0], 1),
    ]


def test_continuation_jobs_round_robin_across_rows(
    make_inference_scheduler, sample_turn, monkeypatch
):
    from api.compute.pools import reset_compute_worker_pool_for_tests

    # The scheduler reset also replaces the compute worker pool, so it runs
    # first and the one-worker pool this test needs is configured last.
    reset_inference_row_scheduler_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)
    _patch_scores_dag_without_fleet_deps(monkeypatch)
    scheduler = make_inference_scheduler()
    scope = InferenceStreamScope(
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )
    stream_token = scheduler.begin_scope(scope)

    execution_order: list[tuple[int, int]] = []
    gate = threading.Event()
    short_ladder = resolve_tier_policies(None)[:3]

    def fake_tier_step(
        state: PolicyLadderState,
        observation,
        turn,
        *,
        time_limit_seconds=None,
        cancel_token=None,
        on_admitted=None,
        **_budget,
    ) -> None:
        player_id = observation.player_id
        step_index = state.next_step_index
        execution_order.append((player_id, step_index))
        state.policy_steps_attempted.append(state.policy_steps[step_index].id)
        state.next_step_index += 1
        if state.next_step_index >= len(state.policy_steps):
            state.ladder_complete = True
        gate.wait(timeout=1.0)

    monkeypatch.setattr(
        "api.analytics.military_score_inference.inference_row_runner.run_policy_ladder_tier_step",
        fake_tier_step,
    )
    monkeypatch.setattr(
        scheduler,
        "_finalize_row_run",
        lambda session: scheduler.unregister_session(session.run_id),
    )

    player_ids = [row.ownerid for row in sample_turn.scores[:2]]
    session_a = _session_for_player(sample_turn, player_id=player_ids[0])
    session_b = _session_for_player(sample_turn, player_id=player_ids[1])
    scheduler.pause_globally(scope)
    registration_a = scheduler.enqueue_tier_ladder(session_a, stream_token=stream_token)
    registration_b = scheduler.enqueue_tier_ladder(session_b, stream_token=stream_token)
    # Paused runs are accepted like any other; the pause gate holds their tier_solve.
    accept_stream_bound(registration_a)
    accept_stream_bound(registration_b)
    run_a = get_row_run(session_a.run_id)
    run_b = get_row_run(session_b.run_id)
    assert run_a is not None and run_b is not None
    run_a.ladder = replace(run_a.ladder, ladder_state=PolicyLadderState(policy_steps=short_ladder))
    run_b.ladder = replace(run_b.ladder, ladder_state=PolicyLadderState(policy_steps=short_ladder))
    scheduler.resume_globally(scope)
    gate.set()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if len(execution_order) >= 4:
            break
        time.sleep(0.01)

    assert execution_order[:4] == [
        (player_ids[0], 0),
        (player_ids[1], 0),
        (player_ids[0], 1),
        (player_ids[1], 1),
    ]
