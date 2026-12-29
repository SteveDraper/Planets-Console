"""YAML inference search tier policy load and validation.

Fleet-informed ranking tunables (``fleetInferenceTuning``) and torp escape-tier admission
are specified in design-military-score-build-inference-implementation.md section 8.8 (#87, #156).
Runtime catalog widens use step-local mechanisms (e.g. ``include_component_ids`` when
``hullCollisionTwinWiden`` is set), not a global resolve-time overlay.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import pairwise
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from api.analytics.fleet.option_set_mass import DEFAULT_OPTION_SET_MASS_THRESHOLD
from api.analytics.military_score_inference.models import (
    DEFAULT_NEAR_BEST_OBJECTIVE_THRESHOLD,
    ProbabilityBinBounds,
)
from api.analytics.military_score_inference.search_effort import SearchEffortLimits
from api.analytics.scores_assets import Scores
from api.models.search_effort_level import SearchEffortLevel
from api.serialization.yaml_documents import load_yaml_mapping

SlotCountMode = Literal["none", "partial"]
FilterAxis = Literal["hulls", "engines", "beams", "launchers"]
FILTER_AXES: tuple[FilterAxis, ...] = ("hulls", "engines", "beams", "launchers")

DEFAULT_MAX_SEEDS = 5

TORP_ESCAPE_TIER_STEP_ID = "torp_escape_tier"

# ``all: true`` widens eligibility on that axis. It does **not** mean "every component id
# in the turn catalog regardless of player state."
#
# - hulls: all buildable hull ids for the player (turn.racehulls ∩ turn hull catalog),
#   with no additional tech-level band.
# - engines / beams / launchers: player active* list intersect turn catalog; when the active
#   list is empty, jump to the full turn catalog for that axis (existing Planets.nu rule).
#
# ``techLevels: [...]`` narrows to components whose ``techlevel`` is in the list. Hull tech
# bands apply on top of the buildable-hull set; other axes filter the turn catalog directly.


@dataclass(frozen=True)
class ComponentFilter:
    """Catalog filter for one ship-build component axis.

    Exactly one primary mode: ``all=True`` (widened) or non-empty ``tech_levels`` (tech band).
    Optional ``component_ids`` further restricts the resolved set (policy refinement when
    multiple ids share a tech level).
    Optional ``include_component_ids`` unions extra ids into the resolved set (runtime twin
    widen when ``hullCollisionTwinWiden`` is set; intersected with buildable / catalog ids
    at resolve).
    Optional ``raise_max_tech_from_prior_fleet`` raises the tech band ceiling from prior-turn
    fleet max tech when that overlay is applied (#227).
    """

    all: bool = False
    tech_levels: tuple[int, ...] = ()
    component_ids: tuple[int, ...] = ()
    include_component_ids: tuple[int, ...] = ()
    raise_max_tech_from_prior_fleet: bool = False

    def to_snapshot(self) -> dict[str, object]:
        if self.all:
            snapshot: dict[str, object] = {"all": True}
        else:
            snapshot = {"techLevels": list(self.tech_levels)}
        if self.component_ids:
            snapshot["componentIds"] = list(self.component_ids)
        if self.include_component_ids:
            snapshot["includeComponentIds"] = list(self.include_component_ids)
        if self.raise_max_tech_from_prior_fleet:
            snapshot["raiseMaxTechFromPriorFleet"] = True
        return snapshot


@dataclass(frozen=True)
class InferenceCatalogFilters:
    hulls: ComponentFilter
    engines: ComponentFilter
    beams: ComponentFilter
    launchers: ComponentFilter

    def to_snapshot(self) -> dict[str, object]:
        return {
            "hulls": self.hulls.to_snapshot(),
            "engines": self.engines.to_snapshot(),
            "beams": self.beams.to_snapshot(),
            "launchers": self.launchers.to_snapshot(),
        }

    def axis_filter(self, axis: FilterAxis) -> ComponentFilter:
        return getattr(self, axis)


@dataclass(frozen=True)
class InferenceTierPolicyStep:
    id: str
    filters: InferenceCatalogFilters
    beam_slot_counts: SlotCountMode
    launcher_slot_counts: SlotCountMode
    aggregate_allowlist: dict[str, int]
    alpha: int
    max_seeds: int = DEFAULT_MAX_SEEDS
    allow_ship_only_exact_early_stop: bool = False
    hull_collision_twin_widen: bool = False
    # Homogeneous per-axis degrade → aggregate probe at step start (YAML-gated).
    run_degrade_aggregate_probe: bool = False
    # In the mine-contaminated regime the ladder stops after this step.
    ends_ship_first_prefix: bool = False
    # After the first maximize in a tier, further structural solves only accept
    # ranking objectives in [Z* - T, max_objective] (sliding ceiling). Always on;
    # omit the YAML key to inherit solverThresholds / DEFAULT_NEAR_BEST_OBJECTIVE_THRESHOLD.
    near_best_objective_threshold: int = DEFAULT_NEAR_BEST_OBJECTIVE_THRESHOLD
    # Reserved soft-global envelopes (inference search effort). min defaults 0; max None = uncapped.
    min_effort: float = 0.0
    max_effort: float | None = None

    def with_effort_scale(self, scale: float) -> InferenceTierPolicyStep:
        """This step with its minimum and maximum effort multiplied by ``scale``."""
        return replace(
            self,
            min_effort=self.min_effort * scale,
            max_effort=None if self.max_effort is None else self.max_effort * scale,
        )

    def constraint_snapshot(self) -> dict[str, object]:
        snapshot: dict[str, object] = {
            "id": self.id,
            "filters": self.filters.to_snapshot(),
            "beamSlotCounts": self.beam_slot_counts,
            "launcherSlotCounts": self.launcher_slot_counts,
            "aggregateAllowlist": dict(self.aggregate_allowlist),
            "alpha": self.alpha,
            "maxSeeds": self.max_seeds,
            "allowShipOnlyExactEarlyStop": self.allow_ship_only_exact_early_stop,
            "hullCollisionTwinWiden": self.hull_collision_twin_widen,
            "runDegradeAggregateProbe": self.run_degrade_aggregate_probe,
            "endsShipFirstPrefix": self.ends_ship_first_prefix,
            "minEffort": self.min_effort,
            "nearBestObjectiveThreshold": self.near_best_objective_threshold,
        }
        if self.max_effort is not None:
            snapshot["maxEffort"] = self.max_effort
        return snapshot


DEFAULT_RECENT_MINEFIELD_OBSERVATION_TURNS = 3


@dataclass(frozen=True)
class SolverThresholds:
    ship_only_exact_early_stop_min_plausibility: int
    no_new_exact_signatures_early_stop_min_plausibility: int
    near_best_objective_threshold: int = DEFAULT_NEAR_BEST_OBJECTIVE_THRESHOLD
    recent_minefield_observation_turns: int = DEFAULT_RECENT_MINEFIELD_OBSERVATION_TURNS


@dataclass(frozen=True)
class FleetInferenceTuning:
    torp_misalignment_log_penalty: int
    option_set_mass_threshold: float = DEFAULT_OPTION_SET_MASS_THRESHOLD


def default_tier_policy_path() -> Path:
    return Scores.assets_dir() / "tier_policy.yaml"


def load_tier_policy_document(path: Path) -> dict[str, Any]:
    return load_yaml_mapping(path, document_name="tier policy")


def _parse_component_ids(raw: object, *, axis: str, step_id: str) -> tuple[int, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"step {step_id}: filters.{axis}.componentIds must be a list")
    ids: list[int] = []
    for value in raw:
        if not isinstance(value, int):
            raise ValueError(f"step {step_id}: filters.{axis}.componentIds entries must be ints")
        ids.append(value)
    return tuple(sorted(set(ids)))


def _parse_tech_levels_list(raw: object, *, axis: str, step_id: str) -> tuple[int, ...]:
    if not isinstance(raw, list) or not raw:
        raise ValueError(
            f"step {step_id}: filters.{axis}.techLevels must be a non-empty list when all is false"
        )
    levels: list[int] = []
    for value in raw:
        if not isinstance(value, int):
            raise ValueError(f"step {step_id}: filters.{axis}.techLevels entries must be integers")
        levels.append(value)
    return tuple(sorted(set(levels)))


def _parse_include_component_ids(raw: object, *, axis: str, step_id: str) -> tuple[int, ...]:
    """Parse optional static includeComponentIds (normally set only at runtime)."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"step {step_id}: filters.{axis}.includeComponentIds must be a list")
    ids: list[int] = []
    for value in raw:
        if not isinstance(value, int):
            raise ValueError(
                f"step {step_id}: filters.{axis}.includeComponentIds entries must be ints"
            )
        ids.append(value)
    return tuple(sorted(set(ids)))


def _parse_optional_bool(raw: object, *, field_name: str, step_id: str) -> bool:
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise ValueError(f"step {step_id}: {field_name} must be a boolean")
    return raw


def _parse_component_filter(raw: object, *, axis: str, step_id: str) -> ComponentFilter:
    if not isinstance(raw, dict):
        raise ValueError(f"step {step_id}: filters.{axis} must be a mapping")
    use_all = bool(raw.get("all", False))
    component_ids = _parse_component_ids(raw.get("componentIds"), axis=axis, step_id=step_id)
    include_component_ids = _parse_include_component_ids(
        raw.get("includeComponentIds"),
        axis=axis,
        step_id=step_id,
    )
    raise_max_tech = _parse_optional_bool(
        raw.get("raiseMaxTechFromPriorFleet"),
        field_name=f"filters.{axis}.raiseMaxTechFromPriorFleet",
        step_id=step_id,
    )
    if use_all:
        if "techLevels" in raw:
            raise ValueError(f"step {step_id}: filters.{axis} cannot set both all and techLevels")
        if raise_max_tech:
            raise ValueError(
                f"step {step_id}: filters.{axis}.raiseMaxTechFromPriorFleet requires techLevels"
            )
        return ComponentFilter(
            all=True,
            component_ids=component_ids,
            include_component_ids=include_component_ids,
        )
    tech_levels = _parse_tech_levels_list(raw.get("techLevels"), axis=axis, step_id=step_id)
    return ComponentFilter(
        all=False,
        tech_levels=tech_levels,
        component_ids=component_ids,
        include_component_ids=include_component_ids,
        raise_max_tech_from_prior_fleet=raise_max_tech,
    )


def _parse_catalog_filters(raw: object, *, step_id: str) -> InferenceCatalogFilters:
    if not isinstance(raw, dict):
        raise ValueError(f"step {step_id}: filters must be a mapping")
    parsed: dict[str, ComponentFilter] = {}
    for axis in FILTER_AXES:
        if axis not in raw:
            raise ValueError(f"step {step_id}: filters must include {axis}")
        parsed[axis] = _parse_component_filter(raw[axis], axis=axis, step_id=step_id)
    return InferenceCatalogFilters(
        hulls=parsed["hulls"],
        engines=parsed["engines"],
        beams=parsed["beams"],
        launchers=parsed["launchers"],
    )


def _parse_slot_mode(raw: object, *, field_name: str, step_id: str) -> SlotCountMode:
    if raw not in ("none", "partial"):
        raise ValueError(f"step {step_id}: {field_name} must be 'none' or 'partial'")
    return raw


def _parse_aggregate_allowlist(raw: object, *, step_id: str) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"step {step_id}: aggregateAllowlist must be a mapping")
    allowlist: dict[str, int] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise ValueError(f"step {step_id}: aggregateAllowlist keys must be strings")
        if not isinstance(value, int) or value < 0:
            raise ValueError(f"step {step_id}: aggregateAllowlist values must be non-negative ints")
        allowlist[key] = value
    return allowlist


def _parse_required_near_best_objective_threshold(raw: object, *, location: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError(f"{location}: nearBestObjectiveThreshold must be a non-negative integer")
    return raw


def _parse_optional_positive_int(
    raw: object,
    *,
    field_name: str,
    default: int,
) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ValueError(f"tier policy solverThresholds.{field_name} must be a positive int")
    return raw


def _parse_min_effort(raw: object, *, step_id: str) -> float:
    if raw is None:
        return 0.0
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw < 0:
        raise ValueError(f"step {step_id}: minEffort must be a non-negative number")
    return float(raw)


def _parse_max_effort(raw: object, *, step_id: str) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw < 0:
        raise ValueError(f"step {step_id}: maxEffort must be a non-negative number")
    return float(raw)


def _parse_policy_step(
    raw: dict[str, Any],
    *,
    index: int,
    default_near_best_objective_threshold: int,
) -> InferenceTierPolicyStep:
    step_id = raw.get("id")
    if not isinstance(step_id, str) or not step_id:
        raise ValueError(f"step {index}: id must be a non-empty string")

    alpha = raw.get("alpha")
    if not isinstance(alpha, int) or alpha < 0:
        raise ValueError(f"step {step_id}: alpha must be a non-negative integer")

    max_seeds = raw.get("maxSeeds", DEFAULT_MAX_SEEDS)
    if not isinstance(max_seeds, int) or max_seeds < 0:
        raise ValueError(f"step {step_id}: maxSeeds must be a non-negative integer")

    min_effort = _parse_min_effort(raw.get("minEffort"), step_id=step_id)
    max_effort = _parse_max_effort(raw.get("maxEffort"), step_id=step_id)
    if max_effort is not None and max_effort < min_effort:
        raise ValueError(
            f"step {step_id}: maxEffort ({max_effort}) must be >= minEffort ({min_effort})"
        )

    if "nearBestObjectiveThreshold" in raw:
        near_best_objective_threshold = _parse_required_near_best_objective_threshold(
            raw.get("nearBestObjectiveThreshold"),
            location=f"step {step_id}",
        )
    else:
        near_best_objective_threshold = default_near_best_objective_threshold

    return InferenceTierPolicyStep(
        id=step_id,
        filters=_parse_catalog_filters(raw.get("filters"), step_id=step_id),
        beam_slot_counts=_parse_slot_mode(
            raw.get("beamSlotCounts", "none"),
            field_name="beamSlotCounts",
            step_id=step_id,
        ),
        launcher_slot_counts=_parse_slot_mode(
            raw.get("launcherSlotCounts", "none"),
            field_name="launcherSlotCounts",
            step_id=step_id,
        ),
        aggregate_allowlist=_parse_aggregate_allowlist(
            raw.get("aggregateAllowlist"),
            step_id=step_id,
        ),
        alpha=alpha,
        max_seeds=max_seeds,
        allow_ship_only_exact_early_stop=_parse_optional_bool(
            raw.get("allowShipOnlyExactEarlyStop"),
            field_name="allowShipOnlyExactEarlyStop",
            step_id=step_id,
        ),
        hull_collision_twin_widen=_parse_optional_bool(
            raw.get("hullCollisionTwinWiden"),
            field_name="hullCollisionTwinWiden",
            step_id=step_id,
        ),
        run_degrade_aggregate_probe=_parse_optional_bool(
            raw.get("runDegradeAggregateProbe"),
            field_name="runDegradeAggregateProbe",
            step_id=step_id,
        ),
        ends_ship_first_prefix=_parse_optional_bool(
            raw.get("endsShipFirstPrefix"),
            field_name="endsShipFirstPrefix",
            step_id=step_id,
        ),
        near_best_objective_threshold=near_best_objective_threshold,
        min_effort=min_effort,
        max_effort=max_effort,
    )


def _component_filter_is_widening(
    prior: ComponentFilter,
    current: ComponentFilter,
    *,
    axis: str,
    prior_step_id: str,
    current_step_id: str,
) -> None:
    if prior.all and not current.all:
        raise ValueError(
            f"step {current_step_id}: filters.{axis} cannot narrow from all to techLevels "
            f"after step {prior_step_id} widened the axis"
        )
    if current.all:
        return
    if prior.all:
        return
    prior_set = set(prior.tech_levels)
    current_set = set(current.tech_levels)
    if not prior_set.issubset(current_set):
        raise ValueError(
            f"step {current_step_id}: filters.{axis}.techLevels must be a superset "
            f"of step {prior_step_id}"
        )


def _slot_mode_is_widening(
    prior: SlotCountMode,
    current: SlotCountMode,
    *,
    step_id: str,
    field_name: str,
) -> None:
    if prior == "partial" and current == "none":
        raise ValueError(f"step {step_id}: {field_name} cannot narrow from partial to none")


def validate_tier_policy_steps(steps: tuple[InferenceTierPolicyStep, ...]) -> None:
    if not steps:
        raise ValueError("tier policy must contain at least one step")
    if steps[-1].alpha != 0:
        raise ValueError("final policy step must have alpha: 0")
    prefix_end_ids = [step.id for step in steps if step.ends_ship_first_prefix]
    if len(prefix_end_ids) > 1:
        raise ValueError(
            "at most one policy step may set endsShipFirstPrefix, got: " + ", ".join(prefix_end_ids)
        )

    for index in range(1, len(steps)):
        prior = steps[index - 1]
        current = steps[index]
        for axis in FILTER_AXES:
            _component_filter_is_widening(
                prior.filters.axis_filter(axis),
                current.filters.axis_filter(axis),
                axis=axis,
                prior_step_id=prior.id,
                current_step_id=current.id,
            )
        _slot_mode_is_widening(
            prior.beam_slot_counts,
            current.beam_slot_counts,
            step_id=current.id,
            field_name="beamSlotCounts",
        )
        _slot_mode_is_widening(
            prior.launcher_slot_counts,
            current.launcher_slot_counts,
            step_id=current.id,
            field_name="launcherSlotCounts",
        )

        prior_allowlist = prior.aggregate_allowlist
        current_allowlist = current.aggregate_allowlist
        for action_id, prior_cap in prior_allowlist.items():
            if action_id not in current_allowlist:
                raise ValueError(
                    f"step {current.id}: aggregateAllowlist must retain {action_id} "
                    f"from step {prior.id}"
                )
            if current_allowlist[action_id] < prior_cap:
                raise ValueError(
                    f"step {current.id}: aggregateAllowlist cap for {action_id} "
                    f"must be >= {prior_cap} from step {prior.id}"
                )
        for action_id, current_cap in current_allowlist.items():
            if action_id in prior_allowlist and current_cap < prior_allowlist[action_id]:
                raise ValueError(
                    f"step {current.id}: aggregateAllowlist cap for {action_id} "
                    f"must be >= {prior_allowlist[action_id]} from step {prior.id}"
                )


def _required_aggregate_probability_bin_keys() -> frozenset[str]:
    from api.analytics.military_score_inference.aggregate_action_registry import AGGREGATE_REGISTRY

    keys: set[str] = set()
    for entry in AGGREGATE_REGISTRY:
        keys.add(entry.spec.bin_bounds_key)
    return frozenset(keys)


def validate_aggregate_probability_bins(
    bins: dict[str, tuple[ProbabilityBinBounds, ...]],
) -> None:
    required = _required_aggregate_probability_bin_keys()
    missing = sorted(required - bins.keys())
    if missing:
        raise ValueError(
            "tier policy aggregateProbabilityBins missing required keys: " + ", ".join(missing)
        )


def parse_aggregate_probability_bins(
    document: dict[str, Any],
) -> dict[str, tuple[ProbabilityBinBounds, ...]]:
    raw_bins = document.get("aggregateProbabilityBins")
    if not isinstance(raw_bins, dict) or not raw_bins:
        raise ValueError("tier policy must contain a non-empty aggregateProbabilityBins mapping")
    parsed: dict[str, tuple[ProbabilityBinBounds, ...]] = {}
    for key, raw_bounds in raw_bins.items():
        if not isinstance(key, str) or not key:
            raise ValueError("aggregateProbabilityBins keys must be non-empty strings")
        if not isinstance(raw_bounds, list) or not raw_bounds:
            raise ValueError(f"aggregateProbabilityBins.{key} must be a non-empty list")
        bounds: list[ProbabilityBinBounds] = []
        for index, raw_bound in enumerate(raw_bounds):
            if not isinstance(raw_bound, dict):
                raise ValueError(f"aggregateProbabilityBins.{key}[{index}] must be a mapping")
            label = raw_bound.get("label")
            lower_count = raw_bound.get("lowerCount")
            upper_count = raw_bound.get("upperCount")
            if not isinstance(label, str) or not label:
                raise ValueError(
                    f"aggregateProbabilityBins.{key}[{index}].label must be a non-empty string"
                )
            if not isinstance(lower_count, int) or not isinstance(upper_count, int):
                raise ValueError(
                    f"aggregateProbabilityBins.{key}[{index}] lowerCount and upperCount "
                    "must be integers"
                )
            if lower_count < 0 or upper_count < lower_count:
                raise ValueError(
                    f"aggregateProbabilityBins.{key}[{index}] requires "
                    "0 <= lowerCount <= upperCount"
                )
            bounds.append(
                ProbabilityBinBounds(
                    label=label,
                    lower_count=lower_count,
                    upper_count=upper_count,
                )
            )
        if bounds[0].lower_count != 0 or bounds[0].upper_count != 0:
            raise ValueError(f"aggregateProbabilityBins.{key} must start with a none bin [0, 0]")
        for index in range(1, len(bounds)):
            prior = bounds[index - 1]
            current = bounds[index]
            if current.lower_count <= prior.upper_count:
                raise ValueError(
                    f"aggregateProbabilityBins.{key} bins must have strictly increasing ranges"
                )
        parsed[key] = tuple(bounds)
    validate_aggregate_probability_bins(parsed)
    return parsed


def resolve_aggregate_probability_bins(
    base_path: Path | None = None,
) -> dict[str, tuple[ProbabilityBinBounds, ...]]:
    """Load aggregate ranking bin geometry from tier_policy.yaml."""
    if base_path is None:
        return _default_tier_policy_snapshot().bins
    return parse_aggregate_probability_bins(load_tier_policy_document(base_path))


def aggregate_bin_bounds_for_key(
    key: str,
    *,
    base_path: Path | None = None,
) -> tuple[ProbabilityBinBounds, ...]:
    bins = resolve_aggregate_probability_bins(base_path)
    bounds = bins.get(key)
    if bounds is None:
        raise ValueError(f"tier policy aggregateProbabilityBins missing key {key!r}")
    return bounds


def parse_solver_thresholds(document: dict[str, Any]) -> SolverThresholds:
    raw_thresholds = document.get("solverThresholds")
    if not isinstance(raw_thresholds, dict):
        raise ValueError("tier policy must contain solverThresholds mapping")
    ship_only_threshold = raw_thresholds.get("shipOnlyExactEarlyStopMinPlausibility")
    if not isinstance(ship_only_threshold, int):
        raise ValueError(
            "tier policy solverThresholds.shipOnlyExactEarlyStopMinPlausibility must be an int"
        )
    no_new_signatures_threshold = raw_thresholds.get("noNewExactSignaturesEarlyStopMinPlausibility")
    if not isinstance(no_new_signatures_threshold, int):
        raise ValueError(
            "tier policy solverThresholds.noNewExactSignaturesEarlyStopMinPlausibility "
            "must be an int"
        )
    near_best_raw = raw_thresholds.get(
        "nearBestObjectiveThreshold",
        DEFAULT_NEAR_BEST_OBJECTIVE_THRESHOLD,
    )
    near_best_threshold = _parse_required_near_best_objective_threshold(
        near_best_raw,
        location="tier policy solverThresholds",
    )
    return SolverThresholds(
        ship_only_exact_early_stop_min_plausibility=ship_only_threshold,
        no_new_exact_signatures_early_stop_min_plausibility=no_new_signatures_threshold,
        near_best_objective_threshold=near_best_threshold,
        recent_minefield_observation_turns=_parse_optional_positive_int(
            raw_thresholds.get("recentMinefieldObservationTurns"),
            field_name="recentMinefieldObservationTurns",
            default=DEFAULT_RECENT_MINEFIELD_OBSERVATION_TURNS,
        ),
    )


def parse_fleet_inference_tuning(document: dict[str, Any]) -> FleetInferenceTuning:
    raw_tuning = document.get("fleetInferenceTuning")
    if not isinstance(raw_tuning, dict):
        raise ValueError("tier policy must contain fleetInferenceTuning mapping")
    penalty = raw_tuning.get("torpMisalignmentLogPenalty")
    if not isinstance(penalty, int) or penalty < 0:
        raise ValueError(
            "tier policy fleetInferenceTuning.torpMisalignmentLogPenalty must be a "
            "non-negative integer"
        )
    raw_threshold = raw_tuning.get("optionSetMassThreshold", DEFAULT_OPTION_SET_MASS_THRESHOLD)
    if isinstance(raw_threshold, bool) or not isinstance(raw_threshold, (int, float)):
        raise ValueError(
            "tier policy fleetInferenceTuning.optionSetMassThreshold must be a number in [0, 1]"
        )
    threshold = float(raw_threshold)
    if threshold < 0.0 or threshold > 1.0:
        raise ValueError(
            "tier policy fleetInferenceTuning.optionSetMassThreshold must be a number in [0, 1]"
        )
    return FleetInferenceTuning(
        torp_misalignment_log_penalty=penalty,
        option_set_mass_threshold=threshold,
    )


def resolve_fleet_inference_tuning(base_path: Path | None = None) -> FleetInferenceTuning:
    if base_path is None:
        return _default_tier_policy_snapshot().tuning
    return parse_fleet_inference_tuning(load_tier_policy_document(base_path))


def resolve_solver_thresholds(base_path: Path | None = None) -> SolverThresholds:
    if base_path is None:
        return _default_tier_policy_snapshot().thresholds
    return parse_solver_thresholds(load_tier_policy_document(base_path))


def _near_best_objective_threshold_default(document: dict[str, Any]) -> int:
    """Resolve global near-best T from ``solverThresholds``, else the code default."""
    raw_thresholds = document.get("solverThresholds")
    if not isinstance(raw_thresholds, dict):
        return DEFAULT_NEAR_BEST_OBJECTIVE_THRESHOLD
    if "nearBestObjectiveThreshold" not in raw_thresholds:
        return DEFAULT_NEAR_BEST_OBJECTIVE_THRESHOLD
    return _parse_required_near_best_objective_threshold(
        raw_thresholds.get("nearBestObjectiveThreshold"),
        location="tier policy solverThresholds",
    )


def parse_tier_policy_steps(document: dict[str, Any]) -> tuple[InferenceTierPolicyStep, ...]:
    raw_steps = document.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("tier policy must contain a non-empty steps list")
    default_near_best = _near_best_objective_threshold_default(document)
    steps = tuple(
        _parse_policy_step(
            raw_step,
            index=index,
            default_near_best_objective_threshold=default_near_best,
        )
        for index, raw_step in enumerate(raw_steps)
    )
    validate_tier_policy_steps(steps)
    return steps


def _parse_search_effort_limit(raw: object, *, location: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0 < raw < math.inf:
        raise ValueError(f"{location} must be a positive number")
    return float(raw)


def parse_search_effort_levels(
    document: dict[str, Any],
    steps: tuple[InferenceTierPolicyStep, ...],
) -> dict[SearchEffortLevel, SearchEffortLimits]:
    """Parse the limits of every search effort level and check them against ``steps``."""
    raw_levels = document.get("searchEffortLevels")
    if not isinstance(raw_levels, dict) or set(raw_levels) != set(SearchEffortLevel):
        raise ValueError(
            "tier policy searchEffortLevels must define exactly: " + ", ".join(SearchEffortLevel)
        )
    tier_minimum_total = sum(step.min_effort for step in steps)
    parsed: dict[SearchEffortLevel, SearchEffortLimits] = {}
    for level in SearchEffortLevel:
        location = f"tier policy searchEffortLevels.{level}"
        raw_limits = raw_levels[level]
        if not isinstance(raw_limits, dict):
            raise ValueError(f"{location} must be a mapping")
        limits = SearchEffortLimits(
            level=level,
            row_allowance=_parse_search_effort_limit(
                raw_limits.get("rowAllowance"), location=f"{location}.rowAllowance"
            ),
            tier_scale=_parse_search_effort_limit(
                raw_limits.get("tierEffortScale"), location=f"{location}.tierEffortScale"
            ),
        )
        scaled_minimum_total = tier_minimum_total * limits.tier_scale
        if limits.row_allowance < scaled_minimum_total:
            raise ValueError(
                f"{location}.rowAllowance ({limits.row_allowance}) must cover the "
                f"scaled tier minimums ({scaled_minimum_total})"
            )
        parsed[level] = limits
    for lower, higher in pairwise(parsed.values()):
        if higher.row_allowance < lower.row_allowance or higher.tier_scale < lower.tier_scale:
            raise ValueError(
                f"tier policy searchEffortLevels.{higher.level} limits must not be lower than "
                f"those of {lower.level}"
            )
    return parsed


def _validate_production_escape_tier(steps: tuple[InferenceTierPolicyStep, ...]) -> None:
    from api.analytics.military_score_inference.aggregate_action_registry import (
        SHIP_TORPS_PER_TYPE_ALLOWLIST_KEY,
    )

    if len(steps) < 2:
        return
    if not any(SHIP_TORPS_PER_TYPE_ALLOWLIST_KEY in step.aggregate_allowlist for step in steps):
        return
    if steps[-2].id != TORP_ESCAPE_TIER_STEP_ID:
        raise ValueError(
            f"penultimate policy step must be {TORP_ESCAPE_TIER_STEP_ID!r} "
            "(inference torp escape tier)"
        )
    if steps[-2].alpha == 0:
        raise ValueError(f"{TORP_ESCAPE_TIER_STEP_ID} must have alpha > 0")


def _validate_production_ship_first_prefix_end(
    steps: tuple[InferenceTierPolicyStep, ...],
) -> None:
    if not any(step.ends_ship_first_prefix for step in steps):
        raise ValueError("one policy step must set endsShipFirstPrefix")


@dataclass(frozen=True)
class _DefaultTierPolicySnapshot:
    steps: tuple[InferenceTierPolicyStep, ...]
    bins: dict[str, tuple[ProbabilityBinBounds, ...]]
    thresholds: SolverThresholds
    tuning: FleetInferenceTuning
    search_effort_levels: dict[SearchEffortLevel, SearchEffortLimits]


# lru_cache computes misses without holding its lock. Serialize default-path
# YAML fill so concurrent first callers share one parse.
_default_tier_policy_lock = Lock()


@lru_cache(maxsize=1)
def _load_default_tier_policy_snapshot() -> _DefaultTierPolicySnapshot:
    document = load_tier_policy_document(default_tier_policy_path())
    steps = parse_tier_policy_steps(document)
    _validate_production_escape_tier(steps)
    _validate_production_ship_first_prefix_end(steps)
    return _DefaultTierPolicySnapshot(
        steps=steps,
        bins=parse_aggregate_probability_bins(document),
        thresholds=parse_solver_thresholds(document),
        tuning=parse_fleet_inference_tuning(document),
        search_effort_levels=parse_search_effort_levels(document, steps),
    )


def _default_tier_policy_snapshot() -> _DefaultTierPolicySnapshot:
    with _default_tier_policy_lock:
        return _load_default_tier_policy_snapshot()


def resolve_tier_policies(
    base_path: Path | None = None,
) -> tuple[InferenceTierPolicyStep, ...]:
    """Load and validate the static tier policy ladder from ``base_path`` (or the default asset).

    The steps carry the unscaled tier limits; a search effort level scales them per ladder.
    Default-path results reuse the process-lifetime snapshot so concurrent scores
    ``tier_solve`` workers do not re-read the shipped file.
    """
    if base_path is None:
        return _default_tier_policy_snapshot().steps
    return parse_tier_policy_steps(load_tier_policy_document(base_path))


def resolve_search_effort_limits(level: SearchEffortLevel) -> SearchEffortLimits:
    """The limits ``level`` gives a row, from the shipped policy asset."""
    return _default_tier_policy_snapshot().search_effort_levels[level]


def search_effort_limits_with_scaled_steps(
    level: SearchEffortLevel,
    steps: tuple[InferenceTierPolicyStep, ...],
) -> tuple[SearchEffortLimits, tuple[InferenceTierPolicyStep, ...]]:
    """The limits a ladder running on ``level`` takes, and ``steps`` scaled to match them."""
    search_effort = resolve_search_effort_limits(level)
    return search_effort, tuple(step.with_effort_scale(search_effort.tier_scale) for step in steps)


def torp_escape_tier_index(steps: tuple[InferenceTierPolicyStep, ...]) -> int | None:
    """Index of the torp escape tier step, or None when the ladder has no escape tier."""
    for index, step in enumerate(steps):
        if step.id == TORP_ESCAPE_TIER_STEP_ID:
            return index
    return None


def compute_aggregate_admission_caps(
    steps: tuple[InferenceTierPolicyStep, ...],
    up_to_index: int,
) -> dict[str, int]:
    """First aggregateAllowlist appearance per key across policy steps 0..up_to_index."""
    caps: dict[str, int] = {}
    for step in steps[: up_to_index + 1]:
        for key, cap in step.aggregate_allowlist.items():
            if key not in caps:
                caps[key] = cap
    return caps
