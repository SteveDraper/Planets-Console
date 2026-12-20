"""In-process analytic export query context."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, TypeVar

from api.analytics.export_dependency_walk import (
    DependencyWalkResult,
    walk_dependency_tree,
)
from api.analytics.export_errors import ExportCycleDetectedError
from api.analytics.export_types import (
    ExportProbeResult,
    ExportQueryResult,
    ExportScope,
    ExportScopeOverrides,
    ExportScopeOverridesMapping,
    PathResult,
    ResolutionKey,
    UnavailableReason,
)
from api.analytics.exports.catalog import AnalyticExportCatalog
from api.analytics.exports.jsonpath import parse_jsonpath, resolve_jsonpath
from api.analytics.options import TurnAnalyticsOptions
from api.models.game import TurnInfo
from api.serialization.backfill_earlier_turns import backfill_earlier_turns_reader
from api.services.opening_turn_attempts import OpeningTurnAttempts
from api.storage.base import StorageBackend

T = TypeVar("T")

INLINE_ENSURE_MAX_MISSING_STEPS = 5


class TurnFetchOutcome(Enum):
    """What one call of the login-backed turn-fetch hook (``ensure_turn``) did."""

    STORED = "stored"
    """The turn is stored: it already was, or the fetch stored it.

    The hook does not read the turn back, so a caller that needs it reads it
    itself; that read can still miss (a game-info write closing accelerated
    start hides a just-stored pre-host turn N).
    """
    MISSING_LOGIN = "missing_login"
    """The login has no usable account API key: none is stored, or Planets.nu rejected it."""
    FAILED = "failed"
    """Planets.nu, the game-info read, or local I/O failed."""


EnsureTurn = Callable[[int], TurnFetchOutcome]
"""Login-backed hook that loads one missing turn from Planets.nu into storage."""


def _missing_backfill_earlier_turns_reader(game_id: int) -> bool:
    """Fail when a query context was built without a Backfill earlier turns reader."""
    raise RuntimeError(
        "AnalyticQueryContext has no Backfill earlier turns reader "
        f"for game {game_id}. Pass read_backfill_earlier_turns or storage "
        "when building the context."
    )


def backfill_earlier_turns_disabled(_game_id: int) -> bool:
    """Reader for a context whose builder has no Backfill earlier turns record."""
    return False


@dataclass(frozen=True)
class PreparedExportRequest:
    """Catalog and scope resolved for one probe or query."""

    catalog: AnalyticExportCatalog
    scope: ExportScope


@dataclass(frozen=True)
class PlannedEnsureWalk:
    """Prepared request plus dependency walk outcome for probe or query."""

    prep: PreparedExportRequest
    walk_result: DependencyWalkResult
    blocked_inline: bool


@dataclass
class AnalyticQueryContext:
    """Cross-analytic export queries during Core turn analytic compute."""

    game_id: int
    perspective: int
    ambient_turn: int
    options: TurnAnalyticsOptions
    load_turn: Callable[[int], TurnInfo | None]
    export_registry: Mapping[str, AnalyticExportCatalog]
    enforce_inline_ensure_threshold: bool = True
    export_services: Mapping[str, object] = field(default_factory=dict)
    ensure_turn: EnsureTurn | None = None
    """Login-backed hook to load a missing TurnInfo into storage (None skips auto-fetch)."""
    opening_turn_attempts: OpeningTurnAttempts | None = None
    """The process record of opening-turn fetches (None, or no ``ensure_turn``, skips them)."""
    read_backfill_earlier_turns: Callable[[int], bool] = _missing_backfill_earlier_turns_reader
    """Per-game Backfill earlier turns choice. Reading raises when no reader was supplied."""
    # Memo, materialized-tree, and ensure keys use ExportScope (and paths for
    # ResolutionKey) only. TurnAnalyticsOptions connection fields are ambient on
    # ctx.options and are not fingerprinted here (#108 skeleton); connections
    # exports (#110) must extend keying before varying connection options within
    # one request can yield correct cache behaviour.
    _memo: dict[ResolutionKey, ExportQueryResult] = field(default_factory=dict, repr=False)
    _materialized_trees: dict[tuple[str, ExportScope], dict[str, Any]] = field(
        default_factory=dict,
        repr=False,
    )
    _resolution_stack: list[ResolutionKey] = field(default_factory=list, repr=False)
    _ensured_scopes: set[tuple[str, ExportScope]] = field(default_factory=set, repr=False)
    _export_snapshot_cache: dict[tuple[str, ExportScope], Any] = field(
        default_factory=dict,
        repr=False,
    )
    _ensure_ephemeral: dict[tuple[str, ExportScope], object] = field(
        default_factory=dict,
        repr=False,
    )

    def backfill_earlier_turns_enabled(self) -> bool:
        """Return this game's Backfill earlier turns choice from the injected reader."""
        return self.read_backfill_earlier_turns(self.game_id)

    def export_snapshot_for(
        self,
        analytic_id: str,
        scope: ExportScope,
        gather: Callable[[], T],
    ) -> T:
        """Memoize a per-scope export snapshot for the lifetime of this query context."""
        cache_key = (analytic_id, scope)
        cached = self._export_snapshot_cache.get(cache_key)
        if cached is not None:
            return cached
        snapshot = gather()
        self._export_snapshot_cache[cache_key] = snapshot
        return snapshot

    def invalidate_export_scope_cache(self, analytic_id: str, scope: ExportScope) -> None:
        """Drop cached export snapshot and materialized tree after ensure mutates state."""
        cache_key = (analytic_id, scope)
        self._export_snapshot_cache.pop(cache_key, None)
        self._materialized_trees.pop(cache_key, None)

    def ensure_ephemeral(
        self,
        analytic_id: str,
        scope: ExportScope,
    ) -> object | None:
        """Ephemeral ensure outcome for one analytic scope; type is analytic-owned."""
        return self._ensure_ephemeral.get((analytic_id, scope))

    def record_ensure_ephemeral(
        self,
        analytic_id: str,
        scope: ExportScope,
        value: object,
    ) -> None:
        """Remember one ensure-time outcome until snapshot cache is invalidated."""
        self._ensure_ephemeral[(analytic_id, scope)] = value

    def clear_ensure_ephemeral(self, analytic_id: str, scope: ExportScope) -> None:
        self._ensure_ephemeral.pop((analytic_id, scope), None)

    def is_scope_ensured(self, analytic_id: str, scope: ExportScope) -> bool:
        return (analytic_id, scope) in self._ensured_scopes

    def mark_scope_ensured(self, analytic_id: str, scope: ExportScope) -> None:
        self._ensured_scopes.add((analytic_id, scope))

    def probe(
        self,
        analytic_id: str,
        scope_overrides: ExportScopeOverrides | ExportScopeOverridesMapping | None = None,
    ) -> ExportProbeResult:
        """Estimate ensure completion cost without running inference or materializing exports.

        DFS-walks declared ``ENSURE_DEPENDENCIES`` and counts scopes that still need
        ensure work. Provider ``is_ensure_satisfied`` hooks must use cheap persistence
        and scheduler checks only -- not CP-SAT, sync inference, or payload
        materialization. Used to choose inline ensure vs background orchestration.
        """
        plan = self._plan_ensure_walk(
            analytic_id,
            scope_overrides,
            pre_walk_unavailable=lambda prep: self._requested_turn_unavailable_reason(prep.scope),
            catch_ensure_cycle=True,
        )
        if not isinstance(plan, PlannedEnsureWalk):
            return self._probe_unavailable(plan)
        walk_result = plan.walk_result
        total_missing = len(walk_result.missing_steps)
        return ExportProbeResult(
            status="ok",
            missing_steps=tuple(walk_result.missing_steps),
            total_missing=total_missing,
            blocked_inline=plan.blocked_inline,
        )

    def query(
        self,
        analytic_id: str,
        paths: list[str] | tuple[str, ...],
        scope_overrides: ExportScopeOverrides | ExportScopeOverridesMapping | None = None,
        *,
        force_inline_ensure: bool = False,
    ) -> ExportQueryResult:
        """Ensure, materialize, and resolve JSONPath selectors for one analytic."""
        normalized_paths = tuple(sorted(paths))
        prep = self._prepare_export_request(analytic_id, scope_overrides)
        if not isinstance(prep, PreparedExportRequest):
            return self._unavailable(prep)

        scope = prep.scope
        catalog = prep.catalog
        resolution_key = ResolutionKey(
            analytic_id=analytic_id,
            scope=scope,
            paths=normalized_paths,
        )
        if resolution_key in self._memo:
            cached = self._memo[resolution_key]
            if not (
                force_inline_ensure
                and cached.status == "unavailable"
                and cached.reason == "ensure_blocked"
            ):
                return cached
        if resolution_key in self._resolution_stack:
            raise ExportCycleDetectedError(
                f"Analytic export cycle detected for {analytic_id!r} "
                f"at turn {scope.turn} with paths {list(normalized_paths)!r}"
            )

        plan = self._plan_ensure_walk(
            analytic_id,
            scope_overrides,
            prep=prep,
            pre_walk_unavailable=lambda prepared: self._scope_unavailable_reason(
                prepared.catalog,
                prepared.scope,
                normalized_paths,
            ),
            catch_ensure_cycle=False,
        )
        if not isinstance(plan, PlannedEnsureWalk):
            result = self._unavailable(plan)
            self._memo[resolution_key] = result
            return result

        if plan.blocked_inline and not force_inline_ensure and self.enforce_inline_ensure_threshold:
            return self._unavailable("ensure_blocked")

        walk_result = plan.walk_result
        self._resolution_stack.append(resolution_key)
        try:
            self._ensure_query_root(analytic_id, scope, walk_result)
            return self._ok_path_result(analytic_id, scope, catalog, paths, resolution_key)
        finally:
            self._resolution_stack.pop()

    def hatch_read(
        self,
        analytic_id: str,
        paths: list[str] | tuple[str, ...],
        scope_overrides: ExportScopeOverrides | ExportScopeOverridesMapping | None = None,
    ) -> ExportQueryResult:
        """Materialize an export query only when the scope is persisted / ensure-final.

        Does not admit analytic export ensure. Missing work is ``needs_ensure``;
        admitted but not-yet-final work is ``in_progress``. Same envelope as
        :meth:`query` when the scope is already final.
        """
        normalized_paths = tuple(sorted(paths))
        prep = self._prepare_export_request(analytic_id, scope_overrides)
        if not isinstance(prep, PreparedExportRequest):
            return self._unavailable(prep)

        scope = prep.scope
        catalog = prep.catalog
        unavailable = self._scope_unavailable_reason(catalog, scope, normalized_paths)
        if unavailable is not None:
            return self._unavailable(unavailable)

        from api.compute.export_ensure import classify_hatch_read_scope

        classification = classify_hatch_read_scope(self, analytic_id, scope, catalog)
        if classification != "final":
            return self._unavailable(classification)

        resolution_key = ResolutionKey(
            analytic_id=analytic_id,
            scope=scope,
            paths=normalized_paths,
        )
        cached = self._memo.get(resolution_key)
        if cached is not None and cached.status == "ok":
            return cached
        return self._ok_path_result(analytic_id, scope, catalog, paths, resolution_key)

    def _plan_ensure_walk(
        self,
        analytic_id: str,
        scope_overrides: ExportScopeOverrides | ExportScopeOverridesMapping | None,
        *,
        prep: PreparedExportRequest | None = None,
        pre_walk_unavailable: Callable[[PreparedExportRequest], UnavailableReason | None],
        catch_ensure_cycle: bool,
    ) -> UnavailableReason | PlannedEnsureWalk:
        resolved_prep = prep
        if resolved_prep is None:
            prepared = self._prepare_export_request(analytic_id, scope_overrides)
            if not isinstance(prepared, PreparedExportRequest):
                return prepared
            resolved_prep = prepared
        unavailable = pre_walk_unavailable(resolved_prep)
        if unavailable is not None:
            return unavailable
        walk_outcome = self._walk_export_dependencies(
            analytic_id,
            resolved_prep.scope,
            catch_ensure_cycle=catch_ensure_cycle,
            backfill_earlier_turns=self.backfill_earlier_turns_enabled(),
        )
        if not isinstance(walk_outcome, DependencyWalkResult):
            return walk_outcome
        total_missing = len(walk_outcome.missing_steps)
        return PlannedEnsureWalk(
            prep=resolved_prep,
            walk_result=walk_outcome,
            blocked_inline=total_missing > INLINE_ENSURE_MAX_MISSING_STEPS,
        )

    def _walk_export_dependencies(
        self,
        analytic_id: str,
        scope: ExportScope,
        *,
        catch_ensure_cycle: bool = False,
        force_root: bool = False,
        backfill_earlier_turns: bool,
    ) -> DependencyWalkResult | UnavailableReason:
        try:
            walk_result = walk_dependency_tree(
                self,
                analytic_id,
                scope,
                visiting=set(),
                force_root=force_root,
                backfill_earlier_turns=backfill_earlier_turns,
            )
        except ExportCycleDetectedError:
            if catch_ensure_cycle:
                return "ensure_cycle"
            raise
        if walk_result.turn_unavailable is not None:
            return walk_result.turn_unavailable
        return walk_result

    def _prepare_export_request(
        self,
        analytic_id: str,
        scope_overrides: ExportScopeOverrides | ExportScopeOverridesMapping | None,
    ) -> PreparedExportRequest | UnavailableReason:
        catalog = self._catalog_or_none(analytic_id)
        if catalog is None:
            return "unknown_analytic"
        if catalog.is_empty:
            return "empty_catalog"
        scope = self.resolve_scope(scope_overrides)
        return PreparedExportRequest(catalog=catalog, scope=scope)

    def _catalog_or_none(self, analytic_id: str) -> AnalyticExportCatalog | None:
        return self.export_registry.get(analytic_id)

    def resolve_scope(
        self,
        scope_overrides: ExportScopeOverrides | ExportScopeOverridesMapping | None = None,
    ) -> ExportScope:
        """Build a fully resolved export scope from optional probe/query overrides."""
        overrides = self._coerce_overrides(scope_overrides)
        return ExportScope(
            game_id=self.game_id,
            perspective=self.perspective,
            turn=overrides.turn if overrides.turn is not None else self.ambient_turn,
            player_id=overrides.player_id,
        )

    @staticmethod
    def _coerce_overrides(
        scope_overrides: ExportScopeOverrides | ExportScopeOverridesMapping | None,
    ) -> ExportScopeOverrides:
        if scope_overrides is None:
            return ExportScopeOverrides()
        if isinstance(scope_overrides, ExportScopeOverrides):
            return scope_overrides
        return ExportScopeOverrides(
            turn=scope_overrides.get("turn"),
            player_id=scope_overrides.get("player_id"),
        )

    def _requested_turn_unavailable_reason(
        self,
        scope: ExportScope,
    ) -> UnavailableReason | None:
        if self.load_turn(scope.turn) is None:
            return "turn_not_stored"
        return None

    def _scope_unavailable_reason(
        self,
        catalog: AnalyticExportCatalog,
        scope: ExportScope,
        paths: tuple[str, ...],
    ) -> UnavailableReason | None:
        unavailable = self._requested_turn_unavailable_reason(scope)
        if unavailable is not None:
            return unavailable
        for path in paths:
            if catalog.requires_player_id_for_path(path) and scope.player_id is None:
                return "invalid_scope"
        return None

    def dependency_walk_unavailable(
        self,
        analytic_id: str,
        scope: ExportScope,
        *,
        force_root: bool = False,
        backfill_earlier_turns: bool,
    ) -> UnavailableReason | None:
        """Return walk-time unavailability without running ensure work.

        Production ensure runs through the compute orchestrator (``ensure_scope`` /
        ``query``). Callers that need a cheap ``turn_not_stored`` / cycle check
        before planning (the orchestrator's chain fill,
        ``prepare_dependency_chain_turns``) use this walk-only probe.
        ``force_root`` must match the subsequent ``plan_compute_dag`` walk so an
        entry step still sees prior-turn holes on an already-ensured root.
        """
        walk_outcome = self._walk_export_dependencies(
            analytic_id,
            scope,
            catch_ensure_cycle=False,
            force_root=force_root,
            backfill_earlier_turns=backfill_earlier_turns,
        )
        if not isinstance(walk_outcome, DependencyWalkResult):
            return walk_outcome
        return None

    def _ensure_query_root(
        self,
        analytic_id: str,
        scope: ExportScope,
        walk_result: DependencyWalkResult,
    ) -> None:
        """Ensure the query root (and its DAG) before materialize.

        Analytics registered on the compute orchestrator use submit+wait.
        Fixture / non-compute catalogs keep the legacy per-scope ``ensure_export``
        walk until they gain compute profiles.
        """
        from api.compute.export_ensure import (
            analytic_has_compute_registration,
            ensure_export_scope_via_orchestrator,
        )

        if analytic_has_compute_registration(analytic_id):
            if ensure_export_scope_via_orchestrator(self, analytic_id, scope):
                self.mark_scope_ensured(analytic_id, scope)
            return
        self._apply_pending_ensure(walk_result.pending_ensure)

    def _apply_pending_ensure(
        self,
        pending_ensure: list[tuple[str, ExportScope, AnalyticExportCatalog]],
    ) -> None:
        """Legacy sync ensure walk for catalogs without compute registration."""
        for analytic_id, scope, catalog in pending_ensure:
            if catalog.ensure_export is None:
                continue
            if catalog.ensure_export(self, scope):
                self.mark_scope_ensured(analytic_id, scope)

    def _ok_path_result(
        self,
        analytic_id: str,
        scope: ExportScope,
        catalog: AnalyticExportCatalog,
        paths: list[str] | tuple[str, ...],
        resolution_key: ResolutionKey,
    ) -> ExportQueryResult:
        tree = self._materialize_tree(analytic_id, scope, catalog)
        path_results = {
            path: self._resolve_path_result(catalog, scope, tree, path) for path in paths
        }
        result = ExportQueryResult(status="ok", paths=path_results)
        self._memo[resolution_key] = result
        return result

    def _materialize_tree(
        self,
        analytic_id: str,
        scope: ExportScope,
        catalog: AnalyticExportCatalog,
    ) -> dict[str, Any]:
        cache_key = (analytic_id, scope)
        if cache_key in self._materialized_trees:
            return self._materialized_trees[cache_key]
        if catalog.materialize_export_tree is None:
            tree: dict[str, Any] = {}
        else:
            tree = catalog.materialize_export_tree(self, scope)
        self._materialized_trees[cache_key] = tree
        return tree

    def _resolve_path_result(
        self,
        catalog: AnalyticExportCatalog,
        scope: ExportScope,
        tree: dict[str, Any],
        path: str,
    ) -> PathResult:
        if catalog.requires_player_id_for_path(path) and scope.player_id is None:
            return PathResult(kind="invalid_path")
        try:
            parse_jsonpath(path)
        except ValueError:
            return PathResult(kind="invalid_path")
        matches = resolve_jsonpath(tree, path)
        if not matches:
            return PathResult(kind="none")
        if len(matches) == 1:
            return PathResult(kind="value", value=matches[0])
        return PathResult(kind="value", value=matches)

    @staticmethod
    def _unavailable(reason: UnavailableReason) -> ExportQueryResult:
        return ExportQueryResult(status="unavailable", reason=reason)

    @staticmethod
    def _probe_unavailable(reason: UnavailableReason) -> ExportProbeResult:
        return ExportProbeResult(status="unavailable", reason=reason)


def export_service_for[T](
    ctx: AnalyticQueryContext,
    analytic_id: str,
    service_type: type[T],
) -> T | None:
    """Return a per-analytic export service bundle when present and typed."""
    service = ctx.export_services.get(analytic_id)
    if isinstance(service, service_type):
        return service
    return None


def make_analytic_query_context(
    turn: TurnInfo,
    options: TurnAnalyticsOptions,
    *,
    game_id: int,
    perspective: int,
    load_turn: Callable[[int], TurnInfo | None] | None = None,
    export_registry: Mapping[str, AnalyticExportCatalog] | None = None,
    enforce_inline_ensure_threshold: bool = True,
    export_services: Mapping[str, object] | None = None,
    ensure_turn: EnsureTurn | None = None,
    opening_turn_attempts: OpeningTurnAttempts | None = None,
    read_backfill_earlier_turns: Callable[[int], bool] | None = None,
    storage: StorageBackend | None = None,
) -> AnalyticQueryContext:
    """Build query context keyed to an explicit storage viewpoint.

    ``game_id`` / ``perspective`` are the storage identity for orchestrator
    scopes and persisted analytic documents. Callers that only have an RST
    pass ``turn.game.id`` and ``turn.player.id``; callers that already have a
    storage viewpoint (REST, stream, seed) must pass that viewpoint.

    ``ensure_turn`` is the login-backed loadturn hook used by
    ``prepare_dependency_chain_turns`` before compute DAG planning, and
    ``opening_turn_attempts`` the record ``fetch_opening_turn_if_required`` reads
    and writes; the opening-turn fetch needs both.

    ``read_backfill_earlier_turns`` is the per-game choice. ``storage`` binds
    that reader to the game store when the caller has no reader yet. An
    explicit reader wins when both are passed. A context built with neither
    raises when the choice is read.
    """
    from api.analytics.exports.registry import EXPORT_REGISTRY

    if load_turn is None:

        def load_turn_for_ambient(stored_turn_number: int) -> TurnInfo | None:
            if stored_turn_number == turn.settings.turn:
                return turn
            return None

        resolved_load_turn = load_turn_for_ambient
    else:
        resolved_load_turn = load_turn

    if read_backfill_earlier_turns is not None:
        resolved_backfill_reader = read_backfill_earlier_turns
    elif storage is not None:
        resolved_backfill_reader = backfill_earlier_turns_reader(storage)
    else:
        resolved_backfill_reader = _missing_backfill_earlier_turns_reader

    return AnalyticQueryContext(
        game_id=game_id,
        perspective=perspective,
        ambient_turn=turn.settings.turn,
        options=options,
        load_turn=resolved_load_turn,
        export_registry=export_registry or EXPORT_REGISTRY,
        enforce_inline_ensure_threshold=enforce_inline_ensure_threshold,
        export_services=export_services or {},
        ensure_turn=ensure_turn,
        opening_turn_attempts=opening_turn_attempts,
        read_backfill_earlier_turns=resolved_backfill_reader,
    )
