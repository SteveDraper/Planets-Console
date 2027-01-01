import { AnalyticSidebarTile, analyticDetailCheckboxClassName } from '../AnalyticSidebarTile'
import type { AnalyticShellScope } from '../../api/bff'
import { cn } from '../../lib/utils'
import type { SidebarTileChrome } from '../shellAnalyticRegistry'
import {
  VISIBILITY_EXCLUSIONS_HELP,
  VISIBILITY_KIND_LABELS,
  VISIBILITY_KIND_UNAVAILABLE_HINT,
  VISIBILITY_REGION_KINDS,
  type VisibilityRegionKind,
} from './kinds'
import { useVisibilityPreferencesStore } from '../../stores/visibilityPreferences'
import { useAvailableVisibilityKinds } from './useAvailableVisibilityKinds'

type VisibilityMapTileProps = SidebarTileChrome & {
  analyticScope: AnalyticShellScope | null
}

export function VisibilityMapTile({
  name,
  enabled,
  supportsMode,
  depressed,
  onToggle,
  analyticScope,
}: VisibilityMapTileProps) {
  const kinds = useVisibilityPreferencesStore((s) => s.kinds)
  const setKindEnabled = useVisibilityPreferencesStore((s) => s.setKindEnabled)
  const setKindFillColor = useVisibilityPreferencesStore((s) => s.setKindFillColor)
  const availableKinds = useAvailableVisibilityKinds(analyticScope)

  return (
    <AnalyticSidebarTile
      name={name}
      enabled={enabled}
      supportsMode={supportsMode}
      depressed={depressed}
      onToggle={onToggle}
      detailsLabel="Visibility layers"
    >
      {VISIBILITY_REGION_KINDS.map((kind: VisibilityRegionKind) => {
        const pref = kinds[kind]
        const isAvailable = availableKinds.includes(kind)
        return (
          <div
            key={kind}
            title={isAvailable ? undefined : VISIBILITY_KIND_UNAVAILABLE_HINT}
            className="flex items-center gap-2"
          >
            <label
              className={cn(
                'flex min-w-0 flex-1 items-center gap-2',
                isAvailable ? 'cursor-pointer' : 'cursor-default'
              )}
            >
              <input
                type="checkbox"
                checked={pref.enabled}
                disabled={!isAvailable}
                onChange={(e) => setKindEnabled(kind, e.target.checked)}
                className={analyticDetailCheckboxClassName}
              />
              <span
                className={cn(
                  'min-w-0 truncate text-xs text-slate-300',
                  !isAvailable && 'opacity-50'
                )}
              >
                {VISIBILITY_KIND_LABELS[kind]}
              </span>
            </label>
            <input
              type="color"
              aria-label={`${VISIBILITY_KIND_LABELS[kind]} color`}
              value={pref.fillColor}
              disabled={!isAvailable}
              onChange={(e) => setKindFillColor(kind, e.target.value)}
              className="h-6 w-7 shrink-0 cursor-pointer rounded border border-[#52575d] bg-transparent p-0 disabled:cursor-default disabled:opacity-50"
            />
          </div>
        )
      })}
      <p className="text-[10px] leading-snug text-slate-500">{VISIBILITY_EXCLUSIONS_HELP}</p>
    </AnalyticSidebarTile>
  )
}
