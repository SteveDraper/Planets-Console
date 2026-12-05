import { describe, it, expect } from 'vitest'
import {
  buildPerspectivesFromGameInfo,
  buildGameInfoShellContext,
  perspectiveDisplayName,
  getSectorDisplayNameFromGameInfo,
  isGameFinishedFromGameInfo,
  perspectiveOrdinalForName,
  perspectiveNameForOrdinal,
  playerIdForViewpointName,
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

  it('ignores statusname, as Core does', () => {
    expect(
      isGameFinishedFromGameInfo(
        gameInfoFixture({ game: gameFixture({ status: 2, statusname: 'Finished' }) })
      )
    ).toBe(false)
  })
})

describe('buildGameInfoShellContext', () => {
  // Shaped like game 691384 during its accelerated start: the host is at turn 1 while every
  // player has played its own solo turns up to 3.
  const acceleratedStartInfo = gameInfoFixture({
    game: gameFixture({ id: 691384, turn: 1 }),
    settings: gameSettingsFixture({ turn: 1, acceleratedturns: 4 }),
    players: [1, 2, 3, 4, 5].map((id) => playerFixture({ id, username: `player${id}`, turn: 3 })),
    latest_turns: [
      { perspective: 0, turn: 1 },
      ...[1, 2, 3, 4, 5].map((perspective) => ({ perspective, turn: 3 })),
    ],
  })

  it('takes the host turn from game.turn', () => {
    expect(buildGameInfoShellContext(acceleratedStartInfo).hostTurn).toBe(1)
  })

  it('keys latest turns by perspective, spectator included', () => {
    expect(buildGameInfoShellContext(acceleratedStartInfo).latestTurnByPerspective).toEqual(
      new Map([
        [0, 1],
        [1, 3],
        [2, 3],
        [3, 3],
        [4, 3],
        [5, 3],
      ])
    )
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
