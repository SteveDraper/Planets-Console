"""Tests for accelerated-segment streaming solution admission."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest
from api.analytics.military_score_inference.hull_catalog_mask import ResolvedHullCatalogMask
from api.analytics.military_score_inference.inference_admission import (
    admission_skip_for_status,
)
from api.analytics.military_score_inference.inference_api_payload import (
    STATUS_NO_PRIOR_TURN,
)
from api.analytics.military_score_inference.inference_row_runner import (
    InferenceTierJobCallbacks,
    TierJobContinue,
    run_inference_tier_job,
    stream_row_search_effort_allowance,
)
from api.analytics.military_score_inference.inference_stream_domain_events import (
    HeldSolutionsUpdated,
    RowComplete,
)
from api.analytics.military_score_inference.inference_stream_orchestration import (
    InferenceStreamOrchestration,
    new_ladder_state,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.models import (
    InferenceResult,
    InferenceSolution,
    InferenceSolutionAction,
)
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.scores.tier_row_run_registry import new_tier_row_run
from api.concepts.accelerated_scoreboard_split import REPORTED_HOST_TURN_SEGMENT_ID
from api.models.game import TurnInfo
from api.models.player import Score
from api.transport.inference_stream_wire import (
    domain_event_to_wire_events,
    row_complete_to_complete_wire_event,
)

from tests.accelerated_segment_helpers import (
    TWO_SEGMENTS,
    accelerated_split_orchestration,
    finished_row_complete,
    solved_segment,
    window_backfill_orchestration,
)
from tests.inference_observation_helpers import reported_row_observation

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


def test_new_ladder_state_uses_full_k_per_segment() -> None:
    assert new_ladder_state().resolved_max_solutions == 20


def test_new_ladder_state_builds_hopeless_facts_from_session(sample_turn) -> None:
    score = sample_turn.scores[0]
    session = InferenceRowStreamSession(
        player_id=score.ownerid,
        observation=reported_row_observation(score, sample_turn),
        turn=sample_turn,
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )
    state = new_ladder_state(session)
    assert state.hopeless_context is not None
    assert state.hopeless_context.planet_delta == score.planetchange
    assert state.hopeless_context.starbase_delta == score.starbasechange


WINDOW_SEGMENT_INDEX, REPORTED_SEGMENT_INDEX = range(len(TWO_SEGMENTS))

# A split row shows the reported host turn; a backfill row shows the window.
ROW_WHILE_ITS_OWN_SEGMENT_SOLVES = [
    pytest.param(accelerated_split_orchestration, REPORTED_SEGMENT_INDEX, id="split-reported"),
    pytest.param(window_backfill_orchestration, WINDOW_SEGMENT_INDEX, id="backfill-window"),
]
ROW_WHILE_ANOTHER_SEGMENT_SOLVES = [
    pytest.param(accelerated_split_orchestration, WINDOW_SEGMENT_INDEX, id="split-window"),
    pytest.param(window_backfill_orchestration, REPORTED_SEGMENT_INDEX, id="backfill-reported"),
]


def _orchestration_at_segment(
    build_orchestration: Callable[[TurnInfo, Score], InferenceStreamOrchestration],
    segment_index: int,
    turn: TurnInfo,
) -> InferenceStreamOrchestration:
    orchestration = build_orchestration(turn, turn.scores[0])
    orchestration.current_segment_index = segment_index
    return orchestration


@pytest.mark.parametrize(("build_orchestration", "segment_index"), ROW_WHILE_ITS_OWN_SEGMENT_SOLVES)
def test_should_emit_streaming_solutions_while_the_rows_own_segment_solves(
    sample_turn, build_orchestration, segment_index
) -> None:
    orchestration = _orchestration_at_segment(build_orchestration, segment_index, sample_turn)

    assert orchestration.should_emit_streaming_solutions() is True


@pytest.mark.parametrize(("build_orchestration", "segment_index"), ROW_WHILE_ANOTHER_SEGMENT_SOLVES)
def test_should_not_emit_streaming_solutions_while_another_segment_solves(
    sample_turn, build_orchestration, segment_index
) -> None:
    orchestration = _orchestration_at_segment(build_orchestration, segment_index, sample_turn)

    assert orchestration.should_emit_streaming_solutions() is False


def test_should_not_emit_streaming_solutions_once_every_segment_is_solved(sample_turn) -> None:
    orchestration = _orchestration_at_segment(
        window_backfill_orchestration, len(TWO_SEGMENTS), sample_turn
    )

    assert orchestration.should_emit_streaming_solutions() is False


def _admit_one_solution_during_a_tier(
    sample_turn,
    monkeypatch,
    orchestration: InferenceStreamOrchestration,
) -> tuple[InferenceRowStreamSession, list[InferenceRowStreamSession]]:
    """Run one accelerated tier through the scheduler's callbacks; the solve admits one solution.

    Returns the row's session and the sessions whose inference evidence was announced.
    """
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
    from api.analytics.scores.tier_row_run_registry import get_row_run, get_tier_callbacks

    announced_sessions: list[InferenceRowStreamSession] = []
    scheduler = InferenceRowScheduler(
        worker_count=0, on_held_solutions_updated=announced_sessions.append
    )
    scheduler.begin_scope(
        InferenceStreamScope(
            game_id=628580,
            perspective=1,
            turn_number=sample_turn.settings.turn,
        )
    )
    score = sample_turn.scores[0]
    session = InferenceRowStreamSession(
        player_id=score.ownerid,
        observation=reported_row_observation(score, sample_turn),
        turn=sample_turn,
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )
    scheduler.enqueue_tier_ladder(session, orchestration=orchestration)
    run = get_row_run(session.run_id)
    assert run is not None
    run.ladder = replace(run.ladder, ladder_state=new_ladder_state())

    solution = InferenceSolution(
        objective_value=20,
        actions=(InferenceSolutionAction(action_id="action_a", label="Action A", count=1),),
    )

    def fake_solve_catalog(
        _observation,
        _catalog,
        *,
        race_id=None,
        max_solutions,
        solve_clip,
        military_score_window=None,
        pins=None,
        cancel_token=None,
        on_solution=None,
        seed_no_good_solutions=(),
        **_budget,
    ):
        del race_id, max_solutions, solve_clip, military_score_window
        del pins, cancel_token, seed_no_good_solutions
        if on_solution is not None:
            on_solution(solution)
        from api.analytics.military_score_inference.actions import build_inference_problem

        problem = build_inference_problem(_observation, _catalog, max_solutions=1)
        return (
            InferenceResult(
                status=STATUS_EXACT,
                solutions=(solution,),
                diagnostics={},
            ),
            problem,
        )

    monkeypatch.setattr(
        "api.analytics.military_score_inference.policy_ladder_tier_step._solve_seed_progression",
        lambda *args, **kwargs: (None, None),
    )
    monkeypatch.setattr(
        "api.analytics.military_score_inference.policy_ladder_tier_step._solve_catalog",
        fake_solve_catalog,
    )

    callbacks = get_tier_callbacks(session.run_id)
    assert callbacks is not None
    run_inference_tier_job(run, callbacks)
    return session, announced_sessions


def _queued_held_solutions(session: InferenceRowStreamSession) -> list[HeldSolutionsUpdated]:
    held: list[HeldSolutionsUpdated] = []
    while not session.event_queue.empty():
        event = session.event_queue.get_nowait()
        if isinstance(event, HeldSolutionsUpdated):
            held.append(event)
    return held


@pytest.mark.parametrize(("build_orchestration", "segment_index"), ROW_WHILE_ANOTHER_SEGMENT_SOLVES)
def test_an_admission_in_another_segment_streams_and_announces_nothing(
    sample_turn, monkeypatch, build_orchestration, segment_index
) -> None:
    session, announced_sessions = _admit_one_solution_during_a_tier(
        sample_turn,
        monkeypatch,
        _orchestration_at_segment(build_orchestration, segment_index, sample_turn),
    )

    assert _queued_held_solutions(session) == []
    assert announced_sessions == []


@pytest.mark.parametrize(("build_orchestration", "segment_index"), ROW_WHILE_ITS_OWN_SEGMENT_SOLVES)
def test_an_admission_in_the_rows_own_segment_streams_and_announces_its_held_solutions(
    sample_turn, monkeypatch, build_orchestration, segment_index
) -> None:
    orchestration = _orchestration_at_segment(build_orchestration, segment_index, sample_turn)
    session, announced_sessions = _admit_one_solution_during_a_tier(
        sample_turn, monkeypatch, orchestration
    )

    held = _queued_held_solutions(session)
    assert len(held) == 1
    assert announced_sessions == [session]
    event = held[0]
    row_segment = TWO_SEGMENTS[segment_index]
    assert event.observation.player_id == orchestration.current_observation().player_id
    assert event.observation.military_delta_2x == row_segment.military_delta_2x
    assert event.observation.scoreboard_delta_source == "accelerated_segment"
    assert event.segment_id == row_segment.segment_id

    wire_events = domain_event_to_wire_events(
        event,
        observation=session.observation,
        turn=sample_turn,
    )
    wire = wire_events[0]
    assert wire["segmentId"] == row_segment.segment_id
    assert "isTargetSegment" not in wire


def test_run_inference_tier_job_uses_stream_tier_time_budget(sample_turn, monkeypatch) -> None:
    orchestration = accelerated_split_orchestration(sample_turn, sample_turn.scores[0])
    score = sample_turn.scores[0]
    session = InferenceRowStreamSession(
        player_id=score.ownerid,
        observation=reported_row_observation(score, sample_turn),
        turn=sample_turn,
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )
    run = new_tier_row_run(session)
    run.ladder = replace(run.ladder, orchestration=orchestration)
    run.ladder = replace(run.ladder, ladder_state=new_ladder_state())

    captured: list[float | None] = []

    def fake_tier_step(
        state,
        observation,
        turn,
        *,
        prior_fleet,
        time_limit_seconds=None,
        cancel_token=None,
        on_admitted=None,
        search_effort_allowance=None,
        hang_fuse_seconds=None,
    ) -> None:
        del state, observation, turn, time_limit_seconds, cancel_token, on_admitted
        del prior_fleet, hang_fuse_seconds
        captured.append(search_effort_allowance)
        run.ladder.ladder_state.ladder_complete = True

    monkeypatch.setattr(
        "api.analytics.military_score_inference.inference_row_runner.run_policy_ladder_tier_step",
        fake_tier_step,
    )

    callbacks = InferenceTierJobCallbacks(
        emit_tier_started_progress=lambda: None,
        emit_progress=lambda: None,
        emit_held_solutions=lambda: None,
    )
    run_inference_tier_job(run, callbacks)

    assert captured == [stream_row_search_effort_allowance()]


def _hull_mask(*hull_ids: int) -> ResolvedHullCatalogMask:
    enabled = frozenset(hull_ids)
    return ResolvedHullCatalogMask(
        race_id=0,
        race_name="test",
        master_hull_ids=enabled,
        default_enabled_hull_ids=enabled,
        user_enabled_hull_ids=enabled,
    )


@pytest.mark.parametrize("ladder_mask", [_hull_mask(1, 2), None])
def test_segment_continuation_keeps_the_ladder_state_mask_and_scores_epoch(
    sample_turn, monkeypatch, ladder_mask
) -> None:
    orchestration = accelerated_split_orchestration(sample_turn, sample_turn.scores[0])
    score = sample_turn.scores[0]
    session = InferenceRowStreamSession(
        player_id=score.ownerid,
        observation=reported_row_observation(score, sample_turn),
        turn=sample_turn,
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
        resolved_mask=ladder_mask,
    )
    run = new_tier_row_run(session)
    run.ladder = replace(
        run.ladder,
        orchestration=orchestration,
        ladder_state=new_ladder_state(session),
        scores_epoch=5,
    )

    def fake_tier_step(state, *_args, **_kwargs) -> None:
        session.resolved_mask = _hull_mask(3)
        state.ladder_complete = True

    monkeypatch.setattr(
        "api.analytics.military_score_inference.inference_row_runner.run_policy_ladder_tier_step",
        fake_tier_step,
    )

    outcome = run_inference_tier_job(
        run,
        InferenceTierJobCallbacks(
            emit_tier_started_progress=lambda: None,
            emit_progress=lambda: None,
            emit_held_solutions=lambda: None,
        ),
    )

    assert isinstance(outcome, TierJobContinue)
    assert run.ladder.ladder_state.resolved_mask is ladder_mask
    assert run.ladder.scores_epoch == 5


def test_accelerated_backfill_unavailable_stream_skip_has_no_diagnostics(sample_turn) -> None:
    score = next(row for row in sample_turn.scores if row.ownerid != sample_turn.player.id)
    _window, reported = TWO_SEGMENTS
    complete = finished_row_complete(
        window_backfill_orchestration(sample_turn, score),
        solved_segment(
            reported, InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={})
        ),
    )
    skip = admission_skip_for_status(STATUS_NO_PRIOR_TURN)
    assert complete.wire_payload.status == skip.status
    assert complete.wire_payload.summary == skip.summary
    assert complete.wire_payload.diagnostics is None
    event = row_complete_to_complete_wire_event(complete)
    assert "diagnostics" not in event


def test_finish_ladder_segment_returns_the_row_complete_only_on_the_last_segment(
    sample_turn,
) -> None:
    orchestration = accelerated_split_orchestration(sample_turn, sample_turn.scores[0])

    first = orchestration.finish_ladder_segment(
        new_ladder_state(), orchestration.current_observation(), sample_turn
    )
    assert first is None
    assert orchestration.current_segment().segment_id == REPORTED_HOST_TURN_SEGMENT_ID

    last = orchestration.finish_ladder_segment(
        new_ladder_state(), orchestration.current_observation(), sample_turn
    )
    assert isinstance(last, RowComplete)
    assert orchestration.current_segment() is None
