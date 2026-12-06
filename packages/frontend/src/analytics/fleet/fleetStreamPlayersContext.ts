import { createContext, useContext } from 'react'
import type { FleetPlayerStreamSlice } from './fleetTablePlayerStreamState'

export const FleetStreamPlayersContext = createContext<Map<number, FleetPlayerStreamSlice> | null>(
  null
)

/** Shared fleet stream demux map; must render under FleetStreamPlayersProvider. */
export function useFleetStreamPlayersById(): Map<number, FleetPlayerStreamSlice> {
  const streamPlayersById = useContext(FleetStreamPlayersContext)
  if (streamPlayersById == null) {
    throw new Error('useFleetStreamPlayersById must be used within FleetStreamPlayersProvider')
  }
  return streamPlayersById
}
