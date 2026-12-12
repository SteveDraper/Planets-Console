"""Shared turn, planet and evidence-chain construction for homeworld locator unit tests."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from api.analytics.homeworld_locator.compute_services import HomeworldLocatorComputeServices
from api.analytics.homeworld_locator.evidence_chain import HomeworldEvidenceChain
from api.models.game import TurnInfo
from api.models.planet import Planet
from api.serialization.turn import turn_info_from_json

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"


def load_sample_turn() -> TurnInfo:
    raw = json.loads((ASSETS_DIR / "turn_sample.json").read_text(encoding="utf-8"))
    return turn_info_from_json(raw, settings_defaults=raw["settings"])


def load_sample_template_planet() -> Planet:
    return load_sample_turn().planets[0]


def services_evidence_chain(
    services: HomeworldLocatorComputeServices,
    *,
    baseline_turn: int,
) -> HomeworldEvidenceChain:
    """The evidence chain of ``services``' perspective, rooted at ``baseline_turn``."""
    return HomeworldEvidenceChain.from_baseline(
        services.turn_settings,
        game_id=services.game_id,
        perspective=services.perspective,
        baseline_turn=baseline_turn,
    )


def _planet(
    template: Planet,
    *,
    planet_id: int,
    x: int,
    y: int,
    ownerid: int = 0,
    clans: int = 0,
    temp: int = 0,
    debrisdisk: int = 0,
) -> Planet:
    return replace(
        template,
        id=planet_id,
        name=f"P{planet_id}",
        x=x,
        y=y,
        ownerid=ownerid,
        clans=clans,
        temp=temp,
        debrisdisk=debrisdisk,
    )
