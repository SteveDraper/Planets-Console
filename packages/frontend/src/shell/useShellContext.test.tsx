import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { useShellContext } from './useShellContext'
import { useShellStore } from '../stores/shell'
import { useSessionStore } from '../stores/session'
import {
  installPlayerColorsStorePort,
  resetPlayerColorsStoreState,
  usePlayerColorsStore,
} from '../stores/playerColors'
import { DiplomacyTier } from '../lib/diplomacyTier'
import { perspectiveRow } from '../lib/perspectiveRowTestFixtures'
import { resetPlayerColorResolutionPort } from '../lib/playerColor'
import { gameInfoShellContextFixture } from '../lib/gameInfoShellContextTestFixtures'
import { playerFixture, turnEnsureResponseFixture } from '../lib/gameInfoTestFixtures'
import { turnContentFingerprint } from '../lib/turnContentFingerprint'
import type { TurnEnsureResponse } from '../api/bff'

vi.mock('../api/bff', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/bff')>()
  return {
    ...actual,
    ensureTurnData: vi.fn(),
    fetchStoredTurnPerspectives: vi.fn().mockResolvedValue({ perspectives: [1] }),
    fetchViewpointEligibility: vi.fn().mockResolvedValue({ perspectives: [1] }),
  }
})

import { ensureTurnData, fetchStoredTurnPerspectives, fetchViewpointEligibility } from '../api/bff'

function relation(
  playerid: number,
  playertoid: number,
  relationfrom: number,
  relationto: number
): TurnEnsureResponse['relations'][number] {
  return { id: 0, playerid, playertoid, relationfrom, relationto, conflictlevel: 0, color: '' }
}

function createWrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
}

describe('useShellContext', () => {
  const reportShellError = vi.fn()

  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(ensureTurnData).mockResolvedValue(turnEnsureResponseFixture())
    vi.mocked(fetchViewpointEligibility).mockResolvedValue({ perspectives: [1, 2, 3] })
    vi.mocked(fetchStoredTurnPerspectives).mockResolvedValue({ perspectives: [1] })
    resetPlayerColorsStoreState()
    resetPlayerColorResolutionPort()
    installPlayerColorsStorePort()
    useSessionStore.setState({ name: 'Alice', password: '', credentialsRevision: 0 })
    useShellStore.setState({
      selectedGameId: null,
      gameInfoContext: null,
      selectedTurn: null,
      perspectiveOverrideOrdinal: null,
      lastShellGameId: null,
      storageOnlyLoad: false,
      storageAvailablePerspectives: null,
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('derives analyticScope and gates turn ensure until scope is complete', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    const { result, rerender } = renderHook(
      () => useShellContext({ reportShellError }),
      { wrapper: createWrapper(client) }
    )

    expect(result.current.analyticScope).toBeNull()
    expect(result.current.turnEnsureEnabled).toBe(false)
    expect(result.current.turnDataReady).toBe(false)

    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice')],
      }),
      selectedTurn: 5,
    })
    rerender()

    await waitFor(() => {
      expect(result.current.analyticScope).toEqual({
        gameId: '628580',
        turn: 5,
        perspective: 1,
        username: 'Alice',
      })
    })
    expect(result.current.turnEnsureEnabled).toBe(true)

    await waitFor(() => {
      expect(result.current.turnDataReady).toBe(true)
    })
    expect(ensureTurnData).toHaveBeenCalledWith('628580', {
      turn: 5,
      perspective: 1,
      username: 'Alice',
    })
  })

  it('sends username only to ensureTurnData (no password)', async () => {
    useSessionStore.getState().adoptLoginName('Alice')
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice')],
      }),
      selectedTurn: 5,
    })

    renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(ensureTurnData).toHaveBeenCalledWith('628580', {
        turn: 5,
        perspective: 1,
        username: 'Alice',
      })
    })
  })

  it('fails closed without login when not storage-only', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useSessionStore.setState({ name: '', password: '' })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice')],
      }),
      selectedTurn: 5,
      storageOnlyLoad: false,
    })

    const { result } = renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    expect(result.current.analyticScope).toBeNull()
    expect(result.current.selectedViewpointOrdinal).toBeNull()
    expect(result.current.shellViewpoints.every((row) => row.disabled)).toBe(true)
    expect(result.current.turnBlockedNoLogin).toBe(false)
    expect(result.current.turnEnsureEnabled).toBe(false)
  })

  it('retries storage perspective resync after effect cleanup before fetch completes', async () => {
    useSessionStore.setState({ name: '', password: '', credentialsRevision: 0 })
    let resolveFetch!: (value: { perspectives: number[] }) => void
    vi.mocked(fetchStoredTurnPerspectives).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveFetch = resolve
        })
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice')],
      }),
      selectedTurn: 5,
      storageOnlyLoad: true,
      storageAvailablePerspectives: [1],
    })

    const { unmount } = renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(fetchStoredTurnPerspectives).toHaveBeenCalledTimes(1)
    })
    unmount()

    renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(fetchStoredTurnPerspectives).toHaveBeenCalledTimes(2)
    })
    resolveFetch({ perspectives: [1] })
  })

  it('refetches turn ensure when credentials revision changes', async () => {
    useSessionStore.setState({ name: 'Alice', password: 'wrong', credentialsRevision: 1 })
    vi.mocked(ensureTurnData)
      .mockRejectedValueOnce(new Error('Bad password'))
      .mockResolvedValueOnce(turnEnsureResponseFixture())
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice')],
      }),
      selectedTurn: 5,
    })

    const { result } = renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(result.current.turnEnsureIsError).toBe(true)
    })
    expect(ensureTurnData).toHaveBeenCalledTimes(1)

    useSessionStore.getState().adoptLoginName('Alice')

    await waitFor(() => {
      expect(result.current.turnDataReady).toBe(true)
    })
    expect(ensureTurnData).toHaveBeenCalledTimes(2)
    expect(ensureTurnData).toHaveBeenLastCalledWith('628580', {
      turn: 5,
      perspective: 1,
      username: 'Alice',
    })
  })

  it('exposes the turn content fingerprint of the current ensure answer only', async () => {
    const firstAnswer = turnEnsureResponseFixture({ players: [playerFixture({ id: 1 })] })
    const newCredentialsAnswer = turnEnsureResponseFixture({ players: [playerFixture({ id: 2 })] })
    let answerNewCredentials: (response: TurnEnsureResponse) => void = () => {}
    vi.mocked(ensureTurnData)
      .mockResolvedValueOnce(firstAnswer)
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            answerNewCredentials = resolve
          })
      )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice')],
      }),
      selectedTurn: 5,
    })

    const { result } = renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(result.current.turnContentFingerprint).toBe(turnContentFingerprint(firstAnswer))
    })

    act(() => {
      useSessionStore.getState().adoptLoginName('Alice')
    })

    await waitFor(() => {
      expect(ensureTurnData).toHaveBeenCalledTimes(2)
    })
    expect(result.current.turnContentFingerprint).toBeNull()
    expect(result.current.turnDataReady).toBe(false)

    act(() => {
      answerNewCredentials(newCredentialsAnswer)
    })

    await waitFor(() => {
      expect(result.current.turnContentFingerprint).toBe(
        turnContentFingerprint(newCredentialsAnswer)
      )
    })
  })

  it('reports turn ensure failures via reportShellError', async () => {
    vi.mocked(ensureTurnData).mockRejectedValueOnce(new Error('Ensure failed'))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice')],
      }),
      selectedTurn: 5,
    })

    renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(reportShellError).toHaveBeenCalledWith('Ensure failed')
    })
  })

  describe('turn selection', () => {
    // Accelerated start: the host is at turn 1 while Alice has played up to turn 3.
    const acceleratedStart = gameInfoShellContextFixture({
      hostTurn: 1,
      isGameFinished: false,
      perspectives: [perspectiveRow(1, 'Alice'), perspectiveRow(2, 'Bob')],
      latestTurnByPerspective: new Map([
        [0, 1],
        [1, 3],
        [2, 3],
      ]),
    })

    function renderShellContext() {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      return renderHook(() => useShellContext({ reportShellError }), {
        wrapper: createWrapper(client),
      })
    }

    it("selects the resolved viewpoint's own latest turn when no turn is selected", async () => {
      useShellStore.setState({
        selectedGameId: '691384',
        lastShellGameId: '691384',
        gameInfoContext: acceleratedStart,
        selectedTurn: null,
      })

      const { result } = renderShellContext()

      await waitFor(() => {
        expect(useShellStore.getState().selectedTurn).toBe(3)
      })
      expect(result.current.turnControlMax).toBe(3)
      expect(result.current.analyticScope?.turn).toBe(3)
    })

    it('keeps a future turn when the viewpoint resolves after a reload', async () => {
      useShellStore.setState({
        selectedGameId: '691384',
        lastShellGameId: '691384',
        gameInfoContext: acceleratedStart,
        selectedTurn: 6,
      })

      const { result } = renderShellContext()

      await waitFor(() => {
        expect(result.current.analyticScope?.turn).toBe(3)
      })
      expect(result.current.turnControlMax).toBe(3)
      expect(useShellStore.getState().selectedTurn).toBe(6)
      expect(result.current.isFuture).toBe(true)
    })

    it('clamps the turn on a change to a viewpoint with a lower maximum', async () => {
      vi.mocked(fetchViewpointEligibility).mockResolvedValue({ perspectives: [0, 1, 2] })
      useShellStore.setState({
        selectedGameId: '691384',
        lastShellGameId: '691384',
        gameInfoContext: acceleratedStart,
        selectedTurn: 3,
        perspectiveOverrideOrdinal: 1,
      })

      const { result } = renderShellContext()
      await waitFor(() => {
        expect(result.current.selectedViewpointOrdinal).toBe(1)
      })

      act(() => {
        result.current.onViewpointChange(0)
      })

      await waitFor(() => {
        expect(useShellStore.getState().selectedTurn).toBe(1)
      })
      expect(result.current.turnControlMax).toBe(1)
    })
  })

  it("setTurn clamps to minimum 1 and allows future turns beyond the viewpoint's latest turn", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice')],
      }),
      selectedTurn: 5,
    })

    const { result } = renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })
    await waitFor(() => {
      expect(result.current.turnControlMax).toBe(10)
    })

    act(() => {
      result.current.setTurn(0)
    })
    expect(useShellStore.getState().selectedTurn).toBe(1)

    act(() => {
      result.current.setTurn(12)
    })
    expect(useShellStore.getState().selectedTurn).toBe(12)
    expect(result.current.isFuture).toBe(true)
    expect(result.current.futureTurnOffset).toBe(2)
  })

  it('stepTurn delegates to setTurn and clamps decrement at 1', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice')],
      }),
      selectedTurn: 5,
    })

    const { result } = renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })
    await waitFor(() => {
      expect(result.current.turnControlMax).toBe(10)
    })

    act(() => {
      result.current.stepTurn(1)
    })
    expect(useShellStore.getState().selectedTurn).toBe(6)

    act(() => {
      result.current.stepTurn(-10)
    })
    expect(useShellStore.getState().selectedTurn).toBe(1)
  })

  it('lets a storage-only session step away from a turn with no stored perspective', async () => {
    useSessionStore.setState({ name: '', password: '', credentialsRevision: 0 })
    vi.mocked(fetchStoredTurnPerspectives).mockImplementation((_gameId, turn) =>
      Promise.resolve({ perspectives: turn >= 5 ? [2] : [] })
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice'), perspectiveRow(2, 'Bob')],
        latestTurnByPerspective: new Map([
          [0, 4],
          [1, 9],
          [2, 8],
        ]),
      }),
      selectedTurn: 3,
      storageOnlyLoad: true,
      storageAvailablePerspectives: [],
      perspectiveOverrideOrdinal: null,
    })

    const { result } = renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(fetchStoredTurnPerspectives).toHaveBeenCalledWith('628580', 3)
    })
    expect(result.current.selectedViewpointOrdinal).toBeNull()
    expect(result.current.turnControlMax).toBe(9)
    expect(result.current.analyticScope).toBeNull()

    act(() => {
      result.current.stepTurn(1)
    })
    expect(useShellStore.getState().selectedTurn).toBe(4)
    await waitFor(() => {
      expect(fetchStoredTurnPerspectives).toHaveBeenCalledWith('628580', 4)
    })
    expect(result.current.analyticScope).toBeNull()
    expect(ensureTurnData).not.toHaveBeenCalled()

    act(() => {
      result.current.setTurn(5)
    })

    await waitFor(() => {
      expect(result.current.selectedViewpointOrdinal).toBe(2)
    })
    expect(result.current.turnControlMax).toBe(8)
    expect(result.current.analyticScope).toEqual({ gameId: '628580', turn: 5, perspective: 2 })
    await waitFor(() => {
      expect(ensureTurnData).toHaveBeenCalledWith('628580', {
        turn: 5,
        perspective: 2,
        username: '',
      })
    })
    expect(ensureTurnData).toHaveBeenCalledTimes(1)
  })

  it('resyncs to spectator when turn change stores only pseudo perspective 0', async () => {
    useSessionStore.setState({ name: '', password: '', credentialsRevision: 0 })
    vi.mocked(fetchStoredTurnPerspectives).mockImplementation((_gameId, turn) =>
      Promise.resolve({ perspectives: turn === 5 ? [2] : [0] })
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice'), perspectiveRow(2, 'Bob')],
        isGameFinished: false,
      }),
      selectedTurn: 5,
      storageOnlyLoad: true,
      storageAvailablePerspectives: [2],
      perspectiveOverrideOrdinal: 2,
    })

    const { result, rerender } = renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(fetchStoredTurnPerspectives).toHaveBeenCalledWith('628580', 5)
    })

    useShellStore.setState({ selectedTurn: 6 })
    rerender()

    await waitFor(() => {
      expect(fetchStoredTurnPerspectives).toHaveBeenCalledWith('628580', 6)
    })
    await waitFor(() => {
      expect(result.current.selectedViewpointOrdinal).toBe(0)
      expect(result.current.analyticScope).toEqual({
        gameId: '628580',
        turn: 6,
        perspective: 0,
      })
    })
  })

  it('installs player color paint context from ensure turn relations', async () => {
    vi.mocked(ensureTurnData).mockResolvedValue(
      turnEnsureResponseFixture({
        relations: [
          relation(10, 20, DiplomacyTier.SAFE_PASSAGE, DiplomacyTier.AMBASSADOR),
          relation(10, 30, DiplomacyTier.NONE, DiplomacyTier.NONE),
          relation(20, 10, DiplomacyTier.FULL_ALLIANCE, DiplomacyTier.SAFE_PASSAGE),
        ],
      })
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [
          perspectiveRow(1, 'Alice', { playerId: 10 }),
          perspectiveRow(2, 'Bob', { playerId: 20 }),
          perspectiveRow(3, 'Carol', { playerId: 30 }),
        ],
      }),
      selectedTurn: 5,
    })

    renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(usePlayerColorsStore.getState().viewpointPlayerId).toBe(10)
    })
    const paint = usePlayerColorsStore.getState()
    expect([...paint.inboundRelationFromByPlayerId.entries()]).toEqual([
      [20, DiplomacyTier.SAFE_PASSAGE],
      [30, DiplomacyTier.NONE],
    ])
    expect(paint.rosterPlayerIds).toEqual([10, 20, 30])
    expect(paint.paintSnapshot.viewpointPlayerId).toBe(10)
    expect(paint.paintSnapshot.inCircleMemberIds).toEqual([10, 20])
    expect(paint.paintSnapshot.outOfCircleMemberIds).toEqual([30])
  })

  it('clears player color paint context when turn ensure is no longer ready', async () => {
    vi.mocked(ensureTurnData).mockResolvedValue(
      turnEnsureResponseFixture({
        relations: [relation(10, 20, DiplomacyTier.SAFE_PASSAGE, DiplomacyTier.NONE)],
      })
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [
          perspectiveRow(1, 'Alice', { playerId: 10 }),
          perspectiveRow(2, 'Bob', { playerId: 20 }),
        ],
      }),
      selectedTurn: 5,
    })

    const { rerender } = renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(usePlayerColorsStore.getState().viewpointPlayerId).toBe(10)
    })

    useShellStore.setState({
      selectedGameId: null,
      gameInfoContext: null,
      selectedTurn: null,
    })
    rerender()

    await waitFor(() => {
      expect(usePlayerColorsStore.getState().viewpointPlayerId).toBeNull()
    })
    expect(usePlayerColorsStore.getState().rosterPlayerIds).toEqual([])
    expect(usePlayerColorsStore.getState().inboundRelationFromByPlayerId.size).toBe(0)
  })

  it('refetches viewpoint eligibility on identity switch and offers spectator iff 0 is in the set', async () => {
    vi.mocked(fetchViewpointEligibility).mockImplementation(async (_gameId, username) => {
      if (username === 'Alice') return { perspectives: [1] }
      return { perspectives: [0] }
    })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useShellStore.setState({
      selectedGameId: '628580',
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Alice'), perspectiveRow(2, 'Bob')],
        isGameFinished: false,
      }),
      selectedTurn: 5,
    })

    const { result } = renderHook(() => useShellContext({ reportShellError }), {
      wrapper: createWrapper(client),
    })

    await waitFor(() => {
      expect(fetchViewpointEligibility).toHaveBeenCalledWith('628580', 'Alice')
      expect(result.current.selectedViewpointOrdinal).toBe(1)
    })
    expect(result.current.shellViewpoints.some((row) => row.ordinal === 0)).toBe(false)

    act(() => {
      useSessionStore.setState({ name: 'Unknown' })
    })

    await waitFor(() => {
      expect(fetchViewpointEligibility).toHaveBeenCalledWith('628580', 'Unknown')
      expect(result.current.selectedViewpointOrdinal).toBe(0)
    })
    expect(result.current.shellViewpoints[0]?.ordinal).toBe(0)
  })
})
