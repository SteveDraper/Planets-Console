import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AnalyticShellScope, CombinedMapData } from '../api/bff'
import type { MapRegionOverlay } from '../api/mapRegionOverlayTypes'
import { FleetStreamPlayersContext } from '../analytics/fleet/fleetStreamPlayersContext'
import { fetchVisibilityHistoryMap } from '../analytics/visibility/api'
import { defaultVisibilityKindPreferences, VISIBILITY_REGION_KINDS } from '../analytics/visibility/kinds'
import { visibilityMapQueryKey } from '../analytics/visibility/mapAnalytic'
import {
  coverageOverlayAt,
  settleQueries,
  visibilityHistoryResponse,
  visibilityMapResponse,
} from '../analytics/visibility/visibilityHistoryTestFixtures'
import { sampleScope } from '../lib/mapAnalyticQueryTestFixtures'
import { useEnabledAnalyticsStore } from '../stores/enabledAnalytics'
import { useVisibilityPreferencesStore } from '../stores/visibilityPreferences'
import { MapGraph } from './MapGraph'

vi.mock('../analytics/visibility/api', () => ({
  fetchVisibilityMap: vi.fn(),
  fetchVisibilityHistoryMap: vi.fn(),
}))

const nextTurn = { ...sampleScope, turn: sampleScope.turn + 1 }

let paintedOverlays: readonly MapRegionOverlay[] = []

vi.mock('./map-graph/MapRegionOverlayPane', () => ({
  MapRegionOverlayPane: ({ regionOverlays }: { regionOverlays: readonly MapRegionOverlay[] }) => {
    paintedOverlays = regionOverlays
    return null
  },
}))

class IdleResizeObserver implements ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

function mapData(regionOverlays: MapRegionOverlay[]): CombinedMapData {
  return {
    nodes: [{ id: 'base-map:1', label: 'A', x: 1, y: 2 }],
    edges: [],
    routeWaypoints: [],
    overlayCircles: [],
    regionOverlays,
    wormholeUnknownEntrances: [],
    homeworldMarkers: [],
    minefields: [],
  }
}

function renderMap(regionOverlays: MapRegionOverlay[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const data = mapData(regionOverlays)
  const mapOf = (analyticScope: AnalyticShellScope, displayMapFrameIsLive: boolean) => (
    <QueryClientProvider client={client}>
      <FleetStreamPlayersContext.Provider value={new Map()}>
        <MapGraph
          data={data}
          analyticScope={analyticScope}
          displayMapFrameIsLive={displayMapFrameIsLive}
          roster={[]}
          onMapZoomChange={() => {}}
          onSetZoomReady={() => {}}
        />
      </FleetStreamPlayersContext.Provider>
    </QueryClientProvider>
  )
  for (const scope of [sampleScope, nextTurn]) {
    client.setQueryData(
      visibilityMapQueryKey(scope),
      visibilityMapResponse(VISIBILITY_REGION_KINDS, regionOverlays)
    )
  }
  const { rerender } = render(mapOf(sampleScope, true))
  return {
    show: (scope: AnalyticShellScope, { isLive }: { isLive: boolean }) =>
      rerender(mapOf(scope, isLive)),
  }
}

const paintedKinds = () => paintedOverlays.map((overlay) => overlay.kind)

describe('MapGraph cumulative visibility', () => {
  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', IdleResizeObserver)
    paintedOverlays = []
    vi.mocked(fetchVisibilityHistoryMap)
      .mockReset()
      .mockImplementation(async (scope) => visibilityHistoryResponse(scope))
    useEnabledAnalyticsStore.setState({ enabledIds: ['visibility'] })
    useVisibilityPreferencesStore.setState({ kinds: defaultVisibilityKindPreferences() })
  })

  it('paints earlier coverage of a kind that covers nothing this turn', async () => {
    renderMap([coverageOverlayAt('ship-scan', 1)])
    await waitFor(() => expect(paintedKinds()).toEqual(['ship-scan']))

    act(() => useVisibilityPreferencesStore.getState().setKindCumulative('wormhole-scan', true))

    await waitFor(() => expect(paintedKinds()).toEqual(['wormhole-scan-cumulative', 'ship-scan']))
  })

  it('keeps every single-turn region when the history fails', async () => {
    vi.mocked(fetchVisibilityHistoryMap).mockRejectedValue(new Error('failed'))
    useVisibilityPreferencesStore.getState().setKindCumulative('wormhole-scan', true)

    renderMap([coverageOverlayAt('ship-scan', 1), coverageOverlayAt('wormhole-scan', 1)])

    await waitFor(() => expect(fetchVisibilityHistoryMap).toHaveBeenCalled())
    await settleQueries()
    expect(paintedKinds()).toEqual(['ship-scan', 'wormhole-scan'])
  })

  it("never paints the next turn's history over the turn still on screen", async () => {
    useVisibilityPreferencesStore.getState().setKindCumulative('wormhole-scan', true)
    const { regionOverlays: shownTurn } = visibilityHistoryResponse(sampleScope)
    const { regionOverlays: loadedTurn } = visibilityHistoryResponse(nextTurn)
    const { show } = renderMap([])
    await waitFor(() => expect(paintedOverlays).toEqual(shownTurn))

    show(nextTurn, { isLive: false })
    await settleQueries()
    expect(fetchVisibilityHistoryMap).toHaveBeenLastCalledWith(nextTurn, expect.anything())
    expect(paintedOverlays).toEqual(shownTurn)

    show(nextTurn, { isLive: true })
    await waitFor(() => expect(paintedOverlays).toEqual(loadedTurn))
  })
})
