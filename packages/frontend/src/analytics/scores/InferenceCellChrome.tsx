import type { ReactNode } from 'react'
import { AnalyticFreshnessLabel } from '../AnalyticFreshnessLabel'
import type { FreshnessDisplay } from '../analyticFreshness'
import { FleetTorpInputStatusIndicator } from './FleetTorpInputStatusIndicator'
import {
  fleetTorpInputShowsTableIndicator,
  type FleetTorpInputStatus,
} from './fleetTorpInputStatus'

type InferenceCellChromeProps = {
  children: ReactNode
  fleetTorpStatus: FleetTorpInputStatus | null
  hullCatalogButton: ReactNode
  /** Null when the row has no label. */
  freshness: FreshnessDisplay | null
  isBackfillOn: boolean
}

export function InferenceCellChrome({
  children,
  fleetTorpStatus,
  hullCatalogButton,
  freshness,
  isBackfillOn,
}: InferenceCellChromeProps) {
  const showInferenceStatus = freshness?.label !== 'turn-load'
  return (
    <div className="inline-flex items-center gap-1">
      <AnalyticFreshnessLabel freshness={freshness} isBackfillOn={isBackfillOn} />
      {showInferenceStatus ? children : null}
      {showInferenceStatus &&
      fleetTorpStatus != null &&
      fleetTorpInputShowsTableIndicator(fleetTorpStatus) ? (
        <FleetTorpInputStatusIndicator status={fleetTorpStatus} />
      ) : null}
      {hullCatalogButton}
    </div>
  )
}
