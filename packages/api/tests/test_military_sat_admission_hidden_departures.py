"""SAT admission when an idle-dock build and a visible class drop share one departure.

Game 691384 turn 8, player 1 (Federation): warships +1, freighters -1, one starbase
and PP +0. Idle-dock PP implies one build, so the freighter drop is the departure.
Variants edit player 1's row or player 2's peer row on the same document.
"""

from __future__ import annotations

from dataclasses import replace

from api.analytics.fleet.types import (
    FleetFieldKnown,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.analytics.military_score_inference.actions import build_action_catalog_from_turn
from api.analytics.military_score_inference.count_lattice import (
    DeparturePin,
)
from api.analytics.military_score_inference.military_sat_admission import (
    MilitarySatAdmission,
    military_sat_admission_from_turn,
    military_sat_refusal_from_turn,
)
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.policy_ladder_tier_step import (
    run_policy_ladder_tier_step,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    GIFT_ACTION_PREFIX,
    SHIP_LOSS_ACTION_PREFIX,
)
from api.analytics.military_score_inference.tier_policy import resolve_tier_policies
from api.analytics.military_score_inference.uncharacterized_roster import (
    STATUS_UNCHARACTERIZED_ROSTER,
)
from api.models.game import TurnInfo

from tests import scoreboard_691384_fixtures as game_691384
from tests.fixtures.military_score_inference import prior_fleet_without_max_tech
from tests.fixtures.ship_transfer_families import known_spec_warship_record

FED_PLAYER_ID = game_691384.FREIGHTER_LOSS_PLAYER_ID
PEER_PLAYER_ID = 2
NEBULA_HULL_ID = 5
MEDIUM_FREIGHTER_HULL_ID = 16
FED_WARSHIP_MILITARY_1X = 3826


def _turn() -> TurnInfo:
    return game_691384.freighter_loss_turn_691384_with_player_1_components()


def _with_score_changes(turn: TurnInfo, owner_id: int, **changes: int) -> TurnInfo:
    return replace(
        turn,
        scores=tuple(
            replace(score, **changes) if score.ownerid == owner_id else score
            for score in turn.scores
        ),
    )


def _with_peer(
    turn: TurnInfo, *, shipchange: int, freighterchange: int, militarychange: int
) -> TurnInfo:
    """Player 2 with no starbases, so a count gain is a dock-cap PP-gap receiver."""
    return _with_score_changes(
        turn,
        PEER_PLAYER_ID,
        shipchange=shipchange,
        freighterchange=freighterchange,
        militarychange=militarychange,
        starbases=0,
        starbasechange=0,
        planetchange=0,
        prioritypointchange=0,
    )


def _hull_only_record(record_id: str, hull_id: int) -> FleetShipRecord:
    return FleetShipRecord(
        record_id=record_id,
        fields=FleetShipRecordFields(hull=FleetFieldKnown(hull_id)),
    )


def _known_spec_nebula(record_id: str) -> FleetShipRecord:
    """A Nebula with known mounts and mount counts, so its departure has a military price."""
    return known_spec_warship_record(record_id, hull_id=NEBULA_HULL_ID, beam_count=4)


def _freighter() -> FleetShipRecord:
    """A hull-only freighter: class known, mounts unknown, so its pin is ``fail``."""
    return _hull_only_record("freighter", MEDIUM_FREIGHTER_HULL_ID)


def _admission(turn: TurnInfo, records: tuple[FleetShipRecord, ...]) -> MilitarySatAdmission:
    observation = game_691384.freighter_loss_observation_691384(turn)
    admission, _pairing, _idle_dock = military_sat_admission_from_turn(observation, turn, records)
    return admission


def _catalog_action_ids(turn: TurnInfo, records: tuple[FleetShipRecord, ...]) -> list[str]:
    catalog = build_action_catalog_from_turn(
        game_691384.freighter_loss_observation_691384(turn),
        turn,
        prior_fleet_records=records,
    )
    return [action.id for action in catalog.aggregate_actions]


def _has_action(action_ids: list[str], prefix: str) -> bool:
    return any(action_id.startswith(prefix) for action_id in action_ids)


def test_fed_freighter_loss_admits_sat_with_freighter_fail_pin():
    admission = _admission(_turn(), (_freighter(),))
    assert admission.pins == (DeparturePin(kind="fail", ship_class="freighter"),)
    assert admission.admitted is True


def test_fed_freighter_loss_has_no_refusal_on_the_analytic_path():
    turn = _turn()
    observation = game_691384.freighter_loss_observation_691384(turn)
    assert military_sat_refusal_from_turn(observation, turn, (_freighter(),)) is None


def test_fed_freighter_loss_tier_step_enters_sat_with_a_freighter_loss_action():
    turn = _turn()
    state = PolicyLadderState(policy_steps=tuple(resolve_tier_policies(None)))
    run_policy_ladder_tier_step(
        state,
        game_691384.freighter_loss_observation_691384(turn),
        turn,
        prior_fleet=prior_fleet_without_max_tech(_freighter()),
        time_limit_seconds=5.0,
    )
    assert state.sat_admission is not None
    assert state.sat_admission.admitted is True
    assert state.catalog is not None
    assert _has_action(
        [action.id for action in state.catalog.aggregate_actions],
        f"{SHIP_LOSS_ACTION_PREFIX}freighter:",
    )
    assert state.last_status != STATUS_UNCHARACTERIZED_ROSTER


def test_class_flip_trade_peer_still_refuses_on_unknown_class_idle_dock():
    turn = _with_peer(
        _turn(), shipchange=-1, freighterchange=1, militarychange=-FED_WARSHIP_MILITARY_1X
    )
    observation = game_691384.freighter_loss_observation_691384(turn)
    admission, pairing, _idle_dock = military_sat_admission_from_turn(
        observation, turn, (_freighter(),)
    )
    assert [trade.counterparty_player_id for trade in pairing.trades] == [PEER_PLAYER_ID]
    assert admission.admitted is False
    assert admission.refused_class is None


def test_hidden_departure_on_a_freighter_drop_row_refuses_sat():
    """0/-1 with one build: one departure is the visible freighter, the other is unseen."""
    turn = _with_score_changes(_turn(), FED_PLAYER_ID, shipchange=0, freighterchange=-1)
    admission = _admission(turn, (_freighter(),))
    assert admission.admitted is False
    assert admission.refused_class is None


def test_arrival_beside_a_freighter_drop_refuses_sat():
    """+2/-1 with no build and one arrival over the budget: the row's arrivals are undersized."""
    turn = _with_score_changes(
        _turn(), FED_PLAYER_ID, shipchange=2, freighterchange=-1, prioritypointchange=2
    )
    admission = _admission(turn, (_freighter(),))
    assert admission.admitted is False
    assert admission.refused_class is None


def _mirror_turn() -> TurnInfo:
    """Player 1 at -1/+1 with the same one idle-dock build: the warship drop is the departure."""
    return _with_score_changes(
        _turn(),
        FED_PLAYER_ID,
        shipchange=-1,
        freighterchange=1,
        militarychange=-FED_WARSHIP_MILITARY_1X,
    )


def test_mirror_warship_drop_with_unknown_spec_warship_refuses_on_its_pin():
    admission = _admission(_mirror_turn(), (_hull_only_record("nebula", NEBULA_HULL_ID),))
    assert admission.admitted is False
    assert admission.refused_class == "warship"


def test_mirror_warship_drop_with_one_known_spec_warship_admits_on_exact_set():
    admission = _admission(_mirror_turn(), (_known_spec_nebula("nebula"),))
    assert admission.pins == (
        DeparturePin(kind="exact_set", ship_class="warship", record_ids=("nebula",)),
    )
    assert admission.admitted is True


def test_peer_that_gained_a_warship_is_no_receiver_of_a_freighter_departure():
    turn = _with_peer(_turn(), shipchange=1, freighterchange=0, militarychange=1)
    records = (_known_spec_nebula("nebula"), _freighter())
    assert _admission(turn, records).admitted is True
    action_ids = _catalog_action_ids(turn, records)
    assert not _has_action(action_ids, GIFT_ACTION_PREFIX)
    assert _has_action(action_ids, f"{SHIP_LOSS_ACTION_PREFIX}freighter:")


def test_pp_gap_gift_to_freighter_pinned_peer_offers_gift_but_no_freighter_loss():
    turn = _with_peer(_turn(), shipchange=0, freighterchange=1, militarychange=0)
    records = (_known_spec_nebula("nebula"), _freighter())
    assert _admission(turn, records).admitted is True
    action_ids = _catalog_action_ids(turn, records)
    assert _has_action(action_ids, f"{GIFT_ACTION_PREFIX}freighter:to:{PEER_PLAYER_ID}:")
    assert not _has_action(action_ids, f"{SHIP_LOSS_ACTION_PREFIX}freighter:")


def test_pp_gap_gift_to_peer_up_in_both_columns_is_admitted_as_a_freighter_gift():
    turn = _with_peer(_turn(), shipchange=1, freighterchange=1, militarychange=1)
    records = (_known_spec_nebula("nebula"), _freighter())
    assert _admission(turn, records).admitted is True
    action_ids = _catalog_action_ids(turn, records)
    assert _has_action(action_ids, f"{GIFT_ACTION_PREFIX}freighter:to:{PEER_PLAYER_ID}:")
    assert not _has_action(action_ids, f"{GIFT_ACTION_PREFIX}warship:")
