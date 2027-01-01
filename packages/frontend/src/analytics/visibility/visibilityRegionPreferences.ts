import type { MapRegionOverlay } from '../../api/mapRegionOverlayTypes'
import {
  isVisibilityRegionKind,
  regionKindOfCumulativeOverlay,
  type VisibilityKindPreferences,
  type VisibilityRegionKind,
} from './kinds'

function withFillColor(overlay: MapRegionOverlay, fillColor: string): MapRegionOverlay {
  return fillColor === overlay.fillColor ? overlay : { ...overlay, fillColor }
}

/**
 * Filter disabled kinds, choose single-turn or cumulative per kind, and apply client
 * color overrides for Visibility overlays. Other overlays pass through.
 *
 * ``historyOverlays`` is empty until the cumulative history is loaded, and a kind it
 * does not cover keeps its single-turn overlay. Cumulative regions are the widest, so
 * they come first and paint beneath the rest.
 */
export function applyVisibilityRegionPreferences(
  overlays: readonly MapRegionOverlay[],
  historyOverlays: readonly MapRegionOverlay[],
  preferences: VisibilityKindPreferences
): MapRegionOverlay[] {
  const result: MapRegionOverlay[] = []
  const cumulativeKinds = new Set<VisibilityRegionKind>()
  for (const overlay of historyOverlays) {
    const kind = regionKindOfCumulativeOverlay(overlay.kind)
    if (kind == null) continue
    const preference = preferences[kind]
    if (!preference.enabled || !preference.cumulative) continue
    cumulativeKinds.add(kind)
    result.push(withFillColor(overlay, preference.fillColor))
  }
  for (const overlay of overlays) {
    if (!isVisibilityRegionKind(overlay.kind)) {
      result.push(overlay)
      continue
    }
    const preference = preferences[overlay.kind]
    if (!preference.enabled || cumulativeKinds.has(overlay.kind)) continue
    result.push(withFillColor(overlay, preference.fillColor))
  }
  return result
}
