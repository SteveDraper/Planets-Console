"""A cancel that a later registration supersedes leaves the old run's persist ``ABSENT``.

Scores keeps one compact cancelled admission per scope, and a later
``REGISTERED`` run at that scope supersedes it (ADR 0006 §1). Run A is
cancelled while a sibling background run C still holds the scope, so the
cancel does not abort the scope's node, and the stream re-admits the row as
run B. A's late persist finds no shell and no cancel memory: it is refused
with nothing to retire and writes nothing, and B's row reaches a terminal.

Two orderings: the worker is held before the scope's ladder claim (A never
claimed), or inside A's tier step (A's step in flight).
"""

from __future__ import annotations

import enum
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from api.analytics.export_context import (
    backfill_earlier_turns_disabled,
    make_analytic_query_context,
)
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.military_score_inference.inference_stream_rows import (
    ScheduledInferenceRow,
    schedule_inference_row,
)
from api.analytics.military_score_inference.inference_stream_scope import (
    scores_root_scope_for_session,
)
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.military_score_inference.models import InferenceResult
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.row_complete_factory import row_complete_with_summary
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores import compute_orchestration
from api.analytics.scores.compute_orchestration import ScoresPersistencePolicy
from api.analytics.scores.persist_decision import PersistDecision
from api.analytics.scores.row_lifecycle import apply_scores_row_lifecycle
from api.analytics.scores.tier_row_run_registry import (
    get_row_run,
    retained_row_run_ids_for_tests,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import get_compute_orchestrator, reset_orchestrators_for_tests
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api.streaming.table_stream.row_run_admission import RowLifecycleOp

from tests.export_chain_test_fixtures import scores_export_context
from tests.scores_row_lifecycle_test_helpers import (
    _patch_scores_dag_without_fleet_deps,
    _wait_until,
    schedule_row_admission,
    stream_scope,
)
from tests.table_stream_test_helpers import end_stream_inline

GAME_ID = 628580
PERSPECTIVE = 1
REFUSED_WITH_NOTHING_TO_RETIRE = PersistDecision.refuse(should_retire=False)

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


class HeldAt(enum.Enum):
    """Where the scope's one worker is held while A is cancelled and B re-admitted."""

    LADDER_CLAIM = "ladder_claim"
    TIER_STEP = "tier_step"


@dataclass(frozen=True, slots=True)
class SupersededCancel:
    """A superseded cancel at one scope, with the worker still held."""

    scheduler: InferenceRowScheduler
    controller: InferenceTableStreamController
    persistence: InferenceRowPersistenceService
    run_a: InferenceRowStreamSession
    run_b: InferenceRowStreamSession
    sibling_c: InferenceRowStreamSession
    decisions: list[tuple[str, PersistDecision]]
    release_worker: threading.Event

    @property
    def player_id(self) -> int:
        return self.run_a.player_id

    def stored_row(self) -> PersistedInferenceRow | None:
        return self.persistence.get_row(
            GAME_ID, PERSPECTIVE, self.run_a.turn_number, self.player_id
        )

    def decisions_for(self, run_id: str) -> list[PersistDecision]:
        return [decision for decided_run_id, decision in self.decisions if decided_run_id == run_id]

    def persist_late_for_a(self) -> None:
        """Run A's persist as its worker would after the cancel."""
        ScoresPersistencePolicy().persist(
            self.controller.query_context,
            scores_root_scope_for_session(self.run_a),
            {
                "runId": self.run_a.run_id,
                "rowComplete": row_complete_with_summary(
                    InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}),
                    summary="the superseded run must not persist",
                ),
                "onWalk": False,
                "claimEpoch": 0,
            },
        )

    def end_stream(self) -> None:
        end_stream_inline(self.scheduler, self.controller.scope, self.controller.stream_token)


def _tier_step_that_completes_the_ladder(
    held_at: HeldAt, worker_held: threading.Event, release_worker: threading.Event
) -> Callable[..., None]:
    step_calls: list[None] = []

    def tier_step(state: PolicyLadderState, *_args, **_kwargs) -> None:
        step_calls.append(None)
        if held_at is HeldAt.TIER_STEP and len(step_calls) == 1:
            worker_held.set()
            release_worker.wait(timeout=5.0)
        state.policy_steps_attempted.append(state.policy_steps[state.next_step_index].id)
        state.next_step_index += 1
        state.ladder_complete = True

    return tier_step


def _hold_first_ladder_claim(
    monkeypatch: pytest.MonkeyPatch, worker_held: threading.Event, release_worker: threading.Event
) -> None:
    real_claim = compute_orchestration.claim_tier_ladder
    claim_calls: list[None] = []

    def held_claim(*args, **kwargs):
        claim_calls.append(None)
        if len(claim_calls) == 1:
            worker_held.set()
            release_worker.wait(timeout=5.0)
        return real_claim(*args, **kwargs)

    monkeypatch.setattr(compute_orchestration, "claim_tier_ladder", held_claim)


def _record_persist_decisions(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, PersistDecision]]:
    decisions: list[tuple[str, PersistDecision]] = []
    real_decide = compute_orchestration.decide_scores_row_persist

    def recording_decide(run_id: str) -> PersistDecision:
        decision = real_decide(run_id)
        decisions.append((run_id, decision))
        return decision

    monkeypatch.setattr(compute_orchestration, "decide_scores_row_persist", recording_decide)
    return decisions


@pytest.fixture
def supersede_cancel(
    sample_turn,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    make_inference_scheduler,
) -> Callable[[HeldAt], SupersededCancel]:
    """Build a superseded cancel with the worker held at ``HeldAt``."""

    def supersede(held_at: HeldAt) -> SupersededCancel:
        return _supersede_cancel(
            held_at,
            sample_turn=sample_turn,
            monkeypatch=monkeypatch,
            request=request,
            scheduler=make_inference_scheduler(),
        )

    return supersede


def _supersede_cancel(
    held_at: HeldAt,
    *,
    sample_turn,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    scheduler: InferenceRowScheduler,
) -> SupersededCancel:
    """Admit A on a stream, hold the worker, admit sibling C, then re-admit the row as B.

    C is a background export admit at A's scope, so cancelling A leaves the
    scope's node running (the sibling rule) and B registers after the cancel.
    """
    reset_inference_table_stream_registry_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)
    _patch_scores_dag_without_fleet_deps(monkeypatch)

    worker_held = threading.Event()
    release_worker = threading.Event()
    monkeypatch.setattr(
        "api.analytics.military_score_inference.inference_row_runner.run_policy_ladder_tier_step",
        _tier_step_that_completes_the_ladder(held_at, worker_held, release_worker),
    )
    if held_at is HeldAt.LADDER_CLAIM:
        _hold_first_ladder_claim(monkeypatch, worker_held, release_worker)
    decisions = _record_persist_decisions(monkeypatch)

    persistence = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    query_context = make_analytic_query_context(
        sample_turn,
        TurnAnalyticsOptions(),
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        export_services={
            SCORES_ANALYTIC_ID: scores_export_context(
                fleet_persistence=None, persistence=persistence
            )
        },
        read_backfill_earlier_turns=backfill_earlier_turns_disabled,
    )
    player_id = sample_turn.scores[0].ownerid
    scope = stream_scope(sample_turn)
    stream_token = scheduler.begin_scope(scope)

    def cleanup() -> None:
        end_stream_inline(scheduler, scope, stream_token)
        reset_orchestrators_for_tests()
        reset_compute_worker_pool_for_tests(worker_count=1)
        reset_inference_table_stream_registry_for_tests()

    request.addfinalizer(cleanup)
    request.addfinalizer(release_worker.set)
    controller = InferenceTableStreamController(
        scope=scope,
        stream_token=stream_token,
        turn=sample_turn,
        player_ids=(player_id,),
        scheduler=scheduler,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        persistence=persistence,
        query_context=query_context,
    )
    controller.attach()

    scheduled_a = controller.schedule_player_row(
        player_id, schedule_row_admission(sample_turn, player_id)
    )
    assert scheduled_a is not None
    scheduler.accept_pending_run(scheduled_a.session.run_id)
    controller.register_scheduled_row(player_id, scheduled_a)
    _wait_until(worker_held.is_set)

    sibling_c = schedule_inference_row(
        scheduler,
        score=next(row for row in sample_turn.scores if row.ownerid == player_id),
        turn=sample_turn,
        player_id=player_id,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        stream_token=None,
        query_context=query_context,
        persistence=persistence,
    ).row.session

    assert controller.reschedule_player(player_id) is True
    scheduled_b: ScheduledInferenceRow = controller.scheduled_rows[player_id]
    return SupersededCancel(
        scheduler=scheduler,
        controller=controller,
        persistence=persistence,
        run_a=scheduled_a.session,
        run_b=scheduled_b.session,
        sibling_c=sibling_c,
        decisions=decisions,
        release_worker=release_worker,
    )


def _wait_for_row_complete(session: InferenceRowStreamSession) -> RowComplete:
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            event = session.event_queue.get(timeout=0.05)
        except queue.Empty:
            continue
        if isinstance(event, RowComplete):
            return event
    raise AssertionError(f"run {session.run_id} reached no RowComplete")


def _assert_a_is_superseded_and_its_late_persist_refused(case: SupersededCancel) -> None:
    assert case.run_a.cancel_token.is_cancelled()
    assert not case.sibling_c.cancel_token.is_cancelled()
    assert [node.state for node in get_compute_orchestrator().nodes.values()] == ["running"]

    case.persist_late_for_a()

    assert case.decisions_for(case.run_a.run_id) == [REFUSED_WITH_NOTHING_TO_RETIRE]
    assert case.stored_row() is None
    assert case.run_a.run_id not in retained_row_run_ids_for_tests()


def test_superseded_cancel_before_the_ladder_claim_refuses_a_and_persists_b(
    supersede_cancel: Callable[[HeldAt], SupersededCancel],
) -> None:
    case = supersede_cancel(HeldAt.LADDER_CLAIM)

    _assert_a_is_superseded_and_its_late_persist_refused(case)

    case.release_worker.set()
    _wait_for_row_complete(case.run_b)
    _wait_until(lambda: case.stored_row() is not None)
    assert case.decisions_for(case.run_b.run_id) == [PersistDecision.allow()]
    assert case.decisions_for(case.run_a.run_id) == [REFUSED_WITH_NOTHING_TO_RETIRE]

    case.end_stream()
    _wait_until(lambda: not retained_row_run_ids_for_tests())


@pytest.fixture
def superseded_cancel_mid_step(
    supersede_cancel: Callable[[HeldAt], SupersededCancel],
    request: pytest.FixtureRequest,
) -> SupersededCancel:
    """A superseded cancel whose A step is in flight.

    In this ordering the scope's ladder stays on A and sibling C stays
    registered after the stream ends. C is retired once the test body has run,
    so the leak check reports only what the body asserts.
    """
    case = supersede_cancel(HeldAt.TIER_STEP)
    sibling_run_id = case.sibling_c.run_id

    def retire_sibling() -> None:
        if get_row_run(sibling_run_id) is not None:
            apply_scores_row_lifecycle(RowLifecycleOp.RETIRE, sibling_run_id)

    request.addfinalizer(retire_sibling)
    return case


def test_superseded_cancel_mid_step_refuses_a_late_persist(
    superseded_cancel_mid_step: SupersededCancel,
) -> None:
    case = superseded_cancel_mid_step

    _assert_a_is_superseded_and_its_late_persist_refused(case)

    case.release_worker.set()
    _wait_for_row_complete(case.run_b)
    _wait_until(lambda: len(case.decisions_for(case.run_a.run_id)) == 2)
    assert case.decisions_for(case.run_a.run_id) == [REFUSED_WITH_NOTHING_TO_RETIRE] * 2
    assert case.run_a.run_id not in retained_row_run_ids_for_tests()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "#728: with A's step in flight under the sibling rule, B's row completes on "
        "A's cancelled result with no stored row and sibling C stays registered"
    ),
)
def test_superseded_cancel_mid_step_persists_b(
    superseded_cancel_mid_step: SupersededCancel,
) -> None:
    case = superseded_cancel_mid_step

    case.release_worker.set()
    _wait_for_row_complete(case.run_b)
    _wait_until(lambda: case.stored_row() is not None)

    case.end_stream()
    _wait_until(lambda: not retained_row_run_ids_for_tests())
