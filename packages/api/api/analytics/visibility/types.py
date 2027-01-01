"""Visibility analytic domain types."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from api.analytics.visibility.constants import ANALYTIC_ID, HISTORY_ANALYTIC_ID
from api.concepts.map_region_coverage import HybridCoverage
from api.concepts.visibility_coverage import VISIBILITY_REGION_SPECS, VisibilityRegionKind


@dataclass(frozen=True)
class SavedCoverageType:
    """One type of saved coverage document, one document per turn.

    ``analytic_id`` names the analytic that saves it, ``region_kinds`` the kinds
    every document holds, and ``overlay_kind_suffix`` what its map overlays add to
    the kind, so that overlays of two types of the same kind can be told apart.
    """

    analytic_id: str
    region_kinds: tuple[VisibilityRegionKind, ...]
    overlay_kind_suffix: str = ""


SINGLE_TURN_COVERAGE = SavedCoverageType(
    analytic_id=ANALYTIC_ID,
    region_kinds=tuple(VisibilityRegionKind),
)

# What was covered on any turn from the start of the chain through the document's turn.
CUMULATIVE_COVERAGE = SavedCoverageType(
    analytic_id=HISTORY_ANALYTIC_ID,
    region_kinds=tuple(spec.kind for spec in VISIBILITY_REGION_SPECS if spec.is_cumulative_capable),
    overlay_kind_suffix="-cumulative",
)


@dataclass(frozen=True)
class TurnCoverage:
    """Coverage geometry per region kind at one host turn, without style.

    It holds exactly the kinds of its ``SavedCoverageType``. A kind that covers
    nothing has an empty ``HybridCoverage``.
    """

    turn: int
    coverages: Mapping[VisibilityRegionKind, HybridCoverage]
