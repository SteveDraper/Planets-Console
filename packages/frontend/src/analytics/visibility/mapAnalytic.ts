import { analyticQueryKey } from '../../lib/analyticScopeKey'
import type {
  MapAnalyticQueryContext,
  MapAnalyticQuerySpec,
  MapAnalyticRegistration,
} from '../mapAnalyticRegistry'
import { VISIBILITY_ANALYTIC_ID } from '../mapAnalyticIds'
import { fetchVisibilityMap, type VisibilityMapDataResponse } from './api'

export type VisibilityMapQuerySpec = MapAnalyticQuerySpec & {
  queryKey: ReturnType<typeof visibilityMapQueryKey>
  queryFn: () => Promise<VisibilityMapDataResponse>
}

export function visibilityMapQueryKey(analyticScope: MapAnalyticQueryContext['analyticScope']) {
  return analyticQueryKey(analyticScope, VISIBILITY_ANALYTIC_ID, 'map', analyticScope)
}

/**
 * Sole owner of the Visibility map query key and queryFn. The map registration and
 * ``useAvailableVisibilityKinds`` both use it, so map and tile share one cache entry.
 */
export function visibilityMapQuerySpec(
  analyticScope: MapAnalyticQueryContext['analyticScope'],
  analyticFetchEnabled: boolean
): VisibilityMapQuerySpec {
  return {
    queryKey: visibilityMapQueryKey(analyticScope),
    queryFn: async () => {
      if (analyticScope == null) {
        throw new Error('Visibility map query requires analytic scope')
      }
      return fetchVisibilityMap(analyticScope)
    },
    enabled: analyticFetchEnabled && analyticScope != null,
  }
}

/**
 * Visibility analytic: merge Core hybrid ``regionOverlays`` into the combined map.
 * Client kind toggles and colors are applied at render time.
 */
export const visibilityMapAnalytic: MapAnalyticRegistration = {
  buildQuerySpec(context) {
    return visibilityMapQuerySpec(context.analyticScope, context.analyticFetchEnabled)
  },
  mergeLayer(data, context) {
    const overlays = data.regionOverlays
    if (overlays == null || overlays.length === 0) return
    context.regionOverlays.push(...overlays)
  },
}
