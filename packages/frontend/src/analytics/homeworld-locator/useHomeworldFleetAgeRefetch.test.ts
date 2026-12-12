import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AnalyticShellScope } from '../../api/bff'
import { useShellStore } from '../../stores/shell'
import { fetchHomeworldFleetAgeRefetch, type FleetAgeRefetchCheck } from './api'
import { homeworldLocatorMapQueryKey, type HomeworldLocatorMapDataResponse } from './mapAnalytic'
import {
  homeworldFleetAgeRefetchQueryKey,
  mapRefetchesAfterFleetAgeCheck,
  useHomeworldFleetAgeRefetch,
} from './useHomeworldFleetAgeRefetch'

vi.mock('./api', () => ({
  fetchHomeworldFleetAgeRefetch: vi.fn(),
}))

const scope: AnalyticShellScope = {
  gameId: '628580',
  turn: 8,
  perspective: 1,
  username: 'alice',
}

const mapKey = homeworldLocatorMapQueryKey(scope)
const pollKey = homeworldFleetAgeRefetchQueryKey(scope)

const responses: Array<Promise<FleetAgeRefetchCheck>> = []

function queueCheck(check: FleetAgeRefetchCheck) {
  responses.push(Promise.resolve(check))
}

function mapData(fleetAgeObservedGeneration: number | null): HomeworldLocatorMapDataResponse {
  return {
    analyticId: 'homeworld-locator',
    nodes: [],
    edges: [],
    fleetAgeObservedGeneration,
  }
}

function createClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  })
}

function createWrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return createElement(QueryClientProvider, { client }, children)
  }
}

async function failMapFetch(client: QueryClient) {
  await client.prefetchQuery({
    queryKey: mapKey,
    queryFn: () => Promise.reject(new Error('turn_fetch_failed')),
  })
}

function renderRefetch(client: QueryClient) {
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const rendered = renderHook(() => useHomeworldFleetAgeRefetch(scope, true), {
    wrapper: createWrapper(client),
  })
  return { invalidate, ...rendered }
}

async function polled(times: number) {
  await waitFor(() => {
    expect(fetchHomeworldFleetAgeRefetch).toHaveBeenCalledTimes(times)
  })
  await act(() => Promise.resolve())
}

async function refetchPoll(client: QueryClient) {
  await client.refetchQueries({ queryKey: pollKey, exact: true })
}

const expectedInvalidation = [{ queryKey: mapKey, exact: true }, { cancelRefetch: false }]

describe('mapRefetchesAfterFleetAgeCheck', () => {
  const served = { kind: 'aggregate', fleetAgeObservedGeneration: 3 } as const

  it('refetches a served aggregate exactly when it is stale', () => {
    const stale = { isStale: true, generation: 4 }
    const current = { isStale: false, generation: 4 }
    expect(mapRefetchesAfterFleetAgeCheck({ served, check: stale, previousGeneration: 4 })).toBe(
      true,
    )
    expect(
      mapRefetchesAfterFleetAgeCheck({ served, check: current, previousGeneration: 1 }),
    ).toBe(false)
  })

  it('refetches an unserved map entry only when the clock generation moves', () => {
    const unserved = { kind: 'unserved' } as const
    const check = { isStale: false, generation: 5 }
    expect(
      mapRefetchesAfterFleetAgeCheck({ served: unserved, check, previousGeneration: null }),
    ).toBe(false)
    expect(
      mapRefetchesAfterFleetAgeCheck({ served: unserved, check, previousGeneration: 5 }),
    ).toBe(false)
    expect(
      mapRefetchesAfterFleetAgeCheck({ served: unserved, check, previousGeneration: 4 }),
    ).toBe(true)
  })
})

describe('useHomeworldFleetAgeRefetch', () => {
  beforeEach(() => {
    useShellStore.setState({ viewMode: 'map' })
    responses.length = 0
    vi.mocked(fetchHomeworldFleetAgeRefetch).mockReset()
    vi.mocked(fetchHomeworldFleetAgeRefetch).mockImplementation(() => {
      const next = responses.shift()
      if (next == null) return new Promise(() => {})
      return next
    })
  })

  it('keys the poll by game, perspective and shown turn', () => {
    expect(pollKey).toEqual([
      'analytic',
      scope.gameId,
      'homeworld-locator',
      'fleet-age-refetch',
      scope.perspective,
      scope.turn,
    ])
  })

  it('sends the served generation and invalidates the map query when it is stale', async () => {
    const client = createClient()
    client.setQueryData(mapKey, mapData(3))
    queueCheck({ isStale: true, generation: 4 })
    const { invalidate } = renderRefetch(client)

    await polled(1)
    expect(fetchHomeworldFleetAgeRefetch).toHaveBeenCalledWith(scope, 3)
    expect(invalidate).toHaveBeenCalledTimes(1)
    expect(invalidate).toHaveBeenCalledWith(...expectedInvalidation)
  })

  it('leaves a current map alone', async () => {
    const client = createClient()
    client.setQueryData(mapKey, mapData(3))
    queueCheck({ isStale: false, generation: 4 })
    const { invalidate } = renderRefetch(client)

    await polled(1)
    expect(client.getQueryData(pollKey)).toEqual({ generation: 4 })
    expect(invalidate).not.toHaveBeenCalled()
  })

  it('does not invalidate while the map query fetches, then does on the same stale answer', async () => {
    const client = createClient()
    client.setQueryData(mapKey, mapData(3))
    let settleMapFetch!: () => void
    const mapFetch = client.fetchQuery({
      queryKey: mapKey,
      queryFn: () =>
        new Promise<HomeworldLocatorMapDataResponse>((resolve) => {
          settleMapFetch = () => resolve(mapData(3))
        }),
    })
    const stale = { isStale: true, generation: 4 }
    queueCheck(stale)
    const { invalidate } = renderRefetch(client)

    await polled(1)
    expect(invalidate).not.toHaveBeenCalled()

    settleMapFetch()
    await mapFetch
    queueCheck(stale)
    await refetchPoll(client)

    expect(fetchHomeworldFleetAgeRefetch).toHaveBeenLastCalledWith(scope, 3)
    expect(invalidate).toHaveBeenCalledTimes(1)
    expect(invalidate).toHaveBeenCalledWith(...expectedInvalidation)
  })

  it('does not invalidate for an answer about a map entry that changed meanwhile', async () => {
    const client = createClient()
    client.setQueryData(mapKey, mapData(3))
    let answer!: (check: FleetAgeRefetchCheck) => void
    responses.push(new Promise((resolve) => (answer = resolve)))
    const { invalidate } = renderRefetch(client)
    await waitFor(() => {
      expect(fetchHomeworldFleetAgeRefetch).toHaveBeenCalledTimes(1)
    })

    client.setQueryData(mapKey, mapData(4))
    await act(async () => answer({ isStale: true, generation: 4 }))

    expect(invalidate).not.toHaveBeenCalled()
  })

  it('polls a failed refetch with data retained without a generation until the clock moves', async () => {
    const client = createClient()
    client.setQueryData(mapKey, mapData(3))
    queueCheck({ isStale: false, generation: 4 })
    const { invalidate } = renderRefetch(client)
    await polled(1)

    await failMapFetch(client)
    expect(client.getQueryData(mapKey)).toEqual(mapData(3))
    queueCheck({ isStale: false, generation: 4 })
    await refetchPoll(client)

    expect(fetchHomeworldFleetAgeRefetch).toHaveBeenLastCalledWith(scope, null)
    expect(invalidate).not.toHaveBeenCalled()

    queueCheck({ isStale: false, generation: 5 })
    await refetchPoll(client)

    expect(fetchHomeworldFleetAgeRefetch).toHaveBeenLastCalledWith(scope, null)
    expect(invalidate).toHaveBeenCalledTimes(1)
    expect(invalidate).toHaveBeenCalledWith(...expectedInvalidation)
  })

  it('recovers a map query that failed with no data once the clock moves', async () => {
    const client = createClient()
    await failMapFetch(client)
    queueCheck({ isStale: false, generation: 2 })
    const { invalidate } = renderRefetch(client)

    await polled(1)
    expect(fetchHomeworldFleetAgeRefetch).toHaveBeenCalledWith(scope, null)
    expect(invalidate).not.toHaveBeenCalled()

    queueCheck({ isStale: false, generation: 3 })
    await refetchPoll(client)

    expect(invalidate).toHaveBeenCalledTimes(1)
    expect(invalidate).toHaveBeenCalledWith(...expectedInvalidation)
  })

  it('skips the request while the map shows no aggregate', async () => {
    const client = createClient()
    client.setQueryData(mapKey, mapData(null))
    const { invalidate } = renderRefetch(client)

    await waitFor(() => {
      expect(client.getQueryData(pollKey)).toEqual({ generation: null })
    })
    expect(fetchHomeworldFleetAgeRefetch).not.toHaveBeenCalled()
    expect(invalidate).not.toHaveBeenCalled()
  })

  it('does not poll in tabular mode', async () => {
    useShellStore.setState({ viewMode: 'tabular' })
    const client = createClient()
    client.setQueryData(mapKey, mapData(3))
    renderRefetch(client)

    await act(() => Promise.resolve())
    expect(fetchHomeworldFleetAgeRefetch).not.toHaveBeenCalled()
    expect(client.getQueryCache().find({ queryKey: pollKey, exact: true })?.isDisabled()).toBe(
      true,
    )
  })

  it('stops polling on a switch to tabular mode and resumes on a switch back to map', async () => {
    const client = createClient()
    client.setQueryData(mapKey, mapData(3))
    queueCheck({ isStale: false, generation: 4 })
    const { invalidate } = renderRefetch(client)
    await polled(1)

    act(() => {
      useShellStore.setState({ viewMode: 'tabular' })
    })
    expect(client.getQueryCache().find({ queryKey: pollKey, exact: true })?.isDisabled()).toBe(
      true,
    )

    queueCheck({ isStale: true, generation: 5 })
    act(() => {
      useShellStore.setState({ viewMode: 'map' })
    })

    await polled(2)
    expect(invalidate).toHaveBeenCalledWith(...expectedInvalidation)
  })
})
