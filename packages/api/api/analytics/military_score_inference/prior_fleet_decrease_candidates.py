"""Prior-fleet decrease candidates for ship departures and trades.

Active fleet ship records on the prior-turn acquisition ledger that this turn
does not show still owned by the player (``unalibied_active_records``). Hull-known
or option-set-bounded records contribute that military; unknown-hull inferred
records contribute only that record's envelope. The race build catalog is not
a source of departing hulls.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from api.analytics.fleet.field_constraints import (
    known_non_negative_component_id,
    known_positive_component_id,
)
from api.analytics.fleet.ship_class import record_ship_class
from api.analytics.fleet.types import (
    FleetBuildOptionSet,
    FleetShipClass,
    FleetShipRecord,
)
from api.analytics.military_score_inference.fleet_record_pricing import (
    option_set_military_2x,
    unique_option_hull_id,
)
from api.concepts.hulls import (
    is_generic_freighter_sentinel_hull_id,
    is_unknown_military_ship_sentinel_hull_id,
)
from api.models.components import Beam, Engine, Hull, Torpedo


@dataclass(frozen=True)
class PriorFleetDecreaseCandidate:
    record_id: str
    ship_class: FleetShipClass
    score_delta_2x_min: int
    score_delta_2x_max: int

    @property
    def is_point_military(self) -> bool:
        return self.score_delta_2x_min == self.score_delta_2x_max


def prior_fleet_decrease_candidates(
    unalibied_records: tuple[FleetShipRecord, ...],
    *,
    hulls_by_id: dict[int, Hull],
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
) -> tuple[PriorFleetDecreaseCandidate, ...]:
    """The records that have a class and a departure military value or envelope."""
    candidates: list[PriorFleetDecreaseCandidate] = []
    for record in unalibied_records:
        ship_class = record_ship_class(record, hulls_by_id)
        if ship_class is None:
            continue
        military = _departure_military_2x(
            record,
            ship_class=ship_class,
            hulls_by_id=hulls_by_id,
            engines_by_id=engines_by_id,
            beams_by_id=beams_by_id,
            torpedos_by_id=torpedos_by_id,
        )
        if military is None:
            continue
        min_2x, max_2x = military
        candidates.append(
            PriorFleetDecreaseCandidate(
                record_id=record.record_id,
                ship_class=ship_class,
                score_delta_2x_min=min_2x,
                score_delta_2x_max=max_2x,
            )
        )
    return tuple(candidates)


def decrease_capacity_by_class(
    candidates: tuple[PriorFleetDecreaseCandidate, ...],
) -> tuple[int, int]:
    """Return (warship_count, freighter_count) of decrease candidates."""
    warships = sum(1 for candidate in candidates if candidate.ship_class == "warship")
    freighters = sum(1 for candidate in candidates if candidate.ship_class == "freighter")
    return warships, freighters


def _departure_military_2x(
    record: FleetShipRecord,
    *,
    ship_class: FleetShipClass,
    hulls_by_id: dict[int, Hull],
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
) -> tuple[int, int] | None:
    option_envelope = option_set_envelope_2x(record.build_option_sets)
    point = _known_fill_military_2x(
        record,
        hulls_by_id=hulls_by_id,
        engines_by_id=engines_by_id,
        beams_by_id=beams_by_id,
        torpedos_by_id=torpedos_by_id,
    )
    if point is not None:
        return point, point
    if option_envelope is not None:
        return option_envelope
    if ship_class == "freighter":
        return 0, 0
    return None


def option_set_envelope_2x(
    option_sets: list[FleetBuildOptionSet],
) -> tuple[int, int] | None:
    """Inclusive military 2x envelope across option sets that both publish min and max."""
    mins: list[int] = []
    maxes: list[int] = []
    for option_set in option_sets:
        if option_set.military_score_delta_2x_min is None:
            continue
        if option_set.military_score_delta_2x_max is None:
            continue
        mins.append(option_set.military_score_delta_2x_min)
        maxes.append(option_set.military_score_delta_2x_max)
    if not mins:
        return None
    return min(mins), max(maxes)


def _known_fill_military_2x(
    record: FleetShipRecord,
    *,
    hulls_by_id: dict[int, Hull],
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
) -> int | None:
    hull_id = known_positive_component_id(record.fields.hull)
    if hull_id is None:
        hull_id = unique_option_hull_id(record.build_option_sets)
    if hull_id is None:
        return None
    if is_generic_freighter_sentinel_hull_id(hull_id):
        return 0
    if is_unknown_military_ship_sentinel_hull_id(hull_id):
        return None
    hull = hulls_by_id.get(hull_id)
    if hull is None:
        return None
    option_set = _unique_bounded_option_set(record.build_option_sets, hull_id=hull_id)
    if option_set is None:
        return None
    engine_id = known_positive_component_id(record.fields.engine)
    beam_id = known_non_negative_component_id(record.fields.beams)
    torp_id = known_non_negative_component_id(record.fields.launchers)
    return option_set_military_2x(
        replace(
            option_set,
            engine_id=option_set.engine_id if engine_id is None else engine_id,
            beam_id=option_set.beam_id if beam_id is None else beam_id,
            torp_id=option_set.torp_id if torp_id is None else torp_id,
        ),
        hull=hull,
        engines_by_id=engines_by_id,
        beams_by_id=beams_by_id,
        torpedos_by_id=torpedos_by_id,
    )


def _unique_bounded_option_set(
    option_sets: list[FleetBuildOptionSet],
    *,
    hull_id: int,
) -> FleetBuildOptionSet | None:
    matching = [option_set for option_set in option_sets if option_set.hull_id == hull_id]
    if len(matching) != 1:
        return None
    return matching[0]
