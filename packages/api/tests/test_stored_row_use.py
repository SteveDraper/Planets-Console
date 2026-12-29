"""What a run does with a stored scoreboard row: await its walk, improve it, or show it."""

from __future__ import annotations

import pytest
from api.analytics.military_score_inference.search_effort import RowSearchEffort
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.military_score_inference.stored_row_use import StoredRowUse, stored_row_use
from api.models.search_effort_level import SearchEffortLevel
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api_test_support.export_chain_test_fixtures import enable_backfill_earlier_turns

from tests.off_mode_catch_up_helpers import context_at_turn
from tests.scores_exports_helpers import inference_target_player_id

HOST_TURN = 40
FAST, BALANCED, THOROUGH = SearchEffortLevel
CUT_OFF = RowSearchEffort(BALANCED, is_cut_off=True)
FINISHED = RowSearchEffort(BALANCED, is_cut_off=False)
AWAIT_WALK, IMPROVE, SHOW = StoredRowUse


def _use(
    sample_turn,
    effort: RowSearchEffort,
    level: SearchEffortLevel | None,
    *,
    is_backfill_on: bool,
    has_context: bool = True,
) -> StoredRowUse:
    """The use of a row whose prior turn has no fleet, so it awaits its walk with Backfill on."""
    host, ctx = context_at_turn(sample_turn, HOST_TURN)
    if is_backfill_on:
        enable_backfill_earlier_turns(ctx)
    stored = PersistedInferenceRow(
        status=STATUS_EXACT,
        summary="stored",
        solution_count=0,
        is_complete=True,
        solutions=[],
        search_effort=effort,
    )
    return stored_row_use(
        stored,
        level,
        ctx if has_context else None,
        host,
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        player_id=inference_target_player_id(host),
    )


@pytest.mark.parametrize(
    ("effort", "level", "is_backfill_on", "use"),
    [
        pytest.param(CUT_OFF, THOROUGH, False, IMPROVE, id="cut-off-below-the-level"),
        pytest.param(CUT_OFF, BALANCED, False, SHOW, id="cut-off-at-the-level"),
        pytest.param(CUT_OFF, FAST, False, SHOW, id="cut-off-above-the-level"),
        pytest.param(FINISHED, THOROUGH, False, SHOW, id="finished"),
        pytest.param(FINISHED, THOROUGH, True, AWAIT_WALK, id="finished-awaiting-its-walk"),
        pytest.param(CUT_OFF, THOROUGH, True, AWAIT_WALK, id="the-walk-comes-before-improving"),
        pytest.param(CUT_OFF, None, False, SHOW, id="no-level"),
        pytest.param(CUT_OFF, None, True, AWAIT_WALK, id="no-level-awaiting-its-walk"),
    ],
)
def test_a_stored_row_awaits_its_walk_else_is_improved_else_is_shown(
    sample_turn, effort, level, is_backfill_on, use
) -> None:
    assert _use(sample_turn, effort, level, is_backfill_on=is_backfill_on) is use


@pytest.mark.parametrize(("effort", "use"), [(CUT_OFF, IMPROVE), (FINISHED, SHOW)])
def test_without_a_context_a_stored_row_never_awaits_a_walk(sample_turn, effort, use) -> None:
    assert _use(sample_turn, effort, THOROUGH, is_backfill_on=True, has_context=False) is use
