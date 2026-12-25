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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from api.analytics.fleet.types import (
    CounterpartyFleet,
    CounterpartyFleetLoader,
    FleetShipClass,
    FleetShipRecord,
)
from api.analytics.military_score_inference.count_lattice import (
    record_has_known_spec,
    records_by_class,
    unalibied_active_records,
)
from api.analytics.military_score_inference.donor_arrivals import (
    DonorLedgerCoverage,
    DonorLedgerReading,
    read_donor_ledger,
)
from api.analytics.military_score_inference.military_score_window import (
    ExactMilitaryScoreWindow,
    military_window_top_2x,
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
from api.analytics.military_score_inference.recorded_arrival_reach import (
    cheapest_warship_cost_2x,
    row_can_offer_recorded_arrivals,
)
from api.analytics.military_score_inference.recorded_arrivals import RecordedArrivals
from api.concepts.scoreboard_deltas import ReportedScoreboardDeltas, reported_scoreboard_deltas
from api.concepts.ship_build_military import warship_construction_envelope_2x
from api.models.components import Beam, Engine, Hull, Torpedo
from api.models.game import GameSettings, TurnInfo
from api.models.player import Score
from api.models.ship import Ship

SHIP_DEPARTURE_ACTION_PREFIX = "ship_departure:"
TRADE_ACTION_PREFIX = "trade:"
ACQUIRED_SHIP_ACTION_PREFIX = "acquired:"

_NO_LEDGER = CounterpartyFleet(status="missing", active_records=())


def is_warship_arrival(action: CandidateAction) -> bool:
    """Whether the action is a warship acquired from another player."""
    return action.warship_delta > 0 and action.id.startswith(ACQUIRED_SHIP_ACTION_PREFIX)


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
class ShipTransferCatalogFragment:
    """Transfer actions plus combo/departure caps from one pairing.

    ``extra_*_capacity`` are build slots that replace a departed ship, so
    loss+replace (net 0) can still build.

    ``reserved_incoming_*`` are the fewest forced arrivals of each class. They
    subtract from the class build bounds, so an arrival is not explained as a
    ship-build combo. ``acquired_*_cap`` are the most forced arrivals of each class
    and in total, as CP-SAT caps. Pairing names the donors; it sizes neither.

    ``prior_*_departure_cap`` count every unalibied record of the class, priced
    or not. ``prior_departure_group_caps`` count the priced ones, by group.

    ``cheapest_warship_cost_2x`` is the least military the row's added warships can
    have when the arrivals are the ones offered in ``actions``. It is None when no
    warship arrival is forced or the donors cannot fill them. ``donor_ledgers`` has one
    entry per warship donor, in pairing order, and none when no warship arrival is forced.
    """

    actions: tuple[CandidateAction, ...]
    extra_warship_capacity: int
    extra_freighter_capacity: int
    reserved_incoming_warships: int
    reserved_incoming_freighters: int
    acquired_warship_cap: int
    acquired_freighter_cap: int
    acquired_ship_cap: int
    prior_warship_departure_cap: int
    prior_freighter_departure_cap: int
    prior_departure_group_caps: dict[str, int]
    cheapest_warship_cost_2x: int | None
    donor_ledgers: tuple[DonorLedgerCoverage, ...]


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
    buildable_hull_ids: frozenset[int],
    settings: GameSettings | None = None,
    load_counterparty_fleet: CounterpartyFleetLoader | None = None,
    window_top_2x: int | None = None,
) -> ShipTransferCatalogFragment:
    """Admit transfer actions and combo/departure caps from one pairing.

    ``load_counterparty_fleet`` reads each warship donor's ledger once. None gives every
    donor an interval. ``buildable_hull_ids`` are all the hulls the player can build, not
    those of one ladder step. ``window_top_2x`` is the highest total the row's solve
    accepts, by default the top of the exact window.
    """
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
    arrivals = lattice.forced_arrivals
    donor_readings: tuple[DonorLedgerReading, ...] = ()
    cheapest_build_2x = None
    if arrivals.warship_max > 0:
        donor_readings = tuple(
            read_donor_ledger(
                load_counterparty_fleet(donor_id) if load_counterparty_fleet else _NO_LEDGER,
                this_turn_ships,
                donor_player_id=donor_id,
                receiver_player_id=observation.player_id,
                hulls_by_id=hulls_by_id,
                engines_by_id=engines_by_id,
                beams_by_id=beams_by_id,
                torpedos_by_id=torpedos_by_id,
            )
            for donor_id in _warship_donor_ids(pairing)
        )
        build_envelope = warship_construction_envelope_2x(
            hulls_by_id=hulls_by_id,
            engines_by_id=engines_by_id,
            beams_by_id=beams_by_id,
            torpedos_by_id=torpedos_by_id,
            buildable_hull_ids=buildable_hull_ids,
        )
        cheapest_build_2x = None if build_envelope is None else build_envelope[0]
    acquired_actions, cheapest_cost_2x = _offered_acquired_actions(
        pairing,
        observation,
        warship_arrivals=arrivals.warship_max,
        recorded_by_donor={
            reading.coverage.player_id: reading.recorded_arrivals
            for reading in donor_readings
            if reading.recorded_arrivals is not None
        },
        cheapest_build_2x=cheapest_build_2x,
        window_top_2x=(
            military_window_top_2x(
                ExactMilitaryScoreWindow(),
                rhs=observation.military_delta_2x,
                slack=observation.military_partition_slack_2x,
            )
            if window_top_2x is None
            else window_top_2x
        ),
    )
    actions.extend(acquired_actions)
    known_spec_warship_cap, known_spec_freighter_cap = _known_spec_decrease_capacity(
        unalibied_records,
        candidates,
    )
    return ShipTransferCatalogFragment(
        actions=tuple(action for action in actions if action.upper_bound > 0),
        extra_warship_capacity=known_spec_warship_cap if lattice.can_depart("warship") else 0,
        extra_freighter_capacity=(
            known_spec_freighter_cap if lattice.can_depart("freighter") else 0
        ),
        reserved_incoming_warships=arrivals.min_transfer("warship"),
        reserved_incoming_freighters=arrivals.min_transfer("freighter"),
        acquired_warship_cap=arrivals.warship_max,
        acquired_freighter_cap=arrivals.freighter_max,
        acquired_ship_cap=arrivals.total,
        prior_warship_departure_cap=len(unalibied_by_class["warship"]),
        prior_freighter_departure_cap=len(unalibied_by_class["freighter"]),
        prior_departure_group_caps=_prior_departure_group_caps(candidates),
        cheapest_warship_cost_2x=cheapest_cost_2x,
        donor_ledgers=tuple(reading.coverage for reading in donor_readings),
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


def _warship_donor_ids(pairing: PublicScoreboardPairing) -> tuple[int, ...]:
    return tuple(
        match.counterparty_player_id
        for match in pairing.transfers("acquired")
        if match.limits.max_transfer("warship") > 0
    )


def _offered_acquired_actions(
    pairing: PublicScoreboardPairing,
    observation: InferenceObservation,
    *,
    warship_arrivals: int,
    recorded_by_donor: Mapping[int, RecordedArrivals],
    cheapest_build_2x: int | None,
    window_top_2x: int,
) -> tuple[list[CandidateAction], int | None]:
    """The row's acquired actions, and the least military its added warships can have with them.

    A donor in ``recorded_by_donor`` offers its recorded values and every other one an
    interval. When the row cannot offer recorded ships, because it cannot afford the
    cheapest combination or takes too many ships, all donors offer an interval. The cost
    is None when the row has no forced warship arrival.
    """

    def cost_2x(actions: list[CandidateAction]) -> int | None:
        if warship_arrivals == 0:
            return None
        return cheapest_warship_cost_2x(
            [action for action in actions if is_warship_arrival(action)],
            arrival_count=warship_arrivals,
            build_count=observation.warship_delta - warship_arrivals,
            cheapest_build_2x=cheapest_build_2x,
        )

    recorded = _acquired_actions(
        pairing,
        observation.military_delta_2x,
        recorded_by_donor,
        warship_arrivals=warship_arrivals,
    )
    recorded_cost_2x = cost_2x(recorded)
    if row_can_offer_recorded_arrivals(
        recorded_cost_2x, arrival_count=warship_arrivals, window_top_2x=window_top_2x
    ):
        return recorded, recorded_cost_2x
    intervals = _acquired_actions(
        pairing, observation.military_delta_2x, {}, warship_arrivals=warship_arrivals
    )
    return intervals, cost_2x(intervals)


def _acquired_actions(
    pairing: PublicScoreboardPairing,
    this_military_delta_2x: int,
    recorded_by_donor: Mapping[int, RecordedArrivals],
    *,
    warship_arrivals: int,
) -> list[CandidateAction]:
    """One action per donor and class; ``acquired_ship_cap`` bounds the classes together.

    A donor's warship action has its recorded values when ``recorded_by_donor`` gives
    them, and then takes at most as many ships as there are records, and as the row's
    ``warship_arrivals``: a higher bound only adds totals no solution can use.
    """
    actions: list[CandidateAction] = []
    for match in pairing.transfers("acquired"):
        incoming_military = _incoming_military_envelope(match, this_military_delta_2x)
        for ship_class in HULL_CLASSES:
            max_transfer = match.limits.max_transfer(ship_class)
            if max_transfer == 0:
                continue
            is_warship = ship_class == "warship"
            recorded = recorded_by_donor.get(match.counterparty_player_id) if is_warship else None
            point, min_2x, max_2x = (
                _incoming_military_bounds(incoming_military)
                if is_warship and recorded is None
                else (0, None, None)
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
                    upper_bound=(
                        max_transfer
                        if recorded is None
                        else min(max_transfer, len(recorded.records), warship_arrivals)
                    ),
                    recorded_arrivals=recorded,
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
