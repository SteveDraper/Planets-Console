import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AnalyticShellScope } from '../api/bff'
import { invalidateShellGameQueries } from '../shell/invalidateShellGameQueries'
import { turnEnsureQueryKey, type TurnEnsureResult } from '../shell/shellContext'
import { TurnContentFingerprintContext } from '../shell/turnContentFingerprintContext'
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

    const { result } = renderHook(() =>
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

    renderHook(() =>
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

    const { result } = renderHook(() =>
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

    renderHook(() => {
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
    return { turnUsernamesByPlayerId: new Map(), turnRelations: [], turnContentFingerprint }
  }

  /**
   * Renders a connected stream under the fingerprint of the shell's turn ensure for the scope,
   * provided as the shell provides it. The ensure has answered `pre-host` content; each refetch
   * stays pending until `settleTurnRefetch` answers it with the given content, and
   * `waitForRefetchedAnswerRendered` resolves once the provider has rendered that answer.
   */
  async function renderStreamUnderShellTurnEnsure() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(turnKey, turnEnsureResult('pre-host'))
    let settlePending: (fingerprint: string) => void = () => {}
    const queryFn = () =>
      new Promise<TurnEnsureResult>((resolve) => {
        settlePending = (fingerprint) => resolve(turnEnsureResult(fingerprint))
      })
    const renderedAnswers = new Set<TurnEnsureResult>()
    function ShellTurnEnsure({ children }: { children: ReactNode }) {
      const { data } = useQuery({ queryKey: turnKey, queryFn, staleTime: Infinity })
      if (data != null) {
        renderedAnswers.add(data)
      }
      return createElement(
        TurnContentFingerprintContext.Provider,
        { value: data?.turnContentFingerprint ?? null },
        children
      )
    }
    const connectUntilComplete = vi.fn(() => new Promise<'ok'>(() => {}))
    renderHook(
      () =>
        usePerPlayerAnalyticStream({
          streamId: 'test',
          scope,
          enabled: true,
          playerIdsKey: '3,7',
          policy: makePolicy(connectUntilComplete),
        }),
      {
        wrapper: ({ children }: { children: ReactNode }) =>
          createElement(
            QueryClientProvider,
            { client },
            createElement(ShellTurnEnsure, null, children)
          ),
      }
    )
    await waitFor(() => {
      expect(connectUntilComplete).toHaveBeenCalledTimes(1)
    })
    return {
      client,
      connectUntilComplete,
      settleTurnRefetch: (fingerprint: string) => settlePending(fingerprint),
      waitForRefetchedAnswerRendered: () =>
        waitFor(() => {
          expect(renderedAnswers.size).toBe(2)
        }),
    }
  }

  it('reconnects once the refetched ensure returns re-stored turn content', async () => {
    const { client, connectUntilComplete, settleTurnRefetch, waitForRefetchedAnswerRendered } =
      await renderStreamUnderShellTurnEnsure()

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
    await waitForRefetchedAnswerRendered()

    expect(connectUntilComplete).toHaveBeenCalledTimes(2)
  })

  it('does not reconnect when the refetched ensure returns the same turn content', async () => {
    const { client, connectUntilComplete, settleTurnRefetch, waitForRefetchedAnswerRendered } =
      await renderStreamUnderShellTurnEnsure()

    await act(async () => {
      const invalidation = invalidateShellGameQueries(client, scope.gameId, 'turns-changed')
      await Promise.resolve()
      settleTurnRefetch('pre-host')
      await invalidation
    })
    await waitForRefetchedAnswerRendered()

    expect(connectUntilComplete).toHaveBeenCalledTimes(1)
  })

  it('does not reconnect when the game info is unchanged', async () => {
    const { client, connectUntilComplete } = await renderStreamUnderShellTurnEnsure()

    await act(() => invalidateShellGameQueries(client, scope.gameId, 'unchanged'))

    expect(connectUntilComplete).toHaveBeenCalledTimes(1)
  })
})

describe('usePerPlayerAnalyticStream on a reconnect key change', () => {
  it('reconnects and reseeds its rows once per new key', async () => {
    const signals: AbortSignal[] = []
    const connectUntilComplete = vi.fn(
      (
        _scope: AnalyticShellScope,
        _playerIds: number[],
        handlers: { signal: AbortSignal; onEvent: (event: TestEvent) => void }
      ) => {
        signals.push(handlers.signal)
        if (signals.length === 1) {
          handlers.onEvent({ type: 'complete', playerId: 3 })
        }
        return new Promise<'ok'>(() => {})
      }
    )
    const policy = makePolicy(connectUntilComplete)
    const { result, rerender } = renderHook(
      ({ reconnectKey }: { reconnectKey?: string }) =>
        usePerPlayerAnalyticStream({
          streamId: 'test',
          scope,
          enabled: true,
          playerIdsKey: '3,7',
          reconnectKey,
          policy,
        }),
      { initialProps: { reconnectKey: 'first' } }
    )
    await waitFor(() => {
      expect(result.current.publishedByPlayerId.get(3)?.status).toBe('ok')
    })

    rerender({ reconnectKey: 'first' })
    expect(connectUntilComplete).toHaveBeenCalledTimes(1)

    rerender({ reconnectKey: 'second' })
    expect(connectUntilComplete).toHaveBeenCalledTimes(2)
    expect(signals.map((signal) => signal.aborted)).toEqual([true, false])
    expect(result.current.publishedByPlayerId.get(3)?.status).toBe('pending')
  })
})

describe('usePerPlayerAnalyticStream on a policy change', () => {
  beforeEach(() => {
    useComputeDiagnosticsStore.setState({
      enabled: false,
      freezeStatus: null,
      snapshot: null,
      clientStreams: [],
    })
  })

  it('routes an event after a policy change through the new policy without reconnecting', async () => {
    let emitEvent: (event: TestEvent) => void = () => {}
    const connectWithFirstPolicy = vi.fn(
      (
        _scope: AnalyticShellScope,
        _playerIds: number[],
        handlers: { onEvent: (event: TestEvent) => void }
      ) => {
        emitEvent = handlers.onEvent
        return new Promise<'ok'>(() => {})
      }
    )
    const firstPolicy = makePolicy(connectWithFirstPolicy)
    const connectWithSecondPolicy = vi.fn(() => new Promise<'ok'>(() => {}))
    const secondPolicy: PerPlayerAnalyticStreamPolicy<TestEvent, TestRef, TestPublished> = {
      ...makePolicy(connectWithSecondPolicy),
      publishedFromRefState: (_playerId, state) => ({
        status: state.complete ? 'ok' : 'pending',
        detail: 'second policy',
      }),
    }

    const { result, rerender } = renderHook(
      ({ policy }) =>
        usePerPlayerAnalyticStream({
          streamId: 'test',
          scope,
          enabled: true,
          playerIdsKey: '3,7',
          policy,
        }),
      { initialProps: { policy: firstPolicy } }
    )
    await waitFor(() => {
      expect(connectWithFirstPolicy).toHaveBeenCalledTimes(1)
    })

    rerender({ policy: secondPolicy })
    act(() => {
      emitEvent({ type: 'complete', playerId: 3 })
    })

    expect(result.current.publishedByPlayerId.get(3)).toEqual({
      status: 'ok',
      detail: 'second policy',
    })
    expect(connectWithFirstPolicy).toHaveBeenCalledTimes(1)
    expect(connectWithSecondPolicy).not.toHaveBeenCalled()
  })
})
