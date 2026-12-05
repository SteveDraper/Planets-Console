import type { AnalyticShellScope } from '../api/bff'

export function analyticScopeKey(
  scope: Pick<AnalyticShellScope, 'gameId' | 'turn' | 'perspective'>
): string {
  return `${scope.gameId}:${scope.turn}:${scope.perspective}`
}

/**
 * TanStack Query key for every query that reads a game's turn content: analytic tables and
 * maps, concept summaries, component catalogs and polls. The game id sits at index 1 (null
 * while no scope resolves), so `analyticGameQueryKey` prefix-matches all of a game's queries.
 */
export function analyticQueryKey<
  const AnalyticId extends string,
  const Parts extends readonly unknown[],
>(
  scope: Pick<AnalyticShellScope, 'gameId'> | null,
  analyticId: AnalyticId,
  ...parts: Parts
): readonly ['analytic', string | null, AnalyticId, ...Parts] {
  return ['analytic', scope?.gameId ?? null, analyticId, ...parts]
}

/** Prefix of every `analyticQueryKey` for one game. */
export function analyticGameQueryKey(gameId: string) {
  return ['analytic', gameId] as const
}
