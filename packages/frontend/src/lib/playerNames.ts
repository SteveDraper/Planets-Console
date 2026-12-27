import { playerIdentity, type PerspectiveRow, type PlayerIdentity } from './gameInfoShell'

/** Full: `Fred (Lizard)`. Short: `Fred`. */
export type PlayerNameForm = 'full' | 'short'

/** Names by host player id. An id outside the roster gives `Player N`. */
export type PlayerNames = {
  full(playerId: number): string
  short(playerId: number): string
}

/** What planets.nu puts in place of the username of an eliminated player and of an empty slot. */
const PLACEHOLDER_USERNAMES: ReadonlySet<string> = new Set(['dead', 'open'])

/**
 * A player's name as the user reads it. A missing or placeholder username does not identify
 * the player, so the short form then gives the full form. `Player N` stands in only when both
 * the username and the race are unknown.
 */
export function formatPlayerName(player: PlayerIdentity, form: PlayerNameForm): string {
  const { playerId, username, raceAdjective } = player
  if (username == null) {
    return raceAdjective ?? `Player ${playerId}`
  }
  if (raceAdjective == null || (form === 'short' && !PLACEHOLDER_USERNAMES.has(username))) {
    return username
  }
  return `${username} (${raceAdjective})`
}

/** Names for a roster at a viewed turn; pass null for both turn inputs to use game-info names. */
export function playerNamesFrom(
  perspectives: readonly PerspectiveRow[],
  turn: number | null,
  turnUsernames: ReadonlyMap<number, string> | null
): PlayerNames {
  const playersById = new Map(
    perspectives.map((row) => [row.playerId, playerIdentity(row, turn, turnUsernames)])
  )
  const nameOf = (playerId: number, form: PlayerNameForm) =>
    formatPlayerName(
      playersById.get(playerId) ?? {
        playerId,
        username: null,
        raceName: null,
        raceAdjective: null,
      },
      form
    )
  return {
    full: (playerId) => nameOf(playerId, 'full'),
    short: (playerId) => nameOf(playerId, 'short'),
  }
}
