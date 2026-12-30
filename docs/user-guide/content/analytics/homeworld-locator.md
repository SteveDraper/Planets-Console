# Homeworld locator

**Map only.** Estimates where each player started, and who started there.

![The Homeworld locator on turn 8 with one sector for each player](../images/homeworld-locator-map.webp)

It uses the game's setup rules, your view of the first turn, and what you have seen since. The estimate improves as you explore.

## Reading the map

- **Orange outline**: a sector that should hold one homeworld. A thick outline means the console has settled on one owner.
- **Blue and purple circles**: 81 and 162 light years from the best candidate. Homeworlds have a set number of planets within these distances.
- **Ring on a planet**: a possible homeworld.
    - Solid white: definite.
    - Double dotted: the most probable in its sector.
    - Single dashed: possible.
    - Amber: one you confirmed yourself.

Point at a sector to see its likely owner, the evidence, and how many candidates are left.

Sectors are drawn only for round maps with homeworlds in a circle, the usual setup. On other maps the list is by player and there are no outlines.

## Options and list

![The Homeworld locator list with two sectors open](../images/homeworld-locator-panel.webp)

- **Show overlays**: shows or hides the blue and purple circles.
- **Region selection**: which sectors are outlined. **Pinned** shows those with one known owner, **Unpinned** shows the rest, and **Selected** shows the ones you choose in the list below.
- **The list**: one entry for each sector, named after its owner if known. Select a name to show or hide its outline. Open the arrow to see its candidate planets. Select a planet to flash it on the map.
- **Refresh**: works everything out again from the start. Your own confirmations are kept.

## Tell it what you know

Right-click a planet or a sector on the map.

![The right-click menu for planet 31, with Assert as homeworld and Owner](../images/homeworld-locator-menu.webp)

- **Assert as homeworld**: marks the planet as a homeworld. The same menu then offers **Revoke homeworld assert** to undo it.
- **Owner**: sets who started there. Choose **Unknown** to remove your choice.

Your choices are saved and count above anything the console works out.

## Limits

- It is not available in games without ordinary homeworlds, such as Wandering Tribes and some scenarios. It is then greyed out, and pointing at it gives the reason.
- If turn 1 is missing, the console starts from the earliest turn it has. It says so, and is more careful about calling a planet definite.
