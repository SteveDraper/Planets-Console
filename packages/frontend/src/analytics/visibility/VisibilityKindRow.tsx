import { cn } from '../../lib/utils'
import { useVisibilityPreferencesStore } from '../../stores/visibilityPreferences'
import { analyticDetailCheckboxClassName } from '../AnalyticSidebarTile'
import {
  isCumulativeVisibilityRegionKind,
  VISIBILITY_CUMULATIVE_HINT,
  VISIBILITY_KIND_LABELS,
  VISIBILITY_KIND_UNAVAILABLE_HINT,
  type CumulativeVisibilityRegionKind,
  type VisibilityRegionKind,
} from './kinds'

/** One region kind in the Visibility tile: show it, color it, and make it cumulative. */
export function VisibilityKindRow({
  kind,
  isAvailable,
}: {
  kind: VisibilityRegionKind
  isAvailable: boolean
}) {
  const preference = useVisibilityPreferencesStore((s) => s.kinds[kind])
  const setKindEnabled = useVisibilityPreferencesStore((s) => s.setKindEnabled)
  const setKindFillColor = useVisibilityPreferencesStore((s) => s.setKindFillColor)

  return (
    <div
      title={isAvailable ? undefined : VISIBILITY_KIND_UNAVAILABLE_HINT}
      className="flex flex-col gap-1"
    >
      <div className="flex items-center gap-2">
        <label
          className={cn(
            'flex min-w-0 flex-1 items-center gap-2',
            isAvailable ? 'cursor-pointer' : 'cursor-default'
          )}
        >
          <input
            type="checkbox"
            checked={preference.enabled}
            disabled={!isAvailable}
            onChange={(e) => setKindEnabled(kind, e.target.checked)}
            className={analyticDetailCheckboxClassName}
          />
          <span
            className={cn('min-w-0 truncate text-xs text-slate-300', !isAvailable && 'opacity-50')}
          >
            {VISIBILITY_KIND_LABELS[kind]}
          </span>
        </label>
        <input
          type="color"
          aria-label={`${VISIBILITY_KIND_LABELS[kind]} color`}
          value={preference.fillColor}
          disabled={!isAvailable}
          onChange={(e) => setKindFillColor(kind, e.target.value)}
          className="h-6 w-7 shrink-0 cursor-pointer rounded border border-[#52575d] bg-transparent p-0 disabled:cursor-default disabled:opacity-50"
        />
      </div>
      {isCumulativeVisibilityRegionKind(kind) ? (
        <CumulativeToggle kind={kind} canToggle={isAvailable && preference.enabled} />
      ) : null}
    </div>
  )
}

function CumulativeToggle({
  kind,
  canToggle,
}: {
  kind: CumulativeVisibilityRegionKind
  canToggle: boolean
}) {
  const cumulative = useVisibilityPreferencesStore((s) => s.kinds[kind].cumulative)
  const setKindCumulative = useVisibilityPreferencesStore((s) => s.setKindCumulative)

  return (
    <label
      title={canToggle ? VISIBILITY_CUMULATIVE_HINT : undefined}
      className={cn(
        'ml-5 flex items-center gap-2',
        canToggle ? 'cursor-pointer' : 'cursor-default'
      )}
    >
      <input
        type="checkbox"
        aria-label={`${VISIBILITY_KIND_LABELS[kind]} cumulative`}
        checked={cumulative}
        disabled={!canToggle}
        onChange={(e) => setKindCumulative(kind, e.target.checked)}
        className={analyticDetailCheckboxClassName}
      />
      <span className={cn('text-xs text-slate-400', !canToggle && 'opacity-50')}>Cumulative</span>
    </label>
  )
}
