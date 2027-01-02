import type { ReactElement } from 'react'
import {
  cancelConsoleUpdate,
  dismissConsoleUpdateFailure,
  restartIntoConsoleUpdate,
  type ConsoleUpdateFailureReason,
  type ConsoleUpdateState,
} from '../api/consoleUpdateClient'
import { formatMegabytes } from '../lib/displayFormatters'
import {
  ActionButton,
  FailedCheck,
  ReleasePageLink,
  RequestFailedText,
} from './ConsoleUpdateDialogParts'
import { ProgressTrack } from './ProgressTrack'
import { useConsoleUpdateCommand } from './useConsoleUpdateState'

const FAILURE_TEXTS: Record<ConsoleUpdateFailureReason, string> = {
  not_in_applications:
    'Planets Console cannot replace itself where it is now, for example on a disk image. Move it to your Applications folder, open it from there, then try again.',
  not_installed:
    'This copy of Planets Console was not installed by its setup program, so it cannot replace itself. Download the new version and install it.',
  folder_not_writable:
    'Your user account cannot replace the installed app. Download the new version and install it with an account that can.',
  download_failed:
    'The download did not finish. Check your internet connection, then try again.',
  download_corrupt:
    'The downloaded file does not match the published one, so it was not used. Try again.',
  disk_full: 'There is not enough free disk space. Free some space, then try again.',
  installer_invalid:
    'The downloaded installer did not pass its checks, so it was not used. Try again later.',
  restart_failed:
    'Planets Console could not begin the restart. Try again, or download the new version and install it yourself.',
  install_failed:
    'The setup program did not finish, or could not replace the app. Close every copy of Planets Console and try again, or download the new version and install it yourself.',
  unexpected:
    'Something unexpected went wrong. Try again, or download the new version and install it yourself.',
}

type ConsoleUpdateProgressProps = {
  state: Exclude<ConsoleUpdateState, { status: 'idle' }>
  onLater: () => void
  onTryAgain: () => void
}

/** An update from its download to the restart, or its failure, with the commands for each. */
export function ConsoleUpdateProgress({
  state,
  onLater,
  onTryAgain,
}: ConsoleUpdateProgressProps) {
  const command = useConsoleUpdateCommand()
  return (
    <>
      <ProgressView
        state={state}
        onLater={onLater}
        onTryAgain={onTryAgain}
        onCommand={command.mutate}
      />
      {command.isError && (
        <p>
          <RequestFailedText />
        </p>
      )}
    </>
  )
}

function ProgressView({
  state,
  onLater,
  onTryAgain,
  onCommand,
}: ConsoleUpdateProgressProps & {
  onCommand: (sendCommand: () => Promise<ConsoleUpdateState>) => void
}): ReactElement {
  const cancelButton = (
    <ActionButton onClick={() => onCommand(cancelConsoleUpdate)}>Cancel</ActionButton>
  )
  switch (state.status) {
    case 'downloading':
      return (
        <>
          <p>Downloading version {state.version}.</p>
          {/* Not announced: the numbers change each second. */}
          <div aria-live="off" className="flex w-full flex-col gap-1">
            <ProgressTrack
              current={state.receivedBytes}
              total={state.totalBytes}
              label="Download progress"
            />
            <p className="tabular-nums text-slate-400">
              {`${formatMegabytes(state.receivedBytes)} of ${formatMegabytes(state.totalBytes)}`}
            </p>
          </div>
          {cancelButton}
        </>
      )
    case 'preparing':
      return (
        <>
          <p>Preparing version {state.version}…</p>
          {cancelButton}
        </>
      )
    case 'ready':
      return (
        <>
          <p>Version {state.version} is ready. Restart Planets Console to install it.</p>
          <div className="flex gap-2">
            <ActionButton onClick={() => onCommand(restartIntoConsoleUpdate)}>
              Restart now
            </ActionButton>
            <ActionButton onClick={onLater}>Later</ActionButton>
          </div>
        </>
      )
    case 'restarting':
      return <p>Planets Console is restarting. You can close this tab.</p>
    case 'failed':
      return (
        <>
          <p>
            Planets Console could not update to version {state.version}. The installed version has
            not changed.
          </p>
          <FailedCheck
            onTryAgain={() => {
              onTryAgain()
              onCommand(dismissConsoleUpdateFailure)
            }}
          >
            {FAILURE_TEXTS[state.reason]}
          </FailedCheck>
          <ReleasePageLink url={state.releasePageUrl}>Download page</ReleasePageLink>
        </>
      )
    default: {
      const _exhaustive: never = state
      return _exhaustive
    }
  }
}
