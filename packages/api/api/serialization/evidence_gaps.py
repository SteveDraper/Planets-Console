"""Wire codec for a set of evidence gap kinds.

Stream events and fleet orchestrator result wires carry gaps as a JSON list of
``EvidenceGapKind`` values in declaration order.
"""

from __future__ import annotations

from api.analytics.evidence_gap import EvidenceGapKind
from api.exceptions import ValidationError


def evidence_gaps_to_wire(gaps: frozenset[EvidenceGapKind]) -> list[str]:
    """The gap kinds as wire strings, in ``EvidenceGapKind`` declaration order."""
    return [kind.value for kind in EvidenceGapKind if kind in gaps]


def evidence_gaps_from_wire(raw: object) -> frozenset[EvidenceGapKind]:
    """Decode a wire list of gap kinds. Anything else, or an unknown kind, is invalid."""
    if not isinstance(raw, list):
        raise ValidationError("evidence gaps must be a list")
    gaps: set[EvidenceGapKind] = set()
    for value in raw:
        if not isinstance(value, str):
            raise ValidationError("evidence gap kind must be a string")
        try:
            gaps.add(EvidenceGapKind(value))
        except ValueError as exc:
            raise ValidationError(f"unknown evidence gap kind {value!r}") from exc
    return frozenset(gaps)
