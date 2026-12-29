"""Codec for a stored search effort level."""

from api.exceptions import ValidationError
from api.models.search_effort_level import SearchEffortLevel


def search_effort_level_from_json(raw: object, label: str) -> SearchEffortLevel:
    """Return the level ``raw`` names; the ``ValidationError`` for any other calls it ``label``."""
    try:
        return SearchEffortLevel(raw)
    except ValueError as error:
        raise ValidationError(f"{label} is not a search effort level: {raw!r}") from error
