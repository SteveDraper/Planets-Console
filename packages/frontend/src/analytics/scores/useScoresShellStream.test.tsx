import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as bff from '../../api/bff'
import { SEARCH_EFFORT_LEVEL_SETTING } from '../../api/perGameSettingsClient'
import { holdCalls } from '../../components/perGameSettingTestFixtures'
import { useSearchEffortLevelSetting } from '../../components/useSearchEffortLevelSetting'
import { useScoresTablePreferencesStore } from '../../stores/scoresTablePreferences'
import {
  delay,
  emitComplete,
  emitGlobalPause,
  scope,
  tableData,
} from './scoresInferenceStreamTestFixtures'
import { useScoresShellStream } from './useScoresShellStream'

vi.mock('../../api/perGameSettingsClient')

const fetchLevel = vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.fetch)
const saveLevel = vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.save)

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  function wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
  return { client, wrapper }
}

function renderScoresShellStream() {
  return renderHook(() => useScoresShellStream(scope, true), setup())
}

beforeEach(() => {
  vi.spyOn(bff, 'fetchAnalyticTable').mockResolvedValue(tableData)
  fetchLevel.mockReset().mockResolvedValue('balanced')
  saveLevel.mockReset()
  useScoresTablePreferencesStore.setState({
    scoresTableParams: { includeBuildInference: true },
  })
})

describe('useScoresShellStream search effort level', () => {
  /** Every stream stays open until the hook aborts it; the signals are in opening order. */
  function holdStreamsOpen() {
    const signals: AbortSignal[] = []
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      (_scope, _playerIds, handlers) => {
        signals.push(handlers.signal!)
        emitGlobalPause(handlers.onEvent, signals.length === 1)
        return new Promise(() => {})
      }
    )
    return { openStreams: () => signals.map((signal) => !signal.aborted) }
  }

  /** The scoreboard beside the Settings control that changes its level. */
  function renderScoreboardWithSetting() {
    const { client, wrapper } = setup()
    const { result } = renderHook(
      () => ({
        session: useScoresShellStream(scope, true),
        setting: useSearchEffortLevelSetting(scope.gameId),
      }),
      { wrapper }
    )
    return { client, result }
  }

  it('shows rows in their initial state and opens no stream until the first read ends', async () => {
    const { openStreams } = holdStreamsOpen()
    const reads = holdCalls(fetchLevel)
    const { result } = renderScoresShellStream()

    await waitFor(() => expect(result.current.inferenceByRow).toHaveLength(2))
    expect(result.current.inferenceByRow?.map((row) => row.displayStatus)).toEqual([
      'pending',
      'pending',
    ])
    expect(openStreams()).toEqual([])

    reads[0].resolve('fast')
    await waitFor(() => expect(openStreams()).toEqual([true]))
  })

  it('reopens once when a save succeeds, which ends a pause', async () => {
    const { openStreams } = holdStreamsOpen()
    const saves = holdCalls(saveLevel)
    const { result } = renderScoreboardWithSetting()
    await waitFor(() =>
      expect(result.current.session.globalInferencePause.isGloballyPaused).toBe(true)
    )

    act(() => result.current.setting.save('thorough'))
    await waitFor(() => expect(result.current.setting.shownValue).toBe('thorough'))
    expect(openStreams()).toEqual([true])

    saves[0].resolve('thorough')
    await waitFor(() => expect(result.current.setting.savedValue).toBe('thorough'))
    expect(openStreams()).toEqual([false, true])
    expect(result.current.session.globalInferencePause.isGloballyPaused).toBe(false)
  })

  it('stays open when a save fails', async () => {
    const { openStreams } = holdStreamsOpen()
    saveLevel.mockRejectedValue(new Error('Save failed.'))
    const { result } = renderScoreboardWithSetting()
    await waitFor(() => expect(openStreams()).toEqual([true]))

    act(() => result.current.setting.save('thorough'))
    await waitFor(() => expect(result.current.setting.error).toBe('Save failed.'))
    expect(openStreams()).toEqual([true])
  })

  it('opens after a failed first read, and reopens once when a later read succeeds', async () => {
    const { openStreams } = holdStreamsOpen()
    const reads = holdCalls(fetchLevel)
    const { client, result } = renderScoreboardWithSetting()

    async function readAgain() {
      void client.invalidateQueries({ queryKey: [SEARCH_EFFORT_LEVEL_SETTING.queryKeyName] })
      // A new read clears the error of the last one.
      await waitFor(() => expect(result.current.setting.error).toBeNull())
    }

    reads[0].reject(new Error('Read failed.'))
    await waitFor(() => expect(openStreams()).toEqual([true]))

    await readAgain()
    expect(openStreams()).toEqual([true])
    reads[1].reject(new Error('Read failed again.'))
    await waitFor(() => expect(result.current.setting.error).toBe('Read failed again.'))
    expect(openStreams()).toEqual([true])

    await readAgain()
    reads[2].resolve('balanced')
    await waitFor(() => expect(result.current.setting.savedValue).toBe('balanced'))
    expect(openStreams()).toEqual([false, true])
  })

  it('does not read the level while build inference is off', async () => {
    useScoresTablePreferencesStore.setState({
      scoresTableParams: { includeBuildInference: false },
    })
    renderScoresShellStream()
    await act(() => delay(0))
    expect(fetchLevel).not.toHaveBeenCalled()
  })
})

describe('useScoresShellStream table pause', () => {
  it('pauses in-progress rows from globalPause stream events', async () => {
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
        handlers.onEvent({ type: 'globalPause', paused: true })
        await new Promise(() => {})
      }
    )

    const { result } = renderScoresShellStream()

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('paused')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('paused')
    })
    expect(result.current.inferenceByRow?.[0]?.summary).toBe('Paused with 1 held solution(s)')
    expect(result.current.inferenceByRow?.[1]?.summary).toBe('Build inference paused')
  })

  it('resumes paused rows from globalPause stream events', async () => {
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({ type: 'globalPause', paused: true })
        handlers.onEvent({ type: 'globalPause', paused: false })
        await new Promise(() => {})
      }
    )

    const { result } = renderScoresShellStream()

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('pending')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('pending')
    })
    expect(result.current.inferenceByRow?.[0]?.summary).toBe('Build inference in progress')
  })

  it('does not pause complete rows on globalPause stream events', async () => {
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
        handlers.onEvent({ type: 'globalPause', paused: true })
        await new Promise(() => {})
      }
    )

    const { result } = renderScoresShellStream()

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('success')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('paused')
    })
  })

  it('keeps a row paused when its work is accepted while the table is paused', async () => {
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({
          type: 'stored_row',
          playerId: 8,
          status: 'exact',
          displayStatus: 'success',
          summary: 'Stored build',
          solutionCount: 0,
          isComplete: true,
          evidenceGaps: ['fleet_history_behind_mark'],
          solutions: [],
        })
        handlers.onEvent({ type: 'globalPause', paused: true })
        await delay(0)
        handlers.onEvent({ type: 'work_accepted', playerId: 8 })
        handlers.onEvent({ type: 'work_accepted', playerId: 9 })
        await new Promise(() => {})
      }
    )

    const { result } = renderScoresShellStream()

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.isComplete).toBe(false)
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('paused')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('paused')
    })
    expect(result.current.inferenceByRow?.[0]?.summary).toBe('Build inference paused')
  })

  it('shows accepted work as in progress once the table resumes', async () => {
    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({ type: 'globalPause', paused: true })
        handlers.onEvent({ type: 'work_accepted', playerId: 8 })
        await delay(0)
        handlers.onEvent({ type: 'globalPause', paused: false })
        await new Promise(() => {})
      }
    )

    const { result } = renderScoresShellStream()

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('pending')
    })
    expect(result.current.inferenceByRow?.[0]?.summary).toBe('Build inference in progress')
  })

  it('UI pause and resume: integrated row state on the table stream', async () => {
    let streamCallCount = 0
    let releasePausePhase: (() => void) | undefined
    let releaseResumePhase: (() => void) | undefined
    const pausePhaseReady = new Promise<void>((resolve) => {
      releasePausePhase = resolve
    })
    const resumePhaseReady = new Promise<void>((resolve) => {
      releaseResumePhase = resolve
    })

    vi.spyOn(bff, 'fetchScoresTableInferenceStream').mockImplementation(
      async (_scope, _playerIds, handlers) => {
        streamCallCount += 1
        emitComplete(handlers.onEvent, 9, 'Player 9 complete')

        await pausePhaseReady
        emitGlobalPause(handlers.onEvent, true)

        await resumePhaseReady
        emitGlobalPause(handlers.onEvent, false)

        await new Promise<void>((resolve) => {
          handlers.signal?.addEventListener('abort', () => {
            resolve()
          })
        })
      }
    )

    const { result } = renderScoresShellStream()

    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('pending')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('success')
      expect(result.current.inferenceByRow?.[1]?.summary).toBe('Player 9 complete')
    })

    releasePausePhase!()
    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('paused')
      expect(result.current.inferenceByRow?.[0]?.summary).toBe('Build inference paused')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('success')
    })

    releaseResumePhase!()
    await waitFor(() => {
      expect(result.current.inferenceByRow?.[0]?.displayStatus).toBe('pending')
      expect(result.current.inferenceByRow?.[0]?.summary).toBe('Build inference in progress')
      expect(result.current.inferenceByRow?.[1]?.displayStatus).toBe('success')
    })
    expect(streamCallCount).toBe(1)
  })
})
