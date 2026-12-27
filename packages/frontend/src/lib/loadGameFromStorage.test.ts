import { describe, expect, it, vi } from 'vitest'
import { LOGIN_REQUIRED_FOR_GAME_SELECTION } from './gameInfoShell'
import { loadGameFromStorage } from './loadGameFromStorage'
import {
  gameFixture,
  gameInfoFixture,
  gameSettingsFixture,
  playerFixture,
} from './gameInfoTestFixtures'

vi.mock('../api/bff', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/bff')>()
  return {
    ...actual,
    fetchStoredGameInfo: vi.fn(),
    fetchStoredTurnPerspectives: vi.fn(),
  }
})

import { BffHttpError, fetchStoredGameInfo, fetchStoredTurnPerspectives } from '../api/bff'

const sampleGameInfo = gameInfoFixture({
  game: gameFixture({ id: 628580, turn: 111, name: 'Test Sector' }),
  settings: gameSettingsFixture({ turn: 111, name: 'Test Sector' }),
  players: [
    playerFixture({ id: 1, username: 'alpha' }),
    playerFixture({ id: 2, username: 'beta' }),
  ],
})

describe('loadGameFromStorage', () => {
  it('returns stored game info and first perspective with turn data', async () => {
    vi.mocked(fetchStoredGameInfo).mockResolvedValue(sampleGameInfo)
    vi.mocked(fetchStoredTurnPerspectives).mockResolvedValue({ perspectives: [2] })

    const result = await loadGameFromStorage('628580')

    expect(result.storedPerspectives).toEqual([2])
    expect(result.defaultViewpointOrdinal).toBe(2)
    expect(fetchStoredTurnPerspectives).toHaveBeenCalledWith('628580', 111)
  })

  it('defaults to spectator when only pseudo perspective 0 is stored', async () => {
    vi.mocked(fetchStoredGameInfo).mockResolvedValue(sampleGameInfo)
    vi.mocked(fetchStoredTurnPerspectives).mockResolvedValue({ perspectives: [0] })

    const result = await loadGameFromStorage('628580')

    expect(result.storedPerspectives).toEqual([0])
    expect(result.defaultViewpointOrdinal).toBe(0)
  })

  it('throws login required when game info is missing from storage', async () => {
    vi.mocked(fetchStoredGameInfo).mockRejectedValue(
      new BffHttpError(404, 'Stored data was not found.', 'GET /bff/games/628580/info')
    )

    await expect(loadGameFromStorage('628580')).rejects.toThrow(
      LOGIN_REQUIRED_FOR_GAME_SELECTION
    )
  })

  it('rethrows operational failures from fetchStoredGameInfo', async () => {
    const serverError = new BffHttpError(500, 'Internal Server Error', 'GET /bff/games/628580/info')
    vi.mocked(fetchStoredGameInfo).mockRejectedValue(serverError)

    await expect(loadGameFromStorage('628580')).rejects.toThrow(serverError.message)
  })

  it('throws login required when no perspective has the current turn stored', async () => {
    vi.mocked(fetchStoredGameInfo).mockResolvedValue(sampleGameInfo)
    vi.mocked(fetchStoredTurnPerspectives).mockResolvedValue({ perspectives: [] })

    await expect(loadGameFromStorage('628580')).rejects.toThrow(
      LOGIN_REQUIRED_FOR_GAME_SELECTION
    )
  })
})
