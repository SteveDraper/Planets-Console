"""Per-analytic export catalog bundle."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from api.analytics.export_types import (
    EnsureDependency,
    ExportScope,
    PathPrefixScopeRule,
)

if TYPE_CHECKING:
    from api.analytics.export_context import AnalyticQueryContext

EnsureExportFn = Callable[["AnalyticQueryContext", ExportScope], bool]
MaterializeExportFn = Callable[["AnalyticQueryContext", ExportScope], dict[str, Any]]
ProbePersistedFn = Callable[["AnalyticQueryContext", ExportScope], bool]
ProbeEnsureSatisfiedFn = Callable[["AnalyticQueryContext", ExportScope], bool]
ProbeInProgressFn = Callable[["AnalyticQueryContext", ExportScope], bool]


class EnsureDependenciesForFn(Protocol):
    """Resolve ensure edges for one scope.

    ``backfill_earlier_turns`` is the choice already resolved for this walk or
    submission.
    """

    def __call__(
        self,
        ctx: AnalyticQueryContext,
        scope: ExportScope,
        *,
        backfill_earlier_turns: bool,
    ) -> tuple[EnsureDependency, ...]: ...


@dataclass(frozen=True)
class AnalyticExportCatalog:
    """Self-describing export surface for one turn analytic."""

    analytic_id: str
    value_schema: dict[str, Any] | None = None
    path_prefix_scope_rules: tuple[PathPrefixScopeRule, ...] = ()
    ordering_semantics: dict[str, str] = field(default_factory=dict)
    ensure_dependencies: tuple[EnsureDependency, ...] = ()
    ensure_dependencies_for: EnsureDependenciesForFn | None = None
    ensure_export: EnsureExportFn | None = None
    materialize_export_tree: MaterializeExportFn | None = None
    is_persisted: ProbePersistedFn | None = None
    is_ensure_satisfied: ProbeEnsureSatisfiedFn | None = None
    is_in_progress: ProbeInProgressFn | None = None
    is_empty: bool = False
    # While Backfill earlier turns is on, a satisfied scope of this catalog
    # still walks its dependencies and is queued again only when that walk
    # schedules dependency work. Set when satisfied output can rest on
    # dependencies that backfill would still redo (a stored scoreboard row is
    # not fleet ensure-final). Off: a satisfied scope ends the walk.
    backfill_rewalks_satisfied_scope: bool = False
    # Set when this analytic reads turn 1 of an accelerated game when it is
    # stored, without requiring it. A submit whose root reaches this catalog
    # through static ``ensure_dependencies`` (``export_catalog_closure``) makes
    # one best-effort fetch of turn 1 (``fetch_opening_turn_if_required``).
    requires_opening_turn: bool = False

    def applicable_ensure_dependencies(
        self,
        ctx: AnalyticQueryContext,
        scope: ExportScope,
        *,
        backfill_earlier_turns: bool,
    ) -> tuple[EnsureDependency, ...]:
        """Dependencies the ensure walk and DAG plan enqueue for this scope.

        Static ``ensure_dependencies`` is the default. A catalog may set
        ``ensure_dependencies_for`` when an edge does not apply to every scope
        (fleet skips the prior-turn edge for an eliminated player).
        ``backfill_earlier_turns`` is the choice the walk already resolved.
        """
        if self.ensure_dependencies_for is None:
            return self.ensure_dependencies
        return self.ensure_dependencies_for(
            ctx,
            scope,
            backfill_earlier_turns=backfill_earlier_turns,
        )

    def requires_player_id_for_path(self, path: str) -> bool:
        for rule in self.path_prefix_scope_rules:
            if (
                path == rule.prefix
                or path.startswith(f"{rule.prefix}.")
                or path.startswith(f"{rule.prefix}[")
            ):
                return "player_id" in rule.requires
        return False
