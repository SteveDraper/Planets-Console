"""Catalog coverage gating for inference corpus ground truth (v1)."""

from dataclasses import dataclass

from api.analytics.military_score_inference.actions import (
    ActionCatalog,
    build_action_catalog_from_turn,
)
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceObservation,
    ShipBuildCombo,
)
from api.analytics.military_score_inference.tier_policy import resolve_tier_policies
from api.models.game import TurnInfo

from tests.inference_corpus.ground_truth import GroundTruth, GroundTruthExtraction

COVERAGE_REASON_GROUND_TRUTH_UNAVAILABLE = "ground_truth_unavailable"
COVERAGE_REASON_DEFERRED_TRADE = "deferred_trade"
COVERAGE_REASON_DEFERRED_SHIP_DEPARTURE = "deferred_ship_departure"
COVERAGE_REASON_DEFERRED_STARBASE_LOSS = "deferred_starbase_loss"
COVERAGE_REASON_DEFERRED_PLANET_LOSS = "deferred_planet_loss"
COVERAGE_REASON_DEFERRED_MINEFIELD = "deferred_minefield"
COVERAGE_REASON_COMBO_NOT_IN_CATALOG = "combo_not_in_catalog"
COVERAGE_REASON_ACTION_NOT_IN_CATALOG = "action_not_in_catalog"
COVERAGE_REASON_COUNT_ABOVE_UPPER_BOUND = "count_above_upper_bound"

# Complexity reasons that defer catalog coverage. Ship departure and trade are
# catalog families, so trade_or_capture_hint and net_ship_count_decrease are
# not mapped.
_COMPLEXITY_TO_COVERAGE: dict[str, str] = {
    "planet_or_starbase_count_decrease": COVERAGE_REASON_DEFERRED_STARBASE_LOSS,
    "unexplained_military_change": COVERAGE_REASON_DEFERRED_MINEFIELD,
}


@dataclass(frozen=True)
class CatalogCoverageResult:
    in_search_space: bool
    coverage_reason: str | None = None


def coverage_reason_from_complexity(complexity_reasons: tuple[str, ...]) -> str | None:
    """Map complexity signals to stable coverageReason strings when effects are deferred."""
    for reason in complexity_reasons:
        coverage_reason = _COMPLEXITY_TO_COVERAGE.get(reason)
        if coverage_reason is not None:
            return coverage_reason
    return None


def evaluate_catalog_coverage(
    ground_truth: GroundTruth,
    catalog: ActionCatalog,
) -> CatalogCoverageResult:
    """Return whether every ground-truth tuple lies in the action catalog within bounds."""
    actions_by_id: dict[str, CandidateAction] = {
        action.id: action for action in catalog.aggregate_actions
    }
    combos_by_id: dict[str, ShipBuildCombo] = {
        combo.combo_id: combo for combo in catalog.ship_build_combos
    }
    for action_id, count in ground_truth:
        catalog_action = actions_by_id.get(action_id)
        if catalog_action is not None:
            if count > catalog_action.upper_bound:
                return CatalogCoverageResult(
                    in_search_space=False,
                    coverage_reason=COVERAGE_REASON_COUNT_ABOVE_UPPER_BOUND,
                )
            if count < catalog_action.lower_bound:
                return CatalogCoverageResult(
                    in_search_space=False,
                    coverage_reason=COVERAGE_REASON_ACTION_NOT_IN_CATALOG,
                )
            continue

        if action_id.startswith("build_") or action_id.startswith("combo_"):
            catalog_combo = combos_by_id.get(action_id)
            if catalog_combo is None:
                return CatalogCoverageResult(
                    in_search_space=False,
                    coverage_reason=COVERAGE_REASON_COMBO_NOT_IN_CATALOG,
                )
            if count > catalog_combo.upper_bound:
                return CatalogCoverageResult(
                    in_search_space=False,
                    coverage_reason=COVERAGE_REASON_COUNT_ABOVE_UPPER_BOUND,
                )
            if count < catalog_combo.lower_bound:
                return CatalogCoverageResult(
                    in_search_space=False,
                    coverage_reason=COVERAGE_REASON_COMBO_NOT_IN_CATALOG,
                )
            continue

        return CatalogCoverageResult(
            in_search_space=False,
            coverage_reason=COVERAGE_REASON_ACTION_NOT_IN_CATALOG,
        )
    return CatalogCoverageResult(in_search_space=True)


def evaluate_ground_truth_catalog_coverage(
    *,
    ground_truth: GroundTruth,
    observation: InferenceObservation,
    score_turn: TurnInfo,
) -> CatalogCoverageResult:
    """Check GT against escalating policy steps, matching solver ladder progression."""
    last_result = CatalogCoverageResult(
        in_search_space=False,
        coverage_reason=COVERAGE_REASON_COMBO_NOT_IN_CATALOG,
    )
    for step_index, policy_step in enumerate(resolve_tier_policies()):
        catalog = build_action_catalog_from_turn(
            observation,
            score_turn,
            policy_step=policy_step,
            policy_step_index=step_index,
        )
        result = evaluate_catalog_coverage(ground_truth, catalog)
        if result.in_search_space:
            return result
        last_result = result
    return last_result


def resolve_coverage_for_case(
    *,
    extraction: GroundTruthExtraction,
    ground_truth: GroundTruth,
    catalog: ActionCatalog,
    complexity_reasons: tuple[str, ...],
    observation: InferenceObservation | None = None,
    score_turn: TurnInfo | None = None,
) -> CatalogCoverageResult | None:
    """Evaluate catalog coverage when ground truth is available; otherwise skip (Tier 1 may run)."""
    if not extraction.available:
        return None

    deferred_reason = coverage_reason_from_complexity(complexity_reasons)
    if deferred_reason is not None:
        return CatalogCoverageResult(in_search_space=False, coverage_reason=deferred_reason)

    if observation is not None and score_turn is not None:
        return evaluate_ground_truth_catalog_coverage(
            ground_truth=ground_truth,
            observation=observation,
            score_turn=score_turn,
        )
    return evaluate_catalog_coverage(ground_truth, catalog)
