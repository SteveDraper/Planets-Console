import { describe, expect, it } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { invalidateShellGameQueries } from './invalidateShellGameQueries'
import { turnEnsureQueryKey } from './shellContext'

const scope = { gameId: '691384', turn: 3, perspective: 1 }
const otherGameScope = { gameId: '628580', turn: 3, perspective: 1 }
const turnKey = turnEnsureQueryKey(scope, 'Alice', 0)
const analyticKey = ['analytic', 'scores', 'table', scope, false] as const
const spreadScopeAnalyticKey = ['analytic', 'connections', 'map', scope.gameId, 3, 1] as const
const otherGameAnalyticKey = ['analytic', 'scores', 'table', otherGameScope, false] as const

function seededClient(): QueryClient {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  for (const key of [turnKey, analyticKey, spreadScopeAnalyticKey, otherGameAnalyticKey]) {
    client.setQueryData(key, {})
  }
  return client
}

function isInvalidated(client: QueryClient, key: readonly unknown[]): boolean {
  return client.getQueryState(key)?.isInvalidated ?? false
}

describe('invalidateShellGameQueries', () => {
  it("leaves the game's turn and analytic queries alone without a change", async () => {
    const client = seededClient()

    await invalidateShellGameQueries(client, scope.gameId, 'unchanged')

    expect(isInvalidated(client, turnKey)).toBe(false)
    expect(isInvalidated(client, analyticKey)).toBe(false)
  })

  it.each(['game-switched', 'turns-changed', 'turns-loaded'] as const)(
    "invalidates the game's turn and analytic queries on %s",
    async (change) => {
      const client = seededClient()

      await invalidateShellGameQueries(client, scope.gameId, change)

      expect(isInvalidated(client, turnKey)).toBe(true)
      expect(isInvalidated(client, analyticKey)).toBe(true)
      expect(isInvalidated(client, spreadScopeAnalyticKey)).toBe(true)
      expect(isInvalidated(client, otherGameAnalyticKey)).toBe(false)
    }
  )

  it('invalidates analytic queries only after the turn query has settled', async () => {
    const client = seededClient()
    let settleTurnRefetch!: () => void
    const observer = new QueryObserver(client, {
      queryKey: turnKey,
      queryFn: () =>
        new Promise((resolve) => {
          settleTurnRefetch = () => resolve({})
        }),
      staleTime: Infinity,
    })
    const unsubscribe = observer.subscribe(() => {})

    const invalidation = invalidateShellGameQueries(client, scope.gameId, 'turns-loaded')
    await Promise.resolve()

    expect(isInvalidated(client, turnKey)).toBe(true)
    expect(isInvalidated(client, analyticKey)).toBe(false)

    settleTurnRefetch()
    await invalidation

    expect(isInvalidated(client, analyticKey)).toBe(true)
    unsubscribe()
  })
})
