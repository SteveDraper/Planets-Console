"""Tests for :mod:`user_guide_check`."""

from __future__ import annotations

from pathlib import Path

from user_guide_check import analytic_page_name, analytic_page_problems, image_problems


def _write(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_page_name_follows_the_sidebar_name() -> None:
    assert analytic_page_name("Homeworld locator") == "homeworld-locator.md"


def test_reports_missing_and_leftover_analytic_pages(tmp_path: Path) -> None:
    _write(tmp_path / "scores.md")
    _write(tmp_path / "retired.md")

    problems = analytic_page_problems(["Scores", "Fleet"], tmp_path)

    assert problems == [
        "no page for the Fleet analytic: expected analytics/fleet.md",
        "analytics/retired.md does not match any analytic in the catalog",
    ]


def test_complete_guide_has_no_image_problems(tmp_path: Path) -> None:
    _write(tmp_path / "analytics" / "fleet.md", "![Fleet on the map](../images/fleet-map.webp)")
    _write(tmp_path / "images" / "fleet-map.webp")

    assert image_problems(tmp_path, ["fleet-map"]) == []


def test_reports_images_out_of_step_with_shots_and_pages(tmp_path: Path) -> None:
    _write(tmp_path / "index.md", "![](images/no-alt.webp)")
    _write(tmp_path / "images" / "no-alt.webp")
    _write(tmp_path / "images" / "leftover.webp")

    assert image_problems(tmp_path, ["no-alt", "not-captured"]) == [
        "index.md: images/no-alt.webp has no alt text",
        "not-captured is in shots.yml but has no image",
        "images/leftover.webp is not in shots.yml",
        "images/leftover.webp is not used on any page",
    ]
