#!/usr/bin/env python3
"""Check that the user guide covers every analytic and that its images line up.

Broken links and pages missing from the menu are reported by ``mkdocs build --strict``.
This script covers what MkDocs cannot see: the analytic catalog and the shot list.

Usage:
  PYTHONPATH=packages/api uv run python scripts/user_guide_check.py
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from pathlib import Path

import typer
from user_guide_capture import GUIDE_ROOT, CaptureError, load_shot_plan

_IMAGE_LINK = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<target>[^)\s]+)\)")


def analytic_page_name(analytic_name: str) -> str:
    """File name of an analytic's page, from the name shown in the sidebar."""
    return f"{re.sub(r'[^a-z0-9]+', '-', analytic_name.lower()).strip('-')}.md"


def analytic_page_problems(analytic_names: Iterable[str], analytics_dir: Path) -> list[str]:
    """Analytics without a page, and pages without an analytic."""
    expected = {analytic_page_name(name): name for name in analytic_names}
    present = {path.name for path in analytics_dir.glob("*.md")}
    problems = [
        f"no page for the {expected[page]} analytic: expected analytics/{page}"
        for page in sorted(expected.keys() - present)
    ]
    problems += [
        f"analytics/{page} does not match any analytic in the catalog"
        for page in sorted(present - expected.keys())
    ]
    return problems


def image_problems(content_dir: Path, shot_names: Iterable[str]) -> list[str]:
    """Shots without an image, images without a shot, unused images, and missing alt text."""
    shots = set(shot_names)
    images = {path.stem for path in (content_dir / "images").glob("*.webp")}
    used: set[str] = set()
    problems: list[str] = []
    for page in sorted(content_dir.rglob("*.md")):
        for match in _IMAGE_LINK.finditer(page.read_text(encoding="utf-8")):
            used.add(Path(match["target"]).stem)
            if not match["alt"].strip():
                problems.append(
                    f"{page.relative_to(content_dir)}: {match['target']} has no alt text"
                )
    problems += [f"{name} is in shots.yml but has no image" for name in sorted(shots - images)]
    problems += [f"images/{name}.webp is not in shots.yml" for name in sorted(images - shots)]
    problems += [f"images/{name}.webp is not used on any page" for name in sorted(images - used)]
    return problems


def main() -> None:
    """Check analytic pages and images of the user guide."""
    from api.analytics.catalog import TURN_ANALYTIC_CATALOG

    analytic_names = [entry.name for entry in TURN_ANALYTIC_CATALOG if entry.type == "selectable"]
    content_dir = GUIDE_ROOT / "content"
    try:
        shot_names = [shot.name for shot in load_shot_plan().shots]
    except CaptureError as error:
        print(f"ERROR: shots.yml: {error}", file=sys.stderr)
        raise typer.Exit(1) from error
    problems = analytic_page_problems(analytic_names, content_dir / "analytics")
    problems += image_problems(content_dir, shot_names)
    for problem in problems:
        print(f"ERROR: {problem}", file=sys.stderr)
    if problems:
        raise typer.Exit(1)
    print(f"User guide covers {len(analytic_names)} analytics with {len(shot_names)} images.")


if __name__ == "__main__":
    typer.run(main)
