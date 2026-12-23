"""Shared rows, lattices and admission calls for military SAT admission tests."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from api.analytics.fleet.types import FleetAcquisitionLedger, FleetShipRecord
from api.analytics.military_score_inference.military_sat_admission import (
    MilitarySatAdmission,
    resolve_military_sat_admission,
)
from api.analytics.military_score_inference.models import InferenceObservation
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    PublicScoreboardPairing,
    PublicScoreboardRow,
    RowLattice,
    TransferBudget,
    classify_public_scoreboard_pairing,
    public_scoreboard_row_from_observation,
    transfer_budget_for_row,
)
from api.models.components import Hull
from api.models.game import GameSettings, TurnInfo
from api.models.player import Score
from tests.fixtures.military_score_inference import _observation, without_player_minefields


def column_lattice(
    *, warship: int = 0, freighter: int = 0, starbases: int = 0, excess_out: int = 0
) -> RowLattice:
    """An untraded row of unknown build count, so ``starbases`` bounds its builds."""
    return RowLattice(
        warship_delta=warship,
        freighter_delta=freighter,
        trades=(),
        budget=TransferBudget(
            implied_ships_built=None,
            starbases=starbases,
            net=warship + freighter,
            excess_out=excess_out,
        ),
    )


def pairing_and_idle_dock(
    observation: InferenceObservation,
    *,
    peer_rows: tuple[PublicScoreboardRow, ...] = (),
    settings: GameSettings | None = None,
) -> tuple[PublicScoreboardPairing, TransferBudget]:
    row = public_scoreboard_row_from_observation(observation)
    pairing = classify_public_scoreboard_pairing(
        row,
        peer_rows,
        settings=settings,
        is_after_ship_limit=observation.is_after_ship_limit,
    )
    idle_dock = transfer_budget_for_row(
        row,
        settings=settings,
        is_after_ship_limit=observation.is_after_ship_limit,
    )
    return pairing, idle_dock


def resolve_admission(
    observation: InferenceObservation,
    records: Iterable[FleetShipRecord],
    hulls_by_id: dict[int, Hull],
    *,
    peer_rows: tuple[PublicScoreboardRow, ...] = (),
    settings: GameSettings | None = None,
) -> MilitarySatAdmission:
    """Admission for a row whose prior fleet is ``records`` and with no ship visible this turn."""
    pairing, idle_dock = pairing_and_idle_dock(observation, peer_rows=peer_rows, settings=settings)
    return resolve_military_sat_admission(
        observation,
        pairing=pairing,
        idle_dock=idle_dock,
        prior_ledger=FleetAcquisitionLedger(
            player_id=observation.player_id,
            records=list(records),
        ),
        this_turn_ships=(),
        hulls_by_id=hulls_by_id,
    )


def peer_score(
    sample_turn: TurnInfo,
    *,
    ownerid: int,
    shipchange: int,
    freighterchange: int,
    militarychange: int,
) -> Score:
    return replace(
        sample_turn.scores[0],
        ownerid=ownerid,
        shipchange=shipchange,
        freighterchange=freighterchange,
        militarychange=militarychange,
        planetchange=0,
        starbasechange=0,
    )


def donor_score(
    sample_turn: TurnInfo, player_id: int, *, warship: int = 0, freighter: int = 0
) -> Score:
    """A peer whose idle-dock PP shows no build, losing 40 (2x) per warship."""
    return replace(
        peer_score(
            sample_turn,
            ownerid=player_id,
            shipchange=warship,
            freighterchange=freighter,
            militarychange=20 * warship,
        ),
        starbases=0,
        prioritypointchange=0,
    )


def turn_with_peers(
    sample_turn: TurnInfo, observation: InferenceObservation, *peers: Score
) -> TurnInfo:
    """The sample turn with ``peers`` as its only score rows."""
    return replace(
        without_player_minefields(sample_turn, observation.player_id),
        scores=peers,
    )


def unpinned_warship_drop_turn(sample_turn: TurnInfo) -> tuple[InferenceObservation, TurnInfo]:
    observation = _observation(warship_delta=-1, freighter_delta=0, military_delta_2x=-40)
    turn = without_player_minefields(sample_turn, observation.player_id)
    return observation, turn
