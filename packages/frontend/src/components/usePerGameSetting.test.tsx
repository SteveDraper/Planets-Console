import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { PerGameSettingSpec } from '../api/perGameSettingsClient'
import { usePerGameSetting, usePerGameSettingEditor } from './usePerGameSetting'

const GAME_ID = '628580'

const fetchSetting = vi.fn<PerGameSettingSpec<string>['fetch']>()
const saveSetting = vi.fn<PerGameSettingSpec<string>['save']>()
const SETTING: PerGameSettingSpec<string> = {
  queryKeyName: 'testSetting',
  fetch: fetchSetting,
  save: saveSetting,
}

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  function wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
  return { client, wrapper }
}

type HeldCall = { resolve: (value: string) => void; reject: (error: Error) => void }

/** Each call waits for its own release, so a test decides when and in what order they end. */
function holdCalls(mock: typeof fetchSetting | typeof saveSetting) {
  const calls: HeldCall[] = []
  mock.mockImplementation(
    () => new Promise((resolve, reject) => calls.push({ resolve, reject }))
  )
  return calls
}

/** Run `release` and let what follows from it reach the hook. */
async function releaseAndSettle(release: () => void) {
  await act(async () => {
    release()
    // TanStack Query notifies its hooks from a zero-delay timer.
    await new Promise((resolve) => setTimeout(resolve))
  })
}

async function renderLoadedEditor() {
  const { client, wrapper } = setup()
  const rendered = renderHook(({ gameId }) => usePerGameSettingEditor(SETTING, gameId), {
    initialProps: { gameId: GAME_ID },
    wrapper,
  })
  await waitFor(() => expect(rendered.result.current.canEdit).toBe(true))
  return { client, ...rendered }
}

beforeEach(() => {
  fetchSetting.mockReset()
  saveSetting.mockReset()
})

describe('usePerGameSetting', () => {
  it('has no value until the first read ends', async () => {
    const reads = holdCalls(fetchSetting)
    const { result } = renderHook(() => usePerGameSetting(SETTING, GAME_ID), setup())
    expect(result.current).toEqual({ savedValue: undefined, isFetched: false })

    await act(async () => reads[0].resolve('stored'))

    await waitFor(() =>
      expect(result.current).toEqual({ savedValue: 'stored', isFetched: true })
    )
    expect(fetchSetting.mock.calls).toEqual([[GAME_ID]])
  })

  it('is fetched without a value after a failed first read, and stays so while reading again', async () => {
    const reads = holdCalls(fetchSetting)
    const { client, wrapper } = setup()
    const { result } = renderHook(() => usePerGameSetting(SETTING, GAME_ID), { wrapper })

    await act(async () => reads[0].reject(new Error('Read failed.')))
    await waitFor(() =>
      expect(result.current).toEqual({ savedValue: undefined, isFetched: true })
    )

    act(() => void client.invalidateQueries())
    await waitFor(() => expect(reads).toHaveLength(2))
    expect(result.current).toEqual({ savedValue: undefined, isFetched: true })
  })

  it.each([null, ''])('reads nothing for game id %j', (gameId) => {
    const { result } = renderHook(() => usePerGameSetting(SETTING, gameId), setup())
    expect(result.current).toEqual({ savedValue: undefined, isFetched: false })
    expect(fetchSetting).not.toHaveBeenCalled()
  })
})

describe('usePerGameSettingEditor', () => {
  beforeEach(() => {
    fetchSetting.mockResolvedValue('stored')
  })

  it('cannot be edited without a game', () => {
    const { result } = renderHook(() => usePerGameSettingEditor(SETTING, null), setup())
    expect(result.current.canEdit).toBe(false)

    act(() => result.current.save('chosen'))
    expect(saveSetting).not.toHaveBeenCalled()
  })

  it('cannot be edited after a failed read, and shows its error', async () => {
    fetchSetting.mockRejectedValue(new Error('Read failed.'))
    const { result } = renderHook(() => usePerGameSettingEditor(SETTING, GAME_ID), setup())
    await waitFor(() => expect(result.current.error).toBe('Read failed.'))
    expect(result.current.canEdit).toBe(false)
  })

  it('shows the chosen value and stays editable during a save, then holds it as saved', async () => {
    const saves = holdCalls(saveSetting)
    const { result } = await renderLoadedEditor()

    act(() => result.current.save('chosen'))
    await waitFor(() => expect(result.current.shownValue).toBe('chosen'))
    expect(result.current).toMatchObject({ savedValue: 'stored', canEdit: true, error: null })

    await act(async () => saves[0].resolve('chosen'))
    await waitFor(() => expect(result.current.savedValue).toBe('chosen'))
    expect(result.current).toMatchObject({ shownValue: 'chosen', canEdit: true, error: null })
  })

  it('saves two quick changes in order, so the last one wins', async () => {
    const saves = holdCalls(saveSetting)
    const { result } = await renderLoadedEditor()

    act(() => {
      result.current.save('first')
      result.current.save('second')
    })
    await waitFor(() => expect(result.current.shownValue).toBe('second'))
    expect(saveSetting.mock.calls).toEqual([[GAME_ID, 'first']])

    await act(async () => saves[0].resolve('first'))
    await waitFor(() => expect(saves).toHaveLength(2))
    expect(saveSetting).toHaveBeenLastCalledWith(GAME_ID, 'second')
    expect(result.current.shownValue).toBe('second')

    await act(async () => saves[1].resolve('second'))
    await waitFor(() => expect(result.current.savedValue).toBe('second'))
    expect(result.current.shownValue).toBe('second')
  })

  it('keeps the saved value and shows the error when a save fails', async () => {
    saveSetting.mockRejectedValue(new Error('Save failed.'))
    const { result } = await renderLoadedEditor()

    act(() => result.current.save('chosen'))

    await waitFor(() => expect(result.current.error).toBe('Save failed.'))
    expect(result.current).toMatchObject({
      savedValue: 'stored',
      shownValue: 'stored',
      canEdit: true,
    })
  })

  it('ignores a read that was sent before a save and ends after it', async () => {
    saveSetting.mockResolvedValue('chosen')
    const { client, result } = await renderLoadedEditor()
    const lateReads = holdCalls(fetchSetting)
    act(() => void client.invalidateQueries())
    await waitFor(() => expect(lateReads).toHaveLength(1))

    act(() => result.current.save('chosen'))
    await waitFor(() => expect(result.current.savedValue).toBe('chosen'))
    await releaseAndSettle(() => lateReads[0].resolve('stored'))

    expect(result.current.savedValue).toBe('chosen')
  })

  it('saves a waiting change to the game it was chosen for after the game changes', async () => {
    const saves = holdCalls(saveSetting)
    const { result, rerender } = await renderLoadedEditor()
    act(() => {
      result.current.save('first')
      result.current.save('second')
    })

    rerender({ gameId: '700000' })
    await waitFor(() =>
      expect(result.current).toMatchObject({ shownValue: 'stored', canEdit: true })
    )
    await act(async () => saves[0].resolve('first'))

    await waitFor(() => expect(saveSetting).toHaveBeenLastCalledWith(GAME_ID, 'second'))
    await releaseAndSettle(() => saves[1].resolve('second'))
    expect(result.current).toMatchObject({ savedValue: 'stored', shownValue: 'stored' })
  })
})
