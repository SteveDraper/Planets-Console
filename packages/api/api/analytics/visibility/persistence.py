"""Read, write, and invalidate saved visibility coverage."""

from __future__ import annotations

import threading

from api.analytics.persistence_paths import (
    perspective_turns_prefix,
    turn_scoped_analytic_document_key,
)
from api.analytics.visibility.serialization import (
    COVERAGE_VERSION_FIELD,
    is_current_coverage_version,
    turn_coverage_from_json,
    turn_coverage_to_json,
)
from api.analytics.visibility.types import (
    CUMULATIVE_COVERAGE,
    SINGLE_TURN_COVERAGE,
    SavedCoverageType,
    TurnCoverage,
)
from api.evidence_losses import EvidenceLosses
from api.exceptions import CoreAPIError, DiscardedWorkRefused, NotFoundError
from api.models.turn_write import TurnWrite
from api.storage.base import StorageBackend
from api.storage.operations import delete_if_present, list_int_segments, read_json_fields


class VisibilityCoverageMissingError(CoreAPIError):
    """Coverage that was ensured is no longer saved, because a turn it covers was stored again.

    A repeated request calculates it from the new turn.
    """

    http_error = 503

    def __init__(
        self,
        coverage_type: SavedCoverageType,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> None:
        super().__init__(
            f"no {coverage_type.analytic_id} coverage is saved for game {game_id} "
            f"perspective {perspective} turn {turn_number}",
            client_detail=(
                f"Turn {turn_number} was updated while its visibility was loading. Try again."
            ),
        )


class VisibilityPersistenceService:
    """Persist one coverage document per type, game, perspective and turn.

    Path: ``games/{gameId}/{perspective}/turns/{turn}/analytics/{analyticId}``,
    with the analytic id of the document's ``SavedCoverageType``.

    **Invalidation generation:** each ``(game_id, perspective)`` has an in-memory
    counter that every turn write bumps, in one generation-lock hold with its
    deletes. ``put_coverage`` compares and writes in one hold too, so no coverage
    calculated from a replaced turn is saved after the deletes.

    ``evidence_losses`` counts the documents deleted per ``(game_id, perspective)``.
    """

    def __init__(self, storage: StorageBackend) -> None:
        self._storage = storage
        self._invalidation_generation: dict[tuple[int, int], int] = {}
        # Holders do storage I/O only, so it stays a leaf lock.
        self._generation_lock = threading.RLock()
        self.evidence_losses = EvidenceLosses()

    @staticmethod
    def coverage_key(
        coverage_type: SavedCoverageType, game_id: int, perspective: int, turn_number: int
    ) -> str:
        return turn_scoped_analytic_document_key(
            game_id, perspective, turn_number, coverage_type.analytic_id
        )

    def has_current_coverage(
        self, coverage_type: SavedCoverageType, game_id: int, perspective: int, turn_number: int
    ) -> bool:
        """Whether coverage of the current version is saved. Reads only the version field."""
        fields = read_json_fields(
            self._storage,
            self.coverage_key(coverage_type, game_id, perspective, turn_number),
            (COVERAGE_VERSION_FIELD,),
        )
        return fields is not None and is_current_coverage_version(fields[COVERAGE_VERSION_FIELD])

    def find_coverage(
        self, coverage_type: SavedCoverageType, game_id: int, perspective: int, turn_number: int
    ) -> TurnCoverage | None:
        """The saved coverage of the current version, or None when there is none.

        Raises ``ValidationError`` when the document is malformed.
        """
        if not self.has_current_coverage(coverage_type, game_id, perspective, turn_number):
            return None
        try:
            document = self._storage.get(
                self.coverage_key(coverage_type, game_id, perspective, turn_number)
            )
        except NotFoundError:
            return None
        return turn_coverage_from_json(coverage_type, document)

    def get_coverage(
        self, coverage_type: SavedCoverageType, game_id: int, perspective: int, turn_number: int
    ) -> TurnCoverage:
        """``find_coverage``, raising ``VisibilityCoverageMissingError`` when there is none."""
        turn_coverage = self.find_coverage(coverage_type, game_id, perspective, turn_number)
        if turn_coverage is None:
            raise VisibilityCoverageMissingError(coverage_type, game_id, perspective, turn_number)
        return turn_coverage

    def put_coverage(
        self,
        coverage_type: SavedCoverageType,
        game_id: int,
        perspective: int,
        turn_coverage: TurnCoverage,
        *,
        expected_generation: int,
    ) -> None:
        """Save coverage calculated under ``expected_generation``.

        That is the invalidation generation read before the turn and any saved
        coverage it was calculated from. When it has moved, raises
        ``DiscardedWorkRefused`` and writes nothing.
        """
        with self._generation_lock:
            if self.invalidation_generation(game_id, perspective) != expected_generation:
                raise DiscardedWorkRefused(
                    f"{coverage_type.analytic_id} save refused for game {game_id} "
                    f"perspective {perspective} turn {turn_coverage.turn}: "
                    "a turn was stored while it was calculated"
                )
            self._storage.put(
                self.coverage_key(coverage_type, game_id, perspective, turn_coverage.turn),
                turn_coverage_to_json(turn_coverage),
            )

    def invalidate_from_turn_write(self, write: TurnWrite) -> None:
        """Discard what a stored turn makes stale, saved or still being calculated.

        That is the turn's own coverage, and the cumulative coverage of that turn
        and every later one. The bump does not depend on a document being deleted,
        and comes first, so work in flight is refused even when a delete fails.
        """
        position = (write.game_id, write.perspective)
        with self._generation_lock:
            self._invalidation_generation[position] = self.invalidation_generation(*position) + 1
            self._delete_coverage(SINGLE_TURN_COVERAGE, *position, write.turn_number)
            for turn_number in list_int_segments(
                self._storage, perspective_turns_prefix(*position)
            ):
                if turn_number >= write.turn_number:
                    self._delete_coverage(CUMULATIVE_COVERAGE, *position, turn_number)

    def invalidation_generation(self, game_id: int, perspective: int) -> int:
        with self._generation_lock:
            return self._invalidation_generation.get((game_id, perspective), 0)

    def _delete_coverage(
        self, coverage_type: SavedCoverageType, game_id: int, perspective: int, turn_number: int
    ) -> None:
        """Delete one document and count the loss, if there is one. Caller holds the lock."""
        key = self.coverage_key(coverage_type, game_id, perspective, turn_number)
        if delete_if_present(self._storage, key):
            self.evidence_losses.record((game_id, perspective))
