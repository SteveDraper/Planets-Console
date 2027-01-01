import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AnalyticShellScope, MapDataResponse } from '../../api/bff'
import { sampleScope } from '../../lib/mapAnalyticQueryTestFixtures'
import { useVisibilityPreferencesStore } from '../../stores/visibilityPreferences'
import { fetchVisibilityHistoryMap, fetchVisibilityMap } from './api'
import {
  ALWAYS_AVAILABLE_VISIBILITY_REGION_KINDS,
  defaultVisibilityKindPreferences,
  VISIBILITY_REGION_KINDS,
  type CumulativeVisibilityRegionKind,
  type VisibilityRegionKind,
} from './kinds'
import { visibilityMapQueryKey } from './mapAnalytic'
import { useVisibilityHistoryForMapFrame } from './useVisibilityHistoryForMapFrame'
import { useVisibilityHistoryOverlays, visibilityHistoryQuerySpec } from './useVisibilityHistoryOverlays'
import {
  settleQueries,
  visibilityHistoryResponse,
  visibilityMapResponse,
} from './visibilityHistoryTestFixtures'

vi.mock('./api', () => ({ fetchVisibilityMap: vi.fn(), fetchVisibilityHistoryMap: vi.fn() }))

const nextTurn = { ...sampleScope, turn: sampleScope.turn + 1 }
const otherPerspective = { ...sampleScope, perspective: sampleScope.perspective + 1 }

type HookProps = { scope: AnalyticShellScope; fetchEnabled: boolean; isLive: boolean }

function renderHistory(overrides: Partial<HookProps> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const hook = renderHook(
    ({ scope, fetchEnabled, isLive }: HookProps) => ({
      history: useVisibilityHistoryOverlays(scope, fetchEnabled),
      frameOverlays: useVisibilityHistoryForMapFrame({
        analyticScope: scope,
        fetchEnabled,
        displayMapFrameIsLive: isLive,
      }),
    }),
    {
      initialProps: { scope: sampleScope, fetchEnabled: true, isLive: true, ...overrides },
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    }
  )
  return {
    ...hook,
    client,
    show: (props: Partial<HookProps>) =>
      hook.rerender({ scope: sampleScope, fetchEnabled: true, isLive: true, ...props }),
    /** Put a Visibility response in the cache, as the map layer's fetch does. */
    loadVisibility: async (
      scope: AnalyticShellScope = sampleScope,
      kinds: readonly VisibilityRegionKind[] = VISIBILITY_REGION_KINDS
    ) => {
      await settleQueries(() => {
        client.setQueryData(visibilityMapQueryKey(scope), visibilityMapResponse(kinds))
      })
    },
  }
}

function setCumulative(kind: CumulativeVisibilityRegionKind, cumulative = true) {
  act(() => useVisibilityPreferencesStore.getState().setKindCumulative(kind, cumulative))
}

/** History requests that stay open until the test settles them, by turn and perspective. */
function holdHistoryRequests() {
  const requests = new Map<
    string,
    { resolve: (data: MapDataResponse) => void; signal: AbortSignal }
  >()
  const key = (scope: AnalyticShellScope) => `${scope.turn}:${scope.perspective}`
  vi.mocked(fetchVisibilityHistoryMap).mockImplementation(
    (scope, signal) =>
      new Promise((resolve) => requests.set(key(scope), { resolve, signal }))
  )
  return {
    signal: (scope: AnalyticShellScope) => requests.get(key(scope))!.signal,
    finish: async (scope: AnalyticShellScope) => {
      await settleQueries(() => requests.get(key(scope))!.resolve(visibilityHistoryResponse(scope)))
    },
  }
}

const NOT_SHOWN = { overlays: [], isCalculating: false, failure: null }

beforeEach(() => {
  vi.mocked(fetchVisibilityMap).mockReset()
  vi.mocked(fetchVisibilityHistoryMap)
    .mockReset()
    .mockImplementation(async (scope) => visibilityHistoryResponse(scope))
  useVisibilityPreferencesStore.setState({ kinds: defaultVisibilityKindPreferences() })
})

describe('when history is not needed', () => {
  async function expectNoRequest(rendered: ReturnType<typeof renderHistory>) {
    await settleQueries()
    expect(fetchVisibilityHistoryMap).not.toHaveBeenCalled()
    expect(fetchVisibilityMap).not.toHaveBeenCalled()
    expect(rendered.result.current.history).toEqual(NOT_SHOWN)
  }

  it('requests nothing while both toggles are off', async () => {
    const rendered = renderHistory()
    await rendered.loadVisibility()
    await expectNoRequest(rendered)
  })

  it('requests nothing while Visibility is not shown', async () => {
    setCumulative('wormhole-scan')
    const rendered = renderHistory({ fetchEnabled: false })
    await rendered.loadVisibility()
    await expectNoRequest(rendered)
  })

  it('requests nothing for a cumulative kind that is switched off', async () => {
    setCumulative('wormhole-scan')
    useVisibilityPreferencesStore.getState().setKindEnabled('wormhole-scan', false)
    const rendered = renderHistory()
    await rendered.loadVisibility()
    await expectNoRequest(rendered)
  })

  it('requests nothing for a kind this game does not have', async () => {
    setCumulative('planet-scan')
    const rendered = renderHistory()
    await rendered.loadVisibility(sampleScope, ALWAYS_AVAILABLE_VISIBILITY_REGION_KINDS)
    await expectNoRequest(rendered)
  })

  it("requests nothing until the turn's own Visibility has loaded", async () => {
    setCumulative('wormhole-scan')
    const rendered = renderHistory()
    await rendered.loadVisibility(nextTurn)
    await expectNoRequest(rendered)
  })
})

describe('when a kind is cumulative', () => {
  it('is calculating, then gives the overlays, in one request for every reader', async () => {
    const requests = holdHistoryRequests()
    setCumulative('wormhole-scan')
    const { result, loadVisibility } = renderHistory()
    await loadVisibility()

    expect(result.current.history).toEqual({ overlays: [], isCalculating: true, failure: null })

    await requests.finish(sampleScope)
    await waitFor(() => expect(result.current.history.isCalculating).toBe(false))
    const { regionOverlays } = visibilityHistoryResponse(sampleScope)
    expect(result.current.history.overlays).toEqual(regionOverlays)
    expect(result.current.frameOverlays).toEqual(regionOverlays)
    expect(fetchVisibilityHistoryMap).toHaveBeenCalledTimes(1)
  })

  it('gives the error and no overlays on failure, and tries again when toggled', async () => {
    vi.mocked(fetchVisibilityHistoryMap).mockRejectedValueOnce(new Error('turn 3'))
    setCumulative('wormhole-scan')
    const { result, loadVisibility } = renderHistory()
    await loadVisibility()

    await waitFor(() => expect(result.current.history.failure?.error.message).toBe('turn 3'))
    expect(result.current.history.overlays).toEqual([])
    expect(result.current.history.isCalculating).toBe(false)

    setCumulative('wormhole-scan', false)
    expect(result.current.history).toEqual(NOT_SHOWN)
    setCumulative('wormhole-scan')
    await waitFor(() => expect(result.current.history.overlays).toHaveLength(1))
    expect(result.current.history.failure).toBeNull()
  })

  it.each([
    ['the first request', false],
    ['a refetch of a loaded history', true],
  ])('retries once, without the old error, after %s fails', async (_failed, wasLoaded) => {
    setCumulative('wormhole-scan')
    const { result, client, loadVisibility } = renderHistory()
    const { queryKey } = visibilityHistoryQuerySpec(sampleScope, true)
    if (wasLoaded) {
      await loadVisibility()
      await waitFor(() => expect(result.current.frameOverlays).toHaveLength(1))
    }
    vi.mocked(fetchVisibilityHistoryMap).mockRejectedValueOnce(new Error('turn 3'))
    if (wasLoaded) await settleQueries(() => void client.invalidateQueries({ queryKey }))
    else await loadVisibility()
    await waitFor(() => expect(result.current.history.failure?.error.message).toBe('turn 3'))

    const requests = holdHistoryRequests()
    vi.mocked(fetchVisibilityHistoryMap).mockClear()
    const { retry } = result.current.history.failure!
    await settleQueries(() => {
      retry()
      retry()
    })
    expect(result.current.history).toEqual({ overlays: [], isCalculating: true, failure: null })
    expect(result.current.frameOverlays).toEqual([])
    expect(fetchVisibilityHistoryMap).toHaveBeenCalledTimes(1)
    expect(requests.signal(sampleScope).aborted).toBe(false)

    await requests.finish(sampleScope)
    const { regionOverlays } = visibilityHistoryResponse(sampleScope)
    await waitFor(() => expect(result.current.frameOverlays).toEqual(regionOverlays))
    expect(result.current.history.failure).toBeNull()
  })

  it('shows nothing once the toggle goes off, even if its request then finishes', async () => {
    const requests = holdHistoryRequests()
    setCumulative('wormhole-scan')
    const { result, loadVisibility } = renderHistory()
    await loadVisibility()

    setCumulative('wormhole-scan', false)
    await requests.finish(sampleScope)

    expect(result.current.history).toEqual(NOT_SHOWN)
    expect(result.current.frameOverlays).toEqual([])
  })

  it.each([
    ['turn', nextTurn],
    ['perspective', otherPerspective],
  ])('ends the request of the %s that is no longer shown', async (_changed, nextScope) => {
    const requests = holdHistoryRequests()
    setCumulative('wormhole-scan')
    const { result, loadVisibility, show } = renderHistory()
    await loadVisibility()
    expect(requests.signal(sampleScope).aborted).toBe(false)

    show({ scope: nextScope })
    await loadVisibility(nextScope)
    expect(requests.signal(sampleScope).aborted).toBe(true)
    await requests.finish(sampleScope)
    expect(result.current.history.overlays).toEqual([])
    expect(result.current.history.isCalculating).toBe(true)

    await requests.finish(nextScope)
    await waitFor(() =>
      expect(result.current.history.overlays).toEqual(
        visibilityHistoryResponse(nextScope).regionOverlays
      )
    )
  })
})

describe('the overlays of the map frame on screen', () => {
  const overlaysOf = (scope: AnalyticShellScope) => visibilityHistoryResponse(scope).regionOverlays

  it('stay with a retained frame until the next turn is on screen', async () => {
    const requests = holdHistoryRequests()
    setCumulative('wormhole-scan')
    const { result, loadVisibility, show } = renderHistory()
    await loadVisibility()
    await requests.finish(sampleScope)
    await waitFor(() => expect(result.current.frameOverlays).toEqual(overlaysOf(sampleScope)))

    show({ scope: nextTurn, isLive: false })
    await loadVisibility(nextTurn)
    await requests.finish(nextTurn)
    await waitFor(() => expect(result.current.history.overlays).toEqual(overlaysOf(nextTurn)))
    expect(result.current.frameOverlays).toEqual(overlaysOf(sampleScope))

    show({ scope: nextTurn, isLive: true })
    expect(result.current.frameOverlays).toEqual(overlaysOf(nextTurn))
  })

  it("drop the earlier turn's history when the next turn is on screen without its own", async () => {
    const requests = holdHistoryRequests()
    setCumulative('wormhole-scan')
    const { result, loadVisibility, show } = renderHistory()
    await loadVisibility()
    await requests.finish(sampleScope)
    await waitFor(() => expect(result.current.frameOverlays).toHaveLength(1))

    show({ scope: nextTurn, isLive: false })
    await loadVisibility(nextTurn)
    show({ scope: nextTurn, isLive: true })

    expect(result.current.frameOverlays).toEqual([])
  })
})
