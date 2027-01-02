"""A cancelled run whose scope a later registration has taken cannot save its row.

Run A is cancelled while a sibling background run C still holds the scope, so the
cancel does not abort the scope's node, and the stream re-admits the row as
run B. A's ladder claim is no longer the scope's, so A's late persist is refused
and writes nothing, and B's row reaches a terminal.

Two orderings: the worker is held before the scope's ladder claim (A never
claimed), or inside A's tier step (A's step in flight).
"""

from __future__ import annotations

import enum
import threading
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from api.analytics.export_context import (
    backfill_earlier_turns_disabled,
    make_analytic_query_context,
)
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_stream_rows import (
    ScheduledInferenceRow,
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
from api.analytics.military_score_inference.row_complete_factory import row_complete_with_summary
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores import persist_guard
from api.analytics.scores.compute_orchestration import ScoresPersistencePolicy
from api.analytics.scores.row_lifecycle import apply_scores_row_lifecycle
from api.analytics.scores.tier_row_run_registry import (
    TierLadderStamp,
    get_row_run,
    retained_row_run_ids_for_tests,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import get_compute_orchestrator, reset_orchestrators_for_tests
from api.compute.scope import ComputeScope
from api.models.search_effort_level import DEFAULT_SEARCH_EFFORT_LEVEL
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api.streaming.table_stream.row_run_lifecycle import RowLifecycleOp
from api_test_support.export_chain_test_fixtures import fixed_turn_settings, scores_export_context

from tests.scores_exports_helpers import (
    FINISHED_SEARCH_EFFORT,
    accept_stream_bound,
    schedule_connect_row,
)
from tests.scores_held_worker_helpers import (
    hold_first_ladder_claim,
    patch_tier_step_that_completes_the_ladder,
)
from tests.scores_ladder_helpers import CLAIM_SCORES_EPOCH
from tests.scores_row_lifecycle_test_helpers import (
    _patch_scores_dag_without_fleet_deps,
    _wait_until,
    schedule_row_admission,
    stream_scope,
    wait_for_row_complete,
)
from tests.table_stream_test_helpers import end_stream_inline, install_scheduled_row
from tests.worker_gate import WorkerGate

GAME_ID = 628580
PERSPECTIVE = 1

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


class HeldAt(enum.Enum):
    """Where the scope's one worker is held while A is cancelled and B re-admitted."""

    LADDER_CLAIM = "ladder_claim"
    TIER_STEP = "tier_step"


@dataclass(frozen=True, slots=True)
class SupersededCancel:
    """A superseded cancel at one scope, with the worker still held.

    ``claim_answers`` holds, per save that asked whether its ladder claim is
    current, the saving run's id and the answer.
    """

    scheduler: InferenceRowScheduler
    controller: InferenceTableStreamController
    persistence: InferenceRowPersistenceService
    run_a: InferenceRowStreamSession
    run_b: InferenceRowStreamSession
    sibling_c: InferenceRowStreamSession
    claim_answers: list[tuple[str, bool]]
    release_worker: threading.Event

    @property
    def player_id(self) -> int:
        return self.run_a.player_id

    def stored_row(self) -> PersistedInferenceRow | None:
        return self.persistence.get_row(
            GAME_ID, PERSPECTIVE, self.run_a.turn_number, self.player_id
        )

    def claim_answers_for(self, run_id: str) -> list[bool]:
        return [answer for saving_run_id, answer in self.claim_answers if saving_run_id == run_id]

    def persist_late_for_a(self) -> None:
        """Run A's persist as its worker would after the cancel, under A's claim."""
        scope = scores_root_scope_for_session(self.run_a)
        generation = get_compute_orchestrator().nodes[scope].execution_generation
        ScoresPersistencePolicy().persist(
            self.controller.query_context,
            scope,
            {
                "runId": self.run_a.run_id,
                "rowComplete": row_complete_with_summary(
                    InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}),
                    summary="the superseded run must not persist",
                ),
                "onWalk": False,
                "ladderStamp": TierLadderStamp(self.run_a.run_id, generation, CLAIM_SCORES_EPOCH),
                "searchEffort": FINISHED_SEARCH_EFFORT,
                "improvesStoredRow": False,
            },
        )

    def end_stream(self) -> None:
        end_stream_inline(self.scheduler, self.controller.scope, self.controller.stream_token)


def _record_claim_answers(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    answers: list[tuple[str, bool]] = []
    is_current = persist_guard.is_current_ladder_claim

    def recording_is_current(scope: ComputeScope, stamp: TierLadderStamp) -> bool:
        answer = is_current(scope, stamp)
        answers.append((stamp.run_id, answer))
        return answer

    monkeypatch.setattr(persist_guard, "is_current_ladder_claim", recording_is_current)
    return answers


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

    gate = WorkerGate()
    patch_tier_step_that_completes_the_ladder(
        monkeypatch, gate if held_at is HeldAt.TIER_STEP else None
    )
    if held_at is HeldAt.LADDER_CLAIM:
        hold_first_ladder_claim(monkeypatch, gate)
    claim_answers = _record_claim_answers(monkeypatch)

    persistence = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    query_context = make_analytic_query_context(
        sample_turn,
        TurnAnalyticsOptions(),
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        export_services={
            SCORES_ANALYTIC_ID: scores_export_context(
                fleet_persistence=None,
                persistence=persistence,
                turn_settings=fixed_turn_settings(sample_turn.settings),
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
    request.addfinalizer(gate.release.set)
    controller = InferenceTableStreamController(
        scope=scope,
        stream_token=stream_token,
        turn=sample_turn,
        reload_host_turn=lambda: sample_turn,
        player_ids=(player_id,),
        scheduler=scheduler,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        persistence=persistence,
        query_context=query_context,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    controller.attach()

    registered_a = controller.schedule_player_row(
        player_id, schedule_row_admission(sample_turn, player_id)
    )
    accept_stream_bound(registered_a.registration)
    scheduled_a = registered_a.row
    install_scheduled_row(controller, player_id, scheduled_a)
    _wait_until(gate.held.is_set)

    sibling_c = schedule_connect_row(
        scheduler,
        score=next(row for row in sample_turn.scores if row.ownerid == player_id),
        turn=sample_turn,
        player_id=player_id,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        query_context=query_context,
        persistence=persistence,
    )[0].session

    assert controller.reschedule_player(player_id) is True
    scheduled_b: ScheduledInferenceRow = controller.scheduled_rows[player_id]
    return SupersededCancel(
        scheduler=scheduler,
        controller=controller,
        persistence=persistence,
        run_a=scheduled_a.session,
        run_b=scheduled_b.session,
        sibling_c=sibling_c,
        claim_answers=claim_answers,
        release_worker=gate.release,
    )


def _assert_a_is_superseded_and_its_late_persist_refused(case: SupersededCancel) -> None:
    assert case.run_a.cancel_token.is_cancelled()
    assert not case.sibling_c.cancel_token.is_cancelled()
    assert [node.state for node in get_compute_orchestrator().nodes.values()] == ["running"]

    case.persist_late_for_a()

    assert case.claim_answers_for(case.run_a.run_id) == [False]
    assert case.stored_row() is None
    assert case.run_a.run_id not in retained_row_run_ids_for_tests()


def test_superseded_cancel_before_the_ladder_claim_refuses_a_and_persists_b(
    supersede_cancel: Callable[[HeldAt], SupersededCancel],
) -> None:
    case = supersede_cancel(HeldAt.LADDER_CLAIM)

    _assert_a_is_superseded_and_its_late_persist_refused(case)

    case.release_worker.set()
    wait_for_row_complete(case.run_b)
    _wait_until(lambda: case.stored_row() is not None)
    assert case.claim_answers_for(case.run_b.run_id) == [True]
    assert case.claim_answers_for(case.run_a.run_id) == [False]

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
    wait_for_row_complete(case.run_b)
    _wait_until(lambda: len(case.claim_answers_for(case.run_a.run_id)) == 2)
    assert case.claim_answers_for(case.run_a.run_id) == [False, False]
    assert case.stored_row() is None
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
    wait_for_row_complete(case.run_b)
    _wait_until(lambda: case.stored_row() is not None)

    case.end_stream()
    _wait_until(lambda: not retained_row_run_ids_for_tests())
