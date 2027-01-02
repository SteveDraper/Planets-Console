import { describe, it, expect, beforeEach, vi } from 'vitest'
import { useState } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  checkForConsoleUpdate,
  dismissConsoleUpdateFailure,
  fetchConsoleUpdateState,
  startConsoleUpdate,
  type ConsoleUpdateFailureReason,
} from '../api/consoleUpdateClient'
import { Header } from './Header'
import { getAppVersionDisplayString } from '../lib/appVersion'
import { LAST_LOGIN_USERNAME_STORAGE_KEY } from '../lib/rememberedLoginUsername'
import { perspectiveRow } from '../lib/perspectiveRowTestFixtures'
import { useDisplayPreferencesStore } from '../stores/displayPreferences'
import { useSessionStore } from '../stores/session'

vi.mock('../api/credentialsClient', () => ({
  exchangeCredentials: vi.fn().mockResolvedValue(undefined),
  probeCredentials: vi.fn().mockResolvedValue(true),
  dropCredentials: vi.fn().mockResolvedValue(undefined),
}))

vi.mock('../api/consoleUpdateClient')

const headerQueryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

const defaultHeaderProps = {
  analyticScope: null,
  computeDiagnosticsEnabled: false,
  canCheckForUpdates: false,
} as const

function renderHeader({
  canCheckForUpdates = false,
  forceLoginModalOpen = false,
}: { canCheckForUpdates?: boolean; forceLoginModalOpen?: boolean } = {}) {
  return render(
    <QueryClientProvider client={headerQueryClient}>
      <Header
        viewMode="tabular"
        onViewModeChange={() => {}}
        mapZoom={1}
        onMapZoomSliderChange={() => {}}
        selectedGameId={null}
        onCommitGameSelection={() => {}}
        isGameRefreshPending={false}
        reportShellError={() => {}}
        turnControlMax={null}
        shellTurnValue={null}
        isFuture={false}
        setTurn={() => {}}
        stepTurn={() => {}}
        shellViewpoints={[]}
        shellSelectedViewpointOrdinal={null}
        onShellViewpointChange={() => {}}
        {...defaultHeaderProps}
        canCheckForUpdates={canCheckForUpdates}
        forceLoginModalOpen={forceLoginModalOpen}
      />
    </QueryClientProvider>
  )
}

describe('Header', () => {
  beforeEach(() => {
    useSessionStore.getState().clearSession()
    localStorage.clear()
    sessionStorage.clear()
    headerQueryClient.clear()
    vi.mocked(checkForConsoleUpdate).mockReset()
    vi.mocked(dismissConsoleUpdateFailure).mockReset().mockResolvedValue({ status: 'idle' })
    vi.mocked(fetchConsoleUpdateState).mockReset().mockResolvedValue({ status: 'idle' })
    useDisplayPreferencesStore.setState({
      playerListLabelMode: 'player_names_only',
      sectorListLabelMode: 'sector_ids_only',
    })
  })

  it('shows change-login button and placeholder when not logged in', () => {
    renderHeader()
    expect(screen.getByRole('button', { name: /change login/i })).toBeInTheDocument()
    const loginSection = screen.getByTitle('Login identity')
    expect(loginSection).toHaveTextContent('Login:')
    expect(loginSection).toHaveTextContent('—')
  })

  it('shows turn placeholder when max turn is unknown', () => {
    renderHeader()
    const turnRegion = screen.getByTitle('Turn (game year)')
    expect(turnRegion).toHaveTextContent('Turn')
    expect(turnRegion).toHaveTextContent('—')
    expect(screen.queryByLabelText(/turn number/i)).not.toBeInTheDocument()
  })

  it('shows viewpoint placeholder when no perspectives', () => {
    renderHeader()
    const viewpointRegion = screen.getByTitle('Viewpoint')
    expect(viewpointRegion).toHaveTextContent('Viewpoint')
    expect(viewpointRegion).toHaveTextContent('—')
    expect(screen.queryByLabelText(/^viewpoint$/i)).not.toBeInTheDocument()
  })

  async function openHeaderMenu(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole('button', { name: /open menu/i }))
    expect(screen.getByRole('dialog', { name: /header menu/i })).toBeInTheDocument()
  }

  function renderHeaderWithLoadAll(
    props: Partial<{
      isGameRefreshPending: boolean
      isLoadAllTurnsPending: boolean
      selectedGameId: string | null
      onLoadAllTurns: () => void
    }> = {}
  ) {
    return render(
      <QueryClientProvider client={headerQueryClient}>
        <Header
          viewMode="tabular"
          onViewModeChange={() => {}}
          mapZoom={1}
          onMapZoomSliderChange={() => {}}
          selectedGameId={props.selectedGameId ?? '42'}
          onCommitGameSelection={() => {}}
          isGameRefreshPending={props.isGameRefreshPending ?? false}
          isLoadAllTurnsPending={props.isLoadAllTurnsPending ?? false}
          isLoadAllTurnsDisabled={false}
          onLoadAllTurns={props.onLoadAllTurns ?? (() => {})}
          reportShellError={() => {}}
          turnControlMax={null}
          shellTurnValue={null}
          isFuture={false}
          setTurn={() => {}}
          stepTurn={() => {}}
          shellViewpoints={[]}
          shellSelectedViewpointOrdinal={null}
          onShellViewpointChange={() => {}}
          {...defaultHeaderProps}
        />
      </QueryClientProvider>
    )
  }

  it('keeps load-all label during game refresh when load-all is not pending', async () => {
    const user = userEvent.setup()
    renderHeaderWithLoadAll({ isGameRefreshPending: true, isLoadAllTurnsPending: false })
    await openHeaderMenu(user)
    expect(screen.getByRole('button', { name: /^load all turns$/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /loading all turns/i })).not.toBeInTheDocument()
  })

  it('shows loading label when load-all is pending', async () => {
    const user = userEvent.setup()
    renderHeaderWithLoadAll({ isLoadAllTurnsPending: true })
    await openHeaderMenu(user)
    expect(screen.getByRole('button', { name: /loading all turns/i })).toBeInTheDocument()
  })

  it('opens settings from the header menu', async () => {
    const user = userEvent.setup()
    renderHeader()
    await user.click(screen.getByRole('button', { name: /open menu/i }))
    expect(screen.getByRole('dialog', { name: /header menu/i })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /^settings\.\.\.$/i }))
    expect(screen.getByRole('dialog', { name: /^settings$/i })).toBeInTheDocument()
  })

  it('opens about from the header menu', async () => {
    const user = userEvent.setup()
    renderHeader()
    await user.click(screen.getByRole('button', { name: /open menu/i }))
    await user.click(screen.getByRole('button', { name: /^about$/i }))
    expect(screen.getByRole('dialog', { name: /^about$/i })).toBeInTheDocument()
    expect(screen.getByText('Planets Console')).toBeInTheDocument()
    expect(screen.getByText('Steve Draper')).toBeInTheDocument()
    expect(screen.getByText(getAppVersionDisplayString())).toBeInTheDocument()
  })

  it.each(['About', 'Diagnostics', 'Settings...'])(
    'returns focus to the menu button when %s closes',
    async (menuItem) => {
      const user = userEvent.setup()
      renderHeader()
      await openHeaderMenu(user)
      await user.click(screen.getByRole('button', { name: menuItem }))
      expect(screen.getByRole('button', { name: 'Close' })).toHaveFocus()
      await user.click(screen.getByRole('button', { name: 'Close' }))
      await waitFor(() => expect(screen.getByRole('button', { name: /open menu/i })).toHaveFocus())
    }
  )

  it('leaves the update check out of the menu when it cannot be used', async () => {
    const user = userEvent.setup()
    renderHeader({ canCheckForUpdates: false })
    await openHeaderMenu(user)
    expect(screen.queryByRole('button', { name: /check for updates/i })).not.toBeInTheDocument()
    expect(fetchConsoleUpdateState).not.toHaveBeenCalled()
    expect(checkForConsoleUpdate).not.toHaveBeenCalled()
  })

  it('checks for updates only when the menu item is chosen, and can close while checking', async () => {
    const user = userEvent.setup()
    const checkMock = vi.mocked(checkForConsoleUpdate).mockReturnValue(new Promise(() => {}))
    renderHeader({ canCheckForUpdates: true })
    await openHeaderMenu(user)
    expect(checkMock).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: 'Check for updates...' }))
    expect(screen.getByRole('dialog', { name: 'Check for updates' })).toHaveTextContent(
      'Checking for updates…'
    )
    await waitFor(() => expect(checkMock).toHaveBeenCalledTimes(1))

    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: /open menu/i })).toHaveFocus())
  })

  it('offers the restart in the menu once an update started from a closed dialog is ready', async () => {
    vi.useFakeTimers()
    const settle = (milliseconds: number) =>
      act(() => vi.advanceTimersByTimeAsync(milliseconds))
    const clickButton = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
    try {
      vi.mocked(checkForConsoleUpdate).mockResolvedValue({
        status: 'update_available',
        installedVersion: '0.1.9',
        latestVersion: '0.1.12',
        publishedAt: '2026-12-15T12:00:00Z',
        releasePageUrl: 'https://example.test/release',
        downloadSizeBytes: 85_300_000,
        canInstall: true,
      })
      const downloading = {
        status: 'downloading',
        version: '0.1.12',
        receivedBytes: 0,
        totalBytes: 85_300_000,
      } as const
      vi.mocked(startConsoleUpdate).mockImplementation(async () => {
        vi.mocked(fetchConsoleUpdateState).mockResolvedValue(downloading)
        return downloading
      })
      renderHeader({ canCheckForUpdates: true })
      clickButton('Open menu')
      clickButton('Check for updates...')
      await settle(100)
      clickButton('Download and install')
      await settle(100)
      clickButton('Close')
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

      vi.mocked(fetchConsoleUpdateState).mockResolvedValue({ status: 'ready', version: '0.1.12' })
      await settle(1000)
      clickButton('Open menu')
      expect(screen.queryByRole('button', { name: 'Check for updates...' })).not.toBeInTheDocument()
      clickButton('Restart to update...')
      await settle(100)
      expect(screen.getByRole('button', { name: 'Restart now' })).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  describe('after an update that failed', () => {
    const answerWithFailure = (reason: ConsoleUpdateFailureReason) =>
      vi.mocked(fetchConsoleUpdateState).mockResolvedValue({
        status: 'failed',
        version: '0.1.12',
        reason,
        releasePageUrl: 'https://example.test/release',
      })
    const findUpdateDialog = () => screen.findByRole('dialog', { name: 'Check for updates' })

    it('shows at launch that the setup program did not install it', async () => {
      answerWithFailure('install_failed')
      renderHeader({ canCheckForUpdates: true })
      expect(await screen.findByText(/setup program did not finish/)).toBeInTheDocument()
      expect(await findUpdateDialog()).toBeInTheDocument()
      expect(checkForConsoleUpdate).not.toHaveBeenCalled()
    })

    it('leaves any other failure to the menu', async () => {
      answerWithFailure('download_failed')
      renderHeader({ canCheckForUpdates: true })
      await waitFor(() => expect(headerQueryClient.isFetching()).toBe(0))
      expect(fetchConsoleUpdateState).toHaveBeenCalled()
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })

    it('dismisses any failure when the dialog is closed', async () => {
      const user = userEvent.setup()
      answerWithFailure('download_failed')
      renderHeader({ canCheckForUpdates: true })
      await openHeaderMenu(user)
      await user.click(screen.getByRole('button', { name: 'Check for updates...' }))
      await screen.findByText(/download did not finish/)
      await user.keyboard('{Escape}')
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(dismissConsoleUpdateFailure).toHaveBeenCalledTimes(1)
    })

    it('waits until the login dialog is closed', async () => {
      const user = userEvent.setup()
      answerWithFailure('install_failed')
      renderHeader({ canCheckForUpdates: true, forceLoginModalOpen: true })
      await waitFor(() => expect(headerQueryClient.isFetching()).toBe(0))
      expect(fetchConsoleUpdateState).toHaveBeenCalled()
      expect(screen.queryByRole('dialog', { name: 'Check for updates' })).not.toBeInTheDocument()

      await user.keyboard('{Escape}')
      expect(await findUpdateDialog()).toBeInTheDocument()
      expect(dismissConsoleUpdateFailure).not.toHaveBeenCalled()
    })

    it('checks for updates in the same dialog on another try', async () => {
      const user = userEvent.setup()
      answerWithFailure('install_failed')
      vi.mocked(dismissConsoleUpdateFailure).mockImplementation(async () => {
        vi.mocked(fetchConsoleUpdateState).mockResolvedValue({ status: 'idle' })
        return { status: 'idle' }
      })
      vi.mocked(checkForConsoleUpdate).mockReturnValue(new Promise(() => {}))
      renderHeader({ canCheckForUpdates: true })
      await user.click(await screen.findByRole('button', { name: 'Try again' }))
      await waitFor(() => expect(checkForConsoleUpdate).toHaveBeenCalledTimes(1))
      expect(await findUpdateDialog()).toHaveTextContent('Checking for updates…')
    })

    it.each(['works', 'fails'])('stays closed once closed, when dismissing it %s', async (how) => {
      const user = userEvent.setup()
      answerWithFailure('install_failed')
      if (how === 'fails') {
        vi.mocked(dismissConsoleUpdateFailure).mockRejectedValue(new Error('no answer'))
      }
      renderHeader({ canCheckForUpdates: true })
      await findUpdateDialog()
      await user.keyboard('{Escape}')
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(dismissConsoleUpdateFailure).toHaveBeenCalledTimes(1)

      await act(() => headerQueryClient.refetchQueries({ queryKey: ['console-update-state'] }))
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
  })

  it('renders viewpoint as a dropdown and reports changes', async () => {
    const user = userEvent.setup()
    const onViewpoint = vi.fn()
    render(
      <QueryClientProvider client={headerQueryClient}>
        <Header
          viewMode="tabular"
          onViewModeChange={() => {}}
          mapZoom={1}
          onMapZoomSliderChange={() => {}}
          selectedGameId={null}
          onCommitGameSelection={() => {}}
          isGameRefreshPending={false}
          reportShellError={() => {}}
          turnControlMax={null}
          shellTurnValue={null}
          isFuture={false}
          setTurn={() => {}}
          stepTurn={() => {}}
          shellViewpoints={[
            { ordinal: 1, player: perspectiveRow(1, 'Alpha'), disabled: false },
            { ordinal: 2, player: perspectiveRow(2, 'Beta'), disabled: false },
          ]}
          shellSelectedViewpointOrdinal={1}
          onShellViewpointChange={onViewpoint}
          {...defaultHeaderProps}
        />
      </QueryClientProvider>
    )
    const select = screen.getByLabelText(/^viewpoint$/i)
    expect(select).toHaveValue('1')
    await user.selectOptions(select, '2')
    expect(onViewpoint).toHaveBeenCalledWith(2)
  })

  it('marks disabled viewpoint options and keeps only the active slot selectable', () => {
    const onViewpoint = vi.fn()
    render(
      <QueryClientProvider client={headerQueryClient}>
        <Header
          viewMode="tabular"
          onViewModeChange={() => {}}
          mapZoom={1}
          onMapZoomSliderChange={() => {}}
          selectedGameId={null}
          onCommitGameSelection={() => {}}
          isGameRefreshPending={false}
          reportShellError={() => {}}
          turnControlMax={null}
          shellTurnValue={null}
          isFuture={false}
          setTurn={() => {}}
          stepTurn={() => {}}
          shellViewpoints={[
            { ordinal: 1, player: perspectiveRow(1, 'Alpha'), disabled: false },
            { ordinal: 2, player: perspectiveRow(2, 'Beta'), disabled: true },
          ]}
          shellSelectedViewpointOrdinal={1}
          onShellViewpointChange={onViewpoint}
          {...defaultHeaderProps}
        />
      </QueryClientProvider>
    )
    expect(screen.getByRole('option', { name: 'Alpha' })).not.toBeDisabled()
    expect(screen.getByRole('option', { name: 'Beta' })).toBeDisabled()
  })

  it('turn stepper stops at 1 and can advance past latest turn', async () => {
    const user = userEvent.setup()
    function Wrapper() {
      const [t, setT] = useState(2)
      const max = 3
      const setTurn = (turn: number) => setT(Math.max(1, Math.round(turn)))
      const stepTurn = (delta: number) => setT((prev) => Math.max(1, prev + delta))
      return (
        <QueryClientProvider client={headerQueryClient}>
          <Header
            viewMode="tabular"
            onViewModeChange={() => {}}
            mapZoom={1}
            onMapZoomSliderChange={() => {}}
            selectedGameId={null}
            onCommitGameSelection={() => {}}
            isGameRefreshPending={false}
            reportShellError={() => {}}
            turnControlMax={max}
            shellTurnValue={t}
            isFuture={t > max}
            setTurn={setTurn}
            stepTurn={stepTurn}
            shellViewpoints={[]}
            shellSelectedViewpointOrdinal={null}
            onShellViewpointChange={() => {}}
            {...defaultHeaderProps}
          />
        </QueryClientProvider>
      )
    }
    render(<Wrapper />)
    const input = screen.getByLabelText(/turn number/i)
    expect(input).toHaveValue(2)
    const dec = screen.getByRole('button', { name: /decrease turn/i })
    const inc = screen.getByRole('button', { name: /increase turn/i })
    await user.click(dec)
    expect(input).toHaveValue(1)
    expect(dec).toBeDisabled()
    await user.click(inc)
    expect(input).toHaveValue(2)
    await user.click(inc)
    expect(input).toHaveValue(3)
    await user.click(inc)
    expect(screen.queryByLabelText(/^turn number$/i)).not.toBeInTheDocument()
    expect(screen.getByLabelText(/turn number 4 \(future\)/i)).toHaveTextContent('4 (future)')
    expect(inc).not.toBeDisabled()
  })

  it('shows future turn label when isFuture is true', () => {
    render(
      <QueryClientProvider client={headerQueryClient}>
        <Header
          viewMode="tabular"
          onViewModeChange={() => {}}
          mapZoom={1}
          onMapZoomSliderChange={() => {}}
          selectedGameId={null}
          onCommitGameSelection={() => {}}
          isGameRefreshPending={false}
          reportShellError={() => {}}
          turnControlMax={10}
          shellTurnValue={12}
          isFuture={true}
          setTurn={() => {}}
          stepTurn={() => {}}
          shellViewpoints={[]}
          shellSelectedViewpointOrdinal={null}
          onShellViewpointChange={() => {}}
          {...defaultHeaderProps}
        />
      </QueryClientProvider>
    )
    expect(screen.getByLabelText(/turn number 12 \(future\)/i)).toHaveTextContent('12 (future)')
    expect(screen.queryByLabelText(/^turn number$/i)).not.toBeInTheDocument()
  })

  it('shows turn input when isFuture is false even at max turn', () => {
    render(
      <QueryClientProvider client={headerQueryClient}>
        <Header
          viewMode="tabular"
          onViewModeChange={() => {}}
          mapZoom={1}
          onMapZoomSliderChange={() => {}}
          selectedGameId={null}
          onCommitGameSelection={() => {}}
          isGameRefreshPending={false}
          reportShellError={() => {}}
          turnControlMax={10}
          shellTurnValue={10}
          isFuture={false}
          setTurn={() => {}}
          stepTurn={() => {}}
          shellViewpoints={[]}
          shellSelectedViewpointOrdinal={null}
          onShellViewpointChange={() => {}}
          {...defaultHeaderProps}
        />
      </QueryClientProvider>
    )
    expect(screen.getByLabelText(/^turn number$/i)).toHaveValue(10)
  })

  it('prefills name from localStorage when opening login modal', async () => {
    const user = userEvent.setup()
    localStorage.setItem(LAST_LOGIN_USERNAME_STORAGE_KEY, 'PrefilledUser')
    renderHeader()
    await user.click(screen.getByRole('button', { name: /change login/i }))
    expect(screen.getByLabelText(/^name$/i)).toHaveValue('PrefilledUser')
    expect(screen.getByLabelText(/^password$/i)).toHaveValue('')
    expect(screen.getByLabelText(/^password$/i)).toHaveFocus()
  })

  it('focuses name field when no saved username in localStorage', async () => {
    const user = userEvent.setup()
    renderHeader()
    await user.click(screen.getByRole('button', { name: /change login/i }))
    expect(screen.getByLabelText(/^name$/i)).toHaveFocus()
  })

  it('opens login modal when change-login button is clicked', async () => {
    const user = userEvent.setup()
    renderHeader()
    await user.click(screen.getByRole('button', { name: /change login/i }))
    expect(screen.getByRole('dialog', { name: /log in to planets\.nu/i })).toBeInTheDocument()
    expect(screen.getByLabelText(/name/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/password/i)).toBeInTheDocument()
  })

  it('shows login name after submitting credentials', async () => {
    const user = userEvent.setup()
    renderHeader()
    await user.click(screen.getByRole('button', { name: /change login/i }))
    await user.type(screen.getByLabelText(/name/i), 'TestPlayer')
    await user.type(screen.getByLabelText(/password/i), 'secret')
    await user.click(screen.getByRole('button', { name: /log in/i }))
    await waitFor(() => {
      expect(screen.getByText('TestPlayer')).toBeInTheDocument()
    })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(useSessionStore.getState().password).toBeNull()
  })

  it('restores focus to change-login button when modal closes (Cancel)', async () => {
    const user = userEvent.setup()
    renderHeader()
    const changeLoginButton = screen.getByRole('button', { name: /change login/i })
    await user.click(changeLoginButton)
    expect(screen.getByRole('dialog', { name: /log in to planets\.nu/i })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /cancel/i }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    await waitFor(() => expect(changeLoginButton).toHaveFocus())
  })

  it('change-login button is always present and opens modal when logged in', async () => {
    const user = userEvent.setup()
    useSessionStore.getState().adoptLoginName('Someone')
    renderHeader()
    expect(screen.getByText('Someone')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /change login/i }))
    expect(screen.getByRole('dialog', { name: /log in to planets\.nu/i })).toBeInTheDocument()
  })

  it('persists last username in localStorage but not password', async () => {
    const user = userEvent.setup()
    renderHeader()
    await user.click(screen.getByRole('button', { name: /change login/i }))
    await user.type(screen.getByLabelText(/^name$/i), 'User')
    await user.type(screen.getByLabelText(/^password$/i), 'sensitive-password')
    await user.click(screen.getByRole('button', { name: /log in/i }))
    await waitFor(() => {
      expect(localStorage.getItem(LAST_LOGIN_USERNAME_STORAGE_KEY)).toBe('User')
    })
    expect(sessionStorage.length).toBe(0)
    const sessionKeys = Object.keys(sessionStorage)
    const sessionStr = sessionKeys.length
      ? sessionKeys.map((k) => sessionStorage.getItem(k)).join('')
      : ''
    expect(sessionStr).not.toContain('sensitive-password')
    const localStr = Object.keys(localStorage)
      .map((k) => localStorage.getItem(k) ?? '')
      .join('')
    expect(localStr).not.toContain('sensitive-password')
  })
})
