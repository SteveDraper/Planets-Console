"""Catalog actions for ship departure, trade, and acquired ship.

Departures are prior-fleet decrease candidates, not inverted ship-build combos.
A prior ship that this turn shows still owned by the player cannot depart.
A ship that was lost and one that went to another player score the same, so both
are one ship departure and the players that may have it are the row's
``departure_receivers``. Trade and acquired actions name their counterparty.
Families are ranked ``solutions[]`` actions. Admitted from the first ship-bearing
cheap step (not via tier aggregate allowlist).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from api.analytics.fleet.types import FleetShipClass, FleetShipRecord
from api.analytics.military_score_inference.count_lattice import (
    record_has_known_spec,
    records_by_class,
    unalibied_active_records,
)
from api.analytics.military_score_inference.models import CandidateAction, InferenceObservation
from api.analytics.military_score_inference.prior_fleet_decrease_candidates import (
    PriorFleetDecreaseCandidate,
    decrease_capacity_by_class,
    prior_fleet_decrease_candidates,
)
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    HULL_CLASSES,
    PublicScoreboardPairing,
    PublicScoreboardRow,
    RowLattice,
    TradeMatch,
    TransferMatch,
    classify_public_scoreboard_pairing,
    public_scoreboard_row_from_observation,
    row_lattice,
    transfer_budget_for_row,
)
from api.concepts.scoreboard_deltas import ReportedScoreboardDeltas, reported_scoreboard_deltas
from api.models.components import Beam, Engine, Hull, Torpedo
from api.models.game import GameSettings, TurnInfo
from api.models.player import Score
from api.models.ship import Ship

SHIP_DEPARTURE_ACTION_PREFIX = "ship_departure:"
TRADE_ACTION_PREFIX = "trade:"
ACQUIRED_SHIP_ACTION_PREFIX = "acquired:"


def public_scoreboard_rows_from_scores(
    scores: tuple[Score, ...] | list[Score],
    *,
    this_player_id: int,
    turn: TurnInfo,
) -> tuple[PublicScoreboardRow, ...]:
    """Pairing peers for ``this_player_id``; a peer whose deltas are not known is skipped."""
    rows: list[PublicScoreboardRow] = []
    for score in scores:
        if score.ownerid == this_player_id:
            continue
        reported = reported_scoreboard_deltas(score, turn)
        if reported is not None:
            rows.append(_public_scoreboard_row(score, reported))
    return tuple(rows)


def _public_scoreboard_row(score: Score, reported: ReportedScoreboardDeltas) -> PublicScoreboardRow:
    return PublicScoreboardRow(
        player_id=score.ownerid,
        warship_delta=reported.warship_delta,
        freighter_delta=reported.freighter_delta,
        military_delta_2x=reported.military_delta_2x,
        starbases=score.starbases,
        priority_point_delta=reported.priority_point_delta,
        planet_delta=reported.planet_delta,
        starbase_delta=reported.starbase_delta,
    )


@dataclass(frozen=True)
class IncomingAcquiredBudget:
    """Build-reserve ints and CP-SAT acquired caps from pin + ``excess_in``.

    Reserve ints subtract from the class build bound (``0`` = do not reserve
    that class). Solver caps are optional: ``None`` = no CP-SAT cap, ``0`` =
    hard disallow, ``N`` = cap at N.
    """

    reserved_warships: int
    reserved_freighters: int
    reserved_ships: int
    acquired_warship_cap: int | None
    acquired_freighter_cap: int | None
    acquired_ship_cap: int | None


@dataclass(frozen=True)
class ShipTransferCatalogFragment:
    """Transfer actions plus combo/departure caps from one pairing.

    ``reserved_incoming_*`` subtract from class build bounds (``0`` = do not
    reserve that class). ``acquired_*_cap`` are CP-SAT caps: ``None`` = no
    constraint, ``0`` = hard disallow.

    ``prior_*_departure_cap`` count every unalibied record of the class, priced
    or not. ``prior_departure_group_caps`` count the priced ones, by group.
    """

    actions: tuple[CandidateAction, ...]
    extra_warship_capacity: int
    extra_freighter_capacity: int
    reserved_incoming_warships: int
    reserved_incoming_freighters: int
    reserved_incoming_ships: int
    acquired_warship_cap: int | None
    acquired_freighter_cap: int | None
    acquired_ship_cap: int | None
    prior_warship_departure_cap: int
    prior_freighter_departure_cap: int
    prior_departure_group_caps: dict[str, int]


def ship_transfer_combo_capacity(
    lattice: RowLattice,
    warship_decrease_capacity: int,
    freighter_decrease_capacity: int,
) -> tuple[int, int, int, int, int]:
    """Warship/freighter extra combo capacity and reserved incoming acquired counts.

    Extra combo slots are caller-supplied departure capacity for each class that
    can depart, so loss+replace (net 0) can still build. Incoming acquired counts
    are reserved out of the build bound so they are not explained as ship-build
    combos. Reserved incoming is the budget's ``excess_in`` (class-split when
    ``RowLattice.arrival_class`` is known; unknown class reserves the total
    only). Pairing names counterparties; it does not size the reserve.
    """
    reserved = incoming_acquired_budget(lattice)
    return (
        warship_decrease_capacity if lattice.can_depart("warship") else 0,
        freighter_decrease_capacity if lattice.can_depart("freighter") else 0,
        reserved.reserved_warships,
        reserved.reserved_freighters,
        reserved.reserved_ships,
    )


def incoming_acquired_budget(lattice: RowLattice) -> IncomingAcquiredBudget:
    """One pin + ``excess_in`` decision for build reserves and solver caps.

    Idle-dock / dock-cap ``excess_in`` is the arrival budget. Class columns
    follow ``RowLattice.arrival_class``. Unknown class reserves neither
    class column (ints stay 0) and leaves class solver caps unconstrained.
    ``excess_in == 0`` forbids all acquired.
    """
    ships = lattice.budget.excess_in
    if ships == 0:
        return IncomingAcquiredBudget(
            reserved_warships=0,
            reserved_freighters=0,
            reserved_ships=0,
            acquired_warship_cap=0,
            acquired_freighter_cap=0,
            acquired_ship_cap=0,
        )
    pinned = lattice.arrival_class()
    if pinned == "warship":
        return IncomingAcquiredBudget(
            reserved_warships=ships,
            reserved_freighters=0,
            reserved_ships=ships,
            acquired_warship_cap=ships,
            acquired_freighter_cap=0,
            acquired_ship_cap=ships,
        )
    if pinned == "freighter":
        return IncomingAcquiredBudget(
            reserved_warships=0,
            reserved_freighters=ships,
            reserved_ships=ships,
            acquired_warship_cap=0,
            acquired_freighter_cap=ships,
            acquired_ship_cap=ships,
        )
    return IncomingAcquiredBudget(
        reserved_warships=0,
        reserved_freighters=0,
        reserved_ships=ships,
        acquired_warship_cap=None,
        acquired_freighter_cap=None,
        acquired_ship_cap=ships,
    )


def build_ship_transfer_catalog_fragment(
    observation: InferenceObservation,
    *,
    peer_rows: tuple[PublicScoreboardRow, ...],
    prior_fleet_records: tuple[FleetShipRecord, ...],
    this_turn_ships: Sequence[Ship],
    hulls_by_id: dict[int, Hull],
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
    settings: GameSettings | None = None,
) -> ShipTransferCatalogFragment:
    """Admit transfer actions and combo/departure caps from one pairing."""
    this_row = public_scoreboard_row_from_observation(observation)
    this_budget = transfer_budget_for_row(
        this_row,
        settings=settings,
        is_after_ship_limit=observation.is_after_ship_limit,
    )
    pairing = classify_public_scoreboard_pairing(
        this_row,
        peer_rows,
        settings=settings,
        is_after_ship_limit=observation.is_after_ship_limit,
    )
    lattice = row_lattice(this_row, this_budget, trades=pairing.trades)
    unalibied_records = unalibied_active_records(
        prior_fleet_records, this_turn_ships, observation.player_id
    )
    unalibied_by_class = records_by_class(unalibied_records, hulls_by_id)
    candidates = prior_fleet_decrease_candidates(
        unalibied_records,
        hulls_by_id=hulls_by_id,
        engines_by_id=engines_by_id,
        beams_by_id=beams_by_id,
        torpedos_by_id=torpedos_by_id,
    )
    actions: list[CandidateAction] = []
    actions.extend(_departure_actions(lattice, candidates))
    actions.extend(
        _trade_actions(
            pairing,
            candidates,
            observation,
            can_swap_warship=bool(unalibied_by_class["warship"]),
        )
    )
    actions.extend(_acquired_actions(pairing, observation.military_delta_2x))
    known_spec_warship_cap, known_spec_freighter_cap = _known_spec_decrease_capacity(
        unalibied_records,
        candidates,
    )
    extra_warship, extra_freighter, *_ = ship_transfer_combo_capacity(
        lattice,
        known_spec_warship_cap,
        known_spec_freighter_cap,
    )
    acquired = incoming_acquired_budget(lattice)
    return ShipTransferCatalogFragment(
        actions=tuple(action for action in actions if action.upper_bound > 0),
        extra_warship_capacity=extra_warship,
        extra_freighter_capacity=extra_freighter,
        reserved_incoming_warships=acquired.reserved_warships,
        reserved_incoming_freighters=acquired.reserved_freighters,
        reserved_incoming_ships=acquired.reserved_ships,
        acquired_warship_cap=acquired.acquired_warship_cap,
        acquired_freighter_cap=acquired.acquired_freighter_cap,
        acquired_ship_cap=acquired.acquired_ship_cap,
        prior_warship_departure_cap=len(unalibied_by_class["warship"]),
        prior_freighter_departure_cap=len(unalibied_by_class["freighter"]),
        prior_departure_group_caps=_prior_departure_group_caps(candidates),
    )


def _known_spec_decrease_capacity(
    records: tuple[FleetShipRecord, ...],
    candidates: tuple[PriorFleetDecreaseCandidate, ...],
) -> tuple[int, int]:
    """Replacement combo slots come from known spec, not unique-fill or envelopes."""
    known_ids = {record.record_id for record in records if record_has_known_spec(record)}
    return decrease_capacity_by_class(
        tuple(candidate for candidate in candidates if candidate.record_id in known_ids)
    )


def _prior_departure_group_caps(
    candidates: tuple[PriorFleetDecreaseCandidate, ...],
) -> dict[str, int]:
    """Record count per departure group, shared by departure and trade actions."""
    return {
        _prior_group_key(ship_class, kind, min_2x, max_2x): len(group)
        for ship_class in HULL_CLASSES
        for (kind, min_2x, max_2x), group in _group_candidates(candidates, ship_class).items()
    }


def _group_candidates(
    candidates: tuple[PriorFleetDecreaseCandidate, ...],
    ship_class: FleetShipClass,
) -> dict[tuple[str, int, int], list[PriorFleetDecreaseCandidate]]:
    grouped: dict[tuple[str, int, int], list[PriorFleetDecreaseCandidate]] = defaultdict(list)
    for candidate in candidates:
        if candidate.ship_class != ship_class:
            continue
        if candidate.is_point_military:
            key = ("point", candidate.score_delta_2x_min, candidate.score_delta_2x_max)
        else:
            key = ("envelope", candidate.score_delta_2x_min, candidate.score_delta_2x_max)
        grouped[key].append(candidate)
    return grouped


def _departure_score_bounds(kind: str, min_2x: int, max_2x: int) -> tuple[int, int, int]:
    """Negate construction military for a departure. Returns point, min, max."""
    if kind == "point":
        point = -min_2x
        return point, point, point
    return 0, -max_2x, -min_2x


def _military_id_suffix(kind: str, min_2x: int, max_2x: int) -> str:
    if kind == "point":
        return f"point:{min_2x}"
    return f"envelope:{min_2x}:{max_2x}"


def _prior_group_key(ship_class: FleetShipClass, kind: str, min_2x: int, max_2x: int) -> str:
    return f"{ship_class}:{_military_id_suffix(kind, min_2x, max_2x)}"


def _departing_group_action(
    *,
    action_id: str,
    label: str,
    kind: str,
    min_2x: int,
    max_2x: int,
    ship_class: FleetShipClass,
    upper_bound: int,
    counterparty_player_id: int | None = None,
    warship_delta: int | None = None,
    freighter_delta: int | None = None,
    departure_count: int = 1,
) -> CandidateAction:
    """One catalog action departing ``departure_count`` records from one group.

    The group key stays per-unit; the military envelope and prior-fleet usage
    scale with the departure count so a multi-ship action prices and consumes
    all of its departing records.
    """
    point, score_min, score_max = _departure_score_bounds(kind, min_2x, max_2x)
    point *= departure_count
    score_min *= departure_count
    score_max *= departure_count
    envelope = kind == "envelope"
    if warship_delta is None:
        warship_delta = -1 if ship_class == "warship" else 0
    if freighter_delta is None:
        freighter_delta = -1 if ship_class == "freighter" else 0
    return CandidateAction(
        id=action_id,
        label=label,
        score_delta_2x=point,
        warship_delta=warship_delta,
        freighter_delta=freighter_delta,
        score_delta_2x_min=score_min if envelope else None,
        score_delta_2x_max=score_max if envelope else None,
        counterparty_player_id=counterparty_player_id,
        prior_warship_usage=departure_count if ship_class == "warship" else 0,
        prior_freighter_usage=departure_count if ship_class == "freighter" else 0,
        prior_group_key=_prior_group_key(ship_class, kind, min_2x, max_2x),
        upper_bound=upper_bound,
    )


def _departure_actions(
    lattice: RowLattice,
    candidates: tuple[PriorFleetDecreaseCandidate, ...],
) -> list[CandidateAction]:
    """One action per prior-fleet group of each class that can depart.

    Each group is capped at its size. The class and build-count equations bound
    the total, so an unknown build count admits more departures than the drop.
    """
    return [
        _departing_group_action(
            action_id=_departure_action_id(ship_class, kind, min_2x, max_2x),
            label=_departure_label(ship_class, kind, min_2x, max_2x),
            kind=kind,
            min_2x=min_2x,
            max_2x=max_2x,
            ship_class=ship_class,
            upper_bound=len(group),
        )
        for ship_class in HULL_CLASSES
        if lattice.can_depart(ship_class)
        for (kind, min_2x, max_2x), group in _group_candidates(candidates, ship_class).items()
    ]


def _trade_actions(
    pairing: PublicScoreboardPairing,
    candidates: tuple[PriorFleetDecreaseCandidate, ...],
    observation: InferenceObservation,
    *,
    can_swap_warship: bool,
) -> list[CandidateAction]:
    """One swap action per same-class swap, or one action per group for a class flip.

    A swap needs only an unalibied warship (``can_swap_warship``), because it does
    not use the ship's value. A class flip needs a group of priced candidates.
    """
    actions: list[CandidateAction] = []
    for match in pairing.trades:
        if match.is_same_class_swap:
            if can_swap_warship:
                actions.append(_same_class_swap_action(match, observation))
            continue
        # A class-flip trade departs all k flipped ships in one action, so its
        # military envelope and prior-fleet usage scale by k.
        if match.warship_delta < 0:
            outgoing_class: FleetShipClass = "warship"
            departing_count = -match.warship_delta
        elif match.freighter_delta < 0:
            outgoing_class = "freighter"
            departing_count = -match.freighter_delta
        else:
            continue
        grouped = _group_candidates(candidates, outgoing_class)
        for (kind, min_2x, max_2x), group in grouped.items():
            if len(group) < departing_count:
                continue
            actions.append(
                _departing_group_action(
                    action_id=_trade_action_id(
                        outgoing_class, match.counterparty_player_id, kind, min_2x, max_2x
                    ),
                    label=_trade_label(outgoing_class, match.counterparty_player_id),
                    kind=kind,
                    min_2x=min_2x,
                    max_2x=max_2x,
                    ship_class=outgoing_class,
                    upper_bound=1,
                    counterparty_player_id=match.counterparty_player_id,
                    warship_delta=match.warship_delta,
                    freighter_delta=match.freighter_delta,
                    departure_count=departing_count,
                )
            )
    return actions


def _same_class_swap_action(
    match: TradeMatch,
    observation: InferenceObservation,
) -> CandidateAction:
    """One trade action per counterparty for a count-flat military swap.

    The swap's net military IS the observed delta -- what was given cannot be
    separated from what was received -- so prior-fleet groups are
    indistinguishable and would only multiply score-equivalent solutions. The
    swapped-out ship's group is unobservable, so the action carries no
    ``prior_group_key``; the class-level departure cap still applies through
    ``prior_warship_usage``. The label says "possible" because the swap is inferred
    from two matching military changes alone.
    """
    return CandidateAction(
        id=(
            f"{TRADE_ACTION_PREFIX}warship:with:{match.counterparty_player_id}:"
            f"swap:{observation.military_delta_2x}"
        ),
        label=f"Possible warship swap with player {match.counterparty_player_id}",
        score_delta_2x=observation.military_delta_2x,
        counterparty_player_id=match.counterparty_player_id,
        prior_warship_usage=1,
        upper_bound=1,
    )


def _incoming_military_envelope(match: TransferMatch, this_military_delta_2x: int) -> int:
    """Catalog incoming military keyed on pairing source.

    Raw-drop uses the counterparty's public drop. PP-gap uses this row's
    military (both rows may go up, so the donor drop is not a bound).
    """
    if match.source == "pp_gap":
        return max(0, this_military_delta_2x)
    return -match.counterparty_military_delta_2x


def _incoming_military_bounds(incoming_military_2x: int) -> tuple[int, int | None, int | None]:
    """Per-unit military for one acquired warship. Returns point, min, max.

    The counterparty's drop, or this row's own rise on a priority-point gap, is
    a total over the transferred warships, so each unit carries any share of it:
    an envelope [0, total] admits the true total for any incoming count >= 1.
    A non-positive total stays a point. This is the catalog search domain;
    emitted solution arithmetic tightens it against the other elements of that
    solution. A freighter scores no military and does not use this envelope.
    """
    if incoming_military_2x <= 0:
        return incoming_military_2x, None, None
    return 0, 0, incoming_military_2x


def _acquired_actions(
    pairing: PublicScoreboardPairing,
    this_military_delta_2x: int,
) -> list[CandidateAction]:
    """One action per donor and class; ``acquired_ship_cap`` bounds the classes together."""
    actions: list[CandidateAction] = []
    for match in pairing.transfers("acquired"):
        incoming_military = _incoming_military_envelope(match, this_military_delta_2x)
        for ship_class in HULL_CLASSES:
            max_transfer = match.limits.max_transfer(ship_class)
            if max_transfer == 0:
                continue
            is_warship = ship_class == "warship"
            point, min_2x, max_2x = (
                _incoming_military_bounds(incoming_military) if is_warship else (0, None, None)
            )
            actions.append(
                CandidateAction(
                    id=(
                        f"{ACQUIRED_SHIP_ACTION_PREFIX}{ship_class}:from:"
                        f"{match.counterparty_player_id}"
                    ),
                    label=f"Acquired {ship_class} from player {match.counterparty_player_id}",
                    score_delta_2x=point,
                    warship_delta=1 if is_warship else 0,
                    freighter_delta=0 if is_warship else 1,
                    score_delta_2x_min=min_2x,
                    score_delta_2x_max=max_2x,
                    counterparty_player_id=match.counterparty_player_id,
                    upper_bound=max_transfer,
                )
            )
    return actions


def _departure_action_id(ship_class: FleetShipClass, kind: str, min_2x: int, max_2x: int) -> str:
    return f"{SHIP_DEPARTURE_ACTION_PREFIX}{ship_class}:{_military_id_suffix(kind, min_2x, max_2x)}"


def _trade_action_id(
    ship_class: FleetShipClass,
    player_id: int,
    kind: str,
    min_2x: int,
    max_2x: int,
) -> str:
    return (
        f"{TRADE_ACTION_PREFIX}{ship_class}:with:{player_id}:"
        f"{_military_id_suffix(kind, min_2x, max_2x)}"
    )


def _departure_label(ship_class: FleetShipClass, kind: str, min_2x: int, max_2x: int) -> str:
    if kind == "point":
        return f"Ship departure ({ship_class})"
    return f"Ship departure ({ship_class}, envelope {min_2x}-{max_2x})"


def _trade_label(ship_class: FleetShipClass, player_id: int) -> str:
    return f"Trade {ship_class} with player {player_id}"
