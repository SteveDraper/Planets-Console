"""How a scores export sees a scheduler run's tier ladder at its scores epoch."""

from __future__ import annotations

from dataclasses import dataclass

from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.military_score_inference.tier_ladder import HeldRowSolve, TierLadder


@dataclass(frozen=True, slots=True)
class CurrentLadder:
    """A scheduler run whose ladder, read once, was computed for the export's scores epoch."""

    run: RowRun
    ladder: TierLadder

    def held_row_solve(self) -> HeldRowSolve | None:
        """What the row holds now for the turn it shows (``TierLadder.held_row_solve``)."""
        return self.ladder.held_row_solve(self.run.session)


@dataclass(frozen=True, slots=True)
class StaleLadder:
    """A scheduler run whose ladder is from another scores epoch, or no claim rebuilt it.

    Its content was computed under inputs the export no longer has (an older
    hull mask or ``fleet@(N-1)``), so the export holds nothing from it.
    """

    run: RowRun


type SchedulerLadderView = CurrentLadder | StaleLadder


def scheduler_ladder_view(run: RowRun, export_epoch: int) -> SchedulerLadderView:
    """How an export formed at ``export_epoch`` sees ``run``'s ladder (read once)."""
    ladder = run.ladder
    if ladder.serves_scores_epoch(export_epoch):
        return CurrentLadder(run, ladder)
    return StaleLadder(run)
