function progressPercent(current: number, total: number): number {
  if (total <= 0) {
    return 0
  }
  return Math.min(100, Math.round((current / total) * 100))
}

type ProgressTrackProps = {
  current: number
  total: number
  label: string
}

export function ProgressTrack({ current, total, label }: ProgressTrackProps) {
  const percent = progressPercent(current, total)
  return (
    <div
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={percent}
      aria-label={label}
      className="h-2 w-full overflow-hidden rounded-full bg-slate-800/90"
    >
      <div
        className="h-full rounded-full bg-sky-500/90 transition-[width] duration-150"
        style={{ width: `${percent}%` }}
      />
    </div>
  )
}
