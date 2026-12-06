import type { ReactNode } from 'react'
import { FleetStreamPlayersContext } from './fleetStreamPlayersContext'
import type { FleetPlayerStreamSlice } from './fleetTablePlayerStreamState'

type FleetStreamPlayersProviderProps = {
  streamPlayersById: Map<number, FleetPlayerStreamSlice>
  children: ReactNode
}

/** Provides demuxed fleet stream slices owned above table/map view mode. */
export function FleetStreamPlayersProvider({
  streamPlayersById,
  children,
}: FleetStreamPlayersProviderProps) {
  return (
    <FleetStreamPlayersContext.Provider value={streamPlayersById}>
      {children}
    </FleetStreamPlayersContext.Provider>
  )
}
