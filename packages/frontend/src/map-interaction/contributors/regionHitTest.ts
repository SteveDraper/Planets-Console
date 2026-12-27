/**
 * Region overlay descriptive hit-test for the **map interaction surface**.
 */

import type { MapRegionOverlay } from '../../api/mapRegionOverlayTypes'
import { formatRegionOverlayHoverLine } from '../../components/map-graph/formatRegionOverlayHover'
import type { PerspectiveRow } from '../../lib/gameInfoShell'
import { clientToFlowPosition } from '../../lib/mapFlowGeometry'
import { collectRegionOverlayHoverSummaries } from '../../lib/mapRegionOverlayHitTest'
import type { PlayerNames } from '../../lib/playerNames'
import { flowCenterToPlanet } from '../../lib/planetSpatialGrid'
import type { MapHitContext } from '../mapInteractionContributorTypes'

/** Hit-test filtered overlays under a client pointer in continuous map coords. */
export function regionOverlayHoverLinesAtClient(
  regionOverlays: readonly MapRegionOverlay[],
  roster: readonly PerspectiveRow[],
  playerNames: PlayerNames,
  clientX: number,
  clientY: number,
  domNode: HTMLElement | null,
  transform: [number, number, number] | undefined
): string[] {
  const flow = clientToFlowPosition(clientX, clientY, domNode, transform)
  if (flow == null) return []
  const { px, py } = flowCenterToPlanet(flow.x, flow.y)
  return collectRegionOverlayHoverSummaries(regionOverlays, px, py, (overlay) =>
    formatRegionOverlayHoverLine(overlay, roster, playerNames)
  )
}

export function hitTestRegionLinesAtPointer(
  hit: MapHitContext,
  regionOverlays: readonly MapRegionOverlay[],
  roster: readonly PerspectiveRow[],
  playerNames: PlayerNames
): string[] {
  if (regionOverlays.length === 0) return []
  return regionOverlayHoverLinesAtClient(
    regionOverlays,
    roster,
    playerNames,
    hit.clientPos.x,
    hit.clientPos.y,
    hit.domNode,
    hit.transform
  )
}
