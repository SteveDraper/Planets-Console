import type { QueryClient } from '@tanstack/react-query'
import { analyticGameQueryKey } from '../lib/analyticScopeKey'
import { type GameInfoChange, useShellStore } from '../stores/shell'
import { turnEnsureGameQueryKey } from './shellContext'

/**
 * What moved for a game's cached turn data: a game-info change, or `turns-loaded` after a
 * load-all stored turns (turn content may have changed whatever the game info says).
 */
export type ShellGameChange = GameInfoChange | 'turns-loaded'

/**
 * After a game-info write or a bulk load: invalidate the games list and the game's load-all
 * status and viewpoint eligibility. When the shell's turns changed, also invalidate the game's
 * turn-ensure queries and, once those have settled, bump the game's turn-content revision (so its
 * analytic streams reconnect) and invalidate every query keyed by `analyticQueryKey` for the game,
 * so turn-content reads and streams restart against turn content the ensure has just rewritten.
 */
export async function invalidateShellGameQueries(
  queryClient: QueryClient,
  gameId: string,
  change: ShellGameChange
): Promise<void> {
  void queryClient.invalidateQueries({ queryKey: ['bff', 'games'] })
  void queryClient.invalidateQueries({
    queryKey: ['bff', 'games', gameId, 'load-all-status'],
  })
  void queryClient.invalidateQueries({
    queryKey: ['bff', 'games', gameId, 'viewpoint-eligibility'],
  })
  if (change === 'unchanged') return
  await queryClient.invalidateQueries({ queryKey: turnEnsureGameQueryKey(gameId) })
  useShellStore.getState().bumpTurnContentRevision(gameId)
  await queryClient.invalidateQueries({ queryKey: analyticGameQueryKey(gameId) })
}
