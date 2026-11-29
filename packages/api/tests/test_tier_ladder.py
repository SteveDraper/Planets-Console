"""A tier ladder's segment orchestration and the scores epoch its content is computed for."""

from __future__ import annotations

from api.analytics.military_score_inference.tier_ladder import LadderRebuild, rebuild_tier_ladder
from api.analytics.scores.tier_row_run_registry import new_tier_row_run

from tests.accelerated_segment_helpers import accelerated_split_orchestration
from tests.scores_exports_helpers import inference_target_player_id
from tests.scores_ladder_helpers import ladder_session


def test_the_ladder_a_run_registers_with_was_never_claimed(sample_turn):
    run = new_tier_row_run(ladder_session(sample_turn, inference_target_player_id(sample_turn)))

    assert run.ladder.scores_epoch is None
    assert run.ladder.serves_scores_epoch(0) is False


def test_a_rebuild_records_its_scores_epoch(sample_turn):
    session = ladder_session(sample_turn, inference_target_player_id(sample_turn))
    placeholder = new_tier_row_run(session).ladder

    rebuilt = rebuild_tier_ladder(
        session, placeholder, LadderRebuild(user_override=None, scores_epoch=4)
    )

    assert rebuilt.scores_epoch == 4
    assert rebuilt.serves_scores_epoch(4) is True
    assert rebuilt.serves_scores_epoch(5) is False


def test_a_restarted_orchestration_clears_progress_and_keeps_its_segments(sample_turn):
    orchestration = accelerated_split_orchestration(sample_turn, sample_turn.scores[0])
    orchestration.current_segment_index = 1
    orchestration.combined_time_limited = True
    orchestration.segment_solves.append(object())  # type: ignore[arg-type]
    orchestration.resolved_mask = object()  # type: ignore[assignment]

    restarted = orchestration.restarted()

    assert restarted is not orchestration
    assert restarted.current_segment_index == 0
    assert restarted.segment_solves == []
    assert restarted.combined_time_limited is False
    assert restarted.resolved_mask is None
    assert restarted.segments == orchestration.segments
    assert restarted.path is orchestration.path
    assert orchestration.current_segment_index == 1
