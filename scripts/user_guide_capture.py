#!/usr/bin/env python3
"""Capture the user guide images from a running Planets Console.

Reads ``docs/user-guide/shots.yml``, drives the installed Google Chrome against the
running app, and writes one WebP file per shot to ``docs/user-guide/content/images``.

Every shot starts in a fresh browser profile, so the images never depend on the
preferences saved in anyone's own browser. The app must already be running and must
hold a saved planets.nu login for the name in ``PLANETS_GUIDE_LOGIN``. This script
never handles a password.

Usage:
  PLANETS_GUIDE_LOGIN=<planets.nu name> uv run python scripts/user_guide_capture.py
  PLANETS_GUIDE_LOGIN=<planets.nu name> uv run python scripts/user_guide_capture.py fleet-map
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
import yaml

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Locator, Page

REPO_ROOT = Path(__file__).resolve().parents[1]
GUIDE_ROOT = REPO_ROOT / "docs" / "user-guide"
SHOTS_PATH = GUIDE_ROOT / "shots.yml"
IMAGES_DIR = GUIDE_ROOT / "content" / "images"

LOGIN_VARIABLE = "PLANETS_GUIDE_LOGIN"
VIEW_MODES = {"map": "Map", "tabular": "Tabular"}
STEP_KINDS = frozenset(
    {"check", "click", "expand", "hover", "hover_map", "press", "right_click_map", "select"}
    | {"uncheck", "wait"}
)
# Planets are drawn at the center of their one light-year map cell.
MAP_CELL_CENTER_OFFSET = 0.5
IMAGE_SCALE = 2
ACTION_TIMEOUT_MS = 10_000
IMAGE_QUALITY = 88

IN_PROGRESS_SCRIPT = """() => {
  const text = document.body.innerText;
  const busy = document.querySelector('.inference-solution-count-searching, .animate-spin');
  return busy !== null || /Loading|Refreshing|Provisional|Turn load/.test(text);
}"""
PAGE_FINGERPRINT_SCRIPT = """() => [
  document.body.innerText,
  document.querySelectorAll('svg *').length,
  document.querySelector('.react-flow__viewport')?.style.transform ?? '',
].join('|')"""
ALERTS_SCRIPT = """() => [...document.querySelectorAll('[role=alert]')]
  .map((element) => element.innerText.trim()).filter(Boolean)"""


class CaptureError(Exception):
    """User-facing failure while capturing the guide images."""


@dataclass(frozen=True)
class MapView:
    """Zoom factor and the map coordinate placed at the center of the map area."""

    zoom: float
    center: tuple[float, float]


@dataclass(frozen=True)
class Shot:
    """One guide image and the app state that produces it."""

    name: str
    turn: int | None
    mode: str
    analytics: tuple[str, ...] = ()
    view: MapView | None = None
    steps: tuple[tuple[str, Any], ...] = ()
    crop: str | tuple[int, int, int, int] = "window"
    backfill: bool = True


@dataclass(frozen=True)
class ShotPlan:
    game_id: str
    viewport: tuple[int, int]
    shots: tuple[Shot, ...] = field(default_factory=tuple)


def _parse_step(shot_name: str, step: object) -> tuple[str, Any]:
    if not isinstance(step, dict) or len(step) != 1:
        raise CaptureError(f"{shot_name}: each step needs exactly one action, got {step!r}")
    ((kind, target),) = step.items()
    if kind not in STEP_KINDS:
        raise CaptureError(f"{shot_name}: unknown step {kind!r}")
    return kind, target


def _parse_crop(shot_name: str, crop: object) -> str | tuple[int, int, int, int]:
    if isinstance(crop, str):
        return crop
    if isinstance(crop, list) and len(crop) == 4:
        left, top, width, height = (int(value) for value in crop)
        return left, top, width, height
    raise CaptureError(f"{shot_name}: crop is a name or [left, top, width, height]")


def _parse_shot(raw: dict[str, Any]) -> Shot:
    name = raw.get("name")
    if not isinstance(name, str) or re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) is None:
        raise CaptureError(f"shot name must be lower-case words joined by '-', got {name!r}")
    known_keys = {"name", "turn", "mode", "analytics", "view", "steps", "crop", "backfill"}
    unknown_keys = set(raw) - known_keys
    if unknown_keys:
        raise CaptureError(f"{name}: unknown keys {sorted(unknown_keys)}")
    mode = raw.get("mode", "map")
    if mode not in VIEW_MODES:
        raise CaptureError(f"{name}: mode must be one of {sorted(VIEW_MODES)}")
    raw_view = raw.get("view")
    view = None
    if raw_view is not None:
        center_x, center_y = raw_view["center"]
        view = MapView(zoom=float(raw_view["zoom"]), center=(float(center_x), float(center_y)))
    return Shot(
        name=name,
        turn=raw.get("turn"),
        mode=mode,
        analytics=tuple(raw.get("analytics", ())),
        view=view,
        steps=tuple(_parse_step(name, step) for step in raw.get("steps", ())),
        crop=_parse_crop(name, raw.get("crop", "window")),
        backfill=raw.get("backfill", True),
    )


def load_shot_plan(path: Path = SHOTS_PATH) -> ShotPlan:
    """Read and validate the shot list."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    shots = tuple(_parse_shot(entry) for entry in raw["shots"])
    names = [shot.name for shot in shots]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise CaptureError(f"repeated shot names: {', '.join(repeated)}")
    width, height = raw["viewport"]
    return ShotPlan(game_id=str(raw["game"]), viewport=(width, height), shots=shots)


def select_shots(plan: ShotPlan, names: list[str]) -> tuple[Shot, ...]:
    """The named shots in plan order, or every shot when no name is given."""
    if not names:
        return plan.shots
    unknown = sorted(set(names) - {shot.name for shot in plan.shots})
    if unknown:
        raise CaptureError(f"no such shot: {', '.join(unknown)}")
    return tuple(shot for shot in plan.shots if shot.name in names)


def map_point_offset(transform: str, map_x: float, map_y: float) -> tuple[float, float]:
    """Pixel offset of a map coordinate inside the map area, from its CSS transform."""
    match = re.search(r"translate\(([-\d.e]+)px, ([-\d.e]+)px\) scale\(([-\d.e]+)\)", transform)
    if match is None:
        raise CaptureError(f"cannot read the map position from {transform!r}")
    translate_x, translate_y, zoom = (float(value) for value in match.groups())
    return (
        translate_x + (map_x + MAP_CELL_CENTER_OFFSET) * zoom,
        translate_y - (map_y + MAP_CELL_CENTER_OFFSET) * zoom,
    )


def running_app_url() -> str:
    """Address of the installed app, from the port file it writes while running."""
    if sys.platform == "win32":
        data_dir = Path(os.environ["LOCALAPPDATA"]) / "Planets Console"
    else:
        data_dir = Path.home() / "Library" / "Application Support" / "Planets Console"
    port_file = data_dir / "process-host.port"
    try:
        port = json.loads(port_file.read_text(encoding="utf-8"))["port"]
    except (OSError, ValueError, KeyError) as error:
        raise CaptureError("Planets Console is not running. Start it, or pass --url.") from error
    return f"http://127.0.0.1:{port}"


class BackfillSetting:
    """The game's Backfill earlier turns setting on the running app."""

    def __init__(self, app_url: str, game_id: str) -> None:
        self._url = f"{app_url}/bff/games/{game_id}/backfill-earlier-turns"

    def read(self) -> bool:
        with urllib.request.urlopen(self._url, timeout=10) as response:
            return bool(json.load(response)["backfillEarlierTurns"])

    def write(self, is_on: bool) -> None:
        request = urllib.request.Request(
            self._url,
            data=json.dumps({"backfillEarlierTurns": is_on}).encode(),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(request, timeout=10):
            pass


class ShotSession:
    """Drives one browser page into the state a shot describes."""

    def __init__(self, page: Page, plan: ShotPlan, timeout_seconds: float) -> None:
        self._page = page
        self._plan = plan
        self._timeout_seconds = timeout_seconds

    def open_game(self, app_url: str) -> None:
        self._page.goto(app_url)
        self._page.get_by_title("Select game").click()
        self._page.get_by_role("button", name=self._plan.game_id, exact=True).last.click()
        self._page.get_by_label("Turn number", exact=True).wait_for()
        self.wait_until_settled()

    def arrange(self, shot: Shot) -> None:
        if shot.turn is not None:
            turn_input = self._page.get_by_label("Turn number", exact=True)
            turn_input.fill(str(shot.turn))
            turn_input.press("Enter")
            self.wait_until_settled()
        self._page.get_by_role("button", name=VIEW_MODES[shot.mode], exact=True).click()
        for analytic in shot.analytics:
            self._page.get_by_role("checkbox", name=analytic, exact=True).first.check()
        self.wait_until_settled()
        if shot.view is not None:
            self._position_map(shot.view)
        for kind, target in shot.steps:
            self._run_step(kind, target)
        self.wait_until_settled()

    def wait_until_settled(self) -> None:
        """Wait until nothing is loading and the page has stopped changing."""
        deadline = time.monotonic() + self._timeout_seconds
        previous_fingerprint = None
        unchanged_polls = 0
        while time.monotonic() < deadline:
            self._page.wait_for_timeout(500)
            fingerprint = self._page.evaluate(PAGE_FINGERPRINT_SCRIPT)
            is_quiet = fingerprint == previous_fingerprint and not self._page.evaluate(
                IN_PROGRESS_SCRIPT
            )
            unchanged_polls = unchanged_polls + 1 if is_quiet else 0
            previous_fingerprint = fingerprint
            if unchanged_polls >= 4:
                return
        raise CaptureError(f"the app was still busy after {self._timeout_seconds:.0f} seconds")

    def alerts(self) -> list[str]:
        return self._page.evaluate(ALERTS_SCRIPT)

    def screenshot(self, crop: str | tuple[int, int, int, int]) -> bytes:
        if crop == "window":
            return self._page.screenshot()
        if isinstance(crop, tuple):
            left, top, width, height = crop
            clip = {"x": left, "y": top, "width": width, "height": height}
            return self._page.screenshot(clip=clip)
        return self._crop_target(crop).screenshot()

    def _crop_target(self, crop: str) -> Locator:
        if crop == "dialog":
            return self._page.get_by_role("dialog").last
        if crop == "main":
            return self._page.locator("main").first
        return self._page.locator(crop).first

    def _position_map(self, view: MapView) -> None:
        zoom_slider = self._page.locator("input[type=range]").first
        # The slider is logarithmic between the map's minimum and maximum zoom.
        zoom_slider.evaluate(
            """(input, zoom) => {
              const position = Math.round(1000 * Math.log(zoom / 0.2) / Math.log(40 / 0.2));
              const setValue = Object.getOwnPropertyDescriptor(
                HTMLInputElement.prototype, 'value').set;
              setValue.call(input, String(position));
              input.dispatchEvent(new Event('input', { bubbles: true }));
            }""",
            view.zoom,
        )
        self._page.wait_for_timeout(500)
        pane = self._pane_box()
        middle_x = pane["x"] + pane["width"] / 2
        middle_y = pane["y"] + pane["height"] / 2
        for _attempt in range(40):
            point_x, point_y = self._map_point(*view.center)
            remaining_x, remaining_y = middle_x - point_x, middle_y - point_y
            if abs(remaining_x) < 3 and abs(remaining_y) < 3:
                break
            drag_x = max(-pane["width"] / 2.5, min(pane["width"] / 2.5, remaining_x))
            drag_y = max(-pane["height"] / 2.5, min(pane["height"] / 2.5, remaining_y))
            self._page.mouse.move(middle_x, middle_y)
            self._page.mouse.down()
            self._page.mouse.move(middle_x + drag_x, middle_y + drag_y, steps=4)
            self._page.mouse.up()
            self._page.wait_for_timeout(80)
        else:
            raise CaptureError(f"could not center the map on {view.center}")
        self._page.keyboard.press("Escape")
        self._page.mouse.move(5, 5)

    def _pane_box(self) -> dict[str, float]:
        box = self._page.locator(".react-flow").first.bounding_box()
        if box is None:
            raise CaptureError("the map is not on screen")
        return dict(box)

    def _map_point(self, map_x: float, map_y: float) -> tuple[float, float]:
        transform = self._page.locator(".react-flow__viewport").first.evaluate(
            "(element) => element.style.transform"
        )
        offset_x, offset_y = map_point_offset(transform, map_x, map_y)
        pane = self._pane_box()
        return pane["x"] + offset_x, pane["y"] + offset_y

    def _run_step(self, kind: str, target: Any) -> None:
        page = self._page
        if kind == "expand":
            page.get_by_label(f"Expand {target}", exact=True).first.click()
        elif kind == "check":
            page.get_by_label(target, exact=True).first.check()
        elif kind == "uncheck":
            page.get_by_label(target, exact=True).first.uncheck()
        elif kind == "select":
            self._find_target(target["from"]).select_option(label=target["option"])
        elif kind == "click":
            self._find_target(target).click()
        elif kind == "hover":
            self._find_target(target).hover()
        elif kind == "hover_map":
            point_x, point_y = self._map_point(*target)
            page.mouse.move(point_x - 6, point_y - 6)
            page.mouse.move(point_x, point_y, steps=3)
        elif kind == "right_click_map":
            point_x, point_y = self._map_point(*target)
            page.mouse.click(point_x, point_y, button="right")
        elif kind == "press":
            page.keyboard.press(target)
        elif kind == "wait":
            page.wait_for_timeout(int(target))
        self._page.wait_for_timeout(300)

    def _find_target(self, target: str | dict[str, Any]) -> Locator:
        """An accessible name, or a CSS selector with an optional position."""
        if isinstance(target, str):
            by_label = self._page.get_by_label(target, exact=True)
            if by_label.count() > 0:
                return by_label.first
            by_button = self._page.get_by_role("button", name=target, exact=True)
            if by_button.count() > 0:
                return by_button.first
            return self._page.get_by_text(target, exact=True).first
        return self._page.locator(target["selector"]).nth(target.get("nth", 0))


def _show_only_guide_game(page: Page, game_id: str) -> None:
    """Keep other stored games out of the Select game list."""

    def filter_games(route: Any) -> None:
        response = route.fetch()
        body = response.json()
        body["games"] = [game for game in body["games"] if str(game["id"]) == game_id]
        route.fulfill(response=response, json=body)

    page.route(re.compile(r"/bff/games$"), filter_games)


def _write_image(png: bytes, name: str) -> Path:
    from PIL import Image

    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    path = IMAGES_DIR / f"{name}.webp"
    with Image.open(io.BytesIO(png)) as image:
        image.convert("RGB").save(path, "WEBP", quality=IMAGE_QUALITY, method=6)
    return path


def capture_shot(
    browser: Browser, plan: ShotPlan, shot: Shot, app_url: str, login: str, timeout: float
) -> Path:
    width, height = plan.viewport
    context = browser.new_context(
        viewport={"width": width, "height": height},
        device_scale_factor=IMAGE_SCALE,
        color_scheme="dark",
    )
    try:
        login_json = json.dumps(login)
        context.add_init_script(
            f"localStorage.setItem('planetsConsoleLastLoginUsername', {login_json})"
        )
        context.set_default_timeout(ACTION_TIMEOUT_MS)
        page = context.new_page()
        _show_only_guide_game(page, plan.game_id)
        session = ShotSession(page, plan, timeout)
        session.open_game(app_url)
        session.arrange(shot)
        alerts = session.alerts()
        if alerts:
            raise CaptureError(f"the app shows an error: {'; '.join(alerts)}")
        return _write_image(session.screenshot(shot.crop), shot.name)
    finally:
        context.close()


def capture(names: list[str], app_url: str, login: str, timeout: float) -> list[str]:
    """Capture the named shots (or all) and return one message per failed shot."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    plan = load_shot_plan()
    shots = select_shots(plan, names)
    backfill = BackfillSetting(app_url, plan.game_id)
    original_backfill = backfill.read()
    failures: list[str] = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome")
            for shot in shots:
                if backfill.read() != shot.backfill:
                    backfill.write(shot.backfill)
                try:
                    path = capture_shot(browser, plan, shot, app_url, login, timeout)
                except (CaptureError, PlaywrightError) as error:
                    failures.append(f"{shot.name}: {error}")
                    typer.echo(f"FAILED {shot.name}: {error}", err=True)
                else:
                    typer.echo(f"{path.relative_to(REPO_ROOT)}")
            browser.close()
    finally:
        backfill.write(original_backfill)
    return failures


def main(
    names: Annotated[list[str] | None, typer.Argument(help="Shots to capture; all if none")] = None,
    url: Annotated[str | None, typer.Option(help="App address; found automatically")] = None,
    timeout: Annotated[float, typer.Option(help="Seconds to wait for the app to finish")] = 600,
) -> None:
    """Capture user guide images from a running Planets Console."""
    login = os.environ.get(LOGIN_VARIABLE)
    if not login:
        typer.echo(f"Set {LOGIN_VARIABLE} to the planets.nu name saved in the app.", err=True)
        raise typer.Exit(2)
    try:
        failures = capture(names or [], (url or running_app_url()).rstrip("/"), login, timeout)
    except CaptureError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    if failures:
        raise typer.Exit(1)


if __name__ == "__main__":
    typer.run(main)
