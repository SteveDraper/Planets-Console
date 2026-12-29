"""Search effort levels, the limits a level gives one row, what a row records, and the hang fuse.

Effort is OR-Tools deterministic time, which does not depend on the host. The
values of each level live in ``tier_policy.yaml``, beside the tier limits they scale.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

# Wall bound for a search that will not return. Not the search allowance.
INFERENCE_SEARCH_HANG_FUSE_SECONDS = 900.0


class SearchEffortLevel(StrEnum):
    """How much effort a row's search aims to spend, in ascending order."""

    FAST = "fast"
    BALANCED = "balanced"
    THOROUGH = "thorough"

    @property
    def rank(self) -> int:
        """This level's place in ascending effort. The levels themselves compare as text."""
        return list(SearchEffortLevel).index(self)


DEFAULT_SEARCH_EFFORT_LEVEL = SearchEffortLevel.BALANCED


@dataclass(frozen=True)
class SearchEffortLimits:
    """The effort limits one level gives a row.

    ``row_allowance`` steers the whole ladder and is not a cap: tier minimums can go
    past it, and one solve can overshoot its own limit. ``tier_scale`` multiplies
    every tier's own minimum and maximum.
    """

    level: SearchEffortLevel
    row_allowance: float
    tier_scale: float


@dataclass(frozen=True)
class RowSearchEffort:
    """The level a finished row was solved at, and whether its limits cut the search off."""

    level: SearchEffortLevel
    is_cut_off: bool

    def can_gain_from(self, level: SearchEffortLevel) -> bool:
        """Whether solving the row again at ``level`` could find more than it holds."""
        return self.is_cut_off and self.level.rank < level.rank


class InferenceSearchHangFuse(RuntimeError):
    """The row's search wall hit the hang fuse. Fail the step closed."""
