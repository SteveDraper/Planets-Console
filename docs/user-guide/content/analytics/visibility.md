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
| **Wormholes** | Orange | Where ships on a Sensor Sweep or Bioscan mission detect wormholes this turn. |
| **Planets** | Lime | Where your planets and ships can see planets. |

Clear a layer to hide it. Select its swatch to change its color.

**Planets** is available only in games with limited planet visibility. In other games you can see every planet, so its controls are greyed out.

All layers are on at first, and colors mix where layers overlap. In the picture the brown areas are both "potential" layers together, and the green areas are where ships are sweeping mines now. Turn layers off to answer one question at a time.

## Cumulative

**Wormholes** and **Planets** each have a **Cumulative** checkbox, off at first. Tick it to shade everywhere that layer has covered on any turn up to the one you are viewing, not only this turn. Later turns are never included. An area stays shaded after your ships leave it.

- The first time can take a while, because every earlier turn is worked out and any missing turns are downloaded from Planets.nu. The panel shows **Calculating cumulative area**, and you see this turn's area until it is ready. The result is saved, so later views only add the new turns.
- If an earlier turn is missing and cannot be downloaded, the panel names it and the map keeps showing this turn's area. Once you have fixed the cause, such as by logging in, clear both **Cumulative** boxes, then tick them again to retry.
- In games with an accelerated start, the area starts again at the turn where the accelerated start ends: turn 3 if it covers 3 turns. From then on, anything you saw only on earlier turns is left out, so the area can shrink when you step to that turn.

## Using it

- **What am I missing?** Show only **Ship scan**. An enemy ship outside it can move unseen.
- **Is a mission worth giving?** Compare an active layer with its potential layer. The difference is what you would gain.
- **Where have I never looked?** Show only **Wormholes** or **Planets** with **Cumulative** ticked. Outside the shading, there can be wormholes or planets you have not had a chance to see.

## Limits

- The wormhole and planet ranges come from the game's settings. Wormholes are normally detected within 100 light-years, a shorter range than a Sensor Sweep of planets.
- Nebulae reduce every layer except minefield detection, and the shading allows for that. Nebula Scanner ships are included.
- The shading ignores cloaking, Stealth Armor, Hide in Warp Well and other special abilities. A ship inside a shaded area can still be hidden from you.
- What a Sensor Sweep reports also depends on a planet's industry and defense posts, and ion storms can hide minefields. Neither changes the shading.
