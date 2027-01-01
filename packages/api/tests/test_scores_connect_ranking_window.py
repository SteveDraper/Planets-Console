"""A stale connect run that outranks the reschedule's run still finishes the reschedule's row.

A reschedule overtakes connect's attempt and registers and submits run C.
Connect's dispatch then registers run A at the same scope. A is the newest
stream candidate, so it wins C's ladder claim and the claim retires C. The
row recovers in either order of A's outcome and A's release: the outcome is
delivered bound to C's session, the row's installed run, and nothing stays
registered once the stream ends.
"""

from __future__ import annotations

import enum

import pytest
from api.analytics.military_score_inference.inference_stream_domain_events import TierProgress
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.scores.tier_row_run_registry import (
    get_row_run,
    retained_row_run_ids_for_tests,
)
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import reset_orchestrators_for_tests
from api.models.search_effort_level import DEFAULT_SEARCH_EFFORT_LEVEL
from api.streaming.table_stream.controller_base import AdmissionInstallMode

from tests.scores_exports_helpers import minimal_stream_query_context
from tests.scores_held_worker_helpers import (
    hold_first_ladder_claim,
    patch_tier_step_that_completes_the_ladder,
)
from tests.scores_row_lifecycle_test_helpers import (
    _patch_scores_dag_without_fleet_deps,
    _wait_until,
    schedule_row_admission,
    stream_scope,
    wait_for_row_complete,
)
from tests.table_stream_test_helpers import end_stream_inline
from tests.worker_gate import WorkerGate

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


class StaleRunOrder(enum.Enum):
    """Which comes first: the stale connect run's release, or its scope outcome."""

    RELEASE_FIRST = "release_first"
    OUTCOME_FIRST = "outcome_first"


@pytest.mark.parametrize("order", list(StaleRunOrder))
def test_a_stale_connect_run_that_wins_the_claim_delivers_bound_to_the_reschedules_row(
    order: StaleRunOrder,
    sample_turn,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    make_inference_scheduler,
) -> None:
    reset_inference_table_stream_registry_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)
    _patch_scores_dag_without_fleet_deps(monkeypatch)
    claim_gate = WorkerGate()
    step_gate = WorkerGate()
    hold_first_ladder_claim(monkeypatch, claim_gate)
    patch_tier_step_that_completes_the_ladder(monkeypatch, step_gate)

    scheduler = make_inference_scheduler()
    player_id = sample_turn.scores[0].ownerid
    scope = stream_scope(sample_turn)
    stream_token = scheduler.begin_scope(scope)

    def cleanup() -> None:
        claim_gate.release.set()
        step_gate.release.set()
        end_stream_inline(scheduler, scope, stream_token)
        reset_orchestrators_for_tests()
        reset_compute_worker_pool_for_tests(worker_count=1)
        reset_inference_table_stream_registry_for_tests()

    request.addfinalizer(cleanup)
    controller = InferenceTableStreamController(
        scope=scope,
        stream_token=stream_token,
        turn=sample_turn,
        reload_host_turn=lambda: sample_turn,
        player_ids=(player_id,),
        scheduler=scheduler,
        game_id=628580,
        perspective=1,
        query_context=minimal_stream_query_context(sample_turn),
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    controller.attach()

    connect_attempt = controller.begin_connect_attempt(player_id)
    assert connect_attempt is not None
    assert controller.reschedule_player(player_id) is True
    run_c = controller.scheduled_rows[player_id].session
    _wait_until(claim_gate.held.is_set)

    stale_dispatch = controller.dispatch_admission(
        player_id, schedule_row_admission(sample_turn, player_id)
    )
    assert stale_dispatch.scheduled is not None
    run_a = stale_dispatch.scheduled.session
    claim_gate.release.set()
    _wait_until(step_gate.held.is_set)
    assert get_row_run(run_c.run_id) is None
    assert get_row_run(run_a.run_id) is not None

    def release_stale_run() -> None:
        assert not controller.install_admission_dispatch(
            connect_attempt, stale_dispatch, mode=AdmissionInstallMode.CONNECT
        )

    if order is StaleRunOrder.RELEASE_FIRST:
        release_stale_run()
        step_gate.release.set()
        wait_for_row_complete(run_c)
    else:
        step_gate.release.set()
        wait_for_row_complete(run_c)
        release_stale_run()

    assert controller.scheduled_rows[player_id].session is run_c
    # A's own queue, which no multiplex reads, holds the claim's progress only;
    # the terminal went to C.
    stale_events = []
    while not run_a.event_queue.empty():
        stale_events.append(run_a.event_queue.get_nowait())
    assert [type(event) for event in stale_events] == [TierProgress]

    end_stream_inline(scheduler, scope, stream_token)
    _wait_until(lambda: not retained_row_run_ids_for_tests())
