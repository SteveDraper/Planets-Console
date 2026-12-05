import { beforeEach, describe, expect, it } from 'vitest'
import { perspectiveRow } from '../lib/perspectiveRowTestFixtures'
import {
  SHELL_STORAGE_KEY,
  useShellStore,
  type GameInfoShellContext,
} from '../stores/shell'
import { gameInfoShellContextFixture } from '../lib/gameInfoShellContextTestFixtures'

function unfinishedCtx(hostTurn: number): GameInfoShellContext {
  return gameInfoShellContextFixture({
    hostTurn,
    perspectives: [perspectiveRow(1, 'Alice')],
    isGameFinished: false,
  })
}

describe('useShellStore', () => {
  beforeEach(() => {
    localStorage.removeItem(SHELL_STORAGE_KEY)
    useShellStore.setState({
      selectedGameId: null,
      gameInfoContext: null,
      selectedTurn: null,
      perspectiveOverrideOrdinal: null,
      lastShellGameId: null,
      storageOnlyLoad: false,
      storageAvailablePerspectives: null,
      viewMode: 'map',
    })
  })

  it('defaults shell fields before persistence', () => {
    expect(useShellStore.getState().selectedGameId).toBeNull()
    expect(useShellStore.getState().selectedTurn).toBeNull()
    expect(useShellStore.getState().perspectiveOverrideOrdinal).toBeNull()
    expect(useShellStore.getState().viewMode).toBe('map')
  })

  it('persists selected game, turn, viewpoint, and view mode to localStorage', () => {
    useShellStore.getState().setViewMode('tabular')
    useShellStore.setState({
      selectedGameId: '628580',
      selectedTurn: 42,
      perspectiveOverrideOrdinal: 2,
      lastShellGameId: '628580',
    })

    const raw = localStorage.getItem(SHELL_STORAGE_KEY)
    expect(raw).toBeTruthy()
    expect(raw).toContain('628580')
    expect(raw).toContain('42')
    expect(raw).toContain('"perspectiveOverrideOrdinal":2')
    expect(raw).toContain('tabular')
  })

  it('does not persist game info context', () => {
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'A', { raceName: 'Federation' })],
        isGameFinished: false,
        sectorDisplayName: 'Test Sector',
      }),
    })

    const raw = localStorage.getItem(SHELL_STORAGE_KEY)
    expect(raw).toBeTruthy()
    expect(raw).not.toContain('Test Sector')
    expect(raw).not.toContain('Federation')
  })

  describe('applyGameInfoRefresh', () => {
    it('keeps the selected turn on a same-game refresh', () => {
      useShellStore.setState({
        selectedGameId: '99',
        lastShellGameId: '99',
        selectedTurn: 5,
        gameInfoContext: unfinishedCtx(5),
      })

      useShellStore.getState().applyGameInfoRefresh('99', unfinishedCtx(8))

      const state = useShellStore.getState()
      expect(state.selectedTurn).toBe(5)
      expect(state.gameInfoContext?.hostTurn).toBe(8)
    })

    it('keeps a future turn on a same-game refresh', () => {
      useShellStore.setState({
        selectedGameId: '99',
        lastShellGameId: '99',
        selectedTurn: 14,
        gameInfoContext: unfinishedCtx(8),
      })

      useShellStore.getState().applyGameInfoRefresh('99', unfinishedCtx(8))

      expect(useShellStore.getState().selectedTurn).toBe(14)
    })

    it('resets the selected turn when switching games', () => {
      useShellStore.setState({
        selectedGameId: '10',
        lastShellGameId: '10',
        selectedTurn: 3,
        gameInfoContext: unfinishedCtx(5),
      })

      useShellStore.getState().applyGameInfoRefresh('99', unfinishedCtx(8))

      expect(useShellStore.getState().selectedTurn).toBeNull()
      expect(useShellStore.getState().selectedGameId).toBe('99')
    })

    describe('change record', () => {
      it('reports a game switch', () => {
        useShellStore.setState({ lastShellGameId: '10', gameInfoContext: unfinishedCtx(5) })

        expect(useShellStore.getState().applyGameInfoRefresh('99', unfinishedCtx(5))).toBe(
          'game-switched'
        )
      })

      it('reports a changed latest turn, compared with the snapshot it replaces', () => {
        useShellStore.setState({ lastShellGameId: '99', gameInfoContext: unfinishedCtx(1) })
        const advanced = gameInfoShellContextFixture({
          ...unfinishedCtx(1),
          latestTurnByPerspective: new Map([
            [0, 1],
            [1, 3],
          ]),
        })

        expect(useShellStore.getState().applyGameInfoRefresh('99', advanced)).toBe('turns-changed')
        expect(useShellStore.getState().applyGameInfoRefresh('99', advanced)).toBe('unchanged')
      })

      it('reports a changed host turn', () => {
        useShellStore.setState({ lastShellGameId: '99', gameInfoContext: unfinishedCtx(5) })
        const hostAdvanced = gameInfoShellContextFixture({
          ...unfinishedCtx(6),
          latestTurnByPerspective: unfinishedCtx(5).latestTurnByPerspective,
        })

        expect(useShellStore.getState().applyGameInfoRefresh('99', hostAdvanced)).toBe(
          'turns-changed'
        )
      })

      it('reports a change when no snapshot was held for the game', () => {
        useShellStore.setState({ lastShellGameId: '99', gameInfoContext: null })

        expect(useShellStore.getState().applyGameInfoRefresh('99', unfinishedCtx(5))).toBe(
          'turns-changed'
        )
      })

      it('reports no change for identical turns', () => {
        useShellStore.setState({ lastShellGameId: '99', gameInfoContext: unfinishedCtx(5) })

        expect(useShellStore.getState().applyGameInfoRefresh('99', unfinishedCtx(5))).toBe(
          'unchanged'
        )
      })
    })
  })
})
