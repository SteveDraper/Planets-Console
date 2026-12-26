"""Construction military values of a fleet ship record.

Prices the ship a record describes: hull, engine and mounts. Ammunition aboard is
not part of it. A fleet option set is one possible fit of the record's ship.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from api.analytics.fleet.field_constraints import known_non_negative_component_id
from api.analytics.fleet.observation_option_locks import (
    observation_locks_from_record,
    option_sets_respecting_locks,
)
from api.analytics.fleet.types import FleetBuildOptionSet, FleetShipRecord
from api.concepts.ship_build_military import (
    ship_build_military_score_delta_2x,
    warship_fill_values_2x,
)
from api.models.components import Beam, Engine, Hull, Torpedo


@dataclass(frozen=True, slots=True)
class RecordMilitaryValues:
    """The military 2x values a record's ship can have as a warship.

    ``values_2x`` is never empty, and its values are ascending, distinct and positive.
    ``is_inferred`` is true when an option set behind them came from score inference,
    which keeps only its best-ranked builds, so the true value can be missing.
    """

    values_2x: tuple[int, ...]
    is_inferred: bool


def record_military_values_2x(
    record: FleetShipRecord,
    *,
    hulls_by_id: dict[int, Hull],
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
) -> RecordMilitaryValues | None:
    """The values a record's ship can have as a warship, or None when it is unpriced.

    Each option set with a full fit gives its value, and partial sets then add
    nothing. Without a full fit, a known hull gives the value of every legal
    warship fill that agrees with what the record fixes. A record with no known
    hull, or with no fit that counts as a warship, is unpriced.
    """
    option_sets = _option_sets_agreeing_with_record(record)
    full_fits = tuple(
        option_set
        for option_set in option_sets
        if _is_full_fit(
            option_set,
            hulls_by_id=hulls_by_id,
            engines_by_id=engines_by_id,
            beams_by_id=beams_by_id,
            torpedos_by_id=torpedos_by_id,
        )
    )
    values: set[int] = set()
    if full_fits:
        for option_set in full_fits:
            military_2x = option_set_military_2x(
                option_set,
                hull=hulls_by_id[option_set.hull_id],
                engines_by_id=engines_by_id,
                beams_by_id=beams_by_id,
                torpedos_by_id=torpedos_by_id,
            )
            # A fit that scores nothing is not a warship on the scoreboard.
            if military_2x:
                values.add(military_2x)
    else:
        hull = hulls_by_id.get(unique_option_hull_id(option_sets))
        if hull is None:
            return None
        for option_set in option_sets:
            values.update(
                warship_fill_values_2x(
                    hull,
                    engines_by_id=engines_by_id,
                    beams_by_id=beams_by_id,
                    torpedos_by_id=torpedos_by_id,
                    engine_id=option_set.engine_id,
                    beam_id=option_set.beam_id,
                    torp_id=option_set.torp_id,
                    beam_count=option_set.beam_count,
                    launcher_count=option_set.launcher_count,
                )
            )
    if not values:
        return None
    return RecordMilitaryValues(
        values_2x=tuple(sorted(values)),
        is_inferred=any(
            option_set.combo_id is not None for option_set in (full_fits or option_sets)
        ),
    )


def option_set_military_2x(
    option_set: FleetBuildOptionSet,
    *,
    hull: Hull,
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
) -> int | None:
    """Military 2x value of one option set fitted on ``hull``.

    None when the engine or a mount count is not known. A counted mount whose
    component is not known adds nothing to the value.
    """
    engine = engines_by_id.get(option_set.engine_id)
    if engine is None or option_set.beam_count is None or option_set.launcher_count is None:
        return None
    return ship_build_military_score_delta_2x(
        hull,
        engine,
        beams_by_id.get(option_set.beam_id),
        torpedos_by_id.get(option_set.torp_id),
        beam_count=option_set.beam_count,
        launcher_count=option_set.launcher_count,
    )


def unique_option_hull_id(
    option_sets: list[FleetBuildOptionSet] | tuple[FleetBuildOptionSet, ...],
) -> int | None:
    """The one hull id the option sets name, or None when they name none or several."""
    hull_ids = {option_set.hull_id for option_set in option_sets if option_set.hull_id is not None}
    if len(hull_ids) != 1:
        return None
    return next(iter(hull_ids))


def _option_sets_agreeing_with_record(
    record: FleetShipRecord,
) -> tuple[FleetBuildOptionSet, ...]:
    """The record's option sets with its known fields merged in, less those they contradict.

    When none is left, the one set returned holds just the known fields.
    """
    # The count locks are not observations: they are the positive counts the option
    # sets themselves share, so they would only drop alternatives with an empty mount.
    locks = replace(observation_locks_from_record(record), beam_count=None, launcher_count=None)
    known_beam_id = known_non_negative_component_id(record.fields.beams)
    known_torp_id = known_non_negative_component_id(record.fields.launchers)
    agreeing = [
        option_set
        for option_set in option_sets_respecting_locks(record.build_option_sets, locks)
        if _mount_agrees(known_beam_id, option_set.beam_count)
        and _mount_agrees(known_torp_id, option_set.launcher_count)
    ]
    known_fields = FleetBuildOptionSet(
        hull_id=locks.hull_id,
        engine_id=locks.engine_id,
        beam_id=locks.beam_id,
        torp_id=locks.torp_id,
    )
    return tuple(
        replace(
            option_set,
            beam_count=0 if known_beam_id == 0 else option_set.beam_count,
            launcher_count=0 if known_torp_id == 0 else option_set.launcher_count,
        )
        for option_set in agreeing or [known_fields]
    )


def _mount_agrees(known_component_id: int | None, count: int | None) -> bool:
    """Whether a mount count fits the component seen there: 0 is a confirmed empty mount."""
    if known_component_id is None or count is None:
        return True
    return (known_component_id == 0) == (count == 0)


def _is_full_fit(
    option_set: FleetBuildOptionSet,
    *,
    hulls_by_id: dict[int, Hull],
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
) -> bool:
    """Whether the hull, the engine and every mount are known catalog parts."""
    return (
        option_set.hull_id in hulls_by_id
        and option_set.engine_id in engines_by_id
        and _is_known_mount(option_set.beam_count, option_set.beam_id, beams_by_id)
        and _is_known_mount(option_set.launcher_count, option_set.torp_id, torpedos_by_id)
    )


def _is_known_mount(
    count: int | None,
    component_id: int | None,
    components_by_id: dict[int, Beam] | dict[int, Torpedo],
) -> bool:
    return count == 0 or (count is not None and component_id in components_by_id)
