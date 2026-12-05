import { QueryClient, QueryClientProvider, QueryObserver } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AnalyticShellScope, TurnEnsureResult } from '../api/bff'
import { invalidateShellGameQueries } from '../shell/invalidateShellGameQueries'
import { turnEnsureQueryKey } from '../shell/shellContext'
import { useComputeDiagnosticsStore } from '../stores/computeDiagnostics'
import {
  recordClientStreamLifecycle,
  usePerPlayerAnalyticStream,
  type PerPlayerAnalyticStreamPolicy,
} from './usePerPlayerAnalyticStream'

const scope: AnalyticShellScope = {
  gameId: '628580',
  turn: 8,
  perspective: 1,
}

type TestEvent = { type: string; playerId?: number | null; detail?: string }
type TestRef = { complete: boolean; failed: boolean; detail: string | null }
type TestPublished = { status: 'pending' | 'ok' | 'failed'; detail: string | null }

function makePolicy(
  connectUntilComplete: PerPlayerAnalyticStreamPolicy<
    TestEvent,
    TestRef,
    TestPublished
  >['connectUntilComplete']
): PerPlayerAnalyticStreamPolicy<TestEvent, TestRef, TestPublished> {
  return {
    initialRefState: () => ({ complete: false, failed: false, detail: null }),
    reduceRefState: (current, event) => {
      if (event.type === 'complete') {
        return { complete: true, failed: false, detail: null }
      }
      if (event.type === 'error') {
        return { complete: true, failed: true, detail: event.detail ?? 'error' }
      }
      return current
    },
    isRefStateComplete: (state) => state.complete,
    publishedFromRefState: (_playerId, state) => {
      if (state.failed) {
        return { status: 'failed', detail: state.detail }
      }
      if (state.complete) {
        return { status: 'ok', detail: null }
      }
      return { status: 'pending', detail: null }
    },
    seedPublishedOnNewConnection: (playerIds) => {
      const seeded = new Map<number, TestPublished>()
      for (const playerId of playerIds) {
        seeded.set(playerId, { status: 'pending', detail: null })
      }
      return seeded
    },
    streamFailureEvent: (playerId, summary) => ({
      type: 'error',
      playerId,
      detail: summary,
    }),
    connectUntilComplete,
    incompleteExhaustedMessage: 'stream ended incomplete',
  }
}

function renderStreamHook<Result>(
  renderCallback: () => Result,
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
) {
  return renderHook(renderCallback, {
    wrapper: ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children),
  })
}

const sampleEntry = {
  streamId: 'test',
  connectionKey: 'test:scope:8,9',
  generation: 1,
  lastEventAt: '2026-07-09T12:00:00.000Z',
  lastEventType: 'row',
  lastConnectResult: null,
} as const

describe('recordClientStreamLifecycle', () => {
  beforeEach(() => {
    useComputeDiagnosticsStore.setState({
      enabled: false,
      freezeStatus: null,
      snapshot: null,
      clientStreams: [],
    })
  })

  it('does not upsert when compute diagnostics are disabled', () => {
    recordClientStreamLifecycle(sampleEntry)
    expect(useComputeDiagnosticsStore.getState().clientStreams).toEqual([])
  })

  it('upserts when compute diagnostics are enabled', () => {
    useComputeDiagnosticsStore.getState().setEnabled(true)
    recordClientStreamLifecycle(sampleEntry)
    expect(useComputeDiagnosticsStore.getState().clientStreams).toEqual([sampleEntry])
  })
})

describe('usePerPlayerAnalyticStream under compute diagnostics freeze', () => {
  beforeEach(() => {
    useComputeDiagnosticsStore.setState({
      enabled: true,
      freezeStatus: {
        shell: scope,
        freezeArmed: true,
        allowlistedPlayerIds: [],
      },
      snapshot: null,
      clientStreams: [],
    })
  })

  it('subscribes every player even with an empty focus allowlist', async () => {
    const connectUntilComplete = vi.fn(
      (_scope: AnalyticShellScope, _playerIds: number[]) =>
        new Promise<'ok'>(() => {})
    )
    const policy = makePolicy(connectUntilComplete)

    const { result } = renderStreamHook(() =>
      usePerPlayerAnalyticStream({
        streamId: 'test',
        scope,
        enabled: true,
        playerIdsKey: '3,7,11',
        policy,
      })
    )

    await waitFor(() => {
      expect(connectUntilComplete).toHaveBeenCalledTimes(1)
    })
    expect(connectUntilComplete.mock.calls[0][1]).toEqual([3, 7, 11])
    for (const playerId of [3, 7, 11]) {
      expect(result.current.publishedByPlayerId.get(playerId)).toEqual({
        status: 'pending',
        detail: null,
      })
    }
  })

  it('does not reconnect when the freeze status changes', async () => {
    const connectUntilComplete = vi.fn(
      (_scope: AnalyticShellScope, _playerIds: number[]) =>
        new Promise<'ok'>(() => {})
    )
    const policy = makePolicy(connectUntilComplete)

    renderStreamHook(() =>
      usePerPlayerAnalyticStream({
        streamId: 'test',
        scope,
        enabled: true,
        playerIdsKey: '3,7',
        policy,
      })
    )
    await waitFor(() => {
      expect(connectUntilComplete).toHaveBeenCalledTimes(1)
    })

    act(() => {
      useComputeDiagnosticsStore.getState().setFreezeStatus({
        shell: scope,
        freezeArmed: true,
        allowlistedPlayerIds: [3],
      })
    })

    expect(connectUntilComplete).toHaveBeenCalledTimes(1)
  })

  it('marks rows failed when the stream ends incomplete', async () => {
    const connectUntilComplete = vi.fn(async () => 'incomplete_exhausted' as const)
    const policy = makePolicy(connectUntilComplete)

    const { result } = renderStreamHook(() =>
      usePerPlayerAnalyticStream({
        streamId: 'test',
        scope,
        enabled: true,
        playerIdsKey: '3,7',
        policy,
      })
    )

    await waitFor(() => {
      expect(result.current.publishedByPlayerId.get(3)?.status).toBe('failed')
    })
    expect(result.current.publishedByPlayerId.get(7)?.status).toBe('failed')
  })
})

describe('usePerPlayerAnalyticStream client stream rows', () => {
  beforeEach(() => {
    useComputeDiagnosticsStore.setState({
      enabled: true,
      freezeStatus: null,
      snapshot: null,
      clientStreams: [],
    })
  })

  it('keeps separate clientStreams rows for different streamIds', async () => {
    const connectUntilComplete = vi.fn(async () => 'ok' as const)
    const policy = makePolicy(connectUntilComplete)

    renderStreamHook(() => {
      usePerPlayerAnalyticStream({
        streamId: 'fleet',
        scope,
        enabled: true,
        playerIdsKey: '3,7',
        policy,
      })
      usePerPlayerAnalyticStream({
        streamId: 'scores',
        scope,
        enabled: true,
        playerIdsKey: '3,7',
        policy,
      })
    })

    await waitFor(() => {
      const streams = useComputeDiagnosticsStore.getState().clientStreams
      expect(streams).toHaveLength(2)
    })

    const streams = useComputeDiagnosticsStore.getState().clientStreams
    const byStreamId = Object.fromEntries(streams.map((entry) => [entry.streamId, entry]))
    expect(byStreamId.fleet?.connectionKey.startsWith('fleet:')).toBe(true)
    expect(byStreamId.scores?.connectionKey.startsWith('scores:')).toBe(true)
  })
})

describe('usePerPlayerAnalyticStream on a turn-content change', () => {
  const turnKey = turnEnsureQueryKey(scope, 'Alice', 0)

  beforeEach(() => {
    useComputeDiagnosticsStore.setState({
      enabled: false,
      freezeStatus: null,
      snapshot: null,
      clientStreams: [],
    })
  })

  function turnEnsureResult(turnContentFingerprint: string): TurnEnsureResult {
    return {
      ready: true,
      turnUsernamesByPlayerId: new Map(),
      turnRelations: [],
      turnContentFingerprint,
    }
  }

  /**
   * A client holding an observed turn ensure for the scope, answered with `pre-host` content.
   * Each refetch stays pending until `settleTurnRefetch` answers it with the given content.
   */
  function clientWithObservedTurnEnsure() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(turnKey, turnEnsureResult('pre-host'))
    let settlePending: (fingerprint: string) => void = () => {}
    const observer = new QueryObserver(client, {
      queryKey: turnKey,
      queryFn: () =>
        new Promise<TurnEnsureResult>((resolve) => {
          settlePending = (fingerprint) => resolve(turnEnsureResult(fingerprint))
        }),
      staleTime: Infinity,
    })
    const unsubscribe = observer.subscribe(() => {})
    return {
      client,
      settleTurnRefetch: (fingerprint: string) => settlePending(fingerprint),
      unsubscribe,
    }
  }

  async function renderConnectedStream(client: QueryClient) {
    const connectUntilComplete = vi.fn(() => new Promise<'ok'>(() => {}))
    renderStreamHook(
      () =>
        usePerPlayerAnalyticStream({
          streamId: 'test',
          scope,
          enabled: true,
          playerIdsKey: '3,7',
          policy: makePolicy(connectUntilComplete),
        }),
      client
    )
    await waitFor(() => {
      expect(connectUntilComplete).toHaveBeenCalledTimes(1)
    })
    return connectUntilComplete
  }

  it('reconnects once the refetched ensure returns re-stored turn content', async () => {
    const { client, settleTurnRefetch, unsubscribe } = clientWithObservedTurnEnsure()
    // An older answer under another login keeps the superseded content; the newest answer wins.
    client.setQueryData(turnEnsureQueryKey(scope, 'Bob', 0), turnEnsureResult('pre-host'), {
      updatedAt: 1,
    })
    const connectUntilComplete = await renderConnectedStream(client)

    let invalidation!: Promise<void>
    act(() => {
      invalidation = invalidateShellGameQueries(client, scope.gameId, 'turns-changed')
    })
    await act(() => Promise.resolve())
    expect(connectUntilComplete).toHaveBeenCalledTimes(1)

    await act(async () => {
      settleTurnRefetch('host')
      await invalidation
    })

    expect(connectUntilComplete).toHaveBeenCalledTimes(2)
    unsubscribe()
  })

  it('does not reconnect when the refetched ensure returns the same turn content', async () => {
    const { client, settleTurnRefetch, unsubscribe } = clientWithObservedTurnEnsure()
    const connectUntilComplete = await renderConnectedStream(client)

    await act(async () => {
      const invalidation = invalidateShellGameQueries(client, scope.gameId, 'turns-changed')
      await Promise.resolve()
      settleTurnRefetch('pre-host')
      await invalidation
    })

    expect(connectUntilComplete).toHaveBeenCalledTimes(1)
    unsubscribe()
  })

  it('does not reconnect when the game info is unchanged', async () => {
    const { client, unsubscribe } = clientWithObservedTurnEnsure()
    const connectUntilComplete = await renderConnectedStream(client)

    await act(() => invalidateShellGameQueries(client, scope.gameId, 'unchanged'))

    expect(connectUntilComplete).toHaveBeenCalledTimes(1)
    unsubscribe()
  })

  it('does not reconnect when the same turn content is ensured under new credentials', async () => {
    const { client, unsubscribe } = clientWithObservedTurnEnsure()
    const connectUntilComplete = await renderConnectedStream(client)

    act(() => {
      client.setQueryData(turnEnsureQueryKey(scope, 'Alice', 1), turnEnsureResult('pre-host'))
    })

    expect(connectUntilComplete).toHaveBeenCalledTimes(1)
    unsubscribe()
  })
})
