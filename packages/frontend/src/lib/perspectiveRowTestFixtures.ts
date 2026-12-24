import type { PerspectiveRow } from './gameInfoShell'

type PerspectiveRowFixtureOptions = {
  playerId?: number
  raceName?: string | null
  raceAdjective?: string | null
  eliminationTurn?: number | null
}

/** Build a `PerspectiveRow` for tests; `playerId` defaults to `ordinal`. */
export function perspectiveRow(
  ordinal: number,
  username: string | null,
  options: PerspectiveRowFixtureOptions = {}
): PerspectiveRow {
  return {
    ordinal,
    playerId: options.playerId ?? ordinal,
    username,
    raceName: options.raceName ?? null,
    raceAdjective: options.raceAdjective ?? null,
    eliminationTurn: options.eliminationTurn ?? null,
  }
}
