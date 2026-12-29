"""Per-(game, player) hull catalog mask overrides and their revisions.

``HullMaskOverrides`` is the only owner of the stored mask override file
(``games/{game}/analytics/scores/inference_hull_catalog_masks/{player}``). A
mask override applies to one player across every turn and perspective of a
game, so the store is keyed by (game, player).

Each key carries a **hull mask revision** that every save or reset increments.
The scores epoch adds it, so a mask change moves the epoch of the player's
scores scopes at every turn and perspective.

Lifetime: one instance per service stack, built by ``build_service_stack`` and
handed to ``TurnAnalyticService``, which shares it between its hull catalog
service and every scores export bundle it builds. Core requests, the BFF, MCP
and the orchestrator all read the process stack, so they see one set of
revisions. The instance is dropped with its stack by ``clear_backend_cache``.
Revisions are in memory only: they guard in-memory ladders, which a restart
drops too.

Each key's revision and override are published together as one frozen
:class:`HullMaskSnapshot`, replaced by a single dict assignment.

A change deletes the player's stored scores rows through the
:class:`PlayerScoresRowSweep` it is built with (production passes the stack's
``InferenceRowPersistenceService``), inside the key hold and before the
mask-file write, so no row built under the old mask survives the change.

Locks: each key has its own lock, held by :meth:`HullMaskOverrides.change`
across the row sweep, the storage write and the publish, and by
:meth:`HullMaskOverrides.hold` for callers that must not interleave with a
change. No reader waits on a key lock: :meth:`HullMaskOverrides.snapshot`
reads the published snapshot, and a key's first read loads from storage and
publishes with ``setdefault``, returning whatever is published, so a late
first load never replaces a change and the revision never moves backwards.
:meth:`HullMaskOverrides.revision` never loads, so the orchestrator, which
reads epochs under its own lock, does no storage reads there.

A key lock also serialises the player's guarded scores row saves
(``scores.epoch.player_row_saves_held``). A tier step's save
(``TierRowPersistGuard``) takes, in order: the key lock; the tier row-run
registry's lock, released once it has answered whether the save's ladder claim
is current; and fleet persistence's generation lock
(``ScoresEpochPersistGuard``). It holds the first and the last across the row
write. A tier step's wire build takes the key lock alone, after its ladder
claim, to read the stored row once no older save can still land. Nothing takes
a key lock while holding the orchestrator's lock, the registry's lock or
fleet's generation lock.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from api.analytics.military_score_inference.hull_catalog_mask import (
    ResolvedHullCatalogMask,
    resolve_hull_catalog_mask,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.errors import NotFoundError, ValidationError
from api.models.game import TurnInfo
from api.serialization.inference_hull_catalog import (
    InferenceHullCatalogMaskOverride,
    inference_hull_catalog_mask_override_from_json,
    inference_hull_catalog_mask_override_to_json,
)
from api.services.player_scores_row_sweep import PlayerScoresRowSweep, RowsSuperseded
from api.storage.base import StorageBackend
from api.storage.operations import delete_if_present

_INFERENCE_HULL_CATALOG_MASKS_KEY = "inference_hull_catalog_masks"

_MaskKey = tuple[int, int]


@dataclass(frozen=True, slots=True)
class HullMaskSnapshot:
    """One key's revision and user override, read together."""

    revision: int
    user_override: frozenset[int] | None


class HullMaskOverrides:
    """Stored hull catalog mask overrides with a revision per (game, player)."""

    def __init__(self, storage: StorageBackend, *, stored_rows: PlayerScoresRowSweep) -> None:
        self._storage = storage
        self._stored_rows = stored_rows
        self._locks_guard = threading.Lock()
        self._locks: dict[_MaskKey, threading.RLock] = {}
        # Absent means the key has not been read or changed in this process.
        self._snapshots: dict[_MaskKey, HullMaskSnapshot] = {}

    def mask_store_key(self, game_id: int, player_id: int) -> str:
        return (
            f"games/{game_id}/analytics/{SCORES_ANALYTIC_ID}/"
            f"{_INFERENCE_HULL_CATALOG_MASKS_KEY}/{player_id}"
        )

    def revision(self, game_id: int, player_id: int) -> int:
        """The published revision, 0 when the key never changed in this process. Never loads."""
        published = self._snapshots.get((game_id, player_id))
        return 0 if published is None else published.revision

    def snapshot(self, game_id: int, player_id: int) -> HullMaskSnapshot:
        """The key's published snapshot, loaded and published on first read. Takes no lock."""
        key = (game_id, player_id)
        published = self._snapshots.get(key)
        if published is not None:
            return published
        loaded = HullMaskSnapshot(revision=0, user_override=self._load_override(game_id, player_id))
        return self._snapshots.setdefault(key, loaded)

    def effective_mask(
        self, turn: TurnInfo, game_id: int, player_id: int
    ) -> ResolvedHullCatalogMask:
        """The player's hull catalog mask on ``turn`` under their current stored override."""
        user_override = self.snapshot(game_id, player_id).user_override
        return resolve_hull_catalog_mask(turn, player_id, user_enabled_hull_ids=user_override)

    def change(
        self, game_id: int, player_id: int, override: frozenset[int] | None
    ) -> RowsSuperseded:
        """Store ``override`` (None deletes it) and publish it at the next revision, in one hold.

        The player's stored scores rows were built under the old mask, so the
        hold first deletes them at every turn and perspective, then writes the
        mask file, then publishes. A failed write leaves the rows deleted and
        the old snapshot published. Returns what the sweep deleted.
        """
        key = (game_id, player_id)
        with self._lock_for(key):
            deleted = self._stored_rows.delete_player_rows(game_id, player_id)
            store_key = self.mask_store_key(game_id, player_id)
            if override is None:
                delete_if_present(self._storage, store_key)
            else:
                self._storage.put(
                    store_key,
                    inference_hull_catalog_mask_override_to_json(
                        InferenceHullCatalogMaskOverride(enabled_hull_ids=sorted(override))
                    ),
                )
            self._snapshots[key] = HullMaskSnapshot(
                revision=self.revision(game_id, player_id) + 1, user_override=override
            )
        return deleted

    @contextmanager
    def hold(self, game_id: int, player_id: int) -> Iterator[None]:
        """Hold the key's lock, so no change to that key lands inside the block."""
        with self._lock_for((game_id, player_id)):
            yield

    def _lock_for(self, key: _MaskKey) -> threading.RLock:
        with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._locks[key] = lock
            return lock

    def _load_override(self, game_id: int, player_id: int) -> frozenset[int] | None:
        try:
            data = self._storage.get(self.mask_store_key(game_id, player_id))
        except NotFoundError:
            return None
        if data is None:
            return None
        if not isinstance(data, dict):
            raise ValidationError("stored hull catalog mask override must be a JSON object")
        override = inference_hull_catalog_mask_override_from_json(data)
        return frozenset(override.enabled_hull_ids)
