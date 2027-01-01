import { useRef, type ReactElement, type ReactNode, type RefObject } from 'react'
import { useQuery, type UseQueryResult } from '@tanstack/react-query'
import { checkForConsoleUpdate, type ConsoleUpdateCheck } from '../api/consoleUpdateClient'
import { ModalFrame } from './ModalFrame'

const actionClassName =
  'rounded border border-[#52575d] bg-[#52575d] px-3 py-1.5 font-medium text-slate-200 hover:bg-[#5e6369]'

type CheckForUpdatesModalProps = {
  onClose: () => void
  returnFocusRef: RefObject<HTMLElement | null>
}

/** Mounted only while the dialog is open, so the check runs when the user asks for it. */
export function CheckForUpdatesModal({ onClose, returnFocusRef }: CheckForUpdatesModalProps) {
  const resultRef = useRef<HTMLDivElement>(null)
  const check = useQuery({
    queryKey: ['console-update-check'],
    queryFn: checkForConsoleUpdate,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    // The server is on this computer, so it answers even when the browser is offline.
    networkMode: 'always',
  })

  function tryAgain() {
    // The button goes away while checking, which would drop keyboard focus out of the dialog.
    resultRef.current?.focus()
    void check.refetch()
  }

  return (
    <ModalFrame title="Check for updates" onClose={onClose} returnFocusRef={returnFocusRef}>
      <div
        ref={resultRef}
        tabIndex={-1}
        aria-live="polite"
        className="flex flex-col items-start gap-3 text-xs text-slate-300 focus:outline-none"
      >
        <UpdateCheck check={check} onTryAgain={tryAgain} />
      </div>
    </ModalFrame>
  )
}

function UpdateCheck({
  check,
  onTryAgain,
}: {
  check: UseQueryResult<ConsoleUpdateCheck>
  onTryAgain: () => void
}) {
  if (check.isPending || check.isFetching) {
    return <p>Checking for updates…</p>
  }
  if (check.isError) {
    return (
      <FailedCheck onTryAgain={onTryAgain}>
        Planets Console did not complete the check. If the app is no longer running, open it again.
      </FailedCheck>
    )
  }
  return <UpdateCheckOutcome outcome={check.data} onTryAgain={onTryAgain} />
}

function UpdateCheckOutcome({
  outcome,
  onTryAgain,
}: {
  outcome: ConsoleUpdateCheck
  onTryAgain: () => void
}): ReactElement {
  switch (outcome.status) {
    case 'up_to_date':
      return <p>Planets Console is up to date. You have version {outcome.installedVersion}.</p>
    case 'update_available':
      return (
        <>
          <p>A newer version of Planets Console is available.</p>
          <ReleaseDetails release={outcome}>
            <ReleaseDetail label="Download size">
              {formatMegabytes(outcome.downloadSizeBytes)}
            </ReleaseDetail>
          </ReleaseDetails>
          <ReleasePageLink url={outcome.releasePageUrl}>Release notes and download</ReleasePageLink>
        </>
      )
    case 'no_installer':
      return (
        <>
          <p>
            A newer version of Planets Console is available, but it has no installer for this
            computer.
          </p>
          <ReleaseDetails release={outcome} />
          <ReleasePageLink url={outcome.releasePageUrl}>Release notes</ReleasePageLink>
        </>
      )
    case 'rate_limited':
      return (
        <p>
          GitHub is not accepting more checks from your network for now.{' '}
          {outcome.retryAt == null
            ? 'Try again later.'
            : `Try again after ${formatDateTime(outcome.retryAt)}.`}
        </p>
      )
    case 'unavailable':
      return (
        <FailedCheck onTryAgain={onTryAgain}>
          Could not get the latest release from GitHub. Check your internet connection. If it is
          working, GitHub may be unavailable.
        </FailedCheck>
      )
    default: {
      const _exhaustive: never = outcome
      return _exhaustive
    }
  }
}

function FailedCheck({ onTryAgain, children }: { onTryAgain: () => void; children: ReactNode }) {
  return (
    <>
      <p>{children}</p>
      <button type="button" onClick={onTryAgain} className={actionClassName}>
        Try again
      </button>
    </>
  )
}

function ReleaseDetails({
  release,
  children,
}: {
  release: Extract<ConsoleUpdateCheck, { latestVersion: string }>
  children?: ReactNode
}) {
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
      <ReleaseDetail label="Installed version">{release.installedVersion}</ReleaseDetail>
      <ReleaseDetail label="Latest version">{release.latestVersion}</ReleaseDetail>
      <ReleaseDetail label="Released">{formatDate(release.publishedAt)}</ReleaseDetail>
      {children}
    </dl>
  )
}

function ReleaseDetail({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-slate-400">{label}</dt>
      <dd className="tabular-nums text-slate-200">{children}</dd>
    </>
  )
}

function ReleasePageLink({ url, children }: { url: string; children: ReactNode }) {
  return (
    <a href={url} target="_blank" rel="noopener noreferrer" className={actionClassName}>
      {children}
    </a>
  )
}

function formatDate(isoDateTime: string): string {
  return new Date(isoDateTime).toLocaleDateString(undefined, { dateStyle: 'medium' })
}

function formatDateTime(isoDateTime: string): string {
  return new Date(isoDateTime).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

function formatMegabytes(bytes: number): string {
  return (bytes / 1_000_000).toLocaleString(undefined, {
    style: 'unit',
    unit: 'megabyte',
    maximumFractionDigits: 0,
  })
}
