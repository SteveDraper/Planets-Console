"""Amalgamated config loading with default .config.yaml and --config overrides."""

from __future__ import annotations

import logging
from dataclasses import dataclass, is_dataclass
from pathlib import Path
from typing import Any, get_type_hints

from api.config import ApiConfig, HomeworldLocatorConfig
from bff.config import BffConfig
from omegaconf import OmegaConf

from server.console_data_directory import (
    packaged_file_backend_override_specs,
    packaged_operator_config_path,
)

_LOGGER = logging.getLogger(__name__)

DEFAULT_CONFIG_FILENAME = ".config.yaml"


@dataclass
class ServerConfig:
    """Server process: bind host and port."""

    host: str = "127.0.0.1"
    port: int = 8000


@dataclass
class RootConfig:
    """Amalgamated config: server, api, and bff sub-configs."""

    server: ServerConfig
    api: ApiConfig
    bff: BffConfig


def _find_default_config() -> Path | None:
    """Search cwd and parents for .config.yaml."""
    p = Path.cwd()
    for _ in range(10):
        candidate = p / DEFAULT_CONFIG_FILENAME
        if candidate.is_file():
            return candidate
        parent = p.parent
        if parent == p:
            break
        p = parent
    return None


def _parse_literal(value: str) -> str | int | float | bool:
    """Parse a literal value: int, float, bool, or string."""
    if value.lower() in ("true", "yes"):
        return True
    if value.lower() in ("false", "no"):
        return False
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    return value


def _parse_override_spec(spec: str) -> tuple[str, str | tuple[str, str]]:
    """
    Parse one --config spec. Returns (key, value).
    - '@path' -> ('@', path)  full config replacement
    - 'key.path.leaf=literal' -> ('key.path.leaf', literal)
    - 'key.path=@path' -> ('key.path', ('@', path))  substructure from file
    """
    spec = spec.strip()
    if spec.startswith("@"):
        return ("@", spec[1:].strip())
    if "=" not in spec:
        raise ValueError(f"Invalid --config spec (expected key=value or key=@file): {spec!r}")
    key, _, value = spec.partition("=")
    key = key.strip().rstrip(".")
    value = value.strip()
    if value.startswith("@"):
        return (key, ("@", value[1:].strip()))
    return (key, value)


def _apply_override(conf: Any, key: str, value: str | tuple[str, str]) -> None:
    """Apply one override to OmegaConf. conf is modified in place."""
    if key == "@":
        raise ValueError("Full config replace (@file) must be applied separately")
    if isinstance(value, tuple):
        # key=@file: load file and set substructure
        _, path = value
        sub = OmegaConf.load(path)
        OmegaConf.update(conf, key, sub, merge=True)
    else:
        # leaf=literal: spec allows only leaf overrides
        existing = OmegaConf.select(conf, key, default=None)
        if existing is not None and (OmegaConf.is_config(existing) or OmegaConf.is_list(existing)):
            raise ValueError(
                f"Override {key}=<value> is for leaf values only; {key} is a nested "
                "structure (use key=@file to replace)"
            )
        OmegaConf.update(conf, key, _parse_literal(value), merge=False)


def _unrecognized_config_keys(raw: dict[Any, Any], config_cls: type) -> list[str]:
    """Return dotted paths of ``raw`` keys that are not fields of ``config_cls``.

    Descends into fields that are themselves config dataclasses. An unrecognized
    section is listed once, without its contents.
    """
    field_types = get_type_hints(config_cls)
    unrecognized: list[str] = []
    for key, value in raw.items():
        if key not in field_types:
            unrecognized.append(str(key))
        elif is_dataclass(field_types[key]) and isinstance(value, dict):
            nested = _unrecognized_config_keys(value, field_types[key])
            unrecognized.extend(f"{key}.{path}" for path in nested)
    return unrecognized


def _require_api_bool(api_dict: dict[str, Any], key: str, default: bool) -> bool:
    """Return a boolean ``api.<key>``; raise TypeError on a non-bool value."""
    raw = api_dict.get(key, default)
    if not isinstance(raw, bool):
        raise TypeError(f"api.{key} must be a boolean, got {type(raw).__name__}: {raw!r}")
    return raw


def _require_api_positive_int(api_dict: dict[str, Any], key: str, default: int) -> int:
    """Return a positive ``api.<key>``; raise when the value is not an int >= 1."""
    raw = api_dict.get(key, default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError(f"api.{key} must be an int, got {type(raw).__name__}: {raw!r}")
    if raw < 1:
        raise ValueError(f"api.{key} must be >= 1, got {raw}")
    return raw


def _parse_api_storage_root(raw: object) -> str:
    """Return storage_root; null or missing uses ApiConfig default."""
    default = ApiConfig().storage_root
    if raw is None:
        return default
    if isinstance(raw, str):
        stripped = raw.strip()
        return stripped if stripped else default
    raise TypeError(f"api.storage_root must be a string or null, got {type(raw).__name__}: {raw!r}")


def _parse_homeworld_locator_config(raw: object) -> HomeworldLocatorConfig:
    """Parse api.homeworld_locator nested policy; missing/empty uses defaults."""
    defaults = HomeworldLocatorConfig()
    if raw is None:
        return defaults
    if not isinstance(raw, dict):
        raise TypeError(
            f"api.homeworld_locator must be a mapping or null, got {type(raw).__name__}: {raw!r}"
        )
    min_clans = raw.get("min_baseline_clans", defaults.min_baseline_clans)
    if isinstance(min_clans, bool) or not isinstance(min_clans, int):
        raise TypeError(
            f"api.homeworld_locator.min_baseline_clans must be an int, got "
            f"{type(min_clans).__name__}: {min_clans!r}"
        )
    if min_clans < 0:
        raise ValueError(f"api.homeworld_locator.min_baseline_clans must be >= 0, got {min_clans}")
    lambda_raw = raw.get(
        "origin_distance_evidence_lambda",
        defaults.origin_distance_evidence_lambda,
    )
    if isinstance(lambda_raw, bool) or not isinstance(lambda_raw, (int, float)):
        raise TypeError(
            f"api.homeworld_locator.origin_distance_evidence_lambda must be a number, got "
            f"{type(lambda_raw).__name__}: {lambda_raw!r}"
        )
    evidence_lambda = float(lambda_raw)
    if not (0.0 < evidence_lambda <= 1.0):
        raise ValueError(
            "api.homeworld_locator.origin_distance_evidence_lambda must be in (0, 1], "
            f"got {evidence_lambda}"
        )
    solver = raw.get("layout_prior_solver", defaults.layout_prior_solver)
    if not isinstance(solver, str):
        raise TypeError(
            f"api.homeworld_locator.layout_prior_solver must be a string, got "
            f"{type(solver).__name__}: {solver!r}"
        )
    known_solvers = frozenset({"anneal", "enumerate"})
    if solver not in known_solvers:
        known = ", ".join(sorted(known_solvers))
        raise ValueError(
            f"api.homeworld_locator.layout_prior_solver must be one of: {known}, got {solver!r}"
        )
    budget_ms = raw.get("layout_prior_budget_ms", defaults.layout_prior_budget_ms)
    if isinstance(budget_ms, bool) or not isinstance(budget_ms, int):
        raise TypeError(
            f"api.homeworld_locator.layout_prior_budget_ms must be an int, got "
            f"{type(budget_ms).__name__}: {budget_ms!r}"
        )
    if budget_ms < 0:
        raise ValueError(
            f"api.homeworld_locator.layout_prior_budget_ms must be >= 0, got {budget_ms}"
        )
    credit_raw = raw.get(
        "cluster_fow_density_credit_multiplier",
        defaults.cluster_fow_density_credit_multiplier,
    )
    if isinstance(credit_raw, bool) or not isinstance(credit_raw, (int, float)):
        raise TypeError(
            f"api.homeworld_locator.cluster_fow_density_credit_multiplier must be a number, "
            f"got {type(credit_raw).__name__}: {credit_raw!r}"
        )
    credit_multiplier = float(credit_raw)
    if credit_multiplier < 0.0:
        raise ValueError(
            "api.homeworld_locator.cluster_fow_density_credit_multiplier must be >= 0, "
            f"got {credit_multiplier}"
        )
    sidebar_raw = raw.get(
        "use_player_homeworld_sidebar",
        defaults.use_player_homeworld_sidebar,
    )
    if not isinstance(sidebar_raw, bool):
        raise TypeError(
            f"api.homeworld_locator.use_player_homeworld_sidebar must be a boolean, got "
            f"{type(sidebar_raw).__name__}: {sidebar_raw!r}"
        )
    return HomeworldLocatorConfig(
        min_baseline_clans=min_clans,
        origin_distance_evidence_lambda=evidence_lambda,
        layout_prior_solver=solver,
        layout_prior_budget_ms=budget_ms,
        cluster_fow_density_credit_multiplier=credit_multiplier,
        use_player_homeworld_sidebar=sidebar_raw,
    )


def load_config(
    override_specs: list[str] | None = None,
    *,
    default_config_path: Path | None = None,
    discover_default: bool = True,
) -> RootConfig:
    """
    Load amalgamated config: default .config.yaml plus optional overrides.

    override_specs: list of strings from --config
        (e.g. ['api.storage_backend=file', 'bff=@bff.yaml']).
    default_config_path: if set and the path is a file, use this as base
        instead of searching for .config.yaml.
    discover_default: when True (clone / ``run_dev`` / ``run_deploy``), cwd-walk
        for ``.config.yaml`` if no explicit base file is given. Packaged launch
        uses ``load_packaged_config``, which passes False here and instead
        loads optional ``.config.yaml`` from the console data directory.
    """
    override_specs = override_specs or []
    # Resolve full-file replacements first (last @file wins)
    full_replace_path: str | None = None
    other_overrides: list[tuple[str, str | tuple[str, str]]] = []
    for spec in override_specs:
        key, value = _parse_override_spec(spec)
        if key == "@":
            full_replace_path = value  # always str for "@path" spec
        else:
            other_overrides.append((key, value))

    # Base config
    if full_replace_path is not None:
        conf = OmegaConf.load(full_replace_path)
    elif default_config_path is not None and default_config_path.is_file():
        conf = OmegaConf.load(default_config_path)
    else:
        found = _find_default_config() if discover_default else None
        if found is not None:
            conf = OmegaConf.load(found)
        else:
            conf = OmegaConf.create({"server": {}, "api": {}, "bff": {}})

    # Ensure server, api, and bff exist
    if "server" not in conf:
        OmegaConf.update(conf, "server", {}, merge=True)
    if "api" not in conf:
        OmegaConf.update(conf, "api", {}, merge=True)
    if "bff" not in conf:
        OmegaConf.update(conf, "bff", {}, merge=True)

    # Apply overrides in order
    for key, value in other_overrides:
        if isinstance(value, tuple):
            _apply_override(conf, key, value)
        else:
            # Leaf override: validate we're not setting a non-leaf
            # (OmegaConf allows it but spec says leaf only)
            _apply_override(conf, key, value)

    # Unresolved, so an interpolation in an ignored section cannot stop startup.
    # Paths only: the value under a misspelt key can be a secret.
    unresolved = OmegaConf.to_container(conf, resolve=False)
    unrecognized = _unrecognized_config_keys(unresolved, RootConfig)
    if unrecognized:
        _LOGGER.warning("Unrecognized config keys: %s", ", ".join(unrecognized))

    # Convert to RootConfig with typed sub-configs
    server_dict = OmegaConf.to_container(conf.server, resolve=True) or {}
    api_dict = OmegaConf.to_container(conf.api, resolve=True) or {}
    bff_dict = OmegaConf.to_container(conf.bff, resolve=True) or {}
    server_config = ServerConfig(
        host=str(server_dict.get("host", ServerConfig().host)),
        port=int(server_dict.get("port", ServerConfig().port)),
    )
    include_dummy = _require_api_bool(
        api_dict, "include_dummy_data", ApiConfig().include_dummy_data
    )
    raw_compute_diag = _require_api_bool(
        api_dict, "compute_diagnostics", ApiConfig().compute_diagnostics
    )
    raw_start_frozen = _require_api_bool(
        api_dict,
        "compute_diagnostics_start_frozen",
        ApiConfig().compute_diagnostics_start_frozen,
    )
    raw_remap_interpreter = _require_api_bool(
        api_dict,
        "remap_interpreter_backend_to_thread",
        ApiConfig().remap_interpreter_backend_to_thread,
    )
    raw_timeline_capacity = _require_api_positive_int(
        api_dict,
        "compute_diagnostics_timeline_capacity",
        ApiConfig().compute_diagnostics_timeline_capacity,
    )
    small_document_lru_maxsize = _require_api_positive_int(
        api_dict,
        "storage_small_document_lru_maxsize",
        ApiConfig().storage_small_document_lru_maxsize,
    )
    large_document_lru_maxsize = _require_api_positive_int(
        api_dict,
        "storage_large_document_lru_maxsize",
        ApiConfig().storage_large_document_lru_maxsize,
    )
    raw_cred_secret = api_dict.get(
        "credentials_obfuscation_secret",
        ApiConfig().credentials_obfuscation_secret,
    )
    if raw_cred_secret is not None and not isinstance(raw_cred_secret, str):
        raise TypeError(
            f"api.credentials_obfuscation_secret must be a string or null, got "
            f"{type(raw_cred_secret).__name__}: {raw_cred_secret!r}"
        )
    if isinstance(raw_cred_secret, str) and raw_cred_secret == "":
        cred_secret: str | None = None
    else:
        cred_secret = raw_cred_secret
    api_config = ApiConfig(
        storage_backend=str(api_dict.get("storage_backend", ApiConfig().storage_backend)),
        storage_root=_parse_api_storage_root(api_dict.get("storage_root")),
        storage_asset_path=api_dict.get("storage_asset_path"),
        storage_small_document_lru_maxsize=small_document_lru_maxsize,
        storage_large_document_lru_maxsize=large_document_lru_maxsize,
        include_dummy_data=include_dummy,
        planets_api_base_url=str(
            api_dict.get("planets_api_base_url", ApiConfig().planets_api_base_url)
        ),
        compute_diagnostics=raw_compute_diag,
        compute_diagnostics_start_frozen=raw_start_frozen,
        compute_diagnostics_timeline_capacity=raw_timeline_capacity,
        remap_interpreter_backend_to_thread=raw_remap_interpreter,
        credentials_obfuscation_secret=cred_secret,
        homeworld_locator=_parse_homeworld_locator_config(api_dict.get("homeworld_locator")),
    )
    cors = bff_dict.get("cors_origins")
    if isinstance(cors, list):
        cors_tuple = tuple(str(o) for o in cors)
    else:
        cors_tuple = getattr(
            BffConfig(),
            "cors_origins",
            ("http://localhost:5173", "http://127.0.0.1:5173"),
        )
    raw_show = bff_dict.get("show_initial_game")
    if raw_show is None:
        show_initial_game: str | None = None
    elif isinstance(raw_show, bool):
        raise TypeError(
            f"bff.show_initial_game must be a string or null, got boolean: {raw_show!r}"
        )
    elif isinstance(raw_show, int):
        show_initial_game = str(raw_show)
    elif isinstance(raw_show, str):
        stripped = raw_show.strip()
        show_initial_game = stripped if stripped else None
    else:
        raise TypeError(
            f"bff.show_initial_game must be a string, int, or null, got "
            f"{type(raw_show).__name__}: {raw_show!r}"
        )
    raw_db = bff_dict.get("diagnostics_buffer_size", BffConfig().diagnostics_buffer_size)
    if isinstance(raw_db, bool):
        raise TypeError(
            f"bff.diagnostics_buffer_size must be an int, got {type(raw_db).__name__}: {raw_db!r}"
        )
    if isinstance(raw_db, float) and raw_db.is_integer():
        raw_db = int(raw_db)
    if not isinstance(raw_db, int):
        raise TypeError(
            f"bff.diagnostics_buffer_size must be an int, got {type(raw_db).__name__}: {raw_db!r}"
        )
    if raw_db < 0:
        raise ValueError(f"bff.diagnostics_buffer_size must be >= 0, got {raw_db}")
    bff_config = BffConfig(
        cors_origins=cors_tuple,
        show_initial_game=show_initial_game,
        diagnostics_buffer_size=raw_db,
    )
    return RootConfig(server=server_config, api=api_config, bff=bff_config)


def load_packaged_config(override_specs: list[str] | None = None) -> RootConfig:
    """Load amalgamated config for packaged console launch.

    File backend at the OS console data directory; no cwd-walk of
    ``.config.yaml``. If ``{console data directory}/.config.yaml`` exists, it
    is the base amalgamated file (survives install-over). Packaged storage
    specs then apply, then extra ``override_specs`` (later wins).
    """
    operator_config = packaged_operator_config_path()
    default_config_path = operator_config if operator_config.is_file() else None
    if default_config_path is not None:
        _LOGGER.info("Loading packaged operator config from %s", default_config_path)
    specs = list(packaged_file_backend_override_specs())
    if override_specs:
        specs.extend(override_specs)
    return load_config(
        override_specs=specs,
        default_config_path=default_config_path,
        discover_default=False,
    )
