"""Persist and invalidate terminal military score build inference rows."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from typing import Protocol

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.military_score_inference.durable_turn_evidence import (
    is_durable_turn_evidence_row_status,
)
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.military_score_inference.search_effort import RowSearchEffort
from api.analytics.persistence_paths import (
    game_storage_prefix,
    perspective_turns_prefix,
    turn_scoped_analytic_document_key,
)
from api.analytics.scoreboard_evidence import stamp_scoreboard_row_for_context
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.errors import NotFoundError, ValidationError
from api.evidence_losses import EvidenceLosses
from api.serialization.inference_row_persistence import (
    PersistedInferenceRow,
    is_same_turn_evidence,
    persisted_inference_row_from_json,
    persisted_inference_row_from_wire_complete,
    persisted_inference_row_to_json,
    upgrade_persisted_inference_row,
    wire_complete_from_persisted_row,
)
from api.services.player_scores_row_sweep import (
    RowsSuperseded,
    RowsSupersededPartially,
    ScoresRowLocation,
)
from api.storage.base import StorageBackend
from api.storage.operations import delete_if_present, list_int_segments, list_segments
from api.transport.inference_stream_wire import row_complete_to_complete_wire_event

_INFERENCE_ROWS_KEY = "inference_rows"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RerunPersist:
    """A persist whose run solved an already stored row again.

    ``is_new_evidence`` tells whether later turns would read something else from
    the new row than from the stored one. ``run_id`` and ``query_context`` are the
    run's own.
    """

    is_new_evidence: bool
    run_id: str
    query_context: AnalyticQueryContext


class OnRowPersistedCallback(Protocol):
    """Told about each scores row a producing execution persisted.

    ``on_walk`` is that execution's walk membership, carried from its job wire.
    ``superseded`` names the stored row the write overwrote, and is empty
    when the write was the row's first. ``rerun`` is set when that execution was
    a re-run, and None for any other persist.
    """

    def __call__(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        *,
        on_walk: bool,
        superseded: RowsSuperseded,
        rerun: RerunPersist | None,
    ) -> None: ...


class ScoresPersistGuard(Protocol):
    """Decides whether one scores row write is still current, and keeps it so while it lands."""

    def admitted(self) -> AbstractContextManager[None]:
        """Hold for the whole write; raise on entry when the producing work is not current.

        ``DiscardedWorkRefused`` says its inputs are stale, so a live producer
        runs again. The scores tier guard's ``RowRunPersistRefused`` says its
        run no longer holds the row, so the save ends there.
        """
        ...


class InferenceRowPersistenceService:
    """Store, read and delete the scores inference rows, one document per player and host turn.

    ``evidence_losses`` counts, per ``(game_id, perspective, host_turn,
    player_id)``, the rows this service removed or overwrote.
    """

    def __init__(
        self,
        storage: StorageBackend,
        *,
        on_row_persisted: OnRowPersistedCallback | None = None,
    ) -> None:
        self._storage = storage
        self._on_row_persisted = on_row_persisted
        self.evidence_losses = EvidenceLosses()

    @staticmethod
    def host_turn_document_key(game_id: int, perspective: int, host_turn: int) -> str:
        return turn_scoped_analytic_document_key(
            game_id,
            perspective,
            host_turn,
            SCORES_ANALYTIC_ID,
        )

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
        """Store one inference row; the raw write, which never notifies and reports nothing.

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

    def put_absent_row_guarded(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        row: PersistedInferenceRow,
        *,
        guard: ScoresPersistGuard,
    ) -> bool:
        """Store ``row`` when the player has none at the host turn, inside ``guard``'s hold.

        The hold covers both the read and the write, so a row the guard's
        epoch would refuse is never written over a delete that landed after
        the read. Never notifies (see :meth:`put_row_without_notify`).
        Returns whether the row was written.
        """
        with guard.admitted():
            if self.get_row(game_id, perspective, host_turn, player_id) is not None:
                return False
            self.put_row_without_notify(game_id, perspective, host_turn, player_id, row)
        return True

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
    ) -> RowsSuperseded:
        """Delete one stored row; the report names it when it was present."""
        return self._delete_rows(game_id, (ScoresRowLocation(perspective, host_turn, player_id),))

    def _delete_rows(self, game_id: int, locations: Iterable[ScoresRowLocation]) -> RowsSuperseded:
        """Delete each listed row that is present, record each as a loss, and report those.

        A failure while listing or deleting raises
        :class:`RowsSupersededPartially` with the rows already deleted.
        """
        deleted: list[ScoresRowLocation] = []
        try:
            for location in locations:
                row_key = self.row_store_key(
                    game_id, location.perspective, location.host_turn, location.player_id
                )
                if delete_if_present(self._storage, row_key):
                    self._record_row_loss(game_id, location)
                    deleted.append(location)
        except Exception as error:
            raise RowsSupersededPartially(
                RowsSuperseded.from_listing(game_id, deleted), error
            ) from error
        return RowsSuperseded.from_listing(game_id, deleted)

    def _record_row_loss(self, game_id: int, location: ScoresRowLocation) -> None:
        self.evidence_losses.record(
            (game_id, location.perspective, location.host_turn, location.player_id)
        )

    def player_row_keys(self, game_id: int, perspective: int, player_id: int) -> dict[int, str]:
        """Store keys of the player's stored rows on ``perspective``, by host turn, ascending.

        The host turns come from the raw storage listing, which keeps a superseded
        pre-host turn N, so a row at N stays reachable for deletion.
        """
        keys: dict[int, str] = {}
        for host_turn in list_int_segments(
            self._storage,
            perspective_turns_prefix(game_id, perspective),
        ):
            row_key = self.row_store_key(game_id, perspective, host_turn, player_id)
            if row_key in self.row_keys_for_host_turn(game_id, perspective, host_turn):
                keys[host_turn] = row_key
        return keys

    def delete_player_rows(self, game_id: int, player_id: int) -> RowsSuperseded:
        """Delete the player's stored rows at every perspective and host turn of the game.

        Host-turn documents and other players' rows are left alone.
        """
        return self._delete_rows(
            game_id,
            (
                ScoresRowLocation(perspective, host_turn, player_id)
                for perspective in list_int_segments(self._storage, game_storage_prefix(game_id))
                for host_turn in self.player_row_keys(game_id, perspective, player_id)
            ),
        )

    def row_keys_for_host_turn(self, game_id: int, perspective: int, host_turn: int) -> list[str]:
        """Full store keys for inference rows at this host turn.

        Order matches storage listing. Empty when the turn has no row files.
        """
        prefix = self._host_turn_rows_prefix(game_id, perspective, host_turn)
        return [f"{prefix}/{segment}" for segment in list_segments(self._storage, prefix)]

    def _host_turn_rows_prefix(self, game_id: int, perspective: int, host_turn: int) -> str:
        document_key = self.host_turn_document_key(game_id, perspective, host_turn)
        return f"{document_key}/{_INFERENCE_ROWS_KEY}"

    def host_turn_player_ids(self, game_id: int, perspective: int, host_turn: int) -> list[int]:
        """The players with a stored row at this host turn, from one listing, ascending."""
        return list_int_segments(
            self._storage, self._host_turn_rows_prefix(game_id, perspective, host_turn)
        )

    def has_row(self, game_id: int, perspective: int, host_turn: int, player_id: int) -> bool:
        """Whether the player has a stored row at this host turn, from a listing; reads no row."""
        return player_id in self.host_turn_player_ids(game_id, perspective, host_turn)

    def delete_host_turn_document(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
    ) -> RowsSuperseded:
        """Remove this turn's inference row files and the shared scores document.

        ``.../analytics/scores`` remains a valid writable breakpoint document,
        so a turn clear deletes it with the per-player files and leaves no mix
        of the two layouts. Storage migration removes a shared document on open.

        Reports the row files it deleted. A failure after some were deleted,
        the shared document's delete included, raises
        :class:`RowsSupersededPartially` with those rows.
        """
        superseded = self._delete_rows(
            game_id,
            (
                ScoresRowLocation(perspective, host_turn, player_id)
                for player_id in self.host_turn_player_ids(game_id, perspective, host_turn)
            ),
        )
        try:
            delete_if_present(
                self._storage, self.host_turn_document_key(game_id, perspective, host_turn)
            )
        except Exception as error:
            raise RowsSupersededPartially(superseded, error) from error
        return superseded

    def delete_host_turn_documents(
        self, game_id: int, perspective: int, host_turns: Iterable[int]
    ) -> RowsSuperseded:
        """Delete each host turn's inference persistence in order; report every row.

        A failure at a later host turn raises :class:`RowsSupersededPartially`
        with the rows of the earlier ones too.
        """
        superseded = RowsSuperseded.empty(game_id)
        for host_turn in host_turns:
            try:
                deleted = self.delete_host_turn_document(game_id, perspective, host_turn)
            except RowsSupersededPartially as partial:
                raise RowsSupersededPartially(
                    superseded.union(partial.report), partial.cause
                ) from partial.cause
            superseded = superseded.union(deleted)
        return superseded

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
        query_context: AnalyticQueryContext,
        on_walk: bool,
        search_effort: RowSearchEffort,
        rerun_run_id: str | None = None,
    ) -> None:
        """Write durable turn evidence from a RowComplete payload, inside ``guard``'s hold.

        The row records ``search_effort``, the effort of the ladder that solved it.
        ``query_context`` is the producing run's: it stamps the row. ``rerun_run_id``
        is that run's id when it was a re-run, and None for any other persist.

        ``guard`` refuses a write whose producing work is no longer current,
        raising ``DiscardedWorkRefused`` for stale inputs or the tier guard's
        ``RowRunPersistRefused`` for a run that no longer holds the row. A
        refused write changes nothing and notifies no one. Otherwise the guard
        holds what keeps the work current until the row is written. The row is
        built from the wire before the hold, so only its scoreboard stamp, one
        listing of the host turn's row files, a re-run's read of the stored row
        and the storage write run inside it. The listing, never a read of a row, tells an
        overwrite from a first write. An overwrite is recorded as an evidence
        loss right after the hold.
        ``on_row_persisted`` runs after the hold, with the producing
        execution's walk membership ``on_walk``, so fleet invalidation
        classifies stamp versus bump from it and clears ledgers from this host
        turn on a bump, with ``superseded``, which names the overwritten
        row (empty on a first write), and with ``rerun``. This is the only
        write that notifies.
        """
        status = event.wire_payload.status
        if not is_durable_turn_evidence_row_status(status):
            return
        unstamped_row = replace(
            persisted_inference_row_from_wire_complete(row_complete_to_complete_wire_event(event)),
            search_effort=search_effort,
        )
        location = ScoresRowLocation(perspective, host_turn, player_id)
        with guard.admitted():
            is_overwrite = self.has_row(game_id, perspective, host_turn, player_id)
            row = stamp_scoreboard_row_for_context(
                unstamped_row,
                query_context,
                game_id=game_id,
                perspective=perspective,
                player_id=player_id,
            )
            rerun = None
            if rerun_run_id is not None:
                rerun = RerunPersist(
                    is_new_evidence=self._is_new_evidence(game_id, location, row),
                    run_id=rerun_run_id,
                    query_context=query_context,
                )
            self.put_row_without_notify(game_id, perspective, host_turn, player_id, row)
        if is_overwrite:
            self._record_row_loss(game_id, location)
        superseded = RowsSuperseded.from_listing(game_id, (location,) if is_overwrite else ())
        if self._on_row_persisted is not None:
            self._on_row_persisted(
                game_id,
                perspective,
                host_turn,
                player_id,
                on_walk=on_walk,
                superseded=superseded,
                rerun=rerun,
            )

    def _is_new_evidence(
        self, game_id: int, location: ScoresRowLocation, row: PersistedInferenceRow
    ) -> bool:
        """Whether ``row`` tells later turns something else than the row stored there.

        A stored row that is gone or cannot be read counts as different.
        """
        try:
            stored = self.get_row(
                game_id, location.perspective, location.host_turn, location.player_id
            )
        except Exception:
            logger.exception(
                "Reading the stored row that a re-run replaces failed: game %s, %s",
                game_id,
                location,
            )
            return True
        return stored is None or not is_same_turn_evidence(stored, row)
