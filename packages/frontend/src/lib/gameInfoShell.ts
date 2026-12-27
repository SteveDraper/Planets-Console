import type { Game, GameInfoResponse } from '../api/bff'
import type { GameInfoShellContext } from '../stores/shell'
import { planetsNuRaceFromCatalog } from './planetsNuRaceCatalog'
import { stellarCartographySettingsGatesFromGameSettings } from './stellarCartographySettings'
import { homeworldLocatorInactiveReasonFromGameSettings } from '../analytics/homeworld-locator/homeworldAvailability'
import { minefieldsInactiveReasonFromGameSettings } from '../analytics/minefields/minefieldsAvailability'

import { ELIMINATED_PLAYER_WIRE_STATUS } from './turnPlayerUsernames'

/** Who a player is, for display. `formatPlayerName` turns it into text. */
export type PlayerIdentity = {
  /** Host player id from game info `players[].id`. */
  playerId: number
  /** Null when blank. May be ``dead`` or ``open``, which planets.nu puts in place of a name. */
  username: string | null
  /** Full race name from the static HOST race catalog. */
  raceName: string | null
  /** Short race name from the same catalog, such as ``Lizard``. */
  raceAdjective: string | null
}

/** One game-info player, with its 1-based index in game info `players` order. */
export type PerspectiveRow = PlayerIdentity & {
  ordinal: number
  /** Turn the player was eliminated, or null when still active at game-info snapshot. */
  eliminationTurn: number | null
}

/** Planets.nu `game.status` of a finished game. */
const FINISHED_GAME_STATUS: Game['status'] = 3

/**
 * True when planets.nu reports the game as finished (`game.status` 3), the same rule as Core.
 * In-progress games only allow the logged-in player's perspective in the shell.
 */
export function isGameFinishedFromGameInfo(data: GameInfoResponse): boolean {
  return data.game.status === FINISHED_GAME_STATUS
}

export function buildPerspectivesFromGameInfo(data: GameInfoResponse): PerspectiveRow[] {
  return data.players.map((player, i) => {
    const race = planetsNuRaceFromCatalog(player.raceid)
    return {
      ordinal: i + 1,
      playerId: player.id,
      username: player.username.trim() || null,
      raceName: race?.name ?? null,
      raceAdjective: race?.adjective ?? null,
      eliminationTurn:
        player.status === ELIMINATED_PLAYER_WIRE_STATUS ? player.statusturn : null,
    }
  })
}

/** Sector title from game info (`game.name`, else `settings.name`). */
export function getSectorDisplayNameFromGameInfo(data: GameInfoResponse): string | null {
  return data.game.name.trim() || data.settings.name.trim() || null
}

/** Perspective slot used when login is not a game player on an in-progress game. */
export const PSEUDO_VIEWPOINT_PERSPECTIVE = 0

/** Shell viewpoint label for pseudo-viewpoint 0 (host/spectator). */
export const SPECTATOR_VIEWPOINT_NAME = '<Spectator>'

/**
 * A player's identity at the viewed turn. The turn's username applies before the player's
 * elimination turn; otherwise, and when no turn is given, game info's does.
 */
export function playerIdentity(
  row: PerspectiveRow,
  turn: number | null,
  turnUsernames: ReadonlyMap<number, string> | null
): PlayerIdentity {
  const { playerId, raceName, raceAdjective, eliminationTurn } = row
  const isBeforeElimination =
    turn != null && (eliminationTurn == null || turn < eliminationTurn)
  const turnUsername = isBeforeElimination ? turnUsernames?.get(playerId)?.trim() : null
  return { playerId, username: turnUsername || row.username, raceName, raceAdjective }
}

/** Match logged-in name to a 1-based perspective slot; otherwise first slot. */
export function viewpointOrdinalForLogin(
  perspectives: PerspectiveRow[],
  loginName: string | null
): number | null {
  if (perspectives.length === 0) {
    return null
  }
  const n = loginName?.trim().toLowerCase() ?? ''
  if (n) {
    const hit = perspectives.find((p) => p.username?.toLowerCase() === n)
    if (hit) {
      return hit.ordinal
    }
  }
  return perspectives[0]?.ordinal ?? null
}

/** Host player id for a 1-based perspective slot, or null when unknown or spectator. */
export function playerIdForPerspectiveOrdinal(
  perspectives: readonly PerspectiveRow[],
  ordinal: number | null
): number | null {
  if (ordinal == null || ordinal === PSEUDO_VIEWPOINT_PERSPECTIVE) {
    return null
  }
  const hit = perspectives.find((p) => p.ordinal === ordinal)
  return hit?.playerId ?? null
}

/** Shown when a game or turn must be fetched from Planets.nu but login is missing. */
export const LOGIN_REQUIRED_FOR_GAME_SELECTION =
  'Set login name in the header before selecting a game.'

/** Build shell snapshot fields from a game-info payload. */
export function buildGameInfoShellContext(data: GameInfoResponse): GameInfoShellContext {
  return {
    hostTurn: data.game.turn,
    latestTurnByPerspective: new Map(
      data.latest_turns.map(({ perspective, turn }) => [perspective, turn])
    ),
    perspectives: buildPerspectivesFromGameInfo(data),
    isGameFinished: isGameFinishedFromGameInfo(data),
    sectorDisplayName: getSectorDisplayNameFromGameInfo(data),
    stellarCartographyGates: stellarCartographySettingsGatesFromGameSettings(data.settings),
    homeworldInactiveReason: homeworldLocatorInactiveReasonFromGameSettings(data.settings),
    minefieldsInactiveReason: minefieldsInactiveReasonFromGameSettings(data.settings),
  }
}
