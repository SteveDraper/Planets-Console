# Backend configuration

The backend process (API + BFF) uses an **amalgamated config** with sub-configs for the server process, Core API, and BFF. A default file is searched for automatically; any part of the config can be overridden from the command line.

## Default config file

- **Filename:** `.config.yaml`
- **Search order:** The process looks for `.config.yaml` in the current working directory, then in each parent directory (up to 10 levels). The first file found is used as the base config.
- **If none is found:** The base config is empty; defaults come from the `server`, `api`, and `bff` config dataclasses (see below).

The repository includes a default `.config.yaml` at the project root so that running the server from the repo uses it unless overrides are given. Packaged launch (`serve --packaged` / `load_packaged_config()`) skips this **cwd** search. It still loads an optional `.config.yaml` from the **console data directory** when that file exists (see [Packaged console data directory](#packaged-console-data-directory)).

## Config structure

The amalgamated config has three top-level keys:

| Section  | Purpose |
|----------|--------|
| `server` | Bind host and port |
| `api`    | Core REST API (storage backend, asset path) |
| `bff`    | BFF layer (CORS origins, SPA bootstrap options) |

### `server` (process)

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `host` | string | `127.0.0.1` | Bind host for the HTTP server. |
| `port` | integer | 8000 | Bind port for the HTTP server. |

### `api` (Core API)

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `storage_backend` | string | `ephemeral` | Backend identifier: `ephemeral` (in-memory) or `file` (durable JSON under `storage_root`). See [ADR 0001](adr/0001-breakpoint-file-storage.md). |
| `storage_root` | string | `./.data` | Root directory for the file backend. Ignored when `storage_backend` is `ephemeral`. Created on first write if missing. Gitignored in the repo. **Console package** launch does not use this default; see [Packaged console data directory](#packaged-console-data-directory). |
| `storage_asset_path` | string or null | null | **Ephemeral only:** path to a JSON file whose object is a current-layout logical tree used to initialise the in-memory store. Migrations do not run over it. A file that contains the `meta` namespace fails startup. If null, the store starts empty. If set, the path must exist and be a file (otherwise startup fails). |
| `storage_small_document_lru_maxsize` | integer | `256` | File-backend entries for breakpoint documents under 128 KB. Absent YAML uses `256`. Must be `>= 1`. |
| `storage_large_document_lru_maxsize` | integer | `16` | File-backend entries for breakpoint documents of 128 KB and above. Absent YAML uses `16`. Must be `>= 1`. |
| `include_dummy_data` | bool | false | When true, seed sample game data (game 628580, turn 111) on startup **only for paths that are not already present** (idempotent skip-if-present). For development and testing only. |
| `compute_diagnostics` | bool | false | Enable the Diagnostics **Compute** tab (orchestrator snapshot, concurrency timeline, freeze/single-step). Off by default, including in the console package. |
| `compute_diagnostics_start_frozen` | bool | false | When compute diagnostics are on, arm freeze mode on first shell/game contact. |
| `compute_diagnostics_timeline_capacity` | integer | `5000` | Ring-buffer capacity for the compute concurrency timeline (drop oldest on wrap). Must be `>= 1`. |
| `credentials_obfuscation_secret` | string or null | null | Optional secret mixed into HKDF when wrapping **account API keys** at rest. When null, derivation uses the OS native machine id only. See [ADR 0007](adr/0007-account-api-key-and-silent-login.md) and [design-account-api-key-and-silent-login.md](design-account-api-key-and-silent-login.md). |
| `homeworld_locator` | object | see below | Server-side **homeworld locator config** (YAML, not SPA UI). Nested fields below. |
| `homeworld_locator.min_baseline_clans` | integer | `10000` | Floor clan count for **homeworld baseline profile** matching (below default `homeworldclans`, above casual colonies). |
| `homeworld_locator.origin_distance_evidence_lambda` | float | `0.95` | Absolute-turn soft-evidence update weight base λ: on nonempty turn `t`, `E = (E + w e_t) / (1 + w)` with `w = λ^t`. Empty turns leave `E` unchanged. Valid range `(0, 1]`. Default keeps useful mid-game updates (~T4-T20 standard / ~T5-T30 epic) while late updates stay weak. |
| `homeworld_locator.layout_prior_solver` | string | `anneal` | Layout-prior discrete solver: `anneal` (greedy + seeded SA + sample-grid refine, production default) or `enumerate` (`EnumeratingLayoutPriorSolver`, ≤4 nearest-mid product; emergency / regression). Switching solver is an ops concern and typically pairs with understanding `LAYOUT_PRIOR_ALGORITHM_VERSION` cache invalidation. |
| `homeworld_locator.layout_prior_budget_ms` | integer | `1000` | Wall-clock SA budget (ms) for `anneal` via `DeadlineStopGate`. Enumerate ignores this. **Default rationale:** enough wall-clock for budget-progress cooling to escape early local minima on dense circular maps (663307-class T10/T11); not a CI wall-clock assert. Lower only after measuring anneal quality vs latency on target hardware. |
| `homeworld_locator.cluster_fow_density_credit_multiplier` | float | `1.0` | Multiplier on **homeworld cluster constraint** FoW density credit: effective credit is `density × unobserved_band_area × multiplier`, then capped per band at the remaining map-gen deficit. Valid range `>= 0`. Absent YAML key uses `1.0`. |
| `homeworld_locator.use_player_homeworld_sidebar` | bool | `false` | When true, Core suppresses homeworld sector `regionOverlays` emission end-to-end (`build_homeworld_sector_overlays_for_turn` returns empty even when a viewpoint pin would otherwise make emission eligible). Circular/epic games then behave like no-sector games for map wedges. When sector wedges are absent (this flag or natural ineligibility), Core may still emit planet-centered `homeworld-planet-envelope` overlays for sidebar-qualifying candidates; FE **Show overlays** gates paint. Default false keeps legacy sector wedges. |

### `bff` (BFF)

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `cors_origins` | list of strings | `["http://localhost:5173", "http://127.0.0.1:5173"]` | Allowed CORS origins for the SPA. |
| `show_initial_game` | string, int, or null | null | When set to a non-empty string (numeric ids may be written unquoted in YAML), the SPA loads that **stored** game id without login via `GET /bff/shell/bootstrap` and stored game info. Requires the game (and turn) to exist in storage; pair with `api.include_dummy_data` for the sample game in dev. See [Frontend and backend state](design-frontend-and-backend-state.md). |

Example `.config.yaml`:

```yaml
server:
  host: "127.0.0.1"
  port: 8000

api:
  storage_backend: file
  storage_root: ./.data      # durable store (gitignored); use ephemeral in CI/tests
  storage_asset_path: null   # ephemeral only; ignored for file backend
  include_dummy_data: true   # seed sample paths if missing (set false for production)
  homeworld_locator:
    min_baseline_clans: 10000
    origin_distance_evidence_lambda: 0.95
    layout_prior_solver: anneal
    layout_prior_budget_ms: 1000
    cluster_fow_density_credit_multiplier: 1.0
    use_player_homeworld_sidebar: false

bff:
  cors_origins:
    - http://localhost:5173
    - http://127.0.0.1:5173
  # show_initial_game: "628580"   # optional SPA auto-load of a stored game id (dev)
```

### Unrecognized keys

A key that is not a field of the config dataclasses is ignored and startup continues. The loader logs one warning that lists every such key by its dotted path, for example `Unrecognized config keys: sever, api.include_dumy_data`. It covers whole sections, nested keys, and `--config` overrides, and it never includes values, because a misspelt key can hold a secret. `serve` prints the warning to stderr; the packaged app writes it to `logs/process-host.log` in the console data directory.

## Command-line overrides

The server accepts one or more **`--config`** (or **`-c`**) options. Each value is an override spec. Specs are applied in order after loading the base config (from `.config.yaml` or from a full replacement; see below). **`--packaged`** skips cwd `.config.yaml` discovery and loads via `load_packaged_config()` (optional console-data-directory `.config.yaml`, then packaged storage specs); extra `--config` specs still apply after those (later wins). `--config` alone is not packaged launch.

### Syntax

1. **Override a leaf value**  
   `--config key.path.to.leaf=<value>`  
   Sets a single field. The target must be a leaf (not a nested object or list); otherwise an error is raised.  
   `<value>` is parsed as a literal: `true`/`false`/`yes`/`no` → boolean; numeric → int/float; otherwise string.  
   Examples:  
   `--config server.port=9000`  
   `--config api.storage_asset_path=/path/to/store.json`

2. **Override a substructure from a file**  
   `--config key.path=@filepath`  
   Replaces (or sets) the config at `key.path` with the contents of the given YAML/JSON file. Use this to override a whole section (e.g. `bff=@bff-override.yaml`).  
   Example:  
   `--config bff=@bff-override.yaml`

3. **Replace the entire config**  
   `--config @filepath`  
   Ignores the default `.config.yaml` and uses the given file as the full config. If multiple `@filepath` specs are given, the last one wins.  
   Example:  
   `--config @production.yaml`

Options can be combined and repeated. Later specs override earlier ones for the same paths.

### Examples

Run with default config (`.config.yaml` from cwd or parents):

```bash
uv run serve
# or: python -m server.cli
```

Packaged console launch (file backend at the OS console data directory; no `.config.yaml` discovery):

```bash
uv run serve --packaged
```

Override bind port or API asset path:

```bash
uv run serve --config server.port=9000
uv run serve --config api.storage_asset_path=/var/data/store.json
```

Override the whole BFF section from a file:

```bash
uv run serve -c bff=@config/bff.yaml
```

Use a completely different config file:

```bash
uv run serve -c @/etc/planets-console/config.yaml
```

Multiple overrides (later wins for overlapping paths):

```bash
uv run serve -c api.storage_asset_path=/data/store.json -c bff=@bff.yaml
```

## How it’s used

- Config is loaded at server startup in the CLI (before uvicorn runs). The amalgamated config is built; then `server` host/port are used for the uvicorn bind, and `api` and `bff` sub-configs are passed into their layers via `set_config()`.
- The CLI uses `server.host` and `server.port` for `uvicorn.run(host=..., port=...)`, and passes `timeout_graceful_shutdown=5` so SIGTERM does not wait forever on NDJSON/MCP streams. That cap applies to every `serve` process, including deploy (`scripts/run_deploy.sh` execs `uv run serve`). The Core API uses `api` config for storage (e.g. `get_storage()` reads `storage_backend`, `storage_root`, and `storage_asset_path`, and passes `storage_small_document_lru_maxsize` and `storage_large_document_lru_maxsize` into the file backend as required cache caps). The storage package does not read global config. The BFF uses `bff` config (e.g. CORS middleware uses `cors_origins`).
- Repo `.config.yaml` uses `file` + `storage_root: ./.data` for local dev. Unit tests and CI fixtures set `storage_backend: ephemeral` explicitly. The **console package** does not load the repo file; it may load `.config.yaml` from the console data directory (see below).
- Implementation lives in: `packages/server/server/config.py` (loading, `load_packaged_config`, override parsing, and `ServerConfig`), `packages/api/api/config.py` (API sub-config), `packages/bff/bff/config.py` (BFF sub-config), `packages/server/server/console_data_directory.py` (OS console data directory Path helper), `packages/server/server/process_host/` (packaged **process host**), `scripts/bundle_console_package.py` (**bundler** collect policy).

## Packaged console data directory

A **console package** process points the **file backend** `storage_root` (and support logs) at the OS per-user **console data directory**, not `./.data` and not a next-to-exe store. Paths are expanded in process (`~` / `%LOCALAPPDATA%`); they are not frozen into YAML at CI time. The **installer wrapper** does not write or patch config. Install-over and uninstall must not delete this directory.

Optional operator config: if `{console data directory}/.config.yaml` exists, packaged launch loads it as the amalgamated base (same shape as the repo file), then applies packaged `api.storage_backend=file` and `api.storage_root=<data directory>` (those two always win over the file), then any extra `--config` specs. That is how to turn on **compute diagnostics** on an installed app without rebuilding; the file survives install-over. Example:

```yaml
api:
  compute_diagnostics: true
```

macOS path: `~/Library/Application Support/Planets Console/.config.yaml`. Windows: `%LOCALAPPDATA%\Planets Console\.config.yaml`. Restart the app after creating or editing the file. Do not put this YAML inside the `.app` / install tree -- that is replaced on install-over and is not read.

| OS | Console data directory |
|----|------------------------|
| macOS | `~/Library/Application Support/Planets Console/` |
| Windows | `%LOCALAPPDATA%\Planets Console\` |

Repo `.config.yaml` and `ApiConfig.storage_root` stay `./.data` for clone / `run_dev` / `run_deploy`. The code default does not change.

Packaged launch uses one loader: `load_packaged_config()` (CLI: `serve --packaged`). That call sets `api.storage_backend=file` and `api.storage_root` to the console data directory, does not cwd-walk `.config.yaml`, and loads `{console data directory}/.config.yaml` when present. Extra `--config` specs may still apply after the packaged defaults (later wins). `console_data_directory()` is the Path helper for logs, lock files, and that operator YAML; it does not by itself load config. The **process host** (`python -m server.process_host`, and the PyInstaller freeze script `process_host_entry.py`) invokes this loader, forces bind `127.0.0.1`, tries port 8000 then the next free port, **listen-then-open**s `http://127.0.0.1:<port>/` after `GET /health`, and writes support logs plus a single-instance lock under this directory. `--no-browser` skips that open and dock reopen so a measurement client is the only table-stream session. Install-over and uninstall must not delete this directory.

## Process host and bundler

The v1 **console package** is a PyInstaller 6.15+ onedir `--windowed` tree plus a thin **process host** ([ADR 0027](adr/0027-console-package-bundler-and-process-host.md), [ADR 0029](adr/0029-console-package-identity-and-install-over.md)). The SPA stays in the default browser. OS Quit / Cmd-Q / taskbar Close / Alt-F4 set uvicorn `should_exit`, join that thread (5s graceful cap), release the single-instance lock, and `os._exit` so CPython does not GC the packaged heap. Closing the browser does not stop the server.

A frozen process host installs a **console updater** built with its version (from the bundled sidecar) and platform. That turns on the update check: `GET /bff/shell/bootstrap` reports `canCheckForUpdates`, and `GET /bff/console-update/check` asks GitHub for the latest release, once per call and never on its own. `GET /bff/console-update/state` returns the state of the one update the process can have under way, and `POST /bff/console-update/start` (body `{"version": "x.y.z"}`), `/cancel`, `/dismiss` and `/restart` change it; each returns the new state. `start` answers 409 for a version that the last check did not offer. Every other launch (`serve`, `serve --packaged`, `python -m server.process_host` from source) has no updater, and all of these answer 404. No config setting turns them on. The check lives in `packages/api/api/services/console_updater.py`, and the process slot that holds the updater in `console_update_service.py`; a failed one logs its cause to `logs/process-host.log`.

The `POST` routes answer 403 unless the request comes from the page that this server serves: `Host` must be `127.0.0.1`, `localhost` or `[::1]`, and `Origin` must be `http://` plus that `Host` (`packages/bff/bff/same_origin.py`). `bff.cors_origins` does not widen this. So they also refuse a page from the Vite dev server, whose proxy rewrites `Host` but not `Origin`; a source run has no updater in any case.

The process host sets the updater up in `packages/server/server/process_host/console_update_setup.py`. On macOS it also gives the updater an installer (`packages/server/server/process_host/macos_installer.py`), which stages a new version in a hidden `.planets-console-update-*` folder beside the installed app and exchanges the two apps after the server has stopped ([ADR 0029](adr/0029-console-package-identity-and-install-over.md)). The next launch deletes what earlier updates left there. A failure is logged to the same file, including one to reopen the app. It never touches the console data directory.

On Windows the installer is `packages/server/server/process_host/windows_installer.py`. It keeps the downloaded setup program in `updates\update-*` in the console data directory and starts it after the server has stopped. Setup writes its own log to `logs\setup.log`, which the next update replaces. Updates are refused as `not_installed` when the app does not run from the folder that setup registered for this user, such as a copied folder. The next healthy launch deletes the `updates\update-*` folders. If the version did not change, that launch starts with the failure `install_failed`. No setting controls updates on either platform.

Local bundle (requires `cd packages/frontend && npm run build` first):

```bash
make bundle_console_package
```

That runs `scripts/bundle_console_package.py` / `scripts/console_package.spec`. Collect policy ships the prebuilt SPA (`packages/frontend/dist`), runtime `assets/analytics/`, and a one-line version sidecar -- not tests, `scripts/`, `docs/`, or frontend `src/`. Identity: display name **Planets Console**, `CFBundleIdentifier` `com.github.stevedraper.planets-console`, `AppUserModelID` `SteveDraper.PlanetsConsole`, version from root `pyproject.toml` (`0.1.0`, not `0.1`). On macOS the bundler sets `MACOSX_DEPLOYMENT_TARGET=11`.

Occupancy probe (GIL overlap during `Solve()`, tmp-tree tiny file+JSON jobs, 1-thread / 8-thread `json.loads` / `deep_copy_value` / `FileStorageBackend` get+put of a synthetic ~775 KB / ~38k-node fleet-shaped document, `observationPersist` of that document through `run_fleet_observation_leg` + `FleetPersistencePolicy.persist`, optional `scoresSolve` of one real scores `tier_solve` `Solve()` when `SCORES_SOLVE_TREE` points at an existing game tree (read in place; not copied into the repo), and on a frozen macOS process host `appKitOn` GIL + large-document timings while `NSApplication.run` is on the main thread; no SPA settle, no Application Support store). Unpackaged baseline:

```bash
make console_package_probe
```

That runs `uv run python -m server.process_host --console-package-probe` and writes `console-package-probe.json` (override with `PROBE_OUTPUT=...`). After `make bundle_console_package`, the same probe inside the onedir:

```bash
make console_package_probe FROZEN=1
```

To time a real scores `tier_solve` against an existing store (game 683364 / viewpoint 1 / turn 27 by default):

```bash
make console_package_probe SCORES_SOLVE_TREE=./.data
make console_package_probe FROZEN=1 SCORES_SOLVE_TREE=./.data
```

Both paths skip listen-then-open and the console data directory. Frozen macOS launches the `.app` via LaunchServices (`open -n -W`) so `NSApplication.run` owns the main event queue (exec of `Contents/MacOS` is a Background process and AppKit asserts). It enters `NSApplication.run` only long enough for `appKitOn` measurements; `uv` does not start AppKit. GitHub Actions workflow [`.github/workflows/console-package-probe.yml`](../.github/workflows/console-package-probe.yml) is `workflow_dispatch` only on `macos-15`: it bundles, runs both baselines, and uploads `uv-probe.json` / `frozen-probe.json`. It is not part of `make ci` or the PR workflow.

Default-path scores YAML (`tier_policy.yaml`, `prior_weights_*.yaml`) is loaded once per process so concurrent `tier_solve` workers do not re-parse it under the GIL. To re-check packaged SAT-only occupancy after a bundle: stop any running Planets Console first, then LaunchServices `open -n` of the `.app` with `--args --no-browser` (unpackaged: `python -m server.process_host --no-browser`). Stream fleet+scores from the measurement client only, for game **683364** / viewpoint **1** / turn **27**, and `sample` the process-host pid while `globalInFlight` is near 8 and the reconstructed mix is SAT-only (same method as `/tmp/issue478/live`). The flag keeps the SPA from opening a second fleet or scores stream on that process. CPU-while-full should sit materially above one core; worker stacks should not convoy in `yaml.safe_load` / prior-weights parse.

### App icon

The artwork is `assets/app-icon/planets-console.svg`, with a simpler `planets-console-small.svg` for the browser tab and for Windows images up to 48 px. The Mac file starts at 64 px, because recent macOS puts a 16 or 32 px image on a gray tile. After changing either, redraw the icon files and commit them:

```bash
make console_icon
```

That runs `scripts/render_console_icon.py` (macOS and Google Chrome) and writes `planets-console.icns`, `planets-console.ico` and the browser tab icon `packages/frontend/public/favicon.svg`. The bundler and the installer wrapper only read the committed files, and fail if one is missing or lacks a required size (`scripts/console_icon.py`).

## Installer wrappers and CI

The **installer wrapper** turns bundler output into GitHub Release downloads ([ADR 0028](adr/0028-console-package-ci-and-installer-wrappers.md), [ADR 0029](adr/0029-console-package-identity-and-install-over.md)). It does not write config or own the **console data directory**.

Local wrap after `make bundle_console_package`:

```bash
make wrap_console_package
```

That runs `scripts/wrap_console_package.py`. On macOS it builds a UDZO `.dmg` (volume name **Planets Console**, Applications symlink). On Windows it compiles `scripts/console_package.iss` with Inno Setup (`PrivilegesRequired=lowest`, `{app}` `%LocalAppData%\Programs\Planets Console`, Start Menu, no Desktop shortcut, `AppId` `{933C1FA0-3D30-4611-AE34-2F7C14C5253B}`). The Windows program folder is named after its version (`windows_contents_directory` in `packages/server/server/package_identity.py`), so that setup can copy a new version beside the installed one before it replaces the `.exe`. Assets are `Planets-Console-<version>-macos-arm64.dmg` and `Planets-Console-<version>-windows-x64-setup.exe`. `packages/api/api/console_release.py` defines those names and the `v<version>` tag rule.

CI workflow [`.github/workflows/console-package-release.yml`](../.github/workflows/console-package-release.yml) runs on tag glob `v*.*.*` and on `workflow_dispatch`; both fail unless the git ref name equals `v` plus root pyproject version. It does **not** use `on: release: published`. Freeze jobs use pinned runners `macos-15` and `windows-2025` (not `*-latest`): on macOS `make test_macos_host` and on Windows `make test_windows`, then SPA build, bundler, wrapper, then `gh release create` (or reattach with `--clobber`) in the same run. Release title is **Planets Console `<version>`**. Uploaded files are unsigned.

Cut a release from a clean tree (do not create the GitHub Release in the UI):

```bash
make release              # revision bump, e.g. 0.1.0 -> 0.1.1
make release ARGS='--minor'
make release ARGS='--major'
```

That runs `scripts/make_release.py`. It reads root `pyproject.toml`, bumps the version (About `appVersion.json` and `uv lock` so `uv.lock` matches), opens branch `release_<major>.<minor>.<revision>` as a PR, waits until you merge it, tags merged `main` with `v<version>`, and pushes the tag. `--major` and `--minor` together are illegal. Default with neither flag is a revision bump.

## Planets.nu client JavaScript (reference)

The live [planets.nu](https://planets.nu) browser client is not vendored in this repo. Host-aligned tooltip math and map rendering for Stellar Cartography (black holes, ion storms, nebulae, etc.) should be checked against the deployed client bundle when behaviour is unclear.

| Item | Value |
|------|--------|
| **Main bundle URL** | `https://app.planets.nu/1.24/nu.js` (version segment may change; discover it from the `<script src="...">` tag on [planets.nu](https://planets.nu/)) |
| **Fetch decompressed** | `curl -sL --compressed 'https://app.planets.nu/1.24/nu.js' -o /tmp/nu.js` |
| **Search examples** | `rg -i 'getBlackHoleBand|bandradius|coreradius' /tmp/nu.js` |

Useful symbols in the client include `getBlackHoleBand`, `blackholeScan`, `drawBlackHole`, and ship-order checks such as `blackholetoofast` on simulated `turnendpoints`. The help site ([help.planets.nu](https://help.planets.nu/)) documents player-facing rules but usually not field semantics or formulas.

## Unit tests

The config override system and CLI usage are covered by unit tests under `packages/server/tests/`. Run them with `make test_server` or as part of `make test`. Some process host tests need macOS and are skipped elsewhere; `make test_macos_host` runs the suites that hold them, in a `macos-15` job on pull requests and before the release build. `make test_windows` needs Windows and Inno Setup; it runs in the `windows-setup` workflow when files that it covers change, and before the Windows release build.

### Config loading and override parsing (`test_config.py`)

- **Override spec parsing (`_parse_override_spec`):** Full replace `@path`; leaf literal `key=value`; substructure from file `key=@path`; invalid spec (no `=`) raises `ValueError`.
- **Literal parsing (`_parse_literal`):** Boolean (`true`/`false`/`yes`/`no`); integer and float; string (including paths).
- **Override application (`_apply_override`):** Leaf literal updates a value; leaf override on a nested key raises `ValueError`; full-replace key `@` raises; substructure from file loads YAML and merges.
- **Load config (`load_config`):** With `default_config_path` to a fixture YAML, returns `RootConfig` with expected `server`, `api`, and `bff` values; leaf overrides (`server.port=9000`, `api.storage_asset_path=...`) apply correctly; full replace (`@file`) uses the given file; substructure override (`bff=@file`) merges the file into that section; with no config file (and `_find_default_config` returning `None`), uses internal defaults; later overrides win when keys repeat; full-replace "last wins" when multiple `@file` specs are given.
- **Unrecognized keys (`load_config`):** One warning names every unknown section, nested key and override by dotted path and never shows a value; an unresolvable interpolation in an ignored section does not stop startup; the checked-in `.config.yaml` produces no warning.
- **Packaged load (`load_packaged_config`):** File backend at the console data directory; ignores cwd `.config.yaml` (including `include_dummy_data`); loads `{console data directory}/.config.yaml` when present (compute diagnostics) and warns about a key in it that is not recognized; packaged storage specs still pin `storage_root` after that file; extra override specs apply after packaged defaults; `ApiConfig().storage_root` remains `./.data`. Default `load_config` / `serve` still discover YAML.
- **Console data directory (`test_console_data_directory.py`):** macOS expands `Path.home()`; Windows expands `LOCALAPPDATA`; unsupported OS and missing `LOCALAPPDATA` raise; the Path helper ignores cwd `.config.yaml` / `./.data`; packaged override specs set `api.storage_backend=file` and `api.storage_root`.
- **Process host (`test_process_host_*.py`):** loopback URLs never use `localhost`; port scan skips an occupied preferred port; `GET /health` wait then `webbrowser.open` (no fixed sleep when health is already 200); per-user lock file; frozen `FRONTEND_DIST` from `sys._MEIPASS`; OS Quit sets uvicorn `should_exit`.
- **Launch contract (`test_process_host_launch.py`):** primary start waits for `GET /health` before opening `http://127.0.0.1:<port>/`; `--no-browser` skips that open, a second activation's reopen, and dock reopen; health timeout never opens the SPA and names the support log; successful Quit releases the lock then `os._exit`s (no interpreter teardown); packaged `storage_root` is the console data directory, not cwd `./.data`; the **console updater** is installed with the bundled version and platform when frozen, and not from source; `main()` shows the failure dialog and exits 1 (macOS osascript / Windows `MessageBoxW` contracts), and a dialog that nobody closes ends after its limit; missing SPA still writes `logs/process-host.log` under the data directory.
- **Step after Quit (`test_process_host_restart.py`):** `stop_then` is refused once a stop has begun, and a failed quit request leaves nothing for a later Quit; the order is server join, action, lock release, exit; a failed action shows the failure dialog before the lock is released and still exits; earlier updates are read before serving, their workspaces are deleted after `/health`, and one that did not take effect is the updater's first state.
- **macOS installer (`test_macos_installer.py`):** exact `hdiutil`, `ditto` and `codesign` commands; every refusal and its reason, leaving no workspace; a restart is refused, with nothing started, when the installed path no longer holds the running app; the image is unmounted after a failure; the waiting process opens the app only after the host exits, and never when the restart is refused; the real exchange runs on macOS only. It also runs the shared `ConsoleInstaller` contract (`packages/api/api_test_support/console_installer_contract.py`).
- **Windows installer (`test_windows_installer.py`):** a copy that setup did not install is refused; the setup command, and an environment without traces of the app; nothing is started when the old log or the marker cannot be written; which markers count as a failed install; the shared contract. Windows itself is replaced, so it runs on every platform. `make test_windows` covers the real registry, setup and message loop.
- **Occupancy probe (`test_packaged_runtime_probe.py`, `scripts/tests/test_console_package_probe.py`):** `--console-package-probe` writes JSON (`pythonProgressedDuringSolve`, file+JSON counts/wall, `largeDocument` 1-thread/8-thread json.loads/deep_copy/get/put, `observationPersist`, optional `scoresSolve` when `--scores-solve-tree` / `SCORES_SOLVE_TREE` is set, `appKitOn` skip-or-run) to `--output` and does not start the SPA or use the console data directory; `make console_package_probe` / `FROZEN=1` are documented; dispatch-only `macos-15` workflow runs uv + frozen probes; ubuntu `make ci` does not freeze.
- **Single-instance (`test_process_host_single_instance.py`):** a held lock reopens the existing instance via the port sidecar and does not call `_run_as_primary` (a no-op `_run` fails this pin).
- **Install-over:** Bundler collect policy datas/dests and `console_package.spec` must not place the OS console data directory (`Library/Application Support/{display name}` / `%LOCALAPPDATA%\{display name}`) inside the freeze tree (`test_bundle_console_package.py`). That pin is always on. Inno wrapper source `scripts/console_package.iss` must exist; `[Files]` / `[UninstallDelete]` / `[Code]` (and related sections) must not mention the console data directory (`test_console_package_install_over.py`).
- **Bundler collect policy (`scripts/tests/test_bundle_console_package.py`):** datas are SPA dist + `assets/analytics` + version sidecar at PyInstaller dest `.` (file at `sys._MEIPASS / console_package_version.txt`, not a folder of that name); pytest excluded; macOS Info.plist identity and full pyproject version; freeze dests/spec cannot collect the console data directory; freeze sets `MACOSX_DEPLOYMENT_TARGET=11` on Darwin; a missing app icon stops the build.
- **App icon (`scripts/tests/test_console_icon.py`):** the committed `.icns` and `.ico` hold every required size; a missing, truncated or incomplete file is refused; the browser tab uses the small artwork and the title **Planets Console**.
- **Release versions and asset names (`packages/api/tests/test_console_release.py`):** version parsing and ordering; `v<version>` tag and its inverse; installer asset name per platform.
- **Update check (`packages/api/tests/test_console_update_service.py`, `packages/bff/tests/test_console_update_router.py`):** every outcome with httpx replaced at its transport; both GitHub rate-limit forms; one JSON shape per outcome and per update state; 404 on every route when nothing is installed; 409 for a version not offered; commands refused from any other origin or a non-loopback `Host`; importing and bootstrapping make no outgoing request.
- **Installer wrappers (`scripts/tests/test_wrap_console_package.py`):** Release metadata (version, tag, title, asset names); git ref must equal `v` + pyproject version (`--check-tag` always runs, and needs no third-party package); Mac staging copies the `.app` and an Applications symlink; `hdiutil` is UDZO with volume name **Planets Console**; Inno is per-user Start Menu with no Desktop shortcut and the ADR `AppId`; workflow pins `macos-15` / `windows-2025`, tag glob plus `workflow_dispatch`, and `gh release create` / reattach. What setup deletes is pinned to the app folder and its own shortcut, and the package must hold only the `.exe` and its program folder.
- **Setup program (`scripts/tests/test_console_setup_program.py`, Windows only):** the real setup on a tiny packaged app: first install, install by hand over a running app, update started by the app with a slow exit, an `.exe` held past the limit, a failed copy, a failure at the last step, a killed setup, two setups at once, and uninstall after each kind of install.
- **Release cut (`scripts/tests/test_make_release.py`):** revision/minor/major bumps; `--major` and `--minor` together fail; version files are root pyproject, About `appVersion.json`, and `uv.lock` (via `uv lock` before `git add`); branch `release_<version>` and tag `v<version>`; dirty tree and existing tag refused; PR merge is verified before the tag is pushed.

### CLI (`test_cli.py`)

- **Help:** `serve --help` includes the `--config` / `-c` option, `--packaged`, and override syntax.
- **Config subcommand:** `serve config` prints the configuration and override-syntax documentation (e.g. "Configuration", "Override syntax", `server.host`, `server.port`, `--packaged`).
- **Config option wiring:** Invoking `serve --config server.port=9000` calls `load_config(override_specs=["server.port=9000"])` and passes the loaded `root.server.host` and `root.server.port` into `uvicorn.run`. `serve --packaged` calls `load_packaged_config` (discovery stays off); extra `--config` specs are passed through.
