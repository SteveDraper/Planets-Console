# Minefields

**Map only.** Draws every minefield the chosen viewpoint knows about, at its size now and its size after this turn's decay.

![Four minefields laid by the Robotic player, with details of the largest](../images/minefields-map.webp)

- **Solid ring**: the size now.
- **Dashed ring inside it**: the size after the next decay.
- **Dashed ring only**: decay will not change the size, once rounded to whole light years.
- **Fainter fill**: old information. The field was last reported on an earlier turn, and may have changed.

Point at a field for its details: type, owner, mine units, radius before (**pre**) and after (**post**) decay, the turn of the report, and the friendly code (`???` if unknown). If fields overlap, all of them are listed.

Fields in a nebula decay faster, and the console allows for that.

## Options

**Normal** and **Web** mines can be shown separately. Each has its own color rule:

- **Owner**: the color of the player who laid the field.
- **Stance**: two colors. **In** is for your own fields and those of players who give you at least safe passage. **Out** is for everyone else.

At first normal mines are colored by owner and web mines by stance.

![Minefields on turn 24 colored by owner, with two web minefields in lime green](../images/minefields-web.webp)

Here both types are set to **Owner**. The two lime green fields are Crystalline web mines.

## Limits

- Only fields you know about are drawn. Use [Visibility](visibility.md) to see where you could detect more.
- Greyed out if the game does not use minefields.
