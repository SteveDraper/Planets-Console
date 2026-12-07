"""Ground-truth extraction, catalog build, coverage, and Tier 2 preflight for one loaded case."""

from dataclasses import dataclass

from api.analytics.military_score_inference.actions import (
    ActionCatalog,
    build_action_catalog_from_turn,
)
from api.analytics.military_score_inference.analytic import build_inference_observation
from api.analytics.military_score_inference.models import InferenceObservation
from api.models.game import TurnInfo
from api.models.player import Score

from tests.inference_corpus.catalog_coverage import (
    COVERAGE_REASON_GROUND_TRUTH_UNAVAILABLE,
    CatalogCoverageResult,
    resolve_coverage_for_case,
)
from tests.inference_corpus.ground_truth import GroundTruthExtraction, extract_ground_truth_v1
from tests.inference_corpus.models import CaseOutcome, ComplexityLevel, CorpusCaseResult
from tests.inference_corpus.target_resolution import resolve_inference_target_for_host_turn
from tests.inference_corpus.tier2 import verify_tier2_compatibility


@dataclass(frozen=True)
class LoadedCorpusCase:
    """Turn data and run parameters shared by manifest and discovered cases."""

    case_id: str
    prior_turn: TurnInfo
    score_turn: TurnInfo
    player_id: int
    score: Score
    complexity: ComplexityLevel
    complexity_reasons: tuple[str, ...]
    expected_status: str
    expect_coverage: bool


@dataclass(frozen=True)
class LoadedCasePipelineContext:
    extraction: GroundTruthExtraction
    observation: InferenceObservation
    catalog: ActionCatalog


def build_loaded_case_pipeline_context(
    loaded: LoadedCorpusCase,
    *,
    ground_truth_prior_turn: TurnInfo,
    ground_truth_score_turn: TurnInfo,
    load_scoreboard_turn,
    enable_tier2: bool,
    tier2_other_prior_turns: tuple[TurnInfo, ...],
    tier2_other_score_turns: tuple[TurnInfo, ...],
) -> LoadedCasePipelineContext | CorpusCaseResult:
    extraction = extract_ground_truth_v1(
        prior_turn=ground_truth_prior_turn,
        score_turn=ground_truth_score_turn,
        player_id=loaded.player_id,
        score=loaded.score,
        complexity=loaded.complexity,
    )
    defense_policy = extraction.defense_policy
    host_turn = loaded.score_turn.settings.turn - 1
    resolved = resolve_inference_target_for_host_turn(
        loaded.score,
        loaded.score_turn,
        host_turn=host_turn,
        load_scoreboard_turn=load_scoreboard_turn,
    )
    if resolved is not None:
        observation = resolved.observation
        catalog_turn = resolved.turn_info
    else:
        observation = build_inference_observation(loaded.score, loaded.score_turn)
        catalog_turn = loaded.score_turn

    catalog = build_action_catalog_from_turn(observation, catalog_turn)
    coverage_block: CatalogCoverageResult | None = None
    if not defense_policy.skip_coverage_and_ranking:
        if loaded.expect_coverage and not extraction.available:
            return CorpusCaseResult(
                case_id=loaded.case_id,
                outcome=CaseOutcome.FAILED,
                complexity=loaded.complexity,
                complexity_reasons=loaded.complexity_reasons,
                ground_truth_available=False,
                coverage_reason=COVERAGE_REASON_GROUND_TRUTH_UNAVAILABLE,
                failure_message=(
                    "expectCoverage requires ground truth in search space; "
                    "groundTruthAvailable is false"
                ),
            )
        if resolved is not None:
            coverage_block = resolve_coverage_for_case(
                extraction=extraction,
                ground_truth=extraction.ground_truth,
                catalog=catalog,
                complexity_reasons=loaded.complexity_reasons,
                observation=observation,
                score_turn=catalog_turn,
            )
        if coverage_block is not None and not coverage_block.in_search_space:
            return _out_of_search_space_result(loaded, coverage_block)

    if enable_tier2 and extraction.available and not defense_policy.skip_coverage_and_ranking:
        tier2_failure = verify_tier2_compatibility(
            ground_truth=extraction.ground_truth,
            prior_turn=ground_truth_prior_turn,
            score_turn=ground_truth_score_turn,
            player_id=loaded.player_id,
            score=loaded.score,
            complexity=loaded.complexity,
            other_prior_turns=tier2_other_prior_turns,
            other_score_turns=tier2_other_score_turns,
        )
        if tier2_failure is not None:
            return CorpusCaseResult(
                case_id=loaded.case_id,
                outcome=CaseOutcome.FAILED,
                complexity=loaded.complexity,
                complexity_reasons=loaded.complexity_reasons,
                ground_truth_available=True,
                coverage_reason=coverage_block.coverage_reason if coverage_block else None,
                failure_message=tier2_failure,
            )

    return LoadedCasePipelineContext(
        extraction=extraction,
        observation=observation,
        catalog=catalog,
    )


def _out_of_search_space_result(
    loaded: LoadedCorpusCase, coverage_block: CatalogCoverageResult
) -> CorpusCaseResult:
    """Fail an ``expectCoverage`` case; report any other case as out of search space."""
    if loaded.expect_coverage:
        return CorpusCaseResult(
            case_id=loaded.case_id,
            outcome=CaseOutcome.FAILED,
            complexity=loaded.complexity,
            complexity_reasons=loaded.complexity_reasons,
            ground_truth_available=True,
            coverage_reason=coverage_block.coverage_reason,
            failure_message=(
                f"expectCoverage requires in-search-space catalog coverage; "
                f"got {coverage_block.coverage_reason!r}"
            ),
        )
    return CorpusCaseResult(
        case_id=loaded.case_id,
        outcome=CaseOutcome.OUT_OF_SEARCH_SPACE,
        complexity=loaded.complexity,
        complexity_reasons=loaded.complexity_reasons,
        ground_truth_available=True,
        coverage_reason=coverage_block.coverage_reason,
    )
