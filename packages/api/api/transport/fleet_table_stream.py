"""NDJSON wire events and line encoding for fleet table materialization streams."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, TypeAlias

from api.errors import PlanetsConsoleError
from api.serialization.evidence_gaps import evidence_gaps_to_wire

if TYPE_CHECKING:
    from api.analytics.evidence_gap import EvidenceGapKind

logger = logging.getLogger(__name__)

_FLEET_TABLE_STREAM_UNEXPECTED_ERROR_DETAIL = "Internal server error"


def fleet_ledger_updated_event(
    *,
    ledger: dict[str, object],
    host_turn_evidence_gaps: frozenset[EvidenceGapKind] | None,
) -> dict[str, object]:
    """One saved ledger, shaped to the host turn.

    ``host_turn_evidence_gaps`` is the gaps of the host turn's own saved ledger,
    which replaces turn-load rows: ``replacesTurnLoad`` is true and the event
    carries ``evidenceGaps``. None is an earlier-turn leg of the walk:
    ``replacesTurnLoad`` is false and no gaps are painted.
    """
    if host_turn_evidence_gaps is None:
        return {"type": "ledger_updated", "ledger": ledger, "replacesTurnLoad": False}
    return {
        "type": "ledger_updated",
        "ledger": ledger,
        "replacesTurnLoad": True,
        "evidenceGaps": evidence_gaps_to_wire(host_turn_evidence_gaps),
    }


def fleet_ledger_roster_paint_event(
    *,
    ledger: dict[str, object],
    evidence_gaps: frozenset[EvidenceGapKind],
) -> dict[str, object]:
    """Turn-load roster from this turn's stored ledger, with that ledger's gaps.

    The table shows it until a host-turn ledger save.
    """
    return {
        "type": "roster_paint",
        "paint": "ledger",
        "ledger": ledger,
        "evidenceGaps": evidence_gaps_to_wire(evidence_gaps),
    }


def fleet_sightings_roster_paint_event(*, ledger: dict[str, object]) -> dict[str, object]:
    """Turn-load roster of this turn's sighted ships; nothing is stored, so no gaps."""
    return {"type": "roster_paint", "paint": "sightings", "ledger": ledger}


def fleet_work_accepted_event() -> dict[str, object]:
    """The orchestrator has accepted this player's fleet work."""
    return {"type": "work_accepted"}


def fleet_ledger_write_event(*, writing: bool) -> dict[str, object]:
    """This turn's ledger file is being written."""
    return {"type": "ledger_write", "writing": writing}


def fleet_record_refined_event(*, record: dict[str, object]) -> dict[str, object]:
    return {"type": "record_refined", "record": record}


def fleet_provenance_event(
    *,
    turn_evidence_at_n: bool,
    prior_ledger_at_n_minus_1: bool,
    is_final: bool,
) -> dict[str, object]:
    return {
        "type": "provenance",
        "turnEvidenceAtN": turn_evidence_at_n,
        "priorLedgerAtNMinus1": prior_ledger_at_n_minus_1,
        "isFinal": is_final,
    }


def fleet_complete_event(*, is_final: bool, summary: str) -> dict[str, object]:
    return {"type": "complete", "isFinal": is_final, "summary": summary}


def fleet_error_event(detail: str) -> dict[str, object]:
    return {"type": "error", "detail": detail}


FleetTableStreamItem: TypeAlias = dict[str, object]


def iter_fleet_table_ndjson_lines(iterator: Iterator[FleetTableStreamItem]) -> Iterator[str]:
    for item in iterator:
        yield json.dumps(item) + "\n"


def fleet_table_stream_error_detail(exc: BaseException) -> str:
    """A fleet stream failure's client detail: a package error's message, else a generic one."""
    if isinstance(exc, PlanetsConsoleError):
        return str(exc) or _FLEET_TABLE_STREAM_UNEXPECTED_ERROR_DETAIL
    return _FLEET_TABLE_STREAM_UNEXPECTED_ERROR_DETAIL


def stream_fleet_table_ndjson(
    stream_iterator: Callable[[], Iterator[FleetTableStreamItem]],
) -> Iterator[str]:
    """Run a fleet table event iterator and yield NDJSON lines."""
    try:
        yield from iter_fleet_table_ndjson_lines(stream_iterator())
    except Exception as exc:
        if not isinstance(exc, PlanetsConsoleError):
            logger.exception("Fleet table NDJSON stream failed")
        yield json.dumps(fleet_error_event(fleet_table_stream_error_detail(exc))) + "\n"
