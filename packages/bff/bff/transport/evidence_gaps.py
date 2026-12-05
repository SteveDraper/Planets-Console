"""BFF wire vocabulary for the evidence a stored analytic artefact lacks."""

from __future__ import annotations

from typing import Literal

# The Core ``EvidenceGapKind`` values; a parity test pins Core, BFF and the frontend schema.
EvidenceGapKindWire = Literal[
    "fleet_history_behind_mark",
    "this_turn_scoreboard",
    "prior_fleet_incomplete",
]

__all__ = ["EvidenceGapKindWire"]
