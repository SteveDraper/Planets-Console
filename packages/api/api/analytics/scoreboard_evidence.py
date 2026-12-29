"""Scoreboard evidence generation compared with the fleet evidence mark.

Write stamps, a stored row's evidence gaps, and paint annotation live here.
A row at turn T reads fleet at its prior chain turn
(``prior_chain_turn(settings, T)``), so its gaps are the mark check of its
stamp at that turn plus a prior fleet that is missing or not ensure-final.

The stamped integer comes from fleet persistence ``evidence_mark``. None
means fleet is not on the context: a row being written is left unchanged,
and a stored row's paint has no gaps.
Zero is a real mark. A stored row whose generation field is missing compares
as 0. No stored row stays unmarked.

Every ``complete`` and ``stored_row`` paint of a stored row carries its gaps
(``annotate_scoreboard_paint``): replay, admission and live completes alike.
Live completes are painted after any persist has written the row.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from api.analytics.evidence_gap import EvidenceGapKind
from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.evidence import fleet_ledger_is_ensure_final
from api.analytics.fleet.injected_services import lookup_fleet_compute_services
from api.analytics.fleet.types import FleetEvidenceMark, PersistedLedgerMetadata
from api.analytics.military_score_inference.inference_api_payload import (
    INFERENCE_ADMISSION_SKIP_STATUSES,
)
from api.concepts.accelerated_scoreboard import prior_chain_turn
from api.models.game import GameSettings
from api.serialization.evidence_gaps import evidence_gaps_to_wire
from api.serialization.inference_row_persistence import wire_complete_from_persisted_row
from api.transport.inference_stream import inference_stored_row_event

if TYPE_CHECKING:
    from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
    from api.serialization.inference_row_persistence import PersistedInferenceRow


class ScoreboardRowStore(Protocol):
    """Persistence surface this module reads: one stored scoreboard row."""

    def get_row(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
    ) -> PersistedInferenceRow | None: ...


# ``stored_row`` is not a multiplex terminal; ``complete`` is.
_EVIDENCE_EVENT_TYPES = frozenset({"complete", "stored_row"})


def stamp_scoreboard_row_for_context(
    row: PersistedInferenceRow,
    query_context: AnalyticQueryContext | None,
    *,
    game_id: int,
    perspective: int,
    player_id: int,
) -> PersistedInferenceRow:
    """Stamp the current fleet mark onto a scoreboard row being written.

    ``None`` leaves the row unchanged. Zero is stored as generation 0.
    """
    evidence_mark = _evidence_mark_for_player(
        query_context,
        game_id=game_id,
        perspective=perspective,
        player_id=player_id,
    )
    if evidence_mark is None:
        return row
    return replace(row, evidence_generation=evidence_mark)


def prior_fleet_is_incomplete(
    prior_ledger: PersistedLedgerMetadata | None,
    *,
    prior_turn: int,
    mark: FleetEvidenceMark,
) -> bool:
    """Whether a row's prior fleet at ``prior_turn`` is missing or not ensure-final.

    A final prior behind the mark is not ensure-final, so it is incomplete.
    The row's gaps and whether the row awaits its walk both read this.
    """
    return prior_ledger is None or not fleet_ledger_is_ensure_final(
        prior_ledger, turn_number=prior_turn, mark=mark
    )


def scoreboard_row_evidence_gaps(
    row_generation: int,
    *,
    is_skip: bool,
    turn_number: int,
    settings: GameSettings,
    mark: FleetEvidenceMark | None,
    prior_ledger: PersistedLedgerMetadata | None,
) -> frozenset[EvidenceGapKind]:
    """The evidence a stored scoreboard row at ``turn_number`` lacks.

    No gaps for a skip row, without a fleet mark (fleet is not on the
    context), and for a row with no prior chain turn, which reads no fleet.
    Otherwise
    ``fleet_history_behind_mark`` when ``row_generation`` is off the mark at
    the prior turn, and ``prior_fleet_incomplete`` when ``prior_ledger``, the
    stored fleet at that turn, is missing or not ensure-final.
    """
    if is_skip or mark is None:
        return frozenset()
    prior_turn = prior_chain_turn(settings, turn_number)
    if prior_turn is None:
        return frozenset()
    gaps: set[EvidenceGapKind] = set()
    if not mark.is_on_mark(prior_turn, row_generation):
        gaps.add(EvidenceGapKind.FLEET_HISTORY_BEHIND_MARK)
    if prior_fleet_is_incomplete(prior_ledger, prior_turn=prior_turn, mark=mark):
        gaps.add(EvidenceGapKind.PRIOR_FLEET_INCOMPLETE)
    return frozenset(gaps)


def annotate_scoreboard_paint(
    event: dict[str, object],
    *,
    persistence: ScoreboardRowStore | None,
    query_context: AnalyticQueryContext | None,
    game_id: int,
    perspective: int,
    settings: GameSettings,
    player_id: int,
) -> dict[str, object]:
    """Put the stored row's evidence gaps on one scoreboard paint at ``settings.turn``.

    ``complete`` and ``stored_row`` carry ``evidenceGaps`` exactly when a row
    is stored. Other event types are unchanged. No stored row leaves the event
    unmarked, so a skip with no scoreboard file stays the dash alone. The gaps
    are ``scoreboard_row_evidence_gaps`` of the stored generation (missing or
    non-int is 0), with ``is_skip`` read from the painted status.

    The prior fleet is read with ``peek_ledger_metadata``, which has no side
    effect: live completes are painted under the scores stream lock, usually on an
    outcome listener. Live durable completes call this after persist has
    written the row, so the generation is the integer that write stored.
    """
    if event.get("type") not in _EVIDENCE_EVENT_TYPES:
        return event
    turn = settings.turn
    stored = _stored_row(persistence, game_id, perspective, turn, player_id)
    if stored is None:
        return event
    # JSON true is a bool, and bool is an int. That is not a generation.
    generation = stored.evidence_generation
    if isinstance(generation, bool) or not isinstance(generation, int):
        generation = 0
    fleet = _fleet_persistence(query_context)
    mark = None if fleet is None else fleet.evidence_mark(game_id, perspective, player_id)
    prior_turn = prior_chain_turn(settings, turn)
    prior_ledger = (
        None
        if fleet is None or prior_turn is None
        else fleet.peek_ledger_metadata(game_id, perspective, prior_turn, player_id)
    )
    gaps = scoreboard_row_evidence_gaps(
        generation,
        is_skip=event.get("status") in INFERENCE_ADMISSION_SKIP_STATUSES,
        turn_number=turn,
        settings=settings,
        mark=mark,
        prior_ledger=prior_ledger,
    )
    return {**event, "evidenceGaps": evidence_gaps_to_wire(gaps)}


def stored_scoreboard_complete_event(
    *,
    persistence: ScoreboardRowStore | None,
    query_context: AnalyticQueryContext | None,
    game_id: int,
    perspective: int,
    settings: GameSettings,
    player_id: int,
) -> dict[str, object] | None:
    """Terminal paint of the row stored at ``settings.turn``, or None when nothing is stored."""
    stored = _stored_row(persistence, game_id, perspective, settings.turn, player_id)
    if stored is None:
        return None
    return annotate_scoreboard_paint(
        wire_complete_from_persisted_row(stored),
        persistence=persistence,
        query_context=query_context,
        game_id=game_id,
        perspective=perspective,
        settings=settings,
        player_id=player_id,
    )


def stored_scoreboard_prelude_event(
    *,
    persistence: ScoreboardRowStore | None,
    query_context: AnalyticQueryContext | None,
    game_id: int,
    perspective: int,
    settings: GameSettings,
    player_id: int,
) -> dict[str, object] | None:
    """Non-terminal paint of the row stored at ``settings.turn``, or None when nothing is stored.

    The scheduled run stays open; accept follows.
    """
    painted = stored_scoreboard_complete_event(
        persistence=persistence,
        query_context=query_context,
        game_id=game_id,
        perspective=perspective,
        settings=settings,
        player_id=player_id,
    )
    return None if painted is None else inference_stored_row_event(painted)


def _fleet_persistence(
    ctx: AnalyticQueryContext | None,
) -> FleetSnapshotPersistenceService | None:
    """Fleet persistence on this context, or None when fleet is not on it."""
    if ctx is None:
        return None
    services = lookup_fleet_compute_services(ctx)
    if services is None:
        return None
    return services.persistence


def _evidence_mark_for_player(
    ctx: AnalyticQueryContext | None,
    *,
    game_id: int,
    perspective: int,
    player_id: int,
) -> int | None:
    """Current fleet evidence generation, or None when fleet is not on this context."""
    fleet = _fleet_persistence(ctx)
    if fleet is None:
        return None
    return fleet.evidence_mark(game_id, perspective, player_id).evidence_generation


def _stored_row(
    persistence: ScoreboardRowStore | None,
    game_id: int,
    perspective: int,
    turn: int,
    player_id: int,
) -> PersistedInferenceRow | None:
    if persistence is None:
        return None
    return persistence.get_row(game_id, perspective, turn, player_id)
