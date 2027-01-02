# Planets Console

An analytic console for Planets.nu game state. Contributors and agents use this glossary for project-specific terms across the SPA, BFF, Core REST API, and logical JSON store.

## Language

### Application layers

**Core REST API**:
The domain layer mounted at `/api/v1/...`. Owns dataclass models, business logic, storage access, turn analytics, and game-concept rules. Response shapes reflect the domain, not the SPA.
_Avoid_: API layer (ambiguous with BFF), backend (when meaning the whole Python stack)

**BFF**:
The Backend-for-Frontend mounted at `/bff/...`. Aggregates and reshapes Core responses into SPA-oriented contracts. The frontend calls only the BFF, never Core routes directly.
_Avoid_: API gateway, middleware layer

**MCP adapter**:
The agent-facing adapter mounted at `/mcp` on the root FastAPI app. A sibling of the **BFF**, not a layer inside Core or the BFF. Exposes game state and analytic output to agents; calls the **Core REST API** in-process. Owns no domain logic of its own. Not a **compute request** API -- hatch ensure admits via Core **analytic export ensure**. See [ADR 0015](docs/adr/0015-mcp-adapter-package.md) and [ADR 0005](docs/adr/0005-compute-orchestrator.md).
_Avoid_: analytic MCP inside Core, BFF HTTP export-query routes, standalone MCP process, MCP compute API, ComputeRequest as an MCP tool or resource

**BFF contract codegen slice**:
A domain-scoped generated TypeScript module produced from part of the BFF OpenAPI document. Slices exist so **regeneration** after a route change rewrites only the contract types for that domain, not the entire SPA API surface in one file.
_Avoid_: schema chunk (implementation), splitting by line count

**Regeneration boundary**:
The line between two **BFF contract codegen slices** (or between a slice and a Zod-owned wire module). A change on one side of the boundary must not require regenerating or re-validating types on the other unless the wire contract itself changed.
_Avoid_: file size limit (as the primary reason to split)

**Shell**:
The SPA chrome -- header bar, analytics selector, and main display area -- plus the **shell context** that scopes what is being analyzed.
_Avoid_: layout, chrome (without "shell" context)

**Shell context**:
The working set that scopes turn-scoped work: selected **game id**, **turn**, and **perspective** (resolved **viewpoint**, including spectator slot `0`). The caller holds it (SPA client state, or explicit MCP tool arguments); the server has no session memory of the selection.
_Avoid_: session context (ambiguous with login credentials), query scope (implementation term), MCP context resource, inferred latest turn, inferred login slot, viewpoint name as the MCP argument

### Packaged install

**Console package**:
The installed, double-clickable Planets Console on macOS (`.app` in Applications) or Windows (Start Menu app under `%LocalAppData%\Programs`) that runs without a git, Python, Node, or `uv` toolchain.
_Avoid_: desktop app (native SPA window), single-server deployment (from-source `run_deploy.sh`), installer (when meaning the whole product), the GitHub Release `.dmg` or setup `.exe` (those are **installer wrapper** outputs)

**Bundler**:
The build-time tool that collects the one-process server, Python runtime, native libraries, and prebuilt SPA into a runnable tree. Distinct from the **installer wrapper**. See [ADR 0027](docs/adr/0027-console-package-bundler-and-process-host.md).
_Avoid_: freeze (that is **compute diagnostic mode**), freezer, packager (when meaning a GUI-toolkit app shell)

**Installer wrapper**:
The pack step that turns **bundler** output into the GitHub Release download (Mac `.dmg`, Windows setup `.exe`). It does not own the **console data directory**. See [ADR 0028](docs/adr/0028-console-package-ci-and-installer-wrappers.md).
_Avoid_: bundler, freeze, zip of the onedir, installer (when meaning the whole product), console package (the installed app)

**Process host**:
The OS-app identity of a running **console package** -- macOS Dock, Windows taskbar -- whose Quit stops the packaged server. Closing the browser does not. It does not embed the SPA. See [ADR 0027](docs/adr/0027-console-package-bundler-and-process-host.md).
_Avoid_: host (VGA Planets rules or Planets.nu), desktop app, native SPA window, tray-only agent, Electron, Tauri

**Single-instance**:
At most one **process host** per user for the **console package**. A second activation reuses that process instead of starting another server. See [ADR 0027](docs/adr/0027-console-package-bundler-and-process-host.md).
_Avoid_: mutex (implementation), allow a second server on another loopback port

**Console updater**:
The one object in a running **console package** that compares it with the latest GitHub Release, and that holds the state of the one update the process can have under way. A process started from source has none, so it offers no update check.
_Avoid_: installer wrapper (the build step), auto-updater (it acts only when asked), update service

**Listen-then-open**:
The **process host** rule that the default browser opens only after `GET /health` succeeds on the bound `127.0.0.1` port, not after a timer. See [ADR 0029](docs/adr/0029-console-package-identity-and-install-over.md).
_Avoid_: sleep-then-open, localhost (IPv6)

**Console data directory**:
OS per-user directory that holds the packaged process's **file backend** store (and support logs): macOS `~/Library/Application Support/Planets Console/`, Windows `%LOCALAPPDATA%\Planets Console\`. Independent of the install location so **install-over** does not wipe games or **account API keys**. See [ADR 0029](docs/adr/0029-console-package-identity-and-install-over.md).
_Avoid_: `.data` (repo cwd), portable next-to-exe store

**Install-over**:
Replacing a **console package** in the same install location without touching the **console data directory**. See [ADR 0029](docs/adr/0029-console-package-identity-and-install-over.md).
_Avoid_: upgrade (ambiguous with **lazy credential migrate**), uninstall-then-install, migrate

### Login and shell controls

**Login identity**:
The planets.nu account **name** (and in-session **password**, when the user has typed one this page load) used to call upstream APIs. Distinct from **viewpoint** -- login determines what data may be fetched; viewpoint determines whose position is shown.
_Avoid_: user, account (when meaning planets.nu login specifically)

**Session credentials**:
In-memory login name and optional password for the current page load. The password is never written to localStorage, cookies, URLs, or any durable store. After a successful **login exchange**, the client drops the password from memory and keeps the name. The name may be rehydrated into memory on page load via **silent login restore**.
_Avoid_: auth token, saved password

**Silent login restore**:
On page load, the console restores the last login name into **session credentials** without opening the login modal only after a **credential probe** reports a usable **account API key** for that name. If a remembered name exists but the probe fails, the login modal opens automatically (name prefilled) for **login exchange**. The modal also appears when upstream auth fails later, or the user changes account. Does not run after **log out** (remembered name cleared).
_Avoid_: remember me (password), auto-login with saved password, server session cookie

**Credential probe**:
A server check, given a login name and no password, for whether a decryptable **account API key** is already stored for that name. Does not call Planets.nu. Used by **silent login restore** before treating the restored name as logged in. If a later upstream call fails auth, the stored key is treated as unusable and the password modal opens (**account API key invalidation**). Decrypt failure is treated like a missing key.
_Avoid_: session check, whoami, auth status (ambiguous with HTTP sessions)

**Account API key invalidation**:
After Planets.nu rejects a stored key (or equivalent auth failure), deleting that key material from the account **document** (same durable outcome as **account API key drop** for the key field) so the next **credential probe** fails and the user must complete a **login exchange** again. The SPA opens the login modal when this happens mid-session.
_Avoid_: logout (client may still show a remembered name until cleared), session expiry, revoked-flag rows

**Account API key**:
Server-durable Planets.nu API key for one login name, obtained by exchanging a password with Planets.nu (**login exchange**) and used for later upstream calls instead of re-sending the password. Distinct from **session credentials** (client in-memory name/password). Stored in the existing **`credentials/accounts/*`** account **document** (one file per name), **machine-bound obfuscated** at rest so a copied account document alone is not usable on another machine. Legacy plaintext values are accepted on read and rewritten obfuscated (**lazy credential migrate**). See [ADR 0007](docs/adr/0007-account-api-key-and-silent-login.md).
_Avoid_: auth token, session token, saved password

**Lazy credential migrate**:
On access, rewriting a legacy plaintext **account API key** into **machine-bound obfuscated** form in the same account document. No boot-time sweep required.
_Avoid_: storage schema migration job, one-shot upgrade script (unless separately needed)

**Machine-bound obfuscation**:
At-rest protection for an **account API key** using AES-GCM (via the `cryptography` library), with a 256-bit key derived by HKDF from the OS native machine id by default (Windows `MachineGuid`, macOS `IOPlatformUUID`, Linux `/etc/machine-id`; optional configured secret override; plus a fixed app salt). The machine id is read by a small first-party Core helper (no `py-machineid` dependency). Stops casual copying of account **documents** to another machine; not a defense against an attacker who can run code on the server.
_Avoid_: password encryption, full disk encryption, KMS, sealed secrets, home-rolled XOR obfuscation, hostname/MAC fingerprinting, Fernet for new account-key wraps

**Login exchange**:
Submitting a login name and password to the server so it obtains a Planets.nu **account API key** and stores it (**machine-bound obfuscated**). When a password is provided, the server always calls Planets.nu login and replaces any existing key for that name. The SPA's primary path for writing keys; operational Planets.nu-backed calls from the SPA send username only after exchange or **name-only identity switch**. Non-SPA HTTP clients of BFF/Core operational endpoints may still send a password, which writes/replaces a key under the same rules. **MCP** never accepts a password -- see **MCP login identity**. Distinct from **credential probe** and from name-only identity switch.
_Avoid_: server login session, sign-in cookie

**Name-only identity switch**:
Adopting a login name into **session credentials** without a password after a successful **credential probe** for that name (e.g. from the login modal with an empty password, or **silent login restore**). Fails closed to requiring a **login exchange** when the probe fails.
_Avoid_: passwordless Planets.nu login, anonymous access

**MCP login identity**:
The **login identity** an MCP call acts as -- a planets.nu account name sent as the HTTP header `X-Planets-Nu-Login` on the call and proven by **credential probe** (fail closed). Not a tool argument, not `_meta`, not **session credentials**, not a protocol session, and not **viewpoint** / **shell context**. The MCP client may send a different header on the next call; the server does not remember it. MCP never accepts a password; **login exchange** stays on the SPA/BFF path. See [ADR 0014](docs/adr/0014-mcp-login-identity-and-visibility.md), [ADR 0018](docs/adr/0018-mcp-shell-context-binding.md), and [ADR 0023](docs/adr/0023-mcp-v1-client-connection.md).
_Avoid_: MCP session, MCP user, MCP token, session credentials (when meaning the MCP caller), login as a tool argument, login in `_meta`, Authorization Bearer (the value is a name, not a token)

**Viewpoint eligibility**:
Which **perspective** slots a **login identity** may read for a given game. A Core domain rule owned by `ViewpointEligibilityService.eligible_perspectives(game_info, login_identity)` (next to `GameService`, not `api.concepts/`). Empty login is not a Core input. In-progress: the login's own slot if they are a player, otherwise spectator `0` only (XOR, not a free choice). Finished: every player slot `1..N`, not spectator `0`. The SPA consumes this set via BFF `GET /games/{game_id}/viewpoint-eligibility?username=` (login-keyed; refetch on identity switch; JSON field `perspectives`) and applies chrome; it does not keep a second predicate. Distinct from **storage-only load** eligibility (SPA-only; MCP has no such path), from dropdown chrome (display names, default selection, disabled rows), and from load-all's expected-perspective set (what to bulk-fetch). See [ADR 0019](docs/adr/0019-viewpoint-eligibility-in-core.md).
_Avoid_: deriveShellViewpoints (SPA function), dropdown disabled flags, load-all expected perspectives, storage-only as a Core input, in-progress player also spectating, spectator on a finished game, TypeScript port of the Core predicate

**MCP visibility ceiling**:
The cap on what an **MCP login identity** may read: the same **viewpoint eligibility** as the SPA for that login, and within an allowed **perspective** only that slot's **TurnInfo**, **GameInfo**, and analytics derived from them. Not another perspective's **TurnInfo** when eligibility would refuse that slot, not **account API key** material, not **compute diagnostics**. See [ADR 0014](docs/adr/0014-mcp-login-identity-and-visibility.md) and [ADR 0019](docs/adr/0019-viewpoint-eligibility-in-core.md).
_Avoid_: storage-wide dump, cross-perspective union, MCP session ACL

**MCP TurnInfo fallback**:
Stored **TurnInfo** on MCP as a last-resort read of a named object's fields when no distilled query covers them. Not a search, filter, geometry, or collection-compute interface; those uses are capability holes. See [ADR 0016](docs/adr/0016-mcp-turninfo-fallback-and-disk-proximity.md).
_Avoid_: dump the turn, raw RST as the advisor API, LLM distance over turn JSON

**MCP disk proximity**:
A distilled query: ships, planets, and cartography features within a light-year radius of a map coordinate. Required for the first MCP slice so agents do not scan **TurnInfo** for nearness; the only new Core helper in that slice. See [ADR 0016](docs/adr/0016-mcp-turninfo-fallback-and-disk-proximity.md) and [ADR 0021](docs/adr/0021-mcp-v1-wrap-existing-gated-fills.md).
_Avoid_: LLM geometry over turn JSON, planets-only spatial index as the product query

**MCP shell tool**:
An MCP tool that wraps Core shell/session services -- stored-game list, **GameInfo**, **turn-ensure**, stored perspectives, and the reads of **Backfill earlier turns** and the **search effort level** -- not a **game concept**. Sibling of **MCP named gameplay tool** on the same tools catalog. See [ADR 0022](docs/adr/0022-mcp-v1-named-tool-catalog.md).
_Avoid_: calling list-games a gameplay question, treating shell ops as hatch, login as a tool argument

**MCP document view**:
The typed advisor-shaped subset of a stored document that MCP advertises as `outputSchema` and returns by default. Not the full stored JSON, not a BFF DTO, and not a named **TurnInfo** entity (**MCP TurnInfo fallback** stays whole-entity). The GameInfo instance is the **MCP GameInfo view**. Keys keep RST/Core names and nesting; the view does not flatten, rename, or compute fields.
_Avoid_: projection (compute/UI term), sanitized blob, MCP GameInfo (ambiguous with the stored **GameInfo** document), computed perspective on GameInfo

**MCP document-view asset**:
A checked-in JSON tree of names, nesting, and descriptions that selects **MCP document view** keys and supplies `outputSchema` descriptions. Types are inferred from the Core dataclass at those paths, not stored in the asset. Unknown paths and secret-bearing paths fail at startup. Not a golden of `tools/list`.
_Avoid_: checked-in tools/list dump, second OpenAPI, JSON Schema as a parallel type owner

**Secret redaction**:
Always-on stripping of secret-bearing fields (`email`, `savekey`, `password`, `gamepassword`) from MCP returns of stored documents. Applies to both the **MCP document view** and the **stored-document hatch**. Distinct from choosing which non-secret fields belong in the view.
_Avoid_: sanitization, projection

**Stored-document hatch**:
A sibling MCP tool that returns the stored document after **secret redaction**, advertised as an opaque object (`additionalProperties`), not a full JSON Schema of **GameSettings**. Not the **MCP export query hatch**.
_Avoid_: escape hatch, raw blob, include_raw on the view tool

**MCP named gameplay tool**:
An MCP tool whose name and arguments are the gameplay or concept question the agent asks, wrapping a Core **game concept** in-process -- not a 1:1 BFF or Core HTTP twin, not an **MCP shell tool**. **MCP TurnInfo fallback** is also a named tool, not a generic scan. See [ADR 0017](docs/adr/0017-mcp-catalog-named-tools-and-export-hatch.md), [ADR 0021](docs/adr/0021-mcp-v1-wrap-existing-gated-fills.md), and [ADR 0022](docs/adr/0022-mcp-v1-named-tool-catalog.md).
_Avoid_: BFF route as the tool name, family mega-tool with a kind enum, JSONPath over TurnInfo, resource URI as the query, one named tool per **analytic export path**, new Core math without a slice gate, listing stored games as a gameplay tool

**MCP export query hatch**:
The generic MCP analytic-result surface beside **MCP named gameplay tool**s: a describe tool (optional `analytic_id`; **MCP export catalog summary** or full **analytic export catalog**), a query tool (**batched export query** `paths` + **shell context**, wrapping **analytic export hatch-read** -- no new **analytic export ensure**), and an ensure tool (optional `dry_run` = **analytic export ensure probe**) that admits work via Core **analytic export ensure** in-process at `background` (orchestrator DAG, not a **compute request** tool). Hatch query materializes only when the scope is persisted / ensure-final (**analytic export hatch-read**); otherwise `unavailable` with `needs_ensure` (not admitted) or `in_progress` (admitted, not yet final). The agent polls query until `ok`. Successful query payloads are capped by the **MCP hatch result budget**. Not a JSONPath over **TurnInfo** or concept dumps, not **turn analytic wire contract**s or **table stream**s. See [ADR 0017](docs/adr/0017-mcp-catalog-named-tools-and-export-hatch.md), [ADR 0020](docs/adr/0020-mcp-export-hatch-describe-query-ensure.md), [ADR 0024](docs/adr/0024-mcp-result-size-and-query-cost.md), and [ADR 0025](docs/adr/0025-mcp-testing-and-contract.md).
_Avoid_: mega-query, JSONPath over TurnInfo, one named tool per export path, schema only in the query tool description, catalog as an MCP resource, table/map GET as MCP tools, MCP table stream, query that starts ensure, treating in-flight attach as a final hatch result, MCP compute API, ComputeRequest as an MCP tool, slice or filter JSONPath, hatch ensure at `interactive_ensure`

**MCP export catalog summary**:
Browse payload from the hatch describe tool: `analytic_id`, catalog `name`, root export `description` (or empty-catalog), and whether the catalog is empty. Not the **analytic export value schema** tree, path-prefix rules, ordering semantics, or **analytic export ensure dependency** list. Omit `analytic_id` defaults to summary for every analytic; named id defaults to full catalog. Omit-id + `detail=full` is refused (`catalog_too_broad`). See [ADR 0024](docs/adr/0024-mcp-result-size-and-query-cost.md).
_Avoid_: SPA `supports_table` / `supports_map` on MCP, full schema as the explore list, omit-id full catalog dump

**MCP hatch result budget**:
Adapter-enforced cap on the serialized successful `query_analytic_export` payload (v1: 65536 UTF-8 bytes). Exceeding it is an MCP tool error with no path values, not Core `unavailable` and not a truncated tree. In-process `ctx.query` is uncapped. See [ADR 0024](docs/adr/0024-mcp-result-size-and-query-cost.md).
_Avoid_: Core UnavailableReason for oversize, JSON truncation, protocol pagination of tools/call, byte cap on named/shell/fallback tools, tool-argument budget override

**Log out**:
Clearing client **session credentials** and the remembered last login name so **silent login restore** does not run on the next page load. By default the server **account API key** remains stored. The user may optionally also perform **account API key drop** for the current name.
_Avoid_: ending an HTTP session, revoking Planets.nu’s own key globally

**Account API key drop**:
User-requested deletion of this server’s stored **account API key** material for a login name (typically offered as an option during **log out**). Leaves the client logged out path the same as default **log out**; distinct from **account API key invalidation** only in that it is user-initiated rather than auth-failure-driven.
_Avoid_: remote password reset, Planets.nu account deletion

**Viewpoint**:
The player whose position is analyzed and displayed. Resolved to a **perspective** slot inside **viewpoint eligibility**; defaults from **login identity** and may be overridden in the header only to another eligible slot.
_Avoid_: perspective (when meaning the UI choice -- use viewpoint), player slot (use perspective)

**Game info refresh**:
Fetching current **GameInfo** from **Planets.nu upstream** (or confirming it is already in storage) and updating **shell context** -- max turn, player order, finished state, sector display name. Runs on game switch, and also for an unfinished selected game after **silent login restore** or a successful **login exchange**. On page load, stored game selection is applied from storage before **silent login restore**; the unfinished refresh waits until identity is established. Does not by itself advance the viewed turn to the latest host turn.
_Avoid_: sync game, reload header

**Shell error bar**:
Full-width strip below the **shell** header that stacks user-visible BFF failure messages. Each row is dismissible; multiple concurrent errors may appear. Primary SPA pattern for surfacing fetch and mutation failures.
_Avoid_: toast, snackbar, error banner (without "shell")

**Diagnostics modal**:
Developer UI (opened from the header) with tabs for **request diagnostics** (BFF timing buffer + session `includeDiagnostics`), **Scores** solver detail, **Homeworlds** (**homeworld layout prior solver telemetry**), and optional **Compute** (orchestrator control plane when enabled).
_Avoid_: debug panel (generic), profiler

**Compute diagnostics**:
Developer capability to observe and control the **compute orchestrator** DAG for one **shell context** (game, perspective, turn). Distinct from **request diagnostics** (per-BFF-call timing trees) and from **homeworld layout prior solver telemetry** (homeworld-owned anneal/enumerate run reports on the Diagnostics **Homeworlds** tab). Primarily an **observer** of orchestration: diagnostic code attaches at thin boundaries on the **compute orchestrator** and global worker pool (dequeue filter, dispatch gate, completion callbacks, stream-binding registry) and must stay **analytic-agnostic** -- no fleet-, scores-, homeworld-, or other analytic-specific hooks; such coupling is a design smell. Live snapshot includes the global **pool work queue**, **in-flight** pool executions (dequeued but not yet complete), every orchestrator **analytic compute node** in **compute diagnostic scope** (state, step_kind, step_index, priority band, **orchestrator registration id** -- duplicate scope keys across background warm and table-stream bindings are expected), the ordered orchestrator **ready queue** (dispatch order before pool enqueue), and live pool occupancy fields (configured and alive workers, worker exception count, last dequeue time, in-flight count, ready depth, queue depth) used with the **compute concurrency timeline** to classify orchestration bottlenecks. Also surfaces **compute completion history**, the **compute concurrency timeline**, **connected stream status** (generic table-stream registry bindings on the server plus client connection lifecycle from the shared per-player stream hook when the SPA is open -- each analytic prefixes its own ``streamId`` into the client ``connectionKey`` so fleet and scores do not overwrite each other; a row refreshed with the same event type within 250 ms keeps its previous timestamp, so busy streams do not re-render the Compute tab on every event, and only the client streams panel subscribes to those rows), and optional **compute diagnostic mode** controls. In-flight pool rows are keyed by orchestrator registration id and the execution generation that dispatched the item; a finished worker always clears its own slot (including abort/early-return), never the row of a newer execution of the same scope. Snapshots purge in-flight orphans with no matching ``running`` DAG node, take one pool-queue capture for both ``poolQueue`` and held ``nextSingleStep``, and the preview never offers a held target that is no longer queued. Each single-step reports whether it released a step (`released`); Run stops with an error after three consecutive steps that released nothing on the same target, for example when inference global pause refuses a scoreboard step. Snapshot refresh is on-demand: tab open, manual Refresh, and after control mutations -- not continuous polling in v1. Timeline recording is always on whenever compute diagnostics are enabled in process config (not gated on tab open or a separate arm). v1 containment is shell-scoped; other shell contexts are out of view unless the operator switches shell context. **Compute diagnostic scope** includes the shell turn plus ancestor turns reachable via registered `ENSURE_DEPENDENCIES` for work rooted at that shell (e.g. `fleet@(N-1)` when diagnosing `scores@N`); not every turn for an allowed **Player**.
_Avoid_: request diagnostics (timing trees), homeworld layout prior solver telemetry, debug panel (generic), pool-queue-only snapshot (misses DAG vertex state and in-flight workers), server-only stream status (misses browser reconnect/sleep-wake), diagnostic branches inside analytic `run_step` implementations, per-analytic diagnostic hooks (fleet/scores/homeworld special cases), per-scheduler stream binding aggregation in diagnostics routers, continuous snapshot polling in v1, treating missing OS child processes as proof the pool is idle (pool steps run on threads in-process)

**Compute diagnostic scope**:
The set of **compute scope** nodes and pool work visible and controllable under **compute diagnostics** for one **shell context**: same `game_id` and **perspective**, shell `turn`, plus dependency ancestor turns on registered `ENSURE_DEPENDENCIES` edges. Per-player filtering applies within this set.
_Avoid_: literal shell turn only (misses cross-turn warm chains), all turns for a player (too broad)

**Compute completion history**:
Ring buffer (v1 default cap ~500 entries) of terminal **compute step** executions within **compute diagnostic scope**: compute scope key, step backend (`inline` or `thread`), terminal state, `step_kind`, `step_index`, priority band, completion timestamp, and (when available) wall duration from the paired timeline start event. A step that continues into another step of its profile has its own record. Appended from the same finish sink as **compute concurrency timeline** `complete` and `inline_complete` events -- one writer, two projections. Shell-scoped; cleared on process restart.
_Avoid_: unbounded process log, process-wide completion mix without scope filter, a second independent complete-timestamp path that can drift from the timeline

**Compute concurrency timeline**:
Shell-scoped ring buffer of schedulable orchestration events (ready, pool enqueue, pool start/dequeue, step complete, and inline start/complete) recorded while **compute diagnostics** are enabled. Default capacity ~5000 events (configurable); wraps by dropping oldest. Each event carries timestamp, **compute scope** identity (including player), backend when known, and occupancy gauges at that instant: **compute diagnostic scope** ready depth / in-flight count, plus global pool in-flight (and queue depth when useful), alongside configured worker count -- so an operator can classify a run as serial ready-set, dispatch starvation (including cross-shell worker contention), backend/GIL ceiling, and/or scope under-submission. Snapshot also exposes a thin derived rollup of those events (depth/occupancy percentiles, unique players, backend histogram, duration by backend) to assist classification -- not an auto-labeled bottleneck verdict. Complements point-in-time snapshot occupancy fields; not a substitute for **compute completion history** (terminal outcomes only).
_Avoid_: Activity Monitor as the primary classifier, continuous snapshot polling as the timeline mechanism, per-analytic timeline hooks, process-wide unfiltered event soup without shell / diagnostic-scope filtering, auto-declaring the bottleneck class in the rollup, scoped-only gauges that hide cross-shell pool saturation

**Compute diagnostic mode**:
Shell-scoped developer state that pauses default compute dispatch for the active **shell context** so work can be released one **compute step** at a time within a focus set of **Player**s. Distinct from merely opening **compute diagnostics** for observation: the Compute tab is read-only until the operator explicitly arms freeze mode, or the process starts frozen via `api.compute_diagnostics_start_frozen` (only meaningful when compute diagnostics are enabled). When freeze mode is armed, every **Player** in **compute diagnostic scope** stays frozen for automatic dispatch and dequeue -- including allowlisted players. The **allowlist** is a **focus set** for observation and **single-step** / **Run**; it does **not** free-run those players. **Single-step** advances exactly one schedulable **compute step** within the focus set, then re-freezes; with an empty allowlist, single-step is a no-op (operator must name a focus player first). **Run** follows the server's single-step preview: it single-steps while the preview names a target (refreshing the diagnostics snapshot after each step), polls while focus work is in progress (`work_in_progress`, including persist), and stops when nothing in the focus set is steppable on a confirming poll. Non-focus held work does not keep Run polling. Selection approximates unfrozen global-pool order: among focus held pool items and focus ready nodes, prefer higher **priority band** (`stream_attached` before `interactive_ensure` before `background`), then initial steps before continuations; on a tie prefer an already-held pool item. The chosen (orchestrator id, scope, execution generation, step index) is pinned for that release so another bound DAG, another step, or a pool item left by an older execution of the same scope cannot steal the dispatch slot or the dequeue grant. The pin carries no band: a band that changes between preview and release keeps the same target. A would-dispatch target arms one focus ready-node dispatch slot plus a paired dequeue grant (inline steps clear an unused grant so it cannot orphan); dispatch gates stay side-effect free and slot consume happens only after every gate passes. **Freeze armed** is sticky across **shell context** changes within the same game (turn or **perspective** shift): a new context enters frozen when freeze was left on, so computation does not start before the operator is ready; the player allowlist resets on each context change (focus set empty again). The operator shell that freeze scopes to is process-wide, and the last shell notified wins: a table-stream open and every diagnostics call notify, so a reconnect, a second tab, or a stream on another turn moves it. While freeze is armed, a change of operator shell re-runs the gate at once: work that left **compute diagnostic scope** dispatches without waiting for an unrelated dispatch pass, and work that entered it is held from its next dispatch. A walk's only ready hop is its lowest unfinished turn, so a turn change releases a walk left behind only when that hop is above the new shell turn; a perspective change releases all of it. **Freeze armed** disarms on game change. With **start-frozen**, the first contact with a game (shell notify or orchestrator bind) arms freeze with an empty allowlist without an Arm freeze click; operator disarm remains sticky for that game id within the process. While freeze is armed for a game, the server treats new shell contexts under that game as default-frozen at the orchestrator diagnostic boundary (no client race required for compute gating). Client freeze controls rehydrate from freeze-status / snapshot after SPA reload (server in-process registry is source of truth; not durable across process restart beyond start-frozen). **Compute completion history** is per shell context. Freeze uses both an orchestrator **dispatch gate** (blocks new pool submissions and **inline** steps) and a pool **dequeue hold** (workers do not dequeue frozen-scope items already queued). The dequeue hold holds live work only: a queued item whose execution has ended (aborted or replaced) is picked anyway and dropped unrun, so it never lingers in the pool queue. In-flight pool work for frozen scope runs to completion in v1; no mid-step cancellation. A recompute of fleet or scoreboard behind **fleet evidence generation** is ordinary work under these controls: it is still submitted, nodes inside **compute diagnostic scope** stay frozen, and nodes outside that scope keep dispatching. A generation bump still drops hops not yet inside expensive execution, including hops freeze is holding ready. A step already executing still finishes and does not persist or stamp the new generation ([Diagnostics freeze during a stale recompute](https://github.com/SteveDraper/Planets-Console/issues/619)). Freeze gates dispatch, never subscription: fleet and scoreboard table streams subscribe every requested player whether or not freeze is armed, so a frozen row is still submitted and accepted (busy chrome) while its nodes wait behind the gate. A frozen table stream stays open for as long as freeze holds its rows; a dropped connection retries, and after the retries are exhausted the held rows show an error. Enabled only when the server process opts in via configuration (off by default). Distinct from scores-only **inference global pause** (tier-ladder hold within one stream scope).
_Avoid_: allowlist free-run (unfreeze selected players), global pause (scores inference only), stream debug player filter (client-only narrowing), narrowing table-stream subscriptions to the focus allowlist (freeze gates dispatch only), pool-only freeze (misses inline steps), single-node completion (one full analytic compute node per click), freeze on tab open, always-on diagnostic controls in production, start-frozen without compute diagnostics, duplicate sessionStorage player filter alongside server allowlist, freeze dropping on shell context change while still armed, carrying allowlist across context changes, sticky freeze across game change (unless start-frozen re-arms the new game), single-step with empty allowlist releasing non-focus work, single-step bind-order ignoring priority bands, burning a single-step slot when a later dispatch gate rejects, a stale pool item using up a grant pinned for a newer execution, exempting a fleet or scoreboard recompute behind fleet evidence generation

### Game data

**GameInfo**:
Domain model for the planets.nu **Load Game Info** response -- players, settings, schedule, win conditions, and related metadata for a game. Stored as one document at logical path `games/{gameId}/info`.
_Avoid_: game metadata (too vague), loadinfo payload

**TurnInfo**:
Domain model for the **`rst`** object from planets.nu **Load Turn Data** -- planets, ships, scores, and the rest of a single turn from one **perspective**. Primary input to **turn analytics**.
_Avoid_: turn blob (informal), RST (use TurnInfo in project prose; `rst` is the upstream field name)

**Perspective**:
A player slot in a game: `1` .. `11` for participants, or `0` for spectator. Used in storage paths and Core routes (`games/{gameId}/{perspective}/turns/{turn}`). Participant slots are stable for the life of the game. Spectator `0` is readable only when **viewpoint eligibility** allows it (live game, login not a player).
_Avoid_: player id (ambiguous with in-game entity ids), viewpoint (the UI-facing player choice), pseudo-viewpoint (SPA implementation name)

**Player**:
A participant entity in **GameInfo** or **TurnInfo** (the `Player` dataclass) -- username, race, resources, and related fields. Identified by in-payload ids and names; located in the game by **perspective** slot, not by those ids alone.
_Avoid_: perspective, viewpoint, player slot

**Planets.nu upstream**:
The live planets.nu JSON API the console calls to refresh **GameInfo** and load missing turns. Distinct from Core, BFF, and local storage.
_Avoid_: external API (too generic), host (when meaning the web service, not game rules)

**Accelerated start open**:
The span of an accelerated game (`settings.acceleratedturns` = N > 0) before the first full host processes move N: `game.turn < N`. While open, each **Player** makes solo moves and `players[].turn` is the latest turn that **Player** can load; once closed, `players[].turn` freezes and `game.turn` governs. One rule, `api.concepts.accelerated_start_turns.is_accelerated_start_open`; every turn rule below derives from it.
_Avoid_: accelerated window (the scoreboard inference term), pre-host game

**Perspective latest turn**:
The latest turn one **perspective** can load: `game.turn` for the spectator; for a **Player**, `players[].turn` while **accelerated start open**, else `game.turn`. Elimination does not lower it. Computed in Core (`latest_turns_by_perspective`, exposed through `GameService`). A perspective's latest turn is loaded from **Planets.nu upstream** without an explicit `turn` (turnless) for the spectator, and for a **Player** while accelerated start is open; every other turn is loaded explicitly. A loaded turn is identified by `settings.turn` and `game.id`; `game.turn` is the host turn and trails `settings.turn` on turns played during accelerated start.
_Avoid_: current turn (ambiguous between `game.turn` and a player's own turn), selectable max

**Superseded pre-host turn**:
A **Player**'s stored turn N (`settings.acceleratedturns` = N >= 2) that was loaded while **accelerated start open**, so it is pre-host (`game.turn` < `settings.turn`), in a game whose accelerated start has since closed. The first full host replaces turn N, so Core's stored-turn reader hides it from turn-content reads, stored checks and listings (it reads as not stored), while its settings stay readable; every load path then refetches it and the next **turn ensure** overwrites it. It is never deleted, and a pre-host N is never written once the game is closed (the store rejects it). Turns 2..N-1 are pre-host forever and are never superseded. Rule homes: `api.concepts.accelerated_start_turns.superseded_pre_host_turn` and `StoredTurnHeader.is_pre_host`.
_Avoid_: stale turn, deleted turn

**Current-turn score row**:
A scoreboard row that belongs to the turn it is stored on: it reports that turn (`score.turn` = `settings.turn`). A pre-host turn played while **accelerated start open** carries only the game's turn-1 board, so none of its rows are current-turn rows; Planets.nu boards do not mix turns otherwise. Analytics read a turn's scoreboard through this rule, and **military score build inference** has nothing to infer from a row that is not one. Rule home: `api.concepts.scoreboard_rows.is_current_turn_score`.
_Avoid_: own-turn row, reliable row (an accelerated-start term)

**Omitting board**:
A scoreboard whose **current-turn score rows** all carry 0 in the six change columns (`shipchange`, `freighterchange`, `planetchange`, `starbasechange`, `militarychange`, `prioritypointchange`) even where totals moved: Planets.nu omitted them. Detected per board, never per row: idle players show all-zero rows on populated boards. When the turn normalizes (`board_normalizes`: not turn 1, not turns 2..N, not the turn-2 opening reveal, not pre-host), Core derives each row's columns from the same owner's totals on the prior turn when it decodes a stored turn. Stored documents are untouched. Rule homes: `api.concepts.scoreboard_deltas.board_omits_change_columns` and `normalize_scoreboard`.
_Avoid_: zero board, empty deltas

**Score change source**:
Where a scoreboard row's six change columns come from (`Score.change_source`, `ScoreChangeSource`): `reported` (as Planets.nu sent it), `prior_row_total_diff` (derived on an **omitting board** from the owner's prior row), `joined_at_baseline` (a **late joiner**) or `unknown` (no usable prior row). Unknown and joined rows are never read as zero: `api.concepts.scoreboard_deltas.scoreboard_row_changes` is the only reader of the six columns and returns none for them.
_Avoid_: delta source (the inference observation's vocabulary), fallback

**Late joiner**:
A **Player** who takes an open slot mid-game: on an **omitting board**, the owner has no row on a stored prior board that has rows for other players, and the owner's warship, freighter, planet, starbase and military totals equal its homeworld starting baseline (priority points excluded). Its columns stay as sent and it is marked `joined_at_baseline`. An owner present on the prior board who has reset to baseline is not a late joiner, and neither is an absent owner off baseline (a replacement who inherited a position); that one is `unknown`. Rule home: `api.concepts.scoreboard_deltas.normalize_scoreboard`.
_Avoid_: new player, replacement player

**Turn ensure**:
The operation that guarantees **TurnInfo** exists in storage for a **shell context** scope. If the turn document is already present (and is not a **superseded pre-host turn**), returns immediately; otherwise loads from **Planets.nu upstream** and writes storage. Analytics must not run until ensure succeeds for that scope.
_Avoid_: prefetch, lazy load (without "ensure" semantics)

**Storage-only load**:
Opening a game already present in storage without **login identity**, for dev or demo. **Turn ensure** may skip upstream credentials when the turn is already stored; otherwise login is required.
_Avoid_: offline mode, cached game

### Analytics

**Analytic**:
A registered analysis feature the user can enable -- tabular output, a map overlay, or both. Each has an `analytic_id`, Core computation, and BFF shaping for the SPA. Which analytics are enabled is a **client preference** persisted globally in localStorage (survives reload; not scoped per game).
_Avoid_: widget, report, metric

**Turn analytic**:
An **analytic** computed from **TurnInfo** for a specific game, turn, and **perspective**. Invoked through the shared Core route `.../turns/{turn}/analytics/{analytic_id}` and corresponding BFF routes.
_Avoid_: query, dashboard tile

**Generic analytics route**:
The BFF paths `GET /analytics/{analytic_id}/table` and `.../map` shared by every **turn analytic**. The path parameter selects the handler; response bodies are shaped per analytic in code, not as separate OpenAPI paths per id.
_Avoid_: per-analytic endpoint (when meaning this shared route pattern)

**Turn analytic wire contract**:
The JSON table or map payload one **turn analytic** returns through the **generic analytics route** (or any analytic-specific BFF route). Default: owned in the SPA under `src/analytics/<analytic_id>/` (hand types, Zod, normalizers) -- not in central OpenAPI codegen. Per-analytic OpenAPI models are optional when a strict shared contract is required.
_Avoid_: analytics schema.ts (implies all analytics share one generated file)

**Central BFF contract codegen (default layout)**:
Generated TypeScript from OpenAPI is split by BFF router **regeneration boundary** (e.g. games, shell, diagnostics, analytics catalog). Each slice OpenAPI dump includes **full `$ref` closure** for its paths (duplicate cross-router schemas across slices is acceptable in v1). Turn analytic table/map payloads stay out of those slices unless explicitly promoted to OpenAPI. See [ADR 0003](docs/adr/0003-frontend-bff-contract-codegen.md).
_Avoid_: one schema.ts for the whole BFF, splitting generated files by line count only

**Filtered OpenAPI dump**:
A build step that subsets the full BFF OpenAPI document by path prefix (and pulled-in component schemas) before `openapi-typescript` runs, producing one generated module per slice. Preferred v1 mechanism for **central BFF contract codegen** (over multiple live OpenAPI endpoints or Redocly-only workflows).
_Avoid_: hand-editing generated TypeScript to split it after the fact

**BFF OpenAPI filter script**:
Python under repo `scripts/` (e.g. `filter_bff_openapi.py`) subsets the dumped BFF spec before `openapi-typescript`; invoked from `npm run generate:api` after `generate:api:dump`. Keeps JSON `$ref` walking in the same toolchain as the OpenAPI dump, not in `packages/frontend`.
_Avoid_: fragile shell-only filters without component closure

**OpenAPI slice closure (v1)**:
Each filtered slice includes every `components.schemas` entry reachable from that slice's paths. Cross-router schemas may be duplicated in multiple slice dumps and generated TypeScript modules; a separate shared slice is deferred until import duplication becomes a problem.
_Avoid_: schema-shared as a required v1 dependency for every slice to compile

**Generated slice CI**:
CI verifies committed `schema-<slice>.ts` files match the filtered OpenAPI dumps (`make check_frontend_api_slices`) and fails if monolithic `src/api/schema.ts` reappears (`make check_frontend_api_no_monolithic_schema`; both run in `make ci`).
_Avoid_: relying on reviewers to notice stale or monolithic generated types

**Generated schema import rule**:
Application code imports the smallest matching `schema-<slice>.ts` module for types; `bff.ts` remains the facade for HTTP calls. Do not add a barrel `schema.ts` that re-exports every slice (that recreates a single monolith in git and in review).
_Avoid_: `import from './schema'` as the default in feature folders

**Turn analytic catalog**:
`TURN_ANALYTIC_CATALOG` in `api/analytics/catalog.py` is the single declarative source of truth for turn analytic ids, SPA-facing metadata (`name`, `supports_table`, `supports_map`, `type`), and order. `catalog.py` imports no Core compute, so BFF descriptors and `catalog_entry()` read it without dragging in the compute graph. Core **turn analytic registration** objects (`TURN_ANALYTIC_REGISTRATIONS` in `registry.py`) reference catalog entries via `catalog_entry(analytic_id)` and bundle the context `compute` handler plus an export-catalog placeholder. `registry.py` derives only the `TURN_ANALYTICS` handler map from registrations and aligns them to the catalog with `tuple_aligned_with_turn_analytic_catalog` -- the same helper the BFF uses for its descriptors -- so a missing or extra registration fails at import and the public order follows the catalog. There is no second, registry-owned catalog. Adding an analytic requires: one `TurnAnalyticCatalogEntry` in `catalog.py`, one Core **registration** (catalog entry reference + context `compute` handler + export catalog placeholder) appended to `TURN_ANALYTIC_REGISTRATIONS` in `registry.py`, one BFF `_BFF_DESCRIPTORS_BY_ID` entry (table/map shaping), and -- once exports ship (#93) -- wiring the registration's export catalog into the export registry. Custom SPA chrome is an optional **shell analytic registration**; omit it for generic checkbox and generic table. The catalog prevents metadata and id drift between Core and BFF.
_Avoid_: editing derived `TURN_ANALYTICS` directly (append one registration instead); re-deriving or re-publishing a second catalog from registrations (the catalog is the source, not a derivation); maintaining separate catalog and handler maps in Core; merging Core handlers with BFF shapers into one cross-layer list; inline duplicate catalog metadata in registrations instead of `catalog_entry()`

**Analytic descriptor**:
The BFF registration object for one **turn analytic** -- optional table/map handlers and diagnostic hooks, with catalog metadata from `TURN_ANALYTIC_CATALOG` via `from_catalog_entry`. Aggregated in `REGISTERED_ANALYTICS`; the SPA catalog comes from this list via `GET /bff/analytics`.
_Avoid_: METADATA dict, handler registry (when meaning the consolidated descriptor)

**Shell analytic registration**:
The SPA plugin for one **turn analytic**'s **Shell** chrome, keyed by **turn analytic catalog** id (`ShellAnalyticRegistration` in `packages/frontend/src/analytics/shellAnalyticRegistry.ts`). Optional slots: `renderSidebar` (`null` = generic checkbox for that **view mode**), `TableView` (MainArea table body), `queryParams` (`appendTable` / `appendMap` composed from `shellAnalyticQueryParams.ts` -- the only write site for appender functions; generic table/map GET uses that module so `bff.ts` does not import React chrome), `availability` (GameInfo inactivity reason; `null` = available), and `stream` (**shell-lived stream** `shellLivedStream({ hook, Provider })` -- `{ hook, Provider }` plus a typed `Mount`). `renderSidebar` receives `ShellAnalyticSidebarContext`: `viewMode`, `catalogItem`, `enabled`, `onToggle`, plus shell-owned `turnDataReady` and `analyticScope`. Sparse: no registration means generic checkbox and generic table, not an error. Distinct from Core turn analytic registration, **analytic descriptor**, and the map fetch/merge registry. See [ADR 0026](docs/adr/0026-shell-analytic-registration.md).
_Avoid_: SPA analytic registration, analytic descriptor (when meaning frontend chrome), second SPA catalog, stuffing sidebar/table chrome into the map fetch/merge registry, treating GameInfo availability as **view mode** greying

**Shell-lived stream**:
A **table stream** session mounted in the **Shell** above **view mode**, so toggling tabular vs map does not tear it down. **Fleet stream** is the reference. The scoreboard **inference table stream** is shell-lived too, and only while build inference is on, so an enabled scoreboard that the current **view mode** greys still has a live session. Table tiles and the map layer consume the same demuxed session (typically via a registration-owned React context).
_Avoid_: fleet stream inside the table tile, a second fleet protocol for map, tearing down an enabled scoreboard stream on **view mode** change

**Analytic export**:
A queryable surface one **turn analytic** exposes as a single **analytic export value schema** tree, queried with JSONPath **analytic export paths** and scope parameters (game, turn, **perspective**, optional **Player**). Scope binds on the query with ambient defaults; path-prefix rules override where defaults are wrong or forbidden. Distinct from the **turn analytic wire contract** and from direct **game concept** imports -- consumers use the **analytic query context** even when the provider delegates to `api/concepts/`.
_Avoid_: analytic API, internal getter, wire payload reuse, flat scalar export per field

**Analytic export catalog**:
The self-describing **analytic export value schema** tree and path-prefix scope rules registered by one **turn analytic**. One schema tree per analytic; scope is not baked into separate root shapes. Every turn analytic implements the pattern; an empty catalog is valid. Aggregated at the Core layer for discovery (**MCP export query hatch**: summary or full catalog, then JSONPath query).
_Avoid_: multiple scope-specific root schemas per analytic, OpenAPI per path (v1)

**Concept-shim analytic**:
A **turn analytic** whose primary job is to expose **game concept** results as **analytic exports** with a stable catalog id, while its SPA table/map surface may be thin or absent. **Connections** is the reference shape: reachability math lives in **Connections engine** (`concepts/`); the analytic adds export entry points and UI-facing options. Allows arbitrary Core information to enter the uniform export graph without duplicating concept code inside unrelated analytics.
_Avoid_: fake analytic, concept wrapper module (when meaning the registered turn analytic)

**Analytic query context**:
The in-process Core facility passed into **turn analytic** computation through which one analytic requests **analytic exports** from another. Owns scope validation (game, turn, **perspective**, optional **Player**), per-request memoization, **analytic export ensure**, **analytic export ensure probe**, **analytic export hatch-read**, and cycle detection. `query(...)` runs ensure then materialize; `hatch_read(...)` materializes only when persisted / ensure-final; `probe(...)` walks declared export dependencies and reports missing steps without starting expensive compute. v1: export queries run only through this context during Core compute -- not nested HTTP export-query routes. The **MCP adapter** reuses the same export handler implementations in-process (hatch query / ensure), not an HTTP adapter. The **compute orchestrator** does not own a long-lived **analytic query context**; callers supply per-**compute request** orchestration needs (see **compute orchestrator** -- orchestration bundle on the node). Full query-context memoization remains a caller/session concern, not the process-wide scheduler's bound state.
_Avoid_: export microservice, cross-analytic REST (v1); binding one **analytic query context** for the lifetime of the **compute orchestrator**

**Analytic export hatch-read**:
Core in-process read (`AnalyticQueryContext.hatch_read`) of an **analytic export** that materializes only when the scope is persisted / ensure-final -- same **analytic export result** envelope as **batched export query**, no new **analytic export ensure**. Otherwise `unavailable` with `needs_ensure` (not admitted) or `in_progress` (admitted, not yet final). MCP `query_analytic_export` wraps this function; `query(...)` still admits ensure.
_Avoid_: hatch as ctx.query, partial trees as `ok`, MCP-only unavailable reasons

**Analytic export ensure**:
Idempotent producer step before materialization: bring one **analytic export** scope to the best terminal state available. Execution is the **compute orchestrator** dependency DAG (`submit` root scope from `ENSURE_DEPENDENCIES`, singleflight attach, optional orchestration-plane wait) -- not a nested sync `ensure_export` walker or **fleet gap-fill coordinator**. Invoked by **analytic query context** `query(...)` when inline ensure is allowed, not by ad hoc cross-imports. Ensure scope is typically `(game_id, perspective, turn, player_id)` for row-scoped exports such as **scores** `$.solutions.*`. For **scores**, ensure schedules a **inference row run** so orchestrator ``tier_solve`` owns CP-SAT (ambient and historical); it must not sync-solve on the materialize/ensure thread. Large missing-step counts use **analytic export ensure probe** + background ensure job ([#109](https://github.com/SteveDraper/Planets-Console/issues/109)) with progress feedback, not a single blocking HTTP request (`ensure_blocked` on oversized inline `query`). Truncated pseudo-baseline unwind remains a #109 / follow-on product choice on top of **fleet materialization provenance**.
_Avoid_: mutating query (vague), read-only export materializer, user visit order as prerequisite, sync CP-SAT inside scores ensure/materialize, second ensure engine beside the orchestrator DAG

**Analytic export ensure baseline**:
The point where an ensure-unwind chain stops without further **analytic export ensure dependencies**. **Analytic-specific:** e.g. **fleet** at turn 1 has no prior fleet (implicit empty composition); **scores** at turn 1 does not require **fleet** at turn 0 -- game-start neutral priors apply. **Accelerated-start floor:** when `acceleratedturns = N` (`N > 0`) and the requesting scope is at or above **N**, turn **N** is the ensure/materialization baseline (deps on turns `1..N-1` are skipped). **Storage floor:** if a dependency turn at or above the ensure floor is not stored for the **perspective**, probe reports `turn_not_stored` (root **unavailable**), not a neutral baseline -- distinct from authoritative empty export data at turn 1 / accelerated turn N. Compute DAG planning auto-fetches those turns when a login-backed `ensure_turn` hook is present on the query context.
_Avoid_: global turn-1 shortcut without per-analytic rules, silent fallback to ambient turn when a prior turn is missing

**Analytic export ensure dependency**:
A provider-declared upstream requirement in one analytic's **analytic export catalog** (e.g. in `exports.py`): which other **turn analytic** export must be ensured before this analytic's export can be ensured for a scope. Declared by the **provider** (not consumers). Probe DFS and ensure unwind follow these edges -- e.g. **scores** at turn *N* declares **fleet** at *N−1* for the same `player_id`; **fleet** at *N* declares **scores** at *N* for the same `player_id`. Cross-turn unwind stops when a step is already persisted/terminal or the chain reaches an analytic-specific **ensure baseline** (no further dependencies).
_Avoid_: consumer-declared dependency lists, central dependency graph file, materializer-inferred chains

**Analytic export ensure probe**:
Dry-run dependency walk for a requested consumer scope: **analytic export ensure dependency** edges plus persistence and scheduler status checks only -- no CP-SAT or full materialization. Returns missing ensure steps (e.g. per `analytic_id`, turn, `player_id`) for confirmation UI, progress denominators, and threshold policy (block inline ensure when step count is high). v1 SPA access: dedicated BFF **export ensure orchestration** routes (probe and background job progress stream) -- not HTTP export-query routes; in-process `query(...)` remains Core-only.
_Avoid_: route-probe (implementation jargon), running ensure during probe, BFF JSONPath export query endpoints (v1)

**Analytic export scope**:
Scope parameters on an export query (game, turn, **perspective**, `player_id`, connection **options**, etc.). Unspecified dimensions default to the ambient compute scope (shell turn, **perspective**, and related context). **Path-prefix scope rules** in the **analytic export catalog** declare where defaults are wrong or forbidden (e.g. `$.evidence.*` uses ambient **perspective** only; `$.solutions.*` requires explicit `player_id`). The **analytic query context** validates scope, enforces **perspective**-visible stored turns for cross-turn reads, and merges **analytic persistence** when needed. Missing stored turns or unknown players yield root **unavailable** -- not silent fallback.
_Avoid_: scope baked into separate root schemas, omniscient cross-perspective reads

**Analytic export cycle detection**:
While resolving exports in-process, the **analytic query context** maintains a resolution stack keyed by `(analytic_id, normalized scope parameters, normalized path set)`. Re-entering the same key is a hard error (true cycle). Cross-turn chains differ in scope (e.g. turn *N* vs *N−1*) and are not cycles. Different paths at the same scope (`$.ships` vs `$.aggregates`) are not a cycle. Per-request memoization applies for identical keys.
_Avoid_: analytic-id-only cycle check, treating path variants as re-entrant cycles

**Analytic export availability**:
Whether a Core **analytic export** query can be satisfied for the requested scope. Independent of SPA sidebar enablement (**client preference** in localStorage) -- enablement controls which table/map wire payloads the SPA fetches, not whether Core may resolve exports during compute or future MCP calls. An export may still return unavailable when data is missing (turn not stored, persistence not populated, invalid scope, **analytic export cycle detection** trip, etc.).
_Avoid_: enabled analytic check, client toggle gate

**Analytic export value schema**:
The single self-describing JSON-shaped type tree one **turn analytic** publishes in the **analytic export catalog**. Structure is independent of scope -- scope selects which slice of the tree is populated. Top-level branches may differ in role (e.g. `solutions`, `hullCatalogMask`, `slots`, `evidence`) with **path-prefix scope rules** per branch. Catalog documents array **ordering semantics** (e.g. `$.solutions` sorted descending by **inference solution rank weight** so `$.solutions[0]` is the top held explanation). Wire values are JSON-serializable for future MCP adapters.
_Avoid_: flat scalar-only catalog, separate schema per scope, SPA table row as the schema

**Analytic export path**:
A JSONPath selector into the analytic's **value schema** tree -- e.g. `$`, `$.solutions`, `$.solutions[0]`, `$.solutions[0].shipBuilds[0]`. One **analytic query context** request binds scope once, materializes the tree (memoized), then resolves one or more paths (**batched export query**). Zero matches yield **analytic export path none**, not root **unavailable**.
_Avoid_: custom path dialect, treating empty index as query failure

**Analytic export result**:
Discriminated outcome of one path query through the **analytic query context**. Top level: **`ok`** when the export tree can be established for scope; **`unavailable`** when it cannot (e.g. `turn_not_stored`, `invalid_scope`, `needs_ensure`, `in_progress`). Under **`ok`**, each path gets a **path result**: **`value`**, **`none`** (zero matches -- e.g. `$.solutions[0]` when `solutions` is `[]`), or **`invalid_path`**. Batched paths do not fail the whole query when one path is **`none`**. **`cycle_detected`** is a hard error (exception). **Analytic export hatch-read** uses `needs_ensure` / `in_progress` instead of admitting ensure.
_Avoid_: top-level failure for path none, conflating none with turn_not_stored, treating in-flight as `ok`

**Analytic export path none**:
A **path result** status: root available, JSONPath valid, zero nodes matched. Distinct from a matched JSON **`null`** and from root **unavailable**. No ships in a solution is **`none`**, not an error.
_Avoid_: path miss as query failure

**Batched export query**:
One **analytic query context** request resolving multiple JSONPath selectors under one scope binding -- e.g. `["$.solutions[0]", "$.meta.searchStatus"]` without re-materializing the tree.
_Avoid_: N sequential queries when one tree pass suffices

**Analytic export materializer**:
The per-**turn analytic** function (`materialize_export_tree`) registered in Core that builds the JSON tree for a validated **analytic export scope** on first path touch (memoized on the **analytic query context**). Declared alongside **`EXPORT_VALUE_SCHEMA`** (JSON Schema dict), **path-prefix scope rules**, and ordering semantics in `analytics/<id>/exports.py`. Table/map handlers and **concept-shim analytic** providers should call the same materializer (or shared helpers it uses) so wire output and export queries stay one source of truth. When materialization can be incomplete (e.g. **military score build inference** still running or not yet started for that scope), the tree includes a documented **`meta`** branch with explicit status so consumers can warn users -- not only best-so-far data with no signal.
_Avoid_: duplicate domain logic in handler vs exports, silent partial data without status

**Analytic export meta**:
A documented branch of the export value tree (e.g. `$.meta`) carrying **materialization lifecycle** status independent of path **`none`** / **`value`**. Generic **`searchStatus`** values: **`not_started`**, **`in_progress`**, **`paused`**, **`stopped`**, **`complete`**. Consumers warn users when status is not **`complete`** (e.g. fleet analytic: prior-turn inference not ready). **`complete`** with path **`none`** is authoritative empty data, not bad data. Scores product `status`, leftover (`unexplainedMilitaryDelta2x` or **unknown-loss leftover**), `placeholders`, and **lattice signature**s live on the functional export tree as siblings of `$.solutions`; band residual and named compute failures stay under `$.diagnostics`. None of those belong in **`searchStatus`**. Optional **`solutionsHeld`** counts held rows under **`complete`** / in-progress partial trees.
_Avoid_: inference-only statuses in generic meta, inferring quality from empty paths alone

**Analytic export registry**:
Core aggregation of every turn analytic's export catalog (`analytics/exports/registry.py`). Import-time validation: each `TURN_ANALYTIC_CATALOG` id has a registry entry (empty catalog allowed). Dispatches materialize + JSONPath resolution for **analytic query context** queries.
_Avoid_: per-consumer ad hoc import of analytic modules

**Base map**:
The always-on map layer (`type: base`, id `base-map`) that renders planet nodes from **TurnInfo**. Fetched automatically in **map mode** and omitted from the analytics sidebar; other map analytics overlay it.
_Avoid_: background layer, planet layer (without "base map")

**View mode**:
Shell display mode for the main area: **tabular** (stacked analytic tables) or **map** (React Flow graph). Analytics grey out in the selector when they do not support the active mode.
_Avoid_: layout mode, display type

**Map display retention**:
While map data for the current **shell context** is loading, the SPA may keep showing the last displayable **combined map** and leave **MapGraph** mounted so the viewport is preserved. Clears synchronously when **game id** or **perspective** changes; still applies across **turn** steps within the same game and viewpoint. No loading overlay while a retained map is shown -- the stale frame is intentional and silent. Owned by `useRetainedMapDisplay` in the frontend; TanStack Query does not retain across turn or ensure gaps.
_Avoid_: keepPreviousData (implementation detail; not the product concept), stale map cache

**Map layer**:
One analytic's contribution to the combined map graph -- nodes and/or edges merged with **base map** and other enabled map analytics via id-prefixing.
_Avoid_: overlay (acceptable informally; prefer map layer in docs)

**Map interaction surface**:
The SPA owner (under **map mode**) of pane pointer state, hit epoch, contribution registry, **map hover composition policy**, and hover chrome -- and later click / context-menu dispatch. Paint **map layer**s stay pointer-event transparent; they do not capture the pointer.
_Avoid_: hover manager (undersells click/menu scope), MapGraph (implementation host), tooltip service (too narrow)

**Map interaction contributor**:
A registration on the **map interaction surface** that supplies hit-testing plus typed hover blocks (sync lines/rich content and/or async fetch), scoped by contributor role (planet, fleet, minefield, region, cartography, …). Click / context-menu handlers are the same registration concept in a later slice.
_Avoid_: overlay hover handler, analytic-private mouse listener, pointer-events hit circle as the primary path

**Map hover composition policy**:
Declarative rules over **map hover contribution** kinds (not analytic ids alone) that decide how simultaneous hits compose: `yieldsTo`, `mergesWith`, and `stacksWith`. `mergesWith` folds **descriptive** contributions into one host panel as titled sections; `stacksWith` keeps independent chrome/placement for contributions that must not be swallowed into that panel (e.g. **map-element** affordances); `yieldsTo` suppresses a contribution while another is active.
_Avoid_: blockedByPlanetHover (implementation flag), policy keyed only by analytic id, stacksWith as an analytic-to-analytic edge, imperative special cases scattered across overlays

**Map hover contribution**:
One hit payload produced by a **map interaction contributor** for the current pointer: typed content plus a **kind** that selects composition behavior. A single contributor (e.g. Stellar Cartography) may emit multiple contributions of different kinds at once.
_Avoid_: hover line (too narrow), tooltip (chrome, not the contribution), analytic hover (ambiguous when one analytic has several kinds)

**Map hover contribution kind**:
Classification of a **map hover contribution** for **map hover composition policy**. v1 kinds: **descriptive** (titled panel sections -- planet facts, fleet ships, region/cartography text) and **map-element** (affordance-like hover that may stack independently of the descriptive panel -- e.g. wormhole endpoint/edge chrome).
_Avoid_: analytic id as kind, rich vs string (implementation shape of a block, not composition class)

**Map region overlay**:
A shaded designated area on the map used to highlight a region rather than a single planet or ship. Shared wire field **`regionOverlays`** with discriminated geometry: **coverage** (hybrid disk unions plus nebula-local patches where \(V(P)\) / **Nebula Scanner** distort the footprint) or **boundary** (closed path of line and circular-arc edges, optionally with colocated envelope disks). Style metadata (fill color, kind id) and optional **domain annotations** (pin flag, status, candidate count, pinned player identity) travel with the geometry -- not English UI strings. Shared rendering and merge concern across map analytics; Core owns coverage/boundary truth and the SPA blits (and formats hover/display copy). Distinct from cartography hazard circles (`overlayCircles`). Per-analytic client preferences decide which kinds/modes are shown -- Visibility kind toggles do not own non-Visibility overlays.
_Avoid_: overlay circle (cartography-specific), cartography layer (Stellar Cartography only), treating all region overlays as Visibility-owned, client-side reimplementation of coverage policy, full-map 1 ly boolean grids as the default wire, homeworld-only parallel wire field, Core-owned English hoverSummary

**Visibility analytic**:
A map-only **turn analytic** (`analytic_id` `visibility`) that draws **map region overlay**s for ship, planet, wormhole, sensor and minefield-detection coverage from the **viewpoint** (plus **Share Intel** partners as scan origins). Per-**visibility region kind** toggles and **base colors** are **client preferences** persisted globally in localStorage (sticky across sessions and games, same pattern as **Cartography layer** toggles): checkbox + color control; client may override wire defaults. Fresh install defaults: all kinds on with distinct default base colors; overlapping kinds use independent semi-transparent fills (fixed z-order). Core names the kinds that apply under the game's settings (`availableRegionKinds`); the control of any other kind is disabled and nothing is drawn for it. Wormholes and Planets each have a **cumulative** choice, off by default, that shows everywhere the kind has covered on any turn through the viewed one. It comes from the companion analytic `visibility-history`, requested only while an enabled, available kind is cumulative. Until it is loaded, or if it fails, the map shows the single-turn region and the Visibility tile says so. Distinct from **Fleet player visibility**.
_Avoid_: fleet player visibility, sensor picture (homeworld evidence sense), scan radius alone (one of several region kinds), per-game preference scope for these toggles

**Visibility region kind**:
One toggleable shaded coverage family inside the **Visibility analytic**. v1 kinds: **ship scan coverage** (where non-special-case ships are detectable within ship-scan range of **planet and ship** origins -- starbases are not separate origins; they share planet coordinates); **active Sensor Sweep coverage** (union of sensor-mission range disks around ships whose mission is **Sensor Sweep** or **Bioscan** this turn); **potential Sensor Sweep coverage** (same range around non-bioscan ships that could set Sensor Sweep, plus bioscan hulls that use Bioscan instead); **active minefield detect coverage** (union of minefield-detect range disks around ships on **Mine Sweep** this turn); **potential minefield detect coverage** (same range around ships that could set Mine Sweep -- any starship); **wormhole scan coverage** (shown as Wormholes: where ships on **Sensor Sweep** or **Bioscan** this turn detect wormholes, with the origins of active Sensor Sweep coverage at the range `GameSettings.wormholescanrange`); **planet scan coverage** (shown as Planets: where planets are visible, with the origins of ship scan coverage at the range `GameSettings.planetscanrange`). Planet scan coverage applies only in games with **limited planet visibility**: `allplanetsvisible` is false and `planetscanrange` is less than the map diagonal. Wormhole and planet scan coverage are the cumulative-capable kinds. Geometry is boolean coverage footprint -- industry and defense-post gates describe what Sensor Sweep reports are possible inside those regions, not the disk shape; ion-storm center hiding affects minefield *reports*, not detect-disk shape. Probability banding is out of scope for v1. Sensor-mission range and minefield detect range each default to 200 ly (Host labels); bind a `GameSettings` field if one is present (none exposed on turn settings today). Advanced Bioscan nebula-planet exceptions are a documented follow-on if they differ from the shared \(V(P)\) model. Scan origins for all kinds include the viewpoint player's units and **Share Intel** partners' units (product approximation: either `relationto` or `relationfrom` ≥ Share Intel). Full Alliance adds no extra region-origin rules beyond Share Intel for this analytic. For ship scan, planet scan, wormhole scan and Sensor Sweep kinds, nebula handling matches ship/planet visibility: at point \(P\), effective range is \(\min(\mathrm{baseRange},\, V(P))\) when \(P\) is in a nebula (else `baseRange`), using Core cartography \(V(P)\) from density; **Nebula Scanner**–equipped ship origins apply a 100 ly floor inside nebulae (still capped by `baseRange` if smaller). **Minefield detect** kinds are ideal disks only -- nebulae do not reduce minefield scan distance (Nu help). Coverage is emitted as hybrid **map region overlay** geometry where nebula modulation applies (ideal disks + nebula-local patches), else disk-only. Cloak, Stealth Armor range reduction, Hide in Warp Well, and other special detection abilities remain v1 exclusions (documented, not drawn).
_Avoid_: cartography layer, fleet player visibility, detection probability field, treating Sensor Sweep nebula rules as a boolean punch-out distinct from ship \(V(P)\), applying nebula denting to minefield detect disks, treating detect coverage as the minefields themselves (that is the **Minefields analytic**), a fixed 100 ly wormhole range, offering planet scan coverage in a game without limited planet visibility

**Minefields analytic**:
A map-only **turn analytic** (`analytic_id` `minefields`) that paints **known minefield**s from the shell turn's **TurnInfo** `minefields[]`. Selectable in the sidebar; greyed in tabular **view mode**; unavailable when `GameSettings.nominefields`; not Visibility detect coverage, not Cartography, not homeworld evidence.
_Avoid_: folding fields into Visibility or Cartography, base-map always-on mines, Console-side last-seen ledger of fields the host has dropped

**Known minefield**:
One `Minefield` on the current **perspective** **TurnInfo** (`id`, `ownerid`, `isweb`, `ishidden`, `units`, `infoturn`, `friendlycode`, `x`, `y`, `radius`). The host's known set for that RST -- including fields whose `infoturn` is older than the shell turn. Not a reconstructed history across stored turns.
_Avoid_: only-in-scan-range fields, fleet last-seen analog, treating a missing RST field as still present

**Minefield type**:
Whether a **known minefield** is **normal** (`isweb` false) or **web** (`isweb` true). The **Minefields analytic** sidebar enables and paints each type independently.
_Avoid_: regular vs web as separate analytics, Crystal-only web layer

**Minefield pre-decay radius**:
`floor(sqrt(units))` for a **known minefield** -- last-known size before this host turn's decay. Prefer `units` over the stored `radius` field when they disagree.
_Avoid_: using stored `radius` as the decay input, ly as a stroke width

**Minefield post-decay radius**:
`floor(sqrt(remaining units))` after one decay step on that field. Default remaining is `round(0.95x) - 1`; if the pre-decay disk intersects any known nebula on this RST, remaining is `round(0.85x) - 1`. Whole field switches rate; nebulae do not stack.
_Avoid_: center-in-nebula-only, partial-area decay, Cartography nebula-layer toggle as the known set, dense/hardened rates (follow-on)

**Minefield paint policy**:
Per **minefield type**, mutually exclusive fill coloring: **owner** (shared **per-player** palette, ignoring global **player color mode**) or **stance** (inbound `relationfrom >= Safe Passage` plus the viewpoint's own fields vs everyone else). Stance threshold is locked to Safe Passage, not the Settings **diplomacy color threshold**.
_Avoid_: Nu my/ally/enemy three-bucket mines, following global player color mode for owner paint, encoding web-immunity host settings in color

**Minefield map pane**:
Dedicated MapGraph SVG overlay for the **Minefields analytic**. Not `overlayCircles` and not **map region overlay**s. Fills composite with isolated commutative `plus-lighter`; 1px screen-stable strokes are source-over after fills.
_Avoid_: cartography overlay circles, Visibility region kinds, painter's-algorithm z-order by radius

**Minefield hover**:
One **descriptive** **map hover contribution** (role `minefield`) listing every enabled-type **known minefield** whose pre-decay disk contains the pointer -- same many-rows idea as a **fleet location ring** tooltip listing every ship in the stack. Click / context menu out of scope.
_Avoid_: picking only the smallest field, one contribution per overlapping field, analytic-private mouse capture

**Territory**:
A map-only **turn analytic** (`analytic_id` `team-information`) that paints the nearest-planet partition of the shell turn. **By team** off paints **player territory**. **By team** on paints **team territory**. Selectable in the sidebar; greyed in tabular **view mode**. Spec: [design-team-information-analytic.md](docs/design-team-information-analytic.md).
_Avoid_: Team information (as the display name), in-game team coloring (`Player.teamid`), a tabular roster tile

**League team**:
The competitive organization identified by `Player.leagueteamid`. `0` means that **Player** has no league team. The turn carries the id. The name is the Planets.nu player-group name for that same id (`playergroups.groupid`), not a turn field.
_Avoid_: in-game team (`Player.teamid`, `GameSettings.teamsize`), race, alliance, diplomacy circle

**League team directory**:
The shared map from a **league team** id to that team's Planets.nu group name. An id with no resolved name stays unnamed. The same id names the team in every game.
_Avoid_: team-information analytic payload, in-game team roster

**Team territory**:
The **Territory** partition unioned by **league team**. Owners with no league team stay unpainted. Each legend row can hide that league team's fill; legend hover and map hover still outline and name it.
_Avoid_: **player territory**, a fixed-radius ownership disk, in-game team (`Player.teamid`)

**Player territory**:
The **Territory** partition unioned by the owning **Player**. Every player who owns a planet is a region, including a player with no **league team**. Fills use the per-player palette and ignore diplomacy color mode. Each legend row can hide that player's fill; legend hover and map hover still outline and name it.
_Avoid_: **team territory**, diplomacy-family colors, **Territory movie** color assignment

**Team territory site set**:
Which planets compete as nearest-planet sites for **Territory**. **All planets** leaves cells nearest an unowned planet (`ownerid == 0`) unpainted. **Owned planets only** drops unowned planets, so those cells join the nearest owned planet.
_Avoid_: a second analytic, recomputing the partition in the SPA

**Territory movie**:
Playback of **Territory** at the current **viewpoint**, one frame per host turn from 1 through the game's current host turn. Each frame paints that turn's **base map** over that turn's **Territory**. The Territory tile writes that playback into one HTML document and opens it in a new window.
_Avoid_: load-all, the shell's selected turn, a video file

**Territory movie color index**:
The palette position a **Territory movie** assigns to one **Player**, or one **league team**, inside that selection. The owner keeps it for the rest of the open movie, including while unchecked and while that selection is empty, and no other owner in the selection receives it.
_Avoid_: console per-player palette, analytic border hue, remapping indexes when the selection count changes

**Sphere map**:
A game with `GameSettings.sphere` true. The map rectangle of size `mapwidth` by `mapheight`, centered on `(2000, 2000)`, is a torus: distance wraps on both axes, including when `mapshape` is round. Planets.nu calls this setup Sphere.
_Avoid_: `Game.maptype` (hosting category), treating `mapshape` as the wrap flag, black-hole ergosphere

**Stellar Cartography**:
NuHost optional map geography (star clusters, nebulae, wormholes, black holes, debris disks, and related ion-storm behavior). Exposed in the console as one map-only **turn analytic** with per-element layer toggles.
_Avoid_: SC (in user-facing copy), space hazards (too broad)

**Ion storm layer**:
A **Cartography layer** for `ionstorms[]` inside the **Stellar Cartography** analytic. Shown in the sidebar only when game settings enable ion storms; when shown but the current turn has no `ionstorms[]`, the toggle is inactive (greyed, with hint).
_Avoid_: ion storms analytic (separate registration)

**Cartography layer**:
One toggleable element family inside the **Stellar Cartography** analytic (e.g. nebulae, wormholes). Layer on/off is a **client preference** persisted globally in localStorage (not per game). Geometry comes from **TurnInfo** via the analytic.
_Avoid_: overlay type, map feature (without cartography context)

**Cartography sample**:
Host-aligned numeric or label values (ion voltage, star radiation, black hole max warp, etc.) at a map coordinate for the current turn. Computed in Core **game concepts**; the SPA requests a **batched** sample for hover and shows every applicable layer in one tooltip.
_Avoid_: hover popup (generic)

**Debris disk** (map):
A destroyed-system field centered on a seed planet (`debrisdisk > 1` on the turn snapshot; value is border radius in ly). **Planetoids** (`debrisdisk == 1`) always render on the **base map**. The **Stellar Cartography** analytic adds an optional **Debris disk borders** layer (outline only) for towing and minefield context; warp-well rules unchanged. For **homeworld locator**, planetoids are not traditional planets: they cannot be **homeworld candidates** and do not count in **homeworld cluster constraint** neighbor bands.
_Avoid_: debris disks checkbox (use **Debris disk borders**)

**Star cluster** (map):
A lethal core plus halo in `stars[]`, keyed by shared cluster `name` across one or more bodies. Radiation and neutron clusters share the same wire shape today; the console renders them under one **Cartography layer** until cluster kind can be classified reliably.
_Avoid_: neutron star (as a separate layer id before classification exists)

**Homeworld locator**:
A **map-only** **turn analytic** (`supports_table=False`) that heuristically infers each **Player**'s starting **homeworld planet** and visualizes **homeworld candidates** on the map. Uses **GameInfo** settings (e.g. `hwdistribution`, cluster counts) plus turn planet data; may emit **slot-anchored candidates** and **orphan homeworld candidates**. UX is the sidebar **homeworld locator panel** plus map markers/overlays and context menus -- no main-area tabular tile. Inference signals and Starmap layout constraints: [design-homeworld-locator-analytic.md](docs/design-homeworld-locator-analytic.md).
_Avoid_: HW finder, start planet analytic, main-area homeworld table tile

**Homeworld planet**:
The starting planet assigned to a **Player** slot at map creation. Distinct from **Officer Homeworld** (account metagame UI on planets.nu). Not a boolean flag in **TurnInfo** exports; inferred by the **homeworld locator** or confirmed manually.
_Avoid_: Officer Homeworld, home planet (without "homeworld" qualifier)

**Homeworld candidate**:
One inferred or confirmed **homeworld planet** position (or constrained region) with a confidence tier. Either **slot-anchored** (tied to a **homeworld owner**) or an **orphan homeworld candidate** (location-first when owner assignment is ambiguous).
_Avoid_: HW guess, probable start

**Slot-anchored homeworld candidate**:
A **homeworld candidate** tied to a specific **homeworld owner** (the **Player** / slot whose starting HW this is believed to be). Primary output mode when player count and map settings support one homeworld per slot. Wire may still carry the owner slot under the field name `perspective` (same 1-based slot id space as storage **perspective**) -- that field means owner attribution, not shell viewpoint.
_Avoid_: player HW, slot HW (in docs without "candidate"), calling owner attribution "perspective" in prose

**Orphan homeworld candidate**:
A **homeworld candidate** not yet tied to a **homeworld owner** -- a planet or region that looks like a homeworld under heuristics or geometry, pending owner assignment or manual race annotation.
_Avoid_: unassigned HW, floating candidate

**Homeworld owner**:
Which **Player** (by 1-based slot) a **homeworld candidate** or **homeworld sector** is attributed to -- "whose homeworld this is." Distinct from shell **perspective** / **viewpoint** (whose TurnInfo and sensor picture the analytic is reading), even though both use the same slot-number id space. Ownership evidence assigns or strengthens **homeworld owner**; location evidence does not.
_Avoid_: perspective (for this concept in prose), viewpoint, conflating sensor picture slot with HW attribution

**Homeworld inference baseline**:
The earliest available **TurnInfo** (typically turn 1) used as the primary source for planet ownership, population, climate, and map-gen geometry signals in the **homeworld locator**. The baseline reads stored turns only: when turn 1 is not stored, it falls back to the earliest stored turn with **baseline degraded** warning in the **homeworld locator panel**, and recomputes from turn 1 once turn 1 is stored. Baseline facts are not recomputed from the shell turn alone. The dependency-chain fill's login-backed auto-ensure fills **missing intermediate turns** on the evidence refine self-chain when a sparse local store would otherwise block contiguous refine through the shell turn.
_Avoid_: treating shell turn as baseline, silent fallback without UI signal, inference turn, T1-only mode, requiring every historical turn to already be on disk when credentials can fetch them

**Baseline degraded**:
**Homeworld locator** state computed from a baseline turn other than turn 1 (or before turn 1 ensure completes). Baseline-profile **definite** matches are treated cautiously; the panel shows which turn was used and prompts loading turn 1 when possible.
_Avoid_: weak baseline flag, stale T1 warning

**Homeworld inference evidence**:
A later-turn signal that increases or decreases confidence in a **homeworld candidate** without replacing the **homeworld inference baseline**. For the location slice (#36): **ship origin distance signal** (location-deduped observations; soft / non-promoting) and **single-starbase new-build evidence** (hard definite). Ownership / slot-binding evidence (ship proximity envelopes, sector ownership from max travel, direct planetary ownership sightings) is a separate analytic concern -- not #36.
_Avoid_: secondary heuristic, turn N guess, folding ownership inference into location evidence refine

**Homeworld location evidence** *(#36)*:
Later-turn signals and baseline facts that strengthen **where** a **homeworld planet** is (which planet in / near a sector), not **who** owns which **homeworld sector**. Durable form is a **homeworld location provenance** list per candidate (or sector location), parallel to ownership provenances. v1 machine kinds include **ship origin distance signal** (weak) and **single-starbase new-build evidence** / baseline profile match (strong). UI **homeworld assertion** adds an **asserted**-strength location provenance. Display **homeworld confidence tier** is derived from this list.
_Avoid_: sector ownership from ship age envelopes, proximity-as-ownership, planetary ownerid sightings as this slice, treating location confidence as independent of provenance strength

**Homeworld ownership evidence** *(#269)*:
Later-turn signals that strengthen **homeworld owner** attribution for **homeworld sectors**, plus the same preferred-candidate / nearby planetary `ownerid` accumulate on the **baseline floor** (so the viewpoint definite HW can unique-pin its sector at turn 1 -- evidence refine is not a DAG node at the baseline turn). v1: ship travel envelopes from a known fleet `built_turn` on each roster player's on-disk ledger at that refine turn, including an **approximate fleet**, or ship-id/scoreboard max age when that ship has no known `built_turn` (`turns × warp²`; unknown engines → W9; gravitonic hulls only; ignore HYP-capable hulls). The locator does not ENSURE fleet. The **fleet-age change clock** reopens this turn, and every aggregate whose evidence chain reads it, when those ages change. Envelope strength stays the class already mapped for `ship_travel_envelope`. Sector reachable-set reduction adds an owner when only one sector remains; preferred-candidate and nearby (≤162 LY) planetary `ownerid` sightings **add** slots to a sector's **possible homeworld owner set**, each with a provenance collection. Distinct from **homeworld location evidence**. Each provenance kind maps to a **homeworld evidence strength class**; display/decision state is derived from those lists (not a separate ownership attribution flag). Does not invent location candidates.
_Avoid_: a final-fleet ENSURE edge from the locator, treating an **approximate fleet** as ensure-final, keying the reopen off **fleet evidence generation** or **fleet materialization provenance**, depending on fleet with `player_id=None` (always-satisfied no-op), treating origin-distance tier promotion as ownership assignment, calling sector ownership "perspective", collapsing multi-owner evidence to a single forced pin without strength resolution, using FC=`HYP` alone as the HYP capability test

**Fleet-age input stamp**:
Per roster player, the known `ship_id → built_turn` map (skipping **`merged`** rows, which are identity duplicates of their survivor) that a turn's **homeworld evidence aggregate** took from that player's fleet ledger file at that turn. A missing file is its own value. The stamp records which ages that turn's refine used; it is written when the turn is refined and is not compared to the files when deciding whether a turn is satisfied (the **fleet-age change clock** decides that). See [ADR 0035](docs/adr/0035-homeworld-fleet-age-input-stamp.md).
_Avoid_: ownership provenance, fleet evidence generation, fleet materialization provenance, ensure-final, re-reading ledger files on every satisfaction check

**Fleet-age change clock**:
Durable per-**perspective** record, at `games/{gameId}/{perspective}/analytics/homeworld-locator`, of when each turn's roster `ship_id → built_turn` maps last changed. It holds a monotonic `generation` that increments when a roster **Player**'s map is created, removed, or edited, and `lastChangeByTurn` (per turn, the generation of its latest change). Each **homeworld evidence aggregate** stores the generation its refine read before it read ledger stamps (`fleetAgeObservedGeneration`); it is fleet-age stale when a turn on its evidence chain (the turn, its prior, ..., the baseline floor) changed after that generation, or when that generation is ahead of the clock. Stale aggregates stay stored until a refine replaces them; refines never write the clock. A save that leaves the build-turn identity unchanged does not touch the clock. Satisfaction reads one aggregate and this clock, never ledger files and never lower turns. The map payload carries the shown aggregate's `fleetAgeObservedGeneration`, and the enabled locator's refetch poll asks the same rule whether that aggregate is stale along the shown turn's chain. Not **fleet evidence generation**. See [ADR 0035](docs/adr/0035-homeworld-fleet-age-input-stamp.md).
_Avoid_: fleet-age stale marker, a moving refine frontier (`staleFromTurn`), fleet evidence generation, an in-memory epoch ring, a refetch notice from a change log (`afterEpoch` / `fromTurn`), per-turn ledger comparison, a chain of prior-turn revisions

**Homeworld sector owner set**:
Per **homeworld sector**, the set of possible **homeworld owner** slots from **homeworld ownership evidence**, each carrying a provenance collection (machine facts: kind, turn, strength class, and signal-specific ids/distances). Empty when unknown; membership and uniqueness for **display and sector pin** are **derived** by **homeworld evidence strength** resolution plus a display-time cross-sector trim (slots uniquely settled strong/asserted, or definite slot-anchored location pins, are omitted from other sectors' overlay sets -- durable aggregates keep full membership so asserts can change without sticky holes). Overlay ``isPinned`` is that projected set having exactly one member. Surfaced on sector region-overlay wire facts for hover/title/pin; not itself a confidence tier and not candidate wire `perspective` (though a uniquely resolved owner may bind orphan candidates for layout-prior).
_Avoid_: single forced owner when same-strength evidence conflicts, English hover strings in Core, storing sector ownership only as candidate.perspective, treating the set as independent of provenance strength, pinning from slot-anchored presence instead of unique projected owner

**Homeworld evidence strength class**:
Ordered strength of a single provenance on either the **ownership** or **location** axis: **weak** < **strong** < **asserted**. Kind → class mapping (v1): **location** -- origin-distance observation = **weak**; baseline profile match = **strong**; single-starbase new-build = **strong**; UI location assert = **asserted**. **Ownership** -- `nearby_planet_ownership` = **weak**; `preferred_candidate_ownership` = **weak**, or **strong** when that preferred candidate is already **definite** on the location axis; `ship_travel_envelope` = **strong**; UI ownership assert = **asserted**. Geometry / co-sector / definite-neighborhood culls do not mint provenances -- they only remove candidates from consideration.
_Avoid_: binary inferred/user-asserted as the only durable distinction, conflating layout-prior selection status with evidence strength, one shared strength ladder that couples ownership to location, treating culls as strong positive evidence

**Homeworld evidence strength resolution**:
How decision/display state is derived from a provenance list on one axis. **Max strength wins:** only provenances at the highest present **homeworld evidence strength class** decide; lower-strength facts remain for explanation. Within the winning class: one consistent conclusion → resolved (unique **homeworld owner** / **definite** planet); conflicting conclusions at that same strength → unresolved (**ambiguous** owners / **possible** location). Asserted-vs-asserted conflicts stay unresolved until one assertion is revoked -- no silent last-write.
_Avoid_: scored/numeric blend of strengths, last-write asserted override, dropping lower-strength provenances on assert, coupling ownership resolution to location resolution

**Homeworld location provenance**:
One typed evidence fact that a specific planet (or still-unpinned sector location) is / is not the **homeworld planet**, carrying a **homeworld evidence strength class**. Parallel to ownership provenances on **homeworld sector owner set** members. Machine kinds include soft origin-distance observations (**weak**), baseline profile matches and single-starbase new-build promotions (**strong**), plus UI **asserted**. Location confidence for map/table is **derived** via **homeworld evidence strength resolution**.
_Avoid_: only collapsing location into candidate.attribution, treating ownership provenances as location facts

**Ship origin distance signal**:
A **homeworld inference evidence** cue: a ship observed near a characteristic travel distance from an **existing** **homeworld candidate** planet (slot-anchored or orphan already in locator state) -- never used alone to invent new orphan candidates. Uses host-aligned `max_travel_distance` in **game concepts** (not YAML). v1 match bands by movement class: **non-gravitonic** -- warp-8 (64 LY) and 81 LY (pod hop / non-gravitonic warp-9); **gravitonic** -- gravitonic warp-8 (128 LY) and gravitonic warp-9 (162 LY), applied only when the sighted ship is gravitonic. Match within a small LY tolerance band (implementation constant, ~±1 LY). Other warp speeds are out of v1 scope. Does **not** promote confidence tier. Durable form: **origin-distance observation**.
_Avoid_: YAML distance lists, exact-only float equality with no tolerance, applying gravitonic bands to non-gravitonic ships, creating orphans from distance matches alone, all-warp tables in v1

**Origin-distance observation**:
One durable **ship origin distance signal** record keyed by (**turn**, ship **x**, ship **y**). Stores match set `M` of candidate planet ids in the origin-distance band. Co-located ships on the same turn merge into one observation by unioning `M`. Persisted on the **homeworld evidence aggregate** as `originDistanceObservations`. Does **not** flip **homeworld confidence tier**. Replaces the former per-(planet, turn) independent-hit accounting.
_Avoid_: per-ship observation rows at the same location, one-hit-per-planet-turn counting, treating observation count as definite promotion

**Single-starbase new-build evidence**:
A strong **homeworld inference evidence** rule: when a sighted ship is treated as built on the previous turn (v1: first appeared in this **viewpoint** **perspective**'s stored turns on *T−1*, or fleet `built_turn == T−1` when available) and that owner's scoreboard starbase count is exactly 1, a single implicating sighting (origin-distance or at-planet) **immediately promotes** the implicated candidate **possible → definite**. Skip when starbase count is unknown or hidden (**Stealth Mode**). Rationale: with one yard, the new ship spawned at that starbase planet. This is the only automatic hard definite from location evidence.
_Avoid_: treating multi-starbase new builds as HW-certain, requiring a host ship-age field that TurnInfo does not provide

**Homeworld confidence tier**:
Derived display strength for a **homeworld candidate** on the **location** axis from its **homeworld location provenance** list via **homeworld evidence strength resolution**. **Definite** when the winning location strength is **strong** or **asserted** and that class resolves to one planet; **possible** when only **weak** applies, or the winning class conflicts. Orthogonal to **homeworld selection status** and to sector **homeworld ownership** resolution.
_Avoid_: most probable as a confidence tier, probability score as the tier enum, treating binary attribution as the tier, storing tier as authoritative over provenance lists

**Homeworld selection status**:
Annotation on a **homeworld candidate** in the **homeworld candidate view** indicating whether it is the **most probable homeworld candidate** for its **homeworld sector** under **homeworld layout prior selection**. Distinct from **homeworld confidence tier** and from **homeworld attribution**. Surfaced on the shared map/table candidate wire as **`isMostProbable`** (boolean; false when ineligible or not selected). For the **shell turn** only, the selected planet-id set is persisted on that turn's **homeworld evidence aggregate** under `layoutPriorSelection` with **`LAYOUT_PRIOR_ALGORITHM_VERSION`**, candidate `inputFingerprint`, and soft-evidence `evidenceLambda`; materialize reuses it when version, fingerprint, and λ all match and recomputes+rewrites on mismatch. Not computed or persisted for intermediate refine turns. Evidence refine rewrites clear the selection block; TurnInfo invalidation deletes the aggregate (selection included).
_Avoid_: confidence tier (for this concept), probability score as a stored field, persisting selection on every refine turn, third confidence tiers enum value, recomputing layout prior on every map/table read when a current-version shell selection exists

**Most probable homeworld candidate**:
The single **possible** **homeworld candidate** in an unpinned **homeworld sector** chosen by **homeworld layout prior selection** as that sector's contribution to the selected set. At most one per sector; none when the sector already has a **definite** (the definite is the set member for that sector instead). Wire: **`isMostProbable: true`**. Map styling is distinct from ordinary **possible** markers (e.g. double-layer dotted ring); the **homeworld locator panel** shows a matching confidence label.
_Avoid_: most probable confidence tier, treating definite as most-probable labeled

**Homeworld layout prior selection**:
The set of one position per participating **homeworld sector** that minimizes an equal-family-weighted layout-prior cost using the **homeworld layout distribution asset** for the game category plus soft **origin-distance observation** evidence. Cost = mean over ring edges of `-log` Normal density of clockwise-neighbor separation plus mean over unpinned set members of `-log` Normal density of map-center distance (asset `mean`/`std` per family) plus soft evidence `E(S)` from persisted origin-distance observations (`P(o|S)=|S∩M|/|M|`, turn means, on nonempty turn `t` `E=(E+w(t)e_t)/(1+w(t))` with `w(t)=λ^t`, default λ=`origin_distance_evidence_lambda` 0.95; empty turns leave `E` unchanged; stand-ins do not absorb credit). Clockwise-neighbor means angle-sorted around map center with Euclidean distance to the next on the ring. Per sector the set member is: the **definite** planet when pinned; else a real **possible** planet (**most probable homeworld candidate** when chosen); else a **homeworld layout stand-in** when the sector has planet-scan-unobserved band area; else the sector does not participate. Pinned **definite** members are fixed in the set and omitted from the center-distance family. Selection is a **budgeted anytime** solve: a configurable computation budget must yield a feasible selection promptly, and additional budget may only improve or leave unchanged the incumbent cost (exact global optimum when budget allows is a goal, not a hard requirement on every request). Anneal continuity (deliberate dual-seed + projection -- not a single warm-started anneal): when shell turn `> 1`, the facade runs **two inline solves** at full budget and keeps the lower cost (then tie-key) -- **this-turn RNG seed** for variation / exploration, **previous-turn RNG seed** to maintain SA dynamics where local evidence is unchanged; if the previous shell selection remains a complete admissible assignment, it is scored without SA and preferred when better (**stability against SA noise**). On exact cost ties, prefer the lexicographically smaller tuple of selected planet ids (stand-in-only sectors sort after real planets). Same inputs and **`LAYOUT_PRIOR_ALGORITHM_VERSION`** must yield the same selected planet-id set (search may be stochastic only under a seed derived from those stable inputs). Opinionated layout prior -- not evidence promotion. Eligible only under the same gate as **homeworld region overlay** emission: **homeworld region geometry (v1)** (`hwdistribution=2`, `mapshape=0`), game category epic|standard, and a viewpoint pin fixing ring rotation; otherwise no **most probable homeworld candidate** annotations. Shell-turn result is versioned-persisted (see **homeworld selection status**); algorithm or cost/stand-in/tie-break policy changes bump `LAYOUT_PRIOR_ALGORITHM_VERSION`. See [ADR 0009](docs/adr/0009-homeworld-layout-prior-budgeted-solver.md).
_Avoid_: evidence promotion, independent scoring per candidate without a joint set, inventing sectors without a viewpoint pin, true nearest-Euclidean neighbor as the separation metric (asset is clockwise-neighbor), dropping empty-but-unobserved sectors from the ring when a stand-in can close it, raw unnormalized double-sum of the two families, non-deterministic selection across identical inputs, unbounded search that hangs map materialize, soft-invalidating shell selection without an algorithm version bump when evidence is unchanged, treating exact global optimality as mandatory under every budget, collapsing dual-seed + projection continuity into a single warm-started anneal

**Homeworld layout prior solver telemetry**:
Homeworld-owned process-local run reports for each layout-prior **solver** execution on the materialize path (anneal or enumerate). Captures stop-gate kind/budget, stop reason, wall timing (greedy / SA / refine / total), step counts, greedy / pre-refine / final costs, **last incumbent improvement step** (SA step index of the last new best -- 0 when only greedy), problem-size hints, and a bounded incumbent-cost-vs-step series for anytime tuning. Anneal continuity records **both** inline solves (prev-seed and this-seed). Retained in a last-N ring and queryable for the active **shell context** (Diagnostics **Homeworlds** tab via BFF). Cache-hit reuse of persisted `layoutPriorSelection` does **not** emit a report. Distinct from **compute diagnostics** (orchestrator DAG / pool / freeze only -- analytic-agnostic) and from **request diagnostics** (BFF timing trees).
_Avoid_: embedding layout-prior fields in compute-diagnostics snapshots, per-analytic hooks on the compute orchestrator observer, reporting cache-hit skips as solver runs, unbounded SA step logs

**Homeworld layout stand-in**:
A synthetic map position used only inside **homeworld layout prior selection** for an unpinned **homeworld sector** that has no planet **homeworld candidate** but does have planet-scan-unobserved area in the sector annular band (same planet-scan + nebula model as sector-overlay incompleteness). Chosen among unobserved band sample points as part of the budgeted layout-prior solve by minimizing layout-prior cost for the joint ring (extension hooks may later add other sample scores; not candidate promotion). Not a **homeworld candidate**, not shown as a map marker, and never labeled **most probable**. Contributes to both clockwise-neighbor edges and the unpinned center-distance term so empty nebular wedges still close the ring under the layout prior. If the sector band is fully planet-scan covered and has no candidates, the sector does not participate.
_Avoid_: phantom planet candidate, nebula-only invisibility predicate (scan-range gaps count), treating stand-ins as assertable candidates, unbounded per-combo continuous stand-in search that hangs map materialize, neighbor-only stand-in scoring, folding **ship origin distance signal** planet promotion into stand-in placement without a distinct term

**Homeworld definite-neighborhood cull**:
Materialize-time removal of remaining **possible** (inferred) **homeworld candidates** that lie closer than the **homeworld layout distribution asset** neighbor-separation lower support (`supportMin` for the game category) to any **definite** homeworld. Runs after evidence promotion and alongside **co-sector cull**; does not remove **location-asserted** rows (ownership-only `asserted_cue` does not protect). When layout-prior eligibility fails (no asset category / non-circular gate), this distance cull does not apply -- co-sector cull may still run when sectors are defined. Distinct from `otherplanetsminhomeworlddist` (map-gen “other planets” spacing -- not this cull radius).
_Avoid_: silently reusing otherplanetsminhomeworlddist, culling location-asserted rows, treating co-sector cull as sufficient distance policy

**Homeworld baseline profile**:
Turn-1 planet signals used for **definite** rule matching: owned by the slot's **Player**, clan count at or above a configured minimum (below default `homeworldclans` to allow RGA and population loss), starbase present when `homeworldhasstarbase`, and climate matching the slot's race **preferred temperature** from the race climate catalog (50 deg W default; 100 deg W for Crystals when desert advantage applies -- adjusted per game from **GameSettings** / race flags when available).
_Avoid_: temp-50 rule, 1M pop heuristic (use configured threshold and race-aware climate)

**Race climate catalog**:
Core **game concept** mapping **race id** to preferred planet temperature for **homeworld baseline profile** checks. Static defaults (e.g. Crystal 100 deg W) adjusted per game when settings disable race-specific advantages (Crystal desert advantage off -> 50 deg W like other races).
_Avoid_: HW temp table, climate lookup (generic)

**Homeworld locator config**:
Server-side **analytic policy** for the **homeworld locator**, loaded from amalgamated YAML under the Core API config (not exposed in the SPA UI). Includes minimum clan count for **homeworld baseline profile** matching; soft-evidence absolute-turn weight base `origin_distance_evidence_lambda` (default 0.95; update weight `w(t)=λ^t`) for layout-prior cost; `cluster_fow_density_credit_multiplier` (default 1.0) for **homeworld cluster constraint** FoW density credit; and `use_player_homeworld_sidebar` (default false) to suppress homeworld sector `regionOverlays` emission when the player-sidebar UX is enabled. Soft origin-distance observations freeze once the shared ship limit is reached (scoreboard total ≥ `shiplimit`); the sticky cutoff is the turn before the earliest historical crossing in scoreboard history, not merely the prior shell. Origin-distance match bands use host-aligned constants from **game concepts** (81 LY pod hop, warp-speed range table) -- not ad-hoc YAML distance lists. Hard definite remains SB-only (no promotion-threshold config).
_Avoid_: HW settings panel, client-side heuristic config

**Homeworld locator state**:
Persisted server-side record for a **homeworld locator** run -- cached **homeworld candidates**, slot assignments, and user overrides in **homeworld locator state (game-global)**, plus per-turn **homeworld evidence aggregates**. Serving materializes a **homeworld candidate view** from those layers. Not recomputed every session; refreshed when **homeworld locator invalidation** rules fire or the user requests **homeworld locator refresh**. **User-asserted** records are preserved across recomputes.
_Avoid_: HW cache blob, analytic snapshot (generic), storing only a posterior without the evidence aggregate

**Homeworld locator invalidation**:
When inferred **homeworld locator** state is stale and must recompute. Triggers: **TurnInfo** replace/store for the shell **perspective** at turn *T* (clears turn-scoped **homeworld evidence aggregates** at turns `>= T`, fleet-like); **GameInfo** re-fetch with changed homeworld-relevant settings (`hwdistribution`, `homeworldclans`, `nohomeworld`, etc.) invalidating game-global inferred candidates; a fleet ledger save at turn *T* that creates, removes, or edits a roster **Player**'s `ship_id → built_turn` map (the change is recorded at *T* on the **fleet-age change clock**, aggregates stay stored, satisfaction fails for every aggregate whose evidence chain reads *T*, and an enabled locator refetches a shown map whose aggregate's evidence chain reads *T*). Does not remove **user-asserted** records -- those merge back after inference. Turns after the shown shell are not ensured until that turn is shown.
_Avoid_: cache TTL, automatic refresh timer, append-only horizon cursor as the sole invalidation model

**Homeworld evidence aggregate**:
Turn-scoped durable accumulation of **homeworld inference evidence** through turn *T* for one **perspective**. Computed as a refine over **homeworld locator state (game-global)**, the prior aggregate on its evidence chain (the baseline floor at the first reliable turn of an accelerated game), and observations from **TurnInfo** at *T*. Stores that step's **fleet-age input stamp** and the **fleet-age change clock** generation it observed. Stored under **analytic persistence** at `games/{gameId}/{perspective}/turns/{turn}/analytics/homeworld-locator` (evidence payload in-document). The chain catches up aggregates through the shell turn; the aggregate is not itself the displayed confidence map. On the **shell turn** after candidate-view materialize, may also carry `layoutPriorSelection` (`algorithmVersion` + `inputFingerprint` + `evidenceLambda` + `mostProbablePlanetIds`) for reuse across reads.
_Avoid_: homeworld locator evidence (perspective) as a single non-turn document, posterior-as-sole-persistence, omniscient cross-perspective aggregate, treating layoutPriorSelection as evidence input to refine

**Homeworld candidate view**:
Materialized slot/orphan **homeworld candidate records** with **homeworld confidence tiers**, **homeworld selection status**, and (via sector overlays) **homeworld sector owner sets** for map and table -- derived from **homeworld locator state (game-global)** plus the **homeworld evidence aggregate** at the shell turn. Materialize order: evidence promotion (**possible → definite**), then **co-sector cull** and **homeworld definite-neighborhood cull**, then **homeworld ownership evidence** apply (sector owner sets; unique-owner orphan bind to the same uniqueness fixpoint as overlay ``isPinned``), then **homeworld layout prior selection** (reuse persisted shell selection when algorithm version, candidate fingerprint, and soft-evidence λ match, else compute and persist). Never a substitute for persisting the evidence aggregate itself.
_Avoid_: posterior document (as the primary store), treating display tiers as the only durable form, recomputing layout prior when a current-version shell selection is already on the aggregate

**Homeworld locator refresh**:
Explicit user action (sidebar control in the **homeworld locator** analytic) that forces a full machine recompute: clear inferred game-global candidates and turn-scoped **homeworld evidence aggregates** for the shell **perspective** from the baseline through the shell turn, then rebuild via orchestrator ensure / `force_fresh`. Durable **asserted** provenances in game-global state are preserved; the merge-above-read layer reattaches them after recompute. SPA refetches map and panel candidate data when ensure completes.
_Avoid_: reload button (generic), shell-turn rematerialize-only refresh, baseline-only redo that leaves later evidence stale

**Homeworld candidate record**:
One entry representing a **homeworld candidate** for map/table -- planet id (or region), optional derived **homeworld owner** slot (wire field often named `perspective`), derived **homeworld confidence tier**, and derived cue when an **asserted** location or ownership provenance is present. Machine and user facts live in provenance lists on the ownership and location axes; the record is the materialized view, not a parallel source of truth for attribution.
_Avoid_: override object, manual tag DTO, treating stored attribution as authoritative over provenance lists

**Homeworld attribution** *(derived cue)*:
Wire/UI signal that an **asserted**-strength provenance is present on the location and/or ownership axis for this candidate or sector (e.g. distinct map marker cue). Not a durable binary `inferred` \| `user_asserted` replacement for the provenance lists.
_Avoid_: source flag as sole durable model, manual flag that erases machine provenances

**Homeworld assertion**:
A user-initiated add/replace of an **asserted**-strength provenance on the **ownership** axis, the **location** axis (this planet **is** the HW -- positive only in v1), or both independently. Submitted via Core assertion endpoints (BFF SPA-shaped equivalents). **Asserted** provenances are durable only in **homeworld locator state (game-global)**. A thin merge layer immediately above persistence read unions them with machine provenances from the shell **homeworld evidence aggregate**, so inference, materialize, and **homeworld evidence strength resolution** see a single list per axis and do not know the storage split. Inference recomputes must not drop asserted provenances unless the user revokes them. Revoke removes only the asserted provenance(s); machine provenances remain. Ownership assert payload is a **slot number**; SPA pick-lists may show roster labels as `"<name> (<race>)"` without persisting race as its own annotation. Mistakes are corrected by revoke (and optional re-assert), not by durable “is not” exclusions. **Location** assert may target any traditional (non-planetoid) planet, including one not already in the candidate set -- asserting creates/ensures that location candidate with asserted-strength provenance. **Ownership** assert is **sector-keyed** when **homeworld sectors** exist (planet context menu resolves the planet's sector and writes a sector-keyed assert -- not a second planet-keyed durable form). When sectors do not exist (non-circular / non-round / ineligible geometry), ownership assert is **planet-keyed** on a location candidate and still participates in ownership-axis strength resolution for derived candidate `perspective` -- it does not invent fake sectors. See [ADR 0010](docs/adr/0010-homeworld-assertion-provenance-strength.md).
_Avoid_: override POST that rewrites the whole candidate as inferred-free, requiring both axes in one assertion, writing asserts into turn-scoped aggregates, leaking the game-global vs aggregate split into every processing caller, durable race assertion as a third evidence axis, negative location exclusion provenances in v1, requiring a pre-existing inferred candidate before location assert, inventing synthetic sectors solely to store ownership asserts, dual-persisting sector-keyed and planet-keyed ownership asserts for the same fact

**Homeworld locator panel**:
The **homeworld locator** analytic sidebar details UI -- per-**homeworld sector** collapsible sections (ordered clockwise from the northernmost sector; title = known owner `"<name> (<race>)"` / roster label when known, else Unknown), read-only preferred-first candidate lists with thin FE hover summaries (no backend presentation payloads), **baseline degraded** warning, **homeworld locator refresh**, **homeworld region selection** preset control, and **homeworld envelope overlay toggle** (**Show overlays**). Sector title multi-select (thicker border) in the accordion also drives which **homeworld region overlay** outlines appear via **homeworld region selection**. Candidate row click flashes the map marker and pans only when the planet is outside the current viewport. There is no persistent last-clicked planet or sector highlight. **Homeworld assertion** (ownership via player pick-list `"<name> (<race>)"` → slot; positive location assert / revoke) is **map-context-menu only** -- on **homeworld map marker** and **homeworld region overlay**. Refresh is the only game-state mutation from the panel. No main-area tabular tile. No separate race-assert control; no “is not HW” assert in v1.
_Avoid_: HW settings drawer, annotation modal (generic), race override editor, negative-exclusion assert UX in v1, main-area homeworld table tile, flat-only panel as the long-term shape after #283, backend hover-summary fields for presentation

**Homeworld evidence scope**:
Which **TurnInfo** snapshots supply **homeworld inference evidence** after the baseline. **Baseline** planet signals come from the earliest stored turn for the shell **perspective**; **later-turn evidence** (e.g. ship sightings, origin-distance signals) uses only turns stored at the current **viewpoint**'s **perspective** -- not a union across all slots.
_Avoid_: omniscient evidence, all-perspectives merge

**Homeworld locator state (game-global)**:
Cached baseline metadata, inferred candidate seeds as needed, and durable **asserted** provenances (ownership and location) shared across viewers. Stored at `games/{gameId}/analytics/homeworld-locator` under the **analytic persistence** path convention. Machine evidence stays on turn-scoped **homeworld evidence aggregates**; the **fleet-age change clock** lives in a separate per-**perspective** document; unified provenance lists are produced only by the merge-above-read layer.
_Avoid_: games/{gameId}/homeworld-locator (collides with other top-level game keys), storing asserted provenances only on the evidence aggregate

**Homeworld locator evidence (perspective)** *(superseded naming)*:
Older name for a single per-**perspective** evidence document. Replaced by turn-scoped **homeworld evidence aggregate**; do not use for new work.
_Avoid_: as current architecture -- use **homeworld evidence aggregate**

**Homeworld map marker**:
Map decoration on a **base map** planet node for a **homeworld candidate** at a known planet id. **Definite** tiers use a solid marker; ordinary **possible** tiers use a lighter or dashed ring; **most probable homeworld candidates** (`isMostProbable`) use a visually stronger possible treatment (e.g. double-layer dotted ring). When an **asserted**-strength location provenance is present, the marker adds a distinct attribution cue (border or badge) on top of the derived tier styling.
_Avoid_: HW node (separate graph node), duplicate planet

**Homeworld region overlay**:
The **homeworld locator** analytic's use of shared **map region overlay** geometry for circular-ring sectors (stroke-only annular boundaries, plus optional cluster envelope disks) and, when sector wedges are absent, planet-centered disks-only ``homeworld-planet-envelope`` entries. Which sector **outlines** appear is controlled by **homeworld region selection**; which **envelope disks** appear is controlled by **homeworld envelope overlay toggle** (selected sectors, or planet envelopes when no wedges). Emitted as `regionOverlays` boundary entries (not cartography `overlayCircles`). Slot binding and rival labels are separate slices.
_Avoid_: possible zone (vague), sector blob (informal), overlayCircles for homeworld sectors, homeworld-only parallel wire field

**Homeworld region selection**:
Client preference (localStorage) for which **homeworld region overlay** sector outlines appear: sticky UI presets **Pinned / Unpinned / Selected** (default appearance Selected), plus an init-only internal preset **``all``** (UI still shows **Selected**) used until overlays are ready. Sole materialize owner is MapGraph via ``useHomeworldRegionSelectionMaterialize`` (gated on homeworld enabled + live map frame + not layers-pending + homeworld map layer succeeded): ``all`` → **Selected** + an explicit full sector-index list. **Pinned** / **Unpinned** derive outline indexes at read from overlay facts and persist empty ``selectedSectorIndexes`` (no continuous concrete-index rewrite). **Selected** holds a concrete multi-select in the store; entering Selected from another preset snapshots the current effective set; tile/sector toggles force **Selected**. Sidebar Tile uses ``useHomeworldLocatorMapOverlays`` (shared map-layer query) + read/action ``useHomeworldRegionSelection``; the Zustand store stays dumb (preset + indexes + envelope checkbox). Same sticky preference pattern as **Cartography layer** toggles; independent of **Visibility region kind** enablement. Replaces the older **homeworld region display mode** (`off` / `un-pinned` / `pinned` / `all`).
_Avoid_: visibility kind toggle (wrong analytic), per-game preference scope for this mode, treating candidate-click pulse as the outline multi-select, surfacing internal ``all`` on the Region selection control, ``null`` indexes as a second "all" encoding, continuous store sync of Pinned/Unpinned indexes, attributing overlay fetch or materialize ownership to ``useHomeworldRegionSelection``

**Homeworld region display mode** *(superseded naming)*:
Older four-way paint filter (`off` \| `un-pinned` \| `pinned` \| `all`, default `un-pinned`) for **homeworld region overlay** visibility. Replaced by **homeworld region selection**; do not use for new work.
_Avoid_: as current architecture -- use **homeworld region selection**

**Homeworld envelope overlay toggle**:
Client preference (**Show overlays** checkbox) controlling whether 81/162 LY cluster envelope disks paint for **selected** homeworld sectors, or for Core-emitted planet-centered envelopes when sector wedges are absent. Default on. Independent of sector outline multi-select; with sectors present, envelopes paint only for sectors that are selected under **homeworld region selection**.
_Avoid_: reintroducing envelopes for non-selected sectors, backend-owned envelope visibility flag, FE-only circle math when Core already emits planet envelopes

**Homeworld layout distribution asset**:
Committed, reloadable tables for homeworld center-distance and neighbor-separation on epic and standard circular layouts. Each metric stores empirical `supportMin`/`supportMax` (paint band / cull) plus fitted Normal `mean`/`std` for layout-prior `-log` density scoring. Derived from sampled layout histograms, not recomputed from live TurnInfo each request.
_Avoid_: raw sample CSV as runtime input, inventing band radii without the asset, percentile-only cost tables after schema v2

**Homeworld sector**:
One equal-angular wedge of the circular homeworld ring under **homeworld region geometry (v1)** -- the unit that owns at most one true **homeworld planet**, may hold multiple **possible** candidates until pinned, and is the grouping key for **most probable homeworld candidate** selection and co-sector cull. Well-defined only when layout-prior / sector-emission eligibility holds.
_Avoid_: sector blob, treating map display name "Sector" (game title) as this concept

**Homeworld locator availability**:
Whether the **homeworld locator** can run for the loaded game. Inactive (greyed in the analytics selector with hint) when **GameInfo** rules out traditional **homeworld planet** setups -- e.g. `nohomeworld`, **Wandering Tribes** (`wanderingtribescount > 0`), or scenario overrides with no HW planets. No inference, no **analytic persistence** writes.
_Avoid_: disabled analytic (generic), HW not applicable toast

**Homeworld region geometry (v1)**:
Settings-driven circular-ring / sector math for **`hwdistribution=2` (Circular)** on round maps (`mapshape=0`) only. Used first to emit **possible** **slot-anchored homeworld candidates** (and planet-in-sector options) under fog-of-war when baseline profile details are missing for rival slots; **homeworld region overlay** rendering can reuse the same geometry. Other distributions still run baseline profile, evidence, and manual annotation but skip ring/sector geometry until extended.
_Avoid_: full hwdistribution support (v1 claim), treating ring math as overlay-only paint

**Homeworld candidate geometry**:
The non-rendering use of **homeworld region geometry (v1)** -- constraining which planets (or sectors) are plausible **homeworld candidates** per **perspective** slot when **TurnInfo** lacks full planet detail for that owner. Distinct from drawing **homeworld region overlay** arcs on the map.
_Avoid_: overlay-only geometry, profile-only baseline (as sufficient for early-turn multi-slot inference)

**Homeworld cluster constraint**:
Map-gen neighborhood rules from **GameSettings** (`verycloseplanets` within 81 LY, `closeplanets` in the 81--162 LY band, and related spacing) used to score whether a planet is a plausible **homeworld planet** site. Applies on circular ring-site orphans as well as when **homeworld region geometry (v1)** ring/sector math does not (non-circular or non-round maps): ring geometry and cluster minima are AND, not OR. **Planetoids** (`debrisdisk == 1`) never count toward close / very-close neighbor totals and are never **homeworld candidates**. Counts are over the **perspective star chart** (`rst.planets`): FoW-unobserved traditional planets are omitted from the list (Console working rule), not listed as dark stubs. **FoW density credit** may add expected neighbors in planet-scan–unobserved band area from a chart density estimate (YAML `cluster_fow_density_credit_multiplier`, default 1.0), capped per band at the remaining map-gen deficit. Empty planet-scan origins (explicit) mean full-band unobserved credit before that cap.
_Avoid_: ring-only candidate generation without cluster minima, treating cluster counts as overlay paint only, counting debris-disk planetoids as neighborhood planets, assuming `rst.planets` is a complete `numplanets` census

**Fleet analytic**:
A **turn analytic** (tabular and map) that maintains each **Player**'s inferred fleet composition as of the shell turn. Computed at `(game, turn T, perspective P)` using turns stored at **perspective** `P` only -- not an omniscient merge across slots. Combines **fleet observed ship** sightings from `TurnInfo.ships` with **fleet inferred acquisition** rows from **military score build inference** when those results are available. Map layers are per-player, individually color-coded and toggleable; tabular output is one ship list per **Player**. v1 may leave many **fleet field constraint** branches empty; the wire and export schema must still represent partial knowledge when available. See [design-fleet-analytic.md](docs/design-fleet-analytic.md) ([#114](https://github.com/SteveDraper/Planets-Console/issues/114)).
_Avoid_: omniscient fleet, viewpoint-player-only fleet (unless explicitly scoped)

**Backfill earlier turns**:
Per-game setting, default off, shared by every perspective of that game. When on, an enabled **fleet analytic** or scoreboard walks every roster **Player** from the shell turn back to the **analytic export ensure baseline** and schedules each fleet or scoreboard scope that is not ensure-final: missing, generation behind the mark, or an **approximate fleet**. An ensure-final scope stops that player's walk, and the shell turn's scoreboard runs only once its prior fleet is ensure-final. The **homeworld locator** does not start the walk. When off, a stale open turn may materialize earlier fleet ledgers and must not cause scoreboard solves on those earlier turns. A walk already accepted keeps the setting value from when it was accepted. Disabling both the **fleet analytic** and the scoreboard leaves that walk running through to the **analytic export ensure baseline**, including hops not yet scheduled, and those persists are still produced by on-walk executions, so they stamp. Work already executing finishes where it is. The rest of that walk, including hops scheduled after both toggles are off, waits behind analytics the user is watching. Turning either toggle back on for that same walk puts the rest of it ahead again. Leaving either toggle on keeps the walk ahead. Changing the shell turn while either toggle stays on leaves that turn's walk running through to the baseline. Work already executing finishes where it is. The rest, including hops scheduled after the change, waits behind the turn the user is watching. Reopening that turn while the walk is still running puts steps not yet executing ahead again, and the turn just left waits behind. A scope the shell the user is watching submits comes back ahead when it is not yet executing, including a hop shared with a walk that is waiting. A step already executing is not preempted. Changing perspective follows the same rule as changing the shell turn. Coming back to a game while a fleet step from a stopped walk is still executing lets the new walk join that step. The stopped walk still submits no further hop. Changing game stops every accepted walk for the game left behind. Hops not yet executing are dropped, and that walk submits no further hop. A scoreboard step already executing does not persist. A fleet step already executing may finish and stamp, since an on-walk execution produced that persist. Other compute for the game left behind is unchanged. Turning the setting on re-admits each live fleet and scoreboard row the way a fresh connect with the setting on would. A row connect would schedule is rescheduled: its run is cancelled and its walk submitted. For fleet that is no stored ledger or one with any **evidence gap**; for the scoreboard, no stored row or one whose prior fleet is incomplete. A row connect would finish from what is stored is left as it is, so a scoreboard row whose only gap is `fleet_history_behind_mark` is not recomputed, and a generation-0 chain under an absent mark is not rebuilt. A player's scoreboard row is re-admitted before its fleet row. A re-admit may abort an in-flight scoreboard step another caller started, and a blocking export ensure on that scope then fails. If that player still has a non-terminal fleet node from a walk accepted while the setting was off, the re-admit runs only after the last such node completes, and only when the setting is still on and that shell still has a live enabled fleet or scoreboard stream. A scoreboard persist bumps the mark only when no on-walk execution for that player produced it. That bump stops this player's off-screen walk: it submits no further hop, and coming back does not adopt it. Each live shell and each live table stream discards its walk and submits a new one from that turn through scopes that are still not ensure-final. Another player's walk is unchanged. The Settings checkbox is the only writer. An MCP client may read the boolean for a game that has stored **GameInfo**. Any credential-probed login may read it. A stored game with no record reads as off. A game id with no stored **GameInfo** is not found. That read returns only the boolean.
_Avoid_: recursive computation, deep inference, per-perspective compute toggle, treating **analytic freshness** complete as ensure-final, the homeworld locator as the starter of this walk, an MCP write, a field on the **MCP GameInfo view**, walk progress on that read

**Backfill walk stop**:
The stateless command that stops every accepted **Backfill earlier turns** walk in one game, in every perspective, when the shell leaves that game for another game or for none. The SPA sends it for the game it left, and awaits it before it reopens that game's streams. It returns at once for any game id: there is no "current game" on the server and no stopped-walk record, and it writes nothing durable. The walk is that game's non-terminal fleet and scoreboard work submitted on the walk. A hop no worker has picked up is dropped, including a fleet hop already queued for a worker, which is dropped when a worker picks it. A scoreboard step already executing aborts and does not persist; its solve is cancelled (**Inference stream cancellation**). A fleet step already executing finishes and may persist and stamp the mark, unless a **fleet evidence generation** bump has moved the mark, and its fleet work then starts and requeues no further step unless other work still needs it. Fleet and scoreboard work off the walk, other analytics and other games are unchanged. On-walk work that another caller submitted in a game with the setting on (an MCP export ensure, for example) is on the walk and stops too. A stopped walk is its failed scopes: coming back to the game submits a new walk, which replaces them and may join a fleet step still executing. A fleet or scoreboard row still open on that game (another tab, or a stop that arrives late) has its own work stopped too, and restarts its walk once the stop has run, rather than showing an error. A game with no accepted walk is unchanged, and its streams detach as on any other close.
_Avoid_: cancel walk (the stopped scopes are replaced, not cancelled), stopped-walk record, current game on the server, stopping on a turn or perspective change

**Approximate fleet**:
A **Player**'s **fleet acquisition ledger** for one turn, written into that player's **fleet ledger persistence** file. The write copies the full prior ledger (every **fleet ship record**, disposition, evidence event, and **fleet scoreboard departure**), including a stale or approximate prior, records this turn's **fleet scoreboard departure**, then matches this turn's visible ships onto it and runs the **donor trim**, so the write may retire rows **`traded`**. It does not run **fleet count collapse** or add **fleet possibly lost** badges. Badges already on the folded ledger stay, and a this-turn sighting may record a **fleet alibi**. No prior file means the copy starts from an empty ledger and the missing prior is not created, whether or not **Backfill earlier turns** is on. It adds no **fleet inferred acquisition** from this turn's scoreboard. The file records a **fleet count discrepancy** only when the columns imply fewer active ships than the roster; a shortfall or missing columns leave that field unset. A terminal same-turn scoreboard result replaces the file by folding that result into this ledger when the prior is already in it. A prior ledger saved after this file was written replaces the file by copying that prior and matching this turn's sightings again. A file whose turn is a hop of an accepted **Backfill earlier turns** walk that has not finished is left to that hop: the replacement stops at that turn and does not rewrite it or any later file, because the hop's own saves replace them. The copied-prior write stays an approximate fleet until the same-turn scoreboard result is terminal. Either replacement recomputes the discrepancy from the roster it wrote and clears the field when the surplus is gone. A replacement that includes the terminal scoreboard result is not an approximate fleet. **Fleet materialization provenance** has `turnEvidenceAtN` false, and `priorLedgerAtNMinus1` true only when the folded prior is ensure-final or this turn is the **fleet ensure baseline**. It is not ensure-final. While **Backfill earlier turns** is off, scoreboard at the next turn may use that ledger as its prior fleet. While it is on, that missing same-turn scoreboard is work for the chain. The **homeworld locator** may read its known `built_turn` values and does not treat the file as ensure-final.
_Avoid_: ensure-final fleet, partial provenance (the flag pair on a ledger file, not this product state), a second file beside the player's fleet ledger

**Analytic freshness**:
Per-player label on the fleet roster or scoreboard row on screen. The backend paints the stored ledger's or row's **evidence gap**s with each stored paint; the frontend keeps a run phase per row and picks the label from the two. No label means the evidence is complete: the stored artefact has no gap, or nothing is stored and that player's work is accepted or settled (first compute in progress, or nothing to show). **Provisional** (amber): the stored artefact has a gap and the row's run is open, so work in flight may replace it; it does not promise the replacement fills the gap. **Partial** (**partial freshness**, sky): the stored artefact has a gap and the row's run has settled. **Turn load** (slate): nothing is stored, the row was admitted, and no computed result has been shown since that connection began. On the scoreboard the label sits beside inference cell status. The hover names each gap; Provisional adds that it is updating, and Partial with **Backfill earlier turns** off and a `prior_fleet_incomplete` gap suggests turning the setting on. The run phase lives only in the frontend reducers: `connecting` (the seed for a new connection, no label, counts as open), `admitted` (an admission paint), `accepted` (work accepted, progress, or a held result) and `settled` (the row's terminal: complete or error). An internal reconnect keeps each row's phase; a new connection key re-seeds `connecting`. Freeze sends no event, so a frozen row stays Provisional. A skipped inference cell carries no gap, so it has no label even when no scoreboard row is stored. The label is not ensure-final, which is the backend bar on a fleet ledger. Two windows are accepted: a final fleet rewrite at turn P deletes scoreboard row P+1 only when its node completes, so row P+1 paints with no gap until that delete and its reschedule, and a crash in that window leaves it with no gap; and gaps painted on an open stream are not repainted when the mark moves without new work for that row.
_Avoid_: displayStatus, searchStatus, inference product status, ensure-final, a stored generation or mark number on the wire, Provisional as a promise that the evidence will complete

**Evidence gap**:
One piece of evidence a stored fleet ledger or scoreboard row lacks, named by one of three kinds (`EvidenceGapKind`). `fleet_history_behind_mark`: the fleet history it was built from may be older than that player's **fleet evidence generation** mark (`FleetEvidenceMark.is_on_mark` is false for it). `this_turn_scoreboard`: a fleet ledger that does not include its own turn's scoreboard result yet; fleet only. `prior_fleet_incomplete`: the previous-turn fleet it was built on is missing or not ensure-final. A fleet ledger's gaps come from its **fleet materialization provenance** and the mark; a scoreboard row's from its stored generation and the stored fleet at its prior chain turn. A skip row, a row with no prior chain turn, and a row with no fleet on the context carry none. The kinds are the wire field `evidenceGaps` on every stored paint, and the source of **analytic freshness**.
_Avoid_: freshness flag, behind-mark boolean, partial provenance

**Evidence loss**:
A change to saved evidence that can stop a scope from being satisfied. For fleet: a ledger file deleted, or a **fleet evidence generation** mark stored that asks for more than the one before it (`FleetEvidenceMark.asks_for_more_than`: a first mark, a raised generation, or an earlier `appliesFromTurn`). For scores: a stored row deleted or overwritten. For the homeworld locator: the game-wide state written or deleted, or an evidence aggregate deleted. For Visibility: a turn's saved coverage or saved history deleted. The persistence service that makes the change counts it in memory, per key, right after making it (`EvidenceLosses`, `api/evidence_losses.py`), so a delete that fails partway still counts what it removed. A watch (`EvidenceWatch`) started before the evidence is read tells later, without a storage read, whether any of it was lost since; each analytic's `PersistencePolicy.watch_evidence` picks the keys that matter to a root. A compute plan made before such a loss is out of date: it registers nothing and is made again. Not recorded, because no saved evidence is lost: a held-solution bump and a forward move of the mark (an on-walk plan that must write the mark checks for a move itself). Not recorded, and accepted as undetected: a fleet ledger overwritten by a non-final one, a move of the fleet-age change clock, a homeworld evidence aggregate overwritten (even by an older copy), a game-info write that hides a superseded pre-host turn, a turn stored after the walk took it as missing, and a write through the raw store API.
_Avoid_: invalidation generation (it also moves on held solutions, and does not move when a mark is widened), **evidence gap** (what a stored artefact lacks, not a change), counting deleted files only

**Partial freshness**:
The **analytic freshness** label **Partial**: a stored fleet ledger or scoreboard row with an **evidence gap**, shown after that row's run has settled, so no work in flight will replace it. It is a label on screen, not a property of the stored file.
_Avoid_: partial provenance (the flag pair on a ledger file), **approximate fleet** (one cause of a gap, not the label), Provisional

**Fleet observation scope**:
Which stored turns and visibility feed the **fleet analytic** for one shell context. Direct evidence: ships appearing in `turn.ships` on turns `1..T` at the shell **perspective**. Build evidence: **scores** inference per `player_id` on host turns in that same turn range. Cross-perspective union is out of scope. Location constraints from starbase builds may later consume **homeworld locator** or planet-ownership analytics when those exist; v1 may record unconstrained location.
_Avoid_: all-perspectives merge, single-turn-only fleet

**Fleet ship record**:
One row in a **Player**'s fleet table -- a single acquired ship tracked across turns until reconciled or retired. Carries **fleet field constraint** values for id, hull, launcher, beam, engine, built turn (its **first appearance turn**), and last known or inferred location. May originate as **fleet observed ship** or **fleet inferred acquisition**. Observation merge uses an exact known `shipId` when present; otherwise it picks among unlinked id-bound-compatible rows by lock-compatible **fleet build option set** and highest **inference solution rank weight** (see [design-fleet-analytic.md](docs/design-fleet-analytic.md) §4.3 / [#120](https://github.com/SteveDraper/Planets-Console/issues/120)).
_Avoid_: ship snapshot (implies no cross-turn identity), fleet entry (informal)

**First appearance turn**:
The turn a ship first appears in the game -- what a **fleet ship record**'s `builtTurn` means. A ship built in host turn *H* first appears on turn *H+1*, the scoreboard turn that reports it (`ship.turn` on a sighting), so no build appears before turn 2. A scoreboard placeholder's value comes from its segment: one turn (`known`) for an ordinary row or the reported host turn of row *N*; every turn `2..N-1` (`options`) for the accelerated window, whose per-turn split is not knowable. Distinct from the placeholder's **segment scoreboard turn** (`segmentScoreboardTurn` on its `scoreboard_delta` event), which is its identity, and from **inference host turn**. The segment scoreboard turn is not a **scores** scope to read: the ledger's own turn's row holds the inference of every segment it reports, the accelerated window included.
_Avoid_: build turn as host turn (one less), keying placeholders by `builtTurn`

**Fleet observed ship**:
A **fleet ship record** backed by a direct sighting in `TurnInfo.ships` at the shell **perspective**. When the host assigns a stable ship id visible in the snapshot, id is known (or upper-bounded by sequential allocation rules). Position and fitted components come from the sighting turn unless later sightings refine them.
_Avoid_: inferred-only row, ghost ship (without evidence class)

**Fleet inferred acquisition**:
A **fleet ship record** attributed to a **Player** from scoreboard build counts (**military score build inference** `shipBuilds` on a host turn) when no matching **fleet observed ship** exists yet. Hull and component fields may be fixed (from a held solution), a set of options (top-K ambiguity), or unknown. Id may be unknown, range-bounded (e.g. max id from prior game ship count plus builds that turn), or fixed after first sighting. Initial location may be constrained to the builder's starbases (or a region envelope) when planet positions are known; v1 may emit **unknown** until locator/planet analytics supply coordinates.
_Avoid_: proved build history (implies unique solution), scoreboard row (solve-time grain)

**Fleet field constraint**:
How one attribute on a **fleet ship record** is represented when knowledge is partial. **Known** -- single definite value. **Unknown** -- no constraint (`?` in UI). **Bounded** -- numeric range (e.g. ship id `<= maxId`). **Options** -- finite candidate set on one field only when other fields are already known or fixed. **Region** -- location constrained to a set of planet ids, starbase coordinates, or a map overlay (not necessarily a single x/y). Producers may leave constraints empty in v1; consumers and export schema must accept all shapes for forward compatibility.
_Avoid_: nullable-only (collapses bounded vs options), string `?` in API (use structured constraint objects)

**Fleet build option set**:
One feasible fitted-ship specification -- hull + engine + beam + launcher types and slot fills as a consistent tuple. On **fleet inferred acquisition** rows, entries come from **military score build inference** held `shipBuilds`; when top-K solutions disagree, the row exposes a list of option sets (not per-field Cartesian products). The solver's generic freighter combo uses **hull id 0** (not a host catalog id) as a typed "some freighter" sentinel on the option set -- do not rely on the display label alone. UI may show the highest-**inference solution rank weight** set as the display default while listing alternates. On **fleet observed ship** rows, ingest attaches a **single confirmed** option set so beam/launcher slot fills (`ship.beams` / `ship.torps`) are available for display while `fields.beams` / `fields.launchers` stay type-id constraints. Fog-unknown weapon axes keep null type ids and null counts on that option set (display as `?`); confirmed empty weapons use count `0`. Observation reconciliation prefers standard lock-compatible sets, then generic-freighter→freighter-hull, then Federation-only Super Refit fallback (generic freighter→any hull); among equals, highest **inference solution rank weight**, then earliest `builtTurn` upper bound (the known turn, or the latest turn of an `options` value) / ledger order (see [design-fleet-analytic.md](docs/design-fleet-analytic.md) §4.3).
_Avoid_: component Cartesian product, independent field options, combo row (use inference glossary **ship build combo** for solver catalog ids)

**Fleet evidence event**:
One append-only fact in a **fleet ship record** or player fleet summary timeline -- e.g. scoreboard `+1 warship` on a host turn (a build placeholder's `scoreboard_delta` event carries its segment scoreboard turn), inference solution update, direct sighting, id bound tightened, option-set match chosen, **fleet count collapse**, disposition change, **fleet alibi**, **fleet possibly lost** candidacy, **fleet count discrepancy**, or countervailing sighting. Report-derived facts (when ingested) are first-class evidence sources alongside scoreboard and `TurnInfo.ships`. Reconciliation decisions are recorded as events (including which **fleet build option set** index matched, its **inference solution rank weight**, and whether the tie-break was rank weight, `builtTurn`, or ledger order), not overwritten silently. Prior events stay available so a later **fleet reconciliation correction** can reassign a sighting to a different row or revert a collapsed field to **options** without losing history. v1 may not expose correction UI; Core/export representation must support it.
_Avoid_: mutable snapshot only, last-write-wins merge

**Fleet reconciliation correction**:
Re-opening or reversing an earlier observation-to-row link when new evidence contradicts it -- e.g. a second sighting fits a different **fleet build option set**, or scoreboard reconciliation shows one too many **active** rows. Emits new **fleet evidence event**s and adjusts current field constraints and disposition; does not delete prior events. User-facing correction workflow is a follow-on ticket; **fleet acquisition ledger** and exports must retain enough structure to apply corrections deterministically later.
_Avoid_: edit row in place (without audit), manual override (generic)

**Fleet count discrepancy**:
Player-level state when scoreboard ship-count deltas (or future report evidence) imply fewer **active** ships than the ledger shows, but no **strong evidence** identifies which **fleet ship record** was destroyed or traded -- or when **fleet count collapse** cannot absorb enough surplus unknowns to restore equality. It compares active rows with the scoreboard-implied total, not with collapse's cap, so a loss or gift whose departed row the ledger cannot name shows a discrepancy from that turn on every later turn until the row is retired (collapse keeps the departed row rather than merging it away). v1 does **not** flip row **fleet ship disposition** on guesswork (no FIFO demotion). The discrepancy is recorded explicitly (`activeRowCount` vs `scoreboardImpliedCount`, host turn, optional report refs) and surfaced in UI chrome. Row-level status may use **fleet possibly lost** and **fleet alibi** without changing disposition until resolved.
_Avoid_: silent FIFO demotion, forced `unknown` disposition, treating collapse residual as automatic `lost`

**Fleet possibly lost**:
Row-level qualifier (not a **fleet ship disposition** change) when a ship-count decrease or report makes this row a candidate for destruction or trade but selection is not strongly evidenced. Displayed as a warning icon or badge; row stays **`active`** in the ledger until disposition changes with strong evidence. Distinct from **`lost`** disposition and from **fleet count discrepancy** (player-level).
_Avoid_: `unknown` disposition (too strong for v1 guess), lost badge (implies confirmed)

**Fleet alibi**:
Row-level qualifier: evidence proves this **fleet ship record** still existed after a given host turn -- e.g. direct sighting on turn *T+k* after a scoreboard `-1 warship` on turn *T*. Excludes this row from **fleet possibly lost** candidacy for that event. Recorded as **fleet evidence event** with turn and source.
_Avoid_: confirmed active (use disposition `active` only), safe ship (informal)

**Fleet ship disposition**:
Whether a **fleet ship record** still counts toward a **Player**'s active fleet as of the shell turn. Values include **`active`** (still in fleet accounting), **`lost`** (destroyed or otherwise removed with evidence), **`traded`** (transferred to another **Player** when trade evidence exists), **`unknown`** (reserved: no writer today, and no **fleet retirement**), and **`merged`** (identity absorbed into another **fleet ship record** by **fleet count collapse** -- not a loss or trade). Rows leave the active fleet as **`lost`** or **`traded`** only through a **fleet retirement**, never by scoreboard reconciliation alone. An exact-set **departure pin** (the named remainder rows) is strong evidence those records left: fleet@T retires them to **`lost`** or **`traded`** from scores persist, not guesswork FIFO: **`traded`** when a **trade** matched or that turn's ships show the known ship id under another **Player**, who is then the counterparty, and **`lost`** otherwise. The **donor trim** is strong evidence of a trade: a row whose known ship id this turn's ships show under another **Player** retires **`traded`**. **Placeholder departure**s are not ingested as new fleet rows. Distinct from **fleet field constraint** -- disposition is record lifecycle, not attribute uncertainty. Default analytic table/map consumers and belief-set exports count only **`active`** rows, so **`merged`** (like other non-active values) does not render in the user-facing fleet view.
_Avoid_: status (generic), deleted flag (implies hard purge), collapsed (prefer **`merged`** for the disposition value), exploding placeholder departures into inferred acquisitions

**Fleet retirement**:
The typed record of why and when a **fleet ship record** stopped being **active**: an outcome (**`lost`**, or **`traded`** with a counterparty **Player**), the shell turn, the retiring source (exact-set **departure pin**s: `scores.inference`; the **donor trim**: `fleet.donor_trim`), the **ship class** the row leaves, and the **fleet scoreboard departure** turn the retirement is charged to (or none: unbacked). Present exactly when the **fleet ship disposition** is **`lost`** or **`traded`**. Written only by one setter, which sets the disposition, the retirement and one `disposition_change` **fleet evidence event** together; the charge is chosen once, by the source's charge mode, and never re-derived. A pin's event also records the scores row's **departure receiver**s of the pin's class, a hint rather than the outcome, and the sighting when one named the new owner. Only an active row whose known class matches the retiring class can retire; a pin naming any other row is stale and skipped. Persisting a ledger that breaks the retirement or charge invariants is refused.
_Avoid_: retirement qualifier (qualifiers never change disposition), departure (that is the scoreboard entry)

**Donor trim**:
The per-ledger pass that retires a **Player**'s **fleet ship record** as **`traded`** when that turn's ships show its known ship id under another **Player**. It runs on every turn's materialization of the ledger, terminal and **approximate fleet**, after own-owner sighting match and before **fleet count collapse**. The sighting must be the same ship: the row's known hull admits the observed hull, and the observed built turn, when shown, neither disagrees with the row's nor falls after the turn the row was last seen; otherwise the id was recycled and the row stays. The **fleet retirement** is charged to the earliest **fleet scoreboard departure** with room in the row's class after the row was last seen as the player's, or unbacked, so the collapse cap returns to implied even when the gift was many turns earlier. When a **departure pin** names the row on the same turn, the pin retires it and is charged to that turn, and the sighting names the new owner by the same rule. A later own-owner sighting of a traded ship is a re-acquisition (a new active row), not a reactivation. See [design-fleet-analytic.md](docs/design-fleet-analytic.md) §4.8 ([#389](https://github.com/SteveDraper/Planets-Console/issues/389)).
_Avoid_: donor cull (use trim), fleet alibi on retired rows, reactivating a traded row, pairing gift and receipt (that is [#822](https://github.com/SteveDraper/Planets-Console/issues/822))

**Fleet count collapse**:
Reconciliation that restores the per-**ship class** active-row ≤ cap invariant (warship and freighter separately; the cap is the scoreboard-implied count plus that class's unretired **fleet scoreboard departure**s, so a departed but unretired row is not merged away) by absorbing surplus **fleet inferred acquisition** rows (id-unknown or only loosely id-bound, still unobserved) into already id-known **fleet ship record**s of the same class when observation↔ledger match (#120) left duplicates. Direction is always unknown→known within class; survivors are any **active** same-class row with known `shipId` (today that only arises via observation ingest / `#120` match, so this matches observation-backed). Survivor class comes from the observed hull via the freighter hull catalog rule; absorbable class comes from placeholder evidence (`shipClass`). A legal pair requires the absorbable row's `shipId` **fleet field constraint** to admit the survivor's known id. When assignment is non-unique, collapse **most-constrained** absorbable ids first (narrower admissible id set: singleton/`eq` before tighter numeric bounds before looser bounds before fully unknown), leaving residual ambiguity on the loosest ids; ties use earlier `builtTurn` upper bound (known turn, or latest `options` turn), then ledger order. Each absorbable claims the free compatible survivor with the **lowest known `shipId`**. Each absorption sets the absorbed row's `shipId` to **known**(survivor id), sets **fleet ship disposition** to **`merged`**, and appends a dedicated **`count_collapse`** **fleet evidence event** on both the absorbed row and the survivor (peer record ids, known `shipId`, constraint-tightness / tie-break used, candidate-set size, remaining surplus) -- an identity merge, not a loss demotion. Soft inheritance may copy only `builtTurn` (any non-unknown value, `known` or `options`) and **fleet build option set**s (plus display-default index) from the absorbed row onto the survivor when those are empty/unknown on the survivor; it does not copy other field axes, does not duplicate prior evidence events onto the survivor, and never overwrites observation-known fields or locks. Hook: closing step of `apply_id_bounds_then_observations` (after id bounds, per-sighting match and the **donor trim**) so orchestrator finalization and chain/gap-fill share one path; no-op when per-class active count is already within the cap, or when that player's scoreboard class count is unavailable. Does not write or clear **fleet count discrepancy** -- residual over-count after collapse remains for #122. Absorbables are chosen by the rules above, not by which row departed, so collapse may absorb a departed placeholder instead of the duplicate one (count right, identity possibly wrong). See [design-fleet-analytic.md](docs/design-fleet-analytic.md) ([#259](https://github.com/SteveDraper/Planets-Console/issues/259)).
_Avoid_: FIFO demotion, force-merge onto empty option sets (#120 eligibility), deleting prior events, full constraint union that weakens observation locks, cross-class identity merge (freighter↔warship), overloading `disposition_change` or `reconciliation_correction` for collapse audit, inventing a cap when scoreboard counts are missing

**Fleet acquisition ledger**:
The full set of **fleet ship record**s for one **Player**, including non-**active** dispositions and the evidence timeline (built turn, sightings, inference source). Core and **analytic export** materializers own the ledger; the SPA tabular v1 defaults to **`active`** rows only. Map v1 shows **active** records with known or region-constrained position; lost, unknown, or **merged** rows stay off the map unless a follow-on layer requests them.
_Avoid_: current fleet table (when meaning the filtered view only), ship history log (generic)

**Fleet scoreboard departure**:
One entry on a **fleet acquisition ledger** per scoreboard turn on which that **Player**'s own scoreboard row dropped ships: the warships and freighters it lost that turn (loss, gift or capture), each `max(0, -delta)` of the row's reported change for that class, with no build filter. A same-class build nets against losses on one turn, so a turn whose net change is zero or positive in both classes has no entry. Recorded once, keyed by the shell turn, as the first step of both the **approximate fleet** write and the terminal replacement (recording a turn already present is an invariant violation); carried forward with the rest of the ledger and never edited or pruned. Not recorded on turn 1, on unreliable accelerated rows, or on rows whose change columns are not known (`UNKNOWN`, `JOINED`); on the first reliable accelerated row only the reported host turn is read, so losses inside the accelerated window are not recorded. A retired **fleet ship record** may be charged to one entry, chosen once at retirement; an entry's room in a class is its drop count minus the retirements charged to it, and a class's unretired drops are that room summed over every entry.
_Avoid_: a cumulative per-class loss counter, re-deriving charges on read, recording departures only on the terminal path

**Analytic export ensure provenance**:
Metadata on persisted analytic output that records which upstream ensure legs were closed when materialization ran, distinct from mere file existence. **Fleet materialization provenance** (ADR 0004) is the first production instance: per `player_id` at `fleet@N`, a pair `(turnEvidenceAtN, priorLedgerAtNMinus1)`; both `true` means ensure may short-circuit that scope. Partial provenance keeps the scope on probe missing-step lists and queues ensure work. Enables deduped outstanding-work sets for background ensure ([#109](https://github.com/SteveDraper/Planets-Console/issues/109)) and truncated pseudo-baseline unwind (future).
_Avoid_: persisted equals final, snapshot file as ensure gate

**Fleet ledger persistence**:
Per-**Player** persisted **fleet acquisition ledger** at one `(game_id, perspective, turn)` scope. One file per player at `games/{gameId}/{perspective}/turns/{turn}/analytics/fleet/{playerId}`. Carries **fleet materialization provenance**, `materializationVersion`, and the **fleet evidence generation** it was written under. See [ADR 0004](docs/adr/0004-fleet-per-player-persistence-and-ensure-provenance.md).
_Avoid_: monolithic all-players fleet blob as ensure-final, perspective-wide invalidation for one player's scores update

**Fleet evidence generation**:
Monotonic integer on one mark document per `(game, perspective, player)`. Fleet at a turn is on the mark when that turn is before the mark's `appliesFromTurn` or its stored generation equals the mark (`FleetEvidenceMark.is_on_mark`), the one comparison for fleet ledgers and scoreboard rows; a scoreboard row is compared at its prior chain turn. A ledger or row off the mark has the `fleet_history_behind_mark` **evidence gap**. A scoreboard persist that carries new information for a later turn bumps the mark and leaves ledger files in place. That player's live fleet and scoreboard rows at that turn and later recompute, as does any live row whose own in-flight work the bump stopped; a turn no live row shows does not, under either setting. In-flight work built from the previous prior is stopped. A catch-up persist of the turn already being refreshed writes the current mark and does not increment it. An absent mark is generation 0 with `appliesFromTurn` unset. While **Backfill earlier turns** is off, no durable bump has narrowed the range, and a missing prior ledger is not a chain to invent; the first originating scoreboard persist sets generation 1 and `appliesFromTurn` to that host turn. While it is on, a missing prior is work for the chain back to the **analytic export ensure baseline**. Turning the setting on does not bump the mark: a row a fresh connect would not schedule keeps its generation, including a generation-0 chain under an absent mark. A walk is one refresh: an absent mark becomes generation 1 with `appliesFromTurn` at the **analytic export ensure baseline** before the first persist; an existing mark keeps its generation, and `appliesFromTurn` moves backward only to the earliest turn the walk refreshes. Persists produced by an on-walk execution stamp that generation and do not bump. A scoreboard persist that stamps re-admits that player's live fleet rows at its host turn and later whose own node has failed, read when it stamps; a row that fails after that waits for the next persist. A scoreboard persist that no on-walk execution for that player produced still bumps and discards in-flight work built from the previous prior. That player's hops not yet inside expensive execution are dropped, and a fleet or scoreboard step already inside expensive execution does not persist and does not stamp the new generation, except, with **Backfill earlier turns** off, a step already executing off the walk on a turn a live row shows. With **Backfill earlier turns** on, each live shell and each live table stream discards that player's walk and submits a new one from that turn back to the **analytic export ensure baseline**, scheduling scopes that are not ensure-final under the new mark. That new walk is the submitter for earlier turns. With the setting off, each recomputed row uses the stale-open rule and earlier turns stay on disk until opened. A turn no live row shows stays at the old generation until it is shown. The off-screen walk that was already accepted stops and submits no further hop. Coming back does not adopt it. Another player's walk is unchanged. Held solutions bump only the in-memory invalidation epoch.
_Avoid_: a stale-from-turn watermark alone, deleting a ledger to force recalc, treating a generation mismatch as absence for display

**Fleet materialization provenance**:
Per-player pair at `fleet@N`: `turnEvidenceAtN` (turn-*N* RST ingest + `scores@N` ensure-satisfied for that player) and `priorLedgerAtNMinus1` (`fleet@(N-1)` for that player is ensure-final, or turn-1 baseline). Each false flag is an **evidence gap**: `turnEvidenceAtN` false is `this_turn_scoreboard`, `priorLedgerAtNMinus1` false is `prior_fleet_incomplete`. A ledger off the **fleet evidence generation** mark has `fleet_history_behind_mark`, except while `this_turn_scoreboard` holds, since an **approximate fleet** carries a placeholder generation. A ledger for a player eliminated on its turn claims neither flag, and only the mark check applies to it. A persisted ledger is ensure-final when its materialization version is current and it has no evidence gap (`fleet_ledger_is_ensure_final`). Otherwise probe/ensure continues the dependency walk for that `player_id`. Set honestly at write time. See [ADR 0004](docs/adr/0004-fleet-per-player-persistence-and-ensure-provenance.md).
_Avoid_: inferring finality from cache hit, global provenance for all players

**Fleet turn snapshot**:
Legacy name for the turn-scoped fleet persistence document at `games/{gameId}/{perspective}/turns/{turn}/analytics/fleet`. **Current model (ADR 0004):** one **fleet ledger persistence** document per player at `.../analytics/fleet/{playerId}`, not one undifferentiated all-players snapshot. Materialize each player by chaining from that player's prior ledger plus turn-*T* evidence. Shared global id-bound inputs are read from RST per turn, not stored as a cross-player ledger. Turn document replace at *T*, or a **scores inference recompute** of *T*, deletes ledger files at turns `>= T` and re-admits the open fleet rows whose ledger went. A scoreboard persist leaves the files in place, except a re-run at a higher **search effort level** whose answer changed, which deletes that player's ledgers from its turn on. One that carries new information for a later turn bumps that player's **fleet evidence generation**; a catch-up persist of the turn already being refreshed does not.
_Avoid_: perspective-wide single ledger file as ensure-final, recompute 1..T on every GET

**Fleet ensure baseline**:
**Analytic export ensure baseline** for **fleet**: turn 1 has implicit empty fleet per **Player** (no prior snapshot). Unwind stops at turn 1; no fleet@turn 0.
_Avoid_: neutral fleet priors (scores vocabulary)

**Fleet map layer**:
The **map layer** contribution of the **fleet analytic** for one shell turn. Per player, a stored fleet ledger for that turn is the paint, including an **approximate fleet** and a ledger whose **analytic freshness** is Provisional or Partial. **Turn-load only** is that player's paint while no ledger for this turn is stored: rings, **fleet heading trail**s, and a sighting-only **fleet ship military estimate** from this turn's ships. A new save replaces that player's paint in place: the **approximate fleet** where none existed, the later ledger that replaces that approximate fleet, and any newer ledger saved after that. Ships that share a coordinate share one ring, recomputed from the players painted at that save, with one **fleet location ring strength**. Projects **fleet player visibility**-enabled **`active`** **fleet ship record**s whose **`lastSeen.turn` equals the shell turn** (and that have a known last-seen point) into **fleet location ring**s (not one marker per ship). Optional **fleet heading trail**s paint from the same records when wire `motion` is present. A **fleet inferred acquisition** not sighted this turn stays off the map. The turn-load paint does not read a previous turn's ledger. Region-only geometry (**fleet field constraint** **region** / starbase overlays) remains deferred. Rows with no known `x/y`, or with a stale `lastSeen` from an earlier turn, are excluded.
_Avoid_: per-ship **fleet map node** markers as the primary v1 paint, duplicate ship graph separate from base-map planets, blocking map GET as the live data path, per-arc strength, moving the map before a ledger save, painting a previous turn's ledger as this turn's map

**Fleet location ring**:
Map overlay at an exact last-seen `(x, y)` stacking all visible players' **active** ships last seen on the shell turn that share that coordinate. Screen-fixed outer diameter `min(20, 14 + 2 * floor(log2(max(1, shipCount))))` px (1 ship → 14px; 8+ → 20px). Arc length ∝ that player's ship-count share. Absolute strength `t = clamp(E / scale, 0, 1)` where `E` is that ring's **fleet location ring strength** and `scale` is the frontend AFK constant `FLEET_LOCATION_RING_DEFAULT_STRENGTH_SCALE` (`10000`). Stroke opacity `clamp(0.50 + 0.55 * t, 0.50, 0.95)`; annulus stroke width grows inward with `t` from a 2.5px floor toward `max(0, R - 3)` so a ≥3px clear hole remains (hole floor wins when the ring is too small for both). Multi-player stacks are arc-segmented by player; colors come from the shared **player color** palette.
_Avoid_: diameter-as-primary strength encoding, frame-relative `Emax` normalization, merge-by-planet-id instead of exact `(x, y)`, map-LY-scaled ring radii, painting stale last-seen positions from earlier turns, filling the annulus to a solid disk

**Fleet location ring strength**:
The sum of **fleet ship military estimate** values for the ships stacked on one **fleet location ring**. It sets that ring's opacity, annulus thickness, and tooltip military points.
_Avoid_: stack strength, per-arc opacity, scoreboard military

**Fleet location ring emphasis**:
Ephemeral map callout for the **fleet location ring** arcs of one or more **Player**s. Hovering a ring emphasises every player with an arc on that ring; hovering a **fleet player visibility** row emphasises that one player, including when the toggle is off. Emphasised arcs paint at full opacity with a thin contrasting outline. Other arcs stay at rest paint; nothing is dimmed, persisted, or pulsed. A visibility-off player's rings exist only during that row hover, use that player's ships alone, and do not change a co-located rest ring. Their **fleet table tile** and **fleet heading trail**s stay hidden. Absent in tabular **view mode** and while the **fleet analytic** is off.
_Avoid_: click-to-pin, saved highlight, table-row hover, map hover of a visibility-off player, emphasising heading trails, pulse

**Fleet heading trail**:
Optional map rays for one **fleet ship record** with known motion: player-colored segments from the ship's **fleet location ring** origin along heading, length one-turn travel in ly per segment (`travelLyPerTurn` = warp², ×2 for gravitonic hulls; or HYP jump length when `hyperjump`). Wire-only `motion` on table/stream records (`heading`, `warp`, `travelLyPerTurn`, `trailStop`, optional `hyperjump`); omitted when not underway or heading/speed unknown (parked target==position, inferred / never-sighted). `trailStop` is always present when `motion` is, and clamps forward multi-turn extension at the waypoint, or at the planet when warp ≥ 2 and the waypoint is on/in a normal warp well (W1 is not pulled into wells, so trailStop stays at the waypoint); for performing hyperjumps it is the HYP landing (waypoint when range 340–360 ly, else ~350 ly along course). Map paint also clamps ordinary (non-HYP, **warp ≥ 2**) forward and backward segments using base-map planet centers plus shipped **`normalWellCells`** (no SPA continuous well radius): stop on exact planet coordinates along the segment, or when a one-turn endpoint lands in the planet cell / well cells (endpoint snaps to that planet); back-trails are omitted when the origin is already on a planet or in a well. **W1** skips those SPA planet/well path clamps (host well-pull exemption) but still honors wire `trailStop`. Sidebar **Trail** extend `N` ∈ 0..5 (localStorage): `0` = current-turn only; `N > 0` adds forward and backward segments with opacity by `|turnOffset|` -- except HYP, which is always a dotted current-turn segment only. Trails are not painted (and the Trail control is disabled) when the shell selected turn is **future** (`selectedTurn` > hosted `shellTurnMax`) -- data-turn motion is not movement simulation for predicted turns. [#290](https://github.com/SteveDraper/Planets-Console/issues/290).
_Avoid_: durable ledger motion fields, guessing heading for inferred-only ships, full movement simulation (fuel / intercept / tow cancel) beyond HYP detection in v1, painting heading trails on future shell turns

**Fleet ship military estimate**:
Approximate construction military contribution for one **fleet ship record**, computed by calling the same Core ship-build military helper used by **military score build inference** (hull + engine + beams + tubes; loaded ammo excluded). Known components from the display-default **fleet build option set** (or locked fields); unknown beam/tube slots treated as **full** at minimal-tech parts (cheapest tech-1 beam/tube in catalog); unknown engine filled the same way for API uniformity with that helper. Whether engines affect the numeric result is owned entirely by the shared military-score calculation -- fleet map must not special-case engine contribution. Feeds **fleet location ring strength** -- not a durable ledger field and not scoreboard truth.
_Avoid_: treating estimate as exact scoreboard military, including loaded fighters/torps in the ring weight, forking a second military formula in the SPA or fleet map code

**Fleet player visibility**:
Single per-**Player** enablement preference (localStorage, global) controlling whether that **Player**'s fleet appears in both **view mode**s -- one **fleet table tile** and the same player's **fleet map layer** rings. Default **on for every Player** until the user toggles an override in the **fleet analytic** sidebar (same rule for viewpoint and others). Same **client preference** pattern as **Cartography layer** toggles. Hovering that sidebar row (checkbox, color swatch, or name) in map **view mode** while the **fleet analytic** is on paints **fleet location ring emphasis** for that player even when the toggle is off, without showing the **fleet table tile** or **fleet heading trail**s.
_Avoid_: separate map-only and table-only player toggles (v1), per-player analytic id, viewpoint-only default, treating sidebar hover as a visibility toggle

**Fleet table tile**:
One tabular sub-tile per **fleet player visibility**-enabled **Player** in **view mode** tabular -- TanStack Table of **`active`** **fleet ship record** rows with columns for id, hull, engine, beams, launchers, built turn, last seen, and status icons (**fleet alibi**, **fleet possibly lost**). Ambiguous fit shows default **fleet build option set** in row cells; row expander lists alternates. Tile header carries **fleet count discrepancy** banner when set. Viewpoint **Player** tile first, then **GameInfo** player order.
_Avoid_: master fleet table (all players one grid), scores table reuse

**Fleet stream** (aka **fleet table stream**; HTTP path may still say `table-stream`):
Single NDJSON connection for all **fleet player visibility**-enabled players on one game / turn / **perspective** scope. Owns progressive ledger materialization **behind** tabular vs map **view mode**s -- both **fleet table tile**s and the **fleet map layer** are projections of the same demuxed per-player state. Connect admits every requested player (cached final ledgers may replay immediately), then multiplexes per-player scheduler queues onto one wire; the frontend demuxes on `playerId`. Progress (`ledger_updated`, `record_refined`, `provenance`) from any admitted player reaches the SPA as gap-fill legs complete -- not serialized behind the prior player's host-turn `complete`. Fairness "one submission per player" is orchestrator submit grain only. Shares the [table-stream session framework](docs/adr/0004-addendum-table-stream-session-framework.md) with **inference table stream**.
_Avoid_: per-player HTTP connections, admission-order wire drain, separate map NDJSON protocol, map-mode `GET …/fleet/map` as the live SPA path, treating the stream as table-only

**Player color**:
Shared SPA identity color for a **Player**. Mode-aware consumers (**fleet location ring**s and similar chrome) resolve it under the active **player color mode** via `usePlayerColor(playerId)` / `colorForPlayerId(playerId)`; shell + Settings install the resolution inputs. **Minefields analytic** owner paint always uses per-player overrides + `PLAYER_COLOR_PRESET` via `colorFromOverrideOrDefault`, ignoring global **player color mode**. Stance fill is a separate **minefield paint policy** (Safe Passage buckets), not **player color**. Default palette when not overridden: `playerId % 16` into `#38bdf8 #f472b6 #a78bfa #34d399 #fbbf24 #fb7185 #22d3ee #a3e635 #f97316 #818cf8 #2dd4bf #e879f9 #60a5fa #f43f5e #c084fc #84cc16`. Policy knobs and per-player overrides are global localStorage ([#289](https://github.com/SteveDraper/Planets-Console/issues/289)), not per-analytic sidebar state.
_Avoid_: fleet-only color store, relying on often-empty host `Relation.color` as the sole source, baking Settings UI into every consumer, changing every paint call site when mode inputs change, treating Crystal **raceid** 7 as a purple preset (colors are `playerId % 16`, not race), routing **Minefields analytic** owner paint through `usePlayerColor` / `colorForPlayerId` or global **player color mode**

**Player color mode**:
Mutually exclusive paint policy for **player color**: **per-player** (independent override or default per **Player**) or **diplomacy-family** (two families -- **diplomacy color family** and **non-diplomacy color family** -- each with its own base color and tonal variants). Switching modes changes which policy paints; both modes' settings are preserved.
_Avoid_: hybrid overlay of overrides on top of diplomacy families, Nu multi-bucket Allied/Enemy/You palettes as the Console policy, mixing default preset hues into diplomacy-family paint

**Diplomacy color family**:
The current shell **viewpoint** (always -- implicit self-ally) plus other **Player**s whose inbound grant to that viewpoint meets the **diplomacy color threshold** -- on that viewpoint's turn `Relation` rows, `relationfrom >= threshold`. Missing relation row counts as inbound None (not in this family). Members share the **family base color** with tonal variants; the viewpoint always receives the brightest tone. Membership recomputes when viewpoint, turn relations, or threshold change.
_Avoid_: using what you grant them (`relationto`), OR-ing both directions (Visibility Share-Intel partners), host `Relation.color`, excluding self from the family

**Non-diplomacy color family**:
In **diplomacy-family** **player color mode**, every roster **Player** not in the **diplomacy color family**. Members share the **out-of-circle base color** with deterministic tonal variants (no special brightest member). Guarantees contrast with the diplomacy circle instead of falling back to the per-player preset palette.
_Avoid_: default preset for out-of-circle players, treating out-of-circle as ungrouped individuals

**Diplomacy color threshold**:
Minimum diplomacy tier for **diplomacy color family** membership (other players). User-selectable among Ambassador, Safe Passage, Share Intel, and Full Alliance; default **Safe Passage**. Blocked and None are not offered as thresholds. Does not gate the viewpoint's own membership.
_Avoid_: ally threshold, conflict level

**Family base color**:
User-chosen base hue for the **diplomacy color family**. Family members receive deterministic tonal variants derived from this base (stable for a given base, member id, family size, and brightest/viewpoint id); the viewpoint is always the brightest tone. The exact tone recipe is not a user setting.
_Avoid_: per-member color pickers in diplomacy-family mode, Relation.color

**Out-of-circle base color**:
User-chosen base hue for the **non-diplomacy color family**. Chosen independently of the **family base color** so the two circles stay visually distinct.
_Avoid_: reusing the per-player preset for out-of-circle paint

**Military score build inference**:
Core **turn analytic** behavior (optional on the **Scores** analytic) that explains one player's scoreboard deltas on a turn as a ranked set of feasible build and load actions, not a single proved history. Requests run **per scoreboard row** with top-K **20**. No fixed row time budget once **#71** ships -- SPA runs continue until the ladder finishes, **inference global pause** freezes them, or the stream is **cancelled** (disable build inference, explicit cancel/recompute -- **not** disconnect, and **not** a turn or perspective change). Disconnect and a turn or perspective change are detach-only; see **Inference stream cancellation**. See [design-military-score-build-inference.md](docs/design-military-score-build-inference.md).
_Avoid_: build solver, score guesser, treating disconnect or a turn or perspective change as cancel, scoreboard inference (use this term)

**Score-decreasing effect**:
A host-turn event that reduces military score or warship/freighter counts. A sibling workstream of hopeless search and high-slack padding, not a name for either. Exact-modeled families in the current quality bar are **ship departure** and **trade**; mine decay/sweep/mutual elimination are **mine-score residual**, not catalog families. Telling them apart, and naming who may have received a departure, uses **public scoreboard pairing**; departing ships are **prior-fleet decrease candidate**s; the CP-SAT stays per scoreboard row.
_Avoid_: noise (unqualified), negative slack (solver mechanism)

**Public scoreboard pairing**:
Matching another player's public `shipchange` / `freighterchange` / `militarychange` as an observation on this row's still-per-row solve, so a count drop is a **ship departure**, a compatible counter-delta on another row makes that player a possible receiver of it (**gift** or capture; scoreboard-indistinguishable from each other and from a loss), and a count-flat military swap (or warship↔freighter column flip) is trade. Net columns are not sufficient when idle-dock PP implies a hidden departure or arrival: pair one row's `excess_out` with another's **forced arrivals**, both from scores + settings (`k = starbases − PP/2` on lattice, else at most one build per starbase). Several donors with a matching budget are alternatives for the same arrivals: a solution takes at most the row's forced arrivals from all donors together, so it can combine donors when more than one ship arrived, but it need not use every donor's `excess_out`. Several receivers are alternatives on the row's **departure receiver** list. A gift or acquired match takes only the classes that can have left the donor and arrived at the receiver by both rows' **row lattice**s, so a row whose own builds explain its rise is not a receiver, and a pair with no class in common is no match. Trades are matched first, on every row. The build reserve and the acquired caps are always the row's forced arrivals: the fewest of each class are reserved, and the most of each class and the total are the caps. Raw-drop pairing names counterparties; it does not size the reserve. The receiver of a matched incoming hull is not explained as a **ship build combo**. Not a joint multi-player CP-SAT, not RST ship-id identity, and not a **fleet analytic** feature.
_Avoid_: cross-player solve, coupled CP-SAT, RST pairing, trade_or_capture_hint (corpus RST inventory), opponent-row join (implementation)

**Row lattice**:
The count facts of one scoreboard row on the minimal lattice, read from its warship and freighter columns, the **trade**s **public scoreboard pairing** matched, and its **idle-dock PP equality** / dock-cap budget: visible departures, **hidden departure**s, and its arrivals. **Forced arrivals** are the ships that must have arrived: the rise of the rising columns beyond the most builds (the build count when known, else one per starbase). They set the build reserve, the acquired caps and the refusal. **Possible arrivals** are the rise beyond the fewest builds (none when the build count is unknown) and only limit which donors pairing names. The class split of the forced arrivals is known when one column rises or every rise is an arrival. A departure or an arrival of unknown class refuses military SAT. Not derived from **prior-fleet decrease candidate**s; a unique-filled persist on a quiet class-count turn changes none of these facts.
_Avoid_: count-lattice signal, leave-signal, treating a decrease candidate or unique-fill as a count fact

**Hidden departure**:
A ship that must have left the row this host turn although neither class column shows it, because a build of its own class covered it. Counted as the idle-dock `excess_out` beyond the row's visible class drops (all of it under a **trade**, whose raw columns hide an arrival). Its class is never known from the row, so a row with any hidden departure is an **uncharacterized roster** and shows both classes as **lattice signature**s.
_Avoid_: pinning its class from the row's other column, counting a visible drop as hidden, putting it on a class-tagged **placeholder departure**

**Departure receiver**:
A player that **public scoreboard pairing** says may have received some of a row's departures of one class, with the most ships of that class it can have received and, when its two classes compete for the same arrivals, the most across both. Being lost is always the other explanation. Listed once per row, beside `solutions[]`, not per solution or per ship. An empty list means pairing found none; an absent list means the row did not record them. Not exhaustive: a peer whose build count is unknown, or whose military change has the wrong sign, may be missing.
_Avoid_: reading a receiver as proof of a **gift**, adding the per-class counts when a shared total is given, treating an absent list as empty

**Prior-fleet decrease candidate**:
An **active** **fleet ship record** on this player's prior-turn **fleet acquisition ledger** that may leave the roster this host turn (a **ship departure**, or one side of a **trade**). A record whose known ship id this turn's ships show still owned by the player is not one: the same cull serves the **departure pin**. Each group of one class and one departure military value can depart up to its full size. Hull-known or option-set-bounded records contribute that military; unknown-hull inferred records contribute only that record's envelope. Option-set-bounded includes unique-fill from a single option hull that completes engine/slots; a multi-hull fan with no envelopes is not a candidate. Replacement **ship build combo** slots open only from **known spec** when the class did not grow (loss+replace). Unique-fill is not a **departure pin** and does not open that catalog. Count of departing warships or freighters cannot exceed the rows of that class left after the cull. A same-class swap (see **trade**) needs only such a warship row, not a candidate, because it does not use the ship's value. The race build catalog is not a source of departing hulls. Missing or non-final prior ledger uses the same wait / **scores inference row invalidation** path as today's prior-turn fleet overlay.
_Avoid_: fleet manifest, RST-only ships, any legal race hull, inverted ship-build combo, unique-fill as a pin

**Known spec**:
A **fleet ship record** whose hull and required mounts are already **known** from evidence outside this **military score build inference** loop (RST, or a later collapse already on the ledger). Last-turn inference option-set unique-fill is not a known spec.
_Avoid_: unique-fill, point military from envelopes only, fully pinned characteristics (informal)

**Departure pin**:
Determination that every unit of a class's scoreboard drop is identified well enough to price that class, after **fleet alibi** cull of this-turn still-owned known `shipId`s (viewpoint `TurnInfo.ships`, not fleet@T). Every remaining same-class prior row has **known spec**; either remainder count equals the class drop (that set left, mixed hulls allowed) or remainders share one spec so the drop's military is determined without naming ids. Any same-class remainder that lacks known spec fails the pin. Before that, a class with fewer remaining rows than ships that must have departed is **count-short**, whatever their specs: the class drop, or one warship for a same-class swap (a **trade** with both class columns flat). The swap counts only when a prior fleet was loaded; with none loaded the row solves with no swap action, while a class drop is still count-short. A pin is emitted only when class drop `D > 0`, apart from a count-short swap. Military SAT is refused when either class is count-short, when a departure pin is `fail` on a military-moving class (warship), or when the **row lattice** has a departure or arrival of unknown class. Every **hidden departure** is one; a visible freighter drop that covers the idle-dock build is not. Pin absence on a class that did not drop is not a fail. A **true-freighter** drop with enough remaining rows but a failed pin does not refuse SAT. Pairing arrivals, inbound class-flip warships, and same-class swaps with a remaining warship are not this refuse. An exact-set pin names the records that fleet@T retires; a spec-only pin names none. The stored scores pin says `traded` only when a **trade** matched and `lost` otherwise. Fleet retires a record `traded` to the sighted owner instead when that turn's ships show its known ship id under another **Player**. Combat and explosion reports are extras, not this gate ([#485](https://github.com/SteveDraper/Planets-Console/issues/485)).
_Avoid_: unique-fill, `len(decrease_candidates)==1`, last-turn inference singleton, hull-only alibi, waiting on current-turn fleet persist, refusing SAT for a 0-military freighter-only failed pin that is not count-short, an unnamed departure to cover a count-short class, FIFO-retiring identical remainders, pinning a **hidden departure**

**Uncharacterized roster**:
Product `status` (`uncharacterized_roster`) when the row's departures or arrivals are not characterized -- a count-short class (freighters included, see **departure pin**), a failed warship **departure pin**, any **hidden departure**, or an arrival of unknown class: no military SAT, `solutions[]` empty, leftover is **unknown-loss leftover** (not a mine classification). May carry **lattice signature**s. Does not start **mine-residual sticky prior**. Not `exact`, not `no_exact_solution`, not **inference moderate residual**. SPA chrome: distinct cell marker (not green exact N), bound leftover as a lower bound (not a point number), lattice signatures in the **inference solution detail modal** without plausibility. See [ADR 0031](docs/adr/0031-uncharacterized-roster-and-unknown-loss-leftover.md).
_Avoid_: exact with a fake hull, red-X no_exact_solution, moderate_residual for a refused search, leave-signal status, latching mine sticky from this status, stuffing lattice pairs into `solutions[]`

**Idle-dock PP equality**:
Pre-limit PQ/PPQ hard constraint `prioritypointchange == 2 × (starbases − ships built)` when planet and starbase counts did not drop and the observed delta lies on that even lattice. Each starbase either builds (forgoes +2 PP) or idles (+2 PP). A **ship departure** (including a **gift** or capture) and a **trade** contribute 0 PP. Off-lattice deltas (recycle, combat, `pbN`) and planet/SB count drops skip enforcement. Not Classic PBP, not PLS, not after ship-limit. Post-limit spend is [Post-limit PP accounting for military score build inference](https://github.com/SteveDraper/Planets-Console/issues/364).
_Avoid_: production-wide `enforce_priority_point_constraint`, inverting post-limit PP spend into a ship count, starbase-loot PP as this bar

**Ship departure**:
In **military score build inference**, **prior-fleet decrease candidate**s with a **departure pin** that left this roster outside a **trade**, whether lost or gone to another player. The scoreboard cannot tell the two apart, so one action covers both, and the row's **departure receiver**s name who may have the ship. Combat, recycle, glory, mines, and black hole are not split this bar. Zero PP. Exact on counts; military from the pinned **known spec**. Ranked `solutions[]` action. An unpinned drop is a **placeholder departure**, not a negative **unknown military ship**.
_Avoid_: ship loss (one of its explanations, not the family), naming a counterparty on the action, inverted ship-build catalog as departure actions, recycle-only, treating a warship-count drop as **mine-score residual**

**Gift**:
In **military score build inference**, the explanation of a **ship departure** in which another player received the ship: an outgoing **public scoreboard pairing** found a compatible public counter-delta on that player's row. It is shown as a **departure receiver**, not as an action of its own. A transfer keeps its class, so the class is one this row can have lost and the other row can have received. Includes capture (tow, combat prize, Force Surrender). Zero PP.
_Avoid_: gift action, treating a gift as more likely than a loss, treating gift as GSx-only, excluding capture, labeling the receiver's +ship as a **ship build combo**

**Trade**:
In **military score build inference**, a count-flat **public scoreboard pairing** (military swap and/or warship↔freighter column flip). Host is two gifts; this is the fingerprint, not a separate host mechanic. With both class columns flat it is a same-class swap of warships, inferred from matching military changes alone, so it is shown as "Possible warship swap with <player name>"; a class flip is shown as "Trade <class> with <player name>".
_Avoid_: host trade action, presenting a same-class swap as certain, requiring a joint multi-player CP-SAT

**Acquired ship**:
Incoming **public scoreboard pairing** on this scoreboard row: a matched hull that is not a **ship build combo**. Score-increasing counterpart of **gift** / **trade**. An arriving warship is worth one of the military values of the donor's priced records at the end of the prior turn. A donor whose ledger is not usable or has no priced candidate offers a military envelope instead, and so does every donor of a row that cannot afford the recorded ships or that takes three or more warships. An envelope may be wide (PP-gap uses this row's full military rise); each emitted solution's `militaryScoreArithmetic` tightens it to leftover after the other elements of that solution. A ship given with a `gsX` friendly code changes owner before ships are built, and a Force Surrender ship after Super Refit, so both are on the donor's prior-turn ledger. A captured ship almost always is too; the exceptions are a ship built and captured in combat in the same host run, one passed on twice in one run, and one the Federation refitted before it was captured, whose recorded value is out of date.
_Avoid_: stuffing incoming hulls into `shipBuilds`, **unknown military ship** for a paired incoming count

**Mine-score residual**:
Unmodeled strictly-decreasing military-score contribution from mine decay, sweep, or mutual elimination, and the row status (`mine_score_residual`) when leftover is not within partition slack in the **mine-contaminated regime**. May persist ranked **ship-first near-solution**s plus leftover; empty list is leftover + placeholders only. Inference does not split observed vs unobserved minefields and does not exact-model this channel.
_Avoid_: mine noise, mine slack, observed-mine decay, intractable residual (that is `no_exact_solution`), treating a non-empty ship-first list as `exact`, large minefield observation as a third status signal

**Mine-contaminated regime**:
Scoreboard-row condition where unmodeled mine decrease makes hard military equality the wrong objective: any owner field with `units > 0` in the **recent minefield observation** window, cheap-unsat decrease-shaped leftover beyond the **inference moderate residual** floor with mine-plausible counts, or **mine-residual sticky prior**. Distinct from **inference moderate residual** (1-11 with no mine signal). Leftover within partition slack is `exact` only when this turn's viewpoint-RST has no owner field with `units > 0`; leftover above slack is **mine-score residual**. Current-turn owner fields skip leftover-0 and use the **ship-first overshoot constraint**.
_Avoid_: mine slack, treating leftover-0 as exact while current-turn owner fields are visible, treating in-regime leftover-0 as still residual when those fields are absent, large minefield observation, 1000-unit entry gate

**Ship-first near-solution**:
A user-facing ranked explanation on a **mine-score residual** row: same `solutions[]` wire as exact (rank weight, actions, ship-builds) plus leftover overshoot (`explained - observed`, solver 2x). Feasible under the **ship-first overshoot constraint**. Each row carries a **ship-first family tag**. Rank by **inference solution rank weight**; leftover is a post-collection tie-break, not the CP-SAT objective. **Ship-first stratified hold** applies when both families have hits. Leftover within partition slack is `exact`, not this -- and is not attempted when current-turn owner fields have `units > 0`. Distinct from **inference near-solution seed**.
_Avoid_: near-solution seed, band-feasible (as user-facing), approximate solution, mine slack, inference score band

**Ship-first overshoot constraint**:
Runtime military-score window on the in-regime prefix (steps through the step flagged `endsShipFirstPrefix`, currently `admit_ship_torpedoes`): `observed + slack < explained <= observed + floor(worthwhile remainder bound)` in solver 2x. Warship and freighter stay equalities. Overlay per prefix step, replacing **inference score band** retry -- never YAML `alpha`, never widened partition slack. Current-turn owner fields with `units > 0`: skip the exact pass; leftover 0 is not a legal outcome. Without those fields: exact (`±slack`) first; overshoot only if unsat. Overshoot hits merge into the user-facing list under **ship-first stratified hold**; they are not seeds.
_Avoid_: inference score band, military partition slack as the cap, a new YAML step, putting leftover in the CP-SAT objective

**Mine-overshoot near-solution**:
A **ship-first near-solution** whose non-torp military (everything except `ship_torps_loaded_*`) already exceeds `observed + slack`. Leftover is unmodeled mine decrease; modest belief torps may still appear and only inflate leftover.
_Avoid_: treating any torp count as ammo-top-up, fraction of the **worthwhile remainder bound** as the family test

**Ammo-top-up near-solution**:
A **ship-first near-solution** whose non-torp military is at or below `observed + slack`, and belief-set torp loads lift the total into the **ship-first overshoot constraint** window. Still one-sided overshoot vs observed, not **inference score band**.
_Avoid_: under-explain vs observed, a hard torp-military fraction of the **worthwhile remainder bound**

**Ship-first family tag**:
Core-owned label on each **ship-first near-solution** (`mine_overshoot` or `ammo_top_up`) from the structural non-torp test. Feeds **ship-first stratified hold** and SPA chips. Not SPA-derived. Omitted on leftover-0 exact.
_Avoid_: leftover-fraction classifier, ternary mixed family, ranking-only family

**Ship-first stratified hold**:
K-best retention for in-regime **ship-first near-solution**s: when both families have at least one hit, keep a floor of 3 per family (or every hit if fewer than 3), fill the rest of K by **inference solution rank weight** then leftover; never evict below that floor while the other family is over it. One family only: that family may fill all K. Exact leftover-0 top-K is unchanged (weight only).
_Avoid_: equal 10/10 split, two sibling lists, padding an empty family, a later tunable floor

**Inference moderate residual**:
Unexplained military leftover of 1-11 points after the ship/freighter construction envelope (two 5.5-point posts / rounding cluster). Cheap-unsat takes **inference expensive-tier abort** but does not start **mine-residual sticky prior**. User-facing outcome is wire status `moderate_residual`, residual size, and count-constrained placeholders -- not a band action list.
_Avoid_: approximate solution (as a user-facing action list), inference score band (internal seed only)

**Inference admission skip**:
Not submitting **military score build inference** for a scoreboard row for identity or visibility reasons, before inspecting the delta. Mixed-table wire statuses: `viewpoint_owner`, `dead`, `full_alliance` (live inbound **Full Alliance** only), `horwasp`, `no_prior_turn`, `player_not_found`. `no_prior_turn` also covers a row that is not a **current-turn score row**, such as every row of a pre-host turn N while **accelerated start open**, and backfill rows 2..N-1 whose row N is such a row. **Stealth Mode** is **build inference availability**, not a row status. See [Inference admission skip set](https://github.com/SteveDraper/Planets-Console/issues/356).
_Avoid_: hopeless skip, pointless inference (ticket nickname), ally skip (use live inbound Full Alliance), Share Intel skip, 0-planet as Dead, one-way Full Alliance, Visibility either-direction partners, umbrella `admission_skip` status

**Build inference availability**:
Whether **military score build inference** may run for the loaded game. Inactive when **Stealth Mode** unpublished the Military column: grey **Include build inference** with a hint, no inference stream. The **Scores** analytic stays available (planet counts still publish). Distinct from per-row **inference admission skip** chrome on a mixed table.
_Avoid_: greying the Scores analytic for Stealth, treating Stealth as Homeworld locator availability

**Hopeless classifier**:
Post-admission judgment that climbing the expensive tail is not worth it, triggering **inference expensive-tier abort**. Fires when the row is in the **mine-contaminated regime**, or when cheap-unsat leftover is **inference moderate residual** with no regime signal. That leftover is what remains after the least military the row's added warships can have: for a row with a forced warship arrival that its donors can fill, the arrivals it offers (recorded values, or 0 for an envelope) and its builds at the cheapest legal warship; for any other row, the cheapest warship build of the catalog for each one. Distinct from **inference admission skip**.
_Avoid_: skip (unqualified), early-stop (any-exact / ship-only ladder gates), large minefield observation, treating classifier and regime as the same predicate

**Inference expensive-tier abort**:
Refusing fighter / starbase-post / raised-cap **inference search tiers** when the **hopeless classifier** fires. Out of regime, that is after cheap exact through `full_components`. In regime, the ship-first prefix still runs and that tail still does not. Does not skip the row. Not `no_exact_solution` (terminal after a search we meant to finish).
_Avoid_: cancel, admission skip, no_exact_solution

**Mine-residual sticky prior**:
Per-player carry that this scoreboard row is in the **mine-contaminated regime**, derived from the prior host-turn persisted row (`status === mine_score_residual`), including when that row holds **ship-first near-solution**s. Cleared when the persisted row is `exact` (leftover within partition slack and no current-turn owner fields). Cannot clear on a turn with current-turn owner fields (`units > 0`). Distinct from **recent minefield observation**.
_Avoid_: muddy flag, hopeless latch, no_exact_solution sticky, a parallel sticky boolean beside status, clearing sticky because `solutions[]` is non-empty, leftover-0 exact while current-turn owner fields are visible, large minefield observation

**Recent minefield observation**:
Viewpoint-RST evidence that this owner appeared in stored `minefields` with any field `units > 0` inside a short host-turn window (default 3, overridable on the **inference tier policy asset**). Entry (i) into the **mine-contaminated regime**. Not "laid this turn" and not a decay estimate. Leftover-0 `exact` (no current-turn owner fields) drops carry-forward; a later turn may open a new window from its own RST, and (i) can re-enter if fields are still visible.
_Avoid_: minefield scan (unqualified), observed vs unobserved mines, large minefield observation, 1000-unit size gate

**Mine-stock prior**:
Owner-perspective histograms of total mine units and field count, mined from finished games by the **inference prior miner** into sibling `mine_stock_{category}.yaml` files (not stuffed into **inference build prior asset** aggregate tables). Partitioned game category (file) x race x host turn. Raw integer keys including empty-stock `0:` on the totals; web vs normal splits are extra histograms on the same sample. Converted to leftover military points **at solve time**, not at mine time. Distinct from **recent minefield observation** (fogged viewpoint RST) and from **inference ship-limit band**.
_Avoid_: mine slack, storing decay points in the asset, nebula-split stock, turn-banding at mine time

**Worthwhile remainder bound**:
Hard upper cap on leftover overshoot (`explained - observed`, solver 2x) admitted for a **ship-first near-solution**. At this category × race × host turn: p90 of positive-stock `totalUnits` and `fieldCount` independently, equal-split default decay convert, then **remainder-bound turn mixture**, then **observed-stock floor**. Solve-time load of `mine_stock_{category}.yaml` computes `floor` of that real bound in 2x (diagnostics and the **ship-first overshoot constraint** window). If `floor(bound) <=` partition slack, the overshoot window is empty. Not **inference score band** (under-explain, internal seeds).
_Avoid_: mine slack, ranking-only leftover penalty, RST tightening (observations floor the cap, they do not min it), p90 of empty-stock `0:`, ceil/round of the bound as the cap, adding slack on top of the cap

**Remainder-bound turn mixture**:
Same-race blend of that turn's empirical **worthwhile remainder bound** with an interpolant of leftover 2x vs host turn. Weight is `n_total / (n_total + 20)` (`n_total` includes empty-stock samples). Empirical leftover is 0 when the cell has no positive-stock samples. The interpolant is isotonic in T and holds the last knot past the corpus; a missing cell is 100% interpolant.
_Avoid_: 10-turn lookup band, race-pooled interpolant, **inference ship-limit band**, refuse-a-bound on thin cells, mixing `n_positive` (that invents early leftover)

**Observed-stock floor**:
Lower bound on the **worthwhile remainder bound** from this scoreboard turn's viewpoint-RST owner fields with `units > 0`, converted with exact per-field default decay (`round(0.95x) - 1`, then `54L/100` 2x). Rows with no visible owner fields do not raise the floor. The same current-turn fields skip leftover-0 exact (see **ship-first overshoot constraint**).
_Avoid_: tightening / min with visible units, equal-split of observed totals, N-turn window-max stock as the floor, using fogged absence to shrink the prior, N-turn window as the leftover-0 cut

**Inference prior mine-stock sample**:
One counted mine-stock snapshot: `(game_id, player_id, host_turn T)` on a single stored owning-player `TurnInfo`. Fields with `ownerid == player_id` and `units > 0`. Does not require turn `T+1`, does not skip **adjunct** units, and does not use **inference ship-limit band**. Skip Horwasp, players eliminated on or before `T`, and `settings.nominefields` games.
_Avoid_: T/T+1 inventory delta, fogged other-owner fields as own stock

**Generic freighter combo**:
Hull-id-0 identity standing for some **true freighter** when hulls are score-indistinguishable. On exact rows it is the solver-only **ship build combo**; on no-exact-list rows it is an observation-derived post-unsat placeholder with the same sentinel.
_Avoid_: hull id 0 as a host hull, unknown freighter, treating the residual emission as a ranked solution

**Unknown military ship**:
Count-constrained placeholder (`count` = unexplained **positive** warship units) on a no-list inference row (**inference moderate residual**, empty-list **mine-score residual**, **no_exact_solution**, **uncharacterized roster** hidden builds), with per-unit military-score construction-envelope bounds, not the row residual. Lives on the functional `placeholders` collection (persist, stream `complete`, export), not `solutions[]`. Not emitted when the row holds **ship-first near-solution**s. Remainder is after **ship departure** / **trade** / **acquired ship** families on that row. Same product role as the **generic freighter combo**; not a **ship build combo**, not a ranked solution, and not an inexact aggregate list. No emit when `count <= 0`. Drops use **placeholder departure**.
_Avoid_: mystery hull, generic warship, generic military ship, generic warship combo, treating it as a solution, assigning mine leftover to the ships, negative placeholder for departures, placeholders beside a non-empty ship-first list

**Placeholder departure**:
A `placeholders[]` row that closes an unexplained **negative** warship or freighter count on an **uncharacterized roster** row. At most one per class, counting that class's drop; none on a **trade** row. It names no player: who may have received it is on the row's **departure receiver**s. **Hidden departure**s are on **lattice signature**s, never here. Sibling of **unknown military ship** / post-unsat **generic freighter combo**, which stay +count only. Not ingested as **fleet inferred acquisition**s. Not a SAT action, not a signed hull `-1`, not a per-unit military envelope that can copy into the ledger.
_Avoid_: negative unknown military ship, signed hull `-1`, inverted ship-build combo, treating a drop as `exact`, exploding −count into new fleet rows

**Unknown-loss leftover**:
Tagged unexplained military on an inference row when a **placeholder departure** of unknown military is mixed into the observation. Either today's **point leftover** (`unexplainedMilitaryDelta2x`) or an **unknown-loss bound** -- `lower_bound_2x = max(0, observed_drop_2x − max_possible_lost_construction_2x)` -- a lower bound on actual unexplained military, not a construction envelope on the placeholder. The max allows for every departure that could be a warship, including a same-class swap's and each **hidden departure**; one with no construction envelope of its own counts at the race warship construction max. Persist, stream, export, and chrome distinguish the tag from a point leftover.
_Avoid_: display envelope on the placeholder, treating the bound as **mine-score residual**, interval decrease-candidate, silent point-number display of a bound

**Lattice signature**:
One count/PP lattice explanation (class-tagged hidden build + **placeholder departure**) emitted without military SAT whenever the row has **hidden departure**s. Build count and departure count are both the hidden departure count, not all idle-dock builds or all of `excess_out`. Both warship and freighter pairs are alternatives on a sibling collection of `solutions[]`; they are the extreme class splits, and mixed splits also fit when there are two or more hidden departures. Not an **inference explanation signature**, not streamed as `solution` events, not ranked by fake `objectiveValue`.
_Avoid_: stuffing placeholders into `solutions[]`, SAT-ranked objectiveValue, XOR-only one class row as a ranked solution

**Inference search tier**:
One staged step in **military score build inference** catalog construction and solving. The ladder has no fixed length; each tier declares how much of the action inventory is in play for that attempt. Later tiers are strict supersets of earlier ones on every dimension they control (permitted actions, per-action caps, ship-build component eligibility, constraint strictness). The solver walks the list until **inference search effort** runs out or a tier adds no new distinct exact explanation signatures to **inference merged top-K** (the ladder continues when K is full; see K-best retention there).
_Avoid_: ship build tier (too narrow; implies only hull combos), phase

**Inference search effort**:
The machine-independent work allowance for one **military score build inference** row. It is spent only while the solver is searching. Queue wait, exclusive drain, and catalog construction do not spend it. The row's **search effort level** sets the allowance. Two hosts that solve the same row at the same level hold the same explanations; the slower host may take more wall time to do so. See [ADR 0032](docs/adr/0032-inference-search-effort.md).
_Avoid_: wall-clock budget, tier seconds, soft-global seconds

**Search effort level**:
One of three named settings for how much **inference search effort** a row aims to spend: Fast, Balanced (the default) or Thorough. It is a per-game setting, stored on the server and shared by every perspective of that game; a game with no stored choice reads as Balanced. Storing a level starts no work: scoreboard table streams opened and rows ensured after that use it. A level sets the row's allowance, which steers the ladder and is not a cap, and scales the effort limits of every **inference search tier**. A row's ladder takes its limits from the level when it is built and keeps them until the ladder is rebuilt. A higher level explains more rows; it does not make the top explanation more likely to be right. A stored row (**scores inference row persistence**) that a search solved records the level of its ladder and whether an effort limit cut that search off, in any segment of an accelerated row; only a cut-off row can gain from a higher level. A scoreboard table stream takes the game's level once, when it opens. It shows a stored row that was cut off at a lower level, and solves it again at its own level (a **re-run**); the stored row stays until the new one replaces it, whatever the new one holds. A run that finds a good enough row saved just before it, first solve or re-run, shows that row instead of solving. The same or a lower level re-runs nothing, and nor does any other reader: the fleet table, an export, an agent and a **Backfill earlier turns** walk use the stored row as it is. A change of level applies to the next stream, never to a run already going. The SPA reopens an open scoreboard's stream when the saved level changes, so the change reaches that scoreboard at once. A row saved before rows recorded this reads as Balanced, and as cut off when a stored tier, a host turn or the row itself was time-limited. See [ADR 0032](docs/adr/0032-inference-search-effort.md).
_Avoid_: accuracy level, quality setting, solver timeout, search tier (a step of the ladder)

**Inference search hang fuse**:
A wall-clock bound that stops a search which will not return. It does not decide how much **inference search effort** two hosts perform. A normal slow or drained run does not hit it. See [ADR 0032](docs/adr/0032-inference-search-effort.md).
_Avoid_: time limit (as the search allowance), soft-global budget

**Torpedo-free pass**:
The extra maximize that opens a free catalog solve whose tier admits torpedo loads: the same problem with every `ship_torps_loaded_*` count capped at 0. Its best **inference solution rank weight** is a lower bound on the best of the full problem, and only the full maximize uses it. The near-best band is enumerated without the bound, so a search that completes holds the same rank weights as one without the pass, and **ship-first stratified hold** chooses from the same candidates of both families. It spends the tier's own **inference search effort**. At that limit the pass's best solution may be the only one the tier finds. Once a pass reaches the limit with nothing, the row's later tiers skip it and spend their effort on the full search.
_Avoid_: warm start, extra tier, objective floor carried between tiers, removing the torpedo actions (an unused type can still cost rank weight)

**Fine-grained slack action**:
An aggregate inference action with a small per-unit military-score increment that can pad an explanation without changing the main build story -- e.g. planet or starbase defense posts and ship torpedo loads. Deferred to higher **inference search tiers** so lower tiers prioritize ship-build explanations. Large-increment loads (starbase fighters, ship fighters) and race-specific exceptions (e.g. Evil Empire free starbase fighters) are not fine-grained slack actions unless a tier policy explicitly treats them as such.
_Avoid_: noise action, filler variable

**Tier aggregate allowlist**:
Per **inference search tier**, the set of aggregate actions permitted at that step, each with a maximum count. Each tier's allowlist is a strict superset of the previous tier's (new action ids and/or relaxed caps). Ship-build combos are governed by the same tier policy, not a separate fixed four-step ladder.
_Avoid_: noisy action list, tier catalog

**Inference tier policy**:
The declarative record for one **inference search tier** on the unified ladder -- constraints on the full action catalog (ship-build component filters such as permitted tech levels, **tier aggregate allowlist** and caps, military-score band tolerance `alpha` in 2x units, seed budget, minimum and maximum **inference search effort**, optional `allowShipOnlyExactEarlyStop`, and optional `hullCollisionTwinWiden`). Later tiers loosen constraints; the final tier uses `alpha = 0`. Policies are loaded from a static asset (YAML), which also holds the limits of each **search effort level**; the level scales a tier's effort limits, and nothing else in its policy. Runtime catalog widens (e.g. **hull collision twin** `includeComponentIds` when `hullCollisionTwinWiden` is set) are step-local, not a global resolve-time overlay. Fleet-informed torp admission and ranking tunables live in the same YAML file under `fleetInferenceTuning` (**#87**, **#156**; section 8.8 of implementation doc) -- a separate merge path from component-filter widens.
_Avoid_: tier config, search phase

**Hull collision twin**:
A checked-in `(lowHullId, highHullId, militaryChange)` triple recording that a single-warship build of the low-tech hull can score-collide with a higher-tech hull at that military change, so ship-only exact early-stop on the low hull alone would miss the twin. Assets are per game category under `hull_collision_twins_*.yaml`; the inference search tier with `hullCollisionTwinWiden: true` (`collision_hull_widen`) admits only matching high-tech partners for emitted lows (#226).
_Avoid_: high-tech allowlist, early-stop hull list

**Inference catalog constraint**:
A filter applied at an **inference search tier** to shrink the full turn catalog. Ship-build filters use **explicit tech-level allowlists** per axis -- hulls, engines, beams, and **launcher torpedo types** (tube ammunition tech levels; not hull launcher slot counts). Component ids are derived at runtime by intersecting those tech levels with the turn catalog and player active lists. Aggregate actions use **tier aggregate allowlist** entries with max counts. Tier 0 reflects early-game tech bands from policy, not lowest component id.
_Avoid_: component eligibility (implementation name), preset, torp id list

**Inference near-solution seed**:
A band-feasible action multiset from tier *n* (exact pass at that tier was infeasible) carried into tier *n+1* to narrow search: fix ship-build counts from the seed, admit newly unlocked aggregate actions to close residual, then widen to a neighborhood if still infeasible before free search. Multiple seeds may be carried forward (capped per tier). An exact-feasible tier *n* result is emitted immediately; it is not a seed because there is no military-score remainder to refine. Never user-facing; not a **ship-first near-solution**. Overshooting ship-first lists are not seeds.
_Avoid_: warm start, hint, showing seeds as `solutions[]`, seeding from overshoot leftovers

**Inference score band**:
Relaxed military-score constraint `explained_2x >= observed_2x - alpha` with `alpha` from the tier policy. Warship and freighter equalities stay exact. The final **inference search tier** always uses `alpha = 0`. Each tier tries exact constraints first; **inference score band** applies only on retry after an infeasible exact pass at that tier. Band-feasible results seed the next tier only; they are never user-facing explanations. **Exact** solutions from any tier merge into **inference merged top-K**. If the full ladder yields zero exact solutions, status is `no_exact_solution` with band residual in diagnostics -- distinct from abort-before-expensive `moderate_residual` / `mine_score_residual`. In-regime ship-first prefix does not run this retry (see **ship-first overshoot constraint**). Production `military_partition_slack_2x` shadows `alpha` in the CP-SAT adder; do not treat that shadow as this band.
_Avoid_: slack constraint, approximate solve, using alpha or two-sided slack as the overshoot cap

**Inference explanation signature**:
Identity of one feasible explanation as the sorted multiset of aggregate action ids with counts plus ship-build combo ids with counts. Two ranked rows with the same signature are the same explanation for merge dedup and **inference solution streaming** -- regardless of display labels or which **inference search tier** found them. Re-discovery at a later tier is suppressed; first discovery wins.
_Avoid_: solution hash, fingerprint

**Inference merged top-K**:
Up to K distinct explanations held across the full **inference search tier** ladder, ranked by **inference solution rank weight**. When K is full the ladder still climbs: a new signature evicts the current worst held row only if its weight is higher. Distinctness is by **inference explanation signature**. In-regime **ship-first near-solution** lists use **ship-first stratified hold** instead of pure weight eviction.
_Avoid_: per-tier top-K, solution buffer

**Inference solution rank weight**:
The solver maximize objective attached to one explanation, expressed in inverted penalty space (higher is better). Legacy positive marginal weights map to penalties via `(max_marginal - weight)` so more plausible bins and actions score higher. Prior terms come from `SCALE * log(p)` (Laplace-smoothed counts) on magnitude bins and ship combos; the total behaves as **plausibility on a pseudo log-likelihood scale** -- monotonic with prior support, not a calibrated probability or exact joint log-likelihood. Every aggregate action is a **bucketed aggregate action** and contributes exactly one rescaled bin penalty for its single active magnitude bin, where the bins include a leading **occurrence (none) bin** (`count == 0`); a bin's penalty is the heaviest bin's weight minus its own, so choosing the `none` bin costs `0` only when it is the heaviest, and any active bin then carries the **occurrence cost** that subsumes the old standalone parsimony penalty -- not a sum of all bucket marginals and not per unit in the bin. **Ship build combos** contribute inverted probability weights (per combo count). The only non-bucketed candidate (`evil_empire_free_starbase_fighters`) contributes no ranking term. **Inference ranking heuristics** layer on top: flat tier-overflow when count exceeds **inference aggregate admission cap**, and partial weapon-slot fill penalties. Orders the merged top-K and each streamed `solution` event; the consumer may maintain final ranked order incrementally from this weight without waiting for the full ladder to finish. Serialized on the wire as `objectiveValue` per solution row.
_Avoid_: probability score, objective value (implementation field name)

**Inference solution plausibility (display)**:
The integer shown in the **inference solution detail modal** solution header (`Solution n · Plausibility X`). Maps to wire field `objectiveValue` (**inference solution rank weight**). Higher means more plausible on the pseudo log-likelihood scale described above; not a percentage or calibrated probability. A future probability-only field and relative-vs-best ratios (#88) may drive solution-list pruning separately.
_Avoid_: likelihood percent, log probability (in modal copy without qualification)

**Inference solution detail modal**:
Player-facing dialog opened from the **inference solution count indicator** when **N > 0** on a `success` or `paused` row, or on complete **mine-score residual** with **ship-first near-solution**s (blue badge). Shows observed constraint deltas, ranked solutions (icon | action | military subtotal tables, plausibility headers, reconciliation footers), and live updates while leftover-0 search continues. Ship-first lists stay one weight-ordered list with a **ship-first family tag** chip on each header and a mixed-list subtitle when both families are present -- not two sections. Does not surface `accelerated_segments`, `appliedEqualities`, priority-point constraint notes, spectator delta-source notes, or other developer diagnostics (those belong in the Scores diagnostics panel). Spec: [design-military-score-inference-solution-modal.md](docs/design-military-score-inference-solution-modal.md). Tracker: #48.
_Avoid_: inference detail dialog (generic), diagnostic modal, a second residual-only modal, family sections or tabs

**Inference occurrence prior (none bin)**:
The leading **none bin** (`count == 0`) present in every aggregate **probability bucket** set. It carries a data-derived occurrence pseudo-count (asset `0:` key, or `none_bin_pseudo_count` for implicit-uniform tables) so that each aggregate contributes a self-normalised `log P(observed bin)` term including the "did not happen" outcome. The seeds make the `none` bin the max-weight bin (cost `0`), and any active bin sits below it by the **occurrence cost**, reproducing the legacy flat parsimony penalty (`LEGACY_PARSIMONY_OCCURRENCE_PENALTY = SCALE // 2 = 50`) within +/-1. Mined priors can weight an active bin above `none`; the `none` bin then has a cost of its own. This replaces the former standalone parsimony penalty and the degenerate `counts` aggregate shape (both removed). Distinct from count-dependent positive **probability buckets**, **inference tier-overflow bands**, and **inference action-family diversity caps**.
_Avoid_: parsimony penalty (removed), complexity score, moving-parts penalty

**Inference action-family diversity cap**:
Hard CP-SAT constraint: at most N distinct catalog members from a **superclass** may be non-zero in one explanation (indicator `count > 0`, then `sum(indicators) <= cap`). Used where the **inference occurrence prior (none bin)** alone does not stop degeneracy -- e.g. many distinct torpedo-load types padding score. Not applied to defense-post slack (planet + starbase posts together are plausible; the occurrence cost alone governs there). v1 superclasses: **torpedo loads** (`ship_torps_loaded_{id}`, cap 2); **fighter channel** (`starbase_fighters_added_total`, `ship_fighters_added_total`, `fighters_starbase_to_ship`, `fighters_ship_to_starbase`, cap 2). **`evil_empire_free_starbase_fighters`** is excluded from diversity caps and, being non-bucketed, contributes no ranking term (race-specific high-prior action).
_Avoid_: superclass limit (without "inference"), defense cap

**Inference tier-overflow band**:
When tier policy raises an action's upper bound above its **inference aggregate admission cap**, one flat boolean overflow indicator fires when count exceeds the admission cap and adds one fixed marginal penalty (`tier_overflow_marginal_weight`, not per unit above the cap). Penalizes explanations that need slack volume only unlocked on later **inference search tier** steps (e.g. planet defense posts 17+ when admission cap was 16). Probability bins are not clamped to the admission cap; overflow is modeled separately in the solver objective. One count variable per action; not duplicate catalog entries.
_Avoid_: overflow penalty (generic), duplicate tier action

**Inference aggregate admission cap**:
For one aggregate action id, the `aggregateAllowlist` cap at the **inference search tier** where that action first entered the ladder. Later tiers may raise the cap (superset rule); counts at or below the admission cap are more plausible than counts that require a later tier's raised cap. Ranking encodes this via a flat boolean overflow indicator in the solver objective, not duplicate catalog entries.
_Avoid_: first-tier cap, allowlist origin

**Inference tier policy asset**:
Static YAML ladder under `assets/analytics/scores/` (repo root). Defines ordered **inference tier policy** steps: per-axis tech-level allowlists, aggregate allowlists and caps, `alpha`, beam/launcher slot-count widening at named steps, and flags such as use-player-active-lists. Loaded at solve time via `resolve_tier_policies`. Step-local runtime widens (e.g. `includeComponentIds` for **hull collision twin** admission) apply after load; there is no global resolve-time **inference tier policy overlay** (#78 cancelled). Not mixed with storage seed fixtures.
_Avoid_: tier_policy.yaml (filename in prose only when citing path)

**Inference build prior**:
Population-level weights that feed **inference solution rank weight** via additive log-probability composition at catalog-build time. The **inference build prior asset** (selected by **inference game category**) stores **un-normalized empirical count distributions**; a runtime step converts counts to integer log-probability weights when the catalog is built for a solve. Ship builds compose as `log P(hull) + log P(components | hull category) + optional sparse overrides`; aggregate actions use histogram-derived magnitude-bin distributions. Within each asset, partition keys: **inference ship-limit band** on all families; **race** modifiers on hull marginals only. Distinct from **inference fleet probability overlay** (#87).
_Avoid_: probability score, prior_weights.yaml (filename in prose only when citing path)

**Inference fleet probability overlay** (#87):
Per-player, per-solve adjustments merged on top of **inference build prior** weights at catalog-build time (log-additive). Primary use: suppress **inference torpedo load noise** via **inference torp misalignment penalty** on `ship_torps_loaded_{id}` scaled by **inference fleet launcher belief mass**; also **inference component tech-gap prior** on ship-build combos. Does not replace static priors or change hard constraints. Works with **inference aggregate admission** (**inference fleet launcher belief set** narrowed by **inference fleet option-set mass threshold** on early torp tiers). Tuning constants for fleet torp ranking may live in the **inference tier policy asset** YAML for operator convenience.
_Avoid_: fleet prior (unqualified), fleet penalty channel

**Inference torp misalignment penalty**:
Log-space down-weight applied to active `ship_torps_loaded_{id}` bins from the **inference fleet probability overlay**. For each torp id, effective penalty is `round(P * (1 - mass))` where `P` is **`fleetInferenceTuning.torpMisalignmentLogPenalty`** and `mass` is that id's **inference fleet launcher belief mass** (0 → full `P`; 1 → no misalignment hit). When every torp id has mass 0 (no launcher support), every type still receives full `P` on **inference torp escape tier**. Goal: unsupported and weakly supported torp padding ranks below plausible ship-build explanations in top-K unless it is the only feasible closure.
_Avoid_: per-torp-type penalty table (v1), distance-aware torp penalty (v1), binary in/out-only misalignment once belief mass exists, soft-only clearance floor separate from hard

**Inference fleet inference tuning**:
Operator-tunable ranking constants in the **inference tier policy asset** YAML (`fleetInferenceTuning` block). Fields include: `torpMisalignmentLogPenalty` (**inference torp misalignment penalty**, #87), `componentTechGapLogPenaltyPerLevel` (**inference component tech-gap prior**, #156), and `optionSetMassThreshold` (**inference fleet option-set mass threshold**, default 0.25) for which soft option sets count toward **inference fleet launcher belief set** admission and max-tech ceilings. Colocated with the ladder for easy tuning without a second asset.
_Avoid_: overlay YAML file, hardcoded solver constants

**Inference fleet launcher alignment**:
The rule that aggregate torpedo-load explanations should prefer torpedo types fitted on ships the player is believed to own -- from **fleet observed ship** sightings and **fleet inferred acquisition** rows (scores inference), not sightings alone. `torpedoid` / launcher type on a fitted ship is the alignment key. Loading a torp type with no matching launchers in that belief set is very unlikely but not impossible. When the belief set is empty (no launcher-fitted ships yet), early tiers admit no torp-load actions and the **inference fleet probability overlay** applies the same strong down-weight to every torp type when they unlock on a later escape tier. When non-empty, early torp-admitting tiers materialize only belief-set types; others unlock on escape tier with strong down-weight. Ambiguous **fleet build option set** rows are handled separately (see grilling / #87); they are not excluded just because launchers are not **known** from a sighting.
_Avoid_: torp compatibility filter (generic), turn-1 special case, known-sighting-only launcher histogram

**Inference fleet launcher belief set**:
The torpedo type ids counted as "in fleet" for **inference aggregate admission** -- derived from prior-turn fleet ledger records feeding #87 (known launchers plus mass-eligible **fleet build option set**s). For ambiguous rows, soft option sets contribute a launcher/torp id only when that set's per-row softmax probability meets **`optionSetMassThreshold`** (same floor as max-tech). Known positive launchers always count. Empty when no active row carries a known launcher or a mass-eligible soft tube fit. On an accelerated split, the reported host turn solves with the warships of the accelerated window's solutions in place of a prior-turn ledger, under the same threshold. Distinct from **inference fleet launcher belief mass**, which drives **inference torp misalignment penalty** ranking over all option sets (mass is not gated by the threshold). The fleet export `$.composition` histogram branch is not the source of truth for this set (pending removal: [#252](https://github.com/SteveDraper/Planets-Console/issues/252)).
_Avoid_: launcherTypes (wire field name in prose unless citing path), known-only fleet composition, top-1 option set only, flat union of all option-set torp ids, using admission membership alone as the misalignment scale

**Inference fleet launcher belief mass** (#87):
Per torp-id strength of launcher support in prior-turn fleet evidence used to scale **inference torp misalignment penalty**. **Hard** support is a known positive launcher type on an active row (`fields.launchers` known with id > 0); that id has full mass from that evidence. **Soft** support on an ambiguous row is the softmax probability mass over that row's **fleet build option set**s, using each set's **inference solution rank weight** divided by **`INFERENCE_PROBABILITY_WEIGHT_SCALE`** (100) as the log-score, summed over sets whose `torp_id` equals the torp id -- beam-only / no-tube sets still participate in the softmax so they can starve tube types. Option sets never count as hard even if unanimous. Player-level mass for a torp id is the **max** over active rows (hard or soft). Early-tier **admission** uses the thresholded **inference fleet launcher belief set** (soft sets must meet **`optionSetMassThreshold`**); belief mass itself is still computed over all option sets and scales misalignment independently. The same per-option-set softmax weights also gate which soft fits count toward fleet max-tech ceilings (see **inference component tech-gap prior**).
_Avoid_: conflating with belief-set membership, treating all option-set torp ids as equally certain, promoting unanimous option sets to hard support, softmax only over tube-fitted option sets, summing or noisy-OR across rows as the player-level mass, softmax on raw rank weights without dividing by SCALE

**Inference fleet option-set mass threshold**:
Minimum per-option-set softmax probability (on its row, after `rank_weight / SCALE` softmax) required for that **fleet build option set**'s components to contribute to **inference fleet launcher belief set** admission and to fleet max-tech ceilings used by **inference component tech-gap prior** / prior-fleet tech raise. Tunable as **`fleetInferenceTuning.optionSetMassThreshold`** (default **0.25**). Distinct from **inference fleet launcher belief mass** (torp-id aggregates for misalignment, not gated by this floor).
_Avoid_: conflating with torp belief mass, using rank-weight deltas instead of softmax probability, applying the floor only to max-tech and not admission

**Inference fleet torp input status**:
Provenance label on scores inference `complete` diagnostics (`diagnostics.fleetTorpInputStatus`) for whether prior-turn fleet overlay input was authoritative when a row ended. Every row that ran its search reports it, finished or halted, with or without solutions, and the stored row takes it from that `complete`; a skipped row has none. It is the status of the row's own prior fleet, so an accelerated backfill row reports `fleet@(its turn - 1)`, not the first reliable turn's: `not_applicable` (no prior-turn ledger in the chain: turn 1, or the first reliable accelerated turn N, even when accelerated window evidence supplied the belief set), `pending` (prior-turn RST present but `fleet@(host_turn - 1)` not yet terminal when the row's first `tier_solve` wire was built), `applied` (overlay taken from completed `fleet@(host_turn - 1)` on the orchestrator **dependency outputs** slice), `unavailable` (fleet services missing). Distinct from row `displayStatus` / solver completion. `diagnostics.fleetTorpOverlay` includes admission **beliefSetTorpIds** plus per-torp **inference fleet launcher belief mass** (and effective misalignment penalties) used for ranking. Stream open kicks orchestrator `background`-band `fleet@(host_turn - 1)` submissions per player instead of ad-hoc warm threads; first-pass rows may still run tiers with `pending` overlay. When `fleet@(host_turn - 1)` completes, fleet invalidation epoch discards in-flight `scores@host_turn` work for that player and the adapter reschedules so later `tier_solve` wires read overlay from **dependency outputs**; a later `complete` can report `applied` without reconnect. SPA shows a scope banner and badge affordance while any row is `pending`.
_Avoid_: conflating with build-inference row pending/searching, calling `ensure_fleet_export` inside `tier_solve` workers, treating `ConflictError` as two different fleet states

**Analytic compute node**:
One DAG vertex of analytic work at a **compute scope** (see **Compute scope**). For row-scoped exports this is typically `(analytic_id, game_id, perspective, turn, player_id)`. A node completes only when its registered step(s) signal terminal success -- for scores inference, one `scores@t,P` node runs the full **inference search tier** ladder as repeated **compute step** continuations before persist. Execution scheduling, parallelism, and step continuations are defined in [design-compute-orchestrator.md](docs/design-compute-orchestrator.md) ([#190](https://github.com/SteveDraper/Planets-Console/issues/190)).
_Avoid_: perspective-batch materialization for one-player ensure, treating all-roster snapshot completeness as one player's cache hit, completing the node after one tier when the ladder is unfinished

**Compute scope**:
Canonical identity for one cacheable orchestrator work unit: `analytic_id`, `game_id`, and per-analytic scope axes (`perspective`, `turn`, `player_id`, each concrete or **WILDCARD**), plus optional sorted **parameters** fingerprint (e.g. connection options). Declared per analytic via `ScopeKeySpec` on registration. Export `ExportScope` is the row-scoped projection used by cross-analytic query. See [design-compute-orchestrator.md](docs/design-compute-orchestrator.md).
_Avoid_: using nullable axes alone without WILDCARD semantics; duplicating connection options in memo keys outside declared parameter_fields

**Compute orchestrator**:
Core API unified execution layer: one process-wide scheduler owning the dependency DAG from `ENSURE_DEPENDENCIES`, singleflight (`attach_inflight`), declarative step backends (`inline`, `thread`), global priority pool, job wire with explicit dependency outputs, and epoch-checked persist coordination. Analytics own persistence policy hooks. Duplicate work for the same **compute scope** is deduped only by in-orchestrator singleflight -- not by a separate process-wide scope lease across multiple orchestrator bindings. A node's priority band is derived each dispatch pass, not adopted: a **compute request** raises only its own scope's standing band (`interactive_ensure` or `background`), and a node runs at the highest standing band over itself and its non-terminal dependents, or `stream_attached` while a live shell stream watches any of them. A step keeps the band a worker picked it at. Callers submit **compute request**s; orchestration-plane work (wire build, ensure/materialize side effects, `invalidation_generation`, `persist`) uses a per-node retained **orchestration bundle** from the submitting leader -- analytic export service injections and ensure-memo ownership -- not a long-lived bound **analytic query context** and not into parallel compute workers. The bundle outlives the submitting stream session: stream teardown unregisters listeners and gates only; in-flight **analytic compute node**s keep their bundle until terminal. Table-stream adapters attach via process-wide observer registration on the singleton (scoped filters in the listener), not by owning a per-stream orchestrator instance. Perspective-visible turn loading is keyed by `(game_id, perspective)` / shell, not by which caller submitted; the orchestration-plane turn cache is process-wide and keyed by `(game_id, perspective, turn)`. Fleet ledger persist notifications correlate to in-DAG completion via **compute scope** and materialization/generation identity, not `AnalyticQueryContext` object identity. A request may name an entry `step_kind` so one registration profile serves multiple callers (e.g. scores `materialize` for export ensure, `tier_solve` for inference stream). By default duplicate submissions reuse terminal (`complete`/`failed`) node outcomes; `force_fresh=True` supersedes terminal nodes and re-plans the DAG without breaking singleflight for in-flight work. Repeatable step kinds (scores `tier_solve`) re-queue the same step until the result wire signals terminal completion; `step_index` counts within-node executions for pool fairness. Each step returns a **compute step outcome** on the result wire: `continue` (re-queue same step), `persist` (invoke analytic `persist` then complete the node), or `complete` (terminal node completion without `persist`). Analytics own what `persist` writes and how readers gate on terminal quality (e.g. fleet `provenance.is_final`, scores persistable statuses only). North star: every Core compute caller (export ensure, streams, table/map compute, later BFF HTTP, **MCP** hatch ensure) submits through this orchestrator. Phase 3 is BFF HTTP **compute request** transport; MCP never exposes that surface. [design-compute-orchestrator.md](docs/design-compute-orchestrator.md), [ADR 0005](docs/adr/0005-compute-orchestrator.md).
_Avoid_: per-analytic worker schedulers as the platform model; MCP compute API; ComputeRequest as an MCP tool; one orchestrator instance per stream / **analytic query context**; process-wide scope lease / `parked` cross-binding claims once a single DAG owns singleflight; `ctx.query()` inside parallel workers; orchestrator-owned persistence schemas; assuming every submission runs from profile step 0 when callers need a later step_kind; completing a node after one repeatable step when the ladder is unfinished; always calling `persist` on every pool step completion; holding the orchestrator lock across `pool.submit`, job-wire builders / inline execution, or `PersistencePolicy.persist` (deadlocks with pool→diagnostics controller and with inference scheduler→orchestrator); stamping fleet persist notifications with `id(AnalyticQueryContext)` as causal origin

**Compute step**:
One schedulable pool unit inside a **compute node** (e.g. one **inference search tier** execution for scores, fleet one-turn materialization leg). A **compute step continuation** is the next pool submission for the same node after the prior step returns (e.g. scores tier *n+1*). For repeatable step kinds such as scores `tier_solve`, the orchestrator re-queues the same `step_kind` until the result wire signals terminal completion; `step_index` counts executions within the node (0 = tier-1, greater = continuations) for pool fairness. Backend declared on `ComputeStepSpec`; not hardcoded in orchestrator or diagnostics.
_Avoid_: one pool job spanning multiple compute nodes; blocking ensure inside pool workers; treating `step_index` as index into a fixed multi-entry profile when the ladder length is dynamic

**Fleet gap-fill coordinator** (#161, per-player scope #179, epoch abort #233; **retired [#204](https://github.com/SteveDraper/Planets-Console/issues/204)**):
Former per-`(gameId, perspective, playerId)` Event-wait singleflight around multi-turn fleet ledger materialization. Superseded by **compute orchestrator** per-turn DAG nodes (`scores@t` / `fleet@t`) and in-orchestrator singleflight (`attach_inflight`). Epoch abort and peer ensure-final short-circuit remain orchestrator / persistence concerns, not a separate coordinator. See [design-fleet-analytic.md](docs/design-fleet-analytic.md) section 5.1 and [design-compute-orchestrator.md](docs/design-compute-orchestrator.md) (#204).
_Avoid_: treating the coordinator as a live subsystem after #204; dual singleflight beside the orchestrator; end-of-chain batch `on_ledger_persisted` that wipes scores the same DAG just computed
_Avoid_: semantic merge of competing fleet snapshots, cross-process locking, `iter_turn_players` inside a single-player coordinator unwind

**Inference fleet launcher option ambiguity** (#87):
When top-K inference yields multiple **fleet build option set**s on one row, early torp admission uses the full belief-set **union**; types outside the union defer to escape tier. Misalignment ranking does not treat every id in that union as equally certain: **inference fleet launcher belief mass** down-weights types that appear only on lower-**inference solution rank weight** alternates. Top-1-only admission is not used.
_Avoid_: reconcile before overlay, independent per-field launcher unions, flat union as the misalignment scale

**Inference component tech-gap prior**:
Fleet-informed log-prior reduction on ship-build combo components whose catalog **techlevel** exceeds the per-axis fleet ceiling from prior-turn fleet evidence. For each axis (`hulls`, `engines`, `beams`, `launchers`): take the max catalog `techlevel` over contributing component ids; omit an axis with no ids (no gap penalty on that axis). Contributing ids are (1) **known** positive fitted components on active rows (always, threshold does not apply), and (2) components from **fleet build option set**s whose per-row softmax weight meets **inference fleet option-set mass threshold** (default 0.25). Penalty sums per fitted component: `componentTechGapLogPenaltyPerLevel * max(0, component_tech - ceiling)` from **`fleetInferenceTuning`**. No positive histogram boosts beyond **inference build prior**. The same filtered ceiling already feeds prior-fleet tech raise (#227); the ranking penalty itself may ship later -- gating ceilings does not require enabling the YAML penalty knob.
_Avoid_: tech unlock prior, fleet histogram boost, hull-id ceiling (use tech level), flat union of all option-set components for ceilings, requiring known components to also appear on a threshold-passing option set

**Inference aggregate admission** (fleet-informed, #87):
On **inference search tier** steps that admit template torpedo-load actions (`ship_torps_per_type`), restrict which `ship_torps_loaded_{id}` catalog members are materialized to torpedo types in the **inference fleet launcher belief set**. Empty belief set: early torp-admitting tiers materialize **none**; **inference torp escape tier** admits all `eligible_torp_ids`. Non-empty: early tiers admit belief-set types only; non-belief types unlock on escape tier. Absent overlay behaves like empty belief set. Belief set includes inferred launcher types from scores, not sightings-only.
_Avoid_: torp allowlist (without "inference"), turn-1 fallback to full admission

**Inference torp escape tier**:
The **inference search tier** policy step (penultimate on the ladder, still `alpha > 0`) where non-belief torpedo types first enter the catalog alongside belief-set types -- before `full_catalog_exact`. Unlocks torp-load explanations that need types outside the **inference fleet launcher belief set** while band retry remains available. Distinct from the first torp-admitting tiers (belief-set only or none when belief set empty).
_Avoid_: full_catalog_exact as first non-belief unlock

**Game category** (`api.concepts.game_category.GameCategory`):
Immutable label for a class of games (e.g. campaign, standard, epic, blitz) derived from loaded game settings via `GameCategory.from_game_settings()`. Used among other consumers to select which **inference build prior asset** the console loads. Ordered predicates in Core (first match wins): `campaignmode` → campaign; else `endturn <= 30` → blitz; else `shiplimit >= 500` → epic; else standard. Categories have stable unique identifiers; once defined they do not change meaning. If no asset exists for the resolved category, fall back to the `standard` asset. Separate assets per category avoid runtime cross-partition overhead.
_Alias_: inference game category (prior-weights context only)
_Avoid_: game mode (unqualified), gametype int alone (wire field -- not the category id unless a rule maps it)

**Inference prior mining patterns config**:
Committed YAML pattern files under `assets/analytics/scores/` (e.g. `prior_mining_patterns_standard.yaml`) listing **inference prior mining pattern** rows per category or run. CLI requires `--patterns` pointing at the file for that run.

**Inference prior mining pattern**:
One declarative row in the prior-miner config (replacing a hand-maintained game-id manifest). Required stable **`id`** (unique in file; used in miner report provenance). **`earliest_date`** in config uses ISO calendar date (`YYYY-MM-DD`) compared against upstream `datecreated` after parsing host date strings. Fields: **game category** id (must match `GameCategory` / `from_game_settings`), **max games** total cap for that pattern across all incremental runs (not a per-run batch), **minimum difficulty** (`Game.difficulty` from upstream list/loadinfo), and **earliest date** (`datecreated` lower bound). The miner calls Planets.nu **`GET /games/list`** (finished games, public scope), filters candidates client-side, then **`loadinfo`** per survivor to resolve category via `GameCategory.from_game_settings` (list payload lacks `settings.endturn` / `shiplimit` / `campaignmode`). Discovery stops for that pattern when `max games` ids that pattern has contributed are recorded (per-pattern provenance in miner report; optional pattern-keyed metadata in asset). The asset holds one global **inference prior contributing games** list for dedup -- any id already present is skipped by every pattern. Patterns targeting the same category file have **independent** `max games` caps (e.g. two `standard` patterns may contribute 30 + 20 distinct games). Newly mined ids are loadall-processed and counts merged into the category asset. Candidate ordering after filters: **`dateended` descending** (newest finished games first), tie-break **`game.id` ascending** for determinism.
_Avoid_: static game-id manifest as the primary input, inferring blitz/epic from `gametype` alone

**Inference prior contributing games**:
Ordered list of game ids already folded into a **inference build prior asset** for a category, stored as **`contributingGameIds`** (camelCase) in the asset YAML. Monotonic: miner appends on merge, never removes. Incremental runs skip these ids so observations are not double-counted. Parsed into `PriorWeightsAsset` as metadata; **ignored** by `resolve_prior_weights_catalog` (provenance only, not prior weights). **Mine-stock prior** sibling files have their own `contributingGameIds` with the same monotonic semantics. First mine-stock collection **replays** the build-prior list (`--replay-mine-stock`) because that list is the discovery skip-set.
_Avoid_: implicit full re-sample every run without provenance, using contributing ids as Laplace table keys

**Inference prior player-host-turn**:
The atomic traversal unit for **inference prior miner** sampling: one `(game_id, player_id, host_turn N)` where turn documents `N` and `N+1` exist at the owning player's **perspective** slot (`GameService.perspective_for_player_id`), the player is not eliminated on or before turn `N+1` (`is_eliminated_at_turn` / `last_meaningful_turn`), and **inference ship-limit band** is derived from turn `N+1` (score turn), matching `InferenceObservation.is_after_ship_limit` at solve time. From each unit the miner may emit **inference prior ship-build observation**s (order on `N`, validate on `N+1`) and per-action aggregate histogram increments on `(N, N+1)`. Aggregate sampling is a **single traversal**: for every aggregate action id, compute the inventory delta on that unit (0 when none) and increment that histogram key -- including `0:` for zero-delta turns. **Unconditional marginal:** v1 mining does not condition on asset ownership or other per-turn feasibility predicates; every aggregate action is sampled on every unit (still excluding eliminated players via the player-host-turn definition). The solver applies the same static prior whenever an action enters the catalog (tier allowlist + residual bounds -- not ownership); mined marginals match that contract. Runtime conditioning (e.g. fleet-informed masks) is a follow-on overlay (#87), not a mining-time filter. Trade-off: marginals dilute `0:` with turns where the action was physically impossible (e.g. pre-starbase), which slightly cheapens occurrence when the action later enters catalog -- accepted for v1 in favour of avoiding eligibility/catalog drift. **Adjunct exclusion:** skip player-host-turns classified `adjunct` by the inference corpus complexity signals (losses, trades, unmodeled military swing, etc.) for both aggregate and ship-build sampling; remaining turns still use unconditional per-action marginals. Skipped counts appear in the miner report. Not one row per perspective slot (avoids double-counting); not omniscient multi-perspective merge (regression corpus adjunct territory).
_Avoid_: corpus case (regression harness id), scoreboard row (solve-time observation grain)

**Inference build prior asset**:
Static YAML under `assets/analytics/scores/` holding un-normalized count tables for hull marginals, **inference conditional component prior** cells, and **inference aggregate prior** histograms. One file per **inference game category** (e.g. category id in filename). At catalog-build time the console resolves category from the loaded game, loads the matching file, normalizes each table with Laplace smoothing (`alpha = 1`), converts to integer log-probability weights, and composes additively in log space for ship combos. Real freighter hull ids stay in the asset; Core collapses eligible true-freighter hull counts into the solver's generic freighter combo during catalog resolution. v1 hand-seeds pseudo-counts; structure accepts mined replacements without solver changes.
_Avoid_: normalized probabilities in the asset, hardcoded weights in Python, single monolithic asset for all game types

**Inference hull category**:
A role label derived from hull characteristics and build configuration (not a hand-maintained hull-id table) that keys a build's hull prior (category share and hull-within-category weight), and its **inference conditional component prior** cells unless the hull has a different **fitting category**. Assignment uses priority predicates (`concepts/` or equivalent). v1 categories:

| Category | Predicate (summary) |
|----------|----------------------|
| **true freighter** | No fighter bays, beams, or launcher slots |
| **weaponless hull** | Has weapon slots but built empty (counts as freighter on scoreboard; Fed refit relevance) |
| **alchemy ship** | Override / `special` (explicit rules) |
| **carrier** | `fighterbays > 0` |
| **battleship** | `beams > 0`, `launchers > 0`, and `mass >` fixed hand-tuned constant in Core (v1; verified against anchor hulls in the standard roster) |
| **torpedo ship** | `launchers > 0` (beams allowed) |
| **beam-ship** | `beams > 0`, `launchers == 0` |
| **utility** | Sparse overrides only; priority list should not reach this in normal cases |

`techlevel` is not a category axis in v1. Shared resolver lives in Core (alongside hull classification helpers), not in the prior YAML.
_Avoid_: hull class (unqualified), ship type preset, freighter (unqualified -- use **true freighter** or **weaponless hull**)

**Fitting category**:
The inference hull category whose **inference conditional component prior** a build takes. Equal to the build's **inference hull category** except for sparse hull-id overrides of hulls fitted unlike their slots suggest (the Aggregator is built among carriers but fitted like a battleship, since its interdiction field strength rises with warp speed). An override never moves the hull's build prior.
_Avoid_: category override (unqualified)

**Inference conditional component prior**:
Un-normalized count distribution over engine, beam, torpedo type, and slot-fill pattern conditioned on `(fitting category, inference ship-limit band)`, composed additively in log space into each **ship build combo**'s rank-weight contribution at catalog-build time. Race-agnostic in v1 (pooled across races).
_Avoid_: combo prior, factored weight table

**Inference aggregate prior**:
Un-normalized count distribution over aggregate inference actions, stored as raw magnitude histograms in the **inference build prior asset**. Mined keys are **observed integer deltas**: `0:` for zero occurrence samples; positive keys are the raw load/build total for that player-host-turn (loader maps into fixed **probability bucket** ranges via `magnitude_bin_index` at catalog build -- miner does not pre-bin). Fighter transfers are occurrence-only 2-bin histograms (`0:` plus `1:` for any positive transfer). There is a single histogram shape (the degenerate `counts` shape was removed); an optional `0:` key carries the **inference occurrence prior (none bin)**. At catalog-build time the loader aggregates histogram counts into the solver's fixed **probability bucket** ranges (including the leading `none` bin) and converts via the same Laplace log rule as other tables. Partitioned by **inference ship-limit band**. v1 hand-seeds use pseudo-counts on histogram edges chosen so runtime bucketing reproduces intended modest/heavy/extreme ratios (mapping is not unique), plus a computed `0:` occurrence seed. Fighter transfers are occurrence-only 2-bin histograms. Mined from per-turn-player inventory-delta observations.
_Avoid_: bin-level-only asset (without histogram layer), per-unit aggregate weights

**Inference hull marginal prior**:
Un-normalized count distribution over real hull ids for **inference prior ship-build observation** mining, including actual freighter hull ids. Partitioned by **inference ship-limit band**; optional per-race count slices in the asset schema, with global pooled tables as default and sparse per-race rows for race-exclusive or strongly race-characteristic hulls. v1 hand-seeds global + overrides only; full race-stratified tables filled by mining later. Component conditionals do not cross race. Solver-only compression rows, such as the generic freighter combo, are derived from these real hull counts at catalog build and do not appear as synthetic hull ids in the asset.
_Avoid_: race-conditioned engine priors (v1 -- see fleet overlay #87)

**Inference ship-limit band**:
Coarse partition for **inference build prior** tables: whether ship-limit queue rules apply on the observation turn (`before_ship_limit` vs `after_ship_limit`). Derived from the same signal as `InferenceObservation.is_after_ship_limit` (game-total or per-player limit per `shiplimittype`). All prior families -- hull, component, aggregate -- split on this band in v1.
_Avoid_: turn band, early/mid/late game (for priors v1)

**Inference prior miner**:
Offline pipeline (#92, mine-stock family #398) driven by **inference prior mining pattern** config, upstream game discovery, and turn extraction; writes **inference build prior asset** count YAML and sibling **mine-stock prior** YAML, each with its own **inference prior contributing games** provenance. Incremental runs **merge in place** into `assets/analytics/scores/prior_weights_{category}.yaml` (add histogram/hull/component counts, append new game ids) and `assets/analytics/scores/mine_stock_{category}.yaml` (race x turn stock histograms). `--dry-run` emits discovery/mining report only. `--replay-mine-stock` extracts mine-stock from games already listed on the build-prior asset without mining new hull/aggregate observations. Extraction and accumulation live in Core under `api/analytics/military_score_inference/prior_mining/` (unit-tested, importable). A thin Typer CLI in `scripts/` (pattern: `run_inference_corpus.py`) configures file storage (`--storage-root`), invokes the miner, and writes output. For each newly discovered game: **`loadall`** via `PlanetsNuClient`, import through existing loadall archive parsing into storage, then extract from `TurnLoadService`; skip download when storage already has a complete finished-game turn set for that id. Shared inventory-delta helpers move from the inference corpus harness into Core as part of this work; ship-build validation uses starbase order + T+1 spec match only (not corpus inventory-diff ship detection).
_Avoid_: tests-only miner (regression harness pattern), BFF route for mining

**Inference prior ship-build observation**:
One counted ship build for **inference build prior** mining. On turn *T*, take a player-owned **starbase** with `isbuilding == true` and read its build order (`buildhullid`, `buildengineid`, `buildbeamid`, `buildtorpedoid`, `buildbeamcount`, `buildtorpcount`). On turn *T+1*, validate by a **new** ship (ship id absent on turn *T*) at that starbase's planet whose fitted spec **exactly matches** the order. Reject pre-existing ships that moved to the same coordinates with an identical spec. Excludes inventory-diff detection (trades, destruction noise) and unvalidated queued orders. Distinct from inference corpus inventory ground truth (#64).
_Avoid_: new ship diff, build queue snapshot alone, hull-only match

**Inference solution streaming**:
NDJSON wire protocol (**#71**, Phase 1H). The SPA opens **one multiplexed table stream** (`GET .../inference/table-stream`) for all scoreboard rows on the current shell scope; events carry an optional `playerId` tag (except `globalPause`). Emits whenever a **new** leftover-0 **inference explanation signature** is admitted to **inference merged top-K** -- within-tier enumeration and cross-tier ladder progress -- so the dashed-zero badge transitions to a solid count before top-K is full. Admission is incremental-only: the solver `on_solution` callback merges into held top-K; there is no post-solve re-merge. Each `solution` event carries the **full held top-K** for that row (ranked by **inference solution rank weight**); the consumer replaces local held state from the event (no client-side merge). Overshooting **ship-first near-solution** lists do not emit `solution` events; they ride on terminal `complete` (and persist replay) with `status` `mine_score_residual`. Follows the load-all progress stream pattern (Zod-owned events). Batch JSON remains for the inference corpus harness. On stream open, rows with valid **scores inference row persistence** are **replayed on the stream** as a single terminal `complete` event (with full held solutions embedded) -- not a full `solution` history -- and are not scheduled for new tier jobs. Rows without valid persistence are scheduled normally. **Stream disconnect** is detach-only for scores row shells (in-flight DAG work may finish and late-persist); when the closing stream still owns the scope, it clears **inference global pause** and releases the work pause held, as **Resume** does (a superseded stream leaves the newer stream's pause alone). Persisted terminal rows survive disconnect for later replay. A turn or perspective change also detaches: the old stream detaches its own rows when it ends. Cancel (disable build inference, explicit cancel or recompute) aborts in-flight work -- see **inference stream cancellation**.
_Avoid_: websocket inference, in-flight `solution` events for leftover overshoot

**Inference table stream**:
Single NDJSON connection for all scoreboard rows on one game / turn / **perspective** scope. The backend multiplexes per-row scheduler event queues onto one wire; the frontend demuxes on `playerId`. Chosen over parallel per-row HTTP connections so **inference global pause** can freeze all rows on one scope without juggling N client abort controllers. The build-inference column header hosts the global pause control. After singleton orchestrator migration (**#209**), the scores scheduler registers one process-wide **scope-outcome listener** and one dispatch gate on the one **compute orchestrator**, once per scheduler lifetime and never per stream; streams do not own an orchestrator instance. DAG submissions use that singleton. A disconnect detaches the stream's row shells without cancelling in-flight solve tokens and, when the closing stream still owns the scope, clears **inference global pause**, releasing gate-held work. That end runs on the scheduler's off-lock runner thread, posted by the connect `finally`, which may run during garbage collection on a thread holding any lock the end takes; a superseded stream's close leaves the newer stream's pause alone. Cancel / detach / persist / drain ownership: [ADR 0006](docs/adr/0006-table-stream-lifecycle-invariants.md).
_Avoid_: turn-level inference job queue in the SPA, per-stream orchestrator binding

**Inference global pause**:
User-initiated **soft** freeze of build inference for the current shell scope (game, turn, **perspective**) **while the inference table stream is connected**. **Pause** broadcasts `globalPause` on the open stream and blocks new `tier_solve` **compute step** dispatches via an orchestrator **dispatch gate** (while the adapter is paused, the gate holds every scores node whose current profile step is `tier_solve` in the ready queue; it does not check the band). The gate is the only place pause holds work: a row admitted or rescheduled while paused is accepted and submitted as usual, its dependency work (prior-turn fleet, Backfill earlier turns `materialize`, turn fetches) runs, and only its `tier_solve` waits behind the gate, as continuations do. **In-flight `tier_solve` pool work already running continues until the current tier step completes** and may still emit `solution` events. Rows already held in top-K stay visible with `paused` chrome. **Resume** clears pause and runs one dispatch pass, which releases every node the gate held. Background-band fleet warm and gap-fill `materialize` / fleet legs are not gated by inference pause. Open streams drive the table-level pause state via `globalPause` events (single source of truth with REST pause/resume); that one flag drives both the pause control and every incomplete row's paused chrome, so a row accepted or restarted while paused shows paused too. **Stream disconnect** of the stream that still owns the scope clears server-side global pause and releases held work the way **Resume** does (a superseded stream's close leaves the newer stream's pause alone; the stream end runs on the scheduler's off-lock runner thread, because the connect `finally` must never take a scheduler or orchestrator lock; its dispatch pass commits and submits pool steps there, and the inline steps it releases run on the orchestrator's background lane), and **detaches** row shells (does not cancel solve tokens or abort DAG nodes); reconnect may replay persisted terminals and re-adopt or reschedule remaining rows. A turn or perspective change does not cancel either: the new stream's scope claim clears global pause the way **Resume** does, so the steps the dispatch gate held dispatch at their standing band, and the old stream **detaches** its own rows when it ends. A change of **search effort level** ends the pause in the same way, because the SPA reopens the open scoreboard's stream.
_Avoid_: confusing global pause with stream cancellation, treating disconnect or a turn or perspective change as cancel, adapter-only submission gates that miss orchestrator-driven tier continuations

**Inference row run**:
Per-scoreboard-row ladder for one open **inference table stream** row: one `TierLadder` value holding `PolicyLadderState`, the optional accelerated-admission **inference stream orchestration**, and the scores epoch its content is computed for (`scores_epoch`, set by its **pending ladder rebuild**), replaced as a whole. Owned by the inference stream adapter (successor to **inference row scheduler**), keyed by `run_id` and linked to one `InferenceRowStreamSession` for wire events. Orchestrator `tier_solve` steps resolve the row run by `run_id` on the job wire; ladder progress stays in the adapter between **compute step** continuations on the same `scores@t,P` **analytic compute node**. A stream end detaches its rows. A row shell is kept `DETACHED` only while its ladder stamp names it, so a mid-ladder row can resume (late persist, and the same scores node execution and scores epoch continuing its ladder) or be handed over; any other row shell is retired; a run that takes the scope over continues the ladder through **ladder hand-over**; cancel drops the shell and the ladder stamp that names it ([ADR 0006](docs/adr/0006-table-stream-lifecycle-invariants.md)).
_Avoid_: storing ladder state only on serializable job wire, orchestrator-owned session/event queues

**Ladder hand-over**:
When a scores `tier_solve` wire build claims a scope's ladder for an **inference row run** while another run holds that ladder -- a reopened **inference table stream**'s run, or a stream's run at a hop a waiting **Backfill earlier turns** walk is solving in the background -- the unfinished ladder moves to the stamped run and continues from the same tier ([#632](https://github.com/SteveDraper/Planets-Console/issues/632)). It moves only while the prior stamp still serves the same scores node execution and scores epoch, and only when its ladder is not finished, and it carries the holder's **pending ladder rebuild** with it. A winner the serving stamp already names keeps its own ladder once a tier step has started it; any other winner that receives no hand-over -- a fresh run, a new node execution even at the same scores epoch, a run left behind by a moved scores epoch such as a **hull mask revision**, or a run whose earlier rebuild no tier step has taken -- gets a **pending ladder rebuild** instead ([#656](https://github.com/SteveDraper/Planets-Console/issues/656)). Either way every other `REGISTERED` or `DETACHED` run for the scope is retired at the stamp (the registry-internal RETIRE side, [ADR 0006](docs/adr/0006-table-stream-lifecycle-invariants.md) §4), so admit-created duplicates do not outlive a step boundary. The claim is one registry operation: choosing the run, the hand-over, the retire and the stamp happen under one hold of the registry lock, so a stream that registers its run while a wire build is choosing is never retired by that build and wins the scope's next claim. The run a claim stamps is the top of one ranking of the scope's runs, decided on read (`tier_row_run_registry._rank_scope_runs_locked`): the latest stream's run, then the run the serving stamp names, then the earliest background run (an export admit, a walk hop, or a connect admission that lost its scope). Stream ownership at registration decides which kind a run is. So a background run never displaces a stream's run or a stamped ladder, and a run that loses the ranking stays registered and wins a later claim once the runs above it leave. The new run's stream gets the held top-K of the turn its row shows, when the moved ladder has any, without an inference evidence announcement, so no fleet or scores epoch moves. Hand-over happens only at a wire build, between steps: a reopen during a running tier sees progress from the next tier boundary, and a reopen during the last tier gets its terminal through the scope-outcome orphan delivery.
_Avoid_: reattaching a `DETACHED` run to a reopened stream, restarting the ladder on reopen, "the newest registered run always wins"

**Pending ladder rebuild**:
A `LadderRebuild` recorded on an **inference row run** (`RowRun.pending_rebuild`): the hull mask user override from the mask snapshot a scores `tier_solve` wire build's ladder claim forms its scores epoch from, and that scores epoch ([#656](https://github.com/SteveDraper/Planets-Console/issues/656)). The claim writes it, under the registry lock, on a winner that receives no **ladder hand-over**, unless the serving stamp names it and no rebuild waits on it; a hand-over moves the holder's pending rebuild to the winner with the ladder, and a winner that has started its own ladder is left alone. The scores tier step takes and clears it (`take_pending_rebuild`, lock order `tier_lock` then registry lock) under the run's `tier_lock`, before the tier job's cancel and segment checks, and applies it before solving: the run gets a fresh `TierLadder` with no tier or segment solved, seeded under the claim's mask, with its **inference stream orchestration** (when the row has one) restarted, so the ladder solves under the mask its claim epoch names. The rebuilt ladder records that scores epoch (`TierLadder.scores_epoch`); a hand-over and the move to the next accelerated segment keep it, and an export serves a scheduler run's ladder only while its epoch is the export's (otherwise `in_progress` with nothing held). The ladder a row registers with is a placeholder the first claim always rebuilds; its scores epoch is None (never claimed). An open stream sees the rebuilt ladder from its next held-solutions update; no reset event is sent.
_Avoid_: rebuilding the ladder at claim time under the registry lock, resolving the mask at registration, resuming or handing over a ladder built from an old mask, a stream reset event for a rebuild

**Inference row scheduler**:
Thin stream adapter (**#200**) over the process-wide **compute orchestrator** for the active **inference table stream**. Retains scope guard, per-row **inference row run** registry, **inference global pause** dispatch gate, and stream event emission via orchestrator **scope-outcome listeners**; submits orchestrator `tier_solve` **compute step**s instead of draining a private worker queue. Terminal row persistence is owned by **`ScoresPersistencePolicy.persist`** and written only while the step's ladder claim is still the scope's current one (`TierRowPersistGuard`), not by adapter callbacks (fleet-aligned). One schedulable step = one full **inference search tier** for one scoreboard row. Cross-row tier-1-before-continuations fairness moves to the global orchestrator pool. Soft non-durable terminals **park** the DAG node (scores-owned wake); they do not hot-continue. The legacy private `threading.Thread` worker pool and `_work_queue` dequeue path are removed.
_Avoid_: frontend job queue, per-solve queue jobs, treating the adapter as the platform scheduling model, per-stream orchestrator instance

**Inference solve interrupt boundary**:
Where stream **cancel** (disable build inference, explicit abort) and **inference global pause** can take effect without losing tier progress. Disconnect and a turn or perspective change are **not** this boundary -- they detach shells and leave in-flight tokens alone. v1 (**#71**): cooperative checks at sub-step boundaries inside a tier job -- top-K no-good iterations, seed attempts, exact vs band passes -- plus `StopSearch()` in a CP-SAT callback when cancel fires mid-`Solve()`. OR-Tools CP-SAT cannot resume internal search state across `Solve()` calls; only complete solutions can warm-start the next pass via hints. **Known gap:** a single long first-feasible `Solve()` on a huge catalog may block cancel until that call returns. **Follow-on (if needed):** retry `UNKNOWN` sub-steps until feasible or cancelled (logical continuation; CP-SAT restarts internally each retry).
_Avoid_: routine short-solve slice loops (wastes search), assuming CP-SAT pause/resume, treating disconnect as cancel

**Inference solution count indicator**:
Per scoreboard row chrome replacing the binary green tick: an outlined badge showing **N** = the number of rows currently held in **inference merged top-K** (not cumulative discoveries above K). Exact is green; complete **mine-score residual** with **ship-first near-solution**s is the same badge in blue (probable build first; leftover is secondary -- tooltip / accessible name, not a second numeral on the cell). When that list mixes **mine-overshoot** and **ammo-top-up**, the tooltip/aria names the mix and still quotes rank-1 leftover. While search is in flight and **N = 0**, show a **dashed-border badge with 0** (same count-badge chrome, not a separate hourglass icon); in-progress search adds an animation affordance on the badge. When **N > 0**, use a solid border; **N** rises toward K then plateaus while eviction swaps membership. Red cross when the row completes with no exact explanation. Empty-list **mine-score residual** and **inference moderate residual** keep residual markers plus leftover numeral, not this badge. Global pause/resume is controlled from the column header only. Click on the badge (or row chrome when **N > 0**) opens the ranked modal.
_Avoid_: green tick, checkmark column, hexagon-plus-leftover as the primary glyph when a ship-first list exists, leftover size beside the blue N, split N or two badges per family

**Accelerated-start inference row** (SPA):
A scoreboard row whose host turn falls in an accelerated-start window may run multiple internal **inference accelerated segments** (accel window + reported host turn). v1 **#71** uses the same table-stream scheduler path as other rows; segments stay inside the row's inference path with no per-segment SPA time split (natural completion or implicit stream cancellation ends the row). Each segment is judged alone: a refused one is recorded, solving goes on, and a row shows only the status of its own host turn's segment, so it is an **uncharacterized roster** only when that segment is refused. While the row solves, it holds only that segment's solutions (`TierLadder.held_row_solve`), for its stream and its export alike: nothing before the segment starts, its live ladder while it solves, and its finished solve while another segment solves. The **inference solution detail modal** uses only the top-level row payload for the segment matching that scoreboard row; `diagnostics.accelerated_segments` is internal and appears in the Scores diagnostics panel, not in the modal.
_Avoid_: per-segment stream, segment-level halt (v1), accelerated modal sections

**Inference stream cancellation**:
Abort of in-flight build inference when build inference is disabled or an explicit cancel/recompute path runs, and when a game change stops a scoreboard step that belongs to an accepted **Backfill earlier turns** walk. A shell turn change or a perspective change does not abort those rows: the prior stream detaches, and a step already executing may finish and persist. A **fleet evidence generation** bump discards a scoreboard step for that player on a turn that is not the shell turn and has no live table stream: late persist is refused, and the step does not stamp the new generation. A game change that does not stop such a walk detaches the same way. There is no per-row halt control in the SPA; use **inference global pause** to freeze all rows while the stream stays open. **Cancel** (not disconnect) drops the scores row shell and the ladder stamp that names it, seals stream drain, cancels the session token, and aborts the orchestrator scope -- late persist must refuse. A scoreboard execution aborted by the orchestrator (a game change) is cancelled the same way through its ladder stamp: the run the stamp names for that execution is cancelled, a stamp of a newer execution is left alone, and a wire build for the aborted execution claims nothing. **Stream disconnect** does not cancel: a stream end detaches its rows. A row shell is kept `DETACHED` only while its ladder stamp names it, so a mid-ladder row can resume or be handed over; any other row shell is retired. Solve tokens stay live so a step in flight may finish and late-persist, and, when the closing stream still owns the scope, server-side **inference global pause** clears, releasing the work it held; **scores inference row persistence** retains completed rows for replay on reconnect. Rows without a valid persisted terminal state still recalculate from scratch after cancel or fresh schedule. A terminal wire `complete` with `status: stopped` may carry the last held top-K on the way out without persisting it. Distinct from failure (`no_exact_solution`, solver error), from natural completion (`exact` when final-catalog equalities pass), from soft **park**, and from **inference global pause** (all rows frozen on an open stream, resumable via the column header). Ownership matrix: [ADR 0006](docs/adr/0006-table-stream-lifecycle-invariants.md).
_Avoid_: per-row halt (removed from SPA), treating disconnect as cancel, treating a turn or perspective change as cancel, time_limited (as the primary SPA stop mechanism)

**Scores inference recompute**:
Explicit user action (control in the **Scores** build-inference column header, beside **inference global pause**) that forces a fresh **military score build inference** run for every scoreboard row on the current shell scope. Invokes `POST .../inference/recompute` on the BFF/Core path: clears **scores inference row persistence** for the current **inference host turn**, runs an **in-place full-table reschedule** on the open **inference table stream** while still paused, then clears **inference global pause** if active (even when the reschedule fails) -- not a client-side stream abort or `refreshInference()` token bump. Rows return to in-progress only via subsequent stream events. Distinct from mask-driven **in-place row reschedule** (one **Player**) and from automatic **scores inference row invalidation** on turn replace.
_Avoid_: `refreshInference()` stream teardown, recompute all as the only way to refresh after mask save, requiring resume before recompute

**Scores inference row invalidation**:
When a stored **scores inference row persistence** entry must be dropped or recomputed. v1 triggers: hull catalog mask save or reset for that **Player** (deletes that player's stored rows at every host turn and **perspective** of the game, inside the mask key hold and before the mask-file write, leaving host-turn documents and other players' rows alone; then one durable fleet evidence bump per affected **perspective** -- each **perspective** with swept rows, with a live scoreboard row of that **Player**, or the request **perspective** -- from its earliest such turn (live fleet rows do not lower it). Each bump makes that **perspective**'s fleet ledgers from its turn on no longer final and wakes the **Player**'s live fleet and scoreboard rows there from that turn on by **in-place row reschedule** -- cancel that row's tier jobs and enqueue fresh work without tearing down the stream or disturbing other rows. Every bump runs, and the first failure is raised after the last; the change also moves the player's scores epoch at every turn and **perspective** through the **hull mask revision**, so steps that ran across it are discarded and a persist claimed before it is refused); **turn document replace** at the shell **perspective** -- when **TurnInfo** is written to `games/{gameId}/{perspective}/turns/{T}`, delete that turn's inference row files and any leftover shared scores document at `.../turns/{T}/analytics/scores` and, when *T-1 >= 1*, the same pair at `.../turns/{T-1}/analytics/scores` (pair-aware: host turn *T* uses turns *T* and *T+1*; host turn *T-1* uses *T-1* and *T*), and the pair at *T+1* when stored board *T+1* depends on *T* (its omitted change columns are derived from *T*'s totals) or that lookup fails. Only such a widened write first bumps the fleet player epoch and the turn generation at *T* of every owner on boards *T* and *T+1*, so a stale admission-skip or fleet write on board *T+1* is refused. Hook on any turn `put`, not only first-time ensure. If the open **inference table stream** is for a host turn whose persistence was just cleared, **in-place full-table reschedule** -- cancel all tier jobs on that stream and enqueue every scoreboard row (no cache replay). Turn writes for other host turns only clear persistence; they do not disturb an unrelated open stream. **Fleet ledger persist** at `fleet@(host_turn - 1)` for one **Player** also invalidates that player's `scores@host_turn` row when `host_turn - 1` is that row's prior chain turn (never at an accelerated game's first reliable scoreboard turn; see **Fleet term**): the ledger save itself drops the stored row just before it writes the file, in the same generation-lock hold that bumps the **fleet term**, so stale in-flight `tier_solve` work is discarded and nothing that waits for that fleet closes on the old row. A failed drop fails the save. After the fleet node completes, **in-place row reschedule** on the open stream. Mask overrides remain game-global. The SPA does not call full-table `refreshInference()` on mask save. User-initiated **scores inference recompute** is the supported full-table refresh path.
_Avoid_: full-table refresh on mask save, host-turn-only invalidation when the score turn is replaced, invalidating all perspectives when one turn reloads, aborting the table stream on hull mask edit, leaving in-flight stream rows stale after turn replace on the same host turn

**Hull mask revision**:
An in-memory counter per (game, **Player**) that every hull catalog mask save or reset increments. `HullMaskOverrides`, the only owner of the stored mask override file, publishes it with the override as one frozen `HullMaskSnapshot`. A first read publishes revision 0 with the stored override. Readers take no lock and never replace a change's snapshot, so the revision never moves backwards. Reading the revision never loads the override. One instance lives on each service stack, which Core requests, the BFF, MCP and the process orchestrator share, so a change made through any of them is seen by all. Revisions reset with the process, as the in-memory ladders they guard do ([#656](https://github.com/SteveDraper/Planets-Console/issues/656)).
_Avoid_: reading or writing `inference_hull_catalog_masks` files outside `HullMaskOverrides`, treating the revision as durable

**Fleet term**:
The scores epoch's other term, beside the **hull mask revision**: for `scores@N`, the turn-scoped generation of that **Player**'s fleet ledger at `scores@N`'s prior chain turn, read and held through fleet's `held_turn_generation` (`api.analytics.scores.epoch._fleet_term_held`). The prior chain turn is `concepts.accelerated_scoreboard.prior_chain_turn`: `N-1`, or none at or below the accelerated ensure floor -- turn 1, and an accelerated game's first reliable scoreboard turn *N*, start their chains. A scope with no prior has fleet term 0 and holds nothing, so at that floor `fleet@(N-1)` activity moves neither `scores@N`'s epoch nor its ladder, and a `fleet@(N-1)` ledger save does not drop or reschedule the `scores@N` row. Reading the term reads the scope turn's settings through `TurnSettingsReader`; a turn that is not stored fails the reader (at dispatch, the scores node fails).
_Avoid_: `fleet@(N-1)` as scores@N's prior at the accelerated floor, a second "which turn is the prior" rule

**Pre-N cascade**:
In an accelerated game with first reliable scoreboard turn *N*, a **Player**'s fleet ledger at a backfill turn (`2..N-1`) can close from the stored row *N* (the `functional_backfill` branch), so it is stale once row *N* is overwritten or removed, though the evidence mark never moves. Every scores row mutation that removes or overwrites rows reports them (`RowsSuperseded`), and its dispatcher runs `InferenceInvalidationService.cascade_superseded` with no lock held, except for the row a final fleet ledger save drops, which is never row *N* (row *N* reads no fleet ledger): `evidence_bump.ledger_deletes_for` names, for each **Player** whose row *N* the report holds, every backfill turn, and `delete_player_ledgers` deletes those ledgers and bumps that **Player**'s fleet epoch and those turns' generations in one hold, so every fleet write built before it is refused. The fleet-age removal is notified after the hold, and the **Player**'s live fleet and scoreboard rows at those turns are woken (`wake`). A guarded persist cascades before it stamps or bumps the mark (a re-run does none of the three; see [ADR 0034](docs/adr/0034-backfill-walk-stamps-without-bumping.md)), and a hull mask change before its bumps, each on the background lane; a stored turn *N* or *N+1* and a **scores inference recompute** cascade in their invalidation phase and wake after root plans. A cascade failure is contained: the rest of the dispatcher still runs, then the first failure is raised. The short window and crash gap between the row write and the ledger delete, the epoch's abort of the **Player**'s in-flight fleet work at every turn, and up to about *N-3* serial chain invalidations per row-*N* supersede are accepted.
_Avoid_: lowering the evidence mark's `appliesFromTurn` to invalidate backfill ledgers, rewriting ledger provenance in place, excluding backfill turns that have their own row

**Inference host turn**:
The host turn whose activity is being explained. Scoreboard deltas are read from the **later** stored **TurnInfo** document (turn *N+1*); the **earlier** document (turn *N*) supplies inventory ground truth for complexity grading and Tier 2 checks.
_Avoid_: inference turn (ambiguous with shell **turn**)

**Inference corpus case**:
One scored test targeting one **Player** on one **inference host turn**, discovered when `games/{gameId}/{perspective}/turns/{N}` and `.../{N+1}` both exist. Default scope: the **Player** at that **perspective** slot (what that slot built on the host turn). Sparse and complete stores are both valid.
_Avoid_: scoreboard row test (too vague)

**Inference case complexity**:
An ordinal label (`minimal` through `adjunct`) for how hard a corpus case is to explain, derived from ground-truth inventory change between the paired turns for the case **Player** (ship builds, ammo and defenses, then adjunct effects such as trades and losses). **Adjunct** classification may require **multi-perspective ground truth** when an effect spans players (e.g. ship trades need every involved **perspective** stored). With sparse storage, classify from what the case **perspective** can see and treat missing cross-player views as unknown adjunct, not proven absence. Runners skip cases above `--max-complexity` with a recorded reason.
_Avoid_: turn band (unless explicitly mapped to complexity)

**Multi-perspective ground truth**:
Inventory truth for a corpus case assembled from one or more stored **TurnInfo** documents at the same host turn (and the following turn), merging visibility across **perspective** slots when adjunct or Tier 2 checks need events that no single slot sees alone.
_Avoid_: omniscient turn (informal)

**Inference corpus runner**:
Test-harness code (not shipped in the Core REST API package) that performs discovery, complexity grading, **catalog coverage**, case execution, and reporting. Two modes: **fixed corpus** (committed fixtures and manifest for CI) and **local corpus** (script `game_id` against a completed game in the **file backend** store). Invokes production inference via the **batch JSON** path (not the SPA NDJSON stream). **Orchestration-level** wall-clock caps (e.g. `--probe-time-limit-seconds`) stop the run between cases; per-case solver time limits remain on the batch path so CI and probes stay bounded after the SPA drops row time budgets. A run can solve its cases at a **search effort level** instead of under a time limit. Probe options should surface `time_limited` outcomes and support deeper diagnosis of slow sub-steps (per-case time override, timeout-case filters, extended single-case reruns).
_Avoid_: inference integration test (implementation name)

**Ground truth explanation**:
The feasible action multiset inferred from inventory change between the paired turns for the case **Player** (exact by construction when adjunct effects are absent or fully visible). Used for **Tier 2 compatibility check** and for **top-K ranking** checks against solver output.
_Avoid_: true build (implies uniqueness)

**Structure build counter** (`builtdefense`):
Per-turn defense-post build count on a planet or starbase turn snapshot (`builtdefense` field). Resets across turn boundaries. For planetary defense **ground truth explanation**, sum on prior-turn owned planets is the authoritative build signal for that host turn -- not positive `Δdefense` on continuously owned planets (any scored build appears there).
_Avoid_: builtdefense drain (pairwise delta -- not the primary signal)

**Planet capture defense transfer**:
Defense posts credited or debited when planet ownership changes between the prior and score snapshots of a host-turn pair. Gained planets contribute standing `defense` on the score turn; lost planets debit prior `defense`. Distinct from **structure build counter** builds on continuously owned planets.
_Avoid_: Δdefense on owner totals (masks capture)

**Defense post ground truth (net)**:
Planet or starbase defense-post contribution for one host-turn pair: sum of **structure build counter** totals on prior-owned bodies, plus capture gains, minus capture losses (same three-component rule on starbase fields). May be **negative** when losses exceed builds. **Ground truth explanation** records the net faithfully (no clamping). When any defense-post aggregate count is negative, the **inference corpus runner** skips catalog coverage, **inference top-K ranking check**, and Tier 1 with skip reason `negative_defense_gt_pending_solver` while `groundTruthAvailable` stays true. Solver support for negative defense-post counts is a follow-on.
_Avoid_: clamping net defense to zero in extraction; `out_of_search_space` for known-good negative GT

**Tier 2 compatibility check**:
Independent ship-level re-verification that the **ground truth explanation** is consistent with **multi-perspective ground truth** inventory (when enabled). Enabled by manifest `tier: 2` or CLI `--tier 2`. Runs after catalog coverage, before the solver. Contradiction yields outcome `failed` (not `ranking_miss`). Skipped when **ground truth explanation** is unavailable.
_Avoid_: solver compatibility (Tier 2 does not compare to top solution)

**Inference top-K ranking check**:
Whether the **ground truth explanation** appears among the solver's top *K* ranked solutions (default *K* = 3). A miss yields outcome `ranking_miss` -- constraints satisfied but ordering may be wrong. Distinct from Tier 1 `failed` and from **out of search space**. On miss, per-case JSON may include `groundTruthRank` (1-based index in the full held list, or null when the GT multiset appears in no returned solution) and `topK`.
_Avoid_: best solution match (implies rank 1 only)

**Hard ranking policy**:
Manifest `requireTopK: true` or CLI `--fail-on-ranking-miss`. A **ranking_miss** under hard policy fails the run (exit code 1) while keeping outcome `ranking_miss` -- not reclassified as `failed`. Complexity-based auto-harden (`heavy` and above) is deferred; only explicit manifest or CLI flags harden in v1.
_Avoid_: hard fail (ambiguous with Tier 1 failure)

**Inference corpus case skip (pending solver)**:
Corpus outcome `skipped_pending_solver` when **ground truth explanation** is available but must not be compared to the solver yet (e.g. negative **defense post ground truth (net)** before the catalog admits negative defense-post counts). Sets `skip_reason` (e.g. `negative_defense_gt_pending_solver`); does not run Tier 1; not `failed` or **out of search space**.
_Avoid_: `passed` with only a skip_reason (hides the bucket), clamping GT to force coverage

**Catalog coverage** (inference):
Whether the **ground truth explanation** can be expressed using the solver's candidate **action catalog** for that turn (aggregate actions and ship-build combos, within bounds). If not, the case is **out of search space** -- a distinct outcome from solver failure; the runner should not treat `no_exact_solution` as a solver regression on that row.
_Avoid_: infeasible (ambiguous with CP-SAT status)

**Out of search space**:
Corpus case outcome when **catalog coverage** fails: the inferencer's modeled action inventory is incomplete for this host turn (deferred effect families, missing hull combo tier, bucket cap too low, etc.). Report separately from `skipped` (complexity cap) and from Tier 1 `exact` / `no_exact_solution`.
_Avoid_: unsupported (too vague)

### Observability

**Request diagnostics**:
Optional per-request timing and value trees collected server-side when BFF routes are called with `includeDiagnostics=true`. Core and BFF code attach sections via a shared **Diagnostics** protocol; the response may include a serialized tree. Disabled by default on normal SPA traffic.
_Avoid_: logging, tracing, metrics (generic observability)

**Diagnostics buffer**:
BFF in-memory ring of recent **request diagnostics** from instrumented calls. Served to the **Diagnostics modal** via `GET /bff/diagnostics/recent`; cleared on process restart.
_Avoid_: log buffer, audit trail

### Game concepts

**Game concept**:
Host-aligned rules, geometry, or static catalogs the console computes or holds -- warp wells, flare points, planet-connection reachability, race-specific numeric traits. Lives in Core `concepts/`; may be exposed as concept HTTP routes and reused inside **turn analytics**. Do not embed race-specific `raceid` constants or per-race mechanics inside analytic modules (e.g. accelerated-start scoreboard helpers); use **`api.concepts.races`** instead.
_Avoid_: domain service, utility module

**Turn-scoped concept**:
A **game concept** evaluated against a specific **TurnInfo** (e.g. whether a map cell lies in a planet's warp well). Routes include game id, **perspective**, and turn.
_Avoid_: per-turn helper

**Global concept**:
A **game concept** that does not depend on loaded game state (e.g. flare-point offset tables keyed by warp speed). Exposed under Core `/v1/concepts/...` without a turn path.
_Avoid_: static lookup, catalog endpoint

**Race-specific game concept**:
Planets.nu mechanics that depend on **`raceid`** (Evil Empire free starbase fighters, Fascist-only hull rules, and similar). Consolidated in **`packages/api/api/concepts/races.py`** -- constants, helpers, and settings-aware formulas. **Turn analytics** and inference catalogs import from there; they do not define new race ids or race-only numbers locally. Game-wide defaults (homeworld starting inventory, accelerated-start scoreboard baselines) stay in the module that owns that cross-race behavior (`concepts/accelerated_scoreboard.py`), not in `races.py`.
_Avoid_: scattering `raceid == 8` in `analytics/`, duplicating race tables per feature

**Ship id census**:
One stored turn's compact ship id facts (`ShipIdCensus` in `concepts/ship_id_holds.py`): the hull and shown built turn of each live sighted ship id (killed ships excluded), plus each owner's scoreboard freighter and capital-ship totals from the rows that belong to the turn. The input a **ship id hold** scan reads, so it never decodes a whole turn twice.
_Avoid_: ship snapshot, turn index

**Ship id hold**:
An interval of turns on which a ship of known identity (hull, class, built turn) held a host ship id. Ship ids form one pool shared by all players and never change, so a ship holding id *S* first appeared after the last turn on which a different ship held *S*. Holds come from three sources (`ShipIdHolds` in `concepts/ship_id_holds.py`): a live **ship id census** sighting is a one-turn hold (sightings on unreliable accelerated turns and below the accelerated ensure floor are not read); order-free starting holds put a starting freighter of unknown owner on each id `1..K_min`, held from turn 1 to the minimum over roster slots of each slot's close; and an owner-known starting hold puts slot *p*'s starting freighter on id *p*, held to that slot's own close, only when the game passes the evidence-bounded starter gate (which needs stored turn 1). A slot's close is the last readable turn before its scoreboard freighter count first falls. Two holders are different ships when both hulls are known and differ, else both classes are known and differ, or both shown built turns differ.
_Avoid_: id reservation, id lock

**Ship id hold rule**:
The predicate (`id_hold_admits` in `fleet/id_bound_ingest.py`) that the fleet observation pool and **fleet count collapse** pair legality share: a fleet row may be the ship claiming id *S* unless a different ship held *S* on some turn from the row's `builtTurn` upper bound to *T-1*. A row with no upper bound is admitted, and so are the exempt rows: build placeholders made on the first reliable accelerated turn and every starting-inventory row. The claim's identity comes only from observation (a sighting's hull and shown built turn; an id-known survivor's known hull and its turn-*T* sighting's built turn).
_Avoid_: hold check, id filter

**Connections engine**:
The public entry for planet-pair reachability in one turn (`connection_engine.py` under `planet_connections/`). The **Connections** turn analytic calls `connection_routes_with_options`; spatial index, annuli, and flare BFS stay private to the package.
_Avoid_: planet_connections module (when meaning the engine entry only)

### Storage

**Logical store path**:
A slash-separated key into the single logical JSON tree (e.g. `games/628580/1/turns/111`). All services read and write via these paths through **StorageBackend**.
_Avoid_: key, URL path (when meaning the storage address)

**StorageBackend**:
The abstract protocol (`get`, `put`, `delete`, `list`) that hides whether data lives in memory or on disk. Services never reference concrete implementations.
_Avoid_: database, file store (when meaning the protocol itself)

**Breakpoint**:
A declared point in the path hierarchy where persistence writes a separate JSON document. Logical paths at or below a breakpoint share that document until a deeper breakpoint splits again.
_Avoid_: shard key, partition (without "breakpoint" context)

**Document** (storage):
The JSON value at one **breakpoint**. The file backend stores it as one file; the ephemeral backend keeps the same document map in memory. A longer breakpoint is its own document on both. Nested logical paths without a deeper breakpoint live inside the document.
_Avoid_: node, blob (when persistence boundary is meant)

**Ephemeral backend**:
The in-memory backend used for tests and dev; mutations do not survive process restart. It resolves **breakpoint** documents the same way as the **file backend**. An `initial` tree or `storage_asset_path` asset is a logical tree in the current layout: partitioned and stamped at the current **storage version** without running migrations. A seed that contains the `meta` namespace is rejected.
_Avoid_: temporary storage (ambiguous with session state)

**File backend**:
The durable **StorageBackend** that persists **documents** at **breakpoint** paths under a configured storage root. Local dev uses this; tests and CI default to **ephemeral backend**.
_Avoid_: persistent mode, disk backend (use backend id `file`)

**Breakpoint registry**:
The code-defined list of path patterns that declares where JSON documents begin. Kept in sync with service key conventions; not loaded from external config.
_Avoid_: storage schema file, boundaries YAML

**Registered path**:
A logical store path that matches at least one breakpoint pattern (longest matching prefix wins). Only registered paths may be read or written; unregistered paths fail fast on every backend.
_Avoid_: valid key (too generic)

**Storage version**:
The version of one data directory, stored once for that directory at `meta/storage-version`. The current version is the highest migration step registered on the format used to open the directory, or 0 when that format registers no steps (an unversioned directory is already current). An empty directory is stamped with the current version. A directory at an older supported version is brought forward when the store opens. A directory older than the minimum still supported is unreadable. Documents written into the directory outside the app after the stamp are unsupported. The generic store API does not read, list, or write this namespace (`ValidationError`); migrations write the stamp through the document store.
_Avoid_: per-row schema version, persistence_version (row content)

**V1 breakpoint patterns**:
- `games/*/info` -- **GameInfo** document
- `games/*/backfill-earlier-turns` -- one **Backfill earlier turns** record per game (absent record reads as off)
- `games/*/search-effort-level` -- one **search effort level** record per game (absent record reads as Balanced)
- `games/*/*/turns/*` -- **TurnInfo** document per **perspective** and turn
- `games/*/analytics/*` -- game-global **analytic persistence** document per analytic id
- `games/*/*/analytics/*` -- per-**perspective** **analytic persistence** document per analytic id (nested keys such as `evidence` live inside the document)
- `games/*/*/analytics/fleet-evidence/*` -- **fleet evidence generation** mark for one player
- `games/*/*/turns/*/analytics/*` -- per-turn **analytic persistence** document per analytic id (separate from the **TurnInfo** snapshot at the same turn path)
- `games/*/*/turns/*/analytics/fleet/*` -- one **fleet ledger persistence** document per player
- `games/*/*/turns/*/analytics/scores/inference_rows/*` -- one **scores inference row persistence** document per player
- `credentials/accounts/*` -- account record for one login name (**account API key** and future account fields); one **document** per name
- `league-teams/*` -- one league team directory document per team id
- `meta/storage-version` -- the directory's **storage version**

**Analytic persistence**:
Server-side cached output for a **turn analytic** that must not recompute on every request. Three tiers under the `analytics/` namespace (see [ADR 0002](docs/adr/0002-analytic-persistence.md)): **game-global** `games/{gameId}/analytics/{analytic_id}` (e.g. **Scores** hull catalog mask overrides, **homeworld locator state (game-global)**); **perspective supplement** `games/{gameId}/{perspective}/analytics/{analytic_id}/...`; **turn-scoped supplement** `games/{gameId}/{perspective}/turns/{turn}/analytics/{analytic_id}` (one JSON document per shell turn and **perspective**, distinct from the **TurnInfo** file at `.../turns/{turn}` -- e.g. **Scores inference row persistence**, **fleet ledger persistence**, **homeworld evidence aggregate**). **Homeworld locator** uses game-global state plus turn-scoped evidence aggregates; the **homeworld candidate view** is materialized for serve.
_Avoid_: analytic cache at game root, `{gameId}/homeworld-locator`, nesting computed cache inside **TurnInfo** documents, treating homeworld evidence as a single non-turn perspective blob

**Scores inference row persistence**:
Server-side terminal **military score build inference** result for one scoreboard row, keyed by game, shell **perspective**, **inference host turn**, and target **Player** (`playerId`). Stored at logical path `games/{gameId}/{perspective}/turns/{turn}/analytics/scores/inference_rows/{playerId}`, one document per player. A shared `.../analytics/scores` document that still holds an `inference_rows` map is split into those documents when the data directory opens, then removed when nothing else remains. Durable payload is the functional row: status, summary, solutions, `placeholders`, **lattice signature**s, leftover as **unknown-loss leftover** (point or bound), exact-set **departure pin** record ids (`departurePins`), and **host turn functional targets** -- enough to render the **Scores** table row and **inference solution detail modal** without reopening the scheduler. **Mine-score residual** may persist non-empty **ship-first near-solution**s (`solutionCount` = list length) plus leftover; empty list stays placeholders only. Solver **diagnostics** (including full action catalogs / ship-build combo lists and band residual) are wire and in-memory only and are not written to storage. A legacy stored row is upgraded on each read, in memory only; a read never writes it back. Functional persist: **`exact`**, **`no_exact_solution`**, **`moderate_residual`**, **`mine_score_residual`**, **`uncharacterized_roster`**. Fallback-complete (closes fleet turn evidence): **inference admission skip** statuses plus `invalid_problem` / `solver_error`; also `stopped` / `time_limited`. Not written for `fetch_error` or in-progress / `paused` rows. See [Inference product-status persist and stream contract](https://github.com/SteveDraper/Planets-Console/issues/360). After orchestrator migration (**#200**), terminal `tier_solve` writes go through **`ScoresPersistencePolicy.persist`** (same pattern as fleet ledger persist); the inference stream adapter node-complete listener emits wire events only. Dropped on **scores inference row invalidation**; a hull catalog mask change drops every row of that player in the game. Distinct from game-global hull catalog mask overrides at `games/{gameId}/analytics/scores/inference_hull_catalog_masks/{playerId}`.
_Avoid_: SPA-only inference cache, duplicating turn in the in-document key when the breakpoint already scopes by turn, persisting cancellation or transient error outcomes, adapter-owned terminal persist callbacks (legacy pre-#200), persisting full action catalogs or other solver diagnostics on disk, stuffing placeholders into `solutions[]`, encoding an **unknown-loss bound** as `unexplainedMilitaryDelta2x`

**Shallow store read**:
A read that returns only the **immediate child segment names** at a logical store path (e.g. game ids under `games`), not nested values. Used to enumerate stored games without loading full documents.
_Avoid_: directory listing, prefix scan

**Store root path** (`""`):
`list("")` returns top-level logical segments, including `meta`. `get`, `put`, and `delete` on the root path are rejected. All **StorageBackend** implementations must behave the same way. The generic store service omits `meta` from a shallow root listing.
_Avoid_: whole-store read (no aggregate root document)

**Backend conformance**:
Shared parametrized tests exercise the same **StorageBackend** contract against every implementation. Backend-specific tests cover only implementation details (deep copy, atomic write, prune, layout).
_Avoid_: duplicate test modules per backend (for shared semantics)

**Startup seed** (`include_dummy_data`):
When true, seed sample paths only if each target path is missing. Never overwrite existing documents. Same behavior for ephemeral and file backends.
_Avoid_: force seed, reset on boot

## Flagged ambiguities

**Officer Homeworld vs homeworld planet**:
- **Officer Homeworld** -- planets.nu account / campaign metagame; not a turn-map object.
- **Homeworld planet** -- the in-game starting planet for a **Player** slot; what the **homeworld locator** finds.

Use **homeworld planet** in Console prose and UI for map inference. Do not say "homeworld" alone when Officer Homeworld could be misread.

**Player vs perspective vs viewpoint vs homeworld owner**:
- **Player** -- the domain entity (name, race, scores) inside **GameInfo** / **TurnInfo**.
- **Perspective** -- the **slot number** used in paths and Core routes (`…/3/turns/111`) for whose **TurnInfo** is stored/read (`1`..`11` for participants, `0` for spectator).
- **Viewpoint** -- which **Player** the shell is showing, resolved to a perspective.
- **Homeworld owner** -- which **Player**/slot a **homeworld candidate** or **homeworld sector** is attributed to (whose HW it is). Same slot id space as **perspective**, different meaning.

Use **perspective** in storage paths and API path segments; use **viewpoint** in UI copy for shell context; use **homeworld owner** (not "perspective") in homeworld-locator prose for attribution; use **Player** when referring to model fields or upstream payload entities. Do not say "player 3" when you mean perspective slot 3 unless the prose explicitly ties slot to the `Player` record.

**Visibility analytic vs Fleet player visibility**:
- **Visibility analytic** -- map **map region overlay**s for sensor / ship-detection coverage from the **viewpoint**.
- **Fleet player visibility** -- which **Player**s' fleet rows and map markers are enabled in the fleet analytic UI.

Do not shorten either to "visibility" alone in tickets or UI copy when both could apply.

**Nebula visibility vs some help text**:
For Console **Visibility analytic** geometry, nebula modulation for planet visibility matches ship visibility (\(V(P)\) at the target), plus **Nebula Scanner** 100 ly islands. Some Planets.nu help text describes ordinary sensor/bioscan as failing on nebular planets; that wording must not drive a separate boolean punch-out for Sensor Sweep coverage in this product.

## Example dialogue

**Dev:** I'm wiring a new map analytic. What scope does it need?  
**Expert:** A **turn analytic** -- game id, turn, and **perspective** from **shell context**. The SPA must wait for **turn ensure** so **TurnInfo** is in storage before any analytic GET runs.

**Dev:** The header says viewpoint "Alice" but storage path uses `3`. Which is which?  
**Expert:** **Viewpoint** is the player name shown in the UI. **Perspective** is her slot (`3`, or `0` for spectator). Core routes and storage paths always use the slot; the shell resolves name ↔ slot from **GameInfo** after refresh, inside **viewpoint eligibility**.

**Dev:** Where does turn 111 for game 628580 live on disk?  
**Expert:** Logical path `games/628580/1/turns/111` -- a **breakpoint** match -- so one JSON **document** with the whole **TurnInfo**. Settings under `games/628580/info/settings` share the same file as `games/628580/info` because there is no deeper breakpoint.

**Dev:** Should warp-well math live in the BFF or a new analytic module?  
**Expert:** In Core as a **game concept** (`api.concepts.warp_well`). **Normal** well cells ship on **base-map** nodes as `normalWellCells`; **hyperjump** stays on turn-scoped concept routes. The SPA renders server cells only -- no duplicate geometry in TypeScript. **Connections** uses the same module's reachability helpers.

**Dev:** Military score inference needs Evil Empire free fighter counts. Where do those live?  
**Expert:** In **`api.concepts.races`** as a **race-specific game concept** -- `raceid`, base free-fighter count, and `freestarbasefighters5adjustment` from settings. The inference action catalog imports the helper; it does not define Evil Empire constants beside accelerated-start or scoring code.

**Dev:** Can the frontend call `GET /api/v1/games/.../analytics/connections` directly?  
**Expert:** No. The SPA talks only to the **BFF**. Core owns **turn analytics**; the shell never bypasses that layer.

**Dev:** Game info lists a Player with `id: 42`. Is that perspective 42?  
**Expert:** No. **Player** ids come from the planets.nu payload. **Perspective** is the slot index (`1`..`11`, or `0` for spectator) in path segments like `games/628580/3/turns/111`. Match name to slot via **GameInfo** player order, not via `Player.id`.

**Dev:** Turn ensure failed -- where should the message go?  
**Expert:** The **shell error bar**, not inline on the header control. Include which BFF endpoint failed so it is actionable.

**Dev:** Why does the map stay on the old turn for a moment when I step turns?  
**Expert:** **Map display retention** -- the SPA keeps the last displayable **combined map** mounted during reload so React Flow preserves zoom and pan. It clears on game or **perspective** change, not on turn step within the same viewpoint.

**Dev:** After a browser refresh, am I still logged in?  
**Expert:** If a last login name was remembered, **silent login restore** runs a **credential probe**. On success the name is in **session credentials** (no password) and unfinished games may **game info refresh**. On probe failure the login modal opens for **login exchange**.

**Dev:** Where is my Planets.nu API key stored?  
**Expert:** In the **`credentials/accounts/{name}`** account **document**, under **machine-bound obfuscation**. **Log out** clears the remembered name; optional **account API key drop** deletes the stored key on this server. Auth failure triggers **account API key invalidation** (same key deletion) and opens the modal.

**Dev:** I need shaded sensor coverage on the map for the viewpoint. Is that Stellar Cartography?  
**Expert:** No. That's the **Visibility analytic** -- it emits **map region overlay**s (hybrid disks plus nebula patches) for each **visibility region kind**. Cartography is hazards and geography; **Fleet player visibility** only toggles which players' fleets show.

**Dev:** Turn 6 Fed inference still loves Mark 8 padding even though the warship row's best fit is a beam-only Brynhild. Isn't Mark 8 in the belief set?  
**Expert:** It's in the **inference fleet launcher belief set** (admission union over option sets), so early tiers can still materialize it. **Inference fleet launcher belief mass** is near zero because softmax is dominated by the Brynhild option set, so **inference torp misalignment penalty** stays ~full. Don't conflate membership with mass.

**Dev:** Scoreboard made four id-bound placeholders, the solve failed, and we still saw all four ships -- why does the ledger show eight **active** rows?  
**Expert:** `#120` correctly refused option-set match on empty sets, so sightings created new known rows beside the placeholders. **Fleet count collapse** then absorbs surplus unobserved unknowns onto id-known same-class survivors (`merged` disposition, `count_collapse` events). That is not **fleet count discrepancy** -- discrepancy is only if collapse cannot restore the per-class cap (#122).

