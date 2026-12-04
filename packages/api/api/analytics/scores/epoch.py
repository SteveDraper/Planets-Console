"""The scores scope key and the scores epoch every scores reader forms.

A scores scope is one (perspective, turn, player). Its **scores epoch** adds
two terms: the turn-scoped generation of fleet at the scope's prior chain turn
(the fleet term) and the player's hull mask revision. The tier wire build, the
persist guard, the orchestrator, the export gathers and both probes form it
here, from one ``ScoresExportContext``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.scores.export_services import ScoresExportContext, resolve_scores_services
from api.analytics.scores.hull_mask_overrides import HullMaskSnapshot
from api.compute.scope import ComputeScope, ScopeKeySpec, format_compute_scope_key
from api.concepts.accelerated_scoreboard import prior_chain_turn

SCORES_SCOPE_KEY_SPEC = ScopeKeySpec(axes=("perspective", "turn", "player_id"))


def current_scores_epoch(ctx: AnalyticQueryContext, scope: ComputeScope) -> int:
    """The scope's scores epoch now: the fleet term plus the player's hull mask revision.

    A read through ``scores_epoch_held``, released on return. The persist
    guard reads the same held epoch and keeps it, so a persist refused by the
    guard is one the orchestrator also sees as stale.
    """
    with scores_epoch_held(resolve_scores_services(ctx), scope) as epoch:
        return epoch


def scores_epoch_from(
    services: ScoresExportContext, scope: ComputeScope
) -> tuple[int, HullMaskSnapshot]:
    """The scope's scores epoch now, and the mask snapshot whose revision it carries.

    The snapshot is read first and the fleet term after it, so a mask change
    landing after the snapshot moves the epoch past the one returned: work
    labelled with this epoch is discarded, never served as current with the
    old mask. The fleet term's hold is released on return.
    """
    mask_snapshot = services.mask_overrides.snapshot(scope.game_id, scores_player_id(scope))
    with _fleet_term_held(services, scope) as term:
        return scores_epoch(term, mask_snapshot.revision), mask_snapshot


@contextmanager
def scores_epoch_held(services: ScoresExportContext, scope: ComputeScope) -> Iterator[int]:
    """Yield the scope's scores epoch, with its fleet term held current for the block.

    The fleet term is read under ``_fleet_term_held``. The mask revision is
    read without a lock and without loading the override (the same revision
    ``scores_epoch_from``'s snapshot carries); the orchestrator reads under its
    own lock and the guard reads under the player's mask key lock, taken
    before this hold.
    """
    with _fleet_term_held(services, scope) as term:
        mask_revision = services.mask_overrides.revision(scope.game_id, scores_player_id(scope))
        yield scores_epoch(term, mask_revision)


def scores_epoch(fleet_term: int, mask_revision: int) -> int:
    """Combine the scores epoch's two terms.

    Both terms only increase, so their sum moves whenever either moves and
    never returns to an earlier value. Callers compare epochs for equality only.
    """
    return fleet_term + mask_revision


def _fleet_term_held(
    services: ScoresExportContext, scope: ComputeScope
) -> AbstractContextManager[int]:
    """Yield the scores epoch's fleet term, held current for the block.

    The term is the turn-scoped generation of fleet at the scope's prior chain
    turn (``prior_chain_turn``), read through the bundle's ``fleet_term``
    reader (fleet's ``held_turn_generation``, whose caller contract the block
    keeps). ``scores@N`` tracks that one prior turn, so same-player fleet
    activity on other turns does not discard in-flight tier work. It is 0,
    with nothing held, for a scope with no prior turn: turn 1, and the first
    reliable scoreboard turn of an accelerated game.

    The scope turn's settings are read before the hold; a turn that is not
    stored raises ``NotFoundError``.
    """
    player_id = scores_player_id(scope)
    perspective, turn = scope.perspective, scope.turn
    if not isinstance(perspective, int) or not isinstance(turn, int):
        return nullcontext(0)

    settings = services.turn_settings(scope.game_id, perspective, turn)
    prior_turn = prior_chain_turn(settings, turn)
    if prior_turn is None:
        return nullcontext(0)
    return services.fleet_term(scope.game_id, perspective, player_id, prior_turn)


def scores_player_id(scope: ComputeScope) -> int:
    """The concrete player a scores scope is keyed by (``SCORES_SCOPE_KEY_SPEC``)."""
    if not isinstance(scope.player_id, int):
        raise ValueError(
            f"scores scope requires a concrete player: {format_compute_scope_key(scope)}"
        )
    return scope.player_id
