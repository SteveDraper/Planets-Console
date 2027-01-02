import { useEffect, useState } from 'react'
import type { LoadAllProgressUpdate } from '../api/bff'
import { cn } from '../lib/utils'
import { ProgressTrack } from './ProgressTrack'

type ShellLoadAllProgressBarProps = {
  progress: LoadAllProgressUpdate
}

const ELLIPSIS_FRAMES = ['.', '..', '...'] as const
const ELLIPSIS_INTERVAL_MS = 400

function AnimatedPhaseMessage({ message }: { message: string }) {
  const [frameIndex, setFrameIndex] = useState(0)

  useEffect(() => {
    const id = window.setInterval(() => {
      setFrameIndex((current) => (current + 1) % ELLIPSIS_FRAMES.length)
    }, ELLIPSIS_INTERVAL_MS)
    return () => window.clearInterval(id)
  }, [])

  return (
    <p className="mt-2 text-xs leading-snug text-slate-500">
      {message}
      <span aria-hidden className="inline-block min-w-[1.25em] tabular-nums">
        {ELLIPSIS_FRAMES[frameIndex]}
      </span>
    </p>
  )
}

export function ShellLoadAllProgressBar({ progress }: ShellLoadAllProgressBarProps) {
  const showTurnProgress = progress.phase !== 'final_turn'
  const perspectiveLabel =
    progress.perspective_total > 0
      ? `${progress.perspective} / ${progress.perspective_total}`
      : progress.phase === 'download'
        ? '…'
        : '—'
  const turnLabel =
    progress.turn_total > 0 ? `${progress.turn} / ${progress.turn_total}` : '—'

  return (
    <div
      role="status"
      aria-live="polite"
      className="w-full shrink-0 border-b border-slate-800 bg-[#151a22] px-3 py-2.5"
    >
      <div
        className={cn(
          'flex w-full flex-col gap-2',
          showTurnProgress ? 'sm:flex-row sm:gap-6' : null
        )}
      >
        <div className="min-w-0 flex-1">
          <div className="mb-1 flex items-center justify-between gap-2 text-xs text-slate-400">
            <span>Perspectives</span>
            <span className="tabular-nums">{perspectiveLabel}</span>
          </div>
          <ProgressTrack
            current={progress.perspective}
            total={progress.perspective_total}
            label="Perspective progress"
          />
        </div>
        {showTurnProgress ? (
          <div className="min-w-0 flex-1">
            <div className="mb-1 flex items-center justify-between gap-2 text-xs text-slate-400">
              <span>Turns</span>
              <span className="tabular-nums">{turnLabel}</span>
            </div>
            <ProgressTrack
              current={progress.turn}
              total={progress.turn_total}
              label="Turn progress within perspective"
            />
          </div>
        ) : null}
      </div>
      {progress.message ? <AnimatedPhaseMessage message={progress.message} /> : null}
    </div>
  )
}
