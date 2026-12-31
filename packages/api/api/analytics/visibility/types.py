"""Visibility analytic domain types."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from api.concepts.map_region_coverage import HybridCoverage
from api.concepts.visibility_coverage import VisibilityRegionKind


@dataclass(frozen=True)
class TurnCoverage:
    """Coverage geometry of every region kind at one host turn, without style.

    A kind that covers nothing has an empty ``HybridCoverage``.
    """

    turn: int
    coverages: Mapping[VisibilityRegionKind, HybridCoverage]
