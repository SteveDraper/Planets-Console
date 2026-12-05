import type { GameInfoResponse } from '../api/bff'
import { fetchStoredGameInfo, fetchStoredTurnPerspectives, isBffNotFoundError } from '../api/bff'
import { LOGIN_REQUIRED_FOR_GAME_SELECTION } from './gameInfoShell'

export type StorageGameLoadResult = {
  gameInfo: GameInfoResponse
  storedPerspectives: number[]
  defaultViewpointOrdinal: number
}

/** Load game info and turn availability from storage only; no Planets.nu refresh. */
export async function loadGameFromStorage(gameId: string): Promise<StorageGameLoadResult> {
  let gameInfo: GameInfoResponse
  try {
    gameInfo = await fetchStoredGameInfo(gameId)
  } catch (err) {
    if (isBffNotFoundError(err)) {
      throw new Error(LOGIN_REQUIRED_FOR_GAME_SELECTION)
    }
    throw err
  }

  const hostTurn = gameInfo.game.turn
  if (hostTurn < 1) {
    throw new Error(LOGIN_REQUIRED_FOR_GAME_SELECTION)
  }

  const { perspectives: storedPerspectives } = await fetchStoredTurnPerspectives(gameId, hostTurn)
  if (storedPerspectives.length === 0) {
    throw new Error(LOGIN_REQUIRED_FOR_GAME_SELECTION)
  }

  const defaultViewpointOrdinal = storedPerspectives[0]
  if (defaultViewpointOrdinal == null) {
    throw new Error(LOGIN_REQUIRED_FOR_GAME_SELECTION)
  }

  return {
    gameInfo,
    storedPerspectives,
    defaultViewpointOrdinal,
  }
}
