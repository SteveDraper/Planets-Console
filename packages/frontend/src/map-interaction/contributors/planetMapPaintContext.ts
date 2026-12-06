import { createContext, useContext } from 'react'

export type PlanetMapPaintState = {
  hoveredWaypointId: string | null
}

export const PlanetMapPaintContext = createContext<PlanetMapPaintState>({
  hoveredWaypointId: null,
})

export function usePlanetMapPaintState(): PlanetMapPaintState {
  return useContext(PlanetMapPaintContext)
}
