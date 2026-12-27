import { z } from 'zod'
import type { TableDataResponse } from '../../api/bff'
import type { PlayerNames } from '../../lib/playerNames'
import { PLAYER_COLUMN } from './scoresTableColumns'

/** The Scores table response. `rowPlayerIds` is parallel to `rows`: each row's host player id. */
export type ScoresTableData = TableDataResponse & { rowPlayerIds: number[] }

const scoresRowPlayerIdsSchema = z.object({ rowPlayerIds: z.array(z.number().int()) })

export function parseScoresTableData(table: TableDataResponse): ScoresTableData {
  const result = scoresRowPlayerIdsSchema.safeParse(table)
  if (!result.success) {
    throw new Error(`Invalid scores table wire payload: ${result.error.message}`)
  }
  return { ...table, rowPlayerIds: result.data.rowPlayerIds }
}

/** The table with each row's player name as its first cell. */
export function withPlayerColumn(data: ScoresTableData, playerNames: PlayerNames): ScoresTableData {
  return {
    ...data,
    columns: [PLAYER_COLUMN, ...data.columns],
    rows: data.rows.map((row, rowIndex) => [playerNames.full(data.rowPlayerIds[rowIndex]), ...row]),
  }
}
