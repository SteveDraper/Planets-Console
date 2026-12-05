import { describe, it, expect } from 'vitest'
import {
  buildPerspectivesFromGameInfo,
  perspectiveDisplayName,
  getLatestTurnFromGameInfo,
  getSectorDisplayNameFromGameInfo,
  isGameFinishedFromGameInfo,
  perspectiveOrdinalForName,
  perspectiveNameForOrdinal,
  playerIdForViewpointName,
  selectableTurnMaxForShell,
  SPECTATOR_VIEWPOINT_NAME,
  viewpointNameForStoredPerspective,
  viewpointNameForLogin,
} from './gameInfoShell'
import {
  gameFixture,
  gameInfoFixture,
  gameSettingsFixture,
  playerFixture,
} from './gameInfoTestFixtures'
import { perspectiveRow } from './perspectiveRowTestFixtures'

describe('isGameFinishedFromGameInfo', () => {
  it('is false for a running game', () => {
    expect(isGameFinishedFromGameInfo(gameInfoFixture())).toBe(false)
  })

  it('is true for status 3 (planets.nu finished)', () => {
    expect(isGameFinishedFromGameInfo(gameInfoFixture({ game: gameFixture({ status: 3 }) }))).toBe(
      true
    )
  })

  it('is true when statusname is Finished', () => {
    expect(
      isGameFinishedFromGameInfo(gameInfoFixture({ game: gameFixture({ statusname: 'Finished' }) }))
    ).toBe(true)
    expect(
      isGameFinishedFromGameInfo(gameInfoFixture({ game: gameFixture({ statusname: 'finished' }) }))
    ).toBe(true)
  })
})

describe('getLatestTurnFromGameInfo', () => {
  it('uses game.turn', () => {
    expect(
      getLatestTurnFromGameInfo(
        gameInfoFixture({
          game: gameFixture({ turn: 42 }),
          settings: gameSettingsFixture({ turn: 1 }),
        })
      )
    ).toBe(42)
  })
})

describe('perspectiveDisplayName', () => {
  const eliminated = perspectiveRow(1, 'dead', {
    playerId: 1,
    raceName: 'Feds',
    eliminationTurn: 49,
  })

  it('uses turn username when viewing before elimination', () => {
    expect(
      perspectiveDisplayName(eliminated, 8, new Map([[1, 'dougp314']]))
    ).toBe('dougp314')
  })

  it('falls back to game-info name at or after elimination', () => {
    expect(
      perspectiveDisplayName(eliminated, 49, new Map([[1, 'dougp314']]))
    ).toBe('dead')
  })
})

describe('buildPerspectivesFromGameInfo', () => {
  it('maps players order to 1-based ordinals, host player ids and names', () => {
    const rows = buildPerspectivesFromGameInfo(
      gameInfoFixture({
        players: [
          playerFixture({ id: 4, username: 'alice', raceid: 1 }),
          playerFixture({ id: 9, username: 'bob', raceid: 8 }),
        ],
      })
    )
    expect(rows).toEqual([
      {
        ordinal: 1,
        name: 'alice',
        playerId: 4,
        raceName: 'The Solar Federation',
        eliminationTurn: null,
      },
      { ordinal: 2, name: 'bob', playerId: 9, raceName: 'The Evil Empire', eliminationTurn: null },
    ])
  })

  it('uses placeholder when username empty', () => {
    const rows = buildPerspectivesFromGameInfo(
      gameInfoFixture({
        players: [playerFixture({ username: '   ' })],
      })
    )
    expect(rows[0].name).toBe('Player 1')
  })

  it('records elimination turn from wire status 3', () => {
    const rows = buildPerspectivesFromGameInfo(
      gameInfoFixture({
        players: [playerFixture({ username: 'dead', status: 3, statusturn: 49 })],
      })
    )
    expect(rows[0]?.eliminationTurn).toBe(49)
    expect(rows[0]?.name).toBe('dead')
  })
})

describe('getSectorDisplayNameFromGameInfo', () => {
  it('prefers game.name over settings.name', () => {
    expect(
      getSectorDisplayNameFromGameInfo(
        gameInfoFixture({
          game: gameFixture({ name: 'Sector A' }),
          settings: gameSettingsFixture({ name: 'Sector B' }),
        })
      )
    ).toBe('Sector A')
  })

  it('falls back to settings.name', () => {
    expect(
      getSectorDisplayNameFromGameInfo(
        gameInfoFixture({ settings: gameSettingsFixture({ name: 'Only Here' }) })
      )
    ).toBe('Only Here')
  })

  it('returns null when both names are blank', () => {
    expect(getSectorDisplayNameFromGameInfo(gameInfoFixture())).toBeNull()
  })
})

describe('perspectiveOrdinalForName', () => {
  const p = [perspectiveRow(1, 'Alpha'), perspectiveRow(2, 'Beta')]

  it('returns null for empty name', () => {
    expect(perspectiveOrdinalForName(p, null)).toBeNull()
    expect(perspectiveOrdinalForName(p, '')).toBeNull()
    expect(perspectiveOrdinalForName(p, '   ')).toBeNull()
  })

  it('returns ordinal for exact name match', () => {
    expect(perspectiveOrdinalForName(p, 'Beta')).toBe(2)
  })

  it('returns null when name not in list', () => {
    expect(perspectiveOrdinalForName(p, 'Gamma')).toBeNull()
  })

  it('returns 0 for spectator pseudo-viewpoint', () => {
    expect(perspectiveOrdinalForName(p, SPECTATOR_VIEWPOINT_NAME)).toBe(0)
  })
})

describe('viewpointNameForStoredPerspective', () => {
  const p = [perspectiveRow(1, 'Alpha'), perspectiveRow(2, 'Beta')]

  it('returns spectator label for pseudo slot 0', () => {
    expect(viewpointNameForStoredPerspective(0, p)).toBe(SPECTATOR_VIEWPOINT_NAME)
  })

  it('returns player name for 1-based slots', () => {
    expect(viewpointNameForStoredPerspective(2, p)).toBe('Beta')
  })
})

describe('selectableTurnMaxForShell', () => {
  it('uses full latest turn when known', () => {
    expect(selectableTurnMaxForShell(50)).toBe(50)
  })

  it('returns null when latest turn is missing', () => {
    expect(selectableTurnMaxForShell(null)).toBeNull()
  })
})

describe('viewpointNameForLogin', () => {
  const p = [perspectiveRow(1, 'Alpha'), perspectiveRow(2, 'Beta')]

  it('returns first when no login', () => {
    expect(viewpointNameForLogin(p, null)).toBe('Alpha')
  })

  it('matches login case-insensitively', () => {
    expect(viewpointNameForLogin(p, 'BETA')).toBe('Beta')
  })

  it('returns first when login not in list', () => {
    expect(viewpointNameForLogin(p, 'nobody')).toBe('Alpha')
  })
})

describe('perspectiveNameForOrdinal', () => {
  const p = [perspectiveRow(1, 'Alpha'), perspectiveRow(2, 'Beta')]

  it('returns name for known ordinal', () => {
    expect(perspectiveNameForOrdinal(p, 2)).toBe('Beta')
  })

  it('returns null for unknown ordinal', () => {
    expect(perspectiveNameForOrdinal(p, 99)).toBeNull()
  })
})

describe('playerIdForViewpointName', () => {
  const p = [
    perspectiveRow(1, 'Alpha', { playerId: 8 }),
    perspectiveRow(2, 'Beta', { playerId: 9 }),
  ]

  it('returns null for empty name', () => {
    expect(playerIdForViewpointName(p, null)).toBeNull()
    expect(playerIdForViewpointName(p, '')).toBeNull()
    expect(playerIdForViewpointName(p, '   ')).toBeNull()
  })

  it('returns host player id for exact name match', () => {
    expect(playerIdForViewpointName(p, 'Beta')).toBe(9)
  })

  it('returns null when name not in list', () => {
    expect(playerIdForViewpointName(p, 'Gamma')).toBeNull()
  })
})
