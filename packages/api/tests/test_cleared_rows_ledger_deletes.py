"""Fleet ledgers made stale by removing scores rows outside the services."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.models.game import GameSettings
from api.services.evidence_bump import (
    StaleLedgers,
    ledger_deletes_for_cleared_rows,
    ledger_deletes_from_earliest_row,
)
from api.services.player_scores_row_sweep import RowsSuperseded, ScoresRowLocation
from api_test_support.export_chain_test_fixtures import fixed_turn_settings

GAME_ID = 691384
PERSPECTIVE = 5
OTHER_PERSPECTIVE = 2
PLAYER_ID = 8
OTHER_PLAYER_ID = 9
FIRST_RELIABLE_TURN = 5

# perspective -> player -> stored ledger turns
STORED_LEDGERS: dict[int, dict[int, frozenset[int]]] = {
    PERSPECTIVE: {
        PLAYER_ID: frozenset(range(2, 13)),
        OTHER_PLAYER_ID: frozenset(range(2, 13)),
    },
    OTHER_PERSPECTIVE: {PLAYER_ID: frozenset({9, 10})},
}


def _stored_ledger_turns_from(game_id: int, perspective: int, turn: int, /):
    assert game_id == GAME_ID
    by_player = STORED_LEDGERS.get(perspective, {})
    return {
        player_id: frozenset(t for t in turns if t >= turn)
        for player_id, turns in by_player.items()
        if any(t >= turn for t in turns)
    }


def _report(*rows: tuple[int, int, int]) -> RowsSuperseded:
    """The report naming each (perspective, host turn, player) row."""
    return RowsSuperseded.from_listing(GAME_ID, (ScoresRowLocation(*row) for row in rows))


@pytest.fixture
def unaccelerated(sample_turn) -> GameSettings:
    return replace(sample_turn.settings, acceleratedturns=0)


@pytest.fixture
def accelerated(sample_turn) -> GameSettings:
    return replace(sample_turn.settings, acceleratedturns=FIRST_RELIABLE_TURN)


def test_a_cleared_player_loses_its_ledgers_from_its_earliest_cleared_turn_on():
    report = _report((PERSPECTIVE, 11, PLAYER_ID), (PERSPECTIVE, 3, PLAYER_ID))

    assert ledger_deletes_from_earliest_row(report, _stored_ledger_turns_from) == (
        StaleLedgers(perspective=PERSPECTIVE, player_id=PLAYER_ID, turns=frozenset(range(3, 13))),
    )


def test_players_and_perspectives_without_cleared_rows_keep_their_ledgers():
    report = _report((OTHER_PERSPECTIVE, 10, PLAYER_ID))

    assert ledger_deletes_from_earliest_row(report, _stored_ledger_turns_from) == (
        StaleLedgers(perspective=OTHER_PERSPECTIVE, player_id=PLAYER_ID, turns=frozenset({10})),
    )


def test_a_cleared_player_with_no_stored_ledger_from_there_names_nothing():
    report = _report((OTHER_PERSPECTIVE, 11, PLAYER_ID))

    assert ledger_deletes_from_earliest_row(report, _stored_ledger_turns_from) == ()


def test_cleared_rows_in_an_unaccelerated_game_name_only_the_later_turn_ledgers(unaccelerated):
    report = _report((PERSPECTIVE, 3, PLAYER_ID))

    assert ledger_deletes_for_cleared_rows(
        report, fixed_turn_settings(unaccelerated), _stored_ledger_turns_from
    ) == (
        StaleLedgers(perspective=PERSPECTIVE, player_id=PLAYER_ID, turns=frozenset(range(3, 13))),
    )


def test_clearing_row_n_names_the_backfill_turns_and_the_later_turns_once(accelerated):
    report = _report((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))

    assert ledger_deletes_for_cleared_rows(
        report, fixed_turn_settings(accelerated), _stored_ledger_turns_from
    ) == (
        StaleLedgers(perspective=PERSPECTIVE, player_id=PLAYER_ID, turns=frozenset(range(2, 13))),
    )
