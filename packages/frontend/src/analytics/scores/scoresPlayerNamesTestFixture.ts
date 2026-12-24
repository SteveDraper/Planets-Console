import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { playerNamesFrom } from '../../lib/playerNames'

/** Players 3 to 5 by name; any other id is unknown. */
export const scoresPlayerNames = playerNamesFrom(
  [
    perspectiveRow(1, 'Fred', { playerId: 3, raceAdjective: 'Lizard' }),
    perspectiveRow(2, 'Bob', { playerId: 4, raceAdjective: 'Fed' }),
    perspectiveRow(3, 'dead', { playerId: 5, raceAdjective: 'Bird Man' }),
  ],
  null,
  null
)
