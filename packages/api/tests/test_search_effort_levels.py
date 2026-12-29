"""The search effort levels, and how a live or a batch row's ladder takes its limits from one."""

from __future__ import annotations

import copy
import json
from dataclasses import replace

import pytest
from api.analytics.military_score_inference import policy_ladder
from api.analytics.military_score_inference.analytic import run_inference_with_artifacts
from api.analytics.military_score_inference.inference_row_runner import (
    TierJobContinue,
    run_inference_tier_job,
)
from api.analytics.military_score_inference.inference_stream_orchestration import (
    continue_ladder_state,
    new_ladder_state,
)
from api.analytics.military_score_inference.search_effort import SearchEffortLimits
from api.analytics.military_score_inference.tier_ladder import LadderRebuild, rebuild_tier_ladder
from api.analytics.military_score_inference.tier_policy import (
    default_tier_policy_path,
    load_tier_policy_document,
    parse_search_effort_levels,
    parse_tier_policy_steps,
    resolve_search_effort_limits,
    resolve_tier_policies,
)
from api.analytics.scores.tier_row_run_registry import new_tier_row_run
from api.exceptions import InferenceSearchInvariantError
from api.models.search_effort_level import DEFAULT_SEARCH_EFFORT_LEVEL, SearchEffortLevel

from tests import scores_exports_helpers
from tests.inference_corpus.fixtures import load_turn_fixture
from tests.scores_exports_helpers import inference_target_player_id, live_ladder_state
from tests.scores_ladder_helpers import SILENT_CALLBACKS, finish_ladder, ladder_session

# --- The levels ---


@pytest.mark.parametrize(
    ("level", "row_allowance", "tier_scale"),
    [
        (SearchEffortLevel.FAST, 1.0, 1.0),
        (SearchEffortLevel.BALANCED, 2.0, 1.0),
        (SearchEffortLevel.THOROUGH, 16.4, 4.0),
    ],
)
def test_the_shipped_level_limits(level, row_allowance, tier_scale) -> None:
    assert resolve_search_effort_limits(level) == SearchEffortLimits(
        level=level, row_allowance=row_allowance, tier_scale=tier_scale
    )


def test_balanced_is_the_default_level() -> None:
    assert DEFAULT_SEARCH_EFFORT_LEVEL is SearchEffortLevel.BALANCED


@pytest.fixture(scope="module")
def shipped_document():
    return load_tier_policy_document(default_tier_policy_path())


def _parse_with_levels(shipped_document, levels: object):
    document = {**shipped_document, "searchEffortLevels": levels}
    return parse_search_effort_levels(document, parse_tier_policy_steps(document))


@pytest.mark.parametrize(
    "change_levels",
    [
        pytest.param(lambda levels: None, id="absent"),
        pytest.param(lambda levels: list(levels), id="not-a-mapping"),
        pytest.param(
            lambda levels: {name: levels[name] for name in ("fast", "balanced")}, id="missing-level"
        ),
        pytest.param(lambda levels: {**levels, "extreme": levels["thorough"]}, id="unknown-level"),
    ],
)
def test_the_policy_must_define_exactly_the_three_levels(shipped_document, change_levels) -> None:
    levels = change_levels(shipped_document["searchEffortLevels"])

    with pytest.raises(ValueError, match="must define exactly: fast, balanced, thorough"):
        _parse_with_levels(shipped_document, levels)


@pytest.mark.parametrize("field_name", ["rowAllowance", "tierEffortScale"])
@pytest.mark.parametrize("value", [None, 0, -1.0, "2.0", True, float("inf"), float("nan")])
def test_a_level_limit_must_be_a_positive_number(shipped_document, field_name, value) -> None:
    levels = copy.deepcopy(shipped_document["searchEffortLevels"])
    levels["balanced"][field_name] = value

    with pytest.raises(ValueError, match=f"balanced.{field_name} must be a positive number"):
        _parse_with_levels(shipped_document, levels)


def test_a_level_must_be_a_mapping(shipped_document) -> None:
    levels = {**shipped_document["searchEffortLevels"], "fast": 1.0}

    with pytest.raises(ValueError, match="searchEffortLevels.fast must be a mapping"):
        _parse_with_levels(shipped_document, levels)


def test_a_level_allowance_must_cover_its_scaled_tier_minimums(shipped_document) -> None:
    levels = copy.deepcopy(shipped_document["searchEffortLevels"])
    minimum_total = sum(step.min_effort for step in resolve_tier_policies())
    # The allowance covers the unscaled minimums, but not four times them.
    levels["thorough"] = {"rowAllowance": minimum_total * 3, "tierEffortScale": 4}
    levels["fast"] = levels["balanced"] = {"rowAllowance": minimum_total, "tierEffortScale": 1}

    with pytest.raises(ValueError, match="thorough.rowAllowance .* scaled tier minimums"):
        _parse_with_levels(shipped_document, levels)


@pytest.mark.parametrize(
    ("level", "limits"),
    [
        ("balanced", {"rowAllowance": 0.9, "tierEffortScale": 1}),
        ("fast", {"rowAllowance": 1.0, "tierEffortScale": 2}),
        ("thorough", {"rowAllowance": 1.9, "tierEffortScale": 4}),
    ],
)
def test_no_limit_falls_from_one_level_to_the_next(shipped_document, level, limits) -> None:
    levels = {**shipped_document["searchEffortLevels"], level: limits}

    with pytest.raises(ValueError, match="must not be lower than"):
        _parse_with_levels(shipped_document, levels)


def test_scaling_a_step_moves_both_limits_and_nothing_else() -> None:
    step = next(step for step in resolve_tier_policies() if step.id == "admit_ship_torpedoes")

    scaled = step.with_effort_scale(4)

    assert scaled == replace(step, min_effort=0.351 * 4, max_effort=1.0 * 4)
    assert scaled.constraint_snapshot() == {
        **step.constraint_snapshot(),
        "minEffort": 0.351 * 4,
        "maxEffort": 1.0 * 4,
    }


def test_scaling_an_uncapped_step_leaves_it_uncapped() -> None:
    step = replace(resolve_tier_policies()[0], max_effort=None)

    assert step.with_effort_scale(4).max_effort is None


# --- A row's limits ---


def _steps_at(level: SearchEffortLevel):
    scale = resolve_search_effort_limits(level).tier_scale
    return tuple(step.with_effort_scale(scale) for step in resolve_tier_policies())


@pytest.fixture
def session(sample_turn):
    return ladder_session(sample_turn, inference_target_player_id(sample_turn))


def test_a_session_searches_at_the_default_level(session) -> None:
    assert session.search_effort_level is DEFAULT_SEARCH_EFFORT_LEVEL


@pytest.mark.parametrize("level", list(SearchEffortLevel))
def test_a_ladder_takes_its_limits_from_the_sessions_level(session, level) -> None:
    session.search_effort_level = level

    ladder_state = new_ladder_state(session)

    assert ladder_state.search_effort == resolve_search_effort_limits(level)
    assert ladder_state.policy_steps == _steps_at(level)


def test_a_continued_ladder_keeps_its_level_under_a_session_with_another(session) -> None:
    session.search_effort_level = SearchEffortLevel.THOROUGH
    previous = new_ladder_state(session)

    continued = continue_ladder_state(
        previous, replace(session, search_effort_level=SearchEffortLevel.FAST)
    )

    assert continued.search_effort == resolve_search_effort_limits(SearchEffortLevel.THOROUGH)
    assert continued.policy_steps == _steps_at(SearchEffortLevel.THOROUGH)
    assert continued.search_effort_spent == 0.0


def test_a_rebuilt_ladder_takes_the_sessions_level(session) -> None:
    placeholder = new_tier_row_run(session).ladder
    session.search_effort_level = SearchEffortLevel.FAST

    rebuilt = rebuild_tier_ladder(
        session, placeholder, LadderRebuild(user_override=None, scores_epoch=0)
    )

    assert rebuilt.ladder_state.search_effort == resolve_search_effort_limits(
        SearchEffortLevel.FAST
    )


@pytest.mark.parametrize("level", list(SearchEffortLevel))
def test_a_tier_job_searches_within_its_ladders_limits(
    session, level, monkeypatch, tmp_path
) -> None:
    effort_log = tmp_path / "effort.jsonl"
    monkeypatch.setenv("MILITARY_SCORE_INFERENCE_EFFORT_LOG", str(effort_log))
    monkeypatch.setenv("MILITARY_SCORE_INFERENCE_STREAM_SEARCH_EFFORT", "99")
    session.search_effort_level = level
    run = new_tier_row_run(session)
    limits = resolve_search_effort_limits(level)
    steps = _steps_at(level)

    assert isinstance(run_inference_tier_job(run, SILENT_CALLBACKS), TierJobContinue)

    [diagnostics] = run.ladder.ladder_state.step_diagnostics
    later_minimums = sum(step.min_effort for step in steps[1:])
    assert diagnostics["spendableEffort"] == pytest.approx(
        limits.row_allowance - later_minimums, abs=1e-3
    )
    assert diagnostics["tierAllowanceEffort"] == pytest.approx(steps[0].max_effort, abs=1e-3)
    assert diagnostics["constraintSnapshot"]["maxEffort"] == steps[0].max_effort
    [logged_step] = [json.loads(line) for line in effort_log.read_text().splitlines()]
    assert logged_step["searchEffortLevel"] == level.value


def test_a_test_ladder_scales_its_steps_like_a_live_one(monkeypatch) -> None:
    monkeypatch.setattr(
        scores_exports_helpers, "DEFAULT_SEARCH_EFFORT_LEVEL", SearchEffortLevel.THOROUGH
    )

    ladder_state = live_ladder_state(resolve_tier_policies())

    assert ladder_state.search_effort == resolve_search_effort_limits(SearchEffortLevel.THOROUGH)
    assert ladder_state.policy_steps == _steps_at(SearchEffortLevel.THOROUGH)


def test_a_live_ladder_without_limits_fails_before_it_searches(session) -> None:
    run = new_tier_row_run(session)
    run.ladder.ladder_state.search_effort = None

    with pytest.raises(InferenceSearchInvariantError, match="no search effort limits"):
        run_inference_tier_job(run, SILENT_CALLBACKS)

    assert run.ladder.ladder_state.policy_steps_attempted == []


# --- A batch row's ladder ---


@pytest.fixture
def batch_ladders(monkeypatch):
    """The state and wall limit of every batch ladder that starts. No tier searches."""
    started = []

    def tier_step(state, *_args, time_limit_seconds, **_kwargs) -> None:
        started.append((state, time_limit_seconds))
        finish_ladder(state)

    monkeypatch.setattr(policy_ladder, "run_policy_ladder_tier_step", tier_step)
    return started


def _run_batch_row(score_turn_number: int, **limits):
    turn = load_turn_fixture(f"628580/1/turns/{score_turn_number}.json")
    score = next(row for row in turn.scores if row.ownerid == 1)
    return run_inference_with_artifacts(score, turn, **limits)


PLAIN_SCORE_TURN = 52
ACCELERATED_SCORE_TURN = 3
BATCH_ROWS = pytest.mark.parametrize(
    ("score_turn_number", "ladder_count"),
    [
        pytest.param(PLAIN_SCORE_TURN, 1, id="plain"),
        pytest.param(ACCELERATED_SCORE_TURN, 2, id="accelerated"),
    ],
)


@BATCH_ROWS
@pytest.mark.parametrize("level", list(SearchEffortLevel))
def test_every_ladder_of_a_batch_row_gets_the_whole_limits_of_its_level(
    batch_ladders, score_turn_number, ladder_count, level
) -> None:
    _run_batch_row(score_turn_number, search_effort_level=level)

    states = [state for state, _ in batch_ladders]
    assert [state.search_effort for state in states] == (
        [resolve_search_effort_limits(level)] * ladder_count
    )
    assert [state.policy_steps for state in states] == [_steps_at(level)] * ladder_count
    assert [state.search_effort_spent for state in states] == [0.0] * ladder_count


@BATCH_ROWS
def test_a_batch_row_without_a_level_runs_on_the_wall_clock(
    batch_ladders, score_turn_number, ladder_count
) -> None:
    _run_batch_row(score_turn_number)

    states = [state for state, _ in batch_ladders]
    assert [state.search_effort for state in states] == [None] * ladder_count
    assert [state.policy_steps for state in states] == [resolve_tier_policies()] * ladder_count


@pytest.mark.parametrize(
    ("row_limit", "segment_limit"),
    [pytest.param(12.0, 6.0, id="divided"), pytest.param(None, None, id="no-limit")],
)
def test_an_accelerated_row_shares_its_time_limit_between_its_segments(
    batch_ladders, row_limit, segment_limit
) -> None:
    _run_batch_row(ACCELERATED_SCORE_TURN, time_limit_seconds=row_limit)

    assert [time_limit for _, time_limit in batch_ladders] == [segment_limit] * 2
