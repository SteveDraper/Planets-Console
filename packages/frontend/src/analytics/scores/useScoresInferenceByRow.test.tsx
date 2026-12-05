import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor, type RenderHookOptions } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import type { TableDataResponse } from '../../api/bff'
import * as bff from '../../api/bff'
import {
  delay,
  emitComplete,
  scope,
  tableData,
  type StreamHandlers,
} from './scoresInferenceStreamTestFixtures'
import { useScoresInferenceByRow, type ScoresInferenceTablePause } from './useScoresInferenceByRow'

const unpausedTable: ScoresInferenceTablePause = {
  isGloballyPaused: false,
  syncPausedFromStream: () => {},
}

function renderInferenceHook<Result, Props>(
  renderCallback: (props: Props) => Result,
  options?: RenderHookOptions<Props>
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return renderHook(renderCallback, {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
    ...options,
  })
}

function longLivedTableStream(
  emitPhases: Array<(handlers: StreamHandlers) => void | Promise<void>>
): () => number {
  let streamCallCount = 0

  vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
    async (_scope, _playerIds, handlers) => {
      streamCallCount += 1
      for (const emitPhase of emitPhases) {
        await emitPhase(handlers)
        await delay(0)
      }
      await new Promise<void>((resolve) => {
        handlers.signal?.addEventListener('abort', () => {
          resolve()
        })
      })
    }
  )

  return () => streamCallCount
}

function emitSolution(onEvent: StreamHandlers['onEvent'], playerId: number): void {
  onEvent({
    type: 'solution',
    playerId,
    solutions: [
      {
        objectiveValue: 10,
        actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
      },
    ],
  })
}

function emitProgress(
  onEvent: StreamHandlers['onEvent'],
  playerId: number,
  policyStepId = 'tier_1'
): void {
  onEvent({
    type: 'progress',
    playerId,
    policyStepId,
  })
}


describe('useScoresInferenceByRow', () => {
  it('returns pending while the table inference stream is in flight', () => {
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      () => new Promise(() => {})
    )

    const { result } = renderInferenceHook(() => useScoresInferenceByRow(tableData, scope, true, unpausedTable))

    expect(result.current.inferenceByRow).toHaveLength(2)
    expect(result.current.inferenceByRow?.[0]).toMatchObject({
      playerId: 8,
      displayStatus: 'pending',
    })
    expect(result.current.inferenceByRow?.[0]?.freshness).toBeUndefined()
    expect(result.current.inferenceByRow?.[1]).toMatchObject({
      playerId: 9,
      displayStatus: 'pending',
    })
    expect(result.current.inferenceByRow?.[1]?.freshness).toBeUndefined()
  })

  it('shows turn load only for the player that receives the no-stored prelude', async () => {
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({ type: 'no_stored_row', playerId: 8 })
        await new Promise(() => {})
      }
    )

    const { result } = renderInferenceHook(() => useScoresInferenceByRow(tableData, scope, true, unpausedTable))

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.freshness).toBe('turn-load')
    })
    expect(result.current.inferenceByRow?.[1]?.freshness).toBeUndefined()
  })

  it('merges settled inference independently per player from the table stream', async () => {
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({
          type: 'complete',
          playerId: 8,
          status: 'exact',
          displayStatus: 'success',
          summary: 'Player 8 ok',
          solutionCount: 1,
          isComplete: true,
        })
        handlers.onEvent({
          type: 'error',
          playerId: 9,
          detail: '502 player 9 failed',
        })
      }
    )

    const { result } = renderInferenceHook(() => useScoresInferenceByRow(tableData, scope, true, unpausedTable))

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('success')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('failure')
    })
    expect(result.current.inferenceByRow?.[0]?.summary).toBe('Player 8 ok')
    expect(result.current.inferenceByRow?.[1]?.summary).toContain('502')
  })

  it('shows count badge when first solution arrives before complete', async () => {
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({
          type: 'solution',
          playerId: 8,
          solutions: [
            {
              objectiveValue: 10,
              actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
            },
          ],
        })
        await new Promise(() => {})
      }
    )

    const { result } = renderInferenceHook(() => useScoresInferenceByRow(tableData, scope, true, unpausedTable))

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.solutionCount).toBe(1)
      expect(result.current.inferenceByRow?.[0]?.isComplete).toBe(false)
    })
  })

  it('shows incomplete rows paused while the table is paused', async () => {
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, handlers) => {
        emitComplete(handlers.onEvent, 8, 'Player 8 ok')
        emitSolution(handlers.onEvent, 9)
        await new Promise(() => {})
      }
    )
    const pausedTable: ScoresInferenceTablePause = {
      isGloballyPaused: true,
      syncPausedFromStream: () => {},
    }

    const { result } = renderInferenceHook(() =>
      useScoresInferenceByRow(tableData, scope, true, pausedTable)
    )

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('success')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('paused')
    })
    expect(result.current.inferenceByRow?.[1]?.summary).toBe('Paused with 1 held solution(s)')
  })

  it('syncs the table pause from globalPause stream events', async () => {
    const syncPausedFromStream = vi.fn()
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({ type: 'globalPause', paused: true })
        handlers.onEvent({ type: 'globalPause', paused: false })
        await new Promise(() => {})
      }
    )

    renderInferenceHook(() =>
      useScoresInferenceByRow(tableData, scope, true, { isGloballyPaused: false, syncPausedFromStream })
    )

    await waitFor(() => {
      expect(syncPausedFromStream).toHaveBeenCalledWith(true)
      expect(syncPausedFromStream).toHaveBeenLastCalledWith(false)
    })
  })

  it('applies scope-level stream errors to every row', async () => {
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({
          type: 'error',
          detail: 'Inference table stream failed',
        })
      }
    )

    const { result } = renderInferenceHook(() => useScoresInferenceByRow(tableData, scope, true, unpausedTable))

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('failure')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('failure')
    })
    expect(result.current.inferenceByRow?.[0]?.summary).toBe('Inference table stream failed')
  })

  it('resets global pause when the table stream ends', () => {
    const syncPausedFromStream = vi.fn()
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      () => new Promise(() => {})
    )

    const { unmount } = renderInferenceHook(() =>
      useScoresInferenceByRow(tableData, scope, true, { isGloballyPaused: false, syncPausedFromStream })
    )

    unmount()

    expect(syncPausedFromStream).toHaveBeenCalledWith(false)
  })

  it('resets global pause when inference is disabled', () => {
    const syncPausedFromStream = vi.fn()
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      () => new Promise(() => {})
    )

    const { rerender } = renderInferenceHook(
      ({ enabled }) =>
        useScoresInferenceByRow(tableData, scope, enabled, {
          isGloballyPaused: false,
          syncPausedFromStream,
        }),
      { initialProps: { enabled: true } }
    )

    syncPausedFromStream.mockClear()
    rerender({ enabled: false })

    expect(syncPausedFromStream).toHaveBeenCalledWith(false)
  })

  it('does not reconnect when scope object identity changes but values stay the same', async () => {
    let streamCallCount = 0
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, { signal, onEvent }) => {
        streamCallCount += 1
        onEvent({
          type: 'solution',
          playerId: 8,
          solutions: [
            {
              objectiveValue: 10,
              actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
            },
          ],
        })
        await new Promise<void>((resolve) => {
          signal?.addEventListener('abort', () => {
            resolve()
          })
        })
      }
    )

    const { result, rerender } = renderInferenceHook(
      ({ activeScope }) => useScoresInferenceByRow(tableData, activeScope, true, unpausedTable),
      {
        initialProps: {
          activeScope: { ...scope },
        },
      }
    )

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.solutionCount).toBe(1)
    })
    expect(streamCallCount).toBe(1)

    rerender({ activeScope: { ...scope } })

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.solutionCount).toBe(1)
    })
    expect(streamCallCount).toBe(1)
  })

  describe('in-place table stream user scenarios', () => {
    it('UI refresh after all scores completed: recompute updates all rows on the same stream', async () => {
      const getStreamCallCount = longLivedTableStream([
        ({ onEvent }) => {
          emitComplete(onEvent, 8, 'Player 8 before recompute')
          emitComplete(onEvent, 9, 'Player 9 before recompute')
        },
        async ({ onEvent }) => {
          emitProgress(onEvent, 8)
          emitProgress(onEvent, 9)
          emitComplete(onEvent, 8, 'Player 8 after recompute')
          emitComplete(onEvent, 9, 'Player 9 after recompute')
        },
      ])

      const { result } = renderInferenceHook(() => useScoresInferenceByRow(tableData, scope, true, unpausedTable))

      await waitFor(() => {
        expect(result.current.inferenceByRow?.[0]?.summary).toBe('Player 8 after recompute')
        expect(result.current.inferenceByRow?.[1]?.summary).toBe('Player 9 after recompute')
      })
      expect(getStreamCallCount()).toBe(1)
    })

    it('UI refresh while some scores still computing: recompute updates via same stream', async () => {
      const getStreamCallCount = longLivedTableStream([
        ({ onEvent }) => {
          emitComplete(onEvent, 8, 'Player 8 before recompute')
          emitSolution(onEvent, 9)
        },
        async ({ onEvent }) => {
          emitProgress(onEvent, 8)
          emitComplete(onEvent, 8, 'Player 8 after recompute')
          emitProgress(onEvent, 9, 'tier_2')
        },
      ])

      const { result } = renderInferenceHook(() => useScoresInferenceByRow(tableData, scope, true, unpausedTable))

      await waitFor(() => {
        expect(result.current.inferenceByRow?.[0]?.summary).toBe('Player 8 after recompute')
        expect(result.current.inferenceByRow?.[1]?.summary).toBe('Searching (tier 2)')
        expect(result.current.inferenceByRow?.[1]?.isComplete).toBe(false)
      })
      expect(getStreamCallCount()).toBe(1)
    })

    it('mask change on player still computing: only the in-flight row resets on the same stream', async () => {
      const getStreamCallCount = longLivedTableStream([
        ({ onEvent }) => {
          emitSolution(onEvent, 8)
          emitComplete(onEvent, 9, 'Player 9 unchanged')
        },
        async ({ onEvent }) => {
          emitProgress(onEvent, 8)
          emitComplete(onEvent, 8, 'Player 8 after mask save')
        },
      ])

      const { result } = renderInferenceHook(() => useScoresInferenceByRow(tableData, scope, true, unpausedTable))

      await waitFor(() => {
        expect(result.current.inferenceByRow?.[0]?.summary).toBe('Player 8 after mask save')
        expect(result.current.inferenceByRow?.[1]?.summary).toBe('Player 9 unchanged')
      })
      expect(getStreamCallCount()).toBe(1)
    })

    it('mask change after score inference completed: only the edited row resets on the same stream', async () => {
      const getStreamCallCount = longLivedTableStream([
        ({ onEvent }) => {
          emitComplete(onEvent, 8, 'Player 8 before mask save')
          emitComplete(onEvent, 9, 'Player 9 unchanged')
        },
        async ({ onEvent }) => {
          emitProgress(onEvent, 8)
          emitComplete(onEvent, 8, 'Player 8 after mask save')
        },
      ])

      const { result } = renderInferenceHook(() => useScoresInferenceByRow(tableData, scope, true, unpausedTable))

      await waitFor(() => {
        expect(result.current.inferenceByRow?.[0]?.summary).toBe('Player 8 after mask save')
        expect(result.current.inferenceByRow?.[1]?.summary).toBe('Player 9 unchanged')
      })
      expect(getStreamCallCount()).toBe(1)
    })

  })

  describe('stream lifecycle gaps (characterization)', () => {
    const threePlayerTable: TableDataResponse = {
      analyticId: 'scores',
      includeBuildInference: true,
      columns: ['Race (player)', 'Build inference'],
      rows: [['other', ''], ['cyborg', ''], ['colonies', '']],
      inferenceByRow: [{ playerId: 8 }, { playerId: 6 }, { playerId: 11 }],
    }

    it('reconnects when the stream ends after a stored paint and before accept', async () => {
      let streamGeneration = 0
      const solution = {
        objectiveValue: 1,
        actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
      }

      vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
        async (_scope, _playerIds, handlers) => {
          streamGeneration += 1
          if (streamGeneration === 1) {
            handlers.onEvent({
              type: 'stored_row',
              playerId: 8,
              status: 'exact',
              displayStatus: 'success',
              summary: 'Saved build',
              solutionCount: 1,
              isComplete: true,
              evidenceGeneration: 1,
              evidenceMark: 4,
              solutions: [solution],
            })
            handlers.onEvent({
              type: 'stored_row',
              playerId: 9,
              status: 'dead',
              displayStatus: 'skipped',
              summary: 'Player is dead',
              solutionCount: 0,
              isComplete: true,
              evidenceGeneration: 0,
              evidenceMark: 4,
              solutions: [],
            })
            return
          }
          emitComplete(handlers.onEvent, 8, 'Recomputed build')
          emitComplete(handlers.onEvent, 9, 'Recomputed other')
        }
      )

      const { result } = renderInferenceHook(() => useScoresInferenceByRow(tableData, scope, true, unpausedTable))

      await waitFor(() => {
        expect(result.current.inferenceByRow?.[0]?.summary).toBe('Saved build')
      })
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('success')
      expect(result.current.inferenceByRow?.[0]?.isComplete).toBe(true)
      expect(result.current.inferenceByRow?.[0]?.freshness).toBe('provisional')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('skipped')
      expect(result.current.inferenceByRow?.[1]?.freshness).toBe('provisional')
      expect(streamGeneration).toBe(1)

      await waitFor(() => {
        expect(result.current.inferenceByRow?.[0]?.summary).toBe('Recomputed build')
        expect(result.current.inferenceByRow?.[1]?.summary).toBe('Recomputed other')
      })
      expect(streamGeneration).toBe(2)
    })

    it('reconnects when the stream resolves before every row is complete', async () => {
      let streamGeneration = 0

      vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
        async (_scope, _playerIds, handlers) => {
          streamGeneration += 1
          if (streamGeneration === 1) {
            emitComplete(handlers.onEvent, 8, 'Other player complete')
            emitProgress(handlers.onEvent, 6, 'early_game_bands')
            emitProgress(handlers.onEvent, 11, 'early_game_bands')
            return
          }
          emitComplete(handlers.onEvent, 8, 'Other player complete')
          emitComplete(handlers.onEvent, 6, 'Cyborg from cache', {
            turn: scope.turn,
            solver: { status: 'exact' },
          })
          emitComplete(handlers.onEvent, 11, 'Colonies from cache', {
            turn: scope.turn,
            solver: { status: 'exact' },
          })
        }
      )

      const { result } = renderInferenceHook(() =>
        useScoresInferenceByRow(threePlayerTable, scope, true, unpausedTable)
      )

      await waitFor(() => {
        expect(result.current.inferenceByRow?.[1]?.summary).toBe('Cyborg from cache')
        expect(result.current.inferenceByRow?.[2]?.summary).toBe('Colonies from cache')
      })

      expect(result.current.inferenceByRow?.[0]?.isComplete).toBe(true)
      expect(result.current.inferenceByRow?.[1]?.isComplete).toBe(true)
      expect(result.current.inferenceByRow?.[2]?.isComplete).toBe(true)
      expect(streamGeneration).toBe(2)
    })

    it('remount after stream ends without terminal events can serve cached completes', async () => {
      let streamGeneration = 0

      vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
        async (_scope, _playerIds, handlers) => {
          streamGeneration += 1
          if (streamGeneration === 1) {
            emitComplete(handlers.onEvent, 8, 'Other player complete')
            emitProgress(handlers.onEvent, 6, 'early_game_bands')
            emitProgress(handlers.onEvent, 11, 'early_game_bands')
            return
          }
          emitComplete(handlers.onEvent, 6, 'Cyborg from cache', {
            turn: scope.turn,
            solver: { status: 'exact' },
          })
          emitComplete(handlers.onEvent, 11, 'Colonies from cache', {
            turn: scope.turn,
            solver: { status: 'exact' },
          })
        }
      )

      const { result, unmount } = renderInferenceHook(() =>
        useScoresInferenceByRow(threePlayerTable, scope, true, unpausedTable)
      )

      await waitFor(() => {
        expect(result.current.inferenceByRow?.[0]?.isComplete).toBe(true)
        expect(result.current.inferenceByRow?.[1]?.isComplete).toBe(false)
      })

      unmount()

      const { result: remounted } = renderInferenceHook(() =>
        useScoresInferenceByRow(threePlayerTable, scope, true, unpausedTable)
      )

      await waitFor(() => {
        expect(remounted.current.inferenceByRow?.[1]?.summary).toBe('Cyborg from cache')
        expect(remounted.current.inferenceByRow?.[2]?.summary).toBe('Colonies from cache')
      })
      expect(remounted.current.inferenceByRow?.[1]?.isComplete).toBe(true)
      expect(remounted.current.inferenceByRow?.[2]?.diagnostics).toMatchObject({
        turn: scope.turn,
        solver: { status: 'exact' },
      })
      expect(streamGeneration).toBe(2)
    })
  })
})
