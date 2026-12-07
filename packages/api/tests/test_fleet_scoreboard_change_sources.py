"""Fleet consumers of scoreboard rows whose change columns are not known.

An ``UNKNOWN`` row has no usable prior row; a ``JOINED`` row is a late joiner's first
row. Neither reports builds. A late joiner seeds its homeworld starting inventory,
and both contribute their current ship total to the id bound.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.chain import ensure_fleet_baseline
from api.analytics.fleet.inferred_acquisition_ingest import (
    ingest_turn_inferred_acquisitions,
    is_homeworld_starting_inventory_event,
)
from api.analytics.fleet.scoreboard_counts import (
    compute_max_ship_id_bound,
    global_ship_count_at_synthetic_prior,
)
from api.analytics.fleet.scoreboard_placeholder_targets import scoreboard_placeholder_targets
from api.concepts.accelerated_scoreboard import (
    HomeworldSeedCounts,
    homeworld_seed_counts,
    starting_scoreboard_snapshot,
)
from api.concepts.accelerated_scoreboard_split import FirstReliableRowChangesUnknownError
from api.concepts.scoreboard_deltas import ScoreboardRowChanges, scoreboard_row_changes
from api.models.game import TurnInfo
from api.models.player import Score, ScoreChangeSource
from api.services.stored_turn_info_reader import StoredTurnInfoReader
from api.storage.memory_asset import MemoryAssetBackend

from tests.fixtures.military_score_inference import (
    score_with_cleared_columns,
    turn_with_scoreboard,
)
from tests.fleet_fixtures import ledger_for_player
from tests.scoreboard_691384_fixtures import (
    GAME_ID,
    OMITTING_TURN,
    PERSPECTIVE,
    PRIOR_TURN,
    store_turn_691384,
)

NOT_KNOWN_SOURCES = [ScoreChangeSource.UNKNOWN, ScoreChangeSource.JOINED]


def _row(template: Score, *, ownerid: int, turn: int, source: ScoreChangeSource, **fields) -> Score:
    """A row with one warship and two freighters built this turn, unless ``fields`` differ."""
    columns = {
        "capitalships": 3,
        "shipchange": 1,
        "freighters": 4,
        "freighterchange": 2,
        "planets": 2,
        "planetchange": 0,
        "starbases": 1,
        "starbasechange": 0,
        "militaryscore": 3000,
        "militarychange": 500,
    }
    return score_with_cleared_columns(
        template, ownerid=ownerid, turn=turn, change_source=source, **{**columns, **fields}
    )


def _board(sample_turn: TurnInfo, turn_number: int, rows: list[Score], *, accelerated: int = 0):
    return turn_with_scoreboard(
        sample_turn, turn_number=turn_number, acceleratedturns=accelerated, scores=rows
    )


def _baseline_row(sample_turn: TurnInfo, *, ownerid: int, turn: int, source: ScoreChangeSource):
    """A row at the homeworld starting totals, with all six change columns at zero."""
    baseline = starting_scoreboard_snapshot(sample_turn.settings)
    return _row(
        sample_turn.scores[0],
        ownerid=ownerid,
        turn=turn,
        source=source,
        capitalships=baseline.capitalships,
        shipchange=0,
        freighters=baseline.freighters,
        freighterchange=0,
        planets=baseline.planets,
        starbases=baseline.starbases,
        militaryscore=baseline.militaryscore,
        militarychange=0,
    )


# --- scoreboard_placeholder_targets ------------------------------------------


def test_reported_row_builds_become_placeholder_targets(sample_turn) -> None:
    row = _row(sample_turn.scores[0], ownerid=7, turn=6, source=ScoreChangeSource.REPORTED)
    turn = _board(sample_turn, 6, [row])

    targets = scoreboard_placeholder_targets(row, turn)

    assert targets is not None
    assert sum(target.warship_delta for target in targets) == 1
    assert sum(target.freighter_delta for target in targets) == 2


@pytest.mark.parametrize("source", NOT_KNOWN_SOURCES)
def test_row_without_known_changes_has_no_placeholder_targets(sample_turn, source) -> None:
    row = _row(sample_turn.scores[0], ownerid=7, turn=6, source=source)
    turn = _board(sample_turn, 6, [row])

    assert scoreboard_placeholder_targets(row, turn) is None


# --- homeworld_seed_counts ---------------------------------------------------


def test_late_joiner_row_seeds_the_owner_starting_inventory(sample_turn) -> None:
    row = _baseline_row(sample_turn, ownerid=7, turn=6, source=ScoreChangeSource.JOINED)
    turn = _board(sample_turn, 6, [row])
    baseline = starting_scoreboard_snapshot(turn.settings)

    assert homeworld_seed_counts(row, turn) == HomeworldSeedCounts(
        freighters=baseline.freighters,
        warships=baseline.capitalships,
        sighting_fills_starting_freighter=True,
    )


def test_opening_reveal_row_of_an_owner_missing_from_the_roster_does_not_seed(
    sample_turn,
) -> None:
    roster_row = _baseline_row(sample_turn, ownerid=1, turn=2, source=ScoreChangeSource.REPORTED)
    stranger = _baseline_row(sample_turn, ownerid=99, turn=2, source=ScoreChangeSource.REPORTED)
    roster_board = _board(sample_turn, 2, [roster_row])
    turn = replace(roster_board, scores=[*roster_board.scores, stranger])
    assert all(player.id != 99 for player in turn.players)

    assert homeworld_seed_counts(stranger, turn) is None


@pytest.mark.parametrize("source", [ScoreChangeSource.UNKNOWN, ScoreChangeSource.REPORTED])
def test_other_rows_off_seed_turns_do_not_seed(sample_turn, source) -> None:
    row = _baseline_row(sample_turn, ownerid=7, turn=6, source=source)
    turn = _board(sample_turn, 6, [row])

    assert homeworld_seed_counts(row, turn) is None


# --- ship-id bounds ----------------------------------------------------------


@pytest.mark.parametrize("source", NOT_KNOWN_SOURCES)
def test_id_bound_takes_the_current_total_of_a_row_without_known_changes(
    sample_turn, source
) -> None:
    template = sample_turn.scores[0]
    known = _row(template, ownerid=7, turn=6, source=ScoreChangeSource.REPORTED, shipchange=-1)
    not_known = _row(template, ownerid=8, turn=6, source=source)
    turn = _board(sample_turn, 6, [known, not_known])

    # Known row: 7 ships now, net +1, builds 2 -> prior 6 plus builds 2.
    # Row without known changes: its current total of 7.
    assert compute_max_ship_id_bound(turn) == 8 + 7


def test_id_bound_sums_prior_plus_builds_on_reported_rows(sample_turn) -> None:
    template = sample_turn.scores[0]
    rows = [
        _row(template, ownerid=7, turn=6, source=ScoreChangeSource.REPORTED),
        _row(
            template,
            ownerid=8,
            turn=6,
            source=ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF,
            shipchange=-2,
            freighterchange=1,
        ),
    ]
    turn = _board(sample_turn, 6, rows)

    # Owner 7: 7 now, no losses -> 7. Owner 8: 7 now, net -1, builds 1 -> 9.
    assert compute_max_ship_id_bound(turn) == 7 + 9


def test_synthetic_prior_ship_count_subtracts_the_first_reliable_changes(sample_turn) -> None:
    row = _row(sample_turn.scores[0], ownerid=7, turn=3, source=ScoreChangeSource.REPORTED)
    turn = _board(sample_turn, 3, [row], accelerated=3)

    assert global_ship_count_at_synthetic_prior(turn) == (3 - 1) + (4 - 2)


@pytest.mark.parametrize("source", NOT_KNOWN_SOURCES)
def test_synthetic_prior_ship_count_refuses_unknown_first_reliable_changes(
    sample_turn, source
) -> None:
    row = _row(sample_turn.scores[0], ownerid=7, turn=3, source=source)
    turn = _board(sample_turn, 3, [row], accelerated=3)

    with pytest.raises(FirstReliableRowChangesUnknownError):
        global_ship_count_at_synthetic_prior(turn)


# --- 691384 turn 4 -----------------------------------------------------------


def _scoreboard_records(ledger, *, shell_turn: int):
    return [
        record
        for record in ledger.records
        if any(
            event.kind == "scoreboard_delta" and event.turn == shell_turn for event in record.events
        )
    ]


def test_691384_turn_4_read_from_storage_seeds_the_joiner_and_places_derived_builds() -> None:
    storage = MemoryAssetBackend(initial={})
    for turn_number in (PRIOR_TURN, OMITTING_TURN):
        store_turn_691384(storage, turn_number)
    turn_four = StoredTurnInfoReader(storage).get_turn_info(GAME_ID, PERSPECTIVE, OMITTING_TURN)
    snapshot = ensure_fleet_baseline(GAME_ID, PERSPECTIVE, turn_four)

    ingest_turn_inferred_acquisitions(snapshot, turn_four)

    rows = {score.ownerid: score for score in turn_four.scores}
    assert rows[4].change_source is ScoreChangeSource.JOINED
    assert rows[6].change_source is ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF
    assert scoreboard_row_changes(rows[6]) == ScoreboardRowChanges(
        ships=-1, freighters=0, planets=0, starbases=1, military=1501, priority_points=2
    )
    joiner_records = _scoreboard_records(ledger_for_player(snapshot, 4), shell_turn=4)
    assert len(joiner_records) == 1
    assert all(is_homeworld_starting_inventory_event(event) for event in joiner_records[0].events)
    assert joiner_records[0].events[0].payload["shipClass"] == "freighter"
    warship_builders = {
        score.ownerid
        for score in turn_four.scores
        if score.change_source is ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF and score.shipchange > 0
    }
    assert {1, 2, 3, 8, 9, 10, 11} <= warship_builders
    for owner in warship_builders:
        records = _scoreboard_records(ledger_for_player(snapshot, owner), shell_turn=4)
        assert any(
            event.payload.get("shipClass") == "warship"
            for record in records
            for event in record.events
        ), owner
