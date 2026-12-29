"""The guard a scores tier persist writes its row through."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.scores.epoch import ScoresEpochPersistGuard, player_row_saves_held
from api.analytics.scores.export_services import resolve_scores_services
from api.analytics.scores.tier_row_run_registry import TierLadderStamp, is_current_ladder_claim
from api.compute.scope import ComputeScope
from api.exceptions import CoreAPIError


class RowRunPersistRefused(CoreAPIError):
    """A row save whose ladder claim is no longer its scope's current one; nothing is written.

    The run was cancelled or retired, or a newer claim took the scope, so no
    one waits for this save. It is not a ``DiscardedWorkRefused``: the node
    is neither re-queued nor failed for it.
    """

    http_error: int = 409


@dataclass(frozen=True)
class TierRowPersistGuard:
    """Admits a tier step's row write only while its ladder claim and scores epoch are current.

    The claim question is asked inside the hold every save of the player's
    rows takes, so a save that waited for a newer run's save is refused. It
    comes before the epoch guard, whose hold of fleet's generation lock allows
    no other lock inside it.
    """

    ctx: AnalyticQueryContext
    scope: ComputeScope
    stamp: TierLadderStamp

    @contextmanager
    def admitted(self) -> Iterator[None]:
        """Hold for the write.

        Raises ``RowRunPersistRefused`` when the claim is no longer current,
        and ``DiscardedWorkRefused`` when only the epoch has moved.
        """
        with player_row_saves_held(resolve_scores_services(self.ctx), self.scope):
            if not is_current_ladder_claim(self.scope, self.stamp):
                raise RowRunPersistRefused(
                    "scores write refused: its run no longer holds the row's tier ladder"
                )
            epoch_guard = ScoresEpochPersistGuard(
                ctx=self.ctx, scope=self.scope, epoch=self.stamp.scores_epoch
            )
            with epoch_guard.admitted():
                yield
