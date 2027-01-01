import type { ReactNode } from 'react'
import { act, renderHook } from '@testing-library/react'
import { focusManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchConsoleUpdateState, type ConsoleUpdateState } from '../api/consoleUpdateClient'
import { useConsoleUpdateCommand, useConsoleUpdateState } from './useConsoleUpdateState'

vi.mock('../api/consoleUpdateClient')

const stateMock = vi.mocked(fetchConsoleUpdateState)

const IDLE: ConsoleUpdateState = { status: 'idle' }
const READY: ConsoleUpdateState = { status: 'ready', version: '0.1.12' }
const RESTARTING: ConsoleUpdateState = { status: 'restarting', version: '0.1.12' }

function renderWithClient<Result, Props>(hook: (props: Props) => Result, initialProps: Props) {
  const queryClient = new QueryClient()
  return renderHook(hook, {
    initialProps,
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    ),
  })
}

function settle(milliseconds: number) {
  return act(() => vi.advanceTimersByTimeAsync(milliseconds))
}

async function returnToTab() {
  act(() => focusManager.setFocused(false))
  act(() => focusManager.setFocused(true))
  await settle(0)
}

describe('useConsoleUpdateState', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    stateMock.mockReset()
  })

  afterEach(() => {
    focusManager.setFocused(undefined)
    vi.useRealTimers()
  })

  it('requests nothing when it is not enabled', async () => {
    renderWithClient(useConsoleUpdateState, { isEnabled: false, isDialogOpen: false })
    await settle(5000)
    await returnToTab()
    expect(stateMock).not.toHaveBeenCalled()
  })

  it.each<ConsoleUpdateState>([
    { status: 'downloading', version: '0.1.12', receivedBytes: 0, totalBytes: 10 },
    { status: 'preparing', version: '0.1.12' },
  ])('polls each second while $status, with the dialog closed', async (state) => {
    stateMock.mockResolvedValue(state)
    renderWithClient(useConsoleUpdateState, { isEnabled: true, isDialogOpen: false })
    await settle(100)
    expect(stateMock).toHaveBeenCalledTimes(1)
    await settle(3000)
    expect(stateMock).toHaveBeenCalledTimes(4)
  })

  it.each([IDLE, READY])(
    'asks again only on focus while $status, with the dialog closed',
    async (state) => {
      stateMock.mockResolvedValue(state)
      renderWithClient(useConsoleUpdateState, { isEnabled: true, isDialogOpen: false })
      await settle(5000)
      expect(stateMock).toHaveBeenCalledTimes(1)
      await returnToTab()
      expect(stateMock).toHaveBeenCalledTimes(2)
    }
  )

  it('polls once a second for the header and the open dialog together', async () => {
    stateMock.mockResolvedValue({ status: 'preparing', version: '0.1.12' })
    renderWithClient(() => {
      useConsoleUpdateState({ isEnabled: true, isDialogOpen: false })
      useConsoleUpdateState({ isEnabled: true, isDialogOpen: true })
    }, undefined)
    await settle(100)
    expect(stateMock).toHaveBeenCalledTimes(1)
    await settle(3000)
    expect(stateMock).toHaveBeenCalledTimes(4)
  })

  it('stops for good on restarting, even when a later server would answer idle', async () => {
    stateMock.mockResolvedValueOnce(READY).mockResolvedValueOnce(RESTARTING).mockResolvedValue(IDLE)
    const { result, rerender } = renderWithClient(useConsoleUpdateState, {
      isEnabled: true,
      isDialogOpen: true,
    })
    await settle(1100)
    expect(result.current.data).toEqual(RESTARTING)

    await settle(5000)
    await returnToTab()
    rerender({ isEnabled: true, isDialogOpen: false })
    rerender({ isEnabled: true, isDialogOpen: true })
    await settle(5000)
    expect(result.current.data).toEqual(RESTARTING)
    expect(stateMock).toHaveBeenCalledTimes(2)
  })
})

describe('useConsoleUpdateCommand', () => {
  function renderStateAndCommand() {
    return renderWithClient(
      () => ({
        state: useConsoleUpdateState({ isEnabled: true, isDialogOpen: true }),
        command: useConsoleUpdateCommand(),
      }),
      undefined
    )
  }

  beforeEach(() => {
    vi.useFakeTimers()
    stateMock.mockReset()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('shows the state a command returned, over a poll that began before it', async () => {
    stateMock.mockResolvedValueOnce(READY)
    const { result } = renderStateAndCommand()
    await settle(100)
    let answerPoll: (state: ConsoleUpdateState) => void = () => {}
    stateMock.mockReturnValueOnce(new Promise((resolve) => (answerPoll = resolve)))
    await settle(1000)
    expect(stateMock).toHaveBeenCalledTimes(2)

    act(() => result.current.command.mutate(async () => RESTARTING))
    await settle(0)
    answerPoll(READY)
    await settle(5000)
    expect(result.current.state.data).toEqual(RESTARTING)
    expect(stateMock).toHaveBeenCalledTimes(2)
  })

  it('does not go back from restarting when an earlier command answers last', async () => {
    stateMock.mockResolvedValue(READY)
    const { result } = renderStateAndCommand()
    await settle(100)
    let answerFirst: (state: ConsoleUpdateState) => void = () => {}
    act(() => result.current.command.mutate(() => new Promise((resolve) => (answerFirst = resolve))))
    await settle(0)
    act(() => result.current.command.mutate(async () => RESTARTING))
    await settle(0)
    answerFirst(READY)
    await settle(0)
    expect(result.current.state.data).toEqual(RESTARTING)
  })
})
