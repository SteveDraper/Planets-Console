#!/usr/bin/env python3
"""Clear persisted analytic state for a game, with optional perspective/player wildcards.

Removes turn-scoped and perspective-scoped analytic documents under file storage, and
game-global per-player hull catalog masks. Use ``*`` for ``--perspective`` or
``--player`` to match all values for that axis independently.

Optionally restrict to one or more analytic ids via ``--analytics`` (default: all).

Clearing scores rows without fleet also deletes the fleet ledgers those rows made
stale: in an accelerated-start game, clearing a player's first reliable row N
deletes that player's ledgers at the backfill turns 2..N-1.

Examples::

    uv run python scripts/clear_analytic_persistence.py \\
        --game-id 628580 --perspective 11 --player '*'
    uv run python scripts/clear_analytic_persistence.py \\
        --game-id 628580 --perspective '*' --player 8
    uv run python scripts/clear_analytic_persistence.py \\
        --game-id 628580 --perspective '*' --player '*'
    uv run python scripts/clear_analytic_persistence.py \\
        --game-id 628580 --perspective '*' --player '*' \\
        --analytics homeworld-locator
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

_API_ROOT = Path(__file__).resolve().parents[1] / "packages" / "api"
_api_root_str = str(_API_ROOT)
if _api_root_str in sys.path:
    sys.path.remove(_api_root_str)
sys.path.insert(0, _api_root_str)

import typer  # noqa: E402
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID  # noqa: E402
from api.analytics.fleet.constants import FLEET_EVIDENCE_MARK_SEGMENT  # noqa: E402
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService  # noqa: E402
from api.analytics.persistence_paths import (  # noqa: E402
    game_storage_prefix,
    perspective_turns_prefix,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID  # noqa: E402
from api.config import get_config  # noqa: E402
from api.errors import NotFoundError  # noqa: E402
from api.services.evidence_bump import ledger_deletes_for  # noqa: E402
from api.services.inference_row_persistence_service import (  # noqa: E402
    InferenceRowPersistenceService,
)
from api.services.player_scores_row_sweep import (  # noqa: E402
    RowsSuperseded,
    RowsSupersededPartially,
    ScoresRowLocation,
)
from api.services.stored_turn_info_reader import (  # noqa: E402
    StoredTurnInfoReader,
    TurnSettingsReader,
)
from api.storage.base import StorageBackend  # noqa: E402
from api.storage.operations import (  # noqa: E402
    delete_if_present,
    list_int_segments,
    list_segments,
)
from api.storage_factory import (  # noqa: E402
    document_cache_caps_from_config,
    open_file_storage,
)

WILDCARD = "*"
_HULL_MASKS_KEY = "inference_hull_catalog_masks"

app = typer.Typer(
    add_completion=False,
    help=(
        "Clear persisted analytic state for a game. "
        "Perspective and player may each be a number or '*'. "
        "Optionally restrict to analytic id(s) via --analytics."
    ),
)


@dataclass(frozen=True)
class ClearAnalyticPersistenceResult:
    """Paths / entries removed (or that would be removed under dry-run)."""

    deleted_documents: list[str] = field(default_factory=list)
    deleted_player_entries: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.deleted_documents) + len(self.deleted_player_entries)


@dataclass
class _ClearedScoresRows:
    """The scores rows a clear has removed so far, a delete that failed partway included."""

    report: RowsSuperseded

    def add(self, report: RowsSuperseded) -> None:
        self.report = self.report.union(report)

    def delete(self, mutate: Callable[[], RowsSuperseded]) -> RowsSuperseded:
        """Run one row-service delete; record what it removed, even when it fails partway."""
        try:
            removed = mutate()
        except RowsSupersededPartially as partial_failure:
            self.add(partial_failure.report)
            raise
        self.add(removed)
        return removed


def parse_selector(raw: str, *, label: str) -> int | None:
    """Return an int selector, or ``None`` for wildcard ``*``."""
    value = raw.strip()
    if value == WILDCARD:
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be an integer or '*', got {raw!r}") from exc
    if parsed < 0:
        raise ValueError(f"{label} must be >= 0, got {parsed}")
    return parsed


def parse_analytics_ids(raw: Sequence[str] | None) -> frozenset[str] | None:
    """Return analytic ids to clear, or ``None`` for all analytics.

    Accepts repeated CLI values and/or comma-separated lists. Empty input means all.
    """
    if raw is None:
        return None
    ids: set[str] = set()
    for item in raw:
        for part in item.split(","):
            analytic_id = part.strip()
            if analytic_id:
                ids.add(analytic_id)
    if not ids:
        return None
    return frozenset(ids)


def _includes_analytic(analytic_ids: frozenset[str] | None, analytic_id: str) -> bool:
    return analytic_ids is None or analytic_id in analytic_ids


def _resolve_perspectives(
    storage: StorageBackend,
    game_id: int,
    perspective: int | None,
) -> list[int]:
    if perspective is not None:
        return [perspective]
    return list_int_segments(storage, game_storage_prefix(game_id))


def _is_present(storage: StorageBackend, key: str) -> bool:
    try:
        storage.get(key)
    except NotFoundError:
        return False
    return True


def _delete_key(
    storage: StorageBackend,
    key: str,
    *,
    dry_run: bool,
    deleted: list[str],
) -> None:
    """Delete ``key`` (only check it exists on a dry run); record it in ``deleted`` when present."""
    is_deleted = _is_present(storage, key) if dry_run else delete_if_present(storage, key)
    if is_deleted:
        deleted.append(key)


def _clear_fleet_turn(
    storage: StorageBackend,
    *,
    game_id: int,
    perspective: int,
    turn_number: int,
    dry_run: bool,
    result: ClearAnalyticPersistenceResult,
) -> None:
    """Delete per-player fleet ledger files at one turn."""
    fleet = FleetSnapshotPersistenceService(storage)
    prefix = fleet.ledger_prefix(game_id, perspective, turn_number)
    for player_id in list_int_segments(storage, prefix):
        _delete_key(
            storage,
            fleet.ledger_key(game_id, perspective, turn_number, player_id),
            dry_run=dry_run,
            deleted=result.deleted_documents,
        )


def _clear_fleet_evidence_marks(
    storage: StorageBackend,
    *,
    game_id: int,
    perspective: int,
    dry_run: bool,
    result: ClearAnalyticPersistenceResult,
) -> None:
    prefix = f"games/{game_id}/{perspective}/analytics/{FLEET_EVIDENCE_MARK_SEGMENT}"
    for player_id in list_int_segments(storage, prefix):
        _delete_key(
            storage,
            f"{prefix}/{player_id}",
            dry_run=dry_run,
            deleted=result.deleted_documents,
        )


def _clear_turn_analytics_for_all_players(
    storage: StorageBackend,
    scores: InferenceRowPersistenceService,
    cleared_rows: _ClearedScoresRows,
    *,
    game_id: int,
    perspective: int,
    analytic_ids: frozenset[str] | None,
    dry_run: bool,
    result: ClearAnalyticPersistenceResult,
) -> None:
    """Clear the perspective's turn-scoped analytics; record its scores rows in ``cleared_rows``."""
    turns_prefix = perspective_turns_prefix(game_id, perspective)
    for turn_number in list_int_segments(storage, turns_prefix):
        analytics_prefix = f"{turns_prefix}/{turn_number}/analytics"
        for analytic_id in sorted(list_segments(storage, analytics_prefix)):
            if not _includes_analytic(analytic_ids, analytic_id):
                continue
            if analytic_id == FLEET_ANALYTIC_ID:
                _clear_fleet_turn(
                    storage,
                    game_id=game_id,
                    perspective=perspective,
                    turn_number=turn_number,
                    dry_run=dry_run,
                    result=result,
                )
                continue
            if analytic_id == SCORES_ANALYTIC_ID:
                _clear_scores_turn(
                    storage,
                    scores,
                    cleared_rows,
                    game_id=game_id,
                    perspective=perspective,
                    turn_number=turn_number,
                    dry_run=dry_run,
                    result=result,
                )
                continue
            _delete_key(
                storage,
                f"{analytics_prefix}/{analytic_id}",
                dry_run=dry_run,
                deleted=result.deleted_documents,
            )


def _scores_row_keys(
    scores: InferenceRowPersistenceService, superseded: RowsSuperseded
) -> list[str]:
    """Store keys of the rows ``superseded`` names, ordered by perspective, turn, player."""
    return [
        scores.row_store_key(
            superseded.game_id, location.perspective, location.host_turn, location.player_id
        )
        for location in sorted(
            superseded.locations(),
            key=lambda row: (row.perspective, row.host_turn, row.player_id),
        )
    ]


def _clear_scores_turn(
    storage: StorageBackend,
    scores: InferenceRowPersistenceService,
    cleared_rows: _ClearedScoresRows,
    *,
    game_id: int,
    perspective: int,
    turn_number: int,
    dry_run: bool,
    result: ClearAnalyticPersistenceResult,
) -> None:
    """Delete player row files and the shared scores breakpoint at one turn; record the rows.

    A dry run records the rows the turn's listing names.
    """
    document_key = scores.host_turn_document_key(game_id, perspective, turn_number)
    is_document_present = _is_present(storage, document_key)
    if dry_run:
        superseded = RowsSuperseded.from_listing(
            game_id,
            (
                ScoresRowLocation(perspective, turn_number, player_id)
                for player_id in scores.host_turn_player_ids(game_id, perspective, turn_number)
            ),
        )
        cleared_rows.add(superseded)
    else:
        superseded = cleared_rows.delete(
            partial(scores.delete_host_turn_document, game_id, perspective, turn_number)
        )
    result.deleted_documents.extend(_scores_row_keys(scores, superseded))
    if is_document_present:
        result.deleted_documents.append(document_key)


def _clear_scores_player_rows(
    storage: StorageBackend,
    scores: InferenceRowPersistenceService,
    cleared_rows: _ClearedScoresRows,
    *,
    game_id: int,
    perspective: int,
    player_id: int,
    dry_run: bool,
    result: ClearAnalyticPersistenceResult,
) -> None:
    """Delete the player's rows on ``perspective``; record them.

    A dry run records the rows the player's listing names.
    """
    row_keys = scores.player_row_keys(game_id, perspective, player_id)
    result.deleted_player_entries.extend(row_keys.values())
    if dry_run:
        cleared_rows.add(
            RowsSuperseded.from_listing(
                game_id,
                (
                    ScoresRowLocation(perspective, turn_number, player_id)
                    for turn_number in row_keys
                ),
            )
        )
        return
    for turn_number in row_keys:
        cleared_rows.delete(
            partial(scores.delete_row, game_id, perspective, turn_number, player_id)
        )
        if not scores.row_keys_for_host_turn(game_id, perspective, turn_number):
            _delete_key(
                storage,
                scores.host_turn_document_key(game_id, perspective, turn_number),
                dry_run=False,
                deleted=result.deleted_documents,
            )


def _clear_stale_fleet_ledgers(
    storage: StorageBackend,
    fleet: FleetSnapshotPersistenceService,
    superseded: RowsSuperseded,
    *,
    settings_for: TurnSettingsReader,
    dry_run: bool,
    result: ClearAnalyticPersistenceResult,
) -> None:
    """Delete the fleet ledgers ``superseded``'s rows made stale (:func:`ledger_deletes_for`).

    The delete moves no epoch: this process holds no in-memory fleet state.
    A dry run reports the stale ledgers that are present.
    """
    game_id = superseded.game_id
    for stale in ledger_deletes_for(superseded, settings_for):
        if dry_run:
            turns = frozenset(
                turn_number
                for turn_number in stale.turns
                if _is_present(
                    storage,
                    fleet.ledger_key(game_id, stale.perspective, turn_number, stale.player_id),
                )
            )
        else:
            turns = fleet.unlink_player_ledgers(
                game_id, stale.perspective, stale.player_id, stale.turns
            )
        result.deleted_player_entries.extend(
            fleet.ledger_key(game_id, stale.perspective, turn_number, stale.player_id)
            for turn_number in sorted(turns)
        )


def _turns_with_analytic(
    storage: StorageBackend,
    *,
    game_id: int,
    perspective: int,
    analytic_id: str,
) -> list[int]:
    turns_prefix = perspective_turns_prefix(game_id, perspective)
    turns: list[int] = []
    for turn_number in list_int_segments(storage, turns_prefix):
        analytics_prefix = f"{turns_prefix}/{turn_number}/analytics"
        if analytic_id in list_segments(storage, analytics_prefix):
            turns.append(turn_number)
    return turns


def _clear_fleet_player_ledgers(
    storage: StorageBackend,
    fleet: FleetSnapshotPersistenceService,
    *,
    game_id: int,
    perspective: int,
    player_id: int,
    dry_run: bool,
    result: ClearAnalyticPersistenceResult,
) -> None:
    for turn_number in _turns_with_analytic(
        storage,
        game_id=game_id,
        perspective=perspective,
        analytic_id=FLEET_ANALYTIC_ID,
    ):
        entry_key = fleet.ledger_key(game_id, perspective, turn_number, player_id)
        if fleet.get_ledger(game_id, perspective, turn_number, player_id) is None:
            continue
        if dry_run:
            result.deleted_player_entries.append(entry_key)
            continue
        fleet.delete_ledger(game_id, perspective, turn_number, player_id)
        result.deleted_player_entries.append(entry_key)
    if not dry_run:
        fleet.delete_evidence_mark(game_id, perspective, player_id)


def _clear_perspective_analytics(
    storage: StorageBackend,
    *,
    game_id: int,
    perspective: int,
    analytic_ids: frozenset[str] | None,
    dry_run: bool,
    result: ClearAnalyticPersistenceResult,
) -> None:
    prefix = f"games/{game_id}/{perspective}/analytics"
    for analytic_id in sorted(list_segments(storage, prefix)):
        if not _includes_analytic(analytic_ids, analytic_id):
            continue
        _delete_key(
            storage,
            f"{prefix}/{analytic_id}",
            dry_run=dry_run,
            deleted=result.deleted_documents,
        )


def _clear_hull_catalog_masks(
    storage: StorageBackend,
    *,
    game_id: int,
    player_id: int | None,
    dry_run: bool,
    result: ClearAnalyticPersistenceResult,
) -> None:
    scores_document = f"games/{game_id}/analytics/{SCORES_ANALYTIC_ID}"
    masks_prefix = f"{scores_document}/{_HULL_MASKS_KEY}"
    if player_id is not None:
        _delete_key(
            storage,
            f"{masks_prefix}/{player_id}",
            dry_run=dry_run,
            deleted=result.deleted_player_entries,
        )
        return
    player_keys = list_int_segments(storage, masks_prefix)
    if not player_keys:
        _delete_key(
            storage,
            scores_document,
            dry_run=dry_run,
            deleted=result.deleted_documents,
        )
        return
    for mask_player_id in player_keys:
        _delete_key(
            storage,
            f"{masks_prefix}/{mask_player_id}",
            dry_run=dry_run,
            deleted=result.deleted_player_entries,
        )
    if dry_run:
        return
    if not list_segments(storage, masks_prefix):
        _delete_key(storage, scores_document, dry_run=False, deleted=result.deleted_documents)


def _clear_game_global_non_player_analytics(
    storage: StorageBackend,
    *,
    game_id: int,
    analytic_ids: frozenset[str] | None,
    dry_run: bool,
    result: ClearAnalyticPersistenceResult,
) -> None:
    prefix = f"games/{game_id}/analytics"
    for analytic_id in sorted(list_segments(storage, prefix)):
        if analytic_id == SCORES_ANALYTIC_ID:
            # Hull masks are handled separately as player-keyed entries.
            continue
        if not _includes_analytic(analytic_ids, analytic_id):
            continue
        _delete_key(
            storage,
            f"{prefix}/{analytic_id}",
            dry_run=dry_run,
            deleted=result.deleted_documents,
        )


def clear_analytic_persistence(
    storage: StorageBackend,
    *,
    game_id: int,
    perspective: int | None,
    player_id: int | None,
    analytic_ids: frozenset[str] | None = None,
    dry_run: bool = False,
) -> ClearAnalyticPersistenceResult:
    """Clear analytic persistence matching ``perspective`` / ``player_id`` selectors.

    ``None`` for perspective/player means wildcard (all) for that axis.
    ``analytic_ids`` ``None`` means all analytics; otherwise only listed ids.

    * Turn-scoped and perspective-scoped documents are filtered by ``perspective``.
    * Per-player fleet ledgers, scores inference rows, and hull catalog masks are
      filtered by ``player_id``. When ``player_id`` is wildcard, whole turn/perspective
      analytic documents are removed for matching perspectives.
    * Game-global non-player analytic documents are cleared only when both selectors
      are wildcards.
    * Clearing scores without fleet also deletes the fleet ledgers the cleared rows
      made stale. Clearing fleet as well already removes them. A clear that fails
      still deletes the ledgers stale from the rows it removed, then raises.
    """
    result = ClearAnalyticPersistenceResult()
    fleet = FleetSnapshotPersistenceService(storage)
    scores = InferenceRowPersistenceService(storage)
    perspectives = _resolve_perspectives(storage, game_id, perspective)
    clear_fleet = _includes_analytic(analytic_ids, FLEET_ANALYTIC_ID)
    clear_scores = _includes_analytic(analytic_ids, SCORES_ANALYTIC_ID)
    cleared_rows = _ClearedScoresRows(RowsSuperseded.empty(game_id))

    try:
        for perspective_id in perspectives:
            if player_id is None:
                _clear_turn_analytics_for_all_players(
                    storage,
                    scores,
                    cleared_rows,
                    game_id=game_id,
                    perspective=perspective_id,
                    analytic_ids=analytic_ids,
                    dry_run=dry_run,
                    result=result,
                )
                if clear_fleet:
                    _clear_fleet_evidence_marks(
                        storage,
                        game_id=game_id,
                        perspective=perspective_id,
                        dry_run=dry_run,
                        result=result,
                    )
                _clear_perspective_analytics(
                    storage,
                    game_id=game_id,
                    perspective=perspective_id,
                    analytic_ids=analytic_ids,
                    dry_run=dry_run,
                    result=result,
                )
                continue
            if clear_fleet:
                _clear_fleet_player_ledgers(
                    storage,
                    fleet,
                    game_id=game_id,
                    perspective=perspective_id,
                    player_id=player_id,
                    dry_run=dry_run,
                    result=result,
                )
            if clear_scores:
                _clear_scores_player_rows(
                    storage,
                    scores,
                    cleared_rows,
                    game_id=game_id,
                    perspective=perspective_id,
                    player_id=player_id,
                    dry_run=dry_run,
                    result=result,
                )
    finally:
        if not clear_fleet:
            _clear_stale_fleet_ledgers(
                storage,
                fleet,
                cleared_rows.report,
                settings_for=StoredTurnInfoReader(storage).settings,
                dry_run=dry_run,
                result=result,
            )

    if clear_scores:
        _clear_hull_catalog_masks(
            storage,
            game_id=game_id,
            player_id=player_id,
            dry_run=dry_run,
            result=result,
        )

    if perspective is None and player_id is None:
        _clear_game_global_non_player_analytics(
            storage,
            game_id=game_id,
            analytic_ids=analytic_ids,
            dry_run=dry_run,
            result=result,
        )

    return result


def _default_storage_root() -> Path:
    return Path(".data")


def _format_analytics_label(analytic_ids: frozenset[str] | None) -> str:
    if analytic_ids is None:
        return "all"
    return ",".join(sorted(analytic_ids))


@app.command()
def main(
    game_id: int = typer.Option(..., "--game-id", help="Game id whose analytic state to clear."),
    perspective: str = typer.Option(
        ...,
        "--perspective",
        help="Perspective slot to clear, or '*' for all perspectives.",
    ),
    player: str = typer.Option(
        ...,
        "--player",
        help="Player id to clear, or '*' for all players.",
    ),
    analytics: list[str] | None = typer.Option(
        None,
        "--analytics",
        "-a",
        help=(
            "Analytic id(s) to clear (repeatable or comma-separated). Default: all analytics. "
            "Clearing scores without fleet also deletes the fleet ledgers the cleared rows "
            "made stale (an accelerated game's backfill-turn ledgers when row N is cleared)."
        ),
    ),
    storage_root: Path = typer.Option(
        _default_storage_root(),
        "--storage-root",
        help="File backend root (default: ./.data).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Report matching persistence, stale fleet ledgers included, without deleting.",
    ),
) -> None:
    try:
        perspective_selector = parse_selector(perspective, label="perspective")
        player_selector = parse_selector(player, label="player")
        analytic_ids = parse_analytics_ids(analytics)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc

    if not storage_root.is_dir():
        typer.echo(f"storage root not found: {storage_root}", err=True)
        raise typer.Exit(code=2)

    game_prefix = storage_root / "games" / str(game_id)
    if not game_prefix.is_dir():
        typer.echo(f"game storage not found: {game_prefix}", err=True)
        raise typer.Exit(code=2)

    storage = open_file_storage(
        storage_root.resolve(),
        cache_caps=document_cache_caps_from_config(get_config()),
    )
    result = clear_analytic_persistence(
        storage,
        game_id=game_id,
        perspective=perspective_selector,
        player_id=player_selector,
        analytic_ids=analytic_ids,
        dry_run=dry_run,
    )

    action = "Would clear" if dry_run else "Cleared"
    typer.echo(
        f"{action} {result.total} analytic persistence item(s) "
        f"for game {game_id} "
        f"(perspective={perspective}, player={player}, "
        f"analytics={_format_analytics_label(analytic_ids)})"
    )
    for key in result.deleted_documents:
        typer.echo(f"  document {key}")
    for key in result.deleted_player_entries:
        typer.echo(f"  entry {key}")
    if result.total == 0:
        typer.echo("  (nothing matched)")


if __name__ == "__main__":
    app()
