# Planets Console

Analytic console for [planets.nu](https://planets.nu) game state (VGA Planets–style).

## Download and install

Use these steps to run **Planets Console** on your computer. You do not need developer tools.

Supported computers: an **Apple silicon** Mac on macOS 11 or later, or **64-bit Windows** 10 or 11. Intel Macs are not supported.

### Download

1. Open the [GitHub Releases](https://github.com/SteveDraper/Planets-Console/releases) page.
2. Open the latest release. The title looks like **Planets Console 0.1.0**.
3. Download the file for your computer:
   - **Mac (Apple silicon):** `Planets-Console-<version>-macos-arm64.dmg`
   - **Windows (64-bit):** `Planets-Console-<version>-windows-x64-setup.exe`

`<version>` is the version number on that release (for example `0.1.0`).

### Mac

1. Open the `.dmg`. Drag **Planets Console** to **Applications**.
2. Eject the disk image (the volume is named **Planets Console**).
3. Open **Planets Console** from **Applications**, not from the disk image.

The first time, macOS may block the app. **Control-click** (or right-click) **Planets Console**, choose **Open**, then **Open** again. If that is not offered, open **System Settings** → **Privacy & Security** and use **Open Anyway**.

### Windows

1. Run the setup file. You do not need administrator rights.
2. If Windows shows **Windows protected your PC**, click **More info**, then **Run anyway**.
3. Finish setup. There is no Desktop shortcut; open **Planets Console** from the **Start Menu**.

If **Smart App Control** blocks the setup or the app and there is no **Run anyway** (or similar) way through, this version is not supported on that PC.

### First launch

Open **Planets Console** from Applications (Mac) or the Start Menu (Windows). Wait until your default browser opens an address like `http://127.0.0.1:8000/`. The number after the last colon may be higher than `8000` if that one is already in use. The address is always `127.0.0.1`, never `localhost`.

You will see **Planets Console** in the Dock (Mac) or on the taskbar (Windows), but the app does not show its own window. The browser is the console.

Closing the browser tab or window does **not** quit Planets Console. To quit, use **Quit** from the Dock or **Cmd-Q** (Mac), or **Close** from the taskbar button (Windows).

If Planets Console is already running, clicking it again in the Dock, Start Menu, or taskbar reopens `http://127.0.0.1:<port>/` in the browser.

### Update

To see whether a newer release is out, open the three-dot menu in the header and choose **Check for updates...**. The console contacts GitHub only when you choose to check for or download an update.

Choose **Download and install**. You can close the dialog, or cancel, while it downloads. When the new version is ready, choose **Restart now**, or **Later** to keep working; the menu item then reads **Restart to update...** until you quit. Quitting without choosing **Restart now** does not install it. After the restart the console opens in a new browser tab, and you can close the old one. Your games and saved logins are kept.

**Mac:**

- The app must be in a folder that you can change, such as **Applications**, and not run from the disk image.
- If macOS does not allow the change, a dialog says so and the version you had opens again. Turn on **Planets Console** under **System Settings** > **Privacy & Security** > **App Management**, then update again.

**Windows:**

- After the restart, a small setup window shows the progress and waits for the old version to close. Then the console opens again.
- If the install did not work, the version you had opens again and the update dialog says so. Close every copy of Planets Console, then choose **Try again**.
- Only a copy that the setup program installed can update itself. Versions up to 0.1.12 cannot; install the newer release by hand once.

**To update by hand:** quit Planets Console, download the newer release and install it again in the same place. Do **not** uninstall first. Your data folder is left alone.

If a new version does not start after an update, install by hand in the same way, from the [GitHub Releases](https://github.com/SteveDraper/Planets-Console/releases) page.

### Uninstall and your data

Uninstalling removes the app (drag **Planets Console** out of Applications on a Mac, or remove it from **Settings → Apps** on Windows). It does **not** delete your data folder.

On a Mac, if an update was downloaded but not installed, quit Planets Console, open it once more and wait for the console to appear before you remove it, so that it deletes the update's files.

The data folder is:

- **Mac:** `~/Library/Application Support/Planets Console/`
- **Windows:** `%LOCALAPPDATA%\Planets Console\` (usually `C:\Users\<you>\AppData\Local\Planets Console\`)

Copying that folder to another computer does **not** bring your planets.nu login with it.

### This computer only

Planets Console is available only on this computer. Other devices on your network cannot open it.

### If it does not start

If start fails, a dialog appears on this computer and points at a log file in the data folder (inside a `logs` subfolder). The browser will not open.

## Developer setup

See the [project overview](.cursor/rules/overview.mdc) and [architecture](.cursor/rules/architecture.mdc) for layout and layering.

### Prerequisites

- **Python 3.14+** — managed with [uv](https://docs.astral.sh/uv/)
- **Node.js 18+** and npm (or pnpm) — for the frontend

### 1. Clone and install backend

```bash
git clone https://github.com/SteveDraper/Planets-Console.git
cd Planets-Console
uv sync
```

This creates a virtual environment and installs the workspace (server, api, bff, mcp_adapter).

### 2. Install frontend

```bash
cd packages/frontend
npm install
```

### 3. Git worktrees (optional)

```bash
make install_git_hooks   # once per clone
```

Each worktree created after that, from a checkout whose branch has `scripts/git_hooks/`, gets its own copy-on-write clone of the main checkout's `.data/`, so parallel work on several branches never shares a game store. This needs a filesystem with copy-on-write clones, such as APFS on macOS; elsewhere the worktree is created without `.data/`. Claude Code sessions run the same setup when they start (this needs `jq`).

- The clone includes the account API keys saved under `.data/credentials/`, so a worktree starts with the same saved logins.
- Git then uses only the hooks in `scripts/git_hooks/`, and ignores any in `.git/hooks/`.
- From a checkout on an older branch, Git finds no hook and says nothing. For any worktree without data, run `./scripts/setup_worktree.sh` inside it.
- Install dependencies in each worktree as in steps 1 and 2.
- **Removing a worktree deletes its `.data/` without warning**, because Git ignores that directory. Load game data you want to keep from the main checkout.
- Stop any server that is writing to the main `.data/` before creating a worktree, or the clone may mix older and newer files.

## Run locally

**One command (both processes):** from repo root run `./scripts/run_dev.sh`. That starts the backend and the Vite dev server; use **http://localhost:5173**. Ctrl+C stops both.

**Or run the two processes yourself:**

### Terminal 1 — Backend

From the repo root:

```bash
uv run serve
```

- Server listens on **http://127.0.0.1:8000**
- Game data persists under `./.data/` when `api.storage_backend` is `file` (repo default in `.config.yaml`; see [configuration](docs/configuration.md) and [ADR 0001](docs/adr/0001-breakpoint-file-storage.md) for breakpoint layout).
- Health: http://127.0.0.1:8000/health  
- Core API: http://127.0.0.1:8000/api  
- BFF (for the SPA): http://127.0.0.1:8000/bff  
- BFF OpenAPI (for frontend codegen): http://127.0.0.1:8000/bff/openapi.json  
- MCP (Streamable HTTP): http://127.0.0.1:8000/mcp -- Cursor `mcp.json` in [design-mcp.md](docs/design-mcp.md) (do not commit `.cursor/mcp.json`)  

Options: `--host`, `--port`, `--reload` (e.g. `uv run serve --reload`).

### Terminal 2 — Frontend

```bash
cd packages/frontend
npm run dev
```

- Dev server runs at **http://localhost:5173**
- Vite proxies `/bff` and `/api` to the backend, so the SPA talks to the BFF without CORS issues.

Open http://localhost:5173 in a browser. You should see the console shell (header, analytics selector, main area) with placeholder analytics.

## Single-server deployment (non-dev)

For staging or production you can run one process: the backend serves the built frontend so the browser loads the app and calls `/bff` on the same origin.

**One command:** build the frontend, then from repo root run `./scripts/run_deploy.sh`. It sets `FRONTEND_DIST` to `packages/frontend/dist` and starts the server. Open **http://127.0.0.1:8000**. You can pass serve options (e.g. `./scripts/run_deploy.sh --host 0.0.0.0`).

**Steps manually:**

1. **Build the frontend** (from repo root):

   ```bash
   cd packages/frontend && npm run build && cd ../..
   ```

   This creates `packages/frontend/dist/` (e.g. `index.html`, `assets/`).

2. **Run the server** from the repo root:

   ```bash
   uv run serve
   ```

   If the directory `packages/frontend/dist` exists, the app will serve it: `/` and all non-API paths return the SPA, and `/assets/*` serve built JS/CSS. No need to set anything.

   To use a different path (e.g. after copying `dist` elsewhere), set:

   ```bash
   FRONTEND_DIST=/path/to/dist uv run serve
   ```

3. Open **http://127.0.0.1:8000** (or your host/port). The console and BFF are on the same server; no second process and no CORS.

## Project layout

```
packages/
  api/      Core REST API (stub for now)
  bff/      Backend-for-Frontend — SPA-shaped endpoints only
  server/   Root FastAPI app; mounts API and BFF
  frontend/ React SPA (Vite, Tailwind, TanStack Query)
```

The frontend **only** calls the BFF; it never calls the Core API directly.

## Tests and CI

From the repo root (install frontend deps first: `cd packages/frontend && npm ci`):

```bash
make test    # lint + unit tests (packages + scripts/)
make ci      # lint, BFF schema slice freshness, frontend typecheck, all tests
make test_scripts   # scripts/ pytest only (also run via make test / make ci)
```

After changing BFF response shapes, regenerate and commit types:

```bash
make generate
make check_frontend_api_slices   # should pass when slices are committed and current
make check_frontend_api_no_monolithic_schema   # fails if src/api/schema.ts exists
```

`make check_frontend_api_slices` dumps the BFF OpenAPI spec, filters per-router slices, and runs `openapi-typescript --check` on each committed `packages/frontend/src/api/schema-<slice>.ts`. `make check_frontend_api_no_monolithic_schema` blocks reintroducing monolithic `schema.ts` (both run in `make ci`).

## Cut a release

From a clean working tree, bump version, open a PR, merge it when prompted, then tag:

```bash
make release                 # 0.1.0 -> 0.1.1 (revision)
make release ARGS='--minor'  # 0.1.1 -> 0.2.0
make release ARGS='--major'  # 0.2.0 -> 1.0.0
```

Do not create the GitHub Release in the UI. Pushing the tag starts **console-package-release**. See [configuration](docs/configuration.md).

## Documentation

### User documentation

- **[Download and install](#download-and-install)** -- Mac and Windows app from GitHub Releases.
- **[User guide](docs/user-guide/content/index.md)** -- how to use the console: header, map, settings, and a page for each analytic. See [docs/user-guide/README.md](docs/user-guide/README.md) to preview, update, or publish it.

### Design documentation

These documents describe intended behavior, architecture decisions, and implementation notes for contributors.

- **[Frontend and backend state](docs/design-frontend-and-backend-state.md)** -- Zustand vs TanStack Query, local React state, and stateless backend + storage.
- **[Shell error handling](docs/design-shell-error-handling.md)** -- BFF errors and the shell error bar.
- **[Storage abstraction](docs/design-storage-abstraction-and-crud-api.md)** -- `StorageBackend`, CRUD semantics, and durable file backend (§15).
- **[ADR 0001: Breakpoint file storage](docs/adr/0001-breakpoint-file-storage.md)** -- on-disk layout and persistence trade-offs.
- **[CONTEXT.md](CONTEXT.md)** -- project glossary (breakpoints, documents, backends).
- **[Planets API data model](docs/design-planets-api-data-model.md)** -- data model direction for planets.nu–shaped data.
- **[Base map from Core API](docs/design-issue-10-base-map-from-core.md)** -- base map analytic sourcing.
- **[Login identity](docs/design-issue-12-login-identity.md)** -- login and identity in the shell.
- **[Game selection](docs/design-issue-13-game-selection.md)** -- game selection and refresh flow.
- **[Map planet labels and options](docs/design-map-planet-labels-and-options.md)** -- map labels and display options.
- **[Basic UI framework](docs/implementation-basic-ui-framework.md)** -- shell layout and UI framework notes.

### Additional documentation

- **[Configuration](docs/configuration.md)** -- server and app configuration.
- **[VGA Planets domain context](docs/vga-planets-domain-context.md)** -- game/domain context for the console.
- **[Cursor GitHub setup](docs/cursor-github-setup.md)** -- GitHub integration notes for Cursor.

All Markdown docs live under [`docs/`](docs/).
