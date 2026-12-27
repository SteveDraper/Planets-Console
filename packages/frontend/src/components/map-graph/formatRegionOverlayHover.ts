/**
 * Kind-dispatch for region-overlay hover lines (UI copy lives with analytics).
 */

import type { MapRegionOverlay } from '../../api/mapRegionOverlayTypes'
import type { PerspectiveRow } from '../../lib/gameInfoShell'
import type { PlayerNames } from '../../lib/playerNames'
import { formatHomeworldSectorHoverLine } from '../../analytics/homeworld-locator/formatHomeworldSectorHover'

/** Format a hit overlay into a tooltip line, or null when the kind has no hover. */
export function formatRegionOverlayHoverLine(
  overlay: MapRegionOverlay,
  roster: readonly PerspectiveRow[],
  playerNames: PlayerNames
): string | null {
  return formatHomeworldSectorHoverLine(overlay, roster, playerNames)
}
