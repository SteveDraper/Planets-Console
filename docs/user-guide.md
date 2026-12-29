# Planets Console -- user guide

This guide describes the Planets Console web UI as you use it in the browser. Replace the placeholder image paths under [`docs/images/user-guide/`](images/user-guide/) with real screenshots when you capture them.

## Overall layout

The app is a single page with three main regions:

1. **Header** -- top bar: login, game, turn, viewpoint, view mode (tabular or map), and map scale.
2. **Analytics** -- left sidebar: toggles for which analytics are active.
3. **Main area** -- the rest of the window: tables in tabular mode, or the interactive map in map mode.

![Full window: header, analytics bar, and main area](images/user-guide/01-overall-layout.png)

*Screenshot placeholder: full desktop window showing all three regions.*

Below the header, a **shell error bar** may appear when something goes wrong (for example, failed network calls). It lists dismissible messages in a red strip.

![Shell error bar with a sample message](images/user-guide/02-shell-error-bar.png)

*Screenshot placeholder: error bar visible with at least one message and the dismiss control.*

---

## Header

### Login identity

Your **login** is the planets.nu account name used when the app loads game data. It appears as **Login:** next to a small refresh icon.

- Click the refresh icon or use the login flow it opens to **change login**. A modal asks for **Name** and **Password**.
- The password is kept in session memory only (not stored on disk). The **name** may be remembered locally for convenience; passwords are never persisted.
- Until you set a login name, turn data for analytics may not load (the main area will say so).

![Header login label and change-login control](images/user-guide/03-header-login.png)

*Screenshot placeholder: header strip showing Login line and icon.*

### Game

**Game** opens a dropdown listing games available from storage, plus a way to add a game by **id**.

- Pick a game from the list to **load** that game’s info (latest turn and perspectives) from planets.nu.
- Use **Add game (id only)** to enter an id and add it; choosing a game refreshes stored game info.
- While a refresh is in progress, the control may show **Refreshing…**

![Game selector open with list and add-by-id section](images/user-guide/04-header-game.png)

*Screenshot placeholder: game dropdown expanded.*

### Turn

**Turn** is the game year you are analyzing. After game info is loaded, you get a numeric control with down/up steppers and an editable field.

- Valid range is **1** through the latest turn reported for that game.
- Type a number and press **Enter** or blur the field to apply.

![Turn stepper and numeric field](images/user-guide/05-header-turn.png)

*Screenshot placeholder: turn control with arrows and input.*

### Viewpoint

**Viewpoint** is which player’s perspective (slot) the data uses -- for example, which empire’s fog-of-war or ownership view applies.

- After perspectives exist, a dropdown lists player names.
- For games that are **not** finished, only your own slot may be selectable; others can appear greyed/disabled.
- For **finished** games, you can usually switch viewpoint freely.

![Viewpoint dropdown](images/user-guide/06-header-viewpoint.png)

*Screenshot placeholder: viewpoint select with multiple names.*

### View mode and scale

On the **right** of the header:

- **Tabular** / **Map** switches how the main area shows results: stacked tables vs the map.
- **Scale** is a slider that adjusts **map zoom** (logarithmic, same idea as the mouse wheel). It is **disabled in tabular mode** and dimmed.
- A **percentage** next to the slider shows the current zoom (100% = 1x).

![Tabular/Map toggle and Scale slider with percent](images/user-guide/07-header-mode-scale.png)

*Screenshot placeholder: right side of header in map mode with scale active.*

---

## Analytics sidebar

The left column is titled **Analytics**. Each row is one analytic with a **checkbox** and its display name. The enable checkbox uses the same styling on every row.

- Check an analytic to **include** it in the current view (tabular tables or map layers, depending on mode).
- When an analytic has extra controls (filters, a legend, layer toggles), they sit in a **chevron** pane on that row. The pane opens only while the analytic is enabled.
- Analytics that **do not support** the current mode stay visible but look **greyed out**; their checkboxes are disabled until you switch mode.
- When the sidebar is taller than the space beside the main area, scrolling with the pointer over the sidebar moves only the sidebar. The map or tables stay on screen. The mouse wheel over the map still zooms the map.
- The **base map** layer (planet positions as nodes) is **not** listed here; in **map** mode it is still fetched and combined automatically with whatever map-capable analytics you enable (see below).
- Which analytics are enabled, and **Stellar Cartography** layer toggles when that analytic is used, are **remembered in the browser** and restored when you reload the page. **Minefields** type enablement, color policy, and stance colors persist the same way.
- **Connections** is a separate **selectable** analytic: it adds **travel reachability** edges between planets. Enable its checkbox to load those edges; see [Connections analytic](#connections-analytic-map-mode).
- **Stellar Cartography** is a **map-only** selectable analytic: it draws hazard overlays and wormhole links on the starmap. See [Stellar Cartography analytic](#stellar-cartography-analytic-map-mode).
- **Minefields** is a **map-only** selectable analytic: it paints known minefields from the current turn. See [Minefields analytic](#minefields-analytic-map-mode).

![Analytics list with some enabled and one greyed for current mode](images/user-guide/08-analytics-bar.png)

*Screenshot placeholder: sidebar with multiple analytics, mixed enabled/greyed.*

While the list of analytics is loading from the server, the main area may show **Loading analytics…**

### Connections analytic (map mode)

**Connections** shows **one-turn** ship reachability between planets (warp wells, optional **flare** tricks) for the current game, turn, and viewpoint.

- **Enable** it with the **Connections** checkbox in the sidebar (map mode only in practice; tabular support may be a placeholder).
- When enabled, use the **chevron** to open **Flares**, **Depth**, **Warp** (1--9), and **Gravitonic movement** (doubles effective range in the model).
  - **Do not show flares** -- only **direct** warp-well links; pairs reachable **only** via a flare **do not** appear.
  - **Show flares** -- direct links (solid gray) **plus** flare-only links where applicable (**dashed yellow**).
  - **Show only flares** -- only flare-assisted pairs.
- **Flares** stays on the last choice after a page refresh. **Depth**, **Warp**, and **Gravitonic movement** reset when you refresh.

Technical detail, API query parameters, and merge rules live in [design-connections-analytic.md](design-connections-analytic.md).

### Stellar Cartography analytic (map mode)

**Stellar Cartography** overlays NuHost cartography features on the map: debris disk borders, nebulae, ion storms, star clusters, black holes, and wormholes. It supports **map mode only**; in tabular mode the tile appears **greyed out** like other map-only analytics.

- **Enable** it with the **Stellar Cartography** checkbox in the sidebar.
- When enabled, use the **chevron** on the row to expand **layer controls**.
- A layer control appears only when that feature is **enabled in the game settings** for the loaded game (for example, no **Wormholes** row when the game has no wormholes configured).
- When you first see a layer control, it defaults to **on**. Layer choices persist across reloads.

**Layer controls**

| Control | What it shows on the map |
|---------|--------------------------|
| **Debris disk borders** | Red **outline** circles around debris-disk seed planets (radius in ly). **Planetoids** inside debris disks stay on the base map as ordinary planet dots; this layer is the towing / minefield context ring only. |
| **Star clusters** | Orange radiation halos (one circle per cluster body). |
| **Nebulae** | Indigo cloud fills with a visible outer boundary. |
| **Ion storms** | Colored storm regions by danger class, with a **movement arrow** from each storm center showing drift direction and speed. If the game allows ion storms but **none exist on this turn**, the checkbox is **greyed out** with a hint (*No ion storms on this turn*). |
| **Black holes** | Dark lethal core plus a purple ergosphere band. |
| **Wormholes** | Three-way mode (**Off** / **On hover** / **Always**; default **Always**). See [Wormholes on the map](#wormholes-on-the-map) below. |

Overlays are drawn **at every zoom level**, below planet dots and above the coordinate grid. **Connections** travel edges, when enabled, stay visually stronger than cartography lines.

**Hover and tooltips**

Move the pointer over open map space (not directly over a planet label) to see a **stacked tooltip** near the cursor. It lists **every enabled cartography feature** at that map cell, for example nebula name, ion storm class and voltage at the cell, star cluster name and radiation, or black hole status (*Lethal* in the core, *Max warp* in the ergosphere band). The same map cell indices appear in the **coordinate readout** at the bottom-left of the map.

While a **planet hover or pinned label** is active, cartography tooltips are suppressed so planet info stays readable.

Technical detail, layer gates, and API contracts live in [design-stellar-cartography-analytic.md](design-stellar-cartography-analytic.md) and [design-stellar-cartography-map-rendering.md](design-stellar-cartography-map-rendering.md).

### Minefields analytic (map mode)

**Minefields** paints **known minefields** from the current viewpoint turn: last-known disks the host already listed, including stale intel (`infoturn` older than the shell turn). It is **map-only**; in tabular mode the tile is **greyed out**. Games with **No Minefields** (`nominefields`) grey the tile with *This game has no minefields*. A game that hides other players' fields (`minefieldsvisible` off) still shows whatever is on this RST -- often stale.

- **Enable** it with the **Minefields** checkbox in the sidebar.
- Use the **chevron** to expand per-type controls. **Normal** and **web** mines can be toggled independently (both on by default).
- **Color** policy per type: **Owner** (shared per-player palette, ignoring the global player-color mode) or **Stance** (your fields plus inbound Safe Passage vs everyone else). Web defaults to stance (purple pair); normal defaults to owner. Stance colors are editable when that policy is selected.

Overlaps mix with a commutative lighter blend. Concentric rings show size **before** this turn's decay (solid) and **after** (dashed). Stale fields keep full-strength outlines but dimmer fills. Hover lists **every** overlapping enabled-type field under the pointer (smallest first), with type, owner, units, radii, last-updated turn, and friendly code when known.

Technical detail: [design-minefields-analytic.md](design-minefields-analytic.md). Paint channel: [ADR 0030](adr/0030-minefield-map-pane.md).

---

## Main area -- tabular mode

With **Tabular** selected, the main area shows **one section per enabled analytic**. Each section has a title (**Analytic:** and the id) and a data table.

- If **no** analytic is enabled, you are prompted to enable at least one in the left bar.
- If game scope is incomplete (no game, turn, or viewpoint), you see a short message instead of tables.
- After scope is set, tables load from the server; pending and error states are shown inline per section.

**Scores** includes an **Include build inference** checkbox under the analytic tile. When that option is on, the scoreboard gains a **Build inference** column:

- A solid green count is a ranked exact explanation; click it to open the existing detail surface.
- A solid blue count is a ranked ship-first near-solution list on a mine-score leftover row. The count is the number of held explanations; leftover size is in the tooltip (named as a mix when both mine leftover and ammo top-up appear). Click it for the same detail surface.
- A muted dash means the row was skipped (for example the viewpoint owner, a dead player, or inbound Full Alliance). Hover for the reason; there is no detail modal.
- Amber leftover vs violet leftover markers distinguish moderate military leftover from empty-list mine-score leftover; leftover size is the unexplained military points. Click either to open the existing detail surface.
- A red X means no exact explanation after a search that was meant to finish (`no_exact_solution`) or a solver/problem failure. Click it for the same detail surface (placeholders and leftover can appear there).
- In **Stealth Mode** the Scores table still shows planet counts, but **Include build inference** is greyed out because the military column is unpublished.

![Stacked analytic table tiles](images/user-guide/09-tabular-mode.png)

*Screenshot placeholder: two or more table sections stacked.*

---

## Main area -- map mode

With **Map** selected, the main area shows an interactive **graph map** (React Flow): **planets as nodes**. Optional layers come from enabled map analytics: **Connections** adds **travel edges** between planets; **Stellar Cartography** adds hazard overlays and wormhole links; **Minefields** paints known minefield disks (see the [Analytics sidebar](#analytics-sidebar)).

### Pan and zoom

- **Drag** on the background to pan.
- **Scroll** (or pinch on a trackpad) to zoom. Zoom is clamped between rough **20%** and **4000%** of base scale.
- The header **Scale** slider stays in sync with the same zoom as the wheel.

![Map with planets and edges, fit to window](images/user-guide/10-map-overview.png)

*Screenshot placeholder: map view with many nodes and edges.*

### Combining analytics

Map layers combine the **base map** (planet nodes from the current turn) with every **enabled** analytic that supports the map:

- **Connections** adds **edges** between planet nodes using the same ids as the base map.
- **Stellar Cartography** adds SVG overlays (nebulae, storms, clusters, black holes, debris disk borders) plus **wormhole** edges and endpoint markers. You can turn individual cartography layers off in the sidebar without disabling the whole analytic.
- **Minefields** adds owner/stance-colored disks with pre- and post-decay rings. You can hide normal or web types, or switch color policy, without disabling the whole analytic.

If no map-capable analytic is enabled **and** the app cannot build a base map, you may see a message explaining that. The base planet map still loads when only Stellar Cartography or Connections is enabled.

### Wormholes on the map

When **Stellar Cartography** is enabled and **Wormholes** is not **Off**:

- A **known** wormhole draws a sky-blue line between its entrance and exit. **Bidirectional** pairs share one line; **one-way** wormholes show an **arrowhead** at the exit end.
- An **unknown** target (entrance not yet linked in your data) shows as a **sky-blue dot** at the entrance only -- no line.
- **Always** -- all known wormhole lines are visible.
- **On hover** -- a wormhole line appears when the pointer is near either end of that wormhole (including the entrance dot for unknown targets).
- **Hover** a wormhole line or entrance dot for a short label (destination coordinates, stability, *unexplored*, or one-way *exit* / *entry* wording).
- **Click** a wormhole line (toward the end you mean) or a known entrance dot to **recenter the map** on the other end while **keeping the current zoom**.

Wormhole display mode persists across reloads like the other Stellar Cartography controls.

### Loading states

- Initial load may show **Loading map…**
- If you add another map analytic, a short message **Loading additional map data…** can appear after a brief delay so quick updates do not flash.

### Coordinate grid and warp wells

The map can draw two kinds of **grid lines** aligned to map coordinates (the same integer lines you see in the corner readout when you move the pointer).

- **Warp well grid** -- When you zoom in past a **moderate** level (about **500%** on the header scale, or higher), each planet that is **not** in a **debris disk** shows a grid for its **normal warp well**: every map cell whose **center** lies within **Euclidean distance 3** of the planet’s map cell. Those lines use a **solid** gray so they stay visible.
- **Full background grid** -- When you zoom in **further** (about **1500%** or higher), a **coordinate grid** is drawn across the whole map. It uses the **same** line positions but is drawn **fainter** (30% opacity) so it does not overpower the warp well lines where they overlap.

**Hyperjump** wells are defined in code for distance checks but are **not** drawn on the map today.

For exact rules, thresholds, and file locations, see [Warp wells on the map](design-warp-wells-map.md).

### Coordinate readout

The **bottom-left** corner of the map shows the pointer position in **map coordinates** (`x`, `y`) and the current **zoom**. Values update as you move the mouse over the map and match the cell used for Stellar Cartography hover sampling.

### Planet labels and hover

Planet **dots** sit on the grid; **labels** (and optional detail) follow settings in **Map options** (see below). Moving the pointer near a planet can reveal or emphasize label content depending on implementation. Planet hover takes priority over Stellar Cartography tooltips.

![Map with planet labels visible](images/user-guide/11-map-labels.png)

*Screenshot placeholder: zoomed area showing labels near planets.*

---

## Map options (bottom sheet)

In map mode, a **Map options** panel slides up from the **bottom-right**. A small **tab** on the lower edge opens it; when open, you can hide it again.

Inside **Map options**, **Planet info** controls how planet labels behave:

- **Planet id**, **Planet name**, **Coordinates** -- toggles for what to include.
- **Detail level** -- **None**, **Low**, **Medium**, or **Debug** (increasing amounts of detail on the label).

![Map options panel open over the map](images/user-guide/12-map-options.png)

*Screenshot placeholder: bottom sheet open showing Planet info controls.*

---

## Login modal

Opening the login flow shows a centered dialog: **Log in to planets.nu**, fields for **Name** and **Password**, **Cancel**, and **Log in**.

- **Escape** closes the dialog (focus returns sensibly to the control that opened it).
- Validation errors appear under the form if submission fails (for example, empty name).

![Login modal centered on dark backdrop](images/user-guide/13-login-modal.png)

*Screenshot placeholder: modal with fields and buttons.*

---

## Settings

Open the header menu (the three dots at the right end of the header) and choose **Settings...**. The dialog has three sections: **Display Options**, **Inference** and **Player Colors**.

The two **Inference** settings are saved on the server, one choice per game. Every viewpoint of that game shares them, and they are kept when the server restarts. Select a game first; without one they are disabled.

- **Backfill earlier turns** also computes the fleet ledgers and scoreboard inference of the turns before the one you are viewing.
- **Search effort** sets how much effort the scoreboard spends searching for explanations of each row: **Fast**, **Balanced** (the default) or **Thorough**.

A higher search effort level waits longer and explains more rows. It does not make the top explanation more likely to be right.

A change of level is saved at once and applies to the scoreboard you have open:

- **Raising** the level searches again the saved rows whose search was cut short at a lower level. Each keeps its saved result until the new one is ready. Rows whose search finished are left as they are. Scoreboards of other turns do the same when you next open them.
- **Lowering** the level keeps every saved row. The lower level is used for rows that have not been searched yet, and for saved rows that have to be worked out again later, for example because the turn's data changed.
- Rows already being searched finish at the old level.
- A change of level ends a pause of build inference. Pause it again if you still want it held.

---

## Quick reference

| Area | What you do |
|------|----------------|
| Login | Set planets.nu identity; required for loading turn data |
| Game | Choose or add game id; refreshes game info |
| Turn | Step or type game year in range |
| Viewpoint | Choose perspective player when allowed |
| Tabular / Map | Switch main content |
| Scale | Map zoom (map mode only) |
| Analytics | Enable/disable each analytic (persisted); grey = wrong mode; **Connections** = travel edges; **Stellar Cartography** = hazard overlays and wormholes (map only); **Minefields** = known minefield disks (map only) |
| Stellar Cartography layers | Expand the analytic row in map mode; per-layer checkboxes gated by game settings; wormholes **Off** / **On hover** / **Always** |
| Minefields types | Expand the analytic row in map mode; per-type enable + owner/stance color |
| Settings | Header menu, **Settings...**: per-game inference choices (**Backfill earlier turns**, **Search effort**), label display, player colors |
| Map options | Planet label content and detail level |
| Map readout | Bottom-left: map `x`, `y`, and zoom under the pointer |
| Cartography hover | Stacked tooltip at pointer cell for enabled layers (suppressed when a planet label is active) |
| Wormholes | Click line or dot to recenter on the other end; **On hover** mode reveals lines near endpoints |
| Zoom | Higher zoom shows warp well grid, then fainter full coordinate grid (see map section) |
| Error bar | Read errors; dismiss per message |

For how the app stores session vs server state, see [Frontend and backend state](design-frontend-and-backend-state.md). For configuration of the server and config files, see [Configuration](configuration.md). For the Connections reachability model and BFF contract, see [design-connections-analytic.md](design-connections-analytic.md). For Stellar Cartography registration, layers, and map rendering, see [design-stellar-cartography-analytic.md](design-stellar-cartography-analytic.md) and [design-stellar-cartography-map-rendering.md](design-stellar-cartography-map-rendering.md). For Minefields, see [design-minefields-analytic.md](design-minefields-analytic.md).
