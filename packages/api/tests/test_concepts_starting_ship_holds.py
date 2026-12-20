"""Tests for starting-ship holds: the order-free id range and owner-known slot ids."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.concepts.races import HORWASP_RACE_ID
from api.concepts.ship_id_holds import (
    HolderIdentity,
    NotOpeningTurnError,
    OpeningStarterEvidence,
    ReadableBoard,
    ShipIdClaim,
    ShipIdHolds,
    StarterGateFacts,
    StartingShipHold,
    readable_boards,
    starter_ship_id,
    starting_id_range,
    starting_ship_hold,
)
from api.models.game import TurnInfo

from tests import scoreboard_691384_fixtures as game_691384
from tests.ship_id_holds_fixtures import (
    FREIGHTERS_691384,
    VIEWPOINT_691384,
    CensusLookup,
    EvidenceLookup,
    board_census,
    board_census_by_slot,
    censuses_691384,
    holds_691384,
    opening_evidence,
    opening_ship,
    shell_turn_691384,
    slot_starter_evidence,
    with_races,
)

EVIL_EMPIRE_WARSHIP_HULL_ID = 123
OTHER_FREIGHTER_HULL_ID = 15


def _warship_claim(ship_id: int) -> ShipIdClaim:
    return ShipIdClaim(
        ship_id=ship_id,
        identity=HolderIdentity(
            hull_id=EVIL_EMPIRE_WARSHIP_HULL_ID, is_freighter=False, built_turn=None
        ),
    )


def _other_freighter_claim(ship_id: int) -> ShipIdClaim:
    """A freighter of another hull: maybe an order-free starter, never a slot starter."""
    return ShipIdClaim(
        ship_id=ship_id,
        identity=HolderIdentity(
            hull_id=OTHER_FREIGHTER_HULL_ID, is_freighter=True, built_turn=None
        ),
    )


def _boards(*boards: tuple[int, dict[int, int]]) -> tuple[ReadableBoard, ...]:
    return tuple(
        ReadableBoard(turn=turn, class_counts=board_census(counts).class_counts)
        for turn, counts in boards
    )


def _slot_evidence_691384() -> OpeningStarterEvidence:
    return slot_starter_evidence(shell_turn_691384(), VIEWPOINT_691384)


def _facts(turn: TurnInfo, evidence: OpeningStarterEvidence | None) -> StarterGateFacts:
    return StarterGateFacts(settings=turn.settings, roster=tuple(turn.players), evidence=evidence)


def _shell(
    *,
    turn_number: int = 10,
    race_ids: tuple[int, ...] = (1, 2, 3, 4),
    **settings_changes: object,
) -> TurnInfo:
    shell = with_races(shell_turn_691384(), race_ids)
    settings = replace(shell.settings, turn=turn_number, **settings_changes)
    return replace(shell, settings=settings)


def _holds(
    shell: TurnInfo,
    boards: dict[int, tuple[int | None, ...]],
    evidence: OpeningStarterEvidence | None = None,
) -> ShipIdHolds:
    censuses = {turn: board_census_by_slot(counts) for turn, counts in boards.items()}
    return ShipIdHolds(shell, CensusLookup(censuses), EvidenceLookup(evidence))


def test_freighter_table_matches_the_stored_691384_boards() -> None:
    for turn_number in (
        game_691384.PRIOR_TURN,
        game_691384.OMITTING_TURN,
        game_691384.FREIGHTER_LOSS_TURN,
        game_691384.FREIGHTER_HANDOVER_TURN,
    ):
        turn = game_691384.raw_turn_691384(turn_number)
        stored = {score.ownerid: score.freighters for score in turn.scores}
        expected = {
            slot_id: freighters
            for slot_id, freighters in enumerate(FREIGHTERS_691384[turn_number], start=1)
            if freighters is not None
        }
        assert stored == expected


def test_691384_player_4_is_a_joiner_held_from_turn_4_through_10() -> None:
    shell = shell_turn_691384()
    boards = readable_boards(shell.settings, shell.settings.turn, CensusLookup(censuses_691384()))

    assert [board.turn for board in boards] == list(range(3, 12))
    assert starting_ship_hold(4, 1, boards) == StartingShipHold(close_turn=10, owned_from_turn=4)
    assert starting_ship_hold(1, 1, boards) == StartingShipHold(close_turn=7, owned_from_turn=1)
    assert starting_id_range(shell.settings, tuple(shell.players)) == range(1, 12)


def test_691384_order_free_level_holds_ids_1_to_11_through_turn_7() -> None:
    holds = holds_691384(evidence=None)

    for ship_id in (1, 4, 11):
        assert holds.other_holder_turn_since(_warship_claim(ship_id), 6) == 7
        assert holds.other_holder_turn_since(_warship_claim(ship_id), 8) is None
    assert holds.other_holder_turn_since(_warship_claim(12), 2) is None


def test_691384_both_levels_hold_id_4_through_turn_10() -> None:
    holds = holds_691384(evidence=_slot_evidence_691384())
    claim = _warship_claim(4)

    assert holds.other_holder_turn_since(claim, 6) == 10
    assert holds.other_holder_turn_since(claim, 8) == 10
    assert holds.other_holder_turn_since(claim, 11) is None


def test_691384_owner_known_level_alone_shows_through_a_same_class_claim() -> None:
    holds = holds_691384(evidence=_slot_evidence_691384())

    assert holds.other_holder_turn_since(_other_freighter_claim(4), 8) == 10
    assert holds_691384(evidence=None).other_holder_turn_since(_other_freighter_claim(4), 2) is None


def test_slot_starter_itself_is_not_a_different_ship() -> None:
    holds = holds_691384(evidence=_slot_evidence_691384())
    starter = ShipIdClaim(
        ship_id=4,
        identity=HolderIdentity(hull_id=16, is_freighter=True, built_turn=1),
    )

    assert holds.other_holder_turn_since(starter, 2) is None


def test_starting_holds_are_built_once_and_only_for_starting_ids() -> None:
    censuses = CensusLookup(censuses_691384())
    evidence = EvidenceLookup(_slot_evidence_691384())
    holds = ShipIdHolds(shell_turn_691384(), censuses, evidence)

    holds.other_holder_turn_since(_warship_claim(12), 11)
    assert censuses.requested == [11]
    assert evidence.calls == 0

    holds.other_holder_turn_since(_warship_claim(4), 11)
    holds.other_holder_turn_since(_warship_claim(5), 11)
    assert evidence.calls == 1
    assert censuses.requested.count(3) == 1


def test_starter_lost_before_n_closes_at_its_start() -> None:
    shell = _shell(acceleratedturns=3)
    boards = {3: (1, 0, 1, 1), 4: (1, 0, 1, 1)}
    holds = _holds(shell, boards, slot_starter_evidence(shell, 1))

    assert starting_ship_hold(2, 1, _boards((3, {1: 1, 2: 0}))) == StartingShipHold(
        close_turn=1, owned_from_turn=1
    )
    # Both levels on id 2 cover only turn 1; slot 1 keeps its own hold.
    assert holds.other_holder_turn_since(_warship_claim(2), 2) is None
    assert holds.other_holder_turn_since(_warship_claim(1), 2) == 4
    assert _holds(shell, boards).other_holder_turn_since(_warship_claim(1), 2) is None


def test_joiner_whose_first_row_is_below_the_starting_count() -> None:
    shell = _shell(acceleratedturns=3)
    boards = {3: (1, None, 1, 1), 4: (1, None, 1, 1), 5: (1, 0, 1, 1), 6: (1, 0, 1, 1)}
    holds = _holds(shell, boards, slot_starter_evidence(shell, 1))
    order_free_holds = _holds(shell, boards)

    assert starting_ship_hold(
        2, 1, _boards((3, {1: 1}), (4, {1: 1}), (5, {1: 1, 2: 0}))
    ) == StartingShipHold(close_turn=4, owned_from_turn=None)
    # Order-free closes at the last readable turn before the joiner's row.
    assert order_free_holds.other_holder_turn_since(_warship_claim(3), 4) == 4
    assert order_free_holds.other_holder_turn_since(_warship_claim(3), 5) is None
    # The owner-known level gives slot 2 no hold; slot 3 still has its own.
    assert holds.other_holder_turn_since(_other_freighter_claim(2), 2) is None
    assert holds.other_holder_turn_since(_other_freighter_claim(3), 5) == 6


def test_rows_that_stop_close_at_the_last_row() -> None:
    boards = _boards((3, {1: 1, 2: 1}), (4, {1: 1, 2: 1}), (5, {2: 1}), (6, {2: 1}))

    assert starting_ship_hold(1, 1, boards) == StartingShipHold(close_turn=4, owned_from_turn=1)


def test_slot_with_no_readable_row_closes_at_turn_1() -> None:
    boards = _boards((3, {2: 1}), (4, {2: 1}))

    assert starting_ship_hold(1, 1, boards) == StartingShipHold(close_turn=1, owned_from_turn=1)
    assert starting_ship_hold(1, 1, ()) == StartingShipHold(close_turn=1, owned_from_turn=1)


def test_falls_compare_across_gaps_and_missing_rows() -> None:
    boards = _boards((3, {1: 1, 2: 2}), (5, {2: 2}), (6, {1: 2, 2: 2}), (8, {1: 1, 2: 2}))

    assert starting_ship_hold(1, 1, boards) == StartingShipHold(close_turn=6, owned_from_turn=1)


def test_non_accelerated_turn_1_zero_board_does_not_close_order_free_holds() -> None:
    shell = _shell(acceleratedturns=0)
    holds = _holds(shell, {1: (0, 0, 0, 0)} | dict.fromkeys(range(2, 10), (1, 1, 1, 1)))

    assert holds.other_holder_turn_since(_warship_claim(4), 2) == 9


def test_686688_hidden_races_hold_1_to_k_min_and_watch_hidden_slots() -> None:
    shell = _shell(
        acceleratedturns=0, shuffleteampositions=True, turn_number=5, race_ids=(0, 2, 0, 0)
    )
    holds = _holds(
        shell,
        {1: (0, 0, 0, 0), 2: (1, 1, 1, 1), 3: (1, 1, 0, 1), 4: (1, 1, 0, 1)},
        slot_starter_evidence(shell, 2),
    )

    assert starting_id_range(shell.settings, tuple(shell.players)) == range(1, 2)
    # Hidden slot 3 falls on turn 3, below K_min's known slot, and closes the hold.
    assert holds.other_holder_turn_since(_warship_claim(1), 2) == 2
    assert holds.other_holder_turn_since(_warship_claim(1), 3) is None
    assert holds.other_holder_turn_since(_warship_claim(2), 2) is None


def test_673864_k_min_skips_horwasp_slots_whose_empty_rows_do_not_close() -> None:
    race_ids = tuple(HORWASP_RACE_ID if slot in (8, 9, 18) else 1 for slot in range(1, 58))
    shell = _shell(acceleratedturns=0, campaignmode=True, race_ids=race_ids)
    board = tuple(0 if race == HORWASP_RACE_ID else 1 for race in race_ids)
    holds = _holds(shell, dict.fromkeys(range(1, 10), board))

    assert starting_id_range(shell.settings, tuple(shell.players)) == range(1, 55)
    assert holds.other_holder_turn_since(_warship_claim(54), 2) == 9
    assert holds.other_holder_turn_since(_warship_claim(55), 2) is None


@pytest.mark.parametrize(
    ("viewpoint", "starter_id"),
    [(1, 10), (2, 3)],
    ids=["604777", "663307"],
)
def test_non_accelerated_shuffled_games_have_order_free_holds_only(
    viewpoint: int, starter_id: int
) -> None:
    race_ids = tuple(range(1, 12))
    shell = _shell(acceleratedturns=0, plsextraships=5, campaignmode=True, race_ids=race_ids)
    evidence = opening_evidence(viewpoint, opening_ship(shell, starter_id, viewpoint))
    holds = _holds(shell, dict.fromkeys(range(1, 10), (1,) * 11), evidence)

    assert starting_id_range(shell.settings, tuple(shell.players)) == range(1, 12)
    assert holds.other_holder_turn_since(_warship_claim(11), 2) == 9
    assert all(starter_ship_id(slot, _facts(shell, evidence)) is None for slot in range(1, 12))
    assert holds.other_holder_turn_since(_other_freighter_claim(viewpoint), 2) is None


def test_starter_ship_id_is_the_slot_id_on_a_confirming_game() -> None:
    shell = shell_turn_691384()
    facts = _facts(shell, _slot_evidence_691384())

    assert [starter_ship_id(slot, facts) for slot in range(1, 12)] == list(range(1, 12))


@pytest.mark.parametrize(
    "settings_changes",
    [
        {"campaignmode": True},
        {"playerselectrace": True},
    ],
    ids=["campaignmode", "playerselectrace"],
)
def test_starter_ship_id_does_not_gate_on_campaign_or_race_selection(
    settings_changes: dict[str, object],
) -> None:
    shell = shell_turn_691384()
    shell = replace(shell, settings=replace(shell.settings, **settings_changes))

    assert starter_ship_id(4, _facts(shell, _slot_evidence_691384())) == 4


@pytest.mark.parametrize(
    "settings_changes",
    [
        {"acceleratedturns": 0},
        {"shuffleteampositions": True},
        {"plsextraships": 1},
        {"extraships": 1},
        {"centerextraships": 1},
        {"nohomeworld": True},
        {"homeworldhasstarbase": False},
    ],
    ids=lambda changes: next(iter(changes)),
)
def test_starter_ship_id_gate_off_for_each_settings_term(
    settings_changes: dict[str, object],
) -> None:
    shell = shell_turn_691384()
    shell = replace(shell, settings=replace(shell.settings, **settings_changes))

    assert starter_ship_id(4, _facts(shell, _slot_evidence_691384())) is None


@pytest.mark.parametrize(
    ("race_ids", "expected"),
    [
        ((1, 0, 3, 4, 5), {1: 1, 4: None, 5: None}),
        ((1, 2, HORWASP_RACE_ID, 4, 5), {1: 1, 2: 2, 3: None, 4: None}),
        ((1, 2, 3, 4, 0), {4: 4, 5: None}),
    ],
    ids=["hidden-below", "horwasp-below", "hidden-own"],
)
def test_starter_ship_id_gate_off_at_or_above_a_hidden_or_horwasp_slot(
    race_ids: tuple[int, ...], expected: dict[int, int | None]
) -> None:
    shell = with_races(shell_turn_691384(), race_ids)
    facts = _facts(shell, slot_starter_evidence(shell, 1))

    assert {slot: starter_ship_id(slot, facts) for slot in expected} == expected


def test_starter_ship_id_gate_off_for_a_slot_missing_from_the_roster() -> None:
    shell = shell_turn_691384()
    shell = replace(shell, players=[player for player in shell.players if player.id != 2])
    facts = _facts(shell, _slot_evidence_691384())

    assert starter_ship_id(1, facts) == 1
    assert starter_ship_id(3, facts) is None


def _evidence_cases() -> list[OpeningStarterEvidence | None]:
    shell = shell_turn_691384()
    return [
        None,
        opening_evidence(5, opening_ship(shell, 6, 5)),
        opening_evidence(5, opening_ship(shell, 5, 5, hull_id=OTHER_FREIGHTER_HULL_ID)),
        opening_evidence(5, opening_ship(shell, 5, 5, built_turn=0)),
        opening_evidence(5, opening_ship(shell, 5, 5), opening_ship(shell, 12, 5)),
        opening_evidence(5),
    ]


@pytest.mark.parametrize(
    "evidence",
    _evidence_cases(),
    ids=["turn-1-not-stored", "other-id", "other-hull", "no-built-turn", "two-ships", "no-ship"],
)
def test_starter_ship_id_gate_off_without_turn_1_confirmation(
    evidence: OpeningStarterEvidence | None,
) -> None:
    assert starter_ship_id(4, _facts(shell_turn_691384(), evidence)) is None


@pytest.mark.parametrize(
    ("settings_changes", "expected"),
    [
        ({}, range(1, 12)),
        ({"plsextraships": 5}, range(1, 12)),
        ({"extraships": 1}, range(0)),
        ({"centerextraships": 1}, range(0)),
        ({"nohomeworld": True}, range(0)),
        ({"homeworldhasstarbase": False}, range(0)),
    ],
)
def test_starting_id_range_gate(settings_changes: dict[str, object], expected: range) -> None:
    shell = shell_turn_691384()
    settings = replace(shell.settings, **settings_changes)

    assert starting_id_range(settings, tuple(shell.players)) == expected


def test_starting_holds_skip_the_evidence_lookup_when_settings_rule_out_slot_ids() -> None:
    shell = _shell(acceleratedturns=0)
    evidence = EvidenceLookup(slot_starter_evidence(shell, 1))
    holds = ShipIdHolds(shell, CensusLookup({2: board_census_by_slot((1, 1, 1, 1))}), evidence)

    assert holds.other_holder_turn_since(_warship_claim(1), 2) == 2
    assert evidence.calls == 0


def test_opening_starter_evidence_keeps_the_viewpoint_live_ships() -> None:
    template = shell_turn_691384()
    turn_1 = replace(
        template,
        settings=replace(template.settings, turn=1),
        player=replace(template.player, id=5),
        ships=[
            opening_ship(template, 5, 5),
            opening_ship(template, 6, 6),
            replace(opening_ship(template, 7, 5), turnkilled=1),
        ],
    )

    evidence = OpeningStarterEvidence.of(turn_1)

    assert evidence.viewpoint == 5
    assert [ship.id for ship in evidence.viewpoint_turn_1_ships] == [5]
    assert evidence.shows_starter_on_slot_id is True
    with pytest.raises(NotOpeningTurnError):
        OpeningStarterEvidence.of(template)
