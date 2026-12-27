"""Which stored usernames count as a real player name."""

import pytest
from api.concepts.player_usernames import is_player_username


# The SPA applies the same rule; `playerNames.test.ts` holds the same cases.
@pytest.mark.parametrize(
    ("username", "is_real_name"),
    [
        ("Fred", True),
        (" Fred ", True),
        ("Dead", True),
        ("deadeye", True),
        ("dead", False),
        (" dead ", False),
        ("open", False),
        ("", False),
        ("  ", False),
    ],
)
def test_is_player_username(username, is_real_name):
    assert is_player_username(username) is is_real_name
