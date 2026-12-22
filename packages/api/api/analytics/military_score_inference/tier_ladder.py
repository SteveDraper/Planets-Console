"""One scoreboard row's tier ladder, as a single value.

A ladder is the policy ladder state plus, for a row solved in accelerated
segments (split or backfill), the segment orchestration that records each
segment's solve. The two belong together: hand-over moves both to another
run, and progress in one without the other would combine segments from
different ladders. Both held parts are mutable: tier steps update the
``ladder_state`` in place, and recording a finished segment updates the
``orchestration`` in place. ``TierLadder`` itself is frozen, so only the
pairing changes as a unit: a rebuild, a hand-over or the move to the next
accelerated segment installs a new pairing. The prior fleet is not part of a
ladder: each tier step takes it as an argument.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.hull_catalog_mask import resolve_hull_catalog_mask
from api.analytics.military_score_inference.inference_stream_orchestration import (
    InferenceStreamOrchestration,
    new_ladder_state,
)
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.models import (
    InferenceObservation,
    InferenceProblem,
    InferenceResult,
)
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.solver import STATUS_STOPPED
from api.concepts.accelerated_scoreboard_split import AcceleratedInferenceSegment
from api.models.game import TurnInfo


@dataclass(frozen=True, slots=True)
class HeldRowSolve:
    """What an unfinished row holds for the turn it shows, with what it was solved on.

    ``observation`` names the row's own turn; ``solve_turn`` is the turn it was
    solved on, which is a later one for a backfill row. ``segment`` is None for a
    row that does not solve in accelerated segments.
    """

    result: InferenceResult
    catalog: ActionCatalog | None
    problem: InferenceProblem | None
    policy_steps_attempted: tuple[str, ...]
    step_diagnostics: tuple[dict[str, object], ...]
    observation: InferenceObservation
    solve_turn: TurnInfo
    segment: AcceleratedInferenceSegment | None


@dataclass(frozen=True, slots=True)
class TierLadder:
    """A row's policy ladder state and, when it solves in segments, their orchestration.

    ``orchestration`` is None for a row that solves one segment (no accelerated
    split or backfill).

    ``scores_epoch`` is the scores epoch the ladder's content is computed for:
    the epoch of the claim whose rebuild seeded it. A hand-over and the move to
    the next accelerated segment keep it. It is None for a ladder no claim has
    rebuilt (the placeholder a run registers with).

    ``solving_segment`` is the segment ``ladder_state`` solves, fixed when the two
    are paired. The orchestration moves on before the next pairing is installed, so
    a reader without the ``tier_lock`` must not ask it which segment that is.
    """

    ladder_state: PolicyLadderState
    orchestration: InferenceStreamOrchestration | None = None
    scores_epoch: int | None = field(kw_only=True)
    solving_segment: AcceleratedInferenceSegment | None = field(init=False)

    def __post_init__(self) -> None:
        orchestration = self.orchestration
        segment = None if orchestration is None else orchestration.current_segment()
        object.__setattr__(self, "solving_segment", segment)

    def serves_scores_epoch(self, epoch: int) -> bool:
        """True when this ladder's content was computed for scores epoch ``epoch``."""
        return self.scores_epoch == epoch

    @property
    def is_solving_shown_turn(self) -> bool:
        """Whether ``ladder_state`` solves the turn the row shows, not another segment."""
        orchestration = self.orchestration
        return orchestration is None or self.solving_segment == orchestration.path.row_segment

    @property
    def is_stopped(self) -> bool:
        """Whether the row's search has stopped, as an unfinished row reports it.

        A cancel ends the whole row. A time limit ends only the segment being
        solved, so it stops the row only when no other segment is solved after it.
        """
        ladder_state = self.ladder_state
        if ladder_state.cancelled or ladder_state.last_status == STATUS_STOPPED:
            return True
        return ladder_state.time_limited and not self._continues_to_another_segment

    @property
    def _continues_to_another_segment(self) -> bool:
        orchestration = self.orchestration
        if orchestration is None:
            return False
        return self.solving_segment not in (None, orchestration.segments[-1])

    def held_row_solve(self, session: InferenceRowStreamSession) -> HeldRowSolve | None:
        """What the row holds now for the turn it shows, or None before that turn's solve starts.

        That is the live ladder while it solves that turn, then the finished segment
        while another one solves. Safe without the run's ``tier_lock``, which a tier
        step holds for its whole solve.
        """
        orchestration = self.orchestration
        if orchestration is None:
            return self._live_solve(session.observation, session.turn, segment=None)
        observation, solve_turn = orchestration.row_segment_observation(), orchestration.solve_turn
        finished = orchestration.row_segment_solve()
        if finished is not None:
            return HeldRowSolve(
                result=finished.result,
                catalog=finished.catalog,
                problem=finished.problem,
                policy_steps_attempted=tuple(finished.policy_steps_attempted),
                step_diagnostics=tuple(finished.step_diagnostics),
                observation=observation,
                solve_turn=solve_turn,
                segment=finished.segment,
            )
        if not self.is_solving_shown_turn:
            return None
        return self._live_solve(observation, solve_turn, segment=self.solving_segment)

    def _live_solve(
        self,
        observation: InferenceObservation,
        solve_turn: TurnInfo,
        *,
        segment: AcceleratedInferenceSegment | None,
    ) -> HeldRowSolve:
        ladder_state = self.ladder_state
        return HeldRowSolve(
            result=InferenceResult(
                status=ladder_state.last_status,
                solutions=tuple(ladder_state.merged_solutions),
                diagnostics=ladder_state.last_diagnostics,
            ),
            catalog=ladder_state.catalog,
            problem=ladder_state.problem,
            policy_steps_attempted=tuple(ladder_state.policy_steps_attempted),
            step_diagnostics=tuple(ladder_state.step_diagnostics),
            observation=observation,
            solve_turn=solve_turn,
            segment=segment,
        )


@dataclass(frozen=True, slots=True)
class LadderRebuild:
    """What a ladder rebuild seeds from: the player's hull mask user override, at a scores epoch.

    A claim forms both from one mask snapshot (``scores_epoch_from``) and stamps
    its ladder with ``scores_epoch``, so the rebuilt ladder solves under the
    mask that epoch names and records that epoch.
    """

    user_override: frozenset[int] | None
    scores_epoch: int


def rebuild_tier_ladder(
    session: InferenceRowStreamSession,
    previous: TierLadder,
    rebuild: LadderRebuild,
) -> TierLadder:
    """A fresh ladder for ``session`` under ``rebuild``'s mask and epoch, with nothing solved.

    Sets ``session.resolved_mask``, which the fresh ladder seeds from. The
    counterparty fleet loader is carried over from ``previous``; every other
    seeded input comes from the session. Caller holds the run's ``tier_lock``.
    """
    session.resolved_mask = resolve_hull_catalog_mask(
        session.turn, session.player_id, user_enabled_hull_ids=rebuild.user_override
    )
    ladder_state = new_ladder_state(
        session,
        load_counterparty_fleet=previous.ladder_state.load_counterparty_fleet,
    )
    orchestration = None if previous.orchestration is None else previous.orchestration.restarted()
    return TierLadder(ladder_state, orchestration, scores_epoch=rebuild.scores_epoch)
