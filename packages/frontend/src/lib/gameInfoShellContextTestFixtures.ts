import { EMPTY_STELLAR_CARTOGRAPHY_SETTINGS_GATES } from '../analytics/stellar-cartography/layers'
import type { GameInfoShellContext } from '../stores/shell'

/**
 * A complete `GameInfoShellContext` for tests: a finished game at host turn 10 with no players.
 * Unless overridden, the spectator and every given perspective have the host turn as latest turn.
 */
export function gameInfoShellContextFixture(
  overrides: Partial<GameInfoShellContext> = {}
): GameInfoShellContext {
  const hostTurn = overrides.hostTurn ?? 10
  const perspectives = overrides.perspectives ?? []
  return {
    hostTurn,
    latestTurnByPerspective: new Map(
      [0, ...perspectives.map((row) => row.ordinal)].map((ordinal) => [ordinal, hostTurn])
    ),
    perspectives,
    isGameFinished: true,
    sectorDisplayName: null,
    stellarCartographyGates: { ...EMPTY_STELLAR_CARTOGRAPHY_SETTINGS_GATES },
    homeworldInactiveReason: null,
    ...overrides,
  }
}
