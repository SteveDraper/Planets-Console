# Stellar Cartography

**Map only.** Draws the hazards and terrain of the game.

![Stellar Cartography showing ion storms, a nebula, three star clusters and two debris disks](../images/stellar-cartography-map.webp)

In this picture: ion storms (yellow, top left), a nebula (grey-green), three star clusters (one red and two white) and two debris disks (red outlines).

## Layers

Only the layers your game uses are listed.

| Layer | What is drawn |
|---|---|
| **Debris disk borders** | The edge of each debris disk. The planetoids inside are always on the map. |
| **Star clusters** | The inner ring is the star itself, which is lethal. The outer ring is the edge of its radiation. The glow fades as radiation falls. **No outline** hides the rings. |
| **Neutron clusters** | Same choices as star clusters. |
| **Nebulae** | Brighter areas are denser. |
| **Ion storms** | Each storm with an arrow. The arrow points where the storm is heading, and its length is one turn of movement. |
| **Wormholes** | **Off**, **On hover**, or **Always**. Select a wormhole to move the map to its other end. If you know only one end, it has no line, and pointing at it says the destination is unknown. |
| **Black holes** | The lethal core and the bands around it. |

**Ion storms** is greyed out on a turn with no storms. The example game has no wormholes, black holes or neutron clusters, so they are not pictured.

## Point at a hazard for detail

![Pointing at the Sarvan star cluster shows that it is lethal and gives its temperature](../images/stellar-cartography-hover.webp)

- **Star cluster**: whether that spot is lethal or how much radiation it has, and the temperature.
- **Nebula**: how far you can see from that spot.
- **Ion storm**: details of the storm at that spot.
- **Black hole**: the highest safe warp in the bands, or that the core is lethal.

## Looking ahead

If you go past the newest turn, storms are moved along their current heading at their current speed. They are not made stronger, weaker or merged, so treat this as a rough guide.
