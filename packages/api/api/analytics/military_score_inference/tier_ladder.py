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

from api.analytics.military_score_inference.hull_catalog_mask import resolve_hull_catalog_mask
from api.analytics.military_score_inference.inference_stream_orchestration import (
    InferenceStreamOrchestration,
    new_ladder_state,
)
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState


@dataclass(frozen=True, slots=True)
class TierLadder:
    """A row's policy ladder state and, when it solves in segments, their orchestration.

    ``orchestration`` is None for a row that solves one segment (no accelerated
    split or backfill).

    ``scores_epoch`` is the scores epoch the ladder's content is computed for:
    the epoch of the claim whose rebuild seeded it. A hand-over and the move to
    the next accelerated segment keep it. It is None for a ladder no claim has
    rebuilt (the placeholder a run registers with).
    """

    ladder_state: PolicyLadderState
    orchestration: InferenceStreamOrchestration | None = None
    scores_epoch: int | None = field(kw_only=True)

    def serves_scores_epoch(self, epoch: int) -> bool:
        """True when this ladder's content was computed for scores epoch ``epoch``."""
        return self.scores_epoch == epoch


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
