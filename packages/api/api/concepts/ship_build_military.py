"""Host-aligned ship-build military score helpers.

Shared by fleet wire estimates and military-score inference. Construction value
follows AutoScore (megacredits + 5 * minerals); military deltas are scaled 2x.
"""

from __future__ import annotations

from dataclasses import dataclass

from api.concepts.hulls import hull_has_weapon_slots
from api.models.components import Beam, Engine, Hull, Torpedo


def construction_value(megacredits: int, minerals: int) -> int:
    """AutoScore-style construction value: megacredits plus five times minerals."""
    return megacredits + 5 * minerals


def ship_construction_score_delta_2x(
    construction_megacredits: int,
    construction_minerals: int,
) -> int:
    """Scaled military-score delta for one ship hull plus fitted components."""
    return 2 * construction_value(construction_megacredits, construction_minerals)


@dataclass(frozen=True)
class DefaultBuildComponents:
    engine: Engine | None
    beam: Beam | None
    torpedo: Torpedo | None


def is_military_hull(hull: Hull) -> bool:
    return hull_has_weapon_slots(hull)


def ship_build_counts_as_warship(
    hull: Hull,
    *,
    beam_count: int,
    launcher_count: int,
) -> bool:
    """Whether a build counts toward ``shipchange`` rather than ``freighterchange``.

    Hulls with fighter bays always count as warships. Other military hulls count as
    freighters on the scoreboard when built without beams or launchers fitted.
    """
    if hull.fighterbays > 0:
        return True
    return beam_count > 0 or launcher_count > 0


def default_build_components(
    *,
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
    default_engine_id: int | None = None,
) -> DefaultBuildComponents:
    if default_engine_id is None:
        resolved_engine_id = min(engines_by_id) if engines_by_id else None
    else:
        resolved_engine_id = default_engine_id
    engine = engines_by_id.get(resolved_engine_id) if resolved_engine_id is not None else None
    default_beam = min(beams_by_id.values(), key=lambda beam: beam.id) if beams_by_id else None
    default_torpedo = (
        min(torpedos_by_id.values(), key=lambda torpedo: torpedo.techlevel)
        if torpedos_by_id
        else None
    )
    return DefaultBuildComponents(engine=engine, beam=default_beam, torpedo=default_torpedo)


def ship_build_score_delta_2x(
    hull: Hull,
    engine: Engine,
    beam: Beam | None,
    torpedo: Torpedo | None,
    *,
    beam_count: int,
    launcher_count: int,
) -> int:
    """Hull construction score only; ammo is modeled by separate catalog actions."""
    engine_count = hull.engines
    construction_megacredits = hull.cost + engine.cost * engine_count
    construction_minerals = _component_minerals(hull) + _component_minerals(engine) * engine_count

    if beam is not None and beam_count > 0:
        construction_megacredits += beam.cost * beam_count
        construction_minerals += _component_minerals(beam) * beam_count

    if torpedo is not None and launcher_count > 0:
        construction_megacredits += torpedo.launchercost * launcher_count
        construction_minerals += _component_minerals(torpedo) * launcher_count

    return ship_construction_score_delta_2x(
        construction_megacredits,
        construction_minerals,
    )


def ship_build_has_zero_military_score(
    hull: Hull,
    *,
    beam_count: int,
    launcher_count: int,
) -> bool:
    """True when military score is zero regardless of which engine is fitted."""
    if not is_military_hull(hull):
        return True
    return beam_count == 0 and launcher_count == 0 and hull.fighterbays == 0


def ship_build_military_score_delta_2x(
    hull: Hull,
    engine: Engine,
    beam: Beam | None,
    torpedo: Torpedo | None,
    *,
    beam_count: int,
    launcher_count: int,
) -> int:
    """Military-score contribution for a ship build.

    Freighters and unarmed military hulls without fighter bays contribute zero.
    Carriers and other fighter-bay hulls score hull construction even when empty.
    Loaded fighters are modeled by separate aggregate actions, not ship combos.
    """
    if ship_build_has_zero_military_score(
        hull,
        beam_count=beam_count,
        launcher_count=launcher_count,
    ):
        return 0
    return ship_build_score_delta_2x(
        hull,
        engine,
        beam,
        torpedo,
        beam_count=beam_count,
        launcher_count=launcher_count,
    )


def warship_construction_envelope_2x(
    *,
    hulls_by_id: dict[int, Hull],
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
    buildable_hull_ids: frozenset[int],
) -> tuple[int, int] | None:
    """Per-unit military 2x range over legal warship fills for buildable hulls.

    Min is the cheapest fill that still counts as a warship (one cheapest beam or
    launcher, or zero weapons on a fighter-bay hull). Max is the most expensive
    fill (costliest engines in every slot, weapons at hull max). Engines always
    fill every slot. Returns None when no legal warship fill exists.
    """
    scores: list[int] = []
    for hull_id in buildable_hull_ids:
        hull = hulls_by_id.get(hull_id)
        if hull is None or not is_military_hull(hull):
            continue
        hull_scores = _legal_warship_fill_scores_2x(
            hull,
            engines_by_id=engines_by_id,
            beams_by_id=beams_by_id,
            torpedos_by_id=torpedos_by_id,
        )
        scores.extend(hull_scores)
    if not scores:
        return None
    return min(scores), max(scores)


def warship_fill_values_2x(
    hull: Hull,
    *,
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
    engine_id: int | None = None,
    beam_id: int | None = None,
    torp_id: int | None = None,
    beam_count: int | None = None,
    launcher_count: int | None = None,
) -> tuple[int, ...]:
    """Distinct military 2x values of one hull's legal warship fills, ascending.

    Every engine, beam and launcher type is a candidate, and each mount count runs
    from 0 to the hull's slots. A given id or count limits the fills to those that
    agree with it: None is unknown, and a beam or torpedo id or count of 0 is a
    confirmed empty mount. A known beam or torpedo with an unknown count is fitted at
    least once. Empty when no legal warship fill agrees.
    """
    engines = _allowed_components(engines_by_id, engine_id)
    if not engines:
        return ()

    def fill_score(engine: Engine, beam: Beam | None, torpedo: Torpedo | None, count: int) -> int:
        return ship_build_score_delta_2x(
            hull, engine, beam, torpedo, beam_count=count, launcher_count=count
        )

    # Construction value is additive, so each mount's share can be scored on its own.
    reference_engine = engines[0]
    unarmed_score = fill_score(reference_engine, None, None, 0)
    beam_shares = {
        (count, fill_score(reference_engine, beam, None, count) - unarmed_score)
        for beam, count in _allowed_mounts(beams_by_id, hull.beams, beam_id, beam_count)
    }
    launcher_shares = {
        (count, fill_score(reference_engine, None, torpedo, count) - unarmed_score)
        for torpedo, count in _allowed_mounts(
            torpedos_by_id, hull.launchers, torp_id, launcher_count
        )
    }
    weapon_shares = {
        beam_share + launcher_share
        for beams_fitted, beam_share in beam_shares
        for launchers_fitted, launcher_share in launcher_shares
        if ship_build_counts_as_warship(
            hull, beam_count=beams_fitted, launcher_count=launchers_fitted
        )
    }
    unarmed_scores = {fill_score(engine, None, None, 0) for engine in engines}
    return tuple(
        sorted(
            {
                unarmed_score + weapon_share
                for unarmed_score in unarmed_scores
                for weapon_share in weapon_shares
            }
        )
    )


def _allowed_components[T: Engine | Beam | Torpedo](
    components_by_id: dict[int, T],
    component_id: int | None,
) -> list[T]:
    """Every catalog component, or only the one with the given id."""
    if component_id is None:
        return list(components_by_id.values())
    component = components_by_id.get(component_id)
    return [] if component is None else [component]


def _allowed_mounts[T: Beam | Torpedo](
    components_by_id: dict[int, T],
    slots: int,
    component_id: int | None,
    fitted_count: int | None,
) -> list[tuple[T | None, int]]:
    """Component and count of each fill of one mount type.

    An empty mount has no component. A known component rules it out, unless the count
    is known to be 0.
    """
    counts = [count for count in range(slots + 1) if fitted_count is None or count == fitted_count]
    components = _allowed_components(components_by_id, component_id)
    can_be_empty = 0 in counts and (fitted_count == 0 or not component_id)
    mounts: list[tuple[T | None, int]] = [(None, 0)] if can_be_empty else []
    mounts.extend((component, count) for component in components for count in counts if count > 0)
    return mounts


def _legal_warship_fill_scores_2x(
    hull: Hull,
    *,
    engines_by_id: dict[int, Engine],
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
) -> list[int]:
    if hull.engines > 0 and not engines_by_id:
        return []
    engine_min, engine_max = _minmax_engines(engines_by_id)
    if engine_min is None or engine_max is None:
        return []

    min_weapon_fills = _min_warship_weapon_fills(
        hull, beams_by_id=beams_by_id, torpedos_by_id=torpedos_by_id
    )
    max_weapon_fill = _max_warship_weapon_fill(
        hull, beams_by_id=beams_by_id, torpedos_by_id=torpedos_by_id
    )
    scores: list[int] = []
    for beam, torpedo, beam_count, launcher_count in min_weapon_fills:
        scores.append(
            ship_build_military_score_delta_2x(
                hull,
                engine_min,
                beam,
                torpedo,
                beam_count=beam_count,
                launcher_count=launcher_count,
            )
        )
    if max_weapon_fill is not None:
        beam, torpedo, beam_count, launcher_count = max_weapon_fill
        scores.append(
            ship_build_military_score_delta_2x(
                hull,
                engine_max,
                beam,
                torpedo,
                beam_count=beam_count,
                launcher_count=launcher_count,
            )
        )
    return scores


def _minmax_engines(
    engines_by_id: dict[int, Engine],
) -> tuple[Engine | None, Engine | None]:
    if not engines_by_id:
        return None, None
    engines = list(engines_by_id.values())
    cheapest = min(engines, key=_engine_construction_key)
    costliest = max(engines, key=_engine_construction_key)
    return cheapest, costliest


def _engine_construction_key(engine: Engine) -> tuple[int, int]:
    return (construction_value(engine.cost, _component_minerals(engine)), engine.id)


def _beam_construction_key(beam: Beam) -> tuple[int, int]:
    return (construction_value(beam.cost, _component_minerals(beam)), beam.id)


def _torpedo_launcher_construction_key(torpedo: Torpedo) -> tuple[int, int]:
    return (
        construction_value(torpedo.launchercost, _component_minerals(torpedo)),
        torpedo.id,
    )


def _min_warship_weapon_fills(
    hull: Hull,
    *,
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
) -> list[tuple[Beam | None, Torpedo | None, int, int]]:
    """Legal minimum weapon fills that still count as a warship."""
    if hull.fighterbays > 0:
        return [(None, None, 0, 0)]
    fills: list[tuple[Beam | None, Torpedo | None, int, int]] = []
    if hull.beams > 0 and beams_by_id:
        cheapest_beam = min(beams_by_id.values(), key=_beam_construction_key)
        fills.append((cheapest_beam, None, 1, 0))
    if hull.launchers > 0 and torpedos_by_id:
        cheapest_torp = min(torpedos_by_id.values(), key=_torpedo_launcher_construction_key)
        fills.append((None, cheapest_torp, 0, 1))
    return fills


def _max_warship_weapon_fill(
    hull: Hull,
    *,
    beams_by_id: dict[int, Beam],
    torpedos_by_id: dict[int, Torpedo],
) -> tuple[Beam | None, Torpedo | None, int, int] | None:
    beam: Beam | None = None
    torpedo: Torpedo | None = None
    beam_count = 0
    launcher_count = 0
    if hull.beams > 0 and beams_by_id:
        beam = max(beams_by_id.values(), key=_beam_construction_key)
        beam_count = hull.beams
    if hull.launchers > 0 and torpedos_by_id:
        torpedo = max(torpedos_by_id.values(), key=_torpedo_launcher_construction_key)
        launcher_count = hull.launchers
    if not ship_build_counts_as_warship(hull, beam_count=beam_count, launcher_count=launcher_count):
        return None
    return beam, torpedo, beam_count, launcher_count


def _component_minerals(component: Hull | Engine | Beam | Torpedo) -> int:
    return component.tritanium + component.duranium + component.molybdenum
