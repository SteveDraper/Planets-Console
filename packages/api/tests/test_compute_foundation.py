"""Tests for compute orchestrator foundation types and registry validation."""

from __future__ import annotations

import pytest
from api.analytics.catalog import TurnAnalyticCatalogEntry
from api.analytics.export_types import ExportScope
from api.analytics.exports.empty import empty_export_catalog_for
from api.analytics.registration import TurnAnalyticRegistration
from api.compute import (
    WILDCARD,
    AnalyticComputeProfile,
    ComputeScope,
    ComputeStepSpec,
    ScopeKeySpec,
    build_compute_registry,
    fingerprint_parameters,
    normalize_export_scope_to_compute_scope,
    validate_turn_analytic_compute_registration,
)
from api.compute.priority_band import UNWATCHED, ShellStreamWatch, WatchedShellKey

from tests.compute_orchestrator_fixtures import (
    StubPersistencePolicy,
)


def _catalog_entry(analytic_id: str = "test-analytic") -> TurnAnalyticCatalogEntry:
    return TurnAnalyticCatalogEntry(
        id=analytic_id,
        name="Test",
        supports_table=True,
        supports_map=False,
        type="selectable",
    )


def _compute_registration(**kwargs) -> TurnAnalyticRegistration:
    analytic_id = kwargs.get("analytic_id", "test-analytic")
    scope_key_spec = kwargs.get(
        "scope_key_spec",
        ScopeKeySpec(axes=("perspective", "turn", "player_id")),
    )
    compute_profile = kwargs.get(
        "compute_profile",
        AnalyticComputeProfile(
            steps=(ComputeStepSpec(step_kind="materialize", backend="thread"),),
        ),
    )
    persistence_policy = kwargs.get("persistence_policy", StubPersistencePolicy())
    build_step_job_wires = kwargs.get(
        "build_step_job_wires",
        (("materialize", lambda **_kwargs: {"job": True}),),
    )
    run_steps = kwargs.get(
        "run_steps",
        (("materialize", lambda _job: {"result": True}),),
    )
    shell_stream_watch = kwargs.get("shell_stream_watch", UNWATCHED)

    def compute(_ctx) -> dict:
        return {"analyticId": analytic_id}

    return TurnAnalyticRegistration(
        catalog_entry=_catalog_entry(analytic_id),
        compute=compute,
        export_catalog=empty_export_catalog_for(analytic_id),
        scope_key_spec=scope_key_spec,
        compute_profile=compute_profile,
        persistence_policy=persistence_policy,
        build_step_job_wires=build_step_job_wires,
        run_steps=run_steps,
        shell_stream_watch=shell_stream_watch,
    )


def test_normalize_export_scope_maps_declared_axes_and_wildcards_others():
    export_scope = ExportScope(game_id=628580, perspective=1, turn=8, player_id=3)
    scores_spec = ScopeKeySpec(axes=("perspective", "turn", "player_id"))
    scope = normalize_export_scope_to_compute_scope(
        export_scope,
        analytic_id="scores",
        scope_key_spec=scores_spec,
    )
    assert scope == ComputeScope(
        analytic_id="scores",
        game_id=628580,
        perspective=1,
        turn=8,
        player_id=3,
        parameters=(),
    )

    connections_spec = ScopeKeySpec(axes=("perspective", "turn"))
    connections_scope = normalize_export_scope_to_compute_scope(
        export_scope,
        analytic_id="connections",
        scope_key_spec=connections_spec,
    )
    assert connections_scope.player_id == WILDCARD
    assert connections_scope.perspective == 1
    assert connections_scope.turn == 8


def test_normalize_export_scope_requires_player_id_when_axis_declared():
    export_scope = ExportScope(game_id=1, perspective=1, turn=2, player_id=None)
    with pytest.raises(ValueError, match="player_id is required"):
        normalize_export_scope_to_compute_scope(
            export_scope,
            analytic_id="scores",
            scope_key_spec=ScopeKeySpec(axes=("perspective", "turn", "player_id")),
        )


def test_fingerprint_parameters_sorts_and_stringifies():
    spec = ScopeKeySpec(
        axes=("perspective", "turn"),
        parameter_fields=("warp_speed", "flare_mode"),
    )
    export_scope = ExportScope(game_id=1, perspective=2, turn=3)
    scope = normalize_export_scope_to_compute_scope(
        export_scope,
        analytic_id="connections",
        scope_key_spec=spec,
        parameters={"flare_mode": "only", "warp_speed": 9, "ignored": "x"},
    )
    assert scope.parameters == (("flare_mode", "only"), ("warp_speed", "9"))


def test_fingerprint_parameters_fills_missing_fields():
    assert fingerprint_parameters(
        {"warp_speed": 7},
        parameter_fields=("flare_mode", "warp_speed"),
    ) == (("flare_mode", ""), ("warp_speed", "7"))


def test_validate_compute_registration_accepts_complete_profile():
    registration = _compute_registration()
    compute_registration = validate_turn_analytic_compute_registration(registration)
    assert compute_registration is not None
    assert compute_registration.analytic_id == "test-analytic"
    assert "materialize" in compute_registration.build_step_job_wire
    assert "materialize" in compute_registration.run_step
    assert compute_registration.shell_stream_watch is UNWATCHED


def test_validate_compute_registration_carries_shell_stream_watch():
    class _Watch(ShellStreamWatch):
        def watched_keys(self) -> frozenset[WatchedShellKey]:
            return frozenset()

    watch = _Watch()
    compute_registration = validate_turn_analytic_compute_registration(
        _compute_registration(shell_stream_watch=watch)
    )
    assert compute_registration is not None
    assert compute_registration.shell_stream_watch is watch


def test_validate_compute_registration_skips_when_profile_absent():
    registration = TurnAnalyticRegistration(
        catalog_entry=_catalog_entry(),
        compute=lambda _ctx: {"analyticId": "test-analytic"},
        export_catalog=empty_export_catalog_for("test-analytic"),
    )
    assert validate_turn_analytic_compute_registration(registration) is None


class _PolicyWithoutEvidenceWatch(StubPersistencePolicy):
    watch_evidence = None


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"scope_key_spec": None}, "scope_key_spec"),
        ({"persistence_policy": None}, "persistence_policy"),
        ({"persistence_policy": _PolicyWithoutEvidenceWatch()}, "watch_evidence"),
        (
            {
                "compute_profile": AnalyticComputeProfile(steps=()),
            },
            "steps must not be empty",
        ),
        (
            {
                "compute_profile": AnalyticComputeProfile(
                    steps=(ComputeStepSpec(step_kind="a", backend="thread"),) * 2,
                ),
            },
            "duplicate compute step_kind",
        ),
        *(
            pytest.param(
                {
                    "compute_profile": AnalyticComputeProfile(
                        steps=(ComputeStepSpec(step_kind="materialize", backend=backend),),
                    ),
                },
                "unknown backend",
                id=f"{backend}-backend",
            )
            for backend in ("unknown", "interpreter", "process")
        ),
        (
            {
                "build_step_job_wires": (),
            },
            "missing build_step_job_wire",
        ),
        (
            {
                "run_steps": (),
            },
            "missing run_step",
        ),
        (
            {
                "build_step_job_wires": (
                    ("materialize", lambda **_kwargs: {}),
                    ("extra", lambda **_kwargs: {}),
                ),
            },
            "unknown build_step_job_wire",
        ),
        (
            {
                "run_steps": (
                    ("materialize", lambda _job: {}),
                    ("extra", lambda _job: {}),
                ),
            },
            "unknown run_step",
        ),
        (
            {
                "scope_key_spec": ScopeKeySpec(axes=(), parameter_fields=()),
            },
            "must declare at least one axis",
        ),
        (
            {
                "shell_stream_watch": lambda: frozenset(),
            },
            "shell_stream_watch must be a ShellStreamWatch",
        ),
    ],
)
def test_validate_compute_registration_rejects_invalid_profiles(overrides, match):
    registration = _compute_registration(**overrides)
    with pytest.raises(RuntimeError, match=match):
        validate_turn_analytic_compute_registration(registration)


def test_build_compute_registry_rejects_duplicate_compute_ids():
    registrations = (
        _compute_registration(analytic_id="dup"),
        _compute_registration(analytic_id="dup"),
    )
    with pytest.raises(RuntimeError, match="Duplicate compute registration"):
        build_compute_registry(registrations)


def test_production_compute_registry_imports_fleet_and_scores():
    from api.compute.registry import COMPUTE_REGISTRY

    assert "fleet" in COMPUTE_REGISTRY
    assert "scores" in COMPUTE_REGISTRY


def test_production_fleet_and_scores_share_the_walk_watch_and_the_rest_are_unwatched():
    from api.analytics.walk_shell_watch import WALK_SHELL_STREAM_WATCH
    from api.compute.registry import COMPUTE_REGISTRY

    watches = {
        analytic_id: registration.shell_stream_watch
        for analytic_id, registration in COMPUTE_REGISTRY.items()
    }
    assert watches == {
        "fleet": WALK_SHELL_STREAM_WATCH,
        "scores": WALK_SHELL_STREAM_WATCH,
        "homeworld-locator": UNWATCHED,
        "visibility": UNWATCHED,
        "visibility-history": UNWATCHED,
    }


def test_fleet_compute_profile_is_a_thread_step_then_an_inline_step():
    from api.analytics.fleet.compute_orchestration import FLEET_COMPUTE_PROFILE

    assert [step.backend for step in FLEET_COMPUTE_PROFILE.steps] == ["thread", "inline"]
    assert FLEET_COMPUTE_PROFILE.route_table_map is True


@pytest.mark.parametrize(
    "compute_plane_module",
    [
        "api.analytics.fleet.compute_plane.observation_leg",
        "api.compute.wire",
        "api.analytics.fleet.inferred_acquisition_ingest",
        "api.analytics.fleet.id_bound_ingest",
        "api.analytics.fleet.observation_ingest",
        "api.analytics.fleet.scoreboard_departures",
        "api.analytics.fleet.disposition",
        "api.analytics.fleet.ledger_invariants",
        "api.analytics.fleet.known_ship_identity",
        "api.analytics.fleet.donor_trim",
        "api.serialization.uncharacterized_roster",
    ],
)
def test_compute_plane_import_does_not_load_transport_stack(compute_plane_module):
    """Importing a compute-plane module must not pull FastAPI or Pydantic."""
    import subprocess
    import sys
    from pathlib import Path

    api_root = Path(__file__).resolve().parent.parent
    script = f"""
import importlib
import sys
importlib.import_module({compute_plane_module!r})
blocked = [
    name
    for name in sys.modules
    if name == "fastapi"
    or name.startswith("fastapi.")
    or name == "pydantic"
    or name.startswith("pydantic.")
    or name == "pydantic_core"
    or name.startswith("pydantic_core.")
]
if blocked:
    raise SystemExit(f"unexpected transport modules: {{blocked}}")
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=api_root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout
