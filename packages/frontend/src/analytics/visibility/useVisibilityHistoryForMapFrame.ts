import { useState } from 'react'
import type { AnalyticShellScope } from '../../api/bff'
import type { MapRegionOverlay } from '../../api/mapRegionOverlayTypes'
import { useVisibilityHistoryOverlays } from './useVisibilityHistoryOverlays'

export type UseVisibilityHistoryForMapFrameOptions = {
  analyticScope: AnalyticShellScope
  /** Whether Visibility is shown on the map. */
  fetchEnabled: boolean
  /** False while the map still shows the frame of the turn before ``analyticScope``'s. */
  displayMapFrameIsLive: boolean
}

/**
 * The cumulative overlays that belong to the map frame on screen. A retained frame keeps
 * the overlays it was last shown with, so one turn's history never covers another's map.
 */
export function useVisibilityHistoryForMapFrame({
  analyticScope,
  fetchEnabled,
  displayMapFrameIsLive,
}: UseVisibilityHistoryForMapFrameOptions): readonly MapRegionOverlay[] {
  const { overlays } = useVisibilityHistoryOverlays(analyticScope, fetchEnabled)
  const [frameOverlays, setFrameOverlays] = useState(overlays)
  if (!displayMapFrameIsLive) return frameOverlays
  if (frameOverlays !== overlays) setFrameOverlays(overlays)
  return overlays
}
