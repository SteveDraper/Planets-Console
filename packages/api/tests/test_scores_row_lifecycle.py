"""Contract tests for scores row-run lifecycle (detach / cancel / retire).

Asserts shell identity, drain/resolution, and whether the run's save may still
write under its ladder claim.
"""

from __future__ import annotations

from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.scores.row_lifecycle import apply_scores_row_lifecycle
from api.analytics.scores.tier_row_run_registry import (
    ClaimPrecedence,
    get_row_run,
    get_row_run_phase,
    new_tier_row_run,
    register_row_run,
    reset_tier_row_run_registry_for_tests,
)
from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.row_run_lifecycle import RowLifecycleOp, RowRunPhase
from api.streaming.table_stream.row_stream_resolution import RowStreamResolutionState
from api.streaming.table_stream.row_stream_resolution_registry import (
    get_stream_resolution,
    reset_stream_resolution_registry_for_tests,
)

from tests.inference_observation_helpers import reported_row_observation
from tests.scores_ladder_helpers import may_still_save, stamp_run_ladder


def _session(sample_turn) -> InferenceRowStreamSession:
    score = sample_turn.scores[0]
    return InferenceRowStreamSession(
        player_id=score.ownerid,
        observation=reported_row_observation(score, sample_turn),
        turn=sample_turn,
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )


def test_apply_scores_row_lifecycle_cancel(sample_turn) -> None:
    reset_tier_row_run_registry_for_tests()
    reset_stream_resolution_registry_for_tests()
    try:
        run = new_tier_row_run(_session(sample_turn))
        register_row_run(run, precedence=ClaimPrecedence.STREAM)
        stamp = stamp_run_ladder(run)
        assert not run.session.cancel_token.is_cancelled()

        apply_scores_row_lifecycle(RowLifecycleOp.CANCEL, run.run_id)

        assert get_row_run(run.run_id) is None
        assert get_row_run_phase(run.run_id) is None
        assert not may_still_save(run.session, stamp)
        assert run.session.cancel_token.is_cancelled()
        resolution = get_stream_resolution(run.run_id)
        assert resolution is not None
        assert resolution.state is RowStreamResolutionState.CANCELED
        assert stream_drain.is_closed(run.run_id)
    finally:
        reset_tier_row_run_registry_for_tests()
        reset_stream_resolution_registry_for_tests()


def test_apply_scores_row_lifecycle_detach(sample_turn) -> None:
    reset_tier_row_run_registry_for_tests()
    reset_stream_resolution_registry_for_tests()
    try:
        run = new_tier_row_run(_session(sample_turn))
        register_row_run(run, precedence=ClaimPrecedence.STREAM)
        stamp = stamp_run_ladder(run)

        apply_scores_row_lifecycle(RowLifecycleOp.DETACH, run.run_id)

        assert get_row_run(run.run_id) is run
        assert get_row_run_phase(run.run_id) is RowRunPhase.DETACHED
        assert may_still_save(run.session, stamp)
        assert not run.session.cancel_token.is_cancelled()
        assert get_stream_resolution(run.run_id) is None
        assert not stream_drain.is_closed(run.run_id)
    finally:
        reset_tier_row_run_registry_for_tests()
        reset_stream_resolution_registry_for_tests()


def test_apply_scores_row_lifecycle_retire(sample_turn) -> None:
    reset_tier_row_run_registry_for_tests()
    reset_stream_resolution_registry_for_tests()
    try:
        run = new_tier_row_run(_session(sample_turn))
        register_row_run(run, precedence=ClaimPrecedence.STREAM)
        stamp = stamp_run_ladder(run)
        apply_scores_row_lifecycle(RowLifecycleOp.DETACH, run.run_id)

        apply_scores_row_lifecycle(RowLifecycleOp.RETIRE, run.run_id)

        assert get_row_run(run.run_id) is None
        assert not may_still_save(run.session, stamp)
        assert not run.session.cancel_token.is_cancelled()
    finally:
        reset_tier_row_run_registry_for_tests()
        reset_stream_resolution_registry_for_tests()
