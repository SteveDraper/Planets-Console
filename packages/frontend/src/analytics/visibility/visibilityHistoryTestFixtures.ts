import { act } from '@testing-library/react'
import type { AnalyticShellScope, MapDataResponse } from '../../api/bff'
import type { MapRegionOverlay } from '../../api/mapRegionOverlayTypes'
import type { VisibilityMapDataResponse } from './api'
import type { VisibilityRegionKind } from './kinds'

/** An overlay whose one disk sits at ``x``, so a test can tell which turn it came from. */
export function coverageOverlayAt(kind: string, x: number): MapRegionOverlay {
  return {
    kind,
    id: `visibility-${kind}`,
    fillColor: '#ff00ff',
    fillOpacity: 0.28,
    geometry: { type: 'coverage', disks: [{ x, y: 0, radius: 10 }], patches: [] },
  }
}

export function visibilityMapResponse(
  availableRegionKinds: readonly VisibilityRegionKind[],
  regionOverlays: MapRegionOverlay[] = []
): VisibilityMapDataResponse {
  return {
    analyticId: 'visibility',
    nodes: [],
    edges: [],
    regionOverlays,
    availableRegionKinds: [...availableRegionKinds],
  }
}

/** History through ``scope.turn``: one Wormholes disk at x = the turn. */
export function visibilityHistoryResponse(scope: AnalyticShellScope): MapDataResponse {
  return {
    analyticId: 'visibility-history',
    nodes: [],
    edges: [],
    regionOverlays: [coverageOverlayAt('wormhole-scan-cumulative', scope.turn)],
  }
}

/** Run ``change`` and wait until queries have told their readers, which they do on a timer. */
export async function settleQueries(change: () => void = () => {}): Promise<void> {
  await act(async () => {
    change()
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}
