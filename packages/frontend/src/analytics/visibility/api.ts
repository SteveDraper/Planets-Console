import { fetchAnalyticMapWire, type AnalyticShellScope, type MapDataResponse } from '../../api/bff'
import { normalizeMapDataResponse } from '../../api/normalizeMapDataResponse'
import { VISIBILITY_ANALYTIC_ID, VISIBILITY_HISTORY_ANALYTIC_ID } from '../mapAnalyticIds'
import { visibilityMapWireSchema, type VisibilityMapWire } from './wireSchema'

/** The Visibility map layer: the shared map shape plus the kinds this game has. */
export type VisibilityMapDataResponse = MapDataResponse & VisibilityMapWire

export async function fetchVisibilityMap(
  scope: AnalyticShellScope
): Promise<VisibilityMapDataResponse> {
  const raw = await fetchAnalyticMapWire(VISIBILITY_ANALYTIC_ID, scope)
  const parsed = visibilityMapWireSchema.safeParse(raw)
  if (!parsed.success) {
    throw new Error('Visibility map response has no valid availableRegionKinds')
  }
  return { ...normalizeMapDataResponse(raw), ...parsed.data }
}

/**
 * Everywhere each cumulative kind covered on any turn through ``scope.turn``. A first
 * request can take minutes, so ``signal`` must end it once nothing shows its result:
 * the browser allows few requests at a time, and the other map layers need them.
 */
export async function fetchVisibilityHistoryMap(
  scope: AnalyticShellScope,
  signal: AbortSignal
): Promise<MapDataResponse> {
  return normalizeMapDataResponse(
    await fetchAnalyticMapWire(VISIBILITY_HISTORY_ANALYTIC_ID, scope, signal)
  )
}
