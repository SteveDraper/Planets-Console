import { fetchAnalyticMapWire, type AnalyticShellScope, type MapDataResponse } from '../../api/bff'
import { normalizeMapDataResponse } from '../../api/normalizeMapDataResponse'
import { VISIBILITY_ANALYTIC_ID } from '../mapAnalyticIds'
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
