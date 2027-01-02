"""Read, write, and invalidate fleet turn snapshots."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from functools import partial

from api.analytics.evidence_gap import EvidenceGapKind
from api.analytics.fleet.constants import (
    ANALYTIC_ID,
    FLEET_MATERIALIZATION_VERSION,
)
from api.analytics.fleet.evidence import fleet_ledger_evidence_gaps, fleet_ledger_is_ensure_final
from api.analytics.fleet.evidence_mark_store import FleetEvidenceMarkStore
from api.analytics.fleet.identity_change import (
    OnFleetAgeIdentityChangedCallback,
    notify_fleet_age_identity_if_changed,
    notify_fleet_age_identity_removed,
)
from api.analytics.fleet.ledger_invariants import validate_fleet_ledger
from api.analytics.fleet.ledger_persisted_event import (
    DependentRowDrop,
    FleetLedgerPersistedEvent,
    PlanDependentRowDrop,
)
from api.analytics.fleet.ledger_write_notice import fleet_ledger_write
from api.analytics.fleet.serialization import (
    PERSISTED_LEDGER_METADATA_FIELDS,
    is_current_fleet_materialization_version,
    persisted_fleet_ledger_from_json,
    persisted_fleet_ledger_to_json,
    persisted_ledger_metadata_from_json,
)
from api.analytics.fleet.stored_documents import read_json_object
from api.analytics.fleet.types import (
    STAMP_CURRENT_EVIDENCE_MARK,
    FleetEvidenceMark,
    FleetLedgerWriteIntent,
    FleetTurnSnapshot,
    PersistedFleetLedger,
    PersistedLedgerMetadata,
    PersistedLedgerPaint,
    RerunAffectedTurns,
    StampCurrentEvidenceMark,
)
from api.analytics.persistence_paths import (
    perspective_turns_prefix,
    turn_scoped_analytic_document_key,
)
from api.evidence_losses import EvidenceLosses
from api.exceptions import FLEET_FAILURE_CLIENT_DETAIL, DiscardedWorkRefused, ValidationError
from api.serialization.per_game_settings import BACKFILL_EARLIER_TURNS
from api.storage.base import StorageBackend
from api.storage.operations import delete_if_present, list_int_segments, read_json_fields

OnLedgerPersistedCallback = Callable[[FleetLedgerPersistedEvent], None]


def _ledger_evidence_generation(
    evidence_generation: int | StampCurrentEvidenceMark,
    mark: FleetEvidenceMark,
) -> int:
    """Integer generation written on the ledger file."""
    if isinstance(evidence_generation, StampCurrentEvidenceMark):
        return mark.evidence_generation
    if isinstance(evidence_generation, bool) or not isinstance(evidence_generation, int):
        raise ValidationError(
            "fleet ledger evidence_generation must be an integer or the current evidence mark"
        )
    return evidence_generation


DeferredNotification = Callable[[], None]


def _supersedes_final_ledger(
    prior: PersistedFleetLedger | None,
    *,
    prior_was_ensure_final: bool,
    persisted: PersistedFleetLedger,
) -> bool:
    """Return whether writing ``persisted`` over ``prior`` supersedes the final ledger.

    The write is final, and the prior was not an ensure-final ledger at the
    same evidence generation and materialization version. A final rewrite at
    the same generation and version is taken to carry the same content.
    """
    if not persisted.provenance.is_final:
        return False
    if not prior_was_ensure_final or prior is None:
        return True
    return (
        prior.evidence_generation != persisted.evidence_generation
        or prior.materialization_version != persisted.materialization_version
    )


@dataclass(frozen=True)
class PutLedgerResult:
    """Ledger file written by ``put_ledger``, its evidence gaps, and an optional deferred notify.

    ``stored`` is the stamped object on disk (materialization version and
    ``evidence_generation``). Callers that publish ``persistedLedgerWire`` must
    serialize ``stored``, not the pre-stamp input. ``evidence_gaps`` are the
    gaps of ``stored`` under the mark read in the write's generation-lock hold,
    after any ``appliesFromTurn`` advance that write made; paints of this save
    carry them. When ``defer_ledger_persisted_notification`` is true, invoke
    ``deferred_notification`` after the orchestrator marks the node complete.
    """

    stored: PersistedFleetLedger
    evidence_gaps: frozenset[EvidenceGapKind]
    deferred_notification: DeferredNotification | None = None

    @property
    def paint(self) -> PersistedLedgerPaint:
        """The saved ledger and its gaps, as a fleet stream paints this save."""
        return PersistedLedgerPaint(stored=self.stored, evidence_gaps=self.evidence_gaps)


@dataclass(frozen=True)
class DeletedLedgers:
    """Ledger files removed by ``delete_player_ledgers``, plus the deferred notify.

    ``turns`` are the named turns whose file was present. Run
    ``deferred_notification`` with no lock held: it sends one fleet-age removal
    per deleted file, and is None when no file was removed or no listener is wired.
    """

    turns: frozenset[int]
    deferred_notification: DeferredNotification | None = None


class FleetSnapshotPersistenceService:
    """Persist one fleet acquisition ledger file per player per turn.

    Ledger path:
    ``games/{gameId}/{perspective}/turns/{turn}/analytics/fleet/{playerId}``

    Each file is that player's ledger, provenance, materialization version, and
    the evidence generation it was written under. Other players in the turn are
    not read or rewritten.

    Evidence mark path:
    ``games/{gameId}/{perspective}/analytics/fleet-evidence/{playerId}``

    The mark is one small document per ``(game, perspective, player)``. A durable
    scores-evidence update bumps its generation and does not open ledger files.
    A ledger at turn T is ensure-final only when it exists, provenance is
    ``(true, true)`` or ``eliminatedAtTurn`` (empty ledger for a player
    eliminated on T), the materialization version is current, and either T is
    before the mark's ``appliesFromTurn`` or the ledger's generation equals the
    mark. Held-solution admission bumps the in-memory epoch only.

    Layout of a legacy shared turn document is a storage migration, not a read
    path. This service reads and writes per-player ledger documents only.

    **Invalidation generation:** Each ``(game_id, perspective, player_id)`` scope
    has an in-memory counter bumped when that player's fleet work must abort.
    Gap-fill coordinators record it at chain start. Turn-scoped counters let
    ``scores@N`` track ``fleet@(N-1)`` only. ``put_ledger`` bumps the written
    turn's counter, never the player's, when the write supersedes the prior final
    ledger. ``delete_player_ledgers`` deletes named turns and bumps the player's
    counter and those turns' counters in one hold.

    ``evidence_losses`` counts, per ``(game_id, perspective, player_id)``, the
    deletes and mark changes that can stop a ledger from being ensure-final.
    """

    def __init__(
        self,
        storage: StorageBackend,
        *,
        on_ledger_persisted: OnLedgerPersistedCallback | None = None,
        on_fleet_age_identity_changed: OnFleetAgeIdentityChangedCallback | None = None,
    ) -> None:
        self._storage = storage
        self._on_ledger_persisted = on_ledger_persisted
        self._plan_dependent_row_drop: PlanDependentRowDrop | None = None
        self._on_fleet_age_identity_changed = on_fleet_age_identity_changed
        # Player-scoped: fleet compute / gap-fill coherence across turns.
        self._invalidation_generation: dict[tuple[int, int, int], int] = {}
        # Turn-scoped: scores@N epoch tracks fleet@(N-1) only.
        self._turn_invalidation_generation: dict[tuple[int, int, int, int], int] = {}
        self._known_ledger_turns: dict[tuple[int, int, int], set[int]] = {}
        # Re-entrant so a stamp can hold this lock across helpers that also take it.
        # That hold runs from the epoch compare through the ledger write.
        # A held_turn_generation holder (the scores persist guard) re-enters it on
        # the same thread when its row write reads the player's evidence mark.
        self._generation_lock = threading.RLock()
        self.evidence_losses = EvidenceLosses()
        self._evidence_mark_store = FleetEvidenceMarkStore(
            storage, self._generation_lock, self.evidence_losses
        )

    @staticmethod
    def ledger_prefix(game_id: int, perspective: int, turn_number: int) -> str:
        """Directory prefix of per-player ledger documents for one turn."""
        return turn_scoped_analytic_document_key(game_id, perspective, turn_number, ANALYTIC_ID)

    @staticmethod
    def ledger_key(
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> str:
        ledger_prefix = FleetSnapshotPersistenceService.ledger_prefix(
            game_id,
            perspective,
            turn_number,
        )
        return f"{ledger_prefix}/{player_id}"

    @staticmethod
    def evidence_mark_key(game_id: int, perspective: int, player_id: int) -> str:
        return FleetEvidenceMarkStore.key(game_id, perspective, player_id)

    def get_ledger(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> PersistedFleetLedger | None:
        """The stored ledger, or None. A stale-version file is deleted and reads as None.

        Deleting it bumps the player and turn invalidation epochs.
        """
        return self._usable_or_deleted(
            self.peek_ledger(game_id, perspective, turn_number, player_id),
            game_id,
            perspective,
            turn_number,
            player_id,
        )

    def peek_ledger(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> PersistedFleetLedger | None:
        """The stored ledger as written, with no side effect.

        Unlike ``get_ledger``, a stale materialization version is returned as
        stored (it is never ensure-final), and no file is deleted and no epoch
        moves. For reads that must not write, such as a scoreboard paint under
        the scores stream lock on an outcome listener.
        """
        data = read_json_object(
            self._storage,
            self.ledger_key(game_id, perspective, turn_number, player_id),
        )
        if data is None:
            return None
        return persisted_fleet_ledger_from_json(data)

    def get_ledger_metadata(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> PersistedLedgerMetadata | None:
        """``get_ledger`` for a caller that does not need the ledger itself."""
        return self._usable_or_deleted(
            self.peek_ledger_metadata(game_id, perspective, turn_number, player_id),
            game_id,
            perspective,
            turn_number,
            player_id,
        )

    def peek_ledger_metadata(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> PersistedLedgerMetadata | None:
        """``peek_ledger`` for a caller that does not need the ledger itself.

        The ledger is neither copied nor decoded, so a corrupt one goes
        unnoticed here and raises when it is read.

        This service writes ledgers only under the generation lock, so the
        fields read in one hold belong to one of its writes. A file without all
        of them is read whole.
        """
        with self._generation_lock:
            fields = read_json_fields(
                self._storage,
                self.ledger_key(game_id, perspective, turn_number, player_id),
                PERSISTED_LEDGER_METADATA_FIELDS,
            )
        if fields is None:
            return self.peek_ledger(game_id, perspective, turn_number, player_id)
        return persisted_ledger_metadata_from_json(fields)

    def put_ledger(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
        persisted: PersistedFleetLedger,
        *,
        defer_ledger_persisted_notification: bool = False,
        evidence_generation: int | StampCurrentEvidenceMark = STAMP_CURRENT_EVIDENCE_MARK,
        expected_player_epoch: int | None = None,
        intent: FleetLedgerWriteIntent = FleetLedgerWriteIntent.REPLACE_ANY,
    ) -> PutLedgerResult:
        """Write one player's ledger and bracket a ledger-write notice around the attempt.

        ``evidence_generation`` is either the integer stored on the file or
        ``STAMP_CURRENT_EVIDENCE_MARK``, which reads the player's current mark
        at write time.

        ``expected_player_epoch``, when set, is the in-flight fleet job's player
        epoch. The compare and the generation written on the file happen under
        the generation lock. A mismatch raises ``DiscardedWorkRefused`` and does
        not write. Callers that are not an in-flight fleet job omit it.

        ``intent`` says which stored ledger the write may replace. Under
        ``REPLACE_NON_FINAL``, a prior that is ensure-final under the mark read
        in the hold raises ``DiscardedWorkRefused`` and does not write.

        The prior ledger is read, and the file written, in one generation-lock
        hold. When the write supersedes the prior final ledger, the same hold
        bumps that turn's generation, the fleet term of ``scores@(N+1)``'s
        epoch: a scores persist guard holding that generation finishes its write
        before this one, and a scores write claimed earlier is refused after it.
        Only a superseding write notifies ``on_ledger_persisted``.

        A superseding write also drops the row that read the prior ledger
        (``plan_dependent_row_drop``), in the same hold and just before the file
        is written, so work that waits for this ledger never finds that row. A
        failed drop raises and the ledger is not written; a failed write leaves
        the row dropped, to be solved again when next needed.

        A ledger whose player is not the key's raises ``ValidationError``, and one
        that violates a semantic invariant raises ``FleetLedgerInvariantError``;
        both are refused before the write notice. So is a final ledger whose drop
        cannot be planned.
        """
        if persisted.ledger.player_id != player_id:
            raise ValidationError(
                "persisted fleet ledger player_id "
                f"{persisted.ledger.player_id} does not match key player_id {player_id}",
                client_detail=FLEET_FAILURE_CLIENT_DETAIL,
            )
        validate_fleet_ledger(persisted.ledger)
        drop_dependent_row: DependentRowDrop | None = None
        if persisted.provenance.is_final and self._plan_dependent_row_drop is not None:
            drop_dependent_row = self._plan_dependent_row_drop(
                game_id, perspective, turn_number, player_id
            )
        with fleet_ledger_write(game_id, perspective, turn_number, player_id):
            with self._generation_lock:
                prior = self.get_ledger(game_id, perspective, turn_number, player_id)
                if expected_player_epoch is not None:
                    if isinstance(expected_player_epoch, bool) or not isinstance(
                        expected_player_epoch, int
                    ):
                        raise ValidationError(
                            "fleet ledger expected_player_epoch must be an integer"
                        )
                    current_epoch = self._invalidation_generation.get(
                        (game_id, perspective, player_id),
                        0,
                    )
                    if current_epoch != expected_player_epoch:
                        raise DiscardedWorkRefused(
                            f"fleet persist refused for game {game_id} perspective {perspective} "
                            f"player {player_id} turn {turn_number}: "
                            "in-flight work cannot stamp the new mark"
                        )
                mark = self.evidence_mark(game_id, perspective, player_id)
                prior_was_ensure_final = prior is not None and fleet_ledger_is_ensure_final(
                    prior,
                    turn_number=turn_number,
                    mark=mark,
                )
                if prior_was_ensure_final and intent is FleetLedgerWriteIntent.REPLACE_NON_FINAL:
                    raise DiscardedWorkRefused(
                        f"fleet persist refused for game {game_id} perspective {perspective} "
                        f"player {player_id} turn {turn_number}: "
                        "the stored ledger is ensure-final"
                    )
                stored_generation = _ledger_evidence_generation(evidence_generation, mark)
                to_store = PersistedFleetLedger(
                    ledger=persisted.ledger,
                    provenance=persisted.provenance,
                    materialization_version=FLEET_MATERIALIZATION_VERSION,
                    evidence_generation=stored_generation,
                )
                supersedes_final_ledger = _supersedes_final_ledger(
                    prior,
                    prior_was_ensure_final=prior_was_ensure_final,
                    persisted=to_store,
                )
                if supersedes_final_ledger and drop_dependent_row is not None:
                    drop_dependent_row()
                self._write_player_ledger(game_id, perspective, turn_number, player_id, to_store)
                self._remember_ledger_turn(game_id, perspective, player_id, turn_number)
                if to_store.provenance.is_final:
                    self._evidence_mark_store.advance_after_boundary_write(
                        game_id,
                        perspective,
                        player_id,
                        turn_number,
                        to_store.evidence_generation,
                    )
                if supersedes_final_ledger:
                    self._bump_turn_invalidations(game_id, perspective, player_id, (turn_number,))
                evidence_gaps = fleet_ledger_evidence_gaps(
                    to_store,
                    turn_number=turn_number,
                    mark=self.evidence_mark(game_id, perspective, player_id),
                )
            notification = (
                self._ledger_persisted_notification(
                    game_id, perspective, turn_number, player_id, persisted=to_store
                )
                if supersedes_final_ledger
                else None
            )
            notify_fleet_age_identity_if_changed(
                self._on_fleet_age_identity_changed,
                game_id=game_id,
                perspective=perspective,
                turn=turn_number,
                player_id=player_id,
                prior=prior,
                current=to_store,
            )
            if defer_ledger_persisted_notification:
                return PutLedgerResult(
                    stored=to_store,
                    evidence_gaps=evidence_gaps,
                    deferred_notification=notification,
                )
            if notification is not None:
                notification()
            return PutLedgerResult(stored=to_store, evidence_gaps=evidence_gaps)

    def has_ledger(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> bool:
        """Return whether a usable fleet ledger is stored for this player scope.

        Like ``get_ledger``, a call may delete a stale-version file and bump the
        in-memory invalidation epoch.
        """
        return self.get_ledger_metadata(game_id, perspective, turn_number, player_id) is not None

    def ledger_is_ensure_final(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
        persisted: PersistedLedgerMetadata,
    ) -> bool:
        return fleet_ledger_is_ensure_final(
            persisted,
            turn_number=turn_number,
            mark=self.evidence_mark(game_id, perspective, player_id),
        )

    def has_final_ledger(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> bool:
        """Return whether the stored ledger is ensure-final, without reading its records.

        Like ``get_ledger``, a call may delete a stale-version file and bump the
        in-memory invalidation epoch.
        """
        stored = self.get_ledger_metadata(game_id, perspective, turn_number, player_id)
        if stored is None:
            return False
        return self.ledger_is_ensure_final(
            game_id,
            perspective,
            turn_number,
            player_id,
            stored,
        )

    def delete_player_ledgers(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turns: Iterable[int],
    ) -> DeletedLedgers:
        """Delete one player's ledgers at ``turns`` and bump its epochs in one hold.

        One generation-lock hold deletes the files, bumps the player epoch and
        bumps each named turn's generation, whether or not that turn had a file.
        A fleet write for this player that carries an earlier player epoch is
        then refused at ``put_ledger``, so no write built before the delete
        lands after it. The fleet-age removal notification is returned deferred.
        """
        named_turns = frozenset(turns)
        with self._generation_lock:
            removed = self.unlink_player_ledgers(game_id, perspective, player_id, named_turns)
            self.bump_player_and_turn_invalidations(game_id, perspective, player_id, named_turns)
        return DeletedLedgers(
            turns=removed,
            deferred_notification=self._ledgers_removed_notification(
                game_id, perspective, player_id, removed
            ),
        )

    def reopen_player_ledgers(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        affected: RerunAffectedTurns,
    ) -> DeletedLedgers:
        """Delete one player's ledgers at the ``affected`` turns, so they are built again.

        One generation-lock hold reopens the mark, lists the stored turns and
        deletes through ``delete_player_ledgers``. The mark goes first because a
        missing ledger before its ``appliesFromTurn`` can read as the end of the
        chain, not as one to build. The listing is in the hold so that a ledger
        saved just before it goes too.
        """
        with self._generation_lock:
            if affected.mark_reopens_from is not None:
                self._evidence_mark_store.reopen_from(
                    game_id, perspective, player_id, affected.mark_reopens_from
                )
            stored_turns = self._iter_stored_turns_from(game_id, perspective, affected.first)
            return self.delete_player_ledgers(
                game_id,
                perspective,
                player_id,
                [turn for turn in stored_turns if affected.includes(turn)],
            )

    def unlink_player_ledgers(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turns: Iterable[int],
    ) -> frozenset[int]:
        """Delete one player's ledger files at ``turns``. Return the turns that had one.

        Each file removed is recorded as an evidence loss, so a delete that fails
        partway has recorded the ones before it. No epoch moves and nothing is
        notified. This is the path for a process that holds no in-memory fleet
        state, such as the clear script.
        """
        removed: set[int] = set()
        for turn_number in turns:
            if self._unlink_player_ledger(game_id, perspective, turn_number, player_id):
                self.evidence_losses.record((game_id, perspective, player_id))
                removed.add(turn_number)
            self._forget_ledger_turn(game_id, perspective, player_id, turn_number)
        return frozenset(removed)

    def _ledgers_removed_notification(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turns: frozenset[int],
    ) -> DeferredNotification | None:
        """One fleet-age removal per deleted turn; None with nothing to send."""
        callback = self._on_fleet_age_identity_changed
        if callback is None or not turns:
            return None

        def notify() -> None:
            for turn_number in sorted(turns):
                notify_fleet_age_identity_removed(
                    callback,
                    game_id=game_id,
                    perspective=perspective,
                    turn=turn_number,
                    player_id=player_id,
                )

        return notify

    def list_ledger_player_ids(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> list[int]:
        return self._list_player_ids(game_id, perspective, turn_number)

    def get_snapshot(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> FleetTurnSnapshot | None:
        player_ids = self.list_ledger_player_ids(game_id, perspective, turn_number)
        players = []
        for player_id in player_ids:
            persisted = self.get_ledger(game_id, perspective, turn_number, player_id)
            if persisted is not None:
                players.append(persisted.ledger)
        if not players:
            return None
        return FleetTurnSnapshot(
            analytic_id=ANALYTIC_ID,
            game_id=game_id,
            perspective=perspective,
            turn=turn_number,
            materialization_version=FLEET_MATERIALIZATION_VERSION,
            players=players,
        )

    def backfill_earlier_turns_enabled(self, game_id: int) -> bool:
        """Read Backfill earlier turns through the storage this service holds."""
        return BACKFILL_EARLIER_TURNS.read(self._storage, game_id)

    def evidence_mark(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
    ) -> FleetEvidenceMark:
        """The stored mark, or the mark assumed in this context while none is stored."""
        return self._evidence_mark_store.get(game_id, perspective, player_id)

    def assuming_evidence_mark(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        mark: FleetEvidenceMark,
    ) -> AbstractContextManager[None]:
        """Read ``mark`` for this player in the calling context while no mark is stored."""
        return self._evidence_mark_store.assuming(game_id, perspective, player_id, mark)

    def stored_evidence_mark(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
    ) -> FleetEvidenceMark:
        """The stored mark, ignoring any mark assumed in this context."""
        return self._evidence_mark_store.stored(game_id, perspective, player_id)

    def replace_evidence_mark_if_unchanged(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        *,
        expected: FleetEvidenceMark,
        updated: FleetEvidenceMark,
    ) -> bool:
        """Store ``updated`` if the stored mark is still ``expected``; return whether it did."""
        return self._evidence_mark_store.replace_if_unchanged(
            game_id, perspective, player_id, expected=expected, updated=updated
        )

    def player_invalidation_generation(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
    ) -> int:
        """Return the player-scoped epoch used by fleet compute and gap-fill."""
        with self._generation_lock:
            return self._invalidation_generation.get((game_id, perspective, player_id), 0)

    def turn_invalidation_generation(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turn: int,
    ) -> int:
        """Return the turn-scoped epoch that scores@N reads for prior fleet@(N-1)."""
        with self.held_turn_generation(game_id, perspective, player_id, turn) as generation:
            return generation

    @contextmanager
    def held_turn_generation(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turn: int,
    ) -> Iterator[int]:
        """Yield one turn's epoch and keep it current for the block.

        No bump of that turn's epoch lands inside the block. The contract is
        scoped to this key even though the lock behind it is service-wide.
        Inside the block the caller does storage I/O only: it takes no other
        lock (orchestrator, scheduler, mask), does no Planets.nu I/O and runs
        no callbacks, so the generation lock stays a leaf.
        """
        with self._generation_lock:
            yield self._turn_invalidation_generation.get(
                (game_id, perspective, player_id, turn),
                0,
            )

    def stored_ledger_turns_from(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> dict[int, frozenset[int]]:
        """Each player's stored ledger turns at or after ``turn_number``, by player id."""
        turns_by_player: dict[int, set[int]] = {}
        for stored_turn in self._iter_stored_turns_from(game_id, perspective, turn_number):
            for player_id in self._list_player_ids(game_id, perspective, stored_turn):
                turns_by_player.setdefault(player_id, set()).add(stored_turn)
        return {player_id: frozenset(turns) for player_id, turns in turns_by_player.items()}

    def invalidate_player_ledgers_from_turn(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
        *,
        durable: bool = False,
    ) -> set[int]:
        """Mark player P's fleet ledgers stale from ``turn_number`` without file walks.

        Always bumps the in-memory epoch so in-flight fleet work for P aborts.
        When ``durable`` is true, the evidence mark and the player epoch publish
        in this same generation-lock hold. Ledger files stay in place. The
        returned turns are the host turn plus turns this process has already
        read or written at or after ``turn_number``, for stream wake.
        """
        with self._generation_lock:
            turns = self._known_turns_from(game_id, perspective, player_id, turn_number)
            if durable:
                self._evidence_mark_store.bump_durable(
                    game_id,
                    perspective,
                    player_id,
                    turn_number,
                )
            self.bump_player_and_turn_invalidations(
                game_id,
                perspective,
                player_id,
                turns,
            )
        return turns

    def bump_player_and_turn_invalidations(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turns: Iterable[int],
    ) -> None:
        """Bump player epoch once and each turn epoch under a single lock."""
        with self._generation_lock:
            player_key = (game_id, perspective, player_id)
            self._invalidation_generation[player_key] = (
                self._invalidation_generation.get(player_key, 0) + 1
            )
            self._bump_turn_invalidations(game_id, perspective, player_id, turns)

    def _bump_turn_invalidations(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turns: Iterable[int],
    ) -> None:
        """Bump each turn epoch under the generation lock. The player epoch is unchanged."""
        with self._generation_lock:
            for turn in turns:
                turn_key = (game_id, perspective, player_id, turn)
                self._turn_invalidation_generation[turn_key] = (
                    self._turn_invalidation_generation.get(turn_key, 0) + 1
                )

    def delete_evidence_mark(self, game_id: int, perspective: int, player_id: int) -> bool:
        """Remove one player's evidence mark. Return whether a file was deleted."""
        return self._evidence_mark_store.delete(game_id, perspective, player_id)

    def delete_evidence_marks(self, game_id: int, perspective: int) -> list[str]:
        """Remove every evidence mark for one perspective. Return deleted keys."""
        return self._evidence_mark_store.delete_all(game_id, perspective)

    def _ledger_persisted_notification(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
        *,
        persisted: PersistedFleetLedger,
    ) -> DeferredNotification | None:
        """The ensure-final notification for a superseding write; None with no listener."""
        if self._on_ledger_persisted is None:
            return None
        return partial(
            self._on_ledger_persisted,
            FleetLedgerPersistedEvent(
                game_id=game_id,
                perspective=perspective,
                fleet_turn=turn_number,
                player_id=player_id,
                materialization_version=persisted.materialization_version,
                evidence_generation=persisted.evidence_generation,
            ),
        )

    @property
    def on_ledger_persisted(self) -> OnLedgerPersistedCallback | None:
        return self._on_ledger_persisted

    @on_ledger_persisted.setter
    def on_ledger_persisted(self, callback: OnLedgerPersistedCallback | None) -> None:
        self._on_ledger_persisted = callback

    @property
    def plan_dependent_row_drop(self) -> PlanDependentRowDrop | None:
        return self._plan_dependent_row_drop

    @plan_dependent_row_drop.setter
    def plan_dependent_row_drop(self, plan: PlanDependentRowDrop | None) -> None:
        self._plan_dependent_row_drop = plan

    @property
    def on_fleet_age_identity_changed(self) -> OnFleetAgeIdentityChangedCallback | None:
        return self._on_fleet_age_identity_changed

    @on_fleet_age_identity_changed.setter
    def on_fleet_age_identity_changed(
        self,
        callback: OnFleetAgeIdentityChangedCallback | None,
    ) -> None:
        self._on_fleet_age_identity_changed = callback

    def _usable_or_deleted[StoredT: PersistedLedgerMetadata](
        self,
        stored: StoredT | None,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> StoredT | None:
        """``stored`` when its materialization version is current, else None.

        The file of a stale version is deleted, which bumps the player and turn
        invalidation epochs.
        """
        if stored is None:
            return None
        if not is_current_fleet_materialization_version(stored.materialization_version):
            self._unlink_player_ledger(game_id, perspective, turn_number, player_id)
            self._forget_ledger_turn(game_id, perspective, player_id, turn_number)
            self.bump_player_and_turn_invalidations(
                game_id,
                perspective,
                player_id,
                (turn_number,),
            )
            return None
        self._remember_ledger_turn(game_id, perspective, player_id, turn_number)
        return stored

    def _write_player_ledger(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
        persisted: PersistedFleetLedger,
    ) -> None:
        self._storage.put(
            self.ledger_key(game_id, perspective, turn_number, player_id),
            persisted_fleet_ledger_to_json(persisted),
        )

    def _unlink_player_ledger(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> bool:
        """Remove the ledger file. Return whether a file was present."""
        return delete_if_present(
            self._storage,
            self.ledger_key(game_id, perspective, turn_number, player_id),
        )

    def _list_player_ids(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> list[int]:
        return list_int_segments(
            self._storage, self.ledger_prefix(game_id, perspective, turn_number)
        )

    def _remember_ledger_turn(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turn_number: int,
    ) -> None:
        with self._generation_lock:
            turns = self._known_ledger_turns.setdefault((game_id, perspective, player_id), set())
            turns.add(turn_number)

    def _forget_ledger_turn(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turn_number: int,
    ) -> None:
        with self._generation_lock:
            turns = self._known_ledger_turns.get((game_id, perspective, player_id))
            if turns is not None:
                turns.discard(turn_number)

    def _known_turns_from(
        self,
        game_id: int,
        perspective: int,
        player_id: int,
        turn_number: int,
    ) -> set[int]:
        with self._generation_lock:
            known = self._known_ledger_turns.get((game_id, perspective, player_id), set())
            turns = {stored for stored in known if stored >= turn_number}
        turns.add(turn_number)
        return turns

    def _iter_stored_turns_from(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> Iterator[int]:
        """Yield stored turn numbers at or after ``turn_number``."""

        for stored_turn in self._stored_turn_numbers(game_id, perspective):
            if stored_turn >= turn_number:
                yield stored_turn

    def _stored_turn_numbers(self, game_id: int, perspective: int) -> list[int]:
        """The raw storage listing, which keeps a superseded pre-host turn N.

        Analytics stored at N therefore stay reachable for deletion.
        """
        return list_int_segments(self._storage, perspective_turns_prefix(game_id, perspective))
