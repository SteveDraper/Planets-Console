"""Tests for the parts of :mod:`user_guide_capture` that need no browser."""

from __future__ import annotations

from pathlib import Path

import pytest
from user_guide_capture import (
    CaptureError,
    MapView,
    load_shot_plan,
    map_point_offset,
    select_shots,
)

HEADER = "game: 683364\nviewport: [1440, 900]\nshots:\n"


def _plan_file(tmp_path: Path, shots: str) -> Path:
    path = tmp_path / "shots.yml"
    path.write_text(HEADER + shots, encoding="utf-8")
    return path


def test_checked_in_shot_list_is_valid() -> None:
    assert load_shot_plan().shots


def test_reads_shot_with_defaults(tmp_path: Path) -> None:
    path = _plan_file(
        tmp_path,
        "  - name: fleet-map\n"
        "    turn: 8\n"
        "    analytics: [Fleet]\n"
        "    view: {zoom: 2, center: [2000, 1500]}\n"
        "    steps:\n"
        "      - expand: Fleet player visibility\n",
    )

    (shot,) = load_shot_plan(path).shots

    assert shot.mode == "map"
    assert shot.crop == "window"
    assert shot.backfill is True
    assert shot.view == MapView(zoom=2, center=(2000, 1500))
    assert shot.steps == (("expand", "Fleet player visibility"),)


@pytest.mark.parametrize(
    ("shots", "message"),
    [
        ("  - name: Bad Name\n", "lower-case"),
        ("  - {name: a, mode: chart}\n", "mode must be"),
        ("  - {name: a, zoom: 2}\n", "unknown keys"),
        ("  - {name: a, crop: [1, 2]}\n", "crop is"),
        ("  - {name: a, steps: [{dance: x}]}\n", "unknown step"),
        ("  - {name: a}\n  - {name: a}\n", "repeated shot names"),
    ],
)
def test_rejects_invalid_shots(tmp_path: Path, shots: str, message: str) -> None:
    with pytest.raises(CaptureError, match=message):
        load_shot_plan(_plan_file(tmp_path, shots))


def test_selects_named_shots_in_plan_order(tmp_path: Path) -> None:
    plan = load_shot_plan(_plan_file(tmp_path, "  - name: a\n  - name: b\n  - name: c\n"))

    assert [shot.name for shot in select_shots(plan, ["c", "a"])] == ["a", "c"]
    assert select_shots(plan, []) == plan.shots
    with pytest.raises(CaptureError, match="no such shot: d"):
        select_shots(plan, ["d"])


def test_map_point_offset_flips_the_vertical_axis() -> None:
    transform = "translate(100px, 5000px) scale(2)"

    assert map_point_offset(transform, 10, 20) == (121, 4959)
