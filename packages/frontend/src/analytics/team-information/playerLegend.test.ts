import { describe, expect, it } from 'vitest'
import {
  buildPlayerColorPaintSnapshot,
  defaultColorForPlayerId,
  defaultPlayerColorPaintSnapshotInputs,
} from '../../lib/playerColor'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { playerNamesFrom } from '../../lib/playerNames'
import { playerTerritoryLegendRows } from './playerLegend'

describe('playerTerritoryLegendRows', () => {
  it('uses the short player name and the per-player palette', () => {
    const snapshot = buildPlayerColorPaintSnapshot(defaultPlayerColorPaintSnapshotInputs())
    const rows = playerTerritoryLegendRows(
      [{ playerId: 2 }, { playerId: 9 }],
      playerNamesFrom([perspectiveRow(1, 'alice', { playerId: 2 })], null, null),
      snapshot
    )
    expect(rows).toEqual([
      { playerId: 2, name: 'alice', fillColor: defaultColorForPlayerId(2) },
      { playerId: 9, name: 'Player 9', fillColor: defaultColorForPlayerId(9) },
    ])
  })
})
