import { useSyncExternalStore } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import type { AnalyticShellScope } from '../api/bff'
import { useSessionStore } from '../stores/session'
import { turnEnsureQueryKey, type TurnEnsureResult } from './shellContext'

/**
 * Read usernames already cached by the shell turn-ensure query.
 * Does not register a second observer, so it cannot replace that query's fetch.
 */
export function useTurnRosterUsernames(
  analyticScope: AnalyticShellScope | null
): ReadonlyMap<number, string> | null {
  const queryClient = useQueryClient()
  const loginName = useSessionStore((s) => s.name)
  const credentialsRevision = useSessionStore((s) => s.credentialsRevision)
  const queryKey = turnEnsureQueryKey(analyticScope, loginName, credentialsRevision)

  return useSyncExternalStore(
    (onStoreChange) => queryClient.getQueryCache().subscribe(onStoreChange),
    () => queryClient.getQueryData<TurnEnsureResult>(queryKey)?.turnUsernamesByPlayerId ?? null
  )
}
