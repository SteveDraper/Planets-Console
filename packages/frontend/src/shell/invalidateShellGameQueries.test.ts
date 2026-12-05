import { beforeEach, describe, expect, it } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { connectionsMapQueryKey } from '../analytics/connections/mapAnalytic'
import { homeworldFleetAgeRefetchQueryKey } from '../analytics/homeworld-locator/useHomeworldFleetAgeRefetch'
import { scoresAnalyticTableQueryKey } from '../analytics/scores/api'
import { stellarCartographyTurnSummaryQueryKey } from '../analytics/stellar-cartography/useStellarCartographyTurnSummary'
import { useShellStore } from '../stores/shell'
import { invalidateShellGameQueries } from './invalidateShellGameQueries'
import { turnEnsureQueryKey } from './shellContext'

const scope = { gameId: '691384', turn: 3, perspective: 1 }
const otherGameScope = { gameId: '628580', turn: 3, perspective: 1 }
const scoresParams = { includeBuildInference: false }
const connectionsParams = {
  warpSpeed: 9,
  gravitonicMovement: false,
  flareMode: 'off',
  flareDepth: 2,
} as const
const turnKey = turnEnsureQueryKey(scope, 'Alice', 0)
const analyticKey = scoresAnalyticTableQueryKey(scope, scoresParams)
const gameAnalyticKeys = {
  scores: analyticKey,
  connections: connectionsMapQueryKey(scope, connectionsParams),
  'stellar cartography summary': stellarCartographyTurnSummaryQueryKey(scope),
  'homeworld fleet-age poll': homeworldFleetAgeRefetchQueryKey(scope),
}
const otherGameAnalyticKey = scoresAnalyticTableQueryKey(otherGameScope, scoresParams)

function seededClient(): QueryClient {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  for (const key of [turnKey, ...Object.values(gameAnalyticKeys), otherGameAnalyticKey]) {
    client.setQueryData(key, {})
  }
  return client
}

function turnContentRevision(gameId: string): number {
  return useShellStore.getState().turnContentRevisionByGameId[gameId] ?? 0
}

function isInvalidated(client: QueryClient, key: readonly unknown[]): boolean {
  return client.getQueryState(key)?.isInvalidated ?? false
}

describe('invalidateShellGameQueries', () => {
  beforeEach(() => {
    useShellStore.setState({ turnContentRevisionByGameId: {} })
  })

  it("leaves the game's turn and analytic queries alone without a change", async () => {
    const client = seededClient()

    await invalidateShellGameQueries(client, scope.gameId, 'unchanged')

    expect(isInvalidated(client, turnKey)).toBe(false)
    expect(isInvalidated(client, analyticKey)).toBe(false)
    expect(turnContentRevision(scope.gameId)).toBe(0)
  })

  it.each(['game-switched', 'turns-changed', 'turns-loaded'] as const)(
    "invalidates the game's turn and analytic queries on %s",
    async (change) => {
      const client = seededClient()

      await invalidateShellGameQueries(client, scope.gameId, change)

      expect(isInvalidated(client, turnKey)).toBe(true)
      for (const [name, key] of Object.entries(gameAnalyticKeys)) {
        expect(isInvalidated(client, key), name).toBe(true)
      }
      expect(isInvalidated(client, otherGameAnalyticKey)).toBe(false)
      expect(turnContentRevision(scope.gameId)).toBe(1)
      expect(turnContentRevision(otherGameScope.gameId)).toBe(0)
    }
  )

  it('bumps the turn-content revision and invalidates analytic queries only after the turn query has settled', async () => {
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
    expect(turnContentRevision(scope.gameId)).toBe(0)

    settleTurnRefetch()
    await invalidation

    expect(isInvalidated(client, analyticKey)).toBe(true)
    expect(turnContentRevision(scope.gameId)).toBe(1)
    unsubscribe()
  })
})
