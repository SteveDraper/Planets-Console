import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createRef } from 'react'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ConsoleUpdateCheck } from '../api/consoleUpdateClient'
import { shouldRetryTanStackQuery } from '../lib/queryRetry'
import { CheckForUpdatesModal } from './CheckForUpdatesModal'

const RELEASE_PAGE_URL = 'https://github.com/SteveDraper/Planets-Console/releases/tag/v0.1.12'
const PUBLISHED_AT = '2026-12-15T12:00:00Z'

const fetchStub = vi.fn<typeof fetch>()

function answerWith(outcome: ConsoleUpdateCheck) {
  fetchStub.mockImplementationOnce(async () => new Response(JSON.stringify(outcome)))
}

let queryClient: QueryClient

function renderDialog() {
  return render(
    <QueryClientProvider client={queryClient}>
      <CheckForUpdatesModal onClose={() => {}} returnFocusRef={createRef<HTMLElement>()} />
    </QueryClientProvider>
  )
}

describe('CheckForUpdatesModal', () => {
  beforeEach(() => {
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: shouldRetryTanStackQuery } },
    })
    fetchStub.mockReset()
    vi.stubGlobal('fetch', fetchStub)
  })

  afterEach(() => {
    onlineManager.setOnline(true)
    vi.unstubAllGlobals()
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

  it('checks again from the GitHub unavailable state, showing progress', async () => {
    const user = userEvent.setup()
    answerWith({ status: 'unavailable' })
    renderDialog()
    expect(
      await screen.findByText(/Could not get the latest release from GitHub/)
    ).toBeInTheDocument()

    let answerSecondCheck: (response: Response) => void = () => {}
    fetchStub.mockImplementationOnce(
      () => new Promise((resolve) => (answerSecondCheck = resolve))
    )
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(screen.getByText('Checking for updates…')).toBeInTheDocument()
    expect(screen.queryByText(/Could not get the latest release/)).not.toBeInTheDocument()

    answerSecondCheck(
      new Response(JSON.stringify({ status: 'up_to_date', installedVersion: '0.1.12' }))
    )
    expect(await screen.findByText(/is up to date/)).toBeInTheDocument()
  })

  it('offers another try, without retrying by itself, when the app does not answer', async () => {
    const user = userEvent.setup()
    fetchStub.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    renderDialog()
    expect(
      await screen.findByText(/Planets Console did not complete the check/)
    ).toBeInTheDocument()
    expect(fetchStub).toHaveBeenCalledTimes(1)

    answerWith({ status: 'up_to_date', installedVersion: '0.1.12' })
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText(/is up to date/)).toBeInTheDocument()
  })

  it('treats an error response as a check that did not complete', async () => {
    fetchStub.mockResolvedValueOnce(new Response('{}', { status: 500 }))
    renderDialog()
    expect(
      await screen.findByText(/Planets Console did not complete the check/)
    ).toBeInTheDocument()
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
    expect(fetchStub).toHaveBeenCalledTimes(2)
  })
})
