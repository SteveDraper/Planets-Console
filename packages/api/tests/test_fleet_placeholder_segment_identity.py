"""Scoreboard build placeholders keyed by their segment scoreboard turn.

A placeholder's identity is the scoreboard turn that reports its builds, which is
also the scores scope holding their inference. Its ``builtTurn`` is the turn the
ship first appears: the accelerated window's builds (scoreboard turn N-1) on any
turn 2..N-1, every other segment's on its scoreboard turn.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.chain import ensure_fleet_baseline
from api.analytics.fleet.held_solutions import (
    FleetHeldInference,
    FleetInferenceMaterialization,
    FleetInferenceSupport,
)
from api.analytics.fleet.id_bound_ingest import tighten_inferred_ship_id_bounds
from api.analytics.fleet.inferred_acquisition_ingest import (
    BuildPlaceholderAcquisition,
    StartingInventoryAcquisition,
    ingest_player_inferred_acquisitions,
    scoreboard_acquisition,
)
from api.analytics.fleet.inferred_acquisition_refine import (
    refine_player_inferred_acquisitions_from_scores,
)
from api.analytics.fleet.scoreboard_counts import (
    accelerated_start_ship_id_bound,
    compute_max_ship_id_bound,
    global_homeworld_starting_ship_id_bound,
    max_ship_id_bound_for_build_placeholder,
)
from api.analytics.fleet.scoreboard_placeholder_targets import (
    ScoreboardPlaceholderTarget,
    scoreboard_placeholder_targets,
)
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetBuildOptionSet,
    FleetFieldBounded,
    FleetFieldKnown,
    FleetFieldOptions,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.analytics.turn_roster import iter_turn_players
from api.concepts.accelerated_scoreboard import (
    HOMEBASE_STARTING_FREIGHTER_HULL_ID,
    AppearanceTurns,
)
from api.models.game import TurnInfo
from api.models.player import Score, ScoreChangeSource

from tests import scoreboard_691384_fixtures as game_691384
from tests.fixtures.military_score_inference import score_with_cleared_columns, turn_with_scoreboard
from tests.fleet_fixtures import (
    fleet_turn_context,
    ledger_for_player,
    single_ship_turn,
    terminal_fleet_snapshot,
)

PLAYER_ID = 7
GAME_ID = 628580
PERSPECTIVE = 1

# Two warships and one freighter over the homeworld baseline before the reported
# host turn, then one warship and two freighters built on it.
_BUILD_COLUMNS = {
    "capitalships": 3,
    "shipchange": 1,
    "freighters": 4,
    "freighterchange": 2,
    "planets": 1,
    "planetchange": 0,
    "starbases": 1,
    "starbasechange": 0,
    "militaryscore": 3000,
    "militarychange": 500,
}


def _row(
    sample_turn: TurnInfo,
    *,
    turn_number: int,
    source: ScoreChangeSource = ScoreChangeSource.REPORTED,
    **columns,
) -> Score:
    return score_with_cleared_columns(
        sample_turn.scores[0],
        ownerid=PLAYER_ID,
        turn=turn_number,
        change_source=source,
        **{**_BUILD_COLUMNS, **columns},
    )


def _board(sample_turn: TurnInfo, *, turn_number: int, accelerated: int) -> tuple[TurnInfo, Score]:
    row = _row(sample_turn, turn_number=turn_number)
    turn = turn_with_scoreboard(
        sample_turn, turn_number=turn_number, acceleratedturns=accelerated, scores=[row]
    )
    return turn, row


def _ingested_ledger(turn: TurnInfo) -> FleetAcquisitionLedger:
    snapshot = terminal_fleet_snapshot(
        ensure_fleet_baseline(GAME_ID, PERSPECTIVE, turn), fleet_turn_context(turn)
    )
    return ledger_for_player(snapshot, PLAYER_ID)


def _build_placeholders(
    ledger: FleetAcquisitionLedger, shell_turn: int
) -> list[tuple[FleetShipRecord, BuildPlaceholderAcquisition]]:
    return [
        (record, acquisition)
        for record in ledger.records
        if isinstance(
            acquisition := scoreboard_acquisition(record, shell_turn), BuildPlaceholderAcquisition
        )
    ]


def _segment_built_turns(ledger: FleetAcquisitionLedger, shell_turn: int):
    """Sorted (segment scoreboard turn, ship class, builtTurn) per build placeholder."""
    return sorted(
        (
            (acquisition.segment_scoreboard_turn, acquisition.ship_class, record.fields.built_turn)
            for record, acquisition in _build_placeholders(ledger, shell_turn)
        ),
        key=lambda entry: (entry[0], entry[1]),
    )


# --- scoreboard_placeholder_targets -------------------------------------------


def test_five_turn_window_builds_may_first_appear_on_any_window_turn(sample_turn):
    turn, row = _board(sample_turn, turn_number=5, accelerated=5)

    assert scoreboard_placeholder_targets(row, turn) == (
        ScoreboardPlaceholderTarget(
            segment_scoreboard_turn=4,
            first_appearance=AppearanceTurns(first=2, last=4),
            warship_delta=2,
            freighter_delta=1,
        ),
        ScoreboardPlaceholderTarget(
            segment_scoreboard_turn=5,
            first_appearance=AppearanceTurns.single(5),
            warship_delta=1,
            freighter_delta=2,
        ),
    )


def test_three_turn_window_builds_first_appear_on_turn_two(sample_turn):
    turn, row = _board(sample_turn, turn_number=3, accelerated=3)

    targets = scoreboard_placeholder_targets(row, turn)

    assert [(t.segment_scoreboard_turn, t.first_appearance) for t in targets] == [
        (2, AppearanceTurns.single(2)),
        (3, AppearanceTurns.single(3)),
    ]


def test_ordinary_row_builds_first_appear_on_its_turn(sample_turn):
    turn, row = _board(sample_turn, turn_number=7, accelerated=0)

    assert scoreboard_placeholder_targets(row, turn) == (
        ScoreboardPlaceholderTarget(
            segment_scoreboard_turn=7,
            first_appearance=AppearanceTurns.single(7),
            warship_delta=1,
            freighter_delta=2,
        ),
    )


@pytest.mark.parametrize("turn_number", [2, 3])
def test_unreliable_accelerated_rows_make_no_placeholders(sample_turn, turn_number):
    turn, row = _board(sample_turn, turn_number=turn_number, accelerated=4)

    assert scoreboard_placeholder_targets(row, turn) is None


def test_two_turn_start_has_no_window_turn_to_hold_window_builds(sample_turn):
    turn, row = _board(sample_turn, turn_number=2, accelerated=2)

    targets = scoreboard_placeholder_targets(row, turn)

    assert [t.segment_scoreboard_turn for t in targets] == [2]


@pytest.mark.parametrize("accelerated", [0, 1], ids=["ordinary", "one-turn start"])
def test_turn_one_makes_no_placeholders(sample_turn, accelerated):
    turn, row = _board(sample_turn, turn_number=1, accelerated=accelerated)

    assert scoreboard_placeholder_targets(row, turn) is None


# --- ingest -------------------------------------------------------------------


def test_691384_player_8_accelerated_start_freighters_first_appear_on_turns_2_and_3():
    turn = game_691384.raw_turn_691384(game_691384.PRIOR_TURN)
    snapshot = terminal_fleet_snapshot(
        ensure_fleet_baseline(game_691384.GAME_ID, game_691384.PERSPECTIVE, turn),
        fleet_turn_context(turn),
    )
    ledger = ledger_for_player(snapshot, 8)

    assert _segment_built_turns(ledger, shell_turn=3) == [
        (2, "freighter", FleetFieldKnown(2)),
        (3, "freighter", FleetFieldKnown(3)),
    ]


def test_691384_accelerated_start_placeholders_bound_counts_rowless_player_4():
    turn = game_691384.raw_turn_691384(game_691384.PRIOR_TURN)
    snapshot = terminal_fleet_snapshot(
        ensure_fleet_baseline(game_691384.GAME_ID, game_691384.PERSPECTIVE, turn),
        fleet_turn_context(turn),
    )
    ledger = ledger_for_player(snapshot, 8)

    tighten_inferred_ship_id_bounds(ledger, turn, shell_turn=3)

    # Turn-3 rows sum to 29; player 4 has no row: 1 starting freighter + 2 builds.
    assert accelerated_start_ship_id_bound(turn) == 29 + 3
    placeholders = _build_placeholders(ledger, 3)
    assert len(placeholders) == 2
    for record, _ in placeholders:
        assert record.fields.ship_id == FleetFieldBounded(operator="lte", value=32)


def test_five_turn_window_placeholders_hold_every_window_turn_once(sample_turn):
    turn, _ = _board(sample_turn, turn_number=5, accelerated=5)
    snapshot = terminal_fleet_snapshot(
        ensure_fleet_baseline(GAME_ID, PERSPECTIVE, turn), fleet_turn_context(turn)
    )
    ledger = ledger_for_player(snapshot, PLAYER_ID)
    ingest_player_inferred_acquisitions(ledger, turn, game_id=GAME_ID, perspective=PERSPECTIVE)

    window = FleetFieldOptions(values=(2, 3, 4))
    assert _segment_built_turns(ledger, shell_turn=5) == [
        (4, "freighter", window),
        (4, "warship", window),
        (4, "warship", window),
        (5, "freighter", FleetFieldKnown(5)),
        (5, "freighter", FleetFieldKnown(5)),
        (5, "warship", FleetFieldKnown(5)),
    ]


# --- id bounds ----------------------------------------------------------------


def test_first_reliable_bound_counts_each_rowless_player_at_its_accelerated_start_maximum(
    sample_turn,
):
    turn, _ = _board(sample_turn, turn_number=5, accelerated=5)
    rowless_players = len(list(iter_turn_players(turn))) - 1
    assert rowless_players > 0

    # One starting freighter plus one build on each of host turns 1..4.
    assert max_ship_id_bound_for_build_placeholder(turn) == (
        compute_max_ship_id_bound(turn) + rowless_players * (1 + 4)
    )


def test_first_reliable_bound_is_the_turn_bound_when_every_player_has_a_row(sample_turn):
    turn, row = _board(sample_turn, turn_number=5, accelerated=5)
    rows = [replace(row, ownerid=player.id) for player in iter_turn_players(turn)]
    turn = replace(turn, scores=tuple(rows))

    assert max_ship_id_bound_for_build_placeholder(turn) == compute_max_ship_id_bound(turn)


def test_first_reliable_bound_is_unknown_without_current_turn_rows(sample_turn):
    turn, row = _board(sample_turn, turn_number=5, accelerated=5)
    turn = replace(turn, scores=(replace(row, turn=4),))

    assert max_ship_id_bound_for_build_placeholder(turn) is None


def test_ordinary_placeholders_take_the_turn_id_bound(sample_turn):
    turn, _ = _board(sample_turn, turn_number=7, accelerated=0)

    assert max_ship_id_bound_for_build_placeholder(turn) == compute_max_ship_id_bound(turn)


def test_id_bounds_follow_each_acquisition_kind(sample_turn):
    turn, _ = _board(sample_turn, turn_number=5, accelerated=5)
    ledger = _ingested_ledger(turn)

    tighten_inferred_ship_id_bounds(ledger, turn, shell_turn=5)

    placeholders = _build_placeholders(ledger, 5)
    assert {acquisition.segment_scoreboard_turn for _, acquisition in placeholders} == {4, 5}
    for record, _ in placeholders:
        assert record.fields.ship_id == FleetFieldBounded(
            operator="lte", value=max_ship_id_bound_for_build_placeholder(turn)
        )
    starting = [
        record
        for record in ledger.records
        if isinstance(scoreboard_acquisition(record, 5), StartingInventoryAcquisition)
    ]
    assert starting
    for record in starting:
        assert record.fields.ship_id == FleetFieldBounded(
            operator="lte", value=global_homeworld_starting_ship_id_bound(turn)
        )


# --- refine scope -------------------------------------------------------------


@pytest.mark.parametrize(
    ("turn_number", "accelerated", "expected_scopes"),
    [
        pytest.param(5, 5, [5, 4], id="window N-1, reported N"),
        pytest.param(3, 3, [3, 2], id="three-turn start"),
        pytest.param(7, 0, [7], id="ordinary T"),
    ],
)
def test_refine_reads_each_segment_from_its_scoreboard_turn_scope(
    sample_turn, monkeypatch, turn_number, accelerated, expected_scopes
):
    turn, _ = _board(sample_turn, turn_number=turn_number, accelerated=accelerated)
    ledger = _ingested_ledger(turn)
    scopes: list[int] = []

    def held_inference_for_scoreboard_turn(_self, *, scoreboard_turn: int, **_kwargs):
        scopes.append(scoreboard_turn)
        return FleetHeldInference(search_status="not_started", solutions=())

    monkeypatch.setattr(
        FleetInferenceSupport,
        "held_inference_for_scoreboard_turn",
        held_inference_for_scoreboard_turn,
    )
    refine_player_inferred_acquisitions_from_scores(
        ledger,
        turn,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        inference_materialization=FleetInferenceMaterialization(
            inference=FleetInferenceSupport(scores_services=None),
            load_turn=lambda _turn_number: turn,
        ),
    )

    assert scopes == expected_scopes


# --- readers of placeholder builtTurn -----------------------------------------


def test_foreign_sighting_keeps_the_window_placeholder_built_turn():
    sighting_turn = single_ship_turn(turn_number=6, ship_id=9, owner_id=8, x=200, y=200)
    foreign_ship = replace(sighting_turn.ships[0], turn=0)
    sighting_turn = replace(sighting_turn, ships=[foreign_ship])
    snapshot = ensure_fleet_baseline(GAME_ID, PERSPECTIVE, sighting_turn)
    window = FleetFieldOptions(values=(2, 3, 4))
    snapshot.players[0].records.append(
        FleetShipRecord(
            record_id="window-placeholder",
            fields=FleetShipRecordFields(
                ship_id=FleetFieldBounded(operator="lte", value=20),
                built_turn=window,
            ),
            build_option_sets=[FleetBuildOptionSet(hull_id=13, solution_rank_weight=1)],
        )
    )

    result = terminal_fleet_snapshot(snapshot, fleet_turn_context(sighting_turn))

    record = ledger_for_player(result, 8).records[0]
    assert record.fields.ship_id == FleetFieldKnown(9)
    assert record.fields.built_turn == window


def test_sighted_window_freighter_does_not_fill_a_late_joiner_starting_slot(sample_turn):
    opening, _ = _board(sample_turn, turn_number=3, accelerated=3)
    snapshot = terminal_fleet_snapshot(
        ensure_fleet_baseline(GAME_ID, PERSPECTIVE, opening), fleet_turn_context(opening)
    )
    ledger = ledger_for_player(snapshot, PLAYER_ID)
    for record in ledger.records:
        acquisition = scoreboard_acquisition(record, 3)
        if isinstance(acquisition, StartingInventoryAcquisition):
            record.disposition = "lost"
        elif acquisition == BuildPlaceholderAcquisition("freighter", segment_scoreboard_turn=2):
            record.fields.hull = FleetFieldKnown(HOMEBASE_STARTING_FREIGHTER_HULL_ID)
    joined_row = _row(
        sample_turn,
        turn_number=6,
        source=ScoreChangeSource.JOINED,
        capitalships=0,
        shipchange=0,
        freighters=1,
        freighterchange=0,
    )
    joined = turn_with_scoreboard(
        sample_turn, turn_number=6, acceleratedturns=3, scores=[joined_row]
    )

    snapshot = terminal_fleet_snapshot(snapshot, fleet_turn_context(joined))

    assert [
        acquisition
        for record in ledger_for_player(snapshot, PLAYER_ID).records
        if record.disposition == "active"
        and (acquisition := scoreboard_acquisition(record, 6)) is not None
    ] == [StartingInventoryAcquisition("freighter")]
