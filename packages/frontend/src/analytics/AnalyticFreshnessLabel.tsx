import type { EvidenceGapKind } from '../api/evidenceGapSchema'
import { cn } from '../lib/utils'
import type { FreshnessDisplay } from './analyticFreshness'

/** Hover sentence for each kind of missing evidence. */
const EVIDENCE_GAP_HOVER: Record<EvidenceGapKind, string> = {
  fleet_history_behind_mark: 'Earlier fleet history may have changed since this was saved.',
  this_turn_scoreboard: "This turn's scoreboard result is not included yet.",
  prior_fleet_incomplete: 'Built on a previous-turn fleet that is missing or not final.',
}

const UPDATING_HOVER = 'Updating.'
const BACKFILL_HOVER = 'Turn on Backfill earlier turns to fill this in.'

/** Slate for turn load, amber (as the fleet count-discrepancy line) for Provisional, sky for Partial. */
const FRESHNESS_LABEL_STYLE: Record<FreshnessDisplay['label'], { label: string; className: string }> =
  {
    'turn-load': { label: 'Turn load', className: 'text-slate-400' },
    provisional: { label: 'Provisional', className: 'text-amber-300' },
    partial: { label: 'Partial', className: 'text-sky-300' },
  }

/**
 * The hover names each gap. Provisional adds that work is in flight. Partial
 * suggests Backfill only when it is off and the previous-turn fleet is what is
 * missing, which Backfill fills in. Turn load has no hover.
 */
function freshnessHover(
  freshness: FreshnessDisplay,
  isBackfillOn: boolean
): string | undefined {
  if (freshness.label === 'turn-load') {
    return undefined
  }
  const sentences = freshness.gaps.map((kind) => EVIDENCE_GAP_HOVER[kind])
  if (freshness.label === 'provisional') {
    sentences.push(UPDATING_HOVER)
  } else if (!isBackfillOn && freshness.gaps.includes('prior_fleet_incomplete')) {
    sentences.push(BACKFILL_HOVER)
  }
  return sentences.join(' ')
}

type AnalyticFreshnessLabelProps = {
  /** Null when the row has no label. */
  freshness: FreshnessDisplay | null
  /** The game's Backfill earlier turns setting, read once by the view. */
  isBackfillOn: boolean
  className?: string
}

export function AnalyticFreshnessLabel({
  freshness,
  isBackfillOn,
  className,
}: AnalyticFreshnessLabelProps) {
  if (freshness == null) {
    return null
  }
  const style = FRESHNESS_LABEL_STYLE[freshness.label]
  return (
    <span
      className={cn('text-xs', style.className, className)}
      title={freshnessHover(freshness, isBackfillOn)}
    >
      {style.label}
    </span>
  )
}
