"""How much effort a build-inference search aims to spend on one scoreboard row."""

from enum import StrEnum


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
