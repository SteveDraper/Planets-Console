import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it } from 'vitest'
import { gameInfoShellContextFixture } from '../lib/gameInfoShellContextTestFixtures'
import { perspectiveRow } from '../lib/perspectiveRowTestFixtures'
import { useSessionStore } from '../stores/session'
import { useShellStore } from '../stores/shell'
import { turnEnsureQueryKey, type TurnEnsureResult } from './shellContext'
import { usePlayerNames } from './usePlayerNames'

const scope = { gameId: '628580', turn: 5, perspective: 1 }

describe('usePlayerNames', () => {
  const queryClient = new QueryClient()

  function wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  }

  beforeEach(() => {
    queryClient.clear()
    useSessionStore.setState({ name: 'alice', password: null, credentialsRevision: 0 })
    useShellStore.setState({
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'dead', { raceAdjective: 'Fed', eliminationTurn: 9 })],
      }),
    })
  })

  it("moves from game-info names to the turn's names when the turn is ensured", () => {
    const { result } = renderHook(() => usePlayerNames(scope), { wrapper })
    expect(result.current.short(1)).toBe('dead (Fed)')

    act(() => {
      queryClient.setQueryData<TurnEnsureResult>(turnEnsureQueryKey(scope, 'alice', 0), {
        turnUsernamesByPlayerId: new Map([[1, 'dougp314']]),
        turnRelations: [],
        turnContentFingerprint: 'turn-content',
      })
    })
    expect(result.current.full(1)).toBe('dougp314 (Fed)')
  })

  it('keeps the same names object across renders', () => {
    const { result, rerender } = renderHook(() => usePlayerNames(scope), { wrapper })
    const first = result.current
    rerender()
    expect(result.current).toBe(first)
  })

  it('names nobody without a game', () => {
    useShellStore.setState({ gameInfoContext: null })
    const { result } = renderHook(() => usePlayerNames(null), { wrapper })
    expect(result.current.short(1)).toBe('Player 1')
  })
})
