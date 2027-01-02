import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createRef, type ComponentProps } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  cancelConsoleUpdate,
  checkForConsoleUpdate,
  dismissConsoleUpdateFailure,
  fetchConsoleUpdateState,
  restartIntoConsoleUpdate,
  startConsoleUpdate,
  type ConsoleUpdateCheck,
  type ConsoleUpdateFailureReason,
  type ConsoleUpdateState,
} from '../api/consoleUpdateClient'
import { BffHttpError } from '../api/bffHttpError'
import { shouldRetryTanStackQuery } from '../lib/queryRetry'
import { CheckForUpdatesModal } from './CheckForUpdatesModal'

const RELEASE_PAGE_URL = 'https://github.com/SteveDraper/Planets-Console/releases/tag/v0.1.12'
const PUBLISHED_AT = '2026-12-15T12:00:00Z'

vi.mock('../api/consoleUpdateClient')

const checkMock = vi.mocked(checkForConsoleUpdate)
const stateMock = vi.mocked(fetchConsoleUpdateState)

const INSTALLABLE_UPDATE: ConsoleUpdateCheck = {
  status: 'update_available',
  installedVersion: '0.1.9',
  latestVersion: '0.1.12',
  publishedAt: PUBLISHED_AT,
  releasePageUrl: RELEASE_PAGE_URL,
  downloadSizeBytes: 85_300_000,
  canInstall: true,
}
const DOWNLOADING: ConsoleUpdateState = {
  status: 'downloading',
  version: '0.1.12',
  receivedBytes: 21_000_000,
  totalBytes: 84_000_000,
}
const READY: ConsoleUpdateState = { status: 'ready', version: '0.1.12' }

function failedState(reason: ConsoleUpdateFailureReason): ConsoleUpdateState {
  return { status: 'failed', version: '0.1.12', reason, releasePageUrl: RELEASE_PAGE_URL }
}

const NO_ANSWER = /If the app is no longer running, open it again/

function answerWith(outcome: ConsoleUpdateCheck) {
  checkMock.mockResolvedValueOnce(outcome)
}

let queryClient: QueryClient

function renderDialog({
  onClose = () => {},
  onTryAgain = () => {},
  returnFocusRef = createRef<HTMLElement>(),
}: Partial<ComponentProps<typeof CheckForUpdatesModal>> = {}) {
  return render(
    <QueryClientProvider client={queryClient}>
      <CheckForUpdatesModal
        onClose={onClose}
        onTryAgain={onTryAgain}
        returnFocusRef={returnFocusRef}
      />
    </QueryClientProvider>
  )
}

function settle(milliseconds: number) {
  return act(() => vi.advanceTimersByTimeAsync(milliseconds))
}

describe('CheckForUpdatesModal', () => {
  beforeEach(() => {
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: shouldRetryTanStackQuery } },
    })
    vi.resetAllMocks()
    stateMock.mockResolvedValue({ status: 'idle' })
  })

  afterEach(() => {
    onlineManager.setOnline(true)
  })

  it('says the app is up to date', async () => {
    answerWith({ status: 'up_to_date', installedVersion: '0.1.12' })
    renderDialog()
    expect(
      await screen.findByText('Planets Console is up to date. You have version 0.1.12.')
    ).toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
  })

  it('shows an available update with one link to its release page', async () => {
    answerWith({
      status: 'update_available',
      installedVersion: '0.1.9',
      latestVersion: '0.1.12',
      publishedAt: PUBLISHED_AT,
      releasePageUrl: RELEASE_PAGE_URL,
      downloadSizeBytes: 85_300_000,
      canInstall: false,
    })
    renderDialog()
    expect(
      await screen.findByText('A newer version of Planets Console is available.')
    ).toBeInTheDocument()
    const publishedDate = new Date(PUBLISHED_AT).toLocaleDateString(undefined, {
      dateStyle: 'medium',
    })
    expect(screen.getAllByRole('term').map((term) => term.textContent)).toEqual([
      'Installed version',
      'Latest version',
      'Released',
      'Download size',
    ])
    expect(screen.getAllByRole('definition').map((detail) => detail.textContent)).toEqual([
      '0.1.9',
      '0.1.12',
      publishedDate,
      expect.stringMatching(/^85\D+$/),
    ])
    const link = screen.getByRole('link', { name: 'Release notes and download' })
    expect(link).toHaveAttribute('href', RELEASE_PAGE_URL)
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('says when the newer release has no installer for this computer', async () => {
    answerWith({
      status: 'no_installer',
      installedVersion: '0.1.9',
      latestVersion: '0.1.12',
      publishedAt: PUBLISHED_AT,
      releasePageUrl: RELEASE_PAGE_URL,
    })
    renderDialog()
    expect(await screen.findByText(/it has no installer for this computer/)).toBeInTheDocument()
    expect(screen.getByText('0.1.12')).toBeInTheDocument()
    expect(screen.queryByText('Download size')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Release notes' })).toHaveAttribute(
      'href',
      RELEASE_PAGE_URL
    )
  })

  it('gives the time to check again when GitHub names one', async () => {
    const retryAt = '2027-01-01T12:45:00Z'
    answerWith({ status: 'rate_limited', retryAt })
    renderDialog()
    const retryTime = new Date(retryAt).toLocaleString(undefined, {
      dateStyle: 'medium',
      timeStyle: 'short',
    })
    expect(await screen.findByText(/GitHub is not accepting more checks/)).toHaveTextContent(
      `Try again after ${retryTime}.`
    )
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
  })

  it('asks to check later when GitHub names no time', async () => {
    answerWith({ status: 'rate_limited', retryAt: null })
    renderDialog()
    expect(await screen.findByText(/GitHub is not accepting more checks/)).toHaveTextContent(
      'Try again later.'
    )
  })

  it('checks again from the GitHub unavailable state, showing progress and keeping focus', async () => {
    const user = userEvent.setup()
    answerWith({ status: 'unavailable' })
    renderDialog()
    expect(
      await screen.findByText(/Could not get the latest release from GitHub/)
    ).toBeInTheDocument()

    let finishSecondCheck: (outcome: ConsoleUpdateCheck) => void = () => {}
    checkMock.mockReturnValueOnce(new Promise((resolve) => (finishSecondCheck = resolve)))
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(screen.getByText('Checking for updates…')).toBeInTheDocument()
    expect(screen.queryByText(/Could not get the latest release/)).not.toBeInTheDocument()
    expect(screen.getByRole('dialog')).toContainElement(document.activeElement as HTMLElement)

    finishSecondCheck({ status: 'up_to_date', installedVersion: '0.1.12' })
    expect(await screen.findByText(/is up to date/)).toBeInTheDocument()
  })

  it('offers another try, without retrying by itself, when the check fails', async () => {
    const user = userEvent.setup()
    checkMock.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    renderDialog()
    expect(
      await screen.findByText(/Planets Console did not complete the request/)
    ).toBeInTheDocument()
    expect(checkMock).toHaveBeenCalledTimes(1)

    answerWith({ status: 'up_to_date', installedVersion: '0.1.12' })
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText(/is up to date/)).toBeInTheDocument()
  })

  it('reaches the local server while the browser is offline', async () => {
    onlineManager.setOnline(false)
    answerWith({ status: 'unavailable' })
    renderDialog()
    expect(
      await screen.findByText(/Could not get the latest release from GitHub/)
    ).toBeInTheDocument()
  })

  it('asks again each time it opens', async () => {
    answerWith({ status: 'up_to_date', installedVersion: '0.1.9' })
    const firstOpen = renderDialog()
    expect(await screen.findByText(/is up to date/)).toBeInTheDocument()
    firstOpen.unmount()

    answerWith({ status: 'unavailable' })
    renderDialog()
    expect(screen.getByText('Checking for updates…')).toBeInTheDocument()
    expect(
      await screen.findByText(/Could not get the latest release from GitHub/)
    ).toBeInTheDocument()
    expect(checkMock).toHaveBeenCalledTimes(2)
  })

  it('offers to install an update that the console can install', async () => {
    answerWith(INSTALLABLE_UPDATE)
    renderDialog()
    expect(await screen.findByRole('button', { name: 'Download and install' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Release notes' })).toHaveAttribute(
      'href',
      RELEASE_PAGE_URL
    )
  })

  it('does not offer to install an update that can only be downloaded', async () => {
    answerWith({ ...INSTALLABLE_UPDATE, canInstall: false })
    renderDialog()
    expect(await screen.findByRole('link', { name: 'Release notes and download' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Download and install' })).not.toBeInTheDocument()
  })

  it('starts the offered version and shows its download', async () => {
    const user = userEvent.setup()
    answerWith(INSTALLABLE_UPDATE)
    vi.mocked(startConsoleUpdate).mockResolvedValue(DOWNLOADING)
    renderDialog()
    await user.click(await screen.findByRole('button', { name: 'Download and install' }))
    expect(await screen.findByText('Downloading version 0.1.12.')).toBeInTheDocument()
    expect(vi.mocked(startConsoleUpdate).mock.calls).toEqual([['0.1.12']])
  })

  it('checks again when the version is no longer the one offered', async () => {
    const user = userEvent.setup()
    answerWith(INSTALLABLE_UPDATE)
    vi.mocked(startConsoleUpdate).mockRejectedValue(
      new BffHttpError(409, 'Check again.', 'POST /bff/console-update/start')
    )
    renderDialog()
    const installButton = await screen.findByRole('button', { name: 'Download and install' })
    answerWith({ ...INSTALLABLE_UPDATE, latestVersion: '0.1.13' })
    await user.click(installButton)
    expect(await screen.findByText('0.1.13')).toBeInTheDocument()
    expect(checkMock).toHaveBeenCalledTimes(2)
    expect(screen.queryByText(NO_ANSWER)).not.toBeInTheDocument()
  })

  it('says when a command did not complete, and keeps offering it', async () => {
    const user = userEvent.setup()
    answerWith(INSTALLABLE_UPDATE)
    vi.mocked(startConsoleUpdate).mockRejectedValue(new TypeError('Failed to fetch'))
    renderDialog()
    await user.click(await screen.findByRole('button', { name: 'Download and install' }))
    expect(await screen.findByText(NO_ANSWER)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Download and install' })).toBeInTheDocument()
    expect(checkMock).toHaveBeenCalledTimes(1)
  })

  it('shows the progress of the download, and can cancel it', async () => {
    const user = userEvent.setup()
    stateMock.mockResolvedValue(DOWNLOADING)
    vi.mocked(cancelConsoleUpdate).mockResolvedValue({ status: 'idle' })
    renderDialog()
    expect(await screen.findByText('Downloading version 0.1.12.')).toBeInTheDocument()
    expect(screen.getByRole('progressbar', { name: 'Download progress' })).toHaveAttribute(
      'aria-valuenow',
      '25'
    )
    expect(screen.getByText(/^21\D+ of 84\D+$/)).toBeInTheDocument()
    expect(checkMock).not.toHaveBeenCalled()

    answerWith(INSTALLABLE_UPDATE)
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(await screen.findByRole('button', { name: 'Download and install' })).toBeInTheDocument()
  })

  it('can cancel while preparing', async () => {
    const user = userEvent.setup()
    stateMock.mockResolvedValue({ status: 'preparing', version: '0.1.12' })
    vi.mocked(cancelConsoleUpdate).mockResolvedValue({ status: 'idle' })
    answerWith(INSTALLABLE_UPDATE)
    renderDialog()
    expect(await screen.findByText('Preparing version 0.1.12…')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(checkMock).toHaveBeenCalledTimes(1))
  })

  it('restarts into a ready update, and says the tab can be closed', async () => {
    const user = userEvent.setup()
    stateMock.mockResolvedValue(READY)
    vi.mocked(restartIntoConsoleUpdate).mockResolvedValue({
      status: 'restarting',
      version: '0.1.12',
    })
    renderDialog()
    expect(
      await screen.findByText('Version 0.1.12 is ready. Restart Planets Console to install it.')
    ).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Restart now' }))
    expect(
      await screen.findByText('Planets Console is restarting. You can close this tab.')
    ).toBeInTheDocument()
  })

  it('keeps a ready update for later, closing the dialog and returning focus', async () => {
    const user = userEvent.setup()
    stateMock.mockResolvedValue(READY)
    const onClose = vi.fn()
    const opener = document.body.appendChild(document.createElement('button'))
    renderDialog({ onClose, returnFocusRef: { current: opener } })
    await user.click(await screen.findByRole('button', { name: 'Later' }))
    expect(onClose).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(opener).toHaveFocus())
    expect(restartIntoConsoleUpdate).not.toHaveBeenCalled()
    opener.remove()
  })

  const FAILURE_TEXTS: Record<ConsoleUpdateFailureReason, RegExp> = {
    not_in_applications: /Move it to your Applications folder/,
    not_installed: /not installed by its setup program/,
    folder_not_writable: /account cannot replace the installed app/,
    download_failed: /download did not finish/,
    download_corrupt: /does not match the published one/,
    disk_full: /not enough free disk space/,
    installer_invalid: /did not pass its checks/,
    restart_failed: /could not begin the restart/,
    install_failed: /setup program did not finish/,
    unexpected: /Something unexpected went wrong/,
  }

  it.each(Object.entries(FAILURE_TEXTS) as [ConsoleUpdateFailureReason, RegExp][])(
    'explains the failure %s, with a link to the download page',
    async (reason, text) => {
      stateMock.mockResolvedValue(failedState(reason))
      renderDialog()
      expect(await screen.findByText(text)).toBeInTheDocument()
      expect(screen.getByText(/could not update to version 0\.1\.12/)).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Download page' })).toHaveAttribute(
        'href',
        RELEASE_PAGE_URL
      )
    }
  )

  it('clears a failure and checks again on another try', async () => {
    const user = userEvent.setup()
    stateMock.mockResolvedValue(failedState('download_failed'))
    vi.mocked(dismissConsoleUpdateFailure).mockResolvedValue({ status: 'idle' })
    renderDialog()
    const tryAgain = await screen.findByRole('button', { name: 'Try again' })
    expect(checkMock).not.toHaveBeenCalled()
    answerWith(INSTALLABLE_UPDATE)
    await user.click(tryAgain)
    expect(await screen.findByRole('button', { name: 'Download and install' })).toBeInTheDocument()
    expect(checkMock).toHaveBeenCalledTimes(1)
  })

  it('does not check while the only known state is from before it opened', async () => {
    vi.useFakeTimers()
    try {
      queryClient.setQueryData(['console-update-state'], { status: 'idle' })
      await settle(5000)
      let answerState: (state: ConsoleUpdateState) => void = () => {}
      stateMock.mockReturnValue(new Promise((resolve) => (answerState = resolve)))
      renderDialog()
      await settle(100)
      expect(screen.getByText('Checking for updates…')).toBeInTheDocument()
      expect(checkMock).not.toHaveBeenCalled()

      answerState(READY)
      await settle(100)
      expect(screen.getByRole('button', { name: 'Restart now' })).toBeInTheDocument()
      expect(checkMock).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('follows the update, keeping focus in the dialog, until the console is lost', async () => {
    vi.useFakeTimers()
    try {
      stateMock.mockResolvedValue(DOWNLOADING)
      renderDialog()
      await settle(100)
      screen.getByRole('button', { name: 'Cancel' }).focus()

      stateMock.mockResolvedValue(READY)
      await settle(1000)
      expect(screen.getByRole('button', { name: 'Restart now' })).toBeInTheDocument()
      expect(screen.getByRole('dialog')).toContainElement(document.activeElement as HTMLElement)

      stateMock.mockRejectedValue(new TypeError('Failed to fetch'))
      await settle(1000)
      expect(screen.getByText(NO_ANSWER)).toBeInTheDocument()

      stateMock.mockResolvedValue(READY)
      fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
      await settle(100)
      expect(screen.getByRole('button', { name: 'Restart now' })).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('asks GitHub only once however often it polls, even if a poll fails', async () => {
    vi.useFakeTimers()
    try {
      checkMock.mockResolvedValue({ status: 'up_to_date', installedVersion: '0.1.12' })
      renderDialog()
      await settle(2100)
      stateMock.mockRejectedValueOnce(new TypeError('Failed to fetch'))
      await settle(1000)
      expect(screen.getByText(NO_ANSWER)).toBeInTheDocument()
      await settle(1000)
      expect(screen.getByText(/is up to date/)).toBeInTheDocument()
      expect(checkMock).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })
})
