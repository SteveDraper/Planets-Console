import {
  useLayoutEffect,
  useRef,
  useState,
  type ReactElement,
  type ReactNode,
  type RefObject,
} from 'react'
import { useQuery, type UseQueryResult } from '@tanstack/react-query'
import { BffHttpError } from '../api/bffHttpError'
import {
  checkForConsoleUpdate,
  startConsoleUpdate,
  type ConsoleUpdateCheck,
} from '../api/consoleUpdateClient'
import { formatMegabytes } from '../lib/displayFormatters'
import { restoreFocusToElementOrFallback } from '../lib/restoreFocus'
import {
  ActionButton,
  FailedCheck,
  ReleasePageLink,
  RequestFailedText,
} from './ConsoleUpdateDialogParts'
import { ConsoleUpdateProgress } from './ConsoleUpdateProgress'
import { ModalFrame } from './ModalFrame'
import { useConsoleUpdateCommand, useConsoleUpdateState } from './useConsoleUpdateState'

type CheckForUpdatesModalProps = {
  onClose: () => void
  /** The user chose to check again after a failed update. */
  onTryAgain: () => void
  returnFocusRef: RefObject<HTMLElement | null>
}

/**
 * Shows the update under way or its failure, or checks for one when there is none. Mounted only
 * while the dialog is open, so the check runs when the user asks for it.
 */
export function CheckForUpdatesModal({
  onClose,
  onTryAgain,
  returnFocusRef,
}: CheckForUpdatesModalProps) {
  const contentRef = useRef<HTMLDivElement>(null)
  const [openedAt] = useState(() => Date.now())
  const update = useConsoleUpdateState({ isEnabled: true, isDialogOpen: true })
  // An idle state from before the dialog opened may hide an update that another tab started.
  const isStateCurrent =
    update.dataUpdatedAt >= openedAt || update.data?.status === 'restarting'
  const check = useQuery({
    queryKey: ['console-update-check'],
    queryFn: checkForConsoleUpdate,
    enabled: isStateCurrent && update.data?.status === 'idle',
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    // The server is on this computer, so it answers even when the browser is offline.
    networkMode: 'always',
  })

  useLayoutEffect(() => {
    // A button that goes away with its view drops keyboard focus out of the dialog.
    if (document.activeElement === document.body) {
      contentRef.current?.focus()
    }
  })

  function closeForLater() {
    onClose()
    restoreFocusToElementOrFallback(() => returnFocusRef.current)
  }

  function renderUpdate(): ReactElement {
    if (update.isError) {
      return (
        <FailedCheck onTryAgain={() => void update.refetch()}>
          <RequestFailedText />
        </FailedCheck>
      )
    }
    if (update.data === undefined || !isStateCurrent) {
      return <CheckingForUpdates />
    }
    if (update.data.status === 'idle') {
      return <UpdateCheck check={check} />
    }
    // The key drops the message of a failed command when the update moves on.
    return (
      <ConsoleUpdateProgress
        key={update.data.status}
        state={update.data}
        onLater={closeForLater}
        onTryAgain={onTryAgain}
      />
    )
  }

  return (
    <ModalFrame title="Check for updates" onClose={onClose} returnFocusRef={returnFocusRef}>
      <div
        ref={contentRef}
        tabIndex={-1}
        aria-live="polite"
        className="flex flex-col items-start gap-3 text-xs text-slate-300 focus:outline-none"
      >
        {renderUpdate()}
      </div>
    </ModalFrame>
  )
}

function CheckingForUpdates() {
  return <p>Checking for updates…</p>
}

function UpdateCheck({ check }: { check: UseQueryResult<ConsoleUpdateCheck> }) {
  const checkAgain = () => void check.refetch()
  if (check.isPending || check.isFetching) {
    return <CheckingForUpdates />
  }
  if (check.isError) {
    return (
      <FailedCheck onTryAgain={checkAgain}>
        <RequestFailedText />
      </FailedCheck>
    )
  }
  return <UpdateCheckOutcome outcome={check.data} onCheckAgain={checkAgain} />
}

function UpdateCheckOutcome({
  outcome,
  onCheckAgain,
}: {
  outcome: ConsoleUpdateCheck
  onCheckAgain: () => void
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
          {outcome.canInstall ? (
            <>
              <InstallButton version={outcome.latestVersion} onOfferReplaced={onCheckAgain} />
              <ReleasePageLink url={outcome.releasePageUrl}>Release notes</ReleasePageLink>
            </>
          ) : (
            <ReleasePageLink url={outcome.releasePageUrl}>
              Release notes and download
            </ReleasePageLink>
          )}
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
        <FailedCheck onTryAgain={onCheckAgain}>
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

/** Whether a start was refused because the last check, from any tab, offers another version. */
function isOfferReplaced(error: Error): boolean {
  return error instanceof BffHttpError && error.status === 409
}

function InstallButton({
  version,
  onOfferReplaced,
}: {
  version: string
  onOfferReplaced: () => void
}) {
  const command = useConsoleUpdateCommand()

  function install() {
    command.mutate(() => startConsoleUpdate(version), {
      onError: (error) => {
        if (isOfferReplaced(error)) {
          onOfferReplaced()
        }
      },
    })
  }

  return (
    <>
      <ActionButton onClick={install}>Download and install</ActionButton>
      {command.isError && !isOfferReplaced(command.error) && (
        <p>
          <RequestFailedText />
        </p>
      )}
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

function formatDate(isoDateTime: string): string {
  return new Date(isoDateTime).toLocaleDateString(undefined, { dateStyle: 'medium' })
}

function formatDateTime(isoDateTime: string): string {
  return new Date(isoDateTime).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}
