# Fleet

**Table and map.** Keeps a running list of every player's ships, turn after turn. It combines ships you have seen with ships worked out from the scoreboard.

For best results turn on [Backfill earlier turns](../settings.md#backfill-earlier-turns). Fleet adds to its list each turn, so a missing turn weakens every turn after it.

## Table view

![The Fleet table, with exact detail for your own ships and estimates for the Lizard player](../images/fleet-table.webp)

Each player has a table. Your own ships are exact. For other players, many entries are deductions:

- **ID**: `<= 33` means the ship id is 33 or lower. The ship has not been seen, so its exact id is not known.
- **Hull, Engine, Beams, Launchers**: the most plausible build. A `?` means unknown.
- **Built**: the turn it was built.
- **Last seen**: the turn and place it was last seen, such as `T8 planet 81`. A dash means never.
- **Status**: an amber triangle marks a ship that may have been lost. A green shield marks one that was seen again after a loss, so it was not the ship lost. Point at either for the turn.

### Other possible builds

Select the arrow at the start of a row to list the other builds that fit.

![The other builds that would fit a Lizard warship built on turn 2](../images/fleet-table-options.webp)

A long list with different hulls means the entry is a weak guess. A list with one hull and different weapons means the hull is fairly safe.

### Messages above a table

- An amber line says the list and the scoreboard disagree on how many ships the player has. Usually a ship was lost or traded and the console cannot tell which.
- **Turn load**, **Provisional** and **Partial** mean the same as in [Scores](scores.md#partial-results).

## Map view

![Fleet on the map, with one color per player](../images/fleet-map.webp)

Only ships seen on this turn are drawn. Deduced ships that nobody has seen have no known position, so they appear only in the table.

- **Ring**: one or more ships. A larger ring means more ships. A thicker, brighter ring means more military strength. If players share a spot, the ring is divided between their colors.
- **Line**: where the ship is heading, one turn ahead at its current speed. A dashed line is a hyperjump.

Point at a ring to list its ships, with warp speed and estimated military points.

![Pointing at planet 81 lists the planet and the two ships in orbit; trails extend two turns](../images/fleet-map-trails.webp)

## Options

- **Trail**: draws the heading line up to 5 more turns ahead, and the same number behind. The lines fade with distance. They are straight-line guesses, and stop at a planet or a warp well.
- **Player ticks**: show or hide a player in both views. Point at a player's name to highlight their ships on the map.
