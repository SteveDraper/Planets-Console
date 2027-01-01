"""Auto-fill missing TurnInfo below an export ensure scope.

Self-chained analytics (``EnsureDependency`` on themselves at ``turn_delta=-1``)
need contiguous stored turns from the ensure floor through the shell turn. This
helper is the shared fill policy when the dependency walk reports a hole.
Orchestrator ``submit`` / ``ensure_scopes`` call
:func:`prepare_dependency_chain_turns` **before** acquiring the orchestrator
lock so loadturn I/O never runs under that lock. It returns the complete walk,
and the orchestrator plans from that walk (``plan_compute_dag``). A root whose
walk is forced (it names an entry step, or its persistence policy is not
satisfied) still fills prior-turn holes when the cheap walk would treat it as
satisfied; the orchestrator chooses ``force_root`` once per prepare.

Apart from the chain, a submit whose root reaches a catalog that sets
``requires_opening_turn`` makes one best-effort fetch of turn 1 of an accelerated
game (:func:`fetch_opening_turn_if_required`), first, before the chain fill.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Literal, Protocol

from api.analytics.export_context import AnalyticQueryContext, EnsureTurn, TurnFetchOutcome
from api.analytics.export_dependency_walk import (
    DependencyWalkResult,
    ensure_dependency_turn_floor,
    export_catalog_closure,
    settings_for_ensure_scope,
    walk_dependency_tree,
)
from api.analytics.export_types import ExportScope, UnavailableReason
from api.concepts.accelerated_scoreboard import first_reliable_accelerated_scoreboard_turn
from api.concepts.ship_id_holds import OPENING_TURN
from api.exceptions import (
    RESULT_FAILURE_CLIENT_DETAIL,
    ValidationError,
    turn_not_stored_client_detail,
)
from api.services.opening_turn_attempts import OpeningTurnAttempts

logger = logging.getLogger(__name__)

SIGN_IN_TO_FILL_CHAIN_GUIDANCE = "(sign in to auto-fetch missing turns for the evidence chain)"
"""Guidance appended when an evidence-chain turn is missing and no login can fetch it."""


@dataclass(frozen=True)
class DependencyChainTurnFill:
    """Outcome of one attempt to auto-fetch missing turns below an ensure scope."""

    fetched_turns: tuple[int, ...]
    """Turn numbers successfully loaded via ``ensure_turn`` in this attempt."""
    still_missing: int | None
    """First turn still absent after the attempt (None when the chain is contiguous)."""
    auto_fetch_unavailable: bool
    """True when no ``ensure_turn`` hook is wired (no login / credential for turn load)."""


def missing_dependency_chain_turns(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
) -> tuple[int, ...]:
    """Return missing turn numbers on ``[ensure floor, scope.turn)`` ascending."""
    floor = ensure_dependency_turn_floor(ctx, scope)
    return tuple(
        turn_number
        for turn_number in range(floor, scope.turn)
        if ctx.load_turn(turn_number) is None
    )


def fill_missing_dependency_chain_turns(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
    *,
    ensure_turn: EnsureTurn | None,
    before_fetch: Callable[[], None],
) -> DependencyChainTurnFill:
    """Auto-fetch each missing turn below ``scope.turn`` via ``ensure_turn``.

    When a login-backed ``ensure_turn`` hook is present, fetch every hole from
    Planets.nu into storage so the ensure walk can continue. Stops at the first
    turn that is not stored afterwards, whatever the hook's outcome.

    ``before_fetch`` is called once, after the holes are worked out and before
    the first ``ensure_turn``, and only when there are holes and a hook to
    fetch them. Whatever it raises propagates with nothing fetched: the
    orchestrator passes its turn-fetch permission check there, which raises
    ``ChainFillDeferredError`` on a thread that may not fetch.

    The fill bounds turn-fetch nesting:

    - It works out every hole on ``[ensure floor, scope.turn)`` once, then
      fetches them in ascending order from this one frame; the loop here, not
      any nested submit, owns the iteration over missing turns.
    - A nested fill for a lower scope reads the same floor, except at the
      accelerated-start boundary: a scope at turn N-1 (N the first reliable
      scoreboard turn) has floor 1 where scopes at N and above have floor N.
    - A stored turn is never fetched twice: holes are the turns ``ctx.load_turn``
      cannot read, and a fetched turn is stored before its turn-stored hook runs.

    Its single caller is :func:`prepare_dependency_chain_turns`, which the
    compute orchestrator runs while planning a root (``submit`` / ``ensure_scopes``).
    """
    missing = missing_dependency_chain_turns(ctx, scope)
    if not missing:
        return DependencyChainTurnFill(
            fetched_turns=(),
            still_missing=None,
            auto_fetch_unavailable=False,
        )
    if ensure_turn is None:
        return DependencyChainTurnFill(
            fetched_turns=(),
            still_missing=missing[0],
            auto_fetch_unavailable=True,
        )

    before_fetch()
    fetched: list[int] = []
    for turn_number in missing:
        if (
            ensure_turn(turn_number) is not TurnFetchOutcome.STORED
            or ctx.load_turn(turn_number) is None
        ):
            return DependencyChainTurnFill(
                fetched_turns=tuple(fetched),
                still_missing=turn_number,
                auto_fetch_unavailable=False,
            )
        fetched.append(turn_number)
    return DependencyChainTurnFill(
        fetched_turns=tuple(fetched),
        still_missing=None,
        auto_fetch_unavailable=False,
    )


ChainFillReason = UnavailableReason | Literal["turn_fetch_failed"]
"""Why a chain fill failed: the dependency walk's reason, or a failed turn fetch."""


class DependencyChainFillError(ValidationError):
    """A compute DAG cannot be planned because a required turn is still missing.

    ``detail`` states the failure without a caller's framing; ``str(error)`` is
    ``"cannot plan compute DAG: " + detail``. A caller that reports the failure
    in its own words prefixes ``detail`` instead of rebuilding it.
    ``client_detail`` is the player's text: it names the missing turn when that
    is known, and says what to do about it.
    """

    client_detail: str

    def __init__(
        self,
        detail: str,
        *,
        reason: ChainFillReason,
        missing_turn: int | None,
        client_detail: str,
    ) -> None:
        super().__init__(f"cannot plan compute DAG: {detail}", client_detail=client_detail)
        self.detail = detail
        self.reason = reason
        self.missing_turn = missing_turn


def _fill_error(fill: DependencyChainTurnFill) -> DependencyChainFillError:
    missing_turn = fill.still_missing
    if fill.auto_fetch_unavailable:
        return DependencyChainFillError(
            f"turn {missing_turn} is not stored {SIGN_IN_TO_FILL_CHAIN_GUIDANCE}",
            reason="turn_not_stored",
            missing_turn=missing_turn,
            client_detail=(
                f"{turn_not_stored_client_detail(missing_turn)} Log in to Planets.nu to load it."
            ),
        )
    detail = f"could not load turn {missing_turn} from Planets.nu (required for the evidence chain"
    if fill.fetched_turns:
        fetched = ",".join(str(turn_number) for turn_number in fill.fetched_turns)
        detail += f"; auto-fetched turns {fetched} before failure"
    detail += ")"
    return DependencyChainFillError(
        detail,
        reason="turn_fetch_failed",
        missing_turn=missing_turn,
        client_detail=(
            f"Turn {missing_turn} could not be loaded from Planets.nu. "
            "Try again, or log in again if it keeps failing."
        ),
    )


def _walk_unavailable_error(
    reason: UnavailableReason,
    missing_turn: int | None,
) -> DependencyChainFillError:
    if reason != "turn_not_stored":
        detail = f"turn unavailable ({reason})"
        client_detail = RESULT_FAILURE_CLIENT_DETAIL
    elif missing_turn is not None:
        detail = f"turn {missing_turn} is not stored (evidence chain requires contiguous turns)"
        client_detail = (
            f"{turn_not_stored_client_detail(missing_turn)} Load that turn, then try again."
        )
    else:
        detail = "an intermediate turn in the evidence chain is not stored"
        client_detail = "An earlier turn is not stored. Load all turns, then try again."
    return DependencyChainFillError(
        detail,
        reason=reason,
        missing_turn=missing_turn,
        client_detail=client_detail,
    )


def prepare_dependency_chain_turns(
    ctx: AnalyticQueryContext,
    analytic_id: str,
    scope: ExportScope,
    *,
    force_root: bool = False,
    backfill_earlier_turns: bool,
    before_fetch: Callable[[], None],
) -> DependencyWalkResult:
    """Walk ``scope``'s dependencies, filling missing turns, and return the complete walk.

    Fetches nothing when the first walk completes. When it stops at a turn that
    is not stored, login-backed ``ctx.ensure_turn`` fetches the chain's holes
    from Planets.nu into storage and the walk runs once more. Raises
    ``DependencyChainFillError`` when a turn is still missing, so the returned
    walk is never partial. Pass ``force_root`` so a walk-satisfied root still
    inspects its ``-1`` edges (entry ``step_kind``, or a root its persistence
    policy finds unsatisfied). Call it **outside** the orchestrator lock.

    This is the only place compute decides whether a submit must fetch: nothing
    checks ahead of it. ``before_fetch`` runs once before the first fetch
    (:func:`fill_missing_dependency_chain_turns`); the orchestrator passes
    ``require_turn_fetch_permit``, so a fill that must fetch on a thread that
    may not raises ``ChainFillDeferredError`` having fetched and stored
    nothing.
    """

    def walk_dependencies() -> DependencyWalkResult:
        return walk_dependency_tree(
            ctx,
            analytic_id,
            scope,
            visiting=set(),
            force_root=force_root,
            backfill_earlier_turns=backfill_earlier_turns,
        )

    walk = walk_dependencies()
    if walk.turn_unavailable == "turn_not_stored":
        fill = fill_missing_dependency_chain_turns(
            ctx,
            scope,
            ensure_turn=ctx.ensure_turn,
            before_fetch=before_fetch,
        )
        if fill.still_missing is not None:
            raise _fill_error(fill)
        walk = walk_dependencies()
    if walk.turn_unavailable is not None:
        raise _walk_unavailable_error(walk.turn_unavailable, walk.unavailable_turn)
    return walk


class OpeningTurnFetchLane(Protocol):
    """Where an opening-turn fetch may run: inline on this thread, or posted to the lane.

    The compute orchestrator satisfies it.
    """

    def may_fetch_opening_turn(self) -> bool:
        """Whether this thread may fetch the opening turn inline."""
        ...

    def post_opening_turn_fetch(
        self, fetch: Callable[[], None], *, on_not_run: Callable[[], None]
    ) -> None:
        """Run ``fetch`` on the background lane once no root plan is open on this thread.

        ``on_not_run`` runs instead when the post is dropped or refused.
        """
        ...


def fetch_opening_turn_if_required(
    ctx: AnalyticQueryContext,
    analytic_id: str,
    scope: ExportScope,
    lane: OpeningTurnFetchLane,
) -> bool:
    """Fetch turn 1 of an accelerated game when the root's closure reads it; True when stored here.

    Fires when some analytic in the static catalog closure of ``analytic_id``
    (:func:`export_catalog_closure`) sets ``requires_opening_turn``, the game is
    accelerated, turn 1 is not stored, and no failed fetch of it is remembered
    (``ctx.opening_turn_attempts``). With no ``ctx.ensure_turn`` (no login) or no
    record it does nothing.

    Each fetch takes the record's in-flight mark for the shell first, so a shell
    has one fetch at a time; a submit that finds the mark taken returns False.
    It fetches inline only where ``lane.may_fetch_opening_turn()``; anywhere else it
    posts one lane fetch and returns False. A submit that returns False proceeds
    without turn 1, and the turn write rebuilds the ledgers that would have read
    it. A fetch that does not store turn 1 is remembered as failed, unless the
    hook reports a login that cannot fetch turns (a defer); a failed fetch never
    raises.
    """
    ensure_turn = ctx.ensure_turn
    attempts = ctx.opening_turn_attempts
    if ensure_turn is None or attempts is None:
        return False
    if not _needs_opening_turn(ctx, analytic_id, scope, attempts):
        return False
    if not attempts.begin_fetch(scope.game_id, scope.perspective):
        return False
    fetch = partial(_fetch_opening_turn_then_end_mark, ctx, scope, ensure_turn, attempts)
    if lane.may_fetch_opening_turn():
        return fetch()
    lane.post_opening_turn_fetch(
        fetch, on_not_run=partial(attempts.end_fetch, scope.game_id, scope.perspective)
    )
    return False


def _needs_opening_turn(
    ctx: AnalyticQueryContext,
    analytic_id: str,
    scope: ExportScope,
    attempts: OpeningTurnAttempts,
) -> bool:
    registry = ctx.export_registry
    if not any(
        catalog.requires_opening_turn
        for closure_id in export_catalog_closure(registry, analytic_id)
        if (catalog := registry.get(closure_id)) is not None
    ):
        return False
    settings = settings_for_ensure_scope(ctx, scope)
    if settings is None or first_reliable_accelerated_scoreboard_turn(settings) is None:
        return False
    if ctx.load_turn(OPENING_TURN) is not None:
        return False
    return not attempts.opening_turn_failed(scope.game_id, scope.perspective)


def _fetch_opening_turn(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
    ensure_turn: EnsureTurn,
    attempts: OpeningTurnAttempts,
) -> bool:
    """Fetch turn 1; True when it is stored afterwards, else remember a failure.

    Whether the fetch stored turn 1 is read back from storage, so a fetch that
    raises after its write (a failed turn-stored invalidation) still counts. A
    login that cannot fetch turns is a defer, not a failure: the next submit
    after the user signs in fetches again.
    """
    try:
        outcome = ensure_turn(OPENING_TURN)
    except Exception:
        logger.exception(
            "Opening-turn fetch failed for game %s perspective %s", scope.game_id, scope.perspective
        )
        outcome = TurnFetchOutcome.FAILED
    if ctx.load_turn(OPENING_TURN) is not None:
        return True
    if outcome is not TurnFetchOutcome.MISSING_LOGIN:
        attempts.record_opening_turn_failure(scope.game_id, scope.perspective)
    return False


def _fetch_opening_turn_then_end_mark(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
    ensure_turn: EnsureTurn,
    attempts: OpeningTurnAttempts,
) -> bool:
    """Run one marked opening-turn fetch, inline or on the lane, then clear its in-flight mark."""
    try:
        return _fetch_opening_turn(ctx, scope, ensure_turn, attempts)
    finally:
        attempts.end_fetch(scope.game_id, scope.perspective)
