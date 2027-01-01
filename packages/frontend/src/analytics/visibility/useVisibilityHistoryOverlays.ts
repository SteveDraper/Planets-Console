import { queryOptions, useQuery } from '@tanstack/react-query'
import type { AnalyticShellScope } from '../../api/bff'
import type { MapRegionOverlay } from '../../api/mapRegionOverlayTypes'
import { analyticQueryKey } from '../../lib/analyticScopeKey'
import { useVisibilityPreferencesStore } from '../../stores/visibilityPreferences'
import { VISIBILITY_HISTORY_ANALYTIC_ID } from '../mapAnalyticIds'
import { fetchVisibilityHistoryMap } from './api'
import { CUMULATIVE_VISIBILITY_REGION_KINDS } from './kinds'
import { visibilityMapQuerySpec } from './mapAnalytic'

const NO_OVERLAYS: readonly MapRegionOverlay[] = []

/** Sole owner of the Visibility history query key and queryFn. */
export function visibilityHistoryQuerySpec(
  analyticScope: AnalyticShellScope | null,
  fetchEnabled: boolean
) {
  return queryOptions({
    queryKey: analyticQueryKey(
      analyticScope,
      VISIBILITY_HISTORY_ANALYTIC_ID,
      'map',
      analyticScope
    ),
    queryFn: async ({ signal }) => {
      if (analyticScope == null) {
        throw new Error('Visibility history query requires analytic scope')
      }
      return fetchVisibilityHistoryMap(analyticScope, signal)
    },
    enabled: fetchEnabled && analyticScope != null,
  })
}

export type VisibilityHistory = {
  /** Empty unless the history of this scope is needed and loaded. */
  overlays: readonly MapRegionOverlay[]
  isCalculating: boolean
  error: Error | null
}

const NOT_NEEDED: VisibilityHistory = {
  overlays: NO_OVERLAYS,
  isCalculating: false,
  error: null,
}

/**
 * Cumulative Visibility overlays for ``analyticScope``. ``fetchEnabled`` says whether
 * Visibility is shown at all.
 *
 * Requests nothing unless a kind is enabled, cumulative and available in this game. The
 * scope's own Visibility response says which are available, and proves its turn is stored.
 */
export function useVisibilityHistoryOverlays(
  analyticScope: AnalyticShellScope | null,
  fetchEnabled: boolean
): VisibilityHistory {
  const kinds = useVisibilityPreferencesStore((s) => s.kinds)
  const visibility = useQuery(visibilityMapQuerySpec(analyticScope, false))
  const isNeeded =
    fetchEnabled &&
    visibility.isSuccess &&
    CUMULATIVE_VISIBILITY_REGION_KINDS.some(
      (kind) =>
        kinds[kind].enabled &&
        kinds[kind].cumulative &&
        visibility.data.availableRegionKinds.includes(kind)
    )
  const history = useQuery(visibilityHistoryQuerySpec(analyticScope, isNeeded))

  if (!isNeeded) return NOT_NEEDED
  return {
    overlays: (history.isSuccess ? history.data.regionOverlays : null) ?? NO_OVERLAYS,
    isCalculating: history.isPending,
    error: history.error,
  }
}
