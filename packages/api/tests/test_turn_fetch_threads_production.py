"""Which thread fetches Planets.nu turns, on the production fleet and scores DAG.

A stream connect, a prior-turn fleet warm and an MCP admit return without
fetching, and their fills run on the background lane. A blocking ensure
fetches on its own thread, even for a satisfied scores scope that Backfill
earlier turns re-walks, and the re-admits it holds until its plans close
run without that permit.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

import pytest
from api.analytics.export_types import ExportScopeOverrides
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.military_score_inference.prior_turn_fleet_torp_overlay import (
    schedule_background_prior_turn_fleet_warm,
)
from api.compute.errors import ChainFillDeferredError
from api.compute.export_ensure import admit_export_scope_at_background
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.services.evidence_bump import WakeTarget
from api.services.inference_invalidation_service import (
    InferenceInvalidationService,
    ScoresTurnWritePlan,
)

from tests.compute_orchestrator_fixtures import LANE_FILL_WAIT_SECONDS
from tests.production_dag_harness import (
    STREAM_TURN,
    WAIT_SECONDS,
    ProductionDag,
    build_production_dag,
)

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

MISSING_TURN = STREAM_TURN - 2


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


def _fetch_threads(dag: ProductionDag) -> list[tuple[int, str]]:
    return [(fetch.turn, fetch.thread_name) for fetch in dag.game.planets.fetches]


def _drain_lane(dag: ProductionDag) -> None:
    assert dag.orchestrator.drain_background_lane(timeout=LANE_FILL_WAIT_SECONDS)


# --- T1: a stream connect ---


def test_a_stream_connect_fills_its_rows_chain_on_the_lane(dag):
    dag.game.forget_turns([MISSING_TURN])

    dag.open_stream()
    _drain_lane(dag)

    assert _fetch_threads(dag) == [(MISSING_TURN, BACKGROUND_LANE_THREAD_NAME)]


# --- T15: the prior-turn fleet warm and the MCP admit ---


def _warm(dag: ProductionDag) -> None:
    schedule_background_prior_turn_fleet_warm(
        query_context=dag.game.query_context(STREAM_TURN), player_ids=(dag.player_id,)
    )


def _admit(dag: ProductionDag) -> None:
    outcome = admit_export_scope_at_background(
        dag.game.query_context(STREAM_TURN),
        FLEET_ANALYTIC_ID,
        ExportScopeOverrides(player_id=dag.player_id),
    )
    assert outcome == "accepted"


@pytest.mark.parametrize("submit", [_warm, _admit], ids=["fleet_warm", "mcp_admit"])
def test_a_non_waiting_submit_returns_without_fetching_and_fills_on_the_lane(
    dag, hold_background_lane, submit: Callable[[ProductionDag], None]
):
    dag.game.forget_turns([MISSING_TURN])
    release = hold_background_lane(dag.orchestrator)

    submit(dag)

    assert dag.game.planets.fetches == []
    release.set()
    _drain_lane(dag)
    assert _fetch_threads(dag) == [(MISSING_TURN, BACKGROUND_LANE_THREAD_NAME)]


# --- T13: a blocking ensure of a satisfied scope that Backfill re-walks ---


def test_an_ensure_fetches_a_satisfied_scopes_rewalk_and_its_held_re_admits_may_not(
    dag, monkeypatch
):
    dag.open_stream()
    dag.run_recorded()
    scores_request = dag.request("scores", STREAM_TURN)
    registration = dag.orchestrator._compute_registry["scores"]
    assert registration.persistence_policy.is_satisfied(
        dag.game.query_context(STREAM_TURN), scores_request.scope
    )
    # The satisfied scores row re-walks to the prior turn's fleet, which is final,
    # so the walk reads the prior turn and stops there.
    prior_turn = STREAM_TURN - 1
    dag.game.forget_turns([prior_turn])
    may_fetch_at_wake: list[bool] = []
    real_wake = InferenceInvalidationService.wake_for_turn_write

    def wake(self, plan: ScoresTurnWritePlan, cascade_wake: tuple[WakeTarget, ...]) -> None:
        try:
            dag.orchestrator.observers.require_turn_fetch_permit()
        except ChainFillDeferredError:
            may_fetch_at_wake.append(False)
        else:
            may_fetch_at_wake.append(True)
        real_wake(self, plan, cascade_wake)

    monkeypatch.setattr(InferenceInvalidationService, "wake_for_turn_write", wake)

    dag.orchestrator.ensure_scopes((scores_request,), timeout=WAIT_SECONDS)

    assert _fetch_threads(dag) == [(prior_turn, threading.current_thread().name)]
    assert may_fetch_at_wake == [False]
