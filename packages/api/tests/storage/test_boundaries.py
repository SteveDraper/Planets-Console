"""Unit tests for breakpoint registry helpers."""

from pathlib import Path

import pytest
from api.errors import ValidationError
from api.storage.boundaries import (
    BACKFILL_EARLIER_TURNS_PATTERN,
    BREAKPOINT_PATTERNS,
    FLEET_LEDGER_PATTERN,
    SCORES_INFERENCE_ROW_PATTERN,
    SEARCH_EFFORT_LEVEL_PATTERN,
    document_relpath,
    is_navigable_prefix,
    is_registered_path,
    is_rehome_candidate,
    rehome_source_patterns,
    resolve_breakpoint,
)


def test_resolve_breakpoint_game_info():
    bp, suffix = resolve_breakpoint("games/628580/info")
    assert bp == "games/628580/info"
    assert suffix is None


@pytest.mark.parametrize(
    ("path", "pattern"),
    [
        ("games/628580/backfill-earlier-turns", BACKFILL_EARLIER_TURNS_PATTERN),
        ("games/628580/search-effort-level", SEARCH_EFFORT_LEVEL_PATTERN),
    ],
)
def test_a_per_game_setting_is_its_own_document(path, pattern):
    assert resolve_breakpoint(path) == (path, None)
    assert rehome_source_patterns(pattern, BREAKPOINT_PATTERNS) == ()


def test_resolve_breakpoint_nested_in_document():
    bp, suffix = resolve_breakpoint("games/628580/info/settings")
    assert bp == "games/628580/info"
    assert suffix == "settings"


def test_resolve_breakpoint_turn():
    bp, suffix = resolve_breakpoint("games/628580/1/turns/111")
    assert bp == "games/628580/1/turns/111"
    assert suffix is None


def test_resolve_breakpoint_league_team():
    bp, suffix = resolve_breakpoint("league-teams/76")
    assert bp == "league-teams/76"
    assert suffix is None


def test_resolve_breakpoint_credentials():
    bp, suffix = resolve_breakpoint("credentials/accounts/alice/api_key")
    assert bp == "credentials/accounts/alice"
    assert suffix == "api_key"


def test_resolve_breakpoint_game_global_analytic_persistence():
    bp, suffix = resolve_breakpoint("games/628580/analytics/scores/inference_hull_catalog_masks/5")
    assert bp == "games/628580/analytics/scores"
    assert suffix == "inference_hull_catalog_masks/5"


def test_resolve_breakpoint_perspective_analytic_persistence():
    bp, suffix = resolve_breakpoint("games/628580/1/analytics/homeworld-locator/evidence")
    assert bp == "games/628580/1/analytics/homeworld-locator"
    assert suffix == "evidence"


def test_resolve_breakpoint_turn_scoped_scores_inference_row():
    path = "games/628580/1/turns/111/analytics/scores/inference_rows/8"
    bp, suffix = resolve_breakpoint(path)
    assert bp == path
    assert suffix is None


def test_resolve_breakpoint_turn_scoped_fleet_snapshot():
    bp, suffix = resolve_breakpoint("games/628580/1/turns/111/analytics/fleet")
    assert bp == "games/628580/1/turns/111/analytics/fleet"
    assert suffix is None


def test_resolve_breakpoint_turn_scoped_fleet_player_ledger():
    bp, suffix = resolve_breakpoint("games/628580/1/turns/111/analytics/fleet/8")
    assert bp == "games/628580/1/turns/111/analytics/fleet/8"
    assert suffix is None


def test_resolve_breakpoint_fleet_evidence_mark():
    bp, suffix = resolve_breakpoint("games/628580/1/analytics/fleet-evidence/8")
    assert bp == "games/628580/1/analytics/fleet-evidence/8"
    assert suffix is None


def test_resolve_breakpoint_unregistered_raises():
    with pytest.raises(ValidationError, match="Unregistered"):
        resolve_breakpoint("unknown/path")


def test_document_relpath():
    assert document_relpath("games/628580/info") == Path("games/628580/info.json")


def test_is_navigable_prefix():
    assert is_navigable_prefix("")
    assert is_navigable_prefix("games")
    assert is_navigable_prefix("games/628580")
    assert not is_navigable_prefix("unknown")


def test_is_registered_path():
    assert is_registered_path("games/628580/info")
    assert not is_registered_path("games/628580")


@pytest.mark.parametrize(
    "path",
    [
        "games/../info",
        "games/628580/../info",
        "games/foo/../../credentials/accounts/alice",
        "games/628580/1/turns/111/../../../info",
        "games\\628580\\info",
        "games//628580/info",
        "games/./info",
    ],
)
def test_resolve_breakpoint_rejects_unsafe_segments(path: str):
    with pytest.raises(ValidationError):
        resolve_breakpoint(path)


@pytest.mark.parametrize(
    "path",
    [
        "games/..",
        "games/../info",
        "games\\628580",
        "games//628580",
    ],
)
def test_is_navigable_prefix_rejects_unsafe_segments(path: str):
    with pytest.raises(ValidationError):
        is_navigable_prefix(path)


def test_is_registered_path_rejects_unsafe_segments():
    assert not is_registered_path("games/../info")


_ANALYTICS_PATTERN = ("games", "*", "*", "turns", "*", "analytics", "*")


def test_rehome_source_is_the_longest_registered_prefix():
    assert rehome_source_patterns(SCORES_INFERENCE_ROW_PATTERN, BREAKPOINT_PATTERNS) == (
        _ANALYTICS_PATTERN,
    )
    assert rehome_source_patterns(FLEET_LEDGER_PATTERN, BREAKPOINT_PATTERNS) == (
        _ANALYTICS_PATTERN,
    )


def test_rehome_candidate_excludes_ancestors_and_siblings():
    scores_sources = rehome_source_patterns(SCORES_INFERENCE_ROW_PATTERN, BREAKPOINT_PATTERNS)
    scores_parent = "games/7/1/turns/3/analytics/scores"
    assert is_rehome_candidate(scores_parent, SCORES_INFERENCE_ROW_PATTERN, scores_sources)
    assert not is_rehome_candidate(
        "games/7/1/turns/9", SCORES_INFERENCE_ROW_PATTERN, scores_sources
    )
    assert not is_rehome_candidate(
        "games/7/1/turns/3/analytics/fleet",
        SCORES_INFERENCE_ROW_PATTERN,
        scores_sources,
    )
    assert not is_rehome_candidate(
        f"{scores_parent}/inference_rows/4",
        SCORES_INFERENCE_ROW_PATTERN,
        scores_sources,
    )
    assert not is_rehome_candidate("games/7/info", SCORES_INFERENCE_ROW_PATTERN, scores_sources)
    assert not is_rehome_candidate(
        "meta/storage-version",
        SCORES_INFERENCE_ROW_PATTERN,
        scores_sources,
    )

    fleet_sources = rehome_source_patterns(FLEET_LEDGER_PATTERN, BREAKPOINT_PATTERNS)
    assert is_rehome_candidate(
        "games/1/1/turns/3/analytics/fleet",
        FLEET_LEDGER_PATTERN,
        fleet_sources,
    )
    assert not is_rehome_candidate("games/1/1/turns/3", FLEET_LEDGER_PATTERN, fleet_sources)
    assert not is_rehome_candidate(
        "games/1/1/turns/3/analytics/scores",
        FLEET_LEDGER_PATTERN,
        fleet_sources,
    )
