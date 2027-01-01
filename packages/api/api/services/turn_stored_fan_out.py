"""Fan a stored turn out to the analytics it invalidates, then wake scores.

A stored turn ``t`` makes durable analytic state at host turns from ``t - 1``
stale. :class:`TurnStoredFanOut` is the one home of the order and failure
policy for that work:

1. the scores consumer plans the write once: host turns {t, t-1}, plus t+1
   when stored board t+1 depends on t (its change columns are derived from
   t), or as a fail-safe when that lookup failed. Invalidate, cancel and the
   wake all use that plan, so they cannot disagree;
2. the scores consumer invalidates: for a write of turn 1 in an accelerated
   game, or one whose settings lookup failed (the fail-safe), every roster
   player's fleet epoch is bumped first (the players of stored turn 1 and the
   owners on boards 1 and 2), since fleet reads turn 1 there without requiring
   it and a player with no stored ledger has no ledger delete to bump it; then,
   for a plan that includes t+1, the fleet epochs a stale board t+1 fed are
   bumped; then the planned scores rows are deleted and the fleet ledgers they
   fed are cascaded (deleted with their epochs bumped; a stored turn N or N+1
   removes the first reliable row N, whose backfill-turn ledgers go), the open
   streams' runs there are cancelled (lifecycle CANCEL and a queued abort,
   which plans, submits and drains nothing), and every fleet ledger stored at
   t or later is deleted with its player's epochs bumped, so work the wake
   registers sees the bumped epochs;
3. every other invalidator runs (homeworld evidence, visibility coverage and history);
4. the scores re-admit, the only part that starts compute, runs with
   ``force_schedule`` through ``run_after_root_plans``: at once when no root
   plan is open on this thread, otherwise once the outermost one closes.
   The live rows whose ledgers the cascade or the fleet delete removed are
   woken with it, after the scoreboard rows.

Nothing here starts work above ``t`` while the fan-out runs: the
invalidations only delete, cancel and bump, and the only work above ``t``
(row t+1 of a widened plan, and the later fleet rows that lost a ledger) is
re-admits, held with the rest of the wake.
A turn stored while a submit fills its dependency chain therefore never plans
inside that submit's root plans, so fetch nesting stays bounded however many
turns are missing. When row t+1's own ensure stored t, that row is cancelled
and restarted once by the wake.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from typing import Protocol, TypeAlias

from api.callback_containment import FailureCollector
from api.exceptions import CoreAPIError
from api.models.turn_write import TurnWrite
from api.services.evidence_bump import WakeTarget
from api.services.in_flight_orchestrator import OrchestratorResolver, in_flight_orchestrator
from api.services.inference_invalidation_service import ScoresTurnWritePlan

TurnWriteCallback: TypeAlias = Callable[[TurnWrite], None]


class ScoresTurnWriteConsumer(Protocol):
    """The scores consumer of a stored turn, split so only its re-admit is held.

    ``plan_turn_write`` never raises, and ``invalidate_for_turn_write`` puts
    every failure, the plan's own lookup failures included, into ``failures``.
    """

    def plan_turn_write(self, write: TurnWrite) -> ScoresTurnWritePlan: ...

    def invalidate_for_turn_write(
        self, plan: ScoresTurnWritePlan, failures: FailureCollector
    ) -> tuple[WakeTarget, ...]: ...

    def wake_for_turn_write(
        self, plan: ScoresTurnWritePlan, ledger_wake: tuple[WakeTarget, ...]
    ) -> None: ...


class TurnStoredInvalidationError(CoreAPIError):
    """An invalidation failed after turn ``write`` was stored.

    The turn itself is stored and readable; the first invalidation error is
    chained as ``__cause__``. Every other invalidation and the scores wake
    still ran.
    """

    client_detail = (
        "The turn was stored, but the results that depend on it could not be updated. "
        "The server log has the details."
    )

    def __init__(self, write: TurnWrite) -> None:
        super().__init__(
            f"turn {write.turn_number} of game {write.game_id} was stored for player "
            f"{write.perspective}, but invalidating the analytics it makes stale failed"
        )
        self.write = write


class TurnStoredFanOut:
    """Run every turn-stored invalidation, then hand the scores wake to the orchestrator.

    The orchestrator is resolved at each call, so building the fan-out never
    creates it; when the process has none, the absent stand-in runs the wake
    at once.
    """

    def __init__(
        self,
        scores: ScoresTurnWriteConsumer,
        invalidators: Sequence[TurnWriteCallback],
        orchestrator: OrchestratorResolver,
    ) -> None:
        self._scores = scores
        self._invalidators = tuple(invalidators)
        self._resolve_orchestrator = orchestrator

    def on_turn_stored(self, write: TurnWrite) -> None:
        """Invalidate and cancel at once, then wake scores after any open root plans.

        Each invalidation is contained, so every one runs and the wake is
        handed over even when one fails; the first failure is then raised as
        :class:`TurnStoredInvalidationError`. A failed wake is contained and
        logged by ``run_after_root_plans`` and never reaches the storer.
        """
        failures = FailureCollector()
        plan = self._scores.plan_turn_write(write)
        ledger_wake: list[WakeTarget] = []
        failures.run(
            lambda: ledger_wake.extend(self._scores.invalidate_for_turn_write(plan, failures)),
            "Turn-stored scores invalidation",
        )
        for invalidator in self._invalidators:
            failures.run(partial(invalidator, write), "Turn-stored invalidator")
        in_flight_orchestrator(self._resolve_orchestrator()).run_after_root_plans(
            partial(self._scores.wake_for_turn_write, plan, tuple(ledger_wake))
        )
        if failures.first_error is not None:
            raise TurnStoredInvalidationError(write) from failures.first_error
