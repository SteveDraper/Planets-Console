"""Which stored usernames name a player."""

# What Planets.nu stores in place of the username of an eliminated player and of an empty slot.
_PLACEHOLDER_USERNAMES = frozenset({"dead", "open"})


def is_player_username(username: str) -> bool:
    """True when ``username`` is a real name: not blank and not a placeholder."""
    stripped = username.strip()
    return stripped != "" and stripped not in _PLACEHOLDER_USERNAMES
