"""Run one inference corpus case through the production inference API."""

from dataclasses import replace
from pathlib import Path

from api.analytics.military_score_inference.component_eligibility import player_by_id
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.concepts.races import is_horwasp
from api.models.game import TurnInfo
from api.services.game_service import GameService
from api.services.store_service import StoreService
from api.services.turn_load_service import TurnLoadService

from tests.inference_corpus.case_helpers import score_for_player
from tests.inference_corpus.complexity import (
    classify_complexity,
    merge_turn_inventories,
    merged_inventory_for_case,
)
from tests.inference_corpus.discovery import list_perspectives_with_turn_pair
from tests.inference_corpus.fixtures import (
    assert_required_perspectives_present,
    load_manifest_ground_truth_turn_snapshots,
    load_other_manifest_perspective_turns,
    load_turn_fixture,
)
from tests.inference_corpus.manifest import FIXTURES_ROOT, resolve_player_id
from tests.inference_corpus.models import (
    COMPLEXITY_ORDINAL,
    CaseOutcome,
    CaseRunOptions,
    ComplexityLevel,
    CorpusCaseResult,
    DiscoveredCase,
    ManifestCase,
)
from tests.inference_corpus.pipeline_preflight import (
    LoadedCorpusCase,
    build_loaded_case_pipeline_context,
)
from tests.inference_corpus.pipeline_tier1 import _run_tier1_for_loaded_case
from tests.inference_corpus.storage_loader import (
    load_ground_truth_turn_snapshots,
    resolve_player_id_for_case,
)
from tests.inference_corpus.verify import check_ground_truth_in_top_k

HORWASP_SKIP_REASON = "horwasp_unsupported"


def _unsupported_race_skip_result(
    *,
    case_id: str,
    score_turn: TurnInfo,
    player_id: int,
    complexity: ComplexityLevel | None = None,
    complexity_reasons: tuple[str, ...] = (),
) -> CorpusCaseResult | None:
    player = player_by_id(score_turn, player_id)
    if not is_horwasp(player.raceid):
        return None
    return CorpusCaseResult(
        case_id=case_id,
        outcome=CaseOutcome.SKIPPED_UNSUPPORTED_RACE,
        complexity=complexity,
        complexity_reasons=complexity_reasons,
        skip_reason=HORWASP_SKIP_REASON,
    )


def _manifest_scoreboard_turn_loader(
    case: ManifestCase,
    *,
    fixtures_root: Path = FIXTURES_ROOT,
):
    """Load optional scoreboard turns from the fixture tree (accelerated backfill)."""

    def load_scoreboard_turn(turn_number: int) -> TurnInfo | None:
        relative = f"{case.game_id}/{case.perspective}/turns/{turn_number}.json"
        path = fixtures_root / relative
        if not path.is_file():
            return None
        return load_turn_fixture(relative, fixtures_root=fixtures_root)

    return load_scoreboard_turn


def run_manifest_case(
    case: ManifestCase,
    *,
    fixtures_root: Path = FIXTURES_ROOT,
    case_options: CaseRunOptions = CaseRunOptions(),
) -> CorpusCaseResult:
    """Execute Tier 1 pipeline for one manifest case."""
    multi_view_reason = assert_required_perspectives_present(
        case.game_id,
        case.host_turn,
        case.host_turn + 1,
        case.required_perspectives,
        fixtures_root=fixtures_root,
    )
    if multi_view_reason is not None:
        return CorpusCaseResult(
            case_id=case.id,
            outcome=CaseOutcome.FAILED,
            failure_message=multi_view_reason,
        )

    skip_reason = _complexity_skip_reason(case.complexity, case_options)
    if skip_reason is not None:
        return CorpusCaseResult(
            case_id=case.id,
            outcome=CaseOutcome.SKIPPED_COMPLEXITY,
            complexity=case.complexity,
            skip_reason=skip_reason,
        )

    try:
        prior_turn = load_turn_fixture(case.prior_turn_path, fixtures_root=fixtures_root)
        score_turn = load_turn_fixture(case.score_turn_path, fixtures_root=fixtures_root)
        player_id = resolve_player_id(case, fixtures_root=fixtures_root)
    except (OSError, ValueError, KeyError) as exc:
        return CorpusCaseResult(
            case_id=case.id,
            outcome=CaseOutcome.FAILED,
            failure_message=str(exc),
        )

    unsupported_race = _unsupported_race_skip_result(
        case_id=case.id,
        score_turn=score_turn,
        player_id=player_id,
        complexity=case.complexity,
    )
    if unsupported_race is not None:
        return unsupported_race

    other_prior_turns, other_score_turns = load_other_manifest_perspective_turns(
        case,
        fixtures_root=fixtures_root,
    )
    merged = merge_turn_inventories(
        case_perspective_prior=prior_turn,
        case_perspective_score=score_turn,
        other_prior_turns=other_prior_turns,
        other_score_turns=other_score_turns,
    )
    try:
        score = score_for_player(score_turn.scores, player_id, case.id)
    except ValueError as exc:
        return CorpusCaseResult(
            case_id=case.id,
            outcome=CaseOutcome.FAILED,
            failure_message=str(exc),
        )

    complexity, complexity_reasons = classify_complexity(
        prior_turn=prior_turn,
        score_turn=score_turn,
        player_id=player_id,
        score=score,
        merged=merged,
    )
    skip_reason = _complexity_skip_reason(complexity, case_options)
    if skip_reason is not None:
        return CorpusCaseResult(
            case_id=case.id,
            outcome=CaseOutcome.SKIPPED_COMPLEXITY,
            complexity=complexity,
            complexity_reasons=complexity_reasons,
            skip_reason=skip_reason,
        )

    gt_prior_turn, gt_score_turn = load_manifest_ground_truth_turn_snapshots(
        case,
        player_id,
        fixtures_root=fixtures_root,
    )

    return run_loaded_case(
        LoadedCorpusCase(
            case_id=case.id,
            prior_turn=prior_turn,
            score_turn=score_turn,
            player_id=player_id,
            score=score,
            complexity=complexity,
            complexity_reasons=complexity_reasons,
            expected_status=case.expected_status,
            expect_coverage=case.expect_coverage,
        ),
        ground_truth_prior_turn=gt_prior_turn,
        ground_truth_score_turn=gt_score_turn,
        load_scoreboard_turn=_manifest_scoreboard_turn_loader(case, fixtures_root=fixtures_root),
        case_options=replace(
            case_options,
            enable_tier2=case_options.enable_tier2 or case.tier >= 2,
            fail_on_ranking_miss=case_options.fail_on_ranking_miss or case.require_top_k,
        ),
    )


def run_discovered_case(
    case: DiscoveredCase,
    *,
    turn_load: TurnLoadService,
    game_service: GameService,
    store: StoreService,
    expected_status: str = "exact",
    expect_coverage: bool = False,
    case_options: CaseRunOptions = CaseRunOptions(),
) -> CorpusCaseResult:
    """Execute Tier 1 pipeline for one case discovered from local storage."""
    score_turn_number = case.host_turn + 1
    try:
        prior_turn = turn_load.get_turn_info(case.game_id, case.perspective, case.host_turn)
        score_turn = turn_load.get_turn_info(case.game_id, case.perspective, score_turn_number)
        player_id = resolve_player_id_for_case(game_service, case.game_id, case.perspective)
    except (OSError, ValueError, KeyError) as exc:
        return CorpusCaseResult(
            case_id=case.id,
            outcome=CaseOutcome.FAILED,
            failure_message=str(exc),
        )

    unsupported_race = _unsupported_race_skip_result(
        case_id=case.id,
        score_turn=score_turn,
        player_id=player_id,
    )
    if unsupported_race is not None:
        return unsupported_race

    merged = merged_inventory_for_case(
        case,
        turn_load=turn_load,
        store=store,
        prior_turn=prior_turn,
        score_turn=score_turn,
    )
    try:
        score = score_for_player(score_turn.scores, player_id, case.id)
    except ValueError as exc:
        return CorpusCaseResult(
            case_id=case.id,
            outcome=CaseOutcome.FAILED,
            failure_message=str(exc),
        )

    complexity, complexity_reasons = classify_complexity(
        prior_turn=prior_turn,
        score_turn=score_turn,
        player_id=player_id,
        score=score,
        merged=merged,
    )
    skip_reason = _complexity_skip_reason(complexity, case_options)
    if skip_reason is not None:
        return CorpusCaseResult(
            case_id=case.id,
            outcome=CaseOutcome.SKIPPED_COMPLEXITY,
            complexity=complexity,
            complexity_reasons=complexity_reasons,
            skip_reason=skip_reason,
        )

    def load_scoreboard_turn(turn_number: int) -> TurnInfo | None:
        try:
            return turn_load.get_turn_info(case.game_id, case.perspective, turn_number)
        except OSError, ValueError, KeyError:
            return None

    game_info = game_service.get_game_info(case.game_id)
    gt_prior_turn, gt_score_turn = load_ground_truth_turn_snapshots(
        turn_load,
        game_info,
        case.game_id,
        player_id,
        case.host_turn,
    )

    other_perspectives = [
        perspective
        for perspective in list_perspectives_with_turn_pair(
            store,
            game_id=case.game_id,
            host_turn=case.host_turn,
            score_turn=score_turn_number,
        )
        if perspective != case.perspective
    ]
    tier2_other_prior: list[TurnInfo] = []
    tier2_other_score: list[TurnInfo] = []
    for perspective in other_perspectives:
        try:
            tier2_other_prior.append(
                turn_load.get_turn_info(case.game_id, perspective, case.host_turn)
            )
            tier2_other_score.append(
                turn_load.get_turn_info(case.game_id, perspective, score_turn_number)
            )
        except OSError, ValueError, KeyError:
            continue

    return run_loaded_case(
        LoadedCorpusCase(
            case_id=case.id,
            prior_turn=prior_turn,
            score_turn=score_turn,
            player_id=player_id,
            score=score,
            complexity=complexity,
            complexity_reasons=complexity_reasons,
            expected_status=expected_status,
            expect_coverage=expect_coverage,
        ),
        load_scoreboard_turn=load_scoreboard_turn,
        ground_truth_prior_turn=gt_prior_turn,
        ground_truth_score_turn=gt_score_turn,
        tier2_other_prior_turns=tuple(tier2_other_prior),
        tier2_other_score_turns=tuple(tier2_other_score),
        case_options=case_options,
    )


def run_loaded_case(
    loaded: LoadedCorpusCase,
    *,
    ground_truth_prior_turn: TurnInfo,
    ground_truth_score_turn: TurnInfo,
    load_scoreboard_turn=None,
    tier2_other_prior_turns: tuple[TurnInfo, ...] = (),
    tier2_other_score_turns: tuple[TurnInfo, ...] = (),
    case_options: CaseRunOptions,
) -> CorpusCaseResult:
    """Ground truth, coverage, and Tier 1 on one observation and catalog build."""
    pipeline = build_loaded_case_pipeline_context(
        loaded,
        ground_truth_prior_turn=ground_truth_prior_turn,
        ground_truth_score_turn=ground_truth_score_turn,
        load_scoreboard_turn=load_scoreboard_turn,
        enable_tier2=case_options.enable_tier2,
        tier2_other_prior_turns=tier2_other_prior_turns,
        tier2_other_score_turns=tier2_other_score_turns,
    )
    if isinstance(pipeline, CorpusCaseResult):
        return pipeline

    pending_solver_skip_reason = pipeline.extraction.defense_policy.pending_solver_skip_reason
    if pending_solver_skip_reason is not None:
        return CorpusCaseResult(
            case_id=loaded.case_id,
            outcome=CaseOutcome.SKIPPED_PENDING_SOLVER,
            complexity=loaded.complexity,
            complexity_reasons=loaded.complexity_reasons,
            ground_truth_available=pipeline.extraction.available,
            skip_reason=pending_solver_skip_reason,
        )

    tier1 = _run_tier1_for_loaded_case(
        case_id=loaded.case_id,
        score_turn=loaded.score_turn,
        score=loaded.score,
        complexity=loaded.complexity,
        complexity_reasons=loaded.complexity_reasons,
        expected_status=loaded.expected_status,
        ground_truth_available=pipeline.extraction.available,
        observation=pipeline.observation,
        catalog=pipeline.catalog,
        load_scoreboard_turn=load_scoreboard_turn,
        case_options=case_options,
    )
    if tier1.result.outcome != CaseOutcome.PASSED:
        return tier1.result

    if not (
        pipeline.extraction.available
        and tier1.result.status == STATUS_EXACT
        and tier1.inference_payload is not None
    ):
        return tier1.result

    return _apply_ranking_check(
        tier1.result,
        ground_truth=pipeline.extraction.ground_truth,
        inference_payload=tier1.inference_payload,
        case_options=case_options,
    )


def _apply_ranking_check(
    tier1_result: CorpusCaseResult,
    *,
    ground_truth: tuple[tuple[str, int], ...],
    inference_payload: dict[str, object],
    case_options: CaseRunOptions,
) -> CorpusCaseResult:
    solutions = inference_payload.get("solutions")
    if not isinstance(solutions, list):
        return tier1_result

    hit, ground_truth_rank = check_ground_truth_in_top_k(
        ground_truth,
        solutions,
        k=case_options.top_k,
    )
    if hit:
        return tier1_result

    if ground_truth_rank is None:
        failure_message = f"ground truth not found in any of {len(solutions)} returned solution(s)"
    else:
        failure_message = (
            f"ground truth at rank {ground_truth_rank} is outside top {case_options.top_k}"
        )

    return replace(
        tier1_result,
        outcome=CaseOutcome.RANKING_MISS,
        failure_message=failure_message,
        ground_truth_rank=ground_truth_rank,
        top_k=case_options.top_k,
        hard_ranking_miss=case_options.fail_on_ranking_miss,
    )


def _complexity_skip_reason(
    complexity: ComplexityLevel | None,
    case_options: CaseRunOptions,
) -> str | None:
    if complexity is None:
        return None
    if complexity == "adjunct":
        if case_options.include_adjunct:
            return None
        return "adjunct_disabled"
    case_level = COMPLEXITY_ORDINAL[complexity]
    cap_level = COMPLEXITY_ORDINAL[case_options.max_complexity]
    if case_level > cap_level:
        return f"above_max_complexity:{complexity}>{case_options.max_complexity}"
    return None
