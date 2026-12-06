/**
 * Mount-scoped registry for **map interaction contributor**s on the
 * **map interaction surface** (ADR 0012).
 */

import { createContext, useContext } from 'react'
import type { MapInteractionContributor } from './mapInteractionContributorTypes'
import type { MapHitContext } from './mapInteractionContributorTypes'
import type { MapPaneClientPos } from './useMapPanePointer'

export type MapInteractionHitState = {
  clientPos: MapPaneClientPos | null
  hitEpoch: number
  domNode: HTMLElement | null
  transform: [number, number, number] | undefined
}

export type MapInteractionRegistryApi = {
  register: (contributor: MapInteractionContributor) => void
  unregister: (id: string) => void
  /** Snapshot of registered contributors (stable until next register/unregister). */
  list: () => readonly MapInteractionContributor[]
  /** Subscribe to registry version bumps (for surface re-render). */
  version: number
}

export const MapInteractionRegistryContext = createContext<MapInteractionRegistryApi | null>(null)
export const MapInteractionHitStateContext = createContext<MapInteractionHitState | null>(null)

export function useMapInteractionRegistry(): MapInteractionRegistryApi {
  const api = useContext(MapInteractionRegistryContext)
  if (api == null) {
    throw new Error('useMapInteractionRegistry must be used within MapInteractionSurface')
  }
  return api
}

/** Pane hit state for paint helpers (e.g. waypoint hover) that share the surface pointer. */
export function useMapInteractionHitState(): MapInteractionHitState {
  const state = useContext(MapInteractionHitStateContext)
  if (state == null) {
    throw new Error('useMapInteractionHitState must be used within MapInteractionSurface')
  }
  return state
}

/** Build a ``MapHitContext`` when the pointer is over the pane; otherwise null. */
export function mapHitContextFromState(
  hit: MapInteractionHitState
): MapHitContext | null {
  if (hit.clientPos == null) return null
  return {
    clientPos: hit.clientPos,
    hitEpoch: hit.hitEpoch,
    domNode: hit.domNode,
    transform: hit.transform,
  }
}
