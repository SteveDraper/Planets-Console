import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { BffHttpError } from '../api/bffHttpError'
import { useShellGameSelection } from './useShellGameSelection'
import { scoresAnalyticTableQueryKey } from '../analytics/scores/api'
import { useCredentialRequiredLoginStore } from './reportCredentialSensitiveFailure'
import { useShellStore } from '../stores/shell'
import { useSessionStore } from '../stores/session'
import { perspectiveRow } from '../lib/perspectiveRowTestFixtures'
import { buildGameInfoShellContext } from '../lib/gameInfoShell'
import { gameFixture, gameInfoFixture } from '../lib/gameInfoTestFixtures'
import {
  applyFreshGameInfo,
  gameInfoShellContextFixture,
} from '../lib/gameInfoShellContextTestFixtures'

vi.mock('../api/bff', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/bff')>()
  const { gameFixture, gameInfoFixture } = await import('../lib/gameInfoTestFixtures')
  return {
    ...actual,
    refreshGameInfo: vi.fn().mockResolvedValue(
      gameInfoFixture({ game: gameFixture({ id: 99, turn: 5 }) })
    ),
    loadAllTurnsWithProgress: vi.fn().mockResolvedValue({
      game_id: 99,
      is_game_finished: false,
      turns_written: 1,
      turns_skipped: 0,
      perspectives_touched: [1],
    }),
    fetchStoredGameInfo: vi.fn().mockResolvedValue(
      gameInfoFixture({ game: gameFixture({ id: 99, turn: 5 }) })
    ),
    fetchLoadAllTurnsStatus: vi.fn().mockResolvedValue({
      game_id: 99,
      complete: false,
      is_game_finished: false,
      expected_perspectives: [1],
      latest_turn: 5,
    }),
  }
})

import {
  fetchStoredGameInfo,
  refreshGameInfo,
  loadAllTurnsWithProgress,
  type GameInfoResponse,
} from '../api/bff'
import { turnEnsureQueryKey } from './shellContext'

function createWrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
}

describe('useShellGameSelection', () => {
  const reportShellError = vi.fn()

  beforeEach(() => {
    vi.clearAllMocks()
    useSessionStore.setState({ name: 'Alice', password: 'secret', credentialsRevision: 1 })
    useCredentialRequiredLoginStore.getState().clearForceLoginModal()
    useShellStore.setState({
      selectedGameId: '99',
      gameInfoContext: gameInfoShellContextFixture({
        hostTurn: 5,
        perspectives: [perspectiveRow(1, 'Alice')],
        isGameFinished: false,
      }),
      selectedTurn: 5,
      perspectiveOverrideOrdinal: null,
      lastShellGameId: null,
      storageOnlyLoad: false,
      storageAvailablePerspectives: null,
      latestAppliedGameInfoFetch: null,
      targetGameSelection: null,
    })
  })

  it('still applies refreshes of the shown game after selecting another game fails', async () => {
    useShellStore.getState().applyGameInfoRefresh(
      useShellStore.getState().startGameSelection('99'),
      gameInfoShellContextFixture({
        hostTurn: 5,
        perspectives: [perspectiveRow(1, 'Alice')],
        isGameFinished: false,
      })
    )
    vi.mocked(refreshGameInfo).mockImplementation(async (gameId: string) => {
      if (gameId === '42') throw new Error('network down')
      return gameInfoFixture({ game: gameFixture({ id: 99, turn: 7 }) })
    })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    act(() => {
      result.current.handleCommitGameSelection('42')
    })
    await waitFor(() => {
      expect(reportShellError).toHaveBeenCalledWith('network down')
    })
    act(() => {
      result.current.refreshUnfinishedSelectedGame()
    })
    await waitFor(() => {
      expect(useShellStore.getState().gameInfoContext?.hostTurn).toBe(7)
    })
    expect(useShellStore.getState().selectedGameId).toBe('99')
  })

  it('keeps the newly selected game when a refresh of the previous game lands late', async () => {
    const pendingRefreshByGameId = new Map<string, (value: GameInfoResponse) => void>()
    vi.mocked(refreshGameInfo).mockImplementation(
      (gameId: string) =>
        new Promise<GameInfoResponse>((resolve) => {
          pendingRefreshByGameId.set(gameId, resolve)
        })
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    act(() => {
      result.current.refreshUnfinishedSelectedGame()
    })
    act(() => {
      result.current.handleCommitGameSelection('42')
    })
    await waitFor(() => {
      expect(pendingRefreshByGameId.size).toBe(2)
    })

    await act(async () => {
      pendingRefreshByGameId.get('42')?.(gameInfoFixture({ game: gameFixture({ id: 42, turn: 3 }) }))
    })
    await waitFor(() => {
      expect(useShellStore.getState().selectedGameId).toBe('42')
    })
    await act(async () => {
      pendingRefreshByGameId.get('99')?.(gameInfoFixture({ game: gameFixture({ id: 99, turn: 5 }) }))
    })
    await waitFor(() => {
      expect(result.current.isGameRefreshPending).toBe(false)
    })

    expect(useShellStore.getState().selectedGameId).toBe('42')
    expect(useShellStore.getState().gameInfoContext?.hostTurn).toBe(3)
  })

  it('marks load-all pending during commit with load-all option before refresh finishes', async () => {
    let resolveRefresh!: (value: GameInfoResponse) => void
    vi.mocked(refreshGameInfo).mockImplementation(
      () =>
        new Promise<GameInfoResponse>((resolve) => {
          resolveRefresh = resolve
        })
    )

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    act(() => {
      result.current.handleCommitGameSelection('99', { loadAllTurns: true })
    })

    await waitFor(() => {
      expect(result.current.isLoadAllTurnsPending).toBe(true)
      expect(result.current.isGameRefreshPending).toBe(true)
    })

    await act(async () => {
      resolveRefresh(gameInfoFixture({ game: gameFixture({ id: 99, turn: 5 }) }))
    })

    await waitFor(() => {
      expect(loadAllTurnsWithProgress).toHaveBeenCalled()
    })
  })

  it('does not mark load-all pending during refresh without load-all option', async () => {
    let resolveRefresh!: (value: GameInfoResponse) => void
    vi.mocked(refreshGameInfo).mockImplementation(
      () =>
        new Promise<GameInfoResponse>((resolve) => {
          resolveRefresh = resolve
        })
    )

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    act(() => {
      result.current.handleCommitGameSelection('99')
    })

    await waitFor(() => {
      expect(result.current.isGameRefreshPending).toBe(true)
      expect(result.current.isLoadAllTurnsPending).toBe(false)
    })

    await act(async () => {
      resolveRefresh(gameInfoFixture({ game: gameFixture({ id: 99, turn: 5 }) }))
    })
  })

  it('disables load-all when status reports complete', async () => {
    const { fetchLoadAllTurnsStatus } = await import('../api/bff')
    vi.mocked(fetchLoadAllTurnsStatus).mockResolvedValue({
      game_id: 99,
      complete: true,
      is_game_finished: true,
      expected_perspectives: [1],
      latest_turn: 10,
    })

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(result.current.isLoadAllTurnsDisabled).toBe(true)
    })
  })

  it('reports shell error when load-all is triggered without login', async () => {
    useSessionStore.setState({ name: '', password: '', credentialsRevision: 0 })

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    act(() => {
      result.current.handleLoadAllTurns()
    })

    expect(reportShellError).toHaveBeenCalled()
    expect(loadAllTurnsWithProgress).not.toHaveBeenCalled()
  })

  it('runs load-all mutation with session credentials', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await act(async () => {
      result.current.handleLoadAllTurns()
    })

    await waitFor(() => {
      expect(loadAllTurnsWithProgress).toHaveBeenCalledWith(
        '99',
        { username: 'Alice' },
        expect.any(Function)
      )
    })
  })

  it('on load-all 401 clears session, requests login modal, and skips shell error', async () => {
    vi.mocked(loadAllTurnsWithProgress).mockRejectedValue(
      new BffHttpError(401, 'Login credentials are required.', 'POST /load-all')
    )

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await act(async () => {
      result.current.handleLoadAllTurns()
    })

    await waitFor(() => {
      expect(useSessionStore.getState().name).toBeNull()
      expect(useCredentialRequiredLoginStore.getState().forceLoginModal).toBe(true)
    })
    expect(reportShellError).not.toHaveBeenCalled()
  })

  it('reports shell error when final turn load fails for some perspectives', async () => {
    useShellStore.setState({
      gameInfoContext: gameInfoShellContextFixture({
        hostTurn: 5,
        perspectives: [perspectiveRow(1, 'Alice'), perspectiveRow(2, 'Bob')],
      }),
    })
    vi.mocked(loadAllTurnsWithProgress).mockResolvedValue({
      game_id: 99,
      is_game_finished: true,
      turns_written: 10,
      turns_skipped: 0,
      perspectives_touched: [1, 2],
      final_turn_load_failures: [2],
    })

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await act(async () => {
      result.current.handleLoadAllTurns()
    })

    await waitFor(() => {
      expect(reportShellError).toHaveBeenCalledWith(
        'Load-all finished but the final turn could not be fetched for Bob (perspective 2). Retry Load all turns or change turn to load the latest turn manually.'
      )
    })
  })

  it('does not report shell error when final turn load succeeds for all perspectives', async () => {
    vi.mocked(loadAllTurnsWithProgress).mockResolvedValue({
      game_id: 99,
      is_game_finished: true,
      turns_written: 10,
      turns_skipped: 0,
      perspectives_touched: [1],
      final_turn_load_failures: [],
    })

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await act(async () => {
      result.current.handleLoadAllTurns()
    })

    await waitFor(() => {
      expect(loadAllTurnsWithProgress).toHaveBeenCalled()
    })
    expect(reportShellError).not.toHaveBeenCalled()
  })

  it('refreshUnfinishedSelectedGame keeps selected turn when host turn advances', async () => {
    useShellStore.setState({
      selectedGameId: '99',
      lastShellGameId: '99',
      selectedTurn: 5,
      gameInfoContext: gameInfoShellContextFixture({
        hostTurn: 5,
        perspectives: [perspectiveRow(1, 'Alice')],
        isGameFinished: false,
      }),
    })
    vi.mocked(refreshGameInfo).mockResolvedValue(
      gameInfoFixture({ game: gameFixture({ id: 99, turn: 8 }) })
    )

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await act(async () => {
      result.current.refreshUnfinishedSelectedGame()
    })

    await waitFor(() => {
      expect(refreshGameInfo).toHaveBeenCalledWith('99', { username: 'Alice' })
      expect(useShellStore.getState().gameInfoContext?.hostTurn).toBe(8)
    })
    expect(useShellStore.getState().selectedTurn).toBe(5)
  })

  describe('context rebuild after load-all', () => {
    // Shaped like game 691384 during its accelerated start, after load-all stored turns 1..3.
    const storedAfterLoadAll = gameInfoFixture({
      game: gameFixture({ id: 99, turn: 1 }),
      latest_turns: [
        { perspective: 0, turn: 1 },
        { perspective: 1, turn: 3 },
      ],
    })

    it('rebuilds the context from stored info and invalidates turn and analytic queries', async () => {
      vi.mocked(fetchStoredGameInfo).mockResolvedValue(storedAfterLoadAll)
      const scope = { gameId: '99', turn: 3, perspective: 1 }
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      client.setQueryData(turnEnsureQueryKey(scope, 'Alice', 1), {})
      client.setQueryData(scoresAnalyticTableQueryKey(scope, { includeBuildInference: false }), {})
      useShellStore.setState({ lastShellGameId: '99' })
      applyFreshGameInfo('99', buildGameInfoShellContext(storedAfterLoadAll))
      const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
        wrapper: createWrapper(client),
      })

      await act(async () => {
        result.current.handleLoadAllTurns()
      })

      await waitFor(() => {
        expect(fetchStoredGameInfo).toHaveBeenCalledWith('99')
        expect(client.getQueryState(scoresAnalyticTableQueryKey(scope, { includeBuildInference: false }))?.isInvalidated).toBe(
          true
        )
      })
      expect(client.getQueryState(turnEnsureQueryKey(scope, 'Alice', 1))?.isInvalidated).toBe(true)
      expect(useShellStore.getState().gameInfoContext?.latestTurnByPerspective.get(1)).toBe(3)
    })

    it('makes the stored-info rebuild the last context write of a refresh with load-all', async () => {
      vi.mocked(refreshGameInfo).mockResolvedValue(
        gameInfoFixture({
          game: gameFixture({ id: 99, turn: 1 }),
          latest_turns: [
            { perspective: 0, turn: 1 },
            { perspective: 1, turn: 2 },
          ],
        })
      )
      vi.mocked(fetchStoredGameInfo).mockResolvedValue(storedAfterLoadAll)
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
        wrapper: createWrapper(client),
      })

      act(() => {
        result.current.handleCommitGameSelection('99', { loadAllTurns: true })
      })

      await waitFor(() => {
        expect(result.current.isGameRefreshPending).toBe(false)
      })
      expect(loadAllTurnsWithProgress).toHaveBeenCalled()
      expect(useShellStore.getState().gameInfoContext?.latestTurnByPerspective.get(1)).toBe(3)
    })

    it('drops a refresh still in flight when the load-all rebuild lands first', async () => {
      let resolveRefresh!: (value: GameInfoResponse) => void
      vi.mocked(refreshGameInfo).mockImplementation(
        () =>
          new Promise<GameInfoResponse>((resolve) => {
            resolveRefresh = resolve
          })
      )
      vi.mocked(fetchStoredGameInfo).mockResolvedValue(storedAfterLoadAll)
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const { result } = renderHook(() => useShellGameSelection({ reportShellError }), {
        wrapper: createWrapper(client),
      })

      act(() => {
        result.current.refreshUnfinishedSelectedGame()
      })
      await waitFor(() => {
        expect(refreshGameInfo).toHaveBeenCalled()
      })
      await act(async () => {
        await result.current.handleLoadAllTurns()
      })
      await waitFor(() => {
        expect(useShellStore.getState().gameInfoContext?.latestTurnByPerspective.get(1)).toBe(3)
      })

      await act(async () => {
        resolveRefresh(
          gameInfoFixture({
            game: gameFixture({ id: 99, turn: 1 }),
            latest_turns: [
              { perspective: 0, turn: 1 },
              { perspective: 1, turn: 2 },
            ],
          })
        )
      })

      await waitFor(() => {
        expect(result.current.isGameRefreshPending).toBe(false)
      })
      expect(useShellStore.getState().gameInfoContext?.latestTurnByPerspective.get(1)).toBe(3)
    })
  })
})
