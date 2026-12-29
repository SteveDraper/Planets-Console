"""A row solved again at the same search effort level gives the same answers on any host."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, replace

import pytest
from api.analytics.fleet.chain import ensure_fleet_baseline
from api.analytics.fleet.held_solutions import FleetInferenceMaterialization, FleetInferenceSupport
from api.analytics.fleet.ship_class import record_ship_class
from api.analytics.fleet.types import FleetFieldUnknown
from api.analytics.military_score_inference.actions import DEFAULT_INFERENCE_TIME_LIMIT_SECONDS
from api.analytics.military_score_inference.fleet_torp_overlay import FleetTorpOverlay
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.search_effort import INFERENCE_SEARCH_HANG_FUSE_SECONDS
from api.analytics.scores.tier_row_run_registry import new_tier_row_run
from api.models.game import TurnInfo
from api.models.search_effort_level import SearchEffortLevel
from api.serialization.inference_row_persistence import (
    PersistedInferenceRow,
    persisted_inference_row_from_wire_complete,
)
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api.transport.inference_stream_wire import row_complete_to_complete_wire_event
from api_test_support.export_chain_test_fixtures import fixed_turn_settings

from tests.fleet_fixtures import fleet_turn_context, ledger_for_player, terminal_fleet_snapshot
from tests.inference_corpus.fixtures import load_turn_fixture
from tests.scores_exports_helpers import GAME_ID, perspective, scores_export_context
from tests.scores_ladder_helpers import ladder_session, solve_row
from tests.search_clock_helpers import install_search_clock

# A row with two new warships that is still searching when its effort runs out. It
# holds ship-only answers and its fleet is known to load a torpedo, so the degrade
# aggregate probe runs, on models that have several equally good answers.
PLAYER_ID = 5
NEW_WARSHIPS = 2
BELIEVED_TORPEDO_IDS = (4, 8)


@pytest.fixture(scope="module")
def turn() -> TurnInfo:
    return load_turn_fixture("628580/8/turns/20.json")


@dataclass(frozen=True)
class RowAnswers:
    """What must not depend on the host that solved the row."""

    status: str
    solutions: list[dict[str, object]]
    unknown_warship_count: int


def _solve(turn: TurnInfo, level: SearchEffortLevel) -> tuple[RowAnswers, float]:
    """The row's answers on a live ladder at ``level``, and the wall time its search took."""
    session = replace(
        ladder_session(turn, PLAYER_ID),
        prior_fleet=PriorTurnFleetTorpResolution(
            overlay=FleetTorpOverlay.from_torp_ids(BELIEVED_TORPEDO_IDS), input_status="applied"
        ),
        search_effort_level=level,
    )
    run = new_tier_row_run(session)
    row = persisted_inference_row_from_wire_complete(
        row_complete_to_complete_wire_event(solve_row(run))
    )
    ladder_state = run.ladder.ladder_state
    assert ladder_state.time_limited
    answers = RowAnswers(row.status, row.solutions, _unknown_warship_count(turn, row))
    return answers, ladder_state.search_wall_seconds


def _unknown_warship_count(turn: TurnInfo, row: PersistedInferenceRow | None) -> int:
    """The player's fleet warships that neither a sighting nor ``row`` gives a hull."""
    persistence = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    if row is not None:
        persistence.put_row_without_notify(
            GAME_ID, perspective(turn), turn.settings.turn, PLAYER_ID, row
        )
    snapshot = terminal_fleet_snapshot(
        ensure_fleet_baseline(GAME_ID, perspective(turn), turn),
        fleet_turn_context(turn),
        inference_materialization=FleetInferenceMaterialization(
            inference=FleetInferenceSupport(
                scores_services=scores_export_context(
                    fleet_persistence=None,
                    persistence=persistence,
                    turn_settings=fixed_turn_settings(turn.settings),
                )
            ),
            load_turn={turn.settings.turn: turn}.get,
        ),
    )
    hulls_by_id = {hull.id: hull for hull in turn.hulls}
    return sum(
        record_ship_class(record, hulls_by_id) == "warship"
        and record.fields.hull == FleetFieldUnknown()
        and not record.build_option_sets
        for record in ledger_for_player(snapshot, PLAYER_ID).records
    )


def test_an_unsolved_row_leaves_its_new_warships_unknown(turn) -> None:
    assert _unknown_warship_count(turn, None) == NEW_WARSHIPS


@pytest.mark.parametrize("level", list(SearchEffortLevel))
def test_a_slow_host_with_solver_threads_configured_finds_the_same_answers(
    turn, level, monkeypatch
) -> None:
    monkeypatch.delenv("MILITARY_SCORE_INFERENCE_NUM_SEARCH_WORKERS", raising=False)
    answers, _ = _solve(turn, level)

    # Each reading of the clock is two seconds after the last, so every solve takes that long.
    install_search_clock(monkeypatch, itertools.count(step=2.0).__next__)
    monkeypatch.setenv("MILITARY_SCORE_INFERENCE_NUM_SEARCH_WORKERS", "4")
    slow_host_answers, slow_host_wall_seconds = _solve(turn, level)

    assert (
        DEFAULT_INFERENCE_TIME_LIMIT_SECONDS
        < slow_host_wall_seconds
        < INFERENCE_SEARCH_HANG_FUSE_SECONDS
    )
    assert slow_host_answers == answers
    assert answers.solutions
    assert answers.unknown_warship_count == 0
