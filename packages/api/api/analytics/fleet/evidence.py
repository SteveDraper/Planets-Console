"""A stored fleet ledger's evidence gaps, and ensure-final derived from them.

A ledger is ensure-final when its materialization version is current and it
has no evidence gap. The gaps come from its provenance and from
``FleetEvidenceMark.is_on_mark``.
"""

from __future__ import annotations

from api.analytics.evidence_gap import EvidenceGapKind
from api.analytics.fleet.serialization import is_current_fleet_materialization_version
from api.analytics.fleet.types import FleetEvidenceMark, PersistedLedgerMetadata


def fleet_ledger_evidence_gaps(
    persisted: PersistedLedgerMetadata,
    *,
    turn_number: int,
    mark: FleetEvidenceMark,
) -> frozenset[EvidenceGapKind]:
    """The evidence a stored ledger at ``turn_number`` lacks under ``mark``.

    A ledger for a player eliminated on this turn claims neither provenance
    flag, so only the mark check applies to it. Otherwise each open
    provenance flag is a gap: no turn evidence is ``this_turn_scoreboard``, no
    prior ledger is ``prior_fleet_incomplete``. ``fleet_history_behind_mark``
    is a ledger off the mark, except while ``this_turn_scoreboard`` holds:
    that approximate ledger's generation is the off-mode merge placeholder,
    and its scoreboard is what it is missing.

    The materialization version is not a gap: a stale-version file is
    deleted on read, and it is never ensure-final.
    """
    is_on_mark = mark.is_on_mark(turn_number, persisted.evidence_generation)
    provenance = persisted.provenance
    if provenance.eliminated_at_turn:
        return frozenset() if is_on_mark else frozenset({EvidenceGapKind.FLEET_HISTORY_BEHIND_MARK})
    gaps: set[EvidenceGapKind] = set()
    if not provenance.turn_evidence_at_n:
        gaps.add(EvidenceGapKind.THIS_TURN_SCOREBOARD)
    elif not is_on_mark:
        gaps.add(EvidenceGapKind.FLEET_HISTORY_BEHIND_MARK)
    if not provenance.prior_ledger_at_n_minus_1:
        gaps.add(EvidenceGapKind.PRIOR_FLEET_INCOMPLETE)
    return frozenset(gaps)


def fleet_ledger_is_ensure_final(
    persisted: PersistedLedgerMetadata,
    *,
    turn_number: int,
    mark: FleetEvidenceMark,
) -> bool:
    """Whether a stored ledger may satisfy ensure for this turn.

    Its materialization version is current and it has no evidence gap
    (``fleet_ledger_evidence_gaps``). A turn before the mark's
    ``appliesFromTurn`` stays final whatever its generation: a later host
    turn's evidence bump must not rebuild it or re-invalidate a ledger the
    scores cascade just closed.
    """
    return is_current_fleet_materialization_version(
        persisted.materialization_version
    ) and not fleet_ledger_evidence_gaps(persisted, turn_number=turn_number, mark=mark)
