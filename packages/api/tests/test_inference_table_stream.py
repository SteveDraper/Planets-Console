"""Tests for the multiplexed scoreboard inference table stream."""

from __future__ import annotations

import json

from api.analytics.military_score_inference.inference_scheduler import (
    reset_inference_row_scheduler_for_tests,
)
from api.analytics.military_score_inference.inference_stream_rows import (
    ScheduledInferenceRow,
    iter_scores_table_inference_events,
    tag_inference_stream_event,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.models import InferenceResult
from api.analytics.military_score_inference.row_complete_factory import row_complete_with_summary
from api.analytics.military_score_inference.search_effort import DEFAULT_SEARCH_EFFORT_LEVEL
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.scores.tier_row_run_registry import get_row_run, get_row_run_phase
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.orchestrator import ComputeNodeRun
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.streaming.table_stream import drain_available_multiplex_events
from api.streaming.table_stream.row_run_admission import RowRunPhase
from api.transport.inference_stream import (
    stream_inference_ndjson,
)

from tests.inference_observation_helpers import reported_row_observation
from tests.scores_ladder_helpers import stamp_run_ladder
from tests.table_stream_multiplex_helpers import SCORES_WIRE_ARGUMENTS, read_until_drains_close


def _session_for_player(sample_turn, *, player_id: int) -> InferenceRowStreamSession:
    score = next(row for row in sample_turn.scores if row.ownerid == player_id)
    return InferenceRowStreamSession(
        player_id=player_id,
        observation=reported_row_observation(score, sample_turn),
        turn=sample_turn,
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )


def _wire_complete_event(*, summary: str) -> dict[str, object]:
    return {
        "type": "complete",
        "status": STATUS_EXACT,
        "summary": summary,
        "solutionCount": 1,
        "isComplete": True,
    }


def test_table_stream_emits_global_pause_snapshot_on_connect(sample_turn):
    reset_inference_row_scheduler_for_tests()
    stream = iter_scores_table_inference_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    assert next(stream) == {"type": "globalPause", "paused": False}
    stream.close()


def test_table_stream_reconnect_preempts_active_scope(sample_turn):
    reset_inference_row_scheduler_for_tests()
    active_stream = iter_scores_table_inference_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    assert next(active_stream) == {"type": "globalPause", "paused": False}

    replacement = iter_scores_table_inference_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    assert next(replacement) == {"type": "globalPause", "paused": False}

    active_stream.close()
    replacement.close()


def test_table_stream_reconnect_via_ndjson_transport(sample_turn):
    reset_inference_row_scheduler_for_tests()
    active_stream = iter_scores_table_inference_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    next(active_stream)

    def replacement_loader():
        yield from iter_scores_table_inference_events(
            sample_turn,
            (),
            reload_host_turn=lambda: sample_turn,
            game_id=628580,
            perspective=1,
            search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
        )

    lines = list(stream_inference_ndjson(replacement_loader))
    active_stream.close()

    assert len(lines) >= 1
    assert json.loads(lines[0]) == {"type": "globalPause", "paused": False}


def test_a_same_scope_reconnect_leaves_in_flight_rows_to_the_old_streams_end(
    sample_turn, make_inference_scheduler
):
    reset_inference_row_scheduler_for_tests()
    scheduler = make_inference_scheduler(worker_count=0)
    scope = InferenceStreamScope(
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )
    stream_token = scheduler.begin_scope(scope)
    sessions = [
        _session_for_player(sample_turn, player_id=row.ownerid) for row in sample_turn.scores[:2]
    ]
    for session in sessions:
        scheduler.enqueue_tier_ladder(session, stream_token=stream_token)

    replacement = iter_scores_table_inference_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        scheduler=scheduler,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    assert next(replacement) == {"type": "globalPause", "paused": False}
    replacement.close()

    assert not scheduler.owns_table_stream(stream_token)
    for session in sessions:
        assert get_row_run_phase(session.run_id) is RowRunPhase.REGISTERED

    for session in sessions:
        stamp_run_ladder(get_row_run(session.run_id))
    scheduler.detach_inference_stream(scope, stream_token=stream_token)
    for session in sessions:
        # Detach must not cancel solve tokens (persist may still write).
        assert not session.cancel_token.is_cancelled()
        assert session.run_id not in scheduler._runs
        assert get_row_run_phase(session.run_id) is RowRunPhase.DETACHED


def test_tag_inference_stream_event_adds_player_id_except_global_pause():
    tagged = tag_inference_stream_event(
        _wire_complete_event(summary="done"),
        player_id=3,
    )
    assert tagged["playerId"] == 3
    assert "runId" not in tagged
    assert (
        tag_inference_stream_event(
            _wire_complete_event(summary="done"),
            player_id=3,
            run_id="run-a",
        )["runId"]
        == "run-a"
    )
    assert tag_inference_stream_event({"type": "globalPause", "paused": True}, player_id=3) == {
        "type": "globalPause",
        "paused": True,
    }


def test_drain_available_multiplex_events_returns_queued_events_without_blocking(sample_turn):
    player_ids = [row.ownerid for row in sample_turn.scores[:2]]
    rows = []
    for player_id in player_ids:
        session = _session_for_player(sample_turn, player_id=player_id)
        session.event_queue.put(
            row_complete_with_summary(
                InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}),
                summary=f"Player {player_id} ok",
            )
        )
        rows.append(ScheduledInferenceRow(player_id=player_id, session=session))

    events = list(drain_available_multiplex_events((rows[0],), **SCORES_WIRE_ARGUMENTS))
    assert len(events) == 1
    assert events[0]["playerId"] == player_ids[0]


def test_a_scores_readmits_admission_wire_precedes_its_queued_complete(sample_turn):
    """The admission wire reaches pending only once the run's complete has been taken."""
    player_id = sample_turn.scores[0].ownerid
    session = _session_for_player(sample_turn, player_id=player_id)
    session.event_queue.put(
        row_complete_with_summary(
            InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}), summary="ok"
        )
    )
    admission_wire = {"type": "no_stored_row", "playerId": player_id}
    pending_reads = iter([[], [admission_wire]])

    events = read_until_drains_close(
        (ScheduledInferenceRow(player_id=player_id, session=session),),
        pending_events_provider=lambda: next(pending_reads, []),
        **SCORES_WIRE_ARGUMENTS,
    )

    assert [event["type"] for event in events] == ["no_stored_row", "complete"]


def test_multiplexed_events_include_player_id_tags(sample_turn):
    player_ids = [row.ownerid for row in sample_turn.scores[:2]]
    rows = []
    for player_id in player_ids:
        session = _session_for_player(sample_turn, player_id=player_id)
        session.event_queue.put(
            row_complete_with_summary(
                InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}),
                summary=f"Player {player_id} ok",
            )
        )
        rows.append(ScheduledInferenceRow(player_id=player_id, session=session))

    events = read_until_drains_close(tuple(rows), **SCORES_WIRE_ARGUMENTS)
    complete_player_ids = {
        event["playerId"]
        for event in events
        if event.get("type") == "complete" and isinstance(event.get("playerId"), int)
    }
    assert complete_player_ids == set(player_ids)


def test_cancel_run_clears_gated_orchestrator_continuation(
    make_inference_scheduler, sample_turn, monkeypatch
):
    reset_inference_row_scheduler_for_tests()
    scheduler = make_inference_scheduler(worker_count=0)
    scope = InferenceStreamScope(
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )
    stream_token = scheduler.begin_scope(scope)
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[0].ownerid)
    other_session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)
    scheduler.enqueue_tier_ladder(session, stream_token=stream_token)
    scheduler.enqueue_tier_ladder(other_session, stream_token=stream_token)
    scheduler.pause_globally(scope)

    session_root_scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=session.game_id,
        perspective=session.perspective,
        turn=session.turn_number,
        player_id=session.player_id,
    )
    other_root_scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=other_session.game_id,
        perspective=other_session.perspective,
        turn=other_session.turn_number,
        player_id=other_session.player_id,
    )
    gate_held_nodes = {
        session_root_scope: ComputeNodeRun(
            scope=session_root_scope,
            dependency_scopes=(),
            state="ready",
            step_index=1,
            profile_step_index=1,
            submission_open=SubmissionOpen(),
        ),
        other_root_scope: ComputeNodeRun(
            scope=other_root_scope,
            dependency_scopes=(),
            state="ready",
            step_index=0,
            profile_step_index=1,
            submission_open=SubmissionOpen(),
        ),
    }

    class GateOrchestrator:
        """The orchestrator the pause gate is registered on; held counts read it."""

        def peek_ready_step_indexes(self, scopes: tuple) -> dict:
            return {
                scope: node.step_index
                for scope, node in gate_held_nodes.items()
                if scope in scopes and node.state == "ready"
            }

    gate_orchestrator = GateOrchestrator()
    monkeypatch.setattr(
        scheduler._orchestrator_attachment,
        "registered_orchestrator",
        lambda: gate_orchestrator,
    )

    assert scheduler.global_pause_status(scope)["heldContinuationCount"] == 1

    scheduler.cancel_run(session.run_id)

    assert session.cancel_token.is_cancelled() is True
    assert session.run_id not in scheduler._runs
    assert other_session.run_id in scheduler._runs
    status = scheduler.global_pause_status(scope)
    assert status["heldContinuationCount"] == 0
