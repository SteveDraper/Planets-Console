"""Read, write, and invalidate saved visibility coverage."""

from __future__ import annotations

import threading

from api.analytics.persistence_paths import turn_scoped_analytic_document_key
from api.analytics.visibility.constants import ANALYTIC_ID
from api.analytics.visibility.serialization import (
    COVERAGE_VERSION_FIELD,
    is_current_coverage_version,
    turn_coverage_from_json,
    turn_coverage_to_json,
)
from api.analytics.visibility.types import TurnCoverage
from api.evidence_losses import EvidenceLosses
from api.exceptions import CoreAPIError, DiscardedWorkRefused, NotFoundError
from api.models.turn_write import TurnWrite
from api.storage.base import StorageBackend
from api.storage.operations import delete_if_present, read_json_fields


class VisibilityCoverageMissingError(CoreAPIError):
    """Coverage that was ensured is no longer saved, because its turn was stored again.

    A repeated request calculates it from the new turn.
    """

    http_error = 503

    def __init__(self, game_id: int, perspective: int, turn_number: int) -> None:
        super().__init__(
            f"no visibility coverage is saved for game {game_id} perspective {perspective} "
            f"turn {turn_number}",
            client_detail=(
                f"Turn {turn_number} was updated while its visibility was loading. Try again."
            ),
        )


class VisibilityPersistenceService:
    """Persist one coverage document per game, perspective and turn.

    Path: ``games/{gameId}/{perspective}/turns/{turn}/analytics/visibility``

    **Invalidation generation:** each ``(game_id, perspective)`` has an in-memory
    counter that every turn write bumps, in one generation-lock hold with its
    delete. ``put_coverage`` compares and writes in one hold too, so no coverage
    calculated from a replaced turn is saved after the delete.

    ``evidence_losses`` counts the documents deleted per ``(game_id, perspective)``.
    """

    def __init__(self, storage: StorageBackend) -> None:
        self._storage = storage
        self._invalidation_generation: dict[tuple[int, int], int] = {}
        # Holders do storage I/O only, so it stays a leaf lock.
        self._generation_lock = threading.RLock()
        self.evidence_losses = EvidenceLosses()

    @staticmethod
    def coverage_key(game_id: int, perspective: int, turn_number: int) -> str:
        return turn_scoped_analytic_document_key(game_id, perspective, turn_number, ANALYTIC_ID)

    def has_current_coverage(self, game_id: int, perspective: int, turn_number: int) -> bool:
        """Whether coverage of the current version is saved. Reads only the version field."""
        fields = read_json_fields(
            self._storage,
            self.coverage_key(game_id, perspective, turn_number),
            (COVERAGE_VERSION_FIELD,),
        )
        return fields is not None and is_current_coverage_version(fields[COVERAGE_VERSION_FIELD])

    def get_coverage(self, game_id: int, perspective: int, turn_number: int) -> TurnCoverage:
        """The saved coverage of the current version.

        Raises ``VisibilityCoverageMissingError`` when there is none, and
        ``ValidationError`` when the document is malformed.
        """
        if not self.has_current_coverage(game_id, perspective, turn_number):
            raise VisibilityCoverageMissingError(game_id, perspective, turn_number)
        try:
            document = self._storage.get(self.coverage_key(game_id, perspective, turn_number))
        except NotFoundError as error:
            raise VisibilityCoverageMissingError(game_id, perspective, turn_number) from error
        return turn_coverage_from_json(document)

    def put_coverage(
        self,
        game_id: int,
        perspective: int,
        turn_coverage: TurnCoverage,
        *,
        expected_generation: int,
    ) -> None:
        """Save coverage calculated under ``expected_generation``.

        That is the invalidation generation read before the turn. When it has
        moved, raises ``DiscardedWorkRefused`` and writes nothing.
        """
        with self._generation_lock:
            if self.invalidation_generation(game_id, perspective) != expected_generation:
                raise DiscardedWorkRefused(
                    f"visibility save refused for game {game_id} perspective {perspective} "
                    f"turn {turn_coverage.turn}: a turn was stored while it was calculated"
                )
            self._storage.put(
                self.coverage_key(game_id, perspective, turn_coverage.turn),
                turn_coverage_to_json(turn_coverage),
            )

    def invalidate_from_turn_write(self, write: TurnWrite) -> None:
        """Discard the coverage of a stored turn, saved or still being calculated.

        The bump does not depend on a document being deleted, and comes first, so
        work in flight is refused even when the delete fails.
        """
        position = (write.game_id, write.perspective)
        with self._generation_lock:
            self._invalidation_generation[position] = self.invalidation_generation(*position) + 1
            if delete_if_present(self._storage, self.coverage_key(*position, write.turn_number)):
                self.evidence_losses.record(position)

    def invalidation_generation(self, game_id: int, perspective: int) -> int:
        with self._generation_lock:
            return self._invalidation_generation.get((game_id, perspective), 0)
