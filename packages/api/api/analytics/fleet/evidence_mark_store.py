"""Per-player fleet evidence marks: durable document, process cache, and assumed overlay."""

from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from types import MappingProxyType

from api.analytics.fleet.constants import FLEET_EVIDENCE_MARK_SEGMENT
from api.analytics.fleet.serialization import (
    fleet_evidence_mark_from_json,
    fleet_evidence_mark_to_json,
)
from api.analytics.fleet.stored_documents import read_json_object
from api.analytics.fleet.types import FleetEvidenceMark
from api.evidence_losses import EvidenceLosses
from api.storage.base import StorageBackend
from api.storage.operations import delete_if_present, list_int_segments

_EvidenceMarkKey = tuple[int, int, int]
_assumed_evidence_marks: ContextVar[Mapping[_EvidenceMarkKey, FleetEvidenceMark]] = ContextVar(
    "assumed_fleet_evidence_marks",
    default=MappingProxyType({}),
)


class FleetEvidenceMarkStore:
    """Evidence mark per ``(game, perspective, player)``.

    Path: ``games/{gameId}/{perspective}/analytics/fleet-evidence/{playerId}``.

    ``lock`` is the owning persistence service's generation lock. Every
    read-modify-write here runs under it, so a caller that already holds it
    (a ledger stamp, a durable invalidation) composes mark and epoch changes in
    one hold. The lock must be re-entrant.

    ``losses`` is the owning service's. A stored mark that asks for more than the
    one it replaces is recorded there, in the hold that stores it.
    """

    def __init__(
        self,
        storage: StorageBackend,
        lock: threading.RLock,
        losses: EvidenceLosses,
    ) -> None:
        self._storage = storage
        self._lock = lock
        self._losses = losses
        self._cache: dict[_EvidenceMarkKey, FleetEvidenceMark] = {}

    @staticmethod
    def key(game_id: int, perspective: int, player_id: int) -> str:
        return f"games/{game_id}/{perspective}/analytics/{FLEET_EVIDENCE_MARK_SEGMENT}/{player_id}"

    def get(self, game_id: int, perspective: int, player_id: int) -> FleetEvidenceMark:
        """The stored mark, or the mark assumed in this context while none is stored."""
        stored = self.stored(game_id, perspective, player_id)
        if not stored.is_absent:
            return stored
        return _assumed_evidence_marks.get().get((game_id, perspective, player_id), stored)

    def stored(self, game_id: int, perspective: int, player_id: int) -> FleetEvidenceMark:
        """The stored mark, ignoring any mark assumed in this context. Fills the cache."""
        key = (game_id, perspective, player_id)
        with self._lock:
            mark = self._cached_or_read(key)
            self._cache[key] = mark
            return mark

    @contextmanager
    def assuming(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        mark: FleetEvidenceMark,
    ) -> Iterator[None]:
        """Read ``mark`` for this player in the calling context while no mark is stored.

        Nothing is written. Other threads, and a mark that is stored, are
        unaffected. ``stored`` and ``replace_if_unchanged`` ignore it.
        """
        assumed = dict(_assumed_evidence_marks.get())
        assumed[(game_id, perspective, player_id)] = mark
        token = _assumed_evidence_marks.set(MappingProxyType(assumed))
        try:
            yield
        finally:
            _assumed_evidence_marks.reset(token)

    def replace_if_unchanged(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        *,
        expected: FleetEvidenceMark,
        updated: FleetEvidenceMark,
    ) -> bool:
        """Store ``updated`` if the stored mark is still ``expected``; return whether it did.

        The compare and the write are one hold of the generation lock.
        """
        with self._lock:
            if self.stored(game_id, perspective, player_id) != expected:
                return False
            self._replace((game_id, perspective, player_id), expected, updated)
            return True

    def bump_durable(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        host_turn: int,
    ) -> FleetEvidenceMark:
        """Advance the mark. Do not move ``appliesFromTurn`` forward over a gap."""
        key = (game_id, perspective, player_id)
        with self._lock:
            current = self._cached_or_read(key)
            widened = current.widened_to(host_turn)
            updated = replace(widened, evidence_generation=widened.evidence_generation + 1)
            self._replace(key, current, updated)
            return updated

    def reopen_from(self, game_id: int, perspective: int, player_id: int, turn: int) -> None:
        """Move the mark back to cover ``turn``, creating the first one when none is stored.

        The generation of a stored mark is kept. A mark that already covers
        ``turn`` is not written again.
        """
        key = (game_id, perspective, player_id)
        with self._lock:
            current = self._cached_or_read(key)
            reopened = current.reopened_from(turn)
            if reopened != current:
                self._replace(key, current, reopened)

    def advance_after_boundary_write(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turn_number: int,
        evidence_generation: int,
    ) -> None:
        """After a final ledger at the bound, the next turn is the new bound.

        The generation is unchanged. A crash before this write leaves the bound
        on the turn just stored; that ledger still matches the generation, and
        later turns do not.
        """
        key = (game_id, perspective, player_id)
        with self._lock:
            current = self._cached_or_read(key)
            if current.applies_from_turn != turn_number:
                return
            if current.evidence_generation != evidence_generation:
                return
            updated = FleetEvidenceMark(
                evidence_generation=current.evidence_generation,
                applies_from_turn=turn_number + 1,
            )
            self._replace(key, current, updated)

    def delete(self, game_id: int, perspective: int, player_id: int) -> bool:
        """Remove one player's evidence mark. Return whether a file was deleted."""
        deleted = delete_if_present(self._storage, self.key(game_id, perspective, player_id))
        with self._lock:
            self._cache.pop((game_id, perspective, player_id), None)
        return deleted

    def delete_all(self, game_id: int, perspective: int) -> list[str]:
        """Remove every evidence mark for one perspective. Return deleted keys."""
        prefix = f"games/{game_id}/{perspective}/analytics/{FLEET_EVIDENCE_MARK_SEGMENT}"
        deleted: list[str] = []
        for player_id in list_int_segments(self._storage, prefix):
            key = self.key(game_id, perspective, player_id)
            if self.delete(game_id, perspective, player_id):
                deleted.append(key)
        return deleted

    def _cached_or_read(self, key: _EvidenceMarkKey) -> FleetEvidenceMark:
        """The cached mark, else the stored document, without filling the cache."""
        with self._lock:
            current = self._cache.get(key)
            if current is None:
                current = self._read(key)
            return current

    def _read(self, key: _EvidenceMarkKey) -> FleetEvidenceMark:
        data = read_json_object(self._storage, self.key(*key))
        if data is None:
            return FleetEvidenceMark()
        return fleet_evidence_mark_from_json(data)

    def _replace(
        self,
        key: _EvidenceMarkKey,
        current: FleetEvidenceMark,
        updated: FleetEvidenceMark,
    ) -> None:
        """Store ``updated`` over ``current``, and record the loss when it asks for more.

        The caller holds the lock it read ``current`` under.
        """
        self._storage.put(self.key(*key), fleet_evidence_mark_to_json(updated))
        self._cache[key] = updated
        if updated.asks_for_more_than(current):
            self._losses.record(key)
