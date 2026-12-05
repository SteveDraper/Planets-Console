import type { Game, GameInfoResponse } from '../api/bff'
import type { GameInfoShellContext } from '../stores/shell'
import { planetsNuRaceDisplayNameFromCatalog } from './planetsNuRaceDisplayName'
import { stellarCartographySettingsGatesFromGameSettings } from './stellarCartographySettings'
import { homeworldLocatorInactiveReasonFromGameSettings } from '../analytics/homeworld-locator/homeworldAvailability'
import { minefieldsInactiveReasonFromGameSettings } from '../analytics/minefields/minefieldsAvailability'

import { ELIMINATED_PLAYER_WIRE_STATUS } from './turnPlayerUsernames'

/** 1-based player index in game info `players` order, with display name. */
export type PerspectiveRow = {
  ordinal: number
  /** Host player id from game info `players[].id`. */
  playerId: number
  /** Username from stored game info (may be ``dead`` for eliminated slots). */
  name: string
  /** From the static HOST race catalog. */
  raceName: string | null
  /** Turn the player was eliminated, or null when still active at game-info snapshot. */
  eliminationTurn: number | null
}

/** Planets.nu `game.status` of a finished game. */
const FINISHED_GAME_STATUS: Game['status'] = 3

/**
 * True when planets.nu reports the game as finished (status 3 / "Finished").
 * In-progress games only allow the logged-in player's perspective in the shell.
 */
export function isGameFinishedFromGameInfo(data: GameInfoResponse): boolean {
  const { status, statusname } = data.game
  return status === FINISHED_GAME_STATUS || statusname.trim().toLowerCase() === 'finished'
}

export function getLatestTurnFromGameInfo(data: GameInfoResponse): number {
  return data.game.turn
}

export function buildPerspectivesFromGameInfo(data: GameInfoResponse): PerspectiveRow[] {
  return data.players.map((player, i) => ({
    ordinal: i + 1,
    playerId: player.id,
    name: player.username.trim() || `Player ${i + 1}`,
    raceName: planetsNuRaceDisplayNameFromCatalog(player.raceid),
    eliminationTurn:
      player.status === ELIMINATED_PLAYER_WIRE_STATUS ? player.statusturn : null,
  }))
}

/** Sector title from game info (`game.name`, else `settings.name`). */
export function getSectorDisplayNameFromGameInfo(data: GameInfoResponse): string | null {
  return data.game.name.trim() || data.settings.name.trim() || null
}

/** 1-based perspective slot for Core/BFF; 0 for spectator pseudo-view. */
export function perspectiveOrdinalForName(
  perspectives: PerspectiveRow[],
  name: string | null
): number | null {
  if (name == null || name.trim() === '') {
    return null
  }
  if (isSpectatorViewpointName(name)) {
    return PSEUDO_VIEWPOINT_PERSPECTIVE
  }
  const hit = perspectives.find((p) => p.name === name)
  return hit?.ordinal ?? null
}

/** Host player id for a shell viewpoint name, or null when unknown or empty. */
export function playerIdForViewpointName(
  perspectives: PerspectiveRow[],
  name: string | null
): number | null {
  if (name == null || name.trim() === '') {
    return null
  }
  const hit = perspectives.find((p) => p.name === name)
  return hit?.playerId ?? null
}

/** Perspective slot used when login is not a game player on an in-progress game. */
export const PSEUDO_VIEWPOINT_PERSPECTIVE = 0

/** Shell viewpoint label for pseudo-viewpoint 0 (host/spectator). */
export const SPECTATOR_VIEWPOINT_NAME = '<Spectator>'

export function isSpectatorViewpointName(name: string | null): boolean {
  return name === SPECTATOR_VIEWPOINT_NAME
}

/**
 * Highest turn selectable in the shell (latest turn from game info when known).
 */
export function selectableTurnMaxForShell(latestTurn: number | null): number | null {
  if (latestTurn == null || !Number.isFinite(latestTurn) || latestTurn < 1) {
    return null
  }
  return Math.floor(latestTurn)
}

/** Shell viewpoint label for a perspective row at the viewed data turn. */
export function perspectiveDisplayName(
  row: PerspectiveRow,
  viewedDataTurn: number | null,
  turnUsernamesByPlayerId: ReadonlyMap<number, string> | null
): string {
  const turnUsername = turnUsernamesByPlayerId?.get(row.playerId)?.trim()
  if (
    viewedDataTurn != null &&
    turnUsername &&
    (row.eliminationTurn == null || viewedDataTurn < row.eliminationTurn)
  ) {
    return turnUsername
  }
  return row.name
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
    const hit = perspectives.find((p) => p.name.toLowerCase() === n)
    if (hit) {
      return hit.ordinal
    }
  }
  return perspectives[0]?.ordinal ?? null
}

/** Host player id for a 1-based perspective slot, or null when unknown or spectator. */
export function playerIdForPerspectiveOrdinal(
  perspectives: PerspectiveRow[],
  ordinal: number | null
): number | null {
  if (ordinal == null || ordinal === PSEUDO_VIEWPOINT_PERSPECTIVE) {
    return null
  }
  const hit = perspectives.find((p) => p.ordinal === ordinal)
  return hit?.playerId ?? null
}

/** Match logged-in name to a player (case-insensitive); otherwise first perspective. */
export function viewpointNameForLogin(
  perspectives: PerspectiveRow[],
  loginName: string | null
): string | null {
  if (perspectives.length === 0) {
    return null
  }
  const n = loginName?.trim().toLowerCase() ?? ''
  if (n) {
    const hit = perspectives.find((p) => p.name.toLowerCase() === n)
    if (hit) {
      return hit.name
    }
  }
  return perspectives[0].name
}

/** Player display name for a 1-based perspective slot, or null if unknown. */
export function perspectiveNameForOrdinal(
  perspectives: PerspectiveRow[],
  ordinal: number
): string | null {
  const hit = perspectives.find((p) => p.ordinal === ordinal)
  return hit?.name ?? null
}

/** Viewpoint label for a stored perspective slot (including pseudo-viewpoint 0). */
export function viewpointNameForStoredPerspective(
  ordinal: number,
  perspectives: PerspectiveRow[]
): string | null {
  if (ordinal === PSEUDO_VIEWPOINT_PERSPECTIVE) {
    return SPECTATOR_VIEWPOINT_NAME
  }
  return perspectiveNameForOrdinal(perspectives, ordinal)
}

/** Shown when a game or turn must be fetched from Planets.nu but login is missing. */
export const LOGIN_REQUIRED_FOR_GAME_SELECTION =
  'Set login name in the header before selecting a game.'

/** Build shell snapshot fields from a game-info payload. */
export function buildGameInfoShellContext(data: GameInfoResponse): GameInfoShellContext {
  return {
    turn: getLatestTurnFromGameInfo(data),
    perspectives: buildPerspectivesFromGameInfo(data),
    isGameFinished: isGameFinishedFromGameInfo(data),
    sectorDisplayName: getSectorDisplayNameFromGameInfo(data),
    stellarCartographyGates: stellarCartographySettingsGatesFromGameSettings(data.settings),
    homeworldInactiveReason: homeworldLocatorInactiveReasonFromGameSettings(data.settings),
    minefieldsInactiveReason: minefieldsInactiveReasonFromGameSettings(data.settings),
  }
}
