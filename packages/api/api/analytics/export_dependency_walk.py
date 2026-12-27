"""Single-pass dependency tree walk for analytic export ensure."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypeVar

from api.analytics.export_errors import ExportCycleDetectedError
from api.analytics.export_types import (
    EnsureDependency,
    EnsureDependencyQuality,
    EnsureMissingStep,
    ExportScope,
    UnavailableReason,
)
from api.analytics.exports.catalog import AnalyticExportCatalog
from api.analytics.exports.ensure_validation import validate_ensure_dependency_target
from api.concepts.accelerated_scoreboard import accelerated_ensure_floor
from api.models.game import GameSettings

if TYPE_CHECKING:
    from api.analytics.export_context import AnalyticQueryContext

T = TypeVar("T")
K = TypeVar("K")


def settings_for_ensure_scope(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
) -> GameSettings | None:
    """The settings of the scope's turn, else of the ambient turn; None when neither is stored."""
    turn = ctx.load_turn(scope.turn)
    if turn is None:
        turn = ctx.load_turn(ctx.ambient_turn)
    return turn.settings if turn is not None else None


def walkable_export_catalog(
    ctx: AnalyticQueryContext,
    analytic_id: str,
) -> AnalyticExportCatalog | None:
    """The export catalog a dependency walk of ``analytic_id`` follows, if it has one.

    None when the analytic has no catalog or an empty one: the walk plans
    nothing for it.
    """
    catalog = ctx.export_registry.get(analytic_id)
    if catalog is None or catalog.is_empty:
        return None
    return catalog


def export_catalog_closure(
    registry: Mapping[str, AnalyticExportCatalog],
    root_analytic_id: str,
) -> frozenset[str]:
    """Analytic ids reachable from ``root_analytic_id`` through static ``ensure_dependencies``.

    The root is included. Each catalog's ``ensure_dependencies_for`` returns a subset of
    its static ``ensure_dependencies``, so the closure covers every scope's edges and
    reads neither satisfaction nor stored turns; it can over-approximate the edges of
    one scope. An id with no catalog in ``registry`` has no edges.
    """
    reached = {root_analytic_id}
    frontier = [root_analytic_id]
    while frontier:
        catalog = registry.get(frontier.pop())
        if catalog is None:
            continue
        for dependency in catalog.ensure_dependencies:
            if dependency.analytic_id not in reached:
                reached.add(dependency.analytic_id)
                frontier.append(dependency.analytic_id)
    return frozenset(reached)


def ensure_dependency_turn_floor(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
) -> int:
    """Return the ensure floor for dependency edges (1, or accelerated N).

    Floor is a game-domain rule from settings + requesting scope turn -- not
    gated by analytic id.
    """
    settings = settings_for_ensure_scope(ctx, scope)
    if settings is None:
        return 1
    return accelerated_ensure_floor(settings, scope.turn)


type ExportScopeKey = tuple[str, ExportScope]
"""One analytic's export scope: ``(analytic_id, scope)``."""


@dataclass(frozen=True)
class PendingEnsure:
    """One scope a dependency walk queued for ensure work."""

    analytic_id: str
    scope: ExportScope
    catalog: AnalyticExportCatalog
    dependencies: tuple[ExportScopeKey, ...]
    """Every direct dependency scope at or above the ensure floor, satisfied ones included."""

    @property
    def key(self) -> ExportScopeKey:
        return (self.analytic_id, self.scope)


@dataclass
class DependencyWalkResult:
    """What one dependency walk found; partial when ``turn_unavailable`` is set."""

    turn_unavailable: UnavailableReason | None = None
    """Why the walk stopped early, or None when it reached every scope."""
    unavailable_turn: int | None = None
    """When ``turn_unavailable`` is ``turn_not_stored``, the missing turn number if known."""
    missing_steps: list[EnsureMissingStep] = field(default_factory=list)
    pending_ensure: list[PendingEnsure] = field(default_factory=list)
    """The scopes that need ensure work, each once, dependencies before dependents."""


def walk_dependency_tree(
    ctx: AnalyticQueryContext,
    analytic_id: str,
    scope: ExportScope,
    *,
    visiting: set[ExportScopeKey],
    force_root: bool = False,
    backfill_earlier_turns: bool,
) -> DependencyWalkResult:
    """Collect the ensure work for ``scope`` and its dependencies, leaves first.

    A scope is queued when it needs ensure work itself (or ``force_root``) or
    when its own dependency walk scheduled work. A satisfied scope walks its
    dependencies only while Backfill earlier turns is on and its catalog sets
    ``backfill_rewalks_satisfied_scope``. A queued scope carries the direct
    dependency scopes this walk visited for it, so a DAG plan needs no second
    read of the edges.

    Whether a scope needs ensure work depends on that scope alone. Dependency
    scopes below the ensure floor are skipped, so they never elide an
    unsatisfied scope: homeworld (and fleet) at turn 1 still need
    baseline/materialize even when ``turn_delta=-1`` points at turn 0.
    """
    result = DependencyWalkResult()
    seen_pending: set[ExportScopeKey] = set()
    seen_missing: set[tuple[str, int, int | None]] = set()
    visit_key = (analytic_id, scope)
    if visit_key in visiting:
        raise ExportCycleDetectedError(
            f"Analytic export ensure cycle detected for {analytic_id!r} "
            f"at turn {scope.turn} with player_id {scope.player_id!r}"
        )

    visiting.add(visit_key)
    try:
        catalog = walkable_export_catalog(ctx, analytic_id)
        if catalog is None:
            return result
        needs_scope = force_root or not is_export_scope_ensure_satisfied(
            ctx, analytic_id, scope, catalog
        )
        walks_dependencies = needs_scope or (
            backfill_earlier_turns and catalog.backfill_rewalks_satisfied_scope
        )
        if not walks_dependencies:
            return result

        dependency_keys: list[ExportScopeKey] = []
        for dependency in catalog.applicable_ensure_dependencies(
            ctx,
            scope,
            backfill_earlier_turns=backfill_earlier_turns,
        ):
            for dependency_scope in dependency_scopes_for(ctx, scope, dependency):
                turn_floor = ensure_dependency_turn_floor(ctx, scope)
                if dependency_scope.turn < turn_floor:
                    continue

                if ctx.load_turn(dependency_scope.turn) is None:
                    result.turn_unavailable = "turn_not_stored"
                    result.unavailable_turn = dependency_scope.turn
                    return result
                dependency_keys.append((dependency.analytic_id, dependency_scope))

                validate_ensure_dependency_target(
                    catalog.analytic_id,
                    dependency,
                    ctx.export_registry,
                    role="query",
                )

                nested = walk_dependency_tree(
                    ctx,
                    dependency.analytic_id,
                    dependency_scope,
                    visiting=visiting,
                    backfill_earlier_turns=backfill_earlier_turns,
                )
                if nested.turn_unavailable is not None:
                    result.turn_unavailable = nested.turn_unavailable
                    result.unavailable_turn = nested.unavailable_turn
                    return result

                _extend_unique(
                    result.missing_steps,
                    nested.missing_steps,
                    seen_missing,
                    _missing_step_key,
                )
                _extend_unique(
                    result.pending_ensure,
                    nested.pending_ensure,
                    seen_pending,
                    lambda pending: pending.key,
                )

        schedules_scope = needs_scope or bool(result.pending_ensure)
        if schedules_scope:
            result.missing_steps.append(
                EnsureMissingStep(
                    analytic_id=analytic_id,
                    turn=scope.turn,
                    player_id=scope.player_id,
                    status="not_persisted",
                ),
            )
            result.pending_ensure.append(
                PendingEnsure(analytic_id, scope, catalog, tuple(dependency_keys))
            )
        return result
    finally:
        visiting.discard(visit_key)


def _extend_unique(
    target: list[T],
    source: list[T],
    seen: set[K],
    key_fn: Callable[[T], K],
) -> None:
    for item in source:
        key = key_fn(item)
        if key in seen:
            continue
        seen.add(key)
        target.append(item)


def _missing_step_key(step: EnsureMissingStep) -> tuple[str, int, int | None]:
    return (step.analytic_id, step.turn, step.player_id)


def dependency_scope_for(
    scope: ExportScope,
    dependency: EnsureDependency,
) -> ExportScope:
    """Map one ensure edge to one child scope (``same`` / ``None`` only).

    For ``player_id="all"`` use :func:`dependency_scopes_for` instead.
    """
    if dependency.player_id == "all":
        raise ValueError(
            "EnsureDependency.player_id='all' expands to multiple scopes; use dependency_scopes_for"
        )
    player_id = scope.player_id
    if dependency.player_id != "same":
        player_id = None
    return ExportScope(
        game_id=scope.game_id,
        perspective=scope.perspective,
        turn=scope.turn + dependency.turn_delta,
        player_id=player_id,
    )


def dependency_scopes_for(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
    dependency: EnsureDependency,
) -> tuple[ExportScope, ...]:
    """Expand one ensure edge to one or more child scopes.

    ``player_id="all"`` fans out to every roster player at the dependency turn.
    When that turn is not stored, returns a single unscoped placeholder so the
    walk can report ``turn_not_stored`` (same as a missing same-player dep turn).
    """
    if dependency.player_id != "all":
        return (dependency_scope_for(scope, dependency),)

    dep_turn = scope.turn + dependency.turn_delta
    turn = ctx.load_turn(dep_turn)
    if turn is None:
        return (
            ExportScope(
                game_id=scope.game_id,
                perspective=scope.perspective,
                turn=dep_turn,
                player_id=None,
            ),
        )
    from api.analytics.turn_roster import iter_turn_players

    return tuple(
        ExportScope(
            game_id=scope.game_id,
            perspective=scope.perspective,
            turn=dep_turn,
            player_id=player.id,
        )
        for player in iter_turn_players(turn)
    )


def is_ensure_dependency_satisfied(
    ctx: AnalyticQueryContext,
    dependency: EnsureDependency,
    scope: ExportScope,
) -> bool:
    """Cheap probe: whether one declared ensure edge is already satisfied."""
    catalog = walkable_export_catalog(ctx, dependency.analytic_id)
    if catalog is None:
        return True
    return all(
        is_export_scope_ensure_satisfied(
            ctx,
            dependency.analytic_id,
            dependency_scope,
            catalog,
            quality=dependency.quality,
        )
        for dependency_scope in dependency_scopes_for(ctx, scope, dependency)
    )


def is_export_scope_ensure_satisfied(
    ctx: AnalyticQueryContext,
    analytic_id: str,
    scope: ExportScope,
    catalog: AnalyticExportCatalog,
    *,
    quality: EnsureDependencyQuality = "final",
) -> bool:
    """Cheap probe/ensure gate: must not run inference or materialize export payloads."""
    if ctx.is_scope_ensured(analytic_id, scope):
        return True
    if quality == "observation" and analytic_id == "fleet":
        # fleet.exports imports export_context, which imports this walker.
        from api.analytics.fleet.exports import is_fleet_export_observation_satisfied

        return is_fleet_export_observation_satisfied(ctx, scope)
    if catalog.is_ensure_satisfied is not None:
        return catalog.is_ensure_satisfied(ctx, scope)
    if catalog.is_persisted is None:
        return False
    return catalog.is_persisted(ctx, scope)
