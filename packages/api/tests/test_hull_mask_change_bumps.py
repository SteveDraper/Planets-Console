"""Which perspectives a hull mask change bumps, and the bump loop's failure containment."""

from __future__ import annotations

import pytest
from api.analytics.fleet.fleet_table_stream_registry import get_fleet_table_stream_registry
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_registry import (
    get_inference_table_stream_registry,
)
from api.services.evidence_bump import player_game_live_walk_rows
from api.services.inference_invalidation_service import (
    InferenceInvalidationService,
    mask_change_bumps,
)
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import RowsSuperseded, ScoresRowLocation
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import NO_STORED_TURNS, SettingsOnlyTurnFacts

from tests.on_walk_live_helpers import attach_stream

GAME_ID = 10
PLAYER_ID = 4
OTHER_PLAYER_ID = 5
NOTHING_SWEPT = RowsSuperseded.empty(GAME_ID)


pytestmark = pytest.mark.usefixtures("no_live_streams")


def _open_scores_stream(game_id: int, perspective: int, turn: int, player_ids: list[int]) -> None:
    attach_stream(
        get_inference_table_stream_registry(),
        InferenceStreamScope(game_id, perspective, turn),
        None,
        None,
        player_ids,
    )


def _open_fleet_stream(perspective: int, turn: int) -> None:
    attach_stream(
        get_fleet_table_stream_registry(),
        FleetTableStreamScope(GAME_ID, perspective, turn),
        None,
        None,
        [PLAYER_ID],
    )


def _swept(*rows: tuple[int, int, int]) -> RowsSuperseded:
    """The sweep report naming each (perspective, host turn, player) row."""
    return RowsSuperseded.from_listing(GAME_ID, (ScoresRowLocation(*row) for row in rows))


def _bumps(deleted: RowsSuperseded, *, request_perspective: int = 1, request_turn: int = 9):
    return mask_change_bumps(
        deleted,
        player_game_live_walk_rows(GAME_ID, PLAYER_ID),
        player_id=PLAYER_ID,
        request_perspective=request_perspective,
        request_turn=request_turn,
    )


def test_each_perspective_with_swept_rows_bumps_from_its_earliest_swept_turn():
    deleted = _swept((2, 5, PLAYER_ID), (2, 8, PLAYER_ID), (3, 12, PLAYER_ID))

    assert _bumps(deleted) == {1: 9, 2: 5, 3: 12}


def test_swept_rows_of_another_player_bump_nothing():
    assert _bumps(_swept((2, 5, OTHER_PLAYER_ID))) == {1: 9}


def test_a_live_scoreboard_row_of_the_player_bumps_its_perspective_from_its_turn():
    _open_scores_stream(GAME_ID, 2, 7, [PLAYER_ID])
    _open_scores_stream(GAME_ID, 3, 6, [PLAYER_ID, OTHER_PLAYER_ID])

    assert _bumps(NOTHING_SWEPT) == {1: 9, 2: 7, 3: 6}


def test_a_live_scoreboard_row_lowers_the_swept_turn_and_a_live_fleet_row_does_not():
    _open_scores_stream(GAME_ID, 2, 6, [PLAYER_ID])
    _open_fleet_stream(2, 3)
    _open_fleet_stream(4, 3)

    assert _bumps(_swept((2, 8, PLAYER_ID))) == {1: 9, 2: 6}


def test_live_rows_of_another_player_or_game_bump_nothing():
    _open_scores_stream(GAME_ID, 2, 7, [OTHER_PLAYER_ID])
    _open_scores_stream(GAME_ID + 1, 3, 7, [PLAYER_ID])

    assert _bumps(NOTHING_SWEPT) == {1: 9}


def test_the_request_perspective_bumps_from_the_earlier_of_its_turn_and_its_swept_turns():
    assert _bumps(NOTHING_SWEPT, request_perspective=2, request_turn=6) == {2: 6}
    assert _bumps(
        _swept((2, 4, PLAYER_ID), (2, 7, PLAYER_ID)),
        request_perspective=2,
        request_turn=6,
    ) == {2: 4}


@pytest.mark.allows_contained_callback_errors
def test_every_bump_runs_after_a_failing_one_and_the_first_failure_is_raised(monkeypatch):
    invalidation = InferenceInvalidationService(
        InferenceRowPersistenceService(MemoryAssetBackend(initial={})),
        stored_turn_facts=SettingsOnlyTurnFacts(NO_STORED_TURNS),
    )
    bumped: list[tuple[int, int]] = []

    def bump(game_id, perspective, host_turn, player_id, *, durable):
        assert (game_id, player_id, durable) == (GAME_ID, PLAYER_ID, True)
        bumped.append((perspective, host_turn))
        if perspective != 2:
            raise RuntimeError(f"bump failed at perspective {perspective}")
        return set()

    monkeypatch.setattr(invalidation, "on_inference_evidence_updated", bump)

    with pytest.raises(RuntimeError, match="perspective 1"):
        invalidation.on_hull_mask_changed(
            GAME_ID,
            2,
            9,
            PLAYER_ID,
            deleted=_swept((1, 5, PLAYER_ID), (3, 7, PLAYER_ID)),
        )

    assert bumped == [(1, 5), (2, 9), (3, 7)]
