/**
 * Shared stream walk: visible players × active records last seen on the shell turn.
 * Rings and heading trails project separately from this enumeration (#290).
 */

import { activeFleetRecords } from './fleetRecordDisplay'
import type { FleetPlayerStreamSlice } from './fleetTablePlayerStreamState'
import type { FleetLastSeen, FleetTableRecord } from './fleetTableWireSchema'

/** Visibility DTO shared by map projectors (rings, heading trails). */
export type FleetVisiblePlayer = {
  playerId: number
}

export type VisibleActiveOnTurnFleetRecord = {
  playerId: number
  record: FleetTableRecord
  lastSeen: FleetLastSeen
}

/**
 * Yield active stream records for each visible player whose ``lastSeen.turn``
 * matches ``displayTurn``.
 */
export function* visibleActiveOnTurnFleetRecords(
  streamPlayersById: ReadonlyMap<number, FleetPlayerStreamSlice>,
  visiblePlayers: readonly FleetVisiblePlayer[],
  displayTurn: number
): Generator<VisibleActiveOnTurnFleetRecord> {
  for (const player of visiblePlayers) {
    const streamSlice = streamPlayersById.get(player.playerId)
    for (const record of activeFleetRecords(streamSlice?.records ?? [])) {
      const lastSeen = record.lastSeen
      if (lastSeen == null || lastSeen.turn !== displayTurn) {
        continue
      }
      yield {
        playerId: player.playerId,
        record,
        lastSeen,
      }
    }
  }
}
