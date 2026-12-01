"""Tests for the fleet compute scope builder."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from api.analytics.export_types import ExportScope
from api.analytics.fleet.compute_scope import FLEET_SCOPE_KEY_SPEC, fleet_compute_scope
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.registration import REGISTRATION
from api.compute.scope import ComputeScope, normalize_export_scope_to_compute_scope


def test_fleet_compute_scope_names_one_player_turn_node():
    assert fleet_compute_scope(game_id=3, perspective=5, turn=40, player_id=7) == ComputeScope(
        analytic_id=FLEET_ANALYTIC_ID,
        game_id=3,
        perspective=5,
        turn=40,
        player_id=7,
    )


def test_fleet_compute_scope_matches_the_registered_export_scope_mapping():
    """An export ensure and a direct submit for the same player turn name one node."""
    assert REGISTRATION.scope_key_spec is FLEET_SCOPE_KEY_SPEC
    export_scope = ExportScope(game_id=3, perspective=5, turn=40, player_id=7)

    normalized = normalize_export_scope_to_compute_scope(
        export_scope,
        analytic_id=FLEET_ANALYTIC_ID,
        scope_key_spec=FLEET_SCOPE_KEY_SPEC,
    )

    assert normalized == fleet_compute_scope(game_id=3, perspective=5, turn=40, player_id=7)


def test_fleet_compute_scope_import_loads_no_other_fleet_module():
    """Scores and services import the builder, so it must not load the fleet compute plane."""
    api_root = Path(__file__).resolve().parent.parent
    script = """
import sys
import api.analytics.fleet.compute_scope
loaded = sorted(name for name in sys.modules if name.startswith("api.analytics.fleet."))
expected = ["api.analytics.fleet.compute_scope", "api.analytics.fleet.constants"]
if loaded != expected:
    raise SystemExit(f"unexpected fleet modules: {loaded}")
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=api_root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout
