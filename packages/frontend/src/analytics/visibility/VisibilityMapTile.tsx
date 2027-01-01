import { AnalyticSidebarTile } from '../AnalyticSidebarTile'
import type { AnalyticShellScope } from '../../api/bff'
import type { SidebarTileChrome } from '../shellAnalyticRegistry'
import { VISIBILITY_EXCLUSIONS_HELP, VISIBILITY_REGION_KINDS } from './kinds'
import { useAvailableVisibilityKinds } from './useAvailableVisibilityKinds'
import { useVisibilityHistoryOverlays } from './useVisibilityHistoryOverlays'
import { visibilityHistoryErrorText } from './visibilityHistoryErrorText'
import { VisibilityKindRow } from './VisibilityKindRow'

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
  const availableKinds = useAvailableVisibilityKinds(analyticScope)
  const history = useVisibilityHistoryOverlays(analyticScope, enabled && supportsMode)

  return (
    <AnalyticSidebarTile
      name={name}
      enabled={enabled}
      supportsMode={supportsMode}
      depressed={depressed}
      onToggle={onToggle}
      detailsLabel="Visibility layers"
    >
      {VISIBILITY_REGION_KINDS.map((kind) => (
        <VisibilityKindRow key={kind} kind={kind} isAvailable={availableKinds.includes(kind)} />
      ))}
      {history.isCalculating ? (
        <p className="text-[11px] leading-snug text-slate-400" role="status">
          Calculating cumulative area
        </p>
      ) : null}
      {history.error != null ? (
        <p className="text-[11px] leading-snug text-red-300/90" role="alert">
          {visibilityHistoryErrorText(history.error)}
        </p>
      ) : null}
      <p className="text-[10px] leading-snug text-slate-500">{VISIBILITY_EXCLUSIONS_HELP}</p>
    </AnalyticSidebarTile>
  )
}
