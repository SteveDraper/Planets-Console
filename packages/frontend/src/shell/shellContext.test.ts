import { describe, it, expect } from 'vitest'
import type { GameInfoShellContext } from '../stores/shell'
import {
  deriveAnalyticScope,
  deriveSelectedViewpointOrdinal,
  deriveShellTurnMax,
  deriveShellViewpoints,
  deriveStoredPerspectivesTurn,
  deriveTurnBlockedNoLogin,
  deriveTurnControlMax,
  deriveTurnDataReady,
  deriveTurnEnsureEnabled,
  deriveTurnView,
  isViewpointChangeAllowed,
  nextSelectedTurn,
  shouldClearInProgressPerspectiveOverride,
  turnEnsureQueryKey,
  type ShellContextInputs,
} from './shellContext'
import { gameInfoShellContextFixture } from '../lib/gameInfoShellContextTestFixtures'
import { perspectiveRow } from '../lib/perspectiveRowTestFixtures'

const perspectives = [
  perspectiveRow(1, 'Alice', { raceName: 'Feds', raceAdjective: 'Fed' }),
  perspectiveRow(2, 'Bob', { raceName: 'Lizards' }),
  perspectiveRow(3, 'Carol'),
]

function shellContext(overrides: Partial<GameInfoShellContext> = {}): GameInfoShellContext {
  return gameInfoShellContextFixture({ perspectives, sectorDisplayName: 'Test Sector', ...overrides })
}

function baseInputs(overrides: Partial<ShellContextInputs> = {}): ShellContextInputs {
  return {
    selectedGameId: '628580',
    gameInfoContext: shellContext(),
    selectedTurn: 5,
    perspectiveOverrideOrdinal: null,
    loginName: 'Alice',
    storageOnlyLoad: false,
    storageAvailablePerspectives: null,
    eligiblePerspectives: [1, 2, 3],
    viewedDataTurn: 5,
    turnUsernamesByPlayerId: null,
    ...overrides,
  }
}

describe('deriveShellTurnMax', () => {
  // Accelerated start: the host is at turn 1, players 1 and 2 have played up to turn 3.
  const acceleratedStart = shellContext({
    hostTurn: 1,
    isGameFinished: false,
    latestTurnByPerspective: new Map([
      [0, 1],
      [1, 3],
      [2, 3],
    ]),
  })

  it("is the resolved viewpoint's own latest turn", () => {
    expect(deriveShellTurnMax(acceleratedStart, 1)).toBe(3)
    expect(deriveShellTurnMax(acceleratedStart, 0)).toBe(1)
  })

  it('is null while the viewpoint is unresolved', () => {
    expect(deriveShellTurnMax(acceleratedStart, null)).toBeNull()
    expect(deriveShellTurnMax(null, 1)).toBeNull()
  })

  it('is null for a perspective with no loadable turn', () => {
    expect(deriveShellTurnMax(acceleratedStart, 3)).toBeNull()
    expect(
      deriveShellTurnMax(shellContext({ latestTurnByPerspective: new Map([[1, 0]]) }), 1)
    ).toBeNull()
  })
})

describe('deriveTurnControlMax', () => {
  const storedUnevenly = shellContext({
    latestTurnByPerspective: new Map([
      [0, 4],
      [1, 9],
      [2, 6],
    ]),
  })

  it("is the resolved viewpoint's data-turn maximum", () => {
    expect(deriveTurnControlMax(storedUnevenly, 2)).toBe(6)
  })

  it('is the highest latest turn across perspectives while no viewpoint resolves', () => {
    expect(deriveTurnControlMax(storedUnevenly, null)).toBe(9)
    expect(deriveTurnControlMax(storedUnevenly, 3)).toBe(9)
  })

  it('is null without game info or without any loadable turn', () => {
    expect(deriveTurnControlMax(null, null)).toBeNull()
    expect(
      deriveTurnControlMax(shellContext({ latestTurnByPerspective: new Map([[1, 0]]) }), null)
    ).toBeNull()
  })
})

describe('deriveStoredPerspectivesTurn', () => {
  it('is the selected turn capped at the turn-control maximum', () => {
    expect(deriveStoredPerspectivesTurn(3, 9)).toBe(3)
    expect(deriveStoredPerspectivesTurn(12, 9)).toBe(9)
  })

  it('is null without a selected turn or a turn-control maximum', () => {
    expect(deriveStoredPerspectivesTurn(null, 9)).toBeNull()
    expect(deriveStoredPerspectivesTurn(3, null)).toBeNull()
  })
})

describe('nextSelectedTurn', () => {
  const viewpoint = (ordinal: number, turnMax: number) => ({ ordinal, turnMax })
  const unmoved = { isGameSwitch: false, previousViewpoint: null, viewpoint: null }

  it('resets the turn on a game switch', () => {
    expect(nextSelectedTurn(7, { ...unmoved, isGameSwitch: true })).toBeNull()
    expect(
      nextSelectedTurn(7, {
        isGameSwitch: true,
        previousViewpoint: viewpoint(1, 10),
        viewpoint: viewpoint(1, 10),
      })
    ).toBeNull()
  })

  it("gives a null turn the resolved viewpoint's maximum", () => {
    expect(nextSelectedTurn(null, { ...unmoved, viewpoint: viewpoint(1, 3) })).toBe(3)
  })

  it('leaves a null turn alone while the viewpoint is unresolved', () => {
    expect(nextSelectedTurn(null, unmoved)).toBeNull()
  })

  it('keeps a future turn when the viewpoint resolves on reload', () => {
    expect(nextSelectedTurn(14, { ...unmoved, viewpoint: viewpoint(1, 10) })).toBe(14)
  })

  it('keeps a future turn on a refresh that leaves the viewpoint in place', () => {
    expect(
      nextSelectedTurn(14, {
        isGameSwitch: false,
        previousViewpoint: viewpoint(1, 10),
        viewpoint: viewpoint(1, 11),
      })
    ).toBe(14)
  })

  it('clamps to a lower maximum on a change between resolved viewpoints', () => {
    expect(
      nextSelectedTurn(3, {
        isGameSwitch: false,
        previousViewpoint: viewpoint(1, 3),
        viewpoint: viewpoint(0, 1),
      })
    ).toBe(1)
  })

  it('does not clamp a turn within the new maximum', () => {
    expect(
      nextSelectedTurn(1, {
        isGameSwitch: false,
        previousViewpoint: viewpoint(1, 3),
        viewpoint: viewpoint(0, 1),
      })
    ).toBe(1)
  })

  it('does not clamp on a change to a higher or equal maximum', () => {
    expect(
      nextSelectedTurn(14, {
        isGameSwitch: false,
        previousViewpoint: viewpoint(0, 1),
        viewpoint: viewpoint(1, 3),
      })
    ).toBe(14)
    expect(
      nextSelectedTurn(14, {
        isGameSwitch: false,
        previousViewpoint: viewpoint(1, 10),
        viewpoint: viewpoint(2, 10),
      })
    ).toBe(14)
  })
})

describe('deriveTurnView', () => {
  it('returns null data turn when selected turn is null', () => {
    expect(deriveTurnView(null, 10)).toEqual({
      selectedTurn: null,
      dataTurn: null,
      futureOffset: 0,
      isFuture: false,
    })
  })

  it('has no data turn while the viewpoint is unresolved (null shell turn max)', () => {
    expect(deriveTurnView(5, null)).toEqual({
      selectedTurn: 5,
      dataTurn: null,
      futureOffset: 0,
      isFuture: false,
    })
  })

  it('passes through when selected turn is at or before shell turn max', () => {
    expect(deriveTurnView(8, 10)).toEqual({
      selectedTurn: 8,
      dataTurn: 8,
      futureOffset: 0,
      isFuture: false,
    })
    expect(deriveTurnView(10, 10)).toEqual({
      selectedTurn: 10,
      dataTurn: 10,
      futureOffset: 0,
      isFuture: false,
    })
  })

  it('caps data turn and sets future offset when viewing the future', () => {
    expect(deriveTurnView(12, 10)).toEqual({
      selectedTurn: 12,
      dataTurn: 10,
      futureOffset: 2,
      isFuture: true,
    })
  })
})

describe('deriveShellViewpoints', () => {
  it('returns empty when no perspectives', () => {
    expect(
      deriveShellViewpoints(
        baseInputs({ gameInfoContext: { ...baseInputs().gameInfoContext!, perspectives: [] } })
      )
    ).toEqual([])
  })

  it('enables all player slots in the eligible set', () => {
    const rows = deriveShellViewpoints(baseInputs())
    expect(rows).toEqual([
      {
        ordinal: 1,
        player: { playerId: 1, username: 'Alice', raceName: 'Feds', raceAdjective: 'Fed' },
        disabled: false,
      },
      {
        ordinal: 2,
        player: { playerId: 2, username: 'Bob', raceName: 'Lizards', raceAdjective: null },
        disabled: false,
      },
      {
        ordinal: 3,
        player: { playerId: 3, username: 'Carol', raceName: null, raceAdjective: null },
        disabled: false,
      },
    ])
    expect(rows.some((r) => r.ordinal === 0)).toBe(false)
  })

  it('disables player rows outside the eligible set', () => {
    const ctx = shellContext({ isGameFinished: false, sectorDisplayName: null })
    const rows = deriveShellViewpoints(
      baseInputs({ gameInfoContext: ctx, loginName: 'Bob', eligiblePerspectives: [2] })
    )
    expect(rows.find((r) => r.ordinal === 2)?.disabled).toBe(false)
    expect(rows.find((r) => r.ordinal === 1)?.disabled).toBe(true)
    expect(rows.find((r) => r.ordinal === 3)?.disabled).toBe(true)
    expect(rows.some((r) => r.ordinal === 0)).toBe(false)
  })

  it('adds spectator viewpoint iff 0 is in the eligible set', () => {
    const ctx = shellContext({ isGameFinished: false, sectorDisplayName: null })
    const rows = deriveShellViewpoints(
      baseInputs({
        gameInfoContext: ctx,
        loginName: 'Unknown',
        eligiblePerspectives: [0],
      })
    )
    expect(rows[0]).toEqual({
      ordinal: 0,
      player: null,
      disabled: false,
    })
    expect(rows.find((r) => r.ordinal === 1)?.disabled).toBe(true)
    expect(rows.find((r) => r.ordinal === 2)?.disabled).toBe(true)
  })

  it('does not offer spectator when 0 is absent from the eligible set', () => {
    const ctx = shellContext({ isGameFinished: false, sectorDisplayName: null })
    const rows = deriveShellViewpoints(
      baseInputs({
        gameInfoContext: ctx,
        loginName: 'Unknown',
        eligiblePerspectives: [1],
      })
    )
    expect(rows.some((r) => r.ordinal === 0)).toBe(false)
  })

  it('fails closed while the eligible set is loading', () => {
    const ctx = shellContext({ isGameFinished: false, sectorDisplayName: null })
    const rows = deriveShellViewpoints(
      baseInputs({
        gameInfoContext: ctx,
        loginName: 'Unknown',
        eligiblePerspectives: null,
      })
    )
    expect(rows.some((r) => r.ordinal === 0)).toBe(false)
    expect(rows.every((r) => r.disabled)).toBe(true)
  })

  it('fails closed with no login when the eligible set is absent', () => {
    const finished = baseInputs({
      loginName: '',
      storageOnlyLoad: false,
      eligiblePerspectives: null,
    })
    const inProgress = baseInputs({
      loginName: '',
      storageOnlyLoad: false,
      eligiblePerspectives: null,
      gameInfoContext: shellContext({ isGameFinished: false, sectorDisplayName: null }),
    })
    for (const inputs of [finished, inProgress]) {
      const rows = deriveShellViewpoints(inputs)
      expect(rows.some((r) => r.ordinal === 0)).toBe(false)
      expect(rows.every((r) => r.disabled)).toBe(true)
    }
  })

  it('filters by stored perspectives in storage-only mode without login', () => {
    const rows = deriveShellViewpoints(
      baseInputs({
        loginName: '',
        storageOnlyLoad: true,
        storageAvailablePerspectives: [2],
        eligiblePerspectives: null,
      })
    )
    expect(rows.find((r) => r.ordinal === 2)?.disabled).toBe(false)
    expect(rows.find((r) => r.ordinal === 1)?.disabled).toBe(true)
  })

  it('includes spectator row when pseudo perspective 0 is stored', () => {
    const rows = deriveShellViewpoints(
      baseInputs({
        loginName: '',
        storageOnlyLoad: true,
        storageAvailablePerspectives: [0],
        eligiblePerspectives: null,
      })
    )
    expect(rows[0]).toEqual({
      ordinal: 0,
      player: null,
      disabled: false,
    })
    expect(rows.every((r) => r.ordinal === 0 || r.disabled)).toBe(true)
  })

  it('uses turn-scoped usernames before elimination when viewing an earlier turn', () => {
    const rows = deriveShellViewpoints(
      baseInputs({
        gameInfoContext: shellContext({
          perspectives: [
            perspectiveRow(1, 'dead', {
              playerId: 1,
              raceName: 'Feds',
              eliminationTurn: 49,
            }),
          ],
        }),
        viewedDataTurn: 8,
        turnUsernamesByPlayerId: new Map([[1, 'dougp314']]),
      })
    )
    expect(rows[0]?.player?.username).toBe('dougp314')
  })
})

describe('deriveSelectedViewpointOrdinal', () => {
  it('returns null when no perspectives', () => {
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({ gameInfoContext: { ...baseInputs().gameInfoContext!, perspectives: [] } })
      )
    ).toBeNull()
  })

  it('ignores override outside the eligible set', () => {
    const ctx = shellContext({ isGameFinished: false, sectorDisplayName: null })
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          gameInfoContext: ctx,
          loginName: 'Bob',
          perspectiveOverrideOrdinal: 1,
          eligiblePerspectives: [2],
        })
      )
    ).toBe(2)
  })

  it('prefers the login slot as default among allowed slots', () => {
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          loginName: 'Bob',
          perspectiveOverrideOrdinal: null,
          eligiblePerspectives: [1, 2, 3],
        })
      )
    ).toBe(2)
  })

  it('selects spectator when 0 is in the eligible set', () => {
    const ctx = shellContext({ isGameFinished: false, sectorDisplayName: null })
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          gameInfoContext: ctx,
          loginName: 'Unknown',
          perspectiveOverrideOrdinal: 1,
          eligiblePerspectives: [0],
        })
      )
    ).toBe(0)
  })

  it('returns null while the eligible set is loading', () => {
    const ctx = shellContext({ isGameFinished: false, sectorDisplayName: null })
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          gameInfoContext: ctx,
          loginName: 'Unknown',
          eligiblePerspectives: null,
        })
      )
    ).toBeNull()
  })

  it('returns null with no login when the eligible set is absent', () => {
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          loginName: '',
          storageOnlyLoad: false,
          eligiblePerspectives: null,
        })
      )
    ).toBeNull()
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          loginName: '',
          storageOnlyLoad: false,
          eligiblePerspectives: null,
          gameInfoContext: shellContext({ isGameFinished: false, sectorDisplayName: null }),
        })
      )
    ).toBeNull()
  })

  it('uses override when it is in the eligible set', () => {
    expect(
      deriveSelectedViewpointOrdinal(baseInputs({ perspectiveOverrideOrdinal: 3 }))
    ).toBe(3)
  })

  it('prefers override in storage-only mode without login', () => {
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          loginName: '',
          storageOnlyLoad: true,
          storageAvailablePerspectives: [2],
          perspectiveOverrideOrdinal: 2,
          eligiblePerspectives: null,
        })
      )
    ).toBe(2)
  })

  it('falls back to first stored perspective in storage-only mode', () => {
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          loginName: '',
          storageOnlyLoad: true,
          storageAvailablePerspectives: [3],
          perspectiveOverrideOrdinal: null,
          eligiblePerspectives: null,
        })
      )
    ).toBe(3)
  })

  it('selects spectator when only pseudo perspective 0 is stored', () => {
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          loginName: '',
          storageOnlyLoad: true,
          storageAvailablePerspectives: [0],
          perspectiveOverrideOrdinal: null,
          eligiblePerspectives: null,
        })
      )
    ).toBe(0)
  })

  it('honours spectator override in storage-only mode when slot 0 is stored', () => {
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          loginName: '',
          storageOnlyLoad: true,
          storageAvailablePerspectives: [0, 2],
          perspectiveOverrideOrdinal: 0,
          eligiblePerspectives: null,
        })
      )
    ).toBe(0)
  })

  it('resolves duplicate dead usernames to the overridden ordinal', () => {
    const deadPerspectives = [
      perspectiveRow(1, 'dead', { playerId: 1, raceName: 'Feds', eliminationTurn: 49 }),
      perspectiveRow(2, 'dead', { playerId: 2, raceName: 'Rebels', eliminationTurn: 60 }),
    ]
    expect(
      deriveSelectedViewpointOrdinal(
        baseInputs({
          gameInfoContext: shellContext({ perspectives: deadPerspectives }),
          perspectiveOverrideOrdinal: 2,
        })
      )
    ).toBe(2)
  })
})

describe('deriveAnalyticScope', () => {
  it('returns null when game id missing', () => {
    expect(deriveAnalyticScope(baseInputs({ selectedGameId: null }))).toBeNull()
  })

  it('returns null when turn missing', () => {
    expect(deriveAnalyticScope(baseInputs({ selectedTurn: null }))).toBeNull()
  })

  it('returns null when viewpoint cannot resolve to perspective', () => {
    expect(
      deriveAnalyticScope(
        baseInputs({
          gameInfoContext: shellContext({
            perspectives: [],
          }),
        })
      )
    ).toBeNull()
  })

  it('returns scope with resolved perspective ordinal', () => {
    expect(deriveAnalyticScope(baseInputs({ perspectiveOverrideOrdinal: 2 }))).toEqual({
      gameId: '628580',
      turn: 5,
      perspective: 2,
      username: 'Alice',
    })
  })

  it('loads latest stored turn data when selected turn is in the future', () => {
    expect(deriveAnalyticScope(baseInputs({ selectedTurn: 12 }))).toEqual({
      gameId: '628580',
      turn: 10,
      perspective: 1,
      username: 'Alice',
    })
  })

  it("caps the data turn at the selected viewpoint's own latest turn", () => {
    const acceleratedStart = shellContext({
      hostTurn: 1,
      isGameFinished: false,
      latestTurnByPerspective: new Map([
        [0, 1],
        [1, 3],
        [2, 3],
      ]),
    })
    expect(
      deriveAnalyticScope(baseInputs({ gameInfoContext: acceleratedStart, selectedTurn: 3 }))
    ).toEqual({ gameId: '628580', turn: 3, perspective: 1, username: 'Alice' })
    expect(
      deriveAnalyticScope(baseInputs({ gameInfoContext: acceleratedStart, selectedTurn: 5 }))
    ).toEqual({ gameId: '628580', turn: 3, perspective: 1, username: 'Alice' })
  })

  it('uses spectator perspective when 0 is in the eligible set', () => {
    const ctx = shellContext({ isGameFinished: false, sectorDisplayName: null })
    expect(
      deriveAnalyticScope(
        baseInputs({
          gameInfoContext: ctx,
          loginName: 'Unknown',
          perspectiveOverrideOrdinal: 1,
          eligiblePerspectives: [0],
        })
      )
    ).toEqual({
      gameId: '628580',
      turn: 5,
      perspective: 0,
      username: 'Unknown',
    })
  })

  it('returns null with no login when the eligible set is absent', () => {
    expect(
      deriveAnalyticScope(
        baseInputs({
          loginName: '',
          storageOnlyLoad: false,
          eligiblePerspectives: null,
        })
      )
    ).toBeNull()
  })

  it('omits username when login name is empty', () => {
    expect(
      deriveAnalyticScope(
        baseInputs({
          loginName: '',
          storageOnlyLoad: true,
          storageAvailablePerspectives: [1],
          perspectiveOverrideOrdinal: 1,
          eligiblePerspectives: null,
        })
      )
    ).toEqual({
      gameId: '628580',
      turn: 5,
      perspective: 1,
    })
  })

  it('resolves spectator scope in storage-only mode when slot 0 is stored', () => {
    expect(
      deriveAnalyticScope(
        baseInputs({
          loginName: '',
          storageOnlyLoad: true,
          storageAvailablePerspectives: [0],
          perspectiveOverrideOrdinal: null,
          eligiblePerspectives: null,
        })
      )
    ).toEqual({
      gameId: '628580',
      turn: 5,
      perspective: 0,
    })
  })
})

describe('turn ensure gating', () => {
  const scope = { gameId: '628580', turn: 5, perspective: 1 }

  it('enables ensure when scope complete and login set', () => {
    expect(deriveTurnEnsureEnabled(scope, 'Alice', false)).toBe(true)
  })

  it('enables ensure in storage-only mode without login', () => {
    expect(deriveTurnEnsureEnabled(scope, '', true)).toBe(true)
  })

  it('disables ensure when scope incomplete', () => {
    expect(deriveTurnEnsureEnabled(null, 'Alice', false)).toBe(false)
  })

  it('blocks analytics when scope set but login missing and not storage-only', () => {
    expect(deriveTurnBlockedNoLogin(scope, '', false)).toBe(true)
  })

  it('does not block when storage-only', () => {
    expect(deriveTurnBlockedNoLogin(scope, '', true)).toBe(false)
  })

  it('turnDataReady requires enabled and success', () => {
    expect(deriveTurnDataReady(true, true)).toBe(true)
    expect(deriveTurnDataReady(false, true)).toBe(false)
    expect(deriveTurnDataReady(true, false)).toBe(false)
  })

  it('turnEnsureQueryKey includes scope, trimmed login, and credentials revision', () => {
    expect(turnEnsureQueryKey(scope, '  Alice ', 3)).toEqual([
      'bff',
      'turnData',
      '628580',
      5,
      1,
      'Alice',
      3,
    ])
  })

  it('turnEnsureQueryKey falls back when scope and login are missing', () => {
    expect(turnEnsureQueryKey(null, null, 0)).toEqual(['bff', 'turnData', '', 0, 0, '', 0])
  })
})

describe('shouldClearInProgressPerspectiveOverride', () => {
  it('clears override that is not in the eligible set', () => {
    expect(shouldClearInProgressPerspectiveOverride([2], 1)).toBe(true)
  })

  it('keeps override that is in the eligible set', () => {
    expect(shouldClearInProgressPerspectiveOverride([2], 2)).toBe(false)
  })

  it('does not clear when the eligible set is not loaded', () => {
    expect(shouldClearInProgressPerspectiveOverride(null, 1)).toBe(false)
  })

  it('clears spectator override when 0 is not eligible', () => {
    expect(shouldClearInProgressPerspectiveOverride([1, 2, 3], 0)).toBe(true)
  })
})

describe('isViewpointChangeAllowed', () => {
  it('allows spectator only when 0 is in the eligible set', () => {
    expect(isViewpointChangeAllowed(0, 'Unknown', false, null, [0])).toBe(true)
    expect(isViewpointChangeAllowed(1, 'Unknown', false, null, [0])).toBe(false)
  })

  it('allows only slots in the eligible set', () => {
    expect(isViewpointChangeAllowed(2, 'Bob', false, null, [2])).toBe(true)
    expect(isViewpointChangeAllowed(1, 'Bob', false, null, [2])).toBe(false)
  })

  it('allows stored perspectives in storage-only mode', () => {
    expect(isViewpointChangeAllowed(2, '', true, [2], null)).toBe(true)
    expect(isViewpointChangeAllowed(1, '', true, [2], null)).toBe(false)
  })

  it('allows spectator in storage-only mode when slot 0 is stored', () => {
    expect(isViewpointChangeAllowed(0, '', true, [0], null)).toBe(true)
    expect(isViewpointChangeAllowed(1, '', true, [0], null)).toBe(false)
  })

  it('allows any slot in the eligible set', () => {
    expect(isViewpointChangeAllowed(3, 'Alice', false, null, [1, 2, 3])).toBe(true)
  })

  it('does not allow change while the eligible set is absent', () => {
    expect(isViewpointChangeAllowed(1, 'Alice', false, null, null)).toBe(false)
    expect(isViewpointChangeAllowed(1, '', false, null, null)).toBe(false)
  })
})
