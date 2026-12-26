"""Unit tests for amalgamated config loading and override parsing."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import patch

import pytest
from omegaconf import OmegaConf
from server.config import (
    DEFAULT_CONFIG_FILENAME,
    _apply_override,
    _parse_literal,
    _parse_override_spec,
    load_config,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"
REPO_ROOT = Path(__file__).resolve().parents[3]


# ---- _parse_override_spec ----
def test_parse_override_spec_full_replace():
    key, value = _parse_override_spec("@/etc/app.yaml")
    assert key == "@"
    assert value == "/etc/app.yaml"


def test_parse_override_spec_full_replace_stripped():
    key, value = _parse_override_spec("  @ ./local.yaml  ")
    assert key == "@"
    assert value == "./local.yaml"


def test_parse_override_spec_leaf_literal():
    key, value = _parse_override_spec("server.port=9000")
    assert key == "server.port"
    assert value == "9000"


def test_parse_override_spec_leaf_with_dots():
    key, value = _parse_override_spec("api.storage_asset_path=/data/store.json")
    assert key == "api.storage_asset_path"
    assert value == "/data/store.json"


def test_parse_override_spec_substructure_from_file():
    key, value = _parse_override_spec("bff=@bff-override.yaml")
    assert key == "bff"
    assert isinstance(value, tuple)
    assert value[0] == "@"
    assert value[1] == "bff-override.yaml"


def test_parse_override_spec_invalid_no_equals():
    with pytest.raises(ValueError, match="Invalid --config spec"):
        _parse_override_spec("noequals")


# ---- _parse_literal ----
def test_parse_literal_bool_true():
    assert _parse_literal("true") is True
    assert _parse_literal("yes") is True


def test_parse_literal_bool_false():
    assert _parse_literal("false") is False
    assert _parse_literal("no") is False


def test_parse_literal_int():
    assert _parse_literal("42") == 42
    assert _parse_literal("0") == 0


def test_parse_literal_float():
    assert _parse_literal("3.14") == 3.14


def test_parse_literal_string():
    assert _parse_literal("hello") == "hello"
    assert _parse_literal("/path/to/file") == "/path/to/file"


# ---- _apply_override ----
def test_apply_override_leaf_literal():
    conf = OmegaConf.create({"server": {"port": 8000}})
    _apply_override(conf, "server.port", "9000")
    assert OmegaConf.to_container(conf, resolve=True)["server"]["port"] == 9000


def test_apply_override_leaf_on_nested_raises():
    conf = OmegaConf.create({"api": {"storage_backend": "ephemeral"}})
    with pytest.raises(ValueError, match="leaf values only"):
        _apply_override(conf, "api", "other")


def test_apply_override_full_replace_key_raises():
    conf = OmegaConf.create({"server": {}})
    with pytest.raises(ValueError, match="Full config replace"):
        _apply_override(conf, "@", "/path")


def test_apply_override_substructure_from_file():
    conf = OmegaConf.create({"bff": {"cors_origins": ["old"]}})
    bff_file = FIXTURES_DIR / "bff_section.yaml"
    _apply_override(conf, "bff", ("@", str(bff_file)))
    bff = OmegaConf.to_container(conf.bff, resolve=True)
    assert "https://custom.example.com" in bff["cors_origins"]
    assert "http://localhost:3000" in bff["cors_origins"]


# ---- load_config ----
def test_load_config_with_default_config_path():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(default_config_path=base)
    assert root.server.host == "127.0.0.1"
    assert root.server.port == 8000
    assert root.api.storage_backend == "ephemeral"
    assert root.api.storage_asset_path is None
    assert "http://localhost:5173" in root.bff.cors_origins


def test_load_config_leaf_overrides():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(
        override_specs=["server.port=9000", "server.host=0.0.0.0"],
        default_config_path=base,
    )
    assert root.server.port == 9000
    assert root.server.host == "0.0.0.0"


def test_load_config_leaf_override_api():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(
        override_specs=["api.storage_asset_path=/var/data/store.json"],
        default_config_path=base,
    )
    assert root.api.storage_asset_path == "/var/data/store.json"


def test_load_config_full_replace():
    full_path = FIXTURES_DIR / "full_replace.yaml"
    root = load_config(override_specs=[f"@{full_path}"])
    assert root.server.host == "0.0.0.0"
    assert root.server.port == 9000
    assert root.api.storage_asset_path == "/var/data/store.json"
    assert root.bff.cors_origins == ("https://app.example.com",)


def test_load_config_substructure_from_file():
    base = FIXTURES_DIR / "base.yaml"
    bff_file = FIXTURES_DIR / "bff_section.yaml"
    root = load_config(
        override_specs=[f"bff=@{bff_file}"],
        default_config_path=base,
    )
    assert "https://custom.example.com" in root.bff.cors_origins
    assert "http://localhost:3000" in root.bff.cors_origins


def test_load_config_document_cache_caps_default_and_override():
    base = FIXTURES_DIR / "base.yaml"
    defaults = load_config(default_config_path=base)
    assert defaults.api.storage_small_document_lru_maxsize == 256
    assert defaults.api.storage_large_document_lru_maxsize == 16

    overridden = load_config(
        override_specs=[
            "api.storage_small_document_lru_maxsize=32",
            "api.storage_large_document_lru_maxsize=4",
        ],
        default_config_path=base,
    )
    assert overridden.api.storage_small_document_lru_maxsize == 32
    assert overridden.api.storage_large_document_lru_maxsize == 4


def test_load_config_document_cache_caps_from_yaml(tmp_path):
    config_path = tmp_path / "cache.yaml"
    config_path.write_text(
        "api:\n  storage_small_document_lru_maxsize: 8\n  storage_large_document_lru_maxsize: 3\n",
        encoding="utf-8",
    )
    root = load_config(default_config_path=config_path)
    assert root.api.storage_small_document_lru_maxsize == 8
    assert root.api.storage_large_document_lru_maxsize == 3


def test_load_config_document_cache_caps_invalid_raises():
    base = FIXTURES_DIR / "base.yaml"
    with pytest.raises(TypeError, match="storage_small_document_lru_maxsize"):
        load_config(
            override_specs=["api.storage_small_document_lru_maxsize=nope"],
            default_config_path=base,
        )
    with pytest.raises(ValueError, match="storage_large_document_lru_maxsize"):
        load_config(
            override_specs=["api.storage_large_document_lru_maxsize=0"],
            default_config_path=base,
        )


def test_load_config_no_file_uses_internal_defaults():
    with patch("server.config._find_default_config", return_value=None):
        root = load_config(
            override_specs=[],
            default_config_path=Path("/nonexistent"),
        )
    assert root.server.host == "127.0.0.1"
    assert root.server.port == 8000
    assert root.api.storage_backend == "ephemeral"
    assert root.api.storage_asset_path is None
    assert root.api.storage_small_document_lru_maxsize == 256
    assert root.api.storage_large_document_lru_maxsize == 16
    assert "http://localhost:5173" in root.bff.cors_origins


def test_load_config_later_override_wins():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(
        override_specs=["server.port=9000", "server.port=8001"],
        default_config_path=base,
    )
    assert root.server.port == 8001


def test_load_config_full_replace_last_wins():
    base = FIXTURES_DIR / "base.yaml"
    full_path = FIXTURES_DIR / "full_replace.yaml"
    root = load_config(
        override_specs=[f"@{base}", f"@{full_path}"],
    )
    assert root.server.port == 9000
    assert root.server.host == "0.0.0.0"


def test_load_config_remap_interpreter_backend_to_thread_bool():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(
        override_specs=["api.remap_interpreter_backend_to_thread=true"],
        default_config_path=base,
    )
    assert root.api.remap_interpreter_backend_to_thread is True


def test_load_config_remap_interpreter_backend_to_thread_string_raises():
    base = FIXTURES_DIR / "base.yaml"
    with pytest.raises(TypeError, match="remap_interpreter_backend_to_thread"):
        load_config(
            override_specs=["api.remap_interpreter_backend_to_thread=notabool"],
            default_config_path=base,
        )


def test_load_config_compute_diagnostics_start_frozen_bool():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(
        override_specs=[
            "api.compute_diagnostics=true",
            "api.compute_diagnostics_start_frozen=true",
        ],
        default_config_path=base,
    )
    assert root.api.compute_diagnostics is True
    assert root.api.compute_diagnostics_start_frozen is True


def test_load_config_compute_diagnostics_start_frozen_string_raises():
    base = FIXTURES_DIR / "base.yaml"
    with pytest.raises(TypeError, match="compute_diagnostics_start_frozen"):
        load_config(
            override_specs=["api.compute_diagnostics_start_frozen=notabool"],
            default_config_path=base,
        )


def test_load_config_compute_diagnostics_timeline_capacity():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(
        override_specs=["api.compute_diagnostics_timeline_capacity=2500"],
        default_config_path=base,
    )
    assert root.api.compute_diagnostics_timeline_capacity == 2500


def test_load_config_compute_diagnostics_timeline_capacity_invalid_raises():
    base = FIXTURES_DIR / "base.yaml"
    with pytest.raises(TypeError, match="compute_diagnostics_timeline_capacity"):
        load_config(
            override_specs=["api.compute_diagnostics_timeline_capacity=nope"],
            default_config_path=base,
        )
    with pytest.raises(ValueError, match="compute_diagnostics_timeline_capacity"):
        load_config(
            override_specs=["api.compute_diagnostics_timeline_capacity=0"],
            default_config_path=base,
        )


def test_load_config_include_dummy_data_bool():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(
        override_specs=["api.include_dummy_data=true"],
        default_config_path=base,
    )
    assert root.api.include_dummy_data is True


def test_load_config_include_dummy_data_string_raises():
    """A string like 'false' must not silently coerce to True via bool()."""
    base = FIXTURES_DIR / "base.yaml"
    with pytest.raises(TypeError, match="must be a boolean"):
        load_config(
            override_specs=["api.include_dummy_data=notabool"],
            default_config_path=base,
        )


def test_load_config_storage_root_null_uses_default(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("server: {}\napi:\n  storage_root: null\nbff: {}\n", encoding="utf-8")
    root = load_config(default_config_path=cfg)
    assert root.api.storage_root == "./.data"


def test_load_config_storage_root_non_string_raises(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("server: {}\napi:\n  storage_root: 123\nbff: {}\n", encoding="utf-8")
    with pytest.raises(TypeError, match="api.storage_root"):
        load_config(default_config_path=cfg)


def test_load_config_show_initial_game_string():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(
        override_specs=["bff.show_initial_game=628580"],
        default_config_path=base,
    )
    assert root.bff.show_initial_game == "628580"


def test_load_config_show_initial_game_bool_raises():
    base = FIXTURES_DIR / "base.yaml"
    with pytest.raises(TypeError, match="bff.show_initial_game"):
        load_config(
            override_specs=["bff.show_initial_game=true"],
            default_config_path=base,
        )


def test_load_config_homeworld_locator_defaults():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(default_config_path=base)
    assert root.api.homeworld_locator.min_baseline_clans == 10_000
    assert root.api.homeworld_locator.origin_distance_evidence_lambda == 0.95
    assert root.api.homeworld_locator.layout_prior_solver == "anneal"
    assert root.api.homeworld_locator.layout_prior_budget_ms == 1000
    assert root.api.homeworld_locator.cluster_fow_density_credit_multiplier == 1.0
    assert root.api.homeworld_locator.use_player_homeworld_sidebar is False


def test_load_config_homeworld_locator_overrides(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "server: {}\n"
        "api:\n"
        "  homeworld_locator:\n"
        "    min_baseline_clans: 8000\n"
        "    origin_distance_evidence_lambda: 0.5\n"
        "    layout_prior_solver: enumerate\n"
        "    layout_prior_budget_ms: 1500\n"
        "    cluster_fow_density_credit_multiplier: 1.25\n"
        "    use_player_homeworld_sidebar: true\n"
        "bff: {}\n",
        encoding="utf-8",
    )
    root = load_config(default_config_path=cfg)
    assert root.api.homeworld_locator.min_baseline_clans == 8000
    assert root.api.homeworld_locator.origin_distance_evidence_lambda == 0.5
    assert root.api.homeworld_locator.layout_prior_solver == "enumerate"
    assert root.api.homeworld_locator.layout_prior_budget_ms == 1500
    assert root.api.homeworld_locator.cluster_fow_density_credit_multiplier == 1.25
    assert root.api.homeworld_locator.use_player_homeworld_sidebar is True


def test_load_config_homeworld_locator_leaf_override():
    base = FIXTURES_DIR / "base.yaml"
    root = load_config(
        override_specs=[
            "api.homeworld_locator.min_baseline_clans=12000",
            "api.homeworld_locator.layout_prior_budget_ms=1500",
            "api.homeworld_locator.use_player_homeworld_sidebar=true",
        ],
        default_config_path=base,
    )
    assert root.api.homeworld_locator.min_baseline_clans == 12000
    assert root.api.homeworld_locator.origin_distance_evidence_lambda == 0.95
    assert root.api.homeworld_locator.layout_prior_budget_ms == 1500
    assert root.api.homeworld_locator.use_player_homeworld_sidebar is True


def test_load_config_homeworld_locator_lambda_out_of_range_raises(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "server: {}\napi:\n  homeworld_locator:\n    origin_distance_evidence_lambda: 0\nbff: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="origin_distance_evidence_lambda"):
        load_config(default_config_path=cfg)


def test_load_config_homeworld_locator_invalid_type_raises(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "server: {}\napi:\n  homeworld_locator: notamap\nbff: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(TypeError, match="homeworld_locator"):
        load_config(default_config_path=cfg)


def test_load_config_homeworld_locator_sidebar_non_bool_raises(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "server: {}\napi:\n  homeworld_locator:\n    use_player_homeworld_sidebar: 1\nbff: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(TypeError, match="use_player_homeworld_sidebar"):
        load_config(default_config_path=cfg)


# ---- unrecognized config keys ----
def _load_config_warnings(
    caplog: pytest.LogCaptureFixture,
    config_path: Path,
    override_specs: list[str] | None = None,
) -> list[str]:
    """Load ``config_path`` and return the warnings the loader logged."""
    with caplog.at_level(logging.WARNING, logger="server.config"):
        load_config(override_specs=override_specs, default_config_path=config_path)
    return [record.getMessage() for record in caplog.records if record.name == "server.config"]


def test_load_config_warns_once_naming_every_unrecognized_key(tmp_path, caplog):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "sever:\n"
        "  port: 9000\n"
        "api:\n"
        "  include_dumy_data: true\n"
        "  homeworld_locator:\n"
        "    min_baseline_clan: 8000\n",
        encoding="utf-8",
    )
    warnings = _load_config_warnings(caplog, cfg, ["bff.show_inital_game=628580"])
    assert len(warnings) == 1
    _, _, listed_paths = warnings[0].partition(": ")
    assert listed_paths.split(", ") == [
        "sever",
        "api.include_dumy_data",
        "api.homeworld_locator.min_baseline_clan",
        "bff.show_inital_game",
    ]


def test_load_config_unrecognized_key_warning_omits_the_value(tmp_path, caplog):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("api:\n  credentials_obfuscation_secrte: hunter2\n", encoding="utf-8")
    warnings = _load_config_warnings(caplog, cfg)
    assert len(warnings) == 1
    assert "api.credentials_obfuscation_secrte" in warnings[0]
    assert "hunter2" not in caplog.text


def test_load_config_unresolvable_interpolation_in_ignored_section_still_loads(tmp_path, caplog):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("notes:\n  path: ${missing.key}\n", encoding="utf-8")
    warnings = _load_config_warnings(caplog, cfg)
    assert len(warnings) == 1
    assert "notes" in warnings[0]


def test_load_config_null_nested_section_does_not_warn(tmp_path, caplog):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("api:\n  homeworld_locator: null\n", encoding="utf-8")
    assert _load_config_warnings(caplog, cfg) == []


def test_load_config_checked_in_config_has_no_unrecognized_keys(caplog):
    checked_in_config = REPO_ROOT / DEFAULT_CONFIG_FILENAME
    assert checked_in_config.is_file()
    assert _load_config_warnings(caplog, checked_in_config) == []
