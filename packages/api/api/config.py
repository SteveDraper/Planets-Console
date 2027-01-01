"""Core API sub-config: storage and API behaviour. Set by server from amalgamated config."""

from dataclasses import dataclass, field

from api.console_release import ConsolePlatform, SemVer

_config: "ApiConfig | None" = None

SET_IN_CODE = "set_in_code"
"""Field metadata key: the process sets this field, so config files and overrides cannot."""


@dataclass(frozen=True)
class HomeworldLocatorConfig:
    """Server-side analytic policy for the homeworld locator (YAML, not SPA UI)."""

    min_baseline_clans: int = 10_000
    """Floor for homeworld baseline profile clan matching."""

    origin_distance_evidence_lambda: float = 0.95
    """Absolute-turn weight base for soft origin-distance evidence in layout-prior cost.

    On nonempty turn ``t``, ``E = (E + w(t) e_t) / (1 + w(t))`` with ``w(t) = λ^t``.
    Valid range ``(0, 1]``.
    """

    layout_prior_solver: str = "anneal"
    """Layout-prior discrete solver: ``anneal`` (default) or ``enumerate``."""

    layout_prior_budget_ms: int = 1000
    """Wall-clock SA budget for ``anneal`` (DeadlineStopGate). Conservative
    interactive default for dense circular maps (~680224-class); enumerate
    ignores this. Tune up if materialize has spare latency headroom.
    """

    cluster_fow_density_credit_multiplier: float = 1.0
    """Multiplier on FoW density credit for homeworld cluster candidature.

    Effective credit is ``density × unobserved_band_area × multiplier``, then
    capped per band at the remaining map-gen deficit. Valid range ``>= 0``.
    Absent YAML key uses ``1.0``.
    """

    use_player_homeworld_sidebar: bool = False
    """When true, suppress homeworld sector ``regionOverlays`` emission.

    Circular/epic games then behave like no-sector games for map paint (player
    sidebar UX). Layout-prior and sector partition keep their geometry gates;
    only overlay emission is forced empty. Default false preserves legacy
    sector wedges.
    """


@dataclass(frozen=True)
class InstalledConsolePackage:
    """The console package this process runs from."""

    version: SemVer
    platform: ConsolePlatform


@dataclass(frozen=True)
class ApiConfig:
    """Configuration for the Core REST API layer."""

    storage_backend: str = "ephemeral"
    """Backend key: 'ephemeral' (in-memory) or 'file' (breakpoint JSON under storage_root)."""

    storage_root: str = "./.data"
    """Root directory for the file backend. Ignored when storage_backend is ephemeral."""

    storage_asset_path: str | None = None
    """Optional path to JSON asset for ephemeral backend. If unset, store starts empty."""

    storage_small_document_lru_maxsize: int = 256
    """File-backend cache entries for breakpoint documents under 128 KB.

    Absent YAML leaves this default. The cache is built with the resolved int.
    """

    storage_large_document_lru_maxsize: int = 16
    """File-backend cache entries for breakpoint documents of 128 KB and above.

    Absent YAML leaves this default. The cache is built with the resolved int.
    """

    include_dummy_data: bool = False
    """Seed the store with sample game data on startup. For development/testing only."""

    planets_api_base_url: str = "https://api.planets.nu"
    """Base URL for Planets.nu HTTP API (login, loadinfo, etc.)."""

    compute_diagnostics: bool = False
    """Enable compute orchestrator diagnostics observer and BFF control endpoints."""

    compute_diagnostics_start_frozen: bool = False
    """When compute_diagnostics is on, arm freeze on first shell/game contact (empty allowlist)."""

    compute_diagnostics_timeline_capacity: int = 5000
    """Ring-buffer capacity for the compute concurrency timeline (drop oldest on wrap)."""

    credentials_obfuscation_secret: str | None = None
    """Optional secret mixed into HKDF when wrapping account API keys at rest."""

    homeworld_locator: HomeworldLocatorConfig = field(default_factory=HomeworldLocatorConfig)
    """Homeworld locator policy (baseline clans, soft evidence λ, FoW, sidebar, layout-prior)."""

    installed_console_package: InstalledConsolePackage | None = field(
        default=None, metadata={SET_IN_CODE: True}
    )
    """Set by the process host of an installed console package; None for every other launch."""


def get_config() -> ApiConfig:
    """Return the current API config. Defaults if not yet set by server."""
    global _config
    if _config is None:
        _config = ApiConfig()
    return _config


def set_config(cfg: ApiConfig) -> None:
    """Set the API config (called by server at startup)."""
    global _config
    _config = cfg
