"""Persist and invalidate terminal military score build inference rows."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.military_score_inference.durable_turn_evidence import (
    is_durable_turn_evidence_row_status,
)
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.scoreboard_evidence import stamp_scoreboard_row_for_context
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.errors import NotFoundError, ValidationError
from api.models.turn_write import TurnWrite
from api.serialization.inference_row_persistence import (
    PersistedInferenceRow,
    persisted_inference_row_from_json,
    persisted_inference_row_from_wire_complete,
    persisted_inference_row_to_json,
    upgrade_persisted_inference_row,
    wire_complete_from_persisted_row,
)
from api.storage.base import StorageBackend
from api.transport.inference_stream_wire import row_complete_to_complete_wire_event

_INFERENCE_ROWS_KEY = "inference_rows"


class OnRowPersistedCallback(Protocol):
    """Told about each scores row a producing execution persisted.

    ``on_walk`` is that execution's walk membership, carried from its job wire.
    """

    def __call__(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        *,
        on_walk: bool,
    ) -> None: ...


class ScoresPersistGuard(Protocol):
    """Decides whether one scores row write is still current, and keeps it so while it lands."""

    def admitted(self) -> AbstractContextManager[None]:
        """Hold for the whole write; raise ``DiscardedWorkRefused`` on entry when stale."""
        ...


@dataclass(frozen=True, slots=True)
class PlayerRowsDeleted:
    """The host turns, per perspective, at which a sweep deleted one player's stored row.

    Perspectives and each perspective's turns ascend; a perspective with no
    deleted row is absent.
    """

    turns_by_perspective: Mapping[int, tuple[int, ...]]


def _int_segments(storage: StorageBackend, prefix: str) -> list[int]:
    """The integer child segments under ``prefix``, ascending; empty when it is absent."""
    try:
        segments = storage.list(prefix)
    except NotFoundError:
        return []
    return sorted(int(segment) for segment in segments if segment.isdigit())


class InferenceRowPersistenceService:
    def __init__(
        self,
        storage: StorageBackend,
        *,
        on_row_persisted: OnRowPersistedCallback | None = None,
    ) -> None:
        self._storage = storage
        self._on_row_persisted = on_row_persisted

    @staticmethod
    def host_turn_document_key(game_id: int, perspective: int, host_turn: int) -> str:
        return f"games/{game_id}/{perspective}/turns/{host_turn}/analytics/{SCORES_ANALYTIC_ID}"

    @staticmethod
    def row_store_key(game_id: int, perspective: int, host_turn: int, player_id: int) -> str:
        document = InferenceRowPersistenceService.host_turn_document_key(
            game_id,
            perspective,
            host_turn,
        )
        return f"{document}/{_INFERENCE_ROWS_KEY}/{player_id}"

    def get_row(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
    ) -> PersistedInferenceRow | None:
        try:
            data = self._storage.get(self.row_store_key(game_id, perspective, host_turn, player_id))
        except NotFoundError:
            return None
        if data is None:
            return None
        if not isinstance(data, dict):
            raise ValidationError("stored inference row must be a JSON object")
        upgraded, _ = upgrade_persisted_inference_row(persisted_inference_row_from_json(data))
        return upgraded

    def wire_complete_for_row(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
    ) -> dict[str, object] | None:
        row = self.get_row(game_id, perspective, host_turn, player_id)
        if row is None:
            return None
        return wire_complete_from_persisted_row(row)

    def put_row_without_notify(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        row: PersistedInferenceRow,
    ) -> None:
        """Store one inference row; the raw write, which never notifies.

        ``persist_row_complete_guarded`` calls it inside its guard's hold and
        tells ``on_row_persisted`` after the hold. Cheap terminals
        (``no_prior_turn`` / ``player_not_found``) written during ensure call
        it without notifying: they carry no new scores evidence, so they must
        not abort an in-flight fleet gap-fill.

        The row is upgraded before it is written. A stored legacy row is
        upgraded on each read by ``get_row``, in memory only, and stays as it
        is on disk until its next write or delete.
        """
        prepared, _ = upgrade_persisted_inference_row(row)
        self._storage.put(
            self.row_store_key(game_id, perspective, host_turn, player_id),
            persisted_inference_row_to_json(prepared),
        )

    @property
    def on_row_persisted(self) -> OnRowPersistedCallback | None:
        return self._on_row_persisted

    @on_row_persisted.setter
    def on_row_persisted(self, callback: OnRowPersistedCallback | None) -> None:
        self._on_row_persisted = callback

    def delete_row(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
    ) -> None:
        self._delete_if_present(self.row_store_key(game_id, perspective, host_turn, player_id))

    def player_row_keys(self, game_id: int, perspective: int, player_id: int) -> dict[int, str]:
        """Store keys of the player's stored rows on ``perspective``, by host turn, ascending."""
        keys: dict[int, str] = {}
        for host_turn in _int_segments(self._storage, f"games/{game_id}/{perspective}/turns"):
            row_key = self.row_store_key(game_id, perspective, host_turn, player_id)
            if row_key in self.row_keys_for_host_turn(game_id, perspective, host_turn):
                keys[host_turn] = row_key
        return keys

    def delete_player_rows(self, game_id: int, player_id: int) -> PlayerRowsDeleted:
        """Delete the player's stored rows at every perspective and host turn of the game.

        Host-turn documents and other players' rows are left alone.
        """
        turns_by_perspective: dict[int, tuple[int, ...]] = {}
        for perspective in _int_segments(self._storage, f"games/{game_id}"):
            deleted = tuple(
                host_turn
                for host_turn, row_key in self.player_row_keys(
                    game_id, perspective, player_id
                ).items()
                if self._delete_if_present(row_key)
            )
            if deleted:
                turns_by_perspective[perspective] = deleted
        return PlayerRowsDeleted(turns_by_perspective=turns_by_perspective)

    def row_keys_for_host_turn(self, game_id: int, perspective: int, host_turn: int) -> list[str]:
        """Full store keys for inference rows at this host turn.

        Order matches storage listing. Empty when the turn has no row files.
        """
        document_key = self.host_turn_document_key(game_id, perspective, host_turn)
        prefix = f"{document_key}/{_INFERENCE_ROWS_KEY}"
        try:
            segments = self._storage.list(prefix)
        except NotFoundError:
            return []
        return [f"{prefix}/{segment}" for segment in segments]

    def delete_host_turn_document(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
    ) -> None:
        """Remove this turn's inference row files and the shared scores document.

        ``.../analytics/scores`` remains a valid writable breakpoint document,
        so a turn clear deletes it with the per-player files and leaves no mix
        of the two layouts. Storage migration removes a shared document on open.
        """
        document_key = self.host_turn_document_key(game_id, perspective, host_turn)
        for row_key in self.row_keys_for_host_turn(game_id, perspective, host_turn):
            self._delete_if_present(row_key)
        self._delete_if_present(document_key)

    def _delete_if_present(self, key: str) -> bool:
        """Delete ``key``. Return whether a document was present."""
        try:
            self._storage.delete(key)
        except NotFoundError:
            return False
        return True

    @staticmethod
    def host_turns_for_turn_write(write: TurnWrite) -> tuple[int, ...]:
        """Host turns whose inference rows a stored turn T invalidates: T, then T-1 when >= 1."""
        turn_number = write.turn_number
        return tuple(host_turn for host_turn in (turn_number, turn_number - 1) if host_turn >= 1)

    def invalidate_for_turn_write(self, write: TurnWrite) -> None:
        """Delete inference persistence at :meth:`host_turns_for_turn_write`."""
        for host_turn in self.host_turns_for_turn_write(write):
            self.delete_host_turn_document(write.game_id, write.perspective, host_turn)

    def has_mine_residual_sticky_prior(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
    ) -> bool:
        """True when the prior host-turn persisted row is ``mine_score_residual``.

        Skip, ``no_exact_solution``, ``moderate_residual``, and
        ``uncharacterized_roster`` do not set sticky.
        Readers (hopeless classifier) derive sticky from this persist, not a flag.
        """
        if host_turn <= 1:
            return False
        from api.analytics.military_score_inference.solver import STATUS_MINE_SCORE_RESIDUAL

        prior = self.get_row(game_id, perspective, host_turn - 1, player_id)
        return prior is not None and prior.status == STATUS_MINE_SCORE_RESIDUAL

    def persist_row_complete_guarded(
        self,
        event: RowComplete,
        *,
        guard: ScoresPersistGuard,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        fleet_torp_input_status: str | None = None,
        query_context: AnalyticQueryContext | None = None,
        on_walk: bool,
    ) -> None:
        """Write durable turn evidence from a RowComplete payload, inside ``guard``'s hold.

        ``guard`` refuses a write whose producing work is no longer current
        (raising ``DiscardedWorkRefused``), and otherwise holds what keeps it
        current until the row is written. The row is built from the wire
        before the hold, so only its scoreboard stamp and the storage write run
        inside it. ``on_row_persisted`` runs after the hold, with the
        producing execution's walk membership ``on_walk``, so fleet
        invalidation classifies stamp versus bump from it and clears ledgers
        from this host turn on a bump. This is the only write that
        notifies.
        """
        status = event.wire_payload.status
        if not is_durable_turn_evidence_row_status(status):
            return
        unstamped_row = persisted_inference_row_from_wire_complete(
            row_complete_to_complete_wire_event(event),
            fleet_torp_input_status=fleet_torp_input_status,  # type: ignore[arg-type]
        )
        with guard.admitted():
            row = stamp_scoreboard_row_for_context(
                unstamped_row,
                query_context,
                game_id=game_id,
                perspective=perspective,
                player_id=player_id,
            )
            self.put_row_without_notify(game_id, perspective, host_turn, player_id, row)
        if self._on_row_persisted is not None:
            self._on_row_persisted(game_id, perspective, host_turn, player_id, on_walk=on_walk)
