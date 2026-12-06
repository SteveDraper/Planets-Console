import { beforeEach, describe, expect, it } from 'vitest'
import { perspectiveRow } from '../lib/perspectiveRowTestFixtures'
import {
  SHELL_STORAGE_KEY,
  useShellStore,
  type GameInfoShellContext,
} from '../stores/shell'
import {
  applyFreshGameInfo,
  gameInfoShellContextFixture,
} from '../lib/gameInfoShellContextTestFixtures'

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
      latestAppliedGameInfoFetch: null,
      targetGameSelection: null,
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

      applyFreshGameInfo('99', unfinishedCtx(8))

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

      applyFreshGameInfo('99', unfinishedCtx(8))

      expect(useShellStore.getState().selectedTurn).toBe(14)
    })

    it('resets the selected turn when switching games', () => {
      useShellStore.setState({
        selectedGameId: '10',
        lastShellGameId: '10',
        selectedTurn: 3,
        gameInfoContext: unfinishedCtx(5),
      })

      applyFreshGameInfo('99', unfinishedCtx(8))

      expect(useShellStore.getState().selectedTurn).toBeNull()
      expect(useShellStore.getState().selectedGameId).toBe('99')
    })

    describe('change record', () => {
      it('reports a game switch', () => {
        useShellStore.setState({ lastShellGameId: '10', gameInfoContext: unfinishedCtx(5) })

        expect(applyFreshGameInfo('99', unfinishedCtx(5))).toBe(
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

        expect(applyFreshGameInfo('99', advanced)).toBe('turns-changed')
        expect(applyFreshGameInfo('99', advanced)).toBe('unchanged')
      })

      it('reports a changed host turn', () => {
        useShellStore.setState({ lastShellGameId: '99', gameInfoContext: unfinishedCtx(5) })
        const hostAdvanced = gameInfoShellContextFixture({
          ...unfinishedCtx(6),
          latestTurnByPerspective: unfinishedCtx(5).latestTurnByPerspective,
        })

        expect(applyFreshGameInfo('99', hostAdvanced)).toBe(
          'turns-changed'
        )
      })

      it('reports a change when no snapshot was held for the game', () => {
        useShellStore.setState({ lastShellGameId: '99', gameInfoContext: null })

        expect(applyFreshGameInfo('99', unfinishedCtx(5))).toBe(
          'turns-changed'
        )
      })

      it('reports no change for identical turns', () => {
        useShellStore.setState({ lastShellGameId: '99', gameInfoContext: unfinishedCtx(5) })

        expect(applyFreshGameInfo('99', unfinishedCtx(5))).toBe(
          'unchanged'
        )
      })
    })

    describe('write ordering by fetch start', () => {
      it('drops a write whose fetch started before the latest applied one', () => {
        const { startGameInfoFetch, applyGameInfoRefresh } = useShellStore.getState()
        const older = startGameInfoFetch('99')
        const newer = startGameInfoFetch('99')

        expect(applyGameInfoRefresh(newer, unfinishedCtx(8))).toBe('game-switched')
        expect(applyGameInfoRefresh(older, unfinishedCtx(5))).toBe('unchanged')
        expect(useShellStore.getState().gameInfoContext?.hostTurn).toBe(8)
      })

      it('applies writes that land in fetch order', () => {
        const { startGameInfoFetch, applyGameInfoRefresh } = useShellStore.getState()
        const first = startGameInfoFetch('99')
        const second = startGameInfoFetch('99')

        applyGameInfoRefresh(first, unfinishedCtx(5))
        expect(applyGameInfoRefresh(second, unfinishedCtx(8))).toBe('turns-changed')
        expect(useShellStore.getState().gameInfoContext?.hostTurn).toBe(8)
      })

      it('resets the ordering on a game switch', () => {
        const { startGameInfoFetch, applyGameInfoRefresh } = useShellStore.getState()
        const otherGame = startGameInfoFetch('10')
        const sameGame = startGameInfoFetch('99')

        applyGameInfoRefresh(sameGame, unfinishedCtx(5))
        expect(applyGameInfoRefresh(otherGame, unfinishedCtx(8))).toBe('game-switched')
        expect(useShellStore.getState().selectedGameId).toBe('10')
      })

      it('drops a late write for the previous game after another game is selected', () => {
        const { startGameInfoFetch, startGameSelection, applyGameInfoRefresh } =
          useShellStore.getState()
        applyGameInfoRefresh(startGameSelection('10'), unfinishedCtx(3))
        const previousGameRefresh = startGameInfoFetch('10')
        const selection = startGameSelection('99')

        expect(applyGameInfoRefresh(selection, unfinishedCtx(8))).toBe('game-switched')
        expect(applyGameInfoRefresh(previousGameRefresh, unfinishedCtx(5))).toBe('unchanged')
        expect(useShellStore.getState().selectedGameId).toBe('99')
        expect(useShellStore.getState().gameInfoContext?.hostTurn).toBe(8)
      })

      it('drops a refresh of the previous game that starts after another game is selected', () => {
        const { startGameInfoFetch, startGameSelection, applyGameInfoRefresh } =
          useShellStore.getState()
        applyGameInfoRefresh(startGameSelection('10'), unfinishedCtx(3))
        const selection = startGameSelection('99')
        const previousGameRefresh = startGameInfoFetch('10')

        expect(applyGameInfoRefresh(previousGameRefresh, unfinishedCtx(5))).toBe('unchanged')
        expect(useShellStore.getState().selectedGameId).toBe('10')
        expect(applyGameInfoRefresh(selection, unfinishedCtx(8))).toBe('game-switched')
        expect(useShellStore.getState().selectedGameId).toBe('99')
      })

      it('drops the write of a superseded selection', () => {
        const { startGameSelection, applyGameInfoRefresh } = useShellStore.getState()
        const firstSelection = startGameSelection('10')
        const secondSelection = startGameSelection('99')

        applyGameInfoRefresh(secondSelection, unfinishedCtx(8))
        expect(applyGameInfoRefresh(firstSelection, unfinishedCtx(5))).toBe('unchanged')
        expect(useShellStore.getState().selectedGameId).toBe('99')
      })

      it('applies a refresh of the target game', () => {
        const { startGameInfoFetch, startGameSelection, applyGameInfoRefresh } =
          useShellStore.getState()
        applyGameInfoRefresh(startGameSelection('99'), unfinishedCtx(5))

        expect(applyGameInfoRefresh(startGameInfoFetch('99'), unfinishedCtx(8))).toBe(
          'turns-changed'
        )
        expect(useShellStore.getState().gameInfoContext?.hostTurn).toBe(8)
      })

      it('applies refreshes of the shown game after a selection of another game fails', () => {
        const { startGameInfoFetch, startGameSelection, abandonGameSelection, applyGameInfoRefresh } =
          useShellStore.getState()
        applyGameInfoRefresh(startGameSelection('10'), unfinishedCtx(3))
        const failedSelection = startGameSelection('99')

        abandonGameSelection(failedSelection)

        expect(applyGameInfoRefresh(startGameInfoFetch('10'), unfinishedCtx(5))).toBe(
          'turns-changed'
        )
        expect(useShellStore.getState().selectedGameId).toBe('10')
      })

      it('keeps a newer selection as the target when an older selection fails', () => {
        const { startGameSelection, abandonGameSelection, applyGameInfoRefresh } =
          useShellStore.getState()
        applyGameInfoRefresh(startGameSelection('10'), unfinishedCtx(3))
        const olderSelection = startGameSelection('42')
        const newerSelection = startGameSelection('99')

        abandonGameSelection(olderSelection)

        expect(applyGameInfoRefresh(newerSelection, unfinishedCtx(8))).toBe('game-switched')
        expect(useShellStore.getState().selectedGameId).toBe('99')
      })

      it('leaves the shell untouched when it drops a write', () => {
        const { startGameInfoFetch, applyGameInfoRefresh } = useShellStore.getState()
        const older = startGameInfoFetch('99')
        applyFreshGameInfo('99', unfinishedCtx(8), {
          storageOnlyLoad: true,
          storageAvailablePerspectives: [1],
          perspectiveOverrideOrdinal: 1,
        })
        const before = useShellStore.getState()

        applyGameInfoRefresh(older, unfinishedCtx(5), { perspectiveOverrideOrdinal: null })

        const after = useShellStore.getState()
        expect(after.gameInfoContext).toBe(before.gameInfoContext)
        expect(after.perspectiveOverrideOrdinal).toBe(1)
        expect(after.storageOnlyLoad).toBe(true)
      })
    })
  })
})
