"""A shell scoreboard tier ladder on an orchestrator whose pool never runs work.

``ShellLadder`` registers one player's RowRun through a live scores stream on a
real ``InferenceRowScheduler``, then runs the real scores ``tier_solve`` wire
builder and step with the tier job scripted. A scripted tier that continues
finishes one tier of the run's ladder; one that completes the row finishes the
ladder.

The ``ladder`` fixture is that ladder for the sample turn's inference target
player; ``first_reliable_turn_ladder`` is the same player's ladder at the sample
game's first reliable scoreboard turn. The ``no_scores_row_runs`` fixture clears
every scores RowRun and scheduler claim before and after a test; a module opts in with
``pytest.mark.usefixtures``. ``conftest`` loads this module as a plugin so every
test module shares both fixtures.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from api.analytics.fleet import REGISTRATION as FLEET_REGISTRATION
from api.analytics.fleet.injected_services import resolve_fleet_services
from api.analytics.military_score_inference.hull_catalog_mask import resolve_hull_catalog_mask
from api.analytics.military_score_inference.inference_row_runner import (
    InferenceTierJobCallbacks,
    TierJobContinue,
    TierJobOutcome,
    TierJobRowComplete,
    run_inference_tier_job,
)
from api.analytics.military_score_inference.inference_scheduler import (
    InferenceRowScheduler,
    reset_inference_row_scheduler_for_tests,
)
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.military_score_inference.inference_stream_rows import build_inference_row_plan
from api.analytics.military_score_inference.inference_stream_scope import (
    InferenceStreamScope,
    scores_root_scope_for_session,
)
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.models import InferenceResult
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.row_complete_factory import row_complete_with_summary
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.military_score_inference.search_effort import DEFAULT_SEARCH_EFFORT_LEVEL
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.military_score_inference.tier_ladder import LadderRebuild
from api.analytics.scores import REGISTRATION as SCORES_REGISTRATION
from api.analytics.scores.compute_orchestration import (
    SCORES_TIER_SOLVE,
    build_scores_tier_solve_job_wire,
    run_scores_tier_solve,
)
from api.analytics.scores.epoch import scores_epoch_from
from api.analytics.scores.export_services import resolve_scores_services
from api.analytics.scores.tier_row_run_registry import (
    ClaimPrecedence,
    LadderClaim,
    TierLadderStamp,
    claim_tier_ladder,
    is_current_ladder_claim,
    new_tier_row_run,
    register_row_run,
    reset_tier_row_run_registry_for_tests,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute import ComputeOrchestrator, ComputeRequest, ComputeScope, build_compute_registry
from api.compute.orchestrator_state import ComputeHandle
from api.compute.pools import PoolStepWork
from api.compute.submission_open import SubmissionOpen
from api.compute.wire import DependencyOutputs
from api.models.game import TurnInfo
from api_test_support.export_chain_test_fixtures import export_chain_query_context

from tests.compute_pool_test_helpers import complete_running_pool_step
from tests.inference_observation_helpers import reported_row_observation
from tests.scores_exports_helpers import (
    GAME_ID,
    first_reliable_turn_from,
    inference_target_player_id,
    perspective,
)
from tests.submission_open_helpers import explicit_submission_open, live_execution
from tests.table_stream_test_helpers import end_stream_inline

# The execution generation and scores epoch a direct claim carries unless the
# test names another.
CLAIM_EXECUTION_GENERATION = 1
CLAIM_SCORES_EPOCH = 0

# A ladder rebuild under no user mask override, for tests that claim directly.
NO_OVERRIDE_REBUILD = LadderRebuild(user_override=None, scores_epoch=CLAIM_SCORES_EPOCH)

# For a test that runs tier jobs with no stream to report to.
SILENT_CALLBACKS = InferenceTierJobCallbacks(
    emit_tier_started_progress=lambda: None,
    emit_progress=lambda: None,
    emit_held_solutions=lambda: None,
)


def claim_ladder(
    scope: ComputeScope,
    *,
    execution_generation: int = CLAIM_EXECUTION_GENERATION,
    scores_epoch: int = CLAIM_SCORES_EPOCH,
) -> LadderClaim | None:
    """Claim ``scope``'s tier ladder for a live node execution, as a tier wire build does."""
    return claim_tier_ladder(
        scope,
        execution_generation=execution_generation,
        rebuild=LadderRebuild(user_override=None, scores_epoch=scores_epoch),
        is_execution_live=live_execution,
    )


def stamp_run_ladder(
    run: RowRun, *, execution_generation: int = CLAIM_EXECUTION_GENERATION
) -> TierLadderStamp:
    """Claim ``run``'s ladder for one node execution, as a tier wire build does.

    Returns the claim's stamp, which the run's persist payload carries.

    The run must be the scope's top-ranked ``REGISTERED`` run. Stamped, it models a
    row whose ladder is in use, which a stream end keeps ``DETACHED`` for resume
    and late persist.
    """
    session = run.session
    scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=session.game_id,
        perspective=session.perspective,
        turn=session.turn_number,
        player_id=session.player_id,
    )
    claim = claim_ladder(scope, execution_generation=execution_generation)
    assert claim is not None and claim.run is run
    return claim.stamp


def may_still_save(session: InferenceRowStreamSession, stamp: TierLadderStamp) -> bool:
    """Whether a row save ``session``'s run makes under ``stamp`` may write, by its ladder claim."""
    return is_current_ladder_claim(scores_root_scope_for_session(session), stamp)


def ladder_session(sample_turn, player_id: int) -> InferenceRowStreamSession:
    score = next(row for row in sample_turn.scores if row.ownerid == player_id)
    return InferenceRowStreamSession(
        player_id=player_id,
        observation=reported_row_observation(score, sample_turn),
        turn=sample_turn,
        game_id=GAME_ID,
        perspective=perspective(sample_turn),
        turn_number=sample_turn.settings.turn,
    )


def ladder_scope(sample_turn, player_id: int) -> ComputeScope:
    return ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=GAME_ID,
        perspective=perspective(sample_turn),
        turn=sample_turn.settings.turn,
        player_id=player_id,
    )


def finish_one_tier(ladder_state: PolicyLadderState) -> None:
    ladder_state.next_step_index += 1


def finish_ladder(ladder_state: PolicyLadderState) -> None:
    ladder_state.ladder_complete = True


def solve_row(run: RowRun) -> RowComplete:
    """Run the row's tier jobs until it finishes, and return its terminal."""
    outcome = run_inference_tier_job(run, SILENT_CALLBACKS)
    while isinstance(outcome, TierJobContinue):
        outcome = run_inference_tier_job(run, SILENT_CALLBACKS)
    return outcome.row_complete


def durable_row_complete(summary: str) -> TierJobOutcome:
    return TierJobRowComplete(
        row_complete=row_complete_with_summary(
            InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}),
            summary=summary,
        ),
    )


@contextmanager
def scripted_tier_job(
    outcome: TierJobOutcome | BaseException,
    *,
    on_tier_step: Callable[[RowRun], None] = lambda _run: None,
) -> Iterator[None]:
    """Script every scores tier job run inside the block.

    Each job calls ``on_tier_step`` with its run, then raises ``outcome`` or
    returns it. A continue finishes one tier of the run's ladder; a row
    complete finishes the ladder.
    """

    def tier_job(run: RowRun, _callbacks) -> TierJobOutcome:
        on_tier_step(run)
        if isinstance(outcome, BaseException):
            raise outcome
        ladder_state = run.ladder.ladder_state
        if isinstance(outcome, TierJobContinue):
            finish_one_tier(ladder_state)
        else:
            finish_ladder(ladder_state)
        return outcome

    with patch(
        "api.analytics.scores.compute_orchestration.run_inference_tier_job",
        side_effect=tier_job,
    ):
        yield


class ShellLadder:
    """The shell scoreboard ladder for one player, opened through a live scores stream.

    ``make_scheduler`` builds its scheduler: the ``make_inference_scheduler``
    fixture, since the ladder ends its streams.
    """

    def __init__(
        self,
        sample_turn,
        persistence,
        make_scheduler: Callable[..., InferenceRowScheduler],
        *,
        on_held_solutions_updated: Callable[[InferenceRowStreamSession], None] | None = None,
    ) -> None:
        self.sample_turn = sample_turn
        self.player_id = inference_target_player_id(sample_turn)
        self.persistence = persistence
        self.scheduler = make_scheduler(
            defer_orchestrator_submit=True,
            on_held_solutions_updated=on_held_solutions_updated,
        )
        self.stream_scope = InferenceStreamScope(
            game_id=GAME_ID,
            perspective=perspective(sample_turn),
            turn_number=sample_turn.settings.turn,
        )
        self.open_stream()
        self.ctx = export_chain_query_context(
            sample_turn,
            persistence=persistence,
            scheduler=self.scheduler,
            seed_fleet_prerequisites_for=self.player_id,
        )
        self.scope = ladder_scope(sample_turn, self.player_id)
        self.submitted_work: list[PoolStepWork] = []
        self.orchestrator = ComputeOrchestrator(
            compute_registry=build_compute_registry((FLEET_REGISTRATION, SCORES_REGISTRATION)),
            pool_submitter=lambda _node, _step, *, work: self.submitted_work.append(work),
        )
        # (run_id, tier index the step started at) for every executed tier step.
        self.tier_steps: list[tuple[str, int]] = []

    @property
    def tier_runs(self) -> list[str]:
        return [run_id for run_id, _tier_index in self.tier_steps]

    def open_stream(self) -> InferenceRowStreamSession:
        """Open a scores stream at the ladder's scope and register its row, as connect does.

        The new stream's row becomes ``session``. Opened again, this is a reopen
        (after ``close_stream``) or a same-scope preempt (before it).
        """
        self.stream_token = self.scheduler.begin_scope(self.stream_scope)
        self.session = ladder_session(self.sample_turn, self.player_id)
        self.scheduler.enqueue_tier_ladder(self.session, stream_token=self.stream_token)
        return self.session

    def register_background_run(self) -> InferenceRowStreamSession:
        """Register a row no stream owns, as an export admit or a walk hop does."""
        session = ladder_session(self.sample_turn, self.player_id)
        self.scheduler.enqueue_tier_ladder(session)
        return session

    def submit(
        self,
        *,
        force_fresh: bool = False,
        submission_open: SubmissionOpen | None = None,
        runs_when_satisfied: bool = False,
    ) -> None:
        self.orchestrator.submit(
            ComputeRequest(
                ctx=self.ctx,
                scope=self.scope,
                step_kind=SCORES_TIER_SOLVE,
                force_fresh=force_fresh,
                submission_open=submission_open,
                runs_when_satisfied=runs_when_satisfied,
            )
        )
        assert self.orchestrator.nodes[self.scope].state == "running"

    def resubmit_finished(self) -> ComputeHandle:
        """Submit the finished scope again without ``force_fresh``; it must stay finished."""
        return self.orchestrator.submit(ComputeRequest(ctx=self.ctx, scope=self.scope))

    def build_wire(self, *, generation_offset: int = 0) -> dict:
        """Build the scores tier job wire for the ladder's scope, as the orchestrator does.

        The wire carries the node's execution generation plus ``generation_offset``;
        an offset of one stands for a node replaced since the ladder's last step.
        """
        return build_scores_tier_solve_job_wire(
            self.scope,
            dependency_outputs=DependencyOutputs(),
            ctx=self.ctx,
            submission_open=explicit_submission_open(),
            execution_generation=(
                self.orchestrator.nodes[self.scope].execution_generation + generation_offset
            ),
            is_execution_live=live_execution,
        )

    def listen_for_scope_outcomes(self) -> None:
        """Attach the scores scope-outcome listener, as a live submit does, to the orchestrator."""
        self.orchestrator.observers.register_scope_outcome_listener(
            self.scheduler._on_orchestrator_scope_outcome
        )

    def close_stream(self) -> None:
        """End the stream as its off-lock runner would: detach its own row, then release pause."""
        end_stream_inline(self.scheduler, self.stream_scope, self.stream_token)

    def execute_tier(
        self,
        outcome: TierJobOutcome | BaseException,
        *,
        on_tier_step: Callable[[RowRun], None] = lambda _run: None,
    ) -> object:
        """Build and run the node's last submitted tier step on the worker.

        The tier job calls ``on_tier_step`` with its run, after any pending
        ladder rebuild is applied. Returns the step's result wire. The
        orchestrator has not taken it yet, so nothing has persisted. A failing
        tier raises.
        """

        def record_tier_step(run: RowRun) -> None:
            self.tier_steps.append((run.run_id, run.ladder.ladder_state.next_step_index))
            on_tier_step(run)

        with scripted_tier_job(outcome, on_tier_step=record_tier_step):
            work = self.submitted_work[-1]
            return work.run_step(work.job_wire_for(self.scope))

    def complete_tier(self, result_wire: object) -> None:
        """Hand an executed step's result back to the orchestrator, which persists it."""
        complete_running_pool_step(self.orchestrator, self.scope, result_wire=result_wire)

    def run_tier(
        self,
        outcome: TierJobOutcome | BaseException,
        *,
        on_tier_step: Callable[[RowRun], None] = lambda _run: None,
    ) -> None:
        """Build and run the node's last submitted tier step, then hand the result back."""
        try:
            result_wire = self.execute_tier(outcome, on_tier_step=on_tier_step)
        except Exception as exc:
            complete_running_pool_step(self.orchestrator, self.scope, error=exc)
            return
        self.complete_tier(result_wire)

    def run_tier_solving_with(
        self,
        resolved: PriorTurnFleetTorpResolution,
        *,
        advance_ladder: Callable[[PolicyLadderState], None] = finish_one_tier,
    ) -> PriorTurnFleetTorpResolution | None:
        """Run one real tier job whose wire resolves ``resolved``; return its step's prior fleet.

        The tier step solves nothing: it calls ``advance_ladder``.
        """
        step_prior_fleets: list[PriorTurnFleetTorpResolution | None] = []

        def tier_step(state: PolicyLadderState, *_args, prior_fleet, **_kwargs) -> None:
            step_prior_fleets.append(prior_fleet)
            advance_ladder(state)

        work = self.submitted_work[-1]
        with (
            patch(
                "api.analytics.scores.compute_orchestration.resolve_prior_fleet_for_scores",
                return_value=resolved,
            ),
            patch(
                "api.analytics.military_score_inference.inference_row_runner.run_policy_ladder_tier_step",
                tier_step,
            ),
        ):
            result_wire = work.run_step(work.job_wire_for(self.scope))
        self.complete_tier(result_wire)
        (step_prior_fleet,) = step_prior_fleets
        return step_prior_fleet

    @property
    def changed_override(self) -> frozenset[int]:
        """The hull mask user override ``change_mask`` saves: two hulls of the player's catalog."""
        catalog = resolve_hull_catalog_mask(
            self.sample_turn, self.player_id, user_enabled_hull_ids=None
        ).master_hull_ids
        return frozenset(sorted(catalog)[:2])

    def change_mask(self) -> None:
        """Save a hull mask override for the ladder's player, as the mask route does."""
        resolve_scores_services(self.ctx).mask_overrides.change(
            GAME_ID, self.player_id, self.changed_override
        )

    def bump_prior_fleet_turn(self) -> None:
        """Bump the player's fleet@(N-1) turn generation, which moves the ladder's fleet term."""
        resolve_fleet_services(self.ctx).persistence.bump_player_and_turn_invalidations(
            GAME_ID, self.scope.perspective, self.player_id, (self.scope.turn - 1,)
        )

    def superseding_prior_fleet_ledger_write(self) -> Callable[[], None]:
        """Read the player's final fleet@(N-1) ledger now; return the write that supersedes it.

        The write puts that ledger back at the next evidence generation, so it
        moves the ladder's fleet term. Reading first leaves the returned write
        with no generation-lock wait before ``put_ledger``.
        """
        fleet = resolve_fleet_services(self.ctx).persistence
        fleet_turn = self.scope.turn - 1
        prior = fleet.get_ledger(GAME_ID, self.scope.perspective, fleet_turn, self.player_id)
        assert prior is not None and prior.provenance.is_final, "no seeded final fleet@(N-1)"

        def write() -> None:
            fleet.put_ledger(
                GAME_ID,
                self.scope.perspective,
                fleet_turn,
                self.player_id,
                prior,
                evidence_generation=prior.evidence_generation + 1,
            )

        return write

    def start_on_worker(
        self, action: Callable[[], None]
    ) -> tuple[threading.Thread, threading.Event]:
        """Start ``action`` on a worker thread.

        Returns the started worker and an event set once ``action`` has returned.
        """
        done = threading.Event()

        def run() -> None:
            action()
            done.set()

        worker = threading.Thread(target=run)
        worker.start()
        return worker, done

    def fleet_term(self) -> int:
        """The fleet@(N-1) term of the ladder's scores epoch: the epoch less its mask revision."""
        epoch, mask_snapshot = scores_epoch_from(resolve_scores_services(self.ctx), self.scope)
        return epoch - mask_snapshot.revision

    def persisted_summary(self) -> str | None:
        row = self.persistence.get_row(
            GAME_ID, self.scope.perspective, self.scope.turn, self.player_id
        )
        return None if row is None else row.summary


def solve_stream_row(
    turn: TurnInfo,
    player_id: int,
    *,
    game_id: int,
    perspective: int,
    prior_fleet: PriorTurnFleetTorpResolution,
) -> InferenceResult:
    """Solve a row to its terminal, one real tier step at a time, on a stream row's effort.

    Registers a RowRun, so the test needs ``no_scores_row_runs``.
    """
    plan = build_inference_row_plan(
        score=next(row for row in turn.scores if row.ownerid == player_id),
        turn=turn,
        player_id=player_id,
        game_id=game_id,
        perspective=perspective,
        prior_fleet=prior_fleet,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    run = new_tier_row_run(plan.session, orchestration=plan.orchestration)
    register_row_run(run, precedence=ClaimPrecedence.BACKGROUND)
    while (step := run_scores_tier_solve({"runId": run.run_id})).outcome == "continue":
        pass
    return step.payload["rowComplete"].result


@pytest.fixture
def ladder(
    sample_turn, persistence, make_inference_scheduler, close_background_lane_at_teardown
) -> ShellLadder:
    ladder = ShellLadder(sample_turn, persistence, make_inference_scheduler)
    close_background_lane_at_teardown(ladder.orchestrator)
    return ladder


@pytest.fixture
def first_reliable_turn_ladder(
    sample_turn, persistence, make_inference_scheduler, close_background_lane_at_teardown
) -> ShellLadder:
    """The shell ladder at the sample game's first reliable scoreboard turn N."""
    ladder = ShellLadder(
        first_reliable_turn_from(sample_turn), persistence, make_inference_scheduler
    )
    close_background_lane_at_teardown(ladder.orchestrator)
    return ladder


@pytest.fixture
def no_scores_row_runs() -> Iterator[None]:
    """No scores RowRun or scheduler claim survives from another test."""
    reset_tier_row_run_registry_for_tests()
    reset_inference_row_scheduler_for_tests()
    yield
    reset_tier_row_run_registry_for_tests()
    reset_inference_row_scheduler_for_tests()
