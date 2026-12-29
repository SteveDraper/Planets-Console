"""The search effort a saved scores row records, and how a row saved without one reads."""

from __future__ import annotations

import pytest
from api.analytics.military_score_inference.host_turn_targets import (
    HostTurnFunctionalTarget,
    host_turn_functional_target_to_persistence_dict,
)
from api.analytics.military_score_inference.inference_admission import STATUS_PLAYER_NOT_FOUND
from api.analytics.military_score_inference.search_effort import RowSearchEffort
from api.analytics.military_score_inference.solver import STATUS_EXACT, STATUS_TIME_LIMITED
from api.analytics.scores.compute_orchestration import SCORES_PERSISTENCE_POLICY
from api.analytics.scores.tier_row_run_registry import TierLadderStamp
from api.exceptions import ValidationError
from api.models.search_effort_level import SearchEffortLevel
from api.serialization.inference_row_persistence import (
    INFERENCE_ROW_PERSISTENCE_VERSION,
    PersistedInferenceRow,
    persisted_inference_row_from_json,
    persisted_inference_row_from_wire_complete,
    persisted_inference_row_to_json,
    upgrade_persisted_inference_row,
)

from tests.scores_exports_helpers import GAME_ID
from tests.scores_ladder_helpers import (
    CLAIM_EXECUTION_GENERATION,
    CLAIM_SCORES_EPOCH,
    durable_row_complete,
)

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

FAST, BALANCED, THOROUGH = SearchEffortLevel

# --- Which rows a level can improve ---


def test_the_levels_rank_from_fast_to_thorough() -> None:
    assert sorted(SearchEffortLevel, key=lambda level: level.rank) == [FAST, BALANCED, THOROUGH]


@pytest.mark.parametrize(
    ("solved_at", "levels_above"),
    [(FAST, {BALANCED, THOROUGH}), (BALANCED, {THOROUGH}), (THOROUGH, set())],
)
def test_only_a_cut_off_row_gains_and_only_from_a_higher_level(solved_at, levels_above) -> None:
    cut_off = RowSearchEffort(solved_at, is_cut_off=True)
    finished = RowSearchEffort(solved_at, is_cut_off=False)

    assert {level for level in SearchEffortLevel if cut_off.can_gain_from(level)} == levels_above
    assert not any(finished.can_gain_from(level) for level in SearchEffortLevel)


# --- The stored field ---


def _row(**fields: object) -> PersistedInferenceRow:
    return PersistedInferenceRow(
        status=STATUS_EXACT,
        summary="Best build",
        solution_count=0,
        is_complete=True,
        solutions=[],
        persistence_version=INFERENCE_ROW_PERSISTENCE_VERSION,
        **fields,
    )


def _read(payload: dict) -> PersistedInferenceRow:
    """The row as a storage read gives it."""
    row, _ = upgrade_persisted_inference_row(persisted_inference_row_from_json(payload))
    return row


@pytest.mark.parametrize("is_cut_off", [True, False])
@pytest.mark.parametrize("level", list(SearchEffortLevel))
def test_a_rows_search_effort_survives_storage(level, is_cut_off) -> None:
    row = _row(search_effort=RowSearchEffort(level, is_cut_off))

    stored = persisted_inference_row_to_json(row)

    assert stored["searchEffort"] == {"level": level.value, "isCutOff": is_cut_off}
    assert "search_effort" not in stored
    assert _read(stored) == row


def test_a_row_no_search_ran_for_stores_no_search_effort() -> None:
    stored = persisted_inference_row_to_json(_row())

    assert "searchEffort" not in stored
    assert _read(stored).search_effort is None


@pytest.mark.parametrize(
    "stored_effort",
    [
        pytest.param({"level": "extreme", "isCutOff": True}, id="unknown-level"),
        pytest.param({"isCutOff": True}, id="no-level"),
        pytest.param({"level": "fast"}, id="no-flag"),
        pytest.param({"level": "fast", "isCutOff": 1}, id="flag-not-a-boolean"),
        pytest.param("fast", id="not-an-object"),
    ],
)
def test_an_unreadable_search_effort_fails_the_rows_decode(stored_effort) -> None:
    stored = {**persisted_inference_row_to_json(_row()), "searchEffort": stored_effort}

    with pytest.raises(ValidationError, match="searchEffort"):
        persisted_inference_row_from_json(stored)


# --- Rows saved without a search effort ---


def _emission(*, time_limited: bool) -> dict[str, object]:
    return {"policyStepId": "early", "timeLimited": time_limited}


def _stored_target(status: str) -> dict[str, object]:
    return host_turn_functional_target_to_persistence_dict(
        HostTurnFunctionalTarget(
            host_turn=2,
            status=status,
            solution_count=0,
            military_delta_2x=0,
            warship_delta=0,
            freighter_delta=0,
            solutions=[],
        )
    )


@pytest.mark.parametrize("version", [None, 1, 2])
@pytest.mark.parametrize(
    ("stored_fields", "is_cut_off"),
    [
        pytest.param(
            {"tierEmissions": [_emission(time_limited=True), _emission(time_limited=False)]},
            True,
            id="tier-emission",
        ),
        pytest.param(
            {"diagnostics": {"policy_step_attempts": [_emission(time_limited=True)]}},
            True,
            id="tier-emission-in-diagnostics",
        ),
        pytest.param({"status": STATUS_TIME_LIMITED}, True, id="row-status"),
        pytest.param(
            {
                "host_turn_targets": [
                    _stored_target(STATUS_TIME_LIMITED),
                    _stored_target(STATUS_EXACT),
                ]
            },
            True,
            id="host-turn-target-status",
        ),
        pytest.param(
            {
                "tierEmissions": [_emission(time_limited=False)],
                "host_turn_targets": [_stored_target(STATUS_EXACT)],
            },
            False,
            id="finished",
        ),
        pytest.param({"status": STATUS_PLAYER_NOT_FOUND}, False, id="admission-skip"),
    ],
)
def test_an_old_row_reads_as_balanced(version, stored_fields, is_cut_off) -> None:
    stored = {
        **persisted_inference_row_to_json(_row()),
        "persistence_version": version,
        **stored_fields,
    }

    row = _read(stored)

    assert row.search_effort == RowSearchEffort(BALANCED, is_cut_off)
    assert row.persistence_version == INFERENCE_ROW_PERSISTENCE_VERSION


def test_a_current_row_is_never_judged_by_its_tier_emissions() -> None:
    finished = RowSearchEffort(FAST, is_cut_off=False)
    limited = [_emission(time_limited=True)]

    assert (
        _read(
            persisted_inference_row_to_json(_row(tier_emissions=limited, search_effort=finished))
        ).search_effort
        == finished
    )
    assert (
        _read(persisted_inference_row_to_json(_row(tier_emissions=limited))).search_effort is None
    )


def test_a_row_built_from_the_wire_waits_for_its_search_effort() -> None:
    row = persisted_inference_row_from_wire_complete(
        {"type": "complete", "status": STATUS_TIME_LIMITED}
    )

    upgraded, _ = upgrade_persisted_inference_row(row)

    assert upgraded.search_effort is None


# --- What a tier run saves ---


def _run_real_tier(ladder) -> None:
    work = ladder.submitted_work[-1]
    ladder.complete_tier(work.run_step(work.job_wire_for(ladder.scope)))


@pytest.mark.parametrize("level", [FAST, THOROUGH])
def test_a_saved_row_records_the_level_its_run_started_at(ladder, level) -> None:
    ladder.session.search_effort_level = level
    ladder.submit()
    _run_real_tier(ladder)
    ladder.session.search_effort_level = BALANCED
    while ladder.orchestrator.nodes[ladder.scope].state == "running":
        _run_real_tier(ladder)

    row = ladder.persistence.get_row(
        GAME_ID, ladder.scope.perspective, ladder.scope.turn, ladder.player_id
    )

    assert len(ladder.submitted_work) > 1
    assert row.search_effort.level is level


@pytest.mark.parametrize("payload_effort", [{}, {"searchEffort": {"level": "fast"}}])
def test_persist_refuses_a_payload_without_a_row_search_effort(ladder, payload_effort) -> None:
    payload = {
        "runId": ladder.session.run_id,
        "rowComplete": durable_row_complete("no effort").row_complete,
        "onWalk": False,
        "ladderStamp": TierLadderStamp(
            ladder.session.run_id, CLAIM_EXECUTION_GENERATION, CLAIM_SCORES_EPOCH
        ),
        **payload_effort,
    }

    with pytest.raises(TypeError, match="RowSearchEffort"):
        SCORES_PERSISTENCE_POLICY.persist(ladder.ctx, ladder.scope, payload)

    assert ladder.persisted_summary() is None
