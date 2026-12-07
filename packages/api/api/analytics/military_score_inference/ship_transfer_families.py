"""Catalog actions for ship loss, gift, trade, and acquired ship.

Departures are prior-fleet decrease candidates, not inverted ship-build combos.
Families are ranked ``solutions[]`` actions with counterparty player id when
pairing pins a row. Admitted from the first ship-bearing cheap step (not via
tier aggregate allowlist).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from api.analytics.fleet.types import FleetShipClass, FleetShipRecord
from api.analytics.military_score_inference.count_lattice import record_has_known_spec
from api.analytics.military_score_inference.models import CandidateAction, InferenceObservation
from api.analytics.military_score_inference.prior_fleet_decrease_candidates import (
    PriorFleetDecreaseCandidate,
    decrease_capacity_by_class,
    prior_fleet_decrease_candidates,
)
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    PairingMatch,
    PublicScoreboardPairing,
    PublicScoreboardRow,
    TransferBudget,
    classify_public_scoreboard_pairing,
    public_scoreboard_row_from_observation,
    transfer_budget_for_row,
    unique_incoming_class,
)
from api.concepts.scoreboard_deltas import ReportedScoreboardDeltas, reported_scoreboard_deltas
from api.models.components import Beam, Engine, Hull, Torpedo
from api.models.game import GameSettings, TurnInfo
from api.models.player import Score

SHIP_LOSS_ACTION_PREFIX = "ship_loss:"
GIFT_ACTION_PREFIX = "gift:"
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
    observation: InferenceObservation,
    warship_decrease_capacity: int,
    freighter_decrease_capacity: int,
    *,
    this_budget: TransferBudget,
) -> tuple[int, int, int, int, int]:
    """Warship/freighter extra combo capacity and reserved incoming acquired counts.

    Extra combo slots are caller-supplied departure capacity when the class did
    not grow, so loss+replace (net 0) can still build. Incoming acquired counts
    are reserved out of the build bound so they are not explained as ship-build
    combos. Reserved incoming is ``this_budget.excess_in`` (class-split when the
    receiver residual pins warship or freighter; unknown class reserves the
    total only). Pairing names counterparties; it does not size the reserve.
    """
    extra_warship = warship_decrease_capacity
    extra_freighter = freighter_decrease_capacity
    if observation.warship_delta > 0:
        extra_warship = 0
    if observation.freighter_delta > 0:
        extra_freighter = 0
    reserved = incoming_acquired_budget(
        public_scoreboard_row_from_observation(observation),
        this_budget,
    )
    return (
        extra_warship,
        extra_freighter,
        reserved.reserved_warships,
        reserved.reserved_freighters,
        reserved.reserved_ships,
    )


def incoming_acquired_budget(
    this_row: PublicScoreboardRow,
    this_budget: TransferBudget,
) -> IncomingAcquiredBudget:
    """One pin + ``excess_in`` decision for build reserves and solver caps.

    Idle-dock / dock-cap ``excess_in`` is the arrival budget. Class columns
    follow the receiver residual when unique. Unknown class reserves neither
    class column (ints stay 0) and leaves class solver caps unconstrained.
    ``excess_in == 0`` forbids all acquired.
    """
    ships = this_budget.excess_in
    if ships == 0:
        return IncomingAcquiredBudget(
            reserved_warships=0,
            reserved_freighters=0,
            reserved_ships=0,
            acquired_warship_cap=0,
            acquired_freighter_cap=0,
            acquired_ship_cap=0,
        )
    pinned = unique_incoming_class(this_row)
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
    candidates = prior_fleet_decrease_candidates(
        prior_fleet_records,
        hulls_by_id=hulls_by_id,
        engines_by_id=engines_by_id,
        beams_by_id=beams_by_id,
        torpedos_by_id=torpedos_by_id,
    )
    actions: list[CandidateAction] = []
    actions.extend(_loss_actions(observation, pairing, candidates))
    actions.extend(_gift_actions(pairing, candidates))
    actions.extend(_trade_actions(pairing, candidates, observation))
    actions.extend(_acquired_actions(pairing, observation.military_delta_2x))
    prior_warship_departure_cap, prior_freighter_departure_cap = decrease_capacity_by_class(
        candidates
    )
    known_spec_warship_cap, known_spec_freighter_cap = _known_spec_decrease_capacity(
        prior_fleet_records,
        candidates,
    )
    extra_warship, extra_freighter, *_ = ship_transfer_combo_capacity(
        observation,
        known_spec_warship_cap,
        known_spec_freighter_cap,
        this_budget=this_budget,
    )
    acquired = incoming_acquired_budget(this_row, this_budget)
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
        prior_warship_departure_cap=prior_warship_departure_cap,
        prior_freighter_departure_cap=prior_freighter_departure_cap,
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
    """Record count per departure group, shared across loss/gift/trade families."""
    return {
        _prior_group_key(ship_class, kind, min_2x, max_2x): len(group)
        for ship_class in ("warship", "freighter")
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


def _departure_action(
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
    exclusive_class_group: str | None = None,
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
        exclusive_class_group=exclusive_class_group,
        upper_bound=upper_bound,
    )


def _loss_actions(
    observation: InferenceObservation,
    pairing: PublicScoreboardPairing,
    candidates: tuple[PriorFleetDecreaseCandidate, ...],
) -> list[CandidateAction]:
    actions: list[CandidateAction] = []
    for ship_class, unmatched, net in (
        ("warship", pairing.unmatched_warship_drop, observation.warship_delta),
        ("freighter", pairing.unmatched_freighter_drop, observation.freighter_delta),
    ):
        if unmatched > 0:
            class_upper = unmatched
        elif net == 0 and not any(match.family == "trade" for match in pairing.matches):
            class_upper = None
        else:
            continue
        grouped = _group_candidates(candidates, ship_class)
        for (kind, min_2x, max_2x), group in grouped.items():
            upper = len(group) if class_upper is None else min(class_upper, len(group))
            if upper <= 0:
                continue
            actions.append(
                _departure_action(
                    action_id=_loss_action_id(ship_class, kind, min_2x, max_2x),
                    label=_loss_label(ship_class, kind, min_2x, max_2x),
                    kind=kind,
                    min_2x=min_2x,
                    max_2x=max_2x,
                    ship_class=ship_class,
                    upper_bound=upper,
                )
            )
    return actions


def _gift_actions(
    pairing: PublicScoreboardPairing,
    candidates: tuple[PriorFleetDecreaseCandidate, ...],
) -> list[CandidateAction]:
    actions: list[CandidateAction] = []
    for match in pairing.matches:
        if match.family != "gift":
            continue
        exclusive_group = (
            f"gift:{match.counterparty_player_id}" if match.is_unpinned_class_choice() else None
        )
        for ship_class, needed in _gift_class_counts(match):
            grouped = _group_candidates(candidates, ship_class)
            for (kind, min_2x, max_2x), group in grouped.items():
                actions.append(
                    _departure_action(
                        action_id=_gift_action_id(
                            ship_class, match.counterparty_player_id, kind, min_2x, max_2x
                        ),
                        label=_gift_label(ship_class, match.counterparty_player_id),
                        kind=kind,
                        min_2x=min_2x,
                        max_2x=max_2x,
                        ship_class=ship_class,
                        upper_bound=min(needed, len(group)),
                        counterparty_player_id=match.counterparty_player_id,
                        exclusive_class_group=exclusive_group,
                    )
                )
    return actions


def _trade_actions(
    pairing: PublicScoreboardPairing,
    candidates: tuple[PriorFleetDecreaseCandidate, ...],
    observation: InferenceObservation,
) -> list[CandidateAction]:
    actions: list[CandidateAction] = []
    for match in pairing.matches:
        if match.family != "trade":
            continue
        if match.warship_delta == 0 and match.freighter_delta == 0:
            swap = _same_class_swap_action(match, candidates, observation)
            if swap is not None:
                actions.append(swap)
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
                _departure_action(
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
    match: PairingMatch,
    candidates: tuple[PriorFleetDecreaseCandidate, ...],
    observation: InferenceObservation,
) -> CandidateAction | None:
    """One trade action per counterparty for a count-flat military swap.

    The swap's net military IS the observed delta -- what was given cannot be
    separated from what was received -- so prior-fleet groups are
    indistinguishable and would only multiply score-equivalent solutions. The
    swapped-out ship's group is unobservable, so the action carries no
    ``prior_group_key``; the class-level departure cap still applies through
    ``prior_warship_usage``.
    """
    if not any(candidate.ship_class == "warship" for candidate in candidates):
        return None
    return CandidateAction(
        id=(
            f"{TRADE_ACTION_PREFIX}warship:with:{match.counterparty_player_id}:"
            f"swap:{observation.military_delta_2x}"
        ),
        label=_trade_label("warship", match.counterparty_player_id),
        score_delta_2x=observation.military_delta_2x,
        counterparty_player_id=match.counterparty_player_id,
        prior_warship_usage=1,
        upper_bound=1,
    )


def _incoming_military_envelope(match: PairingMatch, this_military_delta_2x: int) -> int:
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


def _freighter_acquisition_military() -> tuple[int, None, None]:
    """An acquired freighter contributes no military score."""
    return 0, None, None


def _gift_class_counts(match: PairingMatch) -> tuple[tuple[FleetShipClass, int], ...]:
    """Outgoing class counts for one gift match. Unknown class yields both alternatives."""
    if match.is_unpinned_class_choice():
        return (("warship", match.transfer_count), ("freighter", match.transfer_count))
    counts: list[tuple[FleetShipClass, int]] = []
    if match.warship_delta < 0:
        counts.append(("warship", -match.warship_delta))
    if match.freighter_delta < 0:
        counts.append(("freighter", -match.freighter_delta))
    return tuple(counts)


def _acquired_class_action(
    match: PairingMatch,
    *,
    ship_class: FleetShipClass,
    upper_bound: int,
    point: int,
    min_2x: int | None,
    max_2x: int | None,
    exclusive_class_group: str | None,
) -> CandidateAction:
    return CandidateAction(
        id=f"{ACQUIRED_SHIP_ACTION_PREFIX}{ship_class}:from:{match.counterparty_player_id}",
        label=f"Acquired {ship_class} from player {match.counterparty_player_id}",
        score_delta_2x=point,
        warship_delta=1 if ship_class == "warship" else 0,
        freighter_delta=1 if ship_class == "freighter" else 0,
        score_delta_2x_min=min_2x,
        score_delta_2x_max=max_2x,
        counterparty_player_id=match.counterparty_player_id,
        exclusive_class_group=exclusive_class_group,
        upper_bound=upper_bound,
    )


def _acquired_actions(
    pairing: PublicScoreboardPairing,
    this_military_delta_2x: int,
) -> list[CandidateAction]:
    actions: list[CandidateAction] = []
    for match in pairing.matches:
        if match.family != "acquired":
            continue
        incoming_military = _incoming_military_envelope(match, this_military_delta_2x)
        warship_point, warship_min, warship_max = _incoming_military_bounds(incoming_military)
        freighter_point, freighter_min, freighter_max = _freighter_acquisition_military()
        if match.is_unpinned_class_choice():
            group = f"acquired:{match.counterparty_player_id}"
            actions.append(
                _acquired_class_action(
                    match,
                    ship_class="warship",
                    upper_bound=match.transfer_count,
                    point=warship_point,
                    min_2x=warship_min,
                    max_2x=warship_max,
                    exclusive_class_group=group,
                )
            )
            actions.append(
                _acquired_class_action(
                    match,
                    ship_class="freighter",
                    upper_bound=match.transfer_count,
                    point=freighter_point,
                    min_2x=freighter_min,
                    max_2x=freighter_max,
                    exclusive_class_group=group,
                )
            )
            continue
        if match.warship_delta > 0:
            actions.append(
                _acquired_class_action(
                    match,
                    ship_class="warship",
                    upper_bound=match.warship_delta,
                    point=warship_point,
                    min_2x=warship_min,
                    max_2x=warship_max,
                    exclusive_class_group=None,
                )
            )
        if match.freighter_delta > 0:
            actions.append(
                _acquired_class_action(
                    match,
                    ship_class="freighter",
                    upper_bound=match.freighter_delta,
                    point=freighter_point,
                    min_2x=freighter_min,
                    max_2x=freighter_max,
                    exclusive_class_group=None,
                )
            )
    return actions


def _loss_action_id(ship_class: FleetShipClass, kind: str, min_2x: int, max_2x: int) -> str:
    return f"{SHIP_LOSS_ACTION_PREFIX}{ship_class}:{_military_id_suffix(kind, min_2x, max_2x)}"


def _gift_action_id(
    ship_class: FleetShipClass,
    player_id: int,
    kind: str,
    min_2x: int,
    max_2x: int,
) -> str:
    return (
        f"{GIFT_ACTION_PREFIX}{ship_class}:to:{player_id}:"
        f"{_military_id_suffix(kind, min_2x, max_2x)}"
    )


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


def _loss_label(ship_class: FleetShipClass, kind: str, min_2x: int, max_2x: int) -> str:
    if kind == "point":
        return f"Ship loss ({ship_class})"
    return f"Ship loss ({ship_class}, envelope {min_2x}-{max_2x})"


def _gift_label(ship_class: FleetShipClass, player_id: int) -> str:
    return f"Gift {ship_class} to player {player_id}"


def _trade_label(ship_class: FleetShipClass, player_id: int) -> str:
    return f"Trade {ship_class} with player {player_id}"
