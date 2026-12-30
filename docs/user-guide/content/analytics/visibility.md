# Visibility

**Map only.** Shades the areas your side can scan, and the areas it could scan if ships were given different missions. Players who share intel with you count as your side.

![Visibility coverage on turn 8 for the Federation player](../images/visibility-map.webp)

## Layers

| Layer | Default color | Area shown |
|---|---|---|
| **Ship scan** | Blue | Where your planets and ships detect ships. |
| **Active Sensor Sweep** | Purple | Covered by ships on a Sensor Sweep or Bioscan mission this turn. |
| **Potential Sensor Sweep** | Amber | Would be covered if every ship that could do so had that mission. |
| **Active minefield detect** | Green | Where ships on a Mine Sweep mission detect minefields this turn. |
| **Potential minefield detect** | Pink | Would be covered if every ship had that mission. |

Clear a layer to hide it. Select its swatch to change its color.

All five are on at first, and colors mix where layers overlap. In the picture the brown areas are both "potential" layers together, and the green areas are where ships are sweeping mines now. Turn layers off to answer one question at a time.

## Using it

- **What am I missing?** Show only **Ship scan**. An enemy ship outside it can move unseen.
- **Is a mission worth giving?** Compare an active layer with its potential layer. The difference is what you would gain.

## Limits

- Nebulae reduce ship scan and sensor sweep, and the shading allows for that. Nebula Scanner ships are included. Minefield detection is not reduced by nebulae.
- The shading ignores cloaking, Stealth Armor, Hide in Warp Well and other special abilities. A ship inside a shaded area can still be hidden from you.
- What a Sensor Sweep reports also depends on a planet's industry and defense posts, and ion storms can hide minefields. Neither changes the shading.
