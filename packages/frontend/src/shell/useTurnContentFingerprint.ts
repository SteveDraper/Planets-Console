import { useCallback, useSyncExternalStore } from 'react'
import { type QueryClient, type QueryKey, useQueryClient } from '@tanstack/react-query'
import type { AnalyticShellScope, TurnEnsureResult } from '../api/bff'
import { turnEnsureScopeQueryKey } from './shellContext'

/**
 * Fingerprint of the stored turn content behind `scope`, read from the cached turn-ensure answers
 * for its game, turn and perspective under any login (the newest answer wins). Undefined until an
 * ensure for the scope has succeeded. A refetch that returns the same content keeps it; a
 * re-stored turn moves it once the refetching ensure has resolved. Registers no observer.
 */
export function useTurnContentFingerprint(scope: AnalyticShellScope | null): string | undefined {
  const queryClient = useQueryClient()
  const subscribe = useCallback(
    (onStoreChange: () => void) => queryClient.getQueryCache().subscribe(onStoreChange),
    [queryClient]
  )
  return useSyncExternalStore(subscribe, () =>
    scope != null
      ? newestTurnContentFingerprint(queryClient, turnEnsureScopeQueryKey(scope))
      : undefined
  )
}

function newestTurnContentFingerprint(
  queryClient: QueryClient,
  scopeQueryKey: QueryKey
): string | undefined {
  let newest: { dataUpdatedAt: number; fingerprint: string } | undefined
  for (const [queryKey, ensured] of queryClient.getQueriesData<TurnEnsureResult>({
    queryKey: scopeQueryKey,
  })) {
    if (ensured == null) continue
    const dataUpdatedAt = queryClient.getQueryState(queryKey)?.dataUpdatedAt ?? 0
    if (newest == null || dataUpdatedAt > newest.dataUpdatedAt) {
      newest = { dataUpdatedAt, fingerprint: ensured.turnContentFingerprint }
    }
  }
  return newest?.fingerprint
}
