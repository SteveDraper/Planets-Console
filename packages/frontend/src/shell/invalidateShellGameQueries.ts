import type { QueryClient, QueryKey } from '@tanstack/react-query'
import type { GameInfoChange } from '../stores/shell'
import { turnEnsureGameQueryKey } from './shellContext'

/**
 * What moved for a game's cached turn data: a game-info change, or `turns-loaded` after a
 * load-all stored turns (turn content may have changed whatever the game info says).
 */
export type ShellGameChange = GameInfoChange | 'turns-loaded'

/**
 * Game id of an analytic query key `['analytic', id, kind, scope, ...]`. The scope slot holds
 * the `AnalyticShellScope`, or the bare game id for analytics that spread the scope into the key.
 */
function analyticQueryGameId(queryKey: QueryKey): string | null {
  if (queryKey[0] !== 'analytic') return null
  const scope = queryKey[3]
  if (typeof scope === 'string') return scope
  if (typeof scope === 'object' && scope != null && 'gameId' in scope) {
    return typeof scope.gameId === 'string' ? scope.gameId : null
  }
  return null
}

/**
 * After a game-info write or a bulk load: invalidate the games list and the game's load-all
 * status and viewpoint eligibility. When the shell's turns changed, also invalidate the game's
 * turn-ensure queries and, once those have settled, its analytic queries, so analytics refetch
 * against turn content the ensure has just rewritten.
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
  await queryClient.invalidateQueries({
    predicate: (query) => analyticQueryGameId(query.queryKey) === gameId,
  })
}
