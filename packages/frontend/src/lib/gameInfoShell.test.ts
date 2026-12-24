import { describe, it, expect } from 'vitest'
import {
  buildPerspectivesFromGameInfo,
  buildGameInfoShellContext,
  playerIdentity,
  getSectorDisplayNameFromGameInfo,
  isGameFinishedFromGameInfo,
  viewpointOrdinalForLogin,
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

describe('playerIdentity', () => {
  const eliminated = perspectiveRow(1, 'dead', {
    raceName: 'The Solar Federation',
    raceAdjective: 'Fed',
    eliminationTurn: 49,
  })
  const turnUsernames = new Map([[1, 'dougp314']])

  it('uses the turn username before elimination', () => {
    expect(playerIdentity(eliminated, 48, turnUsernames)).toEqual({
      playerId: 1,
      username: 'dougp314',
      raceName: 'The Solar Federation',
      raceAdjective: 'Fed',
    })
  })

  it('uses the turn username of a player who was never eliminated', () => {
    expect(playerIdentity(perspectiveRow(1, 'old'), 8, turnUsernames).username).toBe('dougp314')
  })

  it('uses the game-info username at or after elimination', () => {
    expect(playerIdentity(eliminated, 49, turnUsernames).username).toBe('dead')
  })

  it('uses the game-info username without a turn or when the turn username is blank', () => {
    expect(playerIdentity(eliminated, null, turnUsernames).username).toBe('dead')
    expect(playerIdentity(eliminated, 8, null).username).toBe('dead')
    expect(playerIdentity(eliminated, 8, new Map([[1, '  ']])).username).toBe('dead')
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
        username: 'alice',
        playerId: 4,
        raceName: 'The Solar Federation',
        raceAdjective: 'Fed',
        eliminationTurn: null,
      },
      {
        ordinal: 2,
        username: 'bob',
        playerId: 9,
        raceName: 'The Evil Empire',
        raceAdjective: 'Empire',
        eliminationTurn: null,
      },
    ])
  })

  it('has no username when it is blank and no race for race id 0', () => {
    const rows = buildPerspectivesFromGameInfo(
      gameInfoFixture({
        players: [playerFixture({ username: '   ', raceid: 0 })],
      })
    )
    expect(rows[0]).toMatchObject({ username: null, raceName: null, raceAdjective: null })
  })

  it('records elimination turn from wire status 3', () => {
    const rows = buildPerspectivesFromGameInfo(
      gameInfoFixture({
        players: [playerFixture({ username: 'dead', status: 3, statusturn: 49 })],
      })
    )
    expect(rows[0]?.eliminationTurn).toBe(49)
    expect(rows[0]?.username).toBe('dead')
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

describe('viewpointOrdinalForLogin', () => {
  const perspectives = [
    perspectiveRow(1, null),
    perspectiveRow(2, 'Alpha'),
    perspectiveRow(3, 'Beta'),
  ]

  it('matches the login case-insensitively', () => {
    expect(viewpointOrdinalForLogin(perspectives, ' BETA ')).toBe(3)
  })

  it('returns the first slot without a login or when the login is not a player', () => {
    expect(viewpointOrdinalForLogin(perspectives, null)).toBe(1)
    expect(viewpointOrdinalForLogin(perspectives, 'nobody')).toBe(1)
  })

  it('returns null for an empty roster', () => {
    expect(viewpointOrdinalForLogin([], 'Beta')).toBeNull()
  })
})
